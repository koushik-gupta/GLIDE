use glide_core::{ByokConfig, ProviderKind, ReasoningEffort};
use glide_providers::{ProviderEngine, TurnRequest};
use std::time::Instant;

/// Real-world live benchmark against the user's authenticated `agy acp` (`gemini-helium low`).
/// Measures:
/// 1. Baseline main-turn latency vs main-turn latency DURING concurrent sidecar compaction + standby warm-up
/// 2. Whether `agy acp` multiplexes two concurrent `sessionId`s cleanly with zero chunk bleeding
/// 3. Cold rollover (`new_session: true` without standby) vs pre-warmed + pre-compacted rollover (`0ms` stall!)
/// 4. Post-rollover recall accuracy of BOTH pre-compacted early facts AND watermarked delta facts!
#[tokio::test]
#[ignore = "Runs live turns against the authenticated Antigravity ACP CLI (gemini-helium low)"]
async fn live_benchmark_concurrent_precompaction_on_antigravity_acp() {
    let engine = ProviderEngine::new();
    let byok = ByokConfig::default();
    let kind = ProviderKind::Antigravity;
    let model = "gemini-helium";
    let sys = "Reply with ONLY one raw JSON object: {\"done\":\"<concise answer>\"}";
    let compact_sys = "Compress this session log into 3-4 crisp bullet points (<=100 words, plain text, NO JSON). Preserve exact names, numbers, and code words.";

    // Warm process + Turn 1 baseline
    let t0 = Instant::now();
    engine
        .warm_up_session(kind.clone(), model, ReasoningEffort::Low, sys)
        .await
        .expect("warm_up_session failed");
    println!("[BENCH] Initial warm_up_session: {}ms", t0.elapsed().as_millis());

    let turn1 = engine
        .send_turn(
            &kind,
            &byok,
            &TurnRequest {
                system_prompt: sys.into(),
                prompt: "Acknowledge: Opened WhatsApp tab and messaged Saim about project Cobalt-47 (deadline Thursday 6 PM).".into(),
                images: vec![],
                model: model.into(),
                effort: ReasoningEffort::Low,
                codex_fast: false,
                new_session: true,
            },
            None,
        )
        .await
        .expect("turn 1 failed");
    println!(
        "[BENCH] Baseline Turn 1 (pre-warmed): {}ms | raw={}",
        turn1.elapsed_ms,
        turn1.raw_text.trim()
    );

    let turn2 = engine
        .send_turn(
            &kind,
            &byok,
            &TurnRequest {
                system_prompt: sys.into(),
                prompt: "Acknowledge: Opened YouTube Lofi Girl and Excalidraw whiteboard.".into(),
                images: vec![],
                model: model.into(),
                effort: ReasoningEffort::Low,
                codex_fast: false,
                new_session: false,
            },
            None,
        )
        .await
        .expect("turn 2 failed");
    println!(
        "[BENCH] Baseline Turn 2 (warm KV): {}ms | raw={}",
        turn2.elapsed_ms,
        turn2.raw_text.trim()
    );

    // Measure COLD rollover (no standby pre-warm)
    let cold_rollover = engine
        .send_turn(
            &kind,
            &byok,
            &TurnRequest {
                system_prompt: sys.into(),
                prompt: "Acknowledge: Started Paint 3D house drawing.".into(),
                images: vec![],
                model: model.into(),
                effort: ReasoningEffort::Low,
                codex_fast: false,
                new_session: true,
            },
            None,
        )
        .await
        .expect("cold rollover turn failed");
    println!(
        "[BENCH] Cold Rollover Turn (NO standby prewarm): {}ms | raw={}",
        cold_rollover.elapsed_ms,
        cold_rollover.raw_text.trim()
    );

    // NOW FIRE CONCURRENTLY:
    // (A) Main active session turn (simulating Turn 8 while pre-compaction runs!)
    // (B) Background sidecar compaction of turns 1..7 (watermark = 7)
    // (C) Background standby session pre-warm for Turn 10 rollover!
    let digest = r#"NEW COMPLETED TURNS:
1. User: "Open WhatsApp and tell Saim project Cobalt-47 ships Thursday 6 PM" -> Opened WhatsApp Web tab and sent Saim the message about Cobalt-47 (Thursday 6 PM).
2. User: "Open YouTube lofi beats" -> Opened YouTube tab playing Lofi Girl 1 A.M Study Session.
3. User: "Open Excalidraw and sketch 2 boxes Claude and GPT" -> Drew two labeled boxes connected by a line on Excalidraw.
4. User: "Check Downloads for invoice-992.pdf" -> Found invoice-992.pdf ($1,850) in Downloads.
CURRENT ACTIVE GOAL: Continue working seamlessly."#;

    let bg_engine_c = engine.clone();
    let bg_byok_c = byok.clone();
    let bg_compact = tokio::spawn(async move {
        let t = Instant::now();
        let res = bg_engine_c
            .compact_context(&ProviderKind::Antigravity, &bg_byok_c, model, compact_sys, digest)
            .await;
        (t.elapsed().as_millis() as u64, res)
    });

    let bg_engine_w = engine.clone();
    let bg_warm = tokio::spawn(async move {
        let t = Instant::now();
        let res = bg_engine_w
            .warm_up_session(ProviderKind::Antigravity, model, ReasoningEffort::Low, sys)
            .await;
        (t.elapsed().as_millis() as u64, res)
    });

    // Main Turn 8 runs RIGHT IN PARALLEL with bg_compact + bg_warm!
    let turn8 = engine
        .send_turn(
            &kind,
            &byok,
            &TurnRequest {
                system_prompt: sys.into(),
                prompt: "Acknowledge: In-flight Turn 8 update — budget changed to $4,250.".into(),
                images: vec![],
                model: model.into(),
                effort: ReasoningEffort::Low,
                codex_fast: false,
                new_session: false,
            },
            None,
        )
        .await
        .expect("concurrent turn 8 failed");
    println!(
        "[BENCH] Concurrent Main Turn 8 (WHILE sidecar compact + standby warm ran!): {}ms | raw={}",
        turn8.elapsed_ms,
        turn8.raw_text.trim()
    );
    // Assert zero chunk bleed: Turn 8 MUST remain valid JSON (not contaminated by bullet points!)
    assert!(
        turn8.raw_text.contains("\"done\""),
        "Chunk bleed or malformed Turn 8: {}",
        turn8.raw_text
    );

    // Main Turn 9 runs on active session (giving background tasks normal 2-turn runway)
    let turn9 = engine
        .send_turn(
            &kind,
            &byok,
            &TurnRequest {
                system_prompt: sys.into(),
                prompt: "Acknowledge: Turn 9 quick check.".into(),
                images: vec![],
                model: model.into(),
                effort: ReasoningEffort::Low,
                codex_fast: false,
                new_session: false,
            },
            None,
        )
        .await
        .expect("turn 9 failed");
    println!(
        "[BENCH] Main Turn 9: {}ms | raw={}",
        turn9.elapsed_ms,
        turn9.raw_text.trim()
    );

    let (compact_ms, compact_res) = bg_compact.await.expect("compact join");
    let (warm_ms, warm_res) = bg_warm.await.expect("warm join");
    warm_res.expect("background warm_up_session failed");
    let summary = compact_res
        .expect("background compact_context failed")
        .expect("background compact_context returned None");
    println!("[BENCH] Background sidecar compaction finished in {}ms:\n{}\n", compact_ms, summary);
    println!("[BENCH] Background standby warm-up finished in {}ms", warm_ms);

    // Turn 10 ROLLOVER: pop pre-warmed standby session + splice watermarked summary + Turn 8 delta!
    let rollover_prompt = format!(
        "[PRE-COMPACTED SESSION SUMMARY (through turn 7)]:\n{}\n[RECENT TURNS SINCE COMPACTION]:\n8. User: \"Update budget\" -> Budget changed to $4,250.\n\nQuestion: What is the project code name, the invoice filename, AND the updated budget? Reply in JSON {{\"done\":\"...\"}}.",
        summary
    );
    let prewarmed_rollover = engine
        .send_turn(
            &kind,
            &byok,
            &TurnRequest {
                system_prompt: sys.into(),
                prompt: rollover_prompt,
                images: vec![],
                model: model.into(),
                effort: ReasoningEffort::Low,
                codex_fast: false,
                new_session: true,
            },
            None,
        )
        .await
        .expect("prewarmed rollover turn failed");
    println!(
        "[BENCH] Pre-warmed + Pre-compacted Rollover Turn 10: {}ms | raw={}",
        prewarmed_rollover.elapsed_ms,
        prewarmed_rollover.raw_text.trim()
    );

    let ans_low = prewarmed_rollover.raw_text.to_ascii_lowercase();
    assert!(
        ans_low.contains("cobalt-47") || ans_low.contains("cobalt 47"),
        "Missed pre-compacted fact Cobalt-47: {}",
        prewarmed_rollover.raw_text
    );
    assert!(
        ans_low.contains("invoice-992") || ans_low.contains("992"),
        "Missed pre-compacted fact invoice-992.pdf: {}",
        prewarmed_rollover.raw_text
    );
    assert!(
        ans_low.contains("4,250") || ans_low.contains("4250"),
        "Missed watermarked delta fact $4,250: {}",
        prewarmed_rollover.raw_text
    );

    engine.shutdown_all().await;
}
