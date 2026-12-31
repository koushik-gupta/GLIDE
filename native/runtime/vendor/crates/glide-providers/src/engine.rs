use crate::acp::WarmAcpClient;
use crate::byok::WarmByokClient;
use crate::claude_stream::WarmClaudeClient;
use crate::cli_runners::{run_cli_turn_with_opts, CliTurnOptions};
use crate::codex_app::WarmCodexClient;
use crate::readiness::{ReadinessCache, ReadinessKey};
use crate::types::{ProviderCapabilities, TurnDelta, TurnRequest, TurnResponse};
use anyhow::Result;
use glide_core::{ByokConfig, NetworkMonitor, ProviderKind, ReasoningEffort};
use std::collections::HashMap;
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::Arc;
use std::time::{Duration, Instant};
use tokio::sync::{mpsc, Mutex, Notify};

/// Unified multi-subscription BYOS + BYOK provider engine with persistent warm sessions across
/// Antigravity/Cursor/Kiro/OpenCode (ACP), Codex (`app-server`), Claude (`stream-json`),
/// BYOK HTTP/2 SSE + prompt caching, and Grok session persistence.
#[derive(Clone)]
pub struct ProviderEngine {
    isolated: bool,
    account: Option<uuid::Uuid>,
    warm_acp: Arc<Mutex<HashMap<(ProviderKind, Option<uuid::Uuid>), Arc<WarmAcpClient>>>>,
    warm_codex: Arc<Mutex<HashMap<Option<uuid::Uuid>, Arc<WarmCodexClient>>>>,
    warm_claude: Arc<Mutex<HashMap<Option<uuid::Uuid>, Arc<WarmClaudeClient>>>>,
    warm_byok: Arc<WarmByokClient>,
    grok_sessions: Arc<Mutex<HashMap<Option<uuid::Uuid>, String>>>,
    opencode_sessions: Arc<Mutex<HashMap<Option<uuid::Uuid>, String>>>,
    cli_cancel: Arc<Notify>,
    readiness: ReadinessCache,
    conn_generations: Arc<parking_lot::Mutex<HashMap<(ProviderKind, Option<uuid::Uuid>), u64>>>,
    network: NetworkMonitor,
    /// Active first-time CLI cold-start entries keyed by unique guard ID so concurrent / out-of-order
    /// warm-ups or provider switches can NEVER leave a stale `"Starting …"` banner stuck!
    active_startups: Arc<parking_lot::Mutex<Vec<(u64, ProviderKind, String)>>>,
    next_startup_id: Arc<AtomicU64>,
    startup_notify: Arc<parking_lot::RwLock<Option<Arc<dyn Fn() + Send + Sync>>>>,
}

impl Default for ProviderEngine {
    fn default() -> Self {
        Self {
            isolated: false,
            account: None,
            warm_acp: Arc::new(Mutex::new(HashMap::new())),
            warm_codex: Arc::new(Mutex::new(HashMap::new())),
            warm_claude: Arc::new(Mutex::new(HashMap::new())),
            warm_byok: Arc::new(WarmByokClient::new()),
            grok_sessions: Arc::new(Mutex::new(HashMap::new())),
            opencode_sessions: Arc::new(Mutex::new(HashMap::new())),
            cli_cancel: Arc::new(Notify::new()),
            readiness: ReadinessCache::new(),
            conn_generations: Arc::new(parking_lot::Mutex::new(HashMap::new())),
            network: NetworkMonitor::new(),
            active_startups: Arc::new(parking_lot::Mutex::new(Vec::new())),
            next_startup_id: Arc::new(AtomicU64::new(1)),
            startup_notify: Arc::new(parking_lot::RwLock::new(None)),
        }
    }
}

struct StartupStatusGuard {
    id: u64,
    active: Arc<parking_lot::Mutex<Vec<(u64, ProviderKind, String)>>>,
    notify: Arc<parking_lot::RwLock<Option<Arc<dyn Fn() + Send + Sync>>>>,
}

impl Drop for StartupStatusGuard {
    fn drop(&mut self) {
        self.active.lock().retain(|(eid, _, _)| *eid != self.id);
        if let Some(cb) = self.notify.read().clone() {
            cb();
        }
    }
}

impl ProviderEngine {
    pub fn with_cli_isolation(mut self, enabled: bool) -> Self {
        self.isolated = enabled;
        self
    }

    pub fn for_account(&self, account: Option<uuid::Uuid>) -> Self {
        Self {
            isolated: self.isolated,
            account,
            warm_acp: self.warm_acp.clone(),
            warm_codex: self.warm_codex.clone(),
            warm_claude: self.warm_claude.clone(),
            warm_byok: self.warm_byok.clone(),
            grok_sessions: self.grok_sessions.clone(),
            opencode_sessions: self.opencode_sessions.clone(),
            cli_cancel: self.cli_cancel.clone(),
            readiness: self.readiness.clone(),
            conn_generations: self.conn_generations.clone(),
            network: self.network.clone(),
            active_startups: self.active_startups.clone(),
            next_startup_id: self.next_startup_id.clone(),
            startup_notify: self.startup_notify.clone(),
        }
    }

    /// Registers a lightweight wakeup callback invoked whenever first-time CLI cold-start status changes.
    pub fn set_startup_notify<F>(&self, f: F)
    where
        F: Fn() + Send + Sync + 'static,
    {
        *self.startup_notify.write() = Some(Arc::new(f));
    }

    /// Returns the most recent active CLI cold-start label, or `None` once all boots finish.
    pub fn startup_status(&self) -> Option<String> {
        self.active_startups
            .lock()
            .last()
            .map(|(_, _, lbl)| lbl.clone())
    }

    /// Returns the active CLI cold-start label ONLY if `kind` is currently cold-booting.
    pub fn startup_status_for(&self, kind: &ProviderKind) -> Option<String> {
        self.active_startups
            .lock()
            .iter()
            .rev()
            .find(|(_, k, _)| k == kind)
            .map(|(_, _, lbl)| lbl.clone())
    }

    /// Human-friendly label shown when a local subscription CLI is booting for the first time.
    pub fn cli_startup_label(kind: &ProviderKind) -> Option<&'static str> {
        match kind {
            ProviderKind::Antigravity => Some("Starting agy acp…"),
            ProviderKind::Codex => Some("Starting Codex CLI…"),
            ProviderKind::Claude => Some("Starting Claude CLI…"),
            ProviderKind::Cursor => Some("Starting Cursor CLI…"),
            ProviderKind::OpenCode => Some("Starting OpenCode CLI…"),
            ProviderKind::Kiro => Some("Starting Kiro CLI…"),
            ProviderKind::Grok => Some("Starting Grok CLI…"),
            ProviderKind::Pi => Some("Starting Pi CLI…"),
            ProviderKind::OpenAiByok | ProviderKind::AnthropicByok | ProviderKind::GeminiByok | ProviderKind::FreebuffByok => None,
        }
    }

    /// Returns `true` if the provider already has a warm, alive persistent CLI process (or is BYOK).
    pub async fn is_cli_warm(&self, kind: &ProviderKind) -> bool {
        if kind.is_byok() {
            return true;
        }
        if matches!(kind, ProviderKind::Codex) {
            let guard = self.warm_codex.lock().await;
            return match guard.get(&self.account) {
                Some(c) if c.isolated != self.isolated => false,
                Some(c) => c.is_alive().await,
                None => false,
            };
        }
        if matches!(kind, ProviderKind::Claude) {
            return self
                .warm_claude
                .lock()
                .await
                .get(&self.account)
                .is_some_and(|c| c.isolated == self.isolated);
        }
        if is_acp_provider(kind) {
            let guard = self.warm_acp.lock().await;
            return match guard.get(&(kind.clone(), self.account)) {
                Some(c) => c.is_alive().await,
                None => false,
            };
        }
        false
    }

    fn begin_startup_status(
        &self,
        kind: ProviderKind,
        label: impl Into<String>,
    ) -> StartupStatusGuard {
        let id = self.next_startup_id.fetch_add(1, Ordering::Relaxed);
        self.active_startups.lock().push((id, kind, label.into()));
        if let Some(cb) = self.startup_notify.read().clone() {
            cb();
        }
        StartupStatusGuard {
            id,
            active: Arc::clone(&self.active_startups),
            notify: Arc::clone(&self.startup_notify),
        }
    }

    pub fn capabilities(kind: &ProviderKind) -> ProviderCapabilities {
        ProviderCapabilities::for_kind(kind)
    }

    /// Supply a network monitor with custom probe endpoints for isolated deployments and tests.
    pub fn with_network_monitor(mut self, monitor: NetworkMonitor) -> Self {
        self.network = monitor;
        self
    }

    pub fn network_monitor(&self) -> &NetworkMonitor {
        &self.network
    }

    pub fn connection_generation(&self, kind: &ProviderKind) -> u64 {
        *self
            .conn_generations
            .lock()
            .get(&(kind.clone(), self.account))
            .unwrap_or(&0)
    }

    fn bump_connection_generation(&self, kind: &ProviderKind) -> u64 {
        let mut guard = self.conn_generations.lock();
        let entry = guard.entry((kind.clone(), self.account)).or_insert(0);
        *entry = entry.saturating_add(1);
        *entry
    }

    pub fn readiness_key(
        &self,
        kind: &ProviderKind,
        byok: &ByokConfig,
        model: &str,
        effort: ReasoningEffort,
        codex_fast: bool,
    ) -> ReadinessKey {
        let key = ReadinessKey::build(
            kind.clone(),
            self.account,
            byok,
            model,
            effort,
            self.connection_generation(kind),
        );
        let key = ReadinessKey {
            codex_fast: codex_fast && matches!(kind, ProviderKind::Codex),
            isolated: self.isolated && kind.supports_cli_isolation(),
            ..key
        };
        key
    }

    pub fn is_ready_cached(
        &self,
        kind: &ProviderKind,
        byok: &ByokConfig,
        model: &str,
        effort: ReasoningEffort,
        codex_fast: bool,
        ttl: Duration,
    ) -> bool {
        let key = self.readiness_key(kind, byok, model, effort, codex_fast);
        self.readiness.fresh_ready(&key, ttl).is_some()
    }

    pub fn mark_ready(
        &self,
        kind: &ProviderKind,
        byok: &ByokConfig,
        model: &str,
        effort: ReasoningEffort,
        codex_fast: bool,
        latency_ms: u64,
    ) {
        let key = self.readiness_key(kind, byok, model, effort, codex_fast);
        self.readiness.mark_ready(key, latency_ms);
    }

    pub fn invalidate_readiness(&self, kind: &ProviderKind) {
        self.readiness.invalidate_account(kind, self.account);
    }

    /// Coalesced scoped readiness verification: reuses a fresh acknowledgement from the same
    /// session/model/endpoint/generation, coalesces concurrent checks, and holds desktop actions
    /// when readiness is unknown or fails.
    pub async fn ensure_ready<F>(
        &self,
        kind: &ProviderKind,
        byok: &ByokConfig,
        model: &str,
        effort: ReasoningEffort,
        codex_fast: bool,
        ttl: Duration,
        validate_reply: F,
    ) -> Result<(u64, bool), String>
    where
        F: Fn(&str) -> bool + Send + Sync,
    {
        if model.trim().is_empty() {
            return Err("No model selected. Choose a model in Settings.".into());
        }
        let key = self.readiness_key(kind, byok, model, effort, codex_fast);
        let codex_fast = key.codex_fast;
        let engine = self.clone();
        let kind_owned = kind.clone();
        let byok_owned = byok.clone();
        let model_owned = model.to_string();
        self.readiness
            .check_coalesced(key, ttl, || async move {
                let started = Instant::now();
                let probe = TurnRequest {
                    model: model_owned.clone(),
                    effort,
                    codex_fast,
                    new_session: true,
                    system_prompt: "No tools. Respond only to this connection check.".into(),
                    prompt: r#"Connection check only. No actions. Return exactly {"done":"READY"}."#
                        .into(),
                    images: vec![],
                };
                match tokio::time::timeout(
                    Duration::from_secs(18),
                    engine.send_turn(&kind_owned, &byok_owned, &probe, None),
                )
                .await
                {
                    Ok(Ok(resp)) if validate_reply(&resp.raw_text) => {
                        Ok(started.elapsed().as_millis() as u64)
                    }
                    Ok(Ok(resp)) => Err(resp.raw_text),
                    Ok(Err(e)) => Err(format!("{e:#}")),
                    Err(_) => {
                        engine.cancel_inflight(&kind_owned).await;
                        Err("Model check timed out.".into())
                    }
                }
            })
            .await
    }

    pub async fn disconnect(&self, kind: &ProviderKind) {
        self.bump_connection_generation(kind);
        self.invalidate_readiness(kind);
        if kind.is_byok() {
            self.warm_byok.reset_session(kind).await;
            return;
        }
        if matches!(kind, ProviderKind::Codex) {
            if let Some(client) = self.warm_codex.lock().await.remove(&self.account) {
                client.shutdown().await;
            }
            return;
        }
        if matches!(kind, ProviderKind::Claude) {
            if let Some(client) = self.warm_claude.lock().await.remove(&self.account) {
                client.shutdown().await;
            }
            return;
        }
        if matches!(kind, ProviderKind::Grok) {
            self.grok_sessions.lock().await.remove(&self.account);
            return;
        }
        if matches!(kind, ProviderKind::OpenCode) {
            self.opencode_sessions.lock().await.remove(&self.account);
        }
        if let Some(client) = self.warm_acp.lock().await.remove(&(kind.clone(), self.account)) {
            client.shutdown().await;
        }
    }

    pub fn new() -> Self {
        Self::default()
    }

    /// Pre-warms a persistent provider (`agy acp`, `codex app-server`, `claude stream-json`,
    /// `opencode acp`, `cursor-agent acp`, `kiro-cli acp`) AND a standby configured session/thread
    /// in the background so Turn 1 has 0ms startup overhead!
    pub async fn warm_up_session(
        &self,
        kind: ProviderKind,
        model: &str,
        effort: ReasoningEffort,
        system_prompt: &str,
    ) -> Result<()> {
        let cold = !self.is_cli_warm(&kind).await;
        let _boot = if cold {
            Self::cli_startup_label(&kind).map(|lbl| self.begin_startup_status(kind.clone(), lbl))
        } else {
            None
        };
        if matches!(kind, ProviderKind::Codex) {
            let client = self.get_or_connect_codex().await?;
            client.prewarm_session(model, effort, system_prompt).await?;
            return Ok(());
        }
        if matches!(kind, ProviderKind::Claude) {
            let client = self.get_or_create_claude().await?;
            client.prewarm_session(model, effort).await?;
            return Ok(());
        }
        if is_acp_provider(&kind) {
            let client = self.get_or_connect_acp(kind).await?;
            client.prewarm_session(model, effort, system_prompt).await?;
        }
        Ok(())
    }

    /// Pre-warms a persistent provider process in the background.
    pub async fn warm_up(&self, kind: ProviderKind) -> Result<()> {
        if matches!(kind, ProviderKind::Codex) {
            let _ = self.get_or_connect_codex().await?;
            return Ok(());
        }
        if matches!(kind, ProviderKind::Claude) {
            let _ = self.get_or_create_claude().await?;
            return Ok(());
        }
        if is_acp_provider(&kind) {
            let _ = self.get_or_connect_acp(kind).await?;
        }
        Ok(())
    }

    /// Runs a lightweight concurrent background compaction prompt on an isolated sidecar session
    /// (ACP sidecar `sessionId` or lock-free BYOK HTTP/2 call) without blocking or interfering
    /// with the main active agent turn. Returns `Ok(None)` cleanly on providers without sidecar support.
    pub async fn compact_context(
        &self,
        kind: &ProviderKind,
        byok: &ByokConfig,
        model: &str,
        system_prompt: &str,
        prompt: &str,
    ) -> Result<Option<String>> {
        if kind.is_byok() {
            let text = self
                .warm_byok
                .run_sidecar_prompt(kind, byok, model, ReasoningEffort::Low, system_prompt, prompt)
                .await?;
            return Ok((!text.trim().is_empty()).then_some(text));
        }
        if is_acp_provider(kind) {
            let client = self.get_or_connect_acp(kind.clone()).await?;
            let text = client
                .run_sidecar_prompt(model, ReasoningEffort::Low, system_prompt, prompt)
                .await?;
            return Ok((!text.trim().is_empty()).then_some(text));
        }
        Ok(None)
    }

    /// Why another Gemini model took the last turn, if one did.
    pub fn take_handover(&self) -> Option<String> {
        self.warm_byok.take_handover()
    }

    pub async fn send_turn(
        &self,
        kind: &ProviderKind,
        byok: &ByokConfig,
        req: &TurnRequest,
        delta_tx: Option<mpsc::UnboundedSender<TurnDelta>>,
    ) -> Result<TurnResponse> {
        if kind.is_byok() {
            return self.warm_byok.send_turn(kind, byok, req, delta_tx).await;
        }

        // Persistent warm `codex app-server` thread (5-10x faster than cold `codex exec`,
        // preserves OpenAI prompt KV-cache, streams live deltas, and supports `turn/interrupt`).
        // Cleanly falls back to `codex exec` if the installed/mock CLI lacks `app-server`.
        if matches!(kind, ProviderKind::Codex) {
            match self.get_or_connect_codex().await {
                Ok(client) => match client.send_turn(req, delta_tx.clone()).await {
                    Ok(resp) => return Ok(resp),
                    Err(first_err) => {
                        if !client.is_alive().await {
                            self.warm_codex.lock().await.remove(&self.account);
                            if let Ok(fresh) = self.get_or_connect_codex().await {
                                let mut retry_req = req.clone();
                                retry_req.new_session = true;
                                return fresh.send_turn(&retry_req, delta_tx).await;
                            }
                        }
                        return Err(first_err);
                    }
                },
                Err(connect_err) => {
                    if self.isolated {
                        anyhow::bail!("CLI isolation requires a compatible Codex app-server: {connect_err:#}");
                    }
                    tracing::warn!(
                        "Warm codex app-server unavailable ({connect_err:#}); falling back to codex exec"
                    );
                    return run_cli_turn_with_opts(
                        kind,
                        self.account,
                        req,
                        delta_tx,
                        CliTurnOptions {
                            isolated: self.isolated,
                            resume_session: None,
                            captured_session_id: None,
                            cancel_notify: Some(self.cli_cancel.clone()),
                        },
                    )
                    .await;
                }
            }
        }

        // Persistent warm `claude -p --input-format stream-json` process (0ms respawn,
        // full multi-turn KV-cache memory, native base64 vision images, live streaming).
        // Falls back cleanly to one-shot `claude -p` if stream-json is unsupported.
        if matches!(kind, ProviderKind::Claude) {
            if let Ok(client) = self.get_or_create_claude().await {
                match client.send_turn(req, delta_tx.clone()).await {
                    Ok(resp) => return Ok(resp),
                    Err(err) => {
                        tracing::warn!(
                            "Warm Claude stream-json failed ({err:#}); falling back to one-shot claude -p"
                        );
                    }
                }
            }
            return run_cli_turn_with_opts(
                kind,
                self.account,
                req,
                delta_tx,
                CliTurnOptions {
                    isolated: self.isolated,
                    resume_session: None,
                    captured_session_id: None,
                    cancel_notify: Some(self.cli_cancel.clone()),
                },
            )
            .await;
        }

        // Primary ACP providers keep a warm persistent process + session
        if is_acp_provider(kind) {
            match self.get_or_connect_acp(kind.clone()).await {
                Ok(client) => match client.send_turn(req, delta_tx.clone()).await {
                    Ok(resp) => return Ok(resp),
                    Err(first_err) => {
                        if matches!(kind, ProviderKind::OpenCode) && crate::acp::free_limit(&first_err.to_string()) {
                            return Err(first_err);
                        }
                        if !client.is_alive().await {
                            self.warm_acp
                                .lock()
                                .await
                                .remove(&(kind.clone(), self.account));
                            // An expired prompt already consumed its time budget. Replaying it
                            // with a fresh session hides the delay and loses the user's context.
                            if first_err.to_string().contains("timed out") {
                                return Err(first_err);
                            }
                            if let Ok(fresh) = self.get_or_connect_acp(kind.clone()).await {
                                let mut retry_req = req.clone();
                                retry_req.new_session = true;
                                return fresh.send_turn(&retry_req, delta_tx).await;
                            }
                        }
                        return Err(first_err);
                    }
                },
                Err(acp_err) if matches!(kind, ProviderKind::OpenCode) => {
                    if crate::acp::free_limit(&format!("{acp_err:#}")) {
                        return Err(anyhow::anyhow!(crate::acp::FREE_LIMIT));
                    }
                    tracing::warn!(
                        "Warm opencode acp unavailable ({acp_err:#}); falling back to opencode run"
                    );
                }
                Err(acp_err) => return Err(acp_err),
            }
        }

        // OpenCode CLI fallback (`opencode run --session <id>`) reuses the active session across
        // consecutive commands and creates a new session only on `req.new_session` or prune retry.
        if matches!(kind, ProviderKind::OpenCode) {
            let existing = if req.new_session {
                self.opencode_sessions.lock().await.remove(&self.account);
                None
            } else {
                self.opencode_sessions.lock().await.get(&self.account).cloned()
            };
            let captured = Arc::new(parking_lot::Mutex::new(None));
            let res = run_cli_turn_with_opts(
                kind,
                self.account,
                req,
                delta_tx.clone(),
                CliTurnOptions {
                    isolated: self.isolated,
                    resume_session: existing.as_ref().map(|sid| (sid.clone(), true)),
                    captured_session_id: Some(Arc::clone(&captured)),
                    cancel_notify: Some(self.cli_cancel.clone()),
                },
            )
            .await;
            if let Ok(resp) = res {
                let new_sid = captured.lock().take();
                if let Some(sid) = new_sid {
                    self.opencode_sessions.lock().await.insert(self.account, sid);
                }
                return Ok(resp);
            } else if existing.is_some() && !res.as_ref().is_err_and(|e| crate::acp::free_limit(&e.to_string())) {
                self.opencode_sessions.lock().await.remove(&self.account);
                let retry_captured = Arc::new(parking_lot::Mutex::new(None));
                let retry = run_cli_turn_with_opts(
                    kind,
                    self.account,
                    req,
                    delta_tx,
                    CliTurnOptions {
                        isolated: self.isolated,
                        resume_session: None,
                        captured_session_id: Some(Arc::clone(&retry_captured)),
                        cancel_notify: Some(self.cli_cancel.clone()),
                    },
                )
                .await;
                if let Ok(resp) = retry {
                    let new_sid = retry_captured.lock().take();
                    if let Some(sid) = new_sid {
                        self.opencode_sessions.lock().await.insert(self.account, sid);
                    }
                    return Ok(resp);
                }
                return retry;
            } else {
                return res;
            }
        }

        // Grok multi-turn session persistence (`--session-id` on turn 1, `--resume` on turn 2+)
        if matches!(kind, ProviderKind::Grok) {
            let (sid, is_resume) = {
                let mut guard = self.grok_sessions.lock().await;
                if req.new_session || !guard.contains_key(&self.account) {
                    let fresh = uuid::Uuid::new_v4().to_string();
                    guard.insert(self.account, fresh.clone());
                    (fresh, false)
                } else {
                    (guard.get(&self.account).cloned().unwrap(), true)
                }
            };
            let res = run_cli_turn_with_opts(
                kind,
                self.account,
                req,
                delta_tx.clone(),
                CliTurnOptions {
                    isolated: self.isolated,
                    resume_session: Some((sid, is_resume)),
                    captured_session_id: None,
                    cancel_notify: Some(self.cli_cancel.clone()),
                },
            )
            .await;
            if res.is_err() && is_resume {
                // If resume failed (e.g. session pruned), start a fresh Grok session cleanly
                let fresh = uuid::Uuid::new_v4().to_string();
                self.grok_sessions
                    .lock()
                    .await
                    .insert(self.account, fresh.clone());
                return run_cli_turn_with_opts(
                    kind,
                    self.account,
                    req,
                    delta_tx,
                    CliTurnOptions {
                        isolated: self.isolated,
                        resume_session: Some((fresh, false)),
                        captured_session_id: None,
                        cancel_notify: Some(self.cli_cancel.clone()),
                    },
                )
                .await;
            }
            return res;
        }

        run_cli_turn_with_opts(
            kind,
            self.account,
            req,
            delta_tx,
            CliTurnOptions {
                isolated: self.isolated,
                resume_session: None,
                captured_session_id: None,
                cancel_notify: Some(self.cli_cancel.clone()),
            },
        )
        .await
    }

    pub async fn cancel_inflight(&self, kind: &ProviderKind) {
        if kind.is_byok() {
            self.warm_byok.cancel_inflight();
            return;
        }
        if matches!(kind, ProviderKind::Codex) {
            let client = self.warm_codex.lock().await.get(&self.account).cloned();
            if let Some(c) = client {
                c.cancel_active_turn().await;
            }
            self.cli_cancel.notify_waiters();
            return;
        }
        if matches!(kind, ProviderKind::Claude) {
            let client = self.warm_claude.lock().await.get(&self.account).cloned();
            if let Some(c) = client {
                c.cancel_active_turn().await;
            }
            self.cli_cancel.notify_waiters();
            return;
        }
        let client = self
            .warm_acp
            .lock()
            .await
            .get(&(kind.clone(), self.account))
            .cloned();
        if let Some(c) = client {
            c.cancel_active_turn().await;
        }
        self.cli_cancel.notify_waiters();
    }

    pub async fn shutdown_all(&self) {
        let mut guard = self.warm_acp.lock().await;
        for (_, client) in guard.drain() {
            client.shutdown().await;
        }
        drop(guard);
        let mut cguard = self.warm_codex.lock().await;
        for (_, client) in cguard.drain() {
            client.shutdown().await;
        }
        drop(cguard);
        let mut clguard = self.warm_claude.lock().await;
        for (_, client) in clguard.drain() {
            client.shutdown().await;
        }
        self.cli_cancel.notify_waiters();
    }

    async fn get_or_connect_codex(&self) -> Result<Arc<WarmCodexClient>> {
        {
            let guard = self.warm_codex.lock().await;
            if let Some(existing) = guard.get(&self.account) {
                if existing.isolated != self.isolated {
                    existing.shutdown().await;
                }
                if existing.is_alive().await {
                    return Ok(Arc::clone(existing));
                }
            }
        }

        let _boot = self.begin_startup_status(
            ProviderKind::Codex,
            Self::cli_startup_label(&ProviderKind::Codex).unwrap_or("Starting Codex CLI…"),
        );
        let connected = if self.isolated {
            Arc::new(WarmCodexClient::connect_isolated(self.account).await?)
        } else {
            Arc::new(WarmCodexClient::connect(self.account).await?)
        };
        self.warm_codex
            .lock()
            .await
            .insert(self.account, Arc::clone(&connected));
        Ok(connected)
    }

    async fn get_or_create_claude(&self) -> Result<Arc<WarmClaudeClient>> {
        {
            let guard = self.warm_claude.lock().await;
            if let Some(existing) = guard.get(&self.account) {
                if existing.isolated != self.isolated {
                    existing.shutdown().await;
                } else {
                    return Ok(Arc::clone(existing));
                }
            }
        }
        let _boot = self.begin_startup_status(
            ProviderKind::Claude,
            Self::cli_startup_label(&ProviderKind::Claude).unwrap_or("Starting Claude CLI…"),
        );
        let client = WarmClaudeClient::new(self.account)?.with_isolation(self.isolated);
        let created = Arc::new(client);
        self.warm_claude
            .lock()
            .await
            .insert(self.account, Arc::clone(&created));
        Ok(created)
    }

    async fn get_or_connect_acp(&self, kind: ProviderKind) -> Result<Arc<WarmAcpClient>> {
        // Startup prewarming and the first spoken turn can arrive together.
        // Serialize connection so a late warm-up cannot replace a live client.
        let mut clients = self.warm_acp.lock().await;
        if let Some(existing) = clients.get(&(kind.clone(), self.account)) {
            if existing.is_alive().await {
                return Ok(Arc::clone(existing));
            }
        }

        let _boot = self.begin_startup_status(
            kind.clone(),
            Self::cli_startup_label(&kind).unwrap_or("Starting CLI…"),
        );
        let connected = Arc::new(WarmAcpClient::connect(kind.clone(), self.account).await?);
        clients.insert((kind, self.account), Arc::clone(&connected));
        Ok(connected)
    }
}

fn is_acp_provider(kind: &ProviderKind) -> bool {
    matches!(
        kind,
        ProviderKind::Antigravity
            | ProviderKind::Cursor
            | ProviderKind::Kiro
            | ProviderKind::OpenCode
    )
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::atomic::{AtomicUsize, Ordering};

    #[tokio::test]
    async fn codex_readiness_separates_tiers_and_coalesces_only_matching_probes() {
        let engine = ProviderEngine::new().for_account(Some(uuid::Uuid::new_v4()));
        let kind = ProviderKind::Codex;
        let byok = ByokConfig::default();
        let model = "demo";
        let effort = ReasoningEffort::Low;
        let ttl = Duration::from_secs(60);
        let cached = |fast| engine.is_ready_cached(&kind, &byok, model, effort, fast, ttl);
        let calls = AtomicUsize::new(0);
        let probe = |fast| {
            let key = engine.readiness_key(&kind, &byok, model, effort, fast);
            engine.readiness.check_coalesced(key, ttl, || async {
                calls.fetch_add(1, Ordering::SeqCst);
                tokio::task::yield_now().await;
                Ok(42)
            })
        };

        engine.mark_ready(&kind, &byok, model, effort, false, 1);
        assert!(cached(false));
        assert!(!cached(true));
        let (first, second) = tokio::join!(biased; probe(true), probe(true));
        assert_eq!(first, Ok((42, false)));
        assert_eq!(second, Ok((42, true)));
        assert_eq!(calls.load(Ordering::SeqCst), 1);
        assert!(cached(false) && cached(true));

        engine.invalidate_readiness(&kind);
        let (standard, fast) = tokio::join!(probe(false), probe(true));
        assert_eq!(standard, Ok((42, false)));
        assert_eq!(fast, Ok((42, false)));
        assert_eq!(calls.load(Ordering::SeqCst), 3);
        assert_eq!(
            engine.readiness_key(&ProviderKind::Claude, &byok, model, effort, false),
            engine.readiness_key(&ProviderKind::Claude, &byok, model, effort, true),
        );
    }

    #[test]
    fn exposes_cli_startup_labels_and_raii_notifications() {
        assert_eq!(
            ProviderEngine::cli_startup_label(&ProviderKind::Antigravity),
            Some("Starting agy acp…")
        );
        assert_eq!(
            ProviderEngine::cli_startup_label(&ProviderKind::Codex),
            Some("Starting Codex CLI…")
        );
        assert_eq!(
            ProviderEngine::cli_startup_label(&ProviderKind::Claude),
            Some("Starting Claude CLI…")
        );
        assert_eq!(ProviderEngine::cli_startup_label(&ProviderKind::OpenAiByok), None);

        let engine = ProviderEngine::new();
        let scoped = engine.for_account(Some(uuid::Uuid::new_v4()));
        let wakes = Arc::new(AtomicUsize::new(0));
        let wakes_cb = Arc::clone(&wakes);
        engine.set_startup_notify(move || {
            wakes_cb.fetch_add(1, Ordering::SeqCst);
        });
        assert_eq!(engine.startup_status(), None);
        {
            let g1 = scoped.begin_startup_status(ProviderKind::Antigravity, "Starting agy acp…");
            let g2 = scoped.begin_startup_status(ProviderKind::Codex, "Starting Codex CLI…");
            assert_eq!(
                engine.startup_status_for(&ProviderKind::Antigravity).as_deref(),
                Some("Starting agy acp…")
            );
            assert_eq!(
                engine.startup_status_for(&ProviderKind::Codex).as_deref(),
                Some("Starting Codex CLI…")
            );
            // Dropping g1 BEFORE g2 (out-of-order concurrent completion) must NEVER leak g1 back!
            drop(g1);
            assert_eq!(engine.startup_status_for(&ProviderKind::Antigravity), None);
            assert_eq!(
                engine.startup_status_for(&ProviderKind::Codex).as_deref(),
                Some("Starting Codex CLI…")
            );
            drop(g2);
        }
        assert_eq!(engine.startup_status(), None);
        assert_eq!(engine.startup_status_for(&ProviderKind::Antigravity), None);
        assert_eq!(engine.startup_status_for(&ProviderKind::Codex), None);
        assert_eq!(wakes.load(Ordering::SeqCst), 4);
    }
}

#[cfg(test)]
#[test]
fn isolation_separates_readiness_across_account_scopes() {
    let engine = ProviderEngine::new();
    let isolated = engine.clone().with_cli_isolation(true).for_account(None);
    let key = |e: &ProviderEngine, kind| {
        e.readiness_key(&kind, &ByokConfig::default(), "demo", ReasoningEffort::Low, false)
    };
    for kind in [ProviderKind::Codex, ProviderKind::Claude] {
        assert_ne!(key(&engine, kind.clone()), key(&isolated, kind));
    }
    assert_eq!(key(&engine, ProviderKind::Pi), key(&isolated, ProviderKind::Pi));
}
