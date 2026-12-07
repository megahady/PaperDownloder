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
from .registry import load_download_registry, save_download_registry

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

def scan_pdf_folder(folder):
    """Walk *folder* for PDFs, merge doi -> path into the persistent registry,
    and return result-table rows (status "downloaded", "location" set)."""
    folder = os.path.abspath(folder)
    if not os.path.isdir(folder):
        return []
    reg = load_download_registry()
    rows, changed = [], False
    for dirpath, dirnames, filenames in os.walk(folder):
        dirnames[:] = sorted(d for d in dirnames if not d.startswith("."))
        for fn in sorted(filenames):
            if not fn.lower().endswith(".pdf"):
                continue
            path = os.path.abspath(os.path.join(dirpath, fn))
            try:
                size = os.path.getsize(path)
            except Exception:
                size = 0
            data = read_pdf_head(path)
            DOI_FROM_NAME = find_doi_from_text(fn)
            doi, title = extract_pdf_meta(path, data)
            doi = DOI_FROM_NAME or doi
            title = title or os.path.splitext(fn)[0]
            info = {"path": path, "title": title, "size": size,
                    "registered": time.strftime("%Y-%m-%d %H:%M:%S")}
            if doi:
                key = clean_doi(doi).lower()
                if reg.get(key) != info:
                    reg[key] = info
                    changed = True
            rows.append({
                "title": title,
                "authors": "",
                "doi": doi or "",
                "publisher": detect_publisher_from_doi(doi) if doi else "Unknown",
                "status": "downloaded",
                "detail": "found on disk",
                "file": path,
                "location": path,
                "captcha": False,
                "open_access": None,
                "size": size,
            })
    if changed:
        save_download_registry(reg)
    return rows


__all__ = ['_choose_local_title', '_first_page_title_from_text', '_norm_title', '_pdf_byte_doi', '_pdf_docinfo_title', '_pdf_doi_in_text', '_pdf_extract_parser', '_pdf_extract_via_fitz', '_pdf_extract_via_pypdf', '_pdf_first_page_title', '_pdf_unescape', '_plausible_title', '_titles_equivalent', 'extract_pdf_doi', 'extract_pdf_meta', 'extract_pdf_title', 'extract_pdf_titles', 'read_pdf_head', 'scan_pdf_folder']