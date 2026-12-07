"""MainWindow: simpler cross-platform PyQt5 UI with Fetch / Library / Clusters tabs."""
import os
import re
import csv
import threading
import time
from collections import defaultdict
from dataclasses import dataclass, field, asdict

try:
    import PyQt5
    from PyQt5.QtCore import Qt
    from PyQt5.QtGui import QFont, QColor
    from PyQt5.QtWidgets import (
        QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout, QLabel, QLineEdit,
        QPushButton, QTextEdit, QTableView, QHeaderView, QFileDialog, QSpinBox,
        QProgressBar, QMessageBox, QTabWidget, QAbstractItemView, QGroupBox, QPlainTextEdit,
    )
except Exception:  # pragma: no cover
    PyQt5 = None
    Qt = QFont = QColor = QApplication = QMainWindow = QWidget = QVBoxLayout = QHBoxLayout = QLabel = QLineEdit = QPushButton = QTextEdit = QTableView = QHeaderView = QFileDialog = QSpinBox = QProgressBar = QMessageBox = QTabWidget = QAbstractItemView = QGroupBox = QPlainTextEdit = None

from logic.pdf import scan_pdf_folder
from logic.report import build_text_report, save_csv
from logic.doi import clean_doi, extract_record_doi
from logic.crossref import crossref_metadata_by_doi, crossref_resolve_title, metadata_to_record
from logic.parsers import detect_publisher_from_doi, detect_publisher_from_file, parse_reference_file
from logic.registry import load_download_registry, registry_with_existing_files
from logic.system import open_url, reveal_in_filemanager, __version__
from logic.config import DEFAULT_UNPAYWALL_EMAIL
from .models import DownloadResultsModel
from .dialogs import SettingsDialog
from .workers import BulkWorker, SingleWorker

try:
    from sklearn.feature_extraction.text import TfidfVectorizer
    from sklearn.cluster import KMeans
    HAVE_SKLEARN = True
except Exception:
    HAVE_SKLEARN = False


def _normalize_doi(doi):
    if not doi:
        return ""
    return clean_doi(doi).lower().strip()


def _norm_title(s):
    return re.sub(r"[^a-z0-9 ]+", " ", (s or "").lower()).strip()


class MainWindow(QMainWindow):
    """Simpler cross-platform UI: Fetch (list+compare+download), Library (scan), Clusters (k-means)."""

    def __init__(self, config):
        super().__init__()
        self.config = config
        self.setWindowTitle(f"PaperFetch {__version__}")
        self.resize(1180, 780)
        self.worker = None
        self.busy_lock = threading.Lock()
        self.settings_dlg = SettingsDialog(config, self)

        # Fetch state
        self.fetch_records = []        # parsed records from list file
        self.fetch_recon = []          # reconciled rows for table
        self.fetch_folder = ""
        self.fetch_folder_rows = []    # rows from scanned folder

        # Library state
        self.lib_rows = []
        self.lib_folder = ""

        self._build_ui()
        self._apply_theme(config.get("theme", "dark"))

    def _build_ui(self):
        central = QWidget()
        self.setCentralWidget(central)
        outer = QVBoxLayout(central)
        outer.setContentsMargins(12, 12, 12, 12)
        outer.setSpacing(8)

        # top bar
        bar = QHBoxLayout()
        title = QLabel("PaperFetch")
        f = QFont()
        f.setPointSize(f.pointSize() + 2)
        f.setBold(True)
        title.setFont(f)
        bar.addWidget(title)
        bar.addWidget(QLabel("cross-platform downloader"))
        bar.addStretch(1)
        self.btn_settings = QPushButton("Settings")
        self.btn_settings.clicked.connect(self._open_settings)
        self.theme_btn = QPushButton("Light" if self.config.get("theme") == "dark" else "Dark")
        self.theme_btn.clicked.connect(self._toggle_theme)
        bar.addWidget(self.btn_settings)
        bar.addWidget(self.theme_btn)
        outer.addLayout(bar)

        self.tabs = QTabWidget()
        self.tabs.addTab(self._build_fetch_tab(), "Fetch")
        self.tabs.addTab(self._build_library_tab(), "Library")
        self.tabs.addTab(self._build_clusters_tab(), "Clusters")
        outer.addWidget(self.tabs, 1)

        self.status = self.statusBar()
        self.progress = QProgressBar()
        self.progress.setMaximumWidth(320)
        self.progress.setVisible(False)
        self.status.addPermanentWidget(self.progress)

    # ---------- Fetch tab ----------
    def _build_fetch_tab(self):
        w = QWidget()
        v = QVBoxLayout(w)
        v.setContentsMargins(8, 8, 8, 8)
        v.setSpacing(8)

        # add list
        g = QGroupBox("Add papers (list)")
        gl = QVBoxLayout(g)
        row = QHBoxLayout()
        row.addWidget(QLabel("Reference file:"))
        self.fetch_file_edit = QLineEdit()
        self.fetch_file_edit.setPlaceholderText(".bib / .ris / .csv / .txt")
        row.addWidget(self.fetch_file_edit, 1)
        btn_browse = QPushButton("Browse…")
        btn_browse.clicked.connect(self._fetch_browse)
        row.addWidget(btn_browse)
        gl.addLayout(row)
        row2 = QHBoxLayout()
        row2.addWidget(QLabel("Or paste DOIs (one per line):"))
        self.fetch_paste = QPlainTextEdit()
        self.fetch_paste.setMaximumHeight(80)
        self.fetch_paste.setPlaceholderText("10.1234/abc\n10.5678/def")
        row2.addWidget(self.fetch_paste, 1)
        gl.addLayout(row2)
        btn_parse_paste = QPushButton("Load pasted DOIs")
        btn_parse_paste.clicked.connect(self._fetch_load_paste)
        gl.addWidget(btn_parse_paste)
        v.addWidget(g)

        # compare with folder
        g2 = QGroupBox("Compare list with folder (already downloaded)")
        g2l = QVBoxLayout(g2)
        row3 = QHBoxLayout()
        row3.addWidget(QLabel("Folder to check:"))
        self.fetch_folder_edit = QLineEdit()
        self.fetch_folder_edit.setPlaceholderText("folder with PDFs (optional)")
        row3.addWidget(self.fetch_folder_edit, 1)
        btn_scanf = QPushButton("Scan folder & compare")
        btn_scanf.clicked.connect(self._fetch_scan_folder)
        row3.addWidget(btn_scanf)
        g2l.addLayout(row3)
        self.fetch_stats_label = QLabel("No list loaded yet.")
        g2l.addWidget(self.fetch_stats_label)
        v.addWidget(g2)

        # table
        self.fetch_model = DownloadResultsModel(self)
        self.fetch_table = QTableView()
        self.fetch_table.setModel(self.fetch_model)
        self.fetch_table.setSelectionBehavior(QTableView.SelectRows)
        self.fetch_table.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
        self.fetch_table.horizontalHeader().setStretchLastSection(True)
        v.addWidget(self.fetch_table, 1)

        # actions
        row4 = QHBoxLayout()
        btn_dl_missing = QPushButton("Download missing")
        btn_dl_missing.clicked.connect(self._fetch_download_missing)
        row4.addWidget(btn_dl_missing)
        btn_export_missing = QPushButton("Export missing list")
        btn_export_missing.clicked.connect(self._fetch_export_missing)
        row4.addWidget(btn_export_missing)
        row4.addStretch(1)
        v.addLayout(row4)

        return w

    # ---------- Library tab ----------
    def _build_library_tab(self):
        w = QWidget()
        v = QVBoxLayout(w)
        v.setContentsMargins(8, 8, 8, 8)
        v.setSpacing(8)
        row = QHBoxLayout()
        row.addWidget(QLabel("Folder:"))
        self.lib_folder_edit = QLineEdit()
        self.lib_folder_edit.setPlaceholderText("Choose a folder to scan PDFs…")
        row.addWidget(self.lib_folder_edit, 1)
        btn_scan = QPushButton("Scan folder")
        btn_scan.clicked.connect(self._lib_scan)
        row.addWidget(btn_scan)
        v.addLayout(row)
        row2 = QHBoxLayout()
        row2.addWidget(QLabel("Clusters (k):"))
        self.lib_k_spin = QSpinBox()
        self.lib_k_spin.setRange(2, 50)
        self.lib_k_spin.setValue(4)
        row2.addWidget(self.lib_k_spin)
        btn_clib = QPushButton("Cluster library (by title)")
        btn_clib.clicked.connect(self._cluster_library)
        row2.addWidget(btn_clib)
        row2.addStretch(1)
        v.addLayout(row2)
        self.lib_model = DownloadResultsModel(self)
        self.lib_table = QTableView()
        self.lib_table.setModel(self.lib_model)
        self.lib_table.setSelectionBehavior(QTableView.SelectRows)
        self.lib_table.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
        self.lib_table.horizontalHeader().setStretchLastSection(True)
        v.addWidget(self.lib_table, 1)
        return w

    # ---------- Clusters tab ----------
    def _build_clusters_tab(self):
        w = QWidget()
        v = QVBoxLayout(w)
        v.setContentsMargins(8, 8, 8, 8)
        v.setSpacing(8)
        row = QHBoxLayout()
        row.addWidget(QLabel("Number of clusters (k):"))
        self.cluster_k_spin = QSpinBox()
        self.cluster_k_spin.setRange(2, 50)
        self.cluster_k_spin.setValue(4)
        row.addWidget(self.cluster_k_spin)
        btn_cluster = QPushButton("Cluster current Fetch list (by title + abstract)")
        btn_cluster.clicked.connect(self._run_clustering)
        row.addWidget(btn_cluster)
        row.addStretch(1)
        v.addLayout(row)
        self.cluster_output = QPlainTextEdit()
        self.cluster_output.setReadOnly(True)
        v.addWidget(self.cluster_output, 1)
        return w

    # ---------- Fetch actions ----------
    def _fetch_browse(self):
        path, _ = QFileDialog.getOpenFileName(self, "Select reference file", "", "Reference files (*.bib *.ris *.csv *.txt);;All files (*)")
        if path:
            self.fetch_file_edit.setText(path)
            try:
                recs = parse_reference_file(path)
                self.fetch_records = recs
                # init recon rows (no folder scan yet)
                self.fetch_folder_rows = []
                self._reconcile_fetch()
                self.fetch_stats_label.setText(f"Loaded {len(recs)} records from file. Scan a folder to compare.")
            except Exception as e:
                QMessageBox.critical(self, "Error", f"Could not parse file:\n{e}")

    def _fetch_load_paste(self):
        text = self.fetch_paste.toPlainText().strip()
        if not text:
            QMessageBox.warning(self, "PaperFetch", "Paste DOIs first.")
            return
        lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
        recs = []
        for ln in lines:
            doi = clean_doi(ln)
            if doi:
                recs.append({"doi": doi})
        if not recs:
            QMessageBox.warning(self, "PaperFetch", "No valid DOIs found.")
            return
        self.fetch_records = recs
        self.fetch_folder_rows = []
        self._reconcile_fetch()
        self.fetch_stats_label.setText(f"Loaded {len(recs)} DOIs from paste. Scan a folder to compare.")

    def _fetch_scan_folder(self):
        start = self.fetch_folder_edit.text().strip() or self.config.download_dir()
        folder = QFileDialog.getExistingDirectory(self, "Choose folder with PDFs", start)
        if not folder:
            return
        self.fetch_folder_edit.setText(folder)
        self.fetch_folder = folder
        rows = scan_pdf_folder(folder)
        self.fetch_folder_rows = rows
        self._reconcile_fetch()
        # stats
        downloaded = sum(1 for r in self.fetch_recon if r.get("_match_status") == "downloaded")
        missing = sum(1 for r in self.fetch_recon if r.get("_match_status") == "missing")
        not_in_list = sum(1 for r in self.fetch_recon if r.get("_match_status") == "not_in_list")
        self.fetch_stats_label.setText(f"Downloaded: {downloaded} | Missing: {missing} | PDFs not in list: {not_in_list}")

    def _reconcile_fetch(self):
        # build lookup from folder rows
        doi_map = {}
        title_map = {}
        for r in self.fetch_folder_rows:
            doi = _normalize_doi(r.get("doi"))
            if doi:
                doi_map[doi] = r
            t = _norm_title(r.get("title"))
            if t:
                title_map[t] = r
        recon = []
        # from records
        matched_paths = set()
        for rec in self.fetch_records:
            doi = _normalize_doi(extract_record_doi(rec) or rec.get("doi") or "")
            title = rec.get("title") or rec.get("TI") or rec.get("T1") or rec.get("Title") or ""
            row = {
                "title": title,
                "authors": rec.get("authors") or rec.get("author") or "",
                "doi": doi,
                "publisher": detect_publisher_from_doi(doi) if doi else "Unknown",
                "status": "missing",
                "detail": "not found in folder",
                "file": None,
                "location": "",
                "open_access": None,
                "_match_status": "missing",
                "_rec": rec,
            }
            found = None
            if doi and doi in doi_map:
                found = doi_map[doi]
            elif title and _norm_title(title) in title_map:
                found = title_map[_norm_title(title)]
            if found:
                row["status"] = "downloaded"
                row["detail"] = "found on disk"
                row["file"] = found.get("file")
                row["location"] = found.get("location") or found.get("file") or ""
                row["_match_status"] = "downloaded"
                if found.get("file"):
                    matched_paths.add(found.get("file"))
            recon.append(row)
        # add PDFs not in list
        for r in self.fetch_folder_rows:
            if r.get("file") and r.get("file") not in matched_paths:
                recon.append({
                    "title": r.get("title") or "",
                    "authors": "",
                    "doi": r.get("doi") or "",
                    "publisher": r.get("publisher") or "Unknown",
                    "status": "not_in_list",
                    "detail": "on disk, not in your list",
                    "file": r.get("file"),
                    "location": r.get("location") or r.get("file") or "",
                    "open_access": None,
                    "_match_status": "not_in_list",
                    "_rec": None,
                })
        self.fetch_recon = recon
        # show in model (map status to display)
        display_rows = []
        for r in recon:
            dr = dict(r)
            if r.get("_match_status") == "not_in_list":
                dr["status"] = "stopped"
                dr["detail"] = "On disk (not in list)"
            elif r.get("_match_status") == "downloaded":
                dr["status"] = "downloaded"
                dr["detail"] = "Found on disk"
            else:
                dr["status"] = "skipped"
                dr["detail"] = "Missing (not on disk)"
            display_rows.append(dr)
        self.fetch_model.set_results(display_rows)

    def _fetch_download_missing(self):
        if self.busy_lock.locked():
            QMessageBox.information(self, "PaperFetch", "A download is already running.")
            return
        missing = [r["_rec"] for r in self.fetch_recon if r.get("_match_status") == "missing" and r.get("_rec")]
        if not missing:
            QMessageBox.information(self, "PaperFetch", "No missing papers to download.")
            return
        self._save_settings(silent=True)
        self.busy_lock.acquire()
        try:
            worker = BulkWorker("pasted_or_file", missing, self.config, skip_dois=set())
            self.worker = worker
            worker.signals.log.connect(self.log)
            worker.signals.finished.connect(lambda s: self._on_fetch_bulk_done(s))
            worker.signals.failed.connect(self._on_worker_error)
            worker.start()
            self.progress.setVisible(True)
            self.progress.setRange(0, len(missing))
            self.progress.setValue(0)
            worker.signals.progress.connect(lambda c, t: self.progress.setValue(c))
        except Exception as e:
            self.busy_lock.release()
            QMessageBox.critical(self, "Error", str(e))

    def _fetch_export_missing(self):
        missing = [r for r in self.fetch_recon if r.get("_match_status") == "missing"]
        if not missing:
            QMessageBox.information(self, "PaperFetch", "No missing papers to export.")
            return
        path, _ = QFileDialog.getSaveFileName(self, "Export missing list", "missing_papers.csv", "CSV (*.csv);;Text (*.txt)")
        if not path:
            return
        try:
            if path.lower().endswith(".txt"):
                with open(path, "w", encoding="utf-8") as f:
                    for r in missing:
                        doi = r.get("doi") or ""
                        title = r.get("title") or ""
                        f.write(f"{doi}\t{title}\n")
            else:
                with open(path, "w", encoding="utf-8", newline="") as f:
                    wtr = csv.writer(f)
                    wtr.writerow(["doi", "title", "authors"])
                    for r in missing:
                        wtr.writerow([r.get("doi") or "", r.get("title") or "", r.get("authors") or ""])
            QMessageBox.information(self, "PaperFetch", f"Exported {len(missing)} missing papers to:\n{path}")
        except Exception as e:
            QMessageBox.critical(self, "Error", f"Could not export:\n{e}")

    def _on_fetch_bulk_done(self, summary):
        self.busy_lock.release()
        self.progress.setVisible(False)
        msg = f"Downloaded: {summary.get('downloaded',0)}, Failed: {summary.get('failed',0)}"
        if self.fetch_folder:
            self.fetch_folder_rows = scan_pdf_folder(self.fetch_folder)
            self._reconcile_fetch()
            msg += "\nFolder re-scanned; table updated."
        QMessageBox.information(self, "Done", msg)
        self.statusBar().showMessage("Download finished; list re-scanned.", 5000)

    def _on_worker_error(self, msg):
        self.busy_lock.release()
        self.progress.setVisible(False)
        QMessageBox.critical(self, "Error", msg)

    # ---------- Library actions ----------
    def _lib_scan(self):
        start = self.lib_folder_edit.text().strip() or self.config.download_dir()
        folder = QFileDialog.getExistingDirectory(self, "Choose folder", start)
        if not folder:
            return
        self.lib_folder_edit.setText(folder)
        self.lib_folder = folder
        rows = scan_pdf_folder(folder)
        self.lib_rows = rows
        self.lib_model.set_results(rows)
        self.statusBar().showMessage(f"Scanned {len(rows)} PDFs from {folder}", 5000)

    # ---------- Clusters actions ----------
    def _run_clustering(self):
        if not HAVE_SKLEARN:
            QMessageBox.warning(self, "PaperFetch", "sklearn/numpy not installed. Cannot cluster.")
            return
        records = self.fetch_records
        if not records:
            QMessageBox.warning(self, "PaperFetch", "Load a list in Fetch tab first (or paste DOIs).")
            return
        k = self.cluster_k_spin.value()
        texts = []
        valid_idxs = []
        for i, rec in enumerate(records):
            title = rec.get("title") or rec.get("TI") or rec.get("T1") or rec.get("Title") or ""
            abstract = rec.get("abstract") or rec.get("Abstract") or rec.get("AB") or ""
            txt = (title + " " + abstract).strip()
            if len(txt) < 10:
                txt = title.strip()
            if not txt:
                continue
            texts.append(txt)
            valid_idxs.append(i)
        self._do_cluster(texts, valid_idxs, records, k, source_label="Fetch list")

    def _cluster_library(self):
        if not HAVE_SKLEARN:
            QMessageBox.warning(self, "PaperFetch", "sklearn/numpy not installed. Cannot cluster.")
            return
        if not self.lib_rows:
            QMessageBox.warning(self, "PaperFetch", "Scan a folder in Library tab first.")
            return
        k = self.lib_k_spin.value()
        texts = []
        valid_idxs = []
        for i, r in enumerate(self.lib_rows):
            title = r.get("title") or ""
            txt = title.strip()
            if not txt:
                continue
            texts.append(txt)
            valid_idxs.append(i)
        self._do_cluster(texts, valid_idxs, self.lib_rows, k, source_label="Library (titles)")

    def _do_cluster(self, texts, valid_idxs, source_rows, k, source_label=""):
        if len(texts) < 2:
            QMessageBox.warning(self, "PaperFetch", "Not enough text to cluster.")
            return
        k = min(k, len(texts))
        try:
            vec = TfidfVectorizer(stop_words="english", max_features=5000)
            X = vec.fit_transform(texts)
            km = KMeans(n_clusters=k, random_state=42, n_init=10)
            labels = km.fit_predict(X)
        except Exception as e:
            QMessageBox.critical(self, "Clustering error", str(e))
            return
        # get top terms per cluster (mutual/representative terms)
        try:
            terms = vec.get_feature_names_out()
            centroids = km.cluster_centers_
        except Exception:
            terms, centroids = [], None
        groups = defaultdict(list)
        for idx_in_texts, lab in enumerate(labels):
            src_i = valid_idxs[idx_in_texts]
            row = source_rows[src_i]
            title = row.get("title") or "(no title)"
            doi = row.get("doi") or ""
            groups[int(lab)].append((title, doi))
        out_lines = [f"Clustered {len(texts)} papers ({source_label}) into k={k} groups:\n"]
        for lab in sorted(groups.keys()):
            # top terms
            top_terms = []
            if centroids is not None and len(terms) > 0:
                center = centroids[lab]
                top_idx = center.argsort()[::-1][:6]
                top_terms = [terms[j] for j in top_idx if center[j] > 0]
            label_str = ", ".join(top_terms) if top_terms else f"Cluster {lab+1}"
            out_lines.append(f"\n=== {label_str} ({len(groups[lab])} papers) ===")
            for title, doi in groups[lab][:30]:
                out_lines.append(f"- {title}  [{doi}]")
            if len(groups[lab]) > 30:
                out_lines.append(f"... and {len(groups[lab])-30} more")
        self.cluster_output.setPlainText("\n".join(out_lines))
        self.tabs.setCurrentIndex(2)

    # ---------- common ----------
    def log(self, msg):
        try:
            self.statusBar().showMessage(str(msg)[:120], 4000)
        except Exception:
            pass

    def _pick_dir(self):
        folder = QFileDialog.getExistingDirectory(self, "Choose download folder", self.config.download_dir())
        if folder:
            try:
                self.settings_dlg.set_download_dir.setText(folder)
            except Exception:
                pass

    def _check_mirrors(self):
        self.statusBar().showMessage("Mirror check not available in this simplified UI.", 4000)

    def _open_settings(self):
        self.settings_dlg.show()
        self.settings_dlg.raise_()
        self.settings_dlg.activateWindow()

    def _toggle_theme(self):
        theme = "light" if self.config.get("theme") == "dark" else "dark"
        self.config["theme"] = theme
        self.config.save()
        self._apply_theme(theme)
        self.theme_btn.setText("Light" if theme == "dark" else "Dark")

    def _apply_theme(self, theme):
        app = QApplication.instance()
        if theme == "dark":
            dark = {
                "QWidget": "background: #20242e; color: #e8ecf4;",
                "QLineEdit, QPlainTextEdit, QSpinBox": "background: #171a22; color: #e8ecf4; border: 1px solid #3a4150; border-radius: 4px; padding: 3px;",
                "QPushButton": "background: #2d3546; color: #e8ecf4; border: 1px solid #3a4150; border-radius: 5px; padding: 5px 10px;",
                "QPushButton:hover": "background: #39445a;",
                "QTableView": "background: #171a22; alternate-background-color: #1d212b; color: #e8ecf4;",
                "QHeaderView::section": "background: #2d3546; color: #e8ecf4; border: none; padding: 4px;",
                "QTabWidget::pane": "border: 1px solid #3a4150;",
                "QTabBar::tab": "background: #2d3546; color: #e8ecf4; padding: 6px 12px;",
                "QTabBar::tab:selected": "background: #39445a;",
            }
            app.setStyleSheet("\n".join(f"{k} {{ {v} }}" for k, v in dark.items()))
        else:
            light = {
                "QWidget": "background: #f5f6f8; color: #20242e;",
                "QLineEdit, QPlainTextEdit, QSpinBox": "background: #ffffff; color: #20242e; border: 1px solid #c3cad6; border-radius: 4px; padding: 3px;",
                "QPushButton": "background: #e8ecf4; color: #20242e; border: 1px solid #c3cad6; border-radius: 5px; padding: 5px 10px;",
                "QPushButton:hover": "background: #d7deeb;",
                "QTableView": "background: #ffffff; alternate-background-color: #f1f3f7; color: #20242e;",
                "QHeaderView::section": "background: #e8ecf4; color: #20242e; border: none; padding: 4px;",
                "QTabWidget::pane": "border: 1px solid #c3cad6;",
                "QTabBar::tab": "background: #e8ecf4; color: #20242e; padding: 6px 12px;",
                "QTabBar::tab:selected": "background: #d7deeb;",
            }
            app.setStyleSheet("\n".join(f"{k} {{ {v} }}" for k, v in light.items()))

    def _save_settings(self, silent=False):
        dlg = self.settings_dlg
        self.config["download_dir"] = dlg.set_download_dir.text().strip()
        self.config["delay_min"] = dlg.set_delay_min.value()
        self.config["delay_max"] = dlg.set_delay_max.value()
        self.config["check_unpaywall_first"] = dlg.set_unpaywall.isChecked()
        self.config["unpaywall_email"] = dlg.set_email.text().strip() or DEFAULT_UNPAYWALL_EMAIL
        self.config["use_selenium"] = dlg.set_selenium.isChecked()
        self.config["selenium_headless"] = dlg.set_headless.isChecked()
        self.config["scihub_enabled"] = dlg.set_scihub_enabled.isChecked()
        self.config["scihub_discover_mirrors"] = dlg.set_scihub_discover.isChecked()
        self.config["scihub_oa_last_resort"] = dlg.set_oa_scihub.isChecked()
        self.config["firefox_path"] = dlg.set_firefox.text().strip()
        self.config["firefox_profile"] = dlg.set_firefox_profile.text().strip()
        proxies = [l.strip() for l in dlg.set_proxies.toPlainText().splitlines() if l.strip()]
        self.config["proxies"] = proxies
        domains = [l.strip() for l in dlg.set_scidomains.toPlainText().splitlines() if l.strip()]
        if domains:
            self.config["sci_hub_domains"] = domains
        self.config["watch_dir"] = dlg.set_watch_dir.text().strip()
        self.config.save()
        if not silent:
            self.statusBar().showMessage("Settings saved.", 3000)


__all__ = ['MainWindow']
