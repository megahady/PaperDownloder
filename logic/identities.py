"""Identity / IdentityRotator / ProxyPool: anti-detection primitives."""

import random
import platform

try:
    import requests
except Exception:  # pragma: no cover
    requests = None

UA_POOL = [
    # Windows / Chrome
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Windows NT 10.0; WOW64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Windows NT 11.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36",
    # Windows / Edge
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36 Edg/124.0.0.0",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/121.0.0.0 Safari/537.36 Edg/121.0.0.0",
    # Windows / Firefox
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:125.0) Gecko/20100101 Firefox/125.0",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:123.0) Gecko/20100101 Firefox/123.0",
    "Mozilla/5.0 (Windows NT 6.1; Win64; x64; rv:109.0) Gecko/20100101 Firefox/115.0",
    # macOS / Chrome
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/123.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 13_3_1) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 12_6_3) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/121.0.0.0 Safari/537.36",
    # macOS / Safari
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.4 Safari/605.1.15",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 13_5_1) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/16.6 Safari/605.1.15",
    # macOS / Firefox
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15; rv:125.0) Gecko/20100101 Firefox/125.0",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 14_0; rv:123.0) Gecko/20100101 Firefox/123.0",
    # Linux / Chrome
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36",
    # Linux / Firefox
    "Mozilla/5.0 (X11; Ubuntu; Linux x86_64; rv:125.0) Gecko/20100101 Firefox/125.0",
    "Mozilla/5.0 (X11; Fedora; Linux x86_64; rv:123.0) Gecko/20100101 Firefox/123.0",
    # Android / Chrome
    "Mozilla/5.0 (Linux; Android 14; Pixel 8) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/125.0.0.0 Mobile Safari/537.36",
]

OS_LENS = {
    "windows": {"platform": "Windows", "lang": "en-US,en;q=0.9", "sesame": "Win64; x64"},
    "macos": {"platform": "MacIntel", "lang": "en-US,en;q=0.9", "sesame": "Macintosh"},
    "linux": {"platform": "Linux x86_64", "lang": "en-GB,en;q=0.9", "sesame": "X11; Linux x86_64"},
}

class Identity:
    """One plausible 'PC' fingerprint for a single paper request chain."""

    def __init__(self, ua):
        """Infer a matching locale + OS platform string from the User-Agent,
        so the request fingerprint does not contradict itself."""
        self.ua = ua
        self.locale = None
        self.platform = None
        low = ua.lower()
        if "windows nt" in low:
            self.os_key = "windows"
        elif "android" in low:
            self.os_key = "linux"
            self.locale = "en-US,en;q=0.9"
            self.platform = "Linux armv8l"
            return
        elif "linux" in low:
            self.os_key = "linux"
        else:
            self.os_key = "macos"
        lens = OS_LENS.get(self.os_key, OS_LENS["linux"])
        self.locale = lens["lang"]
        self.platform = lens["platform"]
        if "tr" not in low:
            self.locale = "en-US,en;q=0.9"

    def headers(self, referer=None):
        """Build the browser-like request headers for this identity, always
        sending a Referer (fake Google by default) so targets do not treat the
        request as a bare script."""
        h = {
            "User-Agent": self.ua,
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
            "Accept-Language": self.locale,
            # NB: no 'br' — the requests client can't decode brotli, and sci-hub
            # mirrors happily send it, which turned responses into binary garbage.
            "Accept-Encoding": "gzip, deflate",
            "Connection": "keep-alive",
            "Upgrade-Insecure-Requests": "1",
            "Sec-Fetch-Dest": "document",
            "Sec-Fetch-Mode": "navigate",
            "Sec-Fetch-Site": "none",
            "Sec-Fetch-User": "?1",
            "Cache-Control": "max-age=0",
        }
        if referer:
            h["Referer"] = referer
        else:
            h["Referer"] = "https://www.google.com/"
        return h

class IdentityRotator:
    """Rotates identities without repeating the same UA twice in a row."""

    def __init__(self, pool=None):
        """Keeps the UA pool and remembers the last chosen UA."""
        self._pool = list(pool or UA_POOL)
        self._last = None

    def next(self):
        """Return the next Identity; never the same UA twice in a row."""
        if len(self._pool) < 2:
            return Identity(self._pool[0])
        candidates = [u for u in self._pool if u != self._last]
        chosen = random.choice(candidates)
        self._last = chosen
        return Identity(chosen)

    def fresh_cookie_jar(self):
        """A new empty cookie jar, so every session starts clean."""
        import http.cookiejar
        cj = http.cookiejar.CookieJar()
        return cj

class ProxyPool:
    """A rotating pool of proxies supplied as 'host:port' or 'user:pass@host:port'."""

    def __init__(self, proxies=None):
        """Holds the raw proxy list and the last-picked proxy."""
        self._proxies = list(proxies or [])
        self._last = None

    def set_list(self, proxies):
        """Replace the proxy list; each entry is trimmed of surrounding space."""
        self._proxies = [p.strip() for p in (proxies or []) if p and p.strip()]
        self._last = None

    @property
    def size(self):
        """How many proxies are currently configured."""
        return len(self._proxies)

    def pick(self):
        """Return the proxied-requests dict for a random proxy, avoiding the
        previous one when possible. None when the pool is empty."""
        if not self._proxies:
            return None
        if len(self._proxies) == 1:
            p = self._proxies[0]
        else:
            candidates = [p for p in self._proxies if p != self._last]
            p = random.choice(candidates or self._proxies)
            self._last = p
        return self._format(p)

    @staticmethod
    def _format(item):
        """Turn 'host:port' or 'user:pass@host:port' into the {'http':…, 'https':…}
        dict that the requests library expects, defaulting to the http scheme."""
        item = item.strip()
        if not item.startswith("http"):
            item = "http://" + item
        return {"http": item, "https": item}


__all__ = ['Identity', 'IdentityRotator', 'OS_LENS', 'ProxyPool', 'UA_POOL']