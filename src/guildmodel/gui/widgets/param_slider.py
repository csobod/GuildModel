"""A slider you can also type into, with two ranges instead of one.

Every number on the Model and Stock tabs used to be a bare ``QDoubleSpinBox``:
exact, but you cannot *feel* a frame that way. A footing radius or an eyewire
height wants to be dragged — the shape is the point, and the number is how you
record the shape you found.

**Why two ranges.** A parameter has a range because of what it *means* — an
eyewire wall is between half a millimeter and twelve — and a narrower range
because of the job in front of you: a nosepad tower cannot be 12 mm tall when
the stock is a 6 mm blank under a 4 mm pad block, and a hinge pocket cannot be
deeper than the endpiece it is sunk into or it punches through the front of the
frame. The first is the **hard** range and it belongs to the schema. The second
is the **safe** range, `core.project.limits` derives it from the rest of the
project, and it moves whenever the stock or a neighboring parameter moves.

The slider travels the safe range; the spin box keeps the hard one. So dragging
can never build something impossible, and typing is never silently refused or
silently rewritten — a value outside the safe range is *kept*, flagged with a
marker whose tooltip says which rule it broke, and the handle pins to that end
of its travel. That split matters most on load: opening a project whose nosepad
no longer fits its stock must tell the maker, not quietly shorten the tower.

**Cross-platform behavior is specified here rather than inherited**, because
Qt's defaults for a slider differ by style and this application ships on three
desktops:

  * *Click on the groove jumps to that spot.* macOS does this natively, the
    Fusion style used on Linux and Windows pages by one step instead. Paging is
    the wrong idiom for a continuous measurement, so all three jump.
  * *The wheel only turns a control that has focus.* Both children sit inside a
    scrolling tab. Qt's default focus policy for a slider and a spin box is
    ``WheelFocus``, which means an unlucky scroll down the panel silently
    rewrites whatever number happened to be under the pointer. They take focus
    on click or tab, and an unfocused wheel event goes to the scroll area.
    Since 2.3.2 the application's wheel guard (`gui/wheel_guard`) asks more,
    of every field: a click and a rest. This is what is left when a slider is
    used where no guard is installed.
  * *A field is as wide as its widest text plus what the style takes.* The
    text is measured in the font the field is drawn in, which is the
    stylesheet's and is not there until the field is polished; the frame and
    the arrow buttons are asked of the style, which is the only thing that
    knows them. Counting characters in the application's font came out short
    wherever the two fonts differ (a Mac drew the sheet a third larger than
    the font the width was counted in), and the five characters once allowed
    for the buttons were less than Windows 11's pair takes. `field_width` is
    the rule; it is measured again whenever the font or the style changes.
  * *Sliders that share a parent share one field width*, the widest any of
    them needs, so a form's fields and its sliders' ends line up.
  * *Typing does not fire until it is finished.* ``keyboardTracking`` is off, so
    entering "12.5" is one edit rather than the three the digits would make —
    each of which would otherwise start a model rebuild.
"""
from __future__ import annotations

import math
import re

from PySide6.QtCore import QEvent, QRect, Qt, Signal
from PySide6.QtGui import QFontMetricsF, QMouseEvent
from PySide6.QtWidgets import (QAbstractSpinBox, QDoubleSpinBox, QHBoxLayout,
                               QLabel, QSizePolicy, QSlider, QStyle,
                               QStyleOptionSlider, QStyleOptionSpinBox, QWidget)

#: Shown next to a value that sits outside its safe range. A character rather
#: than a color, so it survives both themes and a monochrome display.
OUT_OF_RANGE_MARK = "⚠"

#: The slider never gets narrower than this many average character widths, so
#: the dock can be dragged small without the handle losing its travel.
_MIN_SLIDER_CHARS = 8

#: What a `QLineEdit` keeps clear on each side of its text, and the room the
#: text cursor takes at the end of it. Qt's own size hint allows the same.
_LINE_EDIT_MARGIN = 2
_CURSOR_ROOM = 2

_DIGIT = re.compile(r"\d")


def _widest_texts(spin: QAbstractSpinBox) -> list[str]:
    """The longest things `spin` can show: its two ends, and the word that
    stands for its minimum when it has one ("(constant)", "Flat")."""
    texts = [spin.prefix() + spin.textFromValue(v) + spin.suffix()
             for v in (spin.minimum(), spin.maximum())]
    if spin.specialValueText():
        texts.append(spin.specialValueText())
    return texts


def field_width(spin: QAbstractSpinBox) -> int:
    """The width at which `spin` shows its widest text whole, on any desktop.

    Two measurements, neither a guess. The text is measured in the font the
    field is drawn in, after polishing, with every digit taken as the widest
    digit of that font. What the field takes for its frame, its padding and its
    arrow buttons is asked of the style: lay the field out at a trial width and
    see how much of it the edit field is given.
    """
    spin.ensurePolished()
    fm = QFontMetricsF(spin.font())
    digit = max("0123456789", key=fm.horizontalAdvance)
    text = max(fm.horizontalAdvance(_DIGIT.sub(digit, t))
               for t in _widest_texts(spin))
    opt = QStyleOptionSpinBox()
    spin.initStyleOption(opt)
    trial = 400
    opt.rect = QRect(0, 0, trial, max(1, spin.sizeHint().height()))
    edit = spin.style().subControlRect(
        QStyle.ComplexControl.CC_SpinBox, opt,
        QStyle.SubControl.SC_SpinBoxEditField, spin)
    taken = trial - edit.width()
    return math.ceil(text) + taken + 2 * _LINE_EDIT_MARGIN + _CURSOR_ROOM


class _JumpSlider(QSlider):
    """A horizontal slider that jumps to a click and ignores an unfocused wheel.

    Both are corrections to a *platform* default rather than to Qt: see this
    module's docstring. The jump is implemented against the style's own
    sub-control rectangles so it lands where the handle would be drawn, which
    is the only way to get it right under an arbitrary stylesheet.
    """

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(Qt.Orientation.Horizontal, parent)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)

    def _handle_rect(self):
        opt = QStyleOptionSlider()
        self.initStyleOption(opt)
        return self.style().subControlRect(
            QStyle.ComplexControl.CC_Slider, opt,
            QStyle.SubControl.SC_SliderHandle, self)

    def _handle_holds(self, pos) -> bool:
        return self._handle_rect().contains(pos)

    def _value_at(self, x: int) -> int:
        opt = QStyleOptionSlider()
        self.initStyleOption(opt)
        groove = self.style().subControlRect(
            QStyle.ComplexControl.CC_Slider, opt,
            QStyle.SubControl.SC_SliderGroove, self)
        handle = self.style().subControlRect(
            QStyle.ComplexControl.CC_Slider, opt,
            QStyle.SubControl.SC_SliderHandle, self)
        span = groove.width() - handle.width()
        if span <= 0:
            return self.value()
        return QStyle.sliderValueFromPosition(
            self.minimum(), self.maximum(),
            x - groove.x() - handle.width() // 2, span, opt.upsideDown)

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if (event.button() == Qt.MouseButton.LeftButton
                and not self._handle_holds(event.position().toPoint())):
            self.setSliderDown(True)          # emits sliderPressed
            self.setSliderPosition(self._value_at(int(event.position().x())))
            # Qt follows a drag, and takes the release, only for a press it
            # saw land on the handle. The handle is under the pointer now, so
            # hand Qt the press there. Swallowing it instead left the slider
            # "down" for good: the release was ignored, `sliderReleased`
            # never came, and every later tick read as part of a drag, so the
            # value never settled. The Forming view kept a layout drag's uncut
            # base on screen (the fuzzy bridge the maker saw), and a Model tab
            # slider clicked into place rebuilt the mesh but never invalidated
            # the program or marked the project dirty.
            center = self._handle_rect().center()
            event = QMouseEvent(
                event.type(), center.toPointF(), event.scenePosition(),
                event.globalPosition(), event.button(), event.buttons(),
                event.modifiers())
        super().mousePressEvent(event)

    def wheelEvent(self, event) -> None:  # noqa: N802
        if not self.hasFocus():
            event.ignore()                    # let the scroll area have it
            return
        super().wheelEvent(event)


class _QuietSpinBox(QDoubleSpinBox):
    """A spin box that does not steal the wheel while the panel is scrolling,
    and that says when the font or the style it is drawn in has changed."""

    #: The stylesheet was applied or reloaded, or the font changed: whatever
    #: was measured from this box has to be measured again.
    metricsChanged = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)

    def changeEvent(self, event) -> None:  # noqa: N802
        super().changeEvent(event)
        if event.type() in (QEvent.Type.FontChange, QEvent.Type.StyleChange):
            self.metricsChanged.emit()

    def wheelEvent(self, event) -> None:  # noqa: N802
        if not self.hasFocus():
            event.ignore()
            return
        super().wheelEvent(event)


class ParamSlider(QWidget):
    """One measured parameter: a slider over its safe range, a spin box over its
    hard one, and a marker when the two disagree.

    Drop-in for the ``QDoubleSpinBox`` this panel used before it — ``value``,
    ``setValue``, ``setToolTip``, ``setSpecialValueText`` and ``blockSignals``
    all mean what they meant, and ``valueChanged`` still carries a float.
    """

    #: A settled value: released the handle, finished typing, arrow, or wheel.
    valueChanged = Signal(float)
    #: Every intermediate value while the handle is held. Nothing connects this
    #: yet; it is the seam a live-continuous preview attaches to, kept separate
    #: so a drag cannot start one model rebuild per pixel by accident.
    sliding = Signal(float)
    #: The handle was let go, whether or not the value moved. `valueChanged`
    #: is the settled edit; this is for a listener that showed something
    #: provisional while the drag ran (the Forming view's uncut base) and
    #: has to put the real thing back even when the drag ended where it began.
    released = Signal()

    def __init__(
        self,
        value: float,
        min_: float,
        max_: float,
        step: float = 0.1,
        decimals: int = 2,
        suffix: str = " mm",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("paramSlider")
        self._scale = 10 ** int(decimals)
        self._hard = (float(min_), float(max_))
        self._safe = (float(min_), float(max_))
        self._reason = ""
        self._syncing = False
        self._dragging = False
        self._pressed_at = float(value)
        self._natural = 0          # what this field needs; see `_share_width`
        self._sizing = False

        self.spin = _QuietSpinBox()
        self.spin.setRange(float(min_), float(max_))
        self.spin.setSingleStep(step)
        self.spin.setDecimals(decimals)
        self.spin.setSuffix(suffix)
        self.spin.setKeyboardTracking(False)   # one edit per number, not per digit
        self.spin.setAccelerated(True)
        self.spin.setGroupSeparatorShown(False)
        self.spin.setAlignment(Qt.AlignmentFlag.AlignRight
                               | Qt.AlignmentFlag.AlignVCenter)
        self.spin.setButtonSymbols(QAbstractSpinBox.ButtonSymbols.UpDownArrows)
        self.spin.setValue(float(value))

        self.slider = _JumpSlider()
        self.slider.setSingleStep(max(1, round(step * self._scale)))
        self.slider.setPageStep(max(1, round(step * self._scale) * 10))
        self._apply_slider_range()

        self.mark = QLabel(OUT_OF_RANGE_MARK)
        self.mark.setObjectName("outOfRangeMark")
        self.mark.hide()

        self._size_children()

        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(6)
        row.addWidget(self.slider, 1)
        row.addWidget(self.mark, 0)
        row.addWidget(self.spin, 0)

        self.spin.metricsChanged.connect(self._size_children)
        self.spin.valueChanged.connect(self._on_spin)
        self.slider.valueChanged.connect(self._on_slider)
        self.slider.sliderPressed.connect(self._on_press)
        self.slider.sliderReleased.connect(self._on_release)
        self._sync_slider()

    # ------------------------------------------------------------- geometry

    def _size_children(self) -> None:
        """Measure the field (`field_width`), then share the width.

        The special-value text counts: "(constant)" on the edge feature's taper
        is longer than any number that control can show, and sizing to the
        numbers alone clips the word that explains what the control is doing.
        """
        if self._sizing:           # polishing the box inside `field_width`
            return                 # changes its font, which lands back here
        self._sizing = True
        try:
            self._natural = field_width(self.spin)
            em = max(1, round(QFontMetricsF(self.spin.font())
                              .horizontalAdvance("0")))
            self.slider.setMinimumWidth(em * _MIN_SLIDER_CHARS)
            self.slider.setSizePolicy(QSizePolicy.Policy.Expanding,
                                      QSizePolicy.Policy.Fixed)
            self.spin.setSizePolicy(QSizePolicy.Policy.Fixed,
                                    QSizePolicy.Policy.Fixed)
        finally:
            self._sizing = False
        self._share_width()

    def natural_field_width(self) -> int:
        """What this field needs for its own widest text. The width it is
        given can be more: see `_share_width`."""
        return self._natural

    def _share_width(self) -> None:
        """Give every slider under this one's parent the widest field any of
        them needs.

        Left to itself each field is as wide as its own range, and a form's
        fields then start, and its sliders end, at a different place on every
        row. The fields of one form are one column. A hidden row still counts,
        so showing it does not move the others.
        """
        parent = self.parentWidget()
        column = ([self] if parent is None else
                  [w for w in parent.children() if isinstance(w, ParamSlider)])
        width = max(w._natural for w in column)
        for w in column:
            if w.spin.minimumWidth() != width or w.spin.maximumWidth() != width:
                w.spin.setFixedWidth(width)

    def changeEvent(self, event) -> None:  # noqa: N802
        super().changeEvent(event)
        if event.type() == QEvent.Type.ParentChange:
            self._share_width()

    def _apply_slider_range(self) -> None:
        """Narrowing the travel must not move the value.

        Guarded, because ``QSlider.setRange`` clamps its own value into the new
        range and emits ``valueChanged`` doing it — which reached `_on_slider`
        and wrote the clamp straight back into the spin box. Tightening the
        nosepad's ceiling to 6 mm silently shortened a 10 mm tower to 6, the one
        behavior `set_safe_range` exists to prevent, and it took a stock change
        on a loaded frame to show it.
        """
        lo, hi = self._safe
        self._syncing = True
        try:
            self.slider.setRange(round(lo * self._scale), round(hi * self._scale))
        finally:
            self._syncing = False

    # ------------------------------------------------------------ the ranges

    def hard_range(self) -> tuple[float, float]:
        return self._hard

    def safe_range(self) -> tuple[float, float]:
        return self._safe

    def out_of_range(self) -> bool:
        """True when the current value is outside what the project allows."""
        lo, hi = self._safe
        v = self.spin.value()
        eps = 0.5 / self._scale
        return v < lo - eps or v > hi + eps

    def set_safe_range(self, low: float, high: float, reason: str = "") -> None:
        """Restrict the slider's travel to ``[low, high]``, explained by ``reason``.

        Never touches the value. A value already outside is kept and marked —
        the maker is told their nosepad no longer fits the stock; the tower is
        not shortened behind their back.
        """
        lo = max(float(low), self._hard[0])
        hi = min(float(high), self._hard[1])
        if hi < lo:                    # nothing survives the rule; say so with
            hi = lo                    # a single point rather than an inverted range
        if (lo, hi, reason) == (*self._safe, self._reason):
            return
        self._safe = (lo, hi)
        self._reason = reason
        self._apply_slider_range()
        self._sync_slider()
        self._refresh_mark()

    def clear_safe_range(self) -> None:
        self.set_safe_range(*self._hard, "")

    def _refresh_mark(self) -> None:
        bad = self.out_of_range()
        self.mark.setVisible(bad)
        if bad:
            lo, hi = self._safe
            why = self._reason or "outside the range this project allows"
            self.mark.setToolTip(
                f"{self.spin.value():g} is outside {lo:g}–{hi:g} — {why}")

    # ------------------------------------------------------------- the value

    def value(self) -> float:
        return self.spin.value()

    def setValue(self, v: float) -> None:  # noqa: N802
        self.spin.setValue(float(v))

    def setRange(self, low: float, high: float) -> None:  # noqa: N802
        """Move the *hard* range. The safe range is reset to match it."""
        self._hard = (float(low), float(high))
        self.spin.setRange(float(low), float(high))
        self._safe, self._reason = self._hard, ""
        self._size_children()
        self._apply_slider_range()
        self._sync_slider()
        self._refresh_mark()

    def setSpecialValueText(self, text: str) -> None:  # noqa: N802
        self.spin.setSpecialValueText(text)
        self._size_children()

    def setSuffix(self, text: str) -> None:  # noqa: N802
        self.spin.setSuffix(text)
        self._size_children()

    def setToolTip(self, text: str) -> None:  # noqa: N802
        super().setToolTip(text)
        self.slider.setToolTip(text)
        self.spin.setToolTip(text)

    def setFocus(self) -> None:  # noqa: N802
        self.spin.setFocus()

    # ------------------------------------------------------------ the wiring

    def _sync_slider(self) -> None:
        """Put the handle where the value is, pinned to the end of its travel
        when the value has left the safe range."""
        self._syncing = True
        try:
            self.slider.setValue(
                max(self.slider.minimum(),
                    min(self.slider.maximum(),
                        round(self.spin.value() * self._scale))))
        finally:
            self._syncing = False

    def _on_spin(self, v: float) -> None:
        # `_syncing` means the slider is already mid-handling this same value.
        # Without the guard a drag emitted `valueChanged` once per pixel through
        # here — one full model rebuild per tick — which is precisely what
        # keeping `sliding` separate was for.
        if self._syncing:
            return
        self._sync_slider()
        self._refresh_mark()
        self.valueChanged.emit(v)

    def _on_slider(self, ticks: int) -> None:
        if self._syncing:
            return
        self._syncing = True
        try:
            self.spin.setValue(ticks / self._scale)
        finally:
            self._syncing = False
        self._refresh_mark()
        if self._dragging:
            self.sliding.emit(self.spin.value())
        else:
            self.valueChanged.emit(self.spin.value())

    def _on_press(self) -> None:
        self._dragging = True
        self._pressed_at = self.spin.value()

    def _on_release(self) -> None:
        if not self._dragging:
            return
        self._dragging = False
        # A click that lands where the handle already was is not an edit, and a
        # rebuild is too expensive to spend on one.
        if self.spin.value() != self._pressed_at:
            self.valueChanged.emit(self.spin.value())
        self.released.emit()
