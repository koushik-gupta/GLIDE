# GestureFlow — Fix Instructions for an AI Engineer

Copy this whole file to any coding AI together with the repo. It is self-contained.
It was produced by reviewing the user's current `ai.zip` (files: `ai/src/gaze_mouse.py`, `main_hybrid.py`, `tracker.py`, plus leftovers).

---

## 0. Your role and ground rules

You are fixing a Windows, webcam-only, touchless mouse (Python 3.12, MediaPipe Hands + FaceMesh/iris, OpenCV, Win32 `SendInput`).
Design contract (do not change it): **eyes target (dwell-to-jump), hands refine and act**; priority = physical mouse > hand > gaze; the cursor never floats with micro-saccades.

Rules:
1. **The repo you are given is the truth.** Do not rewrite from scratch and do not replace modules with an earlier design. Edit in place, small steps.
2. **Measure before you change, and after.** Every item below has a metric. Report a before/after table. If a change does not improve its metric, revert it.
3. **No claim without evidence.** Items marked *(hypothesis)* must be confirmed with the measurement tool in Phase 0 before you build on them.
4. State plainly what you could not verify (no webcam, no Windows in your sandbox). Never say "works" for something only run against synthetic data.
5. Don't generate code you won't test. Prefer pure functions on landmark arrays (testable offline) over logic buried in the camera loop.
6. Stop and ask the user for data (Section 9) rather than guessing thresholds.

Work in this order: **Phase 0 instrumentation → Phase 1 accidental clicks → Phase 2 scroll → Phase 3 gaze precision → Phase 4 hygiene.** Do not start a phase until the previous phase's acceptance criteria pass.

---

## 1. Verified findings (what is wrong now)

All line references are to `gaze_mouse.py` unless stated. "Probe" = a direct experiment I ran against the user's `HandController.step()` with synthetic landmarks (logic confirmation, not a measurement of real-world frequency).

### 1.1 Accidental left/right clicks
Clicks are decided in `HandController.step()` (≈ lines 821-870) **only from two numbers**: `d_index` and `d_middle` (thumb-tip to finger-tip distance / palm length). Nothing checks what the rest of the hand is doing.

| # | Cause | Evidence |
|---|---|---|
| C1 | **No pose gating.** Any posture with `d_index <= 0.30` for 2 frames clicks. A fist closing with the thumb tucked, entering/leaving the scroll pose, peace sign, OK sign, thumbs-in all pass the thumb near the index/middle tip. | Probe: closing a fist with the thumb tucked fired a left click. `grep -i fist` in `gaze_mouse.py`/`main_hybrid.py` returns **0** hits: the clutch/fist gesture that existed in the old version is gone. |
| C2 | **Left vs right is a bare argmin, no margin, no lock.** `d_index <= d_middle` -> left; `d_middle <= enter and d_middle < d_index` -> right. During a normal index pinch the middle finger usually co-curls; whichever is a pixel closer wins. | Probe: with middle distance within ±20 % of index distance, 38 % of intended left pinches became right-clicks (by construction this shows the missing margin, not the real-life rate: measure it with the Phase 0 replay). |
| C3 | **No "open-before-close" rule.** `_left_onset_t`/`_right_onset_t` are computed but only used for rollback, never as a gate. A hand that *appears already near-closed* (hand enters frame, fist released, pose changed) clicks immediately. | Source. |
| C4 | **Confirm window is 2 frames (≈ 66 ms)** and frame-counted (`CONFIRM_FRAMES`), so it changes with FPS. Natural motion makes 66 ms transients. | Source. |
| C5 | **No arming delay / frame-edge / confidence gating.** MediaPipe emits unstable landmarks when a hand enters or leaves the frame and when fingers overlap; `just_appeared` only switches mode, it does not block clicks. | Source. |
| C6 | **Wink clicks use fixed thresholds** (`BLINK_EAR_THRESH=0.19`, `WINK_EAR_THRESH=0.18`, `WINK_DIFF_MIN=0.07`, hold 0.16 s) on a **single-pair EAR** (`height/width` of landmarks 159/145 and 386/374). Narrow eyes, squinting, head yaw/roll and **looking down** all lower EAR -> false winks (accidental clicks) *and* false "blinks". | Source. |
| C7 | **Open-palm fast horizontal motion sends Alt+Left / Alt+Right** (browser Back/Forward) at only 3.2 palm/s (`swipe_thresh`). A flat hand flicked across the screen to move the cursor does this. Not a click, but experienced as "something accidental happened". | Source (≈ lines 921-936). |
| C8 | During physical-mouse override `hand.step()` still runs and can latch `active_button`; the edge is lost, state stays "held" afterwards (blocks winks, holds mode). | Source (`main_hybrid.py` step_frame). |

### 1.2 Scroll
Scroll direction comes from **hand motion** (`ldy_px`, ≈ line 913), not finger direction. Probe: two-finger pose with fingers UP and still -> 0 ticks; fingers DOWN and still -> 0 ticks; fingers UP while moving the hand down -> negative ticks. The pose detector also couples to the thumb (`d_index > 0.50 and d_middle > 0.50`) and uses loose "not extended" thresholds for ring/pinky (1.30 / 1.20 palm) that a relaxed hand can violate, so cursor movement can freeze unexpectedly (scroll pose zeroes `ldx, ldy`).

### 1.3 Gaze not landing where wanted
| # | Cause | Evidence |
|---|---|---|
| G1 | **Calibration is opt-in.** `--calibrate` is `store_true` (default off). Without it the mapping is a *percentile auto-range of whatever you recently looked at* (`_PercentileCalibrator.map_to_screen`): self-referential, so the same eye position maps to different pixels depending on your gaze history. | `main_hybrid.py` arg parser; `gaze_mouse.py` ≈ lines 1048-1071. |
| G2 | **Calibration is weak even when run:** 5 points, ≥ 20 samples per point (after 0.45 s), plain median, affine map on `(rx, ry)` only, **no sample-quality check, no leave-one-out validation, no head-pose terms**, result not persisted. Head movement after calibration (the dominant webcam-gaze error) is uncompensated. | `run_calibration_routine`, `fit_calibration_points`. |
| G3 | **EAR gate drops samples while looking down.** Lids lower when you look at the bottom of the screen; a fixed 0.19 EAR threshold then marks the sample a *blink* -> gaze discarded exactly where accuracy matters. *(hypothesis; confirm with trace: correlation between `raw_ry` high and `blink=1`)* | `GazeExtractor.extract`. |
| G4 | **Vertical channel is lid-normalised** (`(iris.y - top)/(bot - top)`): the eye opening is only ~8-12 px tall at 640x480, so 1 px landmark noise = 8-12 % of the ratio = hundreds of screen pixels. *(hypothesis; confirm with stare test σ of `raw_ry` vs `raw_rx`)* | Source; `HybridTracker` defaults to 640x480 and `main_hybrid` does not override. |
| G5 | **640x480 capture** gives the iris model ~40-50 px wide eyes, below the model's 64x64 eye-crop input (it is up-sampled). *(hypothesis; confirm by repeating the stare test at 1280x720)* | Defaults. |
| G6 | **No accuracy measurement exists anywhere.** Every gaze change so far has been tuned blind. | Repo. |
| G7 | By design a jump needs the fixation to be ≥ 145 px from the previous one and fixation scatter ≤ 110 px, so the *best case* landing is a few hundred px² blob, not a pixel. Webcam gaze physically bottoms out around 2-4° (≈ 80-150 px on a 24" screen at 60 cm). This is a design ceiling, not a bug, and must be addressed with **snap-to-target** (Phase 3, G-snap), not more filtering. | Physics + code. |
| G8 | Click-driven bias learning (`record_click`) only checks `|err| < 360 px` and "last stable median < 1.5 s ago". It can learn a wrong offset from a click made while looking elsewhere. | Source. |

### 1.4 Hygiene
* `classifier.py`, `main.py`, `direct_mouse.py`, `ipc_client.py` still import `FrameResult`/`Landmark`/`HandTracker` from `tracker.py`, which no longer exist -> they crash on import. `tests/test_classifier.py` fails at import for the same reason.
* `tests/test_pipeline.py` computes `ROOT` so it looks for `ai/ai/src` and imports `tools/synth.py` (`FakeUser32`, `make_hand_landmarks`) which is **not in the zip**: the suite cannot run as shipped. `pytest` alone cannot be trusted as a safety net today.
* `HandController.step()` is ~300 lines mixing mode arbitration, pinch FSM, scroll, swipe and gain; gestures cannot be unit-tested in isolation.
* Frame-count constants (`CONFIRM_FRAMES`, wink `HOLD`) vs time-based constants are mixed.

---

## 2. Phase 0 — Instrumentation (do this first; everything else depends on it)

### 0.A Landmark recording + deterministic replay
* Extend `--trace` so each row also stores **all 21 hand landmarks (x, y, z) and the face-mesh subset used** (eye corners 33,133,362,263; lids 159,145,386,374; irises 468-477; nose tip 1; plus 10 face-outline points for head pose), the capture timestamp, and frame size.
* Write `tools/replay.py`: feed a trace through `HandController` / `GazeExtractor` / `GazeFixationDetector` **with a fake mouse that records every event** (move, down, up, wheel, key) and prints counts. This lets you iterate on gesture logic in seconds with no camera and gives reproducible regression tests.
* Commit 2-3 short real traces under `tests/data/` once the user records them (Section 9).

### 0.B Gaze validation tool (`--validate-gaze`)
Show 9 targets (3x3 grid, **different from the calibration points**, e.g. jittered 10 %) one at a time. For each: ignore 0.6 s, collect ≥ 1 s of valid samples, then report per target and overall:
* accuracy = mean/median/p90 distance from target to the *calibrated gaze estimate*, in px and degrees (`deg = atan(px_size_mm*px / viewing_distance_mm)`; take screen diagonal inches and viewing distance as CLI args, defaults 24" / 600 mm),
* precision = σ of the estimate during the hold (px) and σ of raw `rx`, `ry`,
* % of samples rejected as blink,
* per-region table (top / middle / bottom rows) so row-dependent failures (G3, G4) are visible.
Print a one-screen summary and write JSON. **This is the metric for all of Phase 3.**

### 0.C Gesture negative/positive dataset (via 0.A)
Ask the user for the recordings in Section 9. Compute the baseline: number of clicks / wheel events / key events per recording on the *current* code.

**Phase 0 done when:** replay reproduces the user's accidental clicks on their negative recordings (baseline count > 0), and `--validate-gaze` prints a baseline error for the current code with and without `--calibrate`.

---

## 3. Phase 1 — Eliminate accidental clicks

Implement as **pure functions + a small state machine in a new `gestures.py`** (no camera/Win32 imports), and call it from `HandController`.

1. **Pose classifier** with hysteresis (enter 3 frames / exit 3 frames, time-based): `FIST`, `SCROLL`, `OPEN_PALM`, `NEUTRAL`. Use rotation-invariant tests (distance from wrist), never image-y comparisons. A finger is *folded* if `|tip-wrist| < |mcp-wrist|`, *extended* if `|tip-wrist| > 1.5 x palm`; calibrate these two numbers from the trace, don't trust my values.
2. **Clicks are only eligible in `NEUTRAL`** (and while an already-started click/drag is held). In `FIST` do the clutch: release buttons, freeze cursor, re-seed filters (restore the old feature). In `SCROLL`/`OPEN_PALM` never click.
3. **Open-before-close rule:** a pinch may commit only if the pinch distance was ≥ `approach_start` (≈ 0.51) within the last 600 ms **and** is currently closing (`d` decreasing, closing speed above a small floor). A pose that starts near-closed must open fully first (re-arm).
4. **Arming delay:** block clicks for 250 ms after: hand appearance, any pose-class change (esp. leaving FIST/SCROLL/OPEN_PALM), mouse-override end. Also block when the palm centroid is within ~6 % of any frame border or `palm_len` is outside a sane range.
5. **Time-based debounce:** commit ≥ 80-100 ms of closed state (not 2 frames); release ≥ 60-80 ms. Express in seconds and use `dt`.
6. **Left/right disambiguation:** decide at commit time on the *mean over the confirm window*. Right-click only if `d_middle < 0.85 x d_index` **and** the index is clearly not part of the pinch (e.g. `d_index > 0.6`). Once a button is engaged, lock it until release. Evaluate making right-click harder to trigger by accident than left (it is the rarer action).
7. **Winks:** default **off** (`--winks` to enable). If kept: 6-point EAR (two vertical pairs), per-user baseline from the first 3 s of open eyes (stored in the profile), wink = one eye < 55 % of its baseline while the other > 85 % for ≥ 250 ms, gate by head yaw and by "looking down", never while the hand is active or any button is held.
8. **Swipe (Alt+Left/Right):** default **off**. If kept: require an explicit arm gesture held ≥ 300 ms, much higher speed threshold, one-shot with on-screen indicator, and never within 500 ms of hand-driven cursor movement.
9. **Mouse override:** while overridden, put the gesture state machine in *suppressed* (no `active_button` latching); on resume require the hand to re-arm (rule 3-4).

**Acceptance (measured with replay):**
* Negative recordings (fist open/close ×20, scroll-pose enter/exit ×20, peace/OK/thumbs-up, open-palm wave, rest, hand enters/leaves frame ×20, typing posture): **0 clicks, 0 wheel events, 0 key events**, total ≥ 5 min.
* Positive recordings (30 left pinches, 30 right pinches, 10 drags, 10 double-clicks): ≥ 95 % correct button, **0 wrong-button**, click-to-down latency ≤ 150 ms, click position within 4 px of pre-pinch cursor.
* Existing behaviours kept: rollback, drag break-out, freeze after release.

---

## 4. Phase 2 — Scroll by finger direction

Spec:
* **Pose:** index + middle extended and adjacent (`d_idx_mid < 0.28 palm`), ring + pinky folded. Do **not** require the thumb to be away (remove the `d_index>0.5 and d_middle>0.5` coupling that conflicts with the click logic). Use the Phase 1 pose classifier.
* **Direction:** vector from wrist to the mean of the index and middle tips; angle θ relative to image-up. `UP` if within ±40° of up, `DOWN` if within ±40° of down, else `NEUTRAL` (no scroll). Hysteresis ±8°. (Frames are mirrored by `tracker.py`; image-up/down are unaffected.)
* **State machine:** enter `SCROLL` after the pose is stable ≥ 150 ms; leave after it is lost ≥ 120 ms. While in `SCROLL`: cursor frozen, gaze inhibited, clicks and swipes blocked, nothing sent when `NEUTRAL`.
* **Rate:** fingers up = scroll up. Start ≈ 6 ticks/s, ramp to a max (≈ 20 ticks/s) over ≈ 1.2 s of holding, or scale by tilt angle; keep a float accumulator so fractional ticks are not lost; consider sub-notch wheel deltas (`WHEEL_DELTA/4`) for smoothness. All values are CLI/config parameters (`--scroll-speed`, `--invert-scroll` kept).
* **Sign convention:** `MOUSEEVENTF_WHEEL` positive `mouseData` = wheel forward = scroll **up**. Add a unit test with the fake `user32` asserting the signed `mouseData`.
* Remove the old hand-motion scroll so there is one unambiguous behaviour.
* Verify with a real trace that MediaPipe keeps tracking with fingers pointing **down**; if tracking drops there, report it and propose a fallback (e.g. a tilt-based "pointing sideways = stop" rule) rather than lowering thresholds blindly.

**Acceptance (replay + fake mouse):** fingers-up held 1 s -> ≥ 5 positive-delta wheel events; fingers-down -> negative; sideways/neutral -> 0; entering/leaving the pose -> ≤ 1 event and 0 clicks; cursor displacement during scroll = 0 px.

---

## 5. Phase 3 — Make the cursor land where the user looks

Do these **in order, re-running `--validate-gaze` after each**; keep a change only if median/p90 error improves (or stays equal with lower variance). Keep a results table in the PR.

1. **Baseline** (Phase 0.B): current code without calibration, then with `--calibrate`.
2. **Make calibration the default.** First run forces it; save a per-user **profile** (JSON): affine/regression weights, open-eye EAR baselines, camera index/resolution, screen size. Add a fast re-center (hold a key, look at the screen centre for 1.5 s) to absorb drift.
3. **Better calibration:** 9 points (3x3), ≥ 45 valid samples per point after a 0.6 s settle, reject blink/low-EAR samples and samples where head position moved more than a small threshold, per-point trimmed median. Fit with ridge regularisation, compute **leave-one-out error**; if LOO error > ~8 % of the screen diagonal, refuse and tell the user to redo (lighting, glasses glare, head moved).
4. **Head-pose terms** *(highest expected value)*: add features to the regression: eye-centre position in the image (mean of the four eye corners), inter-ocular distance (distance proxy), nose-tip offset relative to the eye-corner midpoint divided by inter-ocular distance (yaw proxy), vertical analogue (pitch proxy), eye-line angle (roll). Fit with ridge; keep only if validation error (not training error) improves, particularly after deliberately moving the head 3-5 cm between calibration and validation.
5. **Vertical channel:** compare against normalising the iris vertical offset by **eye width** (or by the corner line) instead of lid height; compare per-row validation error. Replace the single-pair EAR by a 6-point EAR and make the blink gate **relative to the user's baseline and to iris y** so looking down is not treated as a blink (G3).
6. **Capture resolution:** repeat the stare test at 640x480 vs 1280x720 (MJPG via `CAP_DSHOW`). If σ of `raw_rx`/`raw_ry` drops materially, adopt it; keep hand tracking on a downscaled copy if FPS falls below ~25. Move capture to a thread (latest-frame-wins) so inference time never adds queue latency.
7. **Tighten bias learning (G8):** learn from a click only if the fixation was stable (p85 scatter < radius) for ≥ 0.4 s **ending within 0.3 s before the click**, the click is within ~250 px of the gaze estimate, and cap the per-click step to ~25 px and the total to ~280 px; add slow decay toward 0 if no clicks for a minute.
8. **Snap-to-target (what turns "close" into "exact"):** after a gaze jump, find actionable UI elements near the landing point and move the cursor to the nearest element's centre if within ~120 px (toggle `--snap`, visual ring on snap). Use Windows UI Automation (`uiautomation`/`comtypes`; query elements by bounding rectangle, filter to buttons, links, menu items, tabs, checkboxes, edits). Never snap in the first 150 ms after the hand moved the cursor, never snap away from a target the hand already refined. Keep a hard time budget (< 15 ms) and cache.
9. **Debug overlay:** a transparent topmost click-through window showing the raw gaze dot, the median fixation ring, the dwell progress and the current bias. Without it nobody can see why the cursor went somewhere.
10. **Evaluate end-to-end** with a small target board (tkinter or HTML page, buttons 24, 32, 48 px, scattered, one highlighted at a time): measure hit-rate and time-to-hit for (a) gaze only, (b) gaze + snap, (c) gaze + hand refine.

**Acceptance targets (state honestly if not reached):**
* `--validate-gaze` after step 5: median error ≤ 100 px and p90 ≤ 200 px at 1080p / 24" / 60 cm, with **no row** (top/middle/bottom) worse than 1.5x the best row.
* After a deliberate 4 cm head move: median ≤ 150 px (head-pose terms working).
* Target board: with snap, ≥ 85 % first-jump hits on 32 px targets and ≥ 70 % on 24 px; gaze+hand ≥ 95 %.
* Expectation setting for the user: webcam gaze will not be pixel-accurate; the system's accuracy comes from gaze + snap + hand.

---

## 6. Phase 4 — Quality and hygiene

* **Delete or port the dead code:** `main.py`, `direct_mouse.py`, `classifier.py`, `ipc_client.py`, `tests/test_classifier.py` (ask the user whether the C++ engine path is still wanted; if not, remove and update README/requirements). No module may fail on import.
* **Fix the test suite:** correct `ROOT`, add `tools/synth.py` to the repo, add `conftest.py`, make `pytest -q` pass from a clean clone on Linux/CI using a fake `user32`. Add regression tests for every item in Sections 3-5 using the replay data.
* **Split `HandController.step()`**: `pose.py` (classification), `pinch.py` (FSM), `scroll.py`, `mode.py` (hand/gaze arbitration), `ballistics.py`; `step()` only orchestrates. Replace every frame-count constant with seconds.
* **Safety:** global hotkey (e.g. Ctrl+Alt+G) to pause/resume control and release buttons; `atexit` + signal handlers that release buttons; a visible on-screen state indicator (control active / paused / mouse override).
* **Physical-mouse detection:** keep the 6 px / 0.75 s drift test, optionally add a `WH_MOUSE_LL` hook using the existing `GFLW` `dwExtraInfo` tag / `LLMHF_INJECTED` flag for exact detection.
* **Performance:** log per-stage time (capture, hands, face, logic) every 5 s and end-to-end FPS; consider running FaceMesh every 2nd frame while in HAND mode (gaze is locked out then).
* **Multi-monitor / DPI:** test with a secondary monitor to the left/above the primary and at 125-150 % scaling; confirm calibration targets and `press_at` land on the right pixel.
* **Config:** one `config.toml`/JSON with all thresholds and a documented `--help`; profile file per user.
* **Docs:** a short README: install, first-run calibration, gestures table (pinch left/right, fist clutch, two-finger scroll up/down, optional swipe; no eye-action gestures), troubleshooting using the new trace/validation tools.

---

## 7. Parameters you may tune (and how to decide)

Never pick these from intuition. Derive them from the user's traces:
* pinch enter/exit/approach: from the distribution of `d_index` while touching vs resting (enter ≈ 1.3 x median touching value; exit ≈ 1.45 x enter).
* pose thresholds (folded/extended ratios): from labelled segments in the negative/positive recordings.
* fixation radius: ≈ 2 x the 85th-percentile distance-to-median during the stare segment.
* scroll rates: user preference, via CLI.

---

## 8. Required report format (after each phase)

1. What you changed (files/functions), in 5 bullets max.
2. Before/after table of the phase's metrics, from replay/validation output (paste raw numbers).
3. What you verified vs what you could not (camera/Windows/real traces).
4. Regressions checked (list the old behaviours you re-tested).
5. Open questions for the user.

---

## 9. What the user must provide (ask for these)

Short recordings with the new `--trace` (hand landmarks included), each 20-30 s:
1. *Negative gestures:* fist open/close; two-finger pose enter/exit; peace sign, OK sign, thumbs-up; open-palm wave; hand resting; hand entering/leaving the frame; hand near keyboard (typing).
2. *Positive gestures:* 30 left pinches, 30 right pinches, 10 drags, 10 double-clicks, two-finger scroll up and down.
3. *Gaze:* stare at one point 20 s; look around the screen edges; run `--validate-gaze` with and without head movement.
4. Setup facts: screen size and resolution, viewing distance, webcam model, lighting, glasses (yes/no), left- or right-handed, whether the C++ engine is still used.

---

## Product-direction override — 2026-10-30

This historical fix guide was written around a hand + gaze prototype that included optional wink actions. The current product plan is now **hand-gesture-first, gaze-pointer-only, voice-command-enabled**. Preserve useful gaze measurement/calibration work, but apply these overrides before using this guide for implementation:

- Hand gestures remain the primary control. Keep the pose/pinch/scroll safety work and existing direct hand interactions.
- Gaze may estimate and smoothly position the pointer only. Do not use EAR/wink/blink/squint detection to click, scroll, activate, deactivate or trigger shortcuts. The S4 wink-click example is legacy research material, not an implementation instruction.
- Voice is a separate local speech-to-command adapter. Initially recognise only “click” / “click it” through a deterministic allow-list and execute at most one click at a fresh, stable pointer target positioned by gaze or hand.
- The pointer arbiter must enforce physical mouse override > active hand control > gaze tracking. Voice does not move the pointer. A pointer-source change invalidates a pending target.
- Use push-to-talk or an explicitly enabled listening session, visible listening status, no raw-audio retention/upload and fail-closed handling for unknown/ambiguous phrases.
- Update the old hygiene checklist wording “optional swipe/winks” to “optional swipe; no eye-action gestures in current scope”.

This amendment supersedes conflicting wink-related advice in this historical guide without deleting its probes, measurements or code archaeology. See [11_MULTIMODAL_INTERACTION_PLAN.md](./11_MULTIMODAL_INTERACTION_PLAN.md).
