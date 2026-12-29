//! Active task observation ring.
//!
//! Keeps the freshest event-driven UIA/AT-SPI snapshot cached in memory while an agent task is
//! active so post-action turns and live observers can inspect screen changes in `0 ms` with
//! **zero idle CPU/GPU spin** (pure `watch::Receiver::changed()` wakeups) and without ever
//! clobbering live `eN` element bindings in `UiaEngine`.

use glide_uia::{UiSnapshot, UiaEngine, UiaEventWatcher};
use parking_lot::RwLock;

use std::sync::Arc;
use std::time::{Duration, Instant};

#[derive(Clone, Default)]
pub struct ObservationRing {
    /// Latest bound snapshot (its `eN` element IDs are valid in `UiaEngine`).
    latest: Arc<RwLock<Option<(Instant, UiSnapshot)>>>,
    /// Latest read-only event-driven snapshot (never overwrites `UiaEngine`'s `eN` map).
    latest_observed: Arc<RwLock<Option<(Instant, UiSnapshot)>>>,
}

impl ObservationRing {
    pub fn new() -> Self {
        Self::default()
    }

    /// Records a newly captured bound snapshot from an execution or foreground scan.
    pub fn record(&self, snap: UiSnapshot) {
        let now = Instant::now();
        *self.latest_observed.write() = Some((now, snap.clone()));
        *self.latest.write() = Some((now, snap));
    }

    /// Records a read-only background observation without replacing bound `eN` snapshots.
    pub fn record_observed(&self, snap: UiSnapshot) {
        *self.latest_observed.write() = Some((Instant::now(), snap));
    }

    /// Returns a cached bound snapshot if it is strictly newer than `max_age` (`0 ms` fast path!).
    pub fn fresh(&self, max_age: Duration) -> Option<UiSnapshot> {
        let guard = self.latest.read();
        let (ts, snap) = guard.as_ref()?;
        if ts.elapsed() <= max_age {
            Some(snap.clone())
        } else {
            None
        }
    }

    /// Returns the newest read-only observed snapshot within `max_age`.
    pub fn fresh_observed(&self, max_age: Duration) -> Option<UiSnapshot> {
        let guard = self.latest_observed.read();
        let (ts, snap) = guard.as_ref()?;
        if ts.elapsed() <= max_age {
            Some(snap.clone())
        } else {
            None
        }
    }
}

// Scope subscriptions to the action. A missed event must never suppress verification.
pub struct Observation<'a> {
    watcher: Option<&'a UiaEventWatcher>,
    changes: Option<tokio::sync::watch::Receiver<u64>>,
    ring: ObservationRing,
}

impl<'a> Observation<'a> {
    pub fn subscribe(watcher: Option<&'a UiaEventWatcher>) -> Self {
        let changes = watcher.map(|w| {
            let rx = w.change_signal().subscribe();
            w.set_task_active(true);
            rx
        });
        Self {
            watcher,
            changes,
            ring: ObservationRing::new(),
        }
    }

    pub async fn wait(&mut self, budget: Duration) {
        if let Some(rx) = self.changes.as_mut() {
            // From the executor's subscribe-before-dispatch DOM watch.
            tokio::select! {
                _ = rx.changed() => {
                    tokio::time::sleep(Duration::from_millis(45)).await;
                    rx.borrow_and_update();
                }
                _ = tokio::time::sleep(budget) => {}
            }
        } else {
            tokio::time::sleep(budget).await;
        }
    }

    pub async fn refresh(&self, ui: &UiaEngine, limit: usize) -> anyhow::Result<()> {
        self.ring
            .record_observed(ui.observe_foreground(limit).await?);
        Ok(())
    }

    pub fn latest(&self, budget: Duration) -> Option<UiSnapshot> {
        self.ring.fresh_observed(budget)
    }
}

impl Drop for Observation<'_> {
    fn drop(&mut self) {
        if let Some(watcher) = self.watcher {
            watcher.set_task_active(false);
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn returns_fresh_snapshot_within_budget_and_expires_stale_one() {
        let ring = ObservationRing::new();
        assert!(ring.fresh(Duration::from_millis(200)).is_none());
        let mut snap = UiSnapshot::default();
        snap.window.title = "YouTube".into();
        ring.record(snap);
        let got = ring.fresh(Duration::from_secs(5)).expect("fresh snapshot");
        assert_eq!(got.window.title, "YouTube");
        assert_eq!(
            ring.fresh_observed(Duration::from_secs(5))
                .unwrap()
                .window
                .title,
            "YouTube"
        );
        assert!(ring.fresh(Duration::ZERO).is_none());
    }

    #[test]
    fn observed_update_never_clobbers_bound_snapshot() {
        let ring = ObservationRing::new();
        let mut bound = UiSnapshot::default();
        bound.window.title = "Bound Tab".into();
        ring.record(bound);

        let mut obs = UiSnapshot::default();
        obs.window.title = "Observed Popup".into();
        ring.record_observed(obs);

        assert_eq!(
            ring.fresh(Duration::from_secs(5)).unwrap().window.title,
            "Bound Tab"
        );
        assert_eq!(
            ring.fresh_observed(Duration::from_secs(5))
                .unwrap()
                .window
                .title,
            "Observed Popup"
        );
    }
}
