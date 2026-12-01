"""The arrows of a number field belong to the stylesheet, on every desktop
(2026-11-30).

The stylesheet styles a spin box's frame. Until this round it left the two
arrow buttons alone, and Qt then asks the platform style where they go while
it reserves the width of one of them for the number. Fusion, which Linux runs,
stacks the buttons, and so does macOS, so one width is right there. Windows 11
sets them side by side: about 22 px of every field's text ran under the up
arrow, and a slider's field, whose number is right-aligned, hid its "mm".
Nothing on Linux showed it.

So these tests do what a Linux run otherwise cannot: they put a platform style
under the stylesheet that answers with Windows 11's geometry, or with
nonsense, and hold that the field does not care. `GuildDraw` draws the same
arrows from the same rules (`framedraft/theme.py`).

They caught a second thing on their first run on the build machines
(2026-12-01), which is the other half of what makers on Windows and macOS had
reported. The builds install the newest Qt the requirements allow: 6.11.2
through 2.0.0, and 6.11.3 for 2.3.0 and 2.3.1. Qt 6.11.3 changed where the
stylesheet layer puts a spin box's text field: from the widget's left edge,
border and padding dropped, to the first column of the arrow buttons. A number
ran to the frame on one side and into the arrows on the other, on every
platform, while the Linux the program is written on, at 6.11.1, showed
nothing. `pyproject.toml` pins Qt now, and `test_no_number_lies_under_an_arrow`
holds the insets, so a raised pin is looked at before it ships.
"""
import re

import pytest

pytest.importorskip("PySide6.QtWidgets")

from PySide6.QtCore import QPoint, QRect                      # noqa: E402
from PySide6.QtGui import QFontMetricsF                        # noqa: E402
from PySide6.QtWidgets import (QAbstractSpinBox, QComboBox,    # noqa: E402
                               QDoubleSpinBox, QFormLayout, QProxyStyle,
                               QStyle, QStyleOptionComboBox,
                               QStyleOptionSpinBox, QWidget)

from guildmodel.gui.style import theme                         # noqa: E402

CC = QStyle.ComplexControl
SC = QStyle.SubControl


@pytest.fixture(scope="module")
def qt_app():
    import os

    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication

    return QApplication.instance() or QApplication([])


class _Fusion(QProxyStyle):
    """Fusion as it is: the base the two below are compared with. Named
    here, not taken from the application, so the comparison holds on a runner
    whose own style is not Fusion."""

    def __init__(self):
        super().__init__("Fusion")


class _Windows11(QProxyStyle):
    """Fusion, but a spin box's parts go where `QWindows11Style` puts them
    (qtbase 6.11, `subControlRect`, `CC_SpinBox`): two buttons side by side,
    each 6/5 as wide as it is tall."""

    def __init__(self):
        super().__init__("Fusion")

    def subControlRect(self, cc, opt, sc, widget=None):  # noqa: N802
        if cc != CC.CC_SpinBox or not isinstance(opt, QStyleOptionSpinBox):
            return super().subControlRect(cc, opt, sc, widget)
        fw = 2 if opt.frame else 0
        r = opt.rect
        bh = min(r.height() - 3 * fw, opt.fontMetrics.height() * 5 // 4)
        bw = bh * 6 // 5
        top_left = r.topLeft() + QPoint(fw, fw)
        if sc in (SC.SC_SpinBoxUp, SC.SC_SpinBoxDown):
            y = ((r.height() - 2 * fw) - bh) // 2
            out = QRect(top_left.x() + r.width() - 2 * fw - 2 * bw,
                        top_left.y() + y, bw, bh)
            if sc == SC.SC_SpinBoxDown:
                out.moveRight(out.right() + bw)
            return out
        if sc == SC.SC_SpinBoxEditField:
            return QRect(top_left, r.bottomRight() - QPoint(fw + 2 * bw, fw))
        return QRect(r)


class _Nonsense(QProxyStyle):
    """A platform style whose spin box is wrong in every part: buttons over
    the left half, an edit field of nothing."""

    def __init__(self):
        super().__init__("Fusion")

    def subControlRect(self, cc, opt, sc, widget=None):  # noqa: N802
        if cc != CC.CC_SpinBox:
            return super().subControlRect(cc, opt, sc, widget)
        half = opt.rect.width() // 2
        if sc in (SC.SC_SpinBoxUp, SC.SC_SpinBoxDown):
            return QRect(0, 0, half, opt.rect.height())
        if sc == SC.SC_SpinBoxEditField:
            return QRect(0, 0, 1, 1)
        return QRect(opt.rect)


_STYLES: dict[type, QStyle] = {}


def _style(kind: type) -> QStyle:
    """One instance of a platform style, kept for the whole run. A widget does
    not own the style it is given, and a style freed before its widget is a
    crash in the widget's destructor."""
    if kind not in _STYLES:
        from PySide6.QtWidgets import QApplication

        _STYLES[kind] = kind()
        _STYLES[kind].setParent(QApplication.instance())
    return _STYLES[kind]


def _under(sheet: str, base: QStyle | None):
    """A window in `sheet` over the platform style `base`: (window, a field)."""
    root = QWidget()
    root.setStyleSheet(sheet)
    form = QFormLayout(root)
    spin = QDoubleSpinBox()
    spin.setRange(0.0, 999.99)
    spin.setSuffix(" mm")
    spin.setValue(123.45)
    form.addRow("Field", spin)
    if base is not None:
        root.setStyle(base)             # propagates to the children
    root.resize(260, 60)
    root.show()
    from PySide6.QtWidgets import QApplication

    QApplication.processEvents()
    return root, spin


def _parts(spin):
    opt = QStyleOptionSpinBox()
    spin.initStyleOption(opt)
    style = spin.style()
    return (spin.lineEdit().geometry(),
            style.subControlRect(CC.CC_SpinBox, opt, SC.SC_SpinBoxUp, spin),
            style.subControlRect(CC.CC_SpinBox, opt, SC.SC_SpinBoxDown, spin))


def test_both_modes_draw_their_own_arrows():
    for dark in (False, True):
        qss = theme.stylesheet(dark)
        assert "QAbstractSpinBox::up-button" in qss
        assert "QAbstractSpinBox::down-button" in qss
        assert "QComboBox::down-arrow" in qss
        arrows = [u for u in re.findall(r'image: url\("([^"]+)"\)', qss)
                  if "chevron-" in u]
        mode = "dark" if dark else "light"
        assert {theme.Path(u).name for u in arrows} == {
            f"chevron-up-{mode}.svg", f"chevron-down-{mode}.svg",
            f"chevron-up-{mode}-off.svg", f"chevron-down-{mode}-off.svg"}
        assert all(theme.Path(u).is_file() for u in arrows)


def test_the_arrows_scale_with_the_ui():
    assert "width: 24px" in theme.stylesheet(False, 1.5)      # the 16 px button


@pytest.mark.parametrize("platform", [_Windows11, _Nonsense])
def test_the_platform_is_not_asked_where_the_arrows_go(qt_app, platform):
    """The same field, the same parts, whatever style lies underneath."""
    sheet = theme.stylesheet(False)
    keep_a, plain = _under(sheet, _style(_Fusion))  # a window dies with its name
    keep_b, other = _under(sheet, _style(platform))
    assert _parts(other) == _parts(plain)


@pytest.mark.parametrize("platform", [None, _Windows11, _Nonsense])
@pytest.mark.parametrize("dark", [False, True])
def test_no_number_lies_under_an_arrow(qt_app, platform, dark):
    keep, spin = _under(theme.stylesheet(dark),
                        _style(platform) if platform else None)
    edit, up, down = _parts(spin)
    assert not edit.intersects(up) and not edit.intersects(down)
    assert not up.intersects(down)                 # stacked, not overlapping
    assert up.left() == down.left() and up.width() == down.width()
    assert spin.rect().contains(up) and spin.rect().contains(down)
    assert edit.right() < up.left()
    # The border and the padding on the left, the padding before the arrows:
    # what Qt 6.11.3 dropped (the field began at 0 and ended on the buttons).
    assert edit.left() >= 4, edit
    assert up.left() - edit.right() - 1 >= 4, (edit, up)


def test_the_unstyled_buttons_were_the_fault(qt_app):
    """The sheet without its arrow rules, over Windows 11's geometry: the edit
    field runs under the up button. This is the fault, kept so the tests above
    are known to be able to see it."""
    app_sheet = qt_app.styleSheet()     # a window built earlier in the run
    qt_app.setStyleSheet("")            # leaves the whole sheet on the application
    try:
        keep, spin = _under(theme.QSS, _style(_Windows11))
        edit, up, _ = _parts(spin)
        assert edit.intersects(up)
        assert edit.right() - up.left() > up.width() // 2   # most of a button's width
    finally:
        qt_app.setStyleSheet(app_sheet)


def test_a_combo_box_keeps_its_text_clear_of_its_arrow(qt_app):
    root = QWidget()
    root.setStyleSheet(theme.stylesheet(False))
    combo = QComboBox(root)
    combo.addItems(["Castle relief", "Sculpted"])
    root.show()
    opt = QStyleOptionComboBox()
    combo.initStyleOption(opt)
    style = combo.style()
    text = style.subControlRect(CC.CC_ComboBox, opt, SC.SC_ComboBoxEditField, combo)
    arrow = style.subControlRect(CC.CC_ComboBox, opt, SC.SC_ComboBoxArrow, combo)
    assert arrow.width() == 18 and not text.intersects(arrow)
    assert combo.rect().contains(arrow)


# ------------------------------------------------- the slider's field width

def _texts(spin):
    out = [spin.textFromValue(v) + spin.suffix()
           for v in (spin.minimum(), spin.maximum())]
    if spin.specialValueText():
        out.append(spin.specialValueText())
    return out


def _holds_its_widest_text(spin) -> bool:
    fm = QFontMetricsF(spin.lineEdit().font())
    need = max(fm.horizontalAdvance(t) for t in _texts(spin))
    return spin.lineEdit().width() - 4 >= need       # QLineEdit's 2 px a side


@pytest.mark.parametrize("platform", [None, _Windows11, _Nonsense])
@pytest.mark.parametrize("scale", [0.923, 1.0, 1.333, 2.0])
def test_a_slider_field_holds_its_widest_text(qt_app, platform, scale):
    """Measured in the font the field is drawn in. At 1.333 this is the Mac of
    2.3.1: the sheet drew 17 px text, the width was counted in the 13 px
    application font, and "12.00 mm" needed 80 px of a field that gave 61."""
    from guildmodel.gui.widgets.param_slider import ParamSlider

    root = QWidget()
    root.setStyleSheet(theme.stylesheet(False, scale))
    form = QFormLayout(root)
    sliders = [ParamSlider(3.2, 0.5, 12.0, 0.1, 2, " mm"),
               ParamSlider(12.5, -45.0, 45.0, 0.5, 1, "°"),
               ParamSlider(0.0, 0.0, 9.99, 0.05, 2, " mm")]
    sliders[2].setSpecialValueText("(constant)")
    for i, s in enumerate(sliders):
        form.addRow(f"Row {i}", s)
    if platform:
        root.setStyle(_style(platform))
    root.resize(420, 200)
    root.show()
    qt_app.processEvents()
    for s in sliders:
        assert _holds_its_widest_text(s.spin), s.spin.text()
        edit, up, down = _parts(s.spin)
        assert not edit.intersects(up) and not edit.intersects(down)


def test_the_field_is_measured_again_when_the_sheet_changes(qt_app):
    """A reloaded stylesheet (dark mode, a new UI scale) can change the font."""
    from guildmodel.gui.widgets.param_slider import ParamSlider

    root = QWidget()
    root.setStyleSheet(theme.stylesheet(False, 1.0))
    form = QFormLayout(root)
    s = ParamSlider(3.2, 0.5, 12.0, 0.1, 2, " mm")
    form.addRow("Row", s)
    root.show()
    qt_app.processEvents()
    small = s.spin.width()
    root.setStyleSheet(theme.stylesheet(False, 1.5))
    qt_app.processEvents()
    assert s.spin.width() > small
    assert _holds_its_widest_text(s.spin)


def test_sliders_in_one_form_share_one_field_width(qt_app):
    """Each field alone is as wide as its own range, and a form's sliders then
    end at a different place on every row."""
    from guildmodel.gui.widgets.param_slider import ParamSlider

    root = QWidget()
    form = QFormLayout(root)
    wide = ParamSlider(170.0, -300.0, 300.0, step=1.0, decimals=2)
    narrow = ParamSlider(1.0, 0.0, 9.0, step=0.1, decimals=1, suffix="°")
    elsewhere = ParamSlider(1.0, 0.0, 9.0, step=0.1, decimals=1, suffix="°")
    assert narrow.natural_field_width() < wide.natural_field_width()
    form.addRow("Wide", wide)
    form.addRow("Narrow", narrow)
    assert narrow.spin.width() == wide.spin.width() == wide.natural_field_width()
    assert elsewhere.spin.width() == elsewhere.natural_field_width()

    late = ParamSlider(0.0, -9999.0, 9999.0, step=1.0, decimals=2)
    form.addRow("Late", late)                       # a wider one joins
    assert narrow.spin.width() == wide.spin.width() == late.natural_field_width()

    narrow.setSpecialValueText("(as wide as the whole form)")
    assert wide.spin.width() == narrow.natural_field_width()


def test_no_field_of_the_parameter_panel_meets_its_arrows(qt_app):
    """Every number field of the dock, over Windows 11's geometry."""
    from guildmodel.gui.widgets.params_panel import ParamsPanel

    panel = ParamsPanel()
    panel.setStyleSheet(theme.stylesheet(False))
    panel.setStyle(_style(_Windows11))
    panel.resize(480, 900)
    panel.show()
    seen = 0
    for tab in range(panel.count()):
        panel.setCurrentIndex(tab)
        qt_app.processEvents()
        for spin in panel.currentWidget().findChildren(QAbstractSpinBox):
            if not spin.isVisible():
                continue
            edit, up, down = _parts(spin)
            assert not edit.intersects(up) and not edit.intersects(down), (
                panel.tabText(tab), spin.objectName(), spin.text())
            seen += 1
    assert seen > 50
