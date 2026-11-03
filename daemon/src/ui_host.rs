//! The window and the tray (§13A).
//!
//! Integrates with ShutdownCoordinator so selecting Quit in the tray or
//! receiving an external shutdown signal cleanly exits the UI event loop
//! (ControlFlow::Exit) instead of calling std::process::exit(0) and leaving
//! orphan worker/engine processes behind.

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
use crate::engine_supervisor::ShutdownCoordinator;

enum UserEvent {
    Menu(MenuId),
    Tray(TrayIconEvent),
    ShutdownRequested,
}

struct Ids {
    open: MenuId,
    pause: MenuId,
    resume: MenuId,
    autostart: MenuId,
    quit: MenuId,
}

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

            let ring_alpha = (ring_outer - distance)
                .min(distance - ring_inner)
                .clamp(0.0, 1.0);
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

pub fn run(
    config: Arc<RwLock<AppConfig>>,
    shutdown: ShutdownCoordinator,
    open_window_on_start: bool,
) -> Result<()> {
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
        .with_background_color((8, 9, 12, 255))
        .build(&window)
        .context("failed to create the WebView view")?;

    let menu = Menu::new();
    let open_item = MenuItem::new("Open GestureFlow", true, None);
    let pause_item = MenuItem::new("Pause tracking", true, None);
    let resume_item = MenuItem::new("Resume tracking", true, None);
    let autostart_item = CheckMenuItem::new("Start at login", true, autostart::is_enabled(), None);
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
        warn!("could not create the tray icon: {err}");
    }

    let menu_proxy = event_loop.create_proxy();
    MenuEvent::set_event_handler(Some(move |event: MenuEvent| {
        let _ = menu_proxy.send_event(UserEvent::Menu(event.id));
    }));

    let tray_proxy = event_loop.create_proxy();
    TrayIconEvent::set_event_handler(Some(move |event: TrayIconEvent| {
        let _ = tray_proxy.send_event(UserEvent::Tray(event));
    }));

    // Forward external shutdown signals (Ctrl+C, fatal crash, API quit) into the UI event loop
    let shutdown_proxy = event_loop.create_proxy();
    let shutdown_watcher = shutdown.clone();
    std::thread::spawn(move || {
        while !shutdown_watcher.is_triggered() {
            std::thread::sleep(std::time::Duration::from_millis(100));
        }
        let _ = shutdown_proxy.send_event(UserEvent::ShutdownRequested);
    });

    let autostart_for_loop = autostart_item.clone();

    event_loop.run(move |event, _target, control_flow| {
        *control_flow = ControlFlow::Wait;

        match event {
            Event::NewEvents(StartCause::Init) => {
                info!(
                    "GestureFlow window {}",
                    if open_window_on_start {
                        "open"
                    } else {
                        "hidden in the tray"
                    }
                );
                let _ = &webview;
            }

            Event::UserEvent(UserEvent::ShutdownRequested) => {
                info!("UI event loop exiting on shared shutdown signal");
                *control_flow = ControlFlow::Exit;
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
                    shutdown.trigger("tray Quit menu selected");
                    *control_flow = ControlFlow::Exit;
                }
            }

            Event::UserEvent(UserEvent::Tray(TrayIconEvent::DoubleClick { .. })) => {
                window.set_visible(true);
                window.set_focus();
            }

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
