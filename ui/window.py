"""MainWindow: Mendeley-style single-window UI (Library / Fetch / Topics).

Layout: left navigation sidebar, top search + primary action, center table,
and a floating hover preview card. Backed by SQLite (lib/papers.db), with
downloads saved into paper_tank/ at the code root.
"""

import os
import re
import csv
import threading

from collections import defaultdict

try:
    import PyQt5
    from PyQt5.QtCore import Qt, QUrl, QSortFilterProxyModel, QEvent, QTimer, QObject, QSize
    from PyQt5.QtGui import QFont, QColor, QDesktopServices, QCursor
    from PyQt5.QtWidgets import (
        QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout, QGridLayout,
        QLabel, QLineEdit, QPushButton, QTextEdit, QTableView, QHeaderView,
        QFileDialog, QSpinBox, QProgressBar, QMessageBox, QSplitter,
        QPlainTextEdit, QFrame, QListWidget, QListWidgetItem,
        QStackedWidget, QAbstractItemView, QSizePolicy, QComboBox, QMenu,
        QTextBrowser, QCheckBox,
    )
except Exception:  # pragma: no cover
    PyQt5 = None
    Qt = QUrl = QSortFilterProxyModel = QEvent = QTimer = QObject = QSize = None
    QFont = QColor = QDesktopServices = QCursor = None
    QApplication = QMainWindow = QWidget = QVBoxLayout = QHBoxLayout = QGridLayout = None
    QLabel = QLineEdit = QPushButton = QTextEdit = QTableView = QHeaderView = None
    QFileDialog = QSpinBox = QProgressBar = QMessageBox = QSplitter = QPlainTextEdit = None
    QFrame = QListWidget = QListWidgetItem = QStackedWidget = None
    QAbstractItemView = QSizePolicy = QComboBox = QMenu = QTextBrowser = QCheckBox = None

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
from logic.parsers import detect_publisher_from_doi, parse_reference_file, parse_bib_file
from logic.cluster import HAVE_SKLEARN, cluster_texts, result_label
from logic.classify import (
    classify_by_article_type, classify_by_keywords, classify_by_venue,
    classify_by_venue_type,
)
from logic.ai import (
    AIClient, DEFAULT_AI_BASE_URL, DEFAULT_AI_MODEL, DEFAULT_AI_MAX_KEYWORDS,
    DEFAULT_AI_BATCH_SIZE, DEFAULT_AI_INSTRUCTIONS, match_bib_records,
    prepare_library_records,
)
from logic.system import open_url, reveal_in_filemanager, __version__
from logic.visual_abstract import (
    find_existing as find_visual_abstract,
    is_journal_paper,
    visual_abstract_dir,
)
from .models import DownloadResultsModel, LibraryModel
from .dialogs import SettingsDialog
from . import icons as ui_icons
from .workers import (
    AIAnalysisWorker, BulkWorker, KeywordAnalysisWorker, MetadataRefreshWorker,
    ScanWorker, VisualAbstractWorker,
)


CLUSTER_COLORS = [
    "#2f6fbf", "#e8712f", "#3aa06a", "#b44bb0", "#d4a017",
    "#1fa2b8", "#c04040", "#7a8b2f", "#5b5bd6", "#b06a3a",
]

# Default widths for LibraryModel columns: Year, Venue, DOI, Title, Authors,
# Keywords, Status, File.
PAPER_COLUMN_WIDTHS = [64, 230, 190, 380, 200, 260, 96, 220]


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


class PaperHoverCard(QFrame):
    """Floating, scrollable preview shown while hovering a paper row.

    Uses a ``Qt.ToolTip`` window so it never steals focus, and a QTextBrowser so
    long abstracts can be scrolled with the mouse wheel.
    """

    MAX_W = 460
    MAX_H = 320

    def __init__(self, parent=None):
        super().__init__(parent, Qt.ToolTip | Qt.FramelessWindowHint)
        self.setObjectName("paperHoverCard")
        self.setAttribute(Qt.WA_ShowWithoutActivating, True)
        self._dark = False
        self.browser = QTextBrowser(self)
        self.browser.setOpenExternalLinks(False)
        self.browser.setFocusPolicy(Qt.NoFocus)
        self.browser.setFrameShape(QFrame.NoFrame)
        self.browser.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.browser.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(10, 8, 10, 8)
        lay.addWidget(self.browser)
        self.setMinimumWidth(280)
        self.resize(420, 240)
        self._apply_style()

    def set_dark(self, dark):
        self._dark = bool(dark)
        self._apply_style()

    def _apply_style(self):
        if self._dark:
            self.setStyleSheet(
                "QFrame#paperHoverCard { background: #232833; border: 1px solid #3a4250;"
                " border-radius: 8px; }"
                "QTextBrowser { background: transparent; color: #e6eaf2; border: none; }")
        else:
            self.setStyleSheet(
                "QFrame#paperHoverCard { background: #ffffff; border: 1px solid #cbd3df;"
                " border-radius: 8px; }"
                "QTextBrowser { background: transparent; color: #1e2430; border: none; }")

    @staticmethod
    def _esc(text):
        from html import escape
        return escape(str(text or ""))

    def show_row(self, row, global_pos):
        """Fill the card from *row* and show it near *global_pos*."""
        title = self._esc(row.get("title") or "Untitled")
        venue = self._esc(row.get("journal") or row.get("publisher") or "Unknown venue")
        year = self._esc(row.get("year") or "")
        abstract = self._esc(row.get("abstract") or "")
        keywords = self._esc(row.get("keywords") or "")
        meta = " &nbsp;·&nbsp; ".join(p for p in [venue, year] if p)
        meta_color = "#39ff14" if self._dark else "#1565c0"
        body = abstract.replace("\n", "<br>") if abstract else "<i>No abstract available.</i>"
        kw_block = ""
        if keywords:
            kw_list = " · ".join(
                k.strip() for k in re.split(r"[;,]", keywords) if k.strip())
            kw_block = (
                "<hr style='border:0; border-top:1px solid #9aa4b2; margin:8px 0;'/>"
                f"<div style='font-size:14px;'><b>Keywords</b><br>{kw_list}</div>")
        self.browser.setHtml(
            f"<div style='font-size:14px; font-weight:600;'>{title}</div>"
            f"<div style='font-size:14px; color:{meta_color}; margin-top:2px;'>{meta}</div>"
            "<hr style='border:0; border-top:1px solid #9aa4b2; margin:8px 0;'/>"
            f"<div style='font-size:14px;'><b>Abstract</b><br>{body}</div>"
            f"{kw_block}")
        doc = self.browser.document()
        doc.setTextWidth(self.MAX_W - 28)
        height = int(doc.size().height()) + 46
        self.resize(self.MAX_W, max(130, min(self.MAX_H, height)))
        self._move_near(global_pos)
        self.show()
        self.raise_()

    def _move_near(self, global_pos):
        """Place the card beside the cursor, flipped/clamped to the screen."""
        screen = QApplication.screenAt(global_pos) if hasattr(QApplication, "screenAt") else None
        if screen is None:
            screen = QApplication.primaryScreen()
        avail = screen.availableGeometry() if screen else None
        x = global_pos.x() + 18
        y = global_pos.y() + 22
        w, h = self.width(), self.height()
        if avail is not None:
            if x + w > avail.right():
                x = global_pos.x() - w - 18
            if y + h > avail.bottom():
                y = global_pos.y() - h - 12
            x = max(avail.left() + 4, min(x, avail.right() - w - 4))
            y = max(avail.top() + 4, min(y, avail.bottom() - h - 4))
        self.move(x, y)


class _PaperHoverFilter(QObject):
    """Event filter that shows/hides a PaperHoverCard for a table's rows."""

    def __init__(self, main, table, model, proxy, card):
        super().__init__(table)
        self.main = main
        self.table = table
        self.viewport = table.viewport()
        self.model = model
        self.proxy = proxy
        self.card = card
        self._row_key = None
        self._pending = None
        self._show_timer = QTimer(self)
        self._show_timer.setSingleShot(True)
        self._show_timer.setInterval(320)
        self._show_timer.timeout.connect(self._show_pending)
        self._hide_timer = QTimer(self)
        self._hide_timer.setSingleShot(True)
        self._hide_timer.setInterval(220)
        self._hide_timer.timeout.connect(self._hide_if_outside)

    def eventFilter(self, obj, event):
        et = event.type()
        if obj is self.viewport:
            if et == QEvent.MouseMove:
                self._on_move(event.pos())
            elif et == QEvent.MouseButtonPress:
                self._hide()
            elif et in (QEvent.Leave, QEvent.Hide, QEvent.Wheel):
                self._schedule_hide()
        elif obj is self.card:
            if et == QEvent.Enter:
                self._hide_timer.stop()
            elif et == QEvent.Leave:
                self._schedule_hide()
        return False

    def _on_move(self, pos):
        index = self.table.indexAt(pos)
        if not index.isValid():
            self._schedule_hide()
            return
        row = self.model.row_at(self.proxy.mapToSource(index).row())
        if not row:
            self._schedule_hide()
            return
        key = row.get("id") or (row.get("doi"), row.get("file_path"), row.get("title"))
        self._hide_timer.stop()
        self._pending = (row, self.viewport.mapToGlobal(pos))
        if key != self._row_key:
            self._row_key = key
            self.card.hide()
        if not self.card.isVisible():
            self._show_timer.start()

    def _show_pending(self):
        if not self._pending:
            return
        row, pos = self._pending
        self.main._style_hover_card(self.card)
        self.card.show_row(row, pos)

    def _schedule_hide(self):
        self._show_timer.stop()
        self._pending = None
        if self.card.isVisible():
            self._hide_timer.start()

    def _hide_if_outside(self):
        cursor = QCursor.pos()
        if self.card.isVisible() and self.card.rect().contains(
                self.card.mapFromGlobal(cursor)):
            return
        self._hide()

    def _hide(self):
        self._show_timer.stop()
        self._hide_timer.stop()
        self._row_key = None
        self._pending = None
        self.card.hide()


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
            short = result_label(result, cid, max_terms=2, max_len=26)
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
            lines.append(f"\n=== {result_label(result, cid)}  ({n} papers)")
            if terms:
                lines.append("terms: " + ", ".join(terms))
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
        self._keyword_worker = None
        self._visual_worker = None
        self._ai_worker = None
        self._ai_last_dry_run = False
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

        # Hover preview cards (one per paper table)
        self._hover_cards = []

        # Themed SVG icons: track every decorated button so a theme toggle can
        # re-tint it, plus nav entries and the dynamic primary-action icon.
        self._iconed_buttons = []
        self._nav_items = []
        self._primary_icon = None
        self._search_icon_action = None

        self._build_ui()
        self._apply_theme(config.get("theme", "light"))
        self._set_page(0)
        try:
            db.migrate_downloads_json()
        except Exception:
            pass
        self._refresh_library()

    # --------------------------------------------------------------- icons
    def _icon_color(self, role="text"):
        """Return a theme-appropriate colour for an icon role."""
        dark = self.config.get("theme", "light") == "dark"
        palette = {
            "text": "#e6eaf2" if dark else "#2b3444",
            "muted": "#8f99ab" if dark else "#6b7484",
            "primary": "#ffffff",
            "danger": "#ff7b7b" if dark else "#c0392b",
            "accent": "#cfe0ff" if dark else "#2f6fbf",
        }
        return palette.get(role, palette["text"])

    def _icon(self, name, role="text", size=18):
        """Load a themed icon, or ``None`` when the asset is unavailable."""
        if not ui_icons.available(name):
            return None
        return ui_icons.icon(name, self._icon_color(role), size)

    def _decorate(self, button, name, role="text", size=18):
        """Attach a themed icon to *button* and remember it for theme swaps."""
        if button is None:
            return button
        button.setIcon(self._icon(name, role, size))
        button.setIconSize(QSize(size, size))
        self._iconed_buttons.append((button, name, role, size))
        return button

    def _refresh_nav_icons(self):
        """Re-tint sidebar nav icons (selected row uses white iconography)."""
        nav = getattr(self, "nav", None)
        if nav is None:
            return
        current = nav.currentRow()
        for row, (item, name) in enumerate(getattr(self, "_nav_items", [])):
            role = "primary" if row == current else "text"
            item.setIcon(self._icon(name, role, 18))

    def _set_primary_icon(self, name):
        """Swap the top-bar primary action icon (page-dependent)."""
        self._primary_icon = name
        btn = getattr(self, "primary_btn", None)
        if btn is not None and name:
            btn.setIcon(self._icon(name, "primary", 18))
            btn.setIconSize(QSize(18, 18))

    def _refresh_icons(self):
        """Re-render every tracked icon after a light/dark theme change."""
        for button, name, role, size in getattr(self, "_iconed_buttons", []):
            icon = self._icon(name, role, size)
            if icon is not None:
                button.setIcon(icon)
        if getattr(self, "theme_btn", None) is not None:
            dark = self.config.get("theme", "light") == "dark"
            self.theme_btn.setIcon(
                self._icon("sun" if dark else "moon", "text", 18))
        self._refresh_nav_icons()
        if self._search_icon_action is not None:
            self._search_icon_action.setIcon(self._icon("search", "muted", 16))
        if self._primary_icon:
            self._set_primary_icon(self._primary_icon)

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

        self.stack = QStackedWidget()
        self.stack.addWidget(self._build_fetch_page())
        self.stack.addWidget(self._build_library_page())
        self.stack.addWidget(self._build_topics_page())
        self.stack.addWidget(self._build_ai_page())
        body.addWidget(self.stack, 1)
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
        self._search_icon_action = self.search_edit.addAction(
            self._icon("search", "muted", 16), QLineEdit.LeadingPosition)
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
        self.nav.setIconSize(QSize(18, 18))
        for text, icon_name in (("Fetch", "download-cloud"),
                                ("Library", "book-open"),
                                ("Topics", "bar-chart-2"),
                                ("AI Analysis", "cpu")):
            item = QListWidgetItem("  " + text)
            self.nav.addItem(item)
            self._nav_items.append((item, icon_name))
        self.nav.currentRowChanged.connect(self._set_page)
        lay.addWidget(self.nav)
        lay.addStretch(1)

        self.btn_settings = QPushButton("Settings")
        self._decorate(self.btn_settings, "settings")
        self.btn_settings.clicked.connect(self._open_settings)
        lay.addWidget(self.btn_settings)
        self.theme_btn = QPushButton("Toggle theme")
        self.theme_btn.setIconSize(QSize(18, 18))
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
        self._decorate(btn_clear, "trash-2", "danger")
        head.addWidget(btn_clear)
        btn_refresh = QPushButton("Refresh")
        btn_refresh.clicked.connect(self._refresh_library)
        self._decorate(btn_refresh, "refresh-cw")
        head.addWidget(btn_refresh)
        btn_meta = QPushButton("Repair metadata")
        btn_meta.setToolTip("Re-fetch titles/authors/year for damaged or identifier-only titles (by DOI)")
        btn_meta.clicked.connect(self._lib_refresh_metadata)
        self._decorate(btn_meta, "tool")
        head.addWidget(btn_meta)
        btn_keywords = QPushButton("Deep keywords")
        btn_keywords.setToolTip(
            "Extract author keywords and rank phrases from each PDF's first page, "
            "title and abstract, then merge them into the stored keywords")
        btn_keywords.clicked.connect(self._lib_analyze_keywords)
        self._decorate(btn_keywords, "tag")
        head.addWidget(btn_keywords)
        btn_scan = QPushButton("Scan folder…")
        btn_scan.clicked.connect(self._lib_scan)
        self._decorate(btn_scan, "folder-plus")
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
        self.lib_table.sortByColumn(0, Qt.DescendingOrder)
        self.lib_table.doubleClicked.connect(self._on_library_double_click)
        self._configure_paper_columns(self.lib_table)
        self._attach_paper_menu(self.lib_table, self.lib_model, self.lib_proxy)
        self._attach_hover_card(self.lib_table, self.lib_model, self.lib_proxy)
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
        self._decorate(btn_browse, "folder")
        il.addWidget(btn_browse, 0, 2)
        il.addWidget(QLabel("Or paste DOIs:"), 1, 0, Qt.AlignTop)
        self.fetch_paste = QPlainTextEdit()
        self.fetch_paste.setMaximumHeight(64)
        self.fetch_paste.setPlaceholderText("10.1234/abc\n10.5678/def")
        il.addWidget(self.fetch_paste, 1, 1)
        btn_paste = QPushButton("Load DOIs")
        btn_paste.clicked.connect(self._fetch_load_paste)
        self._decorate(btn_paste, "clipboard")
        il.addWidget(btn_paste, 1, 2)
        il.addWidget(QLabel("Compare folder:"), 2, 0)
        self.fetch_folder_edit = QLineEdit()
        self.fetch_folder_edit.setPlaceholderText("folder with downloaded PDFs (optional)")
        il.addWidget(self.fetch_folder_edit, 2, 1)
        btn_compare = QPushButton("Scan & compare")
        btn_compare.clicked.connect(self._fetch_scan_folder)
        self._decorate(btn_compare, "columns")
        il.addWidget(btn_compare, 2, 2)
        v.addWidget(imp)

        self.fetch_model = DownloadResultsModel(self)
        self.fetch_table = QTableView()
        self.fetch_table.setModel(self.fetch_model)
        self._style_table(self.fetch_table)
        self.fetch_table.setSortingEnabled(False)
        v.addWidget(self.fetch_table, 1)

        row = QHBoxLayout()
        btn_dl = QPushButton("Download missing")
        btn_dl.setObjectName("primary")
        btn_dl.clicked.connect(self._fetch_download_missing)
        self._decorate(btn_dl, "download-cloud", "primary")
        row.addWidget(btn_dl)
        btn_export = QPushButton("Export missing list")
        btn_export.clicked.connect(self._fetch_export_missing)
        self._decorate(btn_export, "download")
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

        head.addWidget(QLabel("Group by:"))
        self.group_combo = QComboBox()
        self.group_combo.addItem("Topic (TF-IDF)", "topic")
        self.group_combo.addItem("Venue type (journal / conference)", "venue_type")
        self.group_combo.addItem("Article type (review / research)", "article_type")
        self.group_combo.addItem("Top venues (exact name)", "venue")
        self.group_combo.addItem("Custom keyword clusters", "keywords")
        head.addWidget(self.group_combo)

        self.k_label = QLabel("clusters (k):")
        head.addWidget(self.k_label)
        self.cluster_k_spin = QSpinBox()
        self.cluster_k_spin.setRange(2, 40)
        self.cluster_k_spin.setValue(4)
        head.addWidget(self.cluster_k_spin)
        btn_run = QPushButton("Cluster library")
        btn_run.setObjectName("primary")
        btn_run.clicked.connect(self._run_cluster_library)
        self._decorate(btn_run, "bar-chart-2", "primary")
        self.cluster_btn = btn_run
        head.addWidget(btn_run)
        self.cluster_count = QLabel("Not clustered yet")
        self.cluster_count.setObjectName("muted")
        head.addWidget(self.cluster_count)
        head.addStretch(1)
        v.addLayout(head)

        # Keyword cluster editor (shown only for the custom-keyword mode).
        self.keyword_box = QWidget()
        kb = QVBoxLayout(self.keyword_box)
        kb.setContentsMargins(0, 0, 0, 0)
        kb.setSpacing(4)
        hint = QLabel(
            "One cluster per line: <b>Name: keyword, keyword, …</b> — papers are "
            "matched on title, abstract and keywords (title weighted).")
        hint.setObjectName("muted")
        hint.setWordWrap(True)
        kb.addWidget(hint)
        self.keyword_edit = QPlainTextEdit()
        self.keyword_edit.setPlaceholderText(
            "Locomotion: gait, walking, trot, quadruped, locomotion\n"
            "Control: control, mpc, model predictive, stability\n"
            "Learning: learning, neural, reinforcement, policy")
        self.keyword_edit.setPlainText(self.config.get("keyword_clusters") or "")
        self.keyword_edit.setMaximumHeight(96)
        self.keyword_edit.setTabChangesFocus(True)
        kb.addWidget(self.keyword_edit)
        self.keyword_box.setVisible(False)
        v.addWidget(self.keyword_box)

        # Restore the last-used grouping mode.
        self.group_combo.currentIndexChanged.connect(self._on_group_mode_changed)
        saved_mode = self.config.get("classify_mode") or "topic"
        idx = self.group_combo.findData(saved_mode)
        self.group_combo.setCurrentIndex(idx if idx >= 0 else 0)
        self._sync_topics_controls()

        hsplit = QSplitter(Qt.Horizontal)
        hsplit.setChildrenCollapsible(False)

        self.cluster_list = QListWidget()
        self.cluster_list.setObjectName("clusterList")
        self.cluster_list.setMinimumWidth(200)
        self.cluster_list.setMaximumWidth(300)
        self.cluster_list.setWordWrap(True)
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
        self._configure_paper_columns(self.topic_table)
        self._attach_paper_menu(self.topic_table, self.topic_model, self.topic_proxy)
        self._attach_hover_card(self.topic_table, self.topic_model, self.topic_proxy)
        vsplit.addWidget(self.topic_table)
        vsplit.setSizes([260, 320])
        hsplit.addWidget(vsplit)
        hsplit.setStretchFactor(0, 0)
        hsplit.setStretchFactor(1, 1)
        v.addWidget(hsplit, 1)
        return w

    # ---- AI Analysis page
    def _build_ai_page(self):
        """Collect an AI endpoint, a task, and library/bib data, then run it."""
        w = QWidget()
        v = QVBoxLayout(w)
        v.setContentsMargins(16, 14, 16, 14)
        v.setSpacing(10)

        head = QHBoxLayout()
        title = QLabel("AI Analysis")
        title.setObjectName("pageTitle")
        head.addWidget(title)
        self.ai_status_label = QLabel("Ready")
        self.ai_status_label.setObjectName("muted")
        head.addWidget(self.ai_status_label)
        head.addStretch(1)
        v.addLayout(head)

        hint = QLabel(
            "Send a task and library data to an OpenAI-compatible model. "
            "Choose <b>Refine library keywords</b>, review a preview if you like, "
            "then write the refined keywords back to the catalog.")
        hint.setObjectName("muted")
        hint.setWordWrap(True)
        v.addWidget(hint)

        # Connection settings (OpenAI, OpenRouter, Groq, Ollama/LM Studio, …).
        conn = QFrame()
        conn.setObjectName("card")
        cg = QGridLayout(conn)
        cg.setContentsMargins(12, 10, 12, 10)
        cg.setHorizontalSpacing(8)
        cg.setVerticalSpacing(6)
        cg.addWidget(QLabel("API base URL:"), 0, 0)
        self.ai_base_url = QLineEdit(
            self.config.get("ai_base_url") or DEFAULT_AI_BASE_URL)
        self.ai_base_url.setPlaceholderText(DEFAULT_AI_BASE_URL)
        self.ai_base_url.setToolTip(
            "Any OpenAI-compatible base URL, e.g. https://api.openai.com/v1 or "
            "http://localhost:11434/v1 for Ollama.")
        cg.addWidget(self.ai_base_url, 0, 1)
        cg.addWidget(QLabel("Model:"), 0, 2)
        self.ai_model = QLineEdit(self.config.get("ai_model") or DEFAULT_AI_MODEL)
        self.ai_model.setPlaceholderText(DEFAULT_AI_MODEL)
        cg.addWidget(self.ai_model, 0, 3)
        cg.addWidget(QLabel("API key:"), 1, 0)
        self.ai_api_key = QLineEdit(self.config.get("ai_api_key") or "")
        self.ai_api_key.setEchoMode(QLineEdit.Password)
        self.ai_api_key.setPlaceholderText("Uses OPENAI_API_KEY if left empty")
        cg.addWidget(self.ai_api_key, 1, 1)
        cg.addWidget(QLabel("Batch size:"), 1, 2)
        self.ai_batch_spin = QSpinBox()
        self.ai_batch_spin.setRange(1, 50)
        self.ai_batch_spin.setValue(int(self.config.get("ai_batch_size")
                                        or DEFAULT_AI_BATCH_SIZE))
        self.ai_batch_spin.setToolTip("Papers sent to the model per request")
        cg.addWidget(self.ai_batch_spin, 1, 3)
        cg.addWidget(QLabel("Max keywords:"), 2, 0)
        self.ai_max_kw_spin = QSpinBox()
        self.ai_max_kw_spin.setRange(3, 30)
        self.ai_max_kw_spin.setValue(int(self.config.get("ai_max_keywords")
                                         or DEFAULT_AI_MAX_KEYWORDS))
        cg.addWidget(self.ai_max_kw_spin, 2, 1)
        self.ai_apply = QCheckBox("Write results to the library")
        self.ai_apply.setChecked(True)
        self.ai_apply.setToolTip(
            "Uncheck for a dry run: the log previews changes without saving them")
        self.ai_apply.toggled.connect(self._sync_ai_controls)
        cg.addWidget(self.ai_apply, 2, 2, 1, 2)
        v.addWidget(conn)

        # Task + data source.
        task = QFrame()
        task.setObjectName("card")
        tg = QGridLayout(task)
        tg.setContentsMargins(12, 10, 12, 10)
        tg.setHorizontalSpacing(8)
        tg.setVerticalSpacing(6)
        tg.addWidget(QLabel("Task:"), 0, 0)
        self.ai_task = QComboBox()
        self.ai_task.addItem("Refine library keywords", "refine_keywords")
        tg.addWidget(self.ai_task, 0, 1)
        tg.addWidget(QLabel("Source:"), 0, 2)
        self.ai_source = QComboBox()
        self.ai_source.addItem("Library catalog (papers.db)", "library")
        self.ai_source.addItem("BibTeX file (.bib)", "bib")
        self.ai_source.currentIndexChanged.connect(self._on_ai_source_changed)
        tg.addWidget(self.ai_source, 0, 3)

        tg.addWidget(QLabel("BibTeX file:"), 1, 0)
        self.ai_bib_edit = QLineEdit()
        self.ai_bib_edit.setPlaceholderText("library.bib — entries are matched to catalog rows")
        tg.addWidget(self.ai_bib_edit, 1, 1, 1, 2)
        self.ai_bib_browse = QPushButton("Browse…")
        self.ai_bib_browse.clicked.connect(self._pick_ai_bib)
        self._decorate(self.ai_bib_browse, "folder")
        tg.addWidget(self.ai_bib_browse, 1, 3)

        tg.addWidget(QLabel("Extra instructions:"), 2, 0, Qt.AlignTop)
        self.ai_instructions = QPlainTextEdit()
        self.ai_instructions.setPlaceholderText(DEFAULT_AI_INSTRUCTIONS)
        self.ai_instructions.setPlainText(self.config.get("ai_instructions") or "")
        self.ai_instructions.setMaximumHeight(74)
        self.ai_instructions.setTabChangesFocus(True)
        tg.addWidget(self.ai_instructions, 2, 1, 1, 3)

        actions = QHBoxLayout()
        self.ai_run_btn = QPushButton("Run AI analysis")
        self.ai_run_btn.setObjectName("primary")
        self._decorate(self.ai_run_btn, "zap", "primary")
        self.ai_run_btn.clicked.connect(self._run_ai_analysis)
        actions.addWidget(self.ai_run_btn)
        self.ai_stop_btn = QPushButton("Stop")
        self._decorate(self.ai_stop_btn, "stop-circle", "danger")
        self.ai_stop_btn.setEnabled(False)
        self.ai_stop_btn.clicked.connect(self._stop_ai_analysis)
        actions.addWidget(self.ai_stop_btn)
        actions.addStretch(1)
        self.ai_progress = QProgressBar()
        self.ai_progress.setMaximumWidth(260)
        self.ai_progress.setValue(0)
        actions.addWidget(self.ai_progress)
        tg.addLayout(actions, 3, 0, 1, 4)
        v.addWidget(task)

        self.ai_log = QPlainTextEdit()
        self.ai_log.setObjectName("logView")
        self.ai_log.setReadOnly(True)
        self.ai_log.setMaximumBlockCount(5000)
        self.ai_log.setPlaceholderText(
            "AI activity and per-paper results appear here.")
        v.addWidget(self.ai_log, 1)

        self._on_ai_source_changed()
        self._sync_ai_controls()
        return w

    # ---- AI Analysis actions
    def _on_ai_source_changed(self, *_args):
        """Enable the BibTeX picker only when that source is selected."""
        if hasattr(self, "ai_source"):
            self._sync_ai_controls()

    def _sync_ai_controls(self, *_args):
        """Keep the AI page buttons, source picker and primary action in sync."""
        if not hasattr(self, "ai_run_btn"):
            return
        running = (self._ai_worker is not None
                   and self._ai_worker.isRunning())
        is_bib = self.ai_source.currentData() == "bib"
        self.ai_bib_edit.setEnabled(is_bib and not running)
        self.ai_bib_browse.setEnabled(is_bib and not running)
        self.ai_task.setEnabled(not running)
        self.ai_source.setEnabled(not running)
        self.ai_apply.setEnabled(not running)
        self.ai_run_btn.setEnabled(not running)
        self.ai_stop_btn.setEnabled(running)
        label = ("Run AI analysis" if self.ai_apply.isChecked()
                 else "Preview AI changes")
        self.ai_run_btn.setText(label)
        if (getattr(self, "stack", None) is not None
                and self.stack.currentIndex() == 3):
            self.primary_btn.setText(label)
            self._set_primary_icon("zap")
            self.primary_btn.setEnabled(not running)

    def _pick_ai_bib(self):
        """Choose a BibTeX file whose entries refine matching library rows."""
        start = self.ai_bib_edit.text().strip() or self.config.download_dir() or os.getcwd()
        path, _ = QFileDialog.getOpenFileName(
            self, "Choose a BibTeX file", start,
            "BibTeX files (*.bib);;All files (*)")
        if path:
            self.ai_bib_edit.setText(path)

    def _persist_ai_settings(self):
        """Save the connection + task options to config.json."""
        self.config["ai_base_url"] = (
            self.ai_base_url.text().strip() or DEFAULT_AI_BASE_URL)
        self.config["ai_api_key"] = self.ai_api_key.text().strip()
        self.config["ai_model"] = (
            self.ai_model.text().strip() or DEFAULT_AI_MODEL)
        self.config["ai_batch_size"] = self.ai_batch_spin.value()
        self.config["ai_max_keywords"] = self.ai_max_kw_spin.value()
        self.config["ai_instructions"] = self.ai_instructions.toPlainText().strip()
        self.config.save()

    def _ai_log_line(self, message):
        """Append one line to the AI activity log."""
        if hasattr(self, "ai_log"):
            self.ai_log.appendPlainText(str(message))

    def _run_ai_analysis(self):
        """Validate the AI form, prepare records, and start the worker."""
        if self._ai_worker is not None and self._ai_worker.isRunning():
            QMessageBox.information(
                self, "AI Analysis", "An AI analysis is already running.")
            return
        library_rows = db.get_all_papers()
        if not library_rows:
            QMessageBox.information(
                self, "AI Analysis",
                "The library is empty. Scan a folder or download papers first.")
            return

        source = self.ai_source.currentData()
        if source == "bib":
            path = self.ai_bib_edit.text().strip()
            if not path or not os.path.isfile(path):
                QMessageBox.information(
                    self, "AI Analysis",
                    "Choose an existing .bib file, or switch the source to the "
                    "library catalog.")
                return
            try:
                bib_records = parse_bib_file(path)
            except Exception as error:
                QMessageBox.critical(
                    self, "AI Analysis",
                    f"Could not parse that BibTeX file:\n{error}")
                return
            records, stats = match_bib_records(bib_records, library_rows)
            self._ai_log_line(
                f"BibTeX: {stats['matched']} entr"
                f"{'y' if stats['matched'] == 1 else 'ies'} matched to library "
                f"rows; {stats['unmatched']} unmatched (ignored).")
            if not records:
                QMessageBox.information(
                    self, "AI Analysis",
                    "None of the BibTeX entries matched a library row by DOI or "
                    "title. Nothing to update.")
                return
        else:
            records = prepare_library_records(library_rows)

        apply = self.ai_apply.isChecked()
        self._ai_last_dry_run = not apply
        self._persist_ai_settings()
        client = AIClient(
            self.ai_base_url.text().strip() or DEFAULT_AI_BASE_URL,
            self.ai_api_key.text().strip(),
            self.ai_model.text().strip() or DEFAULT_AI_MODEL)
        worker = AIAnalysisWorker(
            records, client,
            batch_size=self.ai_batch_spin.value(),
            max_keywords=self.ai_max_kw_spin.value(),
            instructions=(self.ai_instructions.toPlainText().strip()
                          or DEFAULT_AI_INSTRUCTIONS),
            apply=apply, parent=self)
        self._ai_worker = worker
        worker.progress.connect(self._on_ai_progress)
        worker.row_updated.connect(self._on_ai_row_updated)
        worker.done.connect(self._on_ai_finished)
        worker.failed.connect(self._on_ai_failed)
        worker.finished.connect(self._sync_ai_controls)
        self.ai_progress.setMaximum(max(1, len(records)))
        self.ai_progress.setValue(0)
        self.ai_status_label.setText(
            f"Analyzing {len(records)} paper(s) with {client.model}…")
        self._ai_log_line(
            f"Task: {self.ai_task.currentText()} · source: "
            f"{self.ai_source.currentText()} · "
            f"{'write to library' if apply else 'dry run (no writes)'}")
        self._ai_log_line(
            f"Endpoint: {client.endpoint()} · model: {client.model} · "
            f"papers: {len(records)} · batch: {self.ai_batch_spin.value()}")
        self._sync_ai_controls()
        worker.start()

    def _stop_ai_analysis(self):
        """Ask the running AI worker to stop after the current paper."""
        if self._ai_worker is not None and self._ai_worker.isRunning():
            self._ai_worker.request_stop()
            self.ai_status_label.setText("Stopping after the current paper…")
            self._ai_log_line("Stop requested.")

    def _on_ai_progress(self, done, total, message):
        """Update the page progress bar and log the model's progress."""
        if total and total > 0:
            self.ai_progress.setMaximum(int(total))
            self.ai_progress.setValue(int(done))
        self.ai_status_label.setText(f"{done}/{total} paper(s) processed")
        if message:
            self._ai_log_line(message)

    def _on_ai_row_updated(self, paper_id, keywords):
        """Reflect one refined keyword list in the library/topic tables."""
        for row in getattr(self, "lib_rows", []):
            if row.get("id") == paper_id:
                row["keywords"] = keywords
        model = getattr(self, "lib_model", None)
        if model is not None:
            model.update_keywords(paper_id, keywords)
        topic_model = getattr(self, "topic_model", None)
        if topic_model is not None:
            topic_model.update_keywords(paper_id, keywords)

    def _on_ai_finished(self, summary):
        """Summarize an AI run, reload the library when rows were written."""
        self._ai_worker = None
        summary = summary or {}
        if summary.get("applied"):
            self._refresh_library()
        message = (
            f"AI run complete: {summary.get('updated', 0)} updated, "
            f"{summary.get('unchanged', 0)} unchanged, "
            f"{summary.get('skipped', 0)} skipped, "
            f"{summary.get('failed', 0)} failed.")
        if summary.get("stopped"):
            message += " Stopped early."
        if not summary.get("applied"):
            message += " Dry run: no library rows were written."
        self._ai_log_line(message)
        for error in summary.get("errors") or []:
            self._ai_log_line("[!] " + str(error))
        self.ai_status_label.setText(message)
        self._sync_ai_controls()
        QMessageBox.information(self, "AI Analysis", message)

    def _on_ai_failed(self, message):
        """Report a fatal AI error (network, auth, unusable response)."""
        self._ai_worker = None
        self._ai_log_line("[!] " + str(message))
        self.ai_status_label.setText("AI analysis failed.")
        self._sync_ai_controls()
        QMessageBox.critical(self, "AI Analysis", str(message)[:1200])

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

    @staticmethod
    def _configure_paper_columns(table):
        """Make every paper column drag-resizable and apply default widths."""
        hdr = table.horizontalHeader()
        hdr.setStretchLastSection(False)
        hdr.setMinimumSectionSize(40)
        hdr.setSectionResizeMode(QHeaderView.Interactive)
        widths = PAPER_COLUMN_WIDTHS
        for c in range(len(LibraryModel.COLUMNS)):
            hdr.setSectionResizeMode(c, QHeaderView.Interactive)
            hdr.resizeSection(c, widths[c] if c < len(widths) else 120)
        table.setHorizontalScrollMode(QAbstractItemView.ScrollPerPixel)

    def _attach_hover_card(self, table, model, proxy):
        """Show a scrollable details card while the mouse hovers a paper row."""
        card = PaperHoverCard(self)
        self._style_hover_card(card)
        table.setMouseTracking(True)
        table.viewport().setMouseTracking(True)
        flt = _PaperHoverFilter(self, table, model, proxy, card)
        table.viewport().installEventFilter(flt)
        card.installEventFilter(flt)
        table._hover_filter = flt  # keep references alive with the table
        table._hover_card = card
        self._hover_cards.append(card)

    def _style_hover_card(self, card):
        dark = self.config.get("theme", "light") == "dark"
        card.set_dark(dark)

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

    # --------------------------------------------------- paper delete actions
    def _attach_paper_menu(self, table, model, proxy):
        """Right-click a paper row to remove it from the catalog and/or delete its PDF."""
        table.setContextMenuPolicy(Qt.CustomContextMenu)
        table.customContextMenuRequested.connect(
            lambda pos, t=table, m=model, p=proxy:
                self._show_paper_context_menu(t, m, p, pos))

    @staticmethod
    def _paper_path(row):
        """Best absolute path for a row's PDF (empty when unknown)."""
        return (row.get("file_path_abs") or row.get("file_path")
                or row.get("file") or row.get("location") or "")

    def _paper_menu_actions(self, row):
        """Return ``(label, key, enabled)`` rows for a paper's context menu."""
        path = self._paper_path(row)
        has_path = bool(path) and os.path.exists(path)
        has_file = bool(path) and os.path.isfile(path)
        has_doi = bool(row.get("doi"))
        has_id = row.get("id") is not None
        has_entry = has_id or has_doi
        actions = [
            ("Open PDF", "open", has_file),
            ("Reveal in folder", "reveal", has_path),
            ("Copy DOI", "copy_doi", has_doi),
        ]
        # Graphical / visual abstracts are only meaningful for journal papers.
        if is_journal_paper(row):
            visual_path = self._visual_abstract_path(row)
            actions.append((
                "Open visual abstract" if visual_path else "Download visual abstract",
                "visual_abstract", bool(visual_path or has_doi)))
        actions.extend([
            (("Re-analyze keywords" if has_file else
              "Analyze keywords (metadata only)"), "keywords", has_id),
            None,
            ("Remove from library", "remove", has_entry),
            ("Delete PDF file (keep in library)", "delete_file", has_file),
            None,
            ("Delete from library and disk", "delete_both", has_entry or has_file),
        ])
        return actions

    def _visual_abstract_path(self, row):
        """Cached visual-abstract file for *row*, or ``""`` when absent."""
        doi = row.get("doi") or ""
        if not doi:
            return ""
        try:
            folder = visual_abstract_dir(self.config.download_dir())
            return find_visual_abstract(doi, folder) or ""
        except Exception:
            return ""

    def _show_paper_context_menu(self, table, model, proxy, pos):
        index = table.indexAt(pos)
        if not index.isValid():
            return
        row = model.row_at(proxy.mapToSource(index).row())
        if not row:
            return
        table.setCurrentIndex(index)

        menu = QMenu(self)
        actions = {}
        menu_icons = {
            "open": ("file-text", "text"),
            "reveal": ("folder", "text"),
            "copy_doi": ("copy", "text"),
            "visual_abstract": ("image", "accent"),
            "keywords": ("tag", "text"),
            "remove": ("x-circle", "danger"),
            "delete_file": ("trash", "danger"),
            "delete_both": ("trash-2", "danger"),
        }
        for spec in self._paper_menu_actions(row):
            if spec is None:
                menu.addSeparator()
                continue
            label, key, enabled = spec
            act = menu.addAction(label)
            icon_spec = menu_icons.get(key)
            if icon_spec:
                act.setIcon(self._icon(icon_spec[0], icon_spec[1], 16))
            act.setEnabled(enabled)
            actions[act] = key
        chosen = menu.exec_(table.viewport().mapToGlobal(pos))
        if chosen is None:
            return
        key = actions.get(chosen)
        if key == "open":
            self._open_pdf_row(row)
        elif key == "reveal":
            self._reveal_pdf_row(row)
        elif key == "copy_doi":
            self._copy_doi_row(row)
        elif key == "visual_abstract":
            self._visual_abstract_row(row)
        elif key == "keywords":
            self._analyze_keywords_row(row)
        elif key == "remove":
            self._delete_paper_catalog(row)
        elif key == "delete_file":
            self._delete_paper_file(row, keep_row=True)
        elif key == "delete_both":
            self._delete_paper_everything(row)

    def _open_pdf_row(self, row):
        path = self._paper_path(row)
        if path and os.path.isfile(path):
            self._open_file(path)
        else:
            self.statusBar().showMessage("The PDF file is not on disk.", 4000)

    def _reveal_pdf_row(self, row):
        path = self._paper_path(row)
        folder = path if os.path.isdir(path) else os.path.dirname(path)
        if folder and os.path.isdir(folder):
            reveal_in_filemanager(path if os.path.exists(path) else folder)
        else:
            self.statusBar().showMessage("The paper's folder was not found.", 4000)

    def _copy_doi_row(self, row):
        doi = row.get("doi") or ""
        if doi:
            QApplication.clipboard().setText(doi)
            self.statusBar().showMessage(f"Copied DOI: {doi}", 3000)

    def _visual_abstract_row(self, row):
        """Open a cached visual abstract or start a background search."""
        if not is_journal_paper(row):
            return
        existing = self._visual_abstract_path(row)
        if existing:
            self._open_file(existing)
            return
        doi = (row.get("doi") or "").strip()
        if not doi:
            QMessageBox.information(
                self, "Visual abstract",
                "This paper has no DOI, so a visual abstract cannot be located.")
            return
        if self._visual_worker is not None and self._visual_worker.isRunning():
            QMessageBox.information(
                self, "Visual abstract",
                "A visual-abstract search is already running.")
            return
        self.statusBar().showMessage(f"Searching for a visual abstract for {doi}…", 0)
        worker = VisualAbstractWorker(
            row, self.config.download_dir(), self.config, parent=self)
        self._visual_worker = worker
        worker.progress.connect(self._on_scan_progress)
        worker.done.connect(self._on_visual_abstract_done)
        worker.failed.connect(self._on_visual_abstract_failed)
        worker.start()

    def _on_visual_abstract_done(self, result):
        status = (result or {}).get("status")
        path = (result or {}).get("path") or ""
        if status in ("downloaded", "exists") and path:
            if status == "exists":
                self.statusBar().showMessage(f"Visual abstract: {path}", 9000)
                QMessageBox.information(
                    self, "Visual abstract",
                    f"This paper already has a saved visual abstract:\n\n{path}")
            else:
                self.statusBar().showMessage(f"Visual abstract saved: {path}", 9000)
                QMessageBox.information(
                    self, "Visual abstract",
                    f"Saved the visual abstract to:\n\n{path}")
        elif status == "no_doi":
            QMessageBox.information(
                self, "Visual abstract", "This paper has no DOI.")
        else:
            QMessageBox.information(
                self, "Visual abstract",
                (result or {}).get("detail")
                or "No graphical or visual abstract was found for this paper.")

    def _on_visual_abstract_failed(self, message):
        self.statusBar().showMessage("Visual-abstract search failed.", 5000)
        QMessageBox.critical(self, "Visual abstract", message)

    def _remove_catalog_row(self, row):
        """Delete one row from SQLite (by id, else by DOI). Returns success."""
        try:
            if row.get("id") is not None:
                return db.delete_paper_by_id(row["id"])
            if row.get("doi"):
                return db.delete_paper(row["doi"])
        except Exception as e:
            QMessageBox.critical(
                self, "Error", f"Could not remove the library entry:\n{e}")
        return False

    def _delete_paper_catalog(self, row):
        """Remove the catalog entry only; the PDF stays on disk."""
        title = row.get("title") or row.get("doi") or "this paper"
        resp = QMessageBox.question(
            self, "Remove from library",
            f'Remove "{title}" from the library catalog?\n\n'
            "The PDF file stays on disk and can be indexed again by scanning a folder.",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
        if resp != QMessageBox.Yes:
            return
        if not self._remove_catalog_row(row):
            return
        self._after_paper_change()
        self.statusBar().showMessage(
            "Removed paper from the library (PDF kept on disk).", 5000)

    def _delete_paper_file(self, row, keep_row=True):
        """Delete the PDF from disk; keep and mark the catalog row as missing."""
        path = self._paper_path(row)
        if not path or not os.path.isfile(path):
            QMessageBox.information(
                self, "Fetcher", "The PDF file for this paper is not on disk.")
            return
        tail = ("The library entry is kept and marked as missing." if keep_row
                else "The library entry is removed too.")
        resp = QMessageBox.question(
            self, "Delete PDF file",
            f"Permanently delete this PDF file?\n\n{path}\n\n{tail}\n\n"
            "This cannot be undone.",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
        if resp != QMessageBox.Yes:
            return
        try:
            os.remove(path)
        except OSError as e:
            QMessageBox.critical(
                self, "Error", f"Could not delete the PDF file:\n{e}")
            return
        if keep_row:
            try:
                if row.get("id") is not None:
                    db.mark_paper_missing(row["id"])
            except Exception:
                pass
        else:
            self._remove_catalog_row(row)
        self._after_paper_change()
        msg = ("Deleted PDF file (library entry kept)." if keep_row
               else "Deleted PDF file and library entry.")
        self.statusBar().showMessage(msg, 5000)

    def _delete_paper_everything(self, row):
        """Delete both the catalog entry and the PDF file from disk."""
        path = self._paper_path(row)
        has_file = bool(path) and os.path.isfile(path)
        title = row.get("title") or row.get("doi") or "this paper"
        detail = (f"\n\nFile: {path}" if has_file else
                  "\n\n(No PDF file on disk; only the library entry will be removed.)")
        resp = QMessageBox.question(
            self, "Delete paper",
            f'Delete "{title}" from the library AND permanently delete its PDF?{detail}\n\n'
            "This cannot be undone.",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
        if resp != QMessageBox.Yes:
            return
        if has_file:
            try:
                os.remove(path)
            except OSError as e:
                QMessageBox.critical(
                    self, "Error", f"Could not delete the PDF file:\n{e}")
                return
        if not self._remove_catalog_row(row):
            if has_file:
                QMessageBox.warning(
                    self, "Partially deleted",
                    "The PDF file was deleted, but the library entry could not be removed.")
            return
        self._after_paper_change()
        self.statusBar().showMessage(
            "Deleted paper from the library and disk.", 5000)

    def _after_paper_change(self):
        """Refresh the library and rebuild the active grouping after a delete."""
        self._refresh_library()
        if self._cluster_result is None:
            return
        try:
            if len(db.get_all_papers()) >= 2:
                self._run_cluster_library()
            else:
                self._cluster_result = None
                self._cluster_rows = []
                self._cluster_texts = []
                self.cluster_list.clear()
                self.topic_model.set_results([])
                self.cluster_count.setText("Not clustered yet")
                self.diagram.clear("Not enough papers to group.")
        except Exception:
            pass

    # --------------------------------------------------------------- search
    def _on_search(self, text):
        idx = self.stack.currentIndex()
        if idx == 1:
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
        self.primary_btn.setEnabled(True)
        # reset search per page
        self._on_search(self.search_edit.text())
        primary = {
            0: "Download missing",
            1: "Scan folder…",
            2: ("Cluster library" if self._current_group_mode() == "topic"
                else "Classify library"),
            3: "Run AI analysis",
        }.get(row, "")
        self.primary_btn.setText(primary)
        primary_icon = {
            0: "download-cloud",
            1: "folder-plus",
            2: ("bar-chart-2" if self._current_group_mode() == "topic"
                else "layers"),
            3: "zap",
        }.get(row)
        if primary_icon:
            self._set_primary_icon(primary_icon)
        if row == 3:
            self._sync_ai_controls()
        self._refresh_nav_icons()

    def _on_primary(self):
        idx = self.stack.currentIndex()
        if idx == 0:
            self._fetch_download_missing()
        elif idx == 1:
            self._lib_scan()
        elif idx == 2:
            self._run_cluster_library()
        elif idx == 3:
            self._run_ai_analysis()

    # -------------------------------------------------------------- library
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
        # Only the app's own download folder is normalised to DOI filenames;
        # scanning an arbitrary folder must leave the user's files untouched.
        try:
            rename_to_doi = os.path.realpath(folder) == os.path.realpath(
                self.config.download_dir())
        except Exception:
            rename_to_doi = False
        worker = ScanWorker(folder, enrich=True, rename_to_doi=rename_to_doi,
                            parent=self)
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

    # ------------------------------------------------- deep keyword analysis
    def _keyword_worker_running(self):
        return (self._keyword_worker is not None
                and self._keyword_worker.isRunning())

    def _start_keyword_worker(self, rows):
        """Run keyword analysis over *rows* with shared progress handling."""
        if self._keyword_worker_running():
            QMessageBox.information(
                self, "Fetcher", "A keyword analysis is already running.")
            return False
        self.progress.setVisible(True)
        self.progress.setRange(0, 0)
        self.primary_btn.setEnabled(False)
        self.statusBar().showMessage("Analyzing paper keywords…", 0)
        worker = KeywordAnalysisWorker(rows, parent=self)
        self._keyword_worker = worker
        worker.progress.connect(self._on_scan_progress)
        worker.done.connect(self._on_keywords_done)
        worker.failed.connect(self._on_scan_failed)
        worker.start()
        return True

    def _lib_analyze_keywords(self):
        """Deep-analyze keywords for every paper in the library."""
        if self._keyword_worker_running():
            QMessageBox.information(
                self, "Fetcher", "A keyword analysis is already running.")
            return
        if not self.lib_rows:
            QMessageBox.information(self, "Fetcher", "The library is empty.")
            return
        with_pdf = sum(1 for r in self.lib_rows
                       if os.path.isfile(self._paper_path(r)))
        resp = QMessageBox.question(
            self, "Deep keyword analysis",
            f"Analyze keywords for all {len(self.lib_rows)} papers?\n\n"
            f"{with_pdf} have a PDF on disk (first page + metadata). "
            f"{len(self.lib_rows) - with_pdf} will use title/abstract only.\n\n"
            "Existing keywords are kept and merged with the new ones; "
            "the result is capped at 15 keywords per paper.",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.Yes)
        if resp != QMessageBox.Yes:
            return
        self._start_keyword_worker(self.lib_rows)

    def _analyze_keywords_row(self, row):
        """Deep-analyze keywords for one paper from the context menu."""
        if self._keyword_worker_running():
            QMessageBox.information(
                self, "Fetcher", "A keyword analysis is already running.")
            return
        if row.get("id") is None:
            QMessageBox.information(
                self, "Fetcher",
                "This paper is not stored in the library catalog yet, so its "
                "keywords cannot be saved. Scan the folder again first.")
            return
        self._start_keyword_worker([row])

    def _on_keywords_done(self, summary):
        self.progress.setVisible(False)
        self.progress.setRange(0, 100)
        self.primary_btn.setEnabled(True)
        self._refresh_library()
        try:
            if self._cluster_result is not None and len(db.get_all_papers()) >= 2:
                self._run_cluster_library()
        except Exception:
            pass
        if summary.get("failed"):
            self.statusBar().showMessage(
                f"Keyword analysis finished: {summary.get('analyzed', 0)} analyzed, "
                f"{summary.get('updated', 0)} updated, "
                f"{summary.get('failed', 0)} failed.", 9000)
        else:
            self.statusBar().showMessage(
                f"Keyword analysis finished: {summary.get('analyzed', 0)} analyzed, "
                f"{summary.get('updated', 0)} updated, "
                f"{summary.get('skipped', 0)} skipped.", 9000)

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
        self._set_page(0)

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
    def _current_group_mode(self):
        """The active grouping mode id (topic / venue_type / article_type …)."""
        combo = getattr(self, "group_combo", None)
        return combo.currentData() if combo is not None else "topic"

    def _on_group_mode_changed(self, *_args):
        """Show/hide the keyword editor and persist the mode choice."""
        self._sync_topics_controls()
        try:
            self.config["classify_mode"] = self._current_group_mode()
            self.config.save()
        except Exception:
            pass

    def _sync_topics_controls(self):
        """Enable k only for topic clustering; show keywords only for that mode."""
        mode = self._current_group_mode()
        is_topic = mode == "topic"
        if hasattr(self, "keyword_box"):
            self.keyword_box.setVisible(mode == "keywords")
        if hasattr(self, "cluster_k_spin"):
            self.cluster_k_spin.setVisible(is_topic)
        if hasattr(self, "k_label"):
            self.k_label.setVisible(is_topic)
        if hasattr(self, "cluster_btn"):
            self.cluster_btn.setText("Cluster library" if is_topic else "Classify library")
            cluster_icon = "bar-chart-2" if is_topic else "layers"
            self.cluster_btn.setIcon(self._icon(cluster_icon, "primary", 18))
            for i, entry in enumerate(getattr(self, "_iconed_buttons", [])):
                if entry[0] is self.cluster_btn:
                    self._iconed_buttons[i] = (
                        entry[0], cluster_icon, entry[2], entry[3])
                    break
        if getattr(self, "stack", None) is not None and self.stack.currentIndex() == 2:
            self.primary_btn.setText("Cluster library" if is_topic else "Classify library")
            self._set_primary_icon("bar-chart-2" if is_topic else "layers")

    def _run_cluster_library(self):
        mode = self._current_group_mode()
        rows = db.get_all_papers()
        if len(rows) < 2:
            QMessageBox.information(
                self, "Fetcher",
                "Need at least 2 papers in the library. Scan a folder or download some first.")
            return

        if mode == "topic":
            if not HAVE_SKLEARN:
                QMessageBox.warning(self, "Fetcher", "scikit-learn/numpy not installed. Cannot cluster.")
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
            result = cluster_texts(texts, self.cluster_k_spin.value())
            if not result:
                QMessageBox.critical(self, "Clustering error", "Clustering failed (check scikit-learn).")
                return
        elif mode == "keywords":
            spec = self.keyword_edit.toPlainText()
            try:
                self.config["keyword_clusters"] = spec
                self.config.save()
            except Exception:
                pass
            result = classify_by_keywords(rows, spec)
            texts, used_rows = [], list(rows)
            if result is None:
                QMessageBox.information(
                    self, "Fetcher",
                    "Add at least one keyword cluster, one per line:\n"
                    "Name: keyword, keyword, …")
                return
        else:
            classifier = {
                "venue_type": classify_by_venue_type,
                "article_type": classify_by_article_type,
                "venue": classify_by_venue,
            }.get(mode)
            if classifier is None:
                return
            result = classifier(rows)
            texts, used_rows = [], list(rows)

        self._cluster_result = result
        self._cluster_rows = used_rows
        self._cluster_texts = texts
        self._populate_cluster_list()
        self._plot_clusters()
        desc = result.get("description") or ("k=%d" % int(result.get("k") or 0))
        self.cluster_count.setText(f"{len(used_rows)} papers · {desc}")
        self.statusBar().showMessage(
            "Library clustered." if mode == "topic" else "Library classified.", 4000)

    def _populate_cluster_list(self):
        self.cluster_list.blockSignals(True)
        self.cluster_list.clear()
        result = self._cluster_result
        if result:
            for cid in range(result["k"]):
                count = sum(1 for lab in result["labels"] if lab == cid)
                label = result_label(result, cid)
                item = QListWidgetItem(f"{label}  ({count})")
                item.setData(Qt.UserRole, cid)
                item.setToolTip(f"{label} — {count} paper{'s' if count != 1 else ''}")
                color = QColor(CLUSTER_COLORS[cid % len(CLUSTER_COLORS)])
                item.setForeground(color)
                self.cluster_list.addItem(item)
        self.cluster_list.blockSignals(False)
        if self.cluster_list.count():
            self.cluster_list.setCurrentRow(0)

    def _plot_clusters(self):
        dark = self.config.get("theme", "light") == "dark"
        self.diagram.set_theme(dark)
        title = (self._cluster_result or {}).get("title") or "Library topics (TF-IDF + k-means)"
        self.diagram.plot(self._cluster_result, self._cluster_rows, title=title)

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

        # keep search filter applied to the new topic rows
        self.topic_proxy.setFilterFixedString(self.search_edit.text())

    def _on_topic_double_click(self, index):
        src = self.topic_proxy.mapToSource(index)
        row = self.topic_model.row_at(src.row())
        if row:
            self._open_file(row.get("file_path_abs") or row.get("file_path") or "")

    # -------------------------------------------------------------- details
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
            QStatusBar { background: #ffffff; color: #4a5464; }
            QSplitter::handle { background: #dde2ea; }
            """
        app.setStyleSheet(css)
        for card in getattr(self, "_hover_cards", []):
            card.set_dark(dark)
        for model in (getattr(self, "lib_model", None),
                      getattr(self, "topic_model", None)):
            if model is not None and hasattr(model, "set_dark"):
                model.set_dark(dark)
        self._refresh_icons()
        dlg = getattr(self, "settings_dlg", None)
        if dlg is not None and hasattr(dlg, "refresh_icons"):
            dlg.refresh_icons()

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
