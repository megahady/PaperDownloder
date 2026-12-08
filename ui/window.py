"""MainWindow: Mendeley-style single-window UI (Library / Fetch / Topics).

Layout: left navigation sidebar, top search + primary action, center table,
and an always-visible right details panel. Backed by SQLite (lib/papers.db),
with downloads saved into paper_tank/ at the code root.
"""

import os
import re
import csv
import threading

from collections import defaultdict

try:
    import PyQt5
    from PyQt5.QtCore import Qt, QUrl, QSortFilterProxyModel
    from PyQt5.QtGui import QFont, QColor, QDesktopServices
    from PyQt5.QtWidgets import (
        QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout, QGridLayout,
        QLabel, QLineEdit, QPushButton, QTextEdit, QTableView, QHeaderView,
        QFileDialog, QSpinBox, QProgressBar, QMessageBox, QSplitter,
        QPlainTextEdit, QFrame, QScrollArea, QListWidget, QListWidgetItem,
        QStackedWidget, QAbstractItemView, QSizePolicy,
    )
except Exception:  # pragma: no cover
    PyQt5 = None
    Qt = QUrl = QSortFilterProxyModel = QFont = QColor = QDesktopServices = None
    QApplication = QMainWindow = QWidget = QVBoxLayout = QHBoxLayout = QGridLayout = None
    QLabel = QLineEdit = QPushButton = QTextEdit = QTableView = QHeaderView = None
    QFileDialog = QSpinBox = QProgressBar = QMessageBox = QSplitter = QPlainTextEdit = None
    QFrame = QScrollArea = QListWidget = QListWidgetItem = QStackedWidget = None
    QAbstractItemView = QSizePolicy = None

try:
    import matplotlib
    matplotlib.use("Qt5Agg")
    from matplotlib.figure import Figure
    from matplotlib.backends.backend_qt5agg import FigureCanvasQTAgg as FigureCanvas
    HAVE_MATPLOTLIB = True
except Exception:  # pragma: no cover
    HAVE_MATPLOTLIB = False

from logic.config import DEFAULT_UNPAYWALL_EMAIL, PAPER_TANK_DIR
from logic import db
from logic.pdf import scan_pdf_folder, _title_looks_damaged
from logic.doi import clean_doi, extract_record_doi
from logic.parsers import detect_publisher_from_doi, parse_reference_file
from logic.cluster import HAVE_SKLEARN, cluster_texts, cluster_label
from logic.system import open_url, reveal_in_filemanager, __version__
from .models import DownloadResultsModel, LibraryModel
from .dialogs import SettingsDialog
from .workers import BulkWorker, MetadataRefreshWorker, ScanWorker


CLUSTER_COLORS = [
    "#2f6fbf", "#e8712f", "#3aa06a", "#b44bb0", "#d4a017",
    "#1fa2b8", "#c04040", "#7a8b2f", "#5b5bd6", "#b06a3a",
]


def _normalize_doi(doi):
    if not doi:
        return ""
    return clean_doi(doi).lower().strip()


def _norm_title(s):
    return re.sub(r"[^a-z0-9 ]+", " ", (s or "").lower()).strip()


def _hull_polygon(points):
    """Closed convex hull of 2-D points, with an ellipse fallback for tiny or
    degenerate groups (so every cluster gets a pleasant soft boundary)."""
    pts = [(float(x), float(y)) for x, y in points if x is not None and y is not None]
    if len(pts) >= 3:
        try:
            import numpy as np
            from scipy.spatial import ConvexHull
            arr = np.asarray(pts, dtype=float)
            if not np.allclose(arr, arr[0]):
                hull = ConvexHull(arr)
                poly = arr[hull.vertices].tolist()
                if len(poly) >= 3:
                    return poly
        except Exception:
            pass
    if not pts:
        return []
    import math
    xs = [p[0] for p in pts]
    ys = [p[1] for p in pts]
    cx, cy = sum(xs) / len(xs), sum(ys) / len(ys)
    rx = max(1e-6, (max(xs) - min(xs)) / 2.0) + 0.04
    ry = max(1e-6, (max(ys) - min(ys)) / 2.0) + 0.04
    n = 48
    return [[cx + rx * math.cos(2 * math.pi * i / n),
             cy + ry * math.sin(2 * math.pi * i / n)] for i in range(n)]


class ClusterDiagram(QWidget):
    """Cluster map (matplotlib when available, text fallback).

    A polished scatter: each topic cluster gets a translucent convex hull, a
    coloured centroid marker and a label showing its mutual terms + paper count.
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self._have_mpl = False
        self._dark = False
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        if HAVE_MATPLOTLIB:
            try:
                self.fig = Figure(figsize=(5.4, 3.0))
                self.canvas = FigureCanvas(self.fig)
                self.canvas.setMinimumHeight(220)
                self.canvas.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
                lay.addWidget(self.canvas)
                self._have_mpl = True
            except Exception:
                self._have_mpl = False
        if not self._have_mpl:
            self.text = QPlainTextEdit()
            self.text.setReadOnly(True)
            lay.addWidget(self.text)

    def set_theme(self, dark):
        self._dark = bool(dark)

    def plot(self, result, rows, title=""):
        if not result:
            self.clear("Cluster the library to see a diagram.")
            return
        labels = result.get("labels") or []
        coords = result.get("coords") or []
        k = result.get("k") or 0
        if not coords:
            self.clear("No coordinates to plot.")
            return
        if not self._have_mpl:
            self._plot_text(result, rows)
            return

        bg = "#0f141c" if self._dark else "#ffffff"
        fg = "#dce3ef" if self._dark else "#1b2230"
        grid = "#263041" if self._dark else "#e9edf4"
        point_edge = "#0f141c" if self._dark else "#ffffff"
        hull_alpha = 0.20 if self._dark else 0.12
        label_fill = "#0b1119" if self._dark else "#111827"

        self.fig.clear()
        self.fig.patch.set_facecolor(bg)
        ax = self.fig.add_subplot(111)
        ax.set_facecolor(bg)
        ax.set_axisbelow(True)
        ax.grid(True, color=grid, linewidth=0.7, alpha=0.9, linestyle="-")

        all_x, all_y = [], []
        for cid in range(k):
            pts = [(coords[i][0], coords[i][1])
                   for i, lab in enumerate(labels) if lab == cid and i < len(coords)]
            if not pts:
                continue
            xs = [p[0] for p in pts]
            ys = [p[1] for p in pts]
            all_x.extend(xs)
            all_y.extend(ys)
            color = CLUSTER_COLORS[cid % len(CLUSTER_COLORS)]

            poly = _hull_polygon(pts)
            if len(poly) >= 3:
                px = [p[0] for p in poly] + [poly[0][0]]
                py = [p[1] for p in poly] + [poly[0][1]]
                ax.fill(px, py, color=color, alpha=hull_alpha, zorder=1, linewidth=0)
                ax.plot(px, py, color=color, alpha=0.55, linewidth=1.2, zorder=2)

            ax.scatter(xs, ys, s=34, color=color, alpha=0.92,
                       edgecolors=point_edge, linewidths=0.7, zorder=3)

            cx, cy = sum(xs) / len(xs), sum(ys) / len(ys)
            n = len(pts)
            ax.scatter([cx], [cy], marker="X", s=170, color=color,
                       edgecolors=point_edge, linewidths=1.5, zorder=5)
            short = cluster_label(result.get("top_terms"), cid, max_terms=2)
            ax.annotate(f"{short}   ·   {n}",
                        xy=(cx, cy), xytext=(0, 15), textcoords="offset points",
                        ha="center", va="bottom",
                        fontsize=7.2 if k <= 10 else 6.4, fontweight="bold",
                        color="#ffffff", zorder=6,
                        bbox=dict(boxstyle="round,pad=0.34", fc=label_fill,
                                  ec=color, lw=1.3, alpha=0.94))

        if all_x and all_y:
            span_x = (max(all_x) - min(all_x)) or 1.0
            span_y = (max(all_y) - min(all_y)) or 1.0
            ax.set_xlim(min(all_x) - span_x * 0.12, max(all_x) + span_x * 0.12)
            ax.set_ylim(min(all_y) - span_y * 0.16, max(all_y) + span_y * 0.16)

        ax.set_xticks([])
        ax.set_yticks([])
        for spine in ax.spines.values():
            spine.set_visible(False)
        ax.tick_params(length=0)

        if title:
            ax.set_title(title, fontsize=9.5, color=fg, pad=10, fontweight="bold")
        ax.text(0.012, 0.985, f"{len(coords)} papers  ·  {k} clusters",
                transform=ax.transAxes, ha="left", va="top",
                fontsize=7, color=fg, alpha=0.55)

        self.fig.subplots_adjust(left=0.03, right=0.985, top=0.90, bottom=0.04)
        self.canvas.draw_idle()

    def _plot_text(self, result, rows):
        lines = [f"clusters: {result.get('k')}"]
        for cid in range(result.get("k") or 0):
            terms = result.get("top_terms", {}).get(cid) or []
            n = sum(1 for lab in result.get("labels", []) if lab == cid)
            lines.append(f"\n=== {cluster_label(result.get('top_terms'), cid)}  ({n} papers)")
            if terms:
                lines.append("mutual terms: " + ", ".join(terms))
        self.text.setPlainText("\n".join(lines))

    def clear(self, msg=""):
        if self._have_mpl:
            self.fig.clear()
            self.canvas.draw_idle()
        else:
            self.text.setPlainText(msg)


class MainWindow(QMainWindow):
    """Mendeley-style shell: sidebar Library/Fetch/Topics + always-on details."""

    def __init__(self, config):
        super().__init__()
        self.config = config
        self.setWindowTitle(f"Fetcher {__version__}")
        self.resize(1280, 820)
        self.worker = None
        self._scan_worker = None
        self._refresh_worker = None
        self.busy_lock = threading.Lock()
        self.settings_dlg = SettingsDialog(config, self)

        # Fetch state
        self.fetch_records = []
        self.fetch_recon = []
        self.fetch_folder = ""
        self.fetch_folder_rows = []

        # Library / topics state
        self.lib_rows = []
        self.lib_folder = ""
        self._cluster_result = None
        self._cluster_rows = []
        self._cluster_texts = []

        # Details state
        self._det_file = ""
        self._det_doi = ""

        self._build_ui()
        self._apply_theme(config.get("theme", "light"))
        self._set_page(0)
        try:
            db.migrate_downloads_json()
        except Exception:
            pass
        self._refresh_library()

    # ------------------------------------------------------------------ UI
    def _build_ui(self):
        central = QWidget()
        self.setCentralWidget(central)
        root = QVBoxLayout(central)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        root.addWidget(self._build_topbar())

        body = QHBoxLayout()
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(0)
        body.addWidget(self._build_sidebar())

        splitter = QSplitter(Qt.Horizontal)
        splitter.setChildrenCollapsible(False)
        self.stack = QStackedWidget()
        self.stack.addWidget(self._build_library_page())
        self.stack.addWidget(self._build_fetch_page())
        self.stack.addWidget(self._build_topics_page())
        splitter.addWidget(self.stack)
        splitter.addWidget(self._build_details_panel())
        splitter.setStretchFactor(0, 1)
        splitter.setStretchFactor(1, 0)
        splitter.setSizes([900, 340])
        body.addWidget(splitter, 1)
        root.addLayout(body, 1)

        self.status = self.statusBar()
        self.progress = QProgressBar()
        self.progress.setMaximumWidth(300)
        self.progress.setVisible(False)
        self.status.addPermanentWidget(self.progress)

    def _build_topbar(self):
        bar = QFrame()
        bar.setObjectName("topBar")
        lay = QHBoxLayout(bar)
        lay.setContentsMargins(16, 10, 16, 10)
        lay.setSpacing(12)
        title = QLabel("Fetcher")
        f = QFont()
        f.setPointSize(f.pointSize() + 5)
        f.setBold(True)
        title.setFont(f)
        lay.addWidget(title)
        sub = QLabel("Paper library & downloader")
        sub.setObjectName("subtitle")
        lay.addWidget(sub)
        lay.addStretch(1)
        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText("Search papers…")
        self.search_edit.setClearButtonEnabled(True)
        self.search_edit.setMinimumWidth(260)
        self.search_edit.textChanged.connect(self._on_search)
        lay.addWidget(self.search_edit)
        self.primary_btn = QPushButton("Scan folder…")
        self.primary_btn.setObjectName("primary")
        self.primary_btn.clicked.connect(self._on_primary)
        lay.addWidget(self.primary_btn)
        return bar

    def _build_sidebar(self):
        side = QFrame()
        side.setObjectName("sidebar")
        side.setFixedWidth(200)
        lay = QVBoxLayout(side)
        lay.setContentsMargins(8, 14, 8, 12)
        lay.setSpacing(6)

        nav_head = QLabel("WORKSPACE")
        nav_head.setObjectName("sidebarHead")
        lay.addWidget(nav_head)

        self.nav = QListWidget()
        self.nav.setObjectName("navList")
        self.nav.setFrameShape(QFrame.NoFrame)
        for text in ("Library", "Fetch", "Topics"):
            self.nav.addItem(QListWidgetItem("  " + text))
        self.nav.currentRowChanged.connect(self._set_page)
        lay.addWidget(self.nav)
        lay.addStretch(1)

        self.btn_settings = QPushButton("⚙  Settings")
        self.btn_settings.clicked.connect(self._open_settings)
        lay.addWidget(self.btn_settings)
        self.theme_btn = QPushButton("🌓  Toggle theme")
        self.theme_btn.clicked.connect(self._toggle_theme)
        lay.addWidget(self.theme_btn)
        return side

    # ---- Library page
    def _build_library_page(self):
        w = QWidget()
        v = QVBoxLayout(w)
        v.setContentsMargins(16, 14, 16, 14)
        v.setSpacing(10)

        head = QHBoxLayout()
        title = QLabel("Library")
        title.setObjectName("pageTitle")
        head.addWidget(title)
        self.lib_count = QLabel("0 papers")
        self.lib_count.setObjectName("muted")
        head.addWidget(self.lib_count)
        head.addStretch(1)
        btn_clear = QPushButton("Clear library…")
        btn_clear.setToolTip("Remove all catalog entries (PDF files on disk are kept)")
        btn_clear.clicked.connect(self._lib_clear)
        head.addWidget(btn_clear)
        btn_refresh = QPushButton("Refresh")
        btn_refresh.clicked.connect(self._refresh_library)
        head.addWidget(btn_refresh)
        btn_meta = QPushButton("Repair metadata")
        btn_meta.setToolTip("Re-fetch titles/authors/year for damaged or identifier-only titles (by DOI)")
        btn_meta.clicked.connect(self._lib_refresh_metadata)
        head.addWidget(btn_meta)
        btn_scan = QPushButton("Scan folder…")
        btn_scan.clicked.connect(self._lib_scan)
        head.addWidget(btn_scan)
        v.addLayout(head)

        self.lib_model = LibraryModel(self)
        self.lib_proxy = QSortFilterProxyModel(self)
        self.lib_proxy.setSourceModel(self.lib_model)
        self.lib_proxy.setFilterKeyColumn(-1)
        self.lib_proxy.setFilterCaseSensitivity(Qt.CaseInsensitive)
        self.lib_proxy.setSortRole(Qt.UserRole)
        self.lib_table = QTableView()
        self.lib_table.setModel(self.lib_proxy)
        self._style_table(self.lib_table)
        self.lib_table.setSortingEnabled(True)
        self.lib_table.sortByColumn(0, Qt.AscendingOrder)
        self.lib_table.doubleClicked.connect(self._on_library_double_click)
        self.lib_table.selectionModel().currentChanged.connect(self._on_library_current)
        v.addWidget(self.lib_table, 1)
        self.lib_empty = QLabel(
            "No papers yet. Click “Scan folder…” to index PDFs into paper_tank/, "
            "or download some from the Fetch tab.")
        self.lib_empty.setObjectName("muted")
        self.lib_empty.setWordWrap(True)
        v.addWidget(self.lib_empty)
        return w

    # ---- Fetch page
    def _build_fetch_page(self):
        w = QWidget()
        v = QVBoxLayout(w)
        v.setContentsMargins(16, 14, 16, 14)
        v.setSpacing(10)

        head = QHBoxLayout()
        title = QLabel("Fetch")
        title.setObjectName("pageTitle")
        head.addWidget(title)
        self.fetch_stats_label = QLabel("Load a list to begin.")
        self.fetch_stats_label.setObjectName("muted")
        head.addWidget(self.fetch_stats_label)
        head.addStretch(1)
        v.addLayout(head)

        # Import row
        imp = QFrame()
        imp.setObjectName("card")
        il = QGridLayout(imp)
        il.setContentsMargins(12, 10, 12, 10)
        il.setHorizontalSpacing(8)
        il.setVerticalSpacing(6)
        il.addWidget(QLabel("Reference file:"), 0, 0)
        self.fetch_file_edit = QLineEdit()
        self.fetch_file_edit.setPlaceholderText(".bib / .ris / .csv / .txt")
        il.addWidget(self.fetch_file_edit, 0, 1)
        btn_browse = QPushButton("Browse…")
        btn_browse.clicked.connect(self._fetch_browse)
        il.addWidget(btn_browse, 0, 2)
        il.addWidget(QLabel("Or paste DOIs:"), 1, 0, Qt.AlignTop)
        self.fetch_paste = QPlainTextEdit()
        self.fetch_paste.setMaximumHeight(64)
        self.fetch_paste.setPlaceholderText("10.1234/abc\n10.5678/def")
        il.addWidget(self.fetch_paste, 1, 1)
        btn_paste = QPushButton("Load DOIs")
        btn_paste.clicked.connect(self._fetch_load_paste)
        il.addWidget(btn_paste, 1, 2)
        il.addWidget(QLabel("Compare folder:"), 2, 0)
        self.fetch_folder_edit = QLineEdit()
        self.fetch_folder_edit.setPlaceholderText("folder with downloaded PDFs (optional)")
        il.addWidget(self.fetch_folder_edit, 2, 1)
        btn_compare = QPushButton("Scan & compare")
        btn_compare.clicked.connect(self._fetch_scan_folder)
        il.addWidget(btn_compare, 2, 2)
        v.addWidget(imp)

        self.fetch_model = DownloadResultsModel(self)
        self.fetch_table = QTableView()
        self.fetch_table.setModel(self.fetch_model)
        self._style_table(self.fetch_table)
        self.fetch_table.setSortingEnabled(False)
        self.fetch_table.selectionModel().currentChanged.connect(self._on_fetch_current)
        v.addWidget(self.fetch_table, 1)

        row = QHBoxLayout()
        btn_dl = QPushButton("Download missing")
        btn_dl.setObjectName("primary")
        btn_dl.clicked.connect(self._fetch_download_missing)
        row.addWidget(btn_dl)
        btn_export = QPushButton("Export missing list")
        btn_export.clicked.connect(self._fetch_export_missing)
        row.addWidget(btn_export)
        row.addStretch(1)
        v.addLayout(row)
        return w

    # ---- Topics page
    def _build_topics_page(self):
        w = QWidget()
        v = QVBoxLayout(w)
        v.setContentsMargins(16, 14, 16, 14)
        v.setSpacing(10)

        head = QHBoxLayout()
        title = QLabel("Topics")
        title.setObjectName("pageTitle")
        head.addWidget(title)
        head.addWidget(QLabel("clusters (k):"))
        self.cluster_k_spin = QSpinBox()
        self.cluster_k_spin.setRange(2, 40)
        self.cluster_k_spin.setValue(4)
        head.addWidget(self.cluster_k_spin)
        btn_run = QPushButton("Cluster library")
        btn_run.setObjectName("primary")
        btn_run.clicked.connect(self._run_cluster_library)
        head.addWidget(btn_run)
        self.cluster_count = QLabel("Not clustered yet")
        self.cluster_count.setObjectName("muted")
        head.addWidget(self.cluster_count)
        head.addStretch(1)
        v.addLayout(head)

        hsplit = QSplitter(Qt.Horizontal)
        hsplit.setChildrenCollapsible(False)

        self.cluster_list = QListWidget()
        self.cluster_list.setObjectName("clusterList")
        self.cluster_list.setMinimumWidth(200)
        self.cluster_list.setMaximumWidth(300)
        self.cluster_list.currentItemChanged.connect(self._on_cluster_selected)
        hsplit.addWidget(self.cluster_list)

        vsplit = QSplitter(Qt.Vertical)
        vsplit.setChildrenCollapsible(False)
        self.diagram = ClusterDiagram(self)
        self.diagram.setMinimumHeight(180)
        vsplit.addWidget(self.diagram)

        self.topic_model = LibraryModel(self)
        self.topic_proxy = QSortFilterProxyModel(self)
        self.topic_proxy.setSourceModel(self.topic_model)
        self.topic_proxy.setFilterKeyColumn(-1)
        self.topic_proxy.setFilterCaseSensitivity(Qt.CaseInsensitive)
        self.topic_proxy.setSortRole(Qt.UserRole)
        self.topic_table = QTableView()
        self.topic_table.setModel(self.topic_proxy)
        self._style_table(self.topic_table)
        self.topic_table.setSortingEnabled(True)
        self.topic_table.doubleClicked.connect(self._on_topic_double_click)
        self.topic_table.selectionModel().currentChanged.connect(self._on_topic_current)
        vsplit.addWidget(self.topic_table)
        vsplit.setSizes([260, 320])
        hsplit.addWidget(vsplit)
        hsplit.setStretchFactor(0, 0)
        hsplit.setStretchFactor(1, 1)
        v.addWidget(hsplit, 1)
        return w

    # ---- Details panel
    def _build_details_panel(self):
        panel = QFrame()
        panel.setObjectName("detailPanel")
        panel.setMinimumWidth(300)
        panel.setMaximumWidth(430)
        outer = QVBoxLayout(panel)
        outer.setContentsMargins(14, 14, 14, 14)
        outer.setSpacing(8)

        head = QLabel("DETAILS")
        head.setObjectName("sidebarHead")
        outer.addWidget(head)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        inner = QWidget()
        form = QVBoxLayout(inner)
        form.setContentsMargins(0, 0, 0, 0)
        form.setSpacing(8)

        self.det_title = QLabel("No paper selected")
        self.det_title.setObjectName("detailTitle")
        self.det_title.setWordWrap(True)
        tf = QFont()
        tf.setPointSize(tf.pointSize() + 2)
        tf.setBold(True)
        self.det_title.setFont(tf)
        form.addWidget(self.det_title)

        self.det_authors = QLabel("")
        self.det_authors.setWordWrap(True)
        form.addWidget(self.det_authors)

        self.det_meta = QLabel("")
        self.det_meta.setObjectName("muted")
        self.det_meta.setWordWrap(True)
        form.addWidget(self.det_meta)

        self.det_status = QLabel("")
        form.addWidget(self.det_status)

        form.addWidget(self._detail_caption("DOI"))
        self.det_doi = QLabel("—")
        self.det_doi.setWordWrap(True)
        self.det_doi.setTextInteractionFlags(Qt.TextSelectableByMouse)
        form.addWidget(self.det_doi)

        form.addWidget(self._detail_caption("File"))
        self.det_file = QLabel("—")
        self.det_file.setWordWrap(True)
        self.det_file.setTextInteractionFlags(Qt.TextSelectableByMouse)
        form.addWidget(self.det_file)

        form.addWidget(self._detail_caption("Abstract"))
        self.det_abstract = QLabel("—")
        self.det_abstract.setWordWrap(True)
        self.det_abstract.setTextInteractionFlags(Qt.TextSelectableByMouse)
        form.addWidget(self.det_abstract)

        form.addStretch(1)

        btns = QVBoxLayout()
        self.btn_open_pdf = QPushButton("📄  Open PDF")
        self.btn_open_pdf.clicked.connect(self._open_pdf)
        btns.addWidget(self.btn_open_pdf)
        self.btn_reveal = QPushButton("📂  Reveal in folder")
        self.btn_reveal.clicked.connect(self._reveal_pdf)
        btns.addWidget(self.btn_reveal)
        self.btn_copy_doi = QPushButton("⧉  Copy DOI")
        self.btn_copy_doi.clicked.connect(self._copy_doi)
        btns.addWidget(self.btn_copy_doi)
        form.addLayout(btns)

        scroll.setWidget(inner)
        outer.addWidget(scroll, 1)
        self._clear_details()
        return panel

    def _detail_caption(self, text):
        lab = QLabel(text.upper())
        lab.setObjectName("detailCaption")
        return lab

    # -------------------------------------------------------------- helpers
    @staticmethod
    def _style_table(table):
        table.setSelectionBehavior(QAbstractItemView.SelectRows)
        table.setSelectionMode(QAbstractItemView.SingleSelection)
        table.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
        table.setAlternatingRowColors(True)
        table.setSortingEnabled(False)
        table.verticalHeader().setVisible(False)
        table.setWordWrap(False)
        hdr = table.horizontalHeader()
        hdr.setStretchLastSection(False)
        hdr.setSectionResizeMode(0, QHeaderView.Stretch)
        for c in range(1, 7):
            hdr.setSectionResizeMode(c, QHeaderView.ResizeToContents)

    def _refresh_library(self):
        try:
            rows = db.get_all_papers()
        except Exception as e:
            rows = []
            self.statusBar().showMessage(f"Database error: {e}", 6000)
        for r in rows:
            fp = r.get("file_path_abs") or r.get("file_path") or ""
            r["_file_display"] = os.path.basename(fp) if fp else ""
        self.lib_rows = rows
        self.lib_model.set_results(rows)
        self.lib_count.setText(f"{len(rows)} paper{'s' if len(rows) != 1 else ''}")
        self.lib_empty.setVisible(not rows)
        if not rows:
            self._clear_details()

    # --------------------------------------------------------------- search
    def _on_search(self, text):
        idx = self.stack.currentIndex()
        if idx == 0:
            self.lib_proxy.setFilterFixedString(text)
        elif idx == 2:
            self.topic_proxy.setFilterFixedString(text)

    def _set_page(self, row):
        if row < 0:
            return
        if self.stack.currentIndex() != row:
            self.stack.setCurrentIndex(row)
        if self.nav.currentRow() != row:
            self.nav.setCurrentRow(row)
        # reset search per page
        self._on_search(self.search_edit.text())
        primary = {
            0: "Scan folder…",
            1: "Download missing",
            2: "Cluster library",
        }.get(row, "")
        self.primary_btn.setText(primary)

    def _on_primary(self):
        idx = self.stack.currentIndex()
        if idx == 0:
            self._lib_scan()
        elif idx == 1:
            self._fetch_download_missing()
        elif idx == 2:
            self._run_cluster_library()

    # -------------------------------------------------------------- library
    def _on_library_current(self, current, _previous=None):
        if not current.isValid():
            self._clear_details()
            return
        src = self.lib_proxy.mapToSource(current)
        row = self.lib_model.row_at(src.row())
        if row:
            self.show_paper(row)

    def _on_library_double_click(self, index):
        src = self.lib_proxy.mapToSource(index)
        row = self.lib_model.row_at(src.row())
        if row:
            self._open_file(row.get("file_path_abs") or row.get("file_path") or "")

    def _lib_scan(self):
        if self._scan_worker is not None and self._scan_worker.isRunning():
            QMessageBox.information(self, "Fetcher", "A scan is already running.")
            return
        start = self.lib_folder or self.config.download_dir() or PAPER_TANK_DIR
        folder = QFileDialog.getExistingDirectory(self, "Choose folder to scan for PDFs", start)
        if not folder:
            return
        self.lib_folder = folder
        self.progress.setVisible(True)
        self.progress.setRange(0, 0)  # indeterminate until the first file
        self.primary_btn.setEnabled(False)
        self.statusBar().showMessage(f"Scanning {folder}…", 0)
        worker = ScanWorker(folder, enrich=True, parent=self)
        self._scan_worker = worker
        worker.progress.connect(self._on_scan_progress)
        worker.scanned.connect(lambda rows, f=folder: self._on_scan_done(rows, f))
        worker.failed.connect(self._on_scan_failed)
        worker.start()

    def _on_scan_progress(self, done, total, message):
        if total > 0:
            self.progress.setRange(0, total)
            self.progress.setValue(min(done, total))
        self.statusBar().showMessage(message, 3000)

    def _on_scan_done(self, rows, folder):
        self.progress.setVisible(False)
        self.progress.setRange(0, 100)
        self.primary_btn.setEnabled(True)
        self._refresh_library()
        self.statusBar().showMessage(
            f"Scanned {len(rows)} PDFs from {folder}; metadata resolved by DOI.", 7000)

    def _on_scan_failed(self, message):
        self.progress.setVisible(False)
        self.progress.setRange(0, 100)
        self.primary_btn.setEnabled(True)
        QMessageBox.critical(self, "Error", message)
        self.statusBar().showMessage("Operation failed.", 5000)

    def _lib_refresh_metadata(self):
        if self._refresh_worker is not None and self._refresh_worker.isRunning():
            QMessageBox.information(self, "Fetcher", "A metadata repair is already running.")
            return
        if not self.lib_rows:
            QMessageBox.information(self, "Fetcher", "The library is empty.")
            return
        damaged = [r for r in self.lib_rows
                   if r.get("doi") and _title_looks_damaged(
                       r.get("title") or "", r.get("file_path") or "")]
        if not damaged:
            QMessageBox.information(
                self, "Fetcher",
                "No damaged titles found. Use “Scan folder…” to fully enrich the library.")
            return
        resp = QMessageBox.question(
            self, "Repair metadata",
            f"Re-fetch clean titles/authors/year for {len(damaged)} damaged or "
            "identifier-only papers by DOI (CrossRef/OpenAlex)?\n\n"
            "This needs an internet connection.",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.Yes)
        if resp != QMessageBox.Yes:
            return
        self.progress.setVisible(True)
        self.progress.setRange(0, 0)
        self.primary_btn.setEnabled(False)
        self.statusBar().showMessage("Repairing metadata by DOI…", 0)
        worker = MetadataRefreshWorker(only_damaged=True, parent=self)
        self._refresh_worker = worker
        worker.progress.connect(self._on_scan_progress)
        worker.done.connect(self._on_metadata_refreshed)
        worker.failed.connect(self._on_scan_failed)
        worker.start()

    def _on_metadata_refreshed(self, updated):
        self.progress.setVisible(False)
        self.progress.setRange(0, 100)
        self.primary_btn.setEnabled(True)
        self._refresh_library()
        self.statusBar().showMessage(
            f"Repaired metadata for {updated} papers by DOI.", 7000)

    def _lib_clear(self):
        """Empty the library catalog after confirmation (files stay on disk)."""
        count = len(self.lib_rows)
        if count == 0:
            QMessageBox.information(self, "Fetcher", "The library is already empty.")
            return
        resp = QMessageBox.question(
            self, "Clear library",
            f"Remove all {count} entries from the library catalog?\n\n"
            "This does NOT delete PDF files on disk. You can re-scan a folder "
            "to index them again.",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
        if resp != QMessageBox.Yes:
            return
        try:
            db.clear_all_papers()
        except Exception as e:
            QMessageBox.critical(self, "Error", f"Could not clear the library:\n{e}")
            return
        # Reset topics/cluster state to match the now-empty catalog.
        self._cluster_result = None
        self._cluster_rows = []
        self._cluster_texts = []
        self.cluster_list.clear()
        self.topic_model.set_results([])
        self.cluster_count.setText("Not clustered yet")
        self.diagram.clear("Library cleared. Cluster again to see a diagram.")
        self._refresh_library()
        self._clear_details()
        self.statusBar().showMessage(f"Cleared {count} library entries (PDFs kept on disk).", 6000)

    # ---------------------------------------------------------------- fetch
    def _fetch_browse(self):
        path, _ = QFileDialog.getOpenFileName(
            self, "Select reference file", "",
            "Reference files (*.bib *.ris *.csv *.txt);;All files (*)")
        if not path:
            return
        self.fetch_file_edit.setText(path)
        self.load_doi_list(path)

    def load_doi_list(self, path):
        """Parse a reference file and load it into the Fetch page (public so
        the OA finder dialog can feed DOIs in)."""
        try:
            recs = parse_reference_file(path)
        except Exception as e:
            QMessageBox.critical(self, "Error", f"Could not parse file:\n{e}")
            return
        self.fetch_records = recs
        self.fetch_folder_rows = []
        self._reconcile_fetch()
        self.fetch_stats_label.setText(
            f"Loaded {len(recs)} records. Scan a folder to compare.")
        self._set_page(1)

    def _fetch_load_paste(self):
        text = self.fetch_paste.toPlainText().strip()
        if not text:
            QMessageBox.warning(self, "Fetcher", "Paste DOIs first.")
            return
        recs = []
        for ln in text.splitlines():
            doi = clean_doi(ln.strip())
            if doi:
                recs.append({"doi": doi})
        if not recs:
            QMessageBox.warning(self, "Fetcher", "No valid DOIs found.")
            return
        self.fetch_records = recs
        self.fetch_folder_rows = []
        self._reconcile_fetch()
        self.fetch_stats_label.setText(
            f"Loaded {len(recs)} DOIs. Scan a folder to compare or download missing.")

    def _fetch_scan_folder(self):
        start = self.fetch_folder_edit.text().strip() or self.config.download_dir()
        folder = QFileDialog.getExistingDirectory(self, "Choose folder with PDFs", start)
        if not folder:
            return
        self.fetch_folder_edit.setText(folder)
        self.fetch_folder = folder
        try:
            self.fetch_folder_rows = scan_pdf_folder(folder, enrich=False)
        except Exception as e:
            QMessageBox.critical(self, "Scan error", str(e))
            return
        self._reconcile_fetch()
        downloaded = sum(1 for r in self.fetch_recon if r.get("_match_status") == "downloaded")
        missing = sum(1 for r in self.fetch_recon if r.get("_match_status") == "missing")
        not_in_list = sum(1 for r in self.fetch_recon if r.get("_match_status") == "not_in_list")
        self.fetch_stats_label.setText(
            f"Downloaded: {downloaded}  |  Missing: {missing}  |  Not in list: {not_in_list}")

    def _reconcile_fetch(self):
        doi_map, title_map = {}, {}
        for r in self.fetch_folder_rows:
            doi = _normalize_doi(r.get("doi"))
            if doi:
                doi_map[doi] = r
            t = _norm_title(r.get("title"))
            if t:
                title_map[t] = r
        recon, matched_paths = [], set()
        for rec in self.fetch_records:
            doi = _normalize_doi(extract_record_doi(rec) or rec.get("doi") or "")
            title = rec.get("title") or rec.get("TI") or rec.get("T1") or rec.get("Title") or ""
            row = {
                "title": title,
                "authors": rec.get("authors") or rec.get("author") or "",
                "doi": doi,
                "publisher": detect_publisher_from_doi(doi) if doi else "Unknown",
                "status": "skipped",
                "detail": "Missing (not on disk)",
                "file": None, "location": "",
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
                row["detail"] = "Found on disk"
                row["file"] = found.get("file")
                row["location"] = found.get("location") or found.get("file") or ""
                row["_match_status"] = "downloaded"
                if found.get("file"):
                    matched_paths.add(found.get("file"))
            recon.append(row)
        for r in self.fetch_folder_rows:
            if r.get("file") and r.get("file") not in matched_paths:
                recon.append({
                    "title": r.get("title") or "",
                    "authors": "",
                    "doi": r.get("doi") or "",
                    "publisher": r.get("publisher") or "Unknown",
                    "status": "stopped",
                    "detail": "On disk (not in list)",
                    "file": r.get("file"),
                    "location": r.get("location") or r.get("file") or "",
                    "open_access": None,
                    "_match_status": "not_in_list",
                    "_rec": None,
                })
        self.fetch_recon = recon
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

    def _on_fetch_current(self, current, _previous=None):
        if not current.isValid():
            return
        row = self.fetch_model._rows[current.row()] if 0 <= current.row() < len(self.fetch_model._rows) else None
        if row:
            self.show_paper(row)

    def _fetch_export_missing(self):
        missing = [r for r in self.fetch_recon if r.get("_match_status") == "missing"]
        if not missing:
            QMessageBox.information(self, "Fetcher", "No missing papers to export.")
            return
        path, _ = QFileDialog.getSaveFileName(
            self, "Export missing list", "missing_papers.csv",
            "CSV (*.csv);;Text (*.txt)")
        if not path:
            return
        try:
            if path.lower().endswith(".txt"):
                with open(path, "w", encoding="utf-8") as f:
                    for r in missing:
                        f.write(f"{r.get('doi') or ''}\t{r.get('title') or ''}\n")
            else:
                with open(path, "w", encoding="utf-8", newline="") as f:
                    wtr = csv.writer(f)
                    wtr.writerow(["doi", "title", "authors"])
                    for r in missing:
                        wtr.writerow([r.get("doi") or "", r.get("title") or "", r.get("authors") or ""])
            QMessageBox.information(self, "Fetcher", f"Exported {len(missing)} missing papers to:\n{path}")
        except Exception as e:
            QMessageBox.critical(self, "Error", f"Could not export:\n{e}")

    def _fetch_download_missing(self):
        if self.busy_lock.locked():
            QMessageBox.information(self, "Fetcher", "A download is already running.")
            return
        missing = [r["_rec"] for r in self.fetch_recon
                   if r.get("_match_status") == "missing" and r.get("_rec")]
        if not missing:
            QMessageBox.information(self, "Fetcher", "No missing papers to download.")
            return
        self._save_settings(silent=True)
        self.busy_lock.acquire()
        try:
            worker = BulkWorker("pasted_or_file", missing, self.config, skip_dois=set())
            self.worker = worker
            worker.signals.log.connect(self.log)
            worker.signals.finished.connect(lambda s: self._on_fetch_bulk_done(s))
            worker.signals.failed.connect(self._on_worker_error)
            self.progress.setVisible(True)
            self.progress.setRange(0, len(missing))
            self.progress.setValue(0)
            worker.signals.progress.connect(lambda c, t: self.progress.setValue(c))
            worker.start()
        except Exception as e:
            self.busy_lock.release()
            QMessageBox.critical(self, "Error", str(e))

    def _on_fetch_bulk_done(self, summary):
        self.busy_lock.release()
        self.progress.setVisible(False)
        msg = f"Downloaded: {summary.get('downloaded', 0)}, Failed: {summary.get('failed', 0)}"
        if self.fetch_folder:
            self.fetch_folder_rows = scan_pdf_folder(self.fetch_folder, enrich=False)
            self._reconcile_fetch()
            msg += "\nFolder re-scanned; table updated."
        self._refresh_library()
        QMessageBox.information(self, "Done", msg)
        self.statusBar().showMessage("Download finished; library refreshed.", 5000)

    def _on_worker_error(self, msg):
        if self.busy_lock.locked():
            self.busy_lock.release()
        self.progress.setVisible(False)
        QMessageBox.critical(self, "Error", msg)

    # --------------------------------------------------------------- topics
    def _run_cluster_library(self):
        if not HAVE_SKLEARN:
            QMessageBox.warning(self, "Fetcher", "scikit-learn/numpy not installed. Cannot cluster.")
            return
        rows = db.get_all_papers()
        if len(rows) < 2:
            QMessageBox.information(
                self, "Fetcher",
                "Need at least 2 papers in the library. Scan a folder or download some first.")
            return
        texts, used_rows = [], []
        for r in rows:
            parts = [r.get("title") or "", r.get("abstract") or "", r.get("keywords") or ""]
            txt = " ".join(p for p in parts if p).strip()
            if len(txt) < 4:
                continue
            texts.append(txt)
            used_rows.append(r)
        if len(texts) < 2:
            QMessageBox.information(self, "Fetcher", "Not enough title/abstract text to cluster.")
            return
        k = self.cluster_k_spin.value()
        result = cluster_texts(texts, k)
        if not result:
            QMessageBox.critical(self, "Clustering error", "Clustering failed (check scikit-learn).")
            return
        self._cluster_result = result
        self._cluster_rows = used_rows
        self._cluster_texts = texts
        self._populate_cluster_list()
        self._plot_clusters()
        self.cluster_count.setText(
            f"{len(used_rows)} papers · k={result['k']} · title + abstract + keywords")
        self.statusBar().showMessage("Library clustered.", 4000)

    def _populate_cluster_list(self):
        self.cluster_list.blockSignals(True)
        self.cluster_list.clear()
        result = self._cluster_result
        if result:
            for cid in range(result["k"]):
                count = sum(1 for lab in result["labels"] if lab == cid)
                label = cluster_label(result.get("top_terms"), cid)
                item = QListWidgetItem(f"{label}\n{count} papers")
                item.setData(Qt.UserRole, cid)
                color = QColor(CLUSTER_COLORS[cid % len(CLUSTER_COLORS)])
                item.setForeground(color)
                self.cluster_list.addItem(item)
        self.cluster_list.blockSignals(False)
        if self.cluster_list.count():
            self.cluster_list.setCurrentRow(0)

    def _plot_clusters(self):
        dark = self.config.get("theme", "light") == "dark"
        self.diagram.set_theme(dark)
        self.diagram.plot(self._cluster_result, self._cluster_rows,
                          title="Library topics (TF-IDF + k-means)")

    def _on_cluster_selected(self, current, _previous=None):
        if not current or not self._cluster_result:
            self.topic_model.set_results([])
            return
        cid = current.data(Qt.UserRole)
        result = self._cluster_result
        members = []
        for i, lab in enumerate(result["labels"]):
            if lab == cid and i < len(self._cluster_rows):
                row = dict(self._cluster_rows[i])
                members.append(row)
        for r in members:
            fp = r.get("file_path_abs") or r.get("file_path") or ""
            r["_file_display"] = os.path.basename(fp) if fp else ""
        self.topic_model.set_results(members)
        label = cluster_label(result.get("top_terms"), cid)
        terms = result.get("top_terms", {}).get(cid, [])
        self.show_cluster(label, terms, len(members))
        # keep search filter applied to the new topic rows
        self.topic_proxy.setFilterFixedString(self.search_edit.text())

    def _on_topic_current(self, current, _previous=None):
        if not current.isValid():
            return
        src = self.topic_proxy.mapToSource(current)
        row = self.topic_model.row_at(src.row())
        if row:
            self.show_paper(row)

    def _on_topic_double_click(self, index):
        src = self.topic_proxy.mapToSource(index)
        row = self.topic_model.row_at(src.row())
        if row:
            self._open_file(row.get("file_path_abs") or row.get("file_path") or "")

    # -------------------------------------------------------------- details
    def show_paper(self, row):
        title = row.get("title") or "Untitled"
        authors = row.get("authors") or ""
        year = str(row.get("year") or "")
        journal = row.get("journal") or row.get("publisher") or ""
        meta = "  ·  ".join(p for p in [year, journal] if p)
        status = str(row.get("status") or row.get("_match_status") or "")
        doi = row.get("doi") or ""
        file_path = (row.get("file_path_abs") or row.get("file_path")
                     or row.get("file") or row.get("location") or "")
        abstract = row.get("abstract") or ""
        if not abstract and row.get("_match_status"):
            abstract = row.get("detail") or ""

        self.det_title.setText(title)
        self.det_authors.setText(authors or "—")
        self.det_meta.setText(meta or "—")
        self.det_status.setText(status.capitalize() if status else "—")
        self.det_doi.setText(doi or "—")
        self.det_file.setText(file_path or "—")
        self.det_abstract.setText(abstract or "—")
        self._det_file = file_path if os.path.isfile(file_path or "") else ""
        self._det_doi = doi
        has_file = bool(self._det_file)
        self.btn_open_pdf.setEnabled(has_file)
        self.btn_reveal.setEnabled(bool(file_path) and os.path.exists(file_path or ""))
        self.btn_copy_doi.setEnabled(bool(doi))

    def show_cluster(self, label, terms, count):
        self.det_title.setText(label)
        self.det_authors.setText(f"{count} papers in this cluster")
        self.det_meta.setText("Representative (mutual) terms")
        self.det_status.setText("")
        self.det_doi.setText("—")
        self.det_file.setText("—")
        self.det_abstract.setText(", ".join(terms) if terms else "—")
        self._det_file = ""
        self._det_doi = ""
        self.btn_open_pdf.setEnabled(False)
        self.btn_reveal.setEnabled(False)
        self.btn_copy_doi.setEnabled(False)

    def _clear_details(self):
        self.det_title.setText("No paper selected")
        self.det_authors.setText("")
        self.det_meta.setText("")
        self.det_status.setText("")
        self.det_doi.setText("—")
        self.det_file.setText("—")
        self.det_abstract.setText("Select a row to see its details here.")
        self._det_file = ""
        self._det_doi = ""
        self.btn_open_pdf.setEnabled(False)
        self.btn_reveal.setEnabled(False)
        self.btn_copy_doi.setEnabled(False)

    def _open_pdf(self):
        if self._det_file and os.path.isfile(self._det_file):
            self._open_file(self._det_file)

    def _reveal_pdf(self):
        path = self.det_file.text()
        if path and os.path.exists(path):
            reveal_in_filemanager(path)

    def _copy_doi(self):
        if self._det_doi:
            QApplication.clipboard().setText(self._det_doi)
            self.statusBar().showMessage(f"Copied DOI: {self._det_doi}", 3000)

    @staticmethod
    def _open_file(path):
        if path and os.path.exists(path):
            QDesktopServices.openUrl(QUrl.fromLocalFile(path))

    # --------------------------------------------------------------- common
    def log(self, msg):
        try:
            self.statusBar().showMessage(str(msg)[:140], 4000)
        except Exception:
            pass

    def _pick_dir(self):
        folder = QFileDialog.getExistingDirectory(
            self, "Choose download folder", self.config.download_dir())
        if folder:
            try:
                self.settings_dlg.set_download_dir.setText(folder)
            except Exception:
                pass

    def _check_mirrors(self):
        self.statusBar().showMessage("Mirror health check is not wired into this layout yet.", 4000)

    def _open_settings(self):
        self.settings_dlg.show()
        self.settings_dlg.raise_()
        self.settings_dlg.activateWindow()

    def _toggle_theme(self):
        theme = "light" if self.config.get("theme") == "dark" else "dark"
        self.config["theme"] = theme
        self.config.save()
        self._apply_theme(theme)
        self._plot_clusters()

    def _apply_theme(self, theme):
        app = QApplication.instance()
        if app is None:
            return
        dark = theme == "dark"
        if dark:
            css = """
            QMainWindow, QWidget { background: #22262f; color: #e6eaf2; }
            QFrame#topBar { background: #1b1f27; border-bottom: 1px solid #2f3542; }
            QLabel#subtitle { color: #8f99ab; }
            QLabel#muted { color: #8f99ab; }
            QLabel#sidebarHead { color: #7d8798; font-size: 10px; font-weight: 600; letter-spacing: 1px; }
            QFrame#sidebar { background: #1a1d24; border-right: 1px solid #2f3542; }
            QListWidget#navList { background: transparent; border: none; outline: 0; color: #c8cfdb; }
            QListWidget#navList::item { padding: 11px 12px; border-radius: 7px; margin: 2px 6px; }
            QListWidget#navList::item:selected { background: #2f6fbf; color: #ffffff; }
            QListWidget#navList::item:hover { background: #262c36; }
            QFrame#detailPanel { background: #1c2028; border-left: 1px solid #2f3542; }
            QLabel#detailTitle { color: #ffffff; }
            QLabel#detailCaption { color: #7d8798; font-size: 10px; font-weight: 600; letter-spacing: 1px; }
            QLabel#pageTitle { font-size: 20px; font-weight: 700; }
            QFrame#card { background: #1c2028; border: 1px solid #2f3542; border-radius: 8px; }
            QLineEdit, QPlainTextEdit, QTextEdit, QSpinBox { background: #171a21; color: #e6eaf2; border: 1px solid #363d4b; border-radius: 6px; padding: 5px 7px; }
            QPushButton { background: #2c333f; color: #e6eaf2; border: 1px solid #3a4250; border-radius: 6px; padding: 6px 12px; }
            QPushButton:hover { background: #374050; }
            QPushButton:disabled { color: #6b7280; background: #232832; }
            QPushButton#primary { background: #2f6fbf; border-color: #2f6fbf; color: #ffffff; font-weight: 600; }
            QPushButton#primary:hover { background: #3a7ed2; }
            QTableView { background: #1b1f27; alternate-background-color: #20242d; color: #e6eaf2; gridline-color: #2b313c; selection-background-color: #2f6fbf; selection-color: #ffffff; border: 1px solid #2f3542; border-radius: 6px; }
            QHeaderView::section { background: #262c36; color: #cdd5e2; border: none; padding: 7px 6px; font-weight: 600; }
            QListWidget#clusterList { background: #1b1f27; border: 1px solid #2f3542; border-radius: 6px; outline: 0; }
            QListWidget#clusterList::item { padding: 8px; border-bottom: 1px solid #262c36; }
            QListWidget#clusterList::item:selected { background: #2f6fbf; color: #ffffff; }
            QScrollArea { background: transparent; }
            QStatusBar { background: #1b1f27; color: #aab3c2; }
            QSplitter::handle { background: #2f3542; }
            """
        else:
            css = """
            QMainWindow, QWidget { background: #f7f8fa; color: #1e2430; }
            QFrame#topBar { background: #ffffff; border-bottom: 1px solid #dde2ea; }
            QLabel#subtitle { color: #6b7484; }
            QLabel#muted { color: #6b7484; }
            QLabel#sidebarHead { color: #8a93a3; font-size: 10px; font-weight: 600; letter-spacing: 1px; }
            QFrame#sidebar { background: #eef1f5; border-right: 1px solid #dde2ea; }
            QListWidget#navList { background: transparent; border: none; outline: 0; color: #2b3444; }
            QListWidget#navList::item { padding: 11px 12px; border-radius: 7px; margin: 2px 6px; }
            QListWidget#navList::item:selected { background: #2f6fbf; color: #ffffff; }
            QListWidget#navList::item:hover { background: #e2e8f0; }
            QFrame#detailPanel { background: #f0f2f6; border-left: 1px solid #dde2ea; }
            QLabel#detailTitle { color: #10151d; }
            QLabel#detailCaption { color: #8a93a3; font-size: 10px; font-weight: 600; letter-spacing: 1px; }
            QLabel#pageTitle { font-size: 20px; font-weight: 700; }
            QFrame#card { background: #ffffff; border: 1px solid #dde2ea; border-radius: 8px; }
            QLineEdit, QPlainTextEdit, QTextEdit, QSpinBox { background: #ffffff; color: #1e2430; border: 1px solid #cbd3df; border-radius: 6px; padding: 5px 7px; }
            QPushButton { background: #eef1f5; color: #1e2430; border: 1px solid #cbd3df; border-radius: 6px; padding: 6px 12px; }
            QPushButton:hover { background: #e2e8f0; }
            QPushButton:disabled { color: #a3abb8; }
            QPushButton#primary { background: #2f6fbf; border-color: #2f6fbf; color: #ffffff; font-weight: 600; }
            QPushButton#primary:hover { background: #3a7ed2; }
            QTableView { background: #ffffff; alternate-background-color: #f3f5f8; color: #1e2430; gridline-color: #e4e9f0; selection-background-color: #2f6fbf; selection-color: #ffffff; border: 1px solid #dde2ea; border-radius: 6px; }
            QHeaderView::section { background: #e9edf3; color: #3a4453; border: none; padding: 7px 6px; font-weight: 600; }
            QListWidget#clusterList { background: #ffffff; border: 1px solid #dde2ea; border-radius: 6px; outline: 0; }
            QListWidget#clusterList::item { padding: 8px; border-bottom: 1px solid #e9edf3; }
            QListWidget#clusterList::item:selected { background: #2f6fbf; color: #ffffff; }
            QScrollArea { background: transparent; }
            QStatusBar { background: #ffffff; color: #4a5464; }
            QSplitter::handle { background: #dde2ea; }
            """
        app.setStyleSheet(css)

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
