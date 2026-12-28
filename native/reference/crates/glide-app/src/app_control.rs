//! Carries out spoken or typed commands that control GLIDE itself.
use glide_core::{AppCommand, AppConfig, SteeringHub};
use glide_voice::VoiceEngine;
use parking_lot::RwLock;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::Arc;
use std::time::Duration;
use tokio::sync::broadcast::error::RecvError;

pub fn spawn(
    rt: &tokio::runtime::Runtime,
    hub: &SteeringHub,
    voice: VoiceEngine,
    config: Arc<RwLock<AppConfig>>,
    open_window: Arc<AtomicBool>,
) {
    let mut commands = hub.subscribe_app_commands();
    rt.spawn(async move {
        loop {
            let command = match commands.recv().await {
                Ok(command) => command,
                Err(RecvError::Lagged(_)) => continue,
                Err(RecvError::Closed) => break,
            };
            match command {
                AppCommand::StopListening => {
                    // The model can ask for this while the user is still talking. Hear them out.
                    for _ in 0..150 {
                        if voice.ui_state().partial_transcript.trim().is_empty() { break; }
                        tokio::time::sleep(Duration::from_millis(100)).await;
                    }
                    voice.stop_listening();
                }
                AppCommand::HideNotch | AppCommand::ShowNotch => {
                    let changed = {
                        let mut config = config.write();
                        set_notch(&mut config, command).then(|| config.clone())
                    };
                    if let Some(Err(e)) = changed.map(|config| config.save()) {
                        tracing::warn!("Could not save the notch setting: {e:#}");
                    }
                }
                AppCommand::OpenWindow => open_window.store(true, Ordering::SeqCst),
            }
            crate::notch::wake();
        }
    });
}

/// Returns whether the setting changed.
fn set_notch(config: &mut AppConfig, command: AppCommand) -> bool {
    let hide = command == AppCommand::HideNotch;
    std::mem::replace(&mut config.hide_notch, hide) != hide
}

#[test]
fn notch_commands_change_the_setting_once() {
    let mut config = AppConfig::default();
    assert!(!set_notch(&mut config, AppCommand::ShowNotch), "already visible");
    assert!(set_notch(&mut config, AppCommand::HideNotch) && config.hide_notch);
    assert!(!set_notch(&mut config, AppCommand::HideNotch), "nothing to save the second time");
    assert!(set_notch(&mut config, AppCommand::ShowNotch) && !config.hide_notch);
}

#[test]
#[ignore = "writes the settings file: point APPDATA at a temporary folder first"]
fn commands_reach_the_microphone_the_saved_settings_and_the_window() {
    let rt = tokio::runtime::Runtime::new().unwrap();
    let hub = SteeringHub::new();
    let voice = VoiceEngine::start(AppConfig::default().voice, hub.clone());
    let config = Arc::new(RwLock::new(AppConfig::default()));
    let open = Arc::new(AtomicBool::new(false));
    spawn(&rt, &hub, voice.clone(), Arc::clone(&config), Arc::clone(&open));
    voice.start_listening();

    let commands = glide_core::app_command::parse("Stop listening, hide the notch and open GLIDE").unwrap();
    assert!(hub.send_app_commands(&commands));
    for _ in 0..50 {
        if open.load(Ordering::SeqCst) { break; }
        std::thread::sleep(Duration::from_millis(100));
    }
    assert!(open.load(Ordering::SeqCst));
    assert!(!voice.is_listening());
    assert!(config.read().hide_notch && AppConfig::load().hide_notch);
}
