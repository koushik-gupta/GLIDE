//! GestureFlow Daemon — Entry Point (§13)
//!
//! Coordinates:
//!   1. Shared ShutdownCoordinator across the UI event loop, HTTP API server,
//!      OS signals, and child process supervisor (never hangs waiting on Ctrl+C).
//!   2. EngineSupervisor starting and monitoring the C++ native input engine and
//!      Python vision worker in strict readiness order.
//!   3. Local HTTP Settings API server (127.0.0.1:8787).
//!   4. System tray and settings window on the main thread.

mod autostart;
mod config;
pub mod engine_supervisor;
mod ipc;
mod ui_host;

use anyhow::Result;
use std::sync::Arc;
use std::time::Duration;
use tokio::sync::RwLock;
use tracing::{error, info, warn};
use tracing_subscriber::EnvFilter;

use crate::config::AppConfig;
use crate::engine_supervisor::{EngineSupervisor, RuntimePaths, ShutdownCoordinator};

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
    tracing_subscriber::fmt()
        .with_env_filter(
            EnvFilter::try_from_default_env().unwrap_or_else(|_| EnvFilter::new("info")),
        )
        .init();

    let start_hidden = std::env::args().any(|arg| arg == "--tray");
    if start_hidden {
        hide_console();
    }

    info!(
        "GestureFlow Daemon v{} starting ({})...",
        env!("CARGO_PKG_VERSION"),
        if start_hidden { "tray" } else { "interactive" }
    );

    let config = Arc::new(RwLock::new(AppConfig::load_or_default()));
    // Pass the persisted voice runtime settings to EngineSupervisor without
    // changing its public constructor or coupling it to Tokio's config lock.
    {
        let cfg = config.blocking_read();
        std::env::set_var("GLIDE_VOICE_ENABLED", if cfg.voice.enabled { "1" } else { "0" });
        std::env::set_var("GLIDE_VOICE_START_MUTED", if cfg.voice.start_muted { "1" } else { "0" });
        std::env::set_var("GLIDE_VOICE_MODEL", &cfg.voice.model_name);
        std::env::set_var("GLIDE_VOICE_COMPUTE_TYPE", &cfg.voice.compute_type);
        std::env::set_var("GLIDE_VOICE_CPU_THREADS", cfg.voice.cpu_threads.to_string());
        std::env::set_var("GLIDE_VOICE_MAX_RESTARTS", cfg.voice.max_restarts_per_minute.to_string());
    }
    let shutdown = ShutdownCoordinator::new();

    // Resolve paths and create the process supervisor
    let supervisor: Option<Arc<EngineSupervisor>> = match RuntimePaths::resolve() {
        Ok(paths) => {
            info!(
                "Resolved runtime paths: engine={:?}, worker={:?}, ipc={}",
                paths.engine_bin, paths.worker_script, paths.ipc_endpoint
            );
            Some(Arc::new(EngineSupervisor::new(paths, shutdown.clone())))
        }
        Err(err) => {
            warn!("Runtime paths could not be fully resolved at startup: {err}");
            None
        }
    };

    // Spawn background thread to start C++ engine + Python worker and monitor liveness
    if let Some(ref sup) = supervisor {
        let sup_clone = Arc::clone(sup);
        let shutdown_clone = shutdown.clone();
        std::thread::Builder::new()
            .name("gestureflow-supervisor".into())
            .spawn(move || {
                if let Err(err) =
                    sup_clone.start_all(Duration::from_secs(8), Duration::from_secs(12), &[])
                {
                    warn!("Initial runtime startup did not complete: {err}");
                }
                while !shutdown_clone.is_triggered() {
                    sup_clone.refresh_liveness();
                    std::thread::sleep(Duration::from_millis(250));
                }
                sup_clone.shutdown();
            })
            .expect("failed to spawn supervisor thread");
    }

    // Spawn Tokio runtime thread with shared shutdown cancellation (§13A)
    let api_config = Arc::clone(&config);
    let api_supervisor = supervisor.clone();
    let runtime_shutdown = shutdown.clone();
    let runtime_thread = std::thread::Builder::new()
        .name("gestureflow-runtime".into())
        .spawn(move || -> Result<()> {
            let runtime = tokio::runtime::Builder::new_multi_thread()
                .enable_all()
                .build()?;

            runtime.block_on(async move {
                let port = api_config.read().await.daemon_port;
                let mut shutdown_rx = runtime_shutdown.subscribe();

                let server_config = Arc::clone(&api_config);
                let server_sup = api_supervisor.clone();
                let server_shutdown = runtime_shutdown.clone();
                tokio::spawn(async move {
                    if let Err(err) =
                        ipc::api_server::start(server_config, server_sup, server_shutdown, port)
                            .await
                    {
                        error!("API server error: {err}");
                    }
                });

                info!("Settings API server started on http://127.0.0.1:{port}");

                // Wait for either OS Ctrl+C OR UI/tray/API shutdown signal (§13A)
                tokio::select! {
                    _ = tokio::signal::ctrl_c() => {
                        runtime_shutdown.trigger("OS Ctrl+C signal");
                    }
                    _ = shutdown_rx.changed() => {
                        info!("Runtime thread received shared shutdown signal.");
                    }
                }
                Ok(())
            })
        })
        .expect("failed to spawn the runtime thread");

    // Run UI on the main thread
    info!("Starting tray and settings window...");
    let ui_res = ui_host::run(Arc::clone(&config), shutdown.clone(), !start_hidden);

    // Ensure shared shutdown signal is triggered when UI exits for any reason (§13A)
    shutdown.trigger("UI event loop exited");

    // Orderly shutdown of worker and C++ engine before process exit (§13C)
    if let Some(ref sup) = supervisor {
        sup.shutdown();
    }

    let _ = runtime_thread.join();
    info!("GestureFlow Daemon shutdown complete.");
    ui_res
}
