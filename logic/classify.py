"""Categorical classification for the library (venue, article type, keywords).

Qt-free. Every classifier returns the same result dict shape as
``logic.cluster.cluster_texts`` so the Topics diagram, cluster list and paper
table can render any grouping mode:

    labels      list[int]             group id per input row
    k           int                   number of groups
    top_terms   dict[int, list[str]]  representative terms (or matched keywords)
    coords      list[[x, y]]          deterministic 2-D layout for the diagram
    terms       list[str]             always [] for categorical modes
    names       dict[int, str]        human group names (preferred by the UI)
    mode        str                   classifier id
    title       str                   diagram title
    description str                   one-line summary

The classifier falls back to heuristics on the stored journal/title/DOI when a
paper has no CrossRef ``work_type`` (older catalog rows).
"""

import html
import math
import random
import re

from collections import Counter


VENUE_TYPES = ["Journal", "Conference", "Book", "Preprint", "Thesis", "Report", "Other"]
ARTICLE_TYPES = ["Review", "Research", "Theory", "Application", "Other"]

# CrossRef work types -> our venue buckets.
_WORK_TYPE_MAP = {
    "journal-article": "Journal",
    "journal": "Journal",
    "journal-issue": "Journal",
    "journal-volume": "Journal",
    "proceedings-article": "Conference",
    "proceedings": "Conference",
    "conference-paper": "Conference",
    "book": "Book",
    "monograph": "Book",
    "edited-book": "Book",
    "book-chapter": "Book",
    "book-part": "Book",
    "book-section": "Book",
    "reference-book": "Book",
    "reference-entry": "Book",
    "posted-content": "Preprint",
    "preprint": "Preprint",
    "dissertation": "Thesis",
    "thesis": "Thesis",
    "report": "Report",
    "report-series": "Report",
}

_CONFERENCE_RE = re.compile(
    r"\b(conference|proceedings|congress|symposium|workshop|colloquium|"
    r"annual meeting|meeting on|summit)\b", re.IGNORECASE)
_JOURNAL_RE = re.compile(
    r"\b(journal|transactions|letters|acta|annals|bulletin|archives|magazine|"
    r"review|reviews|advances|progress|science|nature)\b", re.IGNORECASE)
_PREPRINT_RE = re.compile(
    r"\b(preprint|arxiv|biorxiv|medrxiv|ssrn|research square|techrxiv)\b",
    re.IGNORECASE)

_REVIEW_TITLE_RE = re.compile(
    r"\b(review|survey|overview|state[\s-]+of[\s-]+the[\s-]+art|systematic|"
    r"meta[\s-]+analys\w*|tutorial|comprehensive|advances in|progress in)\b",
    re.IGNORECASE)
_REVIEW_ABSTRACT_RE = re.compile(
    r"\b(this (paper|article|work|study) (reviews|surveys)|"
    r"we (review|survey)|literature review|systematic review)\b", re.IGNORECASE)
_THEORY_TITLE_RE = re.compile(
    r"\b(theory|theoretical|mathematical model|mathematical framework|"
    r"kinematic model|dynamic model|dynamics|stability analysis|"
    r"proof|formulation|modeling|modelling)\b", re.IGNORECASE)
_APPLICATION_TITLE_RE = re.compile(
    r"\b(application|applied|case study|field test|field trial|"
    r"experimental validation|implementation|prototype|real[\s-]+world|"
    r"in practice|deploy\w*)\b", re.IGNORECASE)


def _clean(text):
    """Collapse whitespace and coerce to a stripped string."""
    return re.sub(r"\s+", " ", str(text or "")).strip()


def _row_text(row, *fields):
    """Join the given non-empty row fields into one searchable string."""
    return " ".join(_clean(row.get(f)) for f in fields if _clean(row.get(f)))


def classify_venue(row):
    """Return the venue bucket for one paper.

    Uses CrossRef's authoritative ``work_type`` when present, otherwise falls
    back to keywords in the journal/title and a few well-known DOI prefixes.
    """
    work_type = _clean(row.get("work_type")).lower()
    if work_type in _WORK_TYPE_MAP:
        return _WORK_TYPE_MAP[work_type]

    journal = _clean(row.get("journal"))
    title = _clean(row.get("title"))
    doi = _clean(row.get("doi")).lower()
    hay = f"{journal} {title}".lower()

    # A few named journals contain "proceedings" but are not conferences.
    if "proceedings of the institution of mechanical engineers" in hay:
        return "Journal"
    if "ieee access" in hay:
        return "Journal"

    if re.search(r"\b(thesis|dissertation)\b", hay):
        return "Thesis"
    if _PREPRINT_RE.search(hay) or doi.startswith(
            ("10.48550/", "10.1101/", "10.2139/")):
        return "Preprint"
    if _CONFERENCE_RE.search(hay):
        return "Conference"
    if "lecture notes" in hay or "advances in intelligent systems and computing" in hay:
        return "Conference"
    if _JOURNAL_RE.search(hay):
        return "Journal"
    if journal:
        return "Journal"
    return "Other"


def classify_article(row):
    """Return the article bucket (Review / Research / Theory / Application).

    Reviews are detected from the title (or an explicit abstract phrase); theory
    and application need a title signal so ordinary empirical papers stay in the
    default **Research** bucket.
    """
    title = _clean(row.get("title"))
    abstract = _clean(row.get("abstract"))
    keywords = _clean(row.get("keywords"))
    if not title and not abstract and not keywords:
        return "Other"
    head = f"{title} {keywords}"
    if _REVIEW_TITLE_RE.search(head) or _REVIEW_ABSTRACT_RE.search(abstract):
        return "Review"
    if _THEORY_TITLE_RE.search(title):
        return "Theory"
    if _APPLICATION_TITLE_RE.search(title):
        return "Application"
    return "Research"


def _layout(labels, k, seed=42, spacing=2.4):
    """Deterministic 2-D layout: groups sit on a centred grid, papers form a
    soft cloud around each group's centre (looks like a categorical map)."""
    if not labels or k <= 0:
        return []
    cols = max(1, int(math.ceil(math.sqrt(k))))
    row_count = int(math.ceil(k / max(1, cols)))
    centres = []
    for cid in range(k):
        row = cid // cols
        col = cid % cols
        in_row = min(cols, k - row * cols)
        x = (col - (in_row - 1) / 2.0) * spacing
        y = -(row - (row_count - 1) / 2.0) * spacing
        centres.append((x, y))
    rng = random.Random(seed)
    coords = []
    for lab in labels:
        cx, cy = centres[lab]
        dx = max(-0.95, min(0.95, rng.gauss(0, 0.32)))
        dy = max(-0.95, min(0.95, rng.gauss(0, 0.32)))
        coords.append([cx + dx, cy + dy])
    return coords


def _build_result(labels, names, mode, title, description, top_terms=None):
    """Assemble the shared result dict from compact labels + a names mapping."""
    names = {int(cid): str(name) for cid, name in (names or {}).items()}
    k = len(names)
    top_terms = top_terms or {}
    return {
        "labels": [int(x) for x in labels],
        "k": int(k),
        "top_terms": {int(cid): list(top_terms.get(cid) or []) for cid in range(k)},
        "coords": _layout(labels, k),
        "terms": [],
        "names": names,
        "mode": mode,
        "title": title,
        "description": description,
    }


def _group_by_key(keys, display_names, order, mode, title, description,
                  top_terms=None):
    """Group rows given one string key per row, keeping only present groups.

    *order* fixes the group order when provided (e.g. Journal before
    Conference); otherwise groups sort by descending size, then name.
    """
    keys = list(keys)
    counts = Counter(keys)
    if order:
        ordered = [k for k in order if k in counts]
        ordered += [k for k in counts if k not in ordered]
    else:
        ordered = sorted(counts, key=lambda k: (-counts[k], str(display_names[k]).lower()))
    index = {key: cid for cid, key in enumerate(ordered)}
    labels = [index[key] for key in keys]
    names = {cid: display_names[key] for key, cid in index.items()}
    return _build_result(labels, names, mode, title, description, top_terms)


def classify_by_venue_type(rows):
    """Group papers by venue type: Journal / Conference / Book / Preprint…"""
    rows = list(rows or [])
    keys = [classify_venue(r) for r in rows]
    display = {k: k for k in VENUE_TYPES}
    return _group_by_key(
        keys, display, VENUE_TYPES, "venue_type",
        "Venue type — journal vs conference",
        "journal / conference / book / preprint / thesis",
        top_terms={i: [] for i in range(len(VENUE_TYPES))})


def classify_by_article_type(rows):
    """Group papers by article type: Review / Research / Theory / Application."""
    rows = list(rows or [])
    keys = [classify_article(r) for r in rows]
    display = {k: k for k in ARTICLE_TYPES}
    return _group_by_key(
        keys, display, ARTICLE_TYPES, "article_type",
        "Article type — review vs research",
        "review / research / theory / application",
        top_terms={i: [] for i in range(len(ARTICLE_TYPES))})


def _venue_name(row):
    """Exact venue label for a paper (falls back to 'Unknown venue')."""
    name = html.unescape(_clean(row.get("journal")))
    return re.sub(r"\s+", " ", name).strip() or "Unknown venue"


def classify_by_venue(rows, max_groups=15):
    """Group papers by their exact venue/container title.

    Only the *max_groups* most common venues get their own group; the long tail
    of one-off venues is folded into a single **Other venues** group so the map
    and labels stay readable.
    """
    rows = list(rows or [])
    display = {}
    keys = []
    for r in rows:
        name = _venue_name(r)
        key = name.casefold()
        display.setdefault(key, name)
        keys.append(key)
    counts = Counter(keys)
    ranked = sorted(counts, key=lambda k: (-counts[k], display[k].lower()))
    keep = ranked[:max(1, int(max_groups))]
    keep_set = set(keep)
    if len(ranked) > len(keep):
        display["__other_venues__"] = "Other venues"
        keys = [k if k in keep_set else "__other_venues__" for k in keys]
        order = keep + ["__other_venues__"]
        description = "top %d venues + other venues" % len(keep)
    else:
        order = keep
        description = "one group per venue, largest first"
    return _group_by_key(
        keys, display, order, "venue",
        "Venues — exact journal / proceedings", description)


def parse_keyword_clusters(spec):
    """Parse a keyword spec into ``[(cluster_name, [keyword, ...]), ...]``.

    Each non-empty line defines one cluster: ``Name: kw1, kw2; kw3`` (``=`` is
    accepted instead of ``:``). Blank lines and lines starting with ``#`` are
    ignored. Duplicate keywords are dropped; names default to *Cluster N*.
    """
    clusters = []
    seen = {}
    for raw in str(spec or "").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if ":" in line:
            name, rest = line.split(":", 1)
        elif "=" in line:
            name, rest = line.split("=", 1)
        else:
            name, rest = "", line
        name = _clean(name) or f"Cluster {len(clusters) + 1}"
        keywords = []
        for token in re.split(r"[,;]+", rest):
            kw = _clean(token)
            if kw and kw.lower() not in {k.lower() for k in keywords}:
                keywords.append(kw)
        if not keywords:
            continue
        key = name.casefold()
        if key in seen:
            existing = clusters[seen[key]][1]
            for kw in keywords:
                if kw.lower() not in {k.lower() for k in existing}:
                    existing.append(kw)
        else:
            seen[key] = len(clusters)
            clusters.append((name, keywords))
    return clusters


def _keyword_pattern(keyword):
    """Word-ish regex for a keyword, tolerant of spaces/hyphens and plurals."""
    parts = [re.escape(p) for p in re.split(r"[\s\-]+", keyword) if p]
    body = r"[\s\-]+".join(parts)
    return re.compile(r"(?<![a-z0-9])" + body + r"(?:s|es|ing|ed)?(?![a-z0-9])",
                      re.IGNORECASE)


def classify_by_keywords(rows, spec):
    """Assign each paper to the best matching user-defined keyword cluster.

    Matching uses the title, then abstract/keywords/journal. Title hits count
    more, and rarer keywords weigh more (inverse document frequency) so broad
    terms do not swallow specific clusters. Papers matching nothing land in
    *Unclassified*; clusters matching no paper are omitted. Returns None when
    the spec has no usable clusters.
    """
    rows = list(rows or [])
    clusters = parse_keyword_clusters(spec)
    if not clusters:
        return None

    # Merge same-named clusters while keeping the first-seen order.
    names, merged = [], []
    name_index = {}
    for name, keywords in clusters:
        key = name.casefold()
        if key not in name_index:
            name_index[key] = len(names)
            names.append(name)
            merged.append([])
        bucket = merged[name_index[key]]
        for kw in keywords:
            if kw.lower() not in {k.lower() for k in bucket}:
                bucket.append(kw)

    patterns = []
    docs = []
    for row in rows:
        docs.append((_clean(row.get("title")).lower(),
                     _row_text(row, "abstract", "keywords", "journal").lower()))

    # Weight each keyword by rarity: broad terms ("gait", "quadruped") should
    # not swallow clusters whose terms ("mpc", "kalman", "slam") are more
    # distinctive for this particular library.
    total = max(1, len(docs))
    for kws in merged:
        weighted = []
        for kw in kws:
            pat = _keyword_pattern(kw)
            df = sum(1 for title, rest in docs
                     if (title and pat.search(title)) or (rest and pat.search(rest)))
            idf = math.log((total + 1.0) / (df + 1.0)) + 0.15
            weighted.append((pat, max(0.15, idf)))
        patterns.append(weighted)

    raw_labels = []
    for title, rest in docs:
        best_cid, best_score = -1, 0.0
        for cid, kws in enumerate(patterns):
            score = 0.0
            for pat, weight in kws:
                if title and pat.search(title):
                    score += 1.6 * weight
                elif rest and pat.search(rest):
                    score += 1.0 * weight
            if score > best_score:
                best_cid, best_score = cid, score
        raw_labels.append(best_cid)

    used = sorted({cid for cid in raw_labels if cid >= 0})
    compact = {old: new for new, old in enumerate(used)}
    result_names = {compact[old]: names[old] for old in used}
    top_terms = {compact[old]: merged[old][:8] for old in used}
    has_unclassified = any(cid < 0 for cid in raw_labels)
    if has_unclassified:
        unclassified = len(result_names)
        result_names[unclassified] = "Unclassified"
        top_terms[unclassified] = []
        labels = [compact[cid] if cid >= 0 else unclassified for cid in raw_labels]
    else:
        labels = [compact[cid] for cid in raw_labels]

    return _build_result(
        labels, result_names, "keywords", "Custom keyword clusters",
        ("no keywords matched — all papers unclassified" if not used else
         f"{len(used)} matched keyword cluster{'s' if len(used) != 1 else ''}"),
        top_terms)


__all__ = [
    'ARTICLE_TYPES', 'VENUE_TYPES', 'classify_article', 'classify_by_article_type',
    'classify_by_keywords', 'classify_by_venue', 'classify_by_venue_type',
    'classify_venue', 'parse_keyword_clusters',
]
