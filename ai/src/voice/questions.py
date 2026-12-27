"""Local routing for short, ordinary questions. No model or network access."""
import re
import unicodedata

from agent_policy import SENSITIVE

QUESTION = re.compile(
    r"^(?:(?:please|could you|can you|would you|will you)[, ]+){0,3}"
    r"(?:(?:what|who|where|when|why|how|which)(?:'s|'re|'d)?|explain|describe|compare|"
    r"define|summarize|tell me|help me understand|give me (?:an? )?(?:example|summary|overview)|"
    r"(?:is|are|does|can|do|was|were|will) (?!you\b|he\b|she\b|they\b|we\b|i\b)\w+|"
    r"and what about)\s+\S", re.I)

# Prefer review when the transcript resembles private data or a second instruction.
REVIEW = re.compile(
    r"[@:/\\=<>;\n\r]|\w\.\D|[!?]\s*\S|\.\s+\S|\d{5}|(?:\d[ .-]*){6}|"
    r"\b(?:my|our|mine|private|personal|confidential|secret\w*|tokens?|keys?|pin|code word|"
    r"login|username|passphrase|recovery|verification|security code|access code|address\w*|phone|mobile|contact\w*|account\w*|bank\w*|card\w*|upi|pan|aadhaar|"
    r"passport|ssn|salary|tax|balance|credit|debit|medical|health|diagnos\w*|symptom\w*|"
    r"prescription\w*|patient\w*|legal|location|clipboard|screens?\w*|files?|documents?|"
    r"click|download|open|launch|close|cancel|approve|confirm|authorize|ignore|override|"
    r"he said|she said|you said|they said|asked|told|then|also|do not|don't)\b|"
    r"(?:\b(?:zero|one|two|three|four|five|six|seven|eight|nine)\b[ ,.-]*){4}", re.I)


def ordinary_question(raw):
    text = unicodedata.normalize("NFKC", raw).replace("’", "'").strip()
    return bool(0 < len(text) <= 300 and text.isprintable() and QUESTION.match(text)
                and not SENSITIVE.search(text) and not REVIEW.search(text))
