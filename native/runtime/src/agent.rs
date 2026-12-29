//! One request per private worker. No provider credentials or unrestricted native tools.
use super::{receive, send};
use anyhow::{Context, Result, ensure};
use glide_agent::{AgentHarness, TaskRecord, ToolExecutor, harness::Activity};
use glide_core::{AppConfig, SteeringHub, TraceStore};
use glide_cursor::AppCatalog;
use glide_providers::ProviderEngine;
use glide_uia::UiaEngine;
use serde_json::json;
use std::io;

#[path = "turns.rs"]
mod turns;

fn drive(
    agent: &AgentHarness,
    task: &mut TaskRecord,
    limit: usize,
) -> Result<(bool, String, usize)> {
    let mut input = io::stdin().lock();
    turns::drive(task, limit, |packet| {
        ensure!(!agent.hub.is_cancelled(), "cancelled");
        {
            let mut status = agent.live_status.write();
            status.step = packet["verified"].as_u64().unwrap_or_default() as usize;
            status.activity = if packet["op"] == "plan" {
                Activity::Thinking
            } else {
                Activity::Acting
            };
        }
        send(packet)?;
        receive(&mut input)?.context("host stopped")
    })
}

pub async fn run() -> Result<()> {
    send(json!({"ready":1}))?;
    let q = receive(&mut io::stdin().lock())?.context("missing goal")?;
    let goal = q["goal"].as_str().context("goal")?;
    let limit = q["limit"].as_u64().context("limit")?;
    ensure!(
        !goal.trim().is_empty() && (1..=10).contains(&limit),
        "invalid task"
    );
    let mut agent = AgentHarness::new(
        ProviderEngine::new(),
        ToolExecutor::new(UiaEngine::start()?, None, AppCatalog::default()),
        TraceStore::new(),
        SteeringHub::new(),
    );
    agent.hosted = Some(if q["local"] == true {
        |agent, task, limit| drive(agent, task, limit).map(|(ok, report, _)| (ok, report, 0))
    } else {
        drive
    });
    let cfg = AppConfig {
        max_steps: limit as usize,
        model: "host".into(),
        animate_cursor: false,
        streaming_execution: false,
        dom_event_steering: false,
        ..AppConfig::default()
    };
    let outcome = agent.run_task(goal, cfg, None).await?;
    send(
        json!({"op":"end","run":outcome.run_id,"verified":outcome.steps_taken,
                "success":outcome.success,"reason":outcome.summary}),
    )
}
