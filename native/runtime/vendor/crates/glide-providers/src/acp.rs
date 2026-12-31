use crate::discovery::{account_env, command_for_provider, resolve_executable, spawn_cli_command};
use crate::types::{TurnDelta, TurnRequest, TurnResponse};
use anyhow::{anyhow, Context, Result};
use glide_core::{ProviderKind, ReasoningEffort};
use serde_json::{json, Value};
use std::collections::HashMap;
use std::path::PathBuf;
use std::process::Stdio;
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::Arc;
use std::time::{Duration, Instant};
use tokio::io::{AsyncBufReadExt, AsyncWriteExt, BufReader};
use tokio::process::{Child, ChildStdin};
use tokio::sync::{mpsc, oneshot, Mutex, Notify};

pub const FREE_LIMIT: &str =
    "OpenCode free-tier model reached its temporary limit. Switch models or try again later.";

pub(crate) fn free_limit(message: &str) -> bool {
    let low = message.to_ascii_lowercase();
    ["provider.free-limit", "free usage limit", "temporary free limit", "free tier limit",
        "free-tier limit", "free request limit"].iter().any(|marker| low.contains(marker))
        || message.contains(FREE_LIMIT)
}

#[derive(Debug, Clone)]
struct StandbySession {
    system_prompt: String,
    session_id: String,
    model: String,
    effort: ReasoningEffort,
}

/// Persistent warm JSON-RPC 2.0 ACP client (e.g. `agy acp`, `opencode acp`, `cursor-agent acp`).
/// Keeps the child process, auth, AND a pre-configured standby session warm for 0ms first-turn setup!
pub struct WarmAcpClient {
    kind: ProviderKind,
    cwd: PathBuf,
    stdin: Arc<Mutex<ChildStdin>>,
    pending: Arc<Mutex<HashMap<u64, oneshot::Sender<Result<Value>>>>>,
    session_streams: Arc<Mutex<HashMap<String, mpsc::UnboundedSender<TurnDelta>>>>,
    next_id: AtomicU64,
    /// Tracks the JSON-RPC request ID of an in-flight `session/prompt` (0 = none).
    /// Cleared by the stdout reader thread when its response arrives — even if the caller dropped
    /// the turn future on user cancel/steer — so the next prompt never collides with a cancelling turn.
    inflight_prompt_id: Arc<AtomicU64>,
    prompt_done_notify: Arc<Notify>,
    child: Arc<Mutex<Option<Child>>>,
    active_session_id: Arc<Mutex<Option<String>>>,
    standby_session: Arc<Mutex<Option<StandbySession>>>,
    current_model: Arc<Mutex<String>>,
    current_effort: Arc<Mutex<ReasoningEffort>>,
    supports_sys_prompt_append: bool,
}

impl WarmAcpClient {
    pub async fn connect(kind: ProviderKind, account: Option<uuid::Uuid>) -> Result<Self> {
        let cmd_name = command_for_provider(&kind);
        let exe = resolve_executable(cmd_name)
            .ok_or_else(|| anyhow!("CLI '{}' not found in PATH", cmd_name))?;
        let cwd = std::env::temp_dir().join("glide-acp-cwd");
        let _ = std::fs::create_dir_all(&cwd);

        let mut cmd = spawn_cli_command(&exe, &["acp"]);
        cmd.current_dir(&cwd)
            .env_clear()
            .envs(account_env(&kind, account)?)
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::null());
        #[cfg(windows)]
        cmd.creation_flags(0x0800_0000); // CREATE_NO_WINDOW

        let mut child = cmd
            .spawn()
            .with_context(|| format!("failed to spawn {} acp", exe.display()))?;
        let stdin = Arc::new(Mutex::new(child.stdin.take().unwrap()));
        let stdout = child.stdout.take().unwrap();

        let pending: Arc<Mutex<HashMap<u64, oneshot::Sender<Result<Value>>>>> =
            Arc::new(Mutex::new(HashMap::new()));
        let session_streams: Arc<Mutex<HashMap<String, mpsc::UnboundedSender<TurnDelta>>>> =
            Arc::new(Mutex::new(HashMap::new()));
        let inflight_prompt_id = Arc::new(AtomicU64::new(0));
        let prompt_done_notify = Arc::new(Notify::new());
        let active_session_id: Arc<Mutex<Option<String>>> = Arc::new(Mutex::new(None));

        // Background stdout reader dispatching JSON-RPC responses, per-session streaming
        // `session/update` notifications, and rejecting unsolicited native tool permissions.
        let pending_bg = Arc::clone(&pending);
        let streams_bg = Arc::clone(&session_streams);
        let active_sid_bg = Arc::clone(&active_session_id);
        let stdin_bg = Arc::clone(&stdin);
        let inflight_bg = Arc::clone(&inflight_prompt_id);
        let notify_bg = Arc::clone(&prompt_done_notify);
        let opencode = matches!(kind, ProviderKind::OpenCode);
        tokio::spawn(async move {
            let mut lines = BufReader::new(stdout).lines();
            while let Ok(Some(line)) = lines.next_line().await {
                let trimmed = line.trim();
                if !trimmed.starts_with('{') {
                    continue;
                }
                let Ok(msg) = serde_json::from_str::<Value>(trimmed) else {
                    continue;
                };

                // Server -> client RPC request (e.g. session/request_permission): deny cleanly so agy never runs shell/file tools itself!
                if let (Some(req_id), Some(method)) = (msg.get("id"), msg.get("method").and_then(|m| m.as_str())) {
                    if method == "session/request_permission" {
                        let reject_option = msg
                            .pointer("/params/options")
                            .and_then(|o| o.as_array())
                            .and_then(|arr| {
                                arr.iter()
                                    .find(|opt| {
                                        opt.get("kind").and_then(|k| k.as_str()) == Some("reject_once")
                                    })
                                    .and_then(|opt| opt.get("optionId").and_then(|v| v.as_str()))
                            });
                        let result = if let Some(opt_id) = reject_option {
                            json!({ "outcome": { "outcome": "selected", "optionId": opt_id } })
                        } else {
                            json!({ "outcome": { "outcome": "cancelled" } })
                        };
                        let resp = json!({ "jsonrpc": "2.0", "id": req_id, "result": result });
                        let mut guard = stdin_bg.lock().await;
                        let _ = guard.write_all(format!("{}\n", resp).as_bytes()).await;
                        let _ = guard.flush().await;
                    }
                    continue;
                }

                // Response to our request
                if let Some(id) = msg.get("id").and_then(|v| v.as_u64()) {
                    if inflight_bg
                        .compare_exchange(id, 0, Ordering::SeqCst, Ordering::SeqCst)
                        .is_ok()
                    {
                        notify_bg.notify_waiters();
                    }
                    if let Some(tx) = pending_bg.lock().await.remove(&id) {
                        if let Some(err) = msg.get("error") {
                            if opencode && free_limit(&err.to_string()) {
                                let _ = tx.send(Err(anyhow!(FREE_LIMIT)));
                                continue;
                            }
                            let emsg = err
                                .get("message")
                                .and_then(|m| m.as_str())
                                .unwrap_or("ACP error");
                            let err_name = err
                                .pointer("/data/errorName")
                                .and_then(|v| v.as_str())
                                .unwrap_or("");
                            let full = if err_name.is_empty() {
                                emsg.to_string()
                            } else {
                                format!("{emsg} [{err_name}]")
                            };
                            let _ = tx.send(Err(anyhow!("{}", full)));
                        } else {
                            let _ = tx.send(Ok(msg.get("result").cloned().unwrap_or(Value::Null)));
                        }
                    }
                    continue;
                }

                // Notification: session/update (routed strictly by `params.sessionId` so a concurrent
                // background pre-compaction sidecar session NEVER mixes chunks into the main session!)
                if msg.get("method").and_then(|m| m.as_str()) == Some("session/update") {
                    let update = msg
                        .pointer("/params/update")
                        .or_else(|| msg.get("params"));
                    let msg_sid = msg
                        .pointer("/params/sessionId")
                        .or_else(|| msg.pointer("/params/update/sessionId"))
                        .and_then(|v| v.as_str())
                        .map(|s| s.to_string());
                    if let Some(upd) = update {
                        let kind = upd
                            .get("sessionUpdate")
                            .or_else(|| upd.get("type"))
                            .and_then(|v| v.as_str())
                            .unwrap_or("");
                        let reported_limit = opencode && (upd.get("error").is_some()
                            || matches!(kind, "error" | "session_error" | "retry"))
                            && free_limit(trimmed);
                        let text = if reported_limit { FREE_LIMIT } else { upd
                            .pointer("/content/text")
                            .and_then(|v| v.as_str())
                            .unwrap_or("") };
                        if !text.is_empty() {
                            let target_sid = match msg_sid {
                                Some(s) => Some(s),
                                None => active_sid_bg.lock().await.clone(),
                            };
                            if let Some(sid) = target_sid {
                                if let Some(tx) = streams_bg.lock().await.get(&sid) {
                                    if kind == "agent_thought_chunk" {
                                        let _ = tx.send(TurnDelta::Thought(text.to_string()));
                                    } else if reported_limit || kind == "agent_message_chunk" {
                                        let _ = tx.send(TurnDelta::Text(text.to_string()));
                                    }
                                }
                            }
                        }
                    }
                }
            }

            // Fail any remaining waiters if child exited
            inflight_bg.store(0, Ordering::SeqCst);
            notify_bg.notify_waiters();
            let mut guard = pending_bg.lock().await;
            for (_, tx) in guard.drain() {
                let _ = tx.send(Err(anyhow!("ACP process exited")));
            }
        });

        let mut client = Self {
            kind: kind.clone(),
            cwd,
            stdin,
            pending,
            session_streams,
            next_id: AtomicU64::new(1),
            inflight_prompt_id,
            prompt_done_notify,
            child: Arc::new(Mutex::new(Some(child))),
            active_session_id,
            standby_session: Arc::new(Mutex::new(None)),
            current_model: Arc::new(Mutex::new(String::new())),
            current_effort: Arc::new(Mutex::new(ReasoningEffort::Low)),
            supports_sys_prompt_append: false,
        };

        let init = client
            .request(
                "initialize",
                json!({
                    "protocolVersion": 1,
                    "clientCapabilities": { "fs": { "readTextFile": false, "writeTextFile": false } },
                    "clientInfo": { "name": "GLIDE", "title": "GLIDE", "version": "0.1.0" }
                }),
                Duration::from_secs(15),
            )
            .await?;

        client.supports_sys_prompt_append = init
            .pointer("/agentCapabilities/_meta/antigravity/systemPrompt/append")
            .and_then(|v| v.as_bool())
            .unwrap_or(false);

        if matches!(kind, ProviderKind::Antigravity) {
            client
                .request(
                    "authenticate",
                    json!({ "methodId": "oauth-personal" }),
                    Duration::from_secs(15),
                )
                .await
                .context("Antigravity ACP authenticate failed — run `agy login`")?;
        }

        Ok(client)
    }

    pub async fn is_alive(&self) -> bool {
        let mut guard = self.child.lock().await;
        if let Some(child) = guard.as_mut() {
            matches!(child.try_wait(), Ok(None))
        } else {
            false
        }
    }

    pub async fn request(&self, method: &str, params: Value, timeout: Duration) -> Result<Value> {
        self.request_inner(method, params, timeout, method == "session/prompt")
            .await
    }

    async fn request_inner(
        &self,
        method: &str,
        params: Value,
        timeout: Duration,
        track_as_active_prompt: bool,
    ) -> Result<Value> {
        let id = self.next_id.fetch_add(1, Ordering::SeqCst);
        let is_prompt = track_as_active_prompt;
        if is_prompt {
            self.inflight_prompt_id.store(id, Ordering::SeqCst);
        }
        let (tx, rx) = oneshot::channel();
        self.pending.lock().await.insert(id, tx);

        let payload = json!({
            "jsonrpc": "2.0",
            "id": id,
            "method": method,
            "params": params
        });
        {
            let mut guard = self.stdin.lock().await;
            if let Err(e) = guard.write_all(format!("{}\n", payload).as_bytes()).await {
                if is_prompt {
                    let _ = self.inflight_prompt_id.compare_exchange(id, 0, Ordering::SeqCst, Ordering::SeqCst);
                    self.prompt_done_notify.notify_waiters();
                }
                self.pending.lock().await.remove(&id);
                return Err(e.into());
            }
            if let Err(e) = guard.flush().await {
                if is_prompt {
                    let _ = self.inflight_prompt_id.compare_exchange(id, 0, Ordering::SeqCst, Ordering::SeqCst);
                    self.prompt_done_notify.notify_waiters();
                }
                self.pending.lock().await.remove(&id);
                return Err(e.into());
            }
        }

        match tokio::time::timeout(timeout, rx).await {
            Ok(Ok(res)) => res,
            Ok(Err(_)) => Err(anyhow!("ACP waiter dropped for {}", method)),
            Err(_) => {
                self.pending.lock().await.remove(&id);
                if is_prompt {
                    // Inform the server to cancel the timed-out prompt, and if it hung, tear down
                    // the wedged child process so ProviderEngine auto-reconnects cleanly on retry.
                    if let Some(sid) = self.active_session_id.lock().await.clone() {
                        let _ = tokio::time::timeout(
                            Duration::from_millis(400),
                            self.notify("session/cancel", json!({ "sessionId": sid })),
                        )
                        .await;
                    }
                    self.inflight_prompt_id.store(0, Ordering::SeqCst);
                    self.prompt_done_notify.notify_waiters();
                    self.shutdown().await;
                }
                Err(anyhow!("ACP request '{}' timed out after {:?}", method, timeout))
            }
        }
    }

    pub async fn notify(&self, method: &str, params: Value) -> Result<()> {
        let payload = json!({
            "jsonrpc": "2.0",
            "method": method,
            "params": params
        });
        let mut guard = self.stdin.lock().await;
        guard.write_all(format!("{}\n", payload).as_bytes()).await?;
        guard.flush().await?;
        Ok(())
    }

    pub async fn cancel_active_turn(&self) {
        // Detach active session immediately (<1ms) and fire `session/cancel` asynchronously so
        // mid-way Stop or voice redirect never stalls 800-1300ms waiting on the cancelled turn.
        // Trailing chunks for the detached sessionId are dropped by `session_streams`, and the
        // next turn seamlessly pops the pre-warmed `standby_session` in 0ms!
        let prev_sid = self.active_session_id.lock().await.take();
        self.inflight_prompt_id.store(0, Ordering::SeqCst);
        self.prompt_done_notify.notify_waiters();
        if let Some(session_id) = prev_sid {
            self.session_streams.lock().await.remove(&session_id);
            let payload = json!({
                "jsonrpc": "2.0",
                "method": "session/cancel",
                "params": { "sessionId": session_id }
            });
            let stdin = Arc::clone(&self.stdin);
            tokio::spawn(async move {
                let _ = tokio::time::timeout(Duration::from_millis(250), async move {
                    let mut guard = stdin.lock().await;
                    let _ = guard.write_all(format!("{}\n", payload).as_bytes()).await;
                    let _ = guard.flush().await;
                })
                .await;
            });
        }
    }

    async fn wait_for_inflight_drain(&self, max_wait: Duration) -> bool {
        let deadline = Instant::now() + max_wait;
        while self.inflight_prompt_id.load(Ordering::SeqCst) != 0 {
            let Some(rem) = deadline.checked_duration_since(Instant::now()) else {
                return false;
            };
            let notified = self.prompt_done_notify.notified();
            if self.inflight_prompt_id.load(Ordering::SeqCst) == 0 {
                return true;
            }
            if tokio::time::timeout(rem, notified).await.is_err() {
                return self.inflight_prompt_id.load(Ordering::SeqCst) == 0;
            }
        }
        true
    }

    /// Pre-creates and configures a fresh ACP session while idle so the next voice/text command
    /// skips `session/new` + `session/set_model` + `set_config_option` (~1.2s saved per task!).
    pub async fn prewarm_session(
        &self,
        model: &str,
        effort: ReasoningEffort,
        system_prompt: &str,
    ) -> Result<()> {
        let inferred = infer_effort_from_model(model).unwrap_or(effort);
        if let Some(ref existing) = *self.standby_session.lock().await {
            if existing.model == model && existing.effort == inferred && existing.system_prompt == system_prompt {
                return Ok(());
            }
        }
        let (sid, _) = self
            .create_configured_session(model, effort, system_prompt, false)
            .await?;
        *self.standby_session.lock().await = Some(StandbySession {
            system_prompt: system_prompt.to_owned(),
            session_id: sid,
            model: model.to_string(),
            effort: inferred,
        });
        Ok(())
    }

    async fn create_configured_session(
        &self,
        model: &str,
        effort: ReasoningEffort,
        system_prompt: &str,
        update_active_state: bool,
    ) -> Result<(String, Value)> {
        let mut params = json!({
            "cwd": self.cwd.to_string_lossy(),
            "mcpServers": []
        });
        if matches!(self.kind, ProviderKind::Antigravity)
            && self.supports_sys_prompt_append
            && !system_prompt.is_empty()
        {
            params["_meta"] = json!({
                "antigravity": {
                    "systemPrompt": {
                        "append": system_prompt
                    }
                }
            });
        }

        let sess = self
            .request("session/new", params, Duration::from_secs(20))
            .await?;
        let sid = sess
            .get("sessionId")
            .and_then(|v| v.as_str())
            .ok_or_else(|| anyhow!("ACP session/new returned no sessionId"))?
            .to_string();

        self.apply_model_and_effort(&sid, model, effort, &sess, update_active_state)
            .await?;
        Ok((sid, sess))
    }

    /// Runs an isolated, non-blocking sidecar prompt on a separate ACP `sessionId` over the same
    /// already-authenticated ACP process (used for background pre-compaction while the main session
    /// keeps executing). Never touches `active_session_id`, `standby_session`, or `inflight_prompt_id`.
    pub async fn run_sidecar_prompt(
        &self,
        model: &str,
        effort: ReasoningEffort,
        system_prompt: &str,
        prompt: &str,
    ) -> Result<String> {
        let (sid, _) = self
            .create_configured_session(model, effort, system_prompt, false)
            .await?;
        let prompt_text = if !self.supports_sys_prompt_append && !system_prompt.is_empty() {
            format!("{}\n\n{}", system_prompt, prompt)
        } else {
            prompt.to_string()
        };

        let (local_tx, mut local_rx) = mpsc::unbounded_channel::<TurnDelta>();
        self.session_streams
            .lock()
            .await
            .insert(sid.clone(), local_tx);

        let collector = tokio::spawn(async move {
            let mut text = String::new();
            while let Some(d) = local_rx.recv().await {
                if let TurnDelta::Text(t) = d {
                    text.push_str(&t);
                }
            }
            text
        });

        let turn_res = self
            .request_inner(
                "session/prompt",
                json!({
                    "sessionId": sid,
                    "prompt": [{ "type": "text", "text": prompt_text }]
                }),
                Duration::from_secs(20),
                false,
            )
            .await;

        self.session_streams.lock().await.remove(&sid);
        let mut text = collector.await.unwrap_or_default();

        match turn_res {
            Ok(res_val) => {
                if text.trim().is_empty() {
                    if let Some(fallback) = res_val.get("text").and_then(|v| v.as_str()) {
                        text = fallback.to_string();
                    }
                }
                Ok(text.trim().to_string())
            }
            Err(e) => Err(e),
        }
    }

    pub async fn send_turn(
        &self,
        req: &TurnRequest,
        delta_tx: Option<mpsc::UnboundedSender<TurnDelta>>,
    ) -> Result<TurnResponse> {
        let started = Instant::now();

        // If a previous prompt is still cancelling on the active session, wait briefly for it to
        // drain. If it still hasn't settled, seamlessly rotate to a fresh/standby session instead
        // of hitting "the running prompt is being cancelled; wait for it to finish".
        let mut force_new_session = req.new_session;
        if !force_new_session && self.inflight_prompt_id.load(Ordering::SeqCst) != 0 {
            let drained = self.wait_for_inflight_drain(Duration::from_millis(850)).await;
            if !drained {
                tracing::info!("Previous ACP prompt still cancelling after 850ms; rotating to fresh session cleanly");
                force_new_session = true;
            }
        }

        let mut attempts = 0usize;
        loop {
            attempts += 1;
            let active = if force_new_session { None } else { self.active_session_id.lock().await.clone() };
            let need_new = active.is_none();
            let mut warm = !need_new;
            let session_id = if let Some(sid) = active {
                let model_changed = *self.current_model.lock().await != req.model;
                let effort_changed = *self.current_effort.lock().await != req.effort;
                if model_changed || effort_changed {
                    self.apply_model_and_effort(&sid, &req.model, req.effort, &Value::Null, true)
                        .await?;
                }
                sid
            } else {
                let inferred = infer_effort_from_model(&req.model).unwrap_or(req.effort);
                let popped = {
                    let mut guard = self.standby_session.lock().await;
                    if guard
                        .as_ref()
                        .is_some_and(|st| st.model == req.model && st.effort == inferred && st.system_prompt == req.system_prompt)
                    {
                        guard.take().map(|st| st.session_id)
                    } else {
                        None
                    }
                };

                let sid = if let Some(ready_sid) = popped {
                    warm = true;
                    tracing::debug!("Using pre-warmed standby ACP session {} (0ms setup!)", ready_sid);
                    *self.current_model.lock().await = req.model.clone();
                    *self.current_effort.lock().await = inferred;
                    ready_sid
                } else {
                    let (sid, _) = self
                        .create_configured_session(&req.model, req.effort, &req.system_prompt, true)
                        .await?;
                    sid
                };
                *self.active_session_id.lock().await = Some(sid.clone());
                sid
            };

            let mut content_blocks = Vec::new();
            let prompt_text = if need_new && !self.supports_sys_prompt_append && !req.system_prompt.is_empty() {
                format!("{}\n\n{}", req.system_prompt, req.prompt)
            } else {
                req.prompt.clone()
            };
            content_blocks.push(json!({ "type": "text", "text": prompt_text }));

            for img in &req.images {
                content_blocks.push(json!({
                    "type": "image",
                    "mimeType": img.mime_type,
                    "data": img.base64_data
                }));
            }

            let (local_tx, mut local_rx) = mpsc::unbounded_channel::<TurnDelta>();
            self.session_streams
                .lock()
                .await
                .insert(session_id.clone(), local_tx);
            let delta_fwd = delta_tx.clone();

            let opencode = matches!(self.kind, ProviderKind::OpenCode);
            let (limit_tx, limit_rx) = oneshot::channel();
            let collector = tokio::spawn(async move {
                let mut text = String::new();
                let mut thoughts = String::new();
                while let Some(d) = local_rx.recv().await {
                    match &d {
                        TurnDelta::Thought(t) => thoughts.push_str(t),
                        TurnDelta::Text(t) => {
                            text.push_str(t);
                            if opencode && text.len() <= 4096 && !text.trim_start().starts_with('{')
                                && free_limit(&text) {
                                let _ = limit_tx.send(());
                                break;
                            }
                        }
                    }
                    if let Some(ref ext) = delta_fwd {
                        let _ = ext.send(d);
                    }
                }
                (text, thoughts)
            });

            glide_core::trace::voice_stage(glide_core::trace::VoiceStage::Request(warm));
            let prompt = self
                .request(
                    "session/prompt",
                    json!({
                        "sessionId": session_id,
                        "prompt": content_blocks
                    }),
                    if matches!(req.effort, ReasoningEffort::None | ReasoningEffort::Low)
                        && req.images.is_empty()
                    {
                        Duration::from_secs(22)
                    } else {
                        Duration::from_secs(45)
                    },
                );
            let turn_res = tokio::select! {
                biased;
                Ok(()) = limit_rx => {
                    let id = self.inflight_prompt_id.load(Ordering::SeqCst);
                    self.pending.lock().await.remove(&id);
                    self.cancel_active_turn().await;
                    Err(anyhow!(FREE_LIMIT))
                }
                result = prompt => result,
            };

            // Close local stream for this session so collector finishes cleanly
            self.session_streams.lock().await.remove(&session_id);
            let (mut text, thoughts) = collector.await.unwrap_or_default();

            match turn_res {
                Ok(res_val) => {
                    if text.trim().is_empty() {
                        if let Some(fallback) = res_val.get("text").and_then(|v| v.as_str()) {
                            text = fallback.to_string();
                        }
                    }
                    if opencode && !text.trim_start().starts_with('{') && free_limit(&text) {
                        return Err(anyhow!(FREE_LIMIT));
                    }
                    return Ok(TurnResponse {
                        raw_text: text,
                        thoughts,
                        elapsed_ms: started.elapsed().as_millis() as u64,
                    });
                }
                Err(err) if attempts < 3 && is_session_busy_or_cancelling(&err) => {
                    tracing::warn!(
                        "ACP session busy/cancelling on attempt {} ({}); recovering cleanly",
                        attempts,
                        err
                    );
                    if attempts == 1 {
                        // First retry: briefly wait for cancellation to settle on same session
                        let drained = self.wait_for_inflight_drain(Duration::from_millis(350)).await;
                        if !drained {
                            tokio::time::sleep(Duration::from_millis(200)).await;
                        }
                    } else {
                        // Second retry: switch seamlessly to a fresh/standby ACP session
                        force_new_session = true;
                        self.inflight_prompt_id.store(0, Ordering::SeqCst);
                    }
                    continue;
                }
                Err(err) => {
                    if matches!(self.kind, ProviderKind::OpenCode) {
                        if free_limit(&format!("{err:#}")) {
                            return Err(anyhow!(FREE_LIMIT));
                        }
                    }
                    return Err(err);
                }
            }
        }
    }

    async fn apply_model_and_effort(
        &self,
        session_id: &str,
        model: &str,
        effort: ReasoningEffort,
        sess_info: &Value,
        update_active_state: bool,
    ) -> Result<()> {
        let base_family = strip_effort_suffix(model);
        let inferred_effort = infer_effort_from_model(model).unwrap_or(effort);

        // Build candidate combined modelId when the caller passed a clean base model like "gemini-helium".
        // Antigravity variants only exist for low/medium/high/xhigh, so None maps to -low for the model ID.
        let has_explicit_suffix = infer_effort_from_model(model).is_some();
        let model_effort_str = if inferred_effort == ReasoningEffort::None {
            "low"
        } else {
            inferred_effort.as_str()
        };
        let combined_id = if !has_explicit_suffix
            && matches!(self.kind, ProviderKind::Antigravity)
            && !base_family.contains("orchestrator")
        {
            format!("{}-{}", base_family, model_effort_str)
        } else {
            model.to_string()
        };

        let current_model_in_sess = sess_info
            .pointer("/models/currentModelId")
            .and_then(|v| v.as_str())
            .or_else(|| {
                sess_info
                    .get("configOptions")
                    .and_then(|v| v.as_array())
                    .and_then(|arr| {
                        arr.iter().find_map(|opt| {
                            let cat = opt.get("category").and_then(|c| c.as_str()).unwrap_or("");
                            let id = opt.get("id").and_then(|c| c.as_str()).unwrap_or("");
                            if cat == "model" || id == "model" {
                                opt.get("currentValue").and_then(|c| c.as_str())
                            } else {
                                None
                            }
                        })
                    })
            })
            .unwrap_or("");

        if !model.is_empty() && model != "default" && current_model_in_sess != combined_id {
            if matches!(self.kind, ProviderKind::OpenCode) {
                // OpenCode ACP selects models strictly via `session/set_config_option("model", ...)`
                // (never `session/set_model`). Preserve exact model IDs (e.g. `opencode-go/gpt-6-luna`).
                let exact = self
                    .request(
                        "session/set_config_option",
                        json!({ "sessionId": session_id, "configId": "model", "value": model }),
                        Duration::from_secs(6),
                    )
                    .await;
                if exact.is_err() && base_family != model {
                    self.request(
                        "session/set_config_option",
                        json!({ "sessionId": session_id, "configId": "model", "value": base_family }),
                        Duration::from_secs(6),
                    )
                    .await
                    .map_err(|e| anyhow!("Model {model} unavailable in OpenCode. Choose a working model in Settings. {e}"))?;
                } else {
                    exact.map_err(|e| anyhow!("Model {model} unavailable in OpenCode. Choose a working model in Settings. {e}"))?;
                }
            } else {
                // Try combined variant modelId first (e.g. "gemini-helium-low" / "gemini-4-neon-medium")
                let direct = self
                    .request(
                        "session/set_model",
                        json!({ "sessionId": session_id, "modelId": combined_id }),
                        Duration::from_secs(8),
                    )
                    .await;

                // Fall back to base modelId or config option `model` (e.g. Orchestrator or newer ACP schemas)
                if direct.is_err() {
                    let base_direct = if combined_id != base_family {
                        self.request(
                            "session/set_model",
                            json!({ "sessionId": session_id, "modelId": base_family }),
                            Duration::from_secs(6),
                        )
                        .await
                    } else {
                        Err(anyhow!("skip"))
                    };
                    if base_direct.is_err() {
                        self.request(
                            "session/set_config_option",
                            json!({ "sessionId": session_id, "configId": "model", "value": base_family }),
                            Duration::from_secs(6),
                        )
                        .await
                        .map_err(|e| anyhow!("Model {model} unavailable. Choose a working model in Settings. {e}"))?;
                    }
                }
            }
        }

        // Apply thought_level / reasoning effort ONLY if the server advertises it (OpenCode v2.6 does not)
        let effort_opt = sess_info
            .get("configOptions")
            .and_then(|v| v.as_array())
            .and_then(|arr| {
                arr.iter().find_map(|opt| {
                    let cat = opt.get("category").and_then(|c| c.as_str()).unwrap_or("");
                    let id = opt.get("id").and_then(|c| c.as_str()).unwrap_or("");
                    if cat == "thought_level" || id.contains("thought") || id.contains("effort") {
                        let cur = opt
                            .get("currentValue")
                            .and_then(|c| c.as_str())
                            .unwrap_or("")
                            .to_string();
                        let values: Vec<String> = opt
                            .get("options")
                            .and_then(|v| v.as_array())
                            .map(|opts| {
                                opts.iter()
                                    .filter_map(|o| o.get("value").and_then(|v| v.as_str()))
                                    .map(|s| s.to_string())
                                    .collect()
                            })
                            .unwrap_or_default();
                        Some((id.to_string(), cur, values))
                    } else {
                        None
                    }
                })
            });
        let (effort_id, current_effort_val, effort_values, should_set_effort) = match effort_opt {
            Some((id, cur, vals)) => (id, cur, vals, true),
            None => (
                "thought_level".to_string(),
                String::new(),
                Vec::new(),
                !matches!(self.kind, ProviderKind::OpenCode),
            ),
        };
        let target_effort_val = if inferred_effort == ReasoningEffort::None {
            effort_values
                .iter()
                .find(|v| matches!(v.to_ascii_lowercase().as_str(), "none" | "off" | "minimal"))
                .map(|s| s.as_str())
                .unwrap_or("low")
        } else {
            inferred_effort.as_str()
        };

        if should_set_effort
            && !base_family.contains("orchestrator")
            && !current_effort_val.eq_ignore_ascii_case(target_effort_val)
        {
            let _ = self
                .request(
                    "session/set_config_option",
                    json!({
                        "sessionId": session_id,
                        "configId": effort_id,
                        "value": target_effort_val
                    }),
                    Duration::from_secs(5),
                )
                .await;
        }

        if update_active_state {
            *self.current_model.lock().await = if matches!(self.kind, ProviderKind::OpenCode) {
                model.to_string()
            } else {
                base_family.to_string()
            };
            *self.current_effort.lock().await = inferred_effort;
        }
        Ok(())
    }

    pub async fn shutdown(&self) {
        if let Some(mut child) = self.child.lock().await.take() {
            let _ = child.kill().await;
        }
    }
}

fn is_session_busy_or_cancelling(err: &anyhow::Error) -> bool {
    let msg = format!("{err:#}").to_ascii_lowercase();
    msg.contains("being cancelled")
        || msg.contains("being canceled")
        || msg.contains("wait for it to finish")
        || msg.contains("already running")
        || msg.contains("prompt in progress")
        || msg.contains("can't add this prompt")
}

fn strip_effort_suffix(model: &str) -> &str {
    for suf in ["-low", "-medium", "-high", "-xhigh"] {
        if let Some(base) = model.strip_suffix(suf) {
            return base;
        }
    }
    model
}

fn infer_effort_from_model(model: &str) -> Option<ReasoningEffort> {
    let l = model.to_ascii_lowercase();
    if l.ends_with("-xhigh") || l.contains("(xhigh)") {
        Some(ReasoningEffort::XHigh)
    } else if l.ends_with("-high") || l.contains("(high)") {
        Some(ReasoningEffort::High)
    } else if l.ends_with("-medium") || l.contains("(medium)") {
        Some(ReasoningEffort::Medium)
    } else if l.ends_with("-low") || l.contains("(low)") {
        Some(ReasoningEffort::Low)
    } else {
        None
    }
}
