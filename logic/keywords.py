"""Deep keyword analysis for papers.

Reads the first page of each PDF (plus its metadata) and combines it with the
stored title/abstract to rank candidate keyword phrases.  Author-provided
keywords (PDF metadata ``/Keywords`` and ``Keywords``/``Index Terms`` sections)
are treated as the most reliable source, then ranked phrases fill the rest.

The module has no hard third-party dependency: PyMuPDF is optional and used
only when available.  All language processing is standard library code.
"""
from __future__ import annotations

import math
import os
import re
from collections import Counter
from typing import Callable, Iterable, Optional

try:  # PyMuPDF, already used by logic/pdf.py
    import fitz  # type: ignore
    HAVE_FITZ = True
except Exception:  # pragma: no cover - optional dependency
    fitz = None
    HAVE_FITZ = False

try:  # Reuse sklearn's list when present; fall back to the extras below.
    from sklearn.feature_extraction.text import ENGLISH_STOP_WORDS as _SK_STOP
except Exception:  # pragma: no cover
    _SK_STOP = set()


# ---------------------------------------------------------------------------
# Word lists
# ---------------------------------------------------------------------------

_STOPWORDS = set(_SK_STOP) | set("""
a an and are as at be been being by can could did do does doing for from had has
have having he her here hers him his how i if in into is it its itself let may me
might more most must my no nor not of on once only or other ought our ours own
same shall she should so some such than that the their theirs them then there
these they this those through to too under until up very was we were what when
where which while who whom why will with would you your yours
also using used use uses based paper papers study studies work works result
results show shows showed shown propose proposes proposed present presents
presented approach approaches method methods model models system systems new
novel et al fig figure figures table tables first second third finally however
therefore thus moreover furthermore main different various high low large small
little great good better best important significant considerable many much
several recently usually often generally well easily efficiently properly
adequately during before after above below over onto per via etc within without
across among between because while whereas although though both each either
neither another same such able available possible possible different similar
""".split())

# Only these words may appear inside a multi-word phrase.
_CONNECTORS = {"of"}

# Boilerplate / affiliation / publisher markers.  A candidate containing one is
# discarded; a page line containing one is dropped before phrase mining.
_NOISE = (
    "university", "universit", "department", "dept.", "school", "institute",
    "institut", "laboratory", "college", "faculty", "academy", "e-mail",
    "email", "http", "www.", "doi", "copyright", "springer", "elsevier",
    "proceedings", "conference", "symposium", "workshop", "vol.", "pp.",
    "isbn", "issn", "received", "accepted", "published", "publication",
    "abstract", "keywords", "key words", "index terms", "introduction",
    "figure", "table", "equation", "references", "acknowledg", "javascript",
    "browser", "enable", "cookie", "license", "creative commons", "posted date",
    "read full license", "corresponding author", "author manuscript", "preprint",
)

# Too generic to stand alone as a keyword; allowed inside a longer phrase.
_GENERIC = set("""
gait robot robots quadruped quadrupeds control controls controller planning
analysis analyses simulation simulations design designs performance system
systems model models method methods approach approaches study studies paper
work result results experiment experiments experimental data based using used
uses new novel dynamic dynamics kinematic kinematics locomotion motion movement
walking walk trot trotting swing stance leg legs foot feet body machine mechanism
mechanisms implementation implementations generation generation development
research technique techniques application applications problem problems process
processes feature features value values type types case cases time times number
numbers level levels way ways part parts area areas field fields scenario
simple successful added scheduled dynamical constructed aiming conducted capable
relative driving mean pace instinctive order condition achievement previous
average overall reasonable automatically approximately relatively potentially
practical typical usual common general specific actual real true false
""".split())

# Weak words cannot begin or end a keyword phrase (they produce fragments such
# as "term of controlling" or "robot capable").
_WEAK_EDGE = set("""
simple successful added scheduled dynamical constructed aiming conducted capable
relative driving mean term terms step steps number numbers type types case cases
way ways part parts kind kinds sort sorts lot lots bit bits set sets used using
fundamental wide called increasing decreasing based driven previous
""".split())

_ING_ALLOW = {
    "learning", "climbing", "walking", "planning", "trotting", "sensing",
    "mapping", "reasoning", "grasping", "swimming", "flying", "sprinting",
    "hopping", "running", "jumping", "landing", "scheduling", "manufacturing",
    "steering", "crossing", "switching", "crawling", "galloping", "turning",
}

_ED_ALLOW = {
    "legged", "wheeled", "actuated", "underactuated", "articulated", "winged",
    "layered", "four-legged", "two-legged", "six-legged", "multi-legged",
    "quadruped", "biped", "multiped", "embedded", "multifingered",
}

_COUNTRIES = set("""
china usa u.s.a. united states america uk united kingdom england scotland wales
japan germany france italy spain canada australia india korea south korea
singapore netherlands switzerland sweden belgium austria brazil russia taiwan
hong kong poland portugal norway denmark finland ireland greece turkey israel
iran egypt mexico argentina chile
""".split())

_AFFIL_MARKERS = (
    "university", "universit", "department", "dept.", "school", "institute",
    "institut", "laboratory", "college", "faculty", "academy", "e-mail",
    "email", "http", "www.", "corresponding author",
)

# Verb forms make poor keyword phrases.
_VERBS = set("""
show shows showed shown propose proposes proposed present presents presented
study studies studied analyze analyses analyzed develop develops developed
introduce introduces introduced demonstrate demonstrates demonstrated obtain
obtains obtained improve improves improved increase increases increased reduce
reduces reduced carry carries carried provide provides provided consider
considers considered require requires required allow allows allowed enable
enables enabled achieve achieves achieved compare compares compared investigate
investigates investigated design designs designed apply applies applied generate
generates generated ensure ensures ensured verify verifies verified validate
validates validated discuss discusses discussed describe describes described
explain explains explained find finds found make makes made take takes took taken
give gives gave given get gets got see sees seen become becomes became remain
remains remained include includes included involve involves involved aim aims
aimed gain gains gained depend depends depending help helps helped report
reports reported call calls called increase increases increased increasing
decrease decreases decreased decreasing controlling
indicate indicates indicated indicating maintain maintains maintained maintaining
apply applies applied applying move moves moved moving alter alters altered
altering choose chooses chose chosen keep keeps kept
keeping allow allows allowed allowing facilitate facilitates facilitated
facilitating achieve achieves achieved achieving optimize optimizes optimized
optimizing offer offers offered offering proceed proceeds proceeded proceeding
reveal reveals revealed revealing calculate calculates calculated calculating
prove proves proved proven proving build builds built building
introduce introducing parameterize parameterizes parameterized
concentrate concentrates concentrated
""".split())

_MIN_PHRASE_LEN = 4
_MAX_PHRASE_WORDS = 3
_MAX_EXPLICIT_WORDS = 6
_DEFAULT_MAX_KEYWORDS = 15


# ---------------------------------------------------------------------------
# Text helpers
# ---------------------------------------------------------------------------

def _normalize_text(text: str) -> str:
    """Fix ligatures/dashes, join hyphenated line breaks, collapse whitespace."""
    s = str(text or "")
    s = (s.replace("\ufb00", "ff").replace("\ufb01", "fi")
          .replace("\ufb02", "fl").replace("\ufb03", "ffi")
          .replace("\ufb04", "ffl").replace("\ufb05", "ft")
          .replace("\ufb06", "st").replace("\u2013", "-")
          .replace("\u2014", "-").replace("\u00ad", ""))
    s = re.sub(r"-\s*\n\s*", "", s)  # de-hyphenate across line breaks
    return re.sub(r"\s+", " ", s).strip()


def _words(text: str) -> list[str]:
    """Return word tokens (letters and digits, hyphens, apostrophes)."""
    return re.findall(r"[A-Za-z][A-Za-z0-9\-']*", str(text or ""))


def _canon_word(word: str) -> str:
    """Very small singularisation used for dedupe keys."""
    w = word.lower().strip("'-")
    if not w:
        return ""
    if w in {"series", "species"}:
        return w
    if len(w) > 5 and w.endswith("ies"):
        return w[:-3] + "y"
    if len(w) > 4 and (w.endswith("sses") or
                       (w.endswith("es") and w[:-2].endswith(("ch", "sh", "x", "z")))):
        return w[:-2]
    if len(w) > 4 and w.endswith("s") and not w.endswith(("ss", "us", "is", "as")):
        return w[:-1]
    return w


def _phrase_key(phrase: str) -> str:
    """Canonical, case-insensitive key for a phrase."""
    return " ".join(key for key in
                    (_canon_word(w) for w in str(phrase or "").split()) if key)


def _split_keywords(text: str) -> list[str]:
    """Split an existing keyword string on semicolons/commas/newlines."""
    out: list[str] = []
    for part in re.split(r"[;,\n]+", str(text or "")):
        p = _normalize_text(part).strip(" .;:-")
        if p:
            out.append(p)
    return out


def _is_noise(text: str) -> bool:
    low = str(text or "").lower()
    return any(marker in low for marker in _NOISE)


def _single_weak(word: str) -> bool:
    """Whether a one-word candidate is too generic / malformed to keep."""
    w = str(word or "").lower()
    if not w:
        return True
    if len(w) > 18:
        return True
    if w in _GENERIC or w in _STOPWORDS or w in _VERBS or w in _COUNTRIES:
        return True
    if re.fullmatch(r"\d{4}", w):
        return True
    if re.search(r"[&#]", w):
        return True
    base = w.rsplit("-", 1)[-1]
    if base.endswith("ing") and base not in _ING_ALLOW:
        return True
    if base.endswith("ed") and base not in _ED_ALLOW:
        return True
    return False


def _looks_like_person(text: str, author_tokens: set[str]) -> bool:
    tokens = [_canon_word(w) for w in _words(text)]
    if not tokens:
        return False
    if author_tokens and set(tokens) <= author_tokens:
        return True
    # "X. Chen", "J. Smith", including Springer's "F. Gao (&)" form.
    if re.fullmatch(r"(?:[A-Z]\.\s*)+[A-Z][a-z\-]+(?:\s*\(&\))?",
                    str(text or "").strip()):
        return True
    return False


def _line_is_author_or_affiliation(line: str, author_tokens: set[str]) -> bool:
    """Whether a line after a Keywords marker is authors/affiliation, not keywords."""
    low = str(line or "").lower()
    if not low.strip():
        return False
    if any(marker in low for marker in _AFFIL_MARKERS):
        return True
    if "@" in line or re.search(r"https?://|www\.", line, re.I):
        return True
    if re.search(r"\(&\)", line) or re.search(r"\b\d{4,6}\b", line):
        return True
    parts = [p.strip() for p in re.split(r"[\x01\u2022\u00b7,;]", line)
             if p.strip()]
    if parts and all(_looks_like_person(p, author_tokens) for p in parts):
        return True
    words = _words(line)
    if len(words) <= 2 and low.strip(" .,") in _COUNTRIES:
        return True
    return False


def _valid_keyword(text: str, author_tokens: set[str],
                   max_words: int = _MAX_EXPLICIT_WORDS) -> bool:
    p = _normalize_text(text).strip(" .;:-")
    if not (2 <= len(p) <= 80):
        return False
    words = _words(p)
    if not words or len(words) > max_words:
        return False
    if "&#" in p or "&amp;" in p:
        return False
    if len(words) == 1:
        w = words[0].lower()
        if w in _STOPWORDS or w in _VERBS:
            return False
        base = w.rsplit("-", 1)[-1]
        if base.endswith("ing") and base not in _ING_ALLOW:
            return False
        if base.endswith("ed") and base not in _ED_ALLOW:
            return False
    if _is_noise(p):
        return False
    if any(ch in p for ch in "@") or re.search(r"\(&\)", p):
        return False
    if re.search(r"https?://|www\.", p, re.I):
        return False
    if re.fullmatch(r"[\d\s.,;:-]+", p):
        return False
    if re.search(r"\b\d{4,6}\b", p):  # years / postal codes
        return False
    if p.lower().strip(" .,") in _COUNTRIES:
        return False
    if re.search(r"(?:^|\s)[A-Z]\.", p):  # initials
        return False
    if p.lower().startswith(("the ", "this ", "these ", "those ", "we ", "in ",
                             "a ", "an ", "it ", "its ", "our ", "their ")):
        return False
    if _looks_like_person(p, author_tokens):
        return False
    return True


# ---------------------------------------------------------------------------
# PDF reading
# ---------------------------------------------------------------------------

def _read_first_page(pdf_path: str) -> tuple[str, dict]:
    """Return ``(first_page_text, metadata)`` for a PDF, or ``("", {})``."""
    if not pdf_path or not os.path.isfile(pdf_path) or not HAVE_FITZ:
        return "", {}
    try:
        doc = fitz.open(pdf_path)
        try:
            meta = dict(doc.metadata or {})
            raw = doc[0].get_text("text") if doc.page_count else ""
            return raw or "", meta
        finally:
            doc.close()
    except Exception:
        return "", {}


def _metadata_keywords(meta: dict, author_tokens: set[str]) -> list[str]:
    """Parse explicit keywords from PDF ``/Keywords`` metadata."""
    raw = str((meta or {}).get("keywords") or "")
    if not raw.strip():
        return []
    out: list[str] = []
    seen: set[str] = set()
    for part in re.split(r"[;,]", raw):
        p = _normalize_text(part).strip(" .;:-")
        if not _valid_keyword(p, author_tokens):
            continue
        key = _phrase_key(p)
        if key and key not in seen:
            seen.add(key)
            out.append(p)
    return out


def _extract_explicit_keywords(raw_page: str, authors: str = "",
                               title: str = "") -> list[str]:
    """Find explicit ``Keywords``/``Index Terms`` sections on the first page.

    Runs on the *raw* page text because the markers are line-anchored; doing
    this after whitespace normalisation loses the line breaks.
    """
    if not raw_page:
        return []
    author_tokens = {_canon_word(w) for w in _words(authors)}
    marker = re.compile(
        r"(?im)(?:^|[\n.;])\s*(?:KEYWORDS|Keywords|Key\s*words|Index\s*Terms|"
        r"INDEX\s*TERMS|KEY\s*WORDS)\b\s*[:.\-\u2013\u2014]?")
    stop = re.compile(
        r"(?i)\b(?:1\.?\s*)?introduction\b|\babstract\b|\bCLC number\b|"
        r"\bdocument code\b|\bcopyright\b|\breceived\b|\baccepted\b|"
        r"\bdoi\s*[:=]|\be-?mail\s*[:=]|\bhttps?://")

    for match in marker.finditer(raw_page):
        tail = raw_page[match.end(): match.end() + 700]
        tail = stop.split(tail, maxsplit=1)[0]
        # Join words split across lines ("mul-\ntiple" → "multiple") before
        # splitting the section into individual keywords.
        tail = re.sub(r"-\s*\n\s*", "", tail)
        tail = tail.strip()
        if not (3 <= len(tail) <= 600):
            continue
        out: list[str] = []
        seen: set[str] = set()
        for line in tail.splitlines():
            line = line.strip()
            if not line:
                continue
            # Keywords come before the author/affiliation block in most
            # layouts, so stop as soon as that block begins.
            if _line_is_author_or_affiliation(line, author_tokens):
                break
            parts = re.split(
                r"[;,\u2022\u00b7\x01\xa0]|\s+and\s+|\s*\u2013\s*|\s*\|\s*",
                line)
            for part in parts:
                p = _normalize_text(part).strip(" .;:-")
                if not _valid_keyword(p, author_tokens):
                    continue
                key = _phrase_key(p)
                if key and key not in seen:
                    seen.add(key)
                    out.append(p)
        if out:
            return out
    return []


def _strip_affiliation(text: str) -> str:
    """Cut an author/affiliation block that got captured after an abstract."""
    s = _normalize_text(text)
    if not s:
        return ""
    marker = re.compile(
        r"(?i)\b(?:department|school|institute|university|college|laboratory|"
        r"faculty|academy|corresponding author)\b|"
        r"\be-?mail\b|[\w.+-]+@[\w.-]+")
    for match in marker.finditer(s):
        if match.start() >= 80:
            return s[:match.start()].strip(" .,;:-")
    return s


def _extract_page_abstract(text: str) -> str:
    """Return the abstract section from an already normalised page text."""
    if not text:
        return ""
    m = re.search(
        r"(?i)\babstract\b\s*[.:\-]?\s*(.{40,3000}?)"
        r"(?=\b(?:1\.?\s*)?introduction\b|\bindex terms\b|\bkey ?words?\b|"
        r"\bkeywords?\b|$)",
        text)
    return _strip_affiliation(m.group(1)) if m else ""


def _clean_page_text(raw_page: str, authors: str = "", title: str = "") -> str:
    """Strip boilerplate lines from the first page before phrase mining."""
    text = _normalize_text(raw_page)
    if not text:
        return ""
    low = text.lower()
    if "javascript is disabled" in low or "enable javascript" in low:
        return ""
    # A references section should never be on page one, but guard anyway.
    if re.search(r"\breferences\b", text, re.I):
        text = re.split(r"\breferences\b", text, maxsplit=1, flags=re.I)[0]

    author_tokens = {_canon_word(w) for w in _words(authors)}
    kept: list[str] = []
    for line in re.split(r"(?<=[.!?])\s+|\n", text):
        line = line.strip()
        if not line:
            continue
        if _is_noise(line):
            continue
        if "@" in line or re.search(r"https?://|www\.", line, re.I):
            continue
        tokens = {_canon_word(w) for w in _words(line)}
        if author_tokens and tokens:
            overlap = len(tokens & author_tokens) / max(1, len(tokens))
            if overlap > 0.5:
                continue
        if re.fullmatch(r"[\d\s.,;:()\-]+", line):
            continue
        kept.append(line)
    return " ".join(kept)


# ---------------------------------------------------------------------------
# Phrase mining / scoring
# ---------------------------------------------------------------------------

def _iter_phrases(text: str, max_words: int = _MAX_PHRASE_WORDS):
    """Yield 1..max_words word phrases from *text*.

    Stopwords are not allowed at phrase boundaries; only ``of`` may appear
    inside a phrase.  Verb forms and overly generic single words are skipped.
    """
    for sentence in re.split(r"[.!?;:()\[\],\n]", str(text or "")):
        words = [w.strip("'-") for w in _words(sentence)]
        words = [w for w in words if w]
        for n in range(max_words, 0, -1):
            for i in range(len(words) - n + 1):
                chunk = words[i:i + n]
                lows = [w.lower() for w in chunk]
                if lows[0] in _STOPWORDS or lows[-1] in _STOPWORDS:
                    continue
                if lows[0] in _WEAK_EDGE or lows[-1] in _WEAK_EDGE:
                    continue
                if any((w in _STOPWORDS and w not in _CONNECTORS)
                       for w in lows[1:-1]):
                    continue
                if any(w in _VERBS for w in lows):
                    continue
                if n == 1:
                    if len(lows[0]) < 3 or _single_weak(lows[0]):
                        continue
                else:
                    if any(len(w) < 2 or len(w) > 18 for w in chunk):
                        continue
                phrase = " ".join(chunk)
                if len(phrase) < _MIN_PHRASE_LEN:
                    continue
                yield phrase


def _add_source(text: str, weight: float, counts: Counter,
                allowed: Optional[set[str]] = None,
                allow_single: bool = True,
                surfaces: Optional[dict[str, str]] = None) -> None:
    """Add phrase scores from one text source into *counts*.

    ``surfaces`` optionally records the first original (cased) spelling for a
    canonical key so results can preserve ``ADAMS`` rather than ``adam``.
    """
    for phrase in _iter_phrases(text):
        key = _phrase_key(phrase)
        if len(key) < _MIN_PHRASE_LEN or any(n in key for n in _NOISE):
            continue
        if allowed is not None and key not in allowed:
            continue
        if surfaces is not None:
            surfaces.setdefault(key, phrase.strip())
        tokens = key.split()
        if len(tokens) == 1:
            if not allow_single or _single_weak(tokens[0]):
                continue
        counts[key] += weight


class CorpusStats:
    """Document frequencies over title/abstract/keywords phrases in a library."""

    def __init__(self, phrase_sets: Optional[Iterable[Iterable[str]]] = None):
        sets = [set(s) for s in (phrase_sets or [])]
        self.n = max(1, len(sets))
        self.df: Counter = Counter()
        for phrases in sets:
            self.df.update(set(phrases))

    def idf(self, key: str) -> float:
        return math.log((self.n + 1.0) / (self.df.get(key, 0) + 1.0)) + 0.25


def _build_corpus(rows: Iterable[dict]) -> CorpusStats:
    """Build IDF statistics from the library's stored metadata."""
    phrase_sets = []
    for row in rows:
        text = " ".join([
            str(row.get("title") or ""),
            str(row.get("abstract") or ""),
            str(row.get("keywords") or ""),
        ])
        phrase_sets.append({_phrase_key(p) for p in _iter_phrases(text)})
    return CorpusStats(phrase_sets)


# ---------------------------------------------------------------------------
# Per-paper analysis
# ---------------------------------------------------------------------------

def analyze_paper_keywords(row: dict, corpus: Optional[CorpusStats] = None,
                           max_k: int = _DEFAULT_MAX_KEYWORDS) -> list[str]:
    """Return a merged, ranked keyword list for one catalog row.

    Order of preference: stored keywords, explicit author keywords (PDF
    metadata and page section), then ranked phrases mined from the title,
    abstract and first page.
    """
    title = str(row.get("title") or "")
    authors = str(row.get("authors") or "")
    stored_abstract = str(row.get("abstract") or "")
    existing_kws = _split_keywords(row.get("keywords") or "")
    author_tokens = {_canon_word(w) for w in _words(authors)}

    pdf_path = str(row.get("file_path_abs") or row.get("file_path") or "")
    raw_page, meta = _read_first_page(pdf_path)
    metadata_kws = _metadata_keywords(meta, author_tokens)
    page_abstract = _extract_page_abstract(_normalize_text(raw_page))
    page_kws = _extract_explicit_keywords(raw_page, authors, title)
    cleaned_page = _clean_page_text(raw_page, authors, title)

    counts: Counter = Counter()
    surfaces: dict[str, str] = {}
    # Author-provided keywords are the strongest signal.
    for kw in existing_kws + metadata_kws + page_kws:
        key = _phrase_key(kw)
        if key:
            counts[key] += 12.0
            surfaces.setdefault(key, kw)
    _add_source(title, 6.0, counts, surfaces=surfaces)
    _add_source(" ".join([_strip_affiliation(stored_abstract), page_abstract]),
                4.0, counts, surfaces=surfaces)

    # First-page body: keep terms that repeat or that already appear in the
    # title/abstract, which filters incidental prose.
    page_counts: Counter = Counter()
    _add_source(cleaned_page[:6000], 1.0, page_counts, allow_single=False,
                surfaces=surfaces)
    for key, freq in page_counts.items():
        if freq >= 2 or key in counts:
            counts[key] += freq

    stats = corpus or CorpusStats([])
    ranked: list[tuple[float, int, str]] = []
    for key, local in counts.items():
        tokens = key.split()
        if len(tokens) > _MAX_EXPLICIT_WORDS:
            continue
        if author_tokens and all(t in author_tokens for t in tokens):
            continue
        if any(n in key for n in _NOISE):
            continue
        if len(tokens) == 1:
            if _single_weak(tokens[0]):
                continue
        length_bonus = 1.0 + 0.18 * min(2, len(tokens) - 1)
        ranked.append((local * stats.idf(key) * length_bonus, local, key))
    ranked.sort(key=lambda item: (item[0], len(item[2])), reverse=True)

    selected: list[str] = []
    seen: set[str] = set()

    def add(value: str) -> None:
        key = _phrase_key(value)
        if not key or key in seen:
            return
        clean = _normalize_text(value).strip(" .;:-")
        if not clean:
            return
        seen.add(key)
        selected.append(clean)

    for kw in existing_kws + metadata_kws + page_kws:
        if len(selected) >= max_k:
            break
        add(kw)

    for _score, _local, key in ranked:
        if len(selected) >= max_k:
            break
        key_tokens = set(key.split())
        if any(key_tokens <= set(_phrase_key(s).split())
               or set(_phrase_key(s).split()) <= key_tokens
               for s in selected):
            continue
        add(surfaces.get(key, key))

    return selected[:max_k]


def analyze_papers(rows: Iterable[dict],
                   progress: Optional[Callable[[int, int, str], None]] = None,
                   stop: Optional[Callable[[], bool]] = None,
                   max_k: int = _DEFAULT_MAX_KEYWORDS) -> dict:
    """Analyze every row and persist its merged keywords.

    Returns a summary dict with counts of analyzed/updated/skipped/failed rows.
    ``stop`` is polled before each paper so a UI worker can cancel cleanly.
    """
    from . import db

    rows = list(rows)
    corpus = _build_corpus(rows)
    total = len(rows)
    summary = {
        "total": total, "analyzed": 0, "updated": 0, "skipped": 0,
        "failed": 0, "with_pdf": 0, "with_keywords": 0, "stopped": False,
    }

    for index, row in enumerate(rows, 1):
        if stop is not None and stop():
            summary["stopped"] = True
            break

        paper_id = row.get("id")
        title = str(row.get("title") or "")
        path = str(row.get("file_path_abs") or row.get("file_path") or "")
        if path and os.path.isfile(path):
            summary["with_pdf"] += 1

        if paper_id is None:
            summary["skipped"] += 1
            if progress:
                progress(index, total, f"Skipped (no id): {title[:60]}")
            continue

        try:
            keywords = analyze_paper_keywords(row, corpus, max_k=max_k)
            text = "; ".join(keywords)
            old = _normalize_text(row.get("keywords") or "")
            db.update_paper_keywords(paper_id, text)
            summary["analyzed"] += 1
            if keywords:
                summary["with_keywords"] += 1
            if text.strip() != old.strip():
                summary["updated"] += 1
        except Exception:
            summary["failed"] += 1

        if progress:
            progress(index, total, title[:70] or f"paper {paper_id}")

    return summary


def merge_keywords(existing: str, new_keywords: Iterable[str],
                   max_k: int = _DEFAULT_MAX_KEYWORDS) -> str:
    """Merge existing keywords with new ones, dedupe, and cap the result."""
    seen: set[str] = set()
    merged: list[str] = []

    def add(value: str) -> None:
        for part in _split_keywords(value):
            key = _phrase_key(part)
            if not key or key in seen:
                continue
            seen.add(key)
            merged.append(part)

    add(existing or "")
    for kw in new_keywords or []:
        add(str(kw))
    return "; ".join(merged[:max_k])


__all__ = [
    "HAVE_FITZ",
    "CorpusStats",
    "analyze_paper_keywords",
    "analyze_papers",
    "merge_keywords",
]
