"""Gives every tooltip in the app a sensible width."""
from __future__ import annotations

from PySide6.QtCore import QEvent, QObject, Qt
from PySide6.QtWidgets import QAbstractItemView, QToolTip, QWidget

from ..tooltips import looks_like_html, tooltip_html, tooltips_blocked


class TooltipWrapper(QObject):
    """An application-wide event filter: a hover tooltip longer than a line is shown wrapped. Item views (the lists)
    are handled too, using the tooltip of the item under the pointer."""

    @staticmethod
    def _round_corners(tip: QWidget) -> None:
        """Qt draws a tooltip as a plain rectangle in a square window. Frameless, shadowless and see-through, it shows the style
        sheet's rounded corners instead (the radius is on `QToolTip` in the theme). Done as the tip is polished, before it is
        shown, because changing a window's flags after it is on screen would hide it."""
        if not tip.testAttribute(Qt.WidgetAttribute.WA_TranslucentBackground):
            tip.setWindowFlags(tip.windowFlags() | Qt.WindowType.FramelessWindowHint | Qt.WindowType.NoDropShadowWindowHint)
            tip.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)

    def eventFilter(self, obj, event) -> bool:
        if event.type() == QEvent.Type.Polish and isinstance(obj, QWidget) and obj.isWindow() \
                and obj.metaObject().className() == "QTipLabel":
            self._round_corners(obj)
            return False
        if event.type() != QEvent.Type.ToolTip or not isinstance(obj, QWidget):
            return False
        if tooltips_blocked(obj):  # not on the overlay's dim area and chevrons, nor inside the card for a moment after stepping to another game
            QToolTip.hideText()
            return True
        view = obj.parentWidget()
        if isinstance(view, QAbstractItemView) and obj is view.viewport():
            index = view.indexAt(event.pos())
            text = index.data(Qt.ItemDataRole.ToolTipRole) if index.isValid() else ""
        else:
            text = obj.toolTip()
        if not text or not isinstance(text, str) or looks_like_html(text):
            return False  # nothing to show, or rich text Qt already wraps
        QToolTip.showText(event.globalPos(), tooltip_html(text), obj)
        return True
