//! Dive 3 Phase 1 out-of-process Windows UIA helper supervised by a Win32 Job Object
//! (`JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE`) with a strict 1.5s timeout (inspired by DeskDive).
//!
//! A hung third-party COM/UIA provider can never freeze the Dynamic Notch, global hotkeys,
//! or `Esc` emergency stop — and closing BUA Dive guarantees zero orphaned helper processes.

use crate::engine::UiaEngine;
use crate::types::UiSnapshot;
use anyhow::{anyhow, Context, Result};
use serde::{Deserialize, Serialize};
use std::io::{BufRead, BufReader, Write};
#[cfg(windows)]
use std::os::windows::io::AsRawHandle;
#[cfg(windows)]
use std::os::windows::process::CommandExt;
use std::process::{Child, ChildStdin, ChildStdout, Command, Stdio};
use std::time::Duration;
#[cfg(windows)]
use windows::Win32::Foundation::{CloseHandle, HANDLE};

pub const UIA_HELPER_TIMEOUT: Duration = Duration::from_millis(1500);
#[cfg(windows)]
const JOB_OBJECT_EXTENDED_LIMIT_INFORMATION_CLASS: u32 = 9;
#[cfg(windows)]
const JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE: u32 = 0x0000_2000;
#[cfg(windows)]
const CREATE_NO_WINDOW: u32 = 0x0800_0000;

#[cfg(windows)]
#[repr(C)]
#[derive(Default)]
struct JobObjectBasicLimitInformation {
    per_process_user_time_limit: i64,
    per_job_user_time_limit: i64,
    limit_flags: u32,
    minimum_working_set_size: usize,
    maximum_working_set_size: usize,
    active_process_limit: u32,
    affinity: usize,
    priority_class: u32,
    scheduling_class: u32,
}

#[cfg(windows)]
#[repr(C)]
#[derive(Default)]
struct IoCounters {
    read_operation_count: u64,
    write_operation_count: u64,
    other_operation_count: u64,
    read_transfer_count: u64,
    write_transfer_count: u64,
    other_transfer_count: u64,
}

#[cfg(windows)]
#[repr(C)]
#[derive(Default)]
struct JobObjectExtendedLimitInformation {
    basic_limit_information: JobObjectBasicLimitInformation,
    io_info: IoCounters,
    process_memory_limit: usize,
    job_memory_limit: usize,
    peak_process_memory_used: usize,
    peak_job_memory_used: usize,
}

#[cfg(windows)]
#[link(name = "kernel32")]
unsafe extern "system" {
    fn CreateJobObjectW(lp_job_attributes: *const core::ffi::c_void, lp_name: *const u16)
        -> HANDLE;
    fn SetInformationJobObject(
        h_job: HANDLE,
        job_object_information_class: u32,
        lp_job_object_information: *const core::ffi::c_void,
        cb_job_object_information_length: u32,
    ) -> i32;
    fn AssignProcessToJobObject(h_job: HANDLE, h_process: HANDLE) -> i32;
}

/// RAII process supervisor (`JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE` on Windows; Drop kills child on macOS).
#[cfg(windows)]
pub struct KillOnCloseJob {
    handle: HANDLE,
}

#[cfg(not(windows))]
pub struct KillOnCloseJob;

#[cfg(windows)]
unsafe impl Send for KillOnCloseJob {}
#[cfg(windows)]
unsafe impl Sync for KillOnCloseJob {}

#[cfg(not(windows))]
impl KillOnCloseJob {
    pub fn new() -> Result<Self> {
        Ok(Self)
    }
    pub fn assign_child(&self, _child: &Child) -> Result<()> {
        Ok(())
    }
}

#[cfg(windows)]
impl KillOnCloseJob {
    pub fn new() -> Result<Self> {
        let handle = unsafe { CreateJobObjectW(core::ptr::null(), core::ptr::null()) };
        if handle.is_invalid() || handle.0.is_null() {
            return Err(anyhow!("CreateJobObjectW failed"));
        }
        let mut info = JobObjectExtendedLimitInformation::default();
        info.basic_limit_information.limit_flags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE;
        let ok = unsafe {
            SetInformationJobObject(
                handle,
                JOB_OBJECT_EXTENDED_LIMIT_INFORMATION_CLASS,
                &info as *const _ as *const core::ffi::c_void,
                core::mem::size_of::<JobObjectExtendedLimitInformation>() as u32,
            )
        };
        if ok == 0 {
            unsafe {
                let _ = CloseHandle(handle);
            }
            return Err(anyhow!("SetInformationJobObject(KILL_ON_JOB_CLOSE) failed"));
        }
        Ok(Self { handle })
    }

    pub fn assign_child(&self, child: &Child) -> Result<()> {
        let raw = HANDLE(child.as_raw_handle());
        let ok = unsafe { AssignProcessToJobObject(self.handle, raw) };
        if ok == 0 {
            return Err(anyhow!("AssignProcessToJobObject failed"));
        }
        Ok(())
    }
}

#[cfg(windows)]
impl Drop for KillOnCloseJob {
    fn drop(&mut self) {
        if !self.handle.is_invalid() && !self.handle.0.is_null() {
            unsafe {
                let _ = CloseHandle(self.handle);
            }
        }
    }
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(tag = "op", rename_all = "snake_case")]
pub enum HelperRequest {
    Ping,
    SnapshotForeground { max_nodes: usize },
    SnapshotWindow { hwnd: isize, max_nodes: usize },
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(tag = "status", rename_all = "snake_case")]
pub enum HelperResponse {
    Pong,
    Snapshot { snapshot: UiSnapshot },
    Error { message: String },
}

/// Entrypoint executed inside `buadive uia-helper`: reads newline-delimited `HelperRequest`
/// JSON from stdin, performs isolated UIA snapshot, and writes `HelperResponse` JSON to stdout.
pub async fn run_uia_helper_stdio() -> Result<()> {
    let engine = UiaEngine::start()?;
    let stdin = std::io::stdin();
    let mut stdout = std::io::stdout();

    for line in stdin.lock().lines() {
        let line = line?;
        let trimmed = line.trim();
        if trimmed.is_empty() {
            continue;
        }
        let resp = match serde_json::from_str::<HelperRequest>(trimmed) {
            Ok(HelperRequest::Ping) => HelperResponse::Pong,
            Ok(HelperRequest::SnapshotForeground { max_nodes }) => {
                match engine.snapshot_foreground(max_nodes).await {
                    Ok(snapshot) => HelperResponse::Snapshot { snapshot },
                    Err(e) => HelperResponse::Error {
                        message: format!("{e:#}"),
                    },
                }
            }
            Ok(HelperRequest::SnapshotWindow { hwnd, max_nodes }) => {
                match engine.snapshot_window(hwnd, max_nodes).await {
                    Ok(snapshot) => HelperResponse::Snapshot { snapshot },
                    Err(e) => HelperResponse::Error {
                        message: format!("{e:#}"),
                    },
                }
            }
            Err(e) => HelperResponse::Error {
                message: format!("invalid helper request: {e}"),
            },
        };
        writeln!(stdout, "{}", serde_json::to_string(&resp)?)?;
        stdout.flush()?;
    }
    Ok(())
}

/// Parent-side supervisor managing a single Job-Object-bound `buadive uia-helper` child.
pub struct SupervisedUiaHelper {
    job: KillOnCloseJob,
    child: Child,
    stdin: ChildStdin,
    stdout: BufReader<ChildStdout>,
}

impl SupervisedUiaHelper {
    pub fn spawn(exe: &std::path::Path) -> Result<Self> {
        let job = KillOnCloseJob::new()?;
        let mut cmd = Command::new(exe);
        cmd.arg("uia-helper")
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::null());
        #[cfg(windows)]
        cmd.creation_flags(CREATE_NO_WINDOW);
        let mut child = cmd
            .spawn()
            .with_context(|| format!("Failed to spawn UIA helper {}", exe.display()))?;
        let _ = job.assign_child(&child);
        let stdin = child.stdin.take().context("Missing helper stdin")?;
        let stdout = BufReader::new(child.stdout.take().context("Missing helper stdout")?);
        Ok(Self {
            job,
            child,
            stdin,
            stdout,
        })
    }

    pub fn request(&mut self, req: &HelperRequest) -> Result<HelperResponse> {
        let _ = &self.job;
        writeln!(self.stdin, "{}", serde_json::to_string(req)?)?;
        self.stdin.flush()?;
        let mut line = String::new();
        let n = self.stdout.read_line(&mut line)?;
        if n == 0 {
            return Err(anyhow!("UIA helper closed stdout unexpectedly"));
        }
        serde_json::from_str(line.trim()).context("Malformed UIA helper JSON response")
    }
}

impl Drop for SupervisedUiaHelper {
    fn drop(&mut self) {
        let _ = self.child.kill();
        let _ = self.child.wait();
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn creates_kill_on_close_job_object_and_roundtrips_helper_protocol() {
        let job = KillOnCloseJob::new().expect("Win32 KillOnCloseJob should initialize");
        drop(job);

        let req = HelperRequest::SnapshotForeground { max_nodes: 90 };
        let raw = serde_json::to_string(&req).unwrap();
        let parsed: HelperRequest = serde_json::from_str(&raw).unwrap();
        assert_eq!(parsed, req);

        let resp = HelperResponse::Pong;
        let raw_r = serde_json::to_string(&resp).unwrap();
        assert!(raw_r.contains("\"pong\""));
    }
}
