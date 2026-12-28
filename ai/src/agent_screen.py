"""Windows workspace metadata. Never return titles, paths, pixels or handles."""
from collections import Counter
from pathlib import Path

from agent_privacy import excluded
from agent_policy import APPS, Refused
from agent_windows import Outcome, executable, known

KNOWN = set(APPS) - {"browser"}


def overlap(a, b):
    return max(0, min(a[2], b[2])-max(a[0], b[0])) * max(0, min(a[3], b[3])-max(a[1], b[1]))


def placement(rect, displays):
    index = max(range(len(displays)), key=lambda i: overlap(displays[i], rect))
    monitor = displays[index]
    if not overlap(monitor, rect):
        return None
    width = monitor[2] - monitor[0]
    if overlap(monitor, rect) >= .85 * overlap(monitor, monitor):
        zone = "full"
    else:
        x = (max(rect[0], monitor[0]) + min(rect[2], monitor[2])) / 2 - monitor[0]
        zone = "left" if x < .4*width else "right" if x > .6*width else "center"
    return index + 1, zone


def workspace():
    import ctypes
    import psutil
    import win32api
    import win32gui
    import win32process

    displays = [win32api.GetMonitorInfo(handle) for handle, _, _ in win32api.EnumDisplayMonitors()]
    displays.sort(key=lambda d: (not (d["Flags"] & 1), d["Monitor"]))
    bounds = [d["Monitor"] for d in displays]
    if not 1 <= len(bounds) <= 16:
        raise ValueError()
    paths = {}
    for name in KNOWN:
        try:
            paths[executable(name)] = name
        except (Refused, OSError):
            continue
    paths[known("local") / "Programs/Microsoft VS Code/Code.exe"] = "code"
    packages = known("programs") / "WindowsApps"
    foreground = win32gui.GetForegroundWindow()
    rows = []
    cache = {}

    def visit(hwnd, _):
        try:
            if (not win32gui.IsWindowVisible(hwnd) or win32gui.IsIconic(hwnd)
                    or win32gui.GetWindowLong(hwnd, -20) & 0x80 or win32gui.GetWindow(hwnd, 4)):
                return
            hidden = ctypes.c_int()
            if ctypes.windll.dwmapi.DwmGetWindowAttribute(
                    ctypes.c_void_p(hwnd), 14, ctypes.byref(hidden), 4) or hidden.value:
                return
            pos = placement(win32gui.GetWindowRect(hwnd), bounds)
            if not pos:
                return
            pid = win32process.GetWindowThreadProcessId(hwnd)[1]
            if pid not in cache:
                path = Path(psutil.Process(pid).exe())
                name = paths.get(path)
                if not name and path.is_relative_to(packages):
                    package = path.relative_to(packages).parts[0]
                    if package.startswith("Microsoft.WindowsNotepad_") and path.name.lower() == "notepad.exe":
                        name = "notepad"
                    elif package.startswith("Microsoft.WindowsCalculator_") and path.name.lower() == "calculatorapp.exe":
                        name = "calculator"
                cache[pid] = name, path.name
            name, image = cache[pid]
            if name:
                title = win32gui.GetWindowText(hwnd)
                if not title or excluded(name, APPS[name], title, image):
                    return
                rows.append([name, *pos, hwnd == foreground])
        except (psutil.Error, OSError, win32gui.error):
            return

    win32gui.EnumWindows(visit, None)
    if foreground != win32gui.GetForegroundWindow() or len(rows) > 128:
        raise ValueError()
    return {"displays": len(bounds), "windows": rows}


def checked(data):
    if (type(data) is not dict or set(data) != {"displays", "windows"}
            or type(data["displays"]) is not int or not 1 <= data["displays"] <= 16
            or type(data["windows"]) is not list or len(data["windows"]) > 128):
        raise ValueError()
    rows = []
    for row in data["windows"]:
        if (type(row) is not list or len(row) != 4 or row[0] not in KNOWN
                or type(row[1]) is not int or not 1 <= row[1] <= data["displays"]
                or row[2] not in ("full", "left", "center", "right") or type(row[3]) is not bool):
            raise ValueError()
        rows.append(tuple(row))
    if sum(row[3] for row in rows) > 1:
        raise ValueError()
    return data["displays"], tuple(sorted(rows))


def describe(snapshot, target, previous=None):
    count, rows = snapshot
    def label(row):
        return f"{APPS[row[0]]} · display {row[1]} {row[2]}"

    if target == "secondary_changes":
        if count < 2 and (not previous or previous[0] < 2):
            return Outcome("No secondary display detected.", True)
        def secondary(view):
            return view[0], tuple(row for row in view[1] if row[1] > 1)
        return describe(secondary(snapshot), "changes", secondary(previous) if previous else None)
    if target == "changes":
        if previous is None:
            return Outcome("First local snapshot saved. Ask what changed again to compare.", True)
        before = Counter(row[:3] for row in previous[1])
        after = Counter(row[:3] for row in rows)
        lines = []
        if previous[0] != count:
            lines.append(f"Displays changed from {previous[0]} to {count}.")
        for prefix, delta in (("Now visible", after-before), ("No longer here", before-after)):
            lines.extend(f"{prefix} · {label(row)}" for row in delta.elements())
        active = lambda items: next((label(r) for r in items if r[3]), "unlisted window")
        if active(previous[1]) != active(rows):
            lines.append("Focus · " + active(rows))
        return Outcome("\n".join(lines[:20]) or "No change in recognized windows.", True)
    if target == "secondary" and count < 2:
        return Outcome("No secondary display detected.", True)
    lines = [label(r) + (" · active" if r[3] else "") for r in rows
             if target == "overview" or (target == "active" and r[3]) or target == r[0]
             or (target == "primary" and r[1] == 1) or (target == "secondary" and r[1] > 1)]
    if not lines:
        return Outcome("No matching supported window on screen.", True)
    return Outcome(f"{count} display(s) · display 1 is primary\n" + "\n".join(lines[:20])
                   + ("\nMore windows omitted." if len(lines) > 20 else ""), True)


class WorkspaceWatch:
    """One off-thread sampler. Cached metadata is for comparison only, never dispatch."""
    def __init__(self, sample=workspace, log=None, *, validate=checked):
        self.validate = validate
        from threading import Condition, Thread
        self.sample, self.log = sample, log
        self.condition = Condition()
        self.session = self.latest = self.previous = None
        self.sampled_at = 0.
        self.interval = 2.
        self.closed = False
        self.worker = Thread(target=self.run, name="GLIDE workspace", daemon=True)
        self.worker.start()

    def configure(self, session, active=False):
        with self.condition:
            interval = .65 if active else 2.
            if session != self.session:
                self.latest = self.previous = None
            if self.session != session or interval != self.interval:
                self.session, self.interval = session, interval
                self.condition.notify()

    def baseline(self, session, fresh):
        with self.condition:
            if not session or session != self.session:
                return None
            return self.previous if fresh == self.latest else self.latest

    def run(self):
        from time import monotonic
        while True:
            with self.condition:
                self.condition.wait_for(lambda: self.closed or self.session is not None)
                if self.closed:
                    return
                session = self.session
            start = monotonic()
            try:
                current = self.validate(self.sample())
            except Exception:
                current = None
            with self.condition:
                if self.closed:
                    return
                if session != self.session:
                    continue
                self.sampled_at = monotonic()
                if current is None:
                    self.previous = self.latest = None
                elif current != self.latest:
                    self.previous, self.latest = self.latest, current
                if self.log:
                    self.log.emit("observation", available=current is not None,
                                  elapsed_ms=round((monotonic()-start)*1000))
                self.condition.wait(self.interval if current else 3.)

    def close(self):
        with self.condition:
            self.closed = True
            self.latest = self.previous = self.session = None
            self.condition.notify()
        self.worker.join(timeout=.5)
