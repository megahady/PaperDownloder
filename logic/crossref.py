"""CrossRef metadata, Unpaywall OA check, record conversion."""

import json
import re
import time

from urllib.parse import urljoin, quote

try:
    import requests
except Exception:  # pragma: no cover
    requests = None

from .doi import clean_doi
from .config import DEFAULT_UNPAYWALL_EMAIL

HEADERS_BARE = {
    "User-Agent": f"PaperFetch/2.0 (academic reference downloader; mailto:{DEFAULT_UNPAYWALL_EMAIL})",
    "Accept": "application/json",
}

def _polite_get(url, params=None, timeout=20, retries=3):
    """GET JSON politely: share our mailto (CrossRef polite pool) and back off
    on HTTP 429 / transient errors. Returns the Response or None."""
    if requests is None:
        return None
    params = dict(params or {})
    params.setdefault("mailto", DEFAULT_UNPAYWALL_EMAIL)
    delay = 1.5
    for _ in range(max(1, retries)):
        try:
            res = requests.get(url, params=params, headers=HEADERS_BARE, timeout=timeout)
            if res.status_code == 429:
                time.sleep(delay)
                delay = min(delay * 2, 12)
                continue
            return res
        except Exception:
            time.sleep(min(delay, 4))
            delay = min(delay * 2, 12)
    return None

def crossref_resolve_title(title):
    """Resolve a title to CrossRef metadata dict, or None."""
    res = _polite_get(
        "https://api.crossref.org/works",
        params={"query.bibliographic": title, "rows": 3},
    )
    if res is None or res.status_code != 200:
        return None
    try:
        items = res.json().get("message", {}).get("items", [])
        if not items:
            return None
        best = None
        best_score = -1
        for it in items:
            t = it.get("title") or [""]
            t0 = (t[0] if isinstance(t, list) else t) or ""
            score = len(set(t0.lower().split()) & set(str(title).lower().split()))
            if score > best_score:
                best_score = score
                best = it
        return best
    except Exception:
        return None

def crossref_metadata_by_doi(doi):
    """Full CrossRef message dict for a DOI, trying spelling variants of the
    suffix separator (see _doi_spelling_variants) when the exact form 404s.
    Returns None on error or when requests/network is unavailable."""
    if requests is None:
        return None
    try:
        res = _polite_get(f"https://api.crossref.org/works/{quote(doi, safe='/+')}")
        if res is not None and res.status_code == 200:
            m = res.json().get("message", {})
            return m if m else None
    except Exception:
        pass
    # Filename-derived DOIs may have a guessed separator (10_1109_ICHR_2005_1573569):
    # try the most likely spelling corrections before giving up.
    for alt in _doi_spelling_variants(doi):
        try:
            res = _polite_get(f"https://api.crossref.org/works/{quote(alt, safe='/+')}")
            if res is not None and res.status_code == 200:
                m = res.json().get("message", {})
                return m if m else None
        except Exception:
            continue
    return None

def _doi_spelling_variants(doi):
    """Alternate spellings for an (already cleaned) DOI when CrossRef rejects
    the exact form: '_' vs '.' as the internal suffix separator."""
    low = str(doi or "")
    if "/" not in low:
        return []
    head, tail = low.split("/", 1)
    alts = []
    if "_" in tail:
        alts.append(head + "/" + tail.replace("_", "."))
    if "." in tail:
        alts.append(head + "/" + tail.replace(".", "_"))
    return [a for a in dict.fromkeys(alts) if a != low]

def crossref_title_by_doi(doi):
    """Exact paper title for a DOI via CrossRef works lookup, or None."""
    doi = clean_doi(doi)
    if not doi:
        return None
    meta = crossref_metadata_by_doi(doi)
    if not meta:
        return None
    t = meta.get("title") or [""]
    t0 = (t[0] if isinstance(t, list) else t) or ""
    return t0.strip() or None

def metadata_to_record(meta):
    """Convert a CrossRef message dict into our record dict."""
    if not meta:
        return None
    title = meta.get("title") or [""]
    if isinstance(title, list):
        title = title[0] if title else ""
    authors = []
    for a in meta.get("author", []) or []:
        name = " ".join(x for x in [a.get("given"), a.get("family")] if x)
        if name:
            authors.append(name)
    return {
        "doi": meta.get("DOI"),
        "title": title,
        "author": "; ".join(authors),
        "authors": "; ".join(authors),
        "journal": (meta.get("container-title") or [""])[0] if meta.get("container-title") else "",
        "year": str((meta.get("published-print") or meta.get("published-online") or meta.get("created") or {}).get("date-parts", [[""]])[0][0]) if (meta.get("published-print") or meta.get("published-online") or meta.get("created")) else "",
        "publisher_raw": meta.get("publisher", ""),
    }

def _strip_markup(text):
    """Turn JATS/HTML abstract markup into clean plain text."""
    if not text:
        return ""
    text = re.sub(r"<[^>]+>", " ", str(text))
    text = re.sub(r"\s+", " ", text).strip()
    return text

def openalex_abstract_by_doi(doi):
    """Best-effort abstract for a DOI from OpenAlex (rebuilt from its
    inverted index). Returns "" when unavailable."""
    if requests is None:
        return ""
    try:
        res = _polite_get(
            f"https://api.openalex.org/works/https://doi.org/{quote(doi, safe='/')}",
            retries=2,
        )
        if res is None or res.status_code != 200:
            return ""
        inv = res.json().get("abstract_inverted_index") or {}
        if not inv:
            return ""
        positions = []
        for word, idxs in inv.items():
            for i in idxs:
                positions.append((i, word))
        positions.sort()
        return " ".join(w for _, w in positions).strip()
    except Exception:
        return ""

def crossref_record_by_doi(doi, with_abstract=True):
    """Resolve a DOI to a clean metadata record for the library.

    Returns a dict with ``doi/title/authors/year/journal/abstract/keywords`` or
    None when CrossRef cannot resolve it (offline, unknown DOI…). Abstracts come
    from CrossRef's JATS field when present, otherwise OpenAlex.
    """
    doi = clean_doi(doi)
    if not doi:
        return None
    meta = crossref_metadata_by_doi(doi)
    if not meta:
        return None
    rec = metadata_to_record(meta) or {}
    abstract = _strip_markup(meta.get("abstract"))
    if not abstract and with_abstract:
        abstract = openalex_abstract_by_doi(doi)
    subject = meta.get("subject") or []
    if isinstance(subject, (list, tuple)):
        keywords = "; ".join(str(k).strip() for k in subject if str(k).strip())
    else:
        keywords = str(subject).strip()
    return {
        "doi": clean_doi(meta.get("DOI")) or doi,
        "title": (rec.get("title") or "").strip(),
        "authors": (rec.get("authors") or "").strip(),
        "year": (rec.get("year") or "").strip(),
        "journal": (rec.get("journal") or rec.get("publisher_raw") or "").strip(),
        "abstract": abstract,
        "keywords": keywords,
        "work_type": (meta.get("type") or "").strip().lower(),
    }

def check_oa_via_unpaywall(doi, email=None):
    """Ask Unpaywall whether a DOI is open-access.

    Unpaywall returns *all* OA copies in `oa_locations` (publisher + repository
    "green" copies), not just `best_oa_location`. We walk every location so a
    paper whose best copy has no PDF can still be rescued from a repository
    copy, and we surface useful provenance (oa_status, journal_is_oa,
    has_repository_copy) alongside the URL.

    Returns {"is_oa": bool|None, "pdf_url": str|None, "landing_page": str|None,
             "oa_status": str|None, "journal_is_oa": bool|None,
             "has_repository_copy": bool|None} — is_oa is None when the query
    itself failed, so the UI can show "unknown" instead of guessing.
    """
    if requests is None:
        return {"is_oa": None, "pdf_url": None, "landing_page": None,
                "oa_status": None, "journal_is_oa": None, "has_repository_copy": None}
    try:
        res = requests.get(
            f"https://api.unpaywall.org/v2/{doi}",
            params={"email": email or DEFAULT_UNPAYWALL_EMAIL},
            timeout=20,
        )
        if res.status_code != 200:
            return {"is_oa": None, "pdf_url": None, "landing_page": None,
                    "oa_status": None, "journal_is_oa": None, "has_repository_copy": None}
        data = res.json()
        is_oa = bool(data.get("is_oa"))
        url = None
        landing = None
        if is_oa:
            locations = data.get("oa_locations") or []
            # oa_locations lists best first; fall back to best_oa_location for
            # robustness against old API shapes.
            if not locations and data.get("best_oa_location"):
                locations = [data.get("best_oa_location")]
            for k in ("url_for_pdf", "url"):
                if url:
                    break
                for loc in locations:
                    loc = loc or {}
                    if loc.get(k):
                        url = loc[k]
                        break
            # landing page of the first location that has one (best candidate
            # for a human to click through to the full text)
            for loc in locations:
                loc = loc or {}
                if loc.get("url_for_landing_page"):
                    landing = loc["url_for_landing_page"]
                    break
            if not landing:
                landing = url
        return {"is_oa": is_oa, "pdf_url": url, "landing_page": landing,
                "oa_status": data.get("oa_status"),
                "journal_is_oa": data.get("journal_is_oa"),
                "has_repository_copy": data.get("has_repository_copy")}
    except Exception:
        return {"is_oa": None, "pdf_url": None, "landing_page": None,
                "oa_status": None, "journal_is_oa": None, "has_repository_copy": None}


__all__ = ['HEADERS_BARE', '_doi_spelling_variants', 'check_oa_via_unpaywall', 'crossref_metadata_by_doi', 'crossref_record_by_doi', 'crossref_resolve_title', 'crossref_title_by_doi', 'metadata_to_record', 'openalex_abstract_by_doi']