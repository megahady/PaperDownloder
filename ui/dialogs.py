"""Settings dialog + OA paper finder dialog."""

import os
import re
import csv
import json

from pathlib import Path

from dataclasses import dataclass, field, asdict


try:
    import PyQt5
    from PyQt5.QtCore import Qt, QSize
    from PyQt5.QtWidgets import QApplication, QWidget, QVBoxLayout, QHBoxLayout, QGridLayout, QLabel, QLineEdit, QPushButton, QTableView, QHeaderView, QFileDialog, QSpinBox, QDoubleSpinBox, QCheckBox, QMessageBox, QPlainTextEdit, QScrollArea, QMenu, QDialog, QAbstractItemView
except Exception:  # pragma: no cover
    PyQt5 = None
    Qt = QSize = QApplication = QWidget = QVBoxLayout = QHBoxLayout = QGridLayout = QLabel = QLineEdit = QPushButton = QTableView = QHeaderView = QFileDialog = QSpinBox = QDoubleSpinBox = QCheckBox = QMessageBox = QPlainTextEdit = QScrollArea = QMenu = QDialog = QAbstractItemView = None

from logic.finder import finder_export
from logic.system import open_url, reveal_in_filemanager
from logic.config import DEFAULT_UNPAYWALL_EMAIL
from .models import FinderResultsModel
from .workers import FinderWorker
from . import icons as ui_icons


def _icon_color(config, role="text"):
    """Theme-aware icon colour shared by the dialogs."""
    dark = config.get("theme", "light") == "dark"
    palette = {
        "text": "#e6eaf2" if dark else "#2b3444",
        "muted": "#8f99ab" if dark else "#6b7484",
        "primary": "#ffffff",
        "danger": "#ff7b7b" if dark else "#c0392b",
    }
    return palette.get(role, palette["text"])

def _hint_names(inst):
    """Give every widget stored as ``self.<set_*|btn_*>`` the matching
    objectName so a live-tree .ui round-trip returns the very attrs the
    code reads (the acceptance gate).  Harmless: Designer requires unique
    names anyway; this makes them canonical."""
    from PyQt5.QtWidgets import QWidget
    for a, v in vars(inst).items():
        if isinstance(v, QWidget) and not v.objectName() and \
           (a.startswith("set_") or a.startswith("btn_")):
            v.setObjectName(a)


class SettingsDialog(QDialog):
    """Settings panel kept in its own dialog so the main view stays focused."""

    def __init__(self, config, main):
        """Keep a reference to the shared Config and the MainWindow (for
        pickers / save callbacks), then build the form."""
        super().__init__(main)
        self.config = config
        self.main = main
        self._icon_buttons = []
        self.setWindowTitle("PaperFetch – Settings")
        self.resize(560, 470)
        self._build()

    def _decorate(self, button, name, role="text", size=16):
        """Attach a themed icon and remember it for later theme refreshes."""
        if button is None:
            return button
        button.setIcon(ui_icons.icon(name, _icon_color(self.config, role), size))
        button.setIconSize(QSize(size, size))
        self._icon_buttons.append((button, name, role, size))
        return button

    def refresh_icons(self):
        """Re-tint dialog icons after the app theme changes."""
        for button, name, role, size in self._icon_buttons:
            button.setIcon(ui_icons.icon(name, _icon_color(self.config, role), size))

    def _build(self):
        """Lay out every setting control (folder pickers, delays, checkboxes,
        proxy/mirror text boxes) inside a scrollable grid."""
        lay = QVBoxLayout(self)
        wrap = QGridLayout()
        r = 0

        wrap.addWidget(QLabel("Download folder:"), r, 0)
        self.set_download_dir = QLineEdit(self.config.download_dir())
        self.set_download_dir.setReadOnly(True)
        wrap.addWidget(self.set_download_dir, r, 1)
        brow = QPushButton("")
        brow.setFixedWidth(32)
        brow.setToolTip("Choose download folder")
        brow.clicked.connect(self.main._pick_dir)
        self._decorate(brow, "folder")
        wrap.addWidget(brow, r, 2)
        r += 1

        wrap.addWidget(QLabel("Min delay (s):"), r, 0)
        self.set_delay_min = QDoubleSpinBox()
        self.set_delay_min.setRange(0, 120)
        self.set_delay_min.setValue(float(self.config.get("delay_min", 4)))
        self.set_delay_min.setSingleStep(0.5)
        wrap.addWidget(self.set_delay_min, r, 1)
        r += 1

        wrap.addWidget(QLabel("Max delay (s):"), r, 0)
        self.set_delay_max = QDoubleSpinBox()
        self.set_delay_max.setRange(0, 120)
        self.set_delay_max.setValue(float(self.config.get("delay_max", 8)))
        self.set_delay_max.setSingleStep(0.5)
        wrap.addWidget(self.set_delay_max, r, 1)
        r += 1

        self.set_unpaywall = QCheckBox("Check Unpaywall for open access first")
        self.set_unpaywall.setChecked(bool(self.config.get("check_unpaywall_first", True)))
        wrap.addWidget(self.set_unpaywall, r, 0, 1, 2)
        r += 1

        self.set_selenium = QCheckBox("Use Selenium (Firefox) escalation for CAPTCHA")
        self.set_selenium.setChecked(bool(self.config.get("use_selenium", True)))
        wrap.addWidget(self.set_selenium, r, 0, 1, 2)
        r += 1

        self.set_headless = QCheckBox("Run Firefox headless")
        self.set_headless.setChecked(bool(self.config.get("selenium_headless", True)))
        wrap.addWidget(self.set_headless, r, 0, 1, 2)
        r += 1

        self.set_scihub_enabled = QCheckBox(
            "Use Sci-Hub as a retrieval channel (authorized evaluation)")
        self.set_scihub_enabled.setChecked(bool(self.config.get("scihub_enabled", True)))
        wrap.addWidget(self.set_scihub_enabled, r, 0, 1, 2)
        r += 1

        self.set_scihub_discover = QCheckBox(
            "Discover live Sci-Hub mirrors automatically at run start")
        self.set_scihub_discover.setChecked(bool(self.config.get("scihub_discover_mirrors", True)))
        wrap.addWidget(self.set_scihub_discover, r, 0, 1, 2)
        r += 1

        self.set_oa_scihub = QCheckBox(
            "Also try Sci-Hub for open-access papers when ALL OA routes fail (last resort)")
        self.set_oa_scihub.setChecked(bool(self.config.get("scihub_oa_last_resort", True)))
        wrap.addWidget(self.set_oa_scihub, r, 0, 1, 2)
        r += 1

        wrap.addWidget(QLabel("Unpaywall contact email:"), r, 0)
        self.set_email = QLineEdit(self.config.get("unpaywall_email") or DEFAULT_UNPAYWALL_EMAIL)
        wrap.addWidget(self.set_email, r, 1, 1, 2)
        r += 1

        wrap.addWidget(QLabel("Firefox binary path:"), r, 0)
        self.set_firefox = QLineEdit(self.config.get("firefox_path") or "")
        wrap.addWidget(self.set_firefox, r, 1, 1, 2)
        r += 1

        wrap.addWidget(QLabel("Firefox profile (reuse cookies):"), r, 0)
        self.set_firefox_profile = QLineEdit(self.config.get("firefox_profile") or "")
        self.set_firefox_profile.setPlaceholderText("~/Library/Application Support/Firefox/Profiles/xxxx.default-release")
        self.set_firefox_profile.setReadOnly(True)
        wrap.addWidget(self.set_firefox_profile, r, 1)
        brow_fp = QPushButton("")
        brow_fp.setFixedWidth(32)
        brow_fp.setToolTip("Pick your real Firefox profile (so Cloudflare challenges reuse your trusted cookies)")
        brow_fp.clicked.connect(self._pick_firefox_profile)
        self._decorate(brow_fp, "folder")
        wrap.addWidget(brow_fp, r, 2)
        r += 1

        wrap.addWidget(QLabel("Proxy list (host:port or user:pass@host:port, one per line):"), r, 0)
        self.set_proxies = QPlainTextEdit()
        self.set_proxies.setPlaceholderText("# rotating residential proxies\nuser:pass@1.2.3.4:7000\nuser:pass@1.2.3.5:7000")
        if self.config.get("proxies"):
            self.set_proxies.setPlainText("\n".join(self.config.get("proxies")))
        wrap.addWidget(self.set_proxies, r, 1, 1, 2)
        r += 1

        wrap.addWidget(QLabel("Sci-Hub mirrors (one per line):"), r, 0)
        self.set_scidomains = QPlainTextEdit()
        self.set_scidomains.setPlainText("\n".join(self.config.get("sci_hub_domains", [])))
        self.set_scidomains.setToolTip(
            "Mirrors are tried in order. Discovery adds live mirrors at run start; "
            "unreachable or challenged mirrors are logged, not skipped permanently.")
        wrap.addWidget(self.set_scidomains, r, 1, 1, 2)
        r += 1

        self.btn_check_mirrors = QPushButton("Check mirror health")
        self.btn_check_mirrors.setToolTip(
            "Probe each listed mirror and log reachability, HTTP status, latency and "
            "whether a bot challenge was served.")
        self.btn_check_mirrors.clicked.connect(self.main._check_mirrors)
        self._decorate(self.btn_check_mirrors, "activity")
        wrap.addWidget(self.btn_check_mirrors, r, 1, 1, 2)
        r += 1

        wrap.addWidget(QLabel("Folder to watch for manual PDFs:"), r, 0)
        self.set_watch_dir = QLineEdit(self.config.get("watch_dir") or "")
        self.set_watch_dir.setPlaceholderText(os.path.expanduser("~/Downloads"))
        self.set_watch_dir.setReadOnly(True)
        wrap.addWidget(self.set_watch_dir, r, 1)
        brow2 = QPushButton("")
        brow2.setFixedWidth(32)
        brow2.setToolTip("Choose folder to watch for manual PDFs")
        brow2.clicked.connect(self._pick_watch_dir)
        self._decorate(brow2, "folder")
        wrap.addWidget(brow2, r, 2)
        r += 1

        scroll = QScrollArea()
        inner = QWidget()
        inner.setLayout(wrap)
        scroll.setWidget(inner)
        scroll.setWidgetResizable(True)
        lay.addWidget(scroll, 1)

        btns = QHBoxLayout()
        btns.addStretch(1)
        close = QPushButton("Cancel")
        self._decorate(close, "x")
        close.clicked.connect(self.reject)
        save = QPushButton("Save Settings")
        save.setStyleSheet("font-weight: bold; padding: 6px;")
        self._decorate(save, "save", "primary")
        save.clicked.connect(lambda: (self.main._save_settings(silent=False), self.accept()))
        btns.addWidget(close)
        btns.addWidget(save)
        lay.addLayout(btns)
        _hint_names(self)

    def _pick_watch_dir(self):
        """Folder picker for the manual-handoff watch directory."""
        d = QFileDialog.getExistingDirectory(
            self, "Select folder to watch for manual PDFs",
            self.config.watch_dir())
        if d:
            self.set_watch_dir.setText(d)

    def _pick_firefox_profile(self):
        """Folder picker for the Firefox profile to reuse (cookies inherit)."""
        startdir = self.config.get("firefox_profile") or os.path.expanduser(
            "~/Library/Application Support/Firefox/Profiles")
        if not os.path.isdir(startdir):
            startdir = os.path.expanduser("~")
        d = QFileDialog.getExistingDirectory(self, "Select your Firefox profile folder", startdir)
        if d:
            self.set_firefox_profile.setText(d)

class OAFinderDialog(QDialog):
    """Search IEEE Xplore + ScienceDirect for open-access papers (and download)."""

    def __init__(self, config, main):
        """Hold config + MainWindow refs, then build the UI and theme it."""
        super().__init__(main)
        self.config = config
        self.main = main
        self.worker = None
        self._icon_buttons = []
        self.setWindowTitle("Open-Access Paper Finder")
        self.resize(980, 640)
        self._build()
        self._apply_dialog_theme(config.get("theme", "dark"))

    def _decorate(self, button, name, role="text", size=16):
        """Attach a themed icon and remember it for later theme refreshes."""
        if button is None:
            return button
        button.setIcon(ui_icons.icon(name, _icon_color(self.config, role), size))
        button.setIconSize(QSize(size, size))
        self._icon_buttons.append((button, name, role, size))
        return button

    def refresh_icons(self):
        """Re-tint dialog icons after the app theme changes."""
        for button, name, role, size in self._icon_buttons:
            button.setIcon(ui_icons.icon(name, _icon_color(self.config, role), size))

    def _build(self):
        """Lay out: question/year/db options, API-key row, results table,
        action buttons, status line and a scrolling log."""
        lay = QVBoxLayout(self)

        top = QGridLayout()
        top.addWidget(QLabel("Research question:"), 0, 0)
        self.q_edit = QLineEdit()
        self.q_edit.setPlaceholderText("e.g. machine learning for predictive maintenance of wind turbines")
        top.addWidget(self.q_edit, 0, 1, 1, 3)

        h = QHBoxLayout()
        self.db_ieee = QCheckBox("IEEE Xplore")
        self.db_sd = QCheckBox("ScienceDirect")
        self.db_ieee.setChecked(True)
        self.db_sd.setChecked(True)
        self.chk_oa = QCheckBox("Open access only")
        self.chk_oa.setChecked(True)
        self.chk_dl = QCheckBox("Download full-text")
        h.addWidget(self.db_ieee)
        h.addWidget(self.db_sd)
        h.addSpacing(14)
        h.addWidget(self.chk_oa)
        h.addWidget(self.chk_dl)
        h.addStretch(1)
        top.addWidget(self._lab("Years"), 2, 0)
        self.year_from = QSpinBox(); self.year_from.setRange(1900, 2100); self.year_from.setValue(2020)
        self.year_to = QSpinBox(); self.year_to.setRange(1900, 2100); self.year_to.setValue(2100)
        auto = QHBoxLayout()
        auto.addWidget(QLabel("From:")); auto.addWidget(self.year_from)
        auto.addWidget(QLabel("To:")); auto.addWidget(self.year_to)
        top.addLayout(auto, 2, 1)
        top.addWidget(self._lab("Max results:"), 2, 2)
        self.max_results = QSpinBox(); self.max_results.setRange(5, 200); self.max_results.setValue(25)
        top.addWidget(self.max_results, 2, 3)
        top.addLayout(h, 1, 0, 1, 4)
        lay.addLayout(top)

        api = QGridLayout()
        api.addWidget(self._lab("IEEE API key:"), 0, 0)
        self.key_ieee = QLineEdit(os.environ.get("IEEE_API_KEY", ""))
        api.addWidget(self.key_ieee, 0, 1)
        self.ibtn = QPushButton("")
        self.ibtn.setFixedWidth(30)
        self.ibtn.setToolTip("Browse for .env with IEEE_API_KEY / ELSEVIER_API_KEY / UNPAYWALL_EMAIL")
        self.ibtn.clicked.connect(self._load_env)
        self._decorate(self.ibtn, "file")
        api.addWidget(self.ibtn, 0, 2)
        api.addWidget(self._lab("Elsevier API key:"), 0, 3)
        self.key_elsevier = QLineEdit(os.environ.get("ELSEVIER_API_KEY", ""))
        api.addWidget(self.key_elsevier, 0, 4)
        api.addWidget(self._lab("Unpaywall email:"), 0, 5)
        self.key_email = QLineEdit(self.config.get("unpaywall_email") or DEFAULT_UNPAYWALL_EMAIL)
        api.addWidget(self.key_email, 0, 6)
        lay.addLayout(api)

        # Results table
        self.model = FinderResultsModel(self)
        self.table = QTableView()
        self.table.setModel(self.model)
        self.table.setSelectionBehavior(QTableView.SelectRows)
        self.table.setSortingEnabled(True)
        self.table.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeToContents)
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.horizontalHeader().setSortIndicatorShown(True)
        self.table.setContextMenuPolicy(Qt.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self._show_menu)
        self.table.doubleClicked.connect(self._on_row_double_clicked)
        lay.addWidget(self.table, 1)

        # Actions + status + log
        act = QHBoxLayout()
        self.btn_run = QPushButton("Run search")
        self.btn_run.setStyleSheet("font-weight: bold; padding: 6px;")
        self._decorate(self.btn_run, "search", "primary")
        self.btn_run.clicked.connect(self._run)
        act.addWidget(self.btn_run)
        self.btn_stop = QPushButton("Stop")
        self.btn_stop.setEnabled(False)
        self._decorate(self.btn_stop, "stop-circle", "danger")
        self.btn_stop.clicked.connect(self._stop)
        act.addWidget(self.btn_stop)
        act.addStretch(1)
        btn_exp = QPushButton("Export CSV")
        self._decorate(btn_exp, "download")
        btn_exp.clicked.connect(self._export_csv)
        btn_expj = QPushButton("Export JSON")
        self._decorate(btn_expj, "download")
        btn_expj.clicked.connect(self._export_json)
        btn_open = QPushButton("Open output")
        self._decorate(btn_open, "folder")
        btn_open.clicked.connect(self._open_output)
        btn_dl = QPushButton("Feed DOIs to downloader")
        self._decorate(btn_dl, "download-cloud")
        btn_dl.clicked.connect(self._feed_dois)
        for b in (btn_exp, btn_expj, btn_open, btn_dl):
            act.addWidget(b)
        lay.addLayout(act)

        self.status = QLabel("Ready.")
        self.status.setObjectName("hintLabel")
        lay.addWidget(self.status)
        self.log_view = QPlainTextEdit()
        self.log_view.setReadOnly(True)
        self.log_view.setMaximumBlockCount(5000)
        self.log_view.setObjectName("logView")
        self.log_view.setMaximumHeight(150)
        _hint_names(self)
        lay.addWidget(self.log_view)

        self._papers_cache = []
        self._out_dir = Path(self.config.download_dir()) / "paper_finder"

    def _lab(self, text):
        """Helper: a QLabel with the section-label styling."""
        l = QLabel(text)
        l.setObjectName("sectionLabel")
        return l

    def _load_env(self):
        """Import IEEE/Elsevier API keys + Unpaywall email from a chosen .env,
        only filling fields that are still empty."""
        path, _ = QFileDialog.getOpenFileName(
            self, "Select .env file", "", "Env files (*.env .env*);;All files (*)")
        if not path:
            return
        try:
            with open(path, "r", encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if not line or line.startswith("#") or "=" not in line:
                        continue
                    k, _, v = line.partition("=")
                    v = v.strip().strip('"').strip("'")
                    if k.strip() == "IEEE_API_KEY" and not self.key_ieee.text().strip():
                        self.key_ieee.setText(v)
                    elif k.strip() == "ELSEVIER_API_KEY" and not self.key_elsevier.text().strip():
                        self.key_elsevier.setText(v)
                    elif k.strip() == "UNPAYWALL_EMAIL":
                        self.key_email.setText(v)
        except Exception as e:
            self.status.setText(f"Could not read .env: {e}")

    def _run(self):
        """Start the finder worker thread from the current field values; the
        dialog disables Run and shows live progress while it works."""
        if getattr(self, "worker", None) and self.worker.isRunning():
            return
        q = self.q_edit.text().strip()
        if not q:
            QMessageBox.warning(self, "PaperFind", "Enter a research question.")
            return
        db = []
        if self.db_ieee.isChecked():
            db.append("ieee")
        if self.db_sd.isChecked():
            db.append("sciencedirect")
        if not db:
            QMessageBox.warning(self, "PaperFind", "Select at least one database.")
            return
        args = {
            "question": q,
            "databases": db,
            "year_from": self.year_from.value(),
            "year_to": self.year_to.value(),
            "open_access_only": self.chk_oa.isChecked(),
            "max_results": self.max_results.value(),
            "download_fulltext": self.chk_dl.isChecked(),
            "out_dir": str(self._out_dir),
            "api_ieee": self.key_ieee.text().strip(),
            "api_elsevier": self.key_elsevier.text().strip(),
            "email": self.key_email.text().strip() or DEFAULT_UNPAYWALL_EMAIL,
        }
        self.log_view.clear()
        self.model.set_results([])
        self._papers_cache = []
        self.btn_run.setEnabled(False)
        self.btn_stop.setEnabled(True)
        self.status.setText(f"Searching «{q}» …")
        self.worker = FinderWorker(args)
        self.worker.signals.log.connect(self.log_view.appendPlainText)
        self.worker.signals.result.connect(self._on_result)
        self.worker.signals.finished.connect(self._on_done)
        self.worker.signals.failed.connect(self._on_fail)
        self.worker.start()

    def _stop(self):
        """Request the finder worker to stop after its current request."""
        w = getattr(self, "worker", None)
        if w:
            w.stop_requested = True
            self.status.setText("Stopping (will finish current request)…")

    def _on_result(self, idx, payload):
        """Refresh the model from a finished/partial finder payload."""
        self._papers_cache = payload.get("papers", [])
        self.model.set_results(self._papers_cache)
        self.status.setText(f"{len(self._papers_cache)} results — first {min(len(self._papers_cache), 20)} shown above / all kept")

    def _on_done(self, summary):
        """Re-enable controls once the worker finishes."""
        self.btn_run.setEnabled(True)
        self.btn_stop.setEnabled(False)

    def _on_fail(self, msg):
        """Report a fatal finder error and re-enable controls."""
        self.btn_run.setEnabled(True)
        self.btn_stop.setEnabled(False)
        self.status.setText("Search failed.")
        QMessageBox.critical(self, "PaperFind", msg)

    def _row(self, index):
        """Resolve a table index to its underlying FinderPaper dict (rows are
        exposed as dicts to the model)."""
        s = self.model.index(index.row(), 0)
        if not s.isValid() or not (0 <= index.row() < len(self.model._rows)):
            return None
        return self.model._rows[index.row()]

    def _show_menu(self, pos):
        """Right-click menu on a result row: copy DOI/title, open doi.org /
        PDF URL, or push the results into the main downloader."""
        idx = self.table.indexAt(pos)
        if not idx.isValid():
            return
        row = self._row(idx)
        if not row:
            return
        menu = QMenu(self)
        color = _icon_color(self.config, "text")
        doi = row.get("doi")
        if doi:
            act = menu.addAction("Copy DOI", lambda d=str(doi): self._copy(d))
            act.setIcon(ui_icons.icon("copy", color, 16))
            act = menu.addAction("Open doi.org", lambda d=str(doi): open_url(f"https://doi.org/{d}"))
            act.setIcon(ui_icons.icon("globe", color, 16))
            act = menu.addAction("Open in PaperFetch main downloader",
                                 lambda d=str(doi): self._feed_dois())
            act.setIcon(ui_icons.icon("download-cloud", color, 16))
        if row.get("pdf_url"):
            act = menu.addAction("Open PDF URL", lambda u=str(row.get("pdf_url")): open_url(u))
            act.setIcon(ui_icons.icon("file-text", color, 16))
        t = row.get("title")
        if t:
            act = menu.addAction("Copy title", lambda v=str(t): self._copy(v))
            act.setIcon(ui_icons.icon("copy", color, 16))
        menu.exec_(self.table.viewport().mapToGlobal(pos))

    def _on_row_double_clicked(self, index):
        """Open the paper's doi.org page on double-click."""
        row = self._row(index)
        if row and row.get("doi"):
            open_url(f"https://doi.org/{row.get('doi')}")

    def _copy(self, text):
        """Copy text to the clipboard and confirm in the status line."""
        QApplication.clipboard().setText(text)
        self.status.setText(f"Copied: {text[:60]}")

    def _export_csv(self):
        """Re-export the finder outputs and reveal papers.csv in the file manager."""
        if not self._papers_cache:
            QMessageBox.information(self, "PaperFind", "No results to export.")
            return
        try:
            finder_export(self._papers_cache, self._out_dir)
            reveal_in_filemanager(str(self._out_dir / "papers.csv"))
            self.status.setText(f"Exported to {self._out_dir}")
        except Exception as e:
            self.status.setText(f"Export failed: {e}")

    def _export_json(self):
        """Re-export the finder outputs and reveal papers.json in the file manager."""
        if not self._papers_cache:
            QMessageBox.information(self, "PaperFind", "No results to export.")
            return
        try:
            finder_export(self._papers_cache, self._out_dir)
            reveal_in_filemanager(str(self._out_dir / "papers.json"))
        except Exception as e:
            self.status.setText(f"Export failed: {e}")

    def _open_output(self):
        """Create/open the finder output directory in the file manager."""
        os.makedirs(self._out_dir, exist_ok=True)
        reveal_in_filemanager(str(self._out_dir))

    def _feed_dois(self):
        """Send found DOIs to the main window's bulk input."""
        dois = [p.get("doi") for p in self._papers_cache if p.get("doi")]
        if not dois:
            QMessageBox.information(self, "PaperFind", "No DOIs yet.")
            return
        try:
            os.makedirs(self._out_dir, exist_ok=True)
            path = str(self._out_dir / "dois.txt")
            with open(path, "w", encoding="utf-8") as f:
                f.write("\n".join(dois) + "\n")
        except Exception as e:
            QMessageBox.warning(self, "PaperFind", f"Could not write DOI list: {e}")
            return
        if hasattr(self.main, "load_doi_list"):
            self.main.load_doi_list(path)
            self.main.statusBar().showMessage(
                f"{len(dois)} DOIs loaded into the Fetch tab.", 6000)
            self.accept()
            return
        self.main.bulk_file_edit.setText(path)
        self.main.radio_list.setChecked(True)
        self.main.statusBar().showMessage(
            f"{len(dois)} DOIs loaded — press Start to run the main downloader.", 6000)
        self.accept()

    def _apply_dialog_theme(self, theme):
        """Force the dialog's base background colour to match the app theme."""
        base = "#20242e" if theme == "dark" else "#ffffff"
        self.setStyleSheet(
            f"QWidget {{ background: {base}; }}"
        )
        if hasattr(self, "refresh_icons"):
            self.refresh_icons()


__all__ = ['OAFinderDialog', 'SettingsDialog']