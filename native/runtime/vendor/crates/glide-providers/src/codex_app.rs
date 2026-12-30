use crate::discovery::{account_env, command_for_provider, resolve_executable, spawn_cli_command};
use crate::types::{ChatImage, TurnDelta, TurnRequest, TurnResponse};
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

#[derive(Debug, Clone)]
struct StandbyThread {
    thread_id: String,
    model: String,
    effort: ReasoningEffort,
    system_prompt: String,
}

#[derive(Debug)]
struct TurnDone {
    status: String,
    error: Option<String>,
    fallback_text: String,
}

struct ActiveTurn {
    thread_id: String,
    turn_id: Option<String>,
    delta_tx: mpsc::UnboundedSender<TurnDelta>,
    fallback_text: String,
    done_tx: Option<oneshot::Sender<TurnDone>>,
}

// Interrupting a turn can leave late events on the same warm thread.
#[cfg(target_os = "linux")]
fn matches_turn(expected: Option<&str>, received: Option<&str>) -> bool {
    matches!((expected, received), (Some(a), Some(b)) if !a.is_empty() && a == b)
}

#[cfg(all(test, target_os = "linux"))]
#[test]
fn warm_thread_drops_unbound_and_previous_turn_events() {
    assert!(matches_turn(Some("new"), Some("new")));
    assert!(!matches_turn(Some("new"), Some("old")));
    assert!(!matches_turn(None, Some("old")));
    assert!(!matches_turn(Some("new"), None));
    assert!(!matches_turn(Some(""), Some("")));
}

/// Persistent warm JSON-RPC 2.0 client for `codex app-server --listen stdio://`.
/// Eliminates cold `codex exec` process spawns (~6-10s/turn), preserves OpenAI prompt KV-cache
/// across turns on a persistent thread, overrides Codex's heavy coding base instructions with
/// GLIDE's compact `SYSTEM_PROMPT`, streams live deltas, and supports instant `turn/interrupt`.
pub struct WarmCodexClient {
    pub(crate) isolated: bool,
    cwd: PathBuf,
    stdin: Arc<Mutex<ChildStdin>>,
    pending: Arc<Mutex<HashMap<u64, oneshot::Sender<Result<Value>>>>>,
    active_turn: Arc<Mutex<Option<ActiveTurn>>>,
    turn_done_notify: Arc<Notify>,
    next_id: AtomicU64,
    child: Arc<Mutex<Option<Child>>>,
    active_thread_id: Arc<Mutex<Option<String>>>,
    active_model: Arc<Mutex<String>>,
    active_effort: Arc<Mutex<ReasoningEffort>>,
    active_system_prompt: Arc<Mutex<String>>,
    standby_thread: Arc<Mutex<Option<StandbyThread>>>,
}

fn isolated_thread_config(config: &Value, skills: &Value) -> Result<Value> {
    // An empty map merges with the user's entries. Override every server explicitly.
    let servers = config.pointer("/config/mcp_servers").and_then(Value::as_object)
        .context("Codex did not return its effective MCP configuration")?;
    let disabled = servers.keys().map(|name| (name.clone(), json!({"enabled": false})))
        .collect::<serde_json::Map<_, _>>();
    let groups = skills["data"].as_array().filter(|v| v.len() == 1)
        .context("Codex did not report skills for this directory")?;
    let paths = groups[0]["skills"].as_array().context("Incomplete Codex skills response")?;
    let mut rules = Vec::with_capacity(paths.len());
    for skill in paths {
        let path = skill["path"].as_str().filter(|s| !s.is_empty())
            .context("Codex reported a skill without a path")?;
        rules.push(json!({"path": path, "enabled": false}));
    }
    Ok(json!({
        "notify": [], "mcp_servers": disabled,
        "skills.config": rules, "skills.include_instructions": false,
        "skills.bundled.enabled": false, "cloud.skills.enabled": false,
        "features.apps": false, "features.plugins": false, "features.hooks": false
    }))
}

impl WarmCodexClient {
    pub(crate) async fn connect_isolated(account: Option<uuid::Uuid>) -> Result<Self> {
        // Keep the user's existing login, model cache and managed policies. Do not retry
        // without these flags on older CLIs that do not support them.
        let mut client = Self::connect_with_args(account, &[
            "app-server", "--listen", "stdio://", "-c", "notify=[]",
            "--disable", "plugins", "--disable", "apps", "--disable", "hooks",
            "-c", "skills.bundled.enabled=false", "-c", "cloud.skills.enabled=false",
            "-c", "skills.include_instructions=false",
        ]).await?;
        client.isolated = true;
        Ok(client)
    }

    pub async fn connect(account: Option<uuid::Uuid>) -> Result<Self> {
        let fast_args: &[&str] = &[
            "app-server",
            "--listen",
            "stdio://",
            "-c",
            "notify=[]",
            "--disable",
            "plugins",
            "--disable",
            "apps",
        ];
        match Self::connect_with_args(account, fast_args).await {
            Ok(client) => Ok(client),
            Err(first_err) => {
                tracing::debug!(
                    "codex app-server fast flags failed ({first_err:#}); retrying plain stdio://"
                );
                Self::connect_with_args(account, &["app-server", "--listen", "stdio://"]).await
            }
        }
    }

    async fn connect_with_args(account: Option<uuid::Uuid>, args: &[&str]) -> Result<Self> {
        let cmd_name = command_for_provider(&ProviderKind::Codex);
        let exe = resolve_executable(cmd_name)
            .ok_or_else(|| anyhow!("CLI '{}' not found in PATH", cmd_name))?;
        let cwd = std::env::temp_dir().join("glide-codex-cwd");
        let _ = std::fs::create_dir_all(&cwd);

        let mut cmd = spawn_cli_command(&exe, args);
        cmd.current_dir(&cwd)
            .env_clear()
            .envs(account_env(&ProviderKind::Codex, account)?)
            .kill_on_drop(true)
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::null());
        #[cfg(windows)]
        cmd.creation_flags(0x0800_0000); // CREATE_NO_WINDOW

        let mut child = cmd
            .spawn()
            .with_context(|| format!("failed to spawn {} app-server", exe.display()))?;
        let stdin = Arc::new(Mutex::new(child.stdin.take().unwrap()));
        let stdout = child.stdout.take().unwrap();

        let pending: Arc<Mutex<HashMap<u64, oneshot::Sender<Result<Value>>>>> =
            Arc::new(Mutex::new(HashMap::new()));
        let active_turn: Arc<Mutex<Option<ActiveTurn>>> = Arc::new(Mutex::new(None));
        let turn_done_notify = Arc::new(Notify::new());

        let pending_bg = Arc::clone(&pending);
        let active_bg = Arc::clone(&active_turn);
        let notify_bg = Arc::clone(&turn_done_notify);
        let stdin_bg = Arc::clone(&stdin);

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

                // 1. Server -> client RPC request: immediately decline approvals / native tool calls
                //    so Codex never stalls or runs local shell commands.
                if let (Some(req_id), Some(method)) =
                    (msg.get("id"), msg.get("method").and_then(|m| m.as_str()))
                {
                    let reply = build_server_request_reply(req_id, method);
                    let mut guard = stdin_bg.lock().await;
                    let _ = guard.write_all(format!("{}\n", reply).as_bytes()).await;
                    let _ = guard.flush().await;
                    continue;
                }

                // 2. Response to one of our JSON-RPC requests
                if let Some(id) = msg.get("id").and_then(|v| v.as_u64()) {
                    if let Some(tx) = pending_bg.lock().await.remove(&id) {
                        if let Some(err) = msg.get("error") {
                            let emsg = err
                                .get("message")
                                .and_then(|m| m.as_str())
                                .unwrap_or("Codex app-server error")
                                .to_string();
                            let _ = tx.send(Err(anyhow!("{}", emsg)));
                        } else {
                            let _ = tx.send(Ok(msg.get("result").cloned().unwrap_or(Value::Null)));
                        }
                    }
                    continue;
                }

                // 3. Server notifications (streaming text, reasoning, turn lifecycle)
                let Some(method) = msg.get("method").and_then(|m| m.as_str()) else {
                    continue;
                };
                let params = msg.get("params").unwrap_or(&Value::Null);
                match method {
                    "turn/started" => {
                        let tid = params
                            .get("threadId")
                            .and_then(|v| v.as_str())
                            .unwrap_or("");
                        let turn_id = params
                            .pointer("/turn/id")
                            .and_then(|v| v.as_str())
                            .map(str::to_string);
                        if let Some(turn_id) = turn_id {
                            let mut guard = active_bg.lock().await;
                            if let Some(active) = guard.as_mut() {
                                if active.thread_id == tid && active.turn_id.is_none() {
                                    active.turn_id = Some(turn_id);
                                }
                            }
                        }
                    }
                    "item/agentMessage/delta" => {
                        let tid = params
                            .get("threadId")
                            .and_then(|v| v.as_str())
                            .unwrap_or("");
                        let delta = params.get("delta").and_then(|v| v.as_str()).unwrap_or("");
                        if !delta.is_empty() {
                            let guard = active_bg.lock().await;
                            if let Some(active) = guard.as_ref() {
                                if active.thread_id == tid {
                                    #[cfg(target_os = "linux")]
                                    if !matches_turn(active.turn_id.as_deref(), params.get("turnId").and_then(Value::as_str)) {
                                        continue;
                                    }
                                    let _ = active.delta_tx.send(TurnDelta::Text(delta.to_string()));
                                }
                            }
                        }
                    }
                    "item/reasoning/summaryTextDelta" | "item/reasoning/textDelta" => {
                        let tid = params
                            .get("threadId")
                            .and_then(|v| v.as_str())
                            .unwrap_or("");
                        let delta = params.get("delta").and_then(|v| v.as_str()).unwrap_or("");
                        if !delta.is_empty() {
                            let guard = active_bg.lock().await;
                            if let Some(active) = guard.as_ref() {
                                if active.thread_id == tid {
                                    #[cfg(target_os = "linux")]
                                    if !matches_turn(active.turn_id.as_deref(), params.get("turnId").and_then(Value::as_str)) {
                                        continue;
                                    }
                                    let _ =
                                        active.delta_tx.send(TurnDelta::Thought(delta.to_string()));
                                }
                            }
                        }
                    }
                    "item/completed" => {
                        let tid = params
                            .get("threadId")
                            .and_then(|v| v.as_str())
                            .unwrap_or("");
                        let item_type = params
                            .pointer("/item/type")
                            .and_then(|v| v.as_str())
                            .unwrap_or("");
                        if item_type == "agentMessage" {
                            if let Some(txt) = params.pointer("/item/text").and_then(|v| v.as_str())
                            {
                                if !txt.is_empty() {
                                    let mut guard = active_bg.lock().await;
                                    if let Some(active) = guard.as_mut() {
                                        if active.thread_id == tid {
                                            #[cfg(target_os = "linux")]
                                            if !matches_turn(active.turn_id.as_deref(), params.get("turnId").and_then(Value::as_str)) {
                                                continue;
                                            }
                                            active.fallback_text = txt.to_string();
                                        }
                                    }
                                }
                            }
                        }
                    }
                    "turn/completed" => {
                        let tid = params
                            .get("threadId")
                            .and_then(|v| v.as_str())
                            .unwrap_or("");
                        let completed_turn_id = params.pointer("/turn/id").and_then(|v| v.as_str());
                        let status = params
                            .pointer("/turn/status")
                            .and_then(|v| v.as_str())
                            .unwrap_or("completed")
                            .to_string();
                        let error = params.pointer("/turn/error").and_then(|e| {
                            if e.is_null() {
                                None
                            } else {
                                e.get("message")
                                    .and_then(|m| m.as_str())
                                    .map(str::to_string)
                                    .or_else(|| Some(e.to_string()))
                            }
                        });
                        let finished = {
                            let mut guard = active_bg.lock().await;
                            let matches_active = guard.as_ref().is_some_and(|a| {
                                #[cfg(target_os = "linux")]
                                let same_turn = matches_turn(a.turn_id.as_deref(), completed_turn_id);
                                #[cfg(not(target_os = "linux"))]
                                let same_turn = match (a.turn_id.as_deref(), completed_turn_id) {
                                    (Some(exp), Some(got)) => exp == got,
                                    _ => true,
                                };
                                a.thread_id == tid && same_turn
                            });
                            if matches_active {
                                guard.take()
                            } else {
                                None
                            }
                        };
                        if let Some(mut active) = finished {
                            if let Some(done_tx) = active.done_tx.take() {
                                let _ = done_tx.send(TurnDone {
                                    status,
                                    error,
                                    fallback_text: active.fallback_text,
                                });
                            }
                            notify_bg.notify_waiters();
                        }
                    }
                    _ => {}
                }
            }

            // Fail any remaining waiters if app-server exited unexpectedly
            {
                let mut guard = pending_bg.lock().await;
                for (_, tx) in guard.drain() {
                    let _ = tx.send(Err(anyhow!("Codex app-server process exited")));
                }
            }
            if let Some(mut active) = active_bg.lock().await.take() {
                if let Some(done_tx) = active.done_tx.take() {
                    let _ = done_tx.send(TurnDone {
                        status: "failed".into(),
                        error: Some("Codex app-server exited before turn completed".into()),
                        fallback_text: active.fallback_text,
                    });
                }
                notify_bg.notify_waiters();
            }
        });

        let client = Self {
            isolated: false,
            cwd,
            stdin,
            pending,
            active_turn,
            turn_done_notify,
            next_id: AtomicU64::new(1),
            child: Arc::new(Mutex::new(Some(child))),
            active_thread_id: Arc::new(Mutex::new(None)),
            active_model: Arc::new(Mutex::new(String::new())),
            active_effort: Arc::new(Mutex::new(ReasoningEffort::Low)),
            active_system_prompt: Arc::new(Mutex::new(String::new())),
            standby_thread: Arc::new(Mutex::new(None)),
        };

        client
            .request(
                "initialize",
                json!({
                    "clientInfo": {
                        "name": "GLIDE",
                        "version": "0.2.0"
                    }
                }),
                Duration::from_secs(12),
            )
            .await
            .context("Codex app-server initialize failed")?;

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

    async fn request(&self, method: &str, params: Value, timeout: Duration) -> Result<Value> {
        let id = self.next_id.fetch_add(1, Ordering::SeqCst);
        let (tx, rx) = oneshot::channel();
        self.pending.lock().await.insert(id, tx);

        let payload = json!({
            "id": id,
            "method": method,
            "params": params
        });
        {
            let mut guard = self.stdin.lock().await;
            if let Err(e) = guard.write_all(format!("{}\n", payload).as_bytes()).await {
                self.pending.lock().await.remove(&id);
                return Err(e.into());
            }
            if let Err(e) = guard.flush().await {
                self.pending.lock().await.remove(&id);
                return Err(e.into());
            }
        }

        match tokio::time::timeout(timeout, rx).await {
            Ok(Ok(res)) => res,
            Ok(Err(_)) => Err(anyhow!("Codex app-server waiter dropped for {}", method)),
            Err(_) => {
                self.pending.lock().await.remove(&id);
                Err(anyhow!(
                    "Codex app-server '{}' timed out after {:?}",
                    method,
                    timeout
                ))
            }
        }
    }

    /// Pre-creates a standby `thread/start` while idle so Turn 1 has 0ms thread startup latency!
    pub async fn prewarm_session(
        &self,
        model: &str,
        effort: ReasoningEffort,
        system_prompt: &str,
    ) -> Result<()> {
        let clean_model = normalize_codex_model(model);
        let mut standby = self.standby_thread.lock().await;
        if let Some(ref existing) = *standby {
            if existing.model == clean_model
                && existing.effort == effort
                && existing.system_prompt == system_prompt
            {
                return Ok(());
            }
        }
        // On Linux, hold the guard through thread/start so an arriving turn joins
        // this preparation. Other platforms keep their existing lock lifetime.
        #[cfg(not(target_os = "linux"))]
        drop(standby);
        let tid = self.create_thread(&clean_model, system_prompt).await?;
        #[cfg(not(target_os = "linux"))]
        {
            standby = self.standby_thread.lock().await;
        }
        *standby = Some(StandbyThread {
            thread_id: tid,
            model: clean_model,
            effort,
            system_prompt: system_prompt.to_string(),
        });
        Ok(())
    }

    async fn create_thread(&self, model: &str, system_prompt: &str) -> Result<String> {
        let mut params = json!({
            "cwd": self.cwd.to_string_lossy(),
            "ephemeral": true,
            "approvalPolicy": "never",
            "sandbox": "read-only",
            "personality": "none",
            "baseInstructions": codex_base_instructions(system_prompt),
            "config": {
                "notify": [],
                "mcp_servers": {}
            }
        });
        if !model.is_empty() && model != "default" {
            params["model"] = json!(model);
        }
        if self.isolated {
            // Refresh at thread creation, including standby threads, so newly installed
            // extensions never slip into a reused app-server process.
            let timeout = Duration::from_secs(8);
            let (config, skills) = tokio::try_join!(
                self.request("config/read", json!({"cwd": self.cwd}), timeout),
                self.request("skills/list", json!({"cwds": [&self.cwd], "forceReload": true}), timeout)
            )?;
            params["config"] = isolated_thread_config(&config, &skills)?;
        }
        let resp = self
            .request("thread/start", params, Duration::from_secs(20))
            .await
            .context("Codex thread/start failed")?;
        let tid = resp
            .pointer("/thread/id")
            .and_then(|v| v.as_str())
            .ok_or_else(|| anyhow!("Codex thread/start returned no thread.id"))?
            .to_string();
        Ok(tid)
    }

    pub async fn cancel_active_turn(&self) {
        // Detach immediately (<1ms) so mid-way Stop or voice redirect NEVER blocks waiting
        // 450-900ms for the old turn to drain. Any late deltas/completions for the detached
        // thread are safely ignored by the stdout reader, and the very next turn pops our
        // pre-warmed `standby_thread` with 0ms setup overhead!
        let detached = self.active_turn.lock().await.take();
        *self.active_thread_id.lock().await = None;
        self.turn_done_notify.notify_waiters();

        if let Some(active) = detached {
            if let Some(turn_id) = active.turn_id {
                let id = self.next_id.fetch_add(1, Ordering::SeqCst);
                let payload = json!({
                    "id": id,
                    "method": "turn/interrupt",
                    "params": { "threadId": active.thread_id, "turnId": turn_id }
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
    }

    async fn wait_for_inflight_drain(&self, max_wait: Duration) -> bool {
        let deadline = Instant::now() + max_wait;
        loop {
            if self.active_turn.lock().await.is_none() {
                return true;
            }
            let Some(rem) = deadline.checked_duration_since(Instant::now()) else {
                return false;
            };
            let notified = self.turn_done_notify.notified();
            if self.active_turn.lock().await.is_none() {
                return true;
            }
            if tokio::time::timeout(rem, notified).await.is_err() {
                return self.active_turn.lock().await.is_none();
            }
        }
    }

    pub async fn send_turn(
        &self,
        req: &TurnRequest,
        delta_tx: Option<mpsc::UnboundedSender<TurnDelta>>,
    ) -> Result<TurnResponse> {
        let started = Instant::now();
        let clean_model = normalize_codex_model(&req.model);

        let mut force_new_thread = req.new_session;
        if !force_new_thread && self.active_turn.lock().await.is_some() {
            let drained = self.wait_for_inflight_drain(Duration::from_millis(750)).await;
            if !drained {
                tracing::info!("Previous Codex turn still draining after 750ms; rotating to fresh thread");
                force_new_thread = true;
            }
        }

        let mut attempts = 0usize;
        loop {
            attempts += 1;
            let model_changed = {
                let cur = self.active_model.lock().await;
                !cur.is_empty() && *cur != clean_model
            };
            let need_new =
                force_new_thread || model_changed || self.active_thread_id.lock().await.is_none();

            let mut warm = !need_new;
            let (thread_id, inline_sys_override) = if need_new {
                let popped = {
                    let mut guard = self.standby_thread.lock().await;
                    if guard.as_ref().is_some_and(|st| {
                        st.model == clean_model && st.system_prompt == req.system_prompt
                    }) {
                        guard.take().map(|st| st.thread_id)
                    } else {
                        None
                    }
                };
                let tid = if let Some(ready_tid) = popped {
                    warm = true;
                    tracing::debug!(
                        "Using pre-warmed standby Codex thread {} (0ms setup!)",
                        ready_tid
                    );
                    ready_tid
                } else {
                    self.create_thread(&clean_model, &req.system_prompt).await?
                };
                *self.active_thread_id.lock().await = Some(tid.clone());
                *self.active_model.lock().await = clean_model.clone();
                *self.active_effort.lock().await = req.effort;
                *self.active_system_prompt.lock().await = req.system_prompt.clone();
                (tid, false)
            } else {
                let tid = self.active_thread_id.lock().await.clone().unwrap();
                *self.active_effort.lock().await = req.effort;
                // If mode instructions switched mid-task (e.g. PAINT_PLAN -> PAINT_REVIEW),
                // keep the warm KV-cached thread and prepend the new contract cleanly!
                let sys_changed = *self.active_system_prompt.lock().await != req.system_prompt;
                if sys_changed {
                    *self.active_system_prompt.lock().await = req.system_prompt.clone();
                }
                (tid, sys_changed && !req.system_prompt.is_empty())
            };

            let prompt_text = if inline_sys_override {
                format!("{}\n\n{}", req.system_prompt, req.prompt)
            } else {
                req.prompt.clone()
            };
            let input_items = build_turn_inputs(&prompt_text, &req.images);

            let (local_tx, mut local_rx) = mpsc::unbounded_channel::<TurnDelta>();
            let (done_tx, done_rx) = oneshot::channel::<TurnDone>();
            {
                let mut guard = self.active_turn.lock().await;
                *guard = Some(ActiveTurn {
                    thread_id: thread_id.clone(),
                    turn_id: None,
                    delta_tx: local_tx,
                    fallback_text: String::new(),
                    done_tx: Some(done_tx),
                });
            }

            let delta_fwd = delta_tx.clone();
            let collector = tokio::spawn(async move {
                let mut text = String::new();
                let mut thoughts = String::new();
                while let Some(d) = local_rx.recv().await {
                    match &d {
                        TurnDelta::Thought(t) => thoughts.push_str(t),
                        TurnDelta::Text(t) => text.push_str(t),
                    }
                    if let Some(ref ext) = delta_fwd {
                        let _ = ext.send(d);
                    }
                }
                (text, thoughts)
            });

            let mut turn_params = json!({
                "threadId": thread_id,
                "effort": req.effort.as_str(),
                "summary": codex_reasoning_summary(req.effort),
                "input": input_items
            });
            if !clean_model.is_empty() && clean_model != "default" {
                turn_params["model"] = json!(clean_model);
            }
            apply_codex_fast(&mut turn_params, req.codex_fast);

            glide_core::trace::voice_stage(glide_core::trace::VoiceStage::Request(warm));
            let start_res = self
                .request("turn/start", turn_params, Duration::from_secs(15))
                .await;

            match start_res {
                Ok(val) => {
                    if let Some(tid) = val.pointer("/turn/id").and_then(|v| v.as_str()) {
                        let mut guard = self.active_turn.lock().await;
                        if let Some(active) = guard.as_mut() {
                            if active.thread_id == thread_id {
                                active.turn_id = Some(tid.to_string());
                            }
                        }
                    }
                }
                Err(err) => {
                    self.active_turn.lock().await.take();
                    self.turn_done_notify.notify_waiters();
                    let _ = collector.await;
                    if attempts < 2 {
                        tracing::warn!(
                            "Codex turn/start failed on attempt 1 ({err:#}); rotating to fresh thread"
                        );
                        force_new_thread = true;
                        continue;
                    }
                    return Err(err);
                }
            }

            let wait_res = tokio::time::timeout(Duration::from_secs(45), done_rx).await;
            let done = match wait_res {
                Ok(Ok(d)) => d,
                Ok(Err(_)) => {
                    self.active_turn.lock().await.take();
                    let _ = collector.await;
                    return Err(anyhow!("Codex turn stream closed unexpectedly"));
                }
                Err(_) => {
                    self.cancel_active_turn().await;
                    self.active_turn.lock().await.take();
                    self.turn_done_notify.notify_waiters();
                    let _ = collector.await;
                    self.shutdown().await;
                    return Err(anyhow!("Codex took more than 45 seconds to respond"));
                }
            };

            let (mut text, thoughts) = collector.await.unwrap_or_default();
            if text.trim().is_empty() && !done.fallback_text.trim().is_empty() {
                text = done.fallback_text;
            }

            // A failed/interrupted turn can still contain a syntactically valid
            // partial plan. Never treat its remaining steps as a completed batch.
            #[cfg(target_os = "linux")]
            if done.status != "completed" && !text.trim().is_empty() {
                return Err(anyhow!("Codex turn {}: {}", done.status,
                    done.error.as_deref().unwrap_or("incomplete response")));
            }

            if done.status == "failed" && text.trim().is_empty() {
                let emsg = done
                    .error
                    .unwrap_or_else(|| "Codex turn failed without output".into());
                if attempts < 2 && is_retryable_thread_error(&emsg) {
                    force_new_thread = true;
                    continue;
                }
                return Err(anyhow!("Codex turn failed: {emsg}"));
            }

            return Ok(TurnResponse {
                raw_text: text,
                thoughts,
                elapsed_ms: started.elapsed().as_millis() as u64,
            });
        }
    }

    pub async fn shutdown(&self) {
        if let Some(mut child) = self.child.lock().await.take() {
            let _ = child.kill().await;
        }
    }
}

fn apply_codex_fast(params: &mut Value, fast: bool) {
    // A thread-level serviceTier would leak priority into later turns on reuse.
    if fast {
        params["serviceTierForTurn"] = json!("priority");
    }
}

fn normalize_codex_model(model: &str) -> String {
    let trimmed = model.trim();
    if trimmed.is_empty() || trimmed.eq_ignore_ascii_case("default") {
        "gpt-6-luna".to_string()
    } else {
        trimmed.to_string()
    }
}

fn codex_reasoning_summary(effort: ReasoningEffort) -> &'static str {
    match effort {
        ReasoningEffort::None | ReasoningEffort::Low => "none",
        ReasoningEffort::Medium | ReasoningEffort::High | ReasoningEffort::XHigh => "concise",
    }
}

fn codex_base_instructions(system_prompt: &str) -> String {
    let contract = format!("Produce ONLY one raw JSON object for the external GLIDE {} desktop runner. GLIDE executes all desktop actions after you respond. Never invoke built-in shell, file, patch, or MCP tools.", glide_core::paths::OS);
    if system_prompt.trim().is_empty() {
        contract
    } else {
        format!("{contract}\n\n{system_prompt}")
    }
}

fn build_turn_inputs(prompt_text: &str, images: &[ChatImage]) -> Vec<Value> {
    let mut items = Vec::with_capacity(images.len() + 1);
    for img in images {
        let detail = if img.base64_data.len() <= 24_000 {
            "low"
        } else {
            "high"
        };
        items.push(json!({
            "type": "image",
            "url": format!("data:{};base64,{}", img.mime_type, img.base64_data),
            "detail": detail
        }));
    }
    items.push(json!({
        "type": "text",
        "text": prompt_text
    }));
    items
}

fn build_server_request_reply(req_id: &Value, method: &str) -> Value {
    match method {
        "item/commandExecution/requestApproval" | "item/fileChange/requestApproval" => {
            json!({ "id": req_id, "result": { "decision": "decline" } })
        }
        "execCommandApproval" | "applyPatchApproval" => {
            json!({ "id": req_id, "result": { "decision": "denied" } })
        }
        "item/permissions/requestApproval" => {
            json!({ "id": req_id, "result": { "permissions": {} } })
        }
        "mcpServer/elicitation/request" => {
            json!({ "id": req_id, "result": { "action": "decline" } })
        }
        "item/tool/call" => {
            json!({
                "id": req_id,
                "result": {
                    "contentItems": [{
                        "type": "input_text",
                        "text": "Built-in CLI tools are disabled. Return ONLY one raw JSON object for GLIDE."
                    }],
                    "success": false
                }
            })
        }
        _ => json!({
            "id": req_id,
            "error": {
                "code": -32601,
                "message": "Unsupported server request in GLIDE desktop planner"
            }
        }),
    }
}

fn is_retryable_thread_error(msg: &str) -> bool {
    let low = msg.to_ascii_lowercase();
    low.contains("in progress")
        || low.contains("busy")
        || low.contains("interrupted")
        || low.contains("thread not found")
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn fast_is_scoped_to_one_turn_and_preserves_reasoning() {
        for fast in [true, false] {
            let mut params = json!({"effort":"high", "model":"model"});
            apply_codex_fast(&mut params, fast);
            assert_eq!(params["effort"], "high");
            assert_eq!(params["model"], "model");
            assert!(params.get("serviceTier").is_none());
            assert_eq!(params.get("serviceTierForTurn"), fast.then(|| json!("priority")).as_ref());
        }
    }

    #[test]
    fn builds_compact_base_instructions_and_image_detail_tiers() {
        let base = codex_base_instructions("SYS");
        assert!(base.contains("Never invoke built-in shell"));
        assert!(base.ends_with("SYS"));

        let small_img = ChatImage {
            mime_type: "image/jpeg".into(),
            base64_data: "A".repeat(12_000),
        };
        let big_img = ChatImage {
            mime_type: "image/jpeg".into(),
            base64_data: "B".repeat(36_000),
        };
        let items = build_turn_inputs("Click Send", &[small_img, big_img]);
        assert_eq!(items.len(), 3);
        assert_eq!(items[0]["type"], "image");
        assert_eq!(items[0]["detail"], "low");
        assert_eq!(items[1]["detail"], "high");
        assert_eq!(items[2]["type"], "text");
        assert_eq!(items[2]["text"], "Click Send");
    }

    #[test]
    fn disables_reasoning_summary_on_low_for_min_latency_and_declines_approvals() {
        assert_eq!(codex_reasoning_summary(ReasoningEffort::None), "none");
        assert_eq!(codex_reasoning_summary(ReasoningEffort::Low), "none");
        assert_eq!(codex_reasoning_summary(ReasoningEffort::Medium), "concise");

        let reply = build_server_request_reply(&json!(7), "item/commandExecution/requestApproval");
        assert_eq!(reply["id"], 7);
        assert_eq!(reply["result"]["decision"], "decline");
    }
}

#[cfg(test)]
#[test]
fn isolated_thread_disables_each_inherited_server_and_skill_without_forwarding_secrets() {
    let servers = json!({"config": {"mcp_servers": {
        "demo": {"command": "private", "env": {"TOKEN": "secret"}},
        "other": {"url": "private"}
    }}});
    let skills = json!({"data": [{"skills": [
        {"path": "/home/demo/.agents/skills/a/SKILL.md"},
        {"path": "/profile/skills/b/SKILL.md", "enabled": false}
    ]}]});
    let cfg = isolated_thread_config(&servers, &skills).unwrap();
    assert_eq!(cfg["mcp_servers"], json!({"demo":{"enabled":false},"other":{"enabled":false}}));
    assert!(!cfg.to_string().contains("secret"));
    assert_eq!(cfg["skills.config"].as_array().unwrap().len(), 2);
    assert_eq!(cfg["skills.config"][0]["enabled"], false);
    assert_eq!(cfg["skills.include_instructions"], false);
    assert_eq!(cfg["features.hooks"], false);
    assert!(isolated_thread_config(&json!({}), &skills).is_err());
    assert!(isolated_thread_config(&servers, &json!({"data": []})).is_err());
    assert!(isolated_thread_config(&servers, &json!({"data":[{"skills":[{}]}]})).is_err());
}
