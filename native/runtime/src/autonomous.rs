//! One private pipe per goal. Planning, observation and dispatch stay in AgentHarness.
use super::{receive, send};
use anyhow::{Context, Result, ensure};
use glide_agent::{AgentHarness, ToolExecutor};
use glide_core::{AppConfig, ProviderKind, SteerEvent, SteeringHub, TraceStore};
use glide_cursor::{AppCatalog, emergency_release_all_inputs};
use glide_providers::ProviderEngine;
use glide_uia::UiaEngine;
use serde_json::{Value, json};
use std::{io, thread, time::Duration};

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
        confirm_dialog_enabled: false,
        streaming_execution: false,
        animate_cursor: false,
        dom_event_steering: false,
        network_health_monitoring: false,
        ..AppConfig::default()
    };
    cfg.byok.openai_base_url = match q["provider"].as_str() {
        Some("openai") => "https://api.openai.com/v1",
        Some("groq") => "https://api.groq.com/openai/v1",
        Some("gemini") => "https://generativelanguage.googleapis.com/v1beta/openai",
        Some("ollama") => "http://127.0.0.1:11434/v1",
        Some("lmstudio") => "http://127.0.0.1:1234/v1",
        _ => anyhow::bail!("unknown provider"),
    }
    .into();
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
    let reader = hub.clone();
    // Blocking stdin must never occupy the Tokio thread. EOF is a hard stop.
    thread::spawn(move || {
        let mut input = io::stdin().lock();
        while let Ok(Some(packet)) = receive(&mut input) {
            if control(&reader, &packet).is_err() || reader.is_cancelled() {
                break;
            }
        }
        stop(&reader);
    });

    let agent = AgentHarness::new(
        ProviderEngine::new(),
        ToolExecutor::new(UiaEngine::start()?, None, AppCatalog::new_indexed()),
        TraceStore::new(),
        hub.clone(),
    );
    let window = agent.executor.uia.foreground_window_info().await?;
    ensure!(
        !cfg.is_app_excluded(&window.process_name, &window.title),
        "excluded"
    );
    ensure!(!hub.is_cancelled(), "cancelled");
    let initial = SteerEvent::voice_final(goal, goal.split_whitespace().count())
        .in_session(1)
        .in_utterance(1);
    let task = agent.run_with_events(initial, cfg, None, None, &mut events);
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
            _ = hub.cancelled() => break,
            _ = &mut timeout => break,
            _ = tick.tick() => {
                let status = agent.status();
                send(json!({"op":"status","step":status.step,
                    "activity":format!("{:?}",status.activity),"paused":hub.is_paused()}))?;
            }
            result = &mut guarded, if !hub.is_paused() => {
                let outcome = result?;
                emergency_release_all_inputs();
                return send(json!({"op":"end","success":outcome.success && !hub.is_cancelled(),
                    "steps":outcome.steps_taken,"ms":outcome.total_ms,
                    "summary":outcome.summary.chars().take(512).collect::<String>()}));
            }
        }
    }
    stop(&hub);
    send(json!({"op":"end","success":false}))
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
    fn local_backend_has_no_cloud_credentials_or_keyboard_prompt() {
        let cfg = settings(
            &json!({"limit":4,"model":"test","key":"dummy","provider":"ollama","exclude":"Hidden"}),
        )
        .unwrap();
        assert_eq!(cfg.api().openai_api_key, "local");
        assert!(cfg.is_app_excluded("Hidden.exe", ""));
        assert!(!cfg.confirm_dialog_enabled);
    }
}
