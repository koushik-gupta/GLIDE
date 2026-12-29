//! Concurrent session preparation (DIVE2.md §1 / Skydive-Neo).
//!
//! Overlaps foreground UIA snapshot capture, scoped provider readiness verification, and
//! lightweight network health checking the moment activation or filler speech begins —
//! skipping work that is already fresh and cancelling cleanly on Stop.

use glide_core::{AppConfig, NetworkSnapshot, SteeringHub};
use glide_providers::ProviderEngine;
use glide_uia::{UiSnapshot, UiaEngine};
use parking_lot::Mutex;
use std::sync::Arc;
use std::time::{Duration, Instant};

const SNAPSHOT_FRESH_MS: u64 = 350;

#[derive(Debug, Clone)]
pub struct PreparedContext {
    pub snapshot: Option<UiSnapshot>,
    pub readiness: Result<(u64, bool), String>,
    pub network: NetworkSnapshot,
    pub prepared_ms: u64,
    pub captured_at: Instant,
}

#[derive(Clone, Default)]
pub struct SessionPreparer {
    cached_snapshot: Arc<Mutex<Option<(Instant, UiSnapshot)>>>,
}

impl SessionPreparer {
    pub fn new() -> Self {
        Self::default()
    }

    /// Returns a cached foreground snapshot if younger than `max_age`, avoiding redundant UIA walks.
    pub fn fresh_snapshot(&self, max_age: Duration) -> Option<UiSnapshot> {
        let guard = self.cached_snapshot.lock();
        guard
            .as_ref()
            .filter(|(t, _)| t.elapsed() <= max_age)
            .map(|(_, s)| s.clone())
    }

    pub fn store_snapshot(&self, snap: UiSnapshot) {
        *self.cached_snapshot.lock() = Some((Instant::now(), snap));
    }

    pub fn invalidate_snapshot(&self) {
        *self.cached_snapshot.lock() = None;
    }

    /// Runs foreground UIA capture, coalesced provider readiness check, and network probe
    /// concurrently, cancelling immediately if `hub` fires Stop.
    pub async fn prepare_concurrent<F>(
        &self,
        uia: &UiaEngine,
        providers: &ProviderEngine,
        cfg: &AppConfig,
        hub: &SteeringHub,
        skip_snapshot: bool,
        validate_reply: F,
    ) -> PreparedContext
    where
        F: Fn(&str) -> bool + Send + Sync,
    {
        let started = Instant::now();
        let ttl = Duration::from_secs(cfg.readiness_ttl_secs.max(15));
        let fresh_snap = if skip_snapshot {
            None
        } else {
            self.fresh_snapshot(Duration::from_millis(SNAPSHOT_FRESH_MS))
        };

        let snap_fut = async {
            if skip_snapshot {
                return None;
            }
            if let Some(cached) = fresh_snap {
                return Some(cached);
            }
            let snap = uia.snapshot_foreground(90).await.ok();
            if let Some(ref s) = snap {
                self.store_snapshot(s.clone());
            }
            snap
        };

        let ready_fut = async {
            if cfg.saves_model_requests() {
                return Ok((0, false));
            }
            providers
                .ensure_ready(
                    &cfg.provider,
                    cfg.api(),
                    &cfg.model,
                    cfg.reasoning_effort,
                    cfg.codex_fast_enabled(),
                    ttl,
                    validate_reply,
                )
                .await
        };

        let net_fut = async {
            if cfg.network_health_monitoring {
                providers.network_monitor().probe(false).await
            } else {
                providers.network_monitor().snapshot()
            }
        };

        tokio::select! {
            biased;
            _ = hub.cancelled() => PreparedContext {
                snapshot: None,
                readiness: Err("Cancelled by user.".into()),
                network: providers.network_monitor().snapshot(),
                prepared_ms: started.elapsed().as_millis() as u64,
                captured_at: Instant::now(),
            },
            (snapshot, readiness, network) = async {
                tokio::join!(snap_fut, ready_fut, net_fut)
            } => PreparedContext {
                snapshot,
                readiness,
                network,
                prepared_ms: started.elapsed().as_millis() as u64,
                captured_at: Instant::now(),
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use glide_uia::WindowInfo;

    #[test]
    fn reuses_fresh_snapshot_and_drops_stale_or_invalidated_ones() {
        let prep = SessionPreparer::new();
        assert!(prep.fresh_snapshot(Duration::from_millis(350)).is_none());

        let snap = UiSnapshot {
            window: WindowInfo {
                hwnd: 12,
                title: "Calculator".into(),
                ..Default::default()
            },
            ..Default::default()
        };
        prep.store_snapshot(snap);
        assert_eq!(
            prep.fresh_snapshot(Duration::from_secs(2))
                .unwrap()
                .window
                .title,
            "Calculator"
        );
        prep.invalidate_snapshot();
        assert!(prep.fresh_snapshot(Duration::from_secs(2)).is_none());
    }
}
