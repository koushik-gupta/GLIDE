"""Windows head, hand and local voice control with optional local or hosted models."""
import argparse
import json
from contextlib import ExitStack
import os
from pathlib import Path
from queue import Queue
import subprocess
import sys
from threading import Condition, Event, Thread
from time import perf_counter
import uuid

import cv2
import numpy as np

# Bootstrap ai/src for the documented direct launcher as well as pytest.
from head_desktop import ROOT, close_session, stop_engine
from glide_assistant import AssistantError
from voice import languages
from input_client import InputClient
from island.state import View
from tracker import FrameStatus, HybridTracker, TrackerFrame
from unified_control import UnifiedControl
from voice.schemas import now_monotonic_ms as clock

TITLE = "GLIDE | Desktop"


class CameraFeed:
    """Camera I/O may block. Only the control loop has access to native input."""

    def __init__(self, index, mode):
        self.condition = Condition()
        self.mode = mode
        self.latest = None
        self.stop = Event()
        self.worker = Thread(target=self.capture, args=(index,), daemon=True, name="GLIDE camera")
        self.worker.start()

    def capture(self, index):
        try:
            with ExitStack() as resources:
                camera = HybridTracker(camera_index=index, enable_face=True, enable_hands=True,
                                       hand_edge_padding=True, refine_landmarks=False)
                resources.callback(camera.stop)
                if not camera.start():
                    print("GLIDE: Camera unavailable. Continuing with voice only.")
                    return
                while not self.stop.is_set():
                    with self.condition:
                        mode = self.mode
                    frame = camera.read_with_status(run_face=mode == "head", run_hand=mode == "hand")
                    with self.condition:
                        if self.mode == mode:
                            self.latest = frame
                            self.condition.notify()
                    if not frame.is_usable:
                        self.stop.wait(.04)
        except Exception as exc:
            print(f"GLIDE: Camera stopped ({type(exc).__name__}). Continuing with voice only.")

    def read(self, mode):
        with self.condition:
            if self.mode != mode:
                self.mode, self.latest = mode, None
            # Bound the wait even if a webcam driver blocks indefinitely.
            self.condition.wait_for(lambda: self.latest is not None, timeout=.12)
            frame, self.latest = self.latest, None
        if frame is None and self.worker.is_alive():
            return TrackerFrame(None, 0, 0, perf_counter(), status=FrameStatus.CAMERA_PROCESSING_STALL)
        return frame

    def close(self):
        self.stop.set()
        self.worker.join(timeout=.5)


def run(args, link=None):
    if sys.platform != "win32":
        raise RuntimeError("Use tools/assistant.py for text chat outside Windows.")
    if not args.engine.is_file():
        raise RuntimeError("Build gestureflow_core first.")
    args.desktop = True
    args.hands_free = args.assistant and not getattr(args, "wake_word", False)
    with ExitStack() as stack:
        camera = None
        if not args.voice_only:
            camera = CameraFeed(args.camera, args.mode)
            stack.callback(camera.close)
        endpoint = rf"\\.\pipe\gestureflow-input-bridge-{uuid.uuid4().hex}"
        proc = subprocess.Popen([str(args.engine.resolve()), "--hand-only", "--enable-hand-buttons",
                                 "--voice-controls", *(["--hands-free"] if args.hands_free else []),
                                 "--parent-pid", str(os.getpid()),
                                 "--endpoint", endpoint],
                                env={k: v for k, v in os.environ.items()
                                     if not k.upper().endswith("_API_KEY") and k.upper() != "GLIDE_PROVIDER_KEY"})
        stack.callback(stop_engine, proc)
        client = InputClient(endpoint=endpoint, auto_reconnect=False, auto_recover_quarantine=False)
        stack.callback(close_session, client)
        if not client.connect(timeout=4) or not client.backend_ready or not client.paused:
            raise RuntimeError("Cannot open paused desktop session.")
        control = UnifiedControl(client, args.mode)
        control.voice_only = camera is None
        info = control.hand.health()
        if args.hands_free and not info.get("hands_free"):
            raise RuntimeError("Rebuild gestureflow_core for hands-free mode, or use --wake-word.")
        if (info["bridge_active"] and not args.hands_free) or not info.get("voice_controls"):
            raise RuntimeError("Invalid native session. Rebuild the Windows engine.")
        stop = Event()
        runtime = None
        speaking = False
        detail = activity = caption = ""
        paused_tasks = ()
        if args.assistant:
            feedback = "silent" if args.no_speech else args.feedback

            def read_output(stream, messages):
                with stream:
                    for line in stream:
                        marker, _, record = line.partition("\t")
                        kind, _, payload = record.partition("\t")
                        if marker == "GLIDE" and kind in ("model", "speech", "tasks", "reply", "error", "interrupt", "stop"):
                            try:
                                messages.put((kind, json.loads(payload)))
                            except ValueError:
                                continue
                        else:
                            print(line, end="")

            import win32api
            import win32event
            pointer_name = "Local\\GLIDE-Pointer-" + uuid.uuid4().hex
            pointer_mutex = win32event.CreateMutex(None, False, pointer_name)
            stack.callback(pointer_mutex.Close)
            from glide_native import EXE
            from glide_assistant import _credentials
            key_value, config = _credentials(ROOT / ".env")
            env = {k: v for k, v in os.environ.items() if k.upper() in {
                "SYSTEMROOT", "WINDIR", "LOCALAPPDATA", "USERPROFILE", "TEMP", "TMP", "PATH", "PATHEXT", "COMSPEC",
                "APPDATA", "GLIDE_PRIVATE", "PROGRAMFILES", "PROGRAMFILES(X86)", "PROGRAMDATA",
                "GLIDE_REFLEX_MODEL", "GLIDE_LOCAL_NGL", "GLIDE_VISION_MODEL", "GLIDE_VISION_MMPROJ",
                "GLIDE_ONEJEV_MODEL", "GLIDE_ONEJEV_MMPROJ", "GLIDE_VISION_MAX_TOKENS", "GLIDE_ALLOW_MOUSE", "GLIDE_GEMINI_FREE_KEY"}}
            env.update(GLIDE_PROVIDER=config.provider, GLIDE_POINTER_MUTEX=pointer_name, GLIDE_FEEDBACK=feedback,
                       GLIDE_CONVERSATION_LOG="0" if getattr(args, "no_conversation_log", False) else "1",
                       GLIDE_MAX_AGENT_STEPS=str(config.steps), GLIDE_TIMEOUT=str(args.autonomous_timeout))
            if key_value:
                env["GLIDE_PROVIDER_KEY"] = key_value
            if config.reasoning:
                env["GLIDE_REASONING_MODEL"] = config.reasoning
            if config.fast:
                env["GLIDE_FAST_MODEL"] = config.fast
            if config.provider == "groq" and key_value:
                # Forward optional credentials only to the resident process.
                names = ("GEMINI_API_KEY", "GLIDE_VISION_API_KEY", "GLIDE_VISION_PROVIDER", "GLIDE_VISION_MODEL")
                vision = {}
                try:
                    for line in (ROOT / ".env").read_text(encoding="utf-8-sig").splitlines():
                        name, sep, value = line.partition("=")
                        if sep and name.strip() in names:
                            vision[name.strip()] = value.strip().strip("\"'")
                except FileNotFoundError:
                    pass
                vision.update({k: os.environ[k] for k in names if os.getenv(k)})
                second = vision.get("GLIDE_VISION_API_KEY") or vision.get("GEMINI_API_KEY")
                if second:
                    env.update(GLIDE_VISION_API_KEY=second,
                               GLIDE_VISION_PROVIDER=vision.get("GLIDE_VISION_PROVIDER") or "gemini",
                               GLIDE_VISION_MODEL=vision.get("GLIDE_VISION_MODEL", ""))
            env_mouse = "1" if os.getenv("GLIDE_ALLOW_MOUSE") == "1" else "0"
            model = config.reasoning or config.fast or ""
            chord_down = muted = False
            last_recovery = None
        session = stack.enter_context(ExitStack())
        stack.callback(control.release)
        if link is None:
            cv2.namedWindow(TITLE, cv2.WINDOW_AUTOSIZE)
            stack.callback(cv2.destroyWindow, TITLE)
        level, event = 0., 0
        key, ready = -1, False
        while proc.poll() is None and client.connected:
            if link and link.stop.is_set():
                break
            if camera is None:
                if stop.wait(.04):
                    break
                frame = None
            else:
                frame = camera.read(control.mode)
                if frame is None:
                    control.reset(clock())
                    control.voice_only = True
                    camera = None
            if link:
                if link.stop.is_set():
                    break
                key, typed = link.read()
            guarded = runtime is not None and env["GLIDE_ALLOW_MOUSE"] == "1"
            if guarded and win32event.WaitForSingleObject(pointer_mutex, 0) == win32event.WAIT_TIMEOUT:
                # Keep emergency stop live without moving or releasing the native pointer.
                control.assistant_active = control.hand.health().get("assistant_active") is True
                progress = None
            else:
                try:
                    progress = control.step(frame, clock(), center=key in (67, 99))
                finally:
                    if guarded:
                        win32event.ReleaseMutex(pointer_mutex)
            if progress:
                control.message = progress
                event += 1
            if args.assistant:
                pressed = all(win32api.GetAsyncKeyState(vk) & 0x8000 for vk in (0x12, 0x10, 0x20))
                if pressed and not chord_down:
                    muted = not muted
                chord_down = pressed
                enabled = control.assistant_active and not muted
                mouse = ("1" if link.allow_mouse.is_set() else "0") if link else env_mouse
                if runtime and runtime.poll() is not None:
                    now = perf_counter()
                    if runtime.returncode != 75 and not (runtime.returncode & 0x80000000):
                        raise RuntimeError(f"Native runtime exited ({runtime.returncode}). Check the console.")
                    if last_recovery is not None and now - last_recovery < 10:
                        raise RuntimeError("Native runtime repeatedly failed. Stopped for safety.")
                    last_recovery = now
                    if runtime.returncode != 75:
                        args.rust_vulkan = False
                    speaking = False
                    detail = "Native task interrupted. Restarting voice control."
                    session.close()
                    runtime = None
                if runtime and (not enabled or env["GLIDE_ALLOW_MOUSE"] != mouse or key in (88, 120)):
                    detail = ""
                    speaking = False
                    session.close()
                    runtime = None
                if runtime is None:
                    paused_tasks, caption = (), ""
                if enabled and runtime is None:
                    env["GLIDE_ALLOW_MOUSE"] = mouse
                    runtime = subprocess.Popen([str(EXE), "resident", args.rust_model,
                                                "vulkan" if args.rust_vulkan else "cpu"],
                                               env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                               text=True, encoding="utf-8", errors="replace")
                    messages = Queue()
                    reader = Thread(target=read_output, args=(runtime.stdout, messages), daemon=True)
                    reader.start()
                    session.callback(reader.join, timeout=1)
                    session.callback(runtime.wait, timeout=5)
                    session.callback(runtime.stdin.close)
                ready = runtime is not None
                while ready and not messages.empty():
                    kind, text = messages.get_nowait()
                    if kind == "model":
                        model = text
                        continue
                    if kind == "tasks":
                        caption, tasks = text
                        paused_tasks = tuple((i, label) for i, label in tasks)
                        continue
                    if kind == "speech":
                        speaking = text
                        continue
                    detail = text
                    if text:
                        print(text)
                    event += 1
                activity = f"{config.provider} · Allow mouse {'On' if mouse == '1' else 'Off'}"
                if model:
                    activity += " · " + model
                if caption:
                    activity += " · " + caption
                if link and key == -2:
                    if ready and any(i == typed for i, _ in paused_tasks):
                        try:
                            runtime.stdin.buffer.write(bytes.fromhex(typed))
                            runtime.stdin.buffer.flush()
                        except BrokenPipeError:
                            pass  # The runtime exit is handled on the next tick.
                elif link and typed:
                    control.message = "Use the microphone for native commands."
            status = control.pointer.status if control.armed else "paused"
            if link:
                phase = "speaking" if speaking and detail else "reply" if detail else "idle"
                link.view = View(phase, detail, control.mode, status, control.message,
                                 ready, False, level, event=event, activity=activity, ambient=ready, paused_tasks=paused_tasks,
                                 hands_free=args.hands_free, mic_state="ready" if ready else "muted")
                continue
            lines = [f"{control.mode.upper()} / {status.upper()} / {control.message}",
                     "Ctrl+Shift+G  Arm / pause     Ctrl+Shift+Q  Emergency stop",
                     "C  Center    Q  Quit", "Voice active" if ready else "Voice inactive"]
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
    parser.add_argument("--voice-only", action="store_true", help="Skip the camera and use voice without tracking")
    parser.add_argument("--no-conversation-log", action="store_true", help="Disable local conversation recordings and diagnostics")
    parser.add_argument("--avoid-cursor", action="store_true", help="Move the folded logo away from the pointer. Hold Ctrl to pin it.")
    parser.add_argument("--watch-workspace", action="store_true", help="Track local window layout changes while hands-free is active")
    parser.add_argument("--classic-voice", action="store_true", help="Use final-only recognition with --assistant")
    parser.add_argument("--headset", action="store_true", help="Stop speech at voice onset. Use headphones to avoid echo.")
    parser.add_argument("--live-captions", action="store_true", help="Show short, filtered voice previews on the floating logo")
    parser.add_argument("--feedback", choices=("silent", "brief", "conversation"), default="conversation")
    parser.add_argument("--barge-in", action="store_true", help="Listen for stops and spoken clarifications while busy (headset recommended)")
    parser.add_argument("--no-speech", action="store_true", help="Display assistant replies silently")
    parser.add_argument("--foreground-browser", action="store_true", help="Use foreground tabs for navigation with --browser")
    parser.add_argument("--browser", action="store_true", help="Compatibility flag. Browser actions use native accessibility")
    parser.add_argument("--wake-word", action="store_true", help="Keep manual arming and Hey Glide mode")
    parser.add_argument("--autonomous", action="store_true",
                        help="Alias for --assistant")
    parser.add_argument("--autonomous-timeout", type=int, default=120, help="Task deadline in seconds (10–300)")
    parser.add_argument("--assistant", action="store_true", help="Run hands-free Rust agent (can share screen text and images with the configured provider)")
    parser.add_argument("--review-questions", action="store_true", help="Legacy review mode (incompatible with native execution)")
    parser.add_argument("--mode", choices=("head", "hand"), default="head")
    parser.add_argument("--liquid", action="store_true",
                        help="Refract pixels behind the panel locally. Excludes GLIDE from screen recordings.")
    parser.add_argument("--classic", action="store_true", help="Use the original OpenCV status window")
    parser.add_argument("--native", action="store_true",
                        help="Use Rust voice, UIA and app planning with live captions and cursor avoidance")
    parser.add_argument("--rust-uia", action="store_true", help="Enable local Windows UI Automation")
    languages.options(parser)
    parser.add_argument("--model")
    parser.add_argument("--vosk-model", type=Path)
    parser.add_argument("--device", type=int)
    parser.add_argument("--camera", type=int, default=0)
    parser.add_argument("--engine", type=Path, default=ROOT / "build/bin/Release/gestureflow_core.exe")
    try:
        args = parser.parse_args()
        if args.native:
            args.assistant = args.rust_uia = args.live_captions = args.avoid_cursor = True
            args.voice_backend = "rust"
        if args.assistant or args.autonomous:
            from glide_native import EXE
            if args.wake_word or args.classic_voice or args.review_questions:
                parser.error("Native hands-free execution is incompatible with legacy wake, classic and review modes")
            if not EXE.is_file():
                parser.error("Build the native agent with python tools/build_native.py")
            if not 10 <= args.autonomous_timeout <= 300:
                parser.error("Choose an autonomous timeout of 10 to 300 seconds")
            if args.owner_only or args.echo_cancel or args.addressed_only or args.device is not None:
                parser.error("Python voice filters and device overrides are unavailable in the native runtime")
            args.voice_backend = "rust"
            args.autonomous = args.assistant = True
            args.watch_workspace = False
            print("Hands-free agent: screen text and images may go to the configured model. "
                  "Say Hey GLIDE with your goal. Say stop or press Ctrl+Shift+Q to halt.")
        elif args.rust_uia:
            parser.error("--rust-uia requires --assistant")
        languages.configure(args, parser, args.assistant and not (args.classic_voice or args.wake_word))
        if (args.headset or args.live_captions) and (not args.assistant or args.classic_voice or args.wake_word):
            parser.error("--headset and --live-captions require live hands-free --assistant")
        if (args.barge_in or args.watch_workspace) and (not args.assistant or args.wake_word):
            parser.error("--barge-in and --watch-workspace require hands-free --assistant")
        if args.foreground_browser and not args.browser:
            parser.error("--foreground-browser requires --browser")
        if args.browser and not args.assistant:
            parser.error("--browser requires --assistant")
        if not args.classic:
            try:
                from island.app import launch
            except ImportError as exc:
                print("Island unavailable:", exc, "Install ai/requirements-island.txt. Using classic panel.")
            else:
                sys.exit(launch(lambda link: run(args, link), liquid=args.liquid, avoid_cursor=args.avoid_cursor))
        run(args)
    except (RuntimeError, ValueError, OSError, cv2.error, AssistantError) as exc:
        parser.error(str(exc))
