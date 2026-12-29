//! Dive 5 Phase D5.3+ — Continuous Background Observation Ring & Real-Time `Dive-Vision` Eyes.
//!
//! Keeps BOTH the freshest event-driven UIA/AT-SPI snapshot AND a real-time local `Dive-Vision-0.8B`
//! visual scene summary cached in memory while an agent task is active (or mic is listening), so
//! post-action turns and ANY main cloud LLM see live visual context in `0 ms` with **zero idle
//! CPU/GPU spin** (pure `watch::Receiver::changed()` / `tokio::sync::Notify` wakeups).

use glide_uia::{UiSnapshot, UiaChangeSignal, UiaEngine};
use parking_lot::RwLock;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::Arc;
use std::time::{Duration, Instant};

#[derive(Debug, Clone)]
pub struct LiveVisualEyes {
    pub hwnd: isize,
    pub win_title: String,
    pub summary: String,
    pub infer_ms: u64,
    pub captured_at: Instant,
}

#[derive(Clone)]
pub struct ObservationRing {
    /// Latest bound snapshot (its `eN` element IDs are valid in `UiaEngine`).
    latest: Arc<RwLock<Option<(Instant, UiSnapshot)>>>,
    /// Latest read-only event-driven snapshot (never overwrites `UiaEngine`'s `eN` map).
    latest_observed: Arc<RwLock<Option<(Instant, UiSnapshot)>>>,
    /// Latest continuous local `Dive-Vision-0.8B` visual observation for the foreground window.
    latest_eyes: Arc<RwLock<Option<LiveVisualEyes>>>,
    active: Arc<AtomicBool>,
    visual_enabled: Arc<AtomicBool>,
    visual_spawned: Arc<AtomicBool>,
    goal_hint: Arc<RwLock<String>>,
    wake_visual: Arc<tokio::sync::Notify>,
}

impl Default for ObservationRing {
    fn default() -> Self {
        Self {
            latest: Arc::new(RwLock::new(None)),
            latest_observed: Arc::new(RwLock::new(None)),
            latest_eyes: Arc::new(RwLock::new(None)),
            active: Arc::new(AtomicBool::new(false)),
            visual_enabled: Arc::new(AtomicBool::new(false)),
            visual_spawned: Arc::new(AtomicBool::new(false)),
            goal_hint: Arc::new(RwLock::new(String::new())),
            wake_visual: Arc::new(tokio::sync::Notify::new()),
        }
    }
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

    /// Records a fresh local `Dive-Vision-0.8B` continuous visual scene summary.
    pub fn record_visual_eyes(&self, eyes: LiveVisualEyes) {
        *self.latest_eyes.write() = Some(eyes);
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

    /// Returns the latest local `Dive-Vision` scene summary if fresh and matching `hwnd`.
    pub fn fresh_visual_eyes(&self, hwnd: isize, max_age: Duration) -> Option<LiveVisualEyes> {
        let guard = self.latest_eyes.read();
        let eyes = guard.as_ref()?;
        if eyes.captured_at.elapsed() > max_age {
            return None;
        }
        if hwnd != 0 && eyes.hwnd != 0 && eyes.hwnd != hwnd {
            return None;
        }
        Some(eyes.clone())
    }

    /// Marks whether an active desktop task is running (pauses background captures when idle = 0% CPU).
    pub fn set_active(&self, on: bool) {
        self.active.store(on, Ordering::SeqCst);
        if on {
            self.wake_visual.notify_one();
        } else {
            self.visual_enabled.store(false, Ordering::SeqCst);
        }
    }

    /// Enables or disables the continuous background `Dive-Vision` Eyes stream for the active task.
    pub fn set_visual_eyes_active(&self, enabled: bool, goal: &str) {
        if !goal.trim().is_empty() {
            *self.goal_hint.write() = goal.trim().chars().take(96).collect();
        }
        self.visual_enabled.store(enabled, Ordering::SeqCst);
        if enabled {
            self.ensure_visual_eyes_stream();
            self.wake_visual.notify_one();
        }
    }

    /// Spawns a single zero-idle-spin background visual stream that watches `<2 ms` Luma tile diffs
    /// while a task is active and feeds crisp `480p` frames to local `Dive-Vision-0.8B` only when
    /// pixels meaningfully change (Skydive-style concurrent perception with 0% idle overhead!).
    pub fn ensure_visual_eyes_stream(&self) {
        if self.visual_spawned.swap(true, Ordering::SeqCst) {
            return;
        }
        let ring = self.clone();
        tokio::spawn(async move {
            let mut last_luma: Option<glide_cursor::cv_watch::LumaFrame> = None;
            let mut last_infer_at: Option<Instant> = None;
            loop {
                if !ring.active.load(Ordering::Acquire) || !ring.visual_enabled.load(Ordering::Acquire) {
                    last_luma = None;
                    ring.wake_visual.notified().await;
                    continue;
                }
                if !glide_providers::discover_dive_vision().has_vision() {
                    ring.visual_enabled.store(false, Ordering::SeqCst);
                    continue;
                }
                let luma_res = tokio::task::spawn_blocking(|| {
                    glide_cursor::cv_watch::capture_cv_frame(None)
                })
                .await
                .ok()
                .and_then(Result::ok);

                if let Some(curr) = luma_res {
                    let changed = match &last_luma {
                        None => true,
                        Some(prev) => prev.diff(&curr).is_visual_change(),
                    };
                    let stale = last_infer_at.is_none_or(|t| t.elapsed() >= Duration::from_millis(3200));
                    if (changed || stale)
                        && ring.active.load(Ordering::Acquire)
                        && ring.visual_enabled.load(Ordering::Acquire)
                    {
                        let fg_info = ring.fresh_observed(Duration::from_secs(3));
                        if let Some(s) = fg_info.as_ref().filter(|s| !s.is_excluded_window
                            && !glide_uia::is_self_window(&s.window) && !s.nodes.iter().any(|n| n.is_protected)) {
                            let hwnd = s.window.hwnd;
                            let win_title = s.window.title.clone();
                            let goal = ring.goal_hint.read().clone();
                            let shot = tokio::task::spawn_blocking(move || {
                                anyhow::ensure!(hwnd != 0 && glide_cursor::foreground_window_rect().is_some_and(|r| r.0 == hwnd), "foreground changed");
                                glide_cursor::capture_screenshot(
                                    glide_cursor::ScreenResolution::P480,
                                    glide_cursor::ScreenshotScope::Window,
                                    &[],
                                )
                            })
                            .await
                            .ok()
                            .and_then(Result::ok);

                            if let Some(shot) = shot {
                                if let Ok(Ok(eye)) = tokio::time::timeout(
                                    Duration::from_millis(1600),
                                    glide_providers::shared_onejev().describe_screen_live(
                                        &win_title,
                                        &goal,
                                        &shot.base64_data,
                                    ),
                                )
                                .await
                                {
                                    ring.record_visual_eyes(LiveVisualEyes {
                                        hwnd: curr.hwnd,
                                        win_title,
                                        summary: eye.summary,
                                        infer_ms: eye.elapsed_ms,
                                        captured_at: Instant::now(),
                                    });
                                    last_luma = Some(curr);
                                    last_infer_at = Some(Instant::now());
                                }
                            }
                        }
                    }
                }
                tokio::time::sleep(Duration::from_millis(320)).await;
            }
        });
    }

    /// Triggers one fast non-blocking `Dive-Vision` scene read on mic activation so `[LIVE EYES]`
    /// is already warm before the user finishes speaking!
    pub fn prewarm_visual_eyes_once(&self, snap: Option<&UiSnapshot>) {
        if !glide_providers::discover_dive_vision().has_vision() {
            return;
        }
        if snap.is_none_or(|s| s.is_excluded_window || s.nodes.iter().any(|n| n.is_protected) || glide_uia::is_self_window(&s.window)) {
            return;
        }
        let ring = self.clone();
        let hwnd = snap.map_or(0, |s| s.window.hwnd);
        let win_title = snap.map(|s| s.window.title.clone()).unwrap_or_default();
        tokio::spawn(async move {
            let shot = tokio::task::spawn_blocking(move || {
                anyhow::ensure!(hwnd != 0 && glide_cursor::foreground_window_rect().is_some_and(|r| r.0 == hwnd), "foreground changed");
                glide_cursor::capture_screenshot(
                    glide_cursor::ScreenResolution::P480,
                    glide_cursor::ScreenshotScope::Window,
                    &[],
                )
            })
            .await
            .ok()
            .and_then(Result::ok);
            let Some(shot) = shot else { return };
            if let Ok(Ok(eye)) = tokio::time::timeout(
                Duration::from_millis(1600),
                glide_providers::shared_onejev().describe_screen_live(
                    &win_title,
                    "",
                    &shot.base64_data,
                ),
            )
            .await
            {
                ring.record_visual_eyes(LiveVisualEyes {
                    hwnd,
                    win_title,
                    summary: eye.summary,
                    infer_ms: eye.elapsed_ms,
                    captured_at: Instant::now(),
                });
            }
        });
    }

    /// Spawns a pure event-driven background listener (`watch::Receiver::changed`) that refreshes
    /// `latest_observed` on UIA change events ONLY while `active` is true (zero idle CPU!).
    pub fn spawn_event_refresher(&self, uia: UiaEngine, signal: UiaChangeSignal) {
        let ring = self.clone();
        tokio::spawn(async move {
            let mut rx = signal.subscribe();
            while rx.changed().await.is_ok() {
                if !ring.active.load(Ordering::Acquire) {
                    continue;
                }
                // Brief coalesce so rapid focus bursts collapse into one lightweight capture.
                tokio::time::sleep(Duration::from_millis(45)).await;
                if !ring.active.load(Ordering::Acquire) {
                    continue;
                }
                if let Ok(snap) = uia.observe_foreground(60).await {
                    ring.record_observed(snap);
                    ring.wake_visual.notify_one();
                }
            }
        });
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
            ring.fresh_observed(Duration::from_secs(5)).unwrap().window.title,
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

        assert_eq!(ring.fresh(Duration::from_secs(5)).unwrap().window.title, "Bound Tab");
        assert_eq!(
            ring.fresh_observed(Duration::from_secs(5)).unwrap().window.title,
            "Observed Popup"
        );
    }

    #[test]
    fn visual_eyes_match_active_window_and_expire_cleanly() {
        let ring = ObservationRing::new();
        ring.record_visual_eyes(LiveVisualEyes {
            hwnd: 42,
            win_title: "GitHub".into(),
            summary: "VIEW: GitHub repo | VISIBLE: 120 stars badge | STATE: ready".into(),
            infer_ms: 145,
            captured_at: Instant::now(),
        });
        assert!(ring.fresh_visual_eyes(42, Duration::from_secs(4)).is_some());
        assert!(ring.fresh_visual_eyes(0, Duration::from_secs(4)).is_some());
        assert!(ring.fresh_visual_eyes(99, Duration::from_secs(4)).is_none());
        assert!(ring.fresh_visual_eyes(42, Duration::ZERO).is_none());
    }
}

use glide_uia::UiaEventWatcher;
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
