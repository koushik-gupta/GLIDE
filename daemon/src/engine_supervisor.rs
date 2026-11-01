//! engine_supervisor.rs
//!
//! Starts and supervises the C++ native input engine and the Python AI worker.
//!
//! Responsibilities
//! ----------------
//! - Locate the C++ engine binary relative to the daemon executable.
//! - Spawn the engine as a child process and wait for its IPC endpoint to
//!   become available (named pipe on Windows, Unix socket on POSIX).
//! - Spawn the Python worker after the engine is ready.
//! - Monitor both processes: if either exits unexpectedly, stop the other and
//!   log the failure. There is NO automatic restart — a failed process always
//!   requires user intervention. Silent restart loops are harmful in a system
//!   that controls OS-level input.
//! - Provide a clean `stop()` path that sends SIGTERM (or TerminateProcess on
//!   Windows) and waits for exit.
//!
//! This module MUST NOT attempt to inject input itself. The Rust daemon is the
//! process supervisor, not an input owner.

use anyhow::{anyhow, Context, Result};
use std::path::{Path, PathBuf};
use std::process::{Child, Command, Stdio};
use std::sync::Arc;
use std::time::{Duration, Instant};
use tokio::sync::Mutex;
use tracing::{error, info, warn};

// ---------------------------------------------------------------------------
// Constants
// ---------------------------------------------------------------------------

/// How long to wait for the C++ engine's IPC endpoint to become available.
const ENGINE_READY_TIMEOUT: Duration = Duration::from_secs(15);

/// How long to wait for each child process to exit after sending the stop
/// signal before giving up and returning.
const CHILD_EXIT_TIMEOUT: Duration = Duration::from_secs(5);

/// Poll interval when waiting for the IPC endpoint to appear.
const POLL_INTERVAL: Duration = Duration::from_millis(200);

// ---------------------------------------------------------------------------
// Engine binary location
// ---------------------------------------------------------------------------

/// Resolve the path to the C++ engine binary.
///
/// Search order:
///   1. `GLIDE_ENGINE_PATH` environment variable (absolute path override).
///   2. Same directory as the running daemon executable.
///   3. `../engine/` relative to the daemon executable (build-tree layout).
pub fn resolve_engine_path() -> Result<PathBuf> {
    // 1. Explicit override
    if let Ok(env_path) = std::env::var("GLIDE_ENGINE_PATH") {
        let p = PathBuf::from(&env_path);
        if p.exists() {
            info!("Engine binary resolved from GLIDE_ENGINE_PATH: {:?}", p);
            return Ok(p);
        }
        warn!(
            "GLIDE_ENGINE_PATH is set to {:?} but the file does not exist. \
             Falling back to automatic search.",
            p
        );
    }

    // 2. Same directory as daemon exe
    let exe_dir = std::env::current_exe()
        .context("Cannot determine daemon executable path")?
        .parent()
        .ok_or_else(|| anyhow!("Daemon executable has no parent directory"))?
        .to_path_buf();

    let engine_name = engine_binary_name();
    let candidate_same = exe_dir.join(&engine_name);
    if candidate_same.exists() {
        info!("Engine binary found alongside daemon: {:?}", candidate_same);
        return Ok(candidate_same);
    }

    // 3. ../engine/ relative to daemon exe (CMake out-of-source build layout)
    let candidate_adjacent = exe_dir.join("..").join("engine").join(&engine_name);
    let candidate_adjacent = candidate_adjacent
        .canonicalize()
        .unwrap_or(candidate_adjacent);
    if candidate_adjacent.exists() {
        info!("Engine binary found at {:?}", candidate_adjacent);
        return Ok(candidate_adjacent);
    }

    Err(anyhow!(
        "Cannot find the C++ engine binary '{}'. \
         Set GLIDE_ENGINE_PATH to its absolute path, or place it alongside \
         the daemon executable.",
        engine_name
    ))
}

/// Return the platform-specific engine binary filename.
fn engine_binary_name() -> String {
    if cfg!(windows) {
        "gestureflow_engine.exe".to_string()
    } else {
        "gestureflow_engine".to_string()
    }
}

// ---------------------------------------------------------------------------
// IPC endpoint readiness probe
// ---------------------------------------------------------------------------

/// Return the IPC endpoint path that the engine will create.
///
/// This must match the logic in `IpcServer.cpp`.
fn ipc_endpoint_path() -> String {
    #[cfg(windows)]
    {
        // Named pipe: \\.\pipe\gestureflow-input-<username>
        let username = std::env::var("USERNAME").unwrap_or_else(|_| "user".to_string());
        format!(r"\\.\pipe\gestureflow-input-{}", username)
    }
    #[cfg(not(windows))]
    {
        // XDG_RUNTIME_DIR / fallback /tmp
        let uid = unsafe { libc::getuid() };
        if let Ok(runtime_dir) = std::env::var("XDG_RUNTIME_DIR") {
            format!("{}/gestureflow-input.sock", runtime_dir)
        } else {
            format!("/tmp/gestureflow-input-{}.sock", uid)
        }
    }
}

/// Block (async sleep) until the IPC endpoint exists, up to `timeout`.
async fn wait_for_ipc_endpoint(timeout: Duration) -> Result<()> {
    let endpoint = ipc_endpoint_path();
    let deadline = Instant::now() + timeout;

    loop {
        #[cfg(windows)]
        let exists = {
            // On Windows, check if the named pipe exists by attempting to
            // call WaitNamedPipe with a very short timeout.
            use std::ffi::OsStr;
            use std::os::windows::ffi::OsStrExt;
            let wide: Vec<u16> = OsStr::new(&endpoint)
                .encode_wide()
                .chain(std::iter::once(0))
                .collect();
            let result = unsafe {
                windows_sys::Win32::System::Pipes::WaitNamedPipeW(
                    wide.as_ptr(),
                    1, // 1 ms — just checking existence
                )
            };
            result != 0
                || unsafe {
                    windows_sys::Win32::Foundation::GetLastError()
                        != windows_sys::Win32::Foundation::ERROR_FILE_NOT_FOUND
                }
        };

        #[cfg(not(windows))]
        let exists = std::path::Path::new(&endpoint).exists();

        if exists {
            info!("Engine IPC endpoint is ready: {}", endpoint);
            return Ok(());
        }

        if Instant::now() >= deadline {
            return Err(anyhow!(
                "Engine IPC endpoint '{}' did not appear within {:?}. \
                 The C++ engine may have failed to start. Check engine logs.",
                endpoint,
                timeout
            ));
        }

        tokio::time::sleep(POLL_INTERVAL).await;
    }
}

// ---------------------------------------------------------------------------
// EngineProcess
// ---------------------------------------------------------------------------

/// Owns the C++ native input engine child process.
pub struct EngineProcess {
    child: Arc<Mutex<Option<Child>>>,
    engine_path: PathBuf,
}

impl EngineProcess {
    /// Spawn the C++ engine at `engine_path` and wait until its IPC endpoint
    /// is available (up to [`ENGINE_READY_TIMEOUT`]).
    pub async fn start(engine_path: &Path) -> Result<Self> {
        info!("Starting C++ engine: {:?}", engine_path);

        let child = Command::new(engine_path)
            .stdin(Stdio::null())
            .stdout(Stdio::inherit())
            .stderr(Stdio::inherit())
            .spawn()
            .with_context(|| {
                format!(
                    "Failed to spawn C++ engine at {:?}. \
                     Ensure the binary is built and executable.",
                    engine_path
                )
            })?;

        info!("C++ engine spawned (pid={}). Waiting for IPC endpoint...", child.id());

        let proc = Self {
            child: Arc::new(Mutex::new(Some(child))),
            engine_path: engine_path.to_path_buf(),
        };

        wait_for_ipc_endpoint(ENGINE_READY_TIMEOUT).await?;
        info!("C++ engine is ready.");
        Ok(proc)
    }

    /// Return the engine binary path (for logging/display).
    pub fn engine_path(&self) -> &Path {
        &self.engine_path
    }

    /// Check if the engine process has exited unexpectedly.
    /// Returns `Some(exit_status)` if it has, `None` if still running.
    pub async fn poll_exit(&self) -> Option<std::process::ExitStatus> {
        let mut guard = self.child.lock().await;
        if let Some(child) = guard.as_mut() {
            match child.try_wait() {
                Ok(Some(status)) => {
                    *guard = None;
                    Some(status)
                }
                Ok(None) => None,
                Err(e) => {
                    error!("Failed to poll engine exit status: {}", e);
                    None
                }
            }
        } else {
            // Already reaped
            Some(
                #[cfg(unix)]
                {
                    use std::os::unix::process::ExitStatusExt;
                    std::process::ExitStatus::from_raw(0)
                }
                #[cfg(not(unix))]
                {
                    // On Windows we cannot reconstruct ExitStatus easily;
                    // return a sentinel by using std::process::exit indirectly.
                    // This branch is reached only after we've already logged the exit.
                    return None;
                },
            )
        }
    }

    /// Terminate the engine process and wait for it to exit (up to
    /// [`CHILD_EXIT_TIMEOUT`]).
    pub async fn stop(&self) -> Result<()> {
        let mut guard = self.child.lock().await;
        if let Some(mut child) = guard.take() {
            info!("Stopping C++ engine (pid={})...", child.id());
            terminate_child(&mut child);

            // Spin-wait for exit with a timeout
            let deadline = Instant::now() + CHILD_EXIT_TIMEOUT;
            loop {
                match child.try_wait() {
                    Ok(Some(status)) => {
                        info!("C++ engine exited: {}", status);
                        return Ok(());
                    }
                    Ok(None) => {}
                    Err(e) => {
                        warn!("Error waiting for engine exit: {}", e);
                        break;
                    }
                }
                if Instant::now() >= deadline {
                    warn!("C++ engine did not exit within {:?}; abandoning.", CHILD_EXIT_TIMEOUT);
                    break;
                }
                tokio::time::sleep(Duration::from_millis(100)).await;
            }
        }
        Ok(())
    }
}

// ---------------------------------------------------------------------------
// PythonWorker
// ---------------------------------------------------------------------------

/// Owns the Python AI worker child process.
pub struct PythonWorker {
    child: Arc<Mutex<Option<Child>>>,
    script_path: PathBuf,
}

impl PythonWorker {
    /// Resolve and spawn the Python worker.
    ///
    /// `python_exe`: path to the Python interpreter (e.g. `python` or a venv
    /// `python.exe`). `script_path`: absolute path to `main_hybrid.py`.
    ///
    /// The engine MUST be running and its IPC endpoint available before calling
    /// this method.
    pub async fn start(python_exe: &Path, script_path: &Path) -> Result<Self> {
        info!("Starting Python worker: {:?} {:?}", python_exe, script_path);

        if !script_path.exists() {
            return Err(anyhow!(
                "Python worker script not found: {:?}. \
                 Ensure the GLIDE AI source tree is present.",
                script_path
            ));
        }

        let child = Command::new(python_exe)
            .arg(script_path)
            .stdin(Stdio::null())
            .stdout(Stdio::inherit())
            .stderr(Stdio::inherit())
            .spawn()
            .with_context(|| {
                format!(
                    "Failed to spawn Python worker with interpreter {:?}. \
                     Ensure Python 3.10+ is installed and pywin32 is available.",
                    python_exe
                )
            })?;

        info!("Python worker spawned (pid={}).", child.id());

        Ok(Self {
            child: Arc::new(Mutex::new(Some(child))),
            script_path: script_path.to_path_buf(),
        })
    }

    /// Check if the worker process has exited unexpectedly.
    pub async fn poll_exit(&self) -> Option<std::process::ExitStatus> {
        let mut guard = self.child.lock().await;
        if let Some(child) = guard.as_mut() {
            match child.try_wait() {
                Ok(Some(status)) => {
                    *guard = None;
                    Some(status)
                }
                Ok(None) => None,
                Err(e) => {
                    error!("Failed to poll Python worker exit status: {}", e);
                    None
                }
            }
        } else {
            None
        }
    }

    /// Terminate the Python worker and wait for it to exit.
    pub async fn stop(&self) -> Result<()> {
        let mut guard = self.child.lock().await;
        if let Some(mut child) = guard.take() {
            info!("Stopping Python worker (pid={})...", child.id());
            terminate_child(&mut child);

            let deadline = Instant::now() + CHILD_EXIT_TIMEOUT;
            loop {
                match child.try_wait() {
                    Ok(Some(status)) => {
                        info!("Python worker exited: {}", status);
                        return Ok(());
                    }
                    Ok(None) => {}
                    Err(e) => {
                        warn!("Error waiting for Python worker exit: {}", e);
                        break;
                    }
                }
                if Instant::now() >= deadline {
                    warn!("Python worker did not exit within {:?}; abandoning.", CHILD_EXIT_TIMEOUT);
                    break;
                }
                tokio::time::sleep(Duration::from_millis(100)).await;
            }
        }
        Ok(())
    }
}

// ---------------------------------------------------------------------------
// Supervisor loop
// ---------------------------------------------------------------------------

/// Monitors the engine and worker; if either exits, stops the other and logs
/// the failure. Returns once both have stopped or the monitor task is cancelled.
///
/// `engine` and `worker` are consumed so the caller cannot touch them after
/// this returns.
pub async fn run_supervisor(engine: EngineProcess, worker: PythonWorker) {
    info!("Supervisor: monitoring engine and Python worker.");

    loop {
        tokio::time::sleep(Duration::from_secs(1)).await;

        let engine_exit = engine.poll_exit().await;
        let worker_exit = worker.poll_exit().await;

        match (engine_exit, worker_exit) {
            (Some(status), _) => {
                error!(
                    "C++ engine exited unexpectedly ({}). \
                     Stopping Python worker and disabling input.",
                    status
                );
                if let Err(e) = worker.stop().await {
                    warn!("Error stopping Python worker after engine exit: {}", e);
                }
                break;
            }
            (_, Some(status)) => {
                error!(
                    "Python worker exited unexpectedly ({}). \
                     Stopping C++ engine to ensure all held input is released.",
                    status
                );
                if let Err(e) = engine.stop().await {
                    warn!("Error stopping engine after worker exit: {}", e);
                }
                break;
            }
            (None, None) => {
                // Both still running — continue monitoring.
            }
        }
    }

    info!("Supervisor: both processes have stopped.");
}

// ---------------------------------------------------------------------------
// Platform-specific child termination
// ---------------------------------------------------------------------------

/// Send a graceful stop signal to the child process.
///
/// Windows: TerminateProcess (no SIGTERM equivalent for console apps).
/// POSIX:   SIGTERM.
fn terminate_child(child: &mut Child) {
    #[cfg(windows)]
    {
        // On Windows, kill() sends TerminateProcess.
        if let Err(e) = child.kill() {
            warn!("Failed to terminate child process: {}", e);
        }
    }
    #[cfg(unix)]
    {
        use std::os::unix::process::CommandExt;
        // Send SIGTERM for graceful shutdown; the child can handle it.
        let pid = child.id() as i32;
        unsafe {
            libc::kill(pid, libc::SIGTERM);
        }
    }
}
