"""SQLite storage for organized papers (replaces JSON registry). DB lives in lib/, paths relative to code root."""
import os
import sqlite3
from datetime import datetime, timezone
from .config import LIB_DIR, CODE_ROOT
from .doi import clean_doi


def _db_path():
    os.makedirs(LIB_DIR, exist_ok=True)
    return os.path.join(LIB_DIR, "papers.db")


def _connect():
    path = _db_path()
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    conn = _connect()
    try:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS papers (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                doi TEXT UNIQUE,
                title TEXT,
                authors TEXT,
                year TEXT,
                journal TEXT,
                abstract TEXT,
                keywords TEXT,
                work_type TEXT,
                file_path TEXT,
                added_at TEXT,
                status TEXT,
                source_folder TEXT
            )
        """)
        # Older catalogs predate work_type (CrossRef document type).
        cols = {row[1] for row in conn.execute("PRAGMA table_info(papers)")}
        if "work_type" not in cols:
            conn.execute("ALTER TABLE papers ADD COLUMN work_type TEXT")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_papers_doi ON papers(doi)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_papers_title ON papers(title)")
        conn.commit()
    finally:
        conn.close()


def _relpath(p):
    if not p:
        return ""
    try:
        return os.path.relpath(os.path.abspath(p), CODE_ROOT)
    except Exception:
        return p


def _abspath(p):
    if not p:
        return ""
    if os.path.isabs(p):
        return p
    return os.path.abspath(os.path.join(CODE_ROOT, p))


FIELDS = ["title", "authors", "year", "journal", "abstract", "keywords",
          "work_type", "file_path", "status", "source_folder"]


def upsert_paper(doi=None, title="", authors="", year="", journal="", abstract="", keywords="", work_type="", file_path="", status="downloaded", source_folder=""):
    """Insert or update one paper. Existing non-empty metadata is preserved
    when a later scan only knows the title/path (so abstracts aren't wiped)."""
    init_db()
    doi_key = clean_doi(doi).lower() if doi else ""
    rel = _relpath(file_path) if file_path else ""
    if not doi_key and not rel:
        return False
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    incoming = {
        "title": title or "", "authors": authors or "", "year": year or "",
        "journal": journal or "", "abstract": abstract or "", "keywords": keywords or "",
        "work_type": work_type or "", "file_path": rel, "status": status or "",
        "source_folder": source_folder or "",
    }
    conn = _connect()
    try:
        row = None
        if doi_key:
            row = conn.execute("SELECT * FROM papers WHERE doi = ?", (doi_key,)).fetchone()
        if row is None and rel:
            row = conn.execute("SELECT * FROM papers WHERE file_path = ?", (rel,)).fetchone()
        if row is not None:
            existing = dict(row)
            merged = {}
            for field in FIELDS:
                new_val = incoming.get(field)
                merged[field] = new_val if new_val not in (None, "") else (existing.get(field) or "")
            conn.execute("""
                UPDATE papers SET title=?, authors=?, year=?, journal=?, abstract=?,
                    keywords=?, work_type=?, file_path=?, status=?, source_folder=? WHERE id=?
            """, (merged["title"], merged["authors"], merged["year"], merged["journal"],
                  merged["abstract"], merged["keywords"], merged["work_type"],
                  merged["file_path"], merged["status"], merged["source_folder"], row["id"]))
            conn.commit()
            return True
        conn.execute("""
            INSERT INTO papers (doi, title, authors, year, journal, abstract,
                keywords, work_type, file_path, added_at, status, source_folder)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (doi_key or None, incoming["title"], incoming["authors"], incoming["year"],
              incoming["journal"], incoming["abstract"], incoming["keywords"],
              incoming["work_type"], incoming["file_path"], now, incoming["status"],
              incoming["source_folder"]))
        conn.commit()
        return True
    except sqlite3.IntegrityError:
        conn.rollback()
        if doi_key:
            conn.execute("""
                UPDATE papers SET title=?, authors=?, year=?, journal=?, abstract=?,
                    keywords=?, work_type=?, file_path=?, status=?, source_folder=? WHERE doi=?
            """, (incoming["title"], incoming["authors"], incoming["year"], incoming["journal"],
                  incoming["abstract"], incoming["keywords"], incoming["work_type"],
                  incoming["file_path"], incoming["status"], incoming["source_folder"], doi_key))
            conn.commit()
            return True
        return False
    finally:
        conn.close()


def get_all_papers():
    init_db()
    conn = _connect()
    try:
        cur = conn.execute("SELECT * FROM papers ORDER BY added_at DESC")
        rows = cur.fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["file_path_abs"] = _abspath(d.get("file_path") or "")
            out.append(d)
        return out
    finally:
        conn.close()


def get_paper_by_doi(doi):
    init_db()
    doi_key = clean_doi(doi).lower() if doi else ""
    if not doi_key:
        return None
    conn = _connect()
    try:
        cur = conn.execute("SELECT * FROM papers WHERE doi = ?", (doi_key,))
        r = cur.fetchone()
        if not r:
            return None
        d = dict(r)
        d["file_path_abs"] = _abspath(d.get("file_path") or "")
        return d
    finally:
        conn.close()


def delete_paper(doi):
    init_db()
    doi_key = clean_doi(doi).lower() if doi else ""
    if not doi_key:
        return False
    conn = _connect()
    try:
        conn.execute("DELETE FROM papers WHERE doi = ?", (doi_key,))
        conn.commit()
        return True
    finally:
        conn.close()


def delete_paper_by_id(paper_id):
    """Delete one catalog row by its primary key (works for DOI-less rows).

    Returns True when a row was actually removed."""
    if paper_id is None:
        return False
    init_db()
    conn = _connect()
    try:
        cur = conn.execute("DELETE FROM papers WHERE id = ?", (paper_id,))
        conn.commit()
        return cur.rowcount > 0
    finally:
        conn.close()


def update_paper_keywords(paper_id, keywords):
    """Replace the keywords for one catalog row (by primary key)."""
    if paper_id is None:
        return False
    init_db()
    conn = _connect()
    try:
        cur = conn.execute("UPDATE papers SET keywords = ? WHERE id = ?",
                           (keywords or "", paper_id))
        conn.commit()
        return cur.rowcount > 0
    finally:
        conn.close()


def mark_paper_missing(paper_id):
    """Mark one catalog row as missing, e.g. after its PDF was deleted from disk."""
    if paper_id is None:
        return False
    init_db()
    conn = _connect()
    try:
        conn.execute("UPDATE papers SET status = 'missing' WHERE id = ?", (paper_id,))
        conn.commit()
        return True
    finally:
        conn.close()


def clear_all_papers():
    """Remove all rows from the library (does not delete PDF files)."""
    init_db()
    conn = _connect()
    try:
        conn.execute("DELETE FROM papers")
        conn.commit()
    finally:
        conn.close()


def migrate_downloads_json():
    """One-time import of the legacy downloads.json registry into SQLite.

    The old file lives in the user config dir; once imported it is renamed to
    ``downloads.json.migrated`` so it is not re-imported. Returns the number of
    entries imported (0 when there is nothing to do)."""
    try:
        from .system import user_config_dir
        import json
        path = os.path.join(user_config_dir(), "downloads.json")
        if not os.path.isfile(path):
            return 0
        with open(path, "r", encoding="utf-8") as f:
            reg = json.load(f)
        if not isinstance(reg, dict):
            return 0
        count = 0
        for doi, info in reg.items():
            if not isinstance(info, dict):
                continue
            fp = info.get("path") or ""
            title = info.get("title") or ""
            if fp:
                upsert_paper(doi=doi, title=title, file_path=fp, status="downloaded")
                count += 1
        try:
            os.replace(path, path + ".migrated")
        except Exception:
            pass
        return count
    except Exception:
        return 0


__all__ = ['init_db', 'upsert_paper', 'get_all_papers', 'get_paper_by_doi', 'delete_paper', 'delete_paper_by_id', 'update_paper_keywords', 'mark_paper_missing', 'clear_all_papers', 'migrate_downloads_json']
