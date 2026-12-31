use chrono::{DateTime, Utc};
use parking_lot::RwLock;
use serde::{Deserialize, Serialize};
use std::sync::Arc;
use tokio::sync::broadcast;
use uuid::Uuid;

/// Additive versioned schema counter for `RunTrace` (legacy V2/V3 JSON traces default to 1).
pub const TRACE_SCHEMA_VERSION: u32 = 2;
/// Hard per-run retention cap so long multi-hour sessions keep O(1) memory & fast flushes (#63).
pub const MAX_EVENTS_PER_RUN: usize = 600;
const MAX_ATTEMPTS_PER_RUN: usize = 200;
const MAX_IMAGE_TELEMETRY_PER_RUN: usize = 200;

fn default_schema_version() -> u32 {
    1
}

/// Stable FNV-1a 64-bit hash used to deduplicate and identify images within a run without storing pixels.
pub fn fnv1a_64(bytes: &[u8]) -> u64 {
    let mut hash: u64 = 0xcbf29ce484222325;
    for &b in bytes {
        hash ^= b as u64;
        hash = hash.wrapping_mul(0x100000001b3);
    }
    hash
}

/// Correlation IDs tying together speech, planning, action dispatch, and target generations (D4.0).
#[derive(Debug, Clone, Default, PartialEq, Eq, Serialize, Deserialize)]
pub struct CorrelationIds {
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub session_id: Option<u64>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub utterance_id: Option<u64>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub transcript_revision: Option<u64>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub intent_generation: Option<u64>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub task_id: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub plan_revision: Option<u64>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub action_id: Option<u64>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub target_generation: Option<u64>,
}

/// Provenance of any visual frame captured or sent to a model provider (D4.0).
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum ImageSourceKind {
    ExplicitScreenshot,
    AutoVisualVerify,
    AutoCanvasFrame,
    MissingVisualCheck,
    DirtyCrop,
    LensCrop,
    Snippet,
}

/// Detailed accounting for every image captured or handed to a provider — never stores raw pixels.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct ImageTelemetry {
    pub source: ImageSourceKind,
    pub step: usize,
    pub width: u32,
    pub height: u32,
    pub encoded_bytes: u64,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub request_bytes: Option<u64>,
    pub hash_fnv64: u64,
    pub encode_ms: u64,
    pub provider_delivered: bool,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub monotonic_ms: Option<u64>,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Default, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum AttemptOutcome {
    #[default]
    InProgress,
    Completed,
    Cancelled,
    TimedOut,
    Blocked,
    Failed,
    Unknown,
    Incomplete,
}

/// Separate per-utterance / per-attempt critical-path timing span (D4.0).
/// Every setter preserves the earliest monotonic timestamp (`record_earliest`) so retries or
/// later steps never overwrite the true first dispatch or observation.
#[derive(Debug, Clone, Default, PartialEq, Eq, Serialize, Deserialize)]
pub struct AttemptSpan {
    pub attempt_id: u64,
    #[serde(default)]
    pub correlation: CorrelationIds,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub audio_cue_ms: Option<u64>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub last_voiced_ms: Option<u64>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub decoder_start_ms: Option<u64>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub decoder_end_ms: Option<u64>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub partial_emitted_ms: Option<u64>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub usable_intent_ms: Option<u64>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub final_received_ms: Option<u64>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub readiness_cached: Option<bool>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub readiness_ms: Option<u64>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub planner_request_ms: Option<u64>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub thinking_ms: Option<u64>,
    #[serde(default)]
    pub thinking_chars: usize,
    #[serde(default)]
    pub thinking_stall: bool,
    #[serde(default)]
    pub speculative_prefetches: usize,
    #[serde(default)]
    pub local_reflex_used: bool,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub first_token_ms: Option<u64>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub first_complete_action_ms: Option<u64>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub gate_decision_ms: Option<u64>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub native_input_ms: Option<u64>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub first_effect_ms: Option<u64>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub verified_ms: Option<u64>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub completed_ms: Option<u64>,
    #[serde(default)]
    pub outcome: AttemptOutcome,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub note: Option<String>,
}

impl AttemptSpan {
    pub fn record_earliest(slot: &mut Option<u64>, ms: u64) {
        match slot {
            Some(prev) => *prev = (*prev).min(ms),
            None => *slot = Some(ms),
        }
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Default, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum VerificationState {
    #[default]
    Executed,
    Checking,
    Verified,
    Blocked,
    Uncertain,
}

impl VerificationState {
    pub fn label(&self) -> &'static str {
        match self {
            Self::Executed => "executed",
            Self::Checking => "checking",
            Self::Verified => "verified",
            Self::Blocked => "blocked",
            Self::Uncertain => "uncertain",
        }
    }
}

/// Structured milestone latencies and execution counters tracked on every run and Arena replay.
#[derive(Debug, Clone, Default, PartialEq, Eq, Serialize, Deserialize)]
pub struct RunMetrics {
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub speech_onset_ms: Option<u64>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub first_intent_ms: Option<u64>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub final_transcript_ms: Option<u64>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub readiness_ms: Option<u64>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub first_output_ms: Option<u64>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub first_valid_command_ms: Option<u64>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub first_dispatch_ms: Option<u64>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub first_effect_ms: Option<u64>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub execution_ms: Option<u64>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub verification_ms: Option<u64>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub cancel_ack_ms: Option<u64>,
    #[serde(default)]
    pub model_calls: usize,
    #[serde(default)]
    pub local_actions: usize,
    #[serde(default)]
    pub streamed_actions: usize,
    #[serde(default)]
    pub screenshot_bytes: u64,
    /// Actual number of images delivered to a model provider (including auto verify/canvas/SoM/Lens frames).
    #[serde(default)]
    pub provider_images_count: usize,
    /// Encoded base64 bytes of all images actually handed to a model provider.
    #[serde(default)]
    pub provider_image_bytes: u64,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub readiness_cached: Option<bool>,
    #[serde(default)]
    pub full_uia_count: usize,
    #[serde(default)]
    pub targeted_uia_count: usize,
    #[serde(default)]
    pub local_cv_checks: usize,
    #[serde(default)]
    pub queue_depth_max: usize,
    #[serde(default)]
    pub dropped_audio_frames: usize,
    #[serde(default)]
    pub observation_wait_ms: u64,
    #[serde(default)]
    pub stale_rejected: usize,
    #[serde(default)]
    pub duplicate_rejected: usize,
    #[serde(default)]
    pub started_before_speech_end: bool,
    #[serde(default)]
    pub verification_state: VerificationState,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub image_telemetry: Vec<ImageTelemetry>,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub attempts: Vec<AttemptSpan>,
}

impl RunMetrics {
    pub fn record_earliest_dispatch(&mut self, ms: u64) {
        AttemptSpan::record_earliest(&mut self.first_dispatch_ms, ms);
    }

    pub fn record_earliest_effect(&mut self, ms: u64) {
        AttemptSpan::record_earliest(&mut self.first_effect_ms, ms);
    }

    /// Count frames in assembled provider requests, never just a local capture.
    /// This metric is not a transport or server acknowledgment.
    pub fn mark_image_requested(&mut self, hash: u64) {
        if let Some(image) = self.image_telemetry.iter_mut().rev()
            .find(|i| i.hash_fnv64 == hash && !i.provider_delivered)
        {
            image.provider_delivered = true;
            image.request_bytes = Some(image.encoded_bytes);
            self.provider_images_count += 1;
            self.provider_image_bytes = self.provider_image_bytes.saturating_add(image.encoded_bytes);
        }
    }

    pub fn record_image(&mut self, entry: ImageTelemetry) {
        self.screenshot_bytes = self.screenshot_bytes.saturating_add(entry.encoded_bytes);
        if entry.provider_delivered {
            self.provider_images_count += 1;
            self.provider_image_bytes = self
                .provider_image_bytes
                .saturating_add(entry.request_bytes.unwrap_or(entry.encoded_bytes));
        }
        self.image_telemetry.push(entry);
    }

    pub fn has_any_timing(&self) -> bool {
        self.readiness_ms.is_some()
            || self.first_dispatch_ms.is_some()
            || self.first_effect_ms.is_some()
            || self.execution_ms.is_some()
            || self.verification_ms.is_some()
            || self.cancel_ack_ms.is_some()
            || self.model_calls > 0
            || self.local_actions > 0
            || self.streamed_actions > 0
            || self.provider_images_count > 0
    }
}

/// Summary percentiles computed across repeated Dive Arena benchmark trials.
#[derive(Debug, Clone, Copy, Default, PartialEq, Eq, Serialize, Deserialize)]
pub struct LatencyStats {
    pub count: usize,
    pub min_ms: u64,
    pub p50_ms: u64,
    pub p95_ms: u64,
    pub max_ms: u64,
}

impl LatencyStats {
    pub fn from_samples(samples: &[u64]) -> Option<Self> {
        if samples.is_empty() {
            return None;
        }
        let mut sorted = samples.to_vec();
        sorted.sort_unstable();
        let n = sorted.len();
        let at_pct = |num: usize, den: usize| -> u64 {
            let idx = ((n * num).div_ceil(den)).saturating_sub(1).min(n - 1);
            sorted[idx]
        };
        Some(Self {
            count: n,
            min_ms: sorted[0],
            p50_ms: at_pct(50, 100),
            p95_ms: at_pct(95, 100),
            max_ms: sorted[n - 1],
        })
    }
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum TraceEventKind {
    RunStarted,
    ContextHandoff,
    ReadinessCheck,
    LocalDecision,
    UserUtterance,
    WordSteer,
    DomChangeSteer,
    DomSnapshot,
    ModelThought,
    StreamAction,
    ToolCall,
    ToolResult,
    Verification,
    LensSelection,
    StatusUpdate,
    Error,
    RunCompleted,
    RunCancelled,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct TraceEvent {
    pub id: String,
    pub step: usize,
    pub kind: TraceEventKind,
    pub title: String,
    pub content: String,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub tool_name: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub tool_args: Option<serde_json::Value>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub duration_ms: Option<u64>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub monotonic_ms: Option<u64>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub correlation: Option<CorrelationIds>,
    pub timestamp: DateTime<Utc>,
}

impl TraceEvent {
    pub fn new(step: usize, kind: TraceEventKind, title: impl Into<String>, content: impl Into<String>) -> Self {
        Self {
            id: Uuid::new_v4().to_string(),
            step,
            kind,
            title: title.into(),
            content: content.into(),
            tool_name: None,
            tool_args: None,
            duration_ms: None,
            monotonic_ms: None,
            correlation: None,
            timestamp: Utc::now(),
        }
    }

    pub fn with_duration(mut self, ms: u64) -> Self {
        self.duration_ms = Some(ms);
        self
    }

    pub fn with_monotonic_ms(mut self, ms: u64) -> Self {
        self.monotonic_ms = Some(ms);
        self
    }

    pub fn with_correlation(mut self, corr: CorrelationIds) -> Self {
        self.correlation = Some(corr);
        self
    }

    pub fn with_tool(mut self, name: impl Into<String>, args: serde_json::Value) -> Self {
        self.tool_name = Some(name.into());
        self.tool_args = Some(args);
        self
    }

    pub fn to_markdown(&self) -> String {
        let mut out = format!(
            "### [Step {}] {} ({:?})\n- Time: `{}`\n",
            self.step,
            self.title,
            self.kind,
            self.timestamp.format("%H:%M:%S%.3f")
        );
        if let Some(ms) = self.duration_ms {
            out.push_str(&format!("- Duration: `{} ms`\n", ms));
        }
        if let Some(tool) = &self.tool_name {
            out.push_str(&format!("- Tool: `{}`\n", tool));
        }
        if let Some(args) = &self.tool_args {
            out.push_str(&format!(
                "```json\n{}\n```\n",
                serde_json::to_string_pretty(args).unwrap_or_default()
            ));
        }
        if !self.content.trim().is_empty() {
            out.push_str(&format!("\n{}\n", self.content.trim()));
        }
        out
    }
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct RunTrace {
    #[serde(default = "default_schema_version")]
    pub schema_version: u32,
    pub run_id: String,
    pub goal: String,
    pub provider: String,
    pub model: String,
    pub reasoning_effort: String,
    pub started_at: DateTime<Utc>,
    pub finished_at: Option<DateTime<Utc>>,
    pub total_ms: Option<u64>,
    pub success: Option<bool>,
    pub summary: Option<String>,
    #[serde(default)]
    pub metrics: RunMetrics,
    #[serde(default)]
    pub dropped_events: usize,
    pub events: Vec<TraceEvent>,
}

impl RunTrace {
    pub fn new(
        goal: impl Into<String>,
        provider: impl Into<String>,
        model: impl Into<String>,
        reasoning_effort: impl Into<String>,
    ) -> Self {
        Self {
            schema_version: TRACE_SCHEMA_VERSION,
            run_id: Uuid::new_v4().to_string(),
            goal: goal.into(),
            provider: provider.into(),
            model: model.into(),
            reasoning_effort: reasoning_effort.into(),
            started_at: Utc::now(),
            finished_at: None,
            total_ms: None,
            success: None,
            summary: None,
            metrics: RunMetrics::default(),
            dropped_events: 0,
            events: Vec::new(),
        }
    }

    pub fn header_markdown(&self) -> String {
        let mut out = format!(
            "# GLIDE Run Trace\n\n- **Run ID**: `{}`\n- **Goal**: {}\n- **Model**: `{} / {} ({})`\n- **Started**: `{}`\n",
            self.run_id,
            self.goal,
            self.provider,
            self.model,
            self.reasoning_effort,
            self.started_at.to_rfc3339()
        );
        if let Some(ms) = self.total_ms {
            out.push_str(&format!("- **Total Duration**: `{} ms`\n", ms));
        }
        if let Some(ok) = self.success {
            out.push_str(&format!("- **Outcome**: {}\n", if ok { "SUCCESS" } else { "FAILED" }));
        }
        if let Some(summary) = &self.summary {
            out.push_str(&format!("- **Summary**: {}\n", summary));
        }
        if self.dropped_events > 0 {
            out.push_str(&format!("- **Compacted Older Events**: `{}`\n", self.dropped_events));
        }
        if self.metrics.has_any_timing() {
            let m = &self.metrics;
            let mut parts = Vec::new();
            if let Some(v) = m.readiness_ms { parts.push(format!("readiness={}ms", v)); }
            if let Some(v) = m.first_output_ms { parts.push(format!("first_output={}ms", v)); }
            if let Some(v) = m.first_valid_command_ms { parts.push(format!("first_cmd={}ms", v)); }
            if let Some(v) = m.first_dispatch_ms { parts.push(format!("first_dispatch={}ms", v)); }
            if let Some(v) = m.first_effect_ms { parts.push(format!("first_effect={}ms", v)); }
            if let Some(v) = m.execution_ms { parts.push(format!("exec={}ms", v)); }
            if let Some(v) = m.verification_ms { parts.push(format!("verify={}ms", v)); }
            if let Some(v) = m.cancel_ack_ms { parts.push(format!("cancel_ack={}ms", v)); }
            parts.push(format!("calls={}", m.model_calls));
            if m.local_actions > 0 { parts.push(format!("local={}", m.local_actions)); }
            if m.streamed_actions > 0 { parts.push(format!("streamed={}", m.streamed_actions)); }
            if m.provider_images_count > 0 {
                parts.push(format!("provider_imgs={}({}B)", m.provider_images_count, m.provider_image_bytes));
            } else if m.screenshot_bytes > 0 {
                parts.push(format!("screenshots={}B", m.screenshot_bytes));
            }
            if m.full_uia_count > 0 || m.targeted_uia_count > 0 {
                parts.push(format!("uia={}/{}", m.full_uia_count, m.targeted_uia_count));
            }
            if m.local_cv_checks > 0 { parts.push(format!("cv={}", m.local_cv_checks)); }
            if m.started_before_speech_end { parts.push("pre_speech_end=true".into()); }
            parts.push(format!("state={}", m.verification_state.label()));
            out.push_str(&format!("- **Metrics**: `{}`\n", parts.join(" | ")));
        }
        out.push_str("\n---\n\n");
        out
    }

    pub fn to_markdown(&self) -> String {
        let mut out = self.header_markdown();
        for ev in &self.events {
            out.push_str(&ev.to_markdown());
            out.push('\n');
        }
        out
    }

    pub fn to_json_pretty(&self) -> String {
        serde_json::to_string_pretty(self).unwrap_or_else(|_| "{}".to_string())
    }
}

#[derive(Clone)]
pub struct TraceStore {
    inner: Arc<RwLock<Vec<RunTrace>>>,
    tx: broadcast::Sender<(String, TraceEvent)>,
}

impl Default for TraceStore {
    fn default() -> Self {
        Self::new()
    }
}

impl TraceStore {
    pub fn new() -> Self {
        let (tx, _) = broadcast::channel(512);
        Self {
            inner: Arc::new(RwLock::new(Vec::new())),
            tx,
        }
    }

    pub fn subscribe(&self) -> broadcast::Receiver<(String, TraceEvent)> {
        self.tx.subscribe()
    }

    pub fn start_run(&self, trace: RunTrace) -> String {
        let id = trace.run_id.clone();
        let mut guard = self.inner.write();
        guard.push(trace);
        if guard.len() > 50 {
            let drain = guard.len() - 50;
            guard.drain(0..drain);
        }
        id
    }

    /// Resume the active continuous session trace (even after Stop/Cancel or model switches),
    /// accumulating active work time while keeping all prior steps in one single conversation.
    pub fn resume(&self, id: &str, goal: &str) -> Option<usize> {
        let mut guard = self.inner.write();
        let run = guard.last_mut().filter(|r| r.run_id == id)?;
        run.finished_at = None;
        run.success = None;
        run.summary = None;
        run.goal = goal.to_owned();
        Some(run.events.last().map_or(0, |e| e.step + 1))
    }

    pub fn update_model_info(&self, id: &str, provider: &str, model: &str, effort: &str) {
        let mut guard = self.inner.write();
        if let Some(run) = guard.iter_mut().rev().find(|r| r.run_id == id) {
            run.provider = provider.to_string();
            run.model = model.to_string();
            run.reasoning_effort = effort.to_string();
        }
    }

    pub fn push_event(&self, run_id: &str, event: TraceEvent) {
        let header_if_new: Option<String> = {
            let mut guard = self.inner.write();
            if let Some(run) = guard.iter_mut().rev().find(|r| r.run_id == run_id) {
                let is_first = run.events.is_empty() && run.dropped_events == 0;
                run.events.push(event.clone());
                if run.events.len() > MAX_EVENTS_PER_RUN {
                    let overflow = run.events.len() - MAX_EVENTS_PER_RUN;
                    run.events.drain(0..overflow);
                    run.dropped_events += overflow;
                }
                if is_first {
                    Some(run.header_markdown())
                } else {
                    None
                }
            } else {
                None
            }
        };
        // Broadcast and flush strictly OUTSIDE `inner.write()` using O(1) append-only writes (#63)!
        let _ = self.tx.send((run_id.to_string(), event.clone()));
        #[cfg(not(test))]
        {
            if let Some(header) = header_if_new {
                let chunk = format!("{header}{}\n", event.to_markdown());
                Self::write_latest_trace(&chunk);
            } else {
                let chunk = format!("{}\n", event.to_markdown());
                Self::append_latest_trace(&chunk);
            }
        }
        #[cfg(test)]
        let _ = header_if_new;
    }

    #[cfg(not(test))]
    fn latest_trace_path() -> std::path::PathBuf {
        let log_dir = crate::AppConfig::config_path()
            .parent()
            .map(|p| p.join("logs"))
            .unwrap_or_else(|| std::env::temp_dir().join("glide-logs"));
        let _ = std::fs::create_dir_all(&log_dir);
        log_dir.join("latest-trace.md")
    }

    #[cfg(not(test))]
    fn write_latest_trace(md: &str) {
        let _ = std::fs::write(Self::latest_trace_path(), md);
    }

    #[cfg(not(test))]
    fn append_latest_trace(chunk: &str) {
        use std::io::Write;
        if let Ok(mut f) = std::fs::OpenOptions::new()
            .create(true)
            .append(true)
            .open(Self::latest_trace_path())
        {
            let _ = f.write_all(chunk.as_bytes());
        }
    }

    pub fn update_goal(&self, run_id: &str, goal: impl Into<String>) {
        let mut guard = self.inner.write();
        if let Some(run) = guard.iter_mut().rev().find(|r| r.run_id == run_id) {
            run.goal = goal.into();
        }
    }

    pub fn update_metrics(&self, run_id: &str, update: impl FnOnce(&mut RunMetrics)) {
        let mut guard = self.inner.write();
        if let Some(run) = guard.iter_mut().rev().find(|r| r.run_id == run_id) {
            update(&mut run.metrics);
        }
    }

    pub fn start_attempt(&self, run_id: &str, correlation: CorrelationIds) -> u64 {
        let mut guard = self.inner.write();
        let Some(run) = guard.iter_mut().rev().find(|r| r.run_id == run_id) else {
            return 0;
        };
        let next_id = run.metrics.attempts.last().map_or(1, |a| a.attempt_id + 1);
        run.metrics.attempts.push(AttemptSpan {
            attempt_id: next_id,
            correlation,
            outcome: AttemptOutcome::InProgress,
            ..Default::default()
        });
        if run.metrics.attempts.len() > MAX_ATTEMPTS_PER_RUN {
            let drop_n = run.metrics.attempts.len() - MAX_ATTEMPTS_PER_RUN;
            run.metrics.attempts.drain(0..drop_n);
        }
        next_id
    }

    pub fn update_attempt(
        &self,
        run_id: &str,
        attempt_id: u64,
        update: impl FnOnce(&mut AttemptSpan),
    ) {
        let mut guard = self.inner.write();
        if let Some(run) = guard.iter_mut().rev().find(|r| r.run_id == run_id) {
            if let Some(span) = run
                .metrics
                .attempts
                .iter_mut()
                .rev()
                .find(|a| a.attempt_id == attempt_id)
            {
                update(span);
            }
        }
    }

    pub fn finish_attempt(
        &self,
        run_id: &str,
        attempt_id: u64,
        outcome: AttemptOutcome,
        completed_ms: u64,
        note: Option<String>,
    ) {
        self.update_attempt(run_id, attempt_id, |span| {
            if span.outcome == AttemptOutcome::InProgress {
                span.outcome = outcome;
                span.completed_ms = Some(completed_ms);
                if note.is_some() {
                    span.note = note;
                }
            }
        });
    }

    /// Marks any still-open attempt spans as `Incomplete` or `Cancelled` when a run stops early,
    /// guaranteeing every started attempt terminates explicitly (D4.0).
    pub fn close_open_attempts(&self, run_id: &str, outcome: AttemptOutcome, completed_ms: u64, note: &str) {
        let mut guard = self.inner.write();
        if let Some(run) = guard.iter_mut().rev().find(|r| r.run_id == run_id) {
            for span in &mut run.metrics.attempts {
                if span.outcome == AttemptOutcome::InProgress {
                    span.outcome = outcome;
                    span.completed_ms = Some(completed_ms);
                    if span.note.is_none() && !note.is_empty() {
                        span.note = Some(note.to_string());
                    }
                }
            }
        }
    }

    pub fn record_image_telemetry(&self, run_id: &str, entry: ImageTelemetry) {
        self.update_metrics(run_id, |m| {
            m.record_image(entry);
            if m.image_telemetry.len() > MAX_IMAGE_TELEMETRY_PER_RUN {
                let drop_n = m.image_telemetry.len() - MAX_IMAGE_TELEMETRY_PER_RUN;
                m.image_telemetry.drain(0..drop_n);
            }
        });
    }

    pub fn finish_run(&self, run_id: &str, success: bool, summary: impl Into<String>) {
        // Snapshot the run under the write lock and render markdown strictly OUTSIDE the lock (#63)!
        let snapshot = {
            let mut guard = self.inner.write();
            if let Some(run) = guard.iter_mut().rev().find(|r| r.run_id == run_id) {
                let now = Utc::now();
                run.finished_at = Some(now);
                let start = run.events.iter().rev().find(|e| e.kind == TraceEventKind::RunStarted)
                    .map_or(run.started_at, |e| e.timestamp);
                run.total_ms = Some(run.total_ms.unwrap_or(0) + (now - start).num_milliseconds().max(0) as u64);
                run.success = Some(success);
                run.summary = Some(summary.into());
                Some(run.clone())
            } else {
                None
            }
        };
        #[cfg(not(test))]
        if let Some(run) = snapshot {
            let md = run.to_markdown();
            Self::write_latest_trace(&md);
        }
        #[cfg(test)]
        let _ = snapshot;
    }

    pub fn runs(&self) -> Vec<RunTrace> {
        self.inner.read().clone()
    }

    pub fn latest_run(&self) -> Option<RunTrace> {
        self.inner.read().last().cloned()
    }

    pub fn get_run(&self, run_id: &str) -> Option<RunTrace> {
        self.inner.read().iter().rev().find(|r| r.run_id == run_id).cloned()
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn four_phrases_share_one_trace_and_keep_their_steps() {
        let store = TraceStore::new();
        let id = store.start_run(RunTrace::new("open", "test", "model", "low"));
        for i in 0..4 {
            if i > 0 { assert_eq!(store.resume(&id, "next"), Some(i)); }
            store.push_event(&id, TraceEvent::new(i, TraceEventKind::RunStarted, "Command", ""));
            store.finish_run(&id, true, "done");
        }
        assert_eq!(store.runs().len(), 1);
        assert_eq!(store.latest_run().unwrap().events.len(), 4);
        store.start_run(RunTrace::new("new", "test", "model", "low"));
        assert!(store.resume(&id, "old").is_none());
    }

    #[test]
    fn trace_store_records_and_exports_markdown_and_json() {
        let store = TraceStore::new();
        let run_id = store.start_run(RunTrace::new(
            "Open YouTube and go to MrBeast",
            "antigravity",
            "gemini-helium-low",
            "low",
        ));
        store.push_event(
            &run_id,
            TraceEvent::new(1, TraceEventKind::ToolCall, "open_url", "Opening YouTube")
                .with_tool("open_url", serde_json::json!({"url": "https://www.youtube.com/@MrBeast/videos"}))
                .with_duration(42),
        );
        store.finish_run(&run_id, true, "Navigated to MrBeast videos");

        let run = store.get_run(&run_id).expect("run should exist");
        assert_eq!(run.events.len(), 1);
        assert_eq!(run.success, Some(true));
        let md = run.to_markdown();
        assert!(md.contains("Open YouTube and go to MrBeast"));
        assert!(md.contains("open_url"));
        assert!(md.contains("42 ms"));
        let json = run.to_json_pretty();
        assert!(json.contains("gemini-helium-low"));
    }

    #[test]
    fn metrics_and_percentile_stats_export_cleanly() {
        let store = TraceStore::new();
        let run_id = store.start_run(RunTrace::new("Open YouTube", "antigravity", "gemini-helium", "low"));
        store.update_metrics(&run_id, |m| {
            m.readiness_ms = Some(12);
            m.first_dispatch_ms = Some(64);
            m.execution_ms = Some(70);
            m.verification_ms = Some(28);
            m.local_actions = 1;
            m.started_before_speech_end = true;
            m.verification_state = VerificationState::Verified;
        });
        let run = store.get_run(&run_id).unwrap();
        let md = run.to_markdown();
        assert!(md.contains("readiness=12ms"));
        assert!(md.contains("first_dispatch=64ms"));
        assert!(md.contains("verify=28ms"));
        assert!(md.contains("pre_speech_end=true"));
        assert!(md.contains("state=verified"));

        let stats = LatencyStats::from_samples(&[90, 10, 40, 20, 50, 30, 80, 60, 70, 100]).unwrap();
        assert_eq!(stats.count, 10);
        assert_eq!(stats.min_ms, 10);
        assert_eq!(stats.p50_ms, 50);
        assert_eq!(stats.p95_ms, 100);
        assert_eq!(stats.max_ms, 100);
        assert!(LatencyStats::from_samples(&[]).is_none());
    }

    #[test]
    fn d40_spans_preserve_earliest_timestamps_count_all_images_and_read_legacy_json() {
        let store = TraceStore::new();
        let run_id = store.start_run(RunTrace::new("Scroll list", "antigravity", "gemini-helium", "low"));
        let a1 = store.start_attempt(
            &run_id,
            CorrelationIds {
                session_id: Some(1),
                utterance_id: Some(2),
                transcript_revision: Some(3),
                intent_generation: Some(1),
                ..Default::default()
            },
        );
        store.update_attempt(&run_id, a1, |s| {
            AttemptSpan::record_earliest(&mut s.native_input_ms, 140);
            AttemptSpan::record_earliest(&mut s.native_input_ms, 520);
            AttemptSpan::record_earliest(&mut s.first_effect_ms, 210);
            AttemptSpan::record_earliest(&mut s.first_effect_ms, 880);
        });
        store.record_image_telemetry(
            &run_id,
            ImageTelemetry {
                source: ImageSourceKind::AutoVisualVerify,
                step: 2,
                width: 640,
                height: 360,
                encoded_bytes: 14_000,
                request_bytes: Some(14_200),
                hash_fnv64: fnv1a_64(b"frame-a"),
                encode_ms: 19,
                provider_delivered: true,
                monotonic_ms: Some(250),
            },
        );
        // Stop while attempt is still in flight -> closes explicitly as Incomplete/Cancelled.
        store.close_open_attempts(&run_id, AttemptOutcome::Cancelled, 300, "stopped mid-action");

        let run = store.get_run(&run_id).unwrap();
        assert_eq!(run.schema_version, TRACE_SCHEMA_VERSION);
        assert_eq!(run.metrics.provider_images_count, 1);
        assert_eq!(run.metrics.provider_image_bytes, 14_200);
        assert_eq!(run.metrics.attempts.len(), 1);
        assert_eq!(run.metrics.attempts[0].native_input_ms, Some(140));
        assert_eq!(run.metrics.attempts[0].first_effect_ms, Some(210));
        assert_eq!(run.metrics.attempts[0].outcome, AttemptOutcome::Cancelled);

        // Legacy V3 JSON without schema_version or D4.0 fields must still deserialize cleanly!
        let legacy_json = r#"{
            "run_id": "legacy-1",
            "goal": "Open YouTube",
            "provider": "antigravity",
            "model": "gemini-helium",
            "reasoning_effort": "low",
            "started_at": "2026-12-28T00:00:00Z",
            "finished_at": null,
            "total_ms": null,
            "success": null,
            "summary": null,
            "metrics": {"model_calls": 1},
            "events": []
        }"#;
        let parsed: RunTrace = serde_json::from_str(legacy_json).expect("legacy trace must parse");
        assert_eq!(parsed.schema_version, 1);
        assert_eq!(parsed.metrics.model_calls, 1);
        assert_eq!(parsed.metrics.provider_images_count, 0);
    }
}

#[test]
fn discarded_frames_do_not_count_as_requested() {
    let mut m = RunMetrics::default();
    let frame = ImageTelemetry {source: ImageSourceKind::ExplicitScreenshot, step:1,
        width:20,height:20, encoded_bytes:1234,request_bytes:None,hash_fnv64:17,
        encode_ms:5,provider_delivered:false,monotonic_ms:None};
    m.record_image(frame.clone());
    m.record_image(frame);
    assert_eq!(m.provider_images_count, 0);
    m.mark_image_requested(17);
    assert_eq!((m.provider_images_count,m.provider_image_bytes), (1,1234));
    assert!(!m.image_telemetry[0].provider_delivered);
    assert!(m.image_telemetry[1].provider_delivered);
}

#[test]
fn trace_store_caps_events_and_renders_linearly_for_1k_tool_results() {
    let store = TraceStore::new();
    let id = store.start_run(RunTrace::new("Stress test", "codex", "gpt-6-luna", "low"));
    let mut appended_bytes = 0usize;
    for i in 0..1000usize {
        let ev = TraceEvent::new(i, TraceEventKind::ToolResult, format!("Step {i}"), "ok")
            .with_tool("click", serde_json::json!({"id": format!("e{i}")}))
            .with_duration(12);
        appended_bytes += ev.to_markdown().len();
        store.push_event(&id, ev);
    }
    let run = store.get_run(&id).unwrap();
    assert_eq!(run.events.len(), MAX_EVENTS_PER_RUN);
    assert_eq!(run.dropped_events, 1000 - MAX_EVENTS_PER_RUN);
    // Append-only chunk bytes grow linearly O(N), never O(N^2)!
    assert!(appended_bytes < 512 * 1024, "unexpectedly huge linear trace: {appended_bytes}");
    assert!(run.to_markdown().contains("Compacted Older Events"));
}

/// Optional, turn-scoped observer. Never carries prompts, tool arguments or credentials.
pub enum VoiceStage {
    SpeechFinal(Option<u64>, Option<u64>),
    Blocked(&'static str),
    ScreenCapture(std::time::Duration),
    Uia(std::time::Duration),
    Reflex(std::time::Duration),
    Vision(std::time::Duration),
    ProviderReady(std::time::Duration),
    Verification(std::time::Duration),
    Request(bool),
    Delta,
    Dispatch,
    Execution(std::time::Duration),
}

tokio::task_local! {
    pub static VOICE_STAGE: Arc<dyn Fn(VoiceStage) + Send + Sync>;
}

pub fn voice_stage(stage: VoiceStage) {
    let _ = VOICE_STAGE.try_with(|record| record(stage));
}
