//! Filter only idle, ambiguous final speech, before opening a run or waking the UI.
use glide_core::{SteerEvent, SteerSignal, SteerSource, SteeringHub};
use glide_voice::audience;

fn ambiguous(event: &SteerEvent) -> bool {
    let text = event.text.trim();
    if event.source != SteerSource::VoiceFinal
        || !event.is_final
        || !event.text_changed
        || event.signal != SteerSignal::Speech
        || text.is_empty()
    {
        return false;
    }

    // Let the active-task command gate distinguish corrections like "no, the
    // second one" from reactions like "no, I don't think so" even while idle.
    let first = text
        .split(|c: char| !c.is_alphanumeric())
        .find(|token| !token.is_empty())
        .unwrap_or_default();
    !matches!(
        first.to_lowercase().as_str(),
        "stop"
            | "cancel"
            | "abort"
            | "hold"
            | "wait"
            | "scratch"
            | "nevermind"
            | "forget"
            | "vent"
            | "afbryd"
            | "annuller"
    ) && !audience::addressed(text)
        && !audience::can_steer_early(text, true)
        && !audience::side_conversation(text)
        && glide_core::to_english(text).is_none()
        && glide_core::app_command::parse(text).is_none()
        && !glide_agent::controller::short_navigation_request(text)
}

/// Never consume the runner's queue. Stop or a newer revision invalidates this
/// utterance. A separate follow-up needs the original context, so let the
/// harness merge both immediately instead of waiting for a stale verdict.
pub(super) async fn skip(
    event: &SteerEvent,
    hub: &SteeringHub,
    enabled: bool,
    check: impl Future<Output = bool>,
) -> bool {
    if !enabled || !ambiguous(event) {
        return false;
    }
    let mut updates = hub.subscribe();
    let epoch = event.queued_epoch.unwrap_or_else(|| hub.cancel_epoch());
    if epoch != hub.cancel_epoch() {
        return true;
    }
    tokio::pin!(check);
    loop {
        tokio::select! {
            biased;
            update = updates.recv() => {
                let Ok(next) = update else { return epoch != hub.cancel_epoch() };
                if epoch != hub.cancel_epoch() || matches!(next.signal, SteerSignal::Stop | SteerSignal::Hold) {
                    return true;
                }
                if !next.is_user_intent() || !next.text_changed
                    || matches!(next.signal, SteerSignal::PrepareSession | SteerSignal::UtteranceEnd)
                {
                    continue;
                }
                if event.utterance.is_some() && event.utterance == next.utterance
                    && event.session == next.session
                {
                    if next.is_final && next.revision > event.revision {
                        return true;
                    }
                    continue;
                }
                return false;
            }
            aside = &mut check => return aside || epoch != hub.cancel_epoch(),
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn speech(text: &str) -> SteerEvent {
        SteerEvent::voice_final(text, text.split_whitespace().count())
            .in_session(1)
            .in_utterance(2)
    }

    #[test]
    fn only_ambiguous_final_voice_is_eligible() {
        let text = "Did you get the message earlier?";
        assert!(ambiguous(&speech(text)));
        assert!(ambiguous(&speech("Actually this is funny")));
        assert!(ambiguous(&speech("No, I don't think so")));
        assert!(!ambiguous(&SteerEvent::voice_partial(text, text, 6)));
        assert!(!ambiguous(&SteerEvent::text_final(text, 6)));
        assert!(!ambiguous(&speech(text).with_text_changed(false)));
        for signal in [
            SteerSignal::Hold,
            SteerSignal::Stop,
            SteerSignal::DirectLocal,
            SteerSignal::AppendDependency,
            SteerSignal::PrepareSession,
            SteerSignal::UtteranceEnd,
        ] {
            assert!(!ambiguous(&speech(text).with_signal(signal)));
        }
        for text in [
            "Stop!",
            "Cancel",
            "Hey Skydive",
            "Go to workspace 2",
            "Can you open Firefox?",
            "Actually, use Chromium",
            "No, the second one",
            "I meant the other tab",
            "Also scroll down",
            "Skift til arbejdsområde to",
            "She said to open Firefox",
        ] {
            assert!(!ambiguous(&speech(text)), "{text}");
        }
    }

    #[tokio::test]
    async fn off_and_direct_requests_never_poll_the_filter() {
        let hub = SteeringHub::new();
        let event = speech("Did you get the message earlier?");
        let unused = || async { panic!("unexpected filter call") };
        assert!(!skip(&event, &hub, false, unused()).await);
        assert!(!skip(&speech("Open Firefox"), &hub, true, unused()).await);
        assert!(skip(&event, &hub, true, async { true }).await);
        assert!(!skip(&event, &hub, true, async { false }).await);
    }

    #[tokio::test]
    async fn stop_or_replacement_preempts_the_check_without_losing_the_new_event() {
        let hub = SteeringHub::new();
        let event = speech("Did you get the message earlier?");
        let mut queue = hub.subscribe();
        let replacement = speech("Open Firefox").with_revision(2);
        assert!(
            skip(&event, &hub, true, async {
                hub.send(replacement);
                tokio::task::yield_now().await;
                false
            })
            .await
        );
        assert_eq!(queue.try_recv().unwrap().text, "Open Firefox");
        assert!(
            skip(&event, &hub, true, async {
                hub.request_cancel();
                false
            })
            .await
        );
    }

    #[tokio::test]
    async fn stale_partials_cannot_replace_a_final_or_revive_cancelled_speech() {
        let hub = SteeringHub::new();
        let mut event = speech("Did you get the message earlier?");
        event.queued_epoch = Some(hub.cancel_epoch());
        assert!(
            !skip(&event, &hub, true, async {
                hub.send(
                    SteerEvent::voice_partial("Did you get", "get", 3)
                        .in_session(1)
                        .in_utterance(2)
                        .with_revision(3),
                );
                tokio::task::yield_now().await;
                false
            })
            .await
        );
        hub.request_cancel();
        hub.reset_for_run();
        assert!(
            skip(&event, &hub, true, async {
                panic!("stale transcript sent")
            })
            .await
        );
    }

    #[tokio::test]
    async fn a_separate_refinement_keeps_both_clauses_for_the_runner() {
        let hub = SteeringHub::new();
        let event = speech("Did you get the message earlier?");
        let mut queue = hub.subscribe();
        assert!(
            !skip(&event, &hub, true, async {
                hub.send(speech("I meant my last email").in_utterance(3));
                tokio::task::yield_now().await;
                true
            })
            .await
        );
        assert_eq!(queue.try_recv().unwrap().text, "I meant my last email");
    }
}
