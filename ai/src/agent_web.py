"""Semantic browser contracts shared by the planner, review UI and native relay."""
import json
from urllib.parse import urlsplit

from agent_mcp import unique
from agent_privacy import excluded

ROLES = ("link", "button", "result", "textbox", "searchbox", "checkbox", "radio",
         "combobox", "heading", "article", "listitem", "tab", "menuitem", "switch",
         "video", "audio", "paragraph")
TARGET = ("role", "name", "position")
READS = {"inspect", "read", "tabs", "compare"}
# Required and optional fields. The DOM decides which individual targets exist.
ACTIONS = {
    "compare": (("order",), ("name",)),
    "tabs": ((), ("name",)),
    "switch": ((), ("name", "position")),
    "open": (("site",), ("newTab",)),
    "search": (("value",), ("site", "newTab", "name")),
    "inspect": ((), ("role", "name")),
    "read": ((), ("role", "name")),
    "highlight": ((), TARGET),
    "click": ((), TARGET),
    "play": (("role",), ("name", "position")),
    "fill": (("name", "value"), ()),
    "choose": (("name", "value"), ()),
    "scroll": (("value",), ()),
    "back": ((), ()), "forward": ((), ()), "reload": ((), ()),
}


def schema(action):
    required, optional = ACTIONS[action]
    fields = {key: "verbatim request substring" for key in required + optional}
    if "role" in fields:
        fields["role"] = ("result", "video", "audio") if action == "play" else ROLES
    if "position" in fields:
        fields["position"] = "one-based integer, or next/previous for result links"
    if "order" in fields:
        fields["order"] = ("minimum", "maximum")
    if "newTab" in fields:
        fields["newTab"] = "boolean, only true if explicitly requested"
    if action == "scroll":
        fields["value"] = ("up", "down")
    return dict(required=required, fields=fields)


def validate(action, args, text=None):
    from agent_policy import Refused, SENSITIVE
    if action not in ACTIONS or type(args) is not dict:
        raise Refused("Unknown browser operation.")
    required, optional = ACTIONS[action]
    if not set(required) <= args.keys() <= set(required + optional):
        raise Refused("Invalid browser arguments.")
    for key, val in args.items():
        if key == "position":
            ok = (type(val) is int and 1 <= val <= 1000 or
                  args.get("role") == "result" and val in ("next", "previous"))
        elif key == "newTab":
            ok = type(val) is bool and (not val or "site" in args)
        elif key in ("role", "order") or action == "scroll":
            ok = type(val) is str and val in schema(action)["fields"][key]
        else:
            ok = (type(val) is str and 0 < len(val) <= 200 and val.isprintable()
                  and val.strip() == val and not excluded(val) and not SENSITIVE.search(val)
                  and (text is None or val.casefold() in text.casefold()))
        if not ok:
            raise Refused("Invalid or protected browser field.")
    if action in ("switch", "click", "highlight", "play") and not (
            args.get("name") or args.get("position") or args.get("role") in ("audio","video")):
        raise Refused("Specify a name or position.")
    if "site" in args and any(c in args["site"] for c in "/:@?#\\"):
        raise Refused("Use a site name or a public domain.")
    return args


def make(action, args, text):
    from agent_policy import Plan
    validate(action, args, text)
    return Plan("web", action, json.dumps(args, ensure_ascii=False, sort_keys=True, separators=(",",":")))


def arguments(step):
    from agent_policy import Refused
    try:
        data = json.loads(step.query or "{}", object_pairs_hook=unique)
    except (TypeError, ValueError, RecursionError):
        raise Refused("Invalid browser arguments.") from None
    return validate(step.target, data)


def label(step):
    fields = arguments(step)
    return "Browser · " + step.target + "".join(f" · {k}={v}" for k, v in fields.items())


def origin(site):
    from agent_policy import ALIASES, SITES
    key = site.casefold()
    known = SITES.get(ALIASES.get(key, key))
    if known:
        return "https://" + urlsplit(known).hostname
    for bookmark in SITES.values():
        host = urlsplit(bookmark).hostname
        if host.removeprefix("www.") == key:
            return "https://" + host
    labels = key.split(".")
    if (2 <= len(labels) <= 10 and key.isascii() and len(key) <= 200
            and len(labels[-1]) >= 2 and labels[-1].isalpha()
            and labels[-1] not in ("local", "localhost", "internal", "lan", "home", "arpa")
            and all(1 <= len(s) <= 63 and s.strip("-") == s and not s.startswith("xn--")
                    and s.replace("-", "").isalnum() for s in labels)):
        return "https://" + key
    return None
