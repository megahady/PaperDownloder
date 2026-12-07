"""Platform + generic helpers (config dirs, browser open, jitter)."""

import os
import sys
import json
import random
import shutil
import platform
import webbrowser

try:
    import platformdirs
except Exception:  # pragma: no cover
    platformdirs = None

__version__ = "2.0.0"

IS_MAC = sys.platform.startswith("darwin")

IS_WIN = sys.platform.startswith("win")

IS_LINUX = sys.platform.startswith("linux")

def user_config_dir():
    """Return the per-user configuration directory (where config.json and the
    downloads registry live), honouring platformdirs when available and
    otherwise falling back to OS conventions (APPDATA / ~/Library / ~/.config)."""
    if platformdirs is not None:
        try:
            return platformdirs.user_config_dir("paperfetch")
        except Exception:
            pass
    if IS_WIN:
        return os.path.join(os.environ.get("APPDATA", os.path.expanduser("~")), "PaperFetch")
    if IS_MAC:
        return os.path.join(os.path.expanduser("~"), "Library", "Application Support", "PaperFetch")
    return os.path.join(os.path.expanduser("~"), ".config", "paperfetch")

def user_downloads_dir():
    """Return the user's default downloads folder, used as the starting point
    for browser driven downloads and manual hand-off folders."""
    if platformdirs is not None:
        try:
            return platformdirs.user_downloads_dir()
        except Exception:
            pass
    if IS_WIN:
        return os.path.join(os.path.expanduser("~"), "Downloads")
    return os.path.join(os.path.expanduser("~"), "Downloads")

def discover_firefox():
    """Return a usable Firefox executable path for this platform, or None."""
    try:
        from shutil import which
    except Exception:
        which = None
    candidates = []
    if which:
        found = which("firefox")
        if found:
            candidates.append(found)
    if IS_MAC:
        candidates.append("/Applications/Firefox.app/Contents/MacOS/firefox")
        candidates.append(os.path.expanduser("~/Applications/Firefox.app/Contents/MacOS/firefox"))
    if IS_WIN:
        for base in [os.path.expandvars(r"%PROGRAMFILES%"), os.path.expandvars(r"%PROGRAMFILES(X86)%"), os.path.expandvars(r"%LOCALAPPDATA%")]:
            if base:
                candidates.append(os.path.join(base, "Mozilla Firefox", "firefox.exe"))
    if IS_LINUX:
        candidates += ["/usr/bin/firefox", "/snap/bin/firefox", "/usr/local/bin/firefox"]
    for c in candidates:
        if c and os.path.exists(c):
            return c
    return None

def discover_geckodriver():
    """Return geckodriver from PATH, Selenium Manager default, or known paths."""
    try:
        from shutil import which
        found = which("geckodriver")
        if found:
            return found
    except Exception:
        pass
    if IS_WIN:
        for base in [os.path.expanduser("~"), r"C:\Program Files", r"C:\Program Files(x86)"]:
            p = os.path.join(base, "geckodriver.exe")
            if os.path.exists(p):
                return p
    return None

def reveal_in_filemanager(path):
    """Open the parent folder / native file manager for *path*."""
    path = os.path.abspath(path)
    if IS_MAC:
        os.system('open -R "%s"' % path.replace('"', '\\"'))
    elif IS_WIN:
        os.system('explorer /select,"%s"' % path)
    else:
        folder = os.path.dirname(path) or "."
        os.system('xdg-open "%s"' % folder.replace('"', '\\"'))

def open_url(url):
    """Open a URL in the system default web browser (used for 'open paper page'
    and manual Sci-Hub fallbacks)."""
    webbrowser.open(url)

def is_pdf_bytes(data):
    """True when the buffer begins with the %PDF magic bytes, i.e. it is a
    real PDF rather than an error/CAPTCHA HTML page."""
    if not data:
        return False
    head = data[:256]
    return head.startswith(b"%PDF")

def random_int(lo, hi):
    """Uniform random integer in [lo, hi], used for request/identity jitter."""
    return random.randint(int(lo), int(hi))

def jitter(base, fraction=0.2):
    """base * (1 +/- fraction), never negative."""
    return max(0.0, base * (1 + random.uniform(-fraction, fraction)))


__all__ = ['IS_LINUX', 'IS_MAC', 'IS_WIN', '__version__', 'discover_firefox', 'discover_geckodriver', 'is_pdf_bytes', 'jitter', 'open_url', 'random_int', 'reveal_in_filemanager', 'user_config_dir', 'user_downloads_dir']