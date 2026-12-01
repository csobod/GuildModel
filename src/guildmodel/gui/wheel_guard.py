"""The wheel scrolls the panel. It turns a value only after a click and a delay.

The sidebars have grown long, and the wheel is how they are read. Left to Qt,
a spin box, a slider or a drop-down takes the wheel as soon as the pointer is
over it: a scroll down the Cut tab stepped a feed rate, a depth and a tool on
the way past, each of them a change to the project that nobody chose. The
first remedy, a field at a time, was to give the wheel only to a field that has
focus (`ParamSlider`, the Worktable's fields, GuildDraw's dock). That left the
fields nobody had listed, and it left the worst case standing: type a value,
press Enter, roll the wheel to move on. The pointer is still on that field, the
field still has focus, and the value just entered runs away.

One rule replaces it, for every field of the application, and GuildDraw carries
the same module (`framedraft/wheel_guard.py`); keep the two in step.

  * **The wheel scrolls the panel.** Over a number field or a slider that is
    not held, and over a drop-down always, the wheel event is handed on to the
    scroll area behind it. A field no longer takes focus from the wheel either.
  * **A click holds a field.** Press the left button on a number field or a
    slider, and the wheel turns that one value for as long as the pointer
    stays on it. As shipped the click holds it at once. A delay can be put
    between the two (*Preferences ▸ General ▸ Mouse wheel*, the `wheel_delay_s`
    preference, up to three seconds): the wheel is then the field's only
    once the delay has run.
  * **A held field shows it.** A line grows along the foot of the field while
    the delay runs, and stands whole once the wheel is the field's; a number
    field then takes an outline as well. The cue is painted here, by this
    module, so it is the same in both programs and on every desktop.
  * **Anything else lets go.** A key typed, a click anywhere else, the pointer
    leaving the field, focus moving on, or the wheel rolled anywhere else
    (which includes rolling it on the field before the delay has run): the
    wheel belongs to the panel again until the next click, and the cue goes.
  * **A drop-down never turns.** A wheel notch on a closed drop-down picks
    another kernel, another tool, another material, with nothing to show that
    it happened. Its open list scrolls as any list does.

The delay is the maker's (2026-11-30): a deliberate click, held a moment, so
that a click made by mistake and followed at once by a scroll changes nothing.
It ships off (2026-12-01): as a default the maker judged the wait jarring, and
left it to whoever wants it. Letting go on a key press is what closes the
typed-then-scrolled case, with a delay or without, and letting go when the
wheel is turned away is what keeps a held field from catching a scroll that
started somewhere else.

A control whose wheel is the point, and which changes nothing in the project,
opts out by setting the `wheelFree` property: the simulation's scrub bar, the
turntable's speed.
"""
from __future__ import annotations

import time

import shiboken6
from PySide6.QtCore import QEvent, QObject, QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QPainter, QPalette, QPen
from PySide6.QtWidgets import (QAbstractSlider, QAbstractSpinBox, QApplication,
                               QComboBox, QLineEdit, QScrollBar, QWidget)

#: How long a clicked field is left alone before the wheel turns it, as
#: shipped, and the longest the preference allows. 0 is no delay, and no delay
#: is what ships.
DEFAULT_DELAY_SECONDS = 0.0
MAX_DELAY_SECONDS = 3.0

#: The preference both programs keep the delay under.
PREF_KEY = "wheel_delay_s"

#: Set this property to a true value on a widget the guard is to leave alone.
FREE_PROPERTY = "wheelFree"

#: The cue's color on a light chrome and on a dark one, and its line width.
#: Fixed here and not taken from a theme or the desktop's accent, so a held
#: field looks the same in GuildDraw and GuildModel, on every platform.
CUE_COLORS = {False: "#0b76ac", True: "#43c5e8"}
CUE_PX = 2.0

_HELD = "held"        # the wheel turns it once it is held: a number field, a slider
_NEVER = "never"      # the wheel never turns it: a drop-down

_WHEEL = QEvent.Type.Wheel
_PRESS = QEvent.Type.MouseButtonPress
_KEY = QEvent.Type.KeyPress
_LEAVE = QEvent.Type.Leave
_RESIZE = QEvent.Type.Resize
_POLISH = QEvent.Type.Polish
_ENTER = QEvent.Type.Enter

#: Holding Ctrl for a coarser step is not typing.
_MODIFIER_KEYS = frozenset(int(k.value) for k in (
    Qt.Key.Key_Shift, Qt.Key.Key_Control, Qt.Key.Key_Alt, Qt.Key.Key_Meta,
    Qt.Key.Key_AltGr, Qt.Key.Key_CapsLock, Qt.Key.Key_NumLock))


def clamp_delay(seconds) -> float:
    """A delay a preferences file may hold, made safe: a number from 0 to
    `MAX_DELAY_SECONDS`, the shipped delay for anything that is not one."""
    try:
        value = float(seconds)
    except (TypeError, ValueError):
        return DEFAULT_DELAY_SECONDS
    if value != value:                       # NaN
        return DEFAULT_DELAY_SECONDS
    return min(MAX_DELAY_SECONDS, max(0.0, value))


def _kind(widget) -> str | None:
    """How the guard treats `widget`: `_HELD`, `_NEVER`, or None to leave it
    alone. Never a scroll bar, which is a slider to Qt and is the thing the
    wheel is meant to reach."""
    if isinstance(widget, QScrollBar):
        return None
    if isinstance(widget, QComboBox):
        kind = _NEVER
    elif isinstance(widget, (QAbstractSpinBox, QAbstractSlider)):
        kind = _HELD
    else:
        return None
    return None if widget.property(FREE_PROPERTY) else kind


def _owner(widget) -> QWidget | None:
    """The guarded field a press on `widget` belongs to: itself, or the field
    whose text box it is."""
    if _kind(widget) is not None:
        return widget
    if isinstance(widget, QLineEdit):
        parent = widget.parentWidget()
        if parent is not None and _kind(parent) is not None:
            return parent
    return None


class _Cue(QWidget):
    """What shows that a field is held: a child of the field, over all of it,
    that takes no mouse event and paints two things. While the delay runs, a
    faint line along the field's foot and a solid one growing over it; once
    the wheel is the field's, the whole line, and round a number field an
    outline. Painted with QPainter and nothing of the style's, so it does not
    change with the platform."""

    def __init__(self, guard: "WheelGuard", field: QWidget) -> None:
        super().__init__(field)
        self._guard = guard
        self._outlined = not isinstance(field, QAbstractSlider)
        self.setObjectName("wheelCue")
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setGeometry(field.rect())
        self.raise_()
        self.show()

    def color(self) -> QColor:
        """The cue's color for the chrome this field stands on."""
        chrome = self.window().palette().color(QPalette.ColorRole.Window)
        return QColor(CUE_COLORS[chrome.lightness() < 128])

    def paintEvent(self, _event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        color = self.color()
        box = QRectF(self.rect())
        foot = QRectF(box.left(), box.bottom() - CUE_PX, box.width(), CUE_PX)
        progress = self._guard.progress()
        if progress < 1.0:
            faint = QColor(color)
            faint.setAlphaF(0.3)
            painter.fillRect(foot, faint)
            foot.setWidth(box.width() * progress)
            painter.fillRect(foot, color)
        elif self._outlined:
            painter.setPen(QPen(color, CUE_PX))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            half = CUE_PX / 2.0
            painter.drawRoundedRect(box.adjusted(half, half, -half, -half), 3.0, 3.0)
        else:
            painter.fillRect(foot, color)


class WheelGuard(QObject):
    """The application-wide event filter for the rule above. The main window
    makes one and owns it, as it does the tooltip filter, so the dialogs it
    opens are covered and the filter goes when the window does."""

    def __init__(self, app: QApplication, parent: QObject | None = None,
                 delay_seconds: float = DEFAULT_DELAY_SECONDS) -> None:
        super().__init__(parent or app)
        self._held: QWidget | None = None
        self._held_at = 0.0
        self._cue: _Cue | None = None
        self._delay = clamp_delay(delay_seconds)
        self.clock = time.monotonic          # a test turns the clock by hand
        self._cue_timer = QTimer(self)       # repaints the cue while the delay runs
        self._cue_timer.setInterval(16)
        self._cue_timer.timeout.connect(self._tick)
        app.installEventFilter(self)
        app.focusChanged.connect(self._on_focus_changed)
        for widget in app.allWidgets():      # those already polished
            self._tame(widget)

    # ------------------------------------------------------------ the delay

    def delay_seconds(self) -> float:
        return self._delay

    def set_delay(self, seconds) -> None:
        """The delay from the preferences. A field held now keeps its place in
        the new one."""
        self._delay = clamp_delay(seconds)
        if self._cue is not None and shiboken6.isValid(self._cue):
            self._cue.update()

    # ------------------------------------------------------------ the state

    def held(self) -> QWidget | None:
        """The field a click is holding, whether or not its delay has run."""
        if self._held is not None and not shiboken6.isValid(self._held):
            self._held = None                # deleted while it was held
            self._cue = None                 # its child, gone with it
            self._cue_timer.stop()
        return self._held

    def progress(self) -> float:
        """How much of the delay the held field has waited, 0 to 1; 0 when
        nothing is held."""
        if self.held() is None:
            return 0.0
        if self._delay <= 0.0:
            return 1.0
        return min(1.0, max(0.0, (self.clock() - self._held_at) / self._delay))

    def ready(self) -> bool:
        """True when the wheel would turn the held field now."""
        held = self.held()
        return (held is not None and self.progress() >= 1.0
                and held.isEnabled() and held.isVisible())

    def cue(self) -> QWidget | None:
        """The cue on the held field, for a test to look at."""
        if self._cue is not None and not shiboken6.isValid(self._cue):
            self._cue = None
        return self._cue

    def let_go(self) -> None:
        self._held = None
        self._cue_timer.stop()
        cue, self._cue = self._cue, None
        if cue is not None and shiboken6.isValid(cue):
            cue.hide()
            cue.deleteLater()

    def _hold(self, widget: QWidget) -> None:
        self.let_go()
        self._held = widget
        self._held_at = self.clock()
        self._cue = _Cue(self, widget)
        if self._delay > 0.0:
            self._cue_timer.start()

    def _tick(self) -> None:
        cue = self.cue()
        if self.held() is None or cue is None:
            self._cue_timer.stop()
            return
        cue.update()
        if self.progress() >= 1.0:
            self._cue_timer.stop()

    # ----------------------------------------------------------- the events

    def eventFilter(self, obj, event) -> bool:  # noqa: N802 (Qt)
        kind = event.type()
        if kind == _WHEEL:
            return self._wheel(obj, event)
        if kind == _PRESS:
            self._press(obj, event)
        elif kind == _KEY:
            if self._held is not None and int(event.key()) not in _MODIFIER_KEYS:
                self.let_go()
        elif kind == _LEAVE:
            if obj is self._held:
                self.let_go()
        elif kind == _RESIZE:
            if obj is self._held and self.cue() is not None:
                self._cue.setGeometry(obj.rect())
        elif kind == _POLISH or kind == _ENTER:
            self._tame(obj)
        return False

    def _wheel(self, obj, event) -> bool:
        if not isinstance(obj, QWidget):
            return False                     # the window's own copy of the event
        held = self.held()
        if held is not None and (obj is held or held.isAncestorOf(obj)):
            if obj is not held:
                return False                 # its text box: on the way to it
            if self.ready():
                # The field is handed the event here and the event ends here.
                # Left to Qt, a slider at the end of its travel passes the
                # wheel on, and one notch too many scrolled the panel away
                # from the value being set.
                held.event(event)
                event.accept()
                return True
            self.let_go()                    # rolled before the delay had run
            event.ignore()
            return True
        if held is not None:
            self.let_go()                    # the wheel is scrolling something else
        if _kind(obj) is None:
            return False
        event.ignore()                       # unaccepted, it goes on to the panel
        return True

    def _press(self, obj, event) -> None:
        if not isinstance(obj, QWidget):
            return
        held = self.held()
        if held is not None and (obj is held or held.isAncestorOf(obj)):
            return                           # a second click on the field held
        self.let_go()
        owner = _owner(obj)
        if (owner is not None and _kind(owner) == _HELD
                and event.button() == Qt.MouseButton.LeftButton):
            self._hold(owner)

    def _on_focus_changed(self, _old, now) -> None:
        held = self.held()
        if held is None:
            return
        if now is None or not (now is held or held.isAncestorOf(now)):
            self.let_go()

    @staticmethod
    def _tame(obj) -> None:
        """A guarded field takes focus from a click or Tab, never from the
        wheel. Qt hands out wheel focus before any filter sees the event, so
        the policy is corrected when the field is polished, and again when the
        pointer enters it in case it was set since."""
        if (isinstance(obj, QWidget) and _kind(obj) is not None
                and obj.focusPolicy() == Qt.FocusPolicy.WheelFocus):
            obj.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
