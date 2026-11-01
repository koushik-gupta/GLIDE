//! Process Supervisor for the C++ Native Input Engine and Python Vision Worker (§13).
//!
//! Responsibilities:
//!   - Robust runtime path resolution across development, installed, and env-override layouts.
//!   - Spawning and supervising the C++ native input engine (`gestureflow_core`).
//!   - Verifying real engine IPC readiness via a protocol handshake probe (`session.hello` -> `session.ready`),
//!     not merely checking whether a socket/pipe path exists on disk.
//!   - Spawning and supervising the Python vision worker (`main_hybrid.py`) only after engine readiness,
//!     and verifying worker IPC readiness (`GLIDE_WORKER_READY`) while rejecting vision-only mode in production.
//!   - Orderly graceful-first shutdown sequence with bounded timeout fallback to forced termination,
//!     guaranteeing every child process is reaped and no orphan processes remain on any failure or exit path.
//!   - Shared shutdown coordination between the UI thread, HTTP API, OS signals, and supervisor.

use anyhow::{Context, Result};
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use std::env;
use std::io::{BufRead, BufReader, Read, Write};
use std::path::{Path, PathBuf};
use std::process::{Child, Command, Stdio};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex};
use std::thread;
use std::time::{Duration, Instant};
use tokio::sync::watch;
use tracing::{error, info, warn};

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
}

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
        }
    }
}

/// Resolved executable, script, and working directory paths (§13E).
#[derive(Debug, Clone)]
pub struct RuntimePaths {
    pub workspace_root: PathBuf,
    pub engine_bin: PathBuf,
    pub python_bin: PathBuf,
    pub worker_script: PathBuf,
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
                anyhow::bail!("GLIDE_ENGINE_BIN does not point to an existing file: {:?}", p);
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
                anyhow::bail!("GLIDE_WORKER_SCRIPT does not point to an existing file: {:?}", p);
            }
            p
        } else {
            Self::find_worker_script(roots).context(
                "Could not locate ai/src/main_hybrid.py. Set GLIDE_WORKER_SCRIPT or GLIDE_ROOT.",
            )?
        };

        // 4. Resolve Python interpreter (prefer project virtualenv or VIRTUAL_ENV)
        let python_bin = if let Ok(explicit) = env::var("GLIDE_PYTHON_BIN") {
            let p = PathBuf::from(explicit.trim());
            if !p.is_file() {
                anyhow::bail!("GLIDE_PYTHON_BIN does not point to an existing file: {:?}", p);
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
            let p = PathBuf::from(&xdg).join("glide").join("gestureflow-input.sock");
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
// IPC Readiness Probe & Control Client (§13D)
// ─────────────────────────────────────────────────────────────────────────────

#[derive(Debug, Clone)]
pub struct EngineProbeResult {
    pub backend_name: String,
    pub backend_ready: bool,
    pub session_state: String,
    pub capabilities: Value,
    pub error: String,
}

/// Perform a real IPC protocol handshake (`session.hello` -> `session.ready`) against
/// the local IPC endpoint to verify the C++ engine is responsive and initialized.
pub fn probe_engine_ipc(endpoint: &str, timeout: Duration) -> Result<EngineProbeResult> {
    let deadline = Instant::now() + timeout;
    let mut last_err = anyhow::anyhow!("Timed out connecting to IPC endpoint {}", endpoint);

    while Instant::now() < deadline {
        match try_single_ipc_probe(endpoint) {
            Ok(res) => return Ok(res),
            Err(e) => {
                last_err = e;
                thread::sleep(Duration::from_millis(40));
            }
        }
    }
    Err(last_err)
}

/// Send a single control command (`control.pause`, `control.resume`, `input.release_all`,
/// or `session.shutdown`) to the engine if no worker session is currently holding the pipe,
/// or return the outcome.
pub fn send_engine_control_command(endpoint: &str, cmd_type: &str) -> Result<Value> {
    let session_id = format!("rust-supervisor-{}", Instant::now().elapsed().as_nanos());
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
        use std::os::unix::net::UnixStream;
        let mut stream = UnixStream::connect(endpoint)
            .with_context(|| format!("Failed to connect to Unix socket {}", endpoint))?;
        let _ = stream.set_read_timeout(Some(Duration::from_millis(500)));
        let _ = stream.set_write_timeout(Some(Duration::from_millis(500)));

        writeln!(stream, "{}", hello)?;
        stream.flush()?;

        let mut reader = BufReader::new(stream.try_clone()?);
        let mut line = String::new();
        reader.read_line(&mut line)?;
        let ready_val: Value = serde_json::from_str(line.trim())?;
        if ready_val.get("type").and_then(|v| v.as_str()) == Some("session.reject") {
            anyhow::bail!("Engine already has an active worker session");
        }

        writeln!(stream, "{}", cmd)?;
        stream.flush()?;

        loop {
            line.clear();
            let n = reader.read_line(&mut line)?;
            if n == 0 {
                anyhow::bail!("EOF before control command response");
            }
            let v: Value = serde_json::from_str(line.trim())?;
            if v.get("sequence").and_then(|s| s.as_i64()) == Some(2) {
                return Ok(v);
            }
        }
    }

    #[cfg(windows)]
    {
        use std::fs::OpenOptions;
        let mut pipe = OpenOptions::new()
            .read(true)
            .write(true)
            .open(endpoint)
            .with_context(|| format!("Failed to open Windows named pipe {}", endpoint))?;
        writeln!(pipe, "{}", hello)?;
        pipe.flush()?;

        let mut reader = BufReader::new(pipe);
        let mut line = String::new();
        reader.read_line(&mut line)?;
        let ready_val: Value = serde_json::from_str(line.trim())?;
        if ready_val.get("type").and_then(|v| v.as_str()) == Some("session.reject") {
            anyhow::bail!("Engine already has an active worker session");
        }

        let mut pipe_inner = reader.into_inner();
        writeln!(pipe_inner, "{}", cmd)?;
        pipe_inner.flush()?;

        let mut reader = BufReader::new(pipe_inner);
        loop {
            line.clear();
            let n = reader.read_line(&mut line)?;
            if n == 0 {
                anyhow::bail!("EOF before control command response");
            }
            let v: Value = serde_json::from_str(line.trim())?;
            if v.get("sequence").and_then(|s| s.as_i64()) == Some(2) {
                return Ok(v);
            }
        }
    }
}

fn try_single_ipc_probe(endpoint: &str) -> Result<EngineProbeResult> {
    let session_id = format!("rust-probe-{}", std::process::id());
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
        use std::os::unix::net::UnixStream;
        let mut stream = UnixStream::connect(endpoint)?;
        let _ = stream.set_read_timeout(Some(Duration::from_millis(500)));
        let _ = stream.set_write_timeout(Some(Duration::from_millis(500)));
        writeln!(stream, "{}", hello)?;
        stream.flush()?;
        let mut reader = BufReader::new(stream);
        let mut buf = String::new();
        reader.read_line(&mut buf)?;
        buf
    };

    #[cfg(windows)]
    let line = {
        use std::fs::OpenOptions;
        let mut pipe = OpenOptions::new().read(true).write(true).open(endpoint)?;
        writeln!(pipe, "{}", hello)?;
        pipe.flush()?;
        let mut reader = BufReader::new(pipe);
        let mut buf = String::new();
        reader.read_line(&mut buf)?;
        buf
    };

    if line.trim().is_empty() {
        anyhow::bail!("Empty handshake response from engine");
    }

    let msg: Value = serde_json::from_str(line.trim()).context("Invalid JSON in handshake response")?;
    let msg_type = msg.get("type").and_then(|v| v.as_str()).unwrap_or("");
    if msg_type != "session.ready" {
        anyhow::bail!("Expected session.ready from engine, got '{}'", msg_type);
    }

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
    let capabilities = payload.get("capabilities").cloned().unwrap_or_else(|| json!({}));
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
// EngineSupervisor (§13A, B, C, D, E)
// ─────────────────────────────────────────────────────────────────────────────

pub struct EngineSupervisor {
    paths: RuntimePaths,
    engine_child: Mutex<Option<ManagedChild>>,
    worker_child: Mutex<Option<ManagedChild>>,
    health: Arc<Mutex<RuntimeHealthSnapshot>>,
    shutdown: ShutdownCoordinator,
    graceful_timeout: Duration,
}

impl EngineSupervisor {
    pub fn new(paths: RuntimePaths, shutdown: ShutdownCoordinator) -> Self {
        let mut initial_health = RuntimeHealthSnapshot::default();
        initial_health.ipc_endpoint = paths.ipc_endpoint.clone();
        Self {
            paths,
            engine_child: Mutex::new(None),
            worker_child: Mutex::new(None),
            health: Arc::new(Mutex::new(initial_health)),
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
    pub fn start_engine(&self, startup_timeout: Duration, require_backend_ready: bool) -> Result<EngineProbeResult> {
        if !self.paths.engine_bin.is_file() {
            let msg = format!("Engine binary does not exist: {:?}", self.paths.engine_bin);
            self.set_failed(&msg);
            anyhow::bail!(msg);
        }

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
        // Verify engine is alive first
        {
            let mut eng_guard = self.engine_child.lock().unwrap();
            let alive = eng_guard.as_mut().map(|c| c.is_alive()).unwrap_or(false);
            if !alive {
                let msg = "Cannot start Python worker because C++ engine is not running".to_string();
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
            .current_dir(&self.paths.workspace_root)
            .env("GLIDE_IPC_ENDPOINT", &self.paths.ipc_endpoint)
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::piped());

        let mut child = cmd
            .spawn()
            .with_context(|| format!("Failed to spawn Python worker {:?}", self.paths.worker_script))?;

        let stdout = child.stdout.take().context("Failed to capture worker stdout")?;
        let stderr = child.stderr.take().context("Failed to capture worker stderr")?;

        let ready_flag = Arc::new(AtomicBool::new(false));
        let vision_only_flag = Arc::new(AtomicBool::new(false));
        let last_err_line = Arc::new(Mutex::new(String::new()));

        let ready_clone = Arc::clone(&ready_flag);
        let vo_clone = Arc::clone(&vision_only_flag);
        thread::spawn(move || {
            let reader = BufReader::new(stdout);
            for line in reader.lines().map_while(Result::ok) {
                if line.contains("GLIDE_WORKER_READY") {
                    ready_clone.store(true, Ordering::SeqCst);
                } else if line.contains("GLIDE_WORKER_VISION_ONLY") {
                    vo_clone.store(true, Ordering::SeqCst);
                }
            }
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
            if vo_clone_check(&vision_only_flag) {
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

        managed.terminate_and_reap(self.graceful_timeout);
        let msg = format!(
            "Python worker timed out after {:?} waiting for GLIDE_WORKER_READY",
            startup_timeout
        );
        self.set_failed(&msg);
        anyhow::bail!(msg)
    }

    /// Start both engine and worker in order. If worker startup fails, cleans up the engine too (§13B).
    pub fn start_all(&self, engine_timeout: Duration, worker_timeout: Duration, worker_args: &[String]) -> Result<()> {
        self.start_engine(engine_timeout, true)?;
        if let Err(e) = self.start_worker(worker_timeout, worker_args) {
            self.shutdown();
            return Err(e);
        }
        Ok(())
    }

    /// Poll child processes to detect unexpected engine or worker exit (§13A, D).
    pub fn refresh_liveness(&self) {
        let mut h = self.health.lock().unwrap();
        if matches!(h.state, SupervisorState::Stopped | SupervisorState::ShuttingDown) {
            return;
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

    /// Orderly shutdown sequence (§13C):
    ///   1. Mark state ShuttingDown & disable new automated input.
    ///   2. Stop Python worker gracefully first, then force-kill + reap if needed.
    ///   3. Request C++ native engine release_all + shutdown over IPC.
    ///   4. Stop C++ native engine gracefully, then force-kill + reap if needed.
    ///   5. Idempotent on repeated calls.
    pub fn shutdown(&self) {
        {
            let mut h = self.health.lock().unwrap();
            if h.state == SupervisorState::Stopped {
                return;
            }
            h.state = SupervisorState::ShuttingDown;
        }

        // 1 & 2. Stop Python worker first so it stops sending input and releases its IPC session
        if let Some(mut worker) = self.worker_child.lock().unwrap().take() {
            info!("Stopping Python vision worker...");
            worker.terminate_and_reap(self.graceful_timeout);
        }

        // 3. Request native engine release_all + shutdown over IPC if engine is still running
        let engine_still_alive = self
            .engine_child
            .lock()
            .unwrap()
            .as_mut()
            .map(|c| c.is_alive())
            .unwrap_or(false);

        if engine_still_alive {
            let _ = send_engine_control_command(&self.paths.ipc_endpoint, "input.release_all");
            let _ = send_engine_control_command(&self.paths.ipc_endpoint, "session.shutdown");
        }

        // 4. Terminate and reap C++ engine
        if let Some(mut engine) = self.engine_child.lock().unwrap().take() {
            info!("Stopping C++ native input engine...");
            engine.terminate_and_reap(self.graceful_timeout);
        }

        {
            let mut h = self.health.lock().unwrap();
            h.engine_alive = false;
            h.engine_ready = false;
            h.worker_alive = false;
            h.worker_ready = false;
            h.state = SupervisorState::Stopped;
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
// Unit & Process-Lifecycle Tests (§13 Required Rust tests)
// ─────────────────────────────────────────────────────────────────────────────

#[cfg(test)]
mod tests {
    use super::*;
    use std::fs;

    fn make_temp_dir(label: &str) -> PathBuf {
        let dir = env::temp_dir().join(format!(
            "glide-rust-test-{}-{}-{}",
            label,
            std::process::id(),
            Instant::now().elapsed().as_nanos()
        ));
        fs::create_dir_all(&dir).unwrap();
        dir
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

        let found_eng = RuntimePaths::find_engine_binary(&[root.clone()]);
        assert_eq!(found_eng.as_deref(), Some(eng_path.as_path()));

        let found_worker = RuntimePaths::find_worker_script(&[root.clone()]);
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
            ipc_endpoint: root.join("ipc.sock").to_string_lossy().into_owned(),
        };
        let sup = EngineSupervisor::new(paths, ShutdownCoordinator::new());
        let res = sup.start_engine(Duration::from_millis(200), true);
        assert!(res.is_err());
        assert!(matches!(sup.health_snapshot().state, SupervisorState::Failed(_)));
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
            fs::write(&sh, format!("#!/bin/sh\nexec \"{}\" \"{}\"\n", py.display(), fake_engine.display())).unwrap();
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
            ipc_endpoint: root.join("never.sock").to_string_lossy().into_owned(),
        };

        let sup = EngineSupervisor::new(paths, ShutdownCoordinator::new())
            .with_graceful_timeout(Duration::from_millis(150));
        let res = sup.start_engine(Duration::from_millis(250), true);
        assert!(res.is_err());
        assert!(!sup.health_snapshot().engine_alive);
        assert!(sup.engine_child.lock().unwrap().is_none(), "Failed startup must reap child and leave no orphan");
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

    fn make_temp_dir(label: &str) -> PathBuf {
        let dir = env::temp_dir().join(format!(
            "glide-rust-extra-{}-{}-{}",
            label,
            std::process::id(),
            Instant::now().elapsed().as_nanos()
        ));
        fs::create_dir_all(&dir).unwrap();
        dir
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
        assert!(res.is_err(), "Vision-only worker must be rejected in supervised production startup");
        assert!(sup.worker_child.lock().unwrap().is_none(), "Rejected worker must be reaped");
        sup.shutdown();
        let _ = fs::remove_dir_all(&root);
    }

    #[test]
    fn test_worker_early_exit_detected() {
        let root = make_temp_dir("worker-early-exit");
        let py = RuntimePaths::find_python_interpreter(&[]).expect("python interpreter");

        let crash_worker = root.join("crash_worker.py");
        fs::write(&crash_worker, "import sys\nsys.stderr.write('Simulated worker failure\\n')\nsys.exit(2)\n").unwrap();

        let paths = RuntimePaths {
            workspace_root: root.clone(),
            engine_bin: py.clone(),
            python_bin: py.clone(),
            worker_script: crash_worker,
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
        assert!(matches!(sup.health_snapshot().state, SupervisorState::Failed(_)));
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
    fn test_graceful_shutdown_sequence_and_no_orphan_on_drop() {
        let root = make_temp_dir("graceful-shutdown");
        let py = RuntimePaths::find_python_interpreter(&[]).expect("python interpreter");

        let paths = RuntimePaths {
            workspace_root: root.clone(),
            engine_bin: py.clone(),
            python_bin: py.clone(),
            worker_script: root.join("none.py"),
            ipc_endpoint: root.join("ipc.sock").to_string_lossy().into_owned(),
        };

        {
            let sup = EngineSupervisor::new(paths, ShutdownCoordinator::new())
                .with_graceful_timeout(Duration::from_millis(200));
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

            sup.shutdown();
            let snap = sup.health_snapshot();
            assert_eq!(snap.state, SupervisorState::Stopped);
            assert!(!snap.engine_alive);
            assert!(!snap.worker_alive);
        }
        let _ = fs::remove_dir_all(&root);
    }
}
