"""Bundled GLIDE MCP server. Only read-only local capabilities are exported."""
import json
import os
from pathlib import Path
import re
import sys

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent))

from agent_privacy import excluded
from agent_catalog import inventory, local, plain
from agent_mcp import LIMIT, REGISTRY, VERSION, schema, unique, validate

FILE = re.compile(r"[a-z0-9][a-z0-9 _().-]{0,79}\.(?:pdf|docx?|xlsx?|pptx?|txt|png|jpe?g|mp[34])", re.I | re.ASCII)


def files(folder, query):
    from agent_windows import known
    root = known(folder)
    if not local(root):
        raise ValueError()
    matches = []
    with os.scandir(root) as entries:
        for i, entry in enumerate(entries):
            if i >= 3000 or len(matches) >= 5:
                return {"names": matches, "limited": True}
            if (query.lower() in entry.name.lower() and FILE.fullmatch(entry.name) and not excluded(entry.name)
                    and entry.is_file(follow_symlinks=False) and plain(Path(entry.path))
                    and not getattr(entry.stat(follow_symlinks=False), "st_file_attributes", 0) & 6):
                matches.append(entry.name)
    return {"names": matches, "limited": False}


def project(readme):
    """One configured local directory, no caller-supplied paths or recursion."""
    import stat
    root = Path(os.environ.get("GLIDE_PROJECT", ""))
    if (not root.is_absolute() or ".." in root.parts or root.drive.startswith(chr(92))
            or excluded(str(root)) or not local(root) or not root.is_dir()):
        raise ValueError()
    if readme:
        path = root / "README.md"
        info = path.lstat()
        if (not plain(path) or not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                or info.st_size > 65536 or excluded(path.name)):
            raise ValueError()
        with path.open("rb") as source:
            data = source.read(65537)
            if len(data) > 65536 or not os.path.samestat(info, os.fstat(source.fileno())):
                raise ValueError()
        text = " ".join(data.decode("utf-8-sig").split())
        if excluded(text) or not text.isprintable():
            raise ValueError()
        return {"summary": text[:900]}
    names = []
    with os.scandir(root) as entries:
        for i, entry in enumerate(entries):
            if i >= 500 or len(names) == 25:
                break
            if (re.fullmatch(r"[\w][\w .-]{0,70}\.(?:rs|py|md|js|ts|cpp|hpp|css|html)", entry.name, re.I)
                    and not excluded(entry.name) and entry.is_file(follow_symlinks=False)
                    and plain(Path(entry.path)) and not getattr(entry.stat(follow_symlinks=False), "st_file_attributes", 0) & 6):
                names.append(entry.name)
    return {"summary": " · ".join(sorted(names))[:900]}


def invoke(name, args):
    validate(name, args)
    if name in ("project_files", "project_readme"):
        return project(name == "project_readme")
    if name == "workspace_map":
        from agent_screen import workspace
        return workspace()
    if name == "list_apps":
        return [row for row in inventory() if not excluded(row["name"], row["path"].split("\\")[-1])]
    if name == "system_status":
        import psutil
        return {"memory": round(psutil.virtual_memory().percent),
                "cpu": round(psutil.cpu_percent(interval=.15))}
    if name == "find_files":
        return files(**args)
    raise ValueError()


def serve():
    state = 0
    while True:
        line = sys.stdin.buffer.readline(LIMIT+1)
        if not line or len(line) > LIMIT:
            return
        seq = None
        try:
            msg = json.loads(line, object_pairs_hook=unique)
            method, seq = msg["method"], msg.get("id")
            if msg["jsonrpc"] != "2.0":
                raise ValueError()
            if state == 1 and method == "notifications/initialized" and "id" not in msg:
                state = 2
                continue
            if type(seq) not in (int, str):
                raise ValueError()
            if state == 0 and method == "initialize":
                result = {"protocolVersion": VERSION, "capabilities": {"tools": {}},
                          "serverInfo": {"name": "glide-local", "version": "1"}}
                state = 1
            elif state == 2 and method == "tools/list":
                result = {"tools": [schema(n) for n in REGISTRY]}
            elif state == 2 and method == "tools/call":
                params = msg["params"]
                data = invoke(params["name"], params.get("arguments", {}))
                result = {"content": [{"type": "text", "text": json.dumps(data)}]}
            elif method == "ping":
                result = {}
            else:
                raise ValueError()
            reply = {"result": result}
        except Exception:
            reply = {"error": {"code": -32602, "message": "Local tool unavailable"}}
        print(json.dumps(dict(jsonrpc="2.0", id=seq, **reply)), flush=True)


if __name__ == "__main__":
    serve()
