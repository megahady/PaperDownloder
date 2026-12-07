#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
PaperFetch 2.0
=============
Cross-platform reference paper downloader with a PyQt5 interface.

This module is now a thin entry point: the Qt5 UI lives in the ``ui``
package (windows, dialogs, models, charts, workers) and the Qt-free logic
lives in the ``logic`` package (engine, parsers, CrossRef, PDF metadata…).
Everything below is re-exported here so ``import PaperFetch`` keeps working
as a single namespace.
"""

import os
import sys

# Make this directory importable no matter how the script is started, so the
# sibling packages ``logic`` and ``ui`` can always be found.
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

# Qt symbols are exposed at this level for convenience/compatibility and so
# the UI packages share the same PyQt5 availability flag as before.
try:
    import PyQt5
    from PyQt5.QtCore import Qt, QObject, pyqtSignal, QThread, QAbstractTableModel, QModelIndex, QVariant, QUrl, QSortFilterProxyModel, QRectF
    from PyQt5.QtGui import QFont, QIcon, QPalette, QColor, QPainter
    from PyQt5.QtWidgets import (
        QApplication, QMainWindow, QWidget, QTabWidget, QVBoxLayout, QHBoxLayout,
        QGridLayout, QFormLayout, QLabel, QLineEdit, QPushButton, QTextEdit,
        QTableView, QHeaderView, QFileDialog, QComboBox, QSpinBox, QDoubleSpinBox,
        QCheckBox, QGroupBox, QProgressBar, QMessageBox, QSplitter, QStyleFactory,
        QPlainTextEdit, QListWidget, QListWidgetItem, QFrame, QScrollArea, QSizePolicy,
        QMenu, QAction, QStackedWidget, QRadioButton, QButtonGroup, QDialog, QToolButton,
        QAbstractItemView,
    )
except Exception:  # pragma: no cover
    PyQt5 = None
    Qt = QObject = pyqtSignal = QThread = QAbstractTableModel = QModelIndex = QVariant = None
    QUrl = QSortFilterProxyModel = QMenu = QAction = QAbstractItemView = None

from logic import *          # Qt-free engine, parsers, helpers (incl. _private helpers)
from ui import *             # Qt5 windows, dialogs, models, charts, workers

# Optional-dependency flags are re-exported so callers can probe availability.
from logic.pdf import HAVE_FITZ, HAVE_PYPDF2
from logic.browser import HAVE_SELENIUM
from logic.http import HAVE_CURL_CFFI

__version__ = "2.0.0"


def main():
    """Application entry point: require PyQt5, build the Config + MainWindow
    and run the Qt event loop (window is constructed only after QApplication)."""
    if PyQt5 is None:
        print("PyQt5 is required. Install with:  pip install PyQt5", file=sys.stderr)
        sys.exit(2)
    app = QApplication(sys.argv)
    app.setApplicationName("PaperFetch")
    app.setOrganizationName("PaperFetch")
    config_path = os.path.join(user_config_dir(), "config.json")
    config = Config(config_path)
    win = MainWindow(config)
    win.show()
    sys.exit(app.exec_())


if __name__ == "__main__":
    main()