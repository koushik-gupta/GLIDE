"""Text-only Groq gateway. No desktop, microphone or tool access."""
import http.client
import json
import os
from pathlib import Path
import re

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_MODEL = "openai/gpt-oss-120b"
SYSTEM = ("You are GLIDE, a concise desktop assistant. Answer the user's question. "
          "You cannot see the screen, use tools, or take actions. Never claim you have.")


class AssistantError(Exception):
    pass


def settings(path=ROOT / ".env"):
    values = {}
    try:
        lines = path.read_text(encoding="utf-8-sig").splitlines()
    except FileNotFoundError:
        lines = []
    except (UnicodeError, OSError):
        raise AssistantError("Cannot read .env. Save it as UTF-8.") from None
    for line in lines:
        name, sep, value = line.partition("=")
        if sep and name.strip() in ("GROQ_API_KEY", "GLIDE_LLM_MODEL"):
            values[name.strip()] = value.strip().strip("\"'")
    key = os.environ.get("GROQ_API_KEY") or values.get("GROQ_API_KEY", "")
    model = os.environ.get("GLIDE_LLM_MODEL") or values.get("GLIDE_LLM_MODEL") or DEFAULT_MODEL
    if not re.fullmatch(r"[A-Za-z0-9_-]{16,256}", key):
        raise AssistantError("Set GROQ_API_KEY in the project root .env and restart.")
    if not re.fullmatch(r"[A-Za-z0-9._/-]{1,120}", model):
        raise AssistantError("Invalid GLIDE_LLM_MODEL.")
    return key, model


def ask(question, *, system=SYSTEM, response_format=None):
    question = question.strip()
    if not 1 <= len(question) <= 4000:
        raise AssistantError("Use 1 to 4000 characters.")
    key, model = settings()
    request = {"model": model, "max_completion_tokens": 1600, "messages": [
        {"role": "system", "content": system}, {"role": "user", "content": question}]}
    if response_format is not None:
        request["response_format"] = response_format
    conn = http.client.HTTPSConnection("api.groq.com", timeout=18)
    try:
        conn.request("POST", "/openai/v1/chat/completions", json.dumps(request),
                     {"Authorization": "Bearer " + key, "Content-Type": "application/json"})
        response = conn.getresponse()
        if response.status != 200:
            message = {401: "Check GROQ_API_KEY.", 403: "Groq access denied.",
                       429: "Groq rate limit reached. Try again later."}
            raise AssistantError(message.get(response.status, f"Groq returned HTTP {response.status}."))
        answer = json.loads(response.read(131072))["choices"][0]["message"]["content"]
        if not isinstance(answer, str) or not answer.strip():
            raise ValueError()
        return "".join(c for c in answer if c.isprintable() or c == "\n").strip()
    except (OSError, http.client.HTTPException, ValueError, TypeError, KeyError, IndexError):
        raise AssistantError("Groq unavailable or invalid reply. Check your connection.") from None
    finally:
        conn.close()
