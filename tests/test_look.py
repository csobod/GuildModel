"""What Qt would take from the platform, the program gives it instead
(2026-11-30, `gui/style/look`).

A stylesheet does not cover everything. The rest Qt drew with the platform's
style and colored from the platform's palette: Fusion and, on the maker's dark
desktop, a dark gray palette on Linux; the Windows 11 style and a pale palette
on Windows; the Mac style on a Mac. Scroll bars, disabled icons, a menu's check
marks and the selection in a text field came out differently on each, and so
did everything the style decides besides: a field's size, a form's layout,
where a spin box puts its arrows.

Fusion on every platform, with a palette built from the theme, makes the Linux
window the picture of the other two. These tests hold that with a "platform"
of another style and a garish palette. GuildDraw carries the same module and
the same tests.
"""
import pytest

pytest.importorskip("PySide6.QtWidgets")

from PySide6.QtCore import QEvent, QObject                       # noqa: E402
from PySide6.QtGui import QColor, QIcon, QPalette, QPixmap      # noqa: E402
from PySide6.QtWidgets import (QApplication, QCheckBox,          # noqa: E402
                               QComboBox, QDoubleSpinBox, QFormLayout,
                               QLineEdit, QMenu, QPushButton, QScrollArea,
                               QStyleFactory, QTreeWidget, QTreeWidgetItem,
                               QVBoxLayout, QWidget)

from guildmodel.gui.style import look, theme                     # noqa: E402


@pytest.fixture(scope="module")
def qt_app():
    import os

    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    return QApplication.instance() or QApplication([])


@pytest.fixture
def restored(qt_app):
    """The application's sheet and palette, put back after the test."""
    sheet, palette = qt_app.styleSheet(), QPalette(qt_app.palette())
    flash = qt_app.cursorFlashTime()
    qt_app.setCursorFlashTime(0)        # a text cursor caught mid-blink is not a difference
    yield qt_app
    qt_app.setPalette(palette)
    qt_app.setStyleSheet(sheet)
    qt_app.setCursorFlashTime(flash)


def _garish() -> QPalette:
    palette = QPalette(QColor("#ff00ff"), QColor("#00ff00"))
    for role, color in ((QPalette.ColorRole.Text, "#ff0000"),
                        (QPalette.ColorRole.WindowText, "#ff0000"),
                        (QPalette.ColorRole.Base, "#00ffff"),
                        (QPalette.ColorRole.Highlight, "#ffff00"),
                        (QPalette.ColorRole.HighlightedText, "#0000ff")):
        palette.setColor(role, QColor(color))
    return palette


def _apply(app, dark: bool) -> None:
    theme.apply_look(app, dark)


def _everything() -> list[QWidget]:
    """One of each thing a stylesheet leaves partly to Qt, and its menu."""
    window = QWidget()
    outer = QVBoxLayout(window)
    scroll = QScrollArea()                           # its scroll bar
    inner = QWidget()
    form = QFormLayout(inner)
    edit = QLineEdit("selected text")                # its selection
    spin = QDoubleSpinBox()
    combo = QComboBox()
    combo.addItems(["one", "two"])
    off = QPushButton("Disabled, with an icon")      # its disabled icon
    pix = QPixmap(16, 16)
    pix.fill(QColor("#1f1f1f"))
    off.setIcon(QIcon(pix))
    off.setEnabled(False)
    tree = QTreeWidget()                             # its branch arrows
    tree.setHeaderLabels(["Name"])
    QTreeWidgetItem(QTreeWidgetItem(tree, ["Folder"]), ["Child"])
    tree.expandAll()
    for label, w in (("Edit", edit), ("Spin", spin), ("Combo", combo),
                     ("Off", off), ("Check", QCheckBox("A check box")),
                     ("Tree", tree)):
        form.addRow(label, w)
    inner.setMinimumHeight(900)
    scroll.setWidget(inner)
    outer.addWidget(scroll)
    window.resize(360, 420)
    window.show()
    edit.selectAll()
    menu = QMenu(window)                             # its check marks
    checked = menu.addAction("Checked")
    checked.setCheckable(True)
    checked.setChecked(True)
    menu.addAction(QIcon(pix), "Disabled").setEnabled(False)
    menu.addMenu("A submenu").addAction("x")
    menu.ensurePolished()
    menu.adjustSize()
    QApplication.processEvents()
    return [window, menu]


@pytest.mark.parametrize("dark", [False, True])
def test_the_platforms_palette_and_style_do_not_show_through(restored, dark):
    """The same pictures over Qt's own palette and over a garish one."""
    app = restored
    pictures = []
    for palette in (QPalette(), _garish()):
        app.setPalette(palette)                      # what the platform hands over
        _apply(app, dark)
        widgets = _everything()
        pictures.append([w.grab().toImage() for w in widgets])
        for w in widgets:
            w.deleteLater()
    plain, garish = pictures
    assert all(a == b for a, b in zip(plain, garish, strict=True))


def test_the_palette_is_the_themes(restored):
    for dark in (False, True):
        _apply(restored, dark)
        colors = theme.look_colors(dark)
        palette = restored.palette()
        role, group = QPalette.ColorRole, QPalette.ColorGroup
        assert palette.color(role.Window).name() == colors["window"]
        assert palette.color(role.Base).name() == colors["base"]
        assert palette.color(role.Button).name() == colors["base"]
        for which in (role.Text, role.WindowText, role.ButtonText):
            assert palette.color(which).name() == colors["text"]
            assert palette.color(group.Disabled, which).name() == colors["disabled_text"]
        highlight, on_highlight = look.SELECTION[dark]
        assert palette.color(role.Highlight).name() == highlight
        assert palette.color(role.HighlightedText).name() == on_highlight


class _Restyles(QObject):
    """Counts the events by which Qt tells a widget its look was set again."""

    KINDS = (QEvent.Type.StyleChange, QEvent.Type.PaletteChange,
             QEvent.Type.ApplicationPaletteChange)

    def __init__(self):
        super().__init__()
        self.seen = []

    def eventFilter(self, _obj, ev):  # noqa: N802
        if ev.type() in self.KINDS:
            self.seen.append(ev.type())
        return False


@pytest.mark.parametrize("dark", [False, True])
def test_the_same_look_applied_again_restyles_nothing(restored, dark):
    """Preferences ▸ OK applies the look whatever was changed. Setting the
    palette and the sheet the application already has made Qt polish every
    widget once more, at every OK: each is set only when it differs
    (2026-12-05, as GuildDraw has it). The picture is the same either way,
    and a look that does differ is still applied."""
    app = restored
    _apply(app, dark)
    widgets = _everything()
    for w in widgets:
        w.grab()
    QApplication.processEvents()                     # laid out and settled first
    before = [w.grab().toImage() for w in widgets]
    watch = _Restyles()
    widgets[0].installEventFilter(watch)
    try:
        _apply(app, dark)                            # nothing has changed
        QApplication.processEvents()
        assert watch.seen == []
        assert [w.grab().toImage() for w in widgets] == before
        _apply(app, not dark)                        # the other mode: applied
        QApplication.processEvents()
        assert QEvent.Type.StyleChange in watch.seen
        assert app.palette().color(QPalette.ColorRole.Window).name() == \
            theme.look_colors(not dark)["window"]
        assert [w.grab().toImage() for w in widgets] != before
        # the platform's palette put back under the same sheet: set again
        watch.seen.clear()
        app.setPalette(_garish())
        _apply(app, not dark)
        QApplication.processEvents()
        assert app.palette().color(QPalette.ColorRole.Window).name() == \
            theme.look_colors(not dark)["window"]
    finally:
        for w in widgets:
            w.deleteLater()


def test_the_selection_is_the_wheel_cues_color():
    """One color for "this field is the one in hand"."""
    from guildmodel.gui import wheel_guard

    assert {k: v[0] for k, v in look.SELECTION.items()} == wheel_guard.CUE_COLORS


def test_the_selection_reads_on_its_ground():
    def lum(hex_):
        def ch(v):
            v = int(v, 16) / 255
            return v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4
        r, g, b = (ch(hex_[i:i + 2]) for i in (1, 3, 5))
        return 0.2126 * r + 0.7152 * g + 0.0722 * b

    for ground, text in look.SELECTION.values():
        hi, lo = sorted((lum(ground), lum(text)), reverse=True)
        assert (hi + 0.05) / (lo + 0.05) > 4.5


class _App:
    """Enough of an application to see what `use_fusion` asks of one."""

    def __init__(self):
        self.styles, self.props = [], {}

    def property(self, name):
        return self.props.get(name)

    def setProperty(self, name, value):  # noqa: N802
        self.props[name] = value

    def setStyle(self, style):  # noqa: N802
        self.styles.append(style)


def test_fusion_is_set_once_and_an_override_is_left_alone(qt_app, monkeypatch):
    monkeypatch.delenv("QT_STYLE_OVERRIDE", raising=False)
    app = _App()
    assert look.use_fusion(app) and look.use_fusion(app)
    assert len(app.styles) == 1
    assert app.styles[0].objectName().lower() == "fusion"
    assert "Fusion" in QStyleFactory.keys()

    monkeypatch.setenv("QT_STYLE_OVERRIDE", "windows")
    other = _App()
    assert not look.use_fusion(other) and not other.styles


@pytest.mark.gui
def test_the_main_window_runs_on_fusion_with_the_themes_palette(qt_app):
    from guildmodel.gui.app import MainWindow

    win = MainWindow()
    assert qt_app.property("_guild_look_style")
    colors = theme.look_colors(bool(win._dark_mode))
    assert qt_app.palette().color(QPalette.ColorRole.Window).name() == colors["window"]
    win._apply_dark_mode(True)
    assert qt_app.palette().color(QPalette.ColorRole.Window).name() == \
        theme.look_colors(True)["window"]
    win._apply_dark_mode(False)
