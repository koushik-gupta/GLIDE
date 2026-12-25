"""Preview head control in a private window. No native input client."""
import argparse
import csv
from contextlib import ExitStack, suppress
from dataclasses import replace
import json
import math
from pathlib import Path
import sys
import time

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "ai" / "src"))
from head.motion import Pointer, Settings
from head.pose import estimate
from tracker import HybridTracker

TITLE = "GLIDE | Head tracking preview"
W, H = 960, 540
TARGETS = ((.5, .5), (.18, .5), (.82, .5), (.5, .2), (.5, .8),
           (.18, .2), (.82, .8), (.18, .8), (.82, .2))
MODES = ("absolute", "relative", "gaze")


def pixel(point):
    return round(point[0] * (W - 1)), round(point[1] * (H - 1))


class Trial:
    """Three seconds per target. Score the final second, including lost frames."""

    def __init__(self, now):
        self.start = now
        self.index = 0
        self.frames = self.valid = self.hits = 0
        self.errors = []

    def sample(self, now, point):
        elapsed = now - self.start
        if elapsed >= 3:
            self.index += 1
            if self.index == len(TARGETS):
                return True
            self.start = now
        elif elapsed >= 2:
            self.frames += 1
            if point is not None:
                err = math.dist(pixel(point), pixel(TARGETS[self.index]))
                self.valid += 1
                self.errors.append(err)
                self.hits += int(err <= 35)
        return False

    def summary(self):
        return dict(scored_frames=self.frames, valid=self.valid, hits=self.hits,
                    median_error_px=float(np.median(self.errors)) if self.errors else None)


def draw(mode, state, pose, xy, trial, message):
    canvas = np.full((H, W, 3), (32, 24, 18), np.uint8)
    for x in range(0, W, 60):
        cv2.line(canvas, (x, 0), (x, H), (48, 39, 32))
    for y in range(0, H, 60):
        cv2.line(canvas, (0, y), (W, y), (48, 39, 32))
    if trial:
        target = pixel(TARGETS[trial.index])
        cv2.circle(canvas, target, 35, (70, 190, 255), 2, cv2.LINE_AA)
        cv2.circle(canvas, target, 3, (70, 190, 255), -1)
    if xy is not None:
        color = (175, 245, 100) if state == "tracking" else (140, 140, 140)
        cv2.circle(canvas, pixel(xy), 10, color, -1, cv2.LINE_AA)
        cv2.circle(canvas, pixel(xy), 15, color, 1, cv2.LINE_AA)
    labels = [(28, f"GLIDE   /   {mode.upper()}   /   {state.upper()}   /   PREVIEW ONLY"),
              (H - 38, message),
              (H - 12, "M mapping    R neutral    SPACE clutch    +/- sensitivity    T trial    Q quit")]
    if pose:
        labels.append((54, f"Yaw {pose.yaw:+5.1f}    Pitch {pose.pitch:+5.1f}    "
                       f"Roll {pose.roll:+5.1f}    Quality {pose.confidence:.2f}"))
    for y, label in labels:
        cv2.putText(canvas, label, (18, y), cv2.FONT_HERSHEY_SIMPLEX,
                    .55, (235, 239, 240), 1, cv2.LINE_AA)
    return canvas


def close_preview():
    # The OS close button can destroy the window before the final cleanup.
    with suppress(cv2.error):
        cv2.destroyWindow(TITLE)


def run(args):
    from gaze_mouse import GazeExtractor

    settings = Settings(args.sensitivity, args.dead_zone, args.smoothing_ms, args.acceleration)
    modes = MODES if args.compare_gaze else MODES[:2]
    mode = args.mode
    pointer = Pointer() if mode == "gaze" else Pointer(mode, settings)
    gaze = GazeExtractor(W, H) if args.compare_gaze else None
    clutch = False
    trial = None
    message = ("Look around the preview to calibrate gaze before pressing T." if gaze and mode == "gaze"
               else "Turn your head to move the dot. Press T for the nine-target trial.")
    with ExitStack() as stack:
        log = None
        if args.trace:
            log = csv.writer(stack.enter_context(open(args.trace, "x", newline="", encoding="utf8")))
            log.writerow("seconds,mode,state,yaw,pitch,roll,quality,center_x,center_y,x,y,target,sensitivity".split(","))
        tracker = HybridTracker(camera_index=args.camera, enable_hands=False,
                                refine_landmarks=args.compare_gaze)
        stack.callback(tracker.stop)
        if not tracker.start():
            raise RuntimeError("Camera unavailable. Close other camera apps and check permissions.")
        cv2.namedWindow(TITLE, cv2.WINDOW_AUTOSIZE)
        stack.callback(close_preview)
        start = time.perf_counter()
        while True:
            frame = tracker.read_with_status(flip_horizontal=True)
            pose = estimate(frame, args.focal_px)
            now = time.perf_counter()
            if mode == "gaze":
                g = gaze.extract(frame.face_landmarks, frame.capture_t, frame.frame_w,
                                 frame.frame_h) if frame.is_usable else None
                xy = None
                if (g and not g.is_blink and 0 <= now - frame.capture_t <= settings.max_age
                        and math.isfinite(g.gaze_x) and math.isfinite(g.gaze_y)):
                    xy = (g.gaze_x / (W - 1), g.gaze_y / (H - 1))
                state = "tracking" if xy else "lost"
            else:
                xy = pointer.update(pose, now, clutch)
                state = pointer.state

            if trial and trial.sample(now, xy if state == "tracking" else None):
                report = trial.summary()
                print(json.dumps(dict(mode=mode, sensitivity=settings.sensitivity, **report)))
                message = (f"Hits {trial.hits}/{trial.frames}   Valid {trial.valid}   "
                           f"Median error {report['median_error_px']} px")
                trial = None
            if log:
                values = (pose.yaw, pose.pitch, pose.roll, pose.confidence,
                          pose.center_x, pose.center_y) if pose else ("",) * 6
                log.writerow([now - start, mode, state, *values, *(xy or ("", "")),
                              trial.index if trial else "", settings.sensitivity])
            hint = f"Target {trial.index + 1}/9   Hold inside the ring" if trial else message
            if not frame.is_usable:
                hint = frame.status + " - waiting for camera"
            elif state == "calibrating":
                hint = "Hold still facing forward to set neutral."
            elif state == "lost":
                hint = "Tracking lost. Face the camera and hold still."
            cv2.imshow(TITLE, draw(mode, state, pose, xy, trial, hint))
            key = cv2.waitKey(1) & 255
            if key in (27, ord("q")) or cv2.getWindowProperty(TITLE, cv2.WND_PROP_VISIBLE) < 1:
                break
            if key == ord("t"):
                if state == "tracking":
                    trial = Trial(now)
                continue
            if key == ord("m"):
                mode = modes[(modes.index(mode) + 1) % len(modes)]
            elif key == ord(" ") and mode != "gaze":
                clutch = not clutch
                message = "Return to neutral, then press SPACE." if clutch else "Hold still."
                continue
            elif key in (43, 61, 45) and mode != "gaze":
                gain = settings.sensitivity + (-.1 if key == 45 else .1)
                settings = replace(settings, sensitivity=max(.1, min(5., round(gain, 2))))
            elif key != ord("r"):
                continue
            trial, clutch = None, False
            if mode == "gaze":
                gaze = GazeExtractor(W, H)
                message = "Look around the preview to calibrate gaze before pressing T."
            else:
                if key == ord("r"):
                    pointer.recenter()
                else:
                    pointer = Pointer(mode, settings)
                message = f"Sensitivity {settings.sensitivity:.2f}. Press T for the nine-target trial."


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--camera", type=int, default=0)
    parser.add_argument("--mode", choices=MODES, default="absolute")
    parser.add_argument("--compare-gaze", action="store_true", help="Enable iris comparison")
    parser.add_argument("--sensitivity", type=float, default=1.)
    parser.add_argument("--dead-zone", type=float, default=.45)
    parser.add_argument("--smoothing-ms", type=float, default=65)
    parser.add_argument("--acceleration", type=float, default=.65)
    parser.add_argument("--focal-px", type=float, help="Calibrated camera focal length in pixels")
    parser.add_argument("--trace", help="New CSV file for pose and virtual pointer metrics")
    args = parser.parse_args()
    if args.mode == "gaze":
        args.compare_gaze = True
    try:
        run(args)
    except (RuntimeError, OSError, ValueError, cv2.error) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
