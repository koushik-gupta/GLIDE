"""Offline, single-operation plans. No model output or desktop access here."""
from dataclasses import dataclass
import re
import json
from urllib.parse import urlencode
import unicodedata
from agent_catalog import App
from agent_mcp import QUERY

APPS = {"browser": "default browser", "edge": "Microsoft Edge", "chrome": "Chrome",
        "firefox": "Firefox", "notepad": "Notepad", "calculator": "Calculator",
        "explorer": "File Explorer", "code": "VS Code"}
FOLDERS = {"downloads": "Downloads", "documents": "Documents", "pictures": "Pictures",
           "desktop": "Desktop", "music": "Music", "videos": "Videos"}
SITES = {"whatsapp web": "https://web.whatsapp.com/", "linkedin": "https://www.linkedin.com/", "reddit": "https://www.reddit.com/",
         "gmail": "https://mail.google.com/", "chatgpt": "https://chatgpt.com/",
         "google drive": "https://drive.google.com/", "google maps": "https://maps.google.com/",
         "leetcode": "https://leetcode.com/",
         "youtube": "https://www.youtube.com/", "google": "https://www.google.com/",
         "github": "https://github.com/", "wikipedia": "https://www.wikipedia.org/",
         "stack overflow": "https://stackoverflow.com/"}
SEARCH = {"youtube": ("https://www.youtube.com/results", "search_query"),
          "google": ("https://www.google.com/search", "q")}
TOOLS = {"open": APPS, "focus": APPS, "folder": FOLDERS, "visit": SITES, "search": SEARCH}
# The same descriptions drive confirmation previews and dynamic planning.
INTERACTIONS = {
    "uia": {
        "switch": "Switch browser tab · {query}",
        "changes": "Compare controls",
        "guide": "Highlight control · {query}",
        "controls": "List UI controls",
        "find": "Find control · {query}",
        "tabs": "Inspect browser tabs",
        "focus": "Focus control · {query}",
        "check": "Check box · {query}",
        "uncheck": "Uncheck box · {query}",
    },
    "web": {
        "heading": "Find in visible page headings locally · {query}",
        "outline": "Read visible headings of the connected HTTPS tab locally",
        "select": "Play YouTube result {query}",
        "highlight": "Highlight first YouTube video",
        "youtube2": "Play second YouTube result for {query}",
        "youtube3": "Play third YouTube result for {query}",
        "youtube": "Search YouTube and open the first video for “{query}”",
    },
}
ALIASES = {"web browser": "browser", "default browser": "browser", "google chrome": "chrome",
           "microsoft edge": "edge", "mozilla firefox": "firefox", "file explorer": "explorer",
           "windows explorer": "explorer", "vs code": "code", "vscode": "code",
           "visual studio code": "code", "note pad": "notepad", "you tube": "youtube",
           "linked in": "linkedin", "chat gpt": "chatgpt", "leet code": "leetcode", "git hub": "github", "stackoverflow": "stack overflow", "download": "downloads"}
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


def host_ok(host):
    return (len(host) <= 150 and "xn--" not in host
            and re.fullmatch(r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.){1,5}"
                             r"(?:com|org|net|in|io|dev|app|ai|edu|gov|uk|us|co|me|de|fr|au|ca|info|tech|xyz|site)", host))


def app_plan(tool, name, catalog):
    if name in APPS:
        return Plan(tool, name)
    matches = [a for a in catalog if a.name == name]
    if len(matches) > 1:
        raise Refused("Multiple installations match. No app opened.")
    if matches:
        return Plan(tool, name, app=matches[0])


@dataclass(frozen=True)
class Plan:
    tool: str
    target: str
    query: str = ""
    app: App | None = None
    new_tab: bool = False

    def validate(self):
        if any(type(x) is not str for x in (self.tool, self.target, self.query)):
            raise Refused(BLOCKED)
        if type(self.new_tab) is not bool or (self.new_tab and not (
                self.tool == "search" and self.target == "youtube" or
                self.tool == "web" and self.target in ("youtube", "youtube2", "youtube3"))):
            raise Refused(BLOCKED)
        if self.tool == "mcp" and self.app is None:
            import agent_mcp
            agent_mcp.validate(self.target, json.loads(self.query, object_pairs_hook=agent_mcp.unique))
            return
        if self.tool == "site" and self.app is None and self.target in ("browser", "chrome", "edge", "firefox"):
            if re.fullmatch(r"https://[a-z0-9.-]+(?:/[a-zA-Z0-9._/?=&+-]*)?", self.query) and len(self.query) <= 180:
                return
            raise Refused(BLOCKED)
        if self.tool == "store":
            from agent_catalog import DENY
            if (self.app is None and re.fullmatch(r"[a-z0-9][a-z0-9 -]{0,47}", self.target)
                    and re.fullmatch(r"[A-Za-z0-9.-]+_[A-Za-z0-9]{13}![A-Za-z0-9.-]+", self.query)
                    and not DENY.search(self.target) and not DENY.search(self.query)):
                return
            raise Refused(BLOCKED)
        if self.tool == "close" and self.app is None and not self.query and self.target in APPS:
            return
        if (self.tool == "answer" and self.target in ("save", "check") and 0 < len(self.query) <= 6000
                and all(c.isprintable() or c in "\n\t" for c in self.query)):
            return
        if self.tool == "product" and self.app is None and not self.target and product(self.query):
            return
        if self.tool == "project" and self.app is None and not self.query and self.target in ("readme", "files"):
            return
        if self.tool == "revision" and self.app is None:
            if self.target == "undo" and not self.query:
                return
            if self.target == "append" and _safe_query(self.query):
                return
            raise Refused(BLOCKED)
        if self.tool == "uia":
            if self.app is not None:
                raise Refused(BLOCKED)
            if not self.query and self.target in ("controls", "tabs", "changes"):
                return
            if (self.target in ("find", "guide", "tabs", "switch", "focus", "check", "uncheck")
                    and _safe_query(self.query) and len(self.query) <= 80
                    and not re.search(r"\b(?:click|ignore|bypass|disable|allow|accept|confirm|approve|submit|purchase|buy|enable|then|and|or)\b", self.query, re.I)):
                return
            raise Refused(BLOCKED)
        if self.tool == "workspace":
            if self.app is None and not self.query and self.target in (set(APPS)-{"browser"} | {"overview", "active", "changes", "primary", "secondary", "secondary_changes"}):
                return
            raise Refused(BLOCKED)
        if self.tool == "ensure":
            if self.app is None and not self.query and self.target in ("notepad", "calculator", "explorer"):
                return
            raise Refused(BLOCKED)
        if self.tool == "web":
            if (self.target == "heading" and self.app is None and _safe_query(self.query)
                    and re.fullmatch(QUERY, self.query)):
                return
            if self.target == "select" and self.query in ("1", "2", "3") and self.app is None:
                return
            if self.target in ("outline", "highlight") and not self.query:
                return
            if (self.target in ("youtube", "youtube2", "youtube3") and self.app is None and _safe_query(self.query)
                    and not re.search(r"\b(?:click|type|download|ignore|bypass|play)\b", self.query, re.I)):
                return
            raise Refused(BLOCKED)
        if self.tool == "observe" and self.target in ("controls", "ocr", "watch", "errors") and not self.query:
            return
        if (self.tool in ("draft", "syntax") and not self.target and 0 < len(self.query) <= 300
                and self.query.isprintable() and not SENSITIVE.search(self.query)
                and not CHAIN.search(self.query)):
            return
        if self.app is not None:
            if (type(self.app) is App and self.app.safe() and self.app.name == self.target
                    and self.target not in APPS and self.tool in ("open", "focus", "close") and not self.query):
                return
            raise Refused(BLOCKED)
        if (self.tool == "apps" and not self.target
                and re.fullmatch(r"[a-z0-9 +_-]{0,48}", self.query) and not CHAIN.search(self.query)):
            return
        if self.tool == "domain" and host_ok(self.target) and not self.query:
            return
        if self.tool in ("status", "refresh") and not (self.target or self.query):
            return
        if (self.tool == "files" and self.target in FOLDERS and re.fullmatch(QUERY, self.query)
                and ".." not in self.query and _safe_query(self.query)):
            return
        if (self.target not in TOOLS.get(self.tool, {})
                or (not _safe_query(self.query) if self.tool == "search" else bool(self.query))):
            raise Refused(BLOCKED)

    def __post_init__(self):
        self.validate()

    @property
    def observation_only(self):
        """Only operations with no desktop effect may replace an empty observation."""
        self.validate()
        return (self.tool == "mcp" or self.tool == "uia" and self.target in ("controls", "tabs", "find", "changes")
                or self.tool == "web" and self.target in ("heading", "outline"))

    @property
    def automatic(self):
        """Only known low-impact operations may bypass the local prompt."""
        self.validate()
        if self.tool == "uia":
            return self.target in ("controls", "tabs", "find", "changes", "guide")
        if self.tool == "web":
            return (self.target in ("highlight", "select") or self.target in ("youtube", "youtube2", "youtube3")
                    and Plan("search", "youtube", self.query).automatic)
        if self.tool in ("workspace", "ensure", "close"):
            return True
        if self.tool == "product":
            return True
        if self.tool == "syntax" or self.tool == "answer" and self.target == "check":
            return True
        if self.app:
            return self.tool == "focus"
        if self.tool in ("files", "status", "refresh", "apps"):
            return True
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
        if self.tool == "site":
            return self.query
        if self.tool == "domain":
            return "https://" + self.target + "/"
        if self.tool == "visit":
            return SITES[self.target]
        if self.tool == "search":
            base, field = SEARCH[self.target]
            return base + "?" + urlencode({field: self.query})
        raise Refused(BLOCKED)

    @property
    def label(self):
        if self.tool == "mcp":
            return self.target.replace("_", " ") + (" " + self.query if self.query != "{}" else "")
        if self.tool == "site":
            return "Open " + self.query + " in " + APPS[self.target]
        if self.tool == "store":
            return "Launch " + self.target + " · " + self.query
        if self.tool == "close":
            return "Close " + APPS.get(self.target, self.target)
        if self.tool == "product":
            return "Calculate locally"
        if self.tool == "project":
            return "Read local project README" if self.target == "readme" else "List project files"
        if self.tool == "revision":
            return ("Save the previous draft as a new copy" if self.target == "undo"
                    else "Append to a new copy of the last draft · " + self.query)
        if self.tool in INTERACTIONS:
            template = INTERACTIONS[self.tool][self.target]
            label = template.format(query=self.query)
            if self.query and "{query}" not in template:
                label += " · " + self.query
            return ("In a new tab · " if self.new_tab else "") + label
        if self.tool == "workspace":
            return "Check visible windows locally · " + APPS.get(self.target, self.target)
        if self.tool == "ensure":
            return "Switch to or open " + APPS[self.target]
        if self.tool == "observe" and self.target == "errors":
            return "Scan visible Notepad text locally for common errors"
        if self.tool == "answer":
            if self.target == "save":
                return "Save this answer as a new .txt in %LOCALAPPDATA%\\GLIDE\\Drafts?\n" + self.query
            return "Check the Python example locally"
        if self.tool == "observe":
            if self.target == "watch":
                return "Read the visible Notepad window locally for 10 seconds"
            return ("Capture visible Notepad text locally with OCR" if self.target == "ocr"
                    else "Inspect visible Notepad controls locally")
        if self.tool == "draft":
            return "Create a new plain text draft in %LOCALAPPDATA%\\GLIDE\\Drafts · " + self.query
        if self.tool == "syntax":
            return "Check Python syntax locally"
        if self.app:
            return ("Open " if self.tool == "open" else "Switch to ") + self.target + " · " + self.app.path
        if self.tool == "domain":
            return "Open " + self.url
        if self.tool in ("status", "refresh", "files", "apps"):
            return {"apps": "Check installed apps", "status": "Check system usage", "refresh": "Refresh installed apps",
                    "files": "Find files in " + self.target}[self.tool]
        if self.tool == "search":
            provider = "YouTube" if self.target == "youtube" else "Google"
            return f"Search {provider} for “{self.query}”" + (" in a new tab" if self.new_tab else "")
        if self.tool == "visit":
            return "Open " + self.url
        if self.tool == "folder":
            return "Open the " + FOLDERS[self.target] + " folder"
        return ("Switch to " if self.tool == "focus" else "Open ") + APPS[self.target]


NUMBERS = "zero one two three four five six seven eight nine ten eleven twelve".split()


def product(text):
    """Indian English uses 'into' for multiplication. Only parse a whole two-factor request."""
    match = re.fullmatch(r"(?:(?:calculate|do|what is|what's) )?([a-z]+|[0-9]{1,6}) (?:into|times|multiplied by|x|×|\*) ([a-z]+|[0-9]{1,6})", text)
    if not match or any(not n.isdigit() and n not in NUMBERS for n in match.groups()):
        return None
    a, b = (int(n) if n.isdigit() else NUMBERS.index(n) for n in match.groups())
    return f"{a} times {b} is {a*b}."


def normalize_request(request):
    """Strip speech punctuation and polite wrappers before matching tool syntax."""
    text = unicodedata.normalize("NFKC", request).replace("’", "'").strip()
    if len(text) > 4000 or not text.isprintable():
        raise Refused(BLOCKED)
    text = " ".join(text.split()).rstrip(".!?")
    text = re.sub(r"^(?:hey glide,? )?(?:(?:please|can you|could you|would you|will you|"
                  r"i want you to|i'd like you to|just),? ){0,3}", "", text, flags=re.I)
    return re.sub(r",? (?:please|for me)$", "", text, flags=re.I)


def plan(request, catalog=()):
    """Return None for normal chat. Never pass failed tool parses to the model."""
    if not request:
        return None
    text = normalize_request(request)
    if SENSITIVE.search(text) or re.search(
            r"\b(?:do not|don't|never|unless|not)\b.*\b(?:open|close|launch|search|visit|switch)\b", text, re.I):
        raise Refused(BLOCKED)

    phrase = text.lower()
    if phrase.startswith("close "):
        name = re.sub(r"^(?:the |my )", "", phrase[6:])
        if name.endswith((" window", " app", " application")):
            name = name.rsplit(" ", 1)[0]
        name = ALIASES.get(name, name)
        task = app_plan("close", name, catalog)
        if not task:
            raise Refused("Say close followed by an exact app name, such as Close Notepad.")
        return task
    if product(phrase):
        return Plan("product", "", phrase)
    if phrase in ("read the readme", "read project readme", "read the project readme", "read readme"):
        return Plan("project", "readme")
    if phrase in ("list project files", "show me the project files"):
        return Plan("project", "files")
    if phrase in ("undo last draft edit", "restore previous draft"):
        return Plan("revision", "undo")
    append = re.fullmatch(r"append (.+?) to (?:the |my )?(?:last )?draft", text, re.I)
    if append:
        return Plan("revision", "append", append[1])
    if phrase in ("what changed in this window", "what changed in this app", "what controls changed"):
        return Plan("uia", "changes")
    guide = re.fullmatch(r"(?:highlight|point to|show me where|where is|show me) (?:the )?(.+?) (?:button|field|control)(?: is)?", phrase)
    if guide:
        return Plan("uia", "guide", guide[1])
    if phrase in ("list controls", "list visible controls", "show me the controls"):
        return Plan("uia", "controls")
    if phrase in ("list browser tabs", "list tabs", "show me my tabs"):
        return Plan("uia", "tabs")
    ui = re.fullmatch(r"(?:find|locate|show me) (?:the )?(.+?) (?:button|control)", phrase)
    if ui:
        return Plan("uia", "find", ui[1])
    ui = re.fullmatch(r"(find control|focus control|focus field|check box|uncheck box|find tab) (.+)", phrase)
    if ui:
        action = {"find tab":"tabs", "find control":"find"}.get(ui[1], ui[1].split()[0])
        return Plan("uia", action, ui[2])
    tab = re.fullmatch(r"(?:switch to|focus) (?:the )?(?:tab (.+)|(.+) tab)", phrase)
    if tab:
        return Plan("uia", "switch", tab[1] or tab[2])
    ui = re.fullmatch(r"which tab has (.+?) open", phrase)
    if ui:
        return Plan("uia", "tabs", ui[1])
    result = re.fullmatch(r"(?:click(?: on)?|play|open) (?:the )?(first|second|third|1st|2nd|3rd) (?:youtube )?(?:video|result|one)(?: on youtube)?", phrase)
    if result:
        return Plan("web", "select", dict(first="1", second="2", third="3").get(result[1], result[1][0]))
    if re.fullmatch(r"(?:(?:check|show me|tell me) )?(?:what(?: is|'s) on (?:my |the )?(?:screen|desktop)|what (?:apps|windows) are open|"
                    r"(?:list|show|show me) (?:the |my )?(?:open|visible) (?:windows|apps)|inspect (?:my |the )?screen)", phrase):
        return Plan("workspace", "overview")
    display = re.fullmatch(r"what(?: is|'s) on (?:my |the )?(primary|main|second|secondary|external) (?:display|screen|monitor)", phrase)
    if display:
        return Plan("workspace", "primary" if display[1] in ("primary", "main") else "secondary")
    if re.fullmatch(r"what (?:has )?changed on (?:my |the )?(?:second|secondary|extended|external) (?:monitor|display|screen)", phrase):
        return Plan("workspace", "secondary_changes")
    if phrase in ("what changed on screen", "what changed on my screen", "what changed on the screen",
                  "check screen changes", "what changed on my desktop"):
        return Plan("workspace", "changes")
    if phrase in ("what app is active", "which window is active", "what window is in focus", "what app am i using"):
        return Plan("workspace", "active")
    match = re.fullmatch(r"(?:where is|which (?:display|monitor|screen) is) (.+?)(?: on)?", phrase)
    if match:
        app = ALIASES.get(match[1], match[1])
        if app in APPS and app != "browser":
            return Plan("workspace", app)
    match = re.fullmatch(r"(?:get (.+) ready|switch to or open (.+)|open or focus (.+))", phrase)
    if match:
        app = next(part for part in match.groups() if part)
        return Plan("ensure", ALIASES.get(app, app))
    match = re.fullmatch(r"find (.+) in (?:the )?(?:page )?headings", phrase)
    if match:
        return Plan("web", "heading", match[1])
    if phrase in ("check notepad for errors", "find errors in notepad", "explain the error in notepad"):
        return Plan("observe", "errors")
    local = {"read page headings": ("web", "outline"), "read this page": ("web", "outline"),
             "highlight the first video": ("web", "highlight"), "highlight first video": ("web", "highlight"),
             "watch notepad": ("observe", "watch"), "read notepad": ("observe", "ocr"), "read my notepad": ("observe", "ocr"),
             "inspect notepad": ("observe", "controls"), "list notepad controls": ("observe", "controls")}
    if text.lower() in local:
        return Plan(*local[text.lower()])
    match = re.fullmatch(r"(?:create|save|write) (?:a )?(?:local )?(?:note|draft) (?:saying |with )?(.+)", text, re.I)
    if match:
        return Plan("draft", "", match[1])
    match = re.fullmatch(r"check python syntax (?:for )?(.+)", text, re.I)
    if match:
        return Plan("syntax", "", match[1])
    # Remove the tab directive only at the provider boundary or end of a search.
    new_tab = False
    if re.match(r"(?:(?:open|launch|go to) (?:you ?tube|yt)\b|search |find |look up |show me )", text, re.I):
        text = re.sub(r"(?i)^(search (?:on )?|(?:open|launch|go to) )yt\b", r"\1YouTube", text)
        text = re.sub(r"(?i) on yt(?=$| in (?:a )?new tab|,? (?:and|then) )", " on YouTube", text)
        if re.search(r"(?i)\byou ?tube\b", text):
            text = re.sub(r"(?i)^(search (?:on )?you ?tube) in (?:a )?new tab (.+)$",
                          r"\1 \2 in a new tab", text)
            text, count = re.subn(r"(?i)(?<=youtube) in (?:a )?new tab(?= for |,? (?:and )?search )|"
                                  r"(?<=you tube) in (?:a )?new tab(?= for |,? (?:and )?search )|"
                                  r",? in (?:a )?new tab(?=$|,? (?:and|then) (?:play|open|click) )", "", text)
            new_tab = bool(count)
    ranked = re.fullmatch(
        r"(?:(?:open you ?tube,? (?:and )?)?search (?:on )?you ?tube (?:for )?(.+?)|"
        r"open you ?tube,? (?:and )?search for (.+?)|search (?:for )?(.+?)(?: on you ?tube)?),? "
        r"(?:and then|and|then) (?:play|open|click(?: on)?) (?:the )?(first|1st|second|2nd|third|3rd) (?:video|result|one)", text, re.I)
    if ranked:
        if ranked[3] and re.search(r"\b(?:google|bing|on|using|via)\b", ranked[3], re.I):
            raise Refused(UNKNOWN)
        suffix = {"first":"", "1st":"", "second":"2", "2nd":"2", "third":"3", "3rd":"3"}[ranked[4].lower()]
        return Plan("web", "youtube"+suffix, ranked[1] or ranked[2] or ranked[3], new_tab=new_tab)
    if re.fullmatch(r"search (?:on )?(?:google|you ?tube)(?: for)?", text, re.I):
        raise Refused(UNKNOWN)
    if text.lower() in ("list apps", "list installed apps", "show installed apps"):
        return Plan("apps", "")
    match = re.fullmatch(r"find (?:installed )?apps? (?:named |called )?(.+)", text.lower())
    if match:
        return Plan("apps", "", match[1])
    if text.lower() in ("refresh app", "refresh apps", "refresh installed apps", "rescan apps"):
        return Plan("refresh", "")
    if text.lower() in ("system status", "check system status", "check cpu and memory", "show system usage"):
        return Plan("status", "")
    match = re.fullmatch(r"(?:find|locate|search for) (?:my |the )?files? (?:named |called )?(.+?) in (?:my )?(\w+)(?: folder)?", text, re.I)
    if match:
        return Plan("files", match[2].lower(), match[1])
    if re.match(r"(?:find|locate|search for) (?:my |the )?files?\b", text, re.I):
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
        return Plan("search", match[1].lower().replace(" ", ""), match[2], new_tab=new_tab)
    match = re.fullmatch(r"(?:search(?: for)?|find|look up|show me) (.+) on (google|you ?tube)", text, re.I)
    if match:
        return Plan("search", match[2].lower().replace(" ", ""), match[1], new_tab=new_tab)
    match = re.fullmatch(r"(?:google(?: search)?|search(?: the web)? for|look up) (.+)", text, re.I)
    if match:
        return Plan("search", "google", match[1])

    if re.match(r"^(?:search|google|look up)(?: |$)", text, re.I):
        raise Refused(UNKNOWN)
    match = re.fullmatch(r"(open(?: up)?|launch|start(?: up)?|go to|visit|bring up|pull up|fire up|switch to|focus|"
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
        host = name.removeprefix("website ").removeprefix("https://").replace(" dot ", ".")
        if host_ok(host):
            return Plan("domain", host)
    if verb in ("open", "open up", "launch", "start", "bring up", "pull up", "fire up", "start up", "switch to", "focus"):
        app = app_plan("focus" if verb in ("switch to", "focus") else "open", name, catalog)
        if app:
            return app
    if verb in ("launch", "open", "start", "open up") and re.fullmatch(r"[a-z0-9 ]{1,48}", name):
        if name in ("whatsapp", "whats app"):
            raise Refused("WhatsApp isn’t in the app list. Say Refresh apps or Open WhatsApp Web.")
        raise Refused("No exact match. Try List apps or Refresh apps.")
    if verb == "show me" and not name.endswith(" folder"):
        return None
    raise Refused(UNKNOWN)
