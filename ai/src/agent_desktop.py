"""Autonomous mode's only OS input boundary. No shell, clipboard or app-specific routes."""
import base64
from dataclasses import dataclass
import json
import threading
import time

import cv2
import numpy as np

from agent_policy import Refused
from agent_privacy import excluded


@dataclass(frozen=True)
class Frame:
    window: tuple  # hwnd, pid, executable, title, physical bounds
    controls: tuple
    pixels: np.ndarray

    def packet(self):
        ok, buf = cv2.imencode(".jpg", self.pixels, [cv2.IMWRITE_JPEG_QUALITY, 85])
        if not ok:
            raise Refused("Capture unavailable.")
        return dict(image=base64.b64encode(buf).decode("ascii"),
                    screen=dict(window=self.window[2:4], controls=self.controls,
                                size=list(self.pixels.shape[1::-1])))

    def changed(self, other):
        if self.window != other.window or self.controls != other.controls:
            return True
        delta = cv2.absdiff(self.pixels, other.pixels)
        return np.count_nonzero(delta.max(axis=2) > 32) >= 24

    def point(self, x, y):
        h, w = self.pixels.shape[:2]
        if type(x) is not int or type(y) is not int or not (0 <= x < w and 0 <= y < h):
            raise Refused("Point outside the image.")
        left, top, right, bottom = self.window[-1]
        return left + x*(right-left)//w, top + y*(bottom-top)//h


@dataclass(frozen=True)
class Target:
    identity: tuple
    role: str
    name: str
    password: bool


@dataclass(frozen=True)
class Action:
    tool: str
    points: tuple
    value: object
    targets: tuple


def resolve(desktop, frame, tool, args):
    """Derive the affected controls locally. Model labels, claims and approval flags are invalid."""
    if type(args) is not dict:
        raise Refused("Invalid arguments.")
    points, value = (), None
    if tool in ("click", "double_click", "right_click", "drag", "scroll"):
        extra = {"drag": {"to_x", "to_y"}, "scroll": {"ticks"}}.get(tool, set())
        if set(args) != {"x", "y"} | extra:
            raise Refused("Invalid pointer input.")
        points = (frame.point(args["x"], args["y"]),)
        if tool == "drag":
            points += (frame.point(args["to_x"], args["to_y"]),)
        if tool == "scroll":
            value = args["ticks"]
            if type(value) is not int or not 1 <= abs(value) <= 5:
                raise Refused("Invalid scroll.")
    elif tool in ("type_text", "hotkey"):
        field = "text" if tool == "type_text" else "keys"
        value = args.get(field)
        if (set(args) != {field} or type(value) is not str or not value.isprintable()
                or not 0 < len(value) <= 400 or excluded(value)):
            raise Refused("Invalid or protected input.")
        if tool == "hotkey":
            value = desktop.chord(value)
    else:
        raise Refused("Unsupported action.")
    targets = tuple(desktop.target(frame.window, p) for p in (points or (None,)))
    if any(t.password or excluded(t.name, t.role) for t in targets):
        raise Refused("Protected control.")
    if tool == "type_text" and not desktop.editable(targets[0]):
        raise Refused("Focus a writable control first.")
    return Action(tool, points, value, targets)


def approve_and_execute(desktop, frame, tool, args, valid, request):
    """Single-use approval for the concrete effect, including unknown click/Enter semantics."""
    if not valid():
        return dict(stale=True)
    if excluded(*frame.window[2:4]):
        raise Refused("Protected window.")
    if desktop.window() != frame.window:
        return dict(stale=True)
    action = resolve(desktop, frame, tool, args)
    # Even typing can execute shortcuts or submit. There is no trusted/pinned exception.
    details = json.dumps(dict(window=frame.window[2:4],
                              controls=[(t.role, t.name) for t in action.targets],
                              input=tool, args=args), ensure_ascii=True)
    if len(details) > 1500:
        raise Refused("Target too long to review.")
    warning = ("This input may send, submit, buy, delete, install or run a command. "
               "Approve only if you recognize the target and intend its effect.")
    if not valid():
        return dict(stale=True)
    approved = desktop.confirm(f"{warning}\n\nYour request: {request}\n\n"
                                          f"Untrusted window and exact input:\n{details}\n\nAllow once?")
    if not valid():
        return dict(stale=True)
    if not approved:
        raise Refused("Action not approved.")
    fresh = desktop.capture()
    if frame.changed(fresh) or action != resolve(desktop, fresh, tool, args) or not valid():
        return dict(stale=True)

    def guard(point=None):
        if not valid() or desktop.window() != fresh.window:
            raise Refused("Stopped or window changed.")
        # A focus change midway through typing must not redirect the remainder.
        if not action.points:
            current = desktop.target(fresh.window, None)
            if (current.password or excluded(current.name, current.role)
                    or current.identity != action.targets[0].identity):
                raise Refused("Focus changed.")
        elif point is not None:
            current = desktop.target(fresh.window, point)
            if current.password or excluded(current.name):
                raise Refused("Protected control.")
            if point in action.points and current != action.targets[action.points.index(point)]:
                raise Refused("Pointer target changed.")
        if not valid():
            raise Refused("Input cancelled.")

    desktop.dispatch(action, guard)
    for delay in (.18, .35, .6):
        time.sleep(delay)
        if not valid():
            return dict(changed=False)
        after = desktop.capture()
        if fresh.changed(after):
            return dict(changed=True)
    return dict(changed=False)


class WindowsDesktop:
    """Thread-confined UI Automation and window-only PrintWindow capture."""
    def __init__(self):
        import ctypes
        import comtypes.client
        import win32gui
        import win32api
        import win32process
        self.gui, self.api, self.process = win32gui, win32api, win32process
        self.user = ctypes.windll.user32
        self.user.SetThreadDpiAwarenessContext(ctypes.c_void_p(-4))
        u = self.u = comtypes.client.GetModule("UIAutomationCore.dll")
        self.ui = comtypes.client.CreateObject(u.CUIAutomation, interface=u.IUIAutomation)
        self.visible = self.ui.CreatePropertyCondition(u.UIA_IsOffscreenPropertyId, False)
        self.password = self.ui.CreatePropertyCondition(u.UIA_IsPasswordPropertyId, True)
        self.thread = threading.get_native_id()

    def window(self):
        import os
        import psutil
        hwnd = self.gui.GetForegroundWindow()
        _, pid = self.process.GetWindowThreadProcessId(hwnd)
        title, name = self.gui.GetWindowText(hwnd), psutil.Process(pid).name()
        if not hwnd or pid == os.getpid() or self.gui.IsIconic(hwnd) or excluded(title, name):
            raise Refused("Protected or unavailable foreground window.")
        return hwnd, pid, name, title, self.gui.GetWindowRect(hwnd)

    def target(self, window, point):
        hwnd = window[0]
        if point is None:
            element = self.ui.GetFocusedElement()
        else:
            import ctypes
            from ctypes import wintypes
            if self.user.GetAncestor(ctypes.c_void_p(self.gui.WindowFromPoint(point)), 2) != hwnd:
                raise Refused("Obscured target.")
            point_type = getattr(self.u, "tagPOINT", wintypes.POINT)
            element = self.ui.ElementFromPoint(point_type(*point))
        if (not element or not element.CurrentIsEnabled or element.CurrentIsOffscreen
                or element.CurrentProcessId != window[1]):
            raise Refused("Target unavailable.")
        runtime = tuple(element.GetRuntimeId())
        if not runtime:
            raise Refused("Missing control identity.")
        return Target((hwnd, runtime, element.CurrentControlType), element.CurrentLocalizedControlType,
                      element.CurrentName or "", bool(element.CurrentIsPassword))

    def editable(self, target):
        return target.identity[-1] in (self.u.UIA_EditControlTypeId, self.u.UIA_DocumentControlTypeId)

    def capture(self):
        import ctypes
        import win32ui
        window = self.window()
        hwnd = window[0]
        left, top, right, bottom = window[-1]
        w, h = right-left, bottom-top
        if min(w, h) < 16 or w*h > 34_000_000:
            raise Refused("Invalid window dimensions.")
        root = self.ui.ElementFromHandle(hwnd)
        if root.FindFirst(self.u.TreeScope_Subtree, self.password):
            raise Refused("Password window.")
        focused = self.ui.GetFocusedElement()
        if focused and focused.CurrentIsPassword:
            raise Refused("Password field.")
        nodes = root.FindAll(self.u.TreeScope_Subtree, self.visible)
        if nodes.Length > 1500:
            raise Refused("Too many controls to check.")
        scale = min(1., 1440/max(w, h))
        controls = []
        for i in range(nodes.Length):
            node = nodes.GetElement(i)
            if node.CurrentIsPassword:
                raise Refused("Password field.")
            name = node.CurrentName or ""
            value = node.GetCurrentPropertyValue(self.u.UIA_ValueValuePropertyId)
            if excluded(name, value if isinstance(value, str) else ""):
                raise Refused("Sensitive window content.")
            if name and len(controls) < 100:
                r = node.CurrentBoundingRectangle
                controls.append((node.CurrentLocalizedControlType, name[:100],
                                 round((r.left-left)*scale), round((r.top-top)*scale),
                                 bool(node.CurrentHasKeyboardFocus)))
        if self.window() != window:
            raise Refused("Window changed during inspection.")
        handle = self.gui.GetWindowDC(hwnd)
        dc = win32ui.CreateDCFromHandle(handle)
        mem = dc.CreateCompatibleDC()
        bitmap = win32ui.CreateBitmap()
        try:
            bitmap.CreateCompatibleBitmap(dc, w, h)
            old = mem.SelectObject(bitmap)
            try:
                ctypes.windll.gdi32.PatBlt(ctypes.c_void_p(mem.GetSafeHdc()), 0, 0, w, h, 0x00000042)
                if not self.user.PrintWindow(ctypes.c_void_p(hwnd), ctypes.c_void_p(mem.GetSafeHdc()), 2):
                    raise Refused("Window capture refused.")
                pixels = np.frombuffer(bitmap.GetBitmapBits(True), np.uint8).reshape(h, w, 4)
                image = cv2.resize(pixels[:, :, :3], (round(w*scale), round(h*scale)),
                                   interpolation=cv2.INTER_AREA)
            finally:
                mem.SelectObject(old)
        finally:
            self.gui.DeleteObject(bitmap.GetHandle())
            mem.DeleteDC()
            dc.DeleteDC()
            self.gui.ReleaseDC(hwnd, handle)
        if self.window() != window or root.FindFirst(self.u.TreeScope_Subtree, self.password) or not image.any():
            raise Refused("Capture unsafe or unavailable.")
        return Frame(window, tuple(controls), image)

    def confirm(self, message):
        # No is the default. This is independent of the model and the app being operated.
        return self.user.MessageBoxW(0, message, "GLIDE | Autonomous mode", 0x40000 | 0x100 | 0x30 | 4) == 6

    def dismiss(self):
        import ctypes
        from ctypes import wintypes

        @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        def close(hwnd, _):
            if self.gui.GetClassName(hwnd) == "#32770" and self.gui.GetWindowText(hwnd) == "GLIDE | Autonomous mode":
                self.gui.PostMessage(hwnd, 0x111, 7, 0)
            return True
        self.user.EnumThreadWindows(self.thread, close, 0)

    def chord(self, keys):
        import win32con
        parts = keys.upper().split("+")
        if len(parts) > 4 or any(not p.isascii() or not p.isalnum() for p in parts):
            raise Refused("Invalid chord.")
        if len(parts[-1]) == 1:
            last = ord(parts[-1])
        else:
            last = getattr(win32con, "VK_" + {"ENTER":"RETURN", "ESC":"ESCAPE",
                                             "BACKSPACE":"BACK"}.get(parts[-1], parts[-1]), None)
        mods = [dict(CTRL=17, SHIFT=16, ALT=18, WIN=91).get(p) for p in parts[:-1]]
        if not last or not all(mods) or len(set(mods)) != len(mods) or last < 8:
            raise Refused("Unsupported chord.")
        return tuple(mods + [last])

    def dispatch(self, action, guard):
        import ctypes as c
        from ctypes import wintypes as w
        api = self.api
        if any(api.GetAsyncKeyState(k) & 0x8000 for k in (1, 2, 16, 17, 18, 91, 92)):
            raise Refused("Release the keyboard and pointer.")
        if action.tool == "type_text":
            class Key(c.Structure):
                _fields_ = [("vk", w.WORD), ("scan", w.WORD), ("flags", w.DWORD),
                            ("time", w.DWORD), ("extra", c.c_size_t)]
            class Input(c.Structure):
                _fields_ = [("kind", w.DWORD), ("key", Key), ("padding", c.c_byte * 8)]
            for ch in action.value:
                data = ch.encode("utf-16-le")
                events = [Input(1, Key(0, int.from_bytes(data[i:i+2], "little"), flag))
                          for i in range(0, len(data), 2) for flag in (4, 6)]
                guard()
                if self.user.SendInput(len(events), (Input*len(events))(*events), c.sizeof(Input)) != len(events):
                    raise Refused("Text input interrupted.")
            return
        if action.tool == "hotkey":
            held = []
            try:
                for key in action.value:
                    guard()
                    api.keybd_event(key, 0, 0, 0)
                    held.append(key)
            finally:
                for key in reversed(held):
                    api.keybd_event(key, 0, 2, 0)
            return
        point = action.points[0]
        guard(point)
        api.SetCursorPos(point)
        guard(point)
        if action.tool == "scroll":
            if api.GetCursorPos() != point:
                raise Refused("Pointer moved.")
            api.mouse_event(0x800, 0, 0, 120*action.value, 0)
            return
        down, up = (8, 16) if action.tool == "right_click" else (2, 4)
        for _ in range(2 if action.tool == "double_click" else 1):
            guard(point)
            if api.GetCursorPos() != point:
                raise Refused("Pointer moved.")
            api.mouse_event(down, 0, 0, 0, 0)
            try:
                if action.tool == "drag":
                    x, y = point
                    end_x, end_y = action.points[1]
                    for i in range(1, 25):
                        p = (x + (end_x-x)*i//24, y + (end_y-y)*i//24)
                        guard(p)
                        api.SetCursorPos(p)
                        time.sleep(.008)
            finally:
                api.mouse_event(up, 0, 0, 0, 0)
