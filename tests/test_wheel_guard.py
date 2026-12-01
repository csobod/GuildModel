"""The wheel scrolls the panel; it turns a value only after a click and a delay
(2026-11-30, `gui/wheel_guard`).

The sidebars are long and the wheel is how they are read. A spin box, a slider
or a drop-down under the pointer took the wheel on the way past: a scroll down
the Cut tab changed a feed, a depth and a tool that nobody chose. The earlier
rule, the wheel only for a field that has focus, covered the fields that had
been listed and left the worst case: type a value, press Enter, roll on. The
pointer is still on the field and the value just entered runs away.

These tests hold the one rule that replaced it: the delay, which is the
maker's to set and may be none; the cue a held field shows; and everything
that lets a field go. GuildDraw carries the same module and the same tests.
"""
import sys

import pytest

pytest.importorskip("PySide6.QtWidgets")

from PySide6.QtCore import QEvent, QPoint, QPointF, Qt        # noqa: E402
from PySide6.QtGui import QMouseEvent, QWheelEvent             # noqa: E402
from PySide6.QtTest import QTest                               # noqa: E402
from PySide6.QtWidgets import (QApplication, QComboBox,        # noqa: E402
                               QDoubleSpinBox, QFormLayout, QScrollArea,
                               QSlider, QSpinBox, QVBoxLayout, QWidget)

from guildmodel.gui import wheel_guard                         # noqa: E402
from guildmodel.gui.wheel_guard import (CUE_COLORS,            # noqa: E402
                                        DEFAULT_DELAY_SECONDS,
                                        MAX_DELAY_SECONDS, WheelGuard,
                                        clamp_delay)


@pytest.fixture(scope="module")
def qt_app():
    import os

    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    return QApplication.instance() or QApplication([])


class _Panel:
    """A scrolling panel with one of each kind of field, twice over, and a
    clock the test turns by hand. Its guard has a delay of half a second
    unless told otherwise, so a test can stand on either side of one; what
    ships is none (`delay=None` leaves the guard as shipped)."""

    def __init__(self, app, delay: float | None = 0.5):
        self.app = app
        self.window = QWidget()
        # A light chrome of its own: without a sheet the window takes the
        # desktop's palette, which is dark on a dark desktop, and the cue
        # rightly answers with its other color.
        self.window.setStyleSheet(
            "QWidget { background-color: #ffd580; color: #1f1f1f; }")
        outer = QVBoxLayout(self.window)
        self.scroll = QScrollArea()
        outer.addWidget(self.scroll)
        inner = QWidget()
        form = QFormLayout(inner)
        self.spin = QDoubleSpinBox()
        self.spin.setRange(0.0, 100.0)
        self.spin.setValue(50.0)
        self.other = QSpinBox()
        self.other.setRange(0, 100)
        self.other.setValue(50)
        self.combo = QComboBox()
        self.combo.addItems(["one", "two", "three"])
        self.combo.setCurrentIndex(1)
        self.slider = QSlider(Qt.Orientation.Horizontal)
        self.slider.setRange(0, 100)
        self.slider.setValue(50)
        for label, w in (("Spin", self.spin), ("Other", self.other),
                         ("Combo", self.combo), ("Slider", self.slider)):
            form.addRow(label, w)
        inner.setMinimumHeight(2000)                # tall enough to scroll
        self.scroll.setWidget(inner)
        self.window.resize(320, 240)
        self.guard = WheelGuard(app, parent=self.window)
        if delay is not None:
            self.guard.set_delay(delay)
        self.now = 1000.0
        self.guard.clock = lambda: self.now
        self.window.show()
        app.processEvents()

    def scrolled(self) -> int:
        return self.scroll.verticalScrollBar().value()

    def rest(self, seconds: float | None = None) -> None:
        """Let the delay run out, or `seconds` of it."""
        self.now += (self.guard.delay_seconds() + 0.01
                     if seconds is None else seconds)

    def click(self, widget) -> None:
        target = widget.lineEdit() if hasattr(widget, "lineEdit") and widget.lineEdit() else widget
        QTest.mouseClick(target, Qt.MouseButton.LeftButton)

    def roll(self, widget, notches: int = -1) -> None:
        """A wheel turn with the pointer on `widget`, delivered as Qt delivers
        one from the mouse: to the innermost widget there, then to each parent
        in turn until someone accepts it.

        The loop is here because Qt does not run it for an event a program
        sends: `QApplication.notify` propagates a spontaneous wheel event only,
        and PySide has no way to send one.
        """
        w = widget.lineEdit() if hasattr(widget, "lineEdit") and widget.lineEdit() else widget
        pos = QPointF(w.rect().center())
        glob = QPointF(w.mapToGlobal(pos.toPoint()))
        while w is not None:
            ev = QWheelEvent(QPointF(w.mapFromGlobal(glob.toPoint())), glob,
                             QPoint(0, 0), QPoint(0, 120 * notches),
                             Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier,
                             Qt.ScrollPhase.NoScrollPhase, False)
            QApplication.sendEvent(w, ev)
            if ev.isAccepted() or w.isWindow():
                break
            w = w.parentWidget()


@pytest.fixture
def panel(qt_app):
    p = _Panel(qt_app)
    yield p
    p.window.deleteLater()


# ------------------------------------------------- the wheel scrolls the panel

@pytest.mark.parametrize("name", ["spin", "other", "combo", "slider"])
def test_a_field_under_the_pointer_does_not_take_the_wheel(panel, name):
    field = getattr(panel, name)
    before = field.currentIndex() if name == "combo" else field.value()
    panel.roll(field)
    after = field.currentIndex() if name == "combo" else field.value()
    assert after == before
    assert panel.scrolled() > 0                     # the panel had it instead


def test_focus_alone_is_not_a_hold(panel):
    """The old rule. Tab into a field, or leave one focused, and roll."""
    panel.spin.setFocus()
    panel.rest(60)
    panel.roll(panel.spin)
    assert panel.spin.value() == 50.0
    assert panel.scrolled() > 0


def test_no_field_takes_focus_from_the_wheel(panel):
    """Qt hands a spin box and a drop-down focus on the first notch, before any
    filter sees the event, so the policy itself is corrected."""
    for field in (panel.spin, panel.other, panel.combo, panel.slider):
        assert field.focusPolicy() != Qt.FocusPolicy.WheelFocus


# ------------------------------------------------ a click and a delay hold one

def test_a_click_and_a_rest_hold_the_field(panel):
    panel.click(panel.spin)
    panel.rest()
    panel.roll(panel.spin, notches=1)
    assert panel.spin.value() == pytest.approx(51.0)
    panel.roll(panel.spin, notches=-2)
    assert panel.spin.value() == pytest.approx(49.0)
    assert panel.scrolled() == 0


def test_rolling_before_the_rest_is_over_scrolls_and_lets_go(panel):
    panel.click(panel.spin)
    panel.rest(panel.guard.delay_seconds() / 2)
    panel.roll(panel.spin)
    assert panel.spin.value() == 50.0 and panel.scrolled() > 0
    panel.rest(60)                                   # the hold is gone, not late
    panel.roll(panel.spin)
    assert panel.spin.value() == 50.0


def test_a_slider_is_held_the_same_way(panel):
    panel.click(panel.slider)
    start = panel.slider.value()                     # the click itself moved it
    panel.rest()
    panel.roll(panel.slider, notches=1)
    assert panel.slider.value() > start
    assert panel.scrolled() == 0


def test_a_held_slider_at_the_end_of_its_travel_keeps_the_wheel(panel):
    """Left to Qt a slider that cannot move passes the wheel on, and one notch
    too many scrolled the panel away from the value being set."""
    panel.click(panel.slider)
    panel.rest()
    for _ in range(80):
        panel.roll(panel.slider, notches=-1)
    assert panel.slider.value() == 0
    assert panel.scrolled() == 0
    assert panel.guard.held() is panel.slider


def test_a_drop_down_never_turns(panel):
    """Not with focus, and not after a click and a rest: a click on it holds
    nothing. (The press is shown to the guard alone; given to the drop-down it
    would open its list.)"""
    pos = QPointF(panel.combo.rect().center())
    press = QMouseEvent(QEvent.Type.MouseButtonPress, pos,
                        QPointF(panel.combo.mapToGlobal(pos.toPoint())),
                        Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton,
                        Qt.KeyboardModifier.NoModifier)
    panel.guard.eventFilter(panel.combo, press)
    assert panel.guard.held() is None
    panel.rest(60)
    panel.combo.setFocus()
    panel.roll(panel.combo)
    assert panel.combo.currentIndex() == 1


# ------------------------------------------------------------------ the delay

def test_no_delay_is_what_ships(qt_app):
    """As shipped a click takes the field at once and the field shows it; the
    wait is for whoever sets one (the maker, 2026-12-01: jarring as a default).
    Everything else of the rule holds without it."""
    assert DEFAULT_DELAY_SECONDS == 0.0
    p = _Panel(qt_app, delay=None)
    assert p.guard.delay_seconds() == 0.0

    p.roll(p.spin)                                   # not clicked: the panel scrolls
    assert p.spin.value() == 50.0 and p.scrolled() > 0
    p.scroll.verticalScrollBar().setValue(0)

    p.click(p.spin)                                  # clicked: its own, at once
    assert p.guard.ready() and p.guard.progress() == 1.0
    assert min(y for _, y in _painted(p.spin, CUE_COLORS[False])) <= 2   # outlined
    p.roll(p.spin, notches=1)
    assert p.spin.value() == pytest.approx(51.0) and p.scrolled() == 0

    QTest.keyClicks(p.spin.lineEdit(), "7")          # typed: the panel's again
    QTest.keyClick(p.spin.lineEdit(), Qt.Key.Key_Return)
    entered = p.spin.value()
    p.roll(p.spin)
    assert p.spin.value() == entered and p.scrolled() > 0
    p.window.deleteLater()


def test_the_delay_is_the_makers_to_set(panel):
    panel.guard.set_delay(2.0)
    panel.click(panel.spin)
    panel.rest(1.0)                                  # long enough as shipped
    panel.roll(panel.spin)
    assert panel.spin.value() == 50.0 and panel.scrolled() > 0
    panel.click(panel.spin)
    panel.rest(2.01)
    panel.roll(panel.spin, notches=1)
    assert panel.spin.value() == pytest.approx(51.0)


def test_no_delay_holds_a_field_at_the_click(panel):
    """0 turns the wait off, not the rule: a field that was not clicked still
    leaves the wheel to the panel."""
    panel.guard.set_delay(0)
    panel.click(panel.spin)
    assert panel.guard.ready()
    panel.roll(panel.spin, notches=1)
    assert panel.spin.value() == pytest.approx(51.0)
    panel.roll(panel.other)
    assert panel.other.value() == 50 and panel.scrolled() > 0


def test_a_delay_from_a_damaged_preference_is_made_safe():
    assert clamp_delay(0.8) == 0.8
    assert clamp_delay("1.5") == 1.5
    assert clamp_delay(-3) == 0.0
    assert clamp_delay(99) == MAX_DELAY_SECONDS
    for junk in (None, "soon", [], float("nan")):
        assert clamp_delay(junk) == DEFAULT_DELAY_SECONDS


# -------------------------------------------------------------------- the cue

def _painted(widget, color: str) -> list[tuple[int, int]]:
    """Where `widget` shows exactly `color`."""
    from PySide6.QtGui import QColor

    image = widget.grab().toImage()
    want = QColor(color).rgb()
    return [(x, y) for y in range(image.height()) for x in range(image.width())
            if image.pixel(x, y) == want]


def test_a_held_field_shows_it(panel):
    """A line along the foot of the field while the delay runs, growing; the
    whole line and an outline once the wheel is the field's."""
    color = CUE_COLORS[False]
    assert panel.guard.cue() is None and not _painted(panel.spin, color)

    panel.click(panel.spin)
    cue = panel.guard.cue()
    assert cue is not None and cue.parentWidget() is panel.spin
    assert cue.isVisible() and cue.geometry() == panel.spin.rect()
    assert cue.testAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
    assert panel.guard.progress() == 0.0 and not panel.guard.ready()

    panel.rest(panel.guard.delay_seconds() / 2)
    assert panel.guard.progress() == pytest.approx(0.5)
    half = _painted(panel.spin, color)
    foot = panel.spin.height() - 1
    assert half and all(y >= foot - 2 for _, y in half)         # the foot only
    assert max(x for x, _ in half) < panel.spin.width() * 0.6   # and half of it

    panel.rest()
    assert panel.guard.progress() == 1.0 and panel.guard.ready()
    whole = _painted(panel.spin, color)
    assert min(y for _, y in whole) <= 2                        # the outline's top
    assert len(whole) > 3 * len(half)


def test_the_cue_goes_when_the_field_is_let_go(panel):
    panel.click(panel.spin)
    panel.rest()
    assert panel.guard.cue() is not None
    panel.roll(panel.other)                          # the wheel, turned away
    assert panel.guard.cue() is None
    panel.app.processEvents()
    assert not _painted(panel.spin, CUE_COLORS[False])
    assert not [c for c in panel.spin.children()
                if getattr(c, "objectName", lambda: "")() == "wheelCue"
                and c.isVisible()]


def test_the_cue_moves_to_the_field_clicked_next(panel):
    panel.click(panel.spin)
    first = panel.guard.cue()
    panel.click(panel.other)
    assert panel.guard.cue() is not first
    assert panel.guard.cue().parentWidget() is panel.other


def test_a_sliders_cue_is_the_line_alone(panel):
    panel.click(panel.slider)
    panel.rest()
    marks = _painted(panel.slider, CUE_COLORS[False])
    assert marks and all(y >= panel.slider.height() - 3 for _, y in marks)
    assert max(x for x, _ in marks) - min(x for x, _ in marks) > panel.slider.width() * 0.9


def test_the_cue_keeps_to_a_field_that_changes_size(panel):
    panel.click(panel.spin)
    panel.window.resize(520, 240)
    panel.app.processEvents()
    assert panel.guard.cue().geometry() == panel.spin.rect()


def test_the_cue_takes_no_click_and_no_wheel(panel):
    """It lies over the whole field, and the field must work under it."""
    panel.click(panel.spin)
    panel.rest()
    panel.click(panel.spin)                          # through the cue
    panel.roll(panel.spin, notches=1)
    assert panel.spin.value() == pytest.approx(51.0)
    QTest.keyClicks(panel.spin.lineEdit(), "7")      # and typing still lands
    assert "7" in panel.spin.lineEdit().text()


def test_the_cue_is_light_on_a_dark_chrome(qt_app):
    p = _Panel(qt_app)
    p.window.setStyleSheet("QWidget { background-color: #1a1a1a; color: #d4cfc0; }")
    qt_app.processEvents()
    p.click(p.spin)
    p.rest()
    assert _painted(p.spin, CUE_COLORS[True])
    assert not _painted(p.spin, CUE_COLORS[False])
    p.window.deleteLater()


# ------------------------------------------------------- anything else lets go

def test_typing_lets_go(panel):
    """Type a value, press Enter, roll on: the pointer has not moved."""
    panel.click(panel.spin)
    panel.rest()
    QTest.keyClicks(panel.spin.lineEdit(), "7")
    QTest.keyClick(panel.spin.lineEdit(), Qt.Key.Key_Return)
    entered = panel.spin.value()
    panel.rest(60)
    panel.roll(panel.spin)
    assert panel.spin.value() == entered
    assert panel.scrolled() > 0


def test_a_modifier_is_not_typing(panel):
    panel.click(panel.spin)
    panel.rest()
    QTest.keyPress(panel.spin.lineEdit(), Qt.Key.Key_Control)
    assert panel.guard.held() is panel.spin


def test_a_click_elsewhere_lets_go(panel):
    panel.click(panel.spin)
    panel.rest()
    panel.click(panel.other)
    assert panel.guard.held() is panel.other
    panel.roll(panel.spin)
    assert panel.spin.value() == 50.0


def test_a_second_click_on_the_held_field_does_not_start_the_rest_again(panel):
    panel.click(panel.spin)
    panel.rest()
    panel.click(panel.spin)
    panel.roll(panel.spin, notches=1)
    assert panel.spin.value() == pytest.approx(51.0)


def test_the_wheel_rolled_elsewhere_lets_go(panel):
    """A held field must not catch a scroll that began somewhere else."""
    panel.click(panel.spin)
    panel.rest()
    panel.roll(panel.other)                          # the panel scrolls
    assert panel.other.value() == 50
    assert panel.guard.held() is None
    panel.roll(panel.spin)
    assert panel.spin.value() == 50.0


def test_the_pointer_leaving_lets_go(panel):
    panel.click(panel.spin)
    panel.rest()
    QApplication.sendEvent(panel.spin, QEvent(QEvent.Type.Leave))
    assert panel.guard.held() is None


def test_focus_moving_on_lets_go(panel):
    panel.click(panel.spin)
    panel.rest()
    panel.other.setFocus()
    if panel.app.focusWidget() is not panel.other:  # the window is not the active one,
        panel.app.focusChanged.emit(panel.spin, panel.other)   # so Qt reports no change
    assert panel.guard.held() is None


def test_a_field_deleted_while_held_is_forgotten(panel):
    panel.click(panel.spin)
    panel.spin.setParent(None)
    panel.spin.deleteLater()
    QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    assert panel.guard.held() is None
    panel.roll(panel.other)                          # and nothing raises


# ------------------------------------------------------------- what is left

def test_the_panel_itself_still_scrolls(panel):
    panel.roll(panel.scroll.viewport())
    assert panel.scrolled() > 0


def test_a_control_can_opt_out(panel):
    panel.slider.setProperty(wheel_guard.FREE_PROPERTY, True)
    panel.slider.setFocus()
    panel.roll(panel.slider, notches=1)
    assert panel.slider.value() > 50


def test_a_slider_field_is_held_by_either_half(panel):
    from guildmodel.gui.widgets.param_slider import ParamSlider

    ps = ParamSlider(5.0, 0.0, 10.0, step=0.1, decimals=1)
    panel.scroll.widget().layout().insertRow(0, "Slider field", ps)
    panel.app.processEvents()
    panel.roll(ps.spin)
    panel.roll(ps.slider)
    assert ps.value() == pytest.approx(5.0)
    panel.click(ps.spin)
    panel.rest()
    assert panel.guard.held() is ps.spin and panel.guard.ready()
    panel.roll(ps.spin, notches=1)
    if ps.spin.hasFocus():          # the box's own, older rule still asks for focus,
        assert ps.value() == pytest.approx(5.1)     # which a test window may not get


# ------------------------------------------------- by Qt's own delivery, too
#
# `roll` above walks the parents itself. Where this Qt can post a wheel event
# through the window system, the same is held end to end: the event is
# spontaneous, Qt chooses the receiver, hands out wheel focus and propagates.

_real = pytest.mark.skipif(
    not hasattr(QTest, "wheelEvent") or not sys.platform.startswith("linux"),
    reason="QTest.wheelEvent is newer than this Qt, or this is a platform "
           "whose delivery of it nobody has watched yet")


def _real_roll(panel, widget, notches: int = -1) -> None:
    pos = widget.mapTo(panel.window, widget.rect().center())
    QTest.wheelEvent(panel.window.windowHandle(), QPointF(pos),
                     QPoint(0, 120 * notches))
    panel.app.processEvents()


@_real
@pytest.mark.parametrize("name", ["spin", "combo", "slider"])
def test_a_real_wheel_event_scrolls_the_panel_and_gives_no_focus(panel, name):
    field = getattr(panel, name)
    before = field.currentIndex() if name == "combo" else field.value()
    _real_roll(panel, field)
    after = field.currentIndex() if name == "combo" else field.value()
    assert after == before and panel.scrolled() > 0
    assert not field.hasFocus()


@_real
def test_a_real_wheel_event_turns_a_held_field(panel):
    panel.click(panel.spin)
    panel.rest()
    _real_roll(panel, panel.spin, notches=1)
    assert panel.spin.value() == pytest.approx(51.0)
    assert panel.scrolled() == 0


@pytest.mark.gui
def test_the_delay_is_a_preference(qt_app):
    """Preferences ▸ General ▸ Mouse wheel: the window's guard starts with the
    saved delay, the dialog shows it and gives it back, and "No delay" is 0."""
    from guildmodel.gui import prefs as prefs_mod
    from guildmodel.gui.app import MainWindow, PrefsDialog

    assert prefs_mod.DEFAULTS[wheel_guard.PREF_KEY] == DEFAULT_DELAY_SECONDS == 0.0
    saved = prefs_mod.load()
    assert saved[wheel_guard.PREF_KEY] == 0.0        # a maker who has set nothing
    shipped = PrefsDialog(dict(saved), None)
    assert shipped._wheel_delay.text() == "No delay"
    shipped.deleteLater()
    saved[wheel_guard.PREF_KEY] = 1.2
    prefs_mod.save(saved)
    win = MainWindow()
    assert win._wheel_guard.delay_seconds() == pytest.approx(1.2)

    dlg = PrefsDialog(dict(win._prefs), win)
    assert dlg._wheel_delay.value() == pytest.approx(1.2)
    assert dlg._wheel_delay.suffix() == " s"
    dlg._wheel_delay.setValue(0.0)
    assert dlg._wheel_delay.text() == "No delay"
    assert dlg.to_prefs()[wheel_guard.PREF_KEY] == 0.0
    dlg._wheel_delay.setValue(99)
    assert dlg.to_prefs()[wheel_guard.PREF_KEY] == MAX_DELAY_SECONDS
    dlg.deleteLater()


@pytest.mark.gui
def test_the_main_window_guards_every_field_it_shows(qt_app):
    """Every tab of the sidebar: no number field, slider or drop-down is left
    to take focus from the wheel, and only the two view controls opt out."""
    from PySide6.QtWidgets import (QAbstractSlider, QAbstractSpinBox,
                                   QScrollBar)

    from guildmodel.gui.app import MainWindow

    win = MainWindow()
    win.show()
    qt_app.processEvents()
    assert isinstance(win._wheel_guard, WheelGuard)
    free, seen = [], 0
    for kind in (QAbstractSpinBox, QComboBox, QAbstractSlider):
        for w in win.findChildren(kind):
            if isinstance(w, QScrollBar):
                continue
            if w.property(wheel_guard.FREE_PROPERTY):
                free.append(w)
                continue
            w.ensurePolished()      # as showing it does; no field is shown unpolished
            assert w.focusPolicy() != Qt.FocusPolicy.WheelFocus, w.toolTip()
            seen += 1
    assert seen > 50
    assert {w.toolTip().split(" ")[0] for w in free} == {"Turntable", "Scrub"}
