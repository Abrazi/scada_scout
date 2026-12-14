"""
FlowLayout: lays widgets out left-to-right and wraps them onto new lines when
the available width is too small (like words in a paragraph).

Used for tool rows inside dock panels so a narrow panel wraps its controls
instead of forcing the whole dock area to be wide.
"""

from PySide6.QtCore import QPoint, QRect, QSize, Qt
from PySide6.QtWidgets import QLayout, QSizePolicy, QWidgetItem


class FlowLayout(QLayout):
    def __init__(self, parent=None, margin: int = 0, h_spacing: int = 6, v_spacing: int = 6):
        super().__init__(parent)
        self._items = []
        self._h_space = h_spacing
        self._v_space = v_spacing
        self.setContentsMargins(margin, margin, margin, margin)

    # --- QLayout API -------------------------------------------------------
    def addItem(self, item):
        self._items.append(item)

    def addWidget(self, widget):  # noqa: N802 (Qt naming)
        self.addChildWidget(widget)
        self.addItem(QWidgetItem(widget))

    def addStretch(self, *_args):  # noqa: N802 - compatibility with QHBoxLayout call sites
        """No-op: a flow layout is always left-aligned."""

    def count(self):
        return len(self._items)

    def itemAt(self, index):  # noqa: N802
        return self._items[index] if 0 <= index < len(self._items) else None

    def takeAt(self, index):  # noqa: N802
        return self._items.pop(index) if 0 <= index < len(self._items) else None

    def expandingDirections(self):  # noqa: N802
        return Qt.Orientations(0)

    def hasHeightForWidth(self):  # noqa: N802
        return True

    def heightForWidth(self, width):  # noqa: N802
        return self._do_layout(QRect(0, 0, width, 0), test_only=True)

    def setGeometry(self, rect):  # noqa: N802
        super().setGeometry(rect)
        self._do_layout(rect, test_only=False)

    def sizeHint(self):  # noqa: N802
        return self.minimumSize()

    def minimumSize(self):  # noqa: N802
        size = QSize()
        for item in self._items:
            if item.widget() is not None and not item.widget().isVisibleTo(item.widget().parentWidget()):
                continue
            size = size.expandedTo(item.minimumSize())
        m = self.contentsMargins()
        return size + QSize(m.left() + m.right(), m.top() + m.bottom())

    # --- layout engine -----------------------------------------------------
    def _do_layout(self, rect: QRect, test_only: bool) -> int:
        m = self.contentsMargins()
        effective = rect.adjusted(m.left(), m.top(), -m.right(), -m.bottom())
        x, y = effective.x(), effective.y()
        line_height = 0
        line_items = []

        def place_line(items, line_h):
            # vertically centre items within the line
            for it, pos in items:
                hint = it.sizeHint()
                h = hint.height()
                if it.widget() is not None and it.widget().sizePolicy().verticalPolicy() == QSizePolicy.Expanding:
                    h = line_h
                offset = (line_h - h) // 2
                it.setGeometry(QRect(QPoint(pos.x(), pos.y() + offset), QSize(hint.width(), h)))

        for item in self._items:
            widget = item.widget()
            if widget is not None and not widget.isVisibleTo(widget.parentWidget()):
                continue
            hint = item.sizeHint()
            next_x = x + hint.width() + self._h_space
            if next_x - self._h_space > effective.right() + 1 and line_height > 0:
                if not test_only:
                    place_line(line_items, line_height)
                line_items = []
                x = effective.x()
                y = y + line_height + self._v_space
                next_x = x + hint.width() + self._h_space
                line_height = 0
            line_items.append((item, QPoint(x, y)))
            x = next_x
            line_height = max(line_height, hint.height())

        if not test_only:
            place_line(line_items, line_height)
        return y + line_height - rect.y() + m.bottom()
