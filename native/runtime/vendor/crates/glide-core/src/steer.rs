use crate::AppCommand;
use chrono::{DateTime, Utc};
use serde::{Deserialize, Serialize};
use std::sync::atomic::{AtomicBool, AtomicU64, Ordering};
use std::sync::Arc;
use tokio::sync::{broadcast, Notify};

/// Formal priority ordering so Stop and voice corrections NEVER wait behind screenshots or compaction.
#[derive(Debug, Clone, Copy, PartialEq, Eq, PartialOrd, Ord, Hash, Serialize, Deserialize)]
#[repr(u8)]
pub enum ControlPriority {
    EmergencyStop = 0,
    CorrectionOrHold = 1,
    DesktopExecution = 2,
    UiaUpdate = 3,
    VisualCapture = 4,
    BackgroundVerify = 5,
    MemoryCompaction = 6,
}

/// Adaptive speech/steering intent classification from DIVE2.md.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Default, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum SteerSignal {
    #[default]
    Speech,
    Stop,
    Hold,
    PrepareSession,
    DirectLocal,
    AppendDependency,
    ParallelPrep,
    /// Explicit end-of-utterance notification emitted even when final text equals the last partial.
    UtteranceEnd,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum SteerSource {
    VoicePartial,
    VoiceFinal,
    TextPartial,
    TextFinal,
    DomChange,
    SystemRecovery,
}

fn default_true_bool() -> bool {
    true
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct SteerEvent {
    pub source: SteerSource,
    /// Physical user pointer and window when this request arrived. Never serialize to traces.
    #[serde(skip)]
    pub pointer: Option<(i32, i32, isize)>,
    #[serde(default)]
    pub session: Option<u64>,
    /// A mic session can contain several independent utterances.
    #[serde(default)]
    pub utterance: Option<u64>,
    /// Monotonic revision counter within an utterance (replaces only `provisional_tail`).
    #[serde(default)]
    pub revision: u64,
    /// Separate monotonic generation that advances ONLY when existing work becomes invalid
    /// (target replacement, cancellation, or reversal). Simple additive extensions retain it.
    #[serde(default)]
    pub intent_generation: u64,
    /// Queue boundary for Stop, independent of plan revisions within a task.
    #[serde(skip)]
    pub queued_epoch: Option<u64>,
    #[serde(skip)]
    pub stt_final_ms: Option<u64>,
    #[serde(skip)]
    pub speech_endpoint_ms: Option<u64>,
    /// Whether this event's transcript text changed relative to the previous emitted event
    /// in the same utterance (false on unchanged final end-of-utterance confirmations).
    #[serde(default = "default_true_bool")]
    pub text_changed: bool,
    /// Full cumulative user utterance (for voice/text) or concise DOM diff summary
    pub text: String,
    /// Earlier finalized/committed clause prefix preserved intact across revisions.
    #[serde(default, skip_serializing_if = "String::is_empty")]
    pub stable_prefix: String,
    /// Active provisional tail that ASR revisions may update without duplicating clauses.
    #[serde(default, skip_serializing_if = "String::is_empty")]
    pub provisional_tail: String,
    /// Original unnormalized ASR transcript before optional contextual speech correction.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub raw_transcript: Option<String>,
    /// Incremental words newly added since last steer (if any)
    pub delta: Option<String>,
    pub word_count: usize,
    pub is_final: bool,
    #[serde(default)]
    pub signal: SteerSignal,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub speech_onset_ms: Option<u64>,
    /// Monotonic 16 kHz PCM sample offset from session start when this event was emitted.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub audio_sample_offset: Option<u64>,
    /// Monotonic timestamp (ms since session start) of the last voiced audio frame in this utterance.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub last_voiced_ms: Option<u64>,
    pub timestamp: DateTime<Utc>,
}

impl SteerEvent {
    pub fn voice_partial(full: impl Into<String>, delta: impl Into<String>, words: usize) -> Self {
        let text = full.into();
        let provisional_tail = text.clone();
        Self {
            pointer: None,
            session: None,
            utterance: None,
            revision: 1,
            intent_generation: 0,
            queued_epoch: None,
            stt_final_ms: None,
            speech_endpoint_ms: None,
            text_changed: true,
            source: SteerSource::VoicePartial,
            text,
            stable_prefix: String::new(),
            provisional_tail,
            raw_transcript: None,
            delta: Some(delta.into()),
            word_count: words,
            is_final: false,
            signal: SteerSignal::Speech,
            speech_onset_ms: None,
            audio_sample_offset: None,
            last_voiced_ms: None,
            timestamp: Utc::now(),
        }
    }

    pub fn voice_final(full: impl Into<String>, words: usize) -> Self {
        let text = full.into();
        let stable_prefix = text.clone();
        Self {
            pointer: None,
            session: None,
            utterance: None,
            revision: 1,
            intent_generation: 0,
            queued_epoch: None,
            stt_final_ms: None,
            speech_endpoint_ms: None,
            text_changed: true,
            source: SteerSource::VoiceFinal,
            text,
            stable_prefix,
            provisional_tail: String::new(),
            raw_transcript: None,
            delta: None,
            word_count: words,
            is_final: true,
            signal: SteerSignal::Speech,
            speech_onset_ms: None,
            audio_sample_offset: None,
            last_voiced_ms: None,
            timestamp: Utc::now(),
        }
    }

    /// Explicit end-of-utterance confirmation emitted even when final text equals the last partial.
    /// Marks `is_final = true` and `text_changed = false` so pending-speech states wake immediately
    /// without replaying or restarting already-running work.
    pub fn utterance_end(full: impl Into<String>, words: usize, revision: u64) -> Self {
        let text = full.into();
        let stable_prefix = text.clone();
        Self {
            pointer: None,
            session: None,
            utterance: None,
            revision,
            intent_generation: 0,
            queued_epoch: None,
            stt_final_ms: None,
            speech_endpoint_ms: None,
            text_changed: false,
            source: SteerSource::VoiceFinal,
            text,
            stable_prefix,
            provisional_tail: String::new(),
            raw_transcript: None,
            delta: None,
            word_count: words,
            is_final: true,
            signal: SteerSignal::UtteranceEnd,
            speech_onset_ms: None,
            audio_sample_offset: None,
            last_voiced_ms: None,
            timestamp: Utc::now(),
        }
    }

    pub fn text_partial(full: impl Into<String>, delta: impl Into<String>, words: usize) -> Self {
        let text = full.into();
        let provisional_tail = text.clone();
        Self {
            pointer: None,
            session: None,
            utterance: None,
            revision: 1,
            intent_generation: 0,
            queued_epoch: None,
            stt_final_ms: None,
            speech_endpoint_ms: None,
            text_changed: true,
            source: SteerSource::TextPartial,
            text,
            stable_prefix: String::new(),
            provisional_tail,
            raw_transcript: None,
            delta: Some(delta.into()),
            word_count: words,
            is_final: false,
            signal: SteerSignal::Speech,
            speech_onset_ms: None,
            audio_sample_offset: None,
            last_voiced_ms: None,
            timestamp: Utc::now(),
        }
    }

    pub fn text_final(full: impl Into<String>, words: usize) -> Self {
        let text = full.into();
        let stable_prefix = text.clone();
        Self {
            pointer: None,
            session: None,
            utterance: None,
            revision: 1,
            intent_generation: 0,
            queued_epoch: None,
            stt_final_ms: None,
            speech_endpoint_ms: None,
            text_changed: true,
            source: SteerSource::TextFinal,
            text,
            stable_prefix,
            provisional_tail: String::new(),
            raw_transcript: None,
            delta: None,
            word_count: words,
            is_final: true,
            signal: SteerSignal::Speech,
            speech_onset_ms: None,
            audio_sample_offset: None,
            last_voiced_ms: None,
            timestamp: Utc::now(),
        }
    }

    pub fn dom_change(diff: impl Into<String>) -> Self {
        let text = diff.into();
        let word_count = text.split_whitespace().count();
        Self {
            pointer: None,
            session: None,
            utterance: None,
            revision: 0,
            intent_generation: 0,
            queued_epoch: None,
            stt_final_ms: None,
            speech_endpoint_ms: None,
            text_changed: true,
            source: SteerSource::DomChange,
            text,
            stable_prefix: String::new(),
            provisional_tail: String::new(),
            raw_transcript: None,
            delta: None,
            word_count,
            is_final: false,
            signal: SteerSignal::Speech,
            speech_onset_ms: None,
            audio_sample_offset: None,
            last_voiced_ms: None,
            timestamp: Utc::now(),
        }
    }

    pub fn prepare_session(raw: impl Into<String>) -> Self {
        let raw_s = raw.into();
        let wc = raw_s.split_whitespace().count();
        Self {
            pointer: None,
            session: None,
            utterance: None,
            revision: 0,
            intent_generation: 0,
            queued_epoch: None,
            stt_final_ms: None,
            speech_endpoint_ms: None,
            text_changed: true,
            source: SteerSource::SystemRecovery,
            text: raw_s.clone(),
            stable_prefix: String::new(),
            provisional_tail: raw_s.clone(),
            raw_transcript: Some(raw_s),
            delta: None,
            word_count: wc,
            is_final: false,
            signal: SteerSignal::PrepareSession,
            speech_onset_ms: None,
            audio_sample_offset: None,
            last_voiced_ms: None,
            timestamp: Utc::now(),
        }
    }

    pub fn with_revision(mut self, revision: u64) -> Self {
        self.revision = revision;
        self
    }

    pub fn with_intent_generation(mut self, generation: u64) -> Self {
        self.intent_generation = generation;
        self
    }

    pub fn with_text_changed(mut self, changed: bool) -> Self {
        self.text_changed = changed;
        self
    }

    pub fn with_audio_sample_offset(mut self, offset: u64) -> Self {
        self.audio_sample_offset = Some(offset);
        self
    }

    pub fn with_last_voiced_ms(mut self, ms: u64) -> Self {
        self.last_voiced_ms = Some(ms);
        self
    }

    pub fn with_prefix_tail(
        mut self,
        stable_prefix: impl Into<String>,
        provisional_tail: impl Into<String>,
    ) -> Self {
        self.stable_prefix = stable_prefix.into();
        self.provisional_tail = provisional_tail.into();
        self
    }

    pub fn with_raw_transcript(mut self, raw: impl Into<String>) -> Self {
        self.raw_transcript = Some(raw.into());
        self
    }

    pub fn with_signal(mut self, signal: SteerSignal) -> Self {
        self.signal = signal;
        self
    }

    pub fn with_speech_onset_ms(mut self, onset_ms: u64) -> Self {
        self.speech_onset_ms = Some(onset_ms);
        self
    }

    /// Replaces only the provisional tail on an ASR correction while preserving any finalized prefix.
    pub fn apply_provisional_revision(&mut self, next_tail: &str, revision: u64, is_final: bool) {
        let tail = next_tail.trim();
        self.revision = revision.max(self.revision.saturating_add(1));
        self.is_final = is_final;
        if is_final {
            let merged = if self.stable_prefix.trim().is_empty() {
                tail.to_string()
            } else if tail.is_empty() {
                self.stable_prefix.trim().to_string()
            } else {
                format!("{} {}", self.stable_prefix.trim(), tail)
            };
            self.stable_prefix = merged.clone();
            self.provisional_tail.clear();
            self.text = merged;
        } else {
            self.provisional_tail = tail.to_string();
            self.text = if self.stable_prefix.trim().is_empty() {
                tail.to_string()
            } else if tail.is_empty() {
                self.stable_prefix.trim().to_string()
            } else {
                format!("{} {}", self.stable_prefix.trim(), tail)
            };
        }
        self.word_count = self.text.split_whitespace().count();
        self.timestamp = Utc::now();
    }

    pub fn priority(&self) -> ControlPriority {
        match self.signal {
            SteerSignal::Stop => ControlPriority::EmergencyStop,
            SteerSignal::Hold => ControlPriority::CorrectionOrHold,
            _ => match self.source {
                SteerSource::DomChange => ControlPriority::UiaUpdate,
                SteerSource::SystemRecovery => ControlPriority::CorrectionOrHold,
                _ => ControlPriority::CorrectionOrHold,
            },
        }
    }

    pub fn in_session(mut self, session: u64) -> Self {
        self.session = Some(session);
        self.utterance = Some(session);
        self
    }

    pub fn in_utterance(mut self, id: u64) -> Self {
        self.utterance = Some(id);
        self
    }

    pub fn extends(&self, earlier: &Self) -> bool {
        !earlier.is_final && self.utterance.is_some()
            && self.utterance == earlier.utterance && self.session == earlier.session
            && self.word_count > earlier.word_count
            && earlier.text.split_whitespace().zip(self.text.split_whitespace())
                .all(|(a, b)| a.eq_ignore_ascii_case(b))
    }

    pub fn is_user_intent(&self) -> bool {
        matches!(
            self.source,
            SteerSource::VoicePartial
                | SteerSource::VoiceFinal
                | SteerSource::TextPartial
                | SteerSource::TextFinal
        )
    }
}

/// A complete pointing question can consist entirely of words the recognizer
/// normally ignores individually ("what", "does", "this", "mean").
pub fn pointing_question(request: &str) -> bool {
    let normalized = request
        .to_ascii_lowercase()
        .replace('’', "'")
        .split(|c: char| !c.is_alphanumeric() && c != '\'')
        .filter(|s| !s.is_empty())
        .collect::<Vec<_>>()
        .join(" ");
    // Dictating a question into another app must not turn the dictation
    // into a request to inspect whatever the user happens to be pointing at.
    let mut words = normalized.as_str();
    while let Some(rest) = ["yo ", "hey dive ", "hey ", "dive ", "ok ", "okay ", "so ",
        "can you ", "could you ", "please ", "tell me ", "show me ", "actually "]
        .iter().find_map(|prefix| words.strip_prefix(prefix))
    {
        words = rest;
    }
    [
        "what does this",
        "what is this",
        "what this is",
        "what this means",
        "what's this",
        "whats this",
        "what does that",
        "what is that",
        "what's that",
        "explain this",
        "explain that",
        "what am i pointing",
        "what i'm pointing",
        "what i am pointing",
        "what am i hovering",
        "what's under my",
        "what is under my",
        "what does the item under my",
        "explain what i'm pointing",
        "explain what's under my",
        "what are these",
        "what does the control under my",
        "where i'm pointing",
        "where i am pointing",
        "what does it mean here",
        "about this",
        "read this",
    ]
    .iter()
    .any(|phrase| words.strip_prefix(phrase).is_some_and(|tail| tail.is_empty() || tail.starts_with(' ')))
}

type PointReader = dyn Fn(&str) -> Option<(i32, i32, isize)> + Send + Sync;

/// Coordinates real-time mid-flight steers and instant emergency abort across UI, Voice, UIA, and Agent.
#[derive(Clone)]
pub struct SteeringHub {
    point_reader: Option<Arc<PointReader>>,
    tx: broadcast::Sender<SteerEvent>,
    app_tx: broadcast::Sender<AppCommand>,
    cancel_flag: Arc<AtomicBool>,
    cancel_epoch: Arc<AtomicU64>,
    intent_generation: Arc<AtomicU64>,
    cancel_notify: Arc<Notify>,
    paused_flag: Arc<AtomicBool>,
    #[cfg(any(windows, target_os = "linux"))]
    task_active: Arc<AtomicBool>,
    #[cfg(any(windows, target_os = "linux"))]
    short_pause: Option<fn(&str) -> bool>,
    #[cfg(any(windows, target_os = "linux"))]
    early_navigation: Option<fn(&str) -> bool>,
}

impl Default for SteeringHub {
    fn default() -> Self {
        Self::new()
    }
}

impl SteeringHub {
    pub fn new() -> Self {
        let (tx, _) = broadcast::channel(256);
        let (app_tx, _) = broadcast::channel(16);
        Self {
            point_reader: None,
            tx,
            app_tx,
            cancel_flag: Arc::new(AtomicBool::new(false)),
            cancel_epoch: Arc::new(AtomicU64::new(0)),
            intent_generation: Arc::new(AtomicU64::new(0)),
            cancel_notify: Arc::new(Notify::new()),
            paused_flag: Arc::new(AtomicBool::new(false)),
            #[cfg(any(windows, target_os = "linux"))]
            task_active: Arc::new(AtomicBool::new(false)),
            #[cfg(any(windows, target_os = "linux"))]
            short_pause: None,
            #[cfg(any(windows, target_os = "linux"))]
            early_navigation: None,
        }
    }

    pub fn subscribe(&self) -> broadcast::Receiver<SteerEvent> {
        self.tx.subscribe()
    }

    pub fn with_point_reader(mut self, reader: impl Fn(&str) -> Option<(i32, i32, isize)> + Send + Sync + 'static) -> Self {
        self.point_reader = Some(Arc::new(reader));
        self
    }

    pub fn send(&self, mut event: SteerEvent) {
        if event.is_user_intent() && event.text_changed && event.pointer.is_none() {
            event.pointer = self.point_reader.as_ref().and_then(|read| read(&event.text));
        }
        let event = {
            let mut event = event;
            event.queued_epoch.get_or_insert_with(|| self.cancel_epoch());
            event
        };
        let _ = self.tx.send(event);
    }

    /// Commands for GLIDE itself. They never start, steer or cancel a task.
    pub fn subscribe_app_commands(&self) -> broadcast::Receiver<AppCommand> {
        self.app_tx.subscribe()
    }

    /// Returns false when nothing is listening, as in a command-line run without the app window.
    pub fn send_app_commands(&self, commands: &[AppCommand]) -> bool {
        commands.iter().all(|command| self.app_tx.send(*command).is_ok())
    }

    #[cfg(any(windows, target_os = "linux"))]
    pub fn set_task_active(&self, active: bool) {
        self.task_active.store(active, Ordering::Release);
    }

    #[cfg(any(windows, target_os = "linux"))]
    pub fn task_active(&self) -> bool {
        self.task_active.load(Ordering::Acquire) && !self.is_cancelled()
    }

    #[cfg(any(windows, target_os = "linux"))]
    /// Let the voice worker consult the same parser as the desktop controller,
    /// without depending on the agent crate or executing an action.
    pub fn with_short_pause(mut self, eligible: fn(&str) -> bool) -> Self {
        self.short_pause = Some(eligible);
        self
    }

    #[cfg(any(windows, target_os = "linux"))]
    pub fn accepts_short_pause(&self, text: &str) -> bool {
        self.short_pause.is_some_and(|eligible| eligible(text))
    }

    /// A short pause still finalizes speech. Acting before a pause requires a
    /// stricter allowlist, shared with the agent's deterministic parser.
    #[cfg(any(windows, target_os = "linux"))]
    pub fn with_early_navigation(mut self, eligible: fn(&str) -> bool) -> Self {
        self.early_navigation = Some(eligible);
        self
    }

    #[cfg(any(windows, target_os = "linux"))]
    pub fn accepts_early_navigation(&self, text: &str) -> bool {
        self.early_navigation.is_some_and(|eligible| eligible(text))
    }

    pub fn reset_for_run(&self) {
        self.cancel_flag.store(false, Ordering::SeqCst);
        self.paused_flag.store(false, Ordering::SeqCst);
    }

    pub fn cancel_epoch(&self) -> u64 {
        self.cancel_epoch.load(Ordering::SeqCst)
    }

    /// Monotonic intent generation that advances whenever existing planned work becomes
    /// obsolete (Stop, target replacement, explicit reversal). Publish BEFORE awaiting provider cancel!
    pub fn intent_generation(&self) -> u64 {
        self.intent_generation.load(Ordering::SeqCst)
    }

    pub fn bump_intent_generation(&self) -> u64 {
        self.intent_generation.fetch_add(1, Ordering::SeqCst) + 1
    }

    pub fn request_cancel(&self) {
        self.cancel_epoch.fetch_add(1, Ordering::SeqCst);
        self.intent_generation.fetch_add(1, Ordering::SeqCst);
        self.cancel_flag.store(true, Ordering::SeqCst);
        // ALWAYS wake all async waiters and broadcast receivers — even on repeated Stop clicks!
        self.cancel_notify.notify_waiters();
        let mut wake = SteerEvent::dom_change("");
        wake.source = SteerSource::SystemRecovery;
        wake.signal = SteerSignal::Stop;
        self.send(wake);
    }

    /// Resolves immediately if already cancelled, or the instant `request_cancel()` is called.
    pub async fn cancelled(&self) {
        loop {
            if self.is_cancelled() {
                return;
            }
            let notified = self.cancel_notify.notified();
            if self.is_cancelled() {
                return;
            }
            notified.await;
        }
    }

    pub fn is_cancelled(&self) -> bool {
        self.cancel_flag.load(Ordering::SeqCst)
    }

    pub fn set_paused(&self, paused: bool) {
        self.paused_flag.store(paused, Ordering::SeqCst);
    }

    pub fn is_paused(&self) -> bool {
        self.paused_flag.load(Ordering::SeqCst)
    }

    pub fn cancel_handle(&self) -> Arc<AtomicBool> {
        Arc::clone(&self.cancel_flag)
    }
}

#[test]
fn app_commands_do_not_reach_the_agent_or_cancel_a_task() {
    let hub = SteeringHub::new();
    assert!(!hub.send_app_commands(&[AppCommand::HideNotch]), "no app to carry it out");
    let mut agent = hub.subscribe();
    let mut app = hub.subscribe_app_commands();
    assert!(hub.send_app_commands(&[AppCommand::StopListening, AppCommand::HideNotch]));
    assert_eq!(app.try_recv().unwrap(), AppCommand::StopListening);
    assert_eq!(app.try_recv().unwrap(), AppCommand::HideNotch);
    assert!(agent.try_recv().is_err());
    assert!(!hub.is_cancelled());
}

#[test]
fn stop_wakes_waiters_and_invalidates_older_speech() {
    let hub = SteeringHub::new();
    let mut rx = hub.subscribe();
    let before = hub.cancel_epoch();
    hub.request_cancel();
    assert!(!rx.try_recv().unwrap().is_user_intent());
    hub.reset_for_run();
    assert!(!hub.is_cancelled());
    assert_ne!(before, hub.cancel_epoch());
}


#[test]
fn continuations_exclude_corrections_and_fresh_utterances() {
    let first = SteerEvent::voice_partial("Open YouTube and", "Open YouTube and", 3)
        .in_session(1).in_utterance(2);
    let more = SteerEvent::voice_final("open youtube and search", 4).in_session(1).in_utterance(2);
    assert!(more.extends(&first));
    assert!(!more.in_utterance(3).extends(&first));
    assert!(!SteerEvent::voice_final("Open Spotify and search", 4)
        .in_session(1).in_utterance(2).extends(&first));
}

#[test]
fn provisional_revision_replaces_tail_without_erasing_stable_prefix() {
    let mut ev = SteerEvent::voice_partial("Open YouTube", "Open YouTube", 2)
        .in_session(1)
        .in_utterance(4)
        .with_prefix_tail("Open YouTube.", "find Niko");
    ev.apply_provisional_revision("find Niko Omilana", 2, false);
    assert_eq!(ev.revision, 2);
    assert_eq!(ev.stable_prefix, "Open YouTube.");
    assert_eq!(ev.provisional_tail, "find Niko Omilana");
    assert_eq!(ev.text, "Open YouTube. find Niko Omilana");
    assert!(!ev.is_final);

    ev.apply_provisional_revision("find Niko Omilana's most popular video", 3, true);
    assert!(ev.is_final);
    assert!(ev.provisional_tail.is_empty());
    assert_eq!(ev.text, "Open YouTube. find Niko Omilana's most popular video");
    assert!(ControlPriority::EmergencyStop < ControlPriority::CorrectionOrHold);
    assert!(ControlPriority::DesktopExecution < ControlPriority::VisualCapture);
}

#[test]
fn intent_generation_advances_on_cancel_and_utterance_end_preserves_unchanged_flag() {
    let hub = SteeringHub::new();
    let g0 = hub.intent_generation();
    let g1 = hub.bump_intent_generation();
    assert_eq!(g1, g0 + 1);
    hub.request_cancel();
    assert!(hub.intent_generation() > g1);

    let end = SteerEvent::utterance_end("Scroll down.", 2, 3)
        .in_session(7)
        .in_utterance(11)
        .with_audio_sample_offset(24_000)
        .with_last_voiced_ms(1450);
    assert!(end.is_final);
    assert!(!end.text_changed);
    assert_eq!(end.signal, SteerSignal::UtteranceEnd);
    assert_eq!(end.revision, 3);
    assert_eq!(end.audio_sample_offset, Some(24_000));
    assert_eq!(end.last_voiced_ms, Some(1450));
}

#[cfg(any(windows, target_os = "linux"))]
#[test]
fn stop_invalidates_queued_commands_even_after_reset() {
    let hub = SteeringHub::new();
    let mut rx = hub.subscribe();
    hub.send(SteerEvent::voice_final("open files", 2));
    hub.request_cancel();
    hub.reset_for_run();
    assert_ne!(rx.try_recv().unwrap().queued_epoch, Some(hub.cancel_epoch()));
    assert_eq!(rx.try_recv().unwrap().signal, SteerSignal::Stop);
    hub.send(SteerEvent::text_final("new command", 2));
    assert_eq!(rx.try_recv().unwrap().queued_epoch, Some(hub.cancel_epoch()));
}

#[test]
fn pointer_is_bound_to_the_request_not_background_events_or_serialized_history() {
    let hub = SteeringHub::new().with_point_reader(|_| Some((-300, 58, 7)));
    let mut rx = hub.subscribe();
    hub.send(SteerEvent::dom_change("unrelated"));
    hub.send(SteerEvent::voice_final("what is this?", 3));
    assert!(rx.try_recv().unwrap().pointer.is_none());
    let question = rx.try_recv().unwrap();
    assert_eq!(question.pointer, Some((-300, 58, 7)));
    assert!(serde_json::to_value(question).unwrap().get("pointer").is_none());
}

#[test]
fn casual_pointing_and_unrelated_requests() {
    for text in [
        "Yo what does this mean?",
        "Hey, what's this?",
        "What am I pointing at?",
        "Explain this warning",
        "Could you please tell me what this is?",
        "Hey Dive, what am I hovering over?",
    ] {
        assert!(pointing_question(text), "{text}");
    }
    for text in [
        "open settings",
        "what's the weather",
        "what is thistle",
        "move the cursor",
        "type what does this mean into Notepad",
        "search for how to read this file",
    ] {
        assert!(!pointing_question(text), "{text}");
    }
}
