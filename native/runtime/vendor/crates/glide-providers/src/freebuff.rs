use crate::{discovery::resolve_executable, types::TurnRequest};
use anyhow::{anyhow, ensure, Context, Result};
use glide_core::ByokConfig;
use serde_json::{json, Value};
use std::{process::Stdio, time::Duration};
use tokio::{io::AsyncWriteExt, process::Command, time::timeout};

pub const MODEL: &str = "google/gemini-3.1-flash-lite";

pub async fn probe(config: &ByokConfig, model: &str) -> Result<()> {
    invoke(
        config,
        json!({
            "model": if model.trim().is_empty() { MODEL } else { model },
            "system": "Reply briefly.", "prompt": "Reply OK.", "history": [], "images": []
        }),
    )
    .await?;
    Ok(())
}

pub async fn send(
    config: &ByokConfig,
    req: &TurnRequest,
    history: &[(String, String)],
) -> Result<(String, String)> {
    let images: Vec<_> = req
        .images
        .iter()
        .map(|img| {
            json!({
                "type":"image", "mediaType": img.mime_type, "image":img.base64_data
            })
        })
        .collect();
    let reply = invoke(
        config,
        json!({
            "model": req.model, "system": req.system_prompt, "prompt": req.prompt,
            "history":history, "images":images
        }),
    )
    .await?;
    Ok((reply, String::new()))
}

async fn invoke(config: &ByokConfig, mut request: Value) -> Result<String> {
    let key = config.freebuff_api_key.trim();
    ensure!(!key.is_empty(), "Enter a Codebuff API key first");
    let node = resolve_executable("node").context("Install Node.js for the Codebuff SDK")?;
    request["key"] = key.into();
    let mut cmd = Command::new(node);
    cmd.env_clear();
    for var in [
        "HOME",
        "USERPROFILE",
        "SystemRoot",
        "PATH",
        "TEMP",
        "TMP",
        "TMPDIR",
        "LOCALAPPDATA",
        "APPDATA",
    ] {
        if let Some(value) = std::env::var_os(var) {
            cmd.env(var, value);
        }
    }
    cmd.arg("-e")
        .arg(include_str!("freebuff.cjs"))
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::null())
        .kill_on_drop(true);
    #[cfg(windows)]
    cmd.creation_flags(0x08000000);
    timeout(Duration::from_secs(90), async {
        let mut child = cmd.spawn().context("Starting Codebuff SDK")?;
        let mut input = child.stdin.take().context("Missing SDK input")?;
        input.write_all(&serde_json::to_vec(&request)?).await?;
        drop(input);
        let output = child.wait_with_output().await?;
        if output.status.code() == Some(2) {
            return Err(anyhow!(
                "Install @codebuff/sdk in ~/.glide/freebuff (see README)"
            ));
        }
        ensure!(
            output.status.success(),
            "Codebuff request failed. Check API key, model and credits."
        );
        let reply: String =
            serde_json::from_slice(&output.stdout).context("Invalid Codebuff reply")?;
        ensure!(!reply.trim().is_empty(), "Empty Codebuff reply");
        Ok(reply)
    })
    .await
    .context("Codebuff timed out")?
}

#[cfg(test)]
mod tests {
    use super::*;
    #[tokio::test]
    async fn missing_key_fails_before_launch() {
        let err = probe(&ByokConfig::default(), MODEL).await.unwrap_err();
        assert!(err.to_string().contains("Codebuff API key"));
    }
}
