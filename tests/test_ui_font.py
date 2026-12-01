"""The interface is drawn in one typeface, shipped with the program
(2026-12-01, `gui/style/ui_font`).

The stylesheet named faces each computer might have, and each drew the first
it found: Segoe UI on Windows, Helvetica Neue on a Mac, Noto Sans on the
maker's Linux, to which every layout had been fitted. The program now carries
Noto Sans, and DejaVu Sans for the symbols Noto Sans lacks, and names them
first; Preferences ▸ Appearance ▸ Typeface gives the interface back to the
computer's own. GuildDraw carries the same module and the same tests.
"""
import sys

import pytest

pytest.importorskip("PySide6.QtWidgets")

from PySide6.QtGui import (QFont, QFontDatabase, QFontInfo,     # noqa: E402
                           QFontMetricsF, QPalette, QTextLayout)
from PySide6.QtWidgets import QApplication, QLabel              # noqa: E402

from guildmodel.gui.style import theme, ui_font                 # noqa: E402

FONTS = theme._FONTS


@pytest.fixture(scope="module")
def qt_app():
    import os

    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    return QApplication.instance() or QApplication([])


@pytest.fixture
def restored(qt_app):
    """The application's sheet and palette and the theme's choice of face,
    put back after the test."""
    sheet, palette = qt_app.styleSheet(), QPalette(qt_app.palette())
    bundled = theme.ui_font_bundled()
    yield qt_app
    theme.set_ui_font(bundled)
    qt_app.setPalette(palette)
    qt_app.setStyleSheet(sheet)


def _apply(app) -> None:
    theme.apply_look(app, False)


def _sheet() -> str:
    return theme.stylesheet(False)


def _drawn_in(text: str, families: list[str]) -> set[str]:
    """The faces Qt actually draws `text` in, asked for in `families`."""
    font = QFont()
    font.setFamilies(families)
    font.setPixelSize(13)
    layout = QTextLayout(text, font)
    layout.beginLayout()
    layout.createLine()
    layout.endLayout()
    return {run.rawFont().familyName() for run in layout.glyphRuns()}


def test_the_files_ship_with_their_licenses():
    for name in ui_font.FILES:
        assert (FONTS / name).is_file(), name
    assert "SIL OPEN FONT LICENSE Version 1.1" in (FONTS / "OFL-NotoSans.txt").read_text(encoding="utf-8")
    assert "Bitstream" in (FONTS / "LICENSE-DejaVuSans.txt").read_text(encoding="utf-8", errors="replace")
    assert (FONTS / "README.txt").is_file()


def test_the_interface_is_drawn_in_the_shipped_face(restored):
    """On a computer that has no Noto Sans of its own, too: this is the test
    that says the files load there."""
    theme.set_ui_font(True)
    _apply(restored)
    assert ui_font.load(FONTS)
    assert {ui_font.FAMILY, ui_font.SYMBOLS} <= set(QFontDatabase.families())
    label = QLabel("12.50 mm")
    label.ensurePolished()
    assert QFontInfo(label.font()).family() == ui_font.FAMILY
    assert label.font().families()[:2] == [ui_font.FAMILY, ui_font.SYMBOLS]


def test_a_value_does_not_shift_as_its_digits_change(restored):
    """Why this face: every digit is one width, so a number being turned by
    the wheel or a slider keeps its place. Inter's are not, without an
    OpenType feature a stylesheet cannot ask for."""
    theme.set_ui_font(True)
    _apply(restored)
    font = QFont()
    font.setFamilies([ui_font.FAMILY])
    for px in (11, 12, 13, 17):
        font.setPixelSize(px)
        metrics = QFontMetricsF(font)
        widths = {round(metrics.horizontalAdvance(d), 3) for d in "0123456789"}
        assert len(widths) == 1, (px, widths)


def test_the_symbols_the_text_face_lacks_come_from_the_second(restored):
    """Noto Sans has none of these; on the maker's Linux they were DejaVu
    Sans's, and now they are everywhere. Held where it has been watched; on
    the other platforms the order is Qt's to keep."""
    theme.set_ui_font(True)
    _apply(restored)
    stack = [ui_font.FAMILY, ui_font.SYMBOLS]
    assert _drawn_in("Preferences", stack) == {ui_font.FAMILY}
    drawn = _drawn_in("▸⚠□✓▶→←≥≤≈✕▲▼", stack)
    if sys.platform.startswith("linux"):
        assert drawn == {ui_font.SYMBOLS}


def test_the_sheet_names_the_shipped_face_first_unless_told_not_to(restored):
    theme.set_ui_font(True)
    families = [part.split(";")[0].strip() for part in _sheet().split("font-family:")[1:]]
    assert families and families[0] == ui_font.BUNDLED_STACK
    assert ui_font.BUNDLED_STACK.startswith(f'"{ui_font.FAMILY}", "{ui_font.SYMBOLS}", ')
    assert ui_font.BUNDLED_STACK.endswith(ui_font.SYSTEM_STACK)   # the fallback, if the files are gone

    theme.set_ui_font(False)
    families = [part.split(";")[0].strip() for part in _sheet().split("font-family:")[1:]]
    assert families[0] == ui_font.SYSTEM_STACK
    assert ui_font.FAMILY not in _sheet()


def test_a_damaged_preference_is_the_shipped_choice():
    assert ui_font.wants_bundled(ui_font.BUNDLED)
    assert not ui_font.wants_bundled(ui_font.SYSTEM)
    for junk in (None, "", 7, "Comic Sans"):
        assert ui_font.wants_bundled(junk)


def test_missing_files_leave_the_sheet_to_its_fallbacks(tmp_path, qt_app):
    assert ui_font.load(tmp_path) is False            # and nothing raises


@pytest.mark.gui
def test_the_typeface_is_a_preference(restored):
    """Preferences ▸ Appearance ▸ Typeface, shipped on the program's own."""
    from guildmodel.gui import prefs as prefs_mod
    from guildmodel.gui.app import MainWindow, PrefsDialog

    assert prefs_mod.DEFAULTS[ui_font.PREF_KEY] == ui_font.BUNDLED
    win = MainWindow()
    assert theme.ui_font_bundled()
    assert ui_font.FAMILY in restored.styleSheet()

    dlg = PrefsDialog(dict(win._prefs), win)
    assert dlg._font_combo.currentData() == ui_font.BUNDLED
    dlg._font_combo.setCurrentIndex(1)
    assert dlg.to_prefs()[ui_font.PREF_KEY] == ui_font.SYSTEM
    dlg.deleteLater()

    saved = prefs_mod.load()
    saved[ui_font.PREF_KEY] = ui_font.SYSTEM
    prefs_mod.save(saved)
    other = MainWindow()                              # a maker who chose their own
    assert not theme.ui_font_bundled()
    assert ui_font.FAMILY not in restored.styleSheet()
    saved[ui_font.PREF_KEY] = ui_font.BUNDLED
    prefs_mod.save(saved)
    del win, other
