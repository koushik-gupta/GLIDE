"""Measure GLIDE locally without injecting input or recording images."""
import argparse
from collections import defaultdict
import json
import math
from pathlib import Path
import platform
import sys
from time import perf_counter

import numpy as np
import psutil

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "ai" / "src"))
from main_hybrid import HybridOrchestrator
from synth import make_hand_landmarks
from tracker import HybridTracker, TrackerFrame


def distribution(samples):
    ordered = sorted(samples)
    if not ordered:
        return None
    return {"n": len(samples), **{
        f"p{p}": round(ordered[math.ceil(len(samples) * p / 100) - 1], 4)
        for p in (50, 95, 99)
    }}


class TimedModel:
    def __init__(self, model, samples):
        self.model = model
        self.samples = samples

    def process(self, image):
        start = perf_counter()
        result = self.model.process(image)
        self.samples.append((perf_counter() - start) * 1000)
        return result

    def close(self):
        self.model.close()


def profile(mode, frames, camera=0):
    if frames < 1 or mode not in ("synthetic", "blank", "camera"):
        raise ValueError("Choose a valid mode and positive frame count")
    process = psutil.Process()
    controller = HybridOrchestrator(vision_only=True)
    timings = defaultdict(list)
    tracker = None
    hand_frames = face_frames = 0
    try:
        if mode != "synthetic":
            tracker = HybridTracker(camera_index=camera)
            tracker.hands = TimedModel(tracker.hands, timings["hand"])
            tracker.face_mesh = TimedModel(tracker.face_mesh, timings["face"])
            if mode == "camera" and not tracker.start():
                raise RuntimeError("Camera unavailable")
            image = np.zeros((480, 640, 3), dtype=np.uint8)
        process.cpu_percent()
        start = perf_counter()
        for i in range(frames):
            before = perf_counter()
            if mode == "synthetic":
                points = make_hand_landmarks((320 + 20 * math.sin(i / 10), 240),
                                             d_middle_palm=.18 if i % 30 >= 21 else .8)
                frame = TrackerFrame(None, 640, 480, i / 30, hand_landmarks=points)
            else:
                if mode == "camera":
                    ok, image = tracker.cap.read()
                    if not ok or image is None:
                        raise RuntimeError(f"Camera read failed at frame {i}")
                    timings["capture"].append((perf_counter() - before) * 1000)
                frame = tracker.process_image(image)
            logic = perf_counter()
            controller.step_frame(frame)
            finished = perf_counter()
            timings["logic"].append((finished - logic) * 1000)
            timings["iteration"].append((finished - before) * 1000)
            hand_frames += int(frame.hand_landmarks is not None)
            face_frames += int(frame.face_landmarks is not None)
        elapsed = perf_counter() - start
        return {
            "mode": mode, "platform": platform.platform(), "python": platform.python_version(),
            "frames": frames, "hand_frames": hand_frames, "face_frames": face_frames,
            "dimensions": [frame.frame_w, frame.frame_h],
            "elapsed_s": elapsed, "iterations_per_s": frames / elapsed,
            "process_cpu_percent_one_core": process.cpu_percent(),
            "final_rss_mib": process.memory_info().rss / 2**20,
            "ms": {key: distribution(values) for key, values in timings.items()},
        }
    finally:
        try:
            controller.close()
        finally:
            if tracker is not None:
                tracker.stop()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=["synthetic", "blank", "camera"], default="synthetic")
    parser.add_argument("--frames", type=int, default=600)
    parser.add_argument("--camera", type=int, default=0)
    args = parser.parse_args()
    print(json.dumps(profile(args.mode, args.frames, args.camera), indent=2))
