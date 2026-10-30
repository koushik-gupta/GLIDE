"""
GestureFlow AI Layer - Main Entry Point
=======================================
Pipeline:
  Camera -> MediaPipe -> (Phase 3) Normalize -> Gesture Classifier
         -> (Phase 4) TemporalClassifier -> IPC Client -> C++ Engine

Phase completions in this version:
  Phase 2: Camera brightness check + graceful reconnect (in tracker.py)
  Phase 3: Wrist-origin, palm-scale normalization (in tracker.py)
  Phase 4: OPEN_PALM gesture, improved PEACE_SIGN, BUG-005/006 fixed (in classifier.py)
  Phase 5: Air mouse clutch model handled in C++ InputRouter
  Phase 6: Safety engine (dwell, hysteresis, cooldown, confidence guard) in C++ InputRouter
"""

import sys
import os
import signal
import time
import argparse
import logging
from pathlib import Path

# Suppress verbose MediaPipe/protobuf deprecation warnings
os.environ["GRPC_VERBOSITY"]    = "ERROR"
os.environ["GLOG_minloglevel"]  = "2"

# Add src to path
sys.path.insert(0, str(Path(__file__).parent))

from tracker import HandTracker
from classifier import TemporalClassifier   # BUG-006 FIX: use temporal buffer
from ipc_client import IpcClient
from config import Config

# ── Logging setup ─────────────────────────────────────────────────────────────
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    datefmt="%H:%M:%S"
)
log = logging.getLogger("gestureflow.ai")

# Suppress noisy third-party loggers
logging.getLogger("mediapipe").setLevel(logging.ERROR)
logging.getLogger("absl").setLevel(logging.ERROR)

# ── Graceful shutdown ─────────────────────────────────────────────────────────
_running = True

def _signal_handler(sig, frame):
    global _running
    log.info("Shutdown signal received.")
    _running = False

signal.signal(signal.SIGINT,  _signal_handler)
signal.signal(signal.SIGTERM, _signal_handler)


def main():
    parser = argparse.ArgumentParser(description="GestureFlow AI Tracker")
    parser.add_argument("--camera",     type=int,   default=0,    help="Camera index (0=default webcam)")
    parser.add_argument("--port",       type=int,   default=7878, help="C++ engine IPC port")
    parser.add_argument("--confidence", type=float, default=0.7,  help="Min detection confidence (0.0-1.0)")
    parser.add_argument("--width",      type=int,   default=640,  help="Camera capture width")
    parser.add_argument("--height",     type=int,   default=480,  help="Camera capture height")
    parser.add_argument("--show",       action="store_true",      help="Show live debug window with landmarks")
    parser.add_argument("--config",     type=str,   default=None, help="Path to gestureflow.json")
    args = parser.parse_args()

    # ── Load config ───────────────────────────────────────────────────────────
    config = Config(args.config)
    log.info("Config loaded.")

    # Allow config to override CLI args (CLI takes precedence if explicitly set)
    camera_index = config.get("camera_index", args.camera)

    # ── Initialize components ─────────────────────────────────────────────────
    log.info(f"Initializing HandTracker (camera={camera_index}, {args.width}x{args.height})...")
    tracker = HandTracker(
        camera_index=camera_index,
        min_detection_confidence=args.confidence,
        min_tracking_confidence=args.confidence,
        width=args.width,
        height=args.height,
    )

    log.info("Initializing TemporalClassifier (5-frame majority vote window)...")
    classifier = TemporalClassifier(config=config)

    log.info(f"Connecting to C++ engine on port {args.port}...")
    ipc = IpcClient(host="127.0.0.1", port=args.port)
    ipc.connect()

    log.info("GestureFlow AI layer running. Press Ctrl+C to stop.")
    log.info("Gesture vocabulary: POINT=move | FIST=clutch-release | PINCH=drag")
    log.info("  TWO_FINGER_SWIPE=scroll | PEACE_SIGN=activate/deactivate")
    log.info("  OPEN_PALM=drag-release | THUMBS_UP/DOWN=volume")
    if args.show:
        log.info("Debug window active. Press 'q' in the window to close it.")

    # ── Main processing loop ──────────────────────────────────────────────────
    frame_count       = 0
    camera_fail_count = 0
    start_time        = time.time()
    last_gesture      = "NONE"
    last_fps_log      = start_time

    while _running:
        # 1. Capture frame + run MediaPipe
        frame_result = tracker.process_frame()

        # ── Camera hardware failure ──
        if frame_result is None:
            camera_fail_count += 1
            # tracker.py handles reconnect internally; just yield here
            time.sleep(0.05)   # 50ms — give the driver time to recover
            continue

        # ── Camera OK, reset failure counter ──
        camera_fail_count = 0
        frame_count += 1

        # ── No hand in frame — reset temporal buffer so stale gesture
        # ── does not bleed into the next detection session ──
        if not frame_result.hand_detected:
            classifier.reset()
            if args.show:
                tracker.show_debug_frame()
            continue

        # 2. Classify gesture through temporal buffer (stable, non-flickering)
        gesture_event = classifier.update(frame_result)

        # 3. Send to C++ engine
        if gesture_event is not None:
            ipc.send_event(gesture_event)
            if gesture_event.gesture_type != last_gesture:
                log.info(f"Gesture: {gesture_event.gesture_type} "
                         f"(conf={gesture_event.confidence:.2f})")
                last_gesture = gesture_event.gesture_type

        # 4. Debug window (shows frame with skeleton + gesture label)
        if args.show:
            tracker.show_debug_frame(gesture_label=last_gesture)

        # 5. FPS reporting (every 5 seconds)
        now = time.time()
        if now - last_fps_log >= 5.0:
            elapsed = now - start_time
            fps = frame_count / elapsed if elapsed > 0 else 0.0
            log.info(f"FPS: {fps:.1f}  |  Last gesture: {last_gesture}  "
                     f"|  Frames: {frame_count}")
            last_fps_log = now

    # ── Cleanup ───────────────────────────────────────────────────────────────
    log.info("Cleaning up...")
    tracker.release()
    ipc.disconnect()
    log.info("AI layer stopped.")


if __name__ == "__main__":
    main()
