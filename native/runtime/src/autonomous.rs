//! One voice engine, steering queue and harness for the lifetime of the desktop session.
use crate::confirm::{ConfirmOutcome, ConfirmRequest, request_human_confirmation_live};
use anyhow::{Result, ensure};
use glide_agent::{AgentHarness, ToolExecutor};
use glide_core::{AppConfig, ProviderKind, SteerSignal, SteeringHub, TraceStore};
use glide_cursor::{AppCatalog, CursorAnimator, DiveLensStore, emergency_release_all_inputs};
use glide_providers::ProviderEngine;
use glide_uia::{UiaEngine, UiaEventWatcher};
use glide_voice::{VoiceEngine, audience};

use std::{sync::Arc, time::Duration};

fn stop(hub: &SteeringHub) {
    hub.request_cancel();
    emergency_release_all_inputs();
}

struct Cleanup(SteeringHub);
impl Drop for Cleanup {
    fn drop(&mut self) {
        stop(&self.0);
    }
}

pub fn config() -> AppConfig {
    let mut cfg = AppConfig::load();
    cfg.confirm_dialog_enabled = true;
    if let Ok(entries) = std::env::var("GLIDE_PRIVATE") {
        cfg.excluded_apps.extend(
            entries
                .split(';')
                .map(str::trim)
                .filter(|x| !x.is_empty())
                .map(String::from),
        );
    }
    cfg
}

fn settings(
    mut cfg: AppConfig,
    provider: &str,
    model: String,
    fast: Option<String>,
    key: String,
    limit: usize,
    allow_mouse: bool,
) -> Result<AppConfig> {
    let reflex = glide_providers::discover_local_reflex();
    let vision = glide_providers::discover_onejev();
    eprintln!(
        "Local reflex: {} / Vision: {}",
        reflex.summary(),
        vision.summary()
    );
    ensure!((1..=10).contains(&limit), "invalid step limit");
    let kind = match provider {
        "groq" | "ollama" | "lmstudio" => ProviderKind::OpenAiByok,
        _ => ProviderKind::from_id(provider).ok_or_else(|| anyhow::anyhow!("unknown provider"))?,
    };
    let model = if model.trim().is_empty() {
        fast.clone().filter(|m| !m.trim().is_empty())
            .or_else(|| cfg.default_models.get(&kind).map(|(m, _)| m.clone()))
            .or_else(|| glide_providers::discovery::fallback_models(&kind).into_iter().next().map(|m| m.id))
            .ok_or_else(|| anyhow::anyhow!("No model configured for {provider}"))?
    } else { model };
    cfg = AppConfig {
        provider: kind,
        model,
        max_steps: limit,
        confirm_dialog_enabled: true,
        pointer_independent_mode: !allow_mouse,
        local_reflex_enabled: reflex.is_ready(),
        onejev_enabled: vision.is_ready(),
        network_health_monitoring: matches!(provider, "openai" | "groq" | "gemini" | "anthropic" | "freebuff"),

        accounts: Vec::new(),
        byok: Default::default(),
        ..cfg
    };
    if ProviderKind::all_byos().contains(&cfg.provider) {
        return Ok(cfg);
    }
    let (label, base) = match provider {
        "anthropic" | "freebuff" => {
            ensure!(!key.trim().is_empty(), "Missing provider credential");
            if cfg.provider == ProviderKind::AnthropicByok {
                cfg.byok.anthropic_api_key = key;
            } else {
                cfg.byok.freebuff_api_key = key;
            }
            return Ok(cfg);
        }
        "openai" => ("OpenAI", "https://api.openai.com/v1"),
        "groq" => {
            cfg.byok.fallback_model = fast
                .as_deref()
                .filter(|m| !m.is_empty() && *m != cfg.model)
                .map(str::to_owned);
            ("Groq", "https://api.groq.com/openai/v1")
        }
        "gemini" => {
            ensure!(!key.trim().is_empty(), "Missing provider credential");
            cfg.byok.gemini_api_key = key;
            cfg.byok.fallback_model = fast.filter(|m| m.starts_with("gemini-") && *m != cfg.model);
            cfg.byok.endpoint_label = Some("Gemini");
            return Ok(cfg);
        }
        "ollama" => ("Ollama", "http://127.0.0.1:11434/v1"),
        "lmstudio" => ("LM Studio", "http://127.0.0.1:1234/v1"),
        _ => anyhow::bail!("unknown provider"),
    };
    cfg.byok.endpoint_label = Some(label);
    cfg.byok.openai_base_url = base.into();
    cfg.byok.openai_api_key = if cfg.byok.openai_base_url.starts_with("http://127.0.0.1:") {
        "local".into()
    } else {
        ensure!(!key.is_empty(), "Missing provider credential");
        key
    };
    Ok(cfg)
}

fn prepare(event: &mut glide_core::SteerEvent, continuing: bool) -> Option<bool> {
    use glide_voice::steerer::{
        DormantWakeDecision, classify_dormant_wake, classify_speech_signal,
    };
    let greeting = audience::greeting(&event.text);
    match classify_dormant_wake(&event.text, "GLIDE") {
        DormantWakeDecision::AmbiguousBare if greeting => return Some(true),
        DormantWakeDecision::Direct { command } => {
            event.text = command;
            event.word_count = event.text.split_whitespace().count();
            event.stable_prefix = event.text.clone();
        }
        DormantWakeDecision::None if continuing && !audience::side_conversation(&event.text)
            && (audience::follow_up(&event.text) || audience::can_steer_early(&event.text, true)) => {}
        _ => return None,
    }
    event.signal = classify_speech_signal(&event.text);
    event.text_changed = true;
    Some(greeting || !audience::can_steer_early(&event.text, true))
}

pub async fn run(model: glide_core::SpeechModel, vulkan: bool, key: String, vision_key: String) -> Result<()> {
    use std::env::var;
    let seconds: u64 = var("GLIDE_TIMEOUT")?.parse()?;
    ensure!((10..=300).contains(&seconds), "invalid timeout");
    let mut cfg = settings(
        config(),
        &var("GLIDE_PROVIDER")?,
        var("GLIDE_REASONING_MODEL").unwrap_or_default(),
        var("GLIDE_FAST_MODEL").ok(),
        key,
        var("GLIDE_MAX_AGENT_STEPS")?.parse()?,
        var("GLIDE_ALLOW_MOUSE").as_deref() == Ok("1"),
    )?;
    if cfg.byok.endpoint_label == Some("Groq") && !vision_key.trim().is_empty() {
        ensure!(var("GLIDE_VISION_PROVIDER").unwrap_or_else(|_| "gemini".into())
            .eq_ignore_ascii_case("gemini"), "Expected Gemini as the vision provider");
        let model = var("GLIDE_VISION_MODEL").ok()
            .filter(|m| !m.is_empty() && !std::path::Path::new(m).is_file())
            .unwrap_or_else(|| "gemini-2.5-flash".into());
        ensure!(model.starts_with("gemini-") && model.bytes().all(|c| c.is_ascii_alphanumeric()
            || b"-._".contains(&c)), "Invalid Gemini vision model");
        cfg.byok.vision = Some(glide_core::config::GeminiVision { key: vision_key, model });
    }
    let feedback = var("GLIDE_FEEDBACK").ok();
    cfg.voice.feedback_mode = match feedback.as_deref() {
        Some("brief") => glide_core::VoiceFeedbackMode::Brief,
        Some("conversation") => glide_core::VoiceFeedbackMode::Conversational,
        _ => glide_core::VoiceFeedbackMode::Silent,
    };
    ensure!(cfg.voice.enabled, "Voice disabled in native settings");
    let root = super::pack(model)?;
    cfg.voice.transcribe_dll_path = root.join("transcribe.dll").to_string_lossy().into_owned();
    cfg.voice.stt_model_path = root.join(model.file_name()).to_string_lossy().into_owned();
    cfg.voice.vad_model_path = root.join("silero_vad.onnx").to_string_lossy().into_owned();
    cfg.voice.use_vulkan = vulkan;
    for path in [
        &cfg.voice.stt_model_path,
        &cfg.voice.vad_model_path,
        &cfg.voice.transcribe_dll_path,
    ] {
        ensure!(
            std::path::Path::new(path).is_file(),
            "Missing voice pack file: {path}"
        );
    }
    std::panic::set_hook(Box::new(|_| {
        emergency_release_all_inputs();
    }));
    let hub = SteeringHub::new();
    let _cleanup = Cleanup(hub.clone());
    let mut events = hub.subscribe();
    let mut commands = hub.subscribe_app_commands();
    let uia = UiaEngine::start()?.with_exclusions(cfg.excluded_apps.clone());
    let apps = AppCatalog::new_indexed();
    let cursor = CursorAnimator::start(hub.clone(), cfg.human_override_enabled)?;
    let watcher = UiaEventWatcher::start(
        uia.clone(),
        hub.clone(),
        cfg.dom_debounce_ms,
        tokio::runtime::Handle::current(),
    )?;
    let credential = match &cfg.provider {
        ProviderKind::GeminiByok => cfg.api().gemini_api_key.as_str(),
        ProviderKind::AnthropicByok => cfg.api().anthropic_api_key.as_str(),
        ProviderKind::FreebuffByok => cfg.api().freebuff_api_key.as_str(),
        ProviderKind::OpenAiByok => cfg.api().openai_api_key.as_str(),
        _ => "",
    };
    let log = crate::conversation::Conversation::open(credential);
    let voice = VoiceEngine::start_with_observer(cfg.voice.clone(), hub.clone(),
        log.as_ref().map(|l| l.observer()));
    // Only marked presentation lines go to the island. Never speak runtime diagnostics.
    let emit = |kind: &str, text: &str| {
        let mut clean = text.to_owned();
        for secret in [credential, cfg.byok.vision.as_ref().map_or("", |v| v.key.as_str())] {
            if !secret.is_empty() { clean = clean.replace(secret, "[redacted]"); }
        }
        if feedback.is_some() {
            println!("GLIDE\t{kind}\t{}", serde_json::Value::String(clean));
        } else if matches!(kind, "reply" | "error") {
            println!("{clean}");
        }
    };
    emit("model", &cfg.model);
    let speak = |text: &str| {
        let duration = (text.chars().count() as u64 * 75 + 500).min(40_000);
        let _ = voice.speech_guard().begin_utterance(text, duration);
        emit("reply", text);
        std::time::Instant::now() + Duration::from_millis(duration)
    };
    let mut speech_end = std::time::Instant::now();
    let corrector = voice.corrector().clone();
    corrector.set_installed_apps(apps.search(None, 200).into_iter().map(|a| a.name).collect());
    let mut executor =
        ToolExecutor::new(uia.clone(), Some(cursor), apps).with_uia_signal(watcher.change_signal());
    let confirm = {
        let voice = voice.clone();
        let hub = hub.clone();
        Arc::new(move |action: &str, target: &str, detail: &str| {
            if hub.is_cancelled() || hub.is_paused() {
                return false;
            }
            let request = ConfirmRequest {
                action: action.into(),
                target: target.into(),
                detail: detail.into(),
            };
            request_human_confirmation_live(&request, Some(voice.clone()), Some(hub.clone()))
                == ConfirmOutcome::Approved
        })
    };
    let prompt = confirm.clone();
    executor.voice_prompt = Some(Arc::new(move |target| {
        let (tx, rx) = tokio::sync::oneshot::channel();
        let ask = prompt.clone();
        tokio::task::spawn_blocking(move || {
            if !tx.is_closed() && ask("Confirm action", &target, "") {
                let _ = tx.send(());
            }
        });
        Ok(rx)
    }));
    let mut agent = AgentHarness::new(
        ProviderEngine::new(),
        executor,
        TraceStore::new(),
        hub.clone(),
    )
    .with_confirm_handler(move |action, target, detail| confirm(action, target, detail))
    .with_lens_store(DiveLensStore::new())
    .with_context_sync(move |title, labels| corrector.set_visible_labels(title, labels))
    .with_dom_watch_flag(watcher.active_flag());
    agent
        .observer
        .spawn_event_refresher(uia.clone(), watcher.change_signal());

    // The tracking host holds the write end open. No commands, keys or audio traverse it.
    let (closed, mut shutdown) = tokio::sync::oneshot::channel();
    let owner = hub.clone();
    std::thread::spawn(move || {
        use std::io::Read;
        let _ = std::io::stdin().read(&mut [0]);
        stop(&owner);
        let _ = closed.send(());
    });
    let mut active_session = None;
    let mut last_completed = None::<std::time::Instant>;
    voice.start_listening();
    let result = async {
        let mut health = tokio::time::interval(Duration::from_millis(250));
        loop {
            let mut initial = tokio::select! {
                biased;
                _ = &mut shutdown => break,
                _ = health.tick() => {
                    if voice.speech_guard().is_speaking() && std::time::Instant::now() >= speech_end {
                        voice.speech_guard().finish_utterance();
                    }
                    if let Some(error) = voice.ui_state().last_error { anyhow::bail!("{error}"); }
                    continue;
                }
                cmd = commands.recv() => {
                    if matches!(cmd?, glide_core::AppCommand::StopListening) {voice.stop_listening();}
                    continue;
                }
                event = events.recv() => {
                    let event = event?;
                    // Drain stale finals already queued before the previous run took ownership.
                    // Leave other requests and stop signals in their original order.
                    if hub.duplicate_voice(&event) { continue; }
                    event
                },
            };
            if initial.signal == SteerSignal::Stop {
                voice.speech_guard().cancel_on_barge_in();
                emit("stop", "Stopped");
                last_completed = None;
                active_session = None;
                emergency_release_all_inputs();
                continue;
            }
            if initial.is_user_intent() && !initial.is_final && audience::addressed(&initial.text)
                && voice.speech_guard().cancel_on_barge_in() {
                emit("interrupt", "");
            }
            if !initial.is_user_intent() || !initial.is_final || initial.text.trim().is_empty()
                || initial.queued_epoch != Some(hub.cancel_epoch()) { continue; }
            let continuing = last_completed.is_some_and(|t| t.elapsed() < Duration::from_secs(120));
            if !continuing {
                active_session = None;
            }
            if super::voice_route::skip(&initial, &hub, cfg.onejev_enabled,
                    glide_providers::jev::is_aside(&initial.text)).await { continue; }
            let original = initial.clone();
            let Some(reply_only) = prepare(&mut initial, continuing) else { continue };
            let greeting = reply_only && audience::greeting(&original.text);
            if !greeting && initial.signal == SteerSignal::PrepareSession { continue; }
            if initial.queued_epoch != Some(hub.cancel_epoch()) { continue; }
            voice.speech_guard().cancel_on_barge_in();
            emit("interrupt", "");
            if greeting {
                let message = "Hi! I'm doing well. How can I help?";
                hub.begin_voice_turn(&original);
                if let Some(log) = &log {
                    log.begin(initial.utterance.unwrap_or_default(), original.raw_transcript.as_deref().unwrap_or(&original.text), &initial.text);
                    log.reply(message, true);
                }
                speech_end = speak(message);
                hub.finish_voice_turn();
                last_completed = Some(std::time::Instant::now());
                continue;
            }
            if cfg.provider == ProviderKind::GeminiByok
                && let Some(wait) = agent.providers.gemini_cooldown(&cfg.model, cfg.api())
                && !matches!(glide_agent::controller::decide(&initial, None, Some(&agent.executor.apps)),
                    glide_agent::controller::ControllerDecision::ExecuteLocal { has_trailing_clause: false, .. }
                    | glide_agent::controller::ControllerDecision::AnswerStatus
                    | glide_agent::controller::ControllerDecision::Stop
                    | glide_agent::controller::ControllerDecision::Hold { .. })
            {
                let message = format!("Gemini cooling down. Retry in {}s.", wait.as_secs_f64().ceil());
                if let Some(log) = &log {
                    log.begin(initial.utterance.unwrap_or_default(), initial.raw_transcript.as_deref().unwrap_or(&initial.text), &initial.text);
                    log.reply(&message, false);
                }
                emit("error", &message);
                continue;
            }
            hub.reset_for_run();
            let window = uia.foreground_window_info().await?;
            if cfg.is_app_excluded(&window.process_name, &window.title) {
                active_session = None;
                last_completed = None;
                emit("error", "Private application excluded");
                continue;
            }
            if hub.is_cancelled() || initial.queued_epoch != Some(hub.cancel_epoch()) { continue; }
            hub.begin_voice_turn(&original);
            if let Some(log) = &log {
                log.begin(initial.utterance.unwrap_or_default(), initial.raw_transcript.as_deref().unwrap_or(&initial.text), &initial.text);
            }
            agent.executor.bind_voice_request(&initial.text, reply_only,
                                              hub.clone(), hub.intent_generation());
            let outcome = tokio::select! {
                biased;
                _ = &mut shutdown => {
                    if let Some(log) = &log { log.reply("Session closed", false); }
                    break;
                }
                _ = hub.cancelled() => {
                    emit("stop", "Stopped");
                    if let Some(log) = &log { log.reply("Stopped", false); }
                    None
                }
                _ = tokio::time::sleep(Duration::from_secs(seconds)) => {
                    stop(&hub);
                    if let Some(log) = &log { log.reply("Task timed out", false); }
                    emit("error", "Task timed out");
                    None
                }
                result = agent.run_with_events(initial, cfg.clone(), None, active_session.as_ref(), &mut events) =>
                    match result {
                        Ok(outcome) => Some(outcome),
                        Err(error) => {
                            let mut message = error.to_string();
                            if !credential.is_empty() {
                                message = message.replace(credential, "[redacted]");
                            }
                            if let Some(log) = &log { log.reply(&message, false); }
                            emit("error", &format!("Task failed: {message}"));
                            None
                        }
                    }
            };
            hub.finish_voice_turn();
            if outcome.is_none() {
                events = hub.subscribe();
            }
            emergency_release_all_inputs();
            if let Some(ref outcome) = outcome {
                if let Some(log) = &log { log.reply(&outcome.summary, outcome.success); }
                if !hub.is_cancelled() {
                    speech_end = speak(&outcome.summary);
                }
            }
            last_completed = (!hub.is_cancelled()).then(std::time::Instant::now);
            active_session = outcome.filter(|o| o.success && !hub.is_cancelled());
        }
        Ok(())
    }.await;
    stop(&hub);
    voice.shutdown();
    agent.shutdown_local_reflex().await;
    glide_providers::jev::shutdown_local().await;
    if let Some(cursor) = &agent.executor.cursor {
        cursor.shutdown();
    }
    result
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn groq_has_its_own_label_and_same_endpoint_fallback() {
        let make = |provider: &str| {
            settings(
                AppConfig::default(),
                provider,
                "large".into(),
                Some("small".into()),
                "dummy".into(),
                4,
                false,
            )
            .unwrap()
        };
        let cfg = make("groq");
        assert_eq!(cfg.provider_label(), "Groq");
        assert!(cfg.model_pill_label().starts_with("Groq"));
        assert_eq!(cfg.api().fallback_model.as_deref(), Some("small"));
        assert!(make("openai").api().fallback_model.is_none());
    }

    #[test]
    fn local_backend_has_no_cloud_credentials_or_keyboard_prompt() {
        let make = |allow| {
            let mut base = AppConfig::default();
            base.excluded_apps.push("Hidden".into());
            settings(
                base,
                "ollama",
                "test".into(),
                None,
                "dummy".into(),
                4,
                allow,
            )
            .unwrap()
        };
        let cfg = make(false);
        assert_eq!(cfg.api().openai_api_key, "local");
        assert!(cfg.is_app_excluded("Hidden.exe", ""));
        assert!(cfg.confirm_dialog_enabled);
        assert!(cfg.pointer_independent_mode);
        assert!(!make(true).pointer_independent_mode);
        assert!(cfg.streaming_execution && cfg.dom_event_steering);
        assert!(!cfg.network_health_monitoring);
    }

    #[test]
    fn addressed_turns_preserve_whole_goals_and_reply_only() {
        for prefix in ["Hey, GLIDE,", "Okay, Glide", "Hey! Glide,", "OK. GLIDE,"] {
            for goal in [
                "click",
                "Draft a reply but don't send it",
                "Invert the selection",
                "open the Report",
            ] {
                let mut ev = glide_core::SteerEvent::voice_final(goal, 1);
                assert_eq!(prepare(&mut ev, false), None);
                ev.text = format!("{prefix} {goal}");
                assert!(prepare(&mut ev, false).is_some());
                assert_eq!(ev.text, goal);
                assert_eq!(ev.stable_prefix, goal);
            }
        }
        for (goal, expected) in [
            ("Hey GLIDE, how are you?", Some(true)),
            ("Glide open the report", Some(false)),
            ("I told him to open Notepad yesterday.", None),
        ] {
            let mut ev = glide_core::SteerEvent::utterance_end(goal, 4, 2);
            assert_eq!(prepare(&mut ev, true), expected);
        }
    }

    #[test]
    fn pause_and_correction_fence_old_work_and_stop_is_terminal() {
        let hub = SteeringHub::new();
        let mut events = hub.subscribe();
        hub.set_paused(true);
        assert!(hub.is_paused());
        let generation = hub.bump_intent_generation();
        hub.send(
            glide_core::SteerEvent::voice_final("actually use the second one", 5)
                .with_intent_generation(generation),
        );
        let edit = events.try_recv().unwrap();
        assert_eq!(edit.text, "actually use the second one");
        assert_eq!(edit.intent_generation, generation);
        hub.set_paused(false);
        assert!(!hub.is_paused());
        hub.request_cancel();
        assert!(hub.is_cancelled());
        assert_ne!(edit.queued_epoch, Some(hub.cancel_epoch()));
        assert!(hub.intent_generation() > generation);
    }
}
