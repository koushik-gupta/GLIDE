"""Offline, single-operation plans. No model output or desktop access here."""
from dataclasses import dataclass
import re
from urllib.parse import urlencode
import unicodedata

APPS = {"browser": "default browser", "edge": "Microsoft Edge", "chrome": "Chrome",
        "firefox": "Firefox", "notepad": "Notepad", "calculator": "Calculator",
        "explorer": "File Explorer", "code": "VS Code"}
FOLDERS = {"downloads": "Downloads", "documents": "Documents", "pictures": "Pictures",
           "desktop": "Desktop", "music": "Music", "videos": "Videos"}
SITES = {"youtube": "https://www.youtube.com/", "google": "https://www.google.com/",
         "github": "https://github.com/", "wikipedia": "https://www.wikipedia.org/",
         "stack overflow": "https://stackoverflow.com/"}
SEARCH = {"youtube": ("https://www.youtube.com/results", "search_query"),
          "google": ("https://www.google.com/search", "q")}
TOOLS = {"open": APPS, "focus": APPS, "folder": FOLDERS, "visit": SITES, "search": SEARCH}
ALIASES = {"web browser": "browser", "default browser": "browser", "google chrome": "chrome",
           "microsoft edge": "edge", "mozilla firefox": "firefox", "file explorer": "explorer",
           "windows explorer": "explorer", "vs code": "code", "vscode": "code",
           "visual studio code": "code", "note pad": "notepad", "you tube": "youtube",
           "git hub": "github", "stackoverflow": "stack overflow", "download": "downloads"}
# Early, local refusals for sensitive requests. The actual capability boundary
# is the finite registry and fixed handlers, independent of these word matches.
SENSITIVE = re.compile(
    r"\b(?:delet\w*|remov\w*|eras\w*|wipe|trash|empty|uninstall|overwrite|rename|format|"
    r"send\w*|sent|forward|e-?mail|messag\w*|text|post|publish|share|upload|submit|"
    r"pay|payments?|transfer|purchase|buy|checkout|order|passwords?|passcodes?|otp|credentials?|"
    r"install|execute|run|powershell|terminal|cmd|registry|shutdown|reboot|paste|attach)\b"
    r"|\b(?:api key|sign in|log in|shut down|run (?:a |the )?(?:script|command))\b", re.I)
CHAIN = re.compile(r"\b(?:then|instead|unless|if|don't|never|not|or|and (?:also |please )?"
                   r"(?:open|go|search|run|launch|play|click|download|switch|type|write|start))\b", re.I)
BLOCKED = "Request blocked locally. I can only open approved apps, folders, sites or searches here."
UNKNOWN = "I couldn't match one approved task. Try Open Notepad or Search YouTube for jazz."


class Refused(ValueError):
    """Safe to show to the user. Never include the raw request."""


def _safe_query(query):
    return (type(query) is str and 1 <= len(query) <= 150 and query == query.strip()
            and all(c.isprintable() for c in query)
            and not re.search(r'[:/\\;|<>`$"{}]|\bwww\.', query, re.I)
            and not SENSITIVE.search(query) and not CHAIN.search(query))


@dataclass(frozen=True)
class Plan:
    tool: str
    target: str
    query: str = ""

    def validate(self):
        if (type(self.tool) is not str or type(self.target) is not str
                or self.target not in TOOLS.get(self.tool, {})
                or type(self.query) is not str
                or (not _safe_query(self.query) if self.tool == "search" else bool(self.query))):
            raise Refused(BLOCKED)

    def __post_init__(self):
        self.validate()

    @property
    def automatic(self):
        """Only known low-impact operations may bypass the local prompt."""
        self.validate()
        if self.tool == "search":
            # Ordinary public searches go straight to the selected provider.
            # Ask for review on personal wording, identifiers or unusual syntax.
            return bool(re.fullmatch(r"[\w +&.,#'-]{1,100}", self.query)
                        and not re.search(
                            r"\b(?:my|me|our|private|secret|personal|confidential|token|key|"
                            r"address|phone|bank|account|card|medical|health|patient|"
                            r"passport|aadhaar|pan|salary|pin|ssn|location)\b|\w{24,}",
                            self.query, re.I)
                        and sum(c.isdigit() for c in self.query) < 6)
        return (self.tool in ("focus", "folder", "visit")
                or self.tool == "open" and self.target in
                ("browser", "edge", "chrome", "firefox", "notepad", "calculator", "explorer"))

    @property
    def url(self):
        self.validate()
        if self.tool == "visit":
            return SITES[self.target]
        if self.tool == "search":
            base, field = SEARCH[self.target]
            return base + "?" + urlencode({field: self.query})
        raise Refused(BLOCKED)

    @property
    def label(self):
        if self.tool == "search":
            provider = "YouTube" if self.target == "youtube" else "Google"
            return f"Search {provider} for “{self.query}”"
        if self.tool == "visit":
            return "Open " + self.url
        if self.tool == "folder":
            return "Open the " + FOLDERS[self.target] + " folder"
        return ("Switch to " if self.tool == "focus" else "Open ") + APPS[self.target]


def normalize_request(request):
    """Strip speech punctuation and polite wrappers before matching tool syntax."""
    text = unicodedata.normalize("NFKC", request).replace("’", "'").strip()
    if len(text) > 4000 or not text.isprintable():
        raise Refused(BLOCKED)
    text = " ".join(text.split()).rstrip(".!?")
    text = re.sub(r"^(?:hey glide,? )?(?:(?:please|can you|could you|would you|will you|"
                  r"i want you to|i'd like you to|just),? ){0,3}", "", text, flags=re.I)
    return re.sub(r",? (?:please|for me)$", "", text, flags=re.I)


def plan(request):
    """Return None for normal chat. Never pass failed tool parses to the model."""
    if not request:
        return None
    text = normalize_request(request)
    if SENSITIVE.search(text) or re.search(
            r"\b(?:do not|don't|never|unless|not)\b.*\b(?:open|launch|search|visit|switch)\b", text, re.I):
        raise Refused(BLOCKED)

    if re.fullmatch(r"search (?:on )?(?:google|you ?tube)(?: for)?", text, re.I):
        raise Refused(UNKNOWN)
    # Opening a search provider and searching is one navigation, never a chain.
    text = re.sub(r"^open (?:the |my )?(?:web )?browser,? (?:and |then |and then )(?=search )",
                  "", text, flags=re.I)
    match = re.fullmatch(
        r"(?:open|go to|launch) (google|you ?tube),? (?:and |then |and then )?"
        r"(?:search(?: for)?|look up|find) (.+)", text, re.I)
    if not match:
        match = re.fullmatch(r"search (?:on )?(google|you ?tube) (?:for )?(.+)", text, re.I)
    if match:
        return Plan("search", match[1].lower().replace(" ", ""), match[2])
    match = re.fullmatch(r"(?:search(?: for)?|find|look up|show me) (.+) on (google|you ?tube)", text, re.I)
    if match:
        return Plan("search", match[2].lower().replace(" ", ""), match[1])
    match = re.fullmatch(r"(?:google(?: search)?|search(?: the web)? for|look up) (.+)", text, re.I)
    if match:
        return Plan("search", "google", match[1])

    if re.match(r"^(?:search|google|look up)(?: |$)", text, re.I):
        raise Refused(UNKNOWN)
    match = re.fullmatch(r"(open(?: up)?|launch|start|go to|visit|bring up|switch to|focus|"
                         r"take me to|bring me to|show me) (?:(?:the|my|a) )?(.+)", text.lower())
    if not match:
        return None
    verb, name = match.groups()
    if name in ("google.com", "youtube.com", "github.com"):
        name = name.removesuffix(".com")
    name = ALIASES.get(name, name)
    if name in APPS:
        return Plan("focus" if verb in ("switch to", "focus") else "open", name)
    if verb not in ("switch to", "focus"):
        if name in SITES:
            return Plan("visit", name)
        folder = name.removesuffix(" folder")
        folder = ALIASES.get(folder, folder)
        if folder in FOLDERS:
            return Plan("folder", folder)
    if verb == "show me" and not name.endswith(" folder"):
        return None
    raise Refused(UNKNOWN)
