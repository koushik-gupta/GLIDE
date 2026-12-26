"""PIP pointing and optional button gestures through GLIDE's native IPC gate."""
import time

from hand_tracking import HandPointer, Settings
from head.desktop import DesktopBridge
from input_client import MouseButton


class DesktopHand(DesktopBridge):
    source = "hand"

    def __init__(self, client, settings=Settings(), *, clicks=False):
        super().__init__(client)
        self.pointer = HandPointer("pip", settings)
        self.clicks = clicks
        self.down = False

    def health(self):
        info = super().health()
        if info.get("hand_mode") is not True or info.get("hand_buttons") is not self.clicks:
            raise RuntimeError("Hand controls unavailable. Rebuild gestureflow_core.")
        return info

    def _release(self):
        if self.down:
            if not self.client.release_all(timeout=.35):
                raise RuntimeError("Native release failed. Ending hand session.")
            self.down = False

    def _anchor(self, xy):
        self.pointer.xy = self.sent = xy
        self.pointer.reset()
        self.status = "calibrating"

    def _press(self, button):
        if not self.client.set_button(button, True, source=f"hand-{self.epoch}", timeout=.35):
            self._rejected()
            return False
        self.down = True
        return True

    def step(self, frame, *, center=False, info=None):
        if info is None:
            info = self.health()
        if center or info["bridge_epoch"] != self.epoch or not info["bridge_active"]:
            self._release()
            self.pointer.reset()
        if not self._prepare(center, info):
            return
        p = self.pointer
        p.update(frame, time.perf_counter())
        self.status = p.state
        if p.state != "tracking":
            self._release()
            return

        if self.clicks:
            if p.action in ("left_click", "right_click", "drop"):
                # Short taps commit only on confirmed reopening. Long holds
                # already have a native down and must never click twice.
                if not self.down and p.action != "drop":
                    button = MouseButton.RIGHT if p.action == "right_click" else MouseButton.LEFT
                    if not self._press(button):
                        return
                self._release()
                return
            if p.button != "left":
                self._release()
            elif not self.down and p.pinch.since is None and frame.capture_t - p.pressed_at >= .25:
                if not self._press(MouseButton.LEFT):
                    return
            if self.down:
                self.status = "dragging" if p.dragging else "holding"
            if p.button and not self.down:
                return

        if p.xy != self.sent:
            if not self._move(p.xy):
                self._release()
