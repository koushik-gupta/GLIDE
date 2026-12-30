use crate::types::{TurnDelta, TurnRequest, TurnResponse};
use anyhow::{anyhow, Result};
use glide_core::{ByokConfig, ProviderKind, ReasoningEffort};
use serde_json::{json, Value};
use std::collections::HashMap;
use std::sync::Arc;
use std::time::{Duration, Instant};
use tokio::sync::{mpsc, Mutex, Notify};

const MAX_BYOK_HISTORY_TURNS: usize = 10;

#[derive(Debug, Clone, Default)]
struct ByokSession {
    model: String,
    system_prompt: String,
    /// Stable conversation id for gateways that route by session (OpenCode Go's
    /// `x-opencode-session` header), regenerated whenever the session resets.
    session_id: String,
    /// Multi-turn `(user_text, assistant_text)` history (prior images omitted to keep payloads fast
    /// while preserving full step memory and prompt prefix KV-cache!).
    turns: Vec<(String, String)>,
}

/// OpenCode's gateway (zen/go) routes by a stable per-conversation session header.
pub(crate) fn is_opencode_gateway(base: &str) -> bool {
    reqwest::Url::parse(base)
        .ok()
        .and_then(|u| u.host_str().map(|h| h.to_ascii_lowercase()))
        .is_some_and(|h| h == "opencode.ai" || h.ends_with(".opencode.ai"))
}

/// Identifies GLIDE to gateways that ask clients to send their own user agent.
pub(crate) fn glide_user_agent() -> String {
    format!("glide/{}", env!("CARGO_PKG_VERSION"))
}

/// Persistent HTTP/2 keep-alive BYOK client with multi-turn session history, Anthropic prompt
/// caching, live SSE streaming, effort forwarding, and instant cancellation across OpenAI,
/// Anthropic, and Gemini REST APIs.
pub struct WarmByokClient {
    http: reqwest::Client,
    sessions: Arc<Mutex<HashMap<ProviderKind, ByokSession>>>,
    cancel_notify: Arc<Notify>,
    /// Models that refused a request, and when to ask them again.
    resting: std::sync::Mutex<HashMap<String, Instant>>,
    /// Why another model took the last turn.
    usage: std::sync::Mutex<Option<(u64, u64)>>,
    handover: std::sync::Mutex<Option<String>>,
    gemini_patience: Duration,
}

impl Default for WarmByokClient {
    fn default() -> Self {
        Self::new()
    }
}

/// How long a provider may go without sending a byte before the request fails.
/// An idle limit, not a total one, so a long reply that keeps streaming is never cut off.
const STREAM_IDLE_TIMEOUT: Duration = Duration::from_secs(60);

/// How long a Gemini model may stay silent before another one takes the turn.
const GEMINI_PATIENCE: Duration = Duration::from_secs(25);

/// Google limits each model separately and free keys reach those limits quickly, so other models
/// that free keys can use take the turn when the chosen one is at its limit, busy or silent.
fn gemini_stand_ins(model: &str) -> &'static [&'static str] {
    match model {
        "gemini-3.5-flash-lite" => &["gemini-3.1-flash-lite", "gemini-3.6-flash", "gemini-3.8-flash"],
        "gemini-helium" => &["gemini-3.8-flash", "gemini-3.6-flash", "gemini-3.5-flash-lite"],
        "gemini-3.8-flash" => &["gemini-3.6-flash", "gemini-3.5-flash-lite"],
        _ => &[],
    }
}

/// How long to leave a Gemini model alone after this error. None when another model would not help.
fn gemini_rest(error: &str) -> Option<Duration> {
    const HOUR: u64 = 3600;
    let secs = if error.contains("HTTP 429") {
        if error.contains(DAILY_LIMIT) {
            HOUR
        } else {
            let wait = error.split_once("Resets in ").and_then(|(_, s)| s.split_once('s')?.0.parse().ok());
            wait.unwrap_or(60).min(HOUR)
        }
    } else if error.contains("HTTP 404") {
        HOUR
    } else if error.contains("HTTP 5") || error.contains(SILENT) {
        60
    } else {
        return None;
    };
    Some(Duration::from_secs(secs))
}

const DAILY_LIMIT: &str = "Daily limit.";
const SILENT: &str = "did not answer in time";

impl WarmByokClient {
    pub fn new() -> Self {
        Self::with_idle_timeout(STREAM_IDLE_TIMEOUT)
    }

    fn with_idle_timeout(idle: Duration) -> Self {
        let http = reqwest::Client::builder()
            .pool_idle_timeout(Duration::from_secs(90))
            .pool_max_idle_per_host(4)
            .tcp_keepalive(Duration::from_secs(30))
            .connect_timeout(Duration::from_secs(10))
            .read_timeout(idle)
            .build()
            .unwrap_or_else(|_| reqwest::Client::new());
        Self {
            http,
            sessions: Arc::new(Mutex::new(HashMap::new())),
            cancel_notify: Arc::new(Notify::new()),
            resting: Default::default(),
            usage: Default::default(),
            handover: Default::default(),
            gemini_patience: GEMINI_PATIENCE,
        }
    }

    pub fn take_usage(&self) -> Option<(u64, u64)> {
        self.usage.lock().unwrap().take()
    }

    pub fn take_handover(&self) -> Option<String> {
        self.handover.lock().unwrap().take()
    }

    /// The chosen model and its stand-ins, without those that are resting.
    pub(crate) fn gemini_models(&self, chosen: &str, api: &ByokConfig) -> std::result::Result<Vec<String>, Duration> {
        let stand_ins = if api.gemini_free_key { gemini_stand_ins(chosen) } else { &[] };
        let resting = self.resting.lock().unwrap();
        let now = Instant::now();
        let mut wait = Duration::MAX;
        let mut ready: Vec<String> = Vec::new();
        for model in std::iter::once(chosen).chain(api.fallback_model.as_deref()).chain(stand_ins.iter().copied()) {
            if let Some(until) = resting.get(model).filter(|&&until| until > now) {
                wait = wait.min(*until - now);
            } else if !ready.iter().any(|m| m == model) {
                ready.push(model.to_owned());
            }
        }
        if ready.is_empty() { Err(wait) } else { Ok(ready) }
    }

    pub fn cancel_inflight(&self) {
        self.cancel_notify.notify_waiters();
    }

    pub async fn reset_session(&self, kind: &ProviderKind) {
        self.sessions.lock().await.remove(kind);
    }

    /// Runs a stateless, lock-free sidecar prompt over the existing HTTP/2 pool (used for
    /// background pre-compaction without touching the active session's history or cancel signal).
    pub async fn run_sidecar_prompt(
        &self,
        kind: &ProviderKind,
        byok: &ByokConfig,
        model: &str,
        effort: ReasoningEffort,
        system_prompt: &str,
        prompt: &str,
    ) -> Result<String> {
        let req = TurnRequest {
            system_prompt: system_prompt.to_string(),
            prompt: prompt.to_string(),
            images: Vec::new(),
            model: model.to_string(),
            effort,
            codex_fast: false,
            new_session: true,
        };
        let empty: Vec<(String, String)> = Vec::new();
        let (raw_text, _) = match kind {
            ProviderKind::OpenAiByok => {
                let session = format!("ses_{}", uuid::Uuid::new_v4().simple());
                self.send_openai(byok, &req, &empty, &session, None).await?
            }
            ProviderKind::AnthropicByok => self.send_anthropic(byok, &req, &empty, None).await?,
            ProviderKind::FreebuffByok => crate::freebuff::send(byok, &req, &empty).await?,
            ProviderKind::GeminiByok => self.send_gemini(byok, &req, &empty, None).await?,
            _ => return Err(anyhow!("not a BYOK provider")),
        };
        Ok(raw_text.trim().to_string())
    }

    pub async fn send_turn(
        &self,
        kind: &ProviderKind,
        byok: &ByokConfig,
        req: &TurnRequest,
        delta_tx: Option<mpsc::UnboundedSender<TurnDelta>>,
    ) -> Result<TurnResponse> {
        let started = Instant::now();
        self.take_usage();
        let (history, session_id) = {
            let mut guard = self.sessions.lock().await;
            let entry = guard.entry(kind.clone()).or_default();
            if req.new_session
                || entry.model != req.model
                || entry.system_prompt != req.system_prompt
            {
                entry.model = req.model.clone();
                entry.system_prompt = req.system_prompt.clone();
                entry.turns.clear();
                entry.session_id.clear();
            }
            if entry.session_id.is_empty() {
                entry.session_id = format!("ses_{}", uuid::Uuid::new_v4().simple());
            }
            (entry.turns.clone(), entry.session_id.clone())
        };

        let fut = async {
            match kind {
                ProviderKind::OpenAiByok => {
                    self.send_openai(byok, req, &history, &session_id, delta_tx.as_ref()).await
                }
                ProviderKind::AnthropicByok => {
                    self.send_anthropic(byok, req, &history, delta_tx.as_ref()).await
                }
                ProviderKind::FreebuffByok => crate::freebuff::send(byok, req, &history).await,
                ProviderKind::GeminiByok => {
                    self.send_gemini(byok, req, &history, delta_tx.as_ref()).await
                }
                _ => Err(anyhow!("not a BYOK provider")),
            }
        };

        let cancel = self.cancel_notify.notified();
        let (raw_text, thoughts) = tokio::select! {
            biased;
            _ = cancel => return Err(anyhow!("BYOK request cancelled")),
            res = fut => res?,
        };

        // Persist compact multi-turn record for KV-cache & action memory on subsequent steps
        if !raw_text.trim().is_empty() {
            let mut guard = self.sessions.lock().await;
            let entry = guard.entry(kind.clone()).or_default();
            // Keep task, verification and recovery notes, never replay a stale UI tree.
            let prior = req.prompt.rsplit_once("\nCURRENT SCREEN UIA DOM:\n")
                .map_or(req.prompt.as_str(), |(context, _)| context);
            let compact_user = if req.images.is_empty() {
                prior.to_owned()
            } else {
                format!("[{} screenshot(s) attached]\n{}", req.images.len(), prior)
            };
            entry.turns.push((compact_user, raw_text.clone()));
            if entry.turns.len() > MAX_BYOK_HISTORY_TURNS {
                let drop_n = entry.turns.len() - MAX_BYOK_HISTORY_TURNS;
                entry.turns.drain(0..drop_n);
            }
        }

        Ok(TurnResponse {
            raw_text,
            thoughts,
            elapsed_ms: started.elapsed().as_millis() as u64,
        })
    }

    async fn send_openai(
        &self,
        byok: &ByokConfig,
        req: &TurnRequest,
        history: &[(String, String)],
        session_id: &str,
        delta_tx: Option<&mpsc::UnboundedSender<TurnDelta>>,
    ) -> Result<(String, String)> {
        // Only a rejected HTTP request is eligible. Once a stream starts, no
        // retry can replay tool calls already emitted to the agent.
        let vision = byok.vision.as_ref().filter(|_| byok.endpoint_label == Some("Groq"));
        let visual = vision.is_some() && !req.images.is_empty();
        let mut routes = Vec::new();
        if !visual {
            routes.push(req.model.clone());
            if let Some(fast) = byok.fallback_model.as_ref().filter(|m| *m != &req.model) {
                routes.push(fast.clone());
            }
        }
        let mut routes = routes.into_iter();
        let mut retried = false;
        let mut route = routes.next();
        let resp = loop {
            let Some(model) = route.as_deref() else {
                let v = vision.expect("Gemini fallback configured");
                let api = ByokConfig {
                    endpoint_label: Some("Gemini"),
                    gemini_api_key: v.key.clone(),
                    ..Default::default()
                };
                let mut next = req.clone();
                next.model.clone_from(&v.model);
                let answer = self.send_gemini(&api, &next, history, delta_tx).await?;
                if !visual {
                    *self.handover.lock().unwrap() = Some(format!("Groq unavailable. Using {}.", v.model));
                }
                return Ok(answer);
            };
            let last = routes.len() == 0 && vision.is_none();
            let id = format!("{}|{}", byok.openai_base_url, model);
            let remaining = self.resting.lock().unwrap().get(&id)
                .and_then(|until| until.checked_duration_since(Instant::now()));
            if let Some(wait) = remaining {
                if last {
                    let seconds = wait.as_secs_f64().ceil() as u64;
                    return Err(anyhow!("HTTP 429 Too Many Requests. Resets in {seconds}s."));
                }
            } else {
                let mut next;
                let current = if model == req.model {
                    req
                } else {
                    next = req.clone();
                    next.model = model.to_owned();
                    if !visual && text_only(&req.model) && !next.images.is_empty() {
                        next.images.clear();
                        next.prompt.insert_str(0, NO_SCREENSHOT);
                    }
                    &next
                };
                let resp = self.openai_request(byok, current, history, session_id)?.send().await?;
                if resp.status().as_u16() == 503 {
                    if !last {
                        route = routes.next();
                        continue;
                    }
                    if !retried {
                        retried = true;
                        drop(resp);
                        tokio::time::sleep(Duration::from_millis(500)).await;
                        continue;
                    }
                }
                // A rejected HTTP request has emitted no deltas. Never restart an SSE stream.
                // The enclosing task deadline and cancellation select remain live during sleep.
                if resp.status().as_u16() == 429 && !retried && vision.is_none() {
                    if let Some(wait) = retry_after(&resp).filter(|s| *s <= 15) {
                        retried = true;
                        drop(resp);
                        tokio::time::sleep(Duration::from_secs(wait)).await;
                        continue;
                    }
                }
                if resp.status().as_u16() != 429 {
                    break resp;
                }
                if let Some(until) = retry_after(&resp)
                    .and_then(|s| Instant::now().checked_add(Duration::from_secs(s)))
                {
                    self.resting.lock().unwrap().insert(id, until);
                }
                if last {
                    break resp;
                }
            }
            route = routes.next();
        };
        let model = route.expect("OpenAI-compatible response");
        if resp.status().is_success() && model != req.model {
            *self.handover.lock().unwrap() = Some(format!(
                "{} unavailable. Using {}.", req.model, model
            ));
        }
        if resp.status().as_u16() == 429 {
            if let Some(seconds) = retry_after(&resp) {
                return Err(anyhow!("HTTP 429 Too Many Requests. Resets in {seconds}s."));
            }
        }
        let resp = ensure_success(resp, byok.openai_api_key.trim()).await?;
        read_sse_or_json(resp, SseVendor::OpenAi, delta_tx, Some(&self.usage)).await
    }

    fn openai_request(
        &self,
        byok: &ByokConfig,
        req: &TurnRequest,
        history: &[(String, String)],
        session_id: &str,
    ) -> Result<reqwest::RequestBuilder> {
        let key = byok.openai_api_key.trim();
        if key.is_empty() {
            return Err(anyhow!("OpenAI API key is empty — set it in Settings"));
        }
        let base = if byok.openai_base_url.trim().is_empty() {
            "https://api.openai.com/v1"
        } else {
            byok.openai_base_url.trim_end_matches('/')
        };

        let mut messages: Vec<Value> = Vec::with_capacity(history.len() * 2 + 2);
        if !req.system_prompt.is_empty() {
            messages.push(json!({ "role": "system", "content": req.system_prompt }));
        }
        for (u, a) in history {
            messages.push(json!({ "role": "user", "content": u }));
            messages.push(json!({ "role": "assistant", "content": a }));
        }
        if req.images.is_empty() {
            messages.push(json!({ "role": "user", "content": req.prompt }));
        } else if text_only(&req.model) {
            // GPT-OSS accepts a text string only, including on warm follow-up turns.
            // Retain the accessibility context and make the missing visual evidence explicit.
            messages.push(json!({ "role": "user", "content": format!("{NO_SCREENSHOT}{}", req.prompt) }));
        } else {
            let mut user_parts = vec![json!({ "type": "text", "text": req.prompt })];
            for img in &req.images {
                let detail = if img.base64_data.len() <= 24_000 { "low" } else { "auto" };
                let mut image = json!({"url": format!("data:{};base64,{}", img.mime_type, img.base64_data)});
                image["detail"] = json!(detail);
                user_parts.push(json!({"type": "image_url", "image_url": image}));
            }
            messages.push(json!({ "role": "user", "content": user_parts }));
        }

        let mut body = json!({
            "model": req.model,
            "messages": messages,
            "stream": true
        });
        if matches!(byok.endpoint_label, Some("OpenAI" | "Groq")) {
            body["stream_options"] = json!({"include_usage":true});
        }
        if is_openai_reasoning_model(&req.model) {
            body["reasoning_effort"] = json!(openai_reasoning_effort(&req.model, req.effort));
            if req.effort == ReasoningEffort::None {
                body["max_completion_tokens"] = json!(byok_max_output_tokens(&req.prompt));
            }
        } else {
            body["temperature"] = json!(0.1);
            if req.effort == ReasoningEffort::None {
                body["max_tokens"] = json!(byok_max_output_tokens(&req.prompt));
            }
        }

        let mut request = self
            .http
            .post(format!("{}/chat/completions", base))
            .bearer_auth(key)
            .header("User-Agent", glide_user_agent())
            .json(&body);
        if is_opencode_gateway(base) {
            request = request.header("x-opencode-session", session_id);
        }
        Ok(request)
    }

    async fn send_anthropic(
        &self,
        byok: &ByokConfig,
        req: &TurnRequest,
        history: &[(String, String)],
        delta_tx: Option<&mpsc::UnboundedSender<TurnDelta>>,
    ) -> Result<(String, String)> {
        let key = byok.anthropic_api_key.trim();
        if key.is_empty() {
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

        let mut messages: Vec<Value> = Vec::with_capacity(history.len() * 2 + 1);
        for (u, a) in history {
            messages.push(json!({ "role": "user", "content": u }));
            messages.push(json!({ "role": "assistant", "content": a }));
        }
        let mut content = Vec::with_capacity(req.images.len() + 1);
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
        content.push(json!({ "type": "text", "text": req.prompt }));
        messages.push(json!({ "role": "user", "content": content }));

        // Mark system prompt with Anthropic ephemeral prompt caching for ~90% TTFT/token savings!
        let max_tok = if req.effort == ReasoningEffort::None {
            byok_max_output_tokens(&req.prompt)
        } else {
            4096
        };
        let mut body = json!({
            "model": req.model,
            "max_tokens": max_tok,
            "stream": true,
            "messages": messages
        });
        if req.effort == ReasoningEffort::None {
            body["thinking"] = json!({ "type": "disabled" });
        }
        if !req.system_prompt.is_empty() {
            body["system"] = json!([{
                "type": "text",
                "text": req.system_prompt,
                "cache_control": { "type": "ephemeral" }
            }]);
        }

        let resp = self
            .http
            .post(endpoint)
            .header("x-api-key", key)
            .header("anthropic-version", "2023-06-01")
            .json(&body)
            .send()
            .await?;
        let resp = ensure_success(resp, key).await?;

        read_sse_or_json(resp, SseVendor::Anthropic, delta_tx, None).await
    }

    async fn send_gemini(
        &self,
        byok: &ByokConfig,
        req: &TurnRequest,
        history: &[(String, String)],
        delta_tx: Option<&mpsc::UnboundedSender<TurnDelta>>,
    ) -> Result<(String, String)> {
        let key = byok.gemini_api_key.trim();
        if key.is_empty() {
            return Err(anyhow!("Gemini API key is empty — set it in Settings"));
        }
        let mut models = self.gemini_models(&req.model, byok)
            .map_err(|wait| anyhow!("Gemini cooling down. Resets in {}s.", wait.as_secs_f64().ceil()))?
            .into_iter().peekable();
        let base = if byok.gemini_base_url.trim().is_empty() {
            "https://generativelanguage.googleapis.com"
        } else {
            byok.gemini_base_url.trim_end_matches('/')
        };

        let mut contents: Vec<Value> = Vec::with_capacity(history.len() * 2 + 1);
        for (u, a) in history {
            contents.push(json!({ "role": "user", "parts": [{ "text": u }] }));
            contents.push(json!({ "role": "model", "parts": [{ "text": a }] }));
        }
        let mut parts = Vec::with_capacity(req.images.len() + 1);
        for img in &req.images {
            parts.push(json!({
                "inlineData": {
                    "mimeType": img.mime_type,
                    "data": img.base64_data
                }
            }));
        }
        parts.push(json!({ "text": req.prompt }));
        contents.push(json!({ "role": "user", "parts": parts }));

        let mut body = json!({ "contents": contents });
        if !req.system_prompt.is_empty() {
            body["system_instruction"] = json!({ "parts": [{ "text": req.system_prompt }] });
        }

        let mut refusals: Vec<String> = Vec::new();
        *self.handover.lock().unwrap() = None;
        loop {
            let model = models.next().unwrap_or_else(|| req.model.clone());
            let last = models.peek().is_none();
            let effort = if byok.endpoint_label == Some("Gemini") {
                ReasoningEffort::None
            } else { req.effort };
            body["generationConfig"] = gemini_generation_config(&model, effort);
            if effort == ReasoningEffort::None {
                body["generationConfig"]["responseMimeType"] = json!("application/json");
                // Newer models may still think a little, which counts as output.
                if !takes_thinking_level(&model) {
                    body["generationConfig"]["maxOutputTokens"] = json!(byok_max_output_tokens(&req.prompt));
                }
            }
            let url = format!("{base}/v1beta/models/{model}:streamGenerateContent?alt=sse");
            let patience = (!last).then_some(self.gemini_patience);
            let (answer, started) = self.ask_gemini(&url, key, &body, delta_tx, patience).await;
            let refusal = match &answer {
                Ok((text, _)) if !started && text.trim().is_empty() => Some("empty answer".to_string()),
                // After the first word its actions may already run, so an error stands.
                Err(e) if !started => {
                    let e = format!("{e:#}");
                    gemini_rest(&e).map(|rest| {
                        self.resting.lock().unwrap().insert(model.clone(), Instant::now() + rest);
                        e
                    })
                }
                _ => None,
            };
            if let Some(refusal) = refusal.filter(|_| !last) {
                refusals.push(format!("{model}: {refusal}"));
                continue;
            }
            if model != req.model {
                refusals.push(format!("{model} took the turn."));
                let note = refusals.join("\n");
                tracing::info!("{note}");
                *self.handover.lock().unwrap() = Some(note);
            }
            return answer;
        }
    }

    /// Asks one model. Also tells whether it had started to answer.
    async fn ask_gemini(
        &self,
        url: &str,
        key: &str,
        body: &Value,
        delta_tx: Option<&mpsc::UnboundedSender<TurnDelta>>,
        patience: Option<Duration>,
    ) -> (Result<(String, String)>, bool) {
        let (tx, mut rx) = mpsc::unbounded_channel();
        let answer = async {
            // reqwest errors include the URL, so the key must not be part of it.
            let mut resp = self.http.post(url).header("x-goog-api-key", key).json(body).send().await?;
            // Earlier candidates already have a stand-in. Only retry the last one, before SSE.
            if patience.is_none() && resp.status().as_u16() == 503 {
                drop(resp);
                tokio::time::sleep(Duration::from_millis(500)).await;
                resp = self.http.post(url).header("x-goog-api-key", key).json(body).send().await?;
            }
            read_sse_or_json(ensure_success(resp, key).await?, SseVendor::Gemini, Some(&tx), None).await
        };
        let silence = tokio::time::sleep(patience.unwrap_or_default());
        tokio::pin!(answer, silence);
        let mut started = false;
        let mut forward = |delta| {
            started = true;
            if let Some(tx) = delta_tx {
                let _ = tx.send(delta);
            }
            true
        };
        let mut waiting = patience.is_some();
        loop {
            tokio::select! {
                biased;
                Some(delta) = rx.recv() => waiting &= !forward(delta),
                res = &mut answer => {
                    while let Ok(delta) = rx.try_recv() {
                        forward(delta);
                    }
                    return (res, started);
                }
                _ = &mut silence, if waiting => return (Err(anyhow!("The model {SILENT}")), false),
            }
        }
    }
}

const MAX_ERROR_BODY_BYTES: usize = 8192;
const MAX_ERROR_SNIPPET_CHARS: usize = 320;

const NO_SCREENSHOT: &str = "No screenshot is available. Use the supplied text, local vision and accessibility bounds. Do not guess visual targets.\n\n";

pub fn text_only(model: &str) -> bool {
    model.rsplit('/').next().is_some_and(|id| id.starts_with("gpt-oss-"))
}

fn retry_after(resp: &reqwest::Response) -> Option<u64> {
    resp.headers().get(reqwest::header::RETRY_AFTER)?.to_str().ok()?.parse().ok()
}

/// Checks an HTTP response status without discarding the provider's error body,
/// and redacts the request secret if a gateway ever echoes it back.
pub(crate) async fn ensure_success(
    mut resp: reqwest::Response,
    secret: &str,
) -> Result<reqwest::Response> {
    let status = resp.status();
    if status.is_success() {
        return Ok(resp);
    }
    let mut raw = Vec::new();
    while raw.len() < MAX_ERROR_BODY_BYTES {
        match resp.chunk().await {
            Ok(Some(chunk)) => {
                let take = (MAX_ERROR_BODY_BYTES - raw.len()).min(chunk.len());
                raw.extend_from_slice(&chunk[..take]);
                if take < chunk.len() {
                    break;
                }
            }
            Ok(None) | Err(_) => break,
        }
    }
    let body = String::from_utf8_lossy(&raw);
    let mut detail = extract_error_detail(&body);
    if !secret.is_empty() && detail.contains(secret) {
        detail = detail.replace(secret, "[REDACTED]");
    }
    let reason = status.canonical_reason().unwrap_or("Error");
    if detail.is_empty() {
        Err(anyhow!("HTTP {} {}", status.as_u16(), reason))
    } else {
        Err(anyhow!("HTTP {} {}: {}", status.as_u16(), reason, detail))
    }
}

fn extract_error_detail(body: &str) -> String {
    let trimmed = body.trim();
    if trimmed.is_empty() {
        return String::new();
    }
    if let Ok(val) = serde_json::from_str::<Value>(trimmed) {
        // Gemini streaming endpoints may wrap errors in a 1-element JSON array: `[{"error": {...}}]`.
        let root = val
            .as_array()
            .and_then(|arr| arr.first())
            .unwrap_or(&val);
        if let Some(err_obj) = root.get("error").and_then(|v| v.as_object()) {
            let mut parts: Vec<String> = Vec::new();
            for field in ["code", "type", "status", "message"] {
                if let Some(s) = err_obj.get(field).and_then(|v| v.as_str()) {
                    let s = s.trim();
                    if !s.is_empty() && !parts.iter().any(|p| p.eq_ignore_ascii_case(s)) {
                        parts.push(s.to_string());
                    }
                }
            }
            if !parts.is_empty() {
                return truncate_snippet(&parts.join(": ")) + &gemini_limit(err_obj);
            }
        }
        for key in ["error", "message", "detail"] {
            if let Some(s) = root.get(key).and_then(|v| v.as_str()) {
                let s = s.trim();
                if !s.is_empty() {
                    return truncate_snippet(s);
                }
            }
        }
    }
    let collapsed = trimmed.split_whitespace().collect::<Vec<_>>().join(" ");
    truncate_snippet(&collapsed)
}

/// Which limit was reached and when it ends, from the details of a Google error.
fn gemini_limit(error: &serde_json::Map<String, Value>) -> String {
    let Some(details) = error.get("details") else { return String::new() };
    if details.to_string().contains("PerDay") {
        return format!(" {DAILY_LIMIT}");
    }
    let delay = details.as_array().into_iter().flatten().find_map(|d| d.get("retryDelay")?.as_str());
    match delay.and_then(|d| d.trim_end_matches('s').parse::<f64>().ok()) {
        Some(secs) => format!(" Resets in {}s.", secs.ceil().max(1.0)),
        None => String::new(),
    }
}

fn truncate_snippet(s: &str) -> String {
    let mut out = String::new();
    for (i, ch) in s.chars().enumerate() {
        if i >= MAX_ERROR_SNIPPET_CHARS {
            out.push('…');
            break;
        }
        out.push(ch);
    }
    out
}

#[derive(Clone, Copy)]
enum SseVendor {
    OpenAi,
    Anthropic,
    Gemini,
}

async fn read_sse_or_json(
    mut resp: reqwest::Response,
    vendor: SseVendor,
    delta_tx: Option<&mpsc::UnboundedSender<TurnDelta>>,
    usage: Option<&std::sync::Mutex<Option<(u64, u64)>>>,
) -> Result<(String, String)> {
    let record = |event: &Value| {
        let Some(slot) = usage else { return };
        let counts = event.get("usage").filter(|u| u.is_object()).unwrap_or(&event["x_groq"]["usage"]);
        if let (Some(input), Some(output)) = (counts["prompt_tokens"].as_u64(), counts["completion_tokens"].as_u64()) {
            *slot.lock().unwrap() = Some((input, output));
        }
    };
    let is_sse = resp
        .headers()
        .get(reqwest::header::CONTENT_TYPE)
        .and_then(|v| v.to_str().ok())
        .is_some_and(|ct| ct.to_ascii_lowercase().contains("text/event-stream"));

    if !is_sse {
        let body: Value = resp.json().await?;
        record(&body);
        let text = extract_non_stream_text(&body, vendor);
        return Ok((text, String::new()));
    }

    let mut text = String::new();
    let mut thoughts = String::new();
    // Keep raw bytes until a line is complete: a chunk can end inside a multi-byte character.
    let mut buf: Vec<u8> = Vec::new();

    while let Some(chunk) = resp.chunk().await? {
        buf.extend_from_slice(&chunk);
        while let Some(nl) = buf.iter().position(|&b| b == b'\n') {
            let line = String::from_utf8_lossy(&buf[..nl]).trim().to_string();
            buf.drain(..=nl);
            let Some(data) = line.strip_prefix("data:").map(str::trim) else {
                continue;
            };
            if data.is_empty() || data == "[DONE]" {
                continue;
            }
            let Ok(evt) = serde_json::from_str::<Value>(data) else {
                continue;
            };
            record(&evt);
            consume_sse_event(&evt, vendor, &mut text, &mut thoughts, delta_tx);
        }
    }

    // Drain any final line without trailing newline
    let tail = String::from_utf8_lossy(&buf);
    if let Some(data) = tail.trim().strip_prefix("data:").map(str::trim) {
        if !data.is_empty() && data != "[DONE]" {
            if let Ok(evt) = serde_json::from_str::<Value>(data) {
                record(&evt);
                consume_sse_event(&evt, vendor, &mut text, &mut thoughts, delta_tx);
            }
        }
    }

    Ok((text, thoughts))
}

fn consume_sse_event(
    evt: &Value,
    vendor: SseVendor,
    text: &mut String,
    thoughts: &mut String,
    delta_tx: Option<&mpsc::UnboundedSender<TurnDelta>>,
) {
    match vendor {
        SseVendor::OpenAi => {
            if let Some(delta) = evt.pointer("/choices/0/delta") {
                if let Some(th) = delta
                    .get("reasoning_content")
                    .or_else(|| delta.get("reasoning"))
                    .and_then(|v| v.as_str())
                {
                    if !th.is_empty() {
                        thoughts.push_str(th);
                        if let Some(tx) = delta_tx {
                            let _ = tx.send(TurnDelta::Thought(th.to_string()));
                        }
                    }
                }
                if let Some(c) = delta.get("content").and_then(|v| v.as_str()) {
                    if !c.is_empty() {
                        text.push_str(c);
                        if let Some(tx) = delta_tx {
                            let _ = tx.send(TurnDelta::Text(c.to_string()));
                        }
                    }
                }
            }
        }
        SseVendor::Anthropic => {
            if evt.get("type").and_then(|v| v.as_str()) == Some("content_block_delta") {
                if let Some(delta) = evt.get("delta") {
                    let dtype = delta.get("type").and_then(|v| v.as_str()).unwrap_or("");
                    if dtype == "thinking_delta" {
                        if let Some(th) = delta.get("thinking").and_then(|v| v.as_str()) {
                            if !th.is_empty() {
                                thoughts.push_str(th);
                                if let Some(tx) = delta_tx {
                                    let _ = tx.send(TurnDelta::Thought(th.to_string()));
                                }
                            }
                        }
                    } else if dtype == "text_delta" {
                        if let Some(c) = delta.get("text").and_then(|v| v.as_str()) {
                            if !c.is_empty() {
                                text.push_str(c);
                                if let Some(tx) = delta_tx {
                                    let _ = tx.send(TurnDelta::Text(c.to_string()));
                                }
                            }
                        }
                    }
                }
            }
        }
        SseVendor::Gemini => {
            if let Some(parts) = evt
                .pointer("/candidates/0/content/parts")
                .and_then(|v| v.as_array())
            {
                for part in parts {
                    let Some(txt) = part.get("text").and_then(|v| v.as_str()) else {
                        continue;
                    };
                    if txt.is_empty() {
                        continue;
                    }
                    if part.get("thought").and_then(|v| v.as_bool()).unwrap_or(false) {
                        thoughts.push_str(txt);
                        if let Some(tx) = delta_tx {
                            let _ = tx.send(TurnDelta::Thought(txt.to_string()));
                        }
                    } else {
                        text.push_str(txt);
                        if let Some(tx) = delta_tx {
                            let _ = tx.send(TurnDelta::Text(txt.to_string()));
                        }
                    }
                }
            }
        }
    }
}

fn extract_non_stream_text(resp: &Value, vendor: SseVendor) -> String {
    match vendor {
        SseVendor::OpenAi => resp
            .pointer("/choices/0/message/content")
            .and_then(|v| v.as_str())
            .unwrap_or("")
            .to_string(),
        SseVendor::Anthropic => resp
            .pointer("/content/0/text")
            .and_then(|v| v.as_str())
            .unwrap_or("")
            .to_string(),
        SseVendor::Gemini => resp
            .pointer("/candidates/0/content/parts/0/text")
            .and_then(|v| v.as_str())
            .unwrap_or("")
            .to_string(),
    }
}

fn is_openai_reasoning_model(model: &str) -> bool {
    let m = model.trim().to_ascii_lowercase();
    m.starts_with("o1")
        || m.starts_with("o3")
        || m.starts_with("o4")
        || m.starts_with("gpt-5")
        || m.starts_with("gpt-6")
}

fn byok_max_output_tokens(prompt: &str) -> u32 {
    let low = prompt.to_ascii_lowercase();
    if low.contains("draw_strokes")
        || low.contains("mspaint")
        || low.contains("blender")
        || low.contains("excalidraw")
        || low.contains("essay")
        || low.contains("story")
    {
        2048
    } else {
        512
    }
}

fn openai_reasoning_effort(model: &str, effort: ReasoningEffort) -> &'static str {
    if effort == ReasoningEffort::None {
        let m = model.trim().to_ascii_lowercase();
        if m.starts_with("o1") || m.starts_with("o3") || m.starts_with("o4") {
            return "low";
        }
    }
    effort.as_str()
}

fn takes_thinking_level(model: &str) -> bool {
    ["gemini-3", "gemini-4", "helium"].iter().any(|family| model.contains(family))
}

/// Gemini 3 and newer take a thinking level instead of a token budget, and no temperature.
pub(crate) fn gemini_generation_config(model: &str, effort: ReasoningEffort) -> Value {
    let m = model.trim().to_ascii_lowercase();
    if takes_thinking_level(&m) {
        let level = match effort {
            // The lowest level there is. Neon and Carbon start at "low".
            ReasoningEffort::None if m.starts_with("gemini-3.8-") => "low",
            ReasoningEffort::None if m.contains("flash") || m.contains("helium") => "minimal",
            ReasoningEffort::None => "low",
            ReasoningEffort::XHigh if m.contains("gemini-3") || m.contains("carbon") => "high",
            effort => effort.as_str(),
        };
        return json!({ "thinkingConfig": { "thinkingLevel": level } });
    }
    let mut config = json!({ "temperature": 0.1 });
    if let Some(budget) = gemini_thinking_budget(&m, effort) {
        config["thinkingConfig"] = json!({ "thinkingBudget": budget });
    }
    config
}

fn gemini_thinking_budget(model: &str, effort: ReasoningEffort) -> Option<u32> {
    let m = model.trim().to_ascii_lowercase();
    if !m.contains("2.5") {
        return None;
    }
    let is_flash = m.contains("flash") || m.contains("lite");
    Some(match effort {
        ReasoningEffort::None => if is_flash { 0 } else { 128 },
        ReasoningEffort::Low => if is_flash { 0 } else { 256 },
        ReasoningEffort::Medium => 1024,
        ReasoningEffort::High => 4096,
        ReasoningEffort::XHigh => 8192,
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::types::ChatImage;
    use tokio::io::{AsyncReadExt, AsyncWriteExt};
    use tokio::net::TcpListener;

    #[test]
    fn opencode_gateway_uses_its_session_header() {
        assert!(is_opencode_gateway("https://opencode.ai/inference/go/openai/v1"));
        assert!(is_opencode_gateway("https://opencode.ai/zen/v1"));
        assert!(!is_opencode_gateway("https://api.openai.com/v1"));
        assert!(!is_opencode_gateway("https://notopencode.ai.example/v1"));
        assert!(glide_user_agent().starts_with("glide/"));
    }

    #[test]
    fn no_think_mode_maps_cleanly_for_openai_and_gemini() {
        assert_eq!(openai_reasoning_effort("gpt-5.4-mini", ReasoningEffort::None), "none");
        assert_eq!(openai_reasoning_effort("gpt-6-luna", ReasoningEffort::None), "none");
        assert_eq!(openai_reasoning_effort("o3-mini", ReasoningEffort::None), "low");
        assert_eq!(gemini_thinking_budget("gemini-2.5-flash", ReasoningEffort::None), Some(0));
        assert_eq!(gemini_thinking_budget("gemini-2.5-pro", ReasoningEffort::None), Some(128));
    }

    async fn spawn_mock_http(
        responses: Vec<(&'static str, String)>,
    ) -> (String, tokio::task::JoinHandle<Vec<String>>) {
        spawn_http_status(responses.into_iter().map(|(mime, body)| ("200 OK", mime, body)).collect()).await
    }

    async fn spawn_http_status(
        responses: Vec<(&'static str, &'static str, String)>,
    ) -> (String, tokio::task::JoinHandle<Vec<String>>) {
        let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
        let addr = listener.local_addr().unwrap();
        let handle = tokio::spawn(async move {
            let mut captured = Vec::new();
            for (status, content_type, body) in responses {
                let (mut sock, _) = listener.accept().await.unwrap();
                let mut req_bytes = Vec::new();
                let mut tmp = [0u8; 4096];
                let mut content_len = 0usize;
                let mut header_end = None;
                loop {
                    let n = sock.read(&mut tmp).await.unwrap();
                    if n == 0 {
                        break;
                    }
                    req_bytes.extend_from_slice(&tmp[..n]);
                    if header_end.is_none() {
                        if let Some(pos) = req_bytes.windows(4).position(|w| w == b"\r\n\r\n") {
                            header_end = Some(pos + 4);
                            let hdr = String::from_utf8_lossy(&req_bytes[..pos]);
                            for line in hdr.lines() {
                                if let Some((k, v)) = line.split_once(':') {
                                    if k.eq_ignore_ascii_case("content-length") {
                                        content_len = v.trim().parse().unwrap_or(0);
                                    }
                                }
                            }
                        }
                    }
                    if let Some(he) = header_end {
                        if req_bytes.len() >= he + content_len {
                            break;
                        }
                    }
                }
                captured.push(String::from_utf8_lossy(&req_bytes).to_string());
                let resp = format!(
                    "HTTP/1.1 {status}\r\nContent-Type: {content_type}\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{body}",
                    body.len()
                );
                sock.write_all(resp.as_bytes()).await.unwrap();
                let _ = sock.shutdown().await;
            }
            captured
        });
        (format!("http://{}", addr), handle)
    }

    /// Serves one SSE response whose events arrive `gap` apart, as a slow model streams.
    async fn spawn_drip_sse(events: Vec<String>, gap: Duration) -> String {
        let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
        let base = format!("http://{}", listener.local_addr().unwrap());
        tokio::spawn(async move {
            let (mut sock, _) = listener.accept().await.unwrap();
            let mut tmp = [0u8; 8192];
            let _ = sock.read(&mut tmp).await;
            sock.write_all(
                b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\nConnection: close\r\n\r\n",
            )
            .await
            .unwrap();
            for evt in events {
                tokio::time::sleep(gap).await;
                if sock.write_all(evt.as_bytes()).await.is_err() {
                    return;
                }
            }
            let _ = sock.shutdown().await;
        });
        base
    }

    fn openai_turn(base: String) -> (ByokConfig, TurnRequest) {
        (
            ByokConfig {
                openai_api_key: "sk-test".into(),
                openai_base_url: base,
                ..Default::default()
            },
            TurnRequest {
                system_prompt: "SYS".into(),
                prompt: "Go".into(),
                images: vec![],
                model: "gpt-5.4-mini".into(),
                effort: ReasoningEffort::High,
                codex_fast: false,
                new_session: true,
            },
        )
    }

    #[tokio::test]
    async fn a_stream_longer_than_the_idle_timeout_still_completes() {
        // Six events 200 ms apart take about 1.2 s, longer than the 500 ms limit, but the
        // connection is never idle for 500 ms, so the reply must arrive whole.
        let mut events: Vec<String> = ["{", "\\\"done\\\":", "\\\"a", "b", "c\\\"", "}"]
            .iter()
            .map(|t| format!("data: {{\"choices\":[{{\"delta\":{{\"content\":\"{t}\"}}}}]}}\n\n"))
            .collect();
        events.push("data: [DONE]\n\n".into());
        let base = spawn_drip_sse(events, Duration::from_millis(200)).await;
        let (cfg, req) = openai_turn(base);
        let r = WarmByokClient::with_idle_timeout(Duration::from_millis(500))
            .send_turn(&ProviderKind::OpenAiByok, &cfg, &req, None)
            .await
            .unwrap();
        assert_eq!(r.raw_text, "{\"done\":\"abc\"}");
    }

    #[tokio::test]
    async fn a_stalled_stream_still_times_out() {
        let first = "data: {\"choices\":[{\"delta\":{\"content\":\"{\"}}]}\n\n".to_string();
        let base = spawn_drip_sse(
            vec![first, "data: [DONE]\n\n".into()],
            Duration::from_secs(3),
        )
        .await;
        let (cfg, req) = openai_turn(base);
        let started = std::time::Instant::now();
        let err = WarmByokClient::with_idle_timeout(Duration::from_millis(300))
            .send_turn(&ProviderKind::OpenAiByok, &cfg, &req, None)
            .await
            .unwrap_err();
        assert!(started.elapsed() < Duration::from_secs(2), "{err:#}");
    }

    #[tokio::test]
    async fn openai_byok_key_is_not_forwarded_on_a_cross_host_redirect() {
        let sse = "data: {\"choices\":[{\"delta\":{\"content\":\"{\\\"done\\\":\\\"ok\\\"}\"}}]}\n\ndata: [DONE]\n\n".to_string();
        let (other, other_srv) = spawn_mock_http(vec![("text/event-stream", sse)]).await;
        let other_port = other.rsplit(':').next().unwrap().to_string();

        let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
        let base = format!("http://{}", listener.local_addr().unwrap());
        let first = tokio::spawn(async move {
            let (mut sock, _) = listener.accept().await.unwrap();
            let mut buf = [0u8; 8192];
            let n = sock.read(&mut buf).await.unwrap();
            let req = String::from_utf8_lossy(&buf[..n]).to_string();
            let resp = format!(
                "HTTP/1.1 307 Temporary Redirect\r\nLocation: http://localhost:{other_port}/chat/completions\r\nContent-Length: 0\r\nConnection: close\r\n\r\n"
            );
            sock.write_all(resp.as_bytes()).await.unwrap();
            let _ = sock.shutdown().await;
            req
        });

        let cfg = ByokConfig {
            openai_api_key: "sk-test".into(),
            openai_base_url: base,
            ..Default::default()
        };
        let r = WarmByokClient::new()
            .send_turn(
                &ProviderKind::OpenAiByok,
                &cfg,
                &TurnRequest {
                    system_prompt: String::new(),
                    prompt: "hi".into(),
                    images: vec![],
                    model: "openai/gpt-4.1-mini".into(),
                    effort: ReasoningEffort::Low,
                    codex_fast: false,
                    new_session: true,
                },
                None,
            )
            .await
            .unwrap();
        assert_eq!(r.raw_text, "{\"done\":\"ok\"}");

        let first_req = first.await.unwrap().to_ascii_lowercase();
        assert!(first_req.contains("authorization: bearer sk-test"));
        let redirected = other_srv.await.unwrap().remove(0).to_ascii_lowercase();
        assert!(redirected.starts_with("post /chat/completions"));
        assert!(!redirected.contains("authorization"));
        assert!(!redirected.contains("sk-test"));
    }

    #[tokio::test]
    async fn openai_byok_streams_sse_and_preserves_multiturn_history() {
        let sse1 = "data: {\"choices\":[{\"delta\":{\"content\":\"{\\\"done\\\":\"}}]}\n\ndata: {\"choices\":[{\"delta\":{\"content\":\"\\\"step1\\\"}\"}}]}\n\ndata: [DONE]\n\n".to_string();
        let sse2 = "data: {\"choices\":[{\"delta\":{\"content\":\"{\\\"done\\\":\\\"step2\\\"}\"}}]}\n\ndata: [DONE]\n\n".to_string();
        let (base, srv) = spawn_mock_http(vec![
            ("text/event-stream", sse1),
            ("text/event-stream", sse2),
        ])
        .await;

        let client = WarmByokClient::new();
        let cfg = ByokConfig {
            openai_api_key: "sk-test".into(),
            openai_base_url: base,
            ..Default::default()
        };
        let r1 = client
            .send_turn(
                &ProviderKind::OpenAiByok,
                &cfg,
                &TurnRequest {
                    system_prompt: "SYS".into(),
                    prompt: "First turn".into(),
                    images: vec![],
                    model: "gpt-5.4-mini".into(),
                    effort: ReasoningEffort::Low,
                    codex_fast: false,
                    new_session: true,
                },
                None,
            )
            .await
            .unwrap();
        assert_eq!(r1.raw_text, "{\"done\":\"step1\"}");

        let r2 = client
            .send_turn(
                &ProviderKind::OpenAiByok,
                &cfg,
                &TurnRequest {
                    system_prompt: "SYS".into(),
                    prompt: "Second turn".into(),
                    images: vec![],
                    model: "gpt-5.4-mini".into(),
                    effort: ReasoningEffort::Low,
                    codex_fast: false,
                    new_session: false,
                },
                None,
            )
            .await
            .unwrap();
        assert_eq!(r2.raw_text, "{\"done\":\"step2\"}");

        let reqs = srv.await.unwrap();
        assert!(reqs[0].contains("\"reasoning_effort\":\"low\""));
        assert!(!reqs[0].contains("\"temperature\""));
        // Second turn MUST include Turn 1's user + assistant messages in history!
        assert!(reqs[1].contains("First turn"));
        assert!(reqs[1].contains("step1"));
        assert!(reqs[1].contains("Second turn"));
    }

    #[tokio::test]
    async fn short_reset_retries_only_the_rejected_turn_and_omits_old_screen() {
        let limited = ("429 Too Many Requests\r\nRetry-After: 0", "application/json", "{}".into());
        let ok = ("200 OK", "application/json", r#"{"choices":[{"message":{"content":"Ready"}}],"usage":{"prompt_tokens":12,"completion_tokens":3}}"#.into());
        let (base, server) = spawn_http_status(vec![ok.clone(), limited, ok]).await;
        let cfg = ByokConfig { openai_api_key: "mock".into(), openai_base_url: base, ..Default::default() };
        let client = WarmByokClient::new();
        let mut req = gemini_turn("model", true);
        req.prompt = "Opened file\nCURRENT SCREEN UIA DOM:\nexpired-tree".into();
        client.send_turn(&ProviderKind::OpenAiByok, &cfg, &req, None).await.unwrap();
        req.new_session = false;
        req.prompt = "Current UI".into();
        client.send_turn(&ProviderKind::OpenAiByok, &cfg, &req, None).await.unwrap();
        let sent = server.await.unwrap();
        assert_eq!(client.take_usage(), Some((12,3)));
        assert_eq!(sent[1], sent[2]);
        assert!(sent[2].contains("Opened file") && !sent[2].contains("expired-tree"));
    }

    #[tokio::test]
    async fn stop_cancels_short_rate_limit_wait() {
        let limited = ("429 Too Many Requests\r\nRetry-After: 12", "application/json", "{}".into());
        let (base, server) = spawn_http_status(vec![limited]).await;
        let cfg = ByokConfig { openai_api_key: "mock".into(), openai_base_url: base, ..Default::default() };
        let client = WarmByokClient::new();
        let req = gemini_turn("model", true);
        let turn = client.send_turn(&ProviderKind::OpenAiByok, &cfg, &req, None);
        tokio::pin!(turn);
        tokio::select! {
            _ = server => client.cancel_inflight(),
            _ = &mut turn => panic!("returned before the user could stop"),
        }
        assert!(tokio::time::timeout(Duration::from_secs(1), turn).await.unwrap()
            .unwrap_err().to_string().contains("cancelled"));
    }

    #[tokio::test]
    async fn groq_rate_limit_uses_one_fallback_and_remembers_retry_after() {
        let limited = ("429 Too Many Requests\r\nRetry-After: 42", "application/json", "{}".into());
        let ok = ("200 OK", "application/json", r#"{"choices":[{"message":{"content":"Ready"}}]}"#.into());
        let (base, server) = spawn_http_status(vec![limited.clone(), ok, limited]).await;
        let cfg = ByokConfig {
            openai_api_key: "mock".into(),
            openai_base_url: base,
            fallback_model: Some("small".into()),
            ..Default::default()
        };
        let client = WarmByokClient::new();
        let mut req = gemini_turn("openai/gpt-oss-120b", true);
        req.images.push(ChatImage { mime_type: "image/jpeg".into(), base64_data: "XYZ".into() });
        let kind = ProviderKind::OpenAiByok;
        let result = client.send_turn(&kind, &cfg, &req, None).await.unwrap();
        assert_eq!(result.raw_text, "Ready");
        assert!(client.take_handover().unwrap().contains("small"));
        req.new_session = false;
        let error = client.send_turn(&kind, &cfg, &req, None).await.unwrap_err();
        assert!(error.to_string().contains("42s"));
        let sent = server.await.unwrap();
        assert!(sent[0].contains("gpt-oss-120b"));
        assert!(sent[1].contains("small") && sent[2].contains("small"));
        assert!(sent[2].contains("Ready"));
        assert!(sent.iter().all(|body| !body.contains("base64,XYZ")));
    }

    #[tokio::test]
    async fn no_fallback_on_bad_credentials() {
        let (base, server) = spawn_http_status(vec![("401 Unauthorized", "application/json", "{}".into())]).await;
        let cfg = ByokConfig {
            openai_api_key: "mock".into(),
            openai_base_url: base,
            fallback_model: Some("small".into()),
            ..Default::default()
        };
        let err = WarmByokClient::new().send_turn(
            &ProviderKind::OpenAiByok, &cfg, &gemini_turn("large", true), None,
        ).await.unwrap_err();
        assert!(err.to_string().contains("401"));
        assert_eq!(server.await.unwrap().len(), 1);
    }

    #[tokio::test]
    async fn text_only_followup_keeps_history_and_omits_image_parts() {
        let response = r#"{"choices":[{"message":{"content":"Ready"}}]}"#.to_string();
        let (base, server) = spawn_mock_http(vec![("application/json", response); 3]).await;
        let cfg = ByokConfig {
            openai_api_key: "test".into(),
            openai_base_url: base,
            ..Default::default()
        };
        let client = WarmByokClient::new();
        let mut req = TurnRequest {
            system_prompt: "SYS".into(),
            prompt: "Hello".into(),
            images: vec![],
            model: "openai/gpt-oss-120b".into(),
            effort: ReasoningEffort::Low,
            codex_fast: false,
            new_session: true,
        };
        client.send_turn(&ProviderKind::OpenAiByok, &cfg, &req, None).await.unwrap();
        req.new_session = false;
        req.prompt = "Explain this".into();
        req.images.push(ChatImage { mime_type: "image/jpeg".into(), base64_data: "XYZ".into() });
        client.send_turn(&ProviderKind::OpenAiByok, &cfg, &req, None).await.unwrap();
        req.model = "vision-model".into();
        client.send_turn(&ProviderKind::OpenAiByok, &cfg, &req, None).await.unwrap();
        let requests = server.await.unwrap();
        let body: Value = serde_json::from_str(requests[1].split_once("\r\n\r\n").unwrap().1).unwrap();
        let messages = body["messages"].as_array().unwrap();
        assert_eq!(messages[1]["content"], "Hello");
        assert_eq!(messages[2]["content"], "Ready");
        assert!(messages[3]["content"].as_str().unwrap().contains("Explain this"));
        assert!(!requests[1].contains("base64,XYZ"));
        assert!(requests[2].contains("base64,XYZ"));
    }

    #[tokio::test]
    async fn anthropic_byok_enables_ephemeral_prompt_caching_and_streams_thinking() {
        let sse = concat!(
            "event: content_block_delta\n",
            "data: {\"type\":\"content_block_delta\",\"delta\":{\"type\":\"thinking_delta\",\"thinking\":\"plan\"}}\n\n",
            "event: content_block_delta\n",
            "data: {\"type\":\"content_block_delta\",\"delta\":{\"type\":\"text_delta\",\"text\":\"{\\\"done\\\":\\\"ok\\\"}\"}}\n\n"
        )
        .to_string();
        let (base, srv) = spawn_mock_http(vec![("text/event-stream", sse)]).await;

        let client = WarmByokClient::new();
        let cfg = ByokConfig {
            anthropic_api_key: "sk-ant-test".into(),
            anthropic_base_url: base,
            ..Default::default()
        };
        let r = client
            .send_turn(
                &ProviderKind::AnthropicByok,
                &cfg,
                &TurnRequest {
                    system_prompt: "SYS_CACHED".into(),
                    prompt: "Check canvas".into(),
                    images: vec![ChatImage {
                        mime_type: "image/jpeg".into(),
                        base64_data: "XYZ".into(),
                    }],
                    model: "claude-sonnet-5-6".into(),
                    effort: ReasoningEffort::Low,
                    codex_fast: false,
                    new_session: true,
                },
                None,
            )
            .await
            .unwrap();
        assert_eq!(r.thoughts, "plan");
        assert_eq!(r.raw_text, "{\"done\":\"ok\"}");

        let reqs = srv.await.unwrap();
        assert!(reqs[0].contains("\"cache_control\":{\"type\":\"ephemeral\"}"));
        assert!(reqs[0].contains("\"max_tokens\":4096"));
        assert!(reqs[0].contains("\"data\":\"XYZ\""));
    }

    #[tokio::test]
    async fn gemini_byok_streams_sse_thoughts_and_sets_low_thinking_budget() {
        let sse = concat!(
            "data: {\"candidates\":[{\"content\":{\"parts\":[{\"text\":\"fast\",\"thought\":true}]}}]}\n\n",
            "data: {\"candidates\":[{\"content\":{\"parts\":[{\"text\":\"{\\\"done\\\":\\\"gem\\\"}\"}]}}]}\n\n"
        )
        .to_string();
        let (base, srv) = spawn_mock_http(vec![("text/event-stream", sse)]).await;

        let client = WarmByokClient::new();
        let cfg = ByokConfig {
            gemini_api_key: "AIza-test".into(),
            gemini_base_url: base,
            ..Default::default()
        };
        let r = client
            .send_turn(
                &ProviderKind::GeminiByok,
                &cfg,
                &TurnRequest {
                    system_prompt: "SYS_GEM".into(),
                    prompt: "Go".into(),
                    images: vec![],
                    model: "gemini-2.5-flash".into(),
                    effort: ReasoningEffort::Low,
                    codex_fast: false,
                    new_session: true,
                },
                None,
            )
            .await
            .unwrap();
        assert_eq!(r.thoughts, "fast");
        assert_eq!(r.raw_text, "{\"done\":\"gem\"}");

        let reqs = srv.await.unwrap();
        assert!(reqs[0].contains("streamGenerateContent?alt=sse"));
        assert!(reqs[0].contains("\"thinkingBudget\":0"));
    }

    #[test]
    fn newer_gemini_models_take_a_thinking_level() {
        for (model, effort, level) in [
            ("gemini-helium", ReasoningEffort::Low, "low"),
            ("gemini-helium", ReasoningEffort::None, "minimal"),
            ("gemini-4-carbon", ReasoningEffort::None, "low"),
            ("gemini-helium", ReasoningEffort::XHigh, "xhigh"),
            ("gemini-4-neon", ReasoningEffort::XHigh, "xhigh"),
            ("gemini-4-carbon", ReasoningEffort::XHigh, "high"),
            ("gemini-3.5-flash-lite", ReasoningEffort::XHigh, "high"),
        ] {
            assert_eq!(
                gemini_generation_config(model, effort),
                json!({ "thinkingConfig": { "thinkingLevel": level } }),
                "{model}"
            );
        }
        assert_eq!(
            gemini_generation_config("gemini-2.5-pro", ReasoningEffort::Low),
            json!({ "temperature": 0.1, "thinkingConfig": { "thinkingBudget": 256 } })
        );
    }

    /// "Test API" in Settings shows errors as they are, so they must never contain the key.
    #[tokio::test]
    async fn gemini_errors_do_not_contain_the_api_key() {
        const KEY: &str = "AIza-secret-key";
        let request = TurnRequest {
            system_prompt: String::new(),
            prompt: "Go".into(),
            images: vec![],
            model: "gemini-2.5-flash".into(),
            effort: ReasoningEffort::Low,
            codex_fast: false,
            new_session: true,
        };
        let config = |base: String| ByokConfig {
            gemini_api_key: KEY.into(),
            gemini_base_url: base,
            ..Default::default()
        };

        // The provider rejects the request.
        let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
        let base = format!("http://{}", listener.local_addr().unwrap());
        let server = tokio::spawn(async move {
            let (mut sock, _) = listener.accept().await.unwrap();
            let mut bytes = vec![0u8; 4096];
            let n = sock.read(&mut bytes).await.unwrap();
            sock.write_all(b"HTTP/1.1 429 Too Many Requests\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
                .await
                .unwrap();
            let _ = sock.shutdown().await;
            // Closing with unread request bytes could reset the connection.
            let _ = sock.read_to_end(&mut Vec::new()).await;
            String::from_utf8_lossy(&bytes[..n]).to_string()
        });
        let err = WarmByokClient::new()
            .send_turn(&ProviderKind::GeminiByok, &config(base.clone()), &request, None)
            .await
            .unwrap_err();
        let sent = server.await.unwrap();
        let shown = format!("{err:#}");
        assert!(shown.contains("429"), "{shown}");
        assert!(!shown.contains(KEY), "{shown}");
        assert!(sent.contains(&format!("x-goog-api-key: {KEY}")), "{sent}");
        assert!(!sent.lines().next().unwrap().contains(KEY), "{sent}");

        // The server is gone, so the connection itself fails.
        let err = WarmByokClient::new()
            .send_turn(&ProviderKind::GeminiByok, &config(base.clone()), &request, None)
            .await
            .unwrap_err();
        assert!(!format!("{err:#} {err:?}").contains(KEY), "{err:#}");
        let err = crate::test_byok_connection(&ProviderKind::GeminiByok, &config(base), "")
            .await
            .unwrap_err();
        assert!(!format!("{err:#} {err:?}").contains(KEY), "{err:#}");
    }

    #[tokio::test]
    async fn gemini_connection_test_sends_the_key_as_a_header() {
        let body = r#"{"models":[{"name":"models/gemini-2.5-flash"}]}"#.to_string();
        let (base, srv) = spawn_mock_http(vec![("application/json", body)]).await;
        let cfg = ByokConfig {
            gemini_api_key: "AIza-test".into(),
            gemini_base_url: base,
            ..Default::default()
        };
        let status = crate::test_byok_connection(&ProviderKind::GeminiByok, &cfg, "").await.unwrap();
        assert!(status.contains("1 models visible"), "{status}");
        let reqs = srv.await.unwrap();
        assert!(reqs[0].starts_with("GET /v1beta/models HTTP/1.1"), "{}", reqs[0]);
        assert!(reqs[0].contains("x-goog-api-key: AIza-test"), "{}", reqs[0]);
    }

    /// Answers each request through `reply`, which gets the model name. None keeps the request open.
    async fn gemini_server(
        reply: fn(&str) -> Option<(&'static str, &'static str)>,
    ) -> (ByokConfig, Arc<Mutex<Vec<(String, String)>>>) {
        let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
        let cfg = ByokConfig {
            gemini_api_key: "AIza-test".into(),
            gemini_base_url: format!("http://{}", listener.local_addr().unwrap()),
            gemini_free_key: true,
            ..Default::default()
        };
        let seen = Arc::new(Mutex::new(Vec::new()));
        let log = seen.clone();
        tokio::spawn(async move {
            let mut silent = Vec::new();
            loop {
                let (mut sock, _) = listener.accept().await.unwrap();
                let mut request = String::new();
                // The body ends with the closing brace of the JSON object.
                while !request.contains("\r\n\r\n{") || !request.ends_with("}}}") {
                    let mut buf = [0u8; 8192];
                    let n = sock.read(&mut buf).await.unwrap();
                    assert!(n > 0, "{request}");
                    request.push_str(&String::from_utf8_lossy(&buf[..n]));
                }
                let model = request.split("/models/").nth(1).unwrap().split(':').next().unwrap().to_string();
                let answer = reply(&model);
                log.lock().await.push((model, request));
                let Some((status, body)) = answer else {
                    silent.push(sock);
                    continue;
                };
                let head = format!("HTTP/1.1 {status}\r\nContent-Type: application/json\r\nContent-Length: {}\r\nConnection: close\r\n\r\n", body.len());
                sock.write_all((head + body).as_bytes()).await.unwrap();
            }
        });
        (cfg, seen)
    }

    const DONE: &str = r#"{"candidates":[{"content":{"parts":[{"text":"done"}]}}]}"#;

    fn gemini_turn(model: &str, new_session: bool) -> TurnRequest {
        TurnRequest {
            system_prompt: String::new(),
            prompt: "Go".into(),
            images: vec![],
            model: model.into(),
            effort: ReasoningEffort::Low,
            codex_fast: false,
            new_session,
        }
    }

    #[tokio::test]
    async fn a_gemini_model_at_its_limit_hands_over_and_rests() {
        let (cfg, seen) = gemini_server(|model| {
            Some(match model {
                "gemini-3.5-flash-lite" => ("429 Too Many Requests", r#"{"error":{"message":"You exceeded your current quota","details":[{"retryDelay":"23.4s"}]}}"#),
                "gemini-3.1-flash-lite" => ("503 Service Unavailable", "{}"),
                _ => ("200 OK", DONE),
            })
        })
        .await;
        let client = WarmByokClient::new();
        for new_session in [true, false] {
            let turn = gemini_turn("gemini-3.5-flash-lite", new_session);
            let reply = client.send_turn(&ProviderKind::GeminiByok, &cfg, &turn, None).await.unwrap();
            assert_eq!(reply.raw_text, "done");
        }
        let note = client.take_handover().unwrap();
        assert!(note.ends_with("gemini-3.6-flash took the turn."), "{note}");
        let seen = seen.lock().await;
        let models: Vec<&str> = seen.iter().map(|(m, _)| m.as_str()).collect();
        assert_eq!(models, ["gemini-3.5-flash-lite", "gemini-3.1-flash-lite", "gemini-3.6-flash", "gemini-3.6-flash"]);
        assert!(seen[3].1.contains(r#""text":"done""#), "the stand-in must know the earlier steps");
    }

    #[tokio::test]
    async fn only_free_gemini_keys_use_other_models() {
        let (mut cfg, seen) = gemini_server(|_| Some(("429 Too Many Requests", "{}"))).await;
        cfg.gemini_free_key = false;
        let turn = gemini_turn("gemini-helium", true);
        assert!(WarmByokClient::new().send_turn(&ProviderKind::GeminiByok, &cfg, &turn, None).await.is_err());
        assert_eq!(seen.lock().await.len(), 1);
    }

    #[tokio::test]
    async fn a_silent_or_empty_gemini_model_hands_over() {
        let (cfg, seen) = gemini_server(|model| match model {
            "gemini-helium" => None,
            "gemini-3.8-flash" => Some(("200 OK", r#"{"candidates":[{"finishReason":"STOP"}]}"#)),
            _ => Some(("200 OK", DONE)),
        })
        .await;
        let mut client = WarmByokClient::new();
        client.gemini_patience = Duration::from_millis(300);
        let turn = gemini_turn("gemini-helium", true);
        let reply = client.send_turn(&ProviderKind::GeminiByok, &cfg, &turn, None).await.unwrap();
        assert_eq!(reply.raw_text, "done");
        let seen = seen.lock().await;
        let models: Vec<&str> = seen.iter().map(|(m, _)| m.as_str()).collect();
        assert_eq!(models, ["gemini-helium", "gemini-3.8-flash", "gemini-3.6-flash"]);
    }

    #[tokio::test]
    async fn a_refused_gemini_key_is_not_tried_on_other_models() {
        let (cfg, seen) = gemini_server(|_| Some(("403 Forbidden", "{}"))).await;
        let turn = gemini_turn("gemini-helium", true);
        assert!(WarmByokClient::new().send_turn(&ProviderKind::GeminiByok, &cfg, &turn, None).await.is_err());
        assert_eq!(seen.lock().await.len(), 1);
    }

    #[test]
    fn google_errors_say_which_limit_was_reached() {
        let detail = |details: &str| {
            extract_error_detail(&format!(r#"[{{"error":{{"code":429,"message":"Quota exceeded","details":[{details}]}}}}]"#))
        };
        let minute = detail(r#"{"quotaId":"GenerateRequestsPerMinutePerProjectPerModel-FreeTier"},{"retryDelay":"23.4s"}"#);
        assert!(minute.ends_with("Quota exceeded Resets in 24s."), "{minute}");
        assert_eq!(gemini_rest(&format!("HTTP 429 Too Many Requests: {minute}")), Some(Duration::from_secs(24)));
        let day = detail(r#"{"violations":[{"quotaId":"GenerateRequestsPerDayPerProjectPerModel-FreeTier"}]},{"retryDelay":"9s"}"#);
        assert_eq!(gemini_rest(&format!("HTTP 429 Too Many Requests: {day}")), Some(Duration::from_secs(3600)));
        assert_eq!(gemini_rest("HTTP 403 Forbidden"), None);
    }

    /// Google can list a model that this key can't use, so the test must ask the selected one.
    #[tokio::test]
    async fn gemini_connection_test_asks_the_selected_model() {
        let list = r#"{"models":[{"name":"models/gemini-2.5-flash"}]}"#.to_string();
        let config = |base: String| ByokConfig {
            gemini_api_key: "AIza-test".into(),
            gemini_base_url: base,
            ..Default::default()
        };

        let answer = r#"{"candidates":[{"content":{"parts":[{"text":"OK"}]}}]}"#.to_string();
        let (base, srv) =
            spawn_mock_http(vec![("application/json", list.clone()), ("application/json", answer)]).await;
        let status =
            crate::test_byok_connection(&ProviderKind::GeminiByok, &config(base), "gemini-helium").await.unwrap();
        assert!(status.contains("gemini-helium answered"), "{status}");
        let reqs = srv.await.unwrap();
        assert!(reqs[1].starts_with("POST /v1beta/models/gemini-helium:generateContent "), "{}", reqs[1]);

        let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
        let base = format!("http://{}", listener.local_addr().unwrap());
        let server = tokio::spawn(async move {
            let gone = r#"{"error":{"code":404,"message":"This model models/gemini-2.5-flash is no longer available.","status":"NOT_FOUND"}}"#;
            for (status, body) in [("200 OK", list.as_str()), ("404 Not Found", gone)] {
                let (mut sock, _) = listener.accept().await.unwrap();
                let _ = sock.read(&mut [0u8; 4096]).await.unwrap();
                let head = format!("HTTP/1.1 {status}\r\nContent-Type: application/json\r\nContent-Length: {}\r\nConnection: close\r\n\r\n", body.len());
                sock.write_all((head + body).as_bytes()).await.unwrap();
                let _ = sock.shutdown().await;
                // Closing with unread request bytes could reset the connection.
                let _ = sock.read_to_end(&mut Vec::new()).await;
            }
        });
        let err = crate::test_byok_connection(&ProviderKind::GeminiByok, &config(base), "gemini-2.5-flash")
            .await
            .unwrap_err();
        server.await.unwrap();
        assert!(format!("{err:#}").contains("no longer available"), "{err:#}");
    }

    /// Network chunks can end anywhere, including inside a multi-byte UTF-8 character.
    #[tokio::test]
    async fn sse_keeps_characters_split_across_network_chunks() {
        let expected = "café 日本語 🚀";
        let events = [
            (ProviderKind::OpenAiByok, json!({"choices": [{"delta": {"content": expected}}]})),
            (ProviderKind::AnthropicByok, json!({
                "type": "content_block_delta",
                "delta": {"type": "text_delta", "text": expected}
            })),
            (ProviderKind::GeminiByok, json!({
                "candidates": [{"content": {"parts": [{"text": expected}]}}]
            })),
        ];
        for (kind, event) in events {
            // The second form has no trailing newline, so it covers the end-of-stream path.
            for sse in [format!("data: {event}\n\n"), format!("data: {event}")] {
                let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
                let base = format!("http://{}", listener.local_addr().unwrap());
                let server = tokio::spawn(async move {
                    let (mut sock, _) = listener.accept().await.unwrap();
                    let mut request = [0u8; 4096];
                    let _ = sock.read(&mut request).await.unwrap();
                    let mut resp = b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\nTransfer-Encoding: chunked\r\nConnection: close\r\n\r\n".to_vec();
                    // One HTTP chunk per byte splits every multi-byte character.
                    for byte in sse.bytes() {
                        resp.extend_from_slice(b"1\r\n");
                        resp.push(byte);
                        resp.extend_from_slice(b"\r\n");
                    }
                    resp.extend_from_slice(b"0\r\n\r\n");
                    sock.write_all(&resp).await.unwrap();
                    let _ = sock.shutdown().await;
                    // Closing with unread request bytes could reset the connection.
                    let _ = sock.read_to_end(&mut Vec::new()).await;
                });
                let cfg = ByokConfig {
                    openai_api_key: "test".into(),
                    openai_base_url: base.clone(),
                    anthropic_api_key: "test".into(),
                    anthropic_base_url: base.clone(),
                    gemini_api_key: "test".into(),
                    freebuff_api_key: String::new(),
                    gemini_base_url: base,
                    ..Default::default()
                };
                let request = TurnRequest {
                    system_prompt: String::new(),
                    prompt: "Go".into(),
                    images: vec![],
                    model: "test-model".into(),
                    effort: ReasoningEffort::Low,
                    codex_fast: false,
                    new_session: true,
                };
                let (delta_tx, mut delta_rx) = mpsc::unbounded_channel();
                let reply = WarmByokClient::new()
                    .send_turn(&kind, &cfg, &request, Some(delta_tx))
                    .await
                    .unwrap();
                server.await.unwrap();
                assert_eq!(reply.raw_text, expected, "{kind:?}");
                assert!(matches!(delta_rx.try_recv(), Ok(TurnDelta::Text(t)) if t == expected));
            }
        }
    }

    #[tokio::test]
    async fn byok_errors_preserve_provider_reason_for_diagnosis_and_redact_keys() {
        use glide_core::{diagnose_provider_error, FailureDiagnosis, NetworkSnapshot, NetworkStatus};

        let healthy = NetworkSnapshot {
            status: NetworkStatus::Healthy { rtt_ms: 25 },
            ..Default::default()
        };

        let cases = [
            (
                ProviderKind::OpenAiByok,
                "OpenAI",
                "429 Too Many Requests",
                r#"{"error":{"message":"You exceeded your current quota, please check your plan.","type":"insufficient_quota","code":"insufficient_quota"}}"#,
                "sk-secret-openai",
                FailureDiagnosis::QuotaExceeded,
                "quota reached",
            ),
            (
                ProviderKind::AnthropicByok,
                "Anthropic",
                "400 Bad Request",
                r#"{"type":"error","error":{"type":"invalid_request_error","message":"Your credit balance is too low to access the Anthropic API."}}"#,
                "sk-ant-secret",
                FailureDiagnosis::QuotaExceeded,
                "quota reached",
            ),
            (
                ProviderKind::GeminiByok,
                "Gemini",
                "400 Bad Request",
                r#"[{"error":{"code":400,"message":"API key not valid. Please pass a valid API key. (AIza-secret-echo)","status":"INVALID_ARGUMENT"}}]"#,
                "AIza-secret-echo",
                FailureDiagnosis::AuthRequired,
                "Settings",
            ),
        ];

        for (kind, provider_name, status_line, body, secret, expected_diag, expected_hint) in cases {
            let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
            let base = format!("http://{}", listener.local_addr().unwrap());
            let status_owned = status_line.to_string();
            let body_owned = body.to_string();
            let server = tokio::spawn(async move {
                let (mut sock, _) = listener.accept().await.unwrap();
                let mut req_buf = vec![0u8; 4096];
                let _ = sock.read(&mut req_buf).await.unwrap();
                let resp = format!(
                    "HTTP/1.1 {status_owned}\r\nContent-Type: application/json\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{body_owned}",
                    body_owned.len()
                );
                sock.write_all(resp.as_bytes()).await.unwrap();
                let _ = sock.shutdown().await;
                let _ = sock.read_to_end(&mut Vec::new()).await;
            });

            let cfg = ByokConfig {
                openai_api_key: secret.into(),
                openai_base_url: base.clone(),
                anthropic_api_key: secret.into(),
                anthropic_base_url: base.clone(),
                gemini_api_key: secret.into(),
                freebuff_api_key: String::new(),
                gemini_base_url: base,
                ..Default::default()
            };
            let request = TurnRequest {
                system_prompt: String::new(),
                prompt: "Go".into(),
                images: vec![],
                model: "test-model".into(),
                effort: ReasoningEffort::Low,
                codex_fast: false,
                new_session: true,
            };

            let err = WarmByokClient::new()
                .send_turn(&kind, &cfg, &request, None)
                .await
                .unwrap_err();
            server.await.unwrap();

            let shown = format!("{err:#}");
            assert!(!shown.contains(secret), "secret leaked for {provider_name}: {shown}");
            let (diag, msg) = diagnose_provider_error(&shown, "test-model", provider_name, &healthy);
            assert_eq!(diag, expected_diag, "wrong diagnosis for {provider_name} raw={shown} msg={msg}");
            assert!(msg.contains(expected_hint), "unexpected msg for {provider_name}: {msg} (raw={shown})");
        }
    }
}
