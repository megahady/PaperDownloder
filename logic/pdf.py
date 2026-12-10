"""PDF DOI + title extraction (parsers, raw bytes, cross-validation) and folder scan."""

import os
import re
import time
import zlib

try:
    from PyPDF2 import PdfReader
    HAVE_PYPDF2 = True
except Exception:
    HAVE_PYPDF2 = False

try:
    import fitz  # PyMuPDF
    HAVE_FITZ = True
except Exception:
    HAVE_FITZ = False

from .doi import clean_doi, find_doi_from_text
from .parsers import detect_publisher_from_doi

def _pdf_doi_in_text(text):
    """Strict DOI sniffing for PDF text (require a DOI: marker or a long
    suffix so binary noise does not match); trims English word tails that a
    greedy suffix matcher may have swallowed (e.g. '...-6Copyright')."""
    if not text:
        return None
    stops = ("copyright", "citation", "article", "received", "accepted",
             "published", "©", " pii", "www.", "https")
    for pat in [
        r"DOI\s*[:=]\s*10\.\d{4,9}/[-._;()/:A-Za-z0-9]+",
        r"(?<![0-9A-Za-z])10\.\d{4,9}/[-._;()/:A-Za-z0-9]{6,}",
    ]:
        for m in re.finditer(pat, text, flags=re.IGNORECASE):
            doi = clean_doi(m.group(0))
            low = (doi or "").lower()
            for stop in stops:
                i = low.find(stop)
                if i > 0:
                    doi = doi[:i].rstrip(" .;:/")
                    break
            doi = clean_doi(doi)
            if doi and len(doi) > 6:
                return doi
    return None

def _plausible_title(t):
    """Return a sanitised title string, or None when the candidate is junk
    (a DOI, an identifier like PII, an editor placeholder, a document
    filename, or a journal masthead line)."""
    t = (t or "").strip()
    if not t or len(t) < 5:
        return None
    if _pdf_doi_in_text(t) or t[:4].lower() == "pii:" or t.lower().startswith("doi:"):
        return None
    low = t.lower()
    if low in ("title", "untitled", "untitled."):
        return None
    if re.search(r"\.(dvi|tex|docx?)$", low):
        return None
    if low.startswith("microsoft word"):
        return None
    if any(s in low for s in ("contents lists available at", "available online at",
                              "journal homepage", "published by", "doi.org/")):
        return None
    return t

def _first_page_title_from_text(page_text):
    """Pick a human-readable title line out of first-page plain text."""
    if not page_text:
        return None
    noise = ("http", "doi:", "© ", " copyright", "vol.", "no.", "pp.", "pii:", "www.",
             "contents lists available at", "available online at", "journal homepage",
             "published by", "received", "accepted for inclusion", "date of publication",
             "this article has been accepted", "university of", "proceedings of the")
    for line in re.split(r"[\r\n]+", page_text):
        line = line.strip()
        low = line.lower()
        if not (12 <= len(line) <= 300) or any(n in low for n in noise):
            continue
        if "(eds.)" in low or "(ed.)" in low or "±" in line:
            continue
        words = re.findall(r"[A-Za-z]{2,}", line)
        if re.search(r"(19|20)\d{2}", line) and len(words) < 6:
            continue
        if len(words) >= 4 and sum(len(w) for w in words) > 0.5 * len(line):
            return line
    return None

def _pdf_extract_via_fitz(path):
    """PyMuPDF parse: reads /Info metadata even from object-stream PDFs where
    PyPDF2 gives None, plus an independent first-page text source. Returns
    {"doi", "sources": {"metadata", "first_page"}}."""
    if not HAVE_FITZ:
        return None
    try:
        doc = fitz.open(path)
        try:
            meta = dict(doc.metadata or {})
            page_text = doc[0].get_text() or ""
        finally:
            doc.close()
    except Exception:
        return None
    out = {"doi": None, "sources": {}}
    title = _plausible_title(meta.get("title"))
    if title:
        out["sources"]["metadata"] = title
    for k in ("doi", "identifier", "DOI", "doi.org"):
        v = meta.get(k)
        if not v:
            continue
        doi = clean_doi(str(v)) or _pdf_doi_in_text(str(v))
        if doi:
            out["doi"] = doi
            break
    if page_text:
        if not out["doi"]:
            out["doi"] = _pdf_doi_in_text(page_text)
        fpt = _first_page_title_from_text(page_text)
        if fpt:
            out["sources"]["first_page"] = fpt
    return out

def _pdf_extract_via_pypdf(path):
    """PyMuPDF-free parser: /Title metadata + first-page text source."""
    if not HAVE_PYPDF2:
        return None
    try:
        reader = PdfReader(path, strict=False)
    except Exception:
        return None
    out = {"doi": None, "sources": {}}
    try:
        meta = reader.metadata
        if meta is not None:
            d = dict(meta)
            title = _plausible_title(d.get("/Title") or d.get("Title"))
            if title:
                out["sources"]["metadata"] = title
            for key in ("/DOI", "DOI", "/doi", "/Doi"):
                v = d.get(key)
                if not v:
                    continue
                doi = clean_doi(str(v)) or _pdf_doi_in_text(str(v))
                if doi:
                    out["doi"] = doi
                    break
    except Exception:
        pass
    try:
        page = reader.pages[0].extract_text() or ""
    except Exception:
        page = ""
    if page:
        if not out["doi"]:
            out["doi"] = _pdf_doi_in_text(page)
        fpt = _first_page_title_from_text(page)
        if fpt:
            out["sources"]["first_page"] = fpt
    return out

def _pdf_extract_parser(path):
    """Best (doi, sources) from whatever real parser is installed (fitz
    preferred, PyPDF2 fallback)."""
    res = _pdf_extract_via_fitz(path)
    if res:
        return res
    res = _pdf_extract_via_pypdf(path)
    return res or {"doi": None, "sources": {}}

def _pdf_byte_doi(data):
    """Dependency-free DOI scan of raw PDF bytes (compressed + plain streams)."""
    if not data:
        return None

    def sniff(blob):
        """Try to find a DOI in a decoded byte blob (latin-1 safe)."""
        try:
            return _pdf_doi_in_text(blob.decode("latin-1", "ignore"))
        except Exception:
            return None

    doi = sniff(data)
    if doi:
        return doi
    for m in re.finditer(rb"stream[\r\n]+", data):
        prefix = data[max(0, m.start() - 400):m.start()]
        if b"/FlateDecode" not in prefix and b"/Fl" not in prefix:
            continue
        start = m.end()
        end = data.find(b"endstream", start)
        if end == -1:
            break
        chunk = data[start:end]
        try:
            doi = sniff(zlib.decompress(chunk))
            if doi:
                return doi
        except Exception:
            pass
        doi = sniff(chunk)
        if doi:
            return doi
    return None

def extract_pdf_doi(path, data=None):
    """DOI from a PDF: parser metadata/page text, else a dependency-free scan
    of compressed/plain streams."""
    res = _pdf_extract_parser(path)
    if res and res.get("doi"):
        return res["doi"]
    if data is None:
        data = read_pdf_head(path)
    return _pdf_byte_doi(data)

def read_pdf_head(path):
    """Read the first ~4 MB of a PDF file in one call; enough for the
    header/object tables and leading content streams we sniff."""
    try:
        with open(path, "rb") as f:
            return f.read(4 * 1024 * 1024)
    except Exception:
        return None

def _pdf_unescape(raw):
    """Decode a PDF literal-string body (handles backslash escapes + UTF-16)."""
    s = str(raw)
    if s[:1] == "\xfe\xff":
        try:
            return s[1:].encode("latin-1").decode("utf-16-be", "ignore").strip()
        except Exception:
            pass
    out, i = [], 0
    while i < len(s):
        c = s[i]
        if c == "\\" and i + 1 < len(s):
            n = s[i + 1]
            if n in "()\\":
                out.append(n); i += 2; continue
            if n == "n": out.append("\n"); i += 2; continue
            if n == "r": out.append("\r"); i += 2; continue
            if n == "t": out.append("\t"); i += 2; continue
            if "0" <= n <= "7":
                j, octs = i + 1, ""
                while j < len(s) and j < i + 4 and "0" <= s[j] <= "7":
                    octs += s[j]; j += 1
                try:
                    out.append(chr(int(octs, 8)))
                except Exception:
                    out.append(n)
                i = j; continue
            out.append(n); i += 2; continue
        out.append(c); i += 1
    return "".join(out).strip()

def _pdf_docinfo_title(blob):
    """Pick /Title out of a decoded /Info dictionary (BestEffort)."""
    try:
        text = blob.decode("latin-1", "ignore")
    except Exception:
        return None
    for m in re.finditer(r"/Title\s*", text):
        nxt = text[m.end():]
        if nxt[:1] == "(":
            end = nxt.find(")", 1)
            if end == -1 or end > 400:
                continue
            title = _pdf_unescape(nxt[1:end])
            if _plausible_title(title):
                return title
        elif nxt[:1] == "<":
            hx = nxt[1:].split(">", 1)[0].replace(" ", "").replace("\n", "")
            if hx:
                try:
                    title = bytes.fromhex(hx).decode("utf-16-be", "ignore").strip()
                except Exception:
                    title = ""
                if _plausible_title(title):
                    return title
    return None

def _pdf_first_page_title(data):
    """Last-resort title guess: longest text-looking line from the first
    decompressed content streams (typical first page layout)."""
    seen = 0
    best = None
    for m in re.finditer(rb"stream[\r\n]+", data):
        prefix = data[max(0, m.start() - 400):m.start()]
        if b"/FlateDecode" not in prefix and b"/Fl" not in prefix:
            continue
        start = m.end()
        end = data.find(b"endstream", start)
        if end == -1:
            break
        seen += 1
        if seen > 4:
            break
        chunk = data[start:end]
        try:
            dec = zlib.decompress(chunk)
        except Exception:
            dec = None
        for blob in (dec, chunk):
            if not blob:
                continue
            try:
                txt = blob.decode("latin-1", "ignore")
            except Exception:
                continue
            for line in re.split(r"[\r\n]+", txt):
                line = line.strip()
                low = line.lower()
                if not (12 <= len(line) <= 250) or line.startswith(("(", "/", "Tf", "[\"")):
                    continue
                if "(eds.)" in low or "(ed.)" in low or "±" in line:
                    continue
                words = re.findall(r"[A-Za-z]{2,}", line)
                if re.search(r"(19|20)\d{2}", line) and len(words) < 6:
                    continue
                if len(words) >= 4 and sum(len(w) for w in words) > 0.5 * len(line):
                    if best is None or len(line) > len(best):
                        best = line
        if best:
            return best
    return None

def _norm_title(t):
    """Normalize a title for comparison: lowercase, ASCII-only alphanumerics
    and spaces, single-spaced. Ignore-critical punctuation is dropped."""
    t = re.sub(r"\s+", " ", str(t or "")).strip()
    t = re.sub(r"[^\w\s'-]", "", t, flags=re.UNICODE)
    words = re.findall(r"[\w'-]+", t, flags=re.UNICODE)
    words = [w for w in words if w not in ("of", "the", "a", "an")]
    return " ".join(w.lower() for w in words).strip()

def _titles_equivalent(a, b):
    """True when two candidate titles plausibly describe the same paper."""
    na, nb = _norm_title(a), _norm_title(b)
    if not na or not nb or min(len(na), len(nb)) < 5:
        return False
    if na == nb:
        return True
    return na in nb or nb in na

def _choose_local_title(sources):
    """Best title by cross-validation: an exact (normalized) match between two
    independent extraction sources is treated as confirmed; otherwise the
    highest-priority plausible source wins (metadata > first-page > raw bytes)."""
    priority = ("metadata", "first_page", "bytes_docinfo", "bytes_page")
    kept = {}
    for s in priority:
        t = (sources.get(s) or "").strip()
        if _plausible_title(t):
            kept[s] = t
    if not kept:
        return None
    by_norm = {}
    for s, t in kept.items():
        n = _norm_title(t)
        if n:
            by_norm.setdefault(n, []).append(s)
    agreed = [n for n, ss in by_norm.items() if len(ss) >= 2]
    if agreed:
        n, ss = agreed[0], by_norm[agreed[0]]
        cand = [kept[s] for s in ss if s in kept]
        return max(cand, key=len) if cand else None
    for s in priority:
        if s in kept:
            return kept[s]
    return None

def extract_pdf_titles(path, data=None):
    """Every independent local title source for a PDF, keyed by origin:
      metadata      -> /Title from the PDF info dict (PyMuPDF/PyPDF2),
      first_page    -> rendered first-page text line heuristic,
      bytes_docinfo -> /Title dug out of the raw file bytes,
      bytes_page    -> landmark line from the raw first-page content streams.
    Raw-byte sources are only added when they can add a second opinion, i.e.
    when the parser alone produced fewer than two plausible candidates.
    Callers should feed the result to _choose_local_title for validation."""
    res = _pdf_extract_parser(path)
    sources = dict((res or {}).get("sources") or {})
    if data is None:
        data = read_pdf_head(path)
    if data and len([t for t in sources.values() if t]) < 2:
        di = _pdf_docinfo_title(data)
        if di:
            sources["bytes_docinfo"] = di
        bp = _pdf_first_page_title(data)
        if bp and _plausible_title(bp):
            sources["bytes_page"] = bp
    return sources

def extract_pdf_title(path, data=None):
    """Best-effort paper title, validated across every independent local
    source (PDF metadata, first-page text, raw-byte /Info, raw-byte streams)
    via _choose_local_title."""
    return _choose_local_title(extract_pdf_titles(path, data))

def extract_pdf_meta(path, data=None):
    """One-shot (doi, validated_title) extraction — the preferred scan path."""
    if data is None:
        data = read_pdf_head(path)
    res = _pdf_extract_parser(path)
    doi = (res or {}).get("doi")
    if not doi and data:
        doi = _pdf_byte_doi(data)
    sources = dict((res or {}).get("sources") or {})
    if data and len([t for t in sources.values() if t]) < 2:
        di = _pdf_docinfo_title(data)
        if di:
            sources["bytes_docinfo"] = di
        bp = _pdf_first_page_title(data)
        if bp and _plausible_title(bp):
            sources["bytes_page"] = bp
    return doi, _choose_local_title(sources)

def _filename_stem_title(fn):
    """Readable title from a descriptive filename, or "" when the name is
    really a DOI/identifier — in that case the caller resolves it online."""
    stem = os.path.splitext(os.path.basename(fn or ""))[0].strip()
    if not stem:
        return ""
    if find_doi_from_text(stem) or clean_doi(stem):
        return ""
    title = re.sub(r"[_]+", " ", stem)
    title = re.sub(r"\s+", " ", title).strip(" .-_")
    if len(title) < 5 or not re.search(r"[A-Za-z]{3}", title):
        return ""
    return title


def _title_looks_damaged(title, fn=""):
    """True when a title is empty, DOI-like, a browser/challenge tab title, or
    just the raw file name."""
    t = (title or "").strip()
    if not t:
        return True
    stem = os.path.splitext(os.path.basename(fn or ""))[0]
    if _pdf_doi_in_text(t) or re.match(r"^10\.\d{4,9}/", t):
        return True
    if stem and t.lower() == stem.lower():
        return True
    low = t.lower()
    tacky = ("client challenge", "just a moment", "attention required",
             "access denied", "are you a robot", "are you a human",
             "verify you are human", "enable javascript", "request blocked",
             "403 forbidden", "page not found", "captcha", "robot check")
    if any(phrase in low for phrase in tacky):
        return True
    # Browser tab titles look like "Article | Journal Site".
    if " | " in t:
        return True
    # Identifier-ish: no spaces plus an underscore/slash and a digit.
    if " " not in t and re.search(r"[_/]", t) and re.search(r"\d", t):
        return True
    return len(t) < 8


def _best_title(*candidates, fn=""):
    """Pick the first non-damaged title; fall back to any non-empty one."""
    for cand in candidates:
        cand = (cand or "").strip()
        if cand and not _title_looks_damaged(cand, fn):
            return cand
    for cand in candidates:
        cand = (cand or "").strip()
        if cand:
            return cand
    return ""


def _needs_online(existing, fn):
    """Whether a catalog row is thin/damaged enough to justify a lookup."""
    if not existing:
        return True
    if _title_looks_damaged(existing.get("title"), fn):
        return True
    return not (existing.get("authors") or existing.get("year") or existing.get("journal"))


def _fetch_metadata_many(dois, progress=None, done_offset=0, total=0, max_workers=5):
    """Resolve DOIs to clean metadata concurrently. Returns {lower_doi: record}."""
    from concurrent.futures import ThreadPoolExecutor, as_completed
    from .crossref import crossref_record_by_doi

    unique = list(dict.fromkeys(clean_doi(d).lower() for d in dois if clean_doi(d)))
    out = {}
    if not unique:
        return out
    done = 0
    with ThreadPoolExecutor(max_workers=max_workers) as pool:
        futures = {pool.submit(crossref_record_by_doi, d): d for d in unique}
        for fut in as_completed(futures):
            done += 1
            requested = futures[fut]
            try:
                rec = fut.result()
            except Exception:
                rec = None
            if rec:
                key = clean_doi(requested).lower()
                out[key] = rec
                canon = clean_doi(rec.get("doi") or "")
                if canon:
                    out[canon.lower()] = rec
            if progress:
                progress(done_offset + done, total,
                         f"Fetching metadata {done}/{len(unique)}")
    return out


def scan_pdf_folder(folder, enrich=True, progress=None, rename_to_doi=False):
    """Walk *folder* for PDFs, register clean metadata into the DB, return rows.

    Priority: when a filename **is** a DOI (e.g. ``10.1007_978-...-110.pdf``),
    that DOI is trusted and its bibliographic record is fetched online (CrossRef,
    with an OpenAlex abstract fallback) instead of trusting damaged PDF titles.
    ``enrich=False`` gives a fast, offline scan for folder comparison.

    With ``rename_to_doi=True`` each PDF whose DOI is known is renamed in place
    to the download convention ``<doi with / and : replaced by _>.pdf``.  The
    UI enables this only when scanning the configured download folder, so
    manually added PDFs in ``paper_tank`` become uniformly named.
    """
    from .registry import register_download

    folder = os.path.abspath(folder)
    if not os.path.isdir(folder):
        return []

    paths = []
    for dirpath, dirnames, filenames in os.walk(folder):
        dirnames[:] = sorted(d for d in dirnames if not d.startswith("."))
        for fn in sorted(filenames):
            if fn.lower().endswith(".pdf"):
                paths.append(os.path.abspath(os.path.join(dirpath, fn)))

    total_files = len(paths)
    prepared = []
    for i, path in enumerate(paths):
        fn = os.path.basename(path)
        try:
            size = os.path.getsize(path)
        except Exception:
            size = 0
        data = read_pdf_head(path)
        name_doi = find_doi_from_text(fn)
        local_doi, local_title = extract_pdf_meta(path, data)
        doi = name_doi or local_doi          # filename DOI is authoritative
        candidates = list(dict.fromkeys(d for d in (name_doi, local_doi) if d))
        existing = None
        if doi:
            try:
                from .db import get_paper_by_doi
                existing = get_paper_by_doi(doi)
            except Exception:
                existing = None
        prepared.append({
            "path": path, "filename": fn, "size": size,
            "doi": doi, "candidates": candidates,
            "local_title": (local_title or "").strip(),
            "existing": existing,
        })
        if progress:
            progress(i + 1, total_files, f"Reading {fn}")

    # Decide which DOIs still need an online lookup (damaged/thin rows only).
    meta_by_doi = {}
    if enrich:
        to_fetch = []
        for item in prepared:
            if not item["candidates"]:
                continue
            if _needs_online(item["existing"], item["filename"]):
                to_fetch.extend(item["candidates"])
        unique = list(dict.fromkeys(clean_doi(d).lower() for d in to_fetch if clean_doi(d)))
        if unique:
            meta_by_doi = _fetch_metadata_many(
                unique, progress=progress, done_offset=total_files,
                total=total_files + len(unique))

    rows = []
    for item in prepared:
        fn = item["filename"]
        meta = None
        for cand in item["candidates"] or ([item["doi"]] if item["doi"] else []):
            meta = meta_by_doi.get(clean_doi(cand).lower())
            if meta:
                break
        doi = (meta or {}).get("doi") or item["doi"] or ""
        existing_title = (item["existing"] or {}).get("title") or ""
        title = _best_title(
            (meta or {}).get("title"),
            existing_title,
            item["local_title"],
            _filename_stem_title(fn),
            fn=fn,
        )
        if rename_to_doi and doi:
            # Give manually-added PDFs the same name as downloaded ones.  The
            # title was already derived from the old filename above, so it is
            # safe to rename now.  Never overwrite an existing file.
            desired = os.path.join(
                os.path.dirname(item["path"]),
                (clean_doi(doi) or doi).replace("/", "_").replace(":", "_") + ".pdf")
            if desired != item["path"] and not os.path.exists(desired):
                try:
                    os.rename(item["path"], desired)
                    item["path"] = desired
                    item["filename"] = os.path.basename(desired)
                except OSError:
                    pass
        fields = {
            "authors": (meta or {}).get("authors") or (item["existing"] or {}).get("authors") or "",
            "year": (meta or {}).get("year") or (item["existing"] or {}).get("year") or "",
            "journal": (meta or {}).get("journal") or (item["existing"] or {}).get("journal") or "",
            "abstract": (meta or {}).get("abstract") or (item["existing"] or {}).get("abstract") or "",
            "keywords": (meta or {}).get("keywords") or (item["existing"] or {}).get("keywords") or "",
            "work_type": (meta or {}).get("work_type") or (item["existing"] or {}).get("work_type") or "",
        }
        if doi:
            try:
                register_download(doi=doi, path=item["path"], title=title,
                                  status="downloaded", source_folder=folder, **fields)
            except Exception:
                pass
        rows.append({
            "title": title,
            "authors": fields["authors"],
            "year": fields["year"],
            "journal": fields["journal"],
            "abstract": fields["abstract"],
            "keywords": fields["keywords"],
            "work_type": fields["work_type"],
            "doi": doi,
            "publisher": detect_publisher_from_doi(doi) if doi else "Unknown",
            "status": "downloaded",
            "detail": "found on disk",
            "file": item["path"],
            "location": item["path"],
            "captcha": False,
            "open_access": None,
            "size": item["size"],
        })
    return rows


def refresh_library_metadata(progress=None, only_damaged=False, max_workers=5):
    """Re-resolve catalog rows online by DOI and update their metadata.

    Useful for repairing a library indexed before DOI-aware scanning (titles
    like "Client Challenge" or raw DOIs). Returns the number of rows updated.
    """
    from .db import get_all_papers
    from .registry import register_download

    papers = [p for p in get_all_papers() if (p.get("doi") or "").strip()]
    if only_damaged:
        papers = [p for p in papers
                  if _title_looks_damaged(p.get("title"),
                                          p.get("file_path") or "")]
    dois = list(dict.fromkeys(clean_doi(p["doi"]).lower() for p in papers))
    if not dois:
        return 0
    meta_by_doi = _fetch_metadata_many(
        dois, progress=progress, total=len(dois), max_workers=max_workers)
    updated = 0
    for p in papers:
        rec = meta_by_doi.get(clean_doi(p.get("doi") or "").lower())
        if not rec:
            continue
        path = p.get("file_path_abs") or p.get("file_path") or ""
        try:
            register_download(
                doi=p["doi"], path=path,
                title=rec.get("title") or "", authors=rec.get("authors") or "",
                year=rec.get("year") or "", journal=rec.get("journal") or "",
                abstract=rec.get("abstract") or "", keywords=rec.get("keywords") or "",
                work_type=rec.get("work_type") or "",
                status=p.get("status") or "downloaded",
                source_folder=p.get("source_folder") or "")
            updated += 1
        except Exception:
            pass
    return updated


__all__ = ['_best_title', '_choose_local_title', '_fetch_metadata_many', '_filename_stem_title', '_first_page_title_from_text', '_needs_online', '_norm_title', '_pdf_byte_doi', '_pdf_docinfo_title', '_pdf_doi_in_text', '_pdf_extract_parser', '_pdf_extract_via_fitz', '_pdf_extract_via_pypdf', '_pdf_first_page_title', '_pdf_unescape', '_plausible_title', '_title_looks_damaged', '_titles_equivalent', 'extract_pdf_doi', 'extract_pdf_meta', 'extract_pdf_title', 'extract_pdf_titles', 'read_pdf_head', 'refresh_library_metadata', 'scan_pdf_folder']