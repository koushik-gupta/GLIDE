# GestureFlow — Reference Snippets & Coding Rules for the AI

Reference implementations for the fixes in `GESTUREFLOW_FIX_INSTRUCTIONS.md`.
**Status:** S1-S7 pass 20 unit/integration tests (Python 3.12, synthetic landmarks, no webcam/Windows). S8 is untested.
**Use them as references, not as drop-ins:** re-derive every numeric threshold from the user's recorded traces. Adapt names to the repo; keep the behaviour.

## Coding rules (apply to every change)
1. **Pure core, thin shell.** Gesture/gaze logic = pure functions/classes taking `(t, values)` and returning events. No camera, no Win32, no globals inside. The loop and OS calls are a thin wrapper.
2. **Time, not frames.** Every duration is seconds from a capture timestamp (`perf_counter` taken right after the camera read). Suffix units in names: `_s`, `_px`, `_palm`, `_deg`.
3. **Isotropic units.** Convert normalised landmarks to pixels (`x*W`, `y*H`) before any distance; express hand distances in palm lengths.
4. **Hysteresis + debounce on every threshold** (enter != exit; confirm window). Never a single threshold on a noisy value.
5. **Gate, don't hope.** Any action needs: right pose, armed, recent open-before-close, stable confirm window. Log the reason whenever an action is suppressed.
6. **Explicit state machines** (named states, one transition function). Every DOWN must have an UP; assert it.
7. **Never delete information silently.** No per-frame deadzone on deltas (use a leash); no dropped samples that don't count against continuity.
8. **Inject the clock and the mouse.** Tests drive time and read a `FakeMouse` event list; no `sleep` in logic.
9. **Measure, then change.** Record a trace, replay it, tabulate before/after. Revert any change that does not improve its metric.
10. **Integration test every unit.** All unit tests of S2 passed while the full pipeline never clicked (see S1/S2 traps). Always replay a full trace end to end.
11. **Determinism:** seed all RNG; guard divisions (`max(x,1e-6)`); clamp outputs; no NaN reaching the OS.
12. **Document the derivation** of each threshold in a comment (which trace, which percentile).

## Common imports
```python
import math
from collections import deque
import numpy as np

def dist(a, b):
    return math.hypot(a[0] - b[0], a[1] - b[1])
```

## S1 — hold filter + pose
> TRAPS found by testing: (1) debounce only states that DISABLE things (`fast_to`), never the click-capable one, or you add latency while the user acts. (2) A thumb-index pinch with 3 fingers extended looks exactly like an open palm; classify it NEUTRAL.

```python
class HoldFilter:
    """Value changes only after a NEW candidate persisted for hold_s seconds (time-based debounce).
    fast_to: candidates that are adopted IMMEDIATELY (e.g. the click-capable pose). Debounce the states that
    DISABLE things, never the ones that enable them, or you add latency exactly when the user is acting."""
    def __init__(self, initial, hold_s=0.12, fast_to=()):
        self.value, self.hold_s, self.fast_to = initial, hold_s, tuple(fast_to)
        self._cand, self._since = initial, None

    def update(self, candidate, t):
        if candidate in self.fast_to:
            self.value, self._cand, self._since = candidate, candidate, None
        elif candidate == self.value:
            self._cand, self._since = candidate, None
        elif candidate != self._cand:
            self._cand, self._since = candidate, t
        elif t - self._since >= self.hold_s:
            self.value, self._since = candidate, None
        return self.value


FINGERS = {"index": (5, 8), "middle": (9, 12), "ring": (13, 16), "pinky": (17, 20)}   # (mcp, tip)

def palm_len(p):
    """p = list of (x_px, y_px) in ISOTROPIC pixels (landmark.x * W, landmark.y * H). Never use normalised coords."""
    return max(dist(p[0], p[9]), 1.10 * dist(p[5], p[17]), 1e-6)

def finger_state(p, mcp, tip, P, ext=1.5):
    r_tip, r_mcp = dist(p[tip], p[0]) / P, dist(p[mcp], p[0]) / P     # distance from WRIST: rotation invariant
    return "folded" if r_tip < r_mcp else ("extended" if r_tip > ext else "half")

def raw_pose(p, approach=0.51, ext=1.5, adj=0.28):
    P = palm_len(p)
    st = {n: finger_state(p, m, t, P, ext) for n, (m, t) in FINGERS.items()}
    if all(s == "folded" for s in st.values()):
        return "FIST"
    # TRAP: a thumb-index pinch with the other 3 fingers extended looks exactly like an open palm.
    # If the thumb is approaching index/middle, the hand is click-capable: never classify it as OPEN_PALM/SCROLL.
    if min(dist(p[4], p[8]), dist(p[4], p[12])) / P < approach:
        return "NEUTRAL"
    if st["index"] == st["middle"] == "extended" and st["ring"] == st["pinky"] == "folded" \
            and dist(p[8], p[12]) / P < adj:
        return "SCROLL"
    if all(s == "extended" for s in st.values()):
        return "OPEN_PALM"
    return "NEUTRAL"
```

## S2 — click arbiter
> TRAPS: re-arm only when LEAVING FIST/SCROLL (re-arming on every pose change erased the open-history and a real pinch never clicked). Un-debounced `pose_raw` blocks commit; debounced `pose` drives release. Call `rearm(t)` when the hand appears. Right-click needs a margin (0.85) AND the index clearly away.

```python
class ClickArbiter:
    """Pure state machine (no camera, no Win32). Feed every frame; returns an event or None:
       ("L_DOWN", onset_t) | ("L_UP", None) | ("R_DOWN", onset_t) | ("R_UP", None)"""
    def __init__(self, enter=0.30, exit_k=1.45, approach_k=1.7, confirm_s=0.09, release_s=0.07,
                 open_window_s=0.6, arm_s=0.25, right_ratio=0.85, right_min_idx=0.6):
        self.enter, self.exit, self.approach = enter, enter * exit_k, enter * approach_k
        self.confirm_s, self.release_s, self.open_window_s = confirm_s, release_s, open_window_s
        self.arm_s, self.right_ratio, self.right_min_idx = arm_s, right_ratio, right_min_idx
        self.held = None                       # None | "L" | "R"
        self._arm_until = 0.0
        self._open_t = {"L": -1e9, "R": -1e9}  # last time each pinch pair was clearly open
        self._cand, self._cand_since, self._rel_since, self._pose = None, 0.0, None, None

    def rearm(self, t, delay=None):
        self._arm_until = max(self._arm_until, t + (self.arm_s if delay is None else delay))
        self._open_t = {"L": -1e9, "R": -1e9}  # must be seen OPEN again before the next click
        self._cand = None

    def _release(self, t):
        ev = (f"{self.held}_UP", None)
        self.held, self._rel_since = None, None
        self.rearm(t, delay=0.05)
        return ev

    def update(self, t, d_idx, d_mid, pose, pose_raw=None):
        """pose = debounced pose (used for release); pose_raw = this frame's un-debounced pose (blocks commit).
        Call rearm(t) yourself when the hand (re)appears."""
        pose_raw = pose if pose_raw is None else pose_raw
        if pose != self._pose:                 # re-arm only when LEAVING a pose in which clicking is forbidden.
            if self._pose in ("FIST", "SCROLL"):   # TRAP: re-arming on EVERY change erases the open-history while a
                self.rearm(t)                      # genuine pinch is starting, and the click never fires.
            self._pose = pose
        d = {"L": d_idx, "R": d_mid}
        for k in "LR":
            if d[k] >= self.approach:
                self._open_t[k] = t
        if self.held:                          # ---- release path
            k = self.held
            if pose == "FIST" or d[k] >= self.approach:
                return self._release(t)
            if d[k] > self.exit:
                if self._rel_since is None:
                    self._rel_since = t
                elif t - self._rel_since >= self.release_s:
                    return self._release(t)
            else:
                self._rel_since = None
            return None
        if t < self._arm_until or pose != "NEUTRAL" or pose_raw != "NEUTRAL":   # ---- commit path (gated)
            self._cand = None
            return None
        cand = "R" if (d_mid < self.right_ratio * d_idx and d_idx > self.right_min_idx) else "L"
        if d[cand] < self.enter and (t - self._open_t[cand]) <= self.open_window_s:
            if cand != self._cand:
                self._cand, self._cand_since = cand, t
            elif t - self._cand_since >= self.confirm_s:
                self.held, self._cand, self._rel_since = cand, None, None
                onset = min(max(self._open_t[cand], t - 0.35), t - 0.03)   # for cursor rollback
                return (f"{cand}_DOWN", onset)
        else:
            self._cand = None
        return None
```

## S3 — scroll by finger direction
> Wheel: positive `mouseData` = scroll UP. Negative values must be two's-complement DWORDs. Accumulate fractional notches; `int()` truncates toward 0 so up/down stay symmetric.

```python
def finger_angle_deg(p):
    """Direction of the index+middle fingers. 0 = image-up, 90 = image-right, 180 = image-down."""
    vx = (p[8][0] + p[12][0]) / 2 - p[0][0]
    vy = (p[8][1] + p[12][1]) / 2 - p[0][1]
    return math.degrees(math.atan2(vx, -vy)) % 360

def _ang_dist(a, b):
    d = abs(a - b) % 360
    return min(d, 360 - d)

def scroll_direction(theta, prev, half=40.0, hyst=8.0):
    """+1 up, -1 down, 0 neutral. Hysteresis stops flicker at the boundary."""
    up, down = _ang_dist(theta, 0), _ang_dist(theta, 180)
    if prev == +1 and up <= half + hyst:
        return +1
    if prev == -1 and down <= half + hyst:
        return -1
    return +1 if up <= half else (-1 if down <= half else 0)

class Scroller:
    """Returns a signed WHEEL delta per frame (positive = scroll UP, multiples of `step`; 120 = one notch)."""
    def __init__(self, enter_s=0.15, exit_s=0.12, base_hz=6.0, max_hz=20.0, ramp_s=1.2, step=30):
        self.enter_s, self.exit_s, self.base, self.max, self.ramp_s, self.step = enter_s, exit_s, base_hz, max_hz, ramp_s, step
        self.active = False                    # True => cursor frozen, gaze/clicks/swipes blocked
        self._pose_since = self._lost_since = None
        self._dir, self._dir_since, self._acc, self._t = 0, 0.0, 0.0, None

    def update(self, t, pose, theta):
        dt = 0.0 if self._t is None else min(0.1, t - self._t)
        self._t = t
        if pose == "SCROLL":
            self._lost_since = None
            self._pose_since = self._pose_since if self._pose_since is not None else t
            if not self.active and t - self._pose_since >= self.enter_s:
                self.active, self._dir = True, 0
        else:
            self._pose_since = None
            if self.active:
                self._lost_since = self._lost_since if self._lost_since is not None else t
                if t - self._lost_since >= self.exit_s:
                    self.active = False
        if not (self.active and pose == "SCROLL"):
            self._dir, self._acc = 0, 0.0
            return 0
        new = scroll_direction(theta, self._dir)
        if new != self._dir:
            self._dir, self._dir_since, self._acc = new, t, 0.0
        if new == 0:
            return 0
        rate = self.base + (self.max - self.base) * min(1.0, (t - self._dir_since) / self.ramp_s)   # notches/s
        self._acc += new * rate * dt                                                              # notches
        n = int(self._acc * 120 / self.step)                                                      # truncates toward 0
        self._acc -= n * self.step / 120
        return n * self.step

def wheel_dword(delta):            # SendInput mouseData is a DWORD: negative deltas must be two's complement
    return delta & 0xFFFFFFFF

def dword_to_signed(v):
    return v - (1 << 32) if v & 0x80000000 else v
```

## S4 — eyes: 6-point EAR, per-row baseline
> Fixed EAR thresholds call 'looking down' a blink (lids lower). Baseline per gaze row, 75th percentile ignores blinks. Pass WINK through `HoldFilter(hold_s=0.25)` before acting. Pixels must be isotropic (x*W, y*H).

```python
R_EYE = (33, 160, 158, 133, 153, 144)    # subject's right eye (image-left in a non-mirrored frame)
L_EYE = (362, 385, 387, 263, 373, 380)

def ear6(P, idx):
    """P: landmarks in ISOTROPIC pixels. Standard 6-point EAR (two vertical pairs / width)."""
    p1, p2, p3, p4, p5, p6 = (P[i] for i in idx)
    return (dist(p2, p6) + dist(p3, p5)) / (2.0 * max(dist(p1, p4), 1e-6))

class EarBaseline:
    """Open-eye EAR per gaze ROW. Looking down legitimately lowers EAR; a fixed threshold calls that a blink."""
    def __init__(self, buckets=3, maxlen=240, min_n=30):
        self.n, self.min_n = buckets, min_n
        self.h = [deque(maxlen=maxlen) for _ in range(buckets)]

    def _b(self, row01):
        return min(self.n - 1, max(0, int(row01 * self.n)))

    def add(self, ear, row01):
        self.h[self._b(row01)].append(ear)

    def base(self, row01):
        h = self.h[self._b(row01)]
        pool = h if len(h) >= self.min_n else [e for hh in self.h for e in hh]
        return float(np.percentile(pool, 75)) if len(pool) >= self.min_n else 0.28   # 75th pct ignores ~5 % blinks

def classify_eyes(r_left, r_right, blink=0.65, wink=0.55, other=0.85):
    """r_* = ear / baseline. Feed the result through HoldFilter(hold_s=0.25) before acting on a WINK."""
    if r_left < blink and r_right < blink:
        return "BLINK"
    if r_left < wink and r_right > other:
        return "WINK_L"
    if r_right < wink and r_left > other:
        return "WINK_R"
    return "OPEN"
```

## S5 — gaze regression
> Standardise before ridge. Judge calibration by leave-one-out error and by validation AFTER moving the head, never by training residual. Head features help only if they correlate with real head pose: verify on real data.

```python
class Standardizer:
    def fit(self, X):
        X = np.asarray(X, float)
        self.mu, self.sd = X.mean(0), np.maximum(X.std(0), 1e-6)
        return self

    def __call__(self, X):
        return (np.asarray(X, float) - self.mu) / self.sd

def ridge_fit(Xs, Y, lam=0.05):
    """Xs MUST be standardised (else lam penalises features unevenly). Intercept is not penalised."""
    Xb = np.c_[Xs, np.ones(len(Xs))]
    reg = lam * np.eye(Xb.shape[1]); reg[-1, -1] = 0.0
    return np.linalg.solve(Xb.T @ Xb + reg, Xb.T @ np.asarray(Y, float))

def ridge_predict(W, Xs):
    return np.c_[Xs, np.ones(len(Xs))] @ W

def loo_error_px(X, Y, lam=0.05):
    """Leave-one-out error: the honest calibration quality (training residual flatters you)."""
    X, Y, errs = np.asarray(X, float), np.asarray(Y, float), []
    for i in range(len(X)):
        keep = np.arange(len(X)) != i
        sd = Standardizer().fit(X[keep])
        W = ridge_fit(sd(X[keep]), Y[keep], lam)
        errs.append(np.linalg.norm(ridge_predict(W, sd(X[i:i + 1]))[0] - Y[i]))
    return float(np.mean(errs))

def px_to_deg(px, diag_in, res_wh, dist_mm):
    px_mm = diag_in * 25.4 / math.hypot(*res_wh)
    return math.degrees(math.atan(px * px_mm / dist_mm))

def gaze_report(errs_px, rows):
    """errs_px: per-sample errors; rows: 0/1/2 (top/mid/bottom) per sample."""
    e, r = np.asarray(errs_px), np.asarray(rows)
    out = {"median": float(np.median(e)), "p90": float(np.percentile(e, 90))}
    for k, name in enumerate(("top", "mid", "bottom")):
        if (r == k).any():
            out[name] = float(np.median(e[r == k]))
    return out
```

## S6 — bias learner
> Learn only from clicks made while gaze was steady, fresh (<0.3 s) and near the cursor. Cap per-click step and total, decay when idle.

```python
class BiasLearner:
    def __init__(self, eta=0.25, step_cap=25.0, total_cap=280.0, max_click_err=250.0, p85_max=120.0, fresh_s=0.3):
        self.eta, self.step_cap, self.total_cap = eta, step_cap, total_cap
        self.max_click_err, self.p85_max, self.fresh_s = max_click_err, p85_max, fresh_s
        self.bx = self.by = 0.0
        self.last_click_t = 0.0

    def update(self, t, click_xy, fix_median, fix_p85, fix_end_t):
        """Learn only from a click made while the gaze was STEADY and RECENT, and close to the cursor."""
        if fix_p85 > self.p85_max or (t - fix_end_t) > self.fresh_s:
            return False
        ex = click_xy[0] - (fix_median[0] + self.bx)
        ey = click_xy[1] - (fix_median[1] + self.by)
        if math.hypot(ex, ey) > self.max_click_err:
            return False
        sx, sy = self.eta * ex, self.eta * ey
        n = math.hypot(sx, sy)
        if n > self.step_cap:
            sx, sy = sx * self.step_cap / n, sy * self.step_cap / n
        self.bx, self.by = self.bx + sx, self.by + sy
        n = math.hypot(self.bx, self.by)
        if n > self.total_cap:
            self.bx, self.by = self.bx * self.total_cap / n, self.by * self.total_cap / n
        self.last_click_t = t
        return True

    def tick(self, t, dt, idle_after_s=60.0, tau_s=120.0):
        if t - self.last_click_t > idle_after_s:
            k = math.exp(-dt / tau_s)
            self.bx, self.by = self.bx * k, self.by * k
```

## S7 — trace + replay
> Assert on the FakeMouse event stream, never on the screen. Replay must call the SAME step code the live loop calls.

```python
import csv

class FakeMouse:
    """Records every OS-level action so tests assert on the event stream, never on the screen."""
    def __init__(self):
        self.events = []
    def move_to(self, x, y):       self.events.append(("move", round(x), round(y)))
    def press_at(self, b, x, y):   self.events.append(("down", b, round(x), round(y)))
    def mouse_up(self, b):         self.events.append(("up", b))
    def scroll_delta(self, d):     self.events.append(("wheel", d))
    def count(self, kind):         return sum(1 for e in self.events if e[0] == kind)

def load_trace(path, n_hand=21):
    """Rows -> dicts with t, W, H, hand=[(x_px,y_px)...] (None if absent). Trace columns: t,W,H,h0x,h0y,...,h20y"""
    rows = []
    with open(path, newline="") as f:
        for r in csv.DictReader(f):
            W, H = float(r["W"]), float(r["H"])
            hand = None
            if r.get("h0x", "") != "":
                hand = [(float(r[f"h{i}x"]) * W, float(r[f"h{i}y"]) * H) for i in range(n_hand)]
            rows.append({"t": float(r["t"]), "W": W, "H": H, "hand": hand})
    return rows

def replay(rows, step_fn):
    for r in rows:
        step_fn(r["t"], r["hand"])      # step_fn drives the SAME code the live loop uses
```

## S8 — UI Automation snap (UNTESTED, Windows only)
> UNTESTED, Windows-only. UI Automation calls are slow (10-50 ms each): run in a worker thread, cache by window, snap only if the hand has not moved the cursor since. Verify API names against the installed `uiautomation` version.

```python
def snap_target(x, y, radius=120, budget_s=0.015, rings=(40, 80, 120), n_dirs=8):
    import time
    import uiautomation as auto            # pip install uiautomation  (verify API names against your installed version)
    ACTIONABLE = {"ButtonControl", "HyperlinkControl", "MenuItemControl", "TabItemControl",
                  "CheckBoxControl", "RadioButtonControl", "ListItemControl", "EditControl", "ComboBoxControl"}
    t0, best = time.perf_counter(), None
    pts = [(x, y)] + [(x + r * math.cos(2 * math.pi * i / n_dirs), y + r * math.sin(2 * math.pi * i / n_dirs))
                      for r in rings for i in range(n_dirs)]
    for px, py in pts:
        if time.perf_counter() - t0 > budget_s:
            break
        c = auto.ControlFromPoint(int(px), int(py))
        if c is None or c.ControlTypeName not in ACTIONABLE or not c.IsEnabled:
            continue
        r = c.BoundingRectangle
        cx, cy = (r.left + r.right) / 2, (r.top + r.bottom) / 2
        d = math.hypot(cx - x, cy - y)
        if d <= radius and (best is None or d < best[0]):
            best = (d, cx, cy)
    return (best[1], best[2]) if best else None
```

## Test patterns worth copying
* **Scenario tests:** build a distance/pose sequence (`open -> close -> hold -> open`) and assert the exact event list, e.g. `["L_DOWN","L_UP"]`.
* **Negative tests first:** already-closed hand, fist, pose-change closing, hovering at the threshold (<=3 events, DOWN count - UP count in {0,1}).
* **Invariant tests:** no click in any non-NEUTRAL pose; every DOWN has an UP; scroll sign matches finger direction; zero cursor motion while scrolling.
* **Generalisation tests for gaze:** calibrate with one head pose, validate with another; leave-one-out must flag a corrupted point.
* **End-to-end replay:** CSV trace -> same step function as live -> `FakeMouse` -> count events.

## Definition of done (per item)
- [ ] Metric defined, baseline recorded, after-value recorded (raw numbers pasted)
- [ ] Negative and positive replay sets pass (0 false actions / >=95 % correct)
- [ ] Unit + end-to-end tests added and green from a clean clone
- [ ] No frame-count constants, no normalised-coordinate distances, no single-threshold triggers
- [ ] Stated plainly what was NOT verified (real camera / Windows / real traces)

---

## Scope warning — legacy eye-action snippets (2026-10-30)

S4 below contains EAR baseline and wink-classification reference code from an earlier experiment. **Do not wire its WINK / BLINK outputs to product actions.** The current product direction excludes wink-click, blink-click, squint, eyelid action and gaze-dwell activation. Natural blinking must never issue an action. The gaze subsystem may use appropriate eye landmarks for gaze estimation and quality handling, but its only output to the pointer arbiter is a calibrated/smoothed pointer position plus confidence/validity.

Voice is a separate command subsystem, not part of S4/S5 gaze estimation and not part of the hand landmark classifier. Start with local/offline recognition and a deterministic “click” / “click it” allow-list. Dispatch only one action at a fresh, stable gaze- or hand-positioned target after source-ownership and safety checks.

The snippets remain preserved as historical/research material; this scope notice supersedes their older wink-action examples. See [11_MULTIMODAL_INTERACTION_PLAN.md](./11_MULTIMODAL_INTERACTION_PLAN.md).
