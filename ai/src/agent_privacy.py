"""Local observation exclusions. Discard whole sensitive records, never log matches."""
import os
import re
import unicodedata

PROTECTED = re.compile(
    r"1password|bitwarden|keepass|lastpass|dashlane|proton ?pass|authenticator|"
    r"\b(?:\w*bank(?:ing)?|credit card|checkout|payment|passwords?|passcodes?|"
    r"passphrase|credentials?|authentication|sign in|log in|login|otp|one time (?:code|password)|"
    r"(?:verification|security|recovery|authentication) code|api ?key|secret|access token|"
    r"private|confidential|incognito|inprivate|private key|bearer)\b|"
    r"(?:gsk_|sk-|ghp_|github_pat_|AKIA|AIza)[\w-]{6,}|"
    r"(?<!\d)\d(?:[ -]?\d){5,}(?!\d)", re.I)


def normalized(text):
    return "".join(c for c in unicodedata.normalize("NFKC", text).casefold()
                   if unicodedata.category(c) != "Cf")


def excluded(*fields):
    terms = [normalized(t.strip()) for t in os.getenv("GLIDE_PRIVATE", "").split(";") if t.strip()]
    for field in fields:
        text = normalized(field)
        if (any(term in text for term in terms) or PROTECTED.search(text)
                or PROTECTED.search(re.sub(r"[_.\s-]+", " ", text))):
            return True
    return False


def filtered(text):
    return "[Protected content hidden]" if excluded(text) else text
