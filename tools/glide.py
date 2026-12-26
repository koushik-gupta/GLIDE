"""Windows head, hand and local voice control with optional Groq questions."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
import os
from pathlib import Path
from queue import Empty, Queue
import subprocess
import sys
import textwrap
from threading import Event, Thread
import uuid

import cv2
import numpy as np

from head_desktop import ROOT, close_session, stop_engine
from glide_assistant import ask, settings, AssistantError
from desktop_audio import Media, Speaker
from voice.commands import MEDIA
from input_client import InputClient
from tracker import HybridTracker
from unified_control import UnifiedControl
from voice.preview import listen
from voice.schemas import now_monotonic_ms as clock

TITLE = "GLIDE | Desktop"


class Dialogue:
    def __init__(self, request, pool, speaker=None):
        self.speaker = speaker
        self.request, self.pool = request, pool
        self.waiting = False
        self.future = None
        self.draft = ""
        self.text = "Say Hey Glide, then wait for the prompt. A also works." if request else ""
        self.expiry = 0

    def begin(self, control):
        if self.speaker and self.speaker.muted():
            return
        if self.request and not (self.waiting or self.future or self.draft):
            control.reset(clock())
            self.waiting = True
            self.text = "Preparing microphone..."
            self.request.set()

    def review(self, text):
        self.waiting = False
        self.draft = text.strip()
        self.expiry = clock() + 30000
        self.text = ("ENTER sends text to Groq. X discards.\n" + self.draft
                     if self.draft else "No question captured.")
        if self.draft:
            print("Review before sending:", self.draft)

    def update(self, key):
        if self.speaker and key in (88, 120):
            self.speaker.cancel.set()
        if self.draft:
            if key in (ord("x"), ord("X")) or clock() >= self.expiry:
                self.draft = ""
                self.text = "Discarded locally."
            elif key in (10, 13):
                self.future = self.pool.submit(ask, self.draft)
                self.draft = ""
                self.text = "Asking Groq..."
        if self.future and self.future.done():
            try:
                self.text = self.future.result()
                if self.speaker:
                    self.speaker.say(self.text)
            except AssistantError as error:
                self.text = str(error)
            print("GLIDE:", self.text)
            self.future = None


def run(args):
    if sys.platform != "win32":
        raise RuntimeError("Use tools/assistant.py for text chat outside Windows.")
    if not args.engine.is_file():
        raise RuntimeError("Build gestureflow_core first.")
    args.desktop = True
    args.engines = ("vosk",)
    args.question = None
    if args.assistant:
        try:
            settings()
            args.question = Event()
        except AssistantError as exc:
            print(exc, "Continuing with local controls.")
    with ExitStack() as stack:
        camera = HybridTracker(camera_index=args.camera, enable_face=True, enable_hands=True,
                               hand_edge_padding=True, refine_landmarks=False)
        stack.callback(camera.stop)
        if not camera.start():
            raise RuntimeError("Camera unavailable. Close other GLIDE windows.")
        endpoint = rf"\\.\pipe\gestureflow-input-bridge-{uuid.uuid4().hex}"
        proc = subprocess.Popen([str(args.engine.resolve()), "--hand-only", "--enable-hand-buttons",
                                 "--voice-controls", "--parent-pid", str(os.getpid()),
                                 "--endpoint", endpoint],
                                env={k: v for k, v in os.environ.items() if k.upper() != "GROQ_API_KEY"})
        stack.callback(stop_engine, proc)
        client = InputClient(endpoint=endpoint, auto_reconnect=False, auto_recover_quarantine=False)
        stack.callback(close_session, client)
        if not client.connect(timeout=4) or not client.backend_ready or not client.paused:
            raise RuntimeError("Cannot open paused desktop session.")
        control = UnifiedControl(client, args.mode)
        info = control.hand.health()
        if info["bridge_active"] or not info.get("voice_controls"):
            raise RuntimeError("Invalid native session. Rebuild the Windows engine.")
        events, stop = Queue(maxsize=64), Event()
        pool = ThreadPoolExecutor(max_workers=1)
        stack.callback(pool.shutdown, wait=False, cancel_futures=True)
        media = Media()
        stack.callback(media.close)
        args.speaker = Speaker() if args.question and not args.no_speech else None
        if args.speaker:
            stack.callback(args.speaker.close)
        dialogue = Dialogue(args.question, pool, args.speaker)
        worker = Thread(target=listen, args=(args, stop, events), daemon=True)
        worker.start()
        stack.callback(worker.join, timeout=1)
        stack.callback(stop.set)
        stack.callback(control.release)
        cv2.namedWindow(TITLE, cv2.WINDOW_AUTOSIZE)
        stack.callback(cv2.destroyWindow, TITLE)
        key, ready = -1, False
        while proc.poll() is None and client.connected:
            head = control.mode == "head"
            frame = camera.read_with_status(run_face=head, run_hand=not head)
            control.step(frame, clock(), center=key in (67, 99))
            # Keep release and stop available throughout a voice drag or scroll.
            defer_reply = args.speaker and dialogue.future and (control.held_until or control.scroll_until)
            if not defer_reply:
                dialogue.update(key)
            feedback = media.poll()
            if feedback:
                control.message = feedback
            if ready and key in (65, 97):
                dialogue.begin(control)
            while True:
                try:
                    kind, *data = events.get_nowait()
                except Empty:
                    break
                if kind in ("result", "onset", "wake") and args.speaker and args.speaker.muted():
                    continue
                if kind == "ready":
                    ready = True
                    control.message = "Local voice ready"
                elif kind == "error":
                    raise RuntimeError(data[0])
                elif kind == "notice":
                    control.reset(clock())
                    control.message = data[0]
                elif kind == "wake":
                    dialogue.begin(control)
                elif kind == "listening":
                    dialogue.text = "Speak your question now..."
                elif kind == "draft":
                    dialogue.review(data[0])
                elif kind == "onset" and not (dialogue.waiting or dialogue.draft):
                    control.onset(data[0])
                elif kind == "result" and not (dialogue.waiting or dialogue.draft):
                    _, start, _, decision = data
                    control.message = decision.command or "Ignored: " + decision.reason
                    if decision.reason == "too long":
                        control.message = "Continuous audio - try a headset"
                    if decision.command in MEDIA:
                        control.message = media.submit(decision.command, control, start, clock())
                    else:
                        control.command(decision.command, start, clock())
            if stop.is_set() or not worker.is_alive():
                raise RuntimeError("Audio worker stopped.")
            status = "voice hold" if control.held_until else control.pointer.status
            if control.scroll_until:
                status = "voice scroll up" if control.direction > 0 else "voice scroll down"
            lines = [f"{control.mode.upper()} / {status.upper()} / {control.message}",
                     "Ctrl+Shift+G  Arm / pause     Ctrl+Shift+Q  Emergency stop",
                     "C  Center    Q  Quit    Say head mode or hand mode"]
            if args.speaker and args.speaker.busy.is_set():
                lines.append("Speaking - X stops speech. Voice commands muted.")
            lines += [line for para in dialogue.text.splitlines() for line in textwrap.wrap(para, 71)]
            panel = np.full((430, 820, 3), (32, 24, 18), np.uint8)
            if len(lines) > 14:
                lines = lines[:13] + ["See terminal for full text."]
            for i, line in enumerate(lines):
                cv2.putText(panel, line, (12, 28+i*29), cv2.FONT_HERSHEY_SIMPLEX, .54,
                            (160, 230, 180) if not i else (230, 230, 230), 1, cv2.LINE_AA)
            cv2.imshow(TITLE, panel)
            key = cv2.waitKey(1) & 255
            if key in (27, 81, 113) or cv2.getWindowProperty(TITLE, cv2.WND_PROP_VISIBLE) < 1:
                break


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--enable-cursor", action="store_true", required=True,
                        help="Enable real movement, pinch buttons and local voice actions")
    parser.add_argument("--no-speech", action="store_true", help="Display assistant replies silently")
    parser.add_argument("--assistant", action="store_true", help="Enable confirmed Groq questions")
    parser.add_argument("--mode", choices=("head", "hand"), default="head")
    parser.add_argument("--model", default="tiny.en")
    parser.add_argument("--vosk-model", type=Path)
    parser.add_argument("--device", type=int)
    parser.add_argument("--camera", type=int, default=0)
    parser.add_argument("--engine", type=Path, default=ROOT / "build/bin/Release/gestureflow_core.exe")
    try:
        run(parser.parse_args())
    except (RuntimeError, ValueError, OSError, cv2.error) as exc:
        parser.error(str(exc))
