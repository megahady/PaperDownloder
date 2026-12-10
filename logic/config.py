"""Config persistence (JSON) and the default configuration."""

import os
import json
import random
import platform

from .system import user_config_dir, user_downloads_dir

DEFAULT_UNPAYWALL_EMAIL = "paperfetch.user@gmail.com"

# Code layout:
#   <project>/paper_tank/          PDFs (project root)
#   <project>/PaperFetch/          application (this package)
#       |- lib/                    SQLite catalog (papers.db)
#       |- logic/
#       |- ui/
#       |- Fetcher.py
#       |- README.md
# The catalog stores file paths relative to the project root. Set FETCHER_ROOT
# to relocate both paper_tank/ and lib/ under one alternate root (tests/CI).
APP_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), '..'))
_env_root = os.environ.get("FETCHER_ROOT")
if _env_root:
    CODE_ROOT = os.path.abspath(os.path.expanduser(_env_root))
    PAPER_TANK_DIR = os.path.join(CODE_ROOT, 'paper_tank')
    LIB_DIR = os.path.join(CODE_ROOT, 'lib')
else:
    CODE_ROOT = os.path.dirname(APP_ROOT)              # project root (Paper3)
    PAPER_TANK_DIR = os.path.join(CODE_ROOT, 'paper_tank')
    LIB_DIR = os.path.join(APP_ROOT, 'lib')            # PaperFetch/lib

DEFAULT_CONFIG = {
    "download_dir": "",
    "delay_min": 4.0,
    "delay_max": 8.0,
    "check_unpaywall_first": True,
    "unpaywall_email": DEFAULT_UNPAYWALL_EMAIL,
    "use_selenium": True,
    "selenium_headless": True,
    "scihub_enabled": True,
    "scihub_discover_mirrors": True,
    "scihub_oa_last_resort": True,
    "scihub_health": [],
    "evaluation_log": True,
    "firefox_path": "",
    "geckodriver_path": "",
    "firefox_profile": "",
    "proxies": [],
    "sci_hub_domains": [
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
    ],
    "theme": "light",
    "watch_dir": "",
    "human_handoff": True,
    "classify_mode": "topic",
    # AI Analysis tab (OpenAI-compatible chat-completions endpoint).
    "ai_base_url": "https://api.openai.com/v1",
    "ai_api_key": "",
    "ai_model": "gpt-4o-mini",
    "ai_batch_size": 12,
    "ai_max_keywords": 12,
    "ai_instructions": "",
    "keyword_clusters": (
        "Locomotion: gait, walking, trot, trotting, quadruped, locomotion, leg\n"
        "Control: control, controller, model predictive, mpc, stability, tracking\n"
        "Learning: learning, neural, reinforcement, deep, policy, training\n"
        "Sensing: sensor, imu, vision, perception, estimation, kalman, slam\n"
    ),
}

class Config:
    """App settings, persisted as JSON. Unknown keys are ignored on load so a
    newer config file never breaks an older version of the app."""

    def __init__(self, path=None):
        """Start from the built-in defaults, then overlay whatever is on disk
        at *path* (or the platform config dir)."""
        self.path = path or os.path.join(user_config_dir(), "config.json")
        self.data = dict(DEFAULT_CONFIG)
        self.load()

    def load(self):
        """Merge the JSON file into self.data, keeping any default keys that
        are missing or corrupt; load failures are silently ignored."""
        try:
            if os.path.exists(self.path):
                with open(self.path, "r", encoding="utf-8") as f:
                    loaded = json.load(f)
                    for k, v in DEFAULT_CONFIG.items():
                        if k in loaded:
                            self.data[k] = loaded[k]
        except Exception:
            pass

    def save(self):
        """Write the in-memory config to disk as JSON (creating the dir on
        demand); a save failure is logged, never raised."""
        try:
            os.makedirs(os.path.dirname(self.path), exist_ok=True)
            with open(self.path, "w", encoding="utf-8") as f:
                json.dump(self.data, f, indent=2, ensure_ascii=False)
        except Exception as e:
            print(f"[config] could not save: {e}")

    def __getitem__(self, key):
        """Dict-style read: cfg['key'] → value or None. """
        return self.data.get(key)

    def __setitem__(self, key, value):
        """Dict-style write: cfg['key'] = value stores immediately in memory."""
        self.data[key] = value

    def get(self, key, default=None):
        """dict.get() equivalent, so callers do not need to handle missing keys."""
        return self.data.get(key, default)

    def download_dir(self):
        """Folder where downloaded PDFs are saved — ``paper_tank/`` at the
        project root by default. A legacy ``.../paperfetch`` path from older
        versions is migrated to ``paper_tank/``; any other custom folder the
        user picked in Settings is respected."""
        d = self.data.get("download_dir") or ""
        legacy = os.path.join(user_downloads_dir(), "paperfetch")
        if d:
            abs_d = os.path.abspath(os.path.expanduser(d))
            if abs_d == os.path.abspath(legacy):
                d = ""  # stale default from the pre-paper_tank versions
            elif os.path.basename(abs_d) == "paper_tank" and \
                    abs_d != os.path.abspath(PAPER_TANK_DIR):
                d = ""  # stale paper_tank left at an old/incorrect root
        if d:
            try:
                os.makedirs(d, exist_ok=True)
                return d
            except Exception:
                pass
        # default: paper_tank under the code root
        try:
            os.makedirs(PAPER_TANK_DIR, exist_ok=True)
            self.data["download_dir"] = PAPER_TANK_DIR
            return PAPER_TANK_DIR
        except Exception:
            pass
        downloads = user_downloads_dir()
        folder = os.path.join(downloads, "paperfetch")
        try:
            os.makedirs(folder, exist_ok=True)
        except Exception:
            folder = os.path.join(os.path.expanduser("~"), "paperfetch")
            os.makedirs(folder, exist_ok=True)
        self.data["download_dir"] = folder
        return folder

    def watch_dir(self):
        """Folder to monitor for manual PDF downloads (human-session handoff)."""
        d = self.data.get("watch_dir") or ""
        if d:
            try:
                os.makedirs(d, exist_ok=True)
                return d
            except Exception:
                pass
        # Default: the user's actual Downloads folder — where browsers save.
        d = user_downloads_dir()
        try:
            os.makedirs(d, exist_ok=True)
            return d
        except Exception:
            pass
        return self.download_dir()

    def delay(self):
        """Randomized politeness delay in seconds between download attempts,
        kept within the configured [delay_min, delay_max] range."""
        lo = float(self.data.get("delay_min", 4.0))
        hi = float(self.data.get("delay_max", 8.0))
        if hi < lo:
            lo, hi = hi, lo
        return random.uniform(lo, hi)


__all__ = ['Config', 'DEFAULT_CONFIG', 'DEFAULT_UNPAYWALL_EMAIL', 'APP_ROOT', 'CODE_ROOT', 'PAPER_TANK_DIR', 'LIB_DIR']