"""Theme-aware SVG icon loader for the PaperFetch UI.

The icon assets in ``ui/icons`` are Feather icons (MIT).  Every asset uses
``stroke="currentColor"``; the loader swaps that token for the requested colour
before rendering with :class:`QSvgRenderer`, so a single asset can be tinted to
match the light and dark themes.  Rendered pixmaps/icons are cached per
``(name, colour, size)`` so repeated button build-outs stay cheap.
"""

import os

try:
    from PyQt5.QtCore import Qt, QByteArray, QRectF
    from PyQt5.QtGui import QIcon, QPainter, QPixmap
    from PyQt5.QtSvg import QSvgRenderer
except Exception:  # pragma: no cover - headless environments without Qt
    Qt = QByteArray = QRectF = None
    QIcon = QPainter = QPixmap = QSvgRenderer = None


ICON_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "icons")
_CURRENT_COLOR = "currentColor"
_pixmap_cache = {}
_icon_cache = {}


def available(name):
    """Return ``True`` when *name* has a matching SVG in the icon folder."""
    return os.path.isfile(_icon_path(name))


def _icon_path(name):
    """Absolute path for an icon name (without the ``.svg`` extension)."""
    return os.path.join(ICON_DIR, str(name) + ".svg")


def _read_svg(name, color):
    """Load an icon's SVG source with ``currentColor`` replaced by *color*."""
    with open(_icon_path(name), "r", encoding="utf-8") as handle:
        source = handle.read()
    return source.replace(_CURRENT_COLOR, str(color))


def pixmap(name, color="#4a5464", size=18):
    """Render *name* to a transparent :class:`QPixmap` tinted with *color*.

    A missing/invalid asset yields a transparent pixmap so a button simply has
    no icon instead of crashing the UI.
    """
    if QPixmap is None:
        return None
    size = int(size)
    color = str(color)
    key = (str(name), color, size)
    cached = _pixmap_cache.get(key)
    if cached is not None:
        return cached

    canvas = QPixmap(size, size)
    canvas.fill(Qt.transparent)
    try:
        source = _read_svg(name, color)
    except OSError:
        _pixmap_cache[key] = canvas
        return canvas

    renderer = QSvgRenderer(QByteArray(source.encode("utf-8")))
    if renderer.isValid():
        painter = QPainter(canvas)
        painter.setRenderHint(QPainter.Antialiasing, True)
        renderer.render(painter, QRectF(0, 0, size, size))
        painter.end()
    _pixmap_cache[key] = canvas
    return canvas


def icon(name, color="#4a5464", size=18):
    """Return a cached :class:`QIcon` for *name* tinted with *color*."""
    if QIcon is None:
        return None
    key = (str(name), str(color), int(size))
    cached = _icon_cache.get(key)
    if cached is None:
        cached = QIcon(pixmap(name, color, size))
        _icon_cache[key] = cached
    return cached


def clear_cache():
    """Drop rendered pixmaps/icons (useful after adding assets at runtime)."""
    _pixmap_cache.clear()
    _icon_cache.clear()


__all__ = ["ICON_DIR", "available", "pixmap", "icon", "clear_cache"]
