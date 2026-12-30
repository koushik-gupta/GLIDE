//! One private pipe per live session. Planning, observation and dispatch stay in AgentHarness.
use super::{receive, send};
use anyhow::{Context, Result, ensure};
use glide_agent::{AgentHarness, ToolExecutor};
use glide_core::{AppConfig, ProviderKind, SteerEvent, SteeringHub, TraceStore};
use glide_cursor::{AppCatalog, CursorAnimator, DiveLensStore, emergency_release_all_inputs};
use glide_providers::ProviderEngine;
use glide_uia::{UiaEngine, UiaEventWatcher};
use glide_voice::ContextSpeechCorrector;
use serde_json::{Value, json};
use std::{io, thread, time::Duration};

// Forward tool activity from the existing trace store, never the credential-bearing
// startup packet, model thoughts, or screen snapshots.
fn flush_debug(
    receiver: &mut Option<tokio::sync::broadcast::Receiver<(String, glide_core::TraceEvent)>>,
) -> Result<()> {
    use glide_core::TraceEventKind::*;
    use tokio::sync::broadcast::error::TryRecvError;
    let Some(rx) = receiver else { return Ok(()) };
    loop {
        match rx.try_recv() {
            Ok((run_id, trace)) => {
                if matches!(
                    trace.kind,
                    ToolCall
                        | ToolResult
                        | Verification
                        | Error
                        | LocalDecision
                        | StreamAction
                        | RunCancelled
                        | RunCompleted
                        | StatusUpdate
                        | ReadinessCheck
                ) {
                    let packet = json!({"op":"trace", "run_id":run_id, "trace":trace});
                    if packet.to_string().len() < 4 * 1024 * 1024 {
                        send(packet)?;
                    } else {
                        send(
                            json!({"op":"trace","run_id":run_id,"trace":{"oversize":true,"step":trace.step}}),
                        )?;
                    }
                }
            }
            Err(TryRecvError::Lagged(n)) => send(json!({"op":"trace","trace":{"missed":n}}))?,
            Err(_) => return Ok(()),
        }
    }
}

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

fn control(hub: &SteeringHub, packet: &Value) -> Result<()> {
    ensure!(!hub.is_cancelled(), "stopped");
    match packet["op"].as_str() {
        Some("stop") => stop(hub),
        Some("pause") => {
            hub.set_paused(true);
            hub.bump_intent_generation();
            emergency_release_all_inputs();
        }
        Some("resume") => hub.set_paused(false),
        Some("correct") => {
            let edit = packet["text"]
                .as_str()
                .context("missing correction")?
                .trim();
            ensure!(!edit.is_empty() && edit.len() <= 4096, "bad edit");
            let generation = hub.bump_intent_generation();
            hub.send(
                SteerEvent::voice_final(edit, edit.split_whitespace().count())
                    .in_session(1)
                    .in_utterance(generation + 1)
                    .with_intent_generation(generation),
            );
        }
        _ => anyhow::bail!("unknown control"),
    }
    Ok(())
}

fn settings(q: &Value) -> Result<AppConfig> {
    let limit = q["limit"].as_u64().context("limit")?;
    ensure!((1..=10).contains(&limit), "invalid step limit");
    let mut cfg = AppConfig {
        provider: ProviderKind::OpenAiByok,
        model: q["model"].as_str().context("model")?.to_owned(),
        max_steps: limit as usize,
        confirm_dialog_enabled: true,
        pointer_independent_mode: q["allow_mouse"] != true,
        local_reflex_enabled: glide_providers::discover_local_reflex().is_ready(),
        onejev_enabled: glide_providers::discover_onejev().is_ready(),
        network_health_monitoring: matches!(
            q["provider"].as_str(),
            Some("openai" | "groq" | "gemini")
        ),

        ..AppConfig::default()
    };
    let (label, base) = match q["provider"].as_str() {
        Some("openai") => ("OpenAI", "https://api.openai.com/v1"),
        Some("groq") => {
            cfg.byok.fallback_model = q["fast_model"]
                .as_str()
                .filter(|m| !m.is_empty() && *m != cfg.model)
                .map(str::to_owned);
            ("Groq", "https://api.groq.com/openai/v1")
        }
        Some("gemini") => (
            "Gemini",
            "https://generativelanguage.googleapis.com/v1beta/openai",
        ),
        Some("ollama") => ("Ollama", "http://127.0.0.1:11434/v1"),
        Some("lmstudio") => ("LM Studio", "http://127.0.0.1:1234/v1"),
        _ => anyhow::bail!("unknown provider"),
    };
    cfg.byok.endpoint_label = Some(label);
    cfg.byok.openai_base_url = base.into();
    cfg.byok.openai_api_key = if cfg.byok.openai_base_url.starts_with("http://127.0.0.1:") {
        "local".into()
    } else {
        q["key"].as_str().context("missing credentials")?.to_owned()
    };
    if let Some(entries) = q["exclude"].as_str() {
        cfg.excluded_apps.extend(
            entries
                .split(';')
                .map(str::trim)
                .filter(|x| !x.is_empty())
                .map(String::from),
        );
    }
    Ok(cfg)
}

pub async fn run() -> Result<()> {
    std::panic::set_hook(Box::new(|_| {
        emergency_release_all_inputs();
    }));
    send(json!({"ready":2}))?;
    let q = receive(&mut io::stdin().lock())?.context("missing goal")?;
    let hub = SteeringHub::new();
    let _cleanup = Cleanup(hub.clone());
    if q["op"] == "check" {
        let mut events = hub.subscribe();
        control(&hub, &json!({"op":"pause"}))?;
        ensure!(hub.is_paused());
        control(&hub, &json!({"op":"resume"}))?;
        ensure!(!hub.is_paused());
        control(&hub, &json!({"op":"correct","text":"revision"}))?;
        ensure!(events.try_recv()?.text == "revision");
        control(&hub, &json!({"op":"stop"}))?;
        return send(json!({"stopped":hub.is_cancelled()}));
    }
    let goal = q["goal"].as_str().context("missing goal")?;
    let seconds = q["seconds"].as_u64().context("timeout")?;
    ensure!(
        q["op"] == "run" && !goal.trim().is_empty() && (10..=300).contains(&seconds),
        "invalid task"
    );
    let cfg = settings(&q)?;
    let mut events = hub.subscribe();
    let (goals, mut incoming) = tokio::sync::mpsc::channel(1);
    let idle = std::sync::Arc::new(std::sync::atomic::AtomicBool::new(false));
    let accepting = idle.clone();
    let pending = std::sync::Arc::new(std::sync::Mutex::new(None::<(u64, tokio::sync::oneshot::Sender<()>)>));
    let decisions = pending.clone();
    let reader = hub.clone();
    let corrector = ContextSpeechCorrector::new();
    let live_corrector = corrector.clone();
    // Blocking stdin must never occupy the Tokio thread. EOF is a hard stop.
    thread::spawn(move || {
        let mut input = io::stdin().lock();
        while let Ok(Some(mut packet)) = receive(&mut input) {
            if packet["op"] == "goal" {
                if !accepting.swap(false, std::sync::atomic::Ordering::AcqRel) {
                    break;
                }
                let Some(text) = packet["goal"].as_str().filter(|s| !s.trim().is_empty()) else {
                    break;
                };
                let id = reader.bump_intent_generation() + 1;
                if goals
                    .try_send((text.to_string(), id, packet["reply_only"] == true))
                    .is_err()
                {
                    break;
                }
                continue;
            }
            if accepting.load(std::sync::atomic::Ordering::Acquire) {
                break;
            }
            if packet["op"] == "confirm" {
                let mut slot = decisions.lock().unwrap();
                if !reader.is_paused() && !reader.is_cancelled()
                    && slot.as_ref().is_some_and(|(id, _)| packet["id"].as_u64() == Some(*id)) {
                    let _ = slot.take().unwrap().1.send(());
                }
                continue;
            }
            decisions.lock().unwrap().take();
            if packet["op"] == "correct" {
                if let Some(text) = packet["text"].as_str() {
                    packet["text"] = json!(live_corrector.correct(text).corrected);
                }
            }
            if control(&reader, &packet).is_err() || reader.is_cancelled() {
                break;
            }
        }
        stop(&reader);
    });

    let uia = UiaEngine::start()?.with_exclusions(cfg.excluded_apps.clone());
    let apps = AppCatalog::new_indexed();
    corrector.set_installed_apps(apps.search(None, 200).into_iter().map(|a| a.name).collect());
    let cursor = CursorAnimator::start(hub.clone(), cfg.human_override_enabled).ok();
    let watcher = UiaEventWatcher::start(
        uia.clone(),
        hub.clone(),
        cfg.dom_debounce_ms,
        tokio::runtime::Handle::current(),
    )
    .ok();
    let mut executor = ToolExecutor::new(uia.clone(), cursor, apps);
    let sequence = std::sync::atomic::AtomicU64::new(1);
    let prompts = pending.clone();
    executor.voice_prompt = Some(std::sync::Arc::new(move |prompt| {
        let id = sequence.fetch_add(1, std::sync::atomic::Ordering::Relaxed);
        let (tx, rx) = tokio::sync::oneshot::channel();
        let mut slot = prompts.lock().unwrap();
        ensure!(slot.as_ref().is_none_or(|(_, old)| old.is_closed()), "Confirmation in progress");
        *slot = Some((id, tx));
        send(json!({"op":"confirm","id":id,"prompt":prompt}))?;
        Ok(rx)
    }));
    if let Some(ref w) = watcher {
        executor = executor.with_uia_signal(w.change_signal());
    }
    let mut agent = AgentHarness::new(
        ProviderEngine::new(),
        executor,
        TraceStore::new(),
        hub.clone(),
    )
    .with_lens_store(DiveLensStore::new())
    .with_context_sync(move |title, labels| corrector.set_visible_labels(title, labels));
    if let Some(ref w) = watcher {
        agent = agent.with_dom_watch_flag(w.active_flag());
        agent
            .observer
            .spawn_event_refresher(uia.clone(), w.change_signal());
    }
    // Like the upstream runner, preserve the previous native outcome, never a Python plan.
    let mut active_session = None;
    let mut debug = (q["debug"] == true).then(|| agent.traces.subscribe());
    let result = async {
    let (mut goal, mut utterance, mut reply_only) = (goal.to_owned(), 1, q["reply_only"] == true);
    loop {
        let window = agent.executor.uia.foreground_window_info().await?;
        ensure!(
            !cfg.is_app_excluded(&window.process_name, &window.title),
            "excluded"
        );
        ensure!(!hub.is_cancelled(), "cancelled");
        // Authority comes only from this utterance, never a prior task or screen content.
        agent.executor.bind_voice_request(&goal, reply_only, hub.clone(), utterance - 1);
        let initial = SteerEvent::voice_final(&goal, goal.split_whitespace().count())
            .in_session(1)
            .in_utterance(utterance);
        if super::voice_route::skip(
            &initial,
            &hub,
            cfg.onejev_enabled,
            glide_providers::jev::is_aside(&goal),
        )
        .await
        {
            return send(
                json!({"op":"end","success":false,"summary":"Ignored background speech."}),
            );
        }
        let outcome = {
            let task = agent.run_with_events(
                initial,
                cfg.clone(),
                None,
                active_session.as_ref(),
                &mut events,
            );
            tokio::pin!(task);
            // Recheck pause on every wake, including a model completion racing the IPC reader.
            let guarded = std::future::poll_fn(|cx| {
                if hub.is_paused() || hub.is_cancelled() {
                    std::task::Poll::Pending
                } else {
                    task.as_mut().poll(cx)
                }
            });
            tokio::pin!(guarded);
            let mut tick = tokio::time::interval(Duration::from_millis(100));
            let timeout = tokio::time::sleep(Duration::from_secs(seconds));
            tokio::pin!(timeout);
            loop {
                tokio::select! {
                    biased;
                    _ = hub.cancelled() => return Ok(()),
                    _ = &mut timeout => { stop(&hub); return send(json!({"op":"end","success":false})); },
                    _ = tick.tick() => {
                        flush_debug(&mut debug)?;
                        let status = agent.status();
                        send(json!({"op":"status","step":status.step,
                            "activity":format!("{:?}",status.activity),"paused":hub.is_paused()}))?;
                    }
                    result = &mut guarded, if !hub.is_paused() => {
                        break result?;
                    }
                }
            }
        };
        pending.lock().unwrap().take();
        emergency_release_all_inputs();
        flush_debug(&mut debug)?;
        let reusable = outcome.success && !hub.is_cancelled() && !hub.is_paused();
        events = hub.subscribe();
        idle.store(reusable, std::sync::atomic::Ordering::Release);
        let mut reply = json!({"op":"end","success":outcome.success && !hub.is_cancelled(),
        "steps":outcome.steps_taken,"ms":outcome.total_ms,"run_id":outcome.run_id,"session":reusable,
        "summary":outcome.summary.chars().take(512).collect::<String>()});
        if debug.is_some() && outcome.summary.chars().nth(512).is_some() {
            // Preserve the full result without changing the spoken/displayed answer.
            let full = json!(outcome.summary);
            if full.to_string().len() < 4 * 1024 * 1024 - 16384 {
                reply["full_summary"] = full;
            } else {
                reply["oversize"] = json!(true);
            }
        }
        send(reply)?;
        if !reusable {
            break;
        }
        active_session = Some(outcome);
        tokio::select! {
            biased;
            _ = hub.cancelled() => break,
            next = incoming.recv() => match next {
                Some(next) => (goal, utterance, reply_only) = next,
                None => break,
            },
            _ = tokio::time::sleep(Duration::from_secs(120)) => break,
        }
    }
    Ok(())
    }.await;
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
    fn pause_and_correction_fence_old_work_and_stop_is_terminal() {
        let hub = SteeringHub::new();
        let mut events = hub.subscribe();
        control(&hub, &json!({"op":"pause"})).unwrap();
        assert!(hub.is_paused());
        control(
            &hub,
            &json!({"op":"correct","text":"actually use the second one"}),
        )
        .unwrap();
        assert_eq!(
            events.try_recv().unwrap().text,
            "actually use the second one"
        );
        assert_eq!(hub.intent_generation(), 2);
        control(&hub, &json!({"op":"resume"})).unwrap();
        assert!(!hub.is_paused());
        control(&hub, &json!({"op":"stop"})).unwrap();
        assert!(control(&hub, &json!({"op":"resume"})).is_err());
        assert!(hub.is_cancelled());
    }

    #[test]
    fn groq_has_its_own_label_and_same_endpoint_fallback() {
        let mut q =
            json!({"limit":4,"model":"large","fast_model":"small","key":"dummy","provider":"groq"});
        let cfg = settings(&q).unwrap();
        assert_eq!(cfg.provider_label(), "Groq");
        assert!(cfg.model_pill_label().starts_with("Groq"));
        assert_eq!(cfg.api().fallback_model.as_deref(), Some("small"));
        q["provider"] = json!("openai");
        assert!(settings(&q).unwrap().api().fallback_model.is_none());
    }

    #[test]
    fn local_backend_has_no_cloud_credentials_or_keyboard_prompt() {
        let cfg = settings(
            &json!({"limit":4,"model":"test","key":"dummy","provider":"ollama","exclude":"Hidden"}),
        )
        .unwrap();
        assert_eq!(cfg.api().openai_api_key, "local");
        assert!(cfg.is_app_excluded("Hidden.exe", ""));
        assert!(cfg.confirm_dialog_enabled);
        assert!(cfg.pointer_independent_mode);
        assert!(!settings(&json!({"limit":4,"model":"test","provider":"ollama","allow_mouse":true})).unwrap().pointer_independent_mode);
        assert!(cfg.streaming_execution && cfg.dom_event_steering);
        assert!(!cfg.network_health_monitoring);
    }
}
