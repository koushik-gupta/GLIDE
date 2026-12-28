"""Pinned, read-only MCP stdio transport. No endpoint, executable or schema from the caller."""
import json
import os
from pathlib import Path
from queue import Queue, Empty
import re
import subprocess
import sys
from threading import Thread, Lock
from time import monotonic

VERSION = "2025-06-18"
LIMIT = 262144
FOLDERS = ("desktop", "downloads", "pictures", "documents", "music", "videos")
QUERY = r"[A-Za-z0-9][A-Za-z0-9 _.-]{0,59}"
REGISTRY = {
    "list_apps": {},
    "system_status": {},
    "workspace_map": {},
    "project_readme": {},
    "project_files": {},
    "find_files": {"folder": {"type": "string", "enum": list(FOLDERS)},
                   "query": {"type": "string", "pattern": "^" + QUERY + "$"}},
}


def schema(name):
    props = REGISTRY[name]
    return {"name": name, "inputSchema": {"type": "object", "properties": props,
            "required": list(props), "additionalProperties": False}}


def validate(name, args):
    if type(name) is not str or name not in REGISTRY or type(args) is not dict or args.keys() != REGISTRY[name].keys():
        raise ValueError("Unknown tool or arguments")
    for key, rule in REGISTRY[name].items():
        value = args[key]
        if (rule["type"] != "string" or type(value) is not str or not value.isprintable()
                or ".." in value or ("enum" in rule and value not in rule["enum"])
                or ("pattern" in rule and not re.fullmatch(rule["pattern"], value))):
            raise ValueError("Invalid tool argument")


def unique(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("Duplicate key")
    return obj


def exchange(proc, name, args, valid, deadline, seq=3):
    def send(method, params, seq=None):
        if monotonic() >= deadline or not valid():
            raise TimeoutError()
        data = dict(jsonrpc="2.0", method=method, params=params)
        if seq is not None:
            data["id"] = seq
        proc.stdin.write(json.dumps(data).encode() + b"\n")
        proc.stdin.flush()
        if seq is None:
            return
        replies = Queue(1)
        def read():
            try:
                replies.put(proc.stdout.readline(LIMIT+1))
            except (OSError, ValueError):
                replies.put(b"")
        Thread(target=read, daemon=True).start()
        while monotonic() < deadline and valid():
            try:
                line = replies.get(timeout=.05)
                break
            except Empty:
                continue
        else:
            raise TimeoutError()
        if len(line) > LIMIT or not line.endswith(b"\n"):
            raise ValueError()
        msg = json.loads(line, object_pairs_hook=unique)
        if (type(msg) is not dict or set(msg) != {"jsonrpc", "id", "result"}
                or msg["jsonrpc"] != "2.0" or type(msg["id"]) is not int or msg["id"] != seq
                or type(msg["result"]) is not dict):
            raise ValueError()
        return msg["result"]

    if seq == 3:
        init = send("initialize", {"protocolVersion": VERSION, "capabilities": {},
                    "clientInfo": {"name": "glide", "version": "1"}}, 1)
        if (init.get("protocolVersion") != VERSION or init.get("capabilities") != {"tools": {}}
                or init.get("serverInfo") != {"name": "glide-local", "version": "1"}):
            raise ValueError()
        send("notifications/initialized", {})
        listed = send("tools/list", {}, 2)
        available = listed.get("tools")
        if (type(available) is not list or listed.get("nextCursor") or
                any(type(t) is not dict or t.get("name") not in REGISTRY
                    or t != schema(t["name"]) for t in available)
                or len({t["name"] for t in available}) != len(available)):
            raise ValueError("Untrusted tool schema")
        proc.glide_tools = available
    if name is None:
        return proc.glide_tools
    if not any(t["name"] == name for t in proc.glide_tools):
        raise ValueError("Tool unavailable")
    reply = send("tools/call", {"name": name, "arguments": args}, seq)
    content = reply.get("content")
    if (reply.get("isError", False) is not False or type(content) is not list or len(content) != 1
            or type(content[0]) is not dict or content[0].get("type") != "text"
            or not valid() or monotonic() >= deadline):
        raise ValueError()
    return json.loads(content[0]["text"], object_pairs_hook=unique)


def launch():
    server = Path(__file__).resolve().with_name("agent_server.py")
    env = {k: v for k, v in os.environ.items() if k.lower() in
           {"systemroot", "windir", "temp", "tmp", "userprofile", "appdata", "localappdata", "glide_private", "glide_project"}}
    return subprocess.Popen([sys.executable, "-I", "-u", str(server)], cwd=server.parent,
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                          env=env, shell=False, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


class Session:
    """Serial, lazy MCP connection. Poisoned streams are never reused or replayed."""
    def __init__(self):
        self.lock = Lock()
        self.closed = False
        self.proc = None

    def drop(self):
        proc, self.proc = self.proc, None
        if proc is not None:
            with proc:
                proc.kill()

    def call(self, name, args, valid, timeout=3):
        validate(name, args)
        return self._request(name, args, valid, timeout)

    def tools(self, valid, timeout=3):
        return self._request(None, {}, valid, timeout)

    def _request(self, name, args, valid, timeout):
        deadline = monotonic() + timeout
        while not self.lock.acquire(timeout=.05):
            if not valid() or monotonic() >= deadline:
                raise TimeoutError()
        try:
            if not valid() or self.closed or monotonic() >= deadline:
                raise TimeoutError()
            if self.proc is None or self.proc.poll() is not None:
                self.drop()
                self.proc = launch()
                self.seq = 3
            result = exchange(self.proc, name, args, lambda: not self.closed and valid(),
                              deadline, self.seq)
            self.seq += 1
            return result
        except Exception:
            self.drop()
            raise
        finally:
            self.lock.release()

    def close(self):
        self.closed = True
        with self.lock:
            self.drop()


def call(name, args, valid, timeout=3):
    session = Session()
    try:
        return session.call(name, args, valid, timeout)
    finally:
        session.close()


def discover(valid, invoke=call):
    from agent_catalog import App
    rows = invoke("list_apps", {}, valid, timeout=12)
    if type(rows) is not list or len(rows) > 512:
        raise ValueError()
    apps = tuple(App(r["name"], r["path"], tuple(r["stamp"])) for r in rows)
    if any(not a.safe() for a in apps):
        raise ValueError()
    return apps
