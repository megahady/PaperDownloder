"""Dependency-free pie chart widget."""


try:
    import PyQt5
    from PyQt5.QtCore import Qt, QRectF
    from PyQt5.QtGui import QFont, QColor, QPainter
    from PyQt5.QtWidgets import QWidget
except Exception:  # pragma: no cover
    PyQt5 = None
    Qt = QRectF = QFont = QColor = QPainter = QWidget = None

class PieChart(QWidget):
    """Small dependency-free pie chart with a legend and percentages.

    Items are (label, value, QColor). Empty totals render "No data".
    Theme-aware text color (dark or light window).
    """

    def __init__(self, title, parent=None):
        """Store the chart title and start with empty items."""
        super().__init__(parent)
        self._title = title
        self._items = []
        self.setMinimumWidth(190)
        self.setMinimumHeight(130)

    def set_items(self, items):
        """Replace the (label, value, colour) items and redraw."""
        self._items = [(str(label), float(value), color)
                       for (label, value, color) in (items or [])]
        self.update()

    def _text_color(self):
        """Pick text/dim colours that contrast with the current palette
        (light vs dark window)."""
        bg = self.palette().window().color()
        is_dark = bg.lightness() < 128
        base = QColor("#d6dbe6") if is_dark else QColor("#20242e")
        dim = QColor("#9aa4b8") if is_dark else QColor("#5b6472")
        return base, dim

    def paintEvent(self, _ev):
        """Draw the title, pie slices (12 o'clock start), and a legend with
        percentages; 'No data' when the total is zero."""
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        text, dim = self._text_color()
        w = self.width()
        h = self.height()
        p.setPen(text)
        title_font = QFont(p.font())
        title_font.setBold(True)
        p.setFont(title_font)
        p.drawText(QRectF(6, 4, w - 10, 18), Qt.AlignLeft | Qt.AlignVCenter, self._title)
        total = sum(v for _, v, _ in self._items)
        legend_h = len(self._items) * 16
        if total <= 0:
            p.setFont(self.font())
            p.setPen(dim)
            p.drawText(QRectF(6, 26, w - 12, max(30, h - 30)),
                       Qt.AlignCenter, "No data")
            p.end()
            return
        pie_sz = max(10, min(w - 14, h - 30 - legend_h))
        rect = QRectF((w - pie_sz) / 2.0, 26, pie_sz, pie_sz)
        bg = self.palette().window().color()
        p.setPen(bg)
        start = 90 * 16  # 12 o'clock
        for _label, value, color in self._items:
            span = int(round(value / total * 5760 if total else 0))
            if span <= 0:
                continue
            p.setBrush(color)
            p.drawPie(rect, start, span)
            start += span
        p.setPen(text)
        p.setFont(self.font())
        y = 26 + pie_sz + 6
        for label, value, color in self._items:
            pct = int(round(value / total * 100 if total else 0))
            p.setBrush(color)
            p.setPen(Qt.NoPen)
            p.drawRect(QRectF(8, y + 2, 10, 10))
            p.setPen(text)
            p.drawText(QRectF(22, y - 2, w - 70, 16), Qt.AlignLeft | Qt.AlignVCenter, label)
            p.drawText(QRectF(w - 46, y - 2, 40, 16), Qt.AlignRight | Qt.AlignVCenter,
                       f"{pct}%")
            y += 16
        p.end()


__all__ = ['PieChart']