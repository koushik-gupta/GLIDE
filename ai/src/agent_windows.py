"""Windows adapters. The only launch arguments are generated here."""
import ctypes
from dataclasses import dataclass
import os
from pathlib import Path
import subprocess
from time import sleep
from uuid import UUID

from agent_policy import APPS, FOLDERS, Plan, Refused, BLOCKED

# Known folders allow redirection to a different local disk without accepting
# a spoken path. Never pass a folder to a shell or interpret it as a command.
FOLDER_IDS = {
    "downloads": "374DE290-123F-4565-9164-39C4925E467B",
    "desktop": "B4BFCC3A-DB2C-424C-B029-7FE99A87C641",
    "documents": "FDD39AD0-238F-46AF-ADB4-6C85480369C7",
    "pictures": "33E28130-4E1E-4676-835A-98395C3BC3BB",
    "music": "4BD8D571-6D19-48D3-BE97-422220080E43",
    "videos": "18989B1D-99B5-455B-841C-AB7C74E4DDFC",
    "programs": "905E63B6-C1BF-494E-B29C-65B732D3D21A",
    "programs86": "7C5A40EF-A0FB-4BFC-874A-C0F2E0B9FA8E",
    "start": "A77F5D77-2E2B-44C3-A6A2-ABA601054A51",
    "common_start": "0139D44E-6AFE-49F2-8690-3DAFCAE6FFB8",
    "roaming": "3EB685DB-65F9-4CF6-A03A-E3EF65729F3D",
    "local": "F1B32785-6FBA-4FCF-9D55-7B8E7F157091",
}
INSTALL = {"chrome": "Google/Chrome/Application/chrome.exe",
           "edge": "Microsoft/Edge/Application/msedge.exe",
           "firefox": "Mozilla Firefox/firefox.exe",
           "code": "Microsoft VS Code/Code.exe"}


def known(name):
    guid = (ctypes.c_ubyte * 16).from_buffer_copy(UUID(FOLDER_IDS[name]).bytes_le)
    ptr = ctypes.c_wchar_p()
    try:
        # KF_FLAG_DONT_VERIFY: reject network locations before checking existence.
        hr = ctypes.windll.shell32.SHGetKnownFolderPath(ctypes.byref(guid), 0x4000, None,
                                                       ctypes.byref(ptr))
        if hr or not ptr.value:
            raise OSError("Folder unavailable")
        path = Path(ptr.value)
        if (not path.is_absolute() or len(path.drive) != 2
                or ctypes.windll.kernel32.GetDriveTypeW(path.anchor) != 3):
            raise OSError("Local fixed drive required")
        return path
    finally:
        ctypes.windll.ole32.CoTaskMemFree(ptr)


def browser():
    import winreg
    key = r"Software\Microsoft\Windows\Shell\Associations\UrlAssociations\https\UserChoice"
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key) as handle:
            prog = winreg.QueryValueEx(handle, "ProgId")[0].lower()
    except OSError:
        raise Refused("Set Edge, Chrome or Firefox as your default browser first.") from None
    for prefix, app in (("chromehtml", "chrome"), ("msedgehtm", "edge"), ("firefoxurl", "firefox")):
        if prog.startswith(prefix):
            return app
    raise Refused("Choose a supported default browser (Edge, Chrome or Firefox).")


def executable(app):
    import win32api
    if app in ("notepad", "calculator"):
        return Path(win32api.GetSystemDirectory()) / ("notepad.exe" if app == "notepad" else "calc.exe")
    if app == "explorer":
        return Path(win32api.GetWindowsDirectory()) / "explorer.exe"
    for base in ("programs", "programs86"):
        root = known(base)
        candidate = root / INSTALL[app]
        if candidate.is_file() and candidate.resolve().is_relative_to(root.resolve()):
            return candidate
    raise Refused(f"I couldn't find a system installation of {APPS[app]}.")


def find_window(app, exe, *, unique=False):
    import psutil
    import win32gui
    import win32process

    windows = []
    packages = {"notepad": ("Microsoft.WindowsNotepad_", "notepad.exe"),
                "calculator": ("Microsoft.WindowsCalculator_", "calculatorapp.exe")}
    package_root = known("programs") / "WindowsApps" if app in packages else None

    def visit(hwnd, _):
        if not win32gui.IsWindowVisible(hwnd) or not win32gui.GetWindowTextLength(hwnd):
            return
        if app == "explorer" and win32gui.GetClassName(hwnd) not in ("CabinetWClass", "ExploreWClass"):
            return
        try:
            _, pid = win32process.GetWindowThreadProcessId(hwnd)
            path = Path(psutil.Process(pid).exe())
            packaged = (package_root and path.is_relative_to(package_root)
                        and path.relative_to(package_root).parts[0].startswith(packages[app][0])
                        and path.name.lower() == packages[app][1])
            if app == "calculator" and path.name.lower() == "applicationframehost.exe":
                # Some packaged apps put the visible window in a shared host.
                children = []
                win32gui.EnumChildWindows(hwnd, lambda child, _: children.append(child) or True, None)
                for child in children:
                    child_pid = win32process.GetWindowThreadProcessId(child)[1]
                    candidate = Path(psutil.Process(child_pid).exe())
                    if (candidate.is_relative_to(package_root)
                            and candidate.relative_to(package_root).parts[0].startswith(packages[app][0])
                            and candidate.name.lower() in ("calculatorapp.exe", "calculator.exe")):
                        packaged = True
                        break
            if path == exe or packaged:
                windows.append(hwnd)
        except (psutil.Error, OSError):
            pass

    win32gui.EnumWindows(visit, None)
    if unique and len(windows) > 1:
        raise Refused("Multiple windows found. Leave one matching window open.")
    return windows[0] if windows else None


def focus(hwnd, valid):
    import win32gui
    if win32gui.IsIconic(hwnd) and valid():
        win32gui.ShowWindow(hwnd, 9)  # SW_RESTORE
    if valid():
        win32gui.SetForegroundWindow(hwnd)
    return win32gui.GetForegroundWindow() == hwnd


def spawn(exe, args):
    # In particular do not forward GROQ_API_KEY, PYTHONPATH or Electron flags.
    allowed = {"systemroot", "windir", "temp", "tmp", "userprofile", "appdata",
               "localappdata", "programfiles", "programfiles(x86)", "programw6432",
               "homedrive", "homepath", "username", "systemdrive", "path"}
    env = {k: v for k, v in os.environ.items() if k.lower() in allowed}
    return subprocess.Popen([str(exe), *args], cwd=str(exe.parent), env=env,
                            shell=False, close_fds=True, stdin=subprocess.DEVNULL,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


@dataclass(frozen=True)
class Outcome:
    message: str
    verified: bool = False
    missing_window: bool = False
    observation: str = ""


def execute(plan, valid):
    """Text interface retained for standalone adapter callers."""
    return perform(plan, valid).message


def close_window(app, exe, label, valid):
    """Request a normal window close once. Leave every save prompt to the user."""
    import win32gui
    import win32process
    from agent_privacy import excluded

    hwnd = find_window(app, exe, unique=True)
    if not hwnd:
        return Outcome(f"No matching {label} window found.")
    identity = win32process.GetWindowThreadProcessId(hwnd)
    if excluded(label, exe.name, win32gui.GetWindowText(hwnd)):
        raise Refused("Window excluded by privacy settings.")
    owner = win32gui.GetWindow(hwnd, 4)
    if (not win32gui.IsWindowEnabled(hwnd) or (owner and win32gui.IsWindowVisible(owner))
            or win32gui.GetClassName(hwnd) == "#32770"):
        raise Refused("Close the active dialog first.")
    if (not valid() or find_window(app, exe, unique=True) != hwnd
            or win32process.GetWindowThreadProcessId(hwnd) != identity or not valid()):
        return Outcome("Window changed or request cancelled.")
    win32gui.PostMessage(hwnd, 0x0010, 0, 0)  # WM_CLOSE, never force termination
    for _ in range(20):
        if not win32gui.IsWindow(hwnd):
            return Outcome(f"Closed the {label} window.", True)
        if not valid():
            break
        sleep(.08)
    return Outcome("Close requested. Check for a save prompt or an app still running.")


def perform(plan, valid, retries=2):
    if type(plan) is not Plan:
        raise Refused(BLOCKED)
    plan.validate()
    if not valid():
        return Outcome("Cancelled before launch.")
    if plan.tool == "store":
        exe = executable("explorer")
        if not valid():
            return Outcome("Cancelled before launch.")
        spawn(exe, ["shell:AppsFolder\\" + plan.query])
        return Outcome("Sent launch request for " + plan.target + ". Window not yet verified.")
    web = plan.tool in ("visit", "search", "domain", "site")
    folder = plan.tool == "folder"
    app = "explorer" if folder else browser() if (web and plan.tool != "site") or plan.target == "browser" else plan.target
    label = plan.target if plan.app else APPS[app]
    args = []
    if web:
        args = [plan.url]
    elif folder:
        path = known(plan.target)
        if not path.is_dir():
            return Outcome("Folder unavailable.")
        args = [str(path)]
    launchable = True
    try:
        if plan.app:
            from agent_catalog import inspect, roots
            exe = Path(plan.app.path)
            if inspect(plan.target, exe, tuple(roots())) != plan.app:
                raise Refused("App installation changed. Refresh apps and retry.")
        else:
            exe = executable(app)
    except Refused:
        # User installs may be focused but never started from a writable path.
        if plan.tool not in ("focus", "close") or app != "code":
            raise
        launchable = False
        exe = known("local") / "Programs/Microsoft VS Code/Code.exe"
    if not exe.is_absolute() or not exe.is_file():
        return Outcome("Application unavailable.")
    if plan.tool == "close":
        return close_window(app, exe, label, valid)
    if plan.tool in ("focus", "ensure"):
        for attempt in range(1 + retries):
            if attempt:
                sleep(.15)
                if not valid():
                    return Outcome("Focus request cancelled.")
            hwnd = find_window(app, exe)
            if hwnd:
                break
        if not hwnd and plan.tool == "focus":
            return Outcome(f"No matching {label} window found.", missing_window=launchable)
        if hwnd:
            if valid() and find_window(app, exe) == hwnd and focus(hwnd, valid):
                return Outcome(f"Switched to {label}.", True)
            return Outcome("Windows did not confirm the focus change.")
    if not valid():
        return Outcome("Cancelled before launch.")
    before = find_window(app, exe) if not (web or folder) else None
    if not valid():
        return Outcome("Cancelled before launch.")
    if plan.tool == "ensure" and before:
        return Outcome("Window appeared during the check. No second copy launched.")
    if plan.app and inspect(plan.target, exe, tuple(roots())) != plan.app:
        raise Refused("App changed before launch.")
    if not valid():
        return Outcome("Cancelled before launch.")
    proc = spawn(exe, args)
    # Retry observation only. Launchers may forward to a packaged application.
    for attempt in range(1 + retries):
        if not valid():
            return Outcome("Stopped checking. The launch may have started.")
        for _ in range(6):
            if proc.poll() not in (None, 0):
                return Outcome("Windows reported a launch error.")
            hwnd = find_window(app, exe)
            if hwnd:
                if web:
                    kind = "search" if plan.tool == "search" else "link"
                    return Outcome(f"Sent the {kind} to {label}. Page loading is unverified.")
                if folder:
                    return Outcome(f"Requested {FOLDERS[plan.target]}. Folder contents unverified.")
                # A window that already existed is insufficient evidence.
                if hwnd != before:
                    return Outcome(f"A new {label} window is available.", True)
                if os.name != "nt":
                    break
                import win32gui
                if win32gui.GetForegroundWindow() == hwnd:
                    return Outcome(f"{label} is in the foreground.", True)
            sleep(.1)
    return Outcome("Launch requested. I couldn't verify a window.")
