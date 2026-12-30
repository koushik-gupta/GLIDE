use glide_core::VoiceFeedbackMode;
use parking_lot::Mutex;
use std::sync::Arc;
use std::time::{Duration, Instant};

#[derive(Debug, Clone)]
struct FeedbackState {
    mode: VoiceFeedbackMode,
    speaking: bool,
    last_spoken_text: String,
    echo_suppress_until: Option<Instant>,
    cancel_count: u64,
}

/// Controls optional spoken feedback (DIVE2.md §Voice / AmphionLive).
///
/// Defaults strictly to `Silent`. When `Brief` or `Conversational` is explicitly enabled,
/// tracks an echo-suppression window to prevent self-triggering and immediately cancels
/// speech output on user barge-in without delaying desktop execution or listening.
#[derive(Clone)]
pub struct SpeechFeedbackGuard {
    state: Arc<Mutex<FeedbackState>>,
}

impl Default for SpeechFeedbackGuard {
    fn default() -> Self {
        Self::new(VoiceFeedbackMode::Silent)
    }
}

impl SpeechFeedbackGuard {
    pub fn new(mode: VoiceFeedbackMode) -> Self {
        Self {
            state: Arc::new(Mutex::new(FeedbackState {
                mode,
                speaking: false,
                last_spoken_text: String::new(),
                echo_suppress_until: None,
                cancel_count: 0,
            })),
        }
    }

    pub fn mode(&self) -> VoiceFeedbackMode {
        self.state.lock().mode
    }

    pub fn set_mode(&self, mode: VoiceFeedbackMode) {
        let mut g = self.state.lock();
        g.mode = mode;
        if mode == VoiceFeedbackMode::Silent {
            g.speaking = false;
            g.echo_suppress_until = None;
        }
    }

    /// Formats a status/reply according to the active feedback mode (`None` when Silent).
    pub fn begin_utterance(&self, text: &str, estimated_duration_ms: u64) -> Option<String> {
        let mut g = self.state.lock();
        let clean = text.trim();
        if clean.is_empty() || g.mode == VoiceFeedbackMode::Silent {
            return None;
        }
        let spoken = match g.mode {
            VoiceFeedbackMode::Silent => return None,
            VoiceFeedbackMode::Brief => clean.chars().take(90).collect::<String>(),
            VoiceFeedbackMode::Conversational => clean.chars().take(280).collect::<String>(),
        };
        g.speaking = true;
        // The Windows host speaks the supplied reply, including text past the
        // preview limit. Match fragments throughout playback, including its tail.
        g.last_spoken_text = if cfg!(windows) { clean.to_owned() } else { spoken.clone() };
        // Hold a short 350ms post-playback echo tail so room reverb never self-triggers commands
        g.echo_suppress_until = Some(
            Instant::now() + Duration::from_millis(estimated_duration_ms.clamp(200, 12_000) + 350),
        );
        Some(spoken)
    }

    pub fn finish_utterance(&self) {
        let mut g = self.state.lock();
        g.speaking = false;
        g.echo_suppress_until = Some(Instant::now() + Duration::from_millis(260));
    }

    /// Immediately cancels spoken output when the user interrupts / barges in.
    pub fn cancel_on_barge_in(&self) -> bool {
        let mut g = self.state.lock();
        let was_speaking = g.speaking;
        g.speaking = false;
        g.echo_suppress_until = None;
        if was_speaking {
            g.cancel_count += 1;
        }
        was_speaking
    }

    pub fn is_speaking(&self) -> bool {
        self.state.lock().speaking
    }

    /// Returns true if a heard transcript is likely echo of our own just-spoken output
    /// (never suppresses Stop / Cancel commands!).
    pub fn is_likely_self_echo(&self, heard: &str, is_stop_command: bool) -> bool {
        if is_stop_command {
            return false;
        }
        let g = self.state.lock();
        let active_window = g.speaking
            || g.echo_suppress_until
                .is_some_and(|until| Instant::now() <= until);
        if !active_window || g.last_spoken_text.is_empty() {
            return false;
        }
        let words = |text: &str| text.split(|c: char| !c.is_alphanumeric())
            .filter(|word| !word.is_empty()).collect::<Vec<_>>().join(" ").to_lowercase();
        let h = words(heard);
        let s = words(&g.last_spoken_text);
        if h.len() < 4 || s.is_empty() {
            return false;
        }
        s.contains(&h) || (h.contains(&s) && !crate::audience::addressed(heard))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn defaults_to_silent_suppresses_self_echo_and_cancels_on_barge_in() {
        let guard = SpeechFeedbackGuard::default();
        assert_eq!(guard.mode(), VoiceFeedbackMode::Silent);
        assert!(guard.begin_utterance("Draft ready", 800).is_none());

        guard.set_mode(VoiceFeedbackMode::Brief);
        assert_eq!(
            guard.begin_utterance("Opened YouTube and found Popular", 800).as_deref(),
            Some("Opened YouTube and found Popular")
        );
        assert!(guard.is_speaking());
        assert!(guard.is_likely_self_echo("opened youtube", false));
        assert!(guard.is_likely_self_echo("Opened, YouTube!", false));
        assert!(!guard.is_likely_self_echo("Glide, opened YouTube and found Popular, now go back", false));
        // Stop is NEVER suppressed as self-echo!
        assert!(!guard.is_likely_self_echo("stop", true));

        assert!(guard.cancel_on_barge_in());
        assert!(!guard.is_speaking());
        assert!(!guard.is_likely_self_echo("opened youtube", false));
    }
}
