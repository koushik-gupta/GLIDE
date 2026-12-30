"""Text-only provider gateway. No desktop, microphone or tool access."""
import http.client
import agent_requests
import json
import os
from pathlib import Path
import re
from dataclasses import dataclass
from time import perf_counter

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_MODEL = "openai/gpt-oss-120b"
SYSTEM = ("You are GLIDE, a concise desktop assistant. Answer the user's question. "
          "You cannot see the screen, use tools, or take actions. Never claim you have.")


# Fixed destinations. A provider never sees another provider's credentials.
# (display, address, route, key environment variable)
PROVIDERS = {
    "groq": ("Groq", "api.groq.com", "/openai/v1/chat/completions", "GROQ_API_KEY"),
    "openai": ("OpenAI", "api.openai.com", "/v1/chat/completions", "OPENAI_API_KEY"),
    "gemini": ("Gemini", "generativelanguage.googleapis.com", "/v1beta/openai/chat/completions", "GEMINI_API_KEY"),
    "ollama": ("Ollama", "127.0.0.1:11434", "/v1/chat/completions", None),
    "lmstudio": ("LM Studio", "127.0.0.1:1234", "/v1/chat/completions", None),
}
NATIVE_PROVIDERS = {
    **dict.fromkeys(("opencode", "codex", "antigravity", "claude", "cursor", "grok", "kiro", "pi")),
    "anthropic": "ANTHROPIC_API_KEY",
    "freebuff": "FREEBUFF_API_KEY",
}


class AssistantError(Exception):
    pass


@dataclass(frozen=True)
class Routing:
    fast: str = "openai/gpt-oss-20b"
    reasoning: str = DEFAULT_MODEL
    steps: int = 10
    retries: int = 2
    provider: str = "groq"


def _values(path):
    names = ("GLIDE_PROVIDER", "OPENAI_API_KEY", "GEMINI_API_KEY", "GROQ_API_KEY", "GLIDE_LLM_MODEL", "GLIDE_FAST_MODEL",
             "GLIDE_REASONING_MODEL", "GLIDE_MAX_AGENT_STEPS", "GLIDE_MAX_RETRIES",
             "ANTHROPIC_API_KEY", "FREEBUFF_API_KEY", "CODEBUFF_API_KEY")
    values = {}
    try:
        lines = path.read_text(encoding="utf-8-sig").splitlines()
    except FileNotFoundError:
        lines = []
    except (UnicodeError, OSError):
        raise AssistantError("Cannot read .env. Save it as UTF-8.") from None
    for line in lines:
        name, sep, value = line.partition("=")
        if sep and name.strip() in names:
            values[name.strip()] = value.strip().strip("\"'")
    return {k: os.getenv(k) or values.get(k, "") for k in names}


def routing(path=ROOT / ".env"):
    return _routing(_values(path))


def _routing(v):
    legacy = v["GLIDE_LLM_MODEL"]
    provider = (v.get("GLIDE_PROVIDER") or "groq").lower()
    native = provider in NATIVE_PROVIDERS
    if provider not in PROVIDERS and not native:
        raise AssistantError("Unknown GLIDE_PROVIDER.")
    fast = v["GLIDE_FAST_MODEL"] or legacy or ("" if native else Routing.fast)
    reasoning = v["GLIDE_REASONING_MODEL"] or legacy or ("" if native else Routing.reasoning)
    if not all(re.fullmatch(r"[A-Za-z0-9._/:-]{1,120}", m) for m in (fast, reasoning) if m):
        raise AssistantError("Invalid GLIDE model name.")
    steps = v["GLIDE_MAX_AGENT_STEPS"] or "10"
    retries = v["GLIDE_MAX_RETRIES"] or "2"
    if not re.fullmatch(r"[1-9]|10", steps) or not re.fullmatch(r"[0-2]", retries):
        raise AssistantError("Set GLIDE_MAX_AGENT_STEPS to 1–10 and GLIDE_MAX_RETRIES to 0–2.")
    return Routing(fast, reasoning, int(steps), int(retries), provider)


def settings(path=ROOT / ".env"):
    key, config = _credentials(path)
    return key, config.reasoning


def _credentials(path):
    values = _values(path)
    config = _routing(values)
    if config.provider in PROVIDERS and config.provider != "groq" and not values["GLIDE_LLM_MODEL"] and not (
            values["GLIDE_FAST_MODEL"] and values["GLIDE_REASONING_MODEL"]):
        raise AssistantError("Choose GLIDE_LLM_MODEL for this provider.")
    variable = (NATIVE_PROVIDERS[config.provider] if config.provider in NATIVE_PROVIDERS
                else PROVIDERS[config.provider][3])
    key = values.get(variable, "")
    if config.provider == "freebuff" and not key:
        key = values["CODEBUFF_API_KEY"]
    if variable and not re.fullmatch(r"[A-Za-z0-9_.-]{16,256}", key):
        raise AssistantError(f"Set {variable} in the project root .env and restart.")
    return key, config


COMPLEX = re.compile(
    r"\b(?:debug|diagnose|troubleshoot|implement|algorithm|refactor|architecture|"
    r"compare|contrast|analy[sz]e|evaluate|derive|prove|optimi[sz]e|complexity|"
    r"step by step|in depth|reason carefully|plan|design|traceback|write (?:a |some )?code)\b"
    r"|typeof\(|```|\bdef \w+\(", re.I)


def route(question):
    return "reasoning" if len(question) > 420 or COMPLEX.search(question) else "fast"


def metric(kind, started, **fields):
    # Only pass fixed labels and numbers. Never include requests, keys or replies.
    try:
        print(json.dumps(dict(metric=kind, elapsed_ms=round((perf_counter()-started)*1000), **fields)))
    except OSError:
        pass  # Losing a console must not turn a completed action into a failure.


def ask(question, *, system=SYSTEM, response_format=None, tier=None, history=(), publish=None):
    question = question.strip()
    if not 1 <= len(question) <= 4000:
        raise AssistantError("Use 1 to 4000 characters.")
    key, config = _credentials(ROOT / ".env")
    if config.provider in NATIVE_PROVIDERS:
        raise AssistantError("This provider requires the resident native assistant.")
    expected = getattr(agent_requests.current.get(), "provider", None)
    if expected and expected != config.provider:
        raise AssistantError("Model provider changed. Restart GLIDE to use it.")
    tier = tier or route(question)
    model = config.fast if tier == "fast" else config.reasoning
    started = perf_counter()
    tokens = {}
    success = False
    messages = [{"role": "system", "content": system}]
    for prompt, answer in history[-2:]:
        messages.extend(({"role": "user", "content": prompt[:300]},
                         {"role": "assistant", "content": answer[:800]}))
    messages.append({"role": "user", "content": question})
    request = {"model": model, "max_completion_tokens": 1600, "messages": messages}
    if publish is not None:
        if response_format is not None:
            raise AssistantError("Structured requests cannot stream.")
        request["stream"] = True
    if response_format is not None:
        request["response_format"] = response_format
    label, host, path, variable = PROVIDERS[config.provider]
    headers = {"Content-Type": "application/json"}
    if variable:
        headers["Authorization"] = "Bearer " + key
    if config.provider in ("ollama", "lmstudio", "gemini"):
        request["max_tokens"] = request.pop("max_completion_tokens")
    conn = (http.client.HTTPSConnection if variable else http.client.HTTPConnection)(host, timeout=18)
    try:
        cancellation = agent_requests.current.get()
        if cancellation:
            cancellation.bind(conn)
            conn.connect()
            cancellation.bind(conn)  # Cancel during DNS/TLS before sending the body.
        conn.request("POST", path, json.dumps(request), headers)
        response = conn.getresponse()
        if response.status != 200:
            message = {401: f"Check {label} credentials.", 403: f"{label} access denied.",
                       429: f"{label} rate limit reached. Try again later."}
            raise AssistantError(message.get(response.status, f"{label} returned HTTP {response.status}."))
        if publish is not None:
            from voice.streaming import read_answer
            value = read_answer(response, publish)
            success = True
            return value
        data = json.loads(response.read(131072))
        choice = data["choices"][0]
        if choice.get("finish_reason", "stop") != "stop":
            raise ValueError()
        usage = data.get("usage")
        if isinstance(usage, dict):
            tokens = {k: usage[k] for k in ("prompt_tokens", "completion_tokens", "total_tokens")
                      if type(usage.get(k)) is int and usage[k] >= 0}
        answer = choice["message"]["content"]
        if not isinstance(answer, str) or not answer.strip():
            raise ValueError()
        success = True
        return "".join(c for c in answer if c.isprintable() or c == "\n").strip()
    except (OSError, http.client.HTTPException, ValueError, TypeError, KeyError, IndexError, AttributeError, RecursionError):
        raise AssistantError(f"{label} unavailable or invalid reply. Check your connection.") from None
    finally:
        conn.close()
        metric(config.provider, started, tier=tier, model=model, success=success, **tokens)
