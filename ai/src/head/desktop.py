"""Opt-in bridge movement through an exclusively owned native session."""
import math
import time

from .motion import Pointer, Settings


class DesktopBridge:
    source = "bridge"

    def __init__(self, client, settings=Settings(smoothing_ms=110, dead_zone=.65)):
        self.client = client
        self.pointer = Pointer("bridge", settings)
        self.epoch = None
        self.sent = None
        self.status = "paused"

    def health(self):
        info = self.client.query_health(timeout=.5)
        if (not info or type(info.get("bridge_epoch")) is not int
                or type(info.get("bridge_active")) is not bool
                or type(info.get("bridge_center")) is not bool
                or not info.get("backend_ready")):
            raise RuntimeError("Bridge safety controls unavailable. Rebuild gestureflow_core.")
        return info

    def _anchor(self, xy):
        self.pointer.xy = self.sent = xy
        self.pointer.recenter()
        self.status = "calibrating"

    def _rejected(self):
        # An override can race an in-flight command. Never retry that move.
        if self.health()["bridge_epoch"] == self.epoch:
            raise RuntimeError("Native engine rejected bridge input.")
        self.status = "paused"

    def _move(self, xy):
        if not self.client.move(*xy, display_id="primary", source=f"{self.source}-{self.epoch}",
                                wait=True, timeout=.35):
            self._rejected()
            return False
        self.sent = xy
        return True

    def _prepare(self, center, info=None):
        if info is None:
            info = self.health()
        changed = info["bridge_epoch"] != self.epoch
        self.epoch = info["bridge_epoch"]
        if not info["bridge_active"]:
            if not self.client.paused and not self.client.pause():
                raise RuntimeError("Pause failed")
            self.status = "paused"
            return

        if changed:
            cursor = self.client.query_cursor(timeout=.5)
            if (not cursor or not cursor.ok or not cursor.fresh or cursor.physical_button_down
                    or cursor.display_id != "primary" or cursor.coordinate_space != "normalized"
                    or not all(math.isfinite(v) and 0 <= v <= 1 for v in (cursor.x, cursor.y))):
                raise RuntimeError("Release mouse buttons and start on the primary display.")
            if self.client.paused and not self.client.resume(timeout=.5):
                self._rejected()
                return
            self._anchor((cursor.x, cursor.y))
            center = center or info["bridge_center"]
        elif self.client.paused:
            raise RuntimeError("Unexpected session pause. Restart to rearm.")

        if center:
            if self._move((.5, .5)):
                self._anchor((.5, .5))
            return

        return True

    def step(self, pose, *, center=False, info=None):
        if not self._prepare(center, info):
            return
        point = self.pointer.update(pose, time.perf_counter())
        self.status = self.pointer.state
        if self.status == "tracking" and point != self.sent:
            self._move(point)
