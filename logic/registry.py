"""Persistent download registry backed by SQLite (lib/papers.db)."""
import os
from .doi import clean_doi
from . import db


def load_download_registry():
    """Return dict-like mapping doi_lower -> {path, title, registered} for compatibility."""
    papers = db.get_all_papers()
    reg = {}
    for p in papers:
        doi = (p.get("doi") or "").strip().lower()
        if not doi:
            continue
        fp = p.get("file_path_abs") or ""
        if fp and not os.path.exists(fp):
            continue
        reg[doi] = {
            "path": fp,
            "title": p.get("title") or "",
            "registered": p.get("added_at") or "",
        }
    return reg


def save_download_registry(reg):
    """No-op for SQLite backend (kept for compatibility)."""
    pass


def register_download(doi, path, title="", authors="", year="", journal="", abstract="", keywords="", work_type="", status="downloaded", source_folder=""):
    doi_c = clean_doi(doi)
    if not doi_c:
        return
    db.upsert_paper(
        doi=doi_c,
        title=title or "",
        authors=authors or "",
        year=year or "",
        journal=journal or "",
        abstract=abstract or "",
        keywords=keywords or "",
        work_type=work_type or "",
        file_path=path or "",
        status=status,
        source_folder=source_folder or "",
    )


def registry_with_existing_files():
    return load_download_registry()


def download_registry_path():
    """Return DB path for info."""
    from .config import LIB_DIR
    return os.path.join(LIB_DIR, "papers.db")


__all__ = ['download_registry_path', 'load_download_registry', 'register_download', 'registry_with_existing_files', 'save_download_registry']