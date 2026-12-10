"""Qt table models + filter proxy for the results table."""

import re


try:
    import PyQt5
    from PyQt5.QtCore import Qt, QAbstractTableModel, QModelIndex, QSortFilterProxyModel
    from PyQt5.QtGui import QColor
except Exception:  # pragma: no cover
    PyQt5 = None
    Qt = QAbstractTableModel = QModelIndex = QSortFilterProxyModel = QColor = None

class DownloadResultsModel(QAbstractTableModel):
    """Qt table model over the live download-result rows (one row = one
    paper). Formatting + per-cell colours are provided via Qt roles; rows can
    be swapped in wholesale or updated in place by index."""

    COLUMNS = ["#", "OA", "Download", "Title", "DOI", "Publisher", "Detail", "File", "Location"]

    def __init__(self, parent=None):
        """Start with an empty row list."""
        super().__init__(parent)
        self._rows = []

    def rowCount(self, parent=QModelIndex()):
        """Number of result rows."""
        return len(self._rows)

    def columnCount(self, parent=QModelIndex()):
        """Number of result columns."""
        return len(self.COLUMNS)

    def headerData(self, section, orientation, role=Qt.DisplayRole):
        """Column headers for horizontal orientation."""
        if orientation == Qt.Horizontal and role == Qt.DisplayRole:
            return self.COLUMNS[section]
        return None

    @staticmethod
    def oa_display(value):
        """Map the tri-state open_access value to 'Yes'/'No'/'?'."""
        if value is None:
            return "?"
        return "Yes" if value else "No"

    def data(self, index, role=Qt.DisplayRole):
        """Cell value / sorting key / foreground colour for one cell. The
        'Download' column shows the status; 'Location' falls back to the file
        path for downloaded rows."""
        if not index.isValid():
            return None
        r = self._rows[index.row()]
        key = self.COLUMNS[index.column()].lower()
        if key == "#":
            val = index.row() + 1
        elif key == "oa":
            val = self.oa_display(r.get("open_access"))
        elif key == "download":
            val = r.get("status", "")  # the "Download" column shows the status
        elif key == "location":
            val = r.get("location") or (r.get("file", "") if r.get("status") == "downloaded" else "")
        else:
            val = r.get(key, "")
        if role == Qt.DisplayRole:
            return str(val)
        if role == Qt.UserRole:  # sort key
            if key == "oa":
                return val
            return val
        if role == Qt.ForegroundRole:
            if key in ("status", "download"):
                color = {
                    "downloaded": QColor("#2e7d32"),
                    "failed": QColor("#c62828"),
                    "skipped": QColor("#9e7b00"),
                    "captcha": QColor("#e65100"),
                    "processing": QColor("#235a9f"),
                    "stopped": QColor("#607080"),
                }.get(str(val))
                if color:
                    return color
            elif key == "oa":
                color = {"Yes": QColor("#2e7d32"), "No": QColor("#c62828"), "?": QColor("#607080")}.get(str(val))
                if color:
                    return color
        return None

    def set_results(self, rows):
        """Replace the whole result set in one reset (e.g. after a scan)."""
        self.beginResetModel()
        self._rows = list(rows)
        self.endResetModel()

    def update_row(self, index, row):
        """Patch one row in place and notify the view of the changed cell span."""
        if 0 <= index < len(self._rows):
            self._rows[index] = dict(row)
            top = self.index(index, 0)
            bottom = self.index(index, self.columnCount() - 1)
            self.dataChanged.emit(top, bottom)

class ResultsProxy(QSortFilterProxyModel):
    """Sortable + multi-filter view over the live results table.

    Independent filter sets for status and open-access; a row must satisfy ALL
    active sets (AND), while several choices within one set are OR. e.g.
    status={failed} + oa={Yes} shows exactly the OA papers that failed.
    """

    def __init__(self, parent=None):
        """Set up the independent status + OA filter sets and default sort."""
        super().__init__(parent)
        self._status_filters = set()  # empty = any status
        self._oa_filters = set()      # empty = any OA value
        self.setDynamicSortFilter(True)
        self.setSortRole(Qt.UserRole)
        self.setSortCaseSensitivity(Qt.CaseInsensitive)

    @staticmethod
    def _oa_value(row):
        """Render a row's tri-state OA flag for filter comparison."""
        oa = row.get("open_access")
        return "Yes" if oa else ("No" if oa is not None else "?")

    def filterAcceptsRow(self, source_row, source_parent):
        """A row passes when it satisfies every active filter set (AND across
        sets); multiple choices inside one set are OR."""
        src = self.sourceModel()
        rows = getattr(src, "_rows", [])
        if not (0 <= source_row < len(rows)):
            return True
        r = rows[source_row]
        if self._status_filters and r.get("status") not in self._status_filters:
            return False
        if self._oa_filters and self._oa_value(r) not in self._oa_filters:
            return False
        return True

    def set_status_filters(self, filters):
        """Replace the active status filter values and re-evaluate the view."""
        self._status_filters = set(filters or [])
        self.invalidateFilter()

    def set_oa_filters(self, filters):
        """Replace the active OA filter values and re-evaluate the view."""
        self._oa_filters = set(filters or [])
        self.invalidateFilter()

class FinderResultsModel(QAbstractTableModel):
    """Qt table model over the paper finder's result rows (one row = one
    candidate paper), with relevance-score-aware sorting keys."""

    COLUMNS = ["#", "Title", "Authors", "Year", "DOI", "Database", "OA", "Score", "Full text"]

    def __init__(self, parent=None):
        """Start with an empty row list."""
        super().__init__(parent)
        self._rows = []

    def rowCount(self, parent=QModelIndex()):
        """Number of finder result rows."""
        return len(self._rows)

    def columnCount(self, parent=QModelIndex()):
        """Number of finder result columns."""
        return len(self.COLUMNS)

    def headerData(self, section, orientation, role=Qt.DisplayRole):
        """Column headers for horizontal orientation."""
        if orientation == Qt.Horizontal and role == Qt.DisplayRole:
            return self.COLUMNS[section]
        return None

    def data(self, index, role=Qt.DisplayRole):
        """Cell value / sort key / colour for one finder row; authors are
        listed as one string, score sorts numerically."""
        if not index.isValid():
            return None
        r = self._rows[index.row()]
        key = self.COLUMNS[index.column()].lower()
        if key == "#":
            val = index.row() + 1
        elif key == "authors":
            val = "; ".join(r.get("authors") or []) if isinstance(r.get("authors"), list) else (r.get("authors") or "")
        elif key == "oa":
            val = "Yes" if r.get("open_access") else "No"
        elif key == "score":
            val = r.get("relevance_score", 0.0)
        elif key == "full text":
            val = r.get("retrieval_status", "")
        else:
            val = r.get(key, "")
        if role == Qt.DisplayRole:
            return str(val)
        if role == Qt.UserRole:
            if key == "score":
                try:
                    return float(val)
                except (TypeError, ValueError):
                    return 0.0
            return str(val)
        if role == Qt.ForegroundRole:
            if key == "oa" and val == "Yes":
                return QColor("#2e7d32")
            if key == "full text":
                color = {"success": QColor("#2e7d32"), "failed": QColor("#c62828"),
                         "skipped": QColor("#9e7b00")}.get(str(val))
                if color:
                    return color
        return None

    def set_results(self, rows):
        """Replace the whole finder result set in one reset."""
        self.beginResetModel()
        self._rows = list(rows)
        self.endResetModel()


class LibraryModel(QAbstractTableModel):
    """Mendeley-style library table over SQLite paper rows.

    Columns: Year, Venue, DOI, Title, Authors, Keywords, Status, File. Status
    cells are colour-coded; the underlying row dict is available via
    ``row_at``.
    """

    COLUMNS = ["Year", "Venue", "DOI", "Title", "Authors", "Keywords", "Status", "File"]

    def __init__(self, parent=None):
        """Start with an empty row list."""
        super().__init__(parent)
        self._rows = []
        self._dark = False

    def rowCount(self, parent=QModelIndex()):
        return len(self._rows)

    def columnCount(self, parent=QModelIndex()):
        return len(self.COLUMNS)

    def headerData(self, section, orientation, role=Qt.DisplayRole):
        if orientation == Qt.Horizontal and role == Qt.DisplayRole:
            return self.COLUMNS[section]
        return None

    def set_dark(self, dark):
        """Switch the Year/Venue accent colour for the current theme."""
        dark = bool(dark)
        if dark == self._dark:
            return
        self._dark = dark
        if self._rows:
            self.dataChanged.emit(
                self.index(0, 0),
                self.index(len(self._rows) - 1, self.columnCount() - 1))

    def row_at(self, i):
        """Return the underlying dict for row *i* (or None)."""
        if 0 <= i < len(self._rows):
            return self._rows[i]
        return None

    def update_keywords(self, paper_id, keywords):
        """Set a row's keywords and repaint it without resetting the table."""
        for index, row in enumerate(self._rows):
            if row.get("id") == paper_id:
                row["keywords"] = keywords or ""
                self.dataChanged.emit(
                    self.index(index, 0),
                    self.index(index, self.columnCount() - 1))
                return True
        return False

    def data(self, index, role=Qt.DisplayRole):
        if not index.isValid():
            return None
        r = self._rows[index.row()]
        key = self.COLUMNS[index.column()].lower()
        if key == "file":
            val = r.get("_file_display") or r.get("file_path") or r.get("file_path_abs") or ""
        elif key == "status":
            val = r.get("status") or ""
        elif key == "venue":
            val = r.get("journal") or r.get("publisher") or ""
        else:
            val = r.get(key, "")
        if role == Qt.DisplayRole:
            return str(val)
        if role == Qt.UserRole:
            if key == "year":
                try:
                    return int(val)
                except (TypeError, ValueError):
                    return 0
            return str(val)
        if role == Qt.ForegroundRole:
            if key in ("year", "venue"):
                # Luminous green on the dark theme, blue on the light theme.
                return QColor("#39ff14" if self._dark else "#1565c0")
            if key == "status":
                color = {
                    "downloaded": QColor("#2e7d32"),
                    "missing": QColor("#9e7b00"),
                    "failed": QColor("#c62828"),
                    "skipped": QColor("#9e7b00"),
                    "not_in_list": QColor("#607080"),
                    "stopped": QColor("#607080"),
                }.get(str(val))
                if color:
                    return color
        return None

    def set_results(self, rows):
        """Replace the whole library set in one reset."""
        self.beginResetModel()
        self._rows = list(rows)
        self.endResetModel()

    def rows(self):
        """Return a shallow copy of the current rows."""
        return list(self._rows)


__all__ = ['DownloadResultsModel', 'FinderResultsModel', 'ResultsProxy', 'LibraryModel']