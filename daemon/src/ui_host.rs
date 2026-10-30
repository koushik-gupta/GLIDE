//! The window and the tray.
//!
//! This module is what makes GestureFlow an application rather than a web page
//! that happens to run on localhost. It owns two things that must live on
//! Windows' UI thread:
//!
//!   · the tray icon, which is how the user reaches the app at all — the
//!     daemon normally starts hidden, so the tray is the entry point;
//!   · the settings window, a real WebView2 window pointed at the daemon's own
//!     loopback UI.
//!
//! Threading: Win32 requires the thread that creates a window to pump its
//! message loop, so the whole tao event loop runs on the process's main thread
//! and the tokio runtime (API server, engine supervision) runs on a worker
//! thread. That inversion is performed in `main.rs`.
//!
//! Why a window and not a browser tab: a tab is a document, with a URL bar, a
//! history, and a close button that kills the app. A boot-time utility needs a
//! window whose close button only hides it, and which the tray can bring back.

use anyhow::{Context, Result};
use std::sync::Arc;
use tao::event::{Event, StartCause, WindowEvent};
use tao::event_loop::{ControlFlow, EventLoopBuilder};
use tao::window::WindowBuilder;
use tokio::sync::RwLock;
use tracing::{info, warn};
use tray_icon::menu::{CheckMenuItem, Menu, MenuEvent, MenuId, MenuItem, PredefinedMenuItem};
use tray_icon::{Icon, TrayIconBuilder, TrayIconEvent};

use crate::autostart;
use crate::config::AppConfig;

/// Messages from the tray into the event loop. Both the tray and its menu
/// deliver events on their own channels, so they are forwarded here to be
/// handled on the UI thread, where the window lives.
enum UserEvent {
    Menu(MenuId),
    Tray(TrayIconEvent),
}

/// Menu item ids, resolved by comparison against the ids the events carry.
struct Ids {
    open: MenuId,
    pause: MenuId,
    resume: MenuId,
    autostart: MenuId,
    quit: MenuId,
}

/// A 32×32 reticle, drawn in code.
///
/// Generated rather than loaded from disk: `assets/icons/` is empty, and an app
/// whose tray icon is a missing-file error is worse than one whose tray icon is
/// a plain ring. Cobalt ring, solid centre, transparent elsewhere — the same
/// mark the rail shows in the window.
fn reticle_rgba(size: u32) -> Vec<u8> {
    let mut rgba = Vec::with_capacity((size * size * 4) as usize);
    let centre = size as f32 / 2.0;
    let ring_outer = centre * 0.84;
    let ring_inner = centre * 0.58;
    let dot = centre * 0.30;

    for y in 0..size {
        for x in 0..size {
            let dx = x as f32 + 0.5 - centre;
            let dy = y as f32 + 0.5 - centre;
            let distance = (dx * dx + dy * dy).sqrt();

            // A cheap one-pixel feather: Windows draws this at 16px most of the
            // time, and a hard edge there reads as a jagged blob.
            let ring_alpha = (ring_outer - distance).min(distance - ring_inner).clamp(0.0, 1.0);
            let dot_alpha = (dot - distance).clamp(0.0, 1.0);

            let pixel = if dot_alpha > 0.0 {
                [37u8, 99, 235, (dot_alpha * 255.0) as u8]
            } else if ring_alpha > 0.0 {
                [107u8, 155, 255, (ring_alpha * 230.0) as u8]
            } else {
                [0, 0, 0, 0]
            };

            rgba.extend_from_slice(&pixel);
        }
    }

    rgba
}

/// POST a fire-and-forget action to our own API.
///
/// Hand-rolled rather than pulling in an HTTP client: this is one request to
/// 127.0.0.1 whose response nobody reads. A blocking TCP write is the honest
/// amount of machinery for that.
fn post_action(port: u16, action: &str) {
    use std::io::Write;
    use std::net::TcpStream;

    let result = (|| -> std::io::Result<()> {
        let mut stream = TcpStream::connect(("127.0.0.1", port))?;
        stream.write_all(
            format!(
                "POST /api/action/{action} HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nContent-Length: 0\r\nConnection: close\r\n\r\n"
            )
            .as_bytes(),
        )?;
        stream.flush()
    })();

    match result {
        Ok(()) => info!("tray: sent {action} to the daemon"),
        Err(err) => warn!("tray: could not reach the settings API to {action}: {err}"),
    }
}

/// Run the tray and the settings window. Blocks the calling thread, which must
/// be the process's main thread.
pub fn run(config: Arc<RwLock<AppConfig>>, open_window_on_start: bool) -> Result<()> {
    let event_loop = EventLoopBuilder::<UserEvent>::with_user_event().build();

    let window = WindowBuilder::new()
        .with_title("GestureFlow")
        .with_inner_size(tao::dpi::LogicalSize::new(1180.0, 820.0))
        .with_min_inner_size(tao::dpi::LogicalSize::new(900.0, 600.0))
        .with_visible(open_window_on_start)
        .build(&event_loop)
        .context("failed to create the settings window")?;

    let rgba = reticle_rgba(32);
    if let Ok(icon) = tao::window::Icon::from_rgba(rgba.clone(), 32, 32) {
        window.set_window_icon(Some(icon));
    }

    let port = config.blocking_read().daemon_port;
    info!("window: loading http://127.0.0.1:{port}/");

    let webview = wry::WebViewBuilder::new()
        .with_url(format!("http://127.0.0.1:{port}/"))
        // The UI is same-origin with the API, so it needs nothing relaxed to
        // reach it — no CORS escape hatch, no injected shim.
        .with_background_color((8, 9, 12, 255))
        .build(&window)
        .context("failed to create the WebView2 view")?;

    // ── Tray ────────────────────────────────────────────────────────────────
    let menu = Menu::new();
    let open_item = MenuItem::new("Open GestureFlow", true, None);
    let pause_item = MenuItem::new("Pause tracking", true, None);
    let resume_item = MenuItem::new("Resume tracking", true, None);
    // The checkmark is read from the registry once, at startup, and is the
    // window's own source of truth for this setting.
    let autostart_item =
        CheckMenuItem::new("Start with Windows", true, autostart::is_enabled(), None);
    let quit_item = MenuItem::new("Quit", true, None);

    menu.append_items(&[
        &open_item,
        &PredefinedMenuItem::separator(),
        &pause_item,
        &resume_item,
        &PredefinedMenuItem::separator(),
        &autostart_item,
        &PredefinedMenuItem::separator(),
        &quit_item,
    ])
    .context("failed to build the tray menu")?;

    let ids = Ids {
        open: open_item.id().clone(),
        pause: pause_item.id().clone(),
        resume: resume_item.id().clone(),
        autostart: autostart_item.id().clone(),
        quit: quit_item.id().clone(),
    };

    if let Err(err) = TrayIconBuilder::new()
        .with_menu(Box::new(menu))
        .with_tooltip("GestureFlow — hand tracking")
        .with_icon(Icon::from_rgba(rgba, 32, 32).expect("generated RGBA is always a valid icon"))
        .build()
    {
        // A missing tray icon is worth a warning, not a crash: the window and
        // the API still work, and taking the whole daemon down because the
        // shell refused an icon would be the worse failure.
        warn!("could not create the tray icon: {err}");
    }

    // Forward both event sources onto the UI thread.
    let menu_proxy = event_loop.create_proxy();
    MenuEvent::set_event_handler(Some(move |event: MenuEvent| {
        let _ = menu_proxy.send_event(UserEvent::Menu(event.id));
    }));

    let tray_proxy = event_loop.create_proxy();
    TrayIconEvent::set_event_handler(Some(move |event: TrayIconEvent| {
        let _ = tray_proxy.send_event(UserEvent::Tray(event));
    }));

    let autostart_for_loop = autostart_item.clone();

    event_loop.run(move |event, _target, control_flow| {
        *control_flow = ControlFlow::Wait;

        match event {
            Event::NewEvents(StartCause::Init) => {
                info!(
                    "GestureFlow window {}",
                    if open_window_on_start { "open" } else { "hidden in the tray" }
                );
                // The webview must outlive the loop; holding it here keeps it
                // alive for the process's lifetime.
                let _ = &webview;
            }

            Event::UserEvent(UserEvent::Menu(id)) => {
                if id == ids.open {
                    window.set_visible(true);
                    window.set_minimized(false);
                    window.set_focus();
                } else if id == ids.pause {
                    post_action(port, "pause");
                } else if id == ids.resume {
                    post_action(port, "resume");
                } else if id == ids.autostart {
                    // The checkmark has already flipped in the menu; the
                    // registry follows it, and is rolled back if it refuses.
                    if autostart_for_loop.is_checked() {
                        match autostart::enable() {
                            Ok(command) => info!("autostart enabled: {command}"),
                            Err(err) => {
                                warn!("autostart could not be enabled: {err}");
                                autostart_for_loop.set_checked(false);
                            }
                        }
                    } else if let Err(err) = autostart::disable() {
                        warn!("autostart could not be disabled: {err}");
                        autostart_for_loop.set_checked(true);
                    }
                } else if id == ids.quit {
                    info!("quit requested from the tray");
                    std::process::exit(0);
                }
            }

            Event::UserEvent(UserEvent::Tray(TrayIconEvent::DoubleClick { .. })) => {
                window.set_visible(true);
                window.set_focus();
            }

            // Closing the window hides it. The engine keeps running, which is
            // the entire premise of a boot-time gesture utility.
            //
            // tao 0.37 hands the decision to the application: `CloseRequested`
            // carries no veto flag, and the window survives unless something
            // asks it not to. So there is nothing to prevent — hiding it here
            // *is* the close behaviour, and Quit from the tray is the only way
            // out of the process.
            Event::WindowEvent {
                event: WindowEvent::CloseRequested,
                ..
            } => {
                window.set_visible(false);
                info!("window hidden (still running in the tray)");
            }

            _ => {}
        }
    });
}
