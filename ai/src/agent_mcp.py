"""Pinned, read-only MCP stdio transport. No endpoint, executable or schema from the caller."""
import json
import os
from pathlib import Path
from queue import Queue, Empty
import re
import subprocess
import sys
from threading import Thread
from time import monotonic

VERSION = "2025-06-18"
LIMIT = 262144
FOLDERS = ("desktop", "downloads", "pictures", "documents", "music", "videos")
QUERY = r"[A-Za-z0-9][A-Za-z0-9 _.-]{0,59}"
REGISTRY = {
    "list_apps": {},
    "system_status": {},
    "find_files": {"folder": {"type": "string", "enum": list(FOLDERS)},
                   "query": {"type": "string", "pattern": "^" + QUERY + "$"}},
}


def schema(name):
    props = REGISTRY[name]
    return {"name": name, "inputSchema": {"type": "object", "properties": props,
            "required": list(props), "additionalProperties": False}}


def validate(name, args):
    if (name not in REGISTRY or type(args) is not dict or args.keys() != REGISTRY[name].keys()
            or name == "find_files" and (args["folder"] not in FOLDERS
                or not re.fullmatch(QUERY, args["query"]) or ".." in args["query"])):
        raise ValueError("Unsupported tool or arguments")


def unique(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("Duplicate key")
    return obj


def exchange(proc, name, args, valid, deadline):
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

    init = send("initialize", {"protocolVersion": VERSION, "capabilities": {},
                "clientInfo": {"name": "glide", "version": "1"}}, 1)
    if (init.get("protocolVersion") != VERSION or init.get("capabilities") != {"tools": {}}
            or init.get("serverInfo") != {"name": "glide-local", "version": "1"}):
        raise ValueError()
    send("notifications/initialized", {})
    listed = send("tools/list", {}, 2)
    if listed != {"tools": [schema(n) for n in REGISTRY]}:
        raise ValueError()
    reply = send("tools/call", {"name": name, "arguments": args}, 3)
    content = reply.get("content")
    if (reply.get("isError", False) is not False or type(content) is not list or len(content) != 1
            or type(content[0]) is not dict or content[0].get("type") != "text"
            or not valid() or monotonic() >= deadline):
        raise ValueError()
    return json.loads(content[0]["text"], object_pairs_hook=unique)


def call(name, args, valid, timeout=3):
    validate(name, args)
    if not valid():
        raise TimeoutError()
    server = Path(__file__).resolve().with_name("agent_server.py")
    env = {k: v for k, v in os.environ.items() if k.lower() in
           {"systemroot", "windir", "temp", "tmp", "userprofile", "appdata", "localappdata"}}
    deadline = monotonic() + timeout
    with subprocess.Popen([sys.executable, "-I", "-u", str(server)], cwd=server.parent,
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                          env=env, shell=False, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)) as proc:
        try:
            return exchange(proc, name, args, valid, deadline)
        finally:
            proc.kill()


def discover(valid):
    from agent_catalog import App
    rows = call("list_apps", {}, valid, timeout=12)
    if type(rows) is not list or len(rows) > 512:
        raise ValueError()
    apps = tuple(App(r["name"], r["path"], tuple(r["stamp"])) for r in rows)
    if any(not a.safe() for a in apps):
        raise ValueError()
    return apps
