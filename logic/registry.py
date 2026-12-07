"""Persistent download registry (downloads.json)."""

import os
import json
import time

from .doi import clean_doi
from .system import user_config_dir

def download_registry_path():
    """Absolute path of the persistent downloads.json registry file."""
    return os.path.join(user_config_dir(), "downloads.json")

def load_download_registry():
    """Return the persistent {doi_lower: info} map of everything downloaded."""
    try:
        with open(download_registry_path(), "r", encoding="utf-8") as f:
            reg = json.load(f)
        return reg if isinstance(reg, dict) else {}
    except Exception:
        return {}

def save_download_registry(reg):
    """Persist the registry atomically (write tmp, then rename) so a crash
    mid-write can never corrupt the file. Failures are silent."""
    try:
        p = download_registry_path()
        os.makedirs(os.path.dirname(p), exist_ok=True)
        tmp = p + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(reg, f, indent=2)
        os.replace(tmp, p)
    except Exception:
        pass

def register_download(doi, path, title=""):
    """Record one downloaded paper so it is never fetched again."""
    doi = clean_doi(doi)
    if not doi:
        return
    reg = load_download_registry()
    reg[doi.lower()] = {
        "path": os.path.abspath(path),
        "title": title or "",
        "registered": time.strftime("%Y-%m-%d %H:%M:%S"),
    }
    save_download_registry(reg)

def registry_with_existing_files():
    """The persistent registry pruned of entries whose file no longer exists on
    disk (deleted/moved); the pruning is persisted too. Callers use this so a
    paper is only treated as already-downloaded if its file is actually there."""
    reg = load_download_registry()
    stale = [k for k, v in reg.items()
             if not (isinstance(v, dict) and v.get("path")
                     and os.path.exists(os.path.abspath(str(v.get("path")))))]
    if stale:
        for k in stale:
            reg.pop(k, None)
        save_download_registry(reg)
    return reg


__all__ = ['download_registry_path', 'load_download_registry', 'register_download', 'registry_with_existing_files', 'save_download_registry']