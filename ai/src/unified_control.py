"""Serialize local voice and pointer events on the camera thread."""
from math import dist
import time

from hand_desktop_controller import DesktopHand
from head.desktop import DesktopBridge
from head.pose import estimate
from input_client import MouseButton
from voice.commands import COMMANDS, MEDIA

POINTER_COMMANDS = frozenset(COMMANDS) - MEDIA


class UnifiedControl:
    def __init__(self, client, mode="head"):
        self.client = client
        self.hand = DesktopHand(client, clicks=True)
        self.head = DesktopBridge(client)
        # Both pointer producers share a single private, epoch-bound session.
        self.head.source = "hand"
        self.mode = mode
        self.epoch = None
        self.armed = False
        self.assistant_active = False
        self.voice_only = False
        self.armed_since = 0
        self.anchor = None
        self.held_until = 0
        self.scroll_until = 0
        self.message = "Waiting for microphone"
        self.since = 0
        self.voice_since = 0
        self.calibration_start = None
        self.calibration_hint = ""
        self.stationary = None

    @property
    def pointer(self):
        return self.head if self.mode == "head" else self.hand

    def release(self):
        self.anchor = None
        self.scroll_until = 0
        if self.held_until or self.hand.down:
            if not self.client.release_all(timeout=.35):
                raise RuntimeError("Could not release mouse. Ending session.")
        self.held_until = 0
        self.hand.down = False

    def reset(self, now):
        self.release()
        self.calibration_start = None
        self.calibration_hint = ""
        self.head.epoch = self.hand.epoch = None
        self.hand.pointer.reset()
        self.hand.wheel = "NEUTRAL"
        self.since = self.voice_since = now
        self.stationary = None

    def audio_gap(self, now):
        # Invalidate speech in flight. Only reset the tracker if we must
        # cancel a grip or voice drag to avoid leaving a button down.
        if self.held_until or self.hand.down or self.hand.pointer.button:
            self.reset(now)
            return
        self.release()
        self.stationary = None
        self.voice_since = now

    def _calibration_progress(self, now):
        p = self.pointer
        if p.status == "tracking" and (p.pointer.reference is not None if self.mode == "head"
                                       else p.pointer.calibration is not None):
            self.calibration_start = None
            self.calibration_hint = ""
            return "Calibrated"
        if now - self.calibration_start[0] < 750:
            return
        hint = ("Show your face" if self.mode == "head" else "Show your hand") if p.status == "lost" else "Hold still"
        if hint != self.calibration_hint:
            self.calibration_hint = hint
            return hint

    def step(self, frame, now, center=False):
        info = self.hand.health()
        if not info.get("voice_controls"):
            raise RuntimeError("Rebuild gestureflow_core before using voice controls.")
        self.armed = info["bridge_active"]
        self.assistant_active = info.get("assistant_active") is True
        if info["bridge_epoch"] != self.epoch:
            self.armed_since = now
            self.reset(now)
            self.epoch = info["bridge_epoch"]
        p = self.pointer
        if not info["bridge_active"]:
            self.release()
            p._prepare(False, info)
            return
        if center:
            self.reset(now)
        if self.held_until and now >= self.held_until:
            self.reset(now)
        if self.calibration_start is not None and frame is not None:
            # A camera read may have completed while the centering IPC was in flight.
            if frame.capture_t <= self.calibration_start[1]:
                return
        # A voice drag owns the left button until release or loss.
        if frame is None and self.voice_only:
            if p._prepare(center, info):
                p.status = "voice only"
        elif self.mode == "head":
            p.step(estimate(frame, min_confidence=0.), center=center, info=info)
        elif self.held_until:
            if p._prepare(center, info):
                p.pointer.update(frame, time.perf_counter())
                p.status = p.pointer.state
                if p.status == "tracking" and p.pointer.xy != p.sent:
                    p._move(p.pointer.xy)
        else:
            p.step(frame, center=center, info=info)
        if self.calibration_start is not None:
            self.since = now
            return self._calibration_progress(now)
        if p is self.hand and self.hand.wheel != "NEUTRAL" and not self.held_until:
            # Finger scrolling owns the wheel but is still valid tracking.
            self.anchor = self.stationary = None
            self.scroll_until = 0
            return
        if self.stationary and (p.status in ("holding", "dragging")
                                or now - self.stationary[0] > 5000):
            self.stationary = None
        if p.status not in ("tracking", "holding", "dragging") or p.epoch != self.epoch:
            self.release()
            self.since = now
            return
        if self.anchor and (p.status != "tracking" or dist(p.sent, self.anchor[1]) > .035):
            self.anchor = None
        if self.scroll_until:
            if (now >= self.scroll_until or p.status != "tracking" or self.hand.down
                    or (self.mode == "hand" and (p.pointer.button or p.pointer.action))):
                self.scroll_until = 0
            elif now >= self.next_scroll:
                self._tick(now)

    def _tick(self, now):
        self.message = "Scrolling up" if self.direction > 0 else "Scrolling down"
        if not self.client.scroll(vertical=self.direction, source=f"voice-{self.epoch}", timeout=.35):
            self.scroll_until = 0
            self.message = "Wheel rejected - check native session"
        self.next_scroll = now + 200

    def _cursor_sample(self):
        # A stationary click needs two matching native samples. Never move
        # back to an old camera position when calibration is unavailable.
        cursor = self.client.query_cursor(timeout=.35)
        if (cursor and cursor.ok and cursor.fresh and not cursor.physical_button_down
                and cursor.coordinate_space == "normalized"
                and 0 <= cursor.x <= 1 and 0 <= cursor.y <= 1):
            return cursor.display_id, cursor.x, cursor.y

    def onset(self, start):
        p = self.pointer
        self.anchor = self.stationary = None
        if (self.armed and self.voice_since <= start and p.epoch == self.epoch
                and p.status in ("calibrating", "lost", "voice only")
                and not self.hand.down and not self.held_until):
            sample = self._cursor_sample()
            if sample:
                self.stationary = start, sample
        if (start >= self.since and p.status == "tracking" and p.sent is not None
                and not self.hand.down and not self.held_until and self.armed):
            self.anchor = start, p.sent

    def command(self, command, start, now):
        # Only the native keyboard gate may change the session state.
        if command not in POINTER_COMMANDS:
            return
        if command in ("click", "double click", "right click", "hold", "release", "scroll up", "scroll down", "stop scrolling"):
            self.message = "Tracking changed - please repeat"
        calibrating = command == "calibrate"
        if not self.armed:
            if calibrating:
                self.message = "Paused · Ctrl+Shift+G to arm"
            return
        anchor, self.anchor = self.anchor, None
        stationary, self.stationary = self.stationary, None
        if command == "release":
            if self.hand.down or (self.mode == "hand" and self.held_until):
                self.reset(now)
            elif self.held_until:
                # A voice drag does not change head calibration.
                self.release()
                self.voice_since = now
            self.message = "Released"
            return
        if command == "stop scrolling":
            self.message = "Scrolling stopped"
            self.hand.stop_scroll()
            self.scroll_until = 0
            return
        if (not self.epoch or not (self.epoch & 1) or start < max(self.armed_since, self.voice_since)
                or not 0 <= now - start <= 5000):
            if calibrating:
                self.message = "Repeat calibrate"
            return
        if command in ("head mode", "hand mode"):
            if self.voice_only:
                self.message = "Restart without --voice-only to use tracking"
                return
            if self.mode == command.split()[0]:
                return
            self.reset(now)
            self.mode = command.split()[0]
            return

        if self.hand.down or self.held_until:
            self.message = "Release the button first"
            return
        if command in ("center", "calibrate"):
            if self.voice_only and calibrating:
                self.message = "Voice only · Camera off"
                return
            p = self.pointer
            info = p.health()
            if not info["bridge_active"] or info["bridge_epoch"] != self.epoch:
                self.message = "Session changed · Try again"
                return
            # Cancel an uncommitted pinch instead of letting it swallow the
            # request. A real held button is still protected above.
            self.reset(now)
            p._prepare(True, info)
            if p.status != "calibrating":
                self.message = "Session changed · Try again"
                return
            if calibrating:
                if self.mode == "head":
                    p.pointer.calibrated_span = None
                else:
                    p.pointer.calibration = None
                self.calibration_start = now, time.perf_counter()
            self.message = "Calibrating" if calibrating else "Centered"
            return
        if self.mode == "hand" and (self.hand.pointer.button or self.hand.pointer.action):
            return
        if command in ("scroll up", "scroll down"):
            if self.pointer.epoch != self.epoch:
                return
            if stationary or self.pointer.status in ("calibrating", "lost", "voice only"):
                if not stationary or stationary[0] != start or self._cursor_sample() != stationary[1]:
                    self.message = "Cursor changed - repeat scroll"
                    return
                # Without tracking, allow one deliberate step, never a latched scroll.
                self.scroll_until = 0
                self.direction = 1 if command == "scroll up" else -1
                self._tick(now)
                return
            if self.pointer.status != "tracking" or start < self.since:
                return
            self.direction = 1 if command == "scroll up" else -1
            self.scroll_until = now + 3000
            self._tick(now)
            return
        fixed = (stationary and stationary[0] == start and command != "hold"
                 and self.pointer.status in ("calibrating", "lost", "voice only", "tracking")
                 and self.pointer.epoch == self.epoch and self._cursor_sample() == stationary[1])
        if not fixed and (not anchor or anchor[0] != start or start < self.since):
            self.message = "Target moved - hold still and repeat"
            return
        if command not in ("click", "right click", "double click", "hold"):
            return
        self.scroll_until = 0
        if not fixed and not self.pointer._move(anchor[1]):
            return
        button = MouseButton.RIGHT if command == "right click" else MouseButton.LEFT
        for _ in range(2 if command == "double click" else 1):
            if not self.client.set_button(button, True, source=f"hand-{self.epoch}", timeout=.35):
                self.message = "Button rejected - check native session"
                return
            self.held_until = now + 8000
            if command == "hold":
                self.message = "Holding"
            else:
                self.release()
                self.message = "Clicked"
