"""CAPTCHA / challenge detection and DOI extraction/normalisation."""

import re
import platform

CAPTCHA_PATTERNS = [
    "captcha", "challenge-platform", "human verification", "are you a human",
    "are you a robot", "are you robot", "verify you are human", "verify you are not a robot",
    "robot check", "bot check", "access denied", "request blocked", "g-recaptcha",
    "hcaptcha", "cf-challenge", "ddos protection", "enable javascript",
    "attention required", "i am not a robot",
]

def detect_captcha(html_or_text):
    """True when the given HTML/text mentions any known CAPTCHA / bot-check
    phrase (used to detect challenge pages returned instead of a PDF)."""
    if not html_or_text:
        return False
    text = str(html_or_text).lower()
    return any(p in text for p in CAPTCHA_PATTERNS)

CHALLENGE_ACTIVE_PATTERNS = [
    "are you a robot", "are you are robot", "are you a human",
    "verify you are human", "checking your browser before accessing",
    "complete the manual check", "complete this security check",
    "attention required", "robot check", "ddos protection",
]

def is_active_challenge(html_or_text):
    """True when a challenge is *actually* currently blocking us. Stricter than
    detect_captcha: it ignores residual CAPTCHA scripts that remain on ordinary
    already-resolved article pages."""
    if not html_or_text:
        return False
    text = str(html_or_text).lower()
    return any(p in text for p in CHALLENGE_ACTIVE_PATTERNS)

def looks_binary(data):
    """True if *data* looks like compressed/binary bytes rather than HTML text."""
    if data is None:
        return True
    s = data if isinstance(data, str) else data.decode("utf-8", "ignore")
    if not s:
        return True
    sample = s[:4096]
    bad = sum(1 for c in sample if ord(c) < 9 or 13 < ord(c) < 32)
    return bad / max(1, len(sample)) > 0.03

def clean_doi(raw):
    """Normalize any DOI-ish string into the canonical '10.xxxx/suffix' form,
    or None when it is not a DOI. Handles 'doi:' prefixes, doi.org URLs, stray
    .pdf extensions, braces/quotes, and the two common filename conventions
    where the slash is written as '-', '_' or a direct '10_1234_suffix' form."""
    if raw is None:
        return None
    text = str(raw).strip()
    if not text:
        return None
    text = text.replace("https://doi.org/", "").replace("http://doi.org/", "")
    text = text.replace("doi:", "").replace("DOI:", "")
    text = text.strip("{}[]()\"'")
    text = text.split()[0]
    text = re.sub(r"\.pdf$", "", text, flags=re.IGNORECASE)  # stray extension on filenames
    if text.lower().startswith("10."):
        m = re.match(r"^(10\.\d{4,9})[-_]", text)
        if m:  # filename convention: registrant-suffix  (dash/underscore = slash)
            text = m.group(1) + "/" + text[m.end():]
        return text
    # Reference-manager / search-download filenames where every separator is an
    # underscore, e.g. 10_1109_ICHR_2005_1573569  ->  10.1109/ICHR.2005.1573569
    m = re.match(r"^10[-_.](\d{4,9})[-_](.+)$", text)
    if m:
        tail = m.group(2)
        if re.match(r"^[-._A-Za-z0-9]+$", tail):
            return "10." + m.group(1) + "/" + tail.replace("_", ".")
    return None

def find_doi_from_text(text):
    """Scan *text* for the first string that matches any known DOI pattern
    (bare, DOI-prefixed, doi.org URL, or filename style) and normalize it.
    Returns None when nothing matches."""
    if not text:
        return None
    for pattern in [
        r"10\.\d{4,9}/[-._;()/:A-Z0-9]+",
        r"DOI\s*[:=]\s*10\.\d{4,9}/[-._;()/:A-Z0-9]+",
        r"https?://(?:dx\.)?doi\.org/10\.\d{4,9}/[-._;()/:A-Z0-9]+",
        r"10\.\d{4,9}-[-._;()A-Z0-9]+",          # filenames use - for /
        r"10\.\d{4,9}_[-._;()A-Z0-9]+",          # filenames use _ for / (PaperFetch saves DOIs this way)
        r"10[-_.]\d{4,9}[-_.][-._A-Z0-9]{4,}",   # 10_1109_<suffix> reference-manager filenames
    ]:
        match = re.search(pattern, str(text), flags=re.IGNORECASE)
        if match:
            return clean_doi(match.group(0))
    return None

def extract_record_doi(record):
    """Pull a DOI out of a record that is either a dict (checks the common
    DOI-ish keys, else every value) or a plain string (regex scan)."""
    if isinstance(record, dict):
        for key in ["doi", "DOI", "Doi", "ID", "identifier", "Identifiers"]:
            if key in record:
                doi = clean_doi(record.get(key))
                if doi:
                    return doi
        for value in record.values():
            doi = find_doi_from_text(str(value))
            if doi:
                return doi
        return None
    return find_doi_from_text(str(record))


__all__ = ['CAPTCHA_PATTERNS', 'CHALLENGE_ACTIVE_PATTERNS', 'clean_doi', 'detect_captcha', 'extract_record_doi', 'find_doi_from_text', 'is_active_challenge', 'looks_binary']