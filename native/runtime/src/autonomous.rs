//! Separate private pipe protocol. No credentials on argv, in traces or in diagnostics.
use super::{receive, send};
use anyhow::{Context, Result, ensure};
use glide_agent::{AgentHarness, ToolExecutor};
use glide_core::{AppConfig, ProviderKind, SteeringHub, TraceStore};
use glide_cursor::AppCatalog;
use glide_providers::ProviderEngine;
use glide_uia::UiaEngine;
use serde_json::{Value, json};
use std::io::{self, BufRead, Read};

fn exchange(packet: Value) -> Result<Value> {
    send(packet)?;
    // Only this protocol accepts a bounded in-memory JPEG from the local policy host.
    let mut line = String::new();
    io::stdin().lock().take(4_194_305).read_line(&mut line)?;
    ensure!(
        line.len() <= 4_194_304 && line.ends_with('\n'),
        "invalid desktop response"
    );
    Ok(serde_json::from_str(&line)?)
}

pub async fn run() -> Result<()> {
    send(json!({"ready":1}))?;
    let q = receive(&mut io::stdin().lock())?.context("missing settings")?;
    let seconds = q["seconds"].as_u64().context("time limit")?;
    let limit = q["limit"].as_u64().context("step limit")?;
    ensure!(
        q["consent"] == true && (1..=10).contains(&limit) && (10..=300).contains(&seconds),
        "invalid desktop settings"
    );
    let mut cfg = AppConfig {
        provider: ProviderKind::OpenAiByok,
        model: q["model"].as_str().context("model")?.to_owned(),
        max_steps: limit as usize,
        animate_cursor: false,
        streaming_execution: false,
        dom_event_steering: false,
        network_health_monitoring: false,
        ..AppConfig::default()
    };
    cfg.byok.openai_api_key = q["key"].as_str().context("credentials")?.to_owned();
    cfg.byok.openai_base_url = "https://api.openai.com/v1".into();
    let mut tools = ToolExecutor::new(UiaEngine::start()?, None, AppCatalog::default());
    tools.desktop = Some(exchange);
    let agent = AgentHarness::new(
        ProviderEngine::new(),
        tools,
        TraceStore::new(),
        SteeringHub::new(),
    );
    // Actual instruction and screen data only enter private, stateless provider turns.
    let outcome = tokio::time::timeout(
        std::time::Duration::from_secs(seconds),
        agent.run_task("Autonomous desktop task", cfg, None),
    )
    .await??;
    send(
        json!({"op":"end","success":outcome.success,"steps":outcome.steps_taken,
                "ms":outcome.total_ms,"reason":outcome.summary}),
    )
}
