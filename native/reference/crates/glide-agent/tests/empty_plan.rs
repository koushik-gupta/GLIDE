//! A model may plan nothing while the user is still speaking. The model endpoint runs on loopback.
use glide_agent::{AgentHarness, ToolExecutor};
use glide_core::{AppConfig, ProviderKind, SteerEvent, SteeringHub, TraceStore};
use glide_cursor::AppCatalog;
use glide_providers::ProviderEngine;
use glide_uia::UiaEngine;
use serde_json::{Value, json};
use std::time::Duration;
use tokio::{
    io::{AsyncBufReadExt, AsyncReadExt, AsyncWriteExt, BufReader},
    net::TcpListener,
    time::timeout,
};

#[tokio::test(flavor = "multi_thread")]
async fn empty_plan_waits_for_the_rest_of_the_sentence() {
    let hub = SteeringHub::new();
    let mut rx = hub.subscribe();
    let harness = AgentHarness::new(
        ProviderEngine::new(),
        ToolExecutor::new(UiaEngine::start().unwrap(), None, AppCatalog::new_indexed()),
        TraceStore::new(),
        hub.clone(),
    );
    let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
    let mut cfg = AppConfig::default();
    cfg.provider = ProviderKind::OpenAiByok;
    cfg.byok.openai_base_url = format!("http://{}", listener.local_addr().unwrap());
    cfg.byok.openai_api_key = "test".into();
    cfg.animate_cursor = false;

    let server = async {
        // Two empty plans in a row used to end the run as "unreadable".
        for n in 0..3 {
            let mut stream = BufReader::new(listener.accept().await.unwrap().0);
            let mut length = 0;
            loop {
                let mut line = String::new();
                assert!(stream.read_line(&mut line).await.unwrap() > 0);
                if line.trim().is_empty() {
                    break;
                }
                if let Some(v) = line.to_lowercase().strip_prefix("content-length: ") {
                    length = v.trim().parse().unwrap();
                }
            }
            let mut body = vec![0; length];
            stream.read_exact(&mut body).await.unwrap();
            let body: Value = serde_json::from_slice(&body).unwrap();
            let prompt = body["messages"].as_array().unwrap().last().unwrap()["content"].to_string();
            let content = if n < 2 {
                json!({"thought":"Waiting for the rest.","steps":[]}).to_string()
            } else {
                assert!(prompt.contains("Check the second item"), "{prompt}");
                json!({"done":"Second item checked"}).to_string()
            };
            let json = json!({"choices":[{"message":{"content":content}}]}).to_string();
            let response = format!(
                "HTTP/1.1 200 OK\r\nContent-Length: {}\r\nContent-Type: application/json\r\nConnection: close\r\n\r\n{}",
                json.len(),
                json
            );
            stream.get_mut().write_all(response.as_bytes()).await.unwrap();
            if n == 0 {
                tokio::time::sleep(Duration::from_millis(200)).await;
                hub.send(SteerEvent::voice_final("Check the second item", 4).in_session(1).in_utterance(1));
            }
        }
    };
    // An invalid window keeps the test from reading the real desktop.
    let run = harness.run_with_events(
        SteerEvent::voice_partial("Check the", "Check the", 2).in_session(1).in_utterance(1),
        cfg, Some(-1), None, &mut rx,
    );
    let result = timeout(Duration::from_secs(15), async {
        tokio::select! {
            result = run => result,
            _ = async { server.await; std::future::pending::<()>().await } => unreachable!(),
        }
    }).await.unwrap().unwrap();
    assert!(result.success, "{}", result.summary);
    assert_eq!(result.summary, "Second item checked");
    let trace = harness.traces.latest_run().unwrap();
    assert!(!trace.events.iter().any(|e| e.title == "Parse Recovery"));
}
