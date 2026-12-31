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

// A blocked Win32 call cannot be cancelled by dropping a Tokio future. Never
// reset the hub under a detached worker. The tracking host replaces this process.
fn restart(hub: &SteeringHub, log: Option<&crate::conversation::Conversation>, reason: &'static str) -> ! {
    use std::sync::atomic::{AtomicBool, Ordering};
    static EXITING: AtomicBool = AtomicBool::new(false);
    if EXITING.swap(true, Ordering::SeqCst) {
        std::thread::sleep(Duration::from_millis(400));
        std::process::exit(75);
    }
    // A driver or a panic while holding an input lock must not trap recovery itself.
    let _ = std::thread::Builder::new().spawn(|| {
        std::thread::sleep(Duration::from_millis(500));
        std::process::exit(75);
    });
    stop(hub);
    if let Some(log) = log { log.abort(reason); }
    emergency_release_all_inputs();
    std::process::exit(75)
}

struct Deadline(std::sync::mpsc::Sender<()>, Option<std::thread::JoinHandle<()>>);

impl Drop for Deadline {
    fn drop(&mut self) {
        // No watchdog from the previous turn may observe the next turn's Stop.
        let _ = self.0.send(());
        if let Some(worker) = self.1.take() { let _ = worker.join(); }
    }
}

fn watch_turn(hub: SteeringHub, log: Option<Arc<crate::conversation::Conversation>>, seconds: u64,
    status: Arc<parking_lot::RwLock<glide_agent::LiveStatus>>)
    -> std::io::Result<Deadline>
{
    use std::sync::mpsc::{channel, RecvTimeoutError};
    let budget = Duration::from_secs(seconds);
    let mut deadline = std::time::Instant::now() + budget;
    let (guard, done) = channel();
    let worker = std::thread::Builder::new().name("turn-deadline".into()).spawn(move || loop {
        let remaining = deadline.saturating_duration_since(std::time::Instant::now());
        match done.recv_timeout(remaining.min(Duration::from_millis(10))) {
            Err(RecvTimeoutError::Timeout) => {}
            _ => return,
        }
        #[cfg(windows)]
        {
            use windows::Win32::UI::Input::KeyboardAndMouse::{GetAsyncKeyState, VK_CONTROL, VK_SHIFT};
            if [VK_CONTROL.0, VK_SHIFT.0, b'Q' as u16].iter()
                .all(|&key| unsafe { GetAsyncKeyState(key as i32) < 0 }) {
                hub.request_cancel();
            }
        }
        // Only a verified board transition can renew the watchdog.
        if let Some(at) = status.try_read().and_then(|s| s.game_progress) {
            deadline = deadline.max(at + budget);
        }
        let expired = std::time::Instant::now() >= deadline;
        if expired || hub.is_cancelled() {
            if expired { hub.request_cancel(); }
            emergency_release_all_inputs();
            if expired {
                if let Some(log) = &log { log.abort("Task timed out"); }
            }
            // Let the harness unwind before resetting the shared cancellation flag.
            if matches!(done.recv_timeout(Duration::from_secs(3)), Err(RecvTimeoutError::Timeout)) {
                restart(&hub, log.as_deref(), "Native tool did not stop");
            }
            return;
        }
    })?;
    Ok(Deadline(guard, Some(worker)))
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
            cfg.byok.gemini_free_key = std::env::var("GLIDE_GEMINI_FREE_KEY").as_deref() == Ok("1");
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
    match classify_dormant_wake(&event.text, "GLIDE") {
        DormantWakeDecision::AmbiguousBare => return Some(true),
        DormantWakeDecision::Direct { command } => {
            event.text = command;
            event.word_count = event.text.split_whitespace().count();
            if event.is_final { event.stable_prefix = event.text.clone(); }
        }
        DormantWakeDecision::None if continuing && !audience::side_conversation(&event.text)
            && (audience::follow_up(&event.text) || audience::can_steer_early(&event.text, true)) => {}
        _ => return None,
    }
    event.signal = classify_speech_signal(&event.text);
    event.text_changed = true;
    Some(!audience::can_steer_early(&event.text, true))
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
    let pointer_context = cfg.pointer_context;
    let hub = SteeringHub::new().with_point_reader(move |text| {
        if !pointer_context || !glide_core::steer::pointing_question(text) { return None; }
        glide_cursor::lens::user_pointer()
    });
    let _cleanup = Cleanup(hub.clone());
    #[cfg(windows)]
    if !cfg.pointer_independent_mode {
        glide_cursor::input::monitor_takeover(hub.clone())?;
    }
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
    let log = crate::conversation::Conversation::open(credential, cfg.byok.vision.as_ref().map_or("", |v| v.key.as_str()));
    let log = log.map(Arc::new);
    let panic_log = log.as_ref().map(Arc::downgrade);
    let panic_hub = hub.clone();
    std::panic::set_hook(Box::new(move |_| {
        let log = panic_log.as_ref().and_then(std::sync::Weak::upgrade);
        stop(&panic_hub);
        if let Some(log) = log { log.abort("Native task panicked"); }
    }));
    let voice = VoiceEngine::start_with_observer(cfg.voice.clone(), hub.clone(),
        log.as_ref().map(|l| l.observer()));
    // Only marked presentation lines go to the island. Never speak runtime diagnostics.
    let redact = |text: &str| {
        let mut clean = text.to_owned();
        for secret in [credential, cfg.byok.vision.as_ref().map_or("", |v| v.key.as_str())] {
            if !secret.is_empty() { clean = clean.replace(secret, "[redacted]"); }
        }
        clean
    };
    let emit = |kind: &str, text: &str| {
        let clean = redact(text);
        if feedback.is_some() {
            println!("GLIDE\t{kind}\t{}", serde_json::Value::String(clean));
        } else if matches!(kind, "reply" | "error") {
            println!("{clean}");
        }
    };
    emit("model", &cfg.model);
    #[cfg(windows)]
    let speaker = crate::tts::Speaker::start(&tokio::runtime::Handle::current(), voice.clone());
    #[cfg(windows)]
    if cfg.voice.feedback_mode != glide_core::VoiceFeedbackMode::Silent
        && !crate::install::piper::ready(&crate::install::piper::directory()?) {
        emit("error", "Speech output pack missing. Run glide-native.exe install-tts.");
    }
    let speak = |text: &str| {
        emit("reply", text);
        #[cfg(windows)]
        speaker.read(&redact(text));
    };
    let corrector = voice.corrector().clone();
    corrector.set_installed_apps(apps.search(None, 200).into_iter().map(|a| a.name).collect());
    let executor =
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

    if cfg.local_reflex_enabled {
        let reflex_warm = agent.local_reflex.clone();
        tokio::spawn(async move {
            if glide_providers::discover_local_reflex().is_ready() && reflex_warm.warm_up().await.is_err() {
                eprintln!("Local Reflex warm-up failed");
            }
        });
    }
    if !cfg.provider.is_byok() {
        let providers = agent.providers.for_account(cfg.account_id(&cfg.provider))
            .with_cli_isolation(cfg.cli_isolation_enabled());
        let prompt = glide_agent::harness::standby_system_prompt(&cfg);
        let (kind, model, effort) = (cfg.provider.clone(), cfg.model.clone(), cfg.reasoning_effort);
        tokio::spawn(async move {
            if providers.warm_up_session(kind, &model, effort, &prompt).await.is_err() {
                eprintln!("Provider standby session unavailable");
            }
        });
    }

    // Only fixed-size paused-task IDs cross this pipe. EOF still stops the worker.
    let (closed, mut shutdown) = tokio::sync::oneshot::channel();
    let owner = hub.clone();
    let tasks = agent.clone();
    std::thread::spawn(move || {
        use std::io::Read;
        let mut id = [0u8; 16];
        let mut host = std::io::stdin().lock();
        while host.read_exact(&mut id).is_ok() {
            tasks.cancel_paused_task(glide_core::Uuid::from_bytes(id));
        }
        stop(&owner);
        let _ = closed.send(());
    });
    let mut active_session: Option<glide_agent::AgentRunOutcome> = None;
    let mut next_request = None;
    let mut last_completed = None::<std::time::Instant>;
    let mut preparation: Option<tokio::task::JoinHandle<()>> = None;
    let mut dispatched_partial = None;
    voice.start_listening();
    let result = async {
        let mut health = tokio::time::interval(Duration::from_millis(250));
        loop {
            let mut initial = tokio::select! {
                biased;
                _ = &mut shutdown => break,
                _ = health.tick() => {
                    if let Some(error) = voice.ui_state().last_error { anyhow::bail!("{error}"); }
                    continue;
                }
                cmd = commands.recv() => {
                    match cmd? {
                        glide_core::AppCommand::StopListening => voice.finish_listening(),
                        #[cfg(windows)]
                        glide_core::AppCommand::StopSpeaking => speaker.stop(),
                        glide_core::AppCommand::HideOutput => emit("interrupt", ""),
                        _ => {}
                    }
                    continue;
                }
                event = async {
                    match next_request.take() {
                        Some(request) => Ok(request),
                        None => events.recv().await,
                    }
                } => event?,
            };
            let routing_started = std::time::Instant::now();
            if initial.signal == SteerSignal::Stop {
                emergency_release_all_inputs();
                if let Some(task) = preparation.take() { task.abort(); }
                dispatched_partial = None;
                #[cfg(windows)]
                speaker.stop();
                emit("stop", "Stopped");
                last_completed = None;
                active_session = None;
                continue;
            }
            if initial.is_user_intent() && !initial.is_final && audience::addressed(&initial.text)
                && voice.speech_guard().cancel_on_barge_in() {
                emit("interrupt", "");
            }
            if initial.queued_epoch != Some(hub.cancel_epoch()) { continue; }
            if !initial.is_final && initial.signal == SteerSignal::PrepareSession {
                if preparation.as_ref().is_none_or(|task| task.is_finished()) {
                    let runner = agent.clone();
                    let settings = cfg.clone();
                    preparation = Some(tokio::spawn(async move {
                        runner.prepare_for_activation(&settings).await;
                    }));
                }
                continue;
            }
            if !initial.is_user_intent() || initial.text.trim().is_empty() { continue; }
            if initial.session.is_some() && active_session.as_ref().is_some_and(|s|
                s.latest_input.session != initial.session) {
                active_session = None;
                last_completed = None;
            }
            let utterance = (initial.session, initial.utterance);
            if !initial.text_changed && (!initial.is_final || dispatched_partial == Some(utterance)) { continue; }
            let continuing = last_completed.is_some_and(|t| t.elapsed() < Duration::from_secs(120));
            let bare = matches!(glide_voice::steerer::classify_dormant_wake(&initial.text, "GLIDE"),
                glide_voice::steerer::DormantWakeDecision::AmbiguousBare);
            let Some(reply_only) = prepare(&mut initial, continuing) else { continue };
            if !initial.is_final {
                use glide_agent::controller::{decide, ControllerDecision};
                if bare || reply_only || cfg.saves_model_requests()
                    || matches!(decide(&initial, None, Some(&agent.executor.apps)),
                        ControllerDecision::Stop | ControllerDecision::Hold { .. }
                        | ControllerDecision::WaitForSpeech { .. }
                        | ControllerDecision::RequireAuthorization { .. })
                {
                    continue;
                }
            }
            if initial.queued_epoch != Some(hub.cancel_epoch()) { continue; }
            hub.reset_for_run();
            if initial.queued_epoch != Some(hub.cancel_epoch()) { continue; }
            let timing = crate::conversation::Turn::new(initial.stt_final_ms);
            timing.route(routing_started.elapsed(), initial.speech_endpoint_ms);
            // Record only the id until UIA clears the foreground privacy check.
            if let Some(log) = &log { log.checking(initial.utterance.unwrap_or_default()); }
            let _deadline = watch_turn(hub.clone(), log.clone(), seconds, agent.live_status.clone())?;
            #[cfg(windows)]
            speaker.stop();
            emit("interrupt", "");
            let window = match glide_core::trace::VOICE_STAGE.scope(
                timing.observer(), uia.foreground_window_info()).await {
                Ok(window) => window,
                Err(_) => {
                    emergency_release_all_inputs();
                    last_completed = None;
                    if let Some(log) = &log { log.abort("Cannot inspect foreground window"); }
                    emit("error", "Cannot inspect foreground window");
                    continue;
                }
            };
            if cfg.is_app_excluded(&window.process_name, &window.title) {
                active_session = None;
                last_completed = None;
                if let Some(log) = &log { log.abort("Private application excluded"); }
                emit("error", "Private application excluded");
                continue;
            }
            if hub.is_cancelled() || initial.queued_epoch != Some(hub.cancel_epoch()) {
                if let Some(log) = &log { log.abort("Stopped"); }
                continue;
            }
            if let Some(log) = &log {
                log.begin(initial.utterance.unwrap_or_default(), initial.raw_transcript.as_deref().unwrap_or(&initial.text), &initial.text);
            }
            if bare {
                speak("Hi! How can I help?");
                if let Some(log) = &log { log.reply("Hi! How can I help?", true, &timing); }
                last_completed = Some(std::time::Instant::now());
                continue;
            }
            agent.executor.reply_only = reply_only;
            dispatched_partial = (!initial.is_final).then_some(utterance);
            let result = {
                let run = glide_core::trace::VOICE_STAGE.scope(timing.observer(),
                    agent.run_with_events(initial, cfg.clone(), None, active_session.as_ref(), &mut events));
                tokio::pin!(run);
                let mut updates = tokio::time::interval(Duration::from_millis(120));
                let mut shown = (String::new(), Vec::new());
                loop {
                    tokio::select! {
                        result = &mut run => break result,
                        _ = updates.tick(), if feedback.is_some() => {
                            let current = {
                                let Some(live) = agent.live_status.try_read() else { continue };
                                let caption = live.compact_tool().map_or("", |(_, text)| text);
                                let tasks = live.paused_tasks.iter().map(|t| (
                                    t.id.simple().to_string(), redact(&t.goal).chars().take(80).collect::<String>()
                                )).collect::<Vec<_>>();
                                (redact(caption), tasks)
                            };
                            if shown != current {
                                println!("GLIDE\ttasks\t{}", serde_json::json!(current));
                                shown = current;
                            }
                        }
                    }
                }
            };
            if feedback.is_some() { println!("GLIDE\ttasks\t[\"\",[]]"); }
            if hub.is_cancelled() {
                emergency_release_all_inputs();
                active_session = None;
                last_completed = None;
                if let Some(log) = &log { log.abort("Stopped"); }
                emit("stop", "Stopped");
                continue;
            }
            let mut outcome = match result {
                Ok(outcome) => Some(outcome),
                Err(error) => {
                    let message = redact(&error.to_string());
                    if cfg.provider == ProviderKind::OpenCode && message.contains(glide_providers::acp::FREE_LIMIT) {
                        speak(glide_providers::acp::FREE_LIMIT);
                    } else {
                        emit("error", &format!("Task failed: {message}"));
                    }
                    if let Some(log) = &log { log.reply("Task failed", false, &timing); }
                    None
                }
            };
            emergency_release_all_inputs();
            next_request = outcome.as_mut().and_then(|o| o.next_request.take());
            if let Some(ref outcome) = outcome {
                let summary = redact(&outcome.summary).split_whitespace().collect::<Vec<_>>().join(" ");
                let mut brief: String = summary.chars().take(500).collect();
                if brief.len() < summary.len() { brief.push('…'); }
                if next_request.is_none() { speak(&brief); }
                if let Some(log) = &log { log.reply(&brief, outcome.success, &timing); }
            }
            last_completed = (!hub.is_cancelled()).then(std::time::Instant::now);
            if outcome.is_some() { active_session = outcome; }
        }
        Ok(())
    }.await;
    stop(&hub);
    if let Some(task) = preparation { task.abort(); }
    #[cfg(windows)]
    speaker.stop();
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
