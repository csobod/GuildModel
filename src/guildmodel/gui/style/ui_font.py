"""The typeface the interface is drawn in: one, shipped with the program.

The stylesheet named a list of faces, Inter, Segoe UI, Helvetica Neue, Arial,
and each computer drew the first one it had: Segoe UI on Windows, Helvetica
Neue on a Mac, and on the maker's Linux, which has none of them, Noto Sans.
Three faces, three sets of widths and line heights, and the layouts had been
fitted to only one of them.

So the program carries that one. **Noto Sans**, because it is the face every
layout was fitted to, and because it measures well for an interface of
numbers: its digits are all one width, so a value does not shift sideways as
the wheel or a slider turns it (Inter's and Atkinson Hyperlegible's are not,
without an OpenType feature a Qt stylesheet cannot ask for); it is hinted for
a low-resolution Windows screen; and it covers Latin, Greek and Cyrillic.
What it lacks is symbols: of those the labels use, it has none of ▸ ⚠ □ ✓ ▶
→ ← ≥ ≤ ≈ ✕ ▲ ▼. On the maker's Linux they are drawn from **DejaVu Sans**,
which has them all, so that face is carried too and named second, and Qt
takes a missing glyph from the next face named before it asks the platform.

Four files of the first (Regular, Medium, Bold, Italic: the weights the
sheets ask for; 600 is drawn in Medium) and one of the second, unmodified,
beside their licenses in `resources/fonts`.

*Preferences ▸ Appearance ▸ Typeface* gives the interface back to the
computer's own faces, for a screen on which this one does not read well. If
the files cannot be loaded the sheet falls through to the same list by
itself, so nothing depends on them.

GuildDraw and GuildModel carry this module with the same code; keep the two
in step. Qt is imported only where it is needed, so a theme module that is
otherwise plain can use the names.
"""
from __future__ import annotations

from pathlib import Path

#: The text face, and the face its missing symbols are taken from.
FAMILY = "Noto Sans"
SYMBOLS = "DejaVu Sans"

FILES = ("NotoSans-Regular.ttf", "NotoSans-Medium.ttf", "NotoSans-Bold.ttf",
         "NotoSans-Italic.ttf", "DejaVuSans.ttf")

#: What the stylesheets named until 2.3.x: the computer's own faces.
SYSTEM_STACK = '"Inter", "Segoe UI", "Helvetica Neue", Arial, sans-serif'
#: The shipped faces first, then the same list, which is what a computer
#: falls back on if the files are missing.
BUNDLED_STACK = f'"{FAMILY}", "{SYMBOLS}", {SYSTEM_STACK}'

#: The preference both programs keep the choice under, and its two values.
PREF_KEY = "ui_font"
BUNDLED, SYSTEM = "bundled", "system"

_loaded: dict[str, bool] = {}


def wants_bundled(pref) -> bool:
    """True unless the preference asks for the computer's own faces; anything
    a damaged preferences file may hold is the shipped choice."""
    return pref != SYSTEM


def stack(bundled: bool) -> str:
    """The `font-family` value for the stylesheet."""
    return BUNDLED_STACK if bundled else SYSTEM_STACK


def load(directory) -> bool:
    """Give Qt the shipped faces, once for each directory. True when the text
    face is there to be used; False leaves the sheet to its fallbacks."""
    key = str(directory)
    if key not in _loaded:
        from PySide6.QtGui import QFontDatabase

        ok = True
        for name in FILES:
            path = Path(directory) / name
            if not path.is_file() or QFontDatabase.addApplicationFont(str(path)) < 0:
                ok = False
        _loaded[key] = ok and FAMILY in QFontDatabase.families()
    return _loaded[key]
