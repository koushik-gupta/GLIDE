"""Start a paused, movement-only Windows bridge session on the primary screen."""
import argparse
from contextlib import ExitStack
import os
from pathlib import Path
import subprocess
import sys
import uuid

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "ai" / "src"))

from head.desktop import DesktopBridge
from head.motion import Settings
from head.pose import estimate
from input_client import InputClient
from tracker import HybridTracker

TITLE = "GLIDE | Bridge desktop"


def stop_engine(proc):
    try:
        proc.wait(timeout=2)
    except subprocess.TimeoutExpired:
        proc.terminate()
        proc.wait(timeout=2)


def close_session(client):
    try:
        if client.connected:
            client.request_engine_shutdown(timeout=.75)
    finally:
        client.disconnect()


def run(args):
    if not args.enable_cursor or sys.platform != "win32":
        raise RuntimeError("Windows only. Explicit --enable-cursor required.")
    settings = Settings(sensitivity=args.sensitivity, gain_y=args.gain_y, gain_x=args.gain_x,
                        smoothing_ms=args.smoothing_ms, dead_zone=args.dead_zone)
    if not args.engine.is_file():
        raise RuntimeError(f"Build the Windows engine first. Missing {args.engine}")
    endpoint = rf"\\.\pipe\gestureflow-input-bridge-{uuid.uuid4().hex}"
    with ExitStack() as stack:
        tracker = HybridTracker(camera_index=args.camera, enable_hands=False, refine_landmarks=False)
        stack.callback(tracker.stop)
        if not tracker.start():
            raise RuntimeError("Camera unavailable. Close the preview first.")
        proc = subprocess.Popen([str(args.engine.resolve()), "--bridge-only", "--parent-pid",
                                 str(os.getpid()), "--endpoint", endpoint])
        stack.callback(stop_engine, proc)
        client = InputClient(endpoint=endpoint, auto_reconnect=False, auto_recover_quarantine=False)
        stack.callback(close_session, client)
        if not client.connect(timeout=4) or not client.backend_ready or not client.paused:
            raise RuntimeError("Could not open a paused Windows session. Check global hotkey availability.")
        controller = DesktopBridge(client, settings)
        if controller.health()["bridge_active"]:
            raise RuntimeError("Expected a paused bridge at startup.")
        cv2.namedWindow(TITLE, cv2.WINDOW_AUTOSIZE)
        stack.callback(cv2.destroyWindow, TITLE)
        center = False
        while proc.poll() is None and client.connected:
            frame = tracker.read_with_status(flip_horizontal=True)
            if proc.poll() is not None or not client.connected:
                break
            controller.step(estimate(frame, min_confidence=0.), center=center)
            panel = np.full((154, 560, 3), (32, 24, 18), np.uint8)
            lines = [f"BRIDGE   /   {controller.status.upper()}   /   PRIMARY",
                     "Ctrl+Shift+G   Start / pause     Ctrl+Shift+Q   Stop",
                     "Ctrl+Alt+Home   Center      C / Q   Center / quit here",
                     "Mouse use pauses control. Hold still to calibrate."]
            for i, line in enumerate(lines):
                cv2.putText(panel, line, (14, 30 + 34*i), cv2.FONT_HERSHEY_SIMPLEX,
                            .54, (160, 230, 180) if not i else (230, 230, 230), 1, cv2.LINE_AA)
            cv2.imshow(TITLE, panel)
            key = cv2.waitKey(1) & 255
            if key in (27, ord("q"), ord("Q")) or cv2.getWindowProperty(TITLE, cv2.WND_PROP_VISIBLE) < 1:
                break
            center = key in (ord("c"), ord("C"))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--enable-cursor", action="store_true", required=True)
    parser.add_argument("--engine", type=Path, default=ROOT / "build/bin/Release/gestureflow_core.exe")
    parser.add_argument("--camera", type=int, default=0)
    parser.add_argument("--sensitivity", type=float, default=1.)
    parser.add_argument("--gain-x", type=float, default=1.)
    parser.add_argument("--gain-y", type=float, default=1.6)
    parser.add_argument("--smoothing-ms", type=float, default=110.)
    parser.add_argument("--dead-zone", type=float, default=.65)
    try:
        run(parser.parse_args())
    except (OSError, RuntimeError, ValueError, cv2.error) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
