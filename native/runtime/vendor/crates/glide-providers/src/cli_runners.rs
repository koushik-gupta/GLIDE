use crate::discovery::{account_env, command_for_provider, resolve_executable, spawn_cli_command};
use crate::types::{TurnDelta, TurnRequest, TurnResponse};
use anyhow::{anyhow, Context, Result};
use glide_core::{ByokConfig, ProviderKind, ReasoningEffort};
use base64::Engine;
use serde_json::{json, Value};
use std::process::Stdio;
use std::sync::Arc;
use std::time::{Duration, Instant};
use tokio::io::{AsyncBufReadExt, AsyncWriteExt, BufReader};
use tokio::sync::{mpsc, Notify};

#[derive(Debug, Clone, Default)]
pub struct CliTurnOptions {
    pub isolated: bool,
    /// For session-capable CLIs like Grok (`--session-id` / `--resume`) and OpenCode (`--session`):
    /// `(session_id, is_resume)`.
    pub resume_session: Option<(String, bool)>,
    /// Populated when a CLI emits its server-assigned session ID (e.g. OpenCode JSON `sessionID`).
    pub captured_session_id: Option<Arc<parking_lot::Mutex<Option<String>>>>,
    /// Optional cancel notifier that immediately aborts the child process on Stop/steer.
    pub cancel_notify: Option<Arc<Notify>>,
}

/// Executes a turn via non-ACP subscription CLI (`codex exec`, `claude -p --output-format stream-json`,
/// `opencode run`, `cursor-agent -p`, `grok`, `pi`).
pub async fn run_cli_turn(
    kind: &ProviderKind,
    account: Option<uuid::Uuid>,
    req: &TurnRequest,
    delta_tx: Option<mpsc::UnboundedSender<TurnDelta>>,
) -> Result<TurnResponse> {
    run_cli_turn_with_opts(kind, account, req, delta_tx, CliTurnOptions::default()).await
}

pub async fn run_cli_turn_with_opts(
    kind: &ProviderKind,
    account: Option<uuid::Uuid>,
    req: &TurnRequest,
    delta_tx: Option<mpsc::UnboundedSender<TurnDelta>>,
    opts: CliTurnOptions,
) -> Result<TurnResponse> {
    let started = Instant::now();
    let cmd_name = command_for_provider(kind);
    let exe = resolve_executable(cmd_name)
        .ok_or_else(|| anyhow!("CLI '{}' not found in PATH", cmd_name))?;

    let workdir = std::env::temp_dir().join(format!("glide-cli-{}", uuid::Uuid::new_v4()));
    std::fs::create_dir_all(&workdir)?;
    // Also dispose of temporary screen captures when a steer drops this future.
    struct Scratch(std::path::PathBuf);
    impl Drop for Scratch {
        fn drop(&mut self) { let _ = std::fs::remove_dir_all(&self.0); }
    }
    let _cleanup = Scratch(workdir.clone());

    let combined_prompt = if req.system_prompt.is_empty() {
        req.prompt.clone()
    } else {
        format!("{}\n\n{}", req.system_prompt, req.prompt)
    };

    let combined_prompt = if matches!(kind, ProviderKind::Codex) {
        format!("Produce the JSON input for a separate {} program. Its actions are implemented by GLIDE after you respond. Do not call CLI tools.\n{combined_prompt}", glide_core::paths::OS)
    } else {
        combined_prompt
    };

    // Materialize images to temp files for Codex `--image`
    let mut image_paths = Vec::new();
    for (i, img) in req.images.iter().enumerate() {
        if let Ok(bytes) = base64::engine::general_purpose::STANDARD.decode(&img.base64_data) {
            let ext = if img.mime_type.contains("png") { "png" } else { "jpg" };
            let p = workdir.join(format!("screen-{}.{}", i + 1, ext));
            if std::fs::write(&p, bytes).is_ok() {
                image_paths.push(p);
            }
        }
    }

    let mut args: Vec<String> = Vec::new();
    match kind {
        ProviderKind::Codex => {
            anyhow::ensure!(!opts.isolated, "CLI isolation requires Codex app-server");
            args.extend([
                "exec".into(),
                "--skip-git-repo-check".into(),
                "--sandbox".into(),
                "read-only".into(),
                "--ephemeral".into(),
                "-c".into(),
                format!("model_reasoning_effort=\"{}\"", req.effort.as_str()),
            ]);
            append_codex_fast_args(&mut args, req.codex_fast);
            for p in &image_paths {
                args.push("--image".into());
                args.push(p.to_string_lossy().to_string());
            }
            if !req.model.is_empty() && req.model != "default" {
                args.push("--model".into());
                args.push(req.model.clone());
            }
            args.push("-".into());
        }
        ProviderKind::Claude => {
            if opts.isolated {
                args.push("--safe-mode".into());
            }
            args.extend([
                "-p".into(),
                "--tools".into(),
                "".into(),
                "--strict-mcp-config".into(),
                "--disable-slash-commands".into(),
                "--no-session-persistence".into(),
                "--output-format".into(),
                "stream-json".into(),
                "--verbose".into(),
                "--include-partial-messages".into(),
                "--effort".into(),
                crate::claude_stream::claude_effort_arg(req.effort).into(),
            ]);
            if !req.model.is_empty() && req.model != "default" {
                args.push("--model".into());
                args.push(req.model.clone());
            }
        }
        ProviderKind::OpenCode => {
            args.extend(build_opencode_run_args(
                &req.model,
                opts.resume_session
                    .as_ref()
                    .and_then(|(sid, resuming)| resuming.then_some(sid.as_str())),
            ));
        }
        ProviderKind::Cursor => {
            args.extend(["-p".into(), "--output-format".into(), "text".into()]);
            if !req.model.is_empty() && req.model != "default" {
                args.push("--model".into());
                args.push(req.model.clone());
            }
        }
        ProviderKind::Grok => {
            let is_resume = opts
                .resume_session
                .as_ref()
                .is_some_and(|(_, resuming)| *resuming);
            let prompt_body = if is_resume {
                &req.prompt
            } else {
                &combined_prompt
            };
            let prompt_file = workdir.join("task.txt");
            std::fs::write(&prompt_file, prompt_body)?;
            args.extend([
                "--tools".into(),
                "".into(),
                "--disable-web-search".into(),
                "--no-memory".into(),
                "--no-plan".into(),
                "--no-subagents".into(),
                "--prompt-file".into(),
                prompt_file.to_string_lossy().to_string(),
            ]);
            if req.effort != ReasoningEffort::None {
                args.push("--reasoning-effort".into());
                args.push(req.effort.as_str().into());
            }
            if let Some((ref sid, resuming)) = opts.resume_session {
                if resuming {
                    args.push("--resume".into());
                    args.push(sid.clone());
                } else {
                    args.push("--session-id".into());
                    args.push(sid.clone());
                    args.push("--system-prompt-override".into());
                    args.push(crate::claude_stream::compact_base_prompt());
                }
            }
            if !req.model.is_empty() && req.model != "default" {
                args.push("--model".into());
                args.push(req.model.clone());
            }
        }
        ProviderKind::Pi => {
            let thinking = if req.effort == ReasoningEffort::None {
                "off"
            } else {
                req.effort.as_str()
            };
            args.extend([
                "--print".into(),
                "--no-tools".into(),
                "--thinking".into(),
                thinking.into(),
            ]);
            if !req.model.is_empty() && req.model != "default" {
                args.push("--model".into());
                args.push(req.model.clone());
            }
        }
        _ => return Err(anyhow!("unsupported CLI provider {:?}", kind)),
    }

    let arg_refs: Vec<&str> = args.iter().map(|s| s.as_str()).collect();
    let mut cmd = spawn_cli_command(&exe, &arg_refs);
    cmd.current_dir(&workdir)
        .env_clear()
        .envs(account_env(kind, account)?);
    if matches!(kind, ProviderKind::Claude) && req.effort == ReasoningEffort::None {
        cmd.env("MAX_THINKING_TOKENS", "0");
    }
    cmd
        .kill_on_drop(true)
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::null());
    #[cfg(windows)]
    cmd.creation_flags(0x0800_0000);

    glide_core::trace::voice_stage(glide_core::trace::VoiceStage::Request(
        opts.resume_session.as_ref().is_some_and(|(_, resumed)| *resumed)));
    let mut child = cmd.spawn().with_context(|| format!("spawn {} failed", exe.display()))?;
    if let Some(mut stdin) = child.stdin.take() {
        if !matches!(kind, ProviderKind::Grok) {
            let resuming_opencode = matches!(kind, ProviderKind::OpenCode)
                && opts
                    .resume_session
                    .as_ref()
                    .is_some_and(|(_, resuming)| *resuming);
            let stdin_prompt = if resuming_opencode {
                req.prompt.as_str()
            } else {
                combined_prompt.as_str()
            };
            tokio::time::timeout(Duration::from_secs(10), stdin.write_all(stdin_prompt.as_bytes()))
                .await.context("Provider did not accept its prompt in time")??;
        }
        let _ = stdin.shutdown().await;
    }

    let stdout = child.stdout.take().unwrap();
    let mut lines = BufReader::new(stdout).lines();
    let mut raw_text = String::new();
    let mut thoughts = String::new();

    let read_future = async {
        while let Some(line) = lines.next_line().await? {
            if matches!(kind, ProviderKind::Claude) {
                let t = line.trim();
                if t.starts_with('{') {
                    if let Ok(evt) = serde_json::from_str::<Value>(t) {
                        if evt.get("type").and_then(|v| v.as_str()) == Some("stream_event") {
                            if let Some(delta) = evt.pointer("/event/delta") {
                                let dtype = delta.get("type").and_then(|v| v.as_str()).unwrap_or("");
                                if dtype == "thinking_delta" {
                                    if let Some(th) = delta.get("thinking").and_then(|v| v.as_str()) {
                                        thoughts.push_str(th);
                                        if let Some(ref tx) = delta_tx {
                                            let _ = tx.send(TurnDelta::Thought(th.to_string()));
                                        }
                                    }
                                } else if dtype == "text_delta" {
                                    if let Some(tx_s) = delta.get("text").and_then(|v| v.as_str()) {
                                        raw_text.push_str(tx_s);
                                        if let Some(ref tx) = delta_tx {
                                            let _ = tx.send(TurnDelta::Text(tx_s.to_string()));
                                        }
                                    }
                                }
                            }
                        } else if evt.get("type").and_then(|v| v.as_str()) == Some("result")
                            && raw_text.is_empty()
                        {
                            if let Some(r) = evt.get("result").and_then(|v| v.as_str()) {
                                raw_text.push_str(r);
                            }
                        }
                    }
                }
            } else if matches!(kind, ProviderKind::OpenCode) {
                if let Ok(evt) = serde_json::from_str::<Value>(line.trim()) {
                    if let Some(ref slot) = opts.captured_session_id {
                        if let Some(sid) = extract_opencode_session_id(&evt) {
                            *slot.lock() = Some(sid.to_string());
                        }
                    }
                    let etype = evt.get("type").and_then(|v| v.as_str()).unwrap_or("");
                    if etype == "text" {
                        if let Some(txt) = evt.pointer("/part/text").and_then(|v| v.as_str()) {
                            if raw_text.is_empty() && !txt.is_empty() {
                                glide_core::trace::voice_stage(glide_core::trace::VoiceStage::Delta);
                            }
                            raw_text.push_str(txt);
                            if !raw_text.trim_start().starts_with('{') && crate::acp::free_limit(&raw_text) {
                                return Err(anyhow!(crate::acp::FREE_LIMIT));
                            }
                        }
                    } else if etype == "error" {
                        if crate::acp::free_limit(&line) {
                            return Err(anyhow!(crate::acp::FREE_LIMIT));
                        }
                        let emsg = evt
                            .pointer("/error/data/message")
                            .or_else(|| evt.pointer("/error/message"))
                            .or_else(|| evt.get("message"))
                            .and_then(|v| v.as_str())
                            .unwrap_or("OpenCode CLI error");
                        return Err(anyhow!("{emsg}"));
                    }
                } else if crate::acp::free_limit(&line) {
                    return Err(anyhow!(crate::acp::FREE_LIMIT));
                }
            } else {
                raw_text.push_str(&line);
                raw_text.push('\n');
            }
        }
        Ok::<_, anyhow::Error>(())
    };

    let read_res = if let Some(ref cancel) = opts.cancel_notify {
        let notified = cancel.notified();
        tokio::select! {
            biased;
            _ = notified => {
                let _ = child.kill().await;
                return Err(anyhow!("{} turn cancelled", kind.short_name()));
            }
            r = tokio::time::timeout(Duration::from_secs(45), read_future) => r,
        }
    } else {
        tokio::time::timeout(Duration::from_secs(45), read_future).await
    };

    // Propagate the timeout before waiting. A stalled CLI used to keep the
    // notch running indefinitely even after the response deadline expired.
    read_res.context("Provider took more than 45 seconds to respond")??;
    let status = tokio::time::timeout(Duration::from_secs(3), child.wait())
        .await.context("Provider did not close after returning its response")??;
    anyhow::ensure!(status.success() || !raw_text.trim().is_empty(),
        "{} exited with {status}. Check sign-in under Settings → Providers.", kind.short_name());
    Ok(TurnResponse {
        raw_text,
        thoughts,
        elapsed_ms: started.elapsed().as_millis() as u64,
    })
}

/// Direct BYOK HTTP client (OpenAI, Anthropic, Gemini REST APIs).
pub async fn run_byok_turn(
    kind: &ProviderKind,
    byok: &ByokConfig,
    req: &TurnRequest,
) -> Result<TurnResponse> {
    let started = Instant::now();
    let http = reqwest::Client::builder()
        .timeout(Duration::from_secs(60))
        .build()?;

    let raw_text = match kind {
        ProviderKind::FreebuffByok => crate::freebuff::send(byok, req, &[]).await?.0,
        ProviderKind::OpenAiByok => {
            if byok.openai_api_key.trim().is_empty() {
                return Err(anyhow!("OpenAI API key is empty — set it in Settings"));
            }
            let base = if byok.openai_base_url.trim().is_empty() {
                "https://api.openai.com/v1"
            } else {
                byok.openai_base_url.trim_end_matches('/')
            };
            let mut user_parts = vec![json!({ "type": "text", "text": req.prompt })];
            for img in &req.images {
                user_parts.push(json!({
                    "type": "image_url",
                    "image_url": { "url": format!("data:{};base64,{}", img.mime_type, img.base64_data) }
                }));
            }
            let body = json!({
                "model": req.model,
                "messages": [
                    { "role": "system", "content": req.system_prompt },
                    { "role": "user", "content": user_parts }
                ],
                "temperature": 0.1
            });
            let key = byok.openai_api_key.trim();
            let mut request = http
                .post(format!("{}/chat/completions", base))
                .bearer_auth(key)
                .header("User-Agent", crate::byok::glide_user_agent())
                .json(&body);
            if crate::byok::is_opencode_gateway(base) {
                request = request.header("x-opencode-session", format!("ses_{}", uuid::Uuid::new_v4().simple()));
            }
            let resp = request.send().await?;
            let resp: Value = crate::byok::ensure_success(resp, key).await?.json().await?;
            resp.pointer("/choices/0/message/content")
                .and_then(|v| v.as_str())
                .unwrap_or("")
                .to_string()
        }
        ProviderKind::AnthropicByok => {
            if byok.anthropic_api_key.trim().is_empty() {
                return Err(anyhow!("Anthropic API key is empty — set it in Settings"));
            }
            let base = if byok.anthropic_base_url.trim().is_empty() {
                "https://api.anthropic.com"
            } else {
                byok.anthropic_base_url.trim_end_matches('/')
            };
            let endpoint = if base.ends_with("/v1") {
                format!("{}/messages", base)
            } else {
                format!("{}/v1/messages", base)
            };
            let mut content = vec![json!({ "type": "text", "text": req.prompt })];
            for img in &req.images {
                content.push(json!({
                    "type": "image",
                    "source": {
                        "type": "base64",
                        "media_type": img.mime_type,
                        "data": img.base64_data
                    }
                }));
            }
            let body = json!({
                "model": req.model,
                "max_tokens": 1024,
                "system": req.system_prompt,
                "messages": [{ "role": "user", "content": content }]
            });
            let key = byok.anthropic_api_key.trim();
            let resp = http
                .post(endpoint)
                .header("x-api-key", key)
                .header("anthropic-version", "2023-06-01")
                .json(&body)
                .send()
                .await?;
            let resp: Value = crate::byok::ensure_success(resp, key).await?.json().await?;
            resp.pointer("/content/0/text")
                .and_then(|v| v.as_str())
                .unwrap_or("")
                .to_string()
        }
        ProviderKind::GeminiByok => {
            if byok.gemini_api_key.trim().is_empty() {
                return Err(anyhow!("Gemini API key is empty — set it in Settings"));
            }
            let base = if byok.gemini_base_url.trim().is_empty() {
                "https://generativelanguage.googleapis.com"
            } else {
                byok.gemini_base_url.trim_end_matches('/')
            };
            let mut parts = vec![json!({ "text": req.prompt })];
            for img in &req.images {
                parts.push(json!({
                    "inline_data": {
                        "mime_type": img.mime_type,
                        "data": img.base64_data
                    }
                }));
            }
            let body = json!({
                "system_instruction": { "parts": [{ "text": req.system_prompt }] },
                "contents": [{ "role": "user", "parts": parts }],
                "generationConfig": crate::byok::gemini_generation_config(&req.model, req.effort)
            });
            let url = format!(
                "{}/v1beta/models/{}:generateContent",
                base,
                req.model
            );
            let key = byok.gemini_api_key.trim();
            let resp = http
                .post(url)
                // reqwest errors include the URL, so the key must not be part of it.
                .header("x-goog-api-key", key)
                .json(&body)
                .send()
                .await?;
            let resp: Value = crate::byok::ensure_success(resp, key).await?.json().await?;
            resp.pointer("/candidates/0/content/parts/0/text")
                .and_then(|v| v.as_str())
                .unwrap_or("")
                .to_string()
        }
        _ => return Err(anyhow!("not a BYOK provider")),
    };

    Ok(TurnResponse {
        raw_text,
        thoughts: String::new(),
        elapsed_ms: started.elapsed().as_millis() as u64,
    })
}

fn redact_secret(text: &str, secret: &str) -> String {
    let s = secret.trim();
    if s.len() >= 4 {
        text.replace(s, "[REDACTED]")
    } else {
        text.to_string()
    }
}

/// Validates a BYOK API key & optional custom Base URL live, returning latency and model info.
pub async fn test_byok_connection(
    kind: &ProviderKind,
    byok: &ByokConfig,
    model: &str,
) -> Result<String> {
    let started = Instant::now();
    let http = reqwest::Client::builder()
        .timeout(Duration::from_secs(15))
        .build()?;

    match kind {
        ProviderKind::OpenAiByok => {
            let key = byok.openai_api_key.trim();
            if key.is_empty() {
                return Err(anyhow!("Enter an OpenAI API key first"));
            }
            let base = if byok.openai_base_url.trim().is_empty() {
                "https://api.openai.com/v1"
            } else {
                byok.openai_base_url.trim_end_matches('/')
            };
            let resp = http
                .get(format!("{}/models", base))
                .bearer_auth(key)
                .header("User-Agent", crate::byok::glide_user_agent())
                .send()
                .await
                .with_context(|| format!("Failed to reach {}/models", base))?;
            let status = resp.status();
            if status.is_success() {
                let json: Value = resp.json().await.unwrap_or(Value::Null);
                let count = json.get("data").and_then(|d| d.as_array()).map_or(0, |a| a.len());
                return Ok(format!(
                    "Connected · {}ms ({} models visible)",
                    started.elapsed().as_millis(),
                    count
                ));
            }
            // Some OpenAI-compatible gateways disable GET /models; fallback to a 1-token ping
            if status.as_u16() == 404 || status.as_u16() == 405 {
                let ping_model = if model.trim().is_empty() { "gpt-4.1-mini" } else { model.trim() };
                let mut ping = http
                    .post(format!("{}/chat/completions", base))
                    .bearer_auth(key)
                    .header("User-Agent", crate::byok::glide_user_agent())
                    .json(&json!({
                        "model": ping_model,
                        "max_tokens": 1,
                        "messages": [{ "role": "user", "content": "ok" }]
                    }));
                if crate::byok::is_opencode_gateway(base) {
                    ping = ping.header("x-opencode-session", format!("ses_{}", uuid::Uuid::new_v4().simple()));
                }
                let r2 = ping.send().await?;
                if r2.status().is_success() {
                    return Ok(format!("Connected · {}ms ({})", started.elapsed().as_millis(), ping_model));
                }
                let st2 = r2.status();
                let txt2 = redact_secret(&r2.text().await.unwrap_or_default(), key);
                return Err(anyhow!("HTTP {} · {}", st2.as_u16(), txt2.chars().take(120).collect::<String>()));
            }
            let body = redact_secret(&resp.text().await.unwrap_or_default(), key);
            Err(anyhow!("HTTP {} · {}", status.as_u16(), body.chars().take(120).collect::<String>()))
        }
        ProviderKind::AnthropicByok => {
            let key = byok.anthropic_api_key.trim();
            if key.is_empty() {
                return Err(anyhow!("Enter an Anthropic API key first"));
            }
            let base = if byok.anthropic_base_url.trim().is_empty() {
                "https://api.anthropic.com"
            } else {
                byok.anthropic_base_url.trim_end_matches('/')
            };
            let url = if base.ends_with("/v1") {
                format!("{}/models", base)
            } else {
                format!("{}/v1/models", base)
            };
            let resp = http
                .get(&url)
                .header("x-api-key", key)
                .header("anthropic-version", "2023-06-01")
                .send()
                .await
                .with_context(|| format!("Failed to reach {}", url))?;
            let status = resp.status();
            if status.is_success() {
                let json: Value = resp.json().await.unwrap_or(Value::Null);
                let count = json.get("data").and_then(|d| d.as_array()).map_or(0, |a| a.len());
                return Ok(format!(
                    "Connected · {}ms ({} models visible)",
                    started.elapsed().as_millis(),
                    count
                ));
            }
            let body = redact_secret(&resp.text().await.unwrap_or_default(), key);
            Err(anyhow!("HTTP {} · {}", status.as_u16(), body.chars().take(120).collect::<String>()))
        }
        ProviderKind::FreebuffByok => {
            crate::freebuff::probe(byok, model).await?;
            Ok(format!("Connected · {}ms", started.elapsed().as_millis()))
        }
        ProviderKind::GeminiByok => {
            let key = byok.gemini_api_key.trim();
            if key.is_empty() {
                return Err(anyhow!("Enter a Gemini API key first"));
            }
            let base = if byok.gemini_base_url.trim().is_empty() {
                "https://generativelanguage.googleapis.com"
            } else {
                byok.gemini_base_url.trim_end_matches('/')
            };
            let url = format!("{}/v1beta/models", base);
            let resp = http
                .get(&url)
                // reqwest errors include the URL, so the key must not be part of it.
                .header("x-goog-api-key", key)
                .send()
                .await
                .with_context(|| format!("Failed to reach {}/v1beta/models", base))?;
            let status = resp.status();
            if status.is_success() {
                let json: Value = resp.json().await.unwrap_or(Value::Null);
                let count = json.get("models").and_then(|d| d.as_array()).map_or(0, |a| a.len());
                // The list can include models that this key can't use, so ask the selected one.
                let model = model.trim();
                if !model.is_empty() {
                    let asked = Instant::now();
                    let resp = http
                        .post(format!("{url}/{model}:generateContent"))
                        // Busy models can take most of a minute.
                        .timeout(Duration::from_secs(60))
                        .header("x-goog-api-key", key)
                        .json(&json!({
                            "contents": [{ "role": "user", "parts": [{ "text": "Reply with OK." }] }],
                            "generationConfig": crate::byok::gemini_generation_config(model, ReasoningEffort::Low)
                        }))
                        .send()
                        .await
                        .map_err(|e| {
                            if e.is_timeout() {
                                anyhow!("The key works, but {model} gave no answer in 60 seconds. Try again later or pick another model.")
                            } else {
                                anyhow!("The key works, but {model} did not answer: {e:#}")
                            }
                        })?;
                    crate::byok::ensure_success(resp, key)
                        .await
                        .with_context(|| format!("The key works, but {model} did not answer"))?;
                    return Ok(format!("Connected · {model} answered in {}ms", asked.elapsed().as_millis()));
                }
                return Ok(format!(
                    "Connected · {}ms ({} models visible)",
                    started.elapsed().as_millis(),
                    count
                ));
            }
            let body = redact_secret(&resp.text().await.unwrap_or_default(), key);
            Err(anyhow!("HTTP {} · {}", status.as_u16(), body.chars().take(120).collect::<String>()))
        }
        _ => Err(anyhow!("API test is only for BYOK providers")),
    }
}

fn append_codex_fast_args(args: &mut Vec<String>, fast: bool) {
    if fast {
        args.extend(["-c".into(), r#"service_tier="priority""#.into()]);
    }
}

fn build_opencode_run_args(model: &str, resume_session_id: Option<&str>) -> Vec<String> {
    let mut args = vec!["run".into(), "--format".into(), "json".into()];
    if let Some(sid) = resume_session_id.filter(|s| !s.trim().is_empty()) {
        args.push("--session".into());
        args.push(sid.to_string());
    }
    if !model.is_empty() && model != "default" {
        args.push("--model".into());
        args.push(model.to_string());
    }
    args
}

fn extract_opencode_session_id(evt: &Value) -> Option<&str> {
    evt.get("sessionID")
        .or_else(|| evt.get("sessionId"))
        .or_else(|| evt.pointer("/part/sessionID"))
        .or_else(|| evt.pointer("/part/sessionId"))
        .and_then(|v| v.as_str())
        .map(str::trim)
        .filter(|s| !s.is_empty())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn codex_fallback_only_sets_priority_when_requested() {
        let mut args = vec!["exec".into()];
        append_codex_fast_args(&mut args, false);
        assert_eq!(args, ["exec"]);
        append_codex_fast_args(&mut args, true);
        assert_eq!(args, ["exec", "-c", r#"service_tier="priority""#]);
    }

    #[test]
    fn opencode_run_reuses_session_flag_and_extracts_session_id() {
        assert_eq!(
            build_opencode_run_args("opencode-go/gpt-6-luna", None),
            vec!["run", "--format", "json", "--model", "opencode-go/gpt-6-luna"]
        );
        assert_eq!(
            build_opencode_run_args("opencode-go/gpt-6-luna", Some("ses_abc123")),
            vec![
                "run",
                "--format",
                "json",
                "--session",
                "ses_abc123",
                "--model",
                "opencode-go/gpt-6-luna"
            ]
        );
        let top = json!({"type": "text", "sessionID": "ses_1", "part": {"text": "ok"}});
        assert_eq!(extract_opencode_session_id(&top), Some("ses_1"));
        let nested = json!({"type": "text", "part": {"sessionID": "ses_2", "text": "ok"}});
        assert_eq!(extract_opencode_session_id(&nested), Some("ses_2"));
    }

    #[test]
    fn redacts_api_keys_from_error_bodies() {
        let key = "AIzaSy-secret-key-1234";
        let leaked = format!("Upstream rejected key {key} in request");
        let clean = redact_secret(&leaked, key);
        assert!(!clean.contains(key));
        assert!(clean.contains("[REDACTED]"));
    }
}
