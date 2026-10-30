//! GestureFlow Daemon — Entry Point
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
//!   · tokio (the API server, and later engine supervision) wants an async
//!     runtime and does not care which thread it lives on;
//!   · Win32 requires the thread that creates a window to pump that window's
//!     message loop, and the tray icon shares the same rule.
//!
//! So the async runtime goes on a worker thread and the UI — tray plus WebView2
//! window — owns the main thread. Getting this backwards produces the classic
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
mod ipc;
mod ui_host;

use anyhow::Result;
use std::sync::Arc;
use tokio::sync::RwLock;
use tracing::{error, info};
use tracing_subscriber::EnvFilter;

use crate::config::AppConfig;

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
    // ── Logging ───────────────────────────────────────────────────────────────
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

    // ── Config ────────────────────────────────────────────────────────────────
    let config = Arc::new(RwLock::new(AppConfig::load_or_default()));
    info!("Config loaded.");

    // ── Async half, on its own thread ─────────────────────────────────────────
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

                // Keep the runtime alive; the daemon ends when the tray says so.
                tokio::signal::ctrl_c().await.ok();
                Ok(())
            })
        })
        .expect("failed to spawn the runtime thread");

    // ── UI half, on the main thread ───────────────────────────────────────────
    info!("Starting tray and settings window...");
    ui_host::run(Arc::clone(&config), !start_hidden)?;

    // `ui_host::run` only returns if the event loop exits on its own, which
    // normally happens through the tray's Quit item.
    let _ = runtime_thread.join();
    info!("GestureFlow Daemon shutting down.");
    Ok(())
}
