"""Download session + multi-tier download policy orchestration."""

import os
import json
import time
import shutil

from urllib.parse import urljoin, quote

try:
    from bs4 import BeautifulSoup
except Exception:  # pragma: no cover
    BeautifulSoup = None

from .browser import FirefoxEngine, HAVE_SELENIUM
from .http import HTTPClient
from .crossref import crossref_resolve_title, check_oa_via_unpaywall
from .parsers import detect_publisher_from_doi, extract_title_and_authors
from .doi import extract_record_doi, is_active_challenge, looks_binary
from .system import open_url
from .report import safe_name_for
from .scihub import (AttemptLog, DEFAULT_MIRRORS, channel_from_detail,
                     combine_mirrors, discover_mirrors)

_selenium_warned = False  # one-shot selenium-missing warning

SCI_HUB_URL = None

class DownloadSession:
    """State for one bulk run or single lookup."""

    def __init__(self, config):
        """Set up HTTP client, the list of Sci-Hub mirrors, and per-run state
        (log callback, bulk flag, cached Unpaywall OA verdicts)."""
        self.config = config
        self.http = HTTPClient(config)
        self.scihub_domains = combine_mirrors(
            config.get("sci_hub_domains", []) or [], DEFAULT_MIRRORS)
        self.attempts = AttemptLog()
        self._mirrors_discovered = False
        self.counter_log = None  # callable(msg)
        self.is_bulk = False  # bulk runs disable the interactive browser handoff
        self.oa_map = {}

def log_bridge(emit):
    """Wrap a signal emitter (or None) into a safe callable for logging."""
    if emit is None:
        return None
    return lambda msg: emit(msg)

def ensure_scihub_mirrors(session, emit=None):
    """Discover live mirrors once per session and merge them into the list.

    Discovery can only add mirrors; configured and default mirrors are kept.
    Newly discovered mirrors are persisted so the next run starts warm.
    """
    if getattr(session, "_mirrors_discovered", False):
        return session.scihub_domains
    session._mirrors_discovered = True
    if not session.config.get("scihub_discover_mirrors", True):
        return session.scihub_domains
    found = discover_mirrors(session.http, emit=emit)
    if found:
        merged = combine_mirrors(found, session.scihub_domains, DEFAULT_MIRRORS)
        if merged != session.scihub_domains:
            session.scihub_domains = merged
            try:
                session.config["sci_hub_domains"] = merged
                session.config.save()
            except Exception:
                pass
    return session.scihub_domains

def _record_attempt(session, doi, channel, tier, mirror, outcome, started,
                    http_status=0, challenge=False, detail=""):
    """Record one retrieval attempt without ever breaking the download."""
    log = getattr(session, "attempts", None)
    if log is None:
        return
    try:
        log.record(
            doi=doi or "", channel=channel, tier=tier, mirror=mirror or "",
            outcome=outcome, http_status=int(http_status or 0),
            challenge=bool(challenge),
            duration_ms=int((time.monotonic() - started) * 1000),
            detail=detail or "",
        )
    except Exception:
        pass

def resolve_doi_for_record(record):
    """Extract DOI from record; if none, try CrossRef title lookup."""
    doi = extract_record_doi(record)
    if doi:
        return doi, None
    if isinstance(record, dict):
        title = record.get("title") or record.get("TI") or record.get("T1") or record.get("Title")
        if title:
            meta = crossref_resolve_title(str(title))
            if meta and meta.get("DOI"):
                return meta["DOI"], meta
    return None, None

def classify_batch(session, records, emit=None, on_classified=None):
    """Pre-classify DOIs as OA / not OA via Unpaywall (one request per unique DOI).

    Populates session.oa_map so download_paper can route each paper: OA papers
    go through the OA download experiments, non-OA papers go straight to
    Sci-Hub without wasting Unpaywall/aggregator lookups.
    If on_classified(doi, verdict) is given it is called as soon as each DOI's
    verdict arrives (verdict True/False, or None on lookup failure) so callers
    can update the UI live.
    Returns dict doi -> True/False (only successfully classified DOIs).
    """
    emit = emit or (lambda m: None)
    if not session.config.get("check_unpaywall_first", True):
        emit("[i] Unpaywall disabled — skipping OA classification.")
        return {}
    seen = []
    seen_set = set()
    for rec in records:
        doi = extract_record_doi(rec)
        if doi and doi not in seen_set:
            seen_set.add(doi)
            seen.append(doi)
    if not seen:
        emit("[i] No DOIs to classify (records lack DOI fields).")
        return {}
    emit(f"[i] Classifying {len(seen)} unique DOI(s) via Unpaywall ...")
    result = {}
    for n, doi in enumerate(seen, 1):
        oa = check_oa_via_unpaywall(doi, session.config.get("unpaywall_email"))
        if oa.get("is_oa") is not None:
            session.oa_map[doi] = oa["is_oa"]
            result[doi] = oa["is_oa"]
            tag = "OA" if oa["is_oa"] else "not OA"
        else:
            tag = "unknown"
        if on_classified:
            on_classified(doi, oa.get("is_oa"))
        emit(f"  [{n}/{len(seen)}] {doi}: {tag}")
    oa_n = sum(1 for v in result.values() if v)
    emit(f"[i] Classification done: {oa_n} OA, {len(result) - oa_n} not OA, "
         f"{len(seen) - len(result)} unknown. Non-OA papers go to Sci-Hub; "
         f"OA papers go through the OA download experiments.")
    return result

def try_publisher_oa(session, doi, emit=None, skip_unpaywall=False):
    """Publisher OA via Unpaywall + DOI page. Returns dict(pdf_url, captcha)."""
    cfg = session.config
    if cfg.get("check_unpaywall_first", True) and not skip_unpaywall:
        emit("[i] Checking Unpaywall for OA ...")
        oa = check_oa_via_unpaywall(doi, cfg.get("unpaywall_email"))
        if oa.get("pdf_url"):
            emit(f"[+] Unpaywall OA: {oa['pdf_url']}")
            return {"pdf_url": oa["pdf_url"], "captcha": False, "is_oa": oa.get("is_oa")}
    delay = cfg.delay()
    emit(f"[i] Publisher page check in ~{delay:.1f}s ...")
    time.sleep(delay)
    publisher = detect_publisher_from_doi(doi)
    if "sciencedirect" in publisher.lower() or "elsevier" in publisher.lower():
        emit("[i] Skipping direct ScienceDirect page (known CAPTCHA).")
        return {"pdf_url": None, "captcha": False}
    try:
        res = session.http.get(f"https://doi.org/{doi}")
        if res is None:
            return {"pdf_url": None, "captcha": False}
        if is_active_challenge(res.text[:8192]):
            emit("[!] CAPTCHA on publisher page.")
            return {"pdf_url": None, "captcha": True}
        final_url = res.url
        if final_url.lower().endswith(".pdf"):
            return {"pdf_url": final_url, "captcha": False}
        if BeautifulSoup:
            soup = BeautifulSoup(res.text, "html.parser")
            for tag in soup.find_all(["a", "link", "iframe", "embed"]):
                src = tag.get("href") or tag.get("src")
                if src and ".pdf" in src.lower():
                    if src.startswith("//"):
                        src = "https:" + src
                    elif src.startswith("/"):
                        src = urljoin(final_url, src)
                    return {"pdf_url": src, "captcha": False}
        return {"pdf_url": None, "captcha": False}
    except Exception:
        return {"pdf_url": None, "captcha": False}

def try_scihub_http(session, doi, emit=None):
    """Try each configured Sci-Hub mirror over plain HTTP.

    Visits every mirror regardless of individual failures; a CAPTCHA on one
    mirror must not block the others. Returns the first PDF found, otherwise
    {"captcha": True} only if at least one mirror visibly challenged us.
    Every per-mirror result is written to ``session.attempts`` for audit.
    """
    if not session.config.get("scihub_enabled", True):
        if emit:
            emit("[i] Sci-Hub channel disabled in settings.")
        return {"pdf_url": None, "captcha": False, "domain": None, "skipped": True}

    any_captcha = False
    domains = ensure_scihub_mirrors(session, emit)
    for domain in domains:
        started = time.monotonic()
        status = 0
        try:
            url = f"{domain}/{doi}"
            emit(f"[i] Sci-Hub HTTP: {domain}")
            delay = session.config.delay()
            time.sleep(delay)
            res = session.http.get(url)
            status = int(getattr(res, "status_code", 0) or 0) if res is not None else 0
            if res is None:
                _record_attempt(session, doi, "scihub_http", "scihub", domain,
                                "no_response", started, status)
                continue
            if looks_binary(res.content[:4096]):
                emit(f"[!] Sci-Hub {domain}: undecodable/blocked response.")
                _record_attempt(session, doi, "scihub_http", "scihub", domain,
                                "blocked", started, status,
                                detail="undecodable/blocked response")
                continue
            text = res.text
            pdf = None
            if BeautifulSoup:
                soup = BeautifulSoup(text, "html.parser")
                iframe = soup.find("iframe")
                if iframe and iframe.get("src"):
                    src = iframe["src"]
                    if src.startswith("//"):
                        src = "https:" + src
                    elif src.startswith("/"):
                        src = domain.rstrip("/") + src
                    pdf = src
                else:
                    for tag in soup.find_all(["embed", "object", "a"]):
                        src = tag.get("src") or tag.get("data") or tag.get("href")
                        if src and (".pdf" in src.lower() or "/pdf" in src.lower()):
                            if src.startswith("//"):
                                src = "https:" + src
                            elif src.startswith("/"):
                                src = domain.rstrip("/") + src
                            pdf = src
                            break
            if pdf:
                emit(f"[+] Sci-Hub PDF link: {pdf}")
                _record_attempt(session, doi, "scihub_http", "scihub", domain,
                                "pdf", started, status, detail=pdf)
                return {"pdf_url": pdf, "captcha": False, "domain": domain}
            if is_active_challenge(text[:8192]):
                emit(f"[!] Sci-Hub {domain} CAPTCHA.")
                any_captcha = True
                _record_attempt(session, doi, "scihub_http", "scihub", domain,
                                "captcha", started, status, challenge=True)
            else:
                emit(f"[!] No PDF on {domain}.")
                _record_attempt(session, doi, "scihub_http", "scihub", domain,
                                "no_pdf", started, status)
        except Exception as e:
            emit(f"[!] Sci-Hub {domain} failed: {e}")
            _record_attempt(session, doi, "scihub_http", "scihub", domain,
                            "error", started, status, detail=str(e))
    return {"pdf_url": None, "captcha": any_captcha, "domain": None}

def try_scihub_browser(session, doi, identity, emit=None):
    """Sci-Hub via a real Firefox session (CAPTCHA escalation).

    Like the HTTP path, tries every mirror and only reports capture if all of
    them challenged us — a single DDoS-Guard mirror must not mask the others.
    Every per-mirror result is written to ``session.attempts`` for audit.
    """
    if not session.config.get("scihub_enabled", True):
        if emit:
            emit("[i] Sci-Hub channel disabled in settings.")
        return {"pdf_url": None, "captcha": False, "domain": None, "skipped": True}

    any_captcha = False
    domains = ensure_scihub_mirrors(session, emit)
    for domain in domains:
        started = time.monotonic()
        try:
            url = f"{domain}/{doi}"
            emit(f"[i] Sci-Hub (Firefox): {url}")
            engine = FirefoxEngine(session.config, identity)
            pdf, captcha, _src = engine.resolve_pdf_url(url)
            if pdf:
                emit(f"[+] Firefox resolved PDF: {pdf}")
                _record_attempt(session, doi, "scihub_browser", "scihub", domain,
                                "pdf", started, detail=pdf)
                return {"pdf_url": pdf, "captcha": False, "domain": domain}
            if captcha:
                emit(f"[!] Firefox: CAPTCHA on {domain}.")
                any_captcha = True
                _record_attempt(session, doi, "scihub_browser", "scihub", domain,
                                "captcha", started, challenge=True)
            else:
                emit(f"[!] Firefox: no PDF on {domain}.")
                _record_attempt(session, doi, "scihub_browser", "scihub", domain,
                                "no_pdf", started)
        except Exception as e:
            emit(f"[!] Firefox Sci-Hub {domain} failed: {e}")
            _record_attempt(session, doi, "scihub_browser", "scihub", domain,
                            "error", started, detail=str(e))
    return {"pdf_url": None, "captcha": any_captcha, "domain": None}

def try_aggregator_oa(session, doi, emit=None):
    """Cheap HTTP fallback for gold-OA PDFs via Semantic Scholar / OpenAlex.

    Unpaywall frequently reports only the DOI link for publisher-hosted OA
    papers; aggregators sometimes record a real downloadable PDF from mirrors,
    and the query is a single small GET.
    """
    import json as _json
    doi_url = f"https://doi.org/{doi}".lower()
    queries = (
        ("Semantic Scholar",
         f"https://api.semanticscholar.org/graph/v1/paper/DOI:{doi}?fields=openAccessPdf,title"),
        ("OpenAlex", f"https://api.openalex.org/works/doi:{doi}"),
    )
    for name, url in queries:
        try:
            emit(f"[i] {name} OA lookup ...")
            res = session.http.get(url, timeout=25)
            if res is None or res.status_code != 200:
                continue
            data = _json.loads(res.text[:400000])
            cand = None
            if name == "Semantic Scholar":
                oa = (data or {}).get("openAccessPdf") or {}
                cand = oa.get("url") or None
            else:
                for loc in (data or {}).get("locations") or []:
                    if loc.get("pdf_url"):
                        cand = loc["pdf_url"]
                        break
            if not cand:
                continue
            cand = cand.strip()
            if cand.lower().startswith(doi_url) or "doi.org/" in cand.lower():
                continue
            return {"pdf_url": cand, "captcha": False, "source": name}
        except Exception:
            continue
    return {"pdf_url": None, "captcha": False}

def try_science_direct_view_pdf(session, doi, emit=None):
    """ScienceDirect OA "View PDF" trick.

    Unpaywall sometimes reports a paper OA yet hands out a dead link (e.g. the
    old cell.com/pdf route). ScienceDirect-hosted OA articles keep working via
    their own "View PDF. Opens in a new window." element, which leads to the real
    pdfft endpoint. We follow it inside Firefox and let the browser save the PDF
    — purely as a fallback when the Unpaywall OA link did not produce a file.
    """
    if not (session.config.get("use_selenium", True) and HAVE_SELENIUM):
        return {"success": False, "captcha": False, "detail": "selenium disabled",
                "file": None, "pdf_url": None}
    article = f"https://doi.org/{doi}"
    identity = session.http.rotator.next()
    dest = safe_name_for(session, doi)
    emit("[i] ScienceDirect: 'View PDF' trick ...")
    engine = FirefoxEngine(session.config, identity)
    ok, detail = engine.oa_pdf_via_browser(article, dest)
    if not ok and session.config.get("selenium_headless", True):
        emit(f"[!] {detail}; retrying visible Firefox …")
        ok, detail = engine.oa_pdf_via_browser(article, dest, headless=False)
    if ok:
        try:
            from os.path import exists, getsize
            if exists(dest) and getsize(dest) > 1024:
                emit(f"[+] ScienceDirect PDF saved: {dest}")
                return {"success": True, "captcha": False, "detail": "via ScienceDirect View PDF (browser)",
                        "file": dest, "pdf_url": article}
        except Exception:
            pass
    return {"success": False, "captcha": False, "detail": detail,
            "file": None, "pdf_url": None}

def try_ieee_pdf(session, doi, emit=None, hint_pdf=None):
    """IEEE OA 'Download PDF' in a real Firefox session.

    Unpaywall marks IEEE articles OA but either hands no PDF URL at all
    (silent dead end after 'trying OA routes instead') or an ielx7 link that
    the HTTP client can't fetch ('not a pdf' HTML interstitial). A real
    browser downloads the file; this follows the ScienceDirect 'View PDF'
    fallback pattern and returns the usual result dict.
    """
    if not (session.config.get("use_selenium", True) and HAVE_SELENIUM):
        return {"success": False, "captcha": False, "detail": "selenium disabled",
                "file": None, "pdf_url": None}
    article = f"https://doi.org/{doi}"
    identity = session.http.rotator.next()
    dest = safe_name_for(session, doi)
    emit("[i] IEEE: 'Download PDF' via Firefox ...")
    engine = FirefoxEngine(session.config, identity)
    ok, detail = engine.ieee_pdf_via_browser(article, dest, hint_pdf=hint_pdf)
    if not ok and session.config.get("selenium_headless", True):
        emit(f"[!] {detail}; retrying visible Firefox …")
        ok, detail = engine.ieee_pdf_via_browser(article, dest, headless=False, hint_pdf=hint_pdf)
    if ok:
        try:
            from os.path import exists, getsize
            if exists(dest) and getsize(dest) > 1024:
                emit(f"[+] IEEE PDF saved: {dest}")
                return {"success": True, "captcha": False, "detail": "via IEEE Download PDF (browser)",
                        "file": dest, "pdf_url": article}
        except Exception:
            pass
    return {"success": False, "captcha": False, "detail": detail,
            "file": None, "pdf_url": None}

def try_oa_browser_pdf(session, doi, emit=None, hint=None, is_ieee=False):
    """Route an OA paper through a real Firefox session.

    Dispatches on the publisher: IEEE Xplore articles use their own
    'Download PDF' control (optionally driven straight at a failed ielx7 URL
    passed as *hint*); every other OA venue falls back to the generic
    open-article-and-follow-the-PDF-link path (also accepts a mirror landing
    page as *hint*, e.g. EPFL infoscience). Common result dict.
    """
    if not (session.config.get("use_selenium", True) and HAVE_SELENIUM):
        return {"success": False, "captcha": False, "detail": "selenium disabled",
                "file": None, "pdf_url": None}
    article = f"https://doi.org/{doi}"
    identity = session.http.rotator.next()
    dest = safe_name_for(session, doi)
    engine = FirefoxEngine(session.config, identity)
    if is_ieee:
        ieee_hint = hint if (hint and "ieeexplore.ieee.org" in hint.lower()) else None
        if hint and not ieee_hint:
            # IEEE-published but the OA copy lives on a mirror (EPFL
            # infoscience, institutional repo...): follow the mirror's PDF link.
            emit("[i] IEEE OA at an external mirror — following it in Firefox ...")
            ok, detail = engine.oa_pdf_via_generic(article, dest, hint=hint)
        else:
            emit("[i] IEEE: 'Download PDF' via Firefox ...")
            ok, detail = engine.ieee_pdf_via_browser(article, dest, hint_pdf=ieee_hint)
    else:
        emit("[i] OA: opening article in Firefox to follow the PDF link ...")
        ok, detail = engine.oa_pdf_via_generic(article, dest, hint=hint)
    if not ok and session.config.get("selenium_headless", True):
        emit(f"[!] {detail}; retrying visible Firefox …")
        engine = FirefoxEngine(session.config, identity)
        if is_ieee:
            ieee_hint = hint if (hint and "ieeexplore.ieee.org" in hint.lower()) else None
            if hint and not ieee_hint:
                ok, detail = engine.oa_pdf_via_generic(article, dest, headless=False, hint=hint)
            else:
                ok, detail = engine.ieee_pdf_via_browser(article, dest, headless=False, hint_pdf=ieee_hint)
        else:
            ok, detail = engine.oa_pdf_via_generic(article, dest, headless=False, hint=hint)
    if ok:
        try:
            from os.path import exists, getsize
            if exists(dest) and getsize(dest) > 1024:
                emit(f"[+] OA PDF saved via Firefox: {dest}")
                return {"success": True, "captcha": False, "detail": "via Firefox OA route (browser)",
                        "file": dest, "pdf_url": article}
        except Exception:
            pass
    return {"success": False, "captcha": False, "detail": detail,
            "file": None, "pdf_url": None}

def try_human_handoff(session, doi, emit=None, handoff_seconds=240):
    """Human-in-the-loop fallback for publisher-hosted OA papers.

    When our automated Firefox cannot get past Cloudflare on the article page,
    a real human session clears instantly. We open the article in the user's
    default browser and ask them to click 'View PDF'; the real-browser PDF
    lands in ~/Downloads (or the configured watch folder) and we adopt the
    fresh file, renaming it to the standard DOI filename. Returns dict with
    'file' when adopted.
    """
    if not session.config.get("human_handoff", True):
        return {"file": None, "detail": "human handoff disabled"}
    article = f"https://doi.org/{doi}"
    folders = []
    for w in (session.config.watch_dir(), os.path.expanduser("~/Downloads")):
        w = os.path.expanduser(w)
        if w and os.path.isdir(w) and w not in folders:
            folders.append(w)
    if not folders:
        return {"file": None, "detail": "no watch folder to monitor"}
    emit("[i] Human handoff: opening the article in your browser …")
    emit("    1) In the article tab, click \"View PDF\"")
    emit("    2) The PDF tab opens; press Cmd/Ctrl+S and confirm save")
    emit(f"    Watching for the new PDF in:\n    {'  '.join(folders)}")
    try:
        open_url(article)
    except Exception as e:
        emit(f"[!] Could not open browser: {e}. Please open {article} yourself.")
        return {"file": None, "detail": "could not open browser"}
    before = {}
    for w in folders:
        try:
            before[w] = set(os.listdir(w))
        except Exception:
            before[w] = set()
    ing = {".crdownload", ".download", ".part", ".tmp", ".partial"}
    deadline = time.monotonic() + handoff_seconds
    while time.monotonic() < deadline:
        time.sleep(1.5)
        for w in folders:
            try:
                now = set(os.listdir(w))
            except Exception:
                continue
            new = [n for n in (now - before.get(w, set()))
                   if n.lower().endswith(".pdf")]
            candidates = []
            for name in sorted(new):
                full = os.path.join(w, name)
                low = name.lower()
                try:
                    if any(low.endswith(sfx) or sfx in low for sfx in ing):
                        continue
                    if os.path.getsize(full) < 1024:
                        continue
                except Exception:
                    continue
                candidates.append(full)
            if candidates:
                # Prefer a name hinting at this paper; else the newest file.
                slug = doi.rsplit("/", 1)[-1].replace("/", "_")
                best = None
                for c in candidates:
                    if slug.lower() in os.path.basename(c).lower():
                        best = c
                        break
                if best is None:
                    best = max(candidates, key=lambda c: os.path.getmtime(c))
                dest = safe_name_for(session, doi)
                try:
                    shutil.move(best, dest)
                    emit(f"[+] Adopted manual download: {os.path.basename(best)} -> {dest}")
                    return {"file": dest, "detail": "via manual browser download"}
                except Exception as e:
                    emit(f"[!] Could not adopt {os.path.basename(best)}: {e}")
            before[w] = now
    emit("[!] No PDF appeared in the browser/watch folders; giving up on manual handoff.")
    return {"file": None, "detail": "no manual PDF appeared"}

def _download_paper(session, record, emit=None):
    """Full policy orchestration for a single paper. Returns a DownloadResult."""
    doi, meta = resolve_doi_for_record(record)
    title, authors = extract_title_and_authors(record)
    publisher = detect_publisher_from_doi(doi) if doi else "Unknown"
    detail = ""
    sources_tried = []
    captcha = False
    status = "failed"
    file_path = None
    open_access = None  # None=unknown, True/False from Unpaywall
    is_ieee = "ieee" in publisher.lower()
    oa_hint = None  # a failed OA link (Unpaywall/aggregator) to retry in a real browser

    if not doi:
        return {
            "title": title, "authors": authors, "doi": None, "publisher": publisher,
            "status": "skipped", "detail": "No DOI found; title resolution failed.",
            "file": None, "captcha": False, "open_access": None,
        }

    emit(f"[i] DOI: {doi}  (publisher: {publisher})")
    global _selenium_warned
    if session.config.get("use_selenium", True) and not HAVE_SELENIUM and not _selenium_warned:
        emit("[!] Selenium is NOT available to this Python — all Firefox routes are "
             "disabled and many OA papers will fail. Fix: run  pip install selenium "
             "with the SAME python that launches this app.")
        _selenium_warned = True

    classified = session.oa_map.get(doi)  # True=OA, False=not OA, None=unknown

    # Tier 1 - Unpaywall OA
    if session.config.get("check_unpaywall_first", True):
        if classified is False:
            emit("[i] Already classified as not OA — skipping Unpaywall check.")
            open_access = False
        else:
            emit("[i] Tier 1: Unpaywall OA ...")
            oa = check_oa_via_unpaywall(doi, session.config.get("unpaywall_email"))
            open_access = oa.get("is_oa")
            ua = oa.get("pdf_url")
            if ua:
                # Unpaywall often reports gold-OA papers whose only "link" is the
                # DOI itself — not a PDF. Don't burn a download on an HTML page.
                if (ua.lower().startswith(f"https://doi.org/{doi}".lower())
                        or ua.lower().startswith(f"http://doi.org/{doi}".lower())
                        or ua.lower().startswith(f"https://www.doi.org/{doi}".lower())):
                    emit("[!] Unpaywall returned only the DOI link (no direct OA PDF).")
                    ua = None
            if ua:
                emit(f"[+] Trying OA link: {ua}")
                dest = safe_name_for(session, doi)
                res = session.http.download(ua, dest)
                if res.get("success"):
                    return {"title": title, "authors": authors, "doi": doi, "publisher": publisher,
                            "status": "downloaded", "detail": "via Unpaywall (HTTP)", "file": dest,
                            "captcha": False, "open_access": open_access}
                if res.get("captcha"):
                    captcha = True
                    emit("[!] OA link triggered CAPTCHA.")
                else:
                    emit(f"[!] OA link download failed: {res.get('detail')}.")
                    oa_hint = ua

    # Tier 1.5 - OA PDF from aggregators (Semantic Scholar / OpenAlex) when
    # Unpaywall only pointed back at the DOI or its link produced nothing.
    # Only meaningful for OA papers.
    agg = {}
    if classified is not False and open_access is not False:
        agg = try_aggregator_oa(session, doi, emit)
    if agg.get("pdf_url"):
        emit(f"[+] Aggregator OA link: {agg['pdf_url']}")
        dest = safe_name_for(session, doi)
        res = session.http.download(agg["pdf_url"], dest)
        if res.get("success"):
            return {"title": title, "authors": authors, "doi": doi, "publisher": publisher,
                    "status": "downloaded", "detail": "via aggregator OA (HTTP)", "file": dest,
                    "captcha": False, "open_access": bool(open_access)}
        if res.get("captcha"):
            captcha = True
            emit("[!] Aggregator OA link triggered CAPTCHA.")
        else:
            emit(f"[!] Aggregator OA link download failed: {res.get('detail')}.")
            oa_hint = agg["pdf_url"]

    # Tier 1.6 - ScienceDirect OA "View PDF" trick.
    # Unpaywall says the paper is OA but its link did not yield a file; for
    # ScienceDirect-hosted articles the page's own "View PDF. Opens in a new
    # window." element still points at the real pdfft endpoint.
    is_sd_publisher = "sciencedirect" in publisher.lower() or "elsevier" in publisher.lower()
    if (open_access is True and is_sd_publisher
            and session.config.get("use_selenium", True) and HAVE_SELENIUM):
        emit("[i] Tier 1.6: ScienceDirect 'View PDF' trick ...")
        try:
            sd = try_science_direct_view_pdf(session, doi, emit)
        except Exception as e:
            emit(f"[!] ScienceDirect View PDF trick failed: {e}")
            sd = {}
        if sd.get("success"):
            return {"title": title, "authors": authors, "doi": doi, "publisher": publisher,
                    "status": "downloaded", "detail": sd.get("detail"),
                    "file": sd.get("file"), "captcha": False, "open_access": True}
        if sd.get("captcha"):
            captcha = True

    # Tier 1.7 - OA PDF via Firefox (any publisher).
    # Unpaywall marks IEEE papers OA yet hands no PDF URL (dead end right after
    # "OA paper — skipping Sci-Hub"), or an ielx7 link the HTTP client cannot
    # fetch (IEEE answers bots with an HTML interstitial). Other OA venues can
    # hide the PDF behind JS too. A real browser downloads the file.
    # The failed Unpaywall/aggregator link is kept as a *hint*; the IEEE route
    # only accepts it when it actually points into ieeexplore.ieee.org.
    browser_hint = oa_hint
    if (open_access is True
            and session.config.get("use_selenium", True) and HAVE_SELENIUM):
        emit("[i] Tier 1.7: OA PDF via Firefox ...")
        try:
            oab = try_oa_browser_pdf(session, doi, emit, hint=browser_hint,
                                     is_ieee=bool(is_ieee))
        except Exception as e:
            emit(f"[!] Firefox OA route failed: {e}")
            oab = {}
        if oab.get("success"):
            return {"title": title, "authors": authors, "doi": doi, "publisher": publisher,
                    "status": "downloaded", "detail": oab.get("detail"),
                    "file": oab.get("file"), "captcha": False, "open_access": True}
        if oab.get("captcha"):
            captcha = True

    # Tier 2 - publisher page
    emit("[i] Tier 2: publisher OA page ...")
    pub = try_publisher_oa(session, doi, emit, skip_unpaywall=True)
    if pub.get("captcha"):
        captcha = True
    if not open_access and pub.get("is_oa") is not None:
        open_access = pub.get("is_oa")
    if pub.get("pdf_url"):
        dest = safe_name_for(session, doi)
        res = session.http.download(pub["pdf_url"], dest)
        if res.get("success"):
            return {"title": title, "authors": authors, "doi": doi, "publisher": publisher,
                    "status": "downloaded", "detail": "via publisher OA (HTTP)", "file": dest,
                    "captcha": False, "open_access": bool(open_access)}

    # Tier 2 - Sci-Hub HTTP  (OA papers skip Sci-Hub and stay on OA routes)
    sh = {}
    oa_last_resort = (classified is True or open_access is True) and session.config.get("scihub_oa_last_resort", True)
    if (classified is True or open_access is True) and not oa_last_resort:
        emit("[i] OA paper — skipping Sci-Hub (trying OA routes instead).")
    elif classified is True or open_access is True:
        emit("[i] OA paper — OA routes first; Sci-Hub kept as ABSOLUTE last resort.")
    else:
        emit("[i] Tier 2: Sci-Hub over HTTP ...")
        sh = try_scihub_http(session, doi, emit)
    if sh.get("captcha"):
        captcha = True
    elif sh.get("pdf_url"):
        dest = safe_name_for(session, doi)
        res = session.http.download(sh["pdf_url"], dest, referer=f"{sh.get('domain')}/{doi}")
        if res.get("success"):
            return {"title": title, "authors": authors, "doi": doi, "publisher": publisher,
                    "status": "downloaded", "detail": "via Sci-Hub (HTTP)", "file": dest,
                    "captcha": False, "open_access": bool(open_access)}
        if res.get("captcha"):
            captcha = True

    # Tier 3 - escalations: if HTTP left us empty-handed (CAPTCHA or no PDF),
    # retry the remaining sources with a real Firefox session.
    http_failed = pub.get("pdf_url") is None and sh.get("pdf_url") is None
    escalate = session.config.get("use_selenium", True) and HAVE_SELENIUM and (captcha or http_failed)
    if escalate:
        identity = session.http.rotator.next()
        emit("[i] Tier 3: escalating to Firefox (Selenium) ...")
        if pub.get("pdf_url"):
            engine = FirefoxEngine(session.config, identity)
            pdf, _c, _src = engine.resolve_pdf_url(pub["pdf_url"])
            if pdf:
                dest = safe_name_for(session, doi)
                res = session.http.download(pdf, dest)
                if res.get("success"):
                    return {"title": title, "authors": authors, "doi": doi, "publisher": publisher,
                            "status": "downloaded", "detail": "via Firefox publisher", "file": dest,
                            "captcha": False, "open_access": bool(open_access)}
        if classified is not True and open_access is not True:
            shb = try_scihub_browser(session, doi, identity, emit)
            if shb.get("pdf_url"):
                dest = safe_name_for(session, doi)
                res = session.http.download(shb["pdf_url"], dest)
                if res.get("success"):
                    return {"title": title, "authors": authors, "doi": doi, "publisher": publisher,
                            "status": "downloaded", "detail": "via Firefox Sci-Hub", "file": dest,
                            "captcha": False, "open_access": bool(open_access)}
            if shb.get("captcha"):
                captcha = True
        else:
            shb = {}

    # OA last resort - every OA route (HTTP + Firefox) gave nothing. OA papers
    # are free anyway, so fall back to Sci-Hub instead of failing silently.
    if (open_access is True and sh.get("pdf_url") is None
            and session.config.get("scihub_oa_last_resort", True)):
        emit("[i] OA routes exhausted — trying Sci-Hub as a last resort ...")
        sh = try_scihub_http(session, doi, emit)
        if sh.get("captcha"):
            captcha = True
        elif sh.get("pdf_url"):
            dest = safe_name_for(session, doi)
            res = session.http.download(sh["pdf_url"], dest, referer=f"{sh.get('domain')}/{doi}")
            if res.get("success"):
                return {"title": title, "authors": authors, "doi": doi, "publisher": publisher,
                        "status": "downloaded", "detail": "via Sci-Hub (OA last resort)",
                        "file": dest, "captcha": False, "open_access": True}
            if res.get("captcha"):
                captcha = True
        if escalate and sh.get("pdf_url") is None:
            try:
                shb = try_scihub_browser(session, doi, session.http.rotator.next(), emit)
            except Exception as e:
                emit(f"[!] Sci-Hub browser fallback failed: {e}")
                shb = {}
            if shb.get("pdf_url"):
                dest = safe_name_for(session, doi)
                res = session.http.download(shb["pdf_url"], dest)
                if res.get("success"):
                    return {"title": title, "authors": authors, "doi": doi, "publisher": publisher,
                            "status": "downloaded", "detail": "via Firefox Sci-Hub (OA last resort)",
                            "file": dest, "captcha": False, "open_access": True}
            if shb.get("captcha"):
                captcha = True

    # Human handoff - last resort for OA papers that automation could not
    # fetch (Cloudflare walls, bot-blocked endpoints, missing from Sci-Hub).
    # The user's real browser clears those walls instantly.
    if open_access is True and not getattr(session, "is_bulk", False):
        try:
            hh = try_human_handoff(session, doi, emit)
        except Exception as e:
            emit(f"[!] Human handoff failed: {e}")
            hh = {}
        if hh.get("file"):
            return {"title": title, "authors": authors, "doi": doi, "publisher": publisher,
                    "status": "downloaded", "detail": hh.get("detail"),
                    "file": hh.get("file"), "captcha": False, "open_access": True}

    status = "captcha" if captcha else "failed"
    return {"title": title, "authors": authors, "doi": doi, "publisher": publisher,
            "status": status,
            "detail": "Blocked by CAPTCHA (manual download required)." if captcha
                      else "No public PDF found.",
            "file": None, "captcha": captcha, "open_access": open_access}


def download_paper(session, record, emit=None):
    """Public entry point: run the tiered policy and record one pipeline attempt."""
    started = time.monotonic()
    result = _download_paper(session, record, emit)
    try:
        _record_attempt(
            session,
            result.get("doi"),
            channel_from_detail(result.get("detail")),
            "pipeline",
            "",
            str(result.get("status") or ""),
            started,
            challenge=bool(result.get("captcha")),
            detail=str(result.get("detail") or ""),
        )
    except Exception:
        pass
    return result


__all__ = ['DownloadSession', 'SCI_HUB_URL', 'classify_batch', 'download_paper',
           'ensure_scihub_mirrors', 'log_bridge', 'resolve_doi_for_record',
           'try_aggregator_oa', 'try_human_handoff', 'try_ieee_pdf',
           'try_oa_browser_pdf', 'try_publisher_oa', 'try_science_direct_view_pdf',
           'try_scihub_browser', 'try_scihub_http']