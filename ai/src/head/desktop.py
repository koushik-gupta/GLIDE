"""Opt-in bridge movement through an exclusively owned native session."""
import math
import time

from .motion import Pointer, Settings


class DesktopLayout:
    """Translate monitor-local readback to the Win32 virtual desktop, in pixels."""
    def __init__(self, displays):
        self.displays = {d.id: d for d in displays}
        if (not displays or len(self.displays) != len(displays)
                or any(not all(map(math.isfinite, (d.origin_x, d.origin_y, d.width, d.height)))
                       or d.width < 2 or d.height < 2 for d in displays)):
            raise RuntimeError("Invalid monitor layout. Check Windows display settings.")
        self.x = min(d.origin_x for d in displays)
        self.y = min(d.origin_y for d in displays)
        self.w = max(d.origin_x+d.width-1 for d in displays)-self.x
        self.h = max(d.origin_y+d.height-1 for d in displays)-self.y

    def position(self, monitor, x, y):
        d = self.displays[monitor]
        return ((d.origin_x-self.x+x*(d.width-1))/self.w,
                (d.origin_y-self.y+y*(d.height-1))/self.h)

    def project(self, xy):
        # A bounding box can contain blank regions above a shorter monitor.
        x, y = self.x+xy[0]*self.w, self.y+xy[1]*self.h
        def nearest(d):
            px = max(d.origin_x, min(x, d.origin_x+d.width-1))
            py = max(d.origin_y, min(y, d.origin_y+d.height-1))
            return (px-x)**2+(py-y)**2, d.id, px, py
        distance, monitor, px, py = min(map(nearest, self.displays.values()))
        return monitor, xy if not distance else ((px-self.x)/self.w, (py-self.y)/self.h)


class DesktopBridge:
    source = "bridge"

    def __init__(self, client, settings=Settings(smoothing_ms=110, dead_zone=.65)):
        self.client = client
        self.pointer = Pointer("bridge", settings)
        self.epoch = None
        self.sent = None
        self.layout = None
        self.status = "paused"

    def health(self):
        info = self.client.query_health(timeout=2.0)
        if (not info or type(info.get("bridge_epoch")) is not int
                or type(info.get("bridge_active")) is not bool
                or type(info.get("bridge_center")) is not bool
                or not info.get("backend_ready")):
            raise RuntimeError("Bridge safety controls unavailable. Rebuild gestureflow_core.")
        return info

    def _anchor(self, xy):
        self.pointer.xy = self.sent = xy
        self.pointer.recenter()
        self.pointer.desktop_bounds = None
        if self.layout:
            monitor, _ = self.layout.project(xy)
            self.pointer.desktop_bounds = tuple(zip(self.layout.position(monitor, 0., 0.),
                                                    self.layout.position(monitor, 1., 1.)))
        self.status = "calibrating"

    def _rejected(self):
        # An override can race an in-flight command. Never retry that move.
        if self.health()["bridge_epoch"] == self.epoch:
            raise RuntimeError("Native engine rejected bridge input.")
        self.status = "paused"

    def _move(self, xy):
        target = self.layout.project(xy)[1] if self.layout else xy
        display = "virtual" if self.layout else "primary"
        if not self.client.move(*target, display_id=display, source=f"{self.source}-{self.epoch}",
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
            self.layout = None
            if info.get("bridge_virtual") is True:
                displays = self.client.query_displays(timeout=.5)
                if not displays:
                    raise RuntimeError("Cannot read Windows display layout.")
                if len(displays) > 1:
                    self.layout = DesktopLayout(displays)
            cursor = self.client.query_cursor(timeout=.5)
            if (not cursor or not cursor.ok or not cursor.fresh or cursor.physical_button_down
                    or cursor.display_id not in (self.layout.displays if self.layout else ("primary",))
                    or cursor.coordinate_space != "normalized"
                    or not all(math.isfinite(v) and 0 <= v <= 1 for v in (cursor.x, cursor.y))):
                raise RuntimeError("Invalid cursor readback. Release mouse buttons and check the engine build.")
            if self.client.paused and not self.client.resume(timeout=.5):
                self._rejected()
                return
            xy = (cursor.x, cursor.y)
            self._anchor(self.layout.position(cursor.display_id, *xy) if self.layout else xy)
            center = center or info["bridge_center"]
        elif self.client.paused:
            raise RuntimeError("Unexpected session pause. Restart to rearm.")

        if center:
            middle = (.5, .5)
            if self.layout:
                monitor, _ = self.layout.project(self.sent)
                middle = self.layout.position(monitor, .5, .5)
            if self._move(middle):
                self._anchor(middle)
            return

        return True

    def step(self, pose, *, center=False, info=None):
        if not self._prepare(center, info):
            return
        point = self.pointer.update(pose, time.perf_counter())
        self.status = self.pointer.state
        if self.status == "tracking" and point != self.sent:
            self._move(point)
