// Parse only. This worker has no UIA engine, model key, or dispatch capability.
use super::{receive, send};
use anyhow::{Context, Result, ensure};
use buadive_providers::{StreamParseEvent, StreamingActionParser};
use serde_json::json;
use std::io;

pub fn run() -> Result<()> {
    let mut input = io::stdin().lock();
    let mut parser = StreamingActionParser::new();
    let mut count = 0;
    send(json!({"ready":1}))?;
    while let Some(q) = receive(&mut input)? {
        let mut rows = Vec::new();
        let done = q["finish"] == true;
        let events = if done {
            parser.finish()
        } else {
            parser.push_chunk(q["chunk"].as_str().context("chunk")?)
        };
        ensure!(!parser.has_failed(), "invalid plan");
        for event in events {
            let StreamParseEvent::Action(action) = event else {
                anyhow::bail!("not an action")
            };
            count += 1;
            ensure!(
                count <= 10 && action.seq == count && !action.is_consequential,
                "order or risk"
            );
            let step = action.step;
            ensure!(
                matches!(step.tool.as_str(), "open_app" | "focus_window"),
                "unsupported tool"
            );
            let app = step.args["app"].as_str().context("app")?;
            ensure!(step.args == json!({"app":app}), "extra fields");
            rows.push(json!({"seq":count, "op":step.tool, "app":app}));
        }
        send(json!({"rows":rows}))?;
        if done {
            break;
        }
    }
    Ok(())
}
