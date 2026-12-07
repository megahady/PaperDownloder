"""Thread→GUI Qt signal bundles (LogSignals, WorkerSignals)."""


try:
    import PyQt5
    from PyQt5.QtCore import QObject, pyqtSignal
except Exception:  # pragma: no cover
    PyQt5 = None
    QObject = pyqtSignal = None

class LogSignals(QObject):
    """Minimal signal bundle carrying single log lines across threads."""

    log = pyqtSignal(str)

class WorkerSignals(QObject):
    """Signal bundle a worker thread emits to the GUI thread: log lines, per-row
    results, live OA verdicts, a reorder list, progress, completion summary and
    fatal errors."""

    log = pyqtSignal(str)
    result = pyqtSignal(int, dict)      # row index, result dict
    oa_updated = pyqtSignal(int, object)  # row index, OA verdict (True/False/None)
    reordered = pyqtSignal(list)        # new row order (list of original indices)
    progress = pyqtSignal(int, int)     # current, total
    finished = pyqtSignal(dict)         # summary
    failed = pyqtSignal(str)


__all__ = ['LogSignals', 'WorkerSignals']