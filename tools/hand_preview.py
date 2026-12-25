"""Virtual hand pointer comparison. No desktop input or IPC."""
import argparse
import csv
from dataclasses import asdict, replace
from datetime import datetime
import json
from pathlib import Path
import time

import cv2
import numpy as np

from head_preview import H, W, TARGETS, Trial, JitterTest, pixel, unique_path
from hand_tracking import HandPointer, MODES, Settings
from tracker import HybridTracker

TITLE = "GLIDE | Hand lab - virtual only"
CHAINS = ((0, 1, 2, 3, 4), (0, 5, 6, 7, 8), (5, 9, 10, 11, 12),
          (9, 13, 14, 15, 16), (13, 17, 18, 19, 20), (17, 0))


class PinchCalibration:
    """Use the settled second of each pose to estimate a session threshold."""
    def __init__(self, now):
        self.start = now
        self.prompt = "OPEN thumb and index"
        self.opened = []
        self.closed = []

    def sample(self, now, p):
        elapsed = now - self.start
        if elapsed >= 4:
            return True
        if elapsed >= 2:
            self.prompt = "PINCH thumb and index and hold. Keep middle finger away."
        if elapsed % 2 >= 1 and p.state == "tracking":
            if p.blocker == "pinch landmarks outside frame":
                return False
            if elapsed < 2:
                self.opened.append(p.distance)
            elif not p.blocker:
                self.closed.append(p.distance)
        return False

    def summary(self):
        if min(len(self.opened), len(self.closed)) < 5:
            return dict(threshold=None, reason="Too few clear samples. Repeat K with fingers visible.")
        low = float(np.percentile(self.closed, 85))
        high = float(np.percentile(self.opened, 15))
        threshold = min(.4, high / 1.7, max(.16, low + .06))
        if threshold < low + .025 or threshold < .16:
            return dict(threshold=None, reason="Open and closed readings overlap. Repeat K.")
        return dict(threshold=round(threshold, 3), closed_p85=low, open_p15=high)


class PinchTrial:
    def __init__(self, now):
        self.start = now
        self.counts = [0] * 5
        self.unprompted = self.frames = self.valid = 0
        self.prompt = "OPEN"
        self.diagnostics = [dict(min_ratio=None, blocked={}, closing_frames=0) for _ in range(5)]

    def sample(self, now, valid, clicked, pointer=None):
        elapsed = now - self.start
        if elapsed >= 15:
            return True
        i = int(elapsed // 3)
        close = elapsed % 3 >= 1.5
        self.prompt = f"{i+1}/5   " + ("PINCH ONCE" if close else "OPEN")
        self.frames += 1
        self.valid += int(valid)
        if close and valid and pointer is not None:
            diag = self.diagnostics[i]
            if diag["min_ratio"] is None or pointer.distance < diag["min_ratio"]:
                diag["min_ratio"] = round(pointer.distance, 4)
            if pointer.blocker:
                counts = diag["blocked"]
                counts[pointer.blocker] = counts.get(pointer.blocker, 0) + 1
            if pointer.pinch.state == "closing":
                diag["closing_frames"] += 1
        if clicked:
            if close:
                self.counts[i] += 1
            else:
                self.unprompted += 1
        return False

    def summary(self):
        return dict(diagnostics=self.diagnostics, prompt_counts=self.counts, missed=self.counts.count(0),
                    exactly_once_pct=20 * self.counts.count(1),
                    extras=sum(max(0, n-1) for n in self.counts),
                    unprompted=self.unprompted, valid_frames=self.valid, total_frames=self.frames)


class DragBoard:
    """Virtual targets. A cancelled drag restores the original tile position."""
    def __init__(self):
        self.centers = [(W//2, H//2), (185, 170), (185, 370)]
        self.selected = None
        self.colors = [0, 1, 2]
        self.message = "Pinch a card to select. Hold and move to drag. D resets."
        self.grab = None

    def cancel(self):
        if self.grab is not None:
            self.centers[self.grab] = self.original
            self.grab = None
            self.message = "Cancelled. Open your fingers to rearm."

    def update(self, pointer):
        x, y = pixel(pointer.xy)
        event = pointer.action
        if event in ("press", "right_press"):
            self.grab = next((i for i in reversed(self.order())
                              if abs(x-self.centers[i][0]) <= 67 and abs(y-self.centers[i][1]) <= 39), None)
            if self.grab is not None:
                self.original = self.centers[self.grab]
                self.offset = self.original[0]-x, self.original[1]-y
        if event in ("drop", "left_click", "right_click"):
            if self.grab is not None:
                self.selected = self.grab
                if event == "right_click":
                    self.colors[self.grab] = (self.colors[self.grab]+1) % 3
            self.message = event.replace("_", " ").title()
            if event == "drop" and self.grab is not None:
                cx, cy = self.centers[self.grab]
                if abs(cx-768) <= 54 and abs(cy-270) <= 51:
                    self.message = "Delivered to target!"
            self.grab = None
        elif pointer.button is None:
            self.cancel()
        elif pointer.dragging and self.grab is not None:
            self.centers[self.grab] = (max(68, min(W-68, x+self.offset[0])),
                                       max(110, min(H-110, y+self.offset[1])))

    def order(self):
        top = self.grab if self.grab is not None else self.selected
        return [i for i in range(3) if i != top] + ([] if top is None else [top])

    def paint(self, panel):
        cv2.rectangle(panel, (646, 179), (890, 361), (62, 76, 46), -1)
        cv2.rectangle(panel, (646, 179), (890, 361), (112, 205, 142), 2)
        cv2.putText(panel, "DROP HERE", (713, 164), 0, .6, (112, 205, 142), 1, cv2.LINE_AA)
        for i in self.order():
            x, y = self.centers[i]
            color = [(204, 111, 69), (169, 86, 153), (45, 120, 195)][self.colors[i]]
            cv2.rectangle(panel, (x-67, y-39), (x+67, y+39), color, -1)
            if i == self.grab or i == self.selected:
                cv2.rectangle(panel, (x-67, y-39), (x+67, y+39), (225, 245, 255), 3)
            cv2.putText(panel, f"CARD  {i+1}", (x-43, y+8), 0, .65, (255, 255, 255), 2, cv2.LINE_AA)


def draw(frame, p, trial, hint, fps, elapsed_ms, board=None):
    panel = np.full((H, W, 3), (32, 24, 18), np.uint8)
    if board is not None and trial is None:
        board.paint(panel)
        if p.state == "tracking" and p.button:
            hint = "Dragging - open to drop" if p.dragging else f"Holding {p.button} - open to click"
    if isinstance(trial, Trial):
        cv2.circle(panel, pixel(TARGETS[trial.index]), trial.hit_radius_px, (50, 190, 255), 2)
    if isinstance(trial, (PinchTrial, PinchCalibration)) and p.state == "tracking":
        hint = trial.prompt
    color = (115, 236, 153) if p.state == "tracking" else (160, 160, 160)
    cv2.circle(panel, pixel(p.xy), 9, color, -1)
    if p.button:
        cv2.circle(panel, pixel(p.xy), 21, (80, 185, 255), 3)
    if isinstance(trial, (PinchTrial, PinchCalibration)) and p.blocker and p.distance is not None:
        hint += "   Check " + p.blocker
    gesture = "dragging" if p.dragging else (p.button or p.pinch.state)
    speed = "Fine" if p.precision else "Normal"
    labels = [(26, f"{p.mode.upper()}   {p.state.upper()}    {fps:.1f} FPS   Camera + tracking {elapsed_ms:.1f} ms"),
              (51, f"Pinch {gesture}  Ratio {p.distance or 0:.2f}/{p.cfg.pinch_ratio:.2f}   Dead zone {p.radius or 0:.3f}   Gain {p.cfg.sensitivity:.1f}  {speed}"),
              (H-54, hint), (H-30, "1 Tip   2 PIP   3 MCP   4 Palm   5 Weighted   M Cycle   +/- Gain   C Center   R Neutral"),
              (H-9, "D Reset cards   J Jitter   T Targets    K Calibrate pinch   P Pinch    Space Clutch   F Precision   Q Quit    |    Virtual only")]
    for y, label in labels:
        cv2.putText(panel, label, (15, y), cv2.FONT_HERSHEY_SIMPLEX, .53, (230, 235, 240), 1, cv2.LINE_AA)
    cam = np.zeros((H, 480, 3), np.uint8)
    if frame.frame_bgr is not None and frame.is_usable:
        img = frame.frame_bgr.copy()
        if p.points is not None:
            pts = np.rint(p.points[:, :2]).astype(np.int32)
            for chain in CHAINS:
                cv2.polylines(img, [pts[list(chain)]], False, (175, 210, 90), 2)
            for point in pts:
                cv2.circle(img, point, 4, color, -1)
            cv2.circle(img, tuple(np.rint(p.raw).astype(int)), 5, (255, 155, 70), -1)
            cv2.circle(img, tuple(np.rint(p.filtered).astype(int)), 10, (0, 220, 255), 2)
        scale = min(480 / frame.frame_w, H / frame.frame_h)
        small = cv2.resize(img, None, fx=scale, fy=scale)
        h, w = small.shape[:2]
        cam[(H-h)//2:(H-h)//2+h, (480-w)//2:(480-w)//2+w] = small
    return np.hstack((cam, panel))


def run(args):
    p = HandPointer(args.mode, Settings(**{k: getattr(args, k) for k in asdict(Settings())}))
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    trace = unique_path(args.results_dir, "hand_" + stamp, ".csv")
    summary = unique_path(args.results_dir, "hand_" + stamp, ".json")
    tracker = HybridTracker(camera_index=args.camera, enable_face=False, enable_hands=True, max_hands=1,
                            hand_edge_padding=not getattr(args, "no_edge_padding", False))
    board = DragBoard()
    reports = []
    stats = {}
    trial = None
    clutch = False
    fps = 0.
    hint = board.message
    opened = False
    try:
        if not tracker.start():
            raise RuntimeError("Cannot open camera. Close other GLIDE sessions.")
        cv2.namedWindow(TITLE, cv2.WINDOW_NORMAL)
        opened = True
        cv2.resizeWindow(TITLE, 1200, 450)
        with trace.open("x", newline="", encoding="utf8") as fh:
            writer = csv.writer(fh)
            writer.writerow("seconds,mode,state,hand,raw_x,raw_y,filtered_x,filtered_y,x,y,palm_px,dead_zone,pinch_ratio,pinch_state,event,fps,processing_ms,gain,precision,test,threshold,depth_gap,blocker,prompt,loss_reason,button,dragging,action".split(","))
            start = prev = time.perf_counter()
            while True:
                before = time.perf_counter()
                frame = tracker.read_with_status(run_face=False, flip_horizontal=True)
                p.update(frame, time.perf_counter(), clutch)
                now = time.perf_counter()
                ms = (now - before) * 1000
                if now > prev:
                    fps = 1 / (now-prev) if not fps else .9 * fps + .1 / (now-prev)
                active = p.state == "tracking"
                totals = stats.setdefault(p.mode, dict(frames=0, tracked=0, lost=0, pinches=0, seconds=0.))
                totals["frames"] += 1
                totals["tracked"] += int(active)
                totals["lost"] += int(p.state == "lost")
                if p.loss_reason:
                    reasons = totals.setdefault("loss_reasons", {})
                    reasons[p.loss_reason] = reasons.get(p.loss_reason, 0) + 1
                totals["pinches"] += int(p.clicked)
                totals["seconds"] += now - prev
                prev = now
                if trial is None:
                    board.update(p)
                    if p.action or p.state == "lost":
                        hint = board.message
                    if p.action:
                        actions = totals.setdefault("actions", {})
                        actions[p.action] = actions.get(p.action, 0) + 1
                point = p.xy if active else None
                name = type(trial).__name__ if trial else ""
                writer.writerow([now-start, p.mode, p.state, p.side,
                                 *(p.raw if p.raw is not None else ("", "")),
                                 *(p.filtered if p.filtered is not None else ("", "")),
                                 *p.xy, p.scale, p.radius, p.distance, p.pinch.state, int(p.clicked),
                                 fps, ms, p.cfg.sensitivity, p.precision, name, p.cfg.pinch_ratio, p.depth_gap, p.blocker,
                                 getattr(trial, "prompt", ""), p.loss_reason, p.button, p.dragging, p.action])
                if trial:
                    if isinstance(trial, PinchCalibration):
                        done = trial.sample(now, p)
                    elif isinstance(trial, PinchTrial):
                        done = trial.sample(now, active, p.clicked, p)
                    else:
                        done = trial.sample(now, point)
                    if done:
                        result = trial.detailed_summary() if isinstance(trial, Trial) else trial.summary()
                        for field in ("motion_range_p05_p95", "yaw_std_deg", "pitch_std_deg"):
                            result.pop(field, None)
                        report = dict(test=name, mode=p.mode, precision=p.precision, settings=asdict(p.cfg), **result)
                        reports.append(report)
                        print(json.dumps(report), flush=True)
                        if isinstance(trial, PinchCalibration):
                            if result["threshold"] is None:
                                hint = result["reason"]
                            else:
                                p.cfg = replace(p.cfg, pinch_ratio=result["threshold"])
                                hint = f"Pinch threshold {p.cfg.pinch_ratio:.3f}. Open fingers and press P."
                            p.reset()
                        elif isinstance(trial, Trial):
                            hint = f"Targets {result['target_hits']}/9   Median error {result['median_error_px']} px"
                        elif isinstance(trial, JitterTest):
                            hint = f"RMS jitter {result['rms_jitter_px']} px   Availability {result['tracking_availability_pct']}%"
                        else:
                            hint = f"Exactly once {result['exactly_once_pct']}%   Unprompted {result['unprompted']}"
                        trial = None
                message = {"calibrating": "Hold your hand still to calibrate.", "lost": f"Tracking lost - {p.loss_reason}",
                           "clutch": "Frozen. Press Space to recalibrate."}.get(p.state, hint)
                cv2.imshow(TITLE, draw(frame, p, trial, message, fps, ms, board))
                key = cv2.waitKey(1) & 255
                if key == 27 or cv2.getWindowProperty(TITLE, cv2.WND_PROP_VISIBLE) < 1:
                    break
                k = chr(key).lower()
                if k == "q":
                    break
                if k in "jtpk12345mrcf +-=d":
                    board.cancel()
                    p.cancel_gesture()
                    if active:
                        p.anchor = p.filtered.copy()
                if k == "d":
                    trial = None
                    board = DragBoard()
                    hint = board.message
                elif k in ("j", "t", "p", "k") and active:
                    trial = {"j": JitterTest, "t": Trial, "p": PinchTrial, "k": PinchCalibration}[k](now)
                    hint = {"j": "Hold still for 10 seconds", "t": "Aim inside each ring", "p": "Follow the prompts", "k": "Calibrating pinch"}[k]
                elif k in "12345mrcf +-=":
                    trial = None
                    hint = board.message
                    clutch = not clutch if k == " " else False
                    if k == "f":
                        p.precision = not p.precision
                    elif k in "12345m":
                        idx = (MODES.index(p.mode)+1) % len(MODES) if k == "m" else int(k)-1
                        p.mode = MODES[idx]
                        p.reset(center=True)
                    else:
                        if k in "+-=":
                            gain = round(p.cfg.sensitivity + (-.1 if k == "-" else .1), 2)
                            p.cfg = replace(p.cfg, sensitivity=min(4., max(.1, gain)))
                        p.reset(center=k == "c")
    finally:
        board.cancel()
        p.cancel_gesture()
        tracker.stop()
        if opened:
            cv2.destroyAllWindows()
        if trace.exists():
            for totals in stats.values():
                totals["fps"] = totals["frames"] / max(1e-6, totals["seconds"])
            with summary.open("x", encoding="utf8") as fh:
                json.dump(dict(trace=trace.name, canvas=[W, H], per_mode=stats, reports=reports), fh, indent=2)
            print("Results saved in", summary)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=MODES, default="pip")
    parser.add_argument("--no-edge-padding", action="store_true", help="Compare with original camera crop")
    parser.add_argument("--camera", type=int, default=0)
    parser.add_argument("--results-dir", type=Path, default=Path(__file__).resolve().parents[1] / "results/hand_tracking")
    for key, default in asdict(Settings()).items():
        parser.add_argument("--"+key.replace("_", "-"), type=float, default=default)
    try:
        run(parser.parse_args())
    except (ValueError, RuntimeError, OSError, cv2.error) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
