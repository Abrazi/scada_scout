"""
Keep every top-level window inside the visible screen area.

Many dialogs request fixed sizes (e.g. 1400x900) that do not fit on laptop
screens, especially with 125-150 % display scaling.  An application-wide event
filter clamps each window's size and minimum size to the available geometry of
its screen when it is shown, and moves it back on-screen if needed.
"""

from PySide6.QtCore import QObject, QEvent, QSize
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import QApplication, QDialog, QMainWindow, QWidget

_MARGIN = 0.94  # use at most 94 % of the available screen area


class _WindowFitFilter(QObject):
    def eventFilter(self, obj, event):
        if event.type() == QEvent.Show and isinstance(obj, (QDialog, QMainWindow)):
            try:
                if obj.isWindow() and not obj.isMaximized() and not obj.isFullScreen():
                    fit_to_screen(obj)
            except Exception:
                pass
        return False


def fit_to_screen(window: QWidget) -> None:
    """Clamp ``window`` (size, minimum size, position) to its screen."""
    screen = window.screen() or QGuiApplication.screenAt(window.frameGeometry().center())
    if screen is None:
        screen = QGuiApplication.primaryScreen()
    if screen is None:
        return
    avail = screen.availableGeometry()
    max_w = int(avail.width() * _MARGIN)
    max_h = int(avail.height() * _MARGIN)

    min_size = window.minimumSize()
    if min_size.width() > max_w or min_size.height() > max_h:
        window.setMinimumSize(QSize(min(min_size.width(), max_w), min(min_size.height(), max_h)))

    size = window.size()
    if size.width() > max_w or size.height() > max_h:
        window.resize(min(size.width(), max_w), min(size.height(), max_h))

    frame = window.frameGeometry()
    if not avail.contains(frame):
        x = min(max(frame.x(), avail.x()), avail.right() - frame.width())
        y = min(max(frame.y(), avail.y()), avail.bottom() - frame.height())
        window.move(max(x, avail.x()), max(y, avail.y()))


_installed_filter = None


def install(app: QApplication) -> None:
    """Install the window-fit filter once per application."""
    global _installed_filter
    if _installed_filter is None and app is not None:
        _installed_filter = _WindowFitFilter(app)
        app.installEventFilter(_installed_filter)
