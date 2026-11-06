//! Process Supervisor for the C++ Native Input Engine and Python Vision Worker (§13 & Phase 2.2 §4, §5, §6).
//!
//! Responsibilities:
//!   - Robust runtime path resolution across development, installed, and env-override layouts.
//!   - Collision-resistant session and request ID generation (`generate_unique_session_id`).
//!   - Bounded IPC handshake and control framing on both Unix domain sockets and Windows named pipes.
//!   - Spawning and supervising the C++ native input engine (`gestureflow_core`).
//!   - Verifying real engine IPC readiness via a protocol handshake probe (`session.hello` -> `session.ready`).
//!   - Spawning and supervising the Python vision worker (`main_hybrid.py`) only after engine readiness,
//!     verifying worker IPC readiness (`GLIDE_WORKER_READY`), and maintaining an authenticated
//!     daemon-to-worker control bridge (`GLIDE_CTRL_REQ` / `GLIDE_CTRL_RESP`) so pause/resume commands
//!     route through the single active worker session rather than opening a conflicting second IPC connection.
//!   - Concurrency-safe, serialized shutdown sequence (`ShutdownPhase` + `Condvar`) guaranteeing that
//!     concurrent callers wait for completion, locks are never held across blocking child waits,
//!     and the Python worker is always terminated before the C++ engine.

use anyhow::{Context, Result};
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use std::collections::hash_map::RandomState;
use std::collections::{HashMap, VecDeque};
use std::env;
use std::hash::{BuildHasher, Hasher};
use std::io::{BufRead, BufReader, Write};
use std::path::{Path, PathBuf};
use std::process::{Child, ChildStdin, Command, Stdio};
use std::sync::atomic::{AtomicBool, AtomicU64, Ordering};
use std::sync::mpsc::{self, RecvTimeoutError, Sender};
use std::sync::{Arc, Condvar, Mutex};
use std::thread;
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};
use tokio::sync::watch;
use tracing::{error, info, warn};

static NEXT_UNIQUE_ID_COUNTER: AtomicU64 = AtomicU64::new(1);

/// Read one newline-delimited protocol frame without ever buffering more than
/// max_bytes + 1 bytes. Oversized frames are drained through their newline.
fn read_bounded_protocol_line<R: BufRead>(
    reader: &mut R,
    max_bytes: usize,
) -> std::io::Result<Option<(Vec<u8>, bool)>> {
    let mut line = Vec::with_capacity(max_bytes.min(1024));
    let mut oversized = false;
    loop {
        let available = reader.fill_buf()?;
        if available.is_empty() {
            if line.is_empty() && !oversized {
                return Ok(None);
            }
            return Ok(Some((line, oversized)));
        }
        let newline = available.iter().position(|byte| *byte == b'\n');
        let consumed = newline.map(|index| index + 1).unwrap_or(available.len());
        if !oversized {
            let remaining = max_bytes.saturating_add(1).saturating_sub(line.len());
            let copied = consumed.min(remaining);
            line.extend_from_slice(&available[..copied]);
            if line.len() > max_bytes {
                oversized = true;
                line.clear();
            }
        }
        reader.consume(consumed);
        if newline.is_some() {
            return Ok(Some((line, oversized)));
        }
    }
}

#[cfg(test)]
mod bounded_protocol_line_tests {
    use super::read_bounded_protocol_line;
    use std::io::Cursor;

    #[test]
    fn bounded_reader_accepts_frame_at_limit() {
        let input = format!("{}\n", "x".repeat(7));
        let mut reader = Cursor::new(input.into_bytes());
        let (frame, oversized) = read_bounded_protocol_line(&mut reader, 8)
            .unwrap().unwrap();
        assert!(!oversized);
        assert_eq!(frame.len(), 8);
    }

    #[test]
    fn bounded_reader_drains_oversized_frame_before_next_frame() {
        let input = format!("{}\nOK\n", "x".repeat(32));
        let mut reader = Cursor::new(input.into_bytes());
        let (frame, oversized) = read_bounded_protocol_line(&mut reader, 8)
            .unwrap().unwrap();
        assert!(oversized);
        assert!(frame.is_empty());
        let (next, next_oversized) = read_bounded_protocol_line(&mut reader, 8)
            .unwrap().unwrap();
        assert!(!next_oversized);
        assert_eq!(String::from_utf8(next).unwrap(), "OK\n");
    }
}

/// Generate a collision-resistant UUIDv4-formatted session or request identifier
/// combining OS-seeded RandomState entropy, system wall-clock nanoseconds, PID,
/// and a strictly monotonic atomic counter (Phase 2.2 §5 Problem A).
pub fn generate_unique_session_id(prefix: &str) -> String {
    let seq = NEXT_UNIQUE_ID_COUNTER.fetch_add(1, Ordering::Relaxed);
    let now_nanos = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_nanos() as u64)
        .unwrap_or(0);
    let pid = std::process::id() as u64;

    let mut hasher_a = RandomState::new().build_hasher();
    hasher_a.write_u64(now_nanos);
    hasher_a.write_u64(seq);
    hasher_a.write_u64(pid);
    let hi = hasher_a.finish();

    let mut hasher_b = RandomState::new().build_hasher();
    hasher_b.write_u64(hi ^ now_nanos.rotate_left(17));
    hasher_b.write_u64(seq.wrapping_mul(0x9E37_79B9_7F4A_7C15));
    let lo = hasher_b.finish();

    let p1 = (hi >> 32) as u32;
    let p2 = ((hi >> 16) & 0xFFFF) as u16;
    let p3 = ((hi & 0x0FFF) | 0x4000) as u16; // version 4
    let p4 = (((lo >> 48) & 0x3FFF) | 0x8000) as u16; // RFC 4122 variant
    let p5 = lo & 0x0000_FFFF_FFFF_FFFF;

    let clean_prefix = prefix.trim();
    if clean_prefix.is_empty() {
        format!("{:08x}-{:04x}-{:04x}-{:04x}-{:012x}", p1, p2, p3, p4, p5)
    } else {
        format!(
            "{}-{:08x}-{:04x}-{:04x}-{:04x}-{:012x}",
            clean_prefix, p1, p2, p3, p4, p5
        )
    }
}

/// Shared cancellation / shutdown coordinator across UI thread, Tokio runtime, and supervisor.
#[derive(Clone)]
pub struct ShutdownCoordinator {
    triggered: Arc<AtomicBool>,
    tx: Arc<watch::Sender<bool>>,
    rx: watch::Receiver<bool>,
}

impl ShutdownCoordinator {
    pub fn new() -> Self {
        let (tx, rx) = watch::channel(false);
        Self {
            triggered: Arc::new(AtomicBool::new(false)),
            tx: Arc::new(tx),
            rx,
        }
    }

    /// Trigger application-wide shutdown. Idempotent and safe to call from any thread.
    pub fn trigger(&self, reason: &str) {
        if !self.triggered.swap(true, Ordering::SeqCst) {
            info!("Shutdown triggered: {}", reason);
            let _ = self.tx.send(true);
        }
    }

    pub fn is_triggered(&self) -> bool {
        self.triggered.load(Ordering::SeqCst)
    }

    pub fn subscribe(&self) -> watch::Receiver<bool> {
        self.rx.clone()
    }
}

impl Default for ShutdownCoordinator {
    fn default() -> Self {
        Self::new()
    }
}

/// High-level runtime health and readiness state reported to the UI and API.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub enum SupervisorState {
    Stopped,
    StartingEngine,
    EngineReady,
    StartingWorker,
    OperationalPaused,
    OperationalActive,
    Degraded(String),
    ShuttingDown,
    Failed(String),
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct RuntimeHealthSnapshot {
    pub state: SupervisorState,
    pub engine_alive: bool,
    pub engine_ready: bool,
    pub backend_name: String,
    pub backend_ready: bool,
    pub worker_alive: bool,
    pub worker_ready: bool,
    pub vision_only: bool,
    pub ipc_endpoint: String,
    pub capabilities: Value,
    pub last_error: String,
    #[serde(default)] pub voice_worker_alive: bool,
    #[serde(default)] pub voice_worker_ready: bool,
    #[serde(default = "default_voice_stopped")] pub voice_listening_state: String,
    #[serde(default)] pub voice_software_muted: bool,
    #[serde(default = "default_voice_unknown")] pub voice_hardware_mute: String,
    #[serde(default)] pub voice_restart_count: u32,
    #[serde(default)] pub voice_fault_latched: bool,
    #[serde(default)] pub voice_last_transcript: String,
    #[serde(default)] pub voice_last_error: String,
}
fn default_voice_stopped() -> String { "STOPPED".to_string() }
fn default_voice_unknown() -> String { "UNKNOWN".to_string() }

impl Default for RuntimeHealthSnapshot {
    fn default() -> Self {
        Self {
            state: SupervisorState::Stopped,
            engine_alive: false,
            engine_ready: false,
            backend_name: "Unknown".to_string(),
            backend_ready: false,
            worker_alive: false,
            worker_ready: false,
            vision_only: false,
            ipc_endpoint: default_ipc_endpoint(),
            capabilities: json!({}),
            last_error: String::new(),
            voice_worker_alive: false, voice_worker_ready: false,
            voice_listening_state: default_voice_stopped(), voice_software_muted: false,
            voice_hardware_mute: default_voice_unknown(), voice_restart_count: 0,
            voice_fault_latched: false, voice_last_transcript: String::new(), voice_last_error: String::new(),
        }
    }
}

/// Structured response returned by the Python worker over the daemon-to-worker control bridge (§4).
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct WorkerControlOutcome {
    #[serde(default)]
    pub request_id: String,
    #[serde(default)]
    pub action: String,
    #[serde(default)]
    pub ok: bool,
    #[serde(default)]
    pub status: String,
    #[serde(default)]
    pub session_state: String,
    #[serde(default = "default_paused_true")]
    pub paused: bool,
    #[serde(default)]
    pub session_id: String,
    #[serde(default)]
    pub error: String,
    #[serde(default)] pub voice: Value,
}

fn default_paused_true() -> bool {
    true
}

/// Categorized failure reasons for daemon-to-worker control dispatch (§4).
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum ControlDispatchError {
    EngineNotReady(String),
    WorkerNotConnected(String),
    Timeout(String),
    Rejected { status: String, message: String },
    TransportError(String),
}

impl std::fmt::Display for ControlDispatchError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        match self {
            Self::EngineNotReady(msg) => write!(f, "Engine not ready: {}", msg),
            Self::WorkerNotConnected(msg) => write!(f, "Worker not connected: {}", msg),
            Self::Timeout(msg) => write!(f, "Control request timed out: {}", msg),
            Self::Rejected { status, message } => {
                write!(f, "Control request rejected ({}): {}", status, message)
            }
            Self::TransportError(msg) => write!(f, "Control transport error: {}", msg),
        }
    }
}

impl std::error::Error for ControlDispatchError {}

/// Resolved executable, script, and working directory paths (§13E).
#[derive(Debug, Clone)]
pub struct RuntimePaths {
    pub workspace_root: PathBuf,
    pub engine_bin: PathBuf,
    pub python_bin: PathBuf,
    pub worker_script: PathBuf,
    pub voice_worker_script: PathBuf,
    pub ipc_endpoint: String,
}

impl RuntimePaths {
    /// Discover runtime paths supporting explicit env overrides, development layout,
    /// and packaged/installed layout without fragile hardcoded `../../` assumptions.
    pub fn resolve() -> Result<Self> {
        Self::resolve_from_roots(&Self::candidate_roots())
    }

    pub fn candidate_roots() -> Vec<PathBuf> {
        let mut roots = Vec::new();
        if let Ok(env_root) = env::var("GLIDE_ROOT") {
            if !env_root.trim().is_empty() {
                roots.push(PathBuf::from(env_root.trim()));
            }
        }
        if let Ok(cwd) = env::current_dir() {
            let mut cur: Option<&Path> = Some(cwd.as_path());
            while let Some(p) = cur {
                roots.push(p.to_path_buf());
                cur = p.parent();
            }
        }
        if let Ok(exe) = env::current_exe() {
            let mut cur = exe.parent();
            while let Some(p) = cur {
                roots.push(p.to_path_buf());
                cur = p.parent();
            }
        }
        roots
    }

    pub fn resolve_from_roots(roots: &[PathBuf]) -> Result<Self> {
        let ipc_endpoint = env::var("GLIDE_IPC_ENDPOINT")
            .ok()
            .filter(|s| !s.trim().is_empty())
            .unwrap_or_else(default_ipc_endpoint);

        // 1. Resolve workspace root
        let workspace_root = roots
            .iter()
            .find(|r| r.join("core").is_dir() && r.join("ai").is_dir())
            .or_else(|| roots.first())
            .cloned()
            .unwrap_or_else(|| PathBuf::from("."));

        // 2. Resolve C++ engine binary
        let engine_bin = if let Ok(explicit) = env::var("GLIDE_ENGINE_BIN") {
            let p = PathBuf::from(explicit.trim());
            if !p.is_file() {
                anyhow::bail!(
                    "GLIDE_ENGINE_BIN does not point to an existing file: {:?}",
                    p
                );
            }
            p
        } else {
            Self::find_engine_binary(roots).context(
                "Could not locate gestureflow_core executable. Build the C++ engine or set GLIDE_ENGINE_BIN.",
            )?
        };

        // 3. Resolve Python worker script
        let worker_script = if let Ok(explicit) = env::var("GLIDE_WORKER_SCRIPT") {
            let p = PathBuf::from(explicit.trim());
            if !p.is_file() {
                anyhow::bail!(
                    "GLIDE_WORKER_SCRIPT does not point to an existing file: {:?}",
                    p
                );
            }
            p
        } else {
            Self::find_worker_script(roots).context(
                "Could not locate ai/src/main_hybrid.py. Set GLIDE_WORKER_SCRIPT or GLIDE_ROOT.",
            )?
        };

        // 4. Resolve the isolated voice worker independently so packaged
        // layouts and explicit deployments can override its entry point.
        let voice_worker_script = if let Ok(explicit) = env::var("GLIDE_VOICE_WORKER_SCRIPT") {
            let p = PathBuf::from(explicit.trim());
            if !p.is_file() {
                anyhow::bail!("GLIDE_VOICE_WORKER_SCRIPT does not point to an existing file: {:?}", p);
            }
            p
        } else {
            Self::find_voice_worker_script(roots).unwrap_or_else(|| {
                workspace_root.join("ai").join("src").join("voice").join("worker_main.py")
            })
        };

        // 4. Resolve Python interpreter (prefer project virtualenv or VIRTUAL_ENV)
        let python_bin = if let Ok(explicit) = env::var("GLIDE_PYTHON_BIN") {
            let p = PathBuf::from(explicit.trim());
            if !p.is_file() {
                anyhow::bail!(
                    "GLIDE_PYTHON_BIN does not point to an existing file: {:?}",
                    p
                );
            }
            p
        } else {
            Self::find_python_interpreter(roots)?
        };

        Ok(Self {
            workspace_root,
            engine_bin,
            python_bin,
            worker_script,
            voice_worker_script,
            ipc_endpoint,
        })
    }

    pub fn find_engine_binary(roots: &[PathBuf]) -> Option<PathBuf> {
        let exe_names: &[&str] = if cfg!(windows) {
            &["gestureflow_core.exe", "gestureflow_core"]
        } else {
            &["gestureflow_core"]
        };

        let rel_dirs = [
            "build/bin/Debug",
            "build/bin/Release",
            "build/bin",
            "build/core/Debug",
            "build/core/Release",
            "build/core",
            "bin",
            ".",
        ];

        for root in roots {
            for rel in &rel_dirs {
                for name in exe_names {
                    let cand = root.join(rel).join(name);
                    if cand.is_file() {
                        return Some(cand);
                    }
                }
            }
        }
        None
    }

    pub fn find_worker_script(roots: &[PathBuf]) -> Option<PathBuf> {
        let rel_paths = [
            "ai/src/main_hybrid.py",
            "resources/ai/src/main_hybrid.py",
            "src/main_hybrid.py",
        ];
        for root in roots {
            for rel in &rel_paths {
                let cand = root.join(rel);
                if cand.is_file() {
                    return Some(cand);
                }
            }
        }
        None
    }

    pub fn find_voice_worker_script(roots: &[PathBuf]) -> Option<PathBuf> {
        let rel_paths = [
            "ai/src/voice/worker_main.py",
            "resources/ai/src/voice/worker_main.py",
            "src/voice/worker_main.py",
        ];
        for root in roots {
            for rel in &rel_paths {
                let candidate = root.join(rel);
                if candidate.is_file() { return Some(candidate); }
            }
        }
        None
    }

    pub fn find_python_interpreter(roots: &[PathBuf]) -> Result<PathBuf> {
        if let Ok(venv) = env::var("VIRTUAL_ENV") {
            let vp = PathBuf::from(venv);
            let cand = if cfg!(windows) {
                vp.join("Scripts").join("python.exe")
            } else {
                vp.join("bin").join("python3")
            };
            if cand.is_file() {
                return Ok(cand);
            }
        }

        let venv_rels: &[&str] = if cfg!(windows) {
            &[".venv/Scripts/python.exe", "venv/Scripts/python.exe"]
        } else {
            &[
                ".venv/bin/python3",
                ".venv/bin/python",
                "venv/bin/python3",
                "venv/bin/python",
            ]
        };

        for root in roots {
            for rel in venv_rels {
                let cand = root.join(rel);
                if cand.is_file() {
                    return Ok(cand);
                }
            }
        }

        // Fall back to PATH lookup for python3 / python
        let path_names: &[&str] = if cfg!(windows) {
            &["python.exe", "python3.exe"]
        } else {
            &["python3", "python"]
        };
        if let Some(path_var) = env::var_os("PATH") {
            for dir in env::split_paths(&path_var) {
                for name in path_names {
                    let cand = dir.join(name);
                    if cand.is_file() {
                        return Ok(cand);
                    }
                }
            }
        }

        anyhow::bail!("Could not resolve a valid Python interpreter (.venv or PATH)")
    }
}

/// Compute the default platform-specific local IPC endpoint.
pub fn default_ipc_endpoint() -> String {
    if let Ok(ep) = env::var("GLIDE_IPC_ENDPOINT") {
        if !ep.trim().is_empty() {
            return ep.trim().to_string();
        }
    }
    #[cfg(windows)]
    {
        let user = env::var("USERNAME").unwrap_or_else(|_| "user".to_string());
        format!(r"\\.\pipe\gestureflow-input-{}", user)
    }
    #[cfg(not(windows))]
    {
        let uid = unsafe { libc_geteuid() };
        if let Ok(xdg) = env::var("XDG_RUNTIME_DIR") {
            let p = PathBuf::from(&xdg)
                .join("glide")
                .join("gestureflow-input.sock");
            if p.parent().map(|d| d.is_dir()).unwrap_or(false) {
                return p.to_string_lossy().into_owned();
            }
        }
        format!("/tmp/glide-runtime-{}/gestureflow-input.sock", uid)
    }
}

#[cfg(not(windows))]
unsafe fn libc_geteuid() -> u32 {
    extern "C" {
        fn geteuid() -> u32;
    }
    geteuid()
}

// ─────────────────────────────────────────────────────────────────────────────
// Child Process Wrapper with Guaranteed Cleanup on Failure or Drop (§13B, §13C)
// ─────────────────────────────────────────────────────────────────────────────

pub struct ManagedChild {
    name: String,
    child: Option<Child>,
}

impl ManagedChild {
    pub fn new(name: impl Into<String>, child: Child) -> Self {
        Self {
            name: name.into(),
            child: Some(child),
        }
    }

    pub fn id(&self) -> Option<u32> {
        self.child.as_ref().map(|c| c.id())
    }

    /// Returns true if the child process is still running.
    pub fn is_alive(&mut self) -> bool {
        if let Some(ref mut c) = self.child {
            match c.try_wait() {
                Ok(None) => true,
                Ok(Some(_)) | Err(_) => false,
            }
        } else {
            false
        }
    }

    /// Attempt graceful termination first, then forced kill after `grace_timeout`,
    /// always reaping (`wait()`) the process so no zombie/orphan remains.
    pub fn terminate_and_reap(&mut self, grace_timeout: Duration) {
        let Some(mut child) = self.child.take() else {
            return;
        };

        // Check if already exited
        if let Ok(Some(_status)) = child.try_wait() {
            return;
        }

        // 1. Send graceful termination signal on Unix (SIGTERM) or close stdin
        drop(child.stdin.take());
        #[cfg(unix)]
        {
            extern "C" {
                fn kill(pid: i32, sig: i32) -> i32;
            }
            const SIGTERM: i32 = 15;
            unsafe {
                let _ = kill(child.id() as i32, SIGTERM);
            }
        }

        // 2. Poll for graceful exit within grace_timeout
        let deadline = Instant::now() + grace_timeout;
        while Instant::now() < deadline {
            match child.try_wait() {
                Ok(Some(_)) => return,
                Ok(None) => thread::sleep(Duration::from_millis(20)),
                Err(_) => break,
            }
        }

        // 3. Bounded forced termination as last resort + mandatory reap
        warn!(
            "Process '{}' (pid={}) did not exit within {:?}; forcing termination.",
            self.name,
            child.id(),
            grace_timeout
        );
        let _ = child.kill();
        let _ = child.wait();
    }
}

impl Drop for ManagedChild {
    fn drop(&mut self) {
        self.terminate_and_reap(Duration::from_millis(250));
    }
}

// ─────────────────────────────────────────────────────────────────────────────
// Bounded Cross-Platform IPC Readiness Probe & Direct Control (§13D & Phase 2.2 §5)
// ─────────────────────────────────────────────────────────────────────────────

#[derive(Debug, Clone)]
pub struct EngineProbeResult {
    pub backend_name: String,
    pub backend_ready: bool,
    pub session_state: String,
    pub capabilities: Value,
    pub error: String,
}

#[cfg(windows)]
mod win_pipe_io {
    use anyhow::{Context, Result};
    use std::ffi::c_void;
    use std::ffi::OsStr;
    use std::fs::{File, OpenOptions};
    use std::os::windows::ffi::OsStrExt;
    use std::os::windows::fs::OpenOptionsExt;
    use std::os::windows::io::AsRawHandle;
    use std::thread;
    use std::time::{Duration, Instant};

    const FILE_FLAG_OVERLAPPED: u32 = 0x4000_0000;
    const ERROR_FILE_NOT_FOUND: u32 = 2;
    const ERROR_PIPE_BUSY: u32 = 231;
    const ERROR_IO_PENDING: u32 = 997;
    const ERROR_SEM_TIMEOUT: u32 = 121;
    const WAIT_OBJECT_0: u32 = 0;
    const WAIT_TIMEOUT: u32 = 0x0000_0102;
    const WAIT_FAILED: u32 = 0xFFFF_FFFF;

    type Handle = *mut c_void;

    // Layout-compatible with Win32 OVERLAPPED. The offset union is unused for
    // named pipes and remains zeroed; hEvent owns the completion notification.
    #[repr(C)]
    struct Overlapped {
        internal: usize,
        internal_high: usize,
        offset: u32,
        offset_high: u32,
        h_event: Handle,
    }

    #[link(name = "kernel32")]
    extern "system" {
        fn WaitNamedPipeW(name: *const u16, timeout_ms: u32) -> i32;
        fn CreateEventW(
            attributes: *mut c_void,
            manual_reset: i32,
            initial_state: i32,
            name: *const u16,
        ) -> Handle;
        fn ReadFile(
            file: Handle,
            buffer: *mut c_void,
            bytes_to_read: u32,
            bytes_read: *mut u32,
            overlapped: *mut Overlapped,
        ) -> i32;
        fn WriteFile(
            file: Handle,
            buffer: *const c_void,
            bytes_to_write: u32,
            bytes_written: *mut u32,
            overlapped: *mut Overlapped,
        ) -> i32;
        fn GetOverlappedResult(
            file: Handle,
            overlapped: *mut Overlapped,
            bytes_transferred: *mut u32,
            wait: i32,
        ) -> i32;
        fn WaitForSingleObject(handle: Handle, milliseconds: u32) -> u32;
        fn CancelIoEx(file: Handle, overlapped: *mut Overlapped) -> i32;
        fn CloseHandle(handle: Handle) -> i32;
        fn GetLastError() -> u32;
    }

    fn remaining_ms(deadline: Instant) -> Option<u32> {
        let remaining = deadline.saturating_duration_since(Instant::now());
        if remaining.is_zero() {
            return None;
        }
        Some(remaining.as_millis().max(1).min((u32::MAX - 1) as u128) as u32)
    }

    /// Open the current user's local named pipe without an unbounded blocking
    /// open call. WaitNamedPipeW supplies the bounded availability wait; the
    /// resulting handle is opened for overlapped I/O.
    pub fn open_pipe_bounded(endpoint: &str, timeout: Duration) -> Result<File> {
        let deadline = Instant::now() + timeout;
        let wide: Vec<u16> = OsStr::new(endpoint).encode_wide().chain(Some(0)).collect();

        loop {
            let Some(wait_ms) = remaining_ms(deadline) else {
                anyhow::bail!(
                    "Timed out after {:?} waiting for Windows named pipe {}",
                    timeout,
                    endpoint
                );
            };

            let available = unsafe { WaitNamedPipeW(wide.as_ptr(), wait_ms) };
            if available == 0 {
                let error = unsafe { GetLastError() };
                if error == ERROR_SEM_TIMEOUT || error == ERROR_FILE_NOT_FOUND {
                    if remaining_ms(deadline).is_none() {
                        anyhow::bail!(
                            "Timed out after {:?} waiting for Windows named pipe {}",
                            timeout,
                            endpoint
                        );
                    }
                    thread::sleep(Duration::from_millis(2));
                    continue;
                }
                anyhow::bail!(
                    "WaitNamedPipeW failed for {} (Win32 error {})",
                    endpoint,
                    error
                );
            }

            let mut options = OpenOptions::new();
            options
                .read(true)
                .write(true)
                .custom_flags(FILE_FLAG_OVERLAPPED);
            match options.open(endpoint) {
                Ok(file) => return Ok(file),
                Err(error)
                    if error.raw_os_error().map(|code| code as u32) == Some(ERROR_PIPE_BUSY)
                        || error.raw_os_error().map(|code| code as u32)
                            == Some(ERROR_FILE_NOT_FOUND) =>
                {
                    // Another local client may have claimed the instance between
                    // WaitNamedPipeW and CreateFileW. Retry only until the deadline.
                    continue;
                }
                Err(error) => {
                    return Err(error).with_context(|| {
                        format!("Failed to open Windows named pipe {}", endpoint)
                    });
                }
            }
        }
    }

    /// Complete one overlapped operation, cancelling it if its deadline expires.
    /// CancelIoEx is followed by a blocking GetOverlappedResult solely to drain
    /// the cancelled operation before its OVERLAPPED/event storage is released.
    fn finish_overlapped(
        file: Handle,
        overlapped: &mut Overlapped,
        pending: bool,
        deadline: Instant,
        operation: &str,
    ) -> Result<usize> {
        if pending {
            let Some(wait_ms) = remaining_ms(deadline) else {
                unsafe {
                    CancelIoEx(file, overlapped);
                    let mut ignored = 0u32;
                    GetOverlappedResult(file, overlapped, &mut ignored, 1);
                }
                anyhow::bail!("Timed out during Windows named-pipe {}", operation);
            };

            let wait_result = unsafe { WaitForSingleObject(overlapped.h_event, wait_ms) };
            if wait_result != WAIT_OBJECT_0 {
                let wait_error = if wait_result == WAIT_FAILED {
                    unsafe { GetLastError() }
                } else {
                    0
                };
                unsafe {
                    CancelIoEx(file, overlapped);
                    let mut ignored = 0u32;
                    GetOverlappedResult(file, overlapped, &mut ignored, 1);
                }
                if wait_result == WAIT_TIMEOUT {
                    anyhow::bail!("Timed out during Windows named-pipe {}", operation);
                }
                anyhow::bail!(
                    "WaitForSingleObject failed during named-pipe {} (Win32 error {})",
                    operation,
                    wait_error
                );
            }
        }

        let mut transferred = 0u32;
        let ok = unsafe { GetOverlappedResult(file, overlapped, &mut transferred, 0) };
        if ok == 0 {
            let error = unsafe { GetLastError() };
            anyhow::bail!(
                "Windows named-pipe {} failed (Win32 error {})",
                operation,
                error
            );
        }
        Ok(transferred as usize)
    }

    fn overlapped_read(pipe: &File, buffer: &mut [u8], deadline: Instant) -> Result<usize> {
        if buffer.is_empty() {
            return Ok(0);
        }
        let file = pipe.as_raw_handle() as Handle;
        let event = unsafe { CreateEventW(std::ptr::null_mut(), 1, 0, std::ptr::null()) };
        if event.is_null() {
            let error = unsafe { GetLastError() };
            anyhow::bail!(
                "CreateEventW failed for named-pipe read (Win32 error {})",
                error
            );
        }

        let mut overlapped = Overlapped {
            internal: 0,
            internal_high: 0,
            offset: 0,
            offset_high: 0,
            h_event: event,
        };
        let ok = unsafe {
            ReadFile(
                file,
                buffer.as_mut_ptr() as *mut c_void,
                buffer.len().min(u32::MAX as usize) as u32,
                std::ptr::null_mut(),
                &mut overlapped,
            )
        };
        let (pending, immediate_error) = if ok != 0 {
            (false, 0)
        } else {
            let error = unsafe { GetLastError() };
            (error == ERROR_IO_PENDING, error)
        };

        let result = if !pending && ok == 0 {
            Err(anyhow::anyhow!(
                "ReadFile failed on Windows named pipe (Win32 error {})",
                immediate_error
            ))
        } else {
            finish_overlapped(file, &mut overlapped, pending, deadline, "read")
        };
        unsafe {
            CloseHandle(event);
        }
        result
    }

    fn overlapped_write(pipe: &File, buffer: &[u8], deadline: Instant) -> Result<usize> {
        if buffer.is_empty() {
            return Ok(0);
        }
        let file = pipe.as_raw_handle() as Handle;
        let event = unsafe { CreateEventW(std::ptr::null_mut(), 1, 0, std::ptr::null()) };
        if event.is_null() {
            let error = unsafe { GetLastError() };
            anyhow::bail!(
                "CreateEventW failed for named-pipe write (Win32 error {})",
                error
            );
        }

        let mut overlapped = Overlapped {
            internal: 0,
            internal_high: 0,
            offset: 0,
            offset_high: 0,
            h_event: event,
        };
        let ok = unsafe {
            WriteFile(
                file,
                buffer.as_ptr() as *const c_void,
                buffer.len().min(u32::MAX as usize) as u32,
                std::ptr::null_mut(),
                &mut overlapped,
            )
        };
        let (pending, immediate_error) = if ok != 0 {
            (false, 0)
        } else {
            let error = unsafe { GetLastError() };
            (error == ERROR_IO_PENDING, error)
        };

        let result = if !pending && ok == 0 {
            Err(anyhow::anyhow!(
                "WriteFile failed on Windows named pipe (Win32 error {})",
                immediate_error
            ))
        } else {
            finish_overlapped(file, &mut overlapped, pending, deadline, "write")
        };
        unsafe {
            CloseHandle(event);
        }
        result
    }

    pub fn write_all_bounded(pipe: &mut File, data: &[u8], deadline: Instant) -> Result<()> {
        let mut offset = 0usize;
        while offset < data.len() {
            if remaining_ms(deadline).is_none() {
                anyhow::bail!("Timed out writing to Windows named pipe");
            }
            let end = (offset + 65536).min(data.len());
            let written = overlapped_write(pipe, &data[offset..end], deadline)?;
            if written == 0 {
                anyhow::bail!("Zero-byte write to Windows named pipe");
            }
            offset += written;
        }
        // WriteFile completion means the bytes have been handed to the pipe;
        // FlushFileBuffers is deliberately avoided because it can wait for the
        // peer to consume the entire pipe buffer and defeat the operation deadline.
        Ok(())
    }

    /// Read a newline-terminated UTF-8 frame using cancellable overlapped reads.
    pub fn read_line_bounded(
        pipe: &mut File,
        acc: &mut Vec<u8>,
        deadline: Instant,
    ) -> Result<String> {
        const MAX_FRAME_BYTES: usize = 16384;
        loop {
            if let Some(pos) = acc.iter().position(|&byte| byte == b'\n') {
                if pos > MAX_FRAME_BYTES {
                    anyhow::bail!("Windows named-pipe response exceeded maximum frame size");
                }
                let mut line_bytes: Vec<u8> = acc.drain(..=pos).collect();
                while matches!(line_bytes.last(), Some(b'\n' | b'\r')) {
                    line_bytes.pop();
                }
                return String::from_utf8(line_bytes)
                    .context("Invalid UTF-8 in Windows named-pipe response");
            }

            if acc.len() > MAX_FRAME_BYTES {
                anyhow::bail!("Windows named-pipe response exceeded maximum frame size");
            }
            if remaining_ms(deadline).is_none() {
                anyhow::bail!(
                    "Timed out waiting for newline-terminated response on Windows named pipe"
                );
            }

            let mut buffer = [0u8; 4096];
            let count = overlapped_read(pipe, &mut buffer, deadline)?;
            if count == 0 {
                anyhow::bail!("EOF on Windows named pipe before newline");
            }
            acc.extend_from_slice(&buffer[..count]);
        }
    }
}
/// Perform a real IPC protocol handshake (`session.hello` -> `session.ready`) against
/// the local IPC endpoint to verify the C++ engine is responsive and initialized.
pub fn probe_engine_ipc(endpoint: &str, timeout: Duration) -> Result<EngineProbeResult> {
    let deadline = Instant::now() + timeout;
    let mut last_err = anyhow::anyhow!("Timed out connecting to IPC endpoint {}", endpoint);

    while Instant::now() < deadline {
        let remaining = deadline.saturating_duration_since(Instant::now());
        let attempt_timeout = remaining.min(Duration::from_millis(400));
        if attempt_timeout.is_zero() {
            break;
        }
        match try_single_ipc_probe_with_timeout(endpoint, attempt_timeout) {
            Ok(res) => return Ok(res),
            Err(e) => {
                last_err = e;
                thread::sleep(Duration::from_millis(35));
            }
        }
    }
    Err(last_err)
}

#[cfg(unix)]
fn connect_unix_stream_bounded(
    endpoint: &str,
    deadline: Instant,
) -> Result<std::os::unix::net::UnixStream> {
    use std::os::unix::io::{AsRawFd, FromRawFd};
    use std::os::unix::net::UnixStream;

    let path = std::ffi::CString::new(endpoint)
        .context("Unix IPC endpoint contains an embedded NUL byte")?;
    let path_bytes = path.as_bytes();
    let mut address: libc::sockaddr_un = unsafe { std::mem::zeroed() };
    if path_bytes.len() + 1 > address.sun_path.len() {
        anyhow::bail!(
            "Unix IPC endpoint path is too long ({} bytes; maximum {})",
            path_bytes.len(),
            address.sun_path.len() - 1
        );
    }
    address.sun_family = libc::AF_UNIX as libc::sa_family_t;
    for (index, byte) in path_bytes.iter().enumerate() {
        address.sun_path[index] = *byte as libc::c_char;
    }
    address.sun_path[path_bytes.len()] = 0;

    #[cfg(target_os = "macos")]
    let address_len = {
        let len = 1 + std::mem::size_of::<libc::sa_family_t>() + path_bytes.len() + 1;
        address.sun_len = len as u8;
        len as libc::socklen_t
    };
    #[cfg(not(target_os = "macos"))]
    let address_len =
        { (std::mem::size_of::<libc::sa_family_t>() + path_bytes.len() + 1) as libc::socklen_t };

    let fd = unsafe { libc::socket(libc::AF_UNIX, libc::SOCK_STREAM, 0) };
    if fd < 0 {
        return Err(std::io::Error::last_os_error())
            .context("Failed to create Unix IPC client socket");
    }

    let stream = unsafe { UnixStream::from_raw_fd(fd) };
    let raw_fd = stream.as_raw_fd();
    let old_flags = unsafe { libc::fcntl(raw_fd, libc::F_GETFL) };
    if old_flags < 0
        || unsafe { libc::fcntl(raw_fd, libc::F_SETFL, old_flags | libc::O_NONBLOCK) } < 0
    {
        return Err(std::io::Error::last_os_error())
            .context("Failed to configure nonblocking Unix IPC socket");
    }
    let _ = unsafe { libc::fcntl(raw_fd, libc::F_SETFD, libc::FD_CLOEXEC) };

    let connect_result = unsafe {
        libc::connect(
            raw_fd,
            &address as *const libc::sockaddr_un as *const libc::sockaddr,
            address_len,
        )
    };
    if connect_result < 0 {
        let error = std::io::Error::last_os_error();
        let code = error.raw_os_error().unwrap_or(0);
        if code != libc::EINPROGRESS
            && code != libc::EALREADY
            && code != libc::EINTR
            && code != libc::EWOULDBLOCK
        {
            return Err(error)
                .with_context(|| format!("Failed to connect to Unix IPC endpoint {}", endpoint));
        }

        loop {
            let remaining = deadline.saturating_duration_since(Instant::now());
            if remaining.is_zero() {
                anyhow::bail!("Timed out connecting to Unix IPC endpoint {}", endpoint);
            }
            let timeout_ms = remaining.as_millis().max(1).min(i32::MAX as u128) as i32;
            let mut poll_fd = libc::pollfd {
                fd: raw_fd,
                events: libc::POLLOUT,
                revents: 0,
            };
            let ready = unsafe { libc::poll(&mut poll_fd, 1, timeout_ms) };
            if ready == 0 {
                anyhow::bail!("Timed out connecting to Unix IPC endpoint {}", endpoint);
            }
            if ready < 0 {
                let poll_error = std::io::Error::last_os_error();
                if poll_error.kind() == std::io::ErrorKind::Interrupted {
                    continue;
                }
                return Err(poll_error).context("poll() failed during Unix IPC connect");
            }

            let mut socket_error: libc::c_int = 0;
            let mut error_len = std::mem::size_of::<libc::c_int>() as libc::socklen_t;
            let getsockopt_result = unsafe {
                libc::getsockopt(
                    raw_fd,
                    libc::SOL_SOCKET,
                    libc::SO_ERROR,
                    &mut socket_error as *mut _ as *mut libc::c_void,
                    &mut error_len,
                )
            };
            if getsockopt_result < 0 {
                return Err(std::io::Error::last_os_error())
                    .context("getsockopt(SO_ERROR) failed during Unix IPC connect");
            }
            if socket_error != 0 {
                return Err(std::io::Error::from_raw_os_error(socket_error))
                    .with_context(|| format!("Unix IPC connect failed for {}", endpoint));
            }
            break;
        }
    }

    stream
        .set_nonblocking(false)
        .context("Failed to restore blocking mode on connected Unix IPC socket")?;
    Ok(stream)
}

/// Send a single supervisor-level control command (`input.release_all` or `session.shutdown`)
/// directly to the C++ engine when no worker session is active, with a default 500ms timeout.
pub fn send_engine_control_command(endpoint: &str, cmd_type: &str) -> Result<Value> {
    send_engine_control_command_with_timeout(endpoint, cmd_type, Duration::from_millis(500))
}

const MAX_UNIX_IPC_FRAME_BYTES: usize = 16 * 1024;

/// Read one newline-terminated UTF-8 IPC frame without allowing an untrusted
/// peer to grow the buffer indefinitely. The socket's read timeout supplies
/// the time bound; this helper supplies the independent size bound.
fn read_line_bounded<R: std::io::BufRead>(reader: &mut R) -> Result<String> {
    let mut frame = Vec::with_capacity(1024);
    loop {
        let available = reader
            .fill_buf()
            .context("Failed reading IPC response frame")?;
        if available.is_empty() {
            anyhow::bail!("EOF before newline-terminated IPC response frame");
        }
        let newline = available.iter().position(|byte| *byte == b'\n');
        let count = newline.map_or(available.len(), |index| index + 1);
        if frame.len() + count > MAX_UNIX_IPC_FRAME_BYTES + 1 {
            anyhow::bail!("Unix IPC response exceeded maximum frame size");
        }
        frame.extend_from_slice(&available[..count]);
        reader.consume(count);
        if newline.is_some() {
            frame.pop();
            if frame.last() == Some(&b'\r') {
                frame.pop();
            }
            return String::from_utf8(frame).context("Invalid UTF-8 in Unix IPC response");
        }
    }
}

/// Verify the common outer envelope before interpreting a response payload.
fn validate_response_envelope<'a>(
    response: &'a Value,
    expected_session_id: &str,
    expected_sequence: i64,
) -> Result<&'a Value> {
    if response.get("protocol_version").and_then(Value::as_i64) != Some(1) {
        anyhow::bail!("IPC response has an unsupported or missing protocol_version");
    }
    if response.get("session_id").and_then(Value::as_str) != Some(expected_session_id) {
        anyhow::bail!("IPC response session_id does not match the active request");
    }
    if response.get("sequence").and_then(Value::as_i64) != Some(expected_sequence) {
        anyhow::bail!("IPC response sequence does not match the active request");
    }
    let payload = response
        .get("payload")
        .context("IPC response is missing payload")?;
    if !payload.is_object() {
        anyhow::bail!("IPC response payload must be a JSON object");
    }
    Ok(payload)
}

/// Require a fully correlated session.ready response, not merely a matching type.
fn validate_session_ready(
    response: &Value,
    expected_session_id: &str,
    expected_sequence: i64,
) -> Result<()> {
    let payload = validate_response_envelope(response, expected_session_id, expected_sequence)?;
    if response.get("type").and_then(Value::as_str) != Some("session.ready") {
        anyhow::bail!(
            "Expected session.ready from engine, got '{}'",
            response.get("type").and_then(Value::as_str).unwrap_or("")
        );
    }
    if payload.get("protocol_version").and_then(Value::as_i64) != Some(1)
        || payload.get("session_id").and_then(Value::as_str) != Some(expected_session_id)
    {
        anyhow::bail!("session.ready payload is not correlated with the active session");
    }
    if payload.get("ok").and_then(Value::as_bool) != Some(true)
        || payload.get("status").and_then(Value::as_str) != Some("SUCCESS")
    {
        anyhow::bail!(
            "Engine did not accept IPC session handshake: {}",
            payload
                .get("error")
                .and_then(Value::as_str)
                .unwrap_or("no error detail")
        );
    }
    Ok(())
}

/// Require a correlated positive native acknowledgement for a supervisor command.
fn validate_engine_control_ack(
    response: Value,
    expected_session_id: &str,
    expected_sequence: i64,
    expected_request_type: &str,
) -> Result<Value> {
    let payload = validate_response_envelope(&response, expected_session_id, expected_sequence)?;
    let response_type = response.get("type").and_then(Value::as_str).unwrap_or("");
    if response_type != "ack" && response_type != "error" {
        anyhow::bail!("Unexpected IPC control response type '{}'", response_type);
    }
    if payload.get("request_type").and_then(Value::as_str) != Some(expected_request_type) {
        anyhow::bail!("IPC ACK request_type does not match the issued control command");
    }
    let status = payload.get("status").and_then(Value::as_str).unwrap_or("");
    let ok = payload.get("ok").and_then(Value::as_bool).unwrap_or(false);
    if response_type != "ack" || !ok || status != "SUCCESS" {
        anyhow::bail!(
            "Native engine rejected supervisor control command (status={}, error={})",
            if status.is_empty() { "UNKNOWN" } else { status },
            payload
                .get("error")
                .and_then(Value::as_str)
                .unwrap_or("no error detail")
        );
    }
    Ok(response)
}

/// Send a single supervisor-level control command with an explicit bounded timeout
/// across connect, handshake, command write, and response read (Phase 2.2 §5).
pub fn send_engine_control_command_with_timeout(
    endpoint: &str,
    cmd_type: &str,
    timeout: Duration,
) -> Result<Value> {
    let deadline = Instant::now() + timeout;
    let session_id = generate_unique_session_id("rust-supervisor");
    let hello = json!({
        "protocol_version": 1,
        "session_id": session_id,
        "sequence": 1,
        "type": "session.hello",
        "payload": {
            "client": "rust-daemon-supervisor",
            "protocol_version": 1
        }
    });
    let cmd = json!({
        "protocol_version": 1,
        "session_id": session_id,
        "sequence": 2,
        "type": cmd_type,
        "payload": {}
    });

    #[cfg(unix)]
    {
        let mut stream = connect_unix_stream_bounded(endpoint, deadline)?;
        let rem = deadline.saturating_duration_since(Instant::now());
        if rem.is_zero() {
            anyhow::bail!("Timed out before Unix IPC handshake I/O");
        }
        stream
            .set_read_timeout(Some(rem))
            .context("Failed to apply Unix IPC handshake read timeout")?;
        stream
            .set_write_timeout(Some(rem))
            .context("Failed to apply Unix IPC handshake write timeout")?;

        writeln!(stream, "{}", hello)?;
        stream.flush()?;

        let mut reader = BufReader::new(stream.try_clone()?);
        let ready_line =
            read_line_bounded(&mut reader).context("Timed out or failed reading session.ready")?;
        let ready_val: Value = serde_json::from_str(&ready_line)?;
        if ready_val.get("type").and_then(|v| v.as_str()) == Some("session.reject") {
            anyhow::bail!("Engine already has an active worker session");
        }
        validate_session_ready(&ready_val, &session_id, 1)?;

        let write_rem = deadline.saturating_duration_since(Instant::now());
        if write_rem.is_zero() {
            anyhow::bail!("Timed out before Unix IPC control command write");
        }
        stream
            .set_write_timeout(Some(write_rem))
            .context("Failed to apply Unix IPC command write timeout")?;
        writeln!(stream, "{}", cmd)?;
        stream.flush()?;

        let rem_loop = deadline.saturating_duration_since(Instant::now());
        if rem_loop.is_zero() {
            anyhow::bail!("Timed out waiting for control command response");
        }
        stream
            .set_read_timeout(Some(rem_loop))
            .context("Failed to apply Unix IPC response read timeout")?;
        let response_line = read_line_bounded(&mut reader)?;
        let response: Value = serde_json::from_str(&response_line)?;
        validate_engine_control_ack(response, &session_id, 2, cmd_type)
    }

    #[cfg(windows)]
    {
        let open_budget = deadline
            .saturating_duration_since(Instant::now())
            .max(Duration::from_millis(20));
        let mut pipe = win_pipe_io::open_pipe_bounded(endpoint, open_budget)?;
        let mut acc = Vec::with_capacity(1024);

        let hello_bytes = format!("{}\n", hello).into_bytes();
        win_pipe_io::write_all_bounded(&mut pipe, &hello_bytes, deadline)?;

        let ready_line = win_pipe_io::read_line_bounded(&mut pipe, &mut acc, deadline)?;
        let ready_val: Value = serde_json::from_str(ready_line.trim())?;
        if ready_val.get("type").and_then(|v| v.as_str()) == Some("session.reject") {
            anyhow::bail!("Engine already has an active worker session");
        }
        validate_session_ready(&ready_val, &session_id, 1)?;

        let cmd_bytes = format!("{}\n", cmd).into_bytes();
        win_pipe_io::write_all_bounded(&mut pipe, &cmd_bytes, deadline)?;

        loop {
            let resp_line = win_pipe_io::read_line_bounded(&mut pipe, &mut acc, deadline)?;
            let response: Value = serde_json::from_str(resp_line.trim())?;
            return validate_engine_control_ack(response, &session_id, 2, cmd_type);
        }
    }
}

fn try_single_ipc_probe_with_timeout(
    endpoint: &str,
    timeout: Duration,
) -> Result<EngineProbeResult> {
    let deadline = Instant::now() + timeout;
    let session_id = generate_unique_session_id("rust-probe");
    let hello = json!({
        "protocol_version": 1,
        "session_id": session_id,
        "sequence": 1,
        "type": "session.hello",
        "payload": {
            "client": "rust-readiness-probe",
            "protocol_version": 1
        }
    });

    #[cfg(unix)]
    let line = {
        let mut stream = connect_unix_stream_bounded(endpoint, deadline)?;
        let rem = deadline.saturating_duration_since(Instant::now());
        if rem.is_zero() {
            anyhow::bail!("Timed out before Unix IPC handshake I/O");
        }
        stream
            .set_read_timeout(Some(rem))
            .context("Failed to apply Unix IPC probe read timeout")?;
        stream
            .set_write_timeout(Some(rem))
            .context("Failed to apply Unix IPC probe write timeout")?;
        writeln!(stream, "{}", hello)?;
        stream.flush()?;
        let mut reader = BufReader::new(stream);
        read_line_bounded(&mut reader)?
    };

    #[cfg(windows)]
    let line = {
        let open_budget = deadline
            .saturating_duration_since(Instant::now())
            .max(Duration::from_millis(20));
        let mut pipe = win_pipe_io::open_pipe_bounded(endpoint, open_budget)?;
        let mut acc = Vec::with_capacity(1024);
        let hello_bytes = format!("{}\n", hello).into_bytes();
        win_pipe_io::write_all_bounded(&mut pipe, &hello_bytes, deadline)?;
        win_pipe_io::read_line_bounded(&mut pipe, &mut acc, deadline)?
    };

    if line.trim().is_empty() {
        anyhow::bail!("Empty handshake response from engine");
    }

    let msg: Value =
        serde_json::from_str(line.trim()).context("Invalid JSON in handshake response")?;
    validate_session_ready(&msg, &session_id, 1)?;

    let payload = msg.get("payload").cloned().unwrap_or_else(|| json!({}));
    let backend_name = payload
        .get("backend")
        .and_then(|v| v.as_str())
        .unwrap_or("Unknown")
        .to_string();
    let backend_ready = payload
        .get("backend_ready")
        .and_then(|v| v.as_bool())
        .unwrap_or(false);
    let session_state = payload
        .get("session_state")
        .and_then(|v| v.as_str())
        .unwrap_or("UNKNOWN")
        .to_string();
    let capabilities = payload
        .get("capabilities")
        .cloned()
        .unwrap_or_else(|| json!({}));
    let error = payload
        .get("error")
        .and_then(|v| v.as_str())
        .unwrap_or("")
        .to_string();

    Ok(EngineProbeResult {
        backend_name,
        backend_ready,
        session_state,
        capabilities,
        error,
    })
}

// ─────────────────────────────────────────────────────────────────────────────
// EngineSupervisor (§13A, B, C, D, E & Phase 2.2 §4, §6)
// ─────────────────────────────────────────────────────────────────────────────

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum ShutdownPhase {
    Idle,
    InProgress,
    Completed,
}

pub struct EngineSupervisor {
    paths: RuntimePaths,
    // Serializes child startup/publication against shutdown so a child cannot be
    // spawned successfully after shutdown has already taken its child snapshot.
    lifecycle_lock: Mutex<()>,
    engine_child: Mutex<Option<ManagedChild>>,
    worker_child: Mutex<Option<ManagedChild>>,
    voice_child: Mutex<Option<ManagedChild>>,
    voice_stdin: Arc<Mutex<Option<ChildStdin>>>,
    voice_restart_times: Mutex<VecDeque<Instant>>,
    next_voice_restart_at: Mutex<Option<Instant>>,
    worker_stdin: Arc<Mutex<Option<ChildStdin>>>,
    pending_ctrl_requests: Arc<Mutex<HashMap<String, Sender<WorkerControlOutcome>>>>,
    health: Arc<Mutex<RuntimeHealthSnapshot>>,
    shutdown_state: Mutex<ShutdownPhase>,
    shutdown_cv: Condvar,
    shutdown: ShutdownCoordinator,
    graceful_timeout: Duration,
}

impl EngineSupervisor {
    pub fn new(paths: RuntimePaths, shutdown: ShutdownCoordinator) -> Self {
        let initial_health = RuntimeHealthSnapshot {
            ipc_endpoint: paths.ipc_endpoint.clone(),
            ..RuntimeHealthSnapshot::default()
        };
        Self {
            paths,
            lifecycle_lock: Mutex::new(()),
            engine_child: Mutex::new(None),
            worker_child: Mutex::new(None),
            voice_child: Mutex::new(None),
            voice_stdin: Arc::new(Mutex::new(None)),
            voice_restart_times: Mutex::new(VecDeque::new()),
            next_voice_restart_at: Mutex::new(None),
            worker_stdin: Arc::new(Mutex::new(None)),
            pending_ctrl_requests: Arc::new(Mutex::new(HashMap::new())),
            health: Arc::new(Mutex::new(initial_health)),
            shutdown_state: Mutex::new(ShutdownPhase::Idle),
            shutdown_cv: Condvar::new(),
            shutdown,
            graceful_timeout: Duration::from_millis(1500),
        }
    }

    pub fn with_graceful_timeout(mut self, timeout: Duration) -> Self {
        self.graceful_timeout = timeout;
        self
    }

    pub fn health_snapshot(&self) -> RuntimeHealthSnapshot {
        self.refresh_liveness();
        self.health.lock().unwrap().clone()
    }

    /// Start the C++ native input engine and verify its IPC handshake and backend readiness.
    /// If any check fails, the spawned engine child is immediately terminated and reaped (§13B).
    pub fn start_engine(
        &self,
        startup_timeout: Duration,
        require_backend_ready: bool,
    ) -> Result<EngineProbeResult> {
        let _lifecycle = self.lifecycle_lock.lock().unwrap();
        if self.shutdown.is_triggered() {
            anyhow::bail!("Cannot start C++ engine after application shutdown was triggered");
        }
        if !self.paths.engine_bin.is_file() {
            let msg = format!("Engine binary does not exist: {:?}", self.paths.engine_bin);
            self.set_failed(&msg);
            anyhow::bail!(msg);
        }

        *self.shutdown_state.lock().unwrap() = ShutdownPhase::Idle;
        {
            let mut h = self.health.lock().unwrap();
            h.state = SupervisorState::StartingEngine;
            h.last_error.clear();
        }

        let child = Command::new(&self.paths.engine_bin)
            .arg("--endpoint")
            .arg(&self.paths.ipc_endpoint)
            .current_dir(&self.paths.workspace_root)
            .stdin(Stdio::piped())
            .stdout(Stdio::null())
            .stderr(Stdio::null())
            .spawn()
            .with_context(|| format!("Failed to spawn C++ engine {:?}", self.paths.engine_bin))?;

        let mut managed = ManagedChild::new("gestureflow_core", child);

        let deadline = Instant::now() + startup_timeout;
        let mut probe_res: Option<EngineProbeResult> = None;
        let mut last_probe_err = String::from("IPC endpoint did not become ready");

        while Instant::now() < deadline {
            if self.shutdown.is_triggered() {
                managed.terminate_and_reap(self.graceful_timeout);
                let msg = "C++ engine startup aborted because application shutdown was requested".to_string();
                self.set_failed(&msg);
                anyhow::bail!(msg);
            }
            if !managed.is_alive() {
                managed.terminate_and_reap(Duration::from_millis(100));
                let msg = "C++ engine process exited prematurely during startup".to_string();
                self.set_failed(&msg);
                anyhow::bail!(msg);
            }

            match probe_engine_ipc(&self.paths.ipc_endpoint, Duration::from_millis(120)) {
                Ok(probe) => {
                    probe_res = Some(probe);
                    break;
                }
                Err(e) => {
                    last_probe_err = e.to_string();
                    thread::sleep(Duration::from_millis(40));
                }
            }
        }

        let Some(probe) = probe_res else {
            // Startup failed: terminate and reap the spawned child immediately so no orphan remains (§13B)
            managed.terminate_and_reap(self.graceful_timeout);
            let msg = format!(
                "C++ engine startup timed out after {:?}: {}",
                startup_timeout, last_probe_err
            );
            self.set_failed(&msg);
            anyhow::bail!(msg);
        };

        if require_backend_ready && !probe.backend_ready {
            managed.terminate_and_reap(self.graceful_timeout);
            let msg = format!(
                "C++ engine started but backend '{}' is not ready: {}",
                probe.backend_name, probe.error
            );
            self.set_failed(&msg);
            anyhow::bail!(msg);
        }

        // Give the C++ server a brief moment to close the probe connection before worker connects
        thread::sleep(Duration::from_millis(40));

        {
            let mut h = self.health.lock().unwrap();
            h.engine_alive = true;
            h.engine_ready = true;
            h.backend_name = probe.backend_name.clone();
            h.backend_ready = probe.backend_ready;
            h.capabilities = probe.capabilities.clone();
            h.state = if probe.backend_ready {
                SupervisorState::EngineReady
            } else {
                SupervisorState::Degraded(probe.error.clone())
            };
        }

        *self.engine_child.lock().unwrap() = Some(managed);
        Ok(probe)
    }

    /// Start the Python vision worker AFTER engine readiness and verify that the worker
    /// completes its native IPC session (`GLIDE_WORKER_READY`) and is not in vision-only mode (§13D).
    pub fn start_worker(&self, startup_timeout: Duration, extra_args: &[String]) -> Result<()> {
        let _lifecycle = self.lifecycle_lock.lock().unwrap();
        if self.shutdown.is_triggered() {
            anyhow::bail!("Cannot start Python worker after application shutdown was triggered");
        }
        // Verify engine is alive first
        {
            let mut eng_guard = self.engine_child.lock().unwrap();
            let alive = eng_guard.as_mut().map(|c| c.is_alive()).unwrap_or(false);
            if !alive {
                let msg =
                    "Cannot start Python worker because C++ engine is not running".to_string();
                self.set_failed(&msg);
                anyhow::bail!(msg);
            }
        }

        if !self.paths.python_bin.is_file() {
            let msg = format!("Python interpreter not found: {:?}", self.paths.python_bin);
            self.set_failed(&msg);
            anyhow::bail!(msg);
        }
        if !self.paths.worker_script.is_file() {
            let msg = format!("Worker script not found: {:?}", self.paths.worker_script);
            self.set_failed(&msg);
            anyhow::bail!(msg);
        }

        // Do not reset ShutdownPhase here. start_engine owns the transition to
        // Idle; resetting it during worker startup could resurrect a supervisor
        // that a concurrent shutdown had already completed.
        {
            let mut h = self.health.lock().unwrap();
            h.state = SupervisorState::StartingWorker;
        }

        let mut cmd = Command::new(&self.paths.python_bin);
        cmd.arg("-u")
            .arg(&self.paths.worker_script)
            .arg("--endpoint")
            .arg(&self.paths.ipc_endpoint)
            .args(extra_args)
            // Rust owns the isolated voice process. The vision process only
            // receives forwarded events and sends control requests back to Rust.
            .arg(if env::var("GLIDE_VOICE_ENABLED").map(|v| v == "0" || v.eq_ignore_ascii_case("false")).unwrap_or(false) { "--no-voice" } else { "--voice-supervised-external" })
            .args(if env::var("GLIDE_VOICE_START_MUTED").map(|v| v == "1" || v.eq_ignore_ascii_case("true")).unwrap_or(false) { vec!["--voice-muted"] } else { vec![] })
            .current_dir(&self.paths.workspace_root)
            .env("GLIDE_IPC_ENDPOINT", &self.paths.ipc_endpoint)
            .env("GLIDE_SUPERVISED", "1")
            .env("GLIDE_SUPERVISOR_PID", std::process::id().to_string())
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::piped());

        let mut child = cmd.spawn().with_context(|| {
            format!(
                "Failed to spawn Python worker {:?}",
                self.paths.worker_script
            )
        })?;

        let stdin = child
            .stdin
            .take()
            .context("Failed to capture worker stdin")?;
        let stdout = child
            .stdout
            .take()
            .context("Failed to capture worker stdout")?;
        let stderr = child
            .stderr
            .take()
            .context("Failed to capture worker stderr")?;

        *self.worker_stdin.lock().unwrap() = Some(stdin);
        self.pending_ctrl_requests.lock().unwrap().clear();

        let ready_flag = Arc::new(AtomicBool::new(false));
        let vision_only_flag = Arc::new(AtomicBool::new(false));
        let last_err_line = Arc::new(Mutex::new(String::new()));

        let ready_clone = Arc::clone(&ready_flag);
        let vo_clone = Arc::clone(&vision_only_flag);
        let pending_clone = Arc::clone(&self.pending_ctrl_requests);
        let voice_forward_stdin = Arc::clone(&self.voice_stdin);
        thread::spawn(move || {
            let mut reader = BufReader::new(stdout);
            loop {
                let (frame, oversized) = match read_bounded_protocol_line(&mut reader, 8192) {
                    Ok(Some(frame)) => frame,
                    Ok(None) | Err(_) => break,
                };
                if oversized { continue; }
                let trimmed = String::from_utf8_lossy(&frame);
                let trimmed = trimmed.trim();
                if trimmed.contains("GLIDE_WORKER_READY") {
                    ready_clone.store(true, Ordering::SeqCst);
                } else if trimmed.contains("GLIDE_WORKER_VISION_ONLY") {
                    vo_clone.store(true, Ordering::SeqCst);
                } else if let Some(payload) = trimmed.strip_prefix("GLIDE_VOICE_CTRL_REQUEST ") {
                    // Keyboard/HUD requests originate in the vision process but the
                    // Rust supervisor exclusively owns the voice worker's stdin.
                    if trimmed.as_bytes().len() <= 8192 {
                        if let Ok(value) = serde_json::from_str::<Value>(payload) {
                            let command_type = value.get("command_type").and_then(Value::as_str).unwrap_or("");
                            let allowed = matches!(command_type,
                                "voice.set_mute" | "voice.tts_lockout" | "voice.ping");
                            if value.get("schema_version").and_then(Value::as_u64) == Some(1) && allowed {
                                let line = format!("GLIDE_VOICE_CTRL {}\n", value);
                                if let Ok(mut guard) = voice_forward_stdin.lock() {
                                    if let Some(stdin) = guard.as_mut() {
                                        let _ = stdin.write_all(line.as_bytes()).and_then(|_| stdin.flush());
                                    }
                                }
                            }
                        }
                    }
                } else if let Some(json_part) = trimmed.strip_prefix("GLIDE_CTRL_RESP ") {
                    if let Ok(outcome) =
                        serde_json::from_str::<WorkerControlOutcome>(json_part.trim())
                    {
                        if !outcome.request_id.is_empty() {
                            if let Some(tx) =
                                pending_clone.lock().unwrap().remove(&outcome.request_id)
                            {
                                let _ = tx.send(outcome);
                            }
                        }
                    }
                }
            }
            // Worker stdout closed (worker exited): drop all pending senders so waiting callers wake immediately
            pending_clone.lock().unwrap().clear();
        });

        let err_clone = Arc::clone(&last_err_line);
        thread::spawn(move || {
            let reader = BufReader::new(stderr);
            for line in reader.lines().map_while(Result::ok) {
                if !line.trim().is_empty() {
                    *err_clone.lock().unwrap() = line;
                }
            }
        });

        let mut managed = ManagedChild::new("python_worker", child);
        let deadline = Instant::now() + startup_timeout;

        while Instant::now() < deadline {
            if self.shutdown.is_triggered() {
                *self.worker_stdin.lock().unwrap() = None;
                managed.terminate_and_reap(self.graceful_timeout);
                let msg = "Python worker startup aborted because application shutdown was requested".to_string();
                self.set_failed(&msg);
                anyhow::bail!(msg);
            }
            if vo_clone_check(&vision_only_flag) {
                *self.worker_stdin.lock().unwrap() = None;
                managed.terminate_and_reap(self.graceful_timeout);
                let msg = "Python worker started in vision-only mode; production requires native IPC session".to_string();
                self.set_failed(&msg);
                anyhow::bail!(msg);
            }

            if ready_flag.load(Ordering::SeqCst) {
                let mut h = self.health.lock().unwrap();
                h.worker_alive = true;
                h.worker_ready = true;
                h.vision_only = false;
                h.state = SupervisorState::OperationalPaused;
                *self.worker_child.lock().unwrap() = Some(managed);
                return Ok(());
            }

            if !managed.is_alive() {
                *self.worker_stdin.lock().unwrap() = None;
                managed.terminate_and_reap(Duration::from_millis(100));
                let stderr_msg = last_err_line.lock().unwrap().clone();
                let msg = format!(
                    "Python worker exited before establishing native IPC readiness{}",
                    if stderr_msg.is_empty() {
                        String::new()
                    } else {
                        format!(": {}", stderr_msg)
                    }
                );
                self.set_failed(&msg);
                anyhow::bail!(msg);
            }

            thread::sleep(Duration::from_millis(25));
        }

        *self.worker_stdin.lock().unwrap() = None;
        managed.terminate_and_reap(self.graceful_timeout);
        let msg = format!(
            "Python worker timed out after {:?} waiting for GLIDE_WORKER_READY",
            startup_timeout
        );
        self.set_failed(&msg);
        anyhow::bail!(msg)
    }

    /// Launch the isolated voice worker only after the vision worker has established
    /// its single native IPC session. The voice process never connects to the C++ engine.
    pub fn start_voice_worker(&self) -> Result<()> {
        if env::var("GLIDE_VOICE_ENABLED").map(|v| v == "0" || v.eq_ignore_ascii_case("false")).unwrap_or(false) {
            return Ok(());
        }
        let _lifecycle = self.lifecycle_lock.lock().unwrap();
        if self.shutdown.is_triggered() { anyhow::bail!("Cannot start voice worker during shutdown"); }
        let script = self.paths.voice_worker_script.clone();
        if !script.is_file() {
            let msg = format!("Voice worker script not found: {:?}", script);
            self.health.lock().unwrap().voice_last_error = msg.clone();
            warn!("{}", msg);
            return Ok(()); // Voice is optional; vision remains operational.
        }
        let muted = {
            let mut health = self.health.lock().unwrap();
            if health.voice_fault_latched {
                anyhow::bail!("Voice worker restart circuit breaker is latched");
            }
            // The environment variable is an initial-start default only. Once a
            // worker has been started, the supervisor health snapshot carries the
            // user's authoritative runtime mute choice across crash recovery.
            let runtime_state_exists = health.voice_restart_count > 0
                || health.voice_worker_alive
                || health.voice_worker_ready;
            let muted = if runtime_state_exists {
                health.voice_software_muted
            } else {
                env::var("GLIDE_VOICE_START_MUTED")
                    .map(|v| v == "1" || v.eq_ignore_ascii_case("true") || v.eq_ignore_ascii_case("yes"))
                    .unwrap_or(false)
            };
            health.voice_software_muted = muted;
            health.voice_listening_state = if muted { "MUTED" } else { "INITIALIZING" }.to_string();
            health.voice_last_error.clear();
            muted
        };
        let model = env::var("GLIDE_VOICE_MODEL").unwrap_or_else(|_| "base.en".to_string());
        let compute = env::var("GLIDE_VOICE_COMPUTE_TYPE").unwrap_or_else(|_| "int8".to_string());
        let threads = env::var("GLIDE_VOICE_CPU_THREADS").unwrap_or_else(|_| "4".to_string());
        let mut cmd = Command::new(&self.paths.python_bin);
        let ai_src = script.parent().and_then(Path::parent)
            .map(Path::to_path_buf)
            .unwrap_or_else(|| self.paths.workspace_root.join("ai").join("src"));
        cmd.arg("-u").arg("-m").arg("voice.worker_main").arg("--supervisor-pid").arg(std::process::id().to_string())
            .arg("--model").arg(model).arg("--compute-type").arg(compute).arg("--cpu-threads").arg(threads)
            .current_dir(&ai_src)
            .env("PYTHONPATH", {
                let prior = env::var("PYTHONPATH").unwrap_or_default();
                if prior.is_empty() { ai_src.to_string_lossy().to_string() }
                else { format!("{}{}{}", ai_src.to_string_lossy(), if cfg!(windows) { ";" } else { ":" }, prior) }
            })
            .env("GLIDE_SUPERVISED", "1").env("GLIDE_SUPERVISOR_PID", std::process::id().to_string())
            .stdin(Stdio::piped()).stdout(Stdio::piped()).stderr(Stdio::piped());
        if muted { cmd.arg("--start-muted"); }
        let mut child = cmd.spawn().context("Failed to spawn isolated GLIDE voice worker")?;
        let stdout = child.stdout.take().context("Voice worker stdout unavailable")?;
        let stderr = child.stderr.take().context("Voice worker stderr unavailable")?;
        let voice_health = Arc::clone(&self.health);
        let forward = Arc::clone(&self.worker_stdin);
        thread::spawn(move || {
            let mut reader = BufReader::new(stdout);
            let mut last_sequence = 0u64;
            loop {
                let (frame, oversized) = match read_bounded_protocol_line(&mut reader, 8192) {
                    Ok(Some(frame)) => frame,
                    Ok(None) | Err(_) => break,
                };
                if oversized { continue; }
                let line = String::from_utf8_lossy(&frame);
                let line = line.trim();
                let Some(payload) = line.strip_prefix("GLIDE_VOICE_EVENT ") else { continue; };
                let Ok(event) = serde_json::from_str::<Value>(payload) else { continue; };
                if event.get("schema_version").and_then(Value::as_u64) != Some(1) { continue; }
                let event_type = event.get("event_type").and_then(Value::as_str).unwrap_or("");
                let allowed_event = matches!(event_type,
                    "voice.worker_ready" | "voice.health" | "voice.listening_state" |
                    "voice.mute_state" | "voice.speech_start" | "voice.speech_end" |
                    "voice.transcript" | "voice.recognition_error" |
                    "voice.audio_device_failure" | "voice.worker_shutdown");
                let sequence = event.get("sequence").and_then(Value::as_u64).unwrap_or(0);
                if !allowed_event || sequence == 0 || sequence <= last_sequence { continue; }
                last_sequence = sequence;
                if let Ok(mut h) = voice_health.lock() {
                    h.voice_worker_alive = event_type != "voice.worker_shutdown";
                    match event_type {
                        "voice.worker_ready" => h.voice_worker_ready = true,
                        "voice.worker_shutdown" => h.voice_worker_ready = false,
                        "voice.transcript" => h.voice_last_transcript = event.get("transcript_normalized").and_then(Value::as_str).unwrap_or("").to_string(),
                        "voice.audio_device_failure" | "voice.recognition_error" => {
                            h.voice_last_error = event.get("error_message").and_then(Value::as_str).unwrap_or("").to_string();
                        }
                        _ => {}
                    }
                    h.voice_listening_state = event.get("listening_state").and_then(Value::as_str).unwrap_or("INITIALIZING").to_string();
                    h.voice_software_muted = event.get("software_muted").and_then(Value::as_bool).unwrap_or(false);
                    h.voice_hardware_mute = event.get("hardware_mute").and_then(Value::as_str).unwrap_or("UNKNOWN").to_string();
                }
                if let Ok(mut guard) = forward.lock() {
                    if let Some(ref mut stdin) = *guard {
                        let _ = stdin.write_all(line.as_bytes()).and_then(|_| stdin.write_all(b"\n")).and_then(|_| stdin.flush());
                    }
                }
            }
            if let Ok(mut h) = voice_health.lock() {
                h.voice_worker_alive = false;
                h.voice_worker_ready = false;
                if h.voice_last_error.is_empty() { h.voice_last_error = "Voice worker output closed".to_string(); }
            }
        });
        thread::spawn(move || {
            for line in BufReader::new(stderr).lines().map_while(Result::ok) {
                if !line.trim().is_empty() { warn!("[voice-worker] {}", line); }
            }
        });
        let stdin = child.stdin.take().context("Voice worker stdin unavailable")?;
        *self.voice_stdin.lock().unwrap() = Some(stdin);
        *self.voice_child.lock().unwrap() = Some(ManagedChild::new("voice_worker", child));
        self.health.lock().unwrap().voice_worker_alive = true;
        Ok(())
    }

    /// Schedule a non-blocking voice restart. The supervisor's regular liveness
    /// poll performs the spawn when the deadline expires, so voice recovery never
    /// sleeps on the engine/vision monitoring thread.
    fn restart_voice_worker(&self) -> Result<()> {
        let delays = [250u64, 750, 1500];
        let limit = env::var("GLIDE_VOICE_MAX_RESTARTS").ok()
            .and_then(|v| v.parse::<usize>().ok()).unwrap_or(3).clamp(1, 3);
        let now = Instant::now();
        let mut times = self.voice_restart_times.lock().unwrap();
        while times.front().map(|t| now.duration_since(*t) > Duration::from_secs(60)).unwrap_or(false) {
            times.pop_front();
        }
        if times.len() >= limit {
            let mut h = self.health.lock().unwrap();
            h.voice_worker_alive = false;
            h.voice_worker_ready = false;
            h.voice_fault_latched = true;
            h.voice_listening_state = "STOPPED".to_string();
            h.voice_last_error = format!("VOICE_DISABLED_FAULT: exceeded {} restarts in 60 seconds", limit);
            *self.next_voice_restart_at.lock().unwrap() = None;
            return Ok(());
        }
        let delay = delays[times.len().min(delays.len() - 1)];
        times.push_back(now);
        drop(times);
        {
            let mut h = self.health.lock().unwrap();
            h.voice_restart_count = h.voice_restart_count.saturating_add(1);
            h.voice_worker_alive = false;
            h.voice_worker_ready = false;
        }
        *self.next_voice_restart_at.lock().unwrap() = Some(now + Duration::from_millis(delay));
        Ok(())
    }

    /// Start both engine and worker in order. If worker startup fails, cleans up the engine too (§13B).
    pub fn start_all(
        &self,
        engine_timeout: Duration,
        worker_timeout: Duration,
        worker_args: &[String],
    ) -> Result<()> {
        self.start_engine(engine_timeout, true)?;
        if let Err(e) = self.start_worker(worker_timeout, worker_args) {
            self.shutdown();
            return Err(e);
        }
        if let Err(e) = self.start_voice_worker() {
            warn!("Voice worker initial spawn failed; applying restart policy: {}", e);
            if let Err(restart_err) = self.restart_voice_worker() {
                warn!("Voice subsystem unavailable; hand/gaze runtime continues: {}", restart_err);
            }
        }
        Ok(())
    }

    /// Dispatch a runtime control action (`"pause"`, `"resume"`, `"release_all"`, `"status"`)
    /// through the Python worker's active C++ IPC session (Phase 2.2 §4).
    ///
    /// Never opens a second competing IPC connection while the Python worker owns the
    /// active session. Returns truthful confirmation or a structured `ControlDispatchError`.
    pub fn dispatch_control_action(
        &self,
        action: &str,
        timeout: Duration,
    ) -> std::result::Result<WorkerControlOutcome, ControlDispatchError> {
        if matches!(action, "voice_mute" | "voice_unmute" | "voice_status" | "voice_tts_lockout") {
            if action == "voice_status" {
                let h = self.health.lock().unwrap().clone();
                return Ok(WorkerControlOutcome {
                    request_id: generate_unique_session_id("voice-status"),
                    action: action.to_string(), ok: true, status: "SUCCESS".to_string(),
                    session_state: h.voice_listening_state.clone(), paused: false,
                    session_id: String::new(), error: String::new(),
                    voice: json!({"worker_alive":h.voice_worker_alive,"worker_ready":h.voice_worker_ready,
                        "listening_state":h.voice_listening_state,"software_muted":h.voice_software_muted,
                        "hardware_mute":h.voice_hardware_mute,"restart_count":h.voice_restart_count,
                        "fault_latched":h.voice_fault_latched,"last_transcript":h.voice_last_transcript,
                        "last_error":h.voice_last_error,"observation_only_g1":true}),
                });
            }
            let mut stdin_guard = self.voice_stdin.lock().unwrap();
            let Some(stdin) = stdin_guard.as_mut() else {
                return Err(ControlDispatchError::WorkerNotConnected("Voice worker is not running".to_string()));
            };
            {
                let command = match action {
                    "voice_mute" => json!({"schema_version":1,"command_type":"voice.set_mute","muted":true}),
                    "voice_unmute" => json!({"schema_version":1,"command_type":"voice.set_mute","muted":false}),
                    "voice_tts_lockout" => json!({"schema_version":1,"command_type":"voice.tts_lockout","tts_speaking":false,"tail_guard_ms":250}),
                    _ => json!({}),
                };
                let line = format!("GLIDE_VOICE_CTRL {}\n", command);
                stdin.write_all(line.as_bytes()).and_then(|_| stdin.flush())
                    .map_err(|e| ControlDispatchError::TransportError(e.to_string()))?;
            }
            drop(stdin_guard);
            let target_muted = action == "voice_mute";
            let deadline = Instant::now() + timeout.min(Duration::from_secs(2));
            loop {
                let h = self.health.lock().unwrap().clone();
                let target_state_confirmed = if target_muted {
                    h.voice_listening_state == "MUTED"
                } else {
                    h.voice_listening_state == "LISTENING"
                };
                if h.voice_worker_ready && h.voice_software_muted == target_muted && target_state_confirmed {
                    return Ok(WorkerControlOutcome {
                        request_id: generate_unique_session_id("voice-ctrl"),
                        action: action.to_string(), ok: true, status: "ACKNOWLEDGED".to_string(),
                        session_state: h.voice_listening_state.clone(), paused: false,
                        session_id: String::new(), error: String::new(),
                        voice: json!({"worker_alive":h.voice_worker_alive,"worker_ready":h.voice_worker_ready,
                            "listening_state":h.voice_listening_state,"software_muted":h.voice_software_muted,
                            "hardware_mute":h.voice_hardware_mute,"observation_only_g1":true}),
                    });
                }
                if h.voice_worker_ready && h.voice_listening_state == "DEGRADED_NO_MIC" {
                    return Err(ControlDispatchError::Rejected {
                        status: "VOICE_DEGRADED".to_string(),
                        message: if h.voice_last_error.is_empty() { "Voice worker could not complete the audio-device transition".to_string() } else { h.voice_last_error.clone() },
                    });
                }
                if Instant::now() >= deadline {
                    return Err(ControlDispatchError::Timeout("Voice worker did not acknowledge mute state".to_string()));
                }
                thread::sleep(Duration::from_millis(10));
            }

        }
        self.refresh_liveness();
        {
            let h = self.health.lock().unwrap();
            if matches!(
                h.state,
                SupervisorState::Stopped | SupervisorState::ShuttingDown
            ) {
                return Err(ControlDispatchError::EngineNotReady(
                    "Runtime is stopped or shutting down".to_string(),
                ));
            }
            if !h.engine_alive || !h.engine_ready {
                return Err(ControlDispatchError::EngineNotReady(
                    if h.last_error.is_empty() {
                        "C++ native input engine is not running or not ready".to_string()
                    } else {
                        h.last_error.clone()
                    },
                ));
            }
            if !h.worker_alive || !h.worker_ready {
                return Err(ControlDispatchError::WorkerNotConnected(
                    if h.last_error.is_empty() {
                        "Python vision worker is not running or has not established an active IPC session".to_string()
                    } else {
                        h.last_error.clone()
                    },
                ));
            }
        }

        let request_id = generate_unique_session_id("ctrl");
        let (tx, rx) = mpsc::channel();
        self.pending_ctrl_requests
            .lock()
            .unwrap()
            .insert(request_id.clone(), tx);

        let req_payload = json!({
            "request_id": request_id,
            "action": action,
            "timeout_s": timeout.as_secs_f64(),
        });
        let req_line = format!("GLIDE_CTRL_REQ {}\n", req_payload);

        let write_res = {
            let mut stdin_guard = self.worker_stdin.lock().unwrap();
            if let Some(ref mut stdin) = *stdin_guard {
                stdin
                    .write_all(req_line.as_bytes())
                    .and_then(|_| stdin.flush())
            } else {
                Err(std::io::Error::new(
                    std::io::ErrorKind::BrokenPipe,
                    "Worker stdin control pipe is not connected",
                ))
            }
        };

        if let Err(e) = write_res {
            self.pending_ctrl_requests
                .lock()
                .unwrap()
                .remove(&request_id);
            return Err(ControlDispatchError::WorkerNotConnected(format!(
                "Failed to write control request to Python worker: {}",
                e
            )));
        }

        match rx.recv_timeout(timeout) {
            Ok(outcome) => {
                if outcome.ok {
                    let mut h = self.health.lock().unwrap();
                    if outcome.session_state == "SESSION_ACTIVE" || !outcome.paused {
                        h.state = SupervisorState::OperationalActive;
                    } else if matches!(
                        h.state,
                        SupervisorState::OperationalActive | SupervisorState::OperationalPaused
                    ) {
                        h.state = SupervisorState::OperationalPaused;
                    }
                    Ok(outcome)
                } else if outcome.status == "DISCONNECTED" {
                    Err(ControlDispatchError::WorkerNotConnected(outcome.error))
                } else if outcome.status == "TIMEOUT" || outcome.status == "DELIVERY_UNKNOWN" {
                    Err(ControlDispatchError::Timeout(outcome.error))
                } else {
                    Err(ControlDispatchError::Rejected {
                        status: if outcome.status.is_empty() {
                            "REJECTED".to_string()
                        } else {
                            outcome.status
                        },
                        message: outcome.error,
                    })
                }
            }
            Err(RecvTimeoutError::Timeout) => {
                self.pending_ctrl_requests
                    .lock()
                    .unwrap()
                    .remove(&request_id);
                Err(ControlDispatchError::Timeout(format!(
                    "Timed out after {:?} waiting for Python worker control response for '{}'",
                    timeout, action
                )))
            }
            Err(RecvTimeoutError::Disconnected) => {
                self.pending_ctrl_requests
                    .lock()
                    .unwrap()
                    .remove(&request_id);
                self.refresh_liveness();
                Err(ControlDispatchError::WorkerNotConnected(
                    "Python worker terminated while control request was in flight".to_string(),
                ))
            }
        }
    }

    /// Poll child processes to detect unexpected engine or worker exit (§13A, D).
    /// Never holds `health` lock across child mutex waits during concurrent shutdown (§6).
    pub fn refresh_liveness(&self) {
        {
            let phase = self.shutdown_state.lock().unwrap();
            if *phase != ShutdownPhase::Idle {
                return;
            }
        }

        let engine_alive = self
            .engine_child
            .lock()
            .unwrap()
            .as_mut()
            .map(|c| c.is_alive())
            .unwrap_or(false);

        let worker_alive = self
            .worker_child
            .lock()
            .unwrap()
            .as_mut()
            .map(|c| c.is_alive())
            .unwrap_or(false);

        let mut h = self.health.lock().unwrap();
        if matches!(h.state, SupervisorState::Stopped | SupervisorState::ShuttingDown) {
            return;
        }
        let voice_child_present = self.voice_child.lock().unwrap().is_some();
        drop(h);
        if voice_child_present {
            let voice_alive = self.voice_child.lock().unwrap().as_mut().map(|c| c.is_alive()).unwrap_or(false);
            if !voice_alive {
                self.voice_child.lock().unwrap().take();
                self.voice_stdin.lock().unwrap().take();
                {
                    let mut health = self.health.lock().unwrap();
                    health.voice_worker_alive = false;
                    health.voice_worker_ready = false;
                    health.voice_listening_state = "INITIALIZING".to_string();
                    health.voice_last_error = "Voice worker exited; restart scheduled".to_string();
                }
                if !self.shutdown.is_triggered() {
                    if let Err(err) = self.restart_voice_worker() {
                        let mut health = self.health.lock().unwrap();
                        health.voice_last_error = format!("Voice restart scheduling failed: {}", err);
                    }
                }
            }
        }
        let restart_due = {
            let mut next = self.next_voice_restart_at.lock().unwrap();
            if next.map(|deadline| Instant::now() >= deadline).unwrap_or(false) {
                *next = None;
                true
            } else {
                false
            }
        };
        if restart_due && !self.shutdown.is_triggered() {
            match self.start_voice_worker() {
                Ok(()) => {
                    if self.voice_child.lock().unwrap().is_none() {
                        // A configured worker path that disappeared is treated as
                        // a failed restart and consumes the same rolling budget.
                        let _ = self.restart_voice_worker();
                    }
                }
                Err(err) => {
                    self.health.lock().unwrap().voice_last_error =
                        format!("Voice worker spawn failed: {}", err);
                    let _ = self.restart_voice_worker();
                }
            }
        }
        let mut h = self.health.lock().unwrap();
        if matches!(h.state, SupervisorState::Stopped | SupervisorState::ShuttingDown) { return; }

        if h.engine_ready && !engine_alive {
            h.engine_alive = false;
            h.engine_ready = false;
            h.last_error = "C++ native input engine exited unexpectedly".to_string();
            h.state = SupervisorState::Failed(h.last_error.clone());
        } else if h.worker_ready && !worker_alive {
            h.worker_alive = false;
            h.worker_ready = false;
            h.last_error = "Python vision worker exited unexpectedly".to_string();
            h.state = SupervisorState::Degraded(h.last_error.clone());
        }
    }

    /// Concurrency-safe, serialized shutdown sequence (Phase 2.2 §6):
    ///   1. Synchronize on `shutdown_state` (`ShutdownPhase`) so only ONE caller executes
    ///      the termination sequence while any concurrent callers block on `shutdown_cv`
    ///      until completion.
    ///   2. Mark health state `ShuttingDown` without holding the lock across child waits.
    ///   3. Close worker control pipe and stop the Python worker FIRST (`terminate_and_reap`).
    ///   4. Once the worker is stopped (releasing its IPC session), request C++ native engine
    ///      `input.release_all` + `session.shutdown` over IPC with bounded timeouts.
    ///   5. Stop and reap the C++ native engine (`terminate_and_reap`).
    ///   6. Transition state to `Stopped`, mark `ShutdownPhase::Completed`, and wake all
    ///      concurrent `shutdown()` callers.
    pub fn shutdown(&self) {
        // Hold the lifecycle gate for the whole shutdown transaction. start_engine()
        // and start_worker() hold the same gate while spawning, waiting for readiness,
        // and publishing ManagedChild into the supervisor. This closes the race where
        // shutdown could miss a not-yet-published child process.
        let _lifecycle = self.lifecycle_lock.lock().unwrap();
        {
            let mut phase = self.shutdown_state.lock().unwrap();
            match *phase {
                ShutdownPhase::InProgress => {
                    while *phase == ShutdownPhase::InProgress {
                        phase = self.shutdown_cv.wait(phase).unwrap();
                    }
                    return;
                }
                ShutdownPhase::Completed => {
                    let has_children = self.worker_child.lock().unwrap().is_some()
                        || self.engine_child.lock().unwrap().is_some()
                        || self.voice_child.lock().unwrap().is_some();
                    let is_stopped = self.health.lock().unwrap().state == SupervisorState::Stopped;
                    if !has_children && is_stopped {
                        return;
                    }
                    *phase = ShutdownPhase::InProgress;
                }
                ShutdownPhase::Idle => {
                    let has_children = self.worker_child.lock().unwrap().is_some()
                        || self.engine_child.lock().unwrap().is_some()
                        || self.voice_child.lock().unwrap().is_some();
                    let is_stopped = self.health.lock().unwrap().state == SupervisorState::Stopped;
                    if !has_children && is_stopped {
                        *phase = ShutdownPhase::Completed;
                        self.shutdown_cv.notify_all();
                        return;
                    }
                    *phase = ShutdownPhase::InProgress;
                }
            }
        }

        {
            let mut h = self.health.lock().unwrap();
            h.state = SupervisorState::ShuttingDown;
        }

        // 0. Stop voice capture before vision and native input teardown.
        if let Some(mut stdin) = self.voice_stdin.lock().unwrap().take() {
            let _ = stdin.write_all(b"GLIDE_VOICE_CTRL {\"schema_version\":1,\"command_type\":\"voice.shutdown\",\"reason\":\"supervisor_shutdown\"}\n");
            let _ = stdin.flush();
        }
        if let Some(mut voice) = self.voice_child.lock().unwrap().take() {
            info!("Stopping isolated voice worker...");
            // Give the worker time to consume voice.shutdown, stop PortAudio,
            // purge volatile audio, emit worker_shutdown, and exit normally.
            let deadline = Instant::now() + self.graceful_timeout.min(Duration::from_millis(750));
            while Instant::now() < deadline && voice.is_alive() {
                thread::sleep(Duration::from_millis(10));
            }
            if voice.is_alive() {
                voice.terminate_and_reap(Duration::from_millis(100));
            }
        }
        // 1. Notify the vision worker of orderly shutdown before closing its control pipe.
        if let Some(mut stdin) = self.worker_stdin.lock().unwrap().take() {
            let shutdown_req = concat!(
                "GLIDE_CTRL_REQ {\"request_id\":\"supervisor-shutdown\",",
                "\"action\":\"shutdown\",\"timeout_s\":0.25}\n"
            );
            let _ = stdin.write_all(shutdown_req.as_bytes());
            let _ = stdin.flush();
        }
        self.pending_ctrl_requests.lock().unwrap().clear();

        // 2. Take and stop Python worker FIRST so it stops sending input and releases its IPC session
        let worker_to_stop = self.worker_child.lock().unwrap().take();
        if let Some(mut worker) = worker_to_stop {
            info!("Stopping Python vision worker...");
            worker.terminate_and_reap(self.graceful_timeout);
        }

        // 3. Ask the now-unowned native engine session to shut down exactly once.
        // The C++ SessionShutdown handler invalidates the session and calls
        // InputRouter::on_disconnect(), which performs release_all(). Sending a
        // separate release_all connection first creates an avoidable accept/reject
        // race between two transient sessions.
        let engine_still_alive = self
            .engine_child
            .lock()
            .unwrap()
            .as_mut()
            .map(|c| c.is_alive())
            .unwrap_or(false);

        if engine_still_alive {
            let ipc_budget = self.graceful_timeout.min(Duration::from_millis(700));
            match send_engine_control_command_with_timeout(
                &self.paths.ipc_endpoint,
                "session.shutdown",
                ipc_budget,
            ) {
                Ok(_) => info!("Native engine acknowledged session shutdown and input release."),
                Err(e) => warn!("Native engine graceful shutdown was not confirmed; forcing process termination: {}", e),
            }
        }

        // 4. Take, terminate, and reap C++ engine
        let engine_to_stop = self.engine_child.lock().unwrap().take();
        if let Some(mut engine) = engine_to_stop {
            info!("Stopping C++ native input engine...");
            engine.terminate_and_reap(self.graceful_timeout);
        }

        {
            let mut h = self.health.lock().unwrap();
            h.engine_alive = false;
            h.engine_ready = false;
            h.worker_alive = false;
            h.worker_ready = false;
            h.voice_worker_alive = false;
            h.voice_worker_ready = false;
            h.voice_listening_state = "STOPPED".to_string();
            h.state = SupervisorState::Stopped;
        }

        {
            let mut phase = self.shutdown_state.lock().unwrap();
            *phase = ShutdownPhase::Completed;
            self.shutdown_cv.notify_all();
        }
    }

    fn set_failed(&self, msg: &str) {
        error!("EngineSupervisor error: {}", msg);
        let mut h = self.health.lock().unwrap();
        h.last_error = msg.to_string();
        h.state = SupervisorState::Failed(msg.to_string());
    }
}

fn vo_clone_check(flag: &Arc<AtomicBool>) -> bool {
    flag.load(Ordering::SeqCst)
}

impl Drop for EngineSupervisor {
    fn drop(&mut self) {
        self.shutdown();
    }
}

// ─────────────────────────────────────────────────────────────────────────────
// Unit & Process-Lifecycle Tests (§13 & Phase 2.2 §10 Required Rust tests)
// ─────────────────────────────────────────────────────────────────────────────

#[cfg(test)]
mod tests {
    use super::*;
    use std::collections::HashSet;
    use std::fs;

    fn make_temp_dir(label: &str) -> PathBuf {
        let dir = env::temp_dir().join(generate_unique_session_id(&format!(
            "glide-rust-test-{}",
            label
        )));
        fs::create_dir_all(&dir).unwrap();
        dir
    }

    #[test]
    fn test_unique_session_id_generation_no_collisions() {
        let mut seen = HashSet::new();
        for _ in 0..2000 {
            let id = generate_unique_session_id("rust-supervisor");
            assert!(id.starts_with("rust-supervisor-"));
            assert!(
                seen.insert(id),
                "Generated session IDs must never collide across rapid calls"
            );
        }
    }

    #[test]
    fn test_engine_executable_discovery() {
        let root = make_temp_dir("discover");
        let bin_dir = root.join("build").join("bin");
        let ai_dir = root.join("ai").join("src");
        fs::create_dir_all(&bin_dir).unwrap();
        fs::create_dir_all(&ai_dir).unwrap();

        let eng_name = if cfg!(windows) {
            "gestureflow_core.exe"
        } else {
            "gestureflow_core"
        };
        let eng_path = bin_dir.join(eng_name);
        fs::write(&eng_path, b"fake-binary").unwrap();

        let script_path = ai_dir.join("main_hybrid.py");
        fs::write(&script_path, b"# fake worker").unwrap();

        let found_eng = RuntimePaths::find_engine_binary(std::slice::from_ref(&root));
        assert_eq!(found_eng.as_deref(), Some(eng_path.as_path()));

        let found_worker = RuntimePaths::find_worker_script(std::slice::from_ref(&root));
        assert_eq!(found_worker.as_deref(), Some(script_path.as_path()));

        let _ = fs::remove_dir_all(&root);
    }

    #[test]
    fn test_invalid_engine_path_fails_cleanly() {
        let root = make_temp_dir("invalid-path");
        let paths = RuntimePaths {
            workspace_root: root.clone(),
            engine_bin: root.join("nonexistent_gestureflow_core"),
            python_bin: PathBuf::from("python3"),
            worker_script: root.join("main_hybrid.py"),
            voice_worker_script: root.join("voice_worker.py"),
ipc_endpoint: root.join("ipc.sock").to_string_lossy().into_owned(),
        };
        let sup = EngineSupervisor::new(paths, ShutdownCoordinator::new());
        let res = sup.start_engine(Duration::from_millis(200), true);
        assert!(res.is_err());
        assert!(matches!(
            sup.health_snapshot().state,
            SupervisorState::Failed(_)
        ));
        let _ = fs::remove_dir_all(&root);
    }

    #[test]
    fn test_ipc_endpoint_unavailable_fails_readiness() {
        let root = make_temp_dir("no-ipc");
        let ep = root.join("missing.sock").to_string_lossy().into_owned();
        let res = probe_engine_ipc(&ep, Duration::from_millis(120));
        assert!(res.is_err());
        let _ = fs::remove_dir_all(&root);
    }

    #[test]
    fn test_session_ready_requires_correlated_envelope() {
        let valid = json!({
            "protocol_version": 1,
            "session_id": "session-a",
            "sequence": 1,
            "type": "session.ready",
            "payload": {
                "protocol_version": 1,
                "session_id": "session-a",
                "ok": true,
                "status": "SUCCESS"
            }
        });
        assert!(validate_session_ready(&valid, "session-a", 1).is_ok());

        let wrong_session = json!({
            "protocol_version": 1,
            "session_id": "session-b",
            "sequence": 1,
            "type": "session.ready",
            "payload": {
                "protocol_version": 1,
                "session_id": "session-b",
                "ok": true,
                "status": "SUCCESS"
            }
        });
        assert!(validate_session_ready(&wrong_session, "session-a", 1).is_err());

        let wrong_sequence = json!({
            "protocol_version": 1,
            "session_id": "session-a",
            "sequence": 9,
            "type": "session.ready",
            "payload": {
                "protocol_version": 1,
                "session_id": "session-a",
                "ok": true,
                "status": "SUCCESS"
            }
        });
        assert!(validate_session_ready(&wrong_sequence, "session-a", 1).is_err());
    }

    #[test]
    fn test_control_ack_requires_correlated_command() {
        let valid = json!({
            "protocol_version": 1,
            "session_id": "session-a",
            "sequence": 2,
            "type": "ack",
            "payload": {
                "ok": true,
                "status": "SUCCESS",
                "request_type": "session.shutdown"
            }
        });
        assert!(
            validate_engine_control_ack(valid.clone(), "session-a", 2, "session.shutdown").is_ok()
        );
        assert!(
            validate_engine_control_ack(valid.clone(), "session-b", 2, "session.shutdown").is_err()
        );
        assert!(
            validate_engine_control_ack(valid.clone(), "session-a", 3, "session.shutdown").is_err()
        );
        assert!(validate_engine_control_ack(valid, "session-a", 2, "input.release_all").is_err());
    }

    #[test]
    fn test_bounded_unix_ipc_line_reader() {
        use std::io::Cursor;

        let mut valid = Cursor::new(b"{\"ok\":true}\r\n".to_vec());
        assert_eq!(read_line_bounded(&mut valid).unwrap(), "{\"ok\":true}");

        let oversized = vec![b'x'; MAX_UNIX_IPC_FRAME_BYTES + 2];
        let mut oversized = Cursor::new(oversized);
        assert!(read_line_bounded(&mut oversized).is_err());

        let mut unterminated = Cursor::new(b"partial".to_vec());
        assert!(read_line_bounded(&mut unterminated).is_err());
    }

    #[test]
    fn test_engine_startup_timeout_cleans_up_child_no_orphan() {
        let root = make_temp_dir("startup-timeout");
        let py = RuntimePaths::find_python_interpreter(&[]).expect("python interpreter");
        // Create a dummy script acting as an engine that sleeps without creating the IPC socket
        let fake_engine = root.join("hang_engine.py");
        fs::write(&fake_engine, "import time\ntime.sleep(30)\n").unwrap();

        #[cfg(unix)]
        let engine_bin = {
            use std::os::unix::fs::PermissionsExt;
            let sh = root.join("hang_engine.sh");
            fs::write(
                &sh,
                format!(
                    "#!/bin/sh\nexec \"{}\" \"{}\"\n",
                    py.display(),
                    fake_engine.display()
                ),
            )
            .unwrap();
            fs::set_permissions(&sh, fs::Permissions::from_mode(0o700)).unwrap();
            sh
        };
        #[cfg(windows)]
        let engine_bin = py.clone();

        let paths = RuntimePaths {
            workspace_root: root.clone(),
            engine_bin,
            python_bin: py,
            worker_script: fake_engine,
            voice_worker_script: root.join("voice_worker.py"),
ipc_endpoint: root.join("never.sock").to_string_lossy().into_owned(),
        };

        let sup = EngineSupervisor::new(paths, ShutdownCoordinator::new())
            .with_graceful_timeout(Duration::from_millis(150));
        let res = sup.start_engine(Duration::from_millis(250), true);
        assert!(res.is_err());
        assert!(!sup.health_snapshot().engine_alive);
        assert!(
            sup.engine_child.lock().unwrap().is_none(),
            "Failed startup must reap child and leave no orphan"
        );
        let _ = fs::remove_dir_all(&root);
    }

    #[test]
    fn test_ui_triggered_shutdown_and_repeated_shutdown_idempotence() {
        let coord = ShutdownCoordinator::new();
        let mut rx = coord.subscribe();
        assert!(!coord.is_triggered());

        coord.trigger("user clicked tray Quit");
        assert!(coord.is_triggered());
        assert!(*rx.borrow_and_update());

        // Repeated calls are idempotent
        coord.trigger("second quit call");
        assert!(coord.is_triggered());

        let root = make_temp_dir("repeat-shutdown");
        let paths = RuntimePaths {
            workspace_root: root.clone(),
            engine_bin: root.join("none"),
            python_bin: PathBuf::from("python3"),
            worker_script: root.join("none.py"),
            voice_worker_script: root.join("voice_worker.py"),
ipc_endpoint: root.join("ipc.sock").to_string_lossy().into_owned(),
        };
        let sup = EngineSupervisor::new(paths, coord);
        sup.shutdown();
        sup.shutdown();
        assert_eq!(sup.health_snapshot().state, SupervisorState::Stopped);
        let _ = fs::remove_dir_all(&root);
    }

    #[test]
    fn test_forced_termination_timeout_reaps_stubborn_process() {
        let py = RuntimePaths::find_python_interpreter(&[]).expect("python interpreter");
        let child = Command::new(&py)
            .args(["-c", "import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); time.sleep(30)"])
            .stdin(Stdio::piped())
            .stdout(Stdio::null())
            .stderr(Stdio::null())
            .spawn()
            .expect("spawn stubborn child");

        let mut managed = ManagedChild::new("stubborn", child);
        assert!(managed.is_alive());
        managed.terminate_and_reap(Duration::from_millis(150));
        assert!(!managed.is_alive());
    }
}

#[cfg(test)]
mod additional_lifecycle_tests {
    use super::*;
    use std::fs;
    use std::sync::Barrier;

    fn make_temp_dir(label: &str) -> PathBuf {
        let dir = env::temp_dir().join(generate_unique_session_id(&format!(
            "glide-rust-extra-{}",
            label
        )));
        fs::create_dir_all(&dir).unwrap();
        dir
    }

    #[cfg(unix)]
    #[test]
    fn test_shutdown_waits_for_engine_startup_and_reaps_published_child() {
        use std::io::{BufRead, Write};
        use std::os::unix::net::UnixListener;

        // Keep the socket path short enough for macOS sockaddr_un.
        let root = PathBuf::from(format!(
            "/tmp/glide-life-{}-{}",
            std::process::id(),
            SystemTime::now()
                .duration_since(UNIX_EPOCH)
                .unwrap_or_default()
                .as_nanos()
        ));
        fs::create_dir_all(&root).unwrap();
        let endpoint = root.join("e.sock");
        let listener = UnixListener::bind(&endpoint).unwrap();

        // Minimal deterministic Unix-domain fake engine. The first readiness
        // hello is intentionally delayed so shutdown races an in-progress start.
        // Subsequent connections are served immediately; session.shutdown ACK
        // terminates the fake IPC service.
        let server_thread = thread::spawn(move || {
            let mut accepted_connections = 0usize;
            for incoming in listener.incoming() {
                let Ok(mut stream) = incoming else { break };
                accepted_connections += 1;
                let mut reader = BufReader::new(stream.try_clone().unwrap());

                loop {
                    let mut line = String::new();
                    match reader.read_line(&mut line) {
                        Ok(0) => break,
                        Ok(_) => {}
                        Err(_) => break,
                    }
                    let Ok(message) = serde_json::from_str::<Value>(line.trim()) else {
                        continue;
                    };
                    let message_type = message.get("type").and_then(Value::as_str).unwrap_or("");
                    let session_id = message
                        .get("session_id")
                        .and_then(Value::as_str)
                        .unwrap_or("");
                    let sequence = message.get("sequence").and_then(Value::as_i64).unwrap_or(0);

                    if message_type == "session.hello" {
                        if accepted_connections == 1 {
                            thread::sleep(Duration::from_millis(280));
                        }
                        let ready = json!({
                            "protocol_version": 1,
                            "session_id": session_id,
                            "sequence": sequence,
                            "type": "session.ready",
                            "payload": {
                                "ok": true,
                                "status": "SUCCESS",
                                "protocol_version": 1,
                                "session_id": session_id,
                                "backend": "LifecycleFake",
                                "backend_ready": true,
                                "session_state": "SESSION_READY_PAUSED",
                                "paused": true,
                                "capabilities": {},
                                "error": ""
                            }
                        });
                        let _ = writeln!(stream, "{}", ready);
                        let _ = stream.flush();
                    } else if message_type == "session.shutdown" {
                        let ack = json!({
                            "protocol_version": 1,
                            "session_id": session_id,
                            "sequence": sequence,
                            "type": "ack",
                            "payload": {"ok": true, "status": "SUCCESS", "error": ""}
                        });
                        let _ = writeln!(stream, "{}", ack);
                        let _ = stream.flush();
                        return;
                    }
                }
            }
        });

        let marker_file = root.join("spawned.marker");
        let fake_engine = root.join("fake_engine.sh");
        fs::write(
            &fake_engine,
            format!(
                "#!/bin/sh\nprintf started > '{}'\nexec sleep 20\n",
                marker_file.display()
            ),
        )
        .unwrap();
        {
            use std::os::unix::fs::PermissionsExt;
            fs::set_permissions(&fake_engine, fs::Permissions::from_mode(0o700)).unwrap();
        }

        let paths = RuntimePaths {
            workspace_root: root.clone(),
            engine_bin: fake_engine,
            python_bin: env::current_exe().unwrap_or_else(|_| PathBuf::from("python3")),
            worker_script: root.join("unused-worker.py"),
            voice_worker_script: root.join("voice_worker.py"),
ipc_endpoint: endpoint.to_string_lossy().into_owned(),
        };
        let supervisor = Arc::new(
            EngineSupervisor::new(paths, ShutdownCoordinator::new())
                .with_graceful_timeout(Duration::from_millis(300)),
        );

        let starter = Arc::clone(&supervisor);
        let start_thread =
            thread::spawn(move || starter.start_engine(Duration::from_secs(3), true));

        let spawn_deadline = Instant::now() + Duration::from_secs(2);
        while !marker_file.exists() && Instant::now() < spawn_deadline {
            thread::sleep(Duration::from_millis(5));
        }
        assert!(
            marker_file.exists(),
            "Fake engine must start before shutdown is requested"
        );

        let (shutdown_tx, shutdown_rx) = std::sync::mpsc::channel();
        let stopper = Arc::clone(&supervisor);
        let shutdown_thread = thread::spawn(move || {
            stopper.shutdown();
            let _ = shutdown_tx.send(());
        });

        // The fake engine delays the first handshake response. Shutdown must
        // remain blocked on lifecycle_lock while start_engine still owns startup.
        assert!(
            shutdown_rx.recv_timeout(Duration::from_millis(80)).is_err(),
            "shutdown must not finish while start_engine still owns a spawned child"
        );

        let start_result = start_thread.join().expect("start_engine thread panicked");
        assert!(
            start_result.is_ok(),
            "fake engine should become IPC-ready: {:?}",
            start_result.err()
        );
        shutdown_rx
            .recv_timeout(Duration::from_secs(3))
            .expect("shutdown should finish after startup publishes the child");
        shutdown_thread.join().expect("shutdown thread panicked");
        server_thread
            .join()
            .expect("fake IPC server thread panicked");

        assert_eq!(supervisor.health_snapshot().state, SupervisorState::Stopped);
        assert!(supervisor.engine_child.lock().unwrap().is_none());
        let _ = fs::remove_dir_all(&root);
    }

    #[test]
    fn test_worker_startup_failure_and_vision_only_rejection() {
        let root = make_temp_dir("vision-only-reject");
        let py = RuntimePaths::find_python_interpreter(&[]).expect("python interpreter");

        // Fake worker script that announces vision-only mode
        let vo_worker = root.join("vo_worker.py");
        fs::write(
            &vo_worker,
            "import time\nprint('GLIDE_WORKER_VISION_ONLY mode=vision_only', flush=True)\ntime.sleep(10)\n",
        )
        .unwrap();

        let paths = RuntimePaths {
            workspace_root: root.clone(),
            engine_bin: py.clone(),
            python_bin: py.clone(),
            worker_script: vo_worker,
            voice_worker_script: root.join("voice_worker.py"),
ipc_endpoint: root.join("ipc.sock").to_string_lossy().into_owned(),
        };

        let sup = EngineSupervisor::new(paths, ShutdownCoordinator::new())
            .with_graceful_timeout(Duration::from_millis(100));

        // Seed a live dummy engine child so start_worker proceeds to spawn the worker
        let dummy_engine = Command::new(&py)
            .args(["-c", "import time; time.sleep(10)"])
            .stdin(Stdio::piped())
            .stdout(Stdio::null())
            .stderr(Stdio::null())
            .spawn()
            .unwrap();
        *sup.engine_child.lock().unwrap() = Some(ManagedChild::new("dummy_engine", dummy_engine));

        let res = sup.start_worker(Duration::from_millis(500), &[]);
        assert!(
            res.is_err(),
            "Vision-only worker must be rejected in supervised production startup"
        );
        assert!(
            sup.worker_child.lock().unwrap().is_none(),
            "Rejected worker must be reaped"
        );
        sup.shutdown();
        let _ = fs::remove_dir_all(&root);
    }

    #[test]
    fn test_worker_early_exit_detected() {
        let root = make_temp_dir("worker-early-exit");
        let py = RuntimePaths::find_python_interpreter(&[]).expect("python interpreter");

        let crash_worker = root.join("crash_worker.py");
        fs::write(
            &crash_worker,
            "import sys\nsys.stderr.write('Simulated worker failure\\n')\nsys.exit(2)\n",
        )
        .unwrap();

        let paths = RuntimePaths {
            workspace_root: root.clone(),
            engine_bin: py.clone(),
            python_bin: py.clone(),
            worker_script: crash_worker,
            voice_worker_script: root.join("voice_worker.py"),
ipc_endpoint: root.join("ipc.sock").to_string_lossy().into_owned(),
        };
        let sup = EngineSupervisor::new(paths, ShutdownCoordinator::new())
            .with_graceful_timeout(Duration::from_millis(100));

        let dummy_engine = Command::new(&py)
            .args(["-c", "import time; time.sleep(10)"])
            .stdin(Stdio::piped())
            .stdout(Stdio::null())
            .stderr(Stdio::null())
            .spawn()
            .unwrap();
        *sup.engine_child.lock().unwrap() = Some(ManagedChild::new("dummy_engine", dummy_engine));

        let res = sup.start_worker(Duration::from_millis(500), &[]);
        assert!(res.is_err(), "Early worker exit must fail startup");
        assert!(matches!(
            sup.health_snapshot().state,
            SupervisorState::Failed(_)
        ));
        sup.shutdown();
        let _ = fs::remove_dir_all(&root);
    }

    #[test]
    fn test_engine_early_exit_detected() {
        let root = make_temp_dir("engine-early-exit");
        let py = RuntimePaths::find_python_interpreter(&[]).expect("python interpreter");

        let paths = RuntimePaths {
            workspace_root: root.clone(),
            engine_bin: py.clone(),
            python_bin: py.clone(),
            worker_script: root.join("none.py"),
            voice_worker_script: root.join("voice_worker.py"),
ipc_endpoint: root.join("ipc.sock").to_string_lossy().into_owned(),
        };
        let sup = EngineSupervisor::new(paths, ShutdownCoordinator::new());

        let short_engine = Command::new(&py)
            .args(["-c", "import sys; sys.exit(1)"])
            .stdin(Stdio::piped())
            .stdout(Stdio::null())
            .stderr(Stdio::null())
            .spawn()
            .unwrap();
        {
            let mut h = sup.health.lock().unwrap();
            h.engine_alive = true;
            h.engine_ready = true;
            h.state = SupervisorState::OperationalPaused;
        }
        *sup.engine_child.lock().unwrap() = Some(ManagedChild::new("short_engine", short_engine));

        // Process startup/exit scheduling varies across hosted runners. Poll the
        // real child state with a bounded deadline instead of assuming 150 ms is
        // enough for Python to launch and exit on every OS.
        let deadline = Instant::now() + Duration::from_secs(5);
        let snap = loop {
            let snapshot = sup.health_snapshot();
            if !snapshot.engine_alive {
                break snapshot;
            }
            assert!(
                Instant::now() < deadline,
                "short-lived engine did not exit within the test deadline"
            );
            thread::sleep(Duration::from_millis(20));
        };
        assert!(matches!(snap.state, SupervisorState::Failed(_)));
        let _ = fs::remove_dir_all(&root);
    }

    #[test]
    fn test_concurrent_shutdown_serialization_and_many_callers() {
        // Phase 2.2 §6 & §10: Verify that 8 concurrent threads calling shutdown()
        // serialize cleanly, wait until child termination finishes, and never race
        // or return before both worker and engine are reaped.
        let root = make_temp_dir("concurrent-shutdown");
        let py = RuntimePaths::find_python_interpreter(&[]).expect("python interpreter");

        let paths = RuntimePaths {
            workspace_root: root.clone(),
            engine_bin: py.clone(),
            python_bin: py.clone(),
            worker_script: root.join("none.py"),
            voice_worker_script: root.join("voice_worker.py"),
ipc_endpoint: root.join("ipc.sock").to_string_lossy().into_owned(),
        };

        let sup = Arc::new(
            EngineSupervisor::new(paths, ShutdownCoordinator::new())
                .with_graceful_timeout(Duration::from_millis(200)),
        );

        let eng = Command::new(&py)
            .args(["-c", "import time; time.sleep(20)"])
            .stdin(Stdio::piped())
            .stdout(Stdio::null())
            .stderr(Stdio::null())
            .spawn()
            .unwrap();
        let wrk = Command::new(&py)
            .args(["-c", "import time; time.sleep(20)"])
            .stdin(Stdio::piped())
            .stdout(Stdio::null())
            .stderr(Stdio::null())
            .spawn()
            .unwrap();
        {
            let mut h = sup.health.lock().unwrap();
            h.engine_alive = true;
            h.engine_ready = true;
            h.worker_alive = true;
            h.worker_ready = true;
            h.state = SupervisorState::OperationalPaused;
        }
        *sup.engine_child.lock().unwrap() = Some(ManagedChild::new("eng", eng));
        *sup.worker_child.lock().unwrap() = Some(ManagedChild::new("wrk", wrk));

        let num_callers = 8;
        let barrier = Arc::new(Barrier::new(num_callers));
        let mut handles = Vec::new();
        for _ in 0..num_callers {
            let sup_c = Arc::clone(&sup);
            let bar_c = Arc::clone(&barrier);
            handles.push(thread::spawn(move || {
                bar_c.wait();
                sup_c.shutdown();
                // Every caller must observe Stopped state and reaped children upon return
                let snap = sup_c.health_snapshot();
                assert_eq!(snap.state, SupervisorState::Stopped);
                assert!(!snap.engine_alive);
                assert!(!snap.worker_alive);
            }));
        }

        for h in handles {
            h.join().expect("concurrent shutdown thread panicked");
        }

        assert!(sup.worker_child.lock().unwrap().is_none());
        assert!(sup.engine_child.lock().unwrap().is_none());
        let _ = fs::remove_dir_all(&root);
    }

    #[test]
    fn test_daemon_to_worker_control_routing_and_worker_termination_during_request() {
        // Phase 2.2 §4 & §10: Verify authenticated GLIDE_CTRL_REQ / GLIDE_CTRL_RESP
        // pause, resume, rejection, and worker crash mid-request handling.
        let root = make_temp_dir("daemon-worker-ctrl");
        let py = RuntimePaths::find_python_interpreter(&[]).expect("python interpreter");

        let mock_worker = root.join("mock_ctrl_worker.py");
        fs::write(
            &mock_worker,
            r#"import json, sys, time
print("GLIDE_WORKER_READY session_id=test-sess-1 backend=FakeBackend state=SESSION_READY_PAUSED", flush=True)
state = "SESSION_READY_PAUSED"
for line in sys.stdin:
    s = line.strip()
    if not s.startswith("GLIDE_CTRL_REQ "):
        continue
    req = json.loads(s[len("GLIDE_CTRL_REQ "):])
    rid = req.get("request_id", "")
    act = req.get("action", "")
    if act == "resume":
        state = "SESSION_ACTIVE"
        resp = {"request_id": rid, "action": act, "ok": True, "status": "SUCCESS", "session_state": state, "paused": False, "session_id": "test-sess-1", "error": ""}
    elif act == "pause":
        state = "SESSION_READY_PAUSED"
        resp = {"request_id": rid, "action": act, "ok": True, "status": "SUCCESS", "session_state": state, "paused": True, "session_id": "test-sess-1", "error": ""}
    elif act == "crash":
        sys.exit(1)
    else:
        resp = {"request_id": rid, "action": act, "ok": False, "status": "INVALID_REQUEST", "session_state": state, "paused": state != "SESSION_ACTIVE", "session_id": "test-sess-1", "error": "Unsupported"}
    print("GLIDE_CTRL_RESP " + json.dumps(resp), flush=True)
"#,
        )
        .unwrap();

        let paths = RuntimePaths {
            workspace_root: root.clone(),
            engine_bin: py.clone(),
            python_bin: py.clone(),
            worker_script: mock_worker,
            voice_worker_script: root.join("voice_worker.py"),
ipc_endpoint: root.join("ipc.sock").to_string_lossy().into_owned(),
        };

        let sup = EngineSupervisor::new(paths, ShutdownCoordinator::new())
            .with_graceful_timeout(Duration::from_millis(150));

        let dummy_engine = Command::new(&py)
            .args(["-c", "import time; time.sleep(20)"])
            .stdin(Stdio::piped())
            .stdout(Stdio::null())
            .stderr(Stdio::null())
            .spawn()
            .unwrap();
        {
            let mut h = sup.health.lock().unwrap();
            h.engine_alive = true;
            h.engine_ready = true;
            h.backend_ready = true;
            h.state = SupervisorState::EngineReady;
        }
        *sup.engine_child.lock().unwrap() = Some(ManagedChild::new("dummy_engine", dummy_engine));

        sup.start_worker(Duration::from_secs(2), &[])
            .expect("mock control worker should start");
        assert_eq!(
            sup.health_snapshot().state,
            SupervisorState::OperationalPaused
        );

        // 1. Resume through worker control bridge -> OperationalActive
        let res_resume = sup
            .dispatch_control_action("resume", Duration::from_secs(1))
            .expect("resume control should succeed");
        assert!(res_resume.ok);
        assert_eq!(res_resume.session_state, "SESSION_ACTIVE");
        assert!(!res_resume.paused);
        assert_eq!(
            sup.health_snapshot().state,
            SupervisorState::OperationalActive
        );

        // 2. Pause through worker control bridge -> OperationalPaused
        let res_pause = sup
            .dispatch_control_action("pause", Duration::from_secs(1))
            .expect("pause control should succeed");
        assert!(res_pause.ok);
        assert_eq!(res_pause.session_state, "SESSION_READY_PAUSED");
        assert!(res_pause.paused);
        assert_eq!(
            sup.health_snapshot().state,
            SupervisorState::OperationalPaused
        );

        // 3. Invalid action rejected truthfully
        let res_bad = sup.dispatch_control_action("invalid_cmd", Duration::from_secs(1));
        assert!(matches!(
            res_bad,
            Err(ControlDispatchError::Rejected { .. })
        ));

        // 4. Worker termination mid-request returns WorkerNotConnected immediately without hanging
        let res_crash = sup.dispatch_control_action("crash", Duration::from_secs(2));
        assert!(matches!(
            res_crash,
            Err(ControlDispatchError::WorkerNotConnected(_))
        ));

        sup.shutdown();
        let _ = fs::remove_dir_all(&root);
    }

    #[cfg(unix)]
    #[test]
    fn test_bounded_ipc_timeout_when_server_stalls_without_newline() {
        // Phase 2.2 §5 & §10: Verify that if an IPC server accepts the connection
        // and stalls without writing a newline, probe and control calls time out
        // within the requested bound rather than hanging indefinitely.
        use std::os::unix::net::UnixListener;

        // Keep the AF_UNIX path comfortably below macOS sockaddr_un::sun_path
        // limits. macOS temp_dir() may be a long /var/folders/... path, which
        // makes an otherwise valid short socket filename fail at bind().
        let root = PathBuf::from(format!(
            "/tmp/glide-{}-{}",
            std::process::id(),
            SystemTime::now()
                .duration_since(UNIX_EPOCH)
                .unwrap_or_default()
                .as_nanos()
        ));
        fs::create_dir_all(&root).unwrap();
        let sock_path = root.join("s.sock");
        let listener = UnixListener::bind(&sock_path).unwrap();

        let server_thread = thread::spawn(move || {
            if let Ok((_stream, _addr)) = listener.accept() {
                thread::sleep(Duration::from_millis(600));
            }
        });

        let start = Instant::now();
        let res = send_engine_control_command_with_timeout(
            &sock_path.to_string_lossy(),
            "control.pause",
            Duration::from_millis(150),
        );
        let elapsed = start.elapsed();

        assert!(res.is_err(), "Stalled IPC server must time out");
        assert!(
            elapsed < Duration::from_millis(500),
            "Timeout must be bounded (elapsed={:?})",
            elapsed
        );

        let _ = server_thread.join();
        let _ = fs::remove_dir_all(&root);
    }
}
