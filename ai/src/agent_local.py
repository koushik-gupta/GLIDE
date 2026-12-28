"""Approved, local-only reads and create-only drafts. No generic input injection."""
import ast
from datetime import datetime
import os
import re
import subprocess
from time import monotonic
from threading import Thread
import uuid

from agent_privacy import excluded, filtered
from agent_catalog import local
from agent_policy import Refused
from agent_windows import Outcome, executable, find_window, known


def draft(text, valid):
    root = known("local")
    folder = root / "GLIDE" / "Drafts"
    for directory in (root, folder.parent, folder):
        if not valid():
            raise Refused("Cancelled.")
        if directory != root:
            directory.mkdir(exist_ok=True)
        if not local(directory) or not directory.is_dir():
            raise Refused("Draft location unavailable.")
    path = folder / (datetime.now().strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:8] + ".txt")
    if not valid():
        raise Refused("Cancelled.")
    with path.open("x", encoding="utf8") as handle:
        handle.write(text)
    if path.read_text(encoding="utf8") != text:
        return Outcome("Draft created but could not verify its contents.")
    return Outcome("Saved a new local draft in %LOCALAPPDATA%\\GLIDE\\Drafts · " + path.name, True)


def check_answer(text):
    snippets = re.findall(r"^```(?:python|py)[ \t]*\n(.*?)^```[ \t]*$", text, re.M | re.S | re.I)
    if len(snippets) != 1:
        return Outcome("I need one fenced Python example in the last answer.")
    return syntax(snippets[0])


def syntax(code):
    try:
        tree = ast.parse(code, mode="exec")
    except (SyntaxError, ValueError, RecursionError) as exc:
        return Outcome("Python syntax error · " + getattr(exc, "msg", "invalid input"))
    return Outcome(f"Parsed {len(tree.body)} top-level Python statements. Nothing executed.", True)


def notepad():
    import win32gui
    import win32process
    if excluded("notepad", "notepad.exe"):
        raise Refused("Observation blocked by local privacy settings.")
    hwnd = find_window("notepad", executable("notepad"), unique=True)
    if not hwnd or win32gui.IsIconic(hwnd):
        raise Refused("Open a visible Notepad window first.")
    title = win32gui.GetWindowText(hwnd).lstrip("*")
    if not title or excluded(title):
        raise Refused("Observation blocked by local privacy settings.")
    return (hwnd, win32process.GetWindowThreadProcessId(hwnd)[1],
            win32gui.GetWindowRect(hwnd), title)


def watch(proc, valid, target, update):
    # Drain the private pipe independently. Never queue stale text behind OCR.
    latest = [None]

    def drain():
        for line in proc.stdout:
            latest[0] = line[:4096]

    thread = Thread(target=drain, daemon=True)
    thread.start()
    end = monotonic() + 12
    previous = None
    while valid() and monotonic() < end and target == notepad():
        line = latest[0]
        if line is not None and line != previous:
            previous = line
            plain = "".join(c if c.isprintable() else " " for c in line.decode("utf8")).strip()
            update(filtered(plain))
        try:
            code = proc.wait(timeout=.15)
        except subprocess.TimeoutExpired:
            continue
        thread.join(timeout=.3)
        if code == 0 and latest[0] and valid() and target == notepad():
            return Outcome("Notepad observation ended.", True)
        break
    return Outcome("Notepad changed or observation stopped.")


def explain_errors(text):
    hints = {
        "ModuleNotFoundError": "Check whether the package is installed in the active environment.",
        "NameError": "Check the name spelling and where it is defined.",
        "SyntaxError": "Check punctuation, brackets and the preceding line.",
        "IndentationError": "Check indentation around the reported block.",
        "TypeError": "Check argument types and the function signature.",
        "ValueError": "Check whether the value is valid for the operation.",
        "KeyError": "Check that the requested dictionary key exists.",
        "IndexError": "Check the index against the sequence length.",
        "FileNotFoundError": "Check the working directory and file path.",
        "PermissionError": "Check access permissions for the requested resource.",
        "ZeroDivisionError": "Check for a zero denominator.",
    }
    matches = [key + " · " + hint for key, hint in hints.items()
               if re.search(r"\b" + key + r"\b", text, re.I)]
    return "\n".join(matches[:4]) or "No familiar Python error names in the visible text."


def read_window(folder, mode, valid, target, update=None):
    errors = mode == "errors"
    if errors:
        mode = "ocr"
    if mode not in ("ocr", "controls", "watch") or not target or not valid() or target != notepad():
        raise Refused("Notepad changed. Ask again.")
    binary = folder / "glide_perception.exe"
    if not binary.is_file():
        raise Refused("Build glide_perception alongside the Windows engine first.")
    env = {k: v for k, v in os.environ.items() if k.lower() in ("systemroot", "windir", "temp", "tmp")}
    with subprocess.Popen([str(binary), mode, str(target[0]), str(target[1])],
                          stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                          shell=False, cwd=binary.parent, env=env, creationflags=subprocess.CREATE_NO_WINDOW) as proc:
        try:
            if mode == "watch":
                return watch(proc, valid, target, update)
            end = monotonic()+6
            while valid() and monotonic() < end:
                try:
                    output = proc.communicate(timeout=.08)[0]
                except subprocess.TimeoutExpired:
                    continue
                if proc.returncode or not output or not valid() or target != notepad():
                    break
                plain = "".join(c if c.isprintable() else " " for c in output.decode("utf8")[:1000])
                if excluded(plain):
                    raise Refused("Protected content hidden.")
                return Outcome(explain_errors(plain) if errors else "Notepad · " + plain, True)
        finally:
            if proc.poll() is None:
                proc.kill()
    return Outcome("No stable Notepad result. Check visibility and Windows OCR language support.")
