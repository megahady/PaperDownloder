"""Sci-Hub mirror management + access telemetry.

Centralises the mirror list, live mirror discovery, per-mirror health probes
and a thread-safe attempt log. The download engine uses this module for
retrieval; the UI uses it for the "Check mirrors" action and for exporting the
access log.

This module does not implement any new bypass technique. It organises the
existing HTTP/browser channels and records what happened per mirror, which is
what an authorized publisher-access evaluation needs in order to compare
channels, mirrors and publisher responses.
"""

from __future__ import annotations

import re
import threading
import time

from dataclasses import dataclass, field, asdict
from urllib.parse import urlsplit

try:
    from bs4 import BeautifulSoup
except Exception:  # pragma: no cover
    BeautifulSoup = None

from .doi import is_active_challenge

DISCOVERY_URL = "https://www.sci-hub.pub/"

# Mirrors known to have served the project. Discovery adds live ones on top.
DEFAULT_MIRRORS = [
    "https://sci-hub.ru",
    "https://sci-hub.st",
    "https://sci-hub.se",
    "https://sci-hub.ee",
    "https://sci-hub.ren",
    "https://sci-hub.su",
    "https://sci-hub.box",
    "https://sci-hub.red",
    "https://sci-hub.al",
    "https://sci-hub.mk",
    "https://sci-hub.lu",
    "https://sci-hub.shop",
    "https://sci-hub.vg",
]

_MIRROR_RE = re.compile(r"^https?://[^/]*sci-?hub[^/]*", re.I)
_HREF_RE = re.compile(r"https?://[^\s\"'<>]*sci-?hub[^\s\"'<>]*", re.I)


def normalize_mirror(url):
    """Return a clean ``scheme://host[:port]`` mirror URL (no path/slash)."""
    if not url:
        return ""
    text = str(url).strip()
    if text.startswith("//"):
        text = "https:" + text
    elif not re.match(r"^https?://", text, re.I):
        text = "https://" + text
    parts = urlsplit(text)
    if not parts.netloc:
        return ""
    return f"{parts.scheme}://{parts.netloc}".rstrip("/")


def combine_mirrors(*sources):
    """Merge mirror lists, normalise them, drop blanks/duplicates, keep order."""
    seen = set()
    merged = []
    for source in sources:
        for raw in source or []:
            mirror = normalize_mirror(raw)
            key = mirror.lower()
            if not mirror or not _MIRROR_RE.match(mirror):
                continue
            if key in seen:
                continue
            seen.add(key)
            merged.append(mirror)
    return merged


def discover_mirrors(http, emit=None, timeout=20):
    """Fetch the public mirror index and return live Sci-Hub links.

    Returns an empty list on failure; callers merge the result with their
    configured/default lists so discovery can only add mirrors, never remove
    working ones.
    """
    if http is None:
        return []
    try:
        response = http.get(DISCOVERY_URL, timeout=timeout)
        if response is None:
            return []
        text = getattr(response, "text", "") or ""
        found = []
        if BeautifulSoup is not None:
            soup = BeautifulSoup(text, "html.parser")
            for anchor in soup.find_all("a", href=True):
                href = (anchor.get("href") or "").strip()
                if "hub" in href.lower():
                    found.append(href)
        if not found:
            found = _HREF_RE.findall(text)
        mirrors = combine_mirrors(found)
        if emit:
            emit(f"[i] Sci-Hub discovery: {len(mirrors)} live mirror(s) found.")
        return mirrors
    except Exception as error:
        if emit:
            emit(f"[!] Sci-Hub discovery failed: {error}")
        return []


@dataclass
class MirrorHealth:
    """Result of probing one mirror's landing page."""

    mirror: str = ""
    reachable: bool = False
    status: int = 0
    challenge: bool = False
    latency_ms: int = 0
    detail: str = ""
    checked_at: str = field(default_factory=lambda: time.strftime("%Y-%m-%d %H:%M:%S"))

    def as_dict(self):
        return asdict(self)


def probe_mirror(http, mirror, timeout=15):
    """Probe one mirror and classify reachability, status, latency, challenge."""
    mirror = normalize_mirror(mirror)
    health = MirrorHealth(mirror=mirror)
    started = time.monotonic()
    try:
        response = http.get(mirror, timeout=timeout)
        health.latency_ms = int((time.monotonic() - started) * 1000)
        if response is None:
            health.detail = "no response"
            return health
        health.status = int(getattr(response, "status_code", 0) or 0)
        health.reachable = health.status in (200, 301, 302, 403)
        text = getattr(response, "text", "") or ""
        health.challenge = bool(is_active_challenge(text[:8192]))
        if health.challenge:
            health.detail = "challenge"
        elif health.reachable:
            health.detail = "ok"
        else:
            health.detail = f"HTTP {health.status}"
    except Exception as error:
        health.latency_ms = int((time.monotonic() - started) * 1000)
        health.detail = str(error)
    return health


def check_mirrors(http, mirrors=None, emit=None, timeout=15):
    """Probe every target mirror and return a list of ``MirrorHealth``.

    If *mirrors* is empty the built-in default list is used. Configured/discovered
    mirrors are not silently padded with the defaults, so the caller controls
    exactly what is probed.
    """
    targets = combine_mirrors(mirrors) if mirrors else list(DEFAULT_MIRRORS)
    results = []
    for mirror in targets:
        if emit:
            emit(f"[i] Probing {mirror} ...")
        health = probe_mirror(http, mirror, timeout=timeout)
        results.append(health)
        state = "OK" if health.reachable and not health.challenge else (
            "CHALLENGE" if health.challenge else "FAIL")
        if emit:
            emit(f"    {state} · {health.status or '—'} · {health.latency_ms} ms · {health.detail}")
    return results


@dataclass
class Attempt:
    """One retrieval attempt, for channel/mirror comparison and audit."""

    doi: str = ""
    channel: str = ""          # scihub_http | scihub_browser | unpaywall | aggregator | publisher | browser | manual | pipeline
    tier: str = ""
    mirror: str = ""
    outcome: str = ""          # pdf | captcha | no_pdf | blocked | no_response | error | downloaded | failed | …
    http_status: int = 0
    challenge: bool = False
    duration_ms: int = 0
    detail: str = ""
    timestamp: str = field(default_factory=lambda: time.strftime("%Y-%m-%d %H:%M:%S"))

    def as_dict(self):
        return asdict(self)


class AttemptLog:
    """Thread-safe, bounded, ordered log of retrieval attempts."""

    def __init__(self, limit=20000):
        self._items = []
        self._limit = int(limit)
        self._lock = threading.Lock()

    def record(self, **kwargs):
        """Append one attempt from keyword fields (ignores unknown keys)."""
        fields = Attempt.__dataclass_fields__
        payload = {k: v for k, v in kwargs.items() if k in fields}
        attempt = Attempt(**payload)
        with self._lock:
            self._items.append(attempt)
            if len(self._items) > self._limit:
                self._items = self._items[-self._limit:]
        return attempt

    def items(self):
        """Return a copy of the attempts in insertion order."""
        with self._lock:
            return list(self._items)

    def to_dicts(self):
        return [attempt.as_dict() for attempt in self.items()]

    def clear(self):
        with self._lock:
            self._items.clear()

    def __len__(self):
        with self._lock:
            return len(self._items)


def summarize_attempts(attempts):
    """Count attempts by outcome, channel and mirror (for reports/cards)."""
    summary = {"total": 0, "by_outcome": {}, "by_channel": {}, "by_mirror": {}}
    for attempt in attempts or []:
        row = attempt.as_dict() if hasattr(attempt, "as_dict") else dict(attempt)
        summary["total"] += 1
        for key, bucket in (("outcome", "by_outcome"),
                            ("channel", "by_channel"),
                            ("mirror", "by_mirror")):
            value = row.get(key) or "—"
            summary[bucket][value] = summary[bucket].get(value, 0) + 1
    return summary


def channel_from_detail(detail):
    """Infer the channel that produced a final result from its detail string."""
    text = (detail or "").lower()
    if "sci-hub" in text or "scihub" in text:
        return "scihub"
    if "unpaywall" in text:
        return "unpaywall"
    if "aggregator" in text:
        return "aggregator"
    if "science direct" in text or "sciencedirect" in text:
        return "sciencedirect"
    if "human handoff" in text or "manual" in text:
        return "manual"
    if "firefox" in text or "browser" in text:
        return "browser"
    if "publisher" in text:
        return "publisher"
    return "pipeline"


__all__ = [
    'Attempt', 'AttemptLog', 'DEFAULT_MIRRORS', 'DISCOVERY_URL', 'MirrorHealth',
    'channel_from_detail', 'check_mirrors', 'combine_mirrors', 'discover_mirrors',
    'normalize_mirror', 'probe_mirror', 'summarize_attempts',
]
