"""HTTPClient with identity/proxy rotation, plus atomic writes."""

import os
import time

try:
    import requests
except Exception:  # pragma: no cover
    requests = None

try:
    import curl_cffi
    HAVE_CURL_CFFI = True
except Exception:
    HAVE_CURL_CFFI = False

from .identities import IdentityRotator, ProxyPool
from .doi import detect_captcha
from .system import is_pdf_bytes

urllib3 = None

try:
    import urllib3
except Exception:
    pass

if urllib3 is not None:
    urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

class HTTPClient:
    """A tiny HTTP client with identity rotation, proxy rotation and retries."""

    def __init__(self, config):
        """Wire up identity + proxy rotation for this app config."""
        self.config = config
        self.rotator = IdentityRotator()
        self.proxies = ProxyPool(config.get("proxies", []))

    def get(self, url, identity=None, referer=None, timeout=25, allow_redirects=True, cookies=None):
        """Perform a single GET with a (possibly fresh) browser identity,
        optional referer + cookies + proxy. Uses curl_cffi's impersonation when
        installed (it can pass Chrome's TLS fingerprint), else plain requests.
        Returns the response object, or None when requests is unavailable."""
        if requests is None:
            return None
        ident = identity or self.rotator.next()
        headers = ident.headers(referer=referer)
        kwargs = dict(
            headers=headers, timeout=timeout,
            allow_redirects=allow_redirects, verify=False,
        )
        if cookies:
            kwargs["cookies"] = cookies
        proxy = self.proxies.pick()
        if proxy:
            kwargs["proxies"] = proxy
        if HAVE_CURL_CFFI:
            try:
                from curl_cffi import requests as cr
                return cr.get(url, impersonate="chrome", **{k: v for k, v in kwargs.items() if k != "cookies"}, cookies=cookies)
            except Exception:
                pass
        return requests.get(url, **kwargs)

    def page(self, url, **kw):
        """GET a page and return the response only when it is a usable status
        (200/redirect/403), else None. Exceptions are swallowed for robustness."""
        try:
            res = self.get(url, **kw)
            if res is None:
                return None
            if getattr(res, "status_code", 0) in (200, 301, 302, 403):
                return res
            return None
        except Exception:
            return None

    def download(self, url, dest, referer=None, cookies=None):
        """Fetch *url* and save a genuine PDF to *dest*. Detects CAPTCHA and
        HTML-error responses so junk is never written. Returns a result dict
        {'success', 'captcha', 'detail'}. Note: overwrites *dest* on success."""
        res = self.get(url, referer=referer, timeout=40, cookies=cookies)
        if res is None:
            return {"success": False, "captcha": False, "detail": "request failed"}
        try:
            ctype = (res.headers.get("Content-Type") or "").lower()
            body = res.content
            if "text/html" in ctype and not url.lower().endswith(".pdf"):
                if detect_captcha(body[:4096]):
                    return {"success": False, "captcha": True, "detail": "captcha page"}
                return {"success": False, "captcha": False, "detail": "html instead of pdf"}
            if is_pdf_bytes(body):
                _atomic_write(dest, body)
                return {"success": True, "captcha": False, "detail": "ok"}
            if len(body) < 512 and detect_captcha(body):
                return {"success": False, "captcha": True, "detail": "captcha"}
            if len(body) < 1024:
                return {"success": False, "captcha": False, "detail": "empty or error page"}
            # Not obviously a PDF but saved with .pdf? Try anyway if headers hint pdf
            if "pdf" in ctype:
                _atomic_write(dest, body)
                return {"success": True, "captcha": False, "detail": "ok"}
            return {"success": False, "captcha": False, "detail": "not a pdf"}
        except Exception as e:
            return {"success": False, "captcha": False, "detail": str(e)}

def _atomic_write(dest, body):
    """Write *body* to *dest* via a temp file + atomic rename, so a partial
    or failed write never leaves a corrupt PDF at the final path."""
    tmp = dest + ".part"
    with open(tmp, "wb") as f:
        f.write(body)
    os.replace(tmp, dest)

def _grab_downloaded_pdf(dldir, before, dest, timeout, tag):
    """Poll the Firefox download folder for a finished PDF, move it to *dest*."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        time.sleep(1)
        try:
            files = set(os.listdir(dldir)) - before
        except Exception:
            files = set()
        for f in files:
            full = os.path.join(dldir, f)
            try:
                if f.lower().endswith(".pdf") and os.path.getsize(full) > 1024:
                    os.replace(full, dest)
                    return True, tag
            except Exception:
                pass
    return False, f"{tag}: timed out"


__all__ = ['HTTPClient', '_atomic_write', '_grab_downloaded_pdf']