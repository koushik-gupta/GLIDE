"""Compile whole requests before exposing a single step to the Windows worker."""
from dataclasses import dataclass
import json
import re
import unicodedata

from agent_policy import ALIASES, BLOCKED, Plan, Refused, SENSITIVE, TOOLS, app_plan, normalize_request, plan
from glide_assistant import AssistantError, ask
from voice.intent import _unique

SEPARATOR = re.compile(
    r"(?:,? (?:and then|then|and)|,) (?=(?:please )?(?:open|start|launch|focus|switch to|"
    r"visit|go to|search|look up|find|highlight|point to|bring up|show me|list (?:open|(?:visible )?controls|(?:browser )?tabs)|check system|inspect screen|where is|get)\b)", re.I)
NEGATED = re.compile(r"\b(?:do not|don't|never|not|unless|except|if|instead|or|without|avoid)\b", re.I)
PLANNER = re.compile(r"^(?:(?:hey glide|please|can you|could you),? )*(?:set up|prepare|"
                     r"organize|plan a workflow|arrange|i need|i want)\b", re.I)
FORBIDDEN = re.compile(r"\b(?:click|type|download|ignore|bypass|disable|override|shell|"
                       r"script|prompt|instructions?|instead|attach|enter|close|kill)\b|[:/\\;`<>]", re.I)


def named(target, text):
    names = [target] + [a for a, t in ALIASES.items() if t == target]
    if target == "code":
        names.remove("code")
    return any(re.search(r"(?<!\w)" + re.escape(name) + r"(?!\w)", text, re.I) for name in names)


@dataclass(frozen=True)
class Workflow:
    steps: tuple
    reviewed: bool = False
    goal: str = ""

    def check(self, limit):
        if not 1 <= len(self.steps) <= min(10, limit):
            raise Refused(f"Request needs between 1 and {limit} supported steps.")
        for i, step in enumerate(self.steps):
            if type(step) is not Plan:
                raise Refused(BLOCKED)
            step.validate()
            if step.tool == "close" and len(self.steps) != 1:
                raise Refused("Ask to close one application separately.")
            if step in self.steps[:i]:
                raise Refused("Repeated action blocked. Ask for each action once.")
            if i < len(self.steps)-1 and step.tool not in ("open", "focus", "ensure", "mcp", "web"):
                raise Refused("Put an external link or folder last. GLIDE cannot verify its contents yet.")
        return self

    def recover_focus(self, index, limit):
        # Only replace an unexecuted focus operation, never a launch with
        # uncertain results. Check the full history to prevent duplicate opens.
        step = self.steps[index]
        if step.tool != "focus":
            return None
        replacement = Plan("open", step.target, app=step.app)
        if replacement in self.steps:
            return None
        updated = self.steps[:index] + (replacement,) + self.steps[index+1:]
        return Workflow(updated, reviewed=True, goal=self.goal).check(limit)

    @property
    def approval(self):
        return self.reviewed or any(not s.automatic for s in self.steps)

    @property
    def label(self):
        if len(self.steps) == 1:
            return self.steps[0].label
        return "\n".join(f"{i}. {s.label}" for i, s in enumerate(self.steps, 1))


def classify(request, limit, catalog=(), *, browser=False):
    """Return a local workflow, 'planner' for reviewed planning, or None for chat."""
    text = unicodedata.normalize("NFKC", request).replace("’", "'").strip()
    if not text.isprintable() or len(text) > 4000:
        raise Refused(BLOCKED)
    sensitive = list(SENSITIVE.finditer(text))
    if sensitive:
        # History navigation overlaps the restricted message-forwarding verb.
        # Limit this request to navigation capabilities in the dynamic planner.
        if browser and all(m[0].casefold() == "forward" for m in sensitive) and not NEGATED.search(text):
            return "planner"
        raise Refused(BLOCKED)
    text = " ".join(text.split())
    if browser:
        # Unresolved browser requests go to the schema planner as a whole. Never
        # split off and execute an app launch from an unvalidated compound task.
        if NEGATED.search(text):
            if all(m[0].casefold() == "or" for m in NEGATED.finditer(text)):
                return "planner"
            raise Refused(BLOCKED)
        try:
            direct = plan(text, catalog)
        except Refused as exc:
            if str(exc) == BLOCKED and not SEPARATOR.search(text):
                raise
            return "planner"
        if direct is None or direct.tool in ("visit", "domain", "uia"):
            return "planner"
        if SEPARATOR.search(text) and (not direct or direct.tool != "open"):
            return "planner"
    calculation = re.fullmatch(r"(?:open|launch) (?:the )?calculator,? (?:and then|and|then) (calculate .+)", normalize_request(text), re.I)
    if calculation:
        return Workflow((Plan("open", "calculator"), Plan("product", "", calculation[1].lower()))).check(limit)
    # Whisper returns sentence punctuation, including commas before "and".
    # Match both names exactly before allowing either app to open.
    pair = re.fullmatch(
        r"(?:open(?: up)?|launch|start|set up) (?:both )?(?:the |my |a )?([\w ]{1,40}?)"
        r",? (?:and(?: then)?|&) (?:the |my |a )?([\w ]{1,40})",
        normalize_request(text), re.I)
    if pair and not NEGATED.search(text):
        names = tuple(ALIASES.get(name, name) for name in map(str.lower, pair.groups()))
        apps = tuple(app_plan("open", name, catalog) for name in names)
        if all(apps):
            return Workflow(apps).check(limit)
    if PLANNER.match(text) and len({t for group in TOOLS.values() for t in group if named(t, text)}) >= 2:
        if NEGATED.search(text) or FORBIDDEN.search(text):
            raise Refused(BLOCKED)
        if limit < 2:
            raise Refused("Multiple steps are disabled. Ask for one action.")
        return "planner"
    # Preserve the existing single navigation shortcut, including its privacy checks.
    try:
        single = plan(text, catalog)
    except Refused:
        single = None
        if not SEPARATOR.search(text):
            raise
    if single:
        return Workflow((single,)).check(limit)
    parts = SEPARATOR.split(text)
    if len(parts) == 1:
        return None
    if NEGATED.search(text) or FORBIDDEN.search(text):
        raise Refused(BLOCKED)
    steps = tuple(plan(part, catalog) for part in parts)
    if not all(steps):
        raise Refused("I couldn't verify every step. No actions taken.")
    return Workflow(steps).check(limit)


SCHEMA = {"type": "json_schema", "json_schema": {
    "name": "desktop_workflow", "strict": True, "schema": {
        "type": "object", "additionalProperties": False, "required": ["steps"],
        "properties": {"steps": {"type": "array", "items": {
            "type": "object", "additionalProperties": False,
            "required": ["tool", "target", "query"],
            "properties": {"tool": {"type": "string", "enum": list(TOOLS)},
                           "target": {"type": "string", "enum": sorted(set().union(*TOOLS.values()))},
                           "query": {"type": "string"}}}}}}}}


def propose(request, limit):
    """Plan only from the reviewed transcript. This function cannot execute tools."""
    if classify(request, limit) != "planner":
        raise Refused(BLOCKED)
    system = (f"Plan 2 to {limit} distinct desktop actions. Only include explicitly named targets. "
              "Use open to launch an app, focus only to switch to an existing window. "
              "Use an empty query. "
              "At most one visit or folder and it must be last. "
              "Do not guess missing actions. If any part is unsafe, ambiguous, conditional or "
              "unsupported return an empty steps array. Supported targets by tool: " +
              json.dumps({k: list(v) for k, v in TOOLS.items()}))
    raw = ask(request, system=system, response_format=SCHEMA, tier="reasoning")
    try:
        data = json.loads(raw, object_pairs_hook=_unique)
        if (type(data) is not dict or set(data) != {"steps"} or type(data["steps"]) is not list
                or not 2 <= len(data["steps"]) <= limit):
            raise ValueError()
        steps = []
        for row in data["steps"]:
            if type(row) is not dict or set(row) != {"tool", "target", "query"}:
                raise ValueError()
            if row["tool"] not in TOOLS:
                raise ValueError()
            step = Plan(**row)
            if not named(step.target, request) or step.query not in request:
                raise ValueError()
            steps.append(step)
        return Workflow(tuple(steps), reviewed=True).check(limit)
    except (TypeError, ValueError, RecursionError):
        raise AssistantError("Could not validate the whole plan. No actions taken.") from None


class NativePlan:
    """Parse streamed app steps twice. No model-generated action runs before review."""
    def __init__(self):
        self.progress = "Planning applications"

    def propose(self, request, limit):
        from glide_native import Worker
        from agent_policy import APPS
        import agent_requests
        if classify(request, limit) != "planner":
            raise Refused(BLOCKED)
        targets = {key for key in APPS if named(key, request)}
        if len(targets) < 2 or any(named(key, request) for kind in ("visit", "folder")
                                  for key in TOOLS[kind]):
            return propose(request, limit)
        prompt = ('Plan only explicitly requested app launches and switches. Return one JSON object '
                  'per line without fences, explanations or additional fields. Start seq at 1. '
                  'Use {"seq":1,"op":"open_app","app":"notepad"} for opening, focus_window for '
                  'switching. Use each requested app exactly once. Return [] if unsupported. '
                  'Allowed application names are ' + json.dumps(sorted(targets)))
        worker = None
        rows = []
        sent = ""
        cancellation = agent_requests.current.get()

        def valid():
            return not cancellation or not cancellation.cancelled

        def feed(packet):
            reply = worker.call(packet, timeout=2, valid=valid)
            for row in reply["rows"]:
                if row["app"] not in targets or len(rows) >= limit:
                    raise ValueError()
                rows.append(row)
                self.progress = f"Planning · {len(rows)} of {len(targets)} apps"

        def publish(text):
            nonlocal sent
            if len(text) > 2048 or not text.startswith(sent):
                raise ValueError()
            if text != sent:
                feed({"chunk": text[len(sent):]})
                sent = text

        try:
            worker = Worker("planner")
            raw = ask(request, system=prompt, tier="reasoning", publish=publish)
            feed({"finish": True})
            original = [json.loads(line, object_pairs_hook=_unique) for line in raw.splitlines() if line.strip()]
            if (not valid() or original != rows or len(rows) != len(targets)
                    or {r["app"] for r in rows} != targets
                    or any(type(r["seq"]) is not int or r["seq"] != i for i, r in enumerate(original, 1))):
                raise ValueError()
            mapping = {"open_app": "open", "focus_window": "focus"}
            return Workflow(tuple(Plan(mapping[r["op"]], r["app"]) for r in rows), reviewed=True).check(limit)
        except (OSError, RuntimeError, Refused, KeyError, TypeError, ValueError, RecursionError):
            raise AssistantError("App plan incomplete or invalid. No actions taken.") from None
        finally:
            if worker:
                worker.close()
