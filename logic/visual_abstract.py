"""Find and download graphical / visual abstracts for journal papers.

The lookup is deliberately best-effort: only a minority of journals publish a
standalone visual abstract, and publishers expose it in different ways.  We try
the fast, structured routes first (Elsevier's image CDN and Springer's media
objects), then fall back to reading the DOI landing page and looking for an
image that is explicitly marked as a graphical/visual abstract.

All functions are Qt-free so they can be used from the UI worker thread or
from scripts.
"""

import os
import re

from urllib.parse import quote, urljoin

try:
    import requests
except Exception:  # pragma: no cover
    requests = None

from .classify import classify_venue
from .crossref import crossref_metadata_by_doi
from .doi import clean_doi
from .http import _atomic_write


IMAGE_EXTS = ("jpg", "jpeg", "png", "gif", "webp")
MAX_IMAGE_BYTES = 25 * 1024 * 1024
MIN_IMAGE_BYTES = 512

DEFAULT_UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0 Safari/537.36"
)
PAGE_ACCEPT = (
    "text/html,application/xhtml+xml,application/xml;q=0.9,"
    "image/avif,image/webp,*/*;q=0.8"
)
IMAGE_ACCEPT = "image/avif,image/webp,image/apng,image/*,*/*;q=0.8"

# Phrases publishers use around the image.  ``ga1`` is Elsevier's CDN suffix.
_GA_KEY_RE = re.compile(
    r"graphical[\s_-]*abstract|visual[\s_-]*abstract|abstract[\s_-]*image|\bga1\b",
    re.IGNORECASE,
)
_IMAGE_EXT_RE = re.compile(r"\.(jpe?g|png|gif|webp)(?:$|[?#])", re.IGNORECASE)


def is_journal_paper(row):
    """True when the library's venue classifier calls this row a journal."""
    try:
        return classify_venue(row or {}) == "Journal"
    except Exception:
        return False


def visual_abstract_dir(download_dir=None):
    """Folder that sits beside *download_dir* (normally ``paper_tank``)."""
    if not download_dir:
        from .config import PAPER_TANK_DIR
        download_dir = PAPER_TANK_DIR
    return os.path.join(os.path.dirname(os.path.abspath(download_dir)),
                        "visual_abstract")


def _doi_base(doi):
    """Filename stem for a DOI, matching PaperFetch's PDF naming convention."""
    return (clean_doi(doi) or "").replace("/", "_").replace(":", "_")


def find_existing(doi, folder=None):
    """Return the cached visual-abstract path for *doi*, or ``""``."""
    stem = _doi_base(doi)
    if not stem:
        return ""
    folder = folder or visual_abstract_dir()
    for ext in IMAGE_EXTS:
        path = os.path.join(folder, f"{stem}.{ext}")
        try:
            if os.path.isfile(path) and os.path.getsize(path) > 0:
                return path
        except OSError:
            continue
    return ""


def _get(http, url, referer=None, timeout=25, image=False):
    """GET through the app HTTP client when given, else a plain browser-like
    request.  Returns a response object or None; never raises."""
    accept = IMAGE_ACCEPT if image else PAGE_ACCEPT
    if http is not None:
        try:
            return http.get(url, referer=referer, timeout=timeout)
        except Exception:
            return None
    if requests is None:
        return None
    headers = {
        "User-Agent": DEFAULT_UA,
        "Accept": accept,
        "Accept-Language": "en-US,en;q=0.9",
    }
    if referer:
        headers["Referer"] = referer
    try:
        return requests.get(url, headers=headers, timeout=timeout,
                            allow_redirects=True, verify=False)
    except Exception:
        return None


def _magic_extension(body):
    """Identify JPEG/PNG/GIF/WebP from the first bytes."""
    if body[:3] == b"\xff\xd8\xff":
        return "jpg"
    if body[:8] == b"\x89PNG\r\n\x1a\n":
        return "png"
    if body[:6] in (b"GIF87a", b"GIF89a"):
        return "gif"
    if body[:4] == b"RIFF" and body[8:12] == b"WEBP":
        return "webp"
    return ""


def _image_extension(ctype, body, url=""):
    """Pick a safe extension for an image response."""
    ctype = (ctype or "").split(";")[0].strip().lower()
    simple = {
        "image/jpeg": "jpg", "image/jpg": "jpg", "image/pjpeg": "jpg",
        "image/png": "png", "image/gif": "gif", "image/webp": "webp",
    }
    if ctype in simple:
        return simple[ctype]
    magic = _magic_extension(body)
    if magic:
        return magic
    m = _IMAGE_EXT_RE.search(url or "")
    if m:
        ext = m.group(1).lower()
        return "jpg" if ext == "jpeg" else ext
    return ""


def _is_image_response(res):
    """True when *res* looks like a real, complete image."""
    if res is None or getattr(res, "status_code", 0) != 200:
        return False
    body = getattr(res, "content", b"") or b""
    if len(body) < MIN_IMAGE_BYTES or len(body) > MAX_IMAGE_BYTES:
        return False
    ctype = (res.headers.get("Content-Type") or "").lower()
    if ctype.startswith("image/"):
        return True
    # Reject HTML/JSON error pages even when the URL ends in .jpg.
    return bool(_magic_extension(body))


def _save_image(res, doi, folder, url=""):
    """Validate and atomically write an image response.  Returns path or ""."""
    if not _is_image_response(res):
        return ""
    body = res.content
    ext = _image_extension(res.headers.get("Content-Type"), body,
                           url or getattr(res, "url", ""))
    if not ext:
        return ""
    stem = _doi_base(doi)
    if not stem:
        return ""
    try:
        os.makedirs(folder, exist_ok=True)
        dest = os.path.join(folder, f"{stem}.{ext}")
        _atomic_write(dest, body)
        return dest
    except Exception:
        return ""


def _try_image_url(http, url, doi, folder, referer=None, timeout=25):
    """Fetch one candidate URL and save it when it is really an image."""
    if not url:
        return ""
    res = _get(http, url, referer=referer, timeout=timeout, image=True)
    return _save_image(res, doi, folder, url)


def _elsevier_candidates(doi, meta=None):
    """Elsevier graphical abstracts live at a predictable CDN URL using the
    article's PII (listed in Crossref as ``alternative-id``)."""
    if not doi.lower().startswith("10.1016/"):
        return []
    pii = ""
    for alt in (meta or {}).get("alternative-id") or []:
        alt = str(alt).strip()
        if alt.upper().startswith("S") and len(alt) >= 8:
            pii = alt
            break
    if not pii:
        return []
    base = f"https://ars.els-cdn.com/content/image/1-s2.0-{pii}-ga1"
    return [f"{base}.{ext}" for ext in ("jpg", "gif", "png", "jpeg", "webp")]


def _springer_candidates(doi):
    """Springer stores the graphical abstract as ``..._Figa_HTML.<ext>``.

    Modern Springer DOIs look like ``10.1007/s42235-025-00830-5`` where the
    media filename is ``42235_2025_830_Figa_HTML.png``.  Older or non-standard
    DOIs simply produce no candidates.
    """
    if not doi.lower().startswith("10.1007/"):
        return []
    suffix = doi.split("/", 1)[1] if "/" in doi else ""
    m = re.match(r"s(\d+)-(\d{2,4})-(\d+)-[0-9A-Za-z]$", suffix)
    if not m:
        return []
    journal_id, year_token, article_token = m.groups()
    if len(year_token) == 4:
        year = year_token
    elif len(year_token) == 3:
        year = "2" + year_token          # Springer writes 2025 as "025"
    else:
        year = "20" + year_token[-2:]
    article = str(int(article_token))
    base = (
        "https://media.springernature.com/full/springer-static/image/"
        f"art%3A{quote(doi, safe='')}/MediaObjects"
    )
    stem = f"{journal_id}_{year}_{article}_Figa_HTML"
    return [f"{base}/{stem}.{ext}" for ext in ("png", "gif", "jpg", "jpeg")]


def _attr(tag, name):
    """Read one HTML attribute value from an opening tag string."""
    m = re.search(
        rf"""{name}\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s>]+))""",
        tag, re.IGNORECASE)
    if not m:
        return ""
    return (m.group(1) or m.group(2) or m.group(3) or "").strip()


def _page_image_candidates(html, base_url):
    """Extract likely graphical-abstract image URLs from a landing page."""
    found = []

    # <meta property="og:image" ...>, citation_* / custom graphical-abstract meta
    for m in re.finditer(r"<meta\b[^>]*>", html or "", re.IGNORECASE):
        tag = m.group(0)
        key = _attr(tag, "property") or _attr(tag, "name") or ""
        if not _GA_KEY_RE.search(key):
            continue
        content = _attr(tag, "content")
        if content:
            found.append(content)

    # <img alt="Graphical abstract" src="..."> (attribute order independent)
    for m in re.finditer(r"<img\b[^>]*>", html or "", re.IGNORECASE):
        tag = m.group(0)
        if not _GA_KEY_RE.search(tag):
            continue
        for attr in ("src", "data-src", "data-original", "data-lazy-src"):
            value = _attr(tag, attr)
            if value:
                found.append(value)
                break

    # JSON blobs such as "graphicalAbstract": {"contentUrl": "..."}
    for m in re.finditer(
            r'"(?:graphicalAbstract|visualAbstract)"\s*:\s*'
            r'(?:"([^"]+)"|\{[^{}]{0,2000}?"(?:url|contentUrl|thumbnailUrl)"'
            r'\s*:\s*"([^"]+)")',
            html or "", re.IGNORECASE):
        found.append(m.group(1) or m.group(2) or "")

    # Absolute URLs that visibly encode the Elsevier GA filename.
    for m in re.finditer(
            r"""["'(](https?://[^"')\s<>]*?ga1[^"')\s<>]*)["')]""",
            html or "", re.IGNORECASE):
        found.append(m.group(1))

    out = []
    for url in found:
        url = (url or "").strip()
        if not url:
            continue
        absolute = urljoin(base_url or "", url)
        if absolute not in out:
            out.append(absolute)
    return out[:16]


def _scrape_doi_page(http, doi, folder):
    """Fetch the DOI landing page and save the first matching image."""
    doi_url = f"https://doi.org/{quote(doi, safe='/')}"
    res = _get(http, doi_url, timeout=30)
    if res is None or getattr(res, "status_code", 0) != 200:
        return ""
    ctype = (res.headers.get("Content-Type") or "").lower()
    if "html" not in ctype and "xml" not in ctype:
        return ""
    html = getattr(res, "text", "") or ""
    if len(html) < 500:
        return ""
    base_url = getattr(res, "url", "") or doi_url
    for image_url in _page_image_candidates(html, base_url):
        saved = _try_image_url(http, image_url, doi, folder, referer=base_url)
        if saved:
            return saved
    return ""


def download_visual_abstract(row, download_dir=None, http=None, progress=None):
    """Search for and download a graphical/visual abstract for *row*.

    Returns a dict with ``status`` (``downloaded`` / ``exists`` /
    ``not_found`` / ``no_doi`` / ``error``), ``path`` when a file is available,
    ``url`` for the source image and a human-readable ``detail`` string.
    """
    doi = clean_doi((row or {}).get("doi") or "")
    if not doi:
        return {"status": "no_doi", "path": "", "url": "",
                "detail": "This paper has no DOI."}

    folder = visual_abstract_dir(download_dir)
    try:
        os.makedirs(folder, exist_ok=True)
    except Exception as e:
        return {"status": "error", "path": "", "url": "",
                "detail": f"Could not create {folder}: {e}"}

    existing = find_existing(doi, folder)
    if existing:
        return {"status": "exists", "path": existing, "url": "",
                "detail": "A visual abstract is already saved."}

    def note(message):
        if progress:
            try:
                progress(message)
            except Exception:
                pass

    meta = None
    if doi.lower().startswith(("10.1016/", "10.1007/")):
        note("Reading Crossref metadata…")
        meta = crossref_metadata_by_doi(doi)

    # 1) Publisher-specific, structured image URLs (fast and reliable).
    note("Checking publisher image servers…")
    for url in _elsevier_candidates(doi, meta):
        saved = _try_image_url(http, url, doi, folder,
                               referer="https://www.sciencedirect.com/")
        if saved:
            return {"status": "downloaded", "path": saved, "url": url,
                    "detail": "Downloaded from the Elsevier image CDN."}
    for url in _springer_candidates(doi):
        saved = _try_image_url(http, url, doi, folder,
                               referer="https://link.springer.com/")
        if saved:
            return {"status": "downloaded", "path": saved, "url": url,
                    "detail": "Downloaded from Springer Nature."}

    # 2) Landing-page scrape (works for publishers that embed the image).
    note("Reading the article page…")
    saved = _scrape_doi_page(http, doi, folder)
    if saved:
        return {"status": "downloaded", "path": saved, "url": "",
                "detail": "Downloaded from the article landing page."}

    return {"status": "not_found", "path": "", "url": "",
            "detail": "No graphical or visual abstract was found for this paper."}


__all__ = [
    'download_visual_abstract', 'find_existing', 'is_journal_paper',
    'visual_abstract_dir',
]
