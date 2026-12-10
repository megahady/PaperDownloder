"""QThread workers for bulk/single/enrich/finder runs."""

import os
import time
import traceback

from pathlib import Path

from dataclasses import dataclass, field, asdict


try:
    import PyQt5
    from PyQt5.QtCore import pyqtSignal, QThread
except Exception:  # pragma: no cover
    PyQt5 = None
    pyqtSignal = QThread = None

from logic.engine import DownloadSession, classify_batch, download_paper
from logic.crossref import crossref_title_by_doi
from logic.doi import clean_doi, extract_record_doi
from logic.parsers import detect_publisher_from_doi, extract_title_and_authors
from logic.registry import register_download, registry_with_existing_files
from logic.report import summarize, save_attempts_csv
from logic.finder import run_finder_pipeline
from logic.http import HTTPClient
from logic.scihub import check_mirrors
from logic.config import LIB_DIR
from .signals import WorkerSignals


def _record_meta(record):
    """Extract (title, authors, year, journal, abstract, keywords) dict from a
    parsed reference record, tolerating the many field names in use."""
    try:
        title, authors = extract_title_and_authors(record)
    except Exception:
        title, authors = "", ""
    if not isinstance(record, dict):
        return {"title": title, "authors": authors, "year": "", "journal": "",
                "abstract": "", "keywords": ""}
    def pick(*keys):
        for k in keys:
            v = record.get(k)
            if isinstance(v, list):
                v = "; ".join(str(x).strip() for x in v if str(x).strip())
            if v not in (None, ""):
                return str(v).strip()
        return ""
    year = pick("year", "Year", "YEAR", "PY", "Y1", "date", "issued", "publication_year")
    journal = pick("journal", "Journal", "journal_name", "JO", "JF", "T2", "publisher", "venue")
    abstract = pick("abstract", "Abstract", "AB", "summary")
    keywords = pick("keywords", "Keywords", "KW", "keyword", "tags")
    return {"title": title or "", "authors": authors or "", "year": year,
            "journal": journal, "abstract": abstract, "keywords": keywords}


def _save_access_log(config, session, emit):
    """Persist this run's structured retrieval attempts (channel/mirror audit)."""
    try:
        if not config.get("evaluation_log", True):
            return
        attempts = session.attempts.to_dicts()
        if not attempts:
            return
        logs_dir = os.path.join(LIB_DIR, "logs")
        os.makedirs(logs_dir, exist_ok=True)
        path = os.path.join(
            logs_dir,
            "access_log_" + time.strftime("%Y%m%d_%H%M%S") + ".csv",
        )
        count = save_attempts_csv(attempts, path)
        emit(f"[i] Access log: {count} attempts -> {path}")
    except Exception as error:
        emit(f"[!] Could not save access log: {error}")

class TitleEnrichWorker(QThread):
    """Background: fetch the exact CrossRef title for each scanned DOI and
    emit {doi -> title} so the results table is upgraded in place."""

    titles_found = pyqtSignal(str, str)
    finished_all = pyqtSignal()

    def __init__(self, dois, parent=None):
        """Hold the DOI list to enrich and the stop flag."""
        super().__init__(parent)
        self.dois = list(dois)
        self.stop_requested = False

    def run(self):
        """Resolve each DOI's exact CrossRef title and emit it as found,
        honouring the stop flag; finished_all fires at the end."""
        try:
            for doi in self.dois:
                if self.stop_requested:
                    break
                title = crossref_title_by_doi(doi)
                if title:
                    self.titles_found.emit(doi, title)
        except Exception:
            pass
        finally:
            self.finished_all.emit()

class ScanWorker(QThread):
    """Scan a folder for PDFs off the UI thread.

    Emits progress while reading files and resolving DOI metadata online, then
    the resulting row list. Keeps the window responsive during network lookups.
    """

    progress = pyqtSignal(int, int, str)
    scanned = pyqtSignal(list)
    failed = pyqtSignal(str)

    def __init__(self, folder, enrich=True, rename_to_doi=False, parent=None):
        """Store the folder to scan, whether to resolve metadata online, and
        whether identified PDFs should be renamed to their DOI."""
        super().__init__(parent)
        self.folder = folder
        self.enrich = bool(enrich)
        self.rename_to_doi = bool(rename_to_doi)

    def run(self):
        """Run the scan, forwarding progress and emitting the rows."""
        try:
            from logic.pdf import scan_pdf_folder

            def report(done, total, message):
                self.progress.emit(int(done), int(total), str(message))

            rows = scan_pdf_folder(
                self.folder, enrich=self.enrich, progress=report,
                rename_to_doi=self.rename_to_doi)
            self.scanned.emit(rows)
        except Exception as e:
            self.failed.emit(str(e) + "\n" + traceback.format_exc())


class MetadataRefreshWorker(QThread):
    """Re-resolve every library DOI's metadata online, off the UI thread."""

    progress = pyqtSignal(int, int, str)
    done = pyqtSignal(int)
    failed = pyqtSignal(str)

    def __init__(self, only_damaged=False, parent=None):
        """Store whether to restrict the refresh to damaged titles."""
        super().__init__(parent)
        self.only_damaged = bool(only_damaged)

    def run(self):
        """Resolve DOIs via CrossRef and report how many rows were updated."""
        try:
            from logic.pdf import refresh_library_metadata

            def report(done, total, message):
                self.progress.emit(int(done), int(total), str(message))

            updated = refresh_library_metadata(
                progress=report, only_damaged=self.only_damaged)
            self.done.emit(updated)
        except Exception as e:
            self.failed.emit(str(e) + "\n" + traceback.format_exc())


class KeywordAnalysisWorker(QThread):
    """Run deep keyword analysis over the library (or a subset) off the UI thread."""

    progress = pyqtSignal(int, int, str)
    done = pyqtSignal(dict)
    failed = pyqtSignal(str)

    def __init__(self, rows=None, parent=None):
        """Store the rows to analyze (defaults to the whole catalog)."""
        super().__init__(parent)
        self.rows = list(rows or [])
        self.stop_requested = False

    def request_stop(self):
        """Ask the analysis loop to stop before the next paper."""
        self.stop_requested = True

    def run(self):
        """Analyze and persist keywords, then emit a summary dict."""
        try:
            from logic.keywords import analyze_papers
            from logic import db

            rows = self.rows or db.get_all_papers()

            def report(done, total, message):
                self.progress.emit(int(done), int(total), str(message))

            summary = analyze_papers(rows, progress=report,
                                     stop=lambda: self.stop_requested)
            self.done.emit(summary)
        except Exception as e:
            self.failed.emit(str(e) + "\n" + traceback.format_exc())


class VisualAbstractWorker(QThread):
    """Search for and download one journal paper's graphical abstract."""

    progress = pyqtSignal(int, int, str)
    done = pyqtSignal(dict)
    failed = pyqtSignal(str)

    def __init__(self, row, download_dir, config=None, parent=None):
        """Store the paper row, where visual abstracts live, and app config."""
        super().__init__(parent)
        self.row = dict(row or {})
        self.download_dir = download_dir
        self.config = config

    def run(self):
        """Run the best-effort lookup and emit the result dict."""
        try:
            from logic.visual_abstract import download_visual_abstract
            from logic.http import HTTPClient

            http = HTTPClient(self.config) if self.config is not None else None
            result = download_visual_abstract(
                self.row, self.download_dir, http=http,
                progress=lambda msg: self.progress.emit(0, 0, str(msg)))
            self.done.emit(result)
        except Exception as e:
            self.failed.emit(str(e) + "\n" + traceback.format_exc())


class BulkWorker(QThread):
    """Runs the whole list download (classify → order → download) off the UI
    thread, emitting progress/log/result signals for the table and charts.

    Rows marked *skip_dois* are not downloaded again — they surface as
    'already downloaded' results using the registry's existing file paths,
    so the table stays aligned with the input record order."""

    def __init__(self, path, records, config, skip_dois=None):
        """Store the input list, config and the set of DOIs to skip."""
        super().__init__()
        self.path = path
        self.records = records
        self.config = config
        self.skip_dois = set(skip_dois or ())
        self.signals = WorkerSignals()
        self.stop_requested = False

    def run(self):
        """Orchestrate a bulk run: OA pre-classification, reorder the list
        (not-OA first → unknown → OA), then download each paper — skipping the
        already-downloaded set with a kept-existing-file result — and finally
        emit the summary."""
        try:
            session = DownloadSession(self.config)
            session.is_bulk = True

            def emit(msg):
                """Forward a log line to the GUI."""
                self.signals.log.emit(msg)

            total = len(self.records)
            self.signals.progress.emit(0, total)

            def oa_classified(doi, verdict):
                """Sync the OA column for every row carrying this DOI the
                moment its pre-classification verdict arrives."""
                for i, rec in enumerate(self.records):
                    if extract_record_doi(rec) == doi:
                        self.signals.oa_updated.emit(i, verdict)

            classify_batch(session, self.records, emit, on_classified=oa_classified)

            # Download order: classified not-OA first (Sci-Hub route), then
            # unknown (full mixed pipeline), then OA papers (OA experiments).
            def bucket(rec):
                """Sort key for download order: 0=not-OA, 1=unknown, 2=OA."""
                v = session.oa_map.get(extract_record_doi(rec))
                return 0 if v is False else (1 if v is None else 2)

            order = sorted(range(len(self.records)), key=lambda i: bucket(self.records[i]))
            self.signals.reordered.emit(list(order))
            new_pos_of = {orig: new for new, orig in enumerate(order)}

            results = []
            if self.skip_dois:
                known = registry_with_existing_files()
            else:
                known = {}
            for new_i, orig_i in enumerate(order):
                rec = self.records[orig_i]
                if self.stop_requested:
                    self.signals.log.emit("[i] Stopped by user.")
                    break
                self.signals.progress.emit(new_i + 1, total)
                emit(f"\n── {new_i + 1}/{total} ──")
                rec_doi = extract_record_doi(rec)
                if self.skip_dois and rec_doi and clean_doi(rec_doi).lower() in self.skip_dois:
                    title, authors = extract_title_and_authors(rec)
                    info = known.get(clean_doi(rec_doi).lower(), {})
                    res = {"title": title, "authors": authors, "doi": rec_doi,
                           "publisher": detect_publisher_from_doi(rec_doi) if rec_doi else "Unknown",
                           "status": "downloaded", "detail": "already downloaded — kept existing file",
                           "file": info.get("path"), "location": info.get("path"),
                           "captcha": False, "open_access": None}
                    results.append(res)
                    self.signals.result.emit(new_pos_of[orig_i], res)
                    continue
                try:
                    res = download_paper(session, rec, emit)
                    if res.get("status") == "downloaded" and res.get("file"):
                        meta = _record_meta(rec)
                        register_download(
                            res.get("doi"), res["file"], res.get("title") or meta["title"],
                            authors=meta["authors"], year=meta["year"], journal=meta["journal"],
                            abstract=meta["abstract"], keywords=meta["keywords"],
                            status="downloaded", source_folder=self.config.download_dir(),
                        )
                except Exception as e:
                    title, authors = extract_title_and_authors(rec)
                    res = {"title": title, "authors": authors,
                           "doi": extract_record_doi(rec), "publisher": "Unknown",
                           "status": "failed", "detail": f"unexpected error: {e}", "file": None,
                           "captcha": False}
                results.append(res)
                self.signals.result.emit(new_pos_of[orig_i], res)
            self.signals.progress.emit(total, total)
            _save_access_log(self.config, session, emit)
            self.signals.finished.emit(summarize([r for r in results]))
        except Exception as e:
            self.signals.failed.emit(str(e) + "\n" + traceback.format_exc())

class SingleWorker(QThread):
    """Downloads one paper off the UI thread and reports the single result."""

    def __init__(self, record, config):
        """Store the single record + config and prepare the signal bundle."""
        super().__init__()
        self.record = record
        self.config = config
        self.signals = WorkerSignals()
        self.stop_requested = False

    def run(self):
        """Classify + download one paper, register it in the persistent
        registry on success, then emit result/progress/finished."""
        try:
            session = DownloadSession(self.config)

            def emit(msg):
                """Forward a log line to the GUI."""
                self.signals.log.emit(msg)

            self.signals.progress.emit(0, 1)
            res = download_paper(session, self.record, emit)
            if res.get("status") == "downloaded" and res.get("file"):
                meta = _record_meta(self.record)
                register_download(
                    res.get("doi"), res["file"], res.get("title") or meta["title"],
                    authors=meta["authors"], year=meta["year"], journal=meta["journal"],
                    abstract=meta["abstract"], keywords=meta["keywords"],
                    status="downloaded", source_folder=self.config.download_dir(),
                )
            self.signals.result.emit(0, res)
            self.signals.progress.emit(1, 1)
            _save_access_log(self.config, session, emit)
            self.signals.finished.emit(summarize([res]))
        except Exception as e:
            self.signals.failed.emit(str(e) + "\n" + traceback.format_exc())

class FinderWorker(QThread):
    """Runs the finder pipeline off the UI thread."""

    def __init__(self, args):
        """Store the finder argument dict and prepare the signal bundle."""
        super().__init__()
        self.args = args
        self.signals = WorkerSignals()
        self.stop_requested = False

    def run(self):
        """Run the finder pipeline with the stored args, emitting the paper
        list (as dicts) and a completion summary."""
        try:
            papers = run_finder_pipeline(
                question=self.args["question"],
                databases=self.args["databases"],
                year_from=self.args["year_from"],
                year_to=self.args["year_to"],
                open_access_only=self.args["open_access_only"],
                max_results=self.args["max_results"],
                download_fulltext=self.args["download_fulltext"],
                out_dir=Path(self.args["out_dir"]),
                api_ieee=self.args["api_ieee"],
                api_elsevier=self.args["api_elsevier"],
                email=self.args["email"],
                emit=lambda m: self.signals.log.emit(m),
            )
            if self.stop_requested:
                self.signals.log.emit("[i] Finder stopped by user.")
            payload = {"papers": [asdict(p) for p in papers]}
            self.signals.result.emit(0, payload)
            self.signals.finished.emit({"total": len(papers)})
        except Exception as e:
            self.signals.failed.emit(str(e) + "\n" + traceback.format_exc())


class MirrorCheckWorker(QThread):
    """Probe Sci-Hub mirrors off the UI thread and report reachability.

    Emits one log line per mirror and a final list of MirrorHealth dicts so the
    main window can persist ``scihub_health`` and show a summary.
    """

    log = pyqtSignal(str)
    finished_all = pyqtSignal(list)

    def __init__(self, config, mirrors=None, parent=None):
        """Store the config + optional explicit mirror list."""
        super().__init__(parent)
        self.config = config
        self.mirrors = list(mirrors or [])
        self.stop_requested = False

    def run(self):
        """Probe mirrors and emit the health payload."""
        try:
            http = HTTPClient(self.config)
            results = check_mirrors(http, self.mirrors,
                                    emit=lambda m: self.log.emit(m))
            payload = [h.as_dict() if hasattr(h, "as_dict") else dict(h)
                       for h in results]
        except Exception as error:
            self.log.emit(f"[!] Mirror check failed: {error}")
            payload = []
        self.finished_all.emit(payload)


class AIAnalysisWorker(QThread):
    """Send a library task to an OpenAI-compatible model off the UI thread."""

    log = pyqtSignal(str)
    progress = pyqtSignal(int, int, str)
    row_updated = pyqtSignal(object, str)
    done = pyqtSignal(dict)
    failed = pyqtSignal(str)

    def __init__(self, records, client, batch_size=12, max_keywords=12,
                 instructions="", apply=True, parent=None):
        """Store the prepared records + client + task options."""
        super().__init__(parent)
        self.records = list(records or [])
        self.client = client
        self.batch_size = int(batch_size)
        self.max_keywords = int(max_keywords)
        self.instructions = instructions or ""
        self.apply = bool(apply)
        self.stop_requested = False

    def request_stop(self):
        """Ask the batch loop to stop before the next paper."""
        self.stop_requested = True

    def run(self):
        """Run keyword refinement and emit progress, updates and a summary."""
        try:
            from logic.ai import refine_keywords

            def report(done, total, message):
                self.progress.emit(int(done), int(total), str(message))

            def update(record, keywords, changed):
                if changed:
                    self.row_updated.emit(record.get("id"), keywords)

            summary = refine_keywords(
                self.records, self.client, batch_size=self.batch_size,
                max_keywords=self.max_keywords, instructions=self.instructions,
                apply=self.apply, progress=report,
                stop=lambda: self.stop_requested, on_update=update)
            self.done.emit(summary)
        except Exception as e:
            self.failed.emit(str(e) + "\n" + traceback.format_exc())


__all__ = ['AIAnalysisWorker', 'BulkWorker', 'FinderWorker', 'MetadataRefreshWorker',
           'MirrorCheckWorker', 'ScanWorker', 'SingleWorker', 'TitleEnrichWorker',
           'KeywordAnalysisWorker', 'VisualAbstractWorker']