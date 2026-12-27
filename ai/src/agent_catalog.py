"""Local Windows inventory. Shortcut arguments, shell verbs and raw commands never run."""
from dataclasses import dataclass
import os
from pathlib import Path
import re
import stat

DENY = re.compile(r"install|unins|update|repair|setup|helper|service|launcher|shell|terminal|"
                  r"script|console|command|powershell|regedit|regsvr|rundll|mshta|wscript|"
                  r"python|javaw|pwsh|cmd|debug|admin|elevat|cleanup|reset|unwise|destruct|"
                  r"\b(?:run|remove|delete|format|shutdown|restart|kill|and|then|or|not)\b", re.I)


@dataclass(frozen=True)
class App:
    name: str
    path: str
    stamp: tuple

    def safe(self):
        return (type(self.name) is str and re.fullmatch(r"[a-z0-9][a-z0-9 +_-]{0,47}", self.name)
                and not DENY.search(self.name) and type(self.path) is str
                and re.fullmatch(r"[A-Za-z]:\\[a-zA-Z0-9_ .()+\\-]{1,220}\.exe", self.path, re.I)
                and not DENY.search(self.path.split("\\")[-1])
                and all(p and not p.endswith((" ", ".")) for p in self.path.split("\\"))
                and type(self.stamp) is tuple and len(self.stamp) == 4
                and all(type(n) is int and n >= 0 for n in self.stamp))


def plain(path):
    return not (path.is_symlink() or getattr(path.lstat(), "st_file_attributes", 0)
                & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def local(path):
    return all(plain(p) for p in reversed(path.parents)) and plain(path)


def roots():
    from agent_windows import known
    for folder, child in (("programs", ""), ("programs86", ""), ("local", "Programs"),
                          ("local", "Discord"), ("roaming", "Spotify")):
        try:
            yield known(folder) / child
        except OSError:
            continue


def inspect(name, path, bases):
    candidate = App(name, str(path), (0,)*4)
    if not candidate.safe() or not any(path.is_relative_to(base) for base in bases):
        return None
    if not local(path) or not path.is_file():
        return None
    # Windows GUI executables only. Skip console utilities, DLLs and scripts.
    with path.open("rb") as stream:
        info = path.stat()
        if stream.read(2) != b"MZ":
            return None
        stream.seek(60)
        offset = int.from_bytes(stream.read(4), "little")
        if not 64 <= offset <= 1048576:
            return None
        stream.seek(offset)
        header = stream.read(94)
        if (len(header) != 94 or header[:4] != b"PE\0\0" or header[23] & 32
                or header[24:26] not in (b"\x0b\x01", b"\x0b\x02") or header[92:] != b"\x02\0"):
            return None
    return App(name, str(path), (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns))


def registered():
    import winreg
    for hive in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
        for view in (winreg.KEY_WOW64_64KEY, winreg.KEY_WOW64_32KEY):
            try:
                with winreg.OpenKey(hive, r"Software\Microsoft\Windows\CurrentVersion\App Paths",
                                    0, winreg.KEY_READ | view) as key:
                    for i in range(1024):
                        sub = winreg.EnumKey(key, i)
                        try:
                            raw = winreg.QueryValue(key, sub).strip('"')
                            if Path(raw).name.lower() == sub.lower():
                                yield Path(raw).stem, Path(raw)
                        except (OSError, ValueError, AttributeError):
                            continue
            except OSError:
                continue


def shortcuts():
    import pythoncom
    from win32com.shell import shell
    from agent_windows import known
    for folder in ("start", "common_start"):
        try:
            root = known(folder)
            if not local(root):
                continue
            for base, dirs, files in os.walk(root):
                dirs[:] = [d for d in dirs if plain(Path(base)/d)]
                for filename in files:
                    path = Path(base)/filename
                    if path.suffix.lower() != ".lnk" or not plain(path):
                        continue
                    try:
                        link = pythoncom.CoCreateInstance(shell.CLSID_ShellLink, None,
                                                          pythoncom.CLSCTX_INPROC_SERVER, shell.IID_IShellLink)
                        link.QueryInterface(pythoncom.IID_IPersistFile).Load(str(path), 0)
                        if not link.GetArguments():
                            yield path.stem, Path(link.GetPath(4)[0])  # SLGP_RAWPATH
                    except (pythoncom.com_error, OSError, ValueError):
                        continue
        except OSError:
            continue


def inventory():
    if os.name != "nt":
        return []
    bases = list(roots())
    rows = {}
    def add(name, path):
        try:
            app = inspect(" ".join(name.lower().split()), path, bases)
            if app:
                rows[app.name, app.path.lower()] = vars(app)
        except (ValueError, OSError):
            pass
    for source in (registered(), shortcuts()):
        for name, path in source:
            add(name, path)
            if len(rows) >= 512:
                raise ValueError("Inventory too large")
    for base in bases:
        try:
            if base.name == "Spotify":
                add("Spotify", base/"Spotify.exe")
            elif base.name == "Discord" and local(base):
                versions = [p for p in base.iterdir() if re.fullmatch(r"app-\d+\.\d+\.\d+", p.name)]
                if versions:
                    add("Discord", max(versions, key=lambda p: tuple(map(int, p.name[4:].split("."))))/"Discord.exe")
        except OSError:
            continue
    return list(rows.values())
