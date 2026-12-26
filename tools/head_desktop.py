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
    hand = getattr(args, "hand", False)
    if hand:
        from hand_desktop_controller import DesktopHand
        from hand_tracking import Settings as HandSettings
        settings = HandSettings(sensitivity=args.sensitivity, gain_y=args.gain_y, gain_x=args.gain_x,
                                smoothing_ms=args.smoothing_ms, dead_zone=args.dead_zone,
                                pinch_ratio=args.pinch_ratio, acceleration=args.acceleration)
    else:
        settings = Settings(sensitivity=args.sensitivity, gain_y=args.gain_y, gain_x=args.gain_x,
                            smoothing_ms=args.smoothing_ms, dead_zone=args.dead_zone)
    title = "GLIDE | PIP hand desktop" if hand else TITLE
    label = ("PIP + CLICKS" if args.enable_clicks else "PIP MOVE") if hand else "BRIDGE"
    if not args.engine.is_file():
        raise RuntimeError(f"Build the Windows engine first. Missing {args.engine}")
    endpoint = rf"\\.\pipe\gestureflow-input-bridge-{uuid.uuid4().hex}"
    with ExitStack() as stack:
        tracker = HybridTracker(camera_index=args.camera, enable_hands=hand, enable_face=not hand,
                                hand_edge_padding=hand, refine_landmarks=False)
        stack.callback(tracker.stop)
        if not tracker.start():
            raise RuntimeError("Camera unavailable. Close the preview first.")
        flags = ["--hand-only"] if hand else ["--bridge-only"]
        if hand and args.enable_clicks:
            flags.append("--enable-hand-buttons")
        if hand and args.enable_scroll:
            flags.append("--voice-controls")
        proc = subprocess.Popen([str(args.engine.resolve()), *flags, "--parent-pid",
                                 str(os.getpid()), "--endpoint", endpoint])
        stack.callback(stop_engine, proc)
        client = InputClient(endpoint=endpoint, auto_reconnect=False, auto_recover_quarantine=False)
        stack.callback(close_session, client)
        if not client.connect(timeout=4) or not client.backend_ready or not client.paused:
            raise RuntimeError("Could not open a paused Windows session. Check global hotkey availability.")
        controller = (DesktopHand(client, settings, clicks=args.enable_clicks)
                      if hand else DesktopBridge(client, settings))
        health = controller.health()
        if hand and args.enable_scroll and not health.get("voice_controls"):
            raise RuntimeError("Rebuild gestureflow_core for wheel support.")
        if health["bridge_active"]:
            raise RuntimeError("Expected a paused bridge at startup.")
        cv2.namedWindow(title, cv2.WINDOW_AUTOSIZE)
        stack.callback(cv2.destroyWindow, title)
        center = False
        while proc.poll() is None and client.connected:
            frame = tracker.read_with_status(flip_horizontal=True)
            if proc.poll() is not None or not client.connected:
                break
            controller.step(frame if hand else estimate(frame, min_confidence=0.), center=center)
            panel = np.full((154, 560, 3), (32, 24, 18), np.uint8)
            lines = [f"{label}   /   {controller.status.upper()}   /   PRIMARY",
                     "Ctrl+Shift+G   Start / pause     Ctrl+Shift+Q   Stop",
                     "Ctrl+Alt+Home   Center      C / Q   Center / quit here",
                     "Mouse use pauses control. Hold still to calibrate."]
            for i, line in enumerate(lines):
                cv2.putText(panel, line, (14, 30 + 34*i), cv2.FONT_HERSHEY_SIMPLEX,
                            .54, (160, 230, 180) if not i else (230, 230, 230), 1, cv2.LINE_AA)
            cv2.imshow(title, panel)
            key = cv2.waitKey(1) & 255
            if key in (27, ord("q"), ord("Q")) or cv2.getWindowProperty(title, cv2.WND_PROP_VISIBLE) < 1:
                break
            center = key in (ord("c"), ord("C"))


def main(hand=False):
    parser = argparse.ArgumentParser(description="Windows PIP hand control" if hand else __doc__)
    parser.set_defaults(hand=hand)
    if hand:
        parser.add_argument("--enable-scroll", action="store_true", help="Allow two-finger vertical scrolling")
        parser.add_argument("--enable-clicks", action="store_true", help="Allow left/right clicks and drag")
        parser.add_argument("--pinch-ratio", type=float, default=.28)
        parser.add_argument("--acceleration", type=float, default=.35)
    parser.add_argument("--enable-cursor", action="store_true", required=True)
    parser.add_argument("--engine", type=Path, default=ROOT / "build/bin/Release/gestureflow_core.exe")
    parser.add_argument("--camera", type=int, default=0)
    parser.add_argument("--sensitivity", type=float, default=1.)
    parser.add_argument("--gain-x", type=float, default=1.)
    parser.add_argument("--gain-y", type=float, default=1. if hand else 1.6)
    parser.add_argument("--smoothing-ms", type=float, default=90. if hand else 110.)
    parser.add_argument("--dead-zone", type=float, default=.015 if hand else .65)
    try:
        run(parser.parse_args())
    except (OSError, RuntimeError, ValueError, cv2.error) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
