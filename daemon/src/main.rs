//! GestureFlow Daemon â€” Entry Point
//!
//! This daemon is responsible for:
//!   1. System tray icon (the app's real entry point)
//!   2. HTTP API server + the settings window it serves (localhost:8787)
//!   3. Config management (reads/writes gestureflow.json)
//!   4. Process lifecycle (spawning/stopping the Python AI + C++ engine)
//!   5. Start-at-boot registration
//!
//! # Threading
//!
//! The two halves of this process have opposite requirements, so the process
//! starts them on opposite threads:
//!
//!   Â· tokio (the API server, and later engine supervision) wants an async
//!     runtime and does not care which thread it lives on;
//!   Â· Win32 requires the thread that creates a window to pump that window's
//!     message loop, and the tray icon shares the same rule.
//!
//! So the async runtime goes on a worker thread and the UI â€” tray plus WebView2
//! window â€” owns the main thread. Getting this backwards produces the classic
//! "window opens and never responds" bug, because the message loop is starved
//! by the runtime.
//!
//! # Start-up behaviour
//!
//! `--tray` (what the boot entry registers) starts hidden: the engine comes up
//! and the window stays out of the way until the user asks for it. Launching
//! the executable directly means a person is trying to open the app, so the
//! window opens.

mod autostart;
mod config;
mod engine_supervisor;
mod ipc;
mod ui_host;

use anyhow::Result;
use std::sync::Arc;
use tokio::sync::RwLock;
use tracing::{error, info};
use tracing_subscriber::EnvFilter;

use crate::config::AppConfig;
use crate::engine_supervisor::{resolve_engine_path, EngineProcess, PythonWorker, run_supervisor};

/// Hide the console window attached to this process, if any.
///
/// The executable keeps the console subsystem so that running it from a
/// terminal still prints logs; only the boot entry has a reason to hide. When
/// there is no console attached (launched from a shortcut, or already headless)
/// `GetConsoleWindow` returns null and there is nothing to do.
#[cfg(windows)]
fn hide_console() {
    use windows_sys::Win32::System::Console::GetConsoleWindow;
    use windows_sys::Win32::UI::WindowsAndMessaging::{ShowWindow, SW_HIDE};

    unsafe {
        let console = GetConsoleWindow();
        if !console.is_null() {
            ShowWindow(console, SW_HIDE);
        }
    }
}

#[cfg(not(windows))]
fn hide_console() {}

fn main() -> Result<()> {
    // â”€â”€ Logging â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€
    tracing_subscriber::fmt()
        .with_env_filter(
            EnvFilter::try_from_default_env().unwrap_or_else(|_| EnvFilter::new("info")),
        )
        .init();

    // `--tray` is the boot entry's flag: the engine comes up, the window does
    // not. It is also the signal to take the console away, because a black
    // terminal snapping open at every login is the fastest way to make a
    // background utility feel like malware.
    let start_hidden = std::env::args().any(|arg| arg == "--tray");
    if start_hidden {
        hide_console();
    }

    info!(
        "GestureFlow Daemon v{} starting ({})...",
        env!("CARGO_PKG_VERSION"),
        if start_hidden { "tray" } else { "interactive" }
    );

    // â”€â”€ Config â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€
    let config = Arc::new(RwLock::new(AppConfig::load_or_default()));
    info!("Config loaded.");

    // â”€â”€ Async half, on its own thread â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€
    let api_config = Arc::clone(&config);
    let runtime_thread = std::thread::Builder::new()
        .name("gestureflow-runtime".into())
        .spawn(move || -> Result<()> {
            let runtime = tokio::runtime::Builder::new_multi_thread()
                .enable_all()
                .build()?;

            runtime.block_on(async move {
                let port = api_config.read().await.daemon_port;

                let server_config = Arc::clone(&api_config);
                tokio::spawn(async move {
                    if let Err(err) = ipc::api_server::start(server_config, port).await {
                        error!("API server error: {err}");
                    }
                });

                info!("Settings API server started on http://127.0.0.1:{port}");

                // --- Engine supervisor ---
                // Start C++ engine then Python worker.
                // If either fails, input is disabled but the daemon keeps running.
                match resolve_engine_path() {
                    Err(e) => error!(
                        "Cannot locate C++ engine: {}. Input disabled. Set GLIDE_ENGINE_PATH.",
                        e
                    ),
                    Ok(engine_path) => match EngineProcess::start(&engine_path).await {
                        Err(e) => error!("Failed to start C++ engine: {}. Input disabled.", e),
                        Ok(engine) => {
                            let python_exe = std::env::var("GLIDE_PYTHON_EXE")
                                .map(std::path::PathBuf::from)
                                .unwrap_or_else(|_| std::path::PathBuf::from(
                                    if cfg!(windows) { "python.exe" } else { "python3" }
                                ));
                            let script_path = std::env::var("GLIDE_WORKER_SCRIPT")
                                .map(std::path::PathBuf::from)
                                .unwrap_or_else(|_| {
                                    engine.engine_path()
                                        .parent()
                                        .unwrap_or(std::path::Path::new("."))
                                        .join("../../ai/src/main_hybrid.py")
                                });
                            match PythonWorker::start(&python_exe, &script_path).await {
                                Err(e) => {
                                    error!("Failed to start Python worker: {}", e);
                                    let _ = engine.stop().await;
                                }
                                Ok(worker) => {
                                    tokio::spawn(run_supervisor(engine, worker));
                                }
                            }
                        }
                    }
                }

                // Keep the runtime alive; the daemon ends when the tray says so.
                tokio::signal::ctrl_c().await.ok();
                Ok(())
            })
        })
        .expect("failed to spawn the runtime thread");

    // â”€â”€ UI half, on the main thread â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€
    info!("Starting tray and settings window...");
    ui_host::run(Arc::clone(&config), !start_hidden)?;

    // `ui_host::run` only returns if the event loop exits on its own, which
    // normally happens through the tray's Quit item.
    let _ = runtime_thread.join();
    info!("GestureFlow Daemon shutting down.");
    Ok(())
}
