pub mod app_command;
pub mod app_notes;
pub mod config;
pub mod indonesian;
pub mod memory;
pub mod network;
pub mod paths;
pub mod arabic;
pub mod chinese;
pub mod french;
pub mod romanian;
pub mod russian;
pub mod steer;
pub mod trace;

pub use app_command::AppCommand;
pub use app_notes::{sanitize_note_line, AppNoteEntry, AppNotesStore};
pub use config::{
    default_excluded_apps, find_moonshine_medium, is_excluded_app, moonshine_medium_installed,
    AppConfig, ByokConfig, Dive4ExperimentsConfig, HotkeyConfig, NotchMode, ProviderKind,
    ReasoningEffort, SpeechModel, VoiceConfig, VoiceFeedbackMode,
};
pub use memory::{MemoryHit, MemoryStore, RecentVisit};
pub use network::{
    detect_quota_or_rate_limit, diagnose_provider_error, diagnose_slow_turn, FailureDiagnosis,
    NetworkMonitor, NetworkSnapshot, NetworkStatus,
};
pub use steer::{ControlPriority, SteerEvent, SteerSignal, SteerSource, SteeringHub};
pub use trace::{
    fnv1a_64, AttemptOutcome, AttemptSpan, CorrelationIds, ImageSourceKind, ImageTelemetry,
    LatencyStats, RunMetrics, RunTrace, TraceEvent, TraceEventKind, TraceStore, VerificationState,
    TRACE_SCHEMA_VERSION,
};

pub use uuid::Uuid;

/// The English phrase the local matchers know for a Russian, Arabic, Chinese, Indonesian, Romanian or French one.
pub fn to_english(raw: &str) -> Option<String> {
    russian::interpret(raw)
        .or_else(|| arabic::interpret(raw))
        .or_else(|| turkish_command(raw))
        .or_else(|| chinese::interpret(raw))
        .or_else(|| indonesian::command(raw).map(Into::into))
        .or_else(|| romanian::interpret(raw))
        .or_else(|| french::interpret(raw))
}

#[cfg(target_os = "linux")]
pub mod linux;

/// Match complete Turkish commands only, preserving arbitrary dictation.
pub fn turkish_command(text: &str) -> Option<String> {
    let folded = text.trim().trim_end_matches(['.', '!', '?']).replace('\u{130}', "i").to_lowercase();
    Some(match folded.as_str() {
        "dur" | "durdur" | "iptal et" => "stop",
        "devam et" => "resume",
        "a\u{15f}a\u{11f}\u{131} kayd\u{131}r" => "scroll down",
        "yukar\u{131} kayd\u{131}r" => "scroll up",
        "geri git" => "go back",
        "yeni sekme a\u{e7}" => "open a new tab",
        "hesap makinesini a\u{e7}" => "open calculator",
        _ => return None,
    }.into())
}

#[test]
fn turkish_commands_preserve_dictated_phrases() {
    assert_eq!(to_english("Durdur!").as_deref(), Some("stop"));
    assert_eq!(to_english("Yeni sekme a\u{e7}.").as_deref(), Some("open a new tab"));
    assert!(turkish_command("dur yaz").is_none());
}
