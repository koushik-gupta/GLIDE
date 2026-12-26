"""PIP pointing and optional button gestures through GLIDE's native IPC gate."""
import time
from math import dist

from gestures import classify_pose, finger_states, scroll_direction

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
        self.wheel_last = self.wheel_next = 0.
        self.wheel = "NEUTRAL"
        self.wheel_blocked = False

    def stop_scroll(self):
        # A spoken stop requires lowering the fingers before the next scroll.
        self.wheel_blocked = self.wheel != "NEUTRAL"

    def _finger_scroll(self, frame):
        p = self.pointer
        pts = p.points[:, :2]
        direction = "NEUTRAL"
        # Keep thumb contacts available to the existing pinch/drag detector.
        if (not self.down and not p.button and not p.action
                and min(dist(pts[4], pts[i]) for i in (8, 12)) > .45 * p.scale
                and all(0 <= pts[i, 0] < frame.frame_w and 0 <= pts[i, 1] < frame.frame_h
                        for i in (4, 8, 12, 16, 20))):
            state = finger_states(pts, dist(pts[0], pts[9]), fold_k=1.07, ext_k=1.4)
            if classify_pose(state) == "SCROLL":
                direction = scroll_direction(pts, self.wheel)
        now = frame.capture_t
        if direction == "NEUTRAL":
            if self.wheel != "NEUTRAL" and not p.button:
                p.anchor = p.filtered.copy()
                p.xy = self.sent
            self.wheel = "NEUTRAL"
            self.wheel_blocked = False
            return False
        if direction != self.wheel or now - self.wheel_last > .18:
            self.wheel = direction
            self.wheel_next = now + .16
        self.wheel_last = now
        # Rebase even during dwell so entering and leaving cannot move the target.
        p.anchor = p.filtered.copy()
        p.xy = self.sent
        self.status = "scroll " + direction.lower()
        if self.wheel_blocked:
            self.status = "lower fingers"
        elif now >= self.wheel_next:
            # The native gate uses the same session token for both wheel sources.
            if not self.client.scroll(vertical=1 if direction == "UP" else -1,
                                      source=f"voice-{self.epoch}", timeout=.35):
                self.wheel_blocked = True
                self.status = "scroll rejected"
            self.wheel_next = now + .20
        return True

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
            self.wheel = "NEUTRAL"
        if not self._prepare(center, info):
            return
        p = self.pointer
        p.update(frame, time.perf_counter())
        self.status = p.state
        if p.state != "tracking":
            self.wheel = "NEUTRAL"
            self._release()
            return
        if info.get("voice_controls") and self._finger_scroll(frame):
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
