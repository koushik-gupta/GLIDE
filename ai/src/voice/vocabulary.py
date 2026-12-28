"""Exact technical names in whole voice commands."""
import re

# Deliberately exact: never spell-correct a name inside dictation or a search.
BRANDS = {
    "vee ess code": "VS Code", "v s code": "VS Code", "vs. code": "VS Code",
    "visual studio code": "VS Code", "you tube": "YouTube", "git hub": "GitHub",
    "chat g p t": "ChatGPT", "chat gpt": "ChatGPT", "g mail": "Gmail",
    "google chrome": "Chrome", "note pad": "Notepad", "file explore": "File Explorer",
}
OPEN = re.compile(r"((?:(?:hey )?glide[, ]+)?(?:(?:can you|could you|please) )?"
                  r"(?:open|launch|focus|switch to|visit) )([a-z .]+?)([.!?]?)", re.I)


# Only supersede a fully named, reversible launcher with another named one.
# Never drop arbitrary text before a correction marker.
APP = r"(?:calculator|notepad|chrome|edge|firefox|file explorer|vs code)"
REPAIR = re.compile(rf"(?:open|launch) {APP}[, ]+actually[, ]+(open|launch) ({APP})[.!?]?", re.I)


def correct(raw):
    text = raw.strip()
    repair = REPAIR.fullmatch(text)
    if repair:
        return repair[1] + " " + repair[2]
    match = OPEN.fullmatch(text)
    if match and match[2].lower() in BRANDS:
        return match[1] + BRANDS[match[2].lower()] + match[3]
    return raw
