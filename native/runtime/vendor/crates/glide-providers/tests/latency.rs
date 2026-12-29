use glide_core::{AppConfig, ProviderKind};
use glide_providers::{ProviderEngine, TurnRequest};
use std::time::Instant;

/// Separate service latency from desktop inspection and tool execution.
#[tokio::test]
#[ignore = "Uses one real request on the selected subscription"]
async fn text_only_latency() -> anyhow::Result<()> {
    let cfg = AppConfig::load();
    anyhow::ensure!(
        cfg.provider == ProviderKind::Antigravity,
        "Select Antigravity first"
    );
    let engine = ProviderEngine::new().for_account(cfg.account_id(&cfg.provider));
    let request = TurnRequest {
        system_prompt: "Connection check. No tools.".into(),
        prompt: "Reply with exactly READY.".into(),
        images: vec![],
        model: cfg.model.clone(),
        effort: cfg.reasoning_effort,
        codex_fast: false,
        new_session: true,
    };
    let start = Instant::now();
    let result = engine
        .send_turn(&cfg.provider, cfg.api(), &request, None)
        .await;
    println!(
        "{} text-only wall time: {:?}",
        cfg.model_pill_label(),
        start.elapsed()
    );
    engine.shutdown_all().await;
    let response = result?;
    anyhow::ensure!(
        response
            .raw_text
            .trim()
            .trim_end_matches('.')
            .eq_ignore_ascii_case("ready"),
        "Provider returned an unexpected reply"
    );
    Ok(())
}

/// Measures pure warm-session turn latency (excluding CLI cold-start) across multiple
/// subscription models on a compact 4-control UIA planning prompt.
#[tokio::test]
#[ignore = "Runs one compact warm planning turn per tested subscription model"]
async fn warm_model_shootout() -> anyhow::Result<()> {
    use glide_core::ReasoningEffort;
    let cfg = AppConfig::load();
    let engine = ProviderEngine::new();
    let sys = r#"You plan actions for a Windows UI Automation renderer. Output one JSON object only. No external tools or shell. Batch independent actions in order:
{"thought":"short plan","steps":[{"tool":"click","args":{"id":"e1"}}]}
Available tools: type_text {id,text,clear,press_enter}, click {id}, toggle {id}, done {summary}."#;
    let prompt = r#"GOAL: Type 'GLIDE' into the edit box, click Submit Query, toggle Enable Turbo, and click Increment Counter, then call done.
UI:
e2 edit "" @(180,95) [val]
e3 btn "Submit Query" @(350,95) [inv]
e4 check "Enable Turbo" (unchecked) @(120,145) [tog]
e5 btn "Increment Counter" @(310,145) [inv]"#;

    let targets: &[(ProviderKind, &str)] = &[
        (ProviderKind::OpenCode, "opencode/deepseek-v4.1-flash-free"),
        (ProviderKind::Codex, "gpt-6.1-terra"),
        (ProviderKind::Codex, "gpt-6.3-astra"),
        (ProviderKind::Codex, "gpt-6.2-sol"),
        (ProviderKind::Codex, "gpt-6-luna"),
        (ProviderKind::Antigravity, "gemini-4-neon"),
        (ProviderKind::Antigravity, "gemini-helium"),
    ];

    // Pre-warm each provider CLI once off-the-clock so cold start is strictly 0ms.
    for (prov, warmup_model) in [
        (ProviderKind::OpenCode, "opencode/deepseek-v4.1-flash-free"),
        (ProviderKind::Codex, "gpt-6.1-terra"),
        (ProviderKind::Antigravity, "gemini-helium"),
    ] {
        let warm_req = TurnRequest {
            system_prompt: "Connection check. No tools.".into(),
            prompt: "Reply OK.".into(),
            images: vec![],
            model: warmup_model.into(),
            effort: ReasoningEffort::Low,
            codex_fast: false,
            new_session: true,
        };
        let _ = engine.send_turn(&prov, cfg.api(), &warm_req, None).await;
    }

    println!("\n=== WARM MODEL SHOOTOUT (0ms CLI cold start, low effort) ===");
    for (prov, model) in targets {
        let req = TurnRequest {
            system_prompt: sys.into(),
            prompt: prompt.into(),
            images: vec![],
            model: (*model).into(),
            effort: ReasoningEffort::Low,
            codex_fast: false,
            new_session: true,
        };
        let t0 = Instant::now();
        match engine.send_turn(prov, cfg.api(), &req, None).await {
            Ok(resp) => {
                let ms = t0.elapsed().as_millis();
                let parsed = glide_providers::extract_decision(&resp.raw_text);
                let step_cnt = match &parsed {
                    Ok(glide_providers::AgentDecision::Steps { steps, .. }) => steps.len(),
                    Ok(_) => 1,
                    Err(_) => 0,
                };
                println!(
                    "WARM | {:<11} | {:<34} | {:>5} ms | valid={} | steps={}",
                    prov.id(),
                    model,
                    ms,
                    parsed.is_ok(),
                    step_cnt
                );
            }
            Err(e) => {
                println!(
                    "WARM | {:<11} | {:<34} | {:>5} ms | ERR: {e:#}",
                    prov.id(),
                    model,
                    t0.elapsed().as_millis()
                );
            }
        }
    }
    engine.shutdown_all().await;
    Ok(())
}
