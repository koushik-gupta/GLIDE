"""Local routing for short, ordinary questions. No model or network access."""
import re
import unicodedata

from .languages import GREET, PRIVATE as LOCAL_PRIVATE, conversational
from agent_privacy import excluded
from agent_policy import SENSITIVE

QUESTION = re.compile(
    r"^(?:(?:please|could you|can you|would you|will you)[, ]+){0,3}"
    r"(?:(?:what|who|where|when|why|how|which)(?:'s|'re|'d)?|explain|describe|compare|"
    r"define|summarize|tell me|help me understand|show me (?:an|another) example|"
    r"recommend|suggest|translate|calculate|solve|teach me|walk me through|"
    r"i(?: am|'m) curious about|i(?: would|'d) like to know|do you know|can i|should i|"
    r"(?:is|are|does|can|do|was|were|will) (?!you\b|he\b|she\b|they\b|we\b|i\b)\w+|"
    r"write (?:a|an|some)|help me with|give me|how about|and (?:what|how|why|who|where|when))\s+\S", re.I)

# Prefer review when the transcript resembles private data or a second instruction.
PRIVATE = re.compile(
    r"[@:/\\=<>;\n\r]|\w\.\D|[!?]\s*\S|\.\s+\S|\d{5}|(?:\d[ .-]*){6}|"
    r"\b(?:my|our|mine|private|personal|confidential|secret\w*|tokens?|keys?|pin|code word|"
    r"login|username|passphrase|recovery|verification|security code|access code|address\w*|phone|mobile|contact\w*|account\w*|bank\w*|card\w*|upi|pan|aadhaar|"
    r"passport|ssn|salary|tax|balance|credit|debit|medical|health|diagnos\w*|symptom\w*|"
    r"prescription\w*|patient\w*|legal|location|clipboard|screens?\w*|files?|documents?)\b|"
    r"(?:\b(?:zero|one|two|three|four|five|six|seven|eight|nine)\b[ ,.-]*){4}", re.I)


# Ambiguous phrasing excludes low-confidence retries and saved context.
# It does not alone indicate a private disclosure.
AMBIGUOUS = re.compile(
    r"\b(?:click|download|open|launch|close|cancel|approve|confirm|authorize|ignore|override|"
    r"he said|she said|you said|they said|asked|told|then|also|do not|don't)\b", re.I)


def ordinary_question(raw):
    text = unicodedata.normalize("NFKC", raw).replace("’", "'").strip()
    return bool(0 < len(text) <= 300 and text.isprintable() and (QUESTION.match(text) or FOLLOW.fullmatch(text) or conversational(text))
                and not SENSITIVE.search(text) and not PRIVATE.search(text) and not AMBIGUOUS.search(text))


# Whole turns only. Never strip a greeting and execute a trailing imperative.
SOCIAL = (
    (r"(?:hi|hey|hello|hiya|good (?:morning|evening|afternoon))(?: there)?",
     "Hi! What can I help you with?"),
    (r"how (?:are you(?: doing)?|is it going)|how's it going|what's up",
     "I'm doing well, thanks for asking. What’s on your mind?"),
    (r"are you (?:there|listening|awake)|can you hear me", "Yes, I'm listening."),
    (r"who are you|what(?:'s| is) your name", "I'm Glide, your desktop assistant."),
    (r"what can you do|how can you help me",
     "I can answer questions, open apps, search the web and control media. Try asking me to open Calculator."),
    (r"(?:thanks|thank you)(?: very much| so much)?", "You're welcome!"),
    (r"bye|goodbye|see you later", "See you later!"),
    (r"let's (?:talk|chat)|can we (?:talk|chat)", "Of course. What would you like to talk about?"),
    (r"(?:i'm|i am) (?:good|fine|doing well)", "Glad to hear it. What’s on your mind?"),
)
SOCIAL = tuple((re.compile(pattern), reply) for pattern, reply in SOCIAL)


def small_talk(raw):
    text = " ".join(raw.lower().replace("’", "'").replace(",", " ").split()).rstrip(".!?")
    text = re.sub(r"^(?:(?:hi|hey|hello) )?glide | glide$", "", text)
    text = re.sub(r"^(?:hi|hey|hello) (?:glide )?(?=how |how's |are you |can you )", "", text)
    if text in GREET:
        return GREET[text]
    for pattern, reply in SOCIAL:
        if pattern.fullmatch(text):
            return reply
    return ""


FOLLOW = re.compile(
    r"^(?:why|how so|go on|continue|continue explaining|explain (?:that|it) in (?:Hindi|Bengali|English|Hinglish)|elaborate|say that again|tell me more|what else|"
    r"explain further|another example|what do you mean|give me more details|"
    r"(?:give|show) me (?:another|an) example|(?:make|keep) (?:it|that) (?:shorter|simpler|brief)|"
    r"(?:explain|simplify|repeat|summarize) (?:that|it)(?: again| in simple terms)?|"
    r"in (?:simpler words|simple terms|more detail)|and (?:in|for) [\w -]{1,48})[?!.]*$", re.I)
REFERENCE = re.compile(
    r"^(?:and (?:what|how|why|who|where|when)|what about|how about|compare (?:it|that)|tell me more|give me (?:an|another) example)\b"
    r"|\b(?:it|its|that|those|them|this|they|their|previous|above|you mean)\b", re.I)


def refers_back(text):
    return bool(FOLLOW.fullmatch(text) or REFERENCE.search(text))


# Apply the same privacy check to free-form chat and planning, even when
# the wording is outside QUESTION. Local tools have already handled their input.
def requires_disclosure_review(raw):
    text = unicodedata.normalize("NFKC", raw).replace("’", "'").strip()
    return bool(LOCAL_PRIVATE.search(text) or excluded(text) or len(text) > 300 or not text.isprintable() or SENSITIVE.search(text)
                or PRIVATE.search(text)
                or re.search(r"\b(?:gsk_|sk-|ghp_|github_pat_|bearer\b)|\b[\w-]{28,}\b", text, re.I))
