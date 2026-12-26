"""Serialize local voice and pointer events on the camera thread."""
from math import dist
import time

from hand_desktop_controller import DesktopHand
from head.desktop import DesktopBridge
from head.pose import estimate
from input_client import MouseButton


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
        self.armed_since = 0
        self.anchor = None
        self.paused = False
        self.held_until = 0
        self.scroll_until = 0
        self.message = "Waiting for microphone"
        self.since = 0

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
        self.head.epoch = self.hand.epoch = None
        self.hand.pointer.reset()
        self.hand.wheel = "NEUTRAL"
        self.since = now

    def step(self, frame, now, center=False):
        info = self.hand.health()
        if not info.get("voice_controls"):
            raise RuntimeError("Rebuild gestureflow_core before using voice controls.")
        self.armed = info["bridge_active"]
        if info["bridge_epoch"] != self.epoch:
            self.armed_since = now
            self.reset(now)
            self.epoch = info["bridge_epoch"]
            self.paused = False
        p = self.pointer
        if not info["bridge_active"]:
            self.release()
            p._prepare(False, info)
            return
        if self.paused:
            p.status = "voice paused"
            return
        if center:
            self.reset(now)
        if self.held_until and now >= self.held_until:
            self.reset(now)
        # A voice drag owns the left button until release or loss.
        if self.mode == "head":
            p.step(estimate(frame, min_confidence=0.), center=center, info=info)
        elif self.held_until:
            if p._prepare(center, info):
                p.pointer.update(frame, time.perf_counter())
                p.status = p.pointer.state
                if p.status == "tracking" and p.pointer.xy != p.sent:
                    p._move(p.pointer.xy)
        else:
            p.step(frame, center=center, info=info)
        if p is self.hand and self.hand.wheel != "NEUTRAL" and not self.held_until:
            # Finger scrolling owns the wheel but is still valid tracking.
            self.anchor = None
            self.scroll_until = 0
            return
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
        if not self.client.scroll(vertical=self.direction, source=f"voice-{self.epoch}", timeout=.35):
            self.scroll_until = 0
            self.message = "Wheel rejected - check native session"
        self.next_scroll = now + 200

    def onset(self, start):
        p = self.pointer
        self.anchor = None
        if (start >= self.since and p.status == "tracking" and p.sent is not None
                and not self.hand.down and not self.held_until and not self.paused):
            self.anchor = start, p.sent

    def command(self, command, start, now):
        anchor, self.anchor = self.anchor, None
        if command == "release":
            if self.held_until or self.hand.down:
                self.reset(now)
            return
        if command == "stop scrolling":
            self.hand.stop_scroll()
            self.scroll_until = 0
            return
        if not command or not self.epoch or not (self.epoch & 1) or start < self.since:
            if command in ("scroll up", "scroll down"):
                self.message = "Scroll needs active tracking"
            return
        if command in ("pause", "pause tracking"):
            self.reset(now)
            self.paused = True
            return
        if not 0 <= now - start <= 5000:
            return
        if self.paused:
            if command in ("resume", "resume tracking"):
                self.reset(now)
                self.paused = False
            return
        if command in ("head mode", "hand mode"):
            self.reset(now)
            self.mode = command.split()[0]
            return
        if command == "center":
            self.reset(now)
            self.pointer._prepare(True)
            return
        if self.hand.down or self.held_until:
            self.message = "Release the button first"
            return
        if self.mode == "hand" and (self.hand.pointer.button or self.hand.pointer.action):
            return
        if command in ("scroll up", "scroll down"):
            # Wheel commands use the current pointer, never a click target.
            if self.pointer.status != "tracking" or self.pointer.epoch != self.epoch:
                self.message = "Scroll needs active tracking"
                return
            self.direction = 1 if command == "scroll up" else -1
            self.scroll_until = now + 3000
            self._tick(now)
            return
        if not anchor or anchor[0] != start:
            self.message = "Target moved - hold still and repeat"
            return
        if command not in ("click", "right click", "double click", "hold"):
            return
        self.scroll_until = 0
        if not self.pointer._move(anchor[1]):
            return
        button = MouseButton.RIGHT if command == "right click" else MouseButton.LEFT
        for _ in range(2 if command == "double click" else 1):
            if not self.client.set_button(button, True, source=f"hand-{self.epoch}", timeout=.35):
                return
            self.held_until = now + 8000
            if command != "hold":
                self.release()
