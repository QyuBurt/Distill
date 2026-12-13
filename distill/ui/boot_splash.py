"""The start-up screen: just the Distill logo, floating with no window around it (like the update screen), grey at first and
filling bottom to top with its own colours while the real window is built. When the window is ready the logo finishes filling,
fades, and the window appears. The window is built hidden, so the little windows and flashes that used to show while it loaded
are no longer seen: while the splash is up, any stray top-level window that tries to show itself is kept hidden.

`advance(frac)` is what the builder calls between its big steps; it does nothing when no splash is up (tests, --self-test)."""
from __future__ import annotations

import sys
import time
import weakref

from PySide6.QtCore import QEasingCurve, QEvent, QEventLoop, QObject, Qt, QTimer, QVariantAnimation
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import QApplication, QMessageBox, QWidget

from . import motion
from .update_screen import LOGO, FillLogo

FADE_OUT_MS = 220
PUMP_S = 0.033  # while the window is built, the screen is repainted at least this often, so the ripple never stops
HOLD_MS = 120  # a beat on the full logo, so the fill is seen to finish

_current: "BootSplash | None" = None


def advance(frac: float) -> None:
    """Move the start-up logo up to `frac` (0..1) and let it paint. A no-op without a splash."""
    if _current is not None:
        _current.set_progress(frac)


class _StrayGuard(QObject):
    """While start-up runs, a top-level window other than the splash and the main window is hidden as it shows.

    A widget that is made before it has a parent (a QLabel, say) and then shown, `label.setVisible(True)`, is a top-level window for that moment:
    Qt really would put it on screen. Plenty of the app's rows do exactly that and are put into their layout a line later. Hiding such a widget
    for good (hide() marks it as hidden *on purpose*, and that survives being given a parent) is what made every row title and description on
    the Settings pages vanish. So what is hidden is remembered, and the moment it is given a parent it is shown again: it is part of a page now,
    and shows when its page does. Only a widget that never gets a parent (a real stray) stays hidden."""

    def __init__(self, allowed: list[QWidget]):
        super().__init__()
        self._allowed = allowed
        self._held: "weakref.WeakSet[QWidget]" = weakref.WeakSet()

    def eventFilter(self, obj, event) -> bool:
        kind = event.type()
        if kind == QEvent.Type.Show and isinstance(obj, QWidget) and obj.isWindow() and obj not in self._allowed \
                and not isinstance(obj, QMessageBox):  # a crash report must still be seen
            self._held.add(obj)
            obj.hide()
            return True
        if kind == QEvent.Type.ParentChange and isinstance(obj, QWidget) and obj in self._held:
            QTimer.singleShot(0, lambda w=obj: self._give_back(w))  # (not inside setParent itself: Qt is still sorting out the widget's state there)
        return False

    def _give_back(self, widget: QWidget) -> None:
        """A widget that was hidden as a stray has been given a parent: show it as its owner asked when it showed it (it appears with its page)."""
        try:
            if widget in self._held and widget.parentWidget() is not None:
                self._held.discard(widget)
                widget.setVisible(True)
        except RuntimeError:  # already deleted
            pass

    def give_back_all(self) -> None:
        """When start-up ends: whatever got a parent since is shown; what is still on its own stays hidden."""
        for widget in list(self._held):
            self._give_back(widget)


class BootSplash(QWidget):
    def __init__(self) -> None:
        super().__init__(None)
        self.setObjectName("bootSplash")
        self.setWindowTitle("Distill")
        self.setWindowFlags(Qt.WindowType.SplashScreen | Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setStyleSheet("#bootSplash { background: transparent; border: none; }")
        self.setFixedSize(LOGO, LOGO)
        self.logo = FillLogo(LOGO, self)
        self.logo.move(0, 0)
        self._guard = _StrayGuard([self])
        self._guarding = False
        self._closing = False
        self._pumping = False
        self._pump_at = 0.0
        self._fade = QVariantAnimation(self)
        self._fade.setDuration(FADE_OUT_MS)
        self._fade.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._fade.setStartValue(1.0)
        self._fade.setEndValue(0.0)
        self._fade.valueChanged.connect(lambda v: self.setWindowOpacity(float(v)))
        self._fade.finished.connect(self._gone)

    @classmethod
    def start(cls) -> "BootSplash":
        """Show it, centred on the screen, and make it the one `advance` moves."""
        global _current
        splash = cls()
        screen = QGuiApplication.primaryScreen()
        if screen is not None:
            g = screen.availableGeometry()
            splash.move(g.center().x() - LOGO // 2, g.center().y() - LOGO // 2)
        splash.show()
        splash.logo.set_fraction(0.0)
        QApplication.instance().installEventFilter(splash._guard)
        splash._guarding = True
        _current = splash
        splash._pump_at = 0.0
        sys.setprofile(splash._profile)  # the build is one long call; this lets the ripple move between its Python steps
        QApplication.processEvents()
        return splash

    def _profile(self, _frame, _event, _arg) -> None:
        now = time.perf_counter()
        if now >= self._pump_at and not self._pumping:
            self._pump_at = now + PUMP_S
            self._pumping = True
            try:
                QApplication.processEvents(QEventLoop.ProcessEventsFlag.ExcludeUserInputEvents)
            finally:
                self._pumping = False

    def allow(self, window: QWidget) -> None:
        """The main window may show itself: it is not a stray."""
        self._guard._allowed.append(window)

    def set_progress(self, frac: float) -> None:
        if self._closing:
            return
        self.logo.set_fraction(frac)
        QApplication.processEvents(QEventLoop.ProcessEventsFlag.ExcludeUserInputEvents)

    def finish(self, window: QWidget | None = None) -> None:
        """Fill the rest of the way, hold a moment, show `window` (if given) under the fading logo, then go."""
        if self._closing:
            return
        self.logo.set_fraction(1.0)
        wait = (self.logo._anim.duration() + HOLD_MS) if motion.on() else 0

        def reveal() -> None:
            self._closing = True
            if window is not None:
                window.show()
                window.raise_()
            self._stop_guard()
            if motion.on():
                self._fade.start()
            else:
                self._gone()

        if wait:
            QTimer.singleShot(wait, reveal)
        else:
            reveal()

    def _stop_guard(self) -> None:
        if sys.getprofile() == self._profile:
            sys.setprofile(None)
        if self._guarding:
            self._guarding = False
            QApplication.instance().removeEventFilter(self._guard)
            self._guard.give_back_all()

    def _gone(self) -> None:
        global _current
        self._stop_guard()
        if _current is self:
            _current = None
        self.close()
        self.deleteLater()
