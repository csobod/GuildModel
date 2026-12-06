"""The parts of the look that Qt would otherwise take from the platform.

A stylesheet does not cover everything. What it leaves alone Qt draws with the
platform's *style* and colors with the platform's *palette*, and both differ by
desktop:

  * **The style.** Linux runs Fusion (the Qt that PySide ships cannot load a
    desktop's own style). Windows ran its Windows 11 or Vista style and macOS
    its Mac style, and those decide far more than how a scroll bar looks: the
    size a field asks for, where a spin box puts its arrows (the fault of
    2026-11-30, which put Windows 11's side by side over the number), a
    form's label alignment and whether its fields stretch (the Mac style says
    right-aligned and no), a layout's margins and spacing, which controls take
    focus from a click, and which of two code paths the stylesheet itself
    takes, since Qt treats the Vista and Mac styles as unable to draw a
    colored field. Fusion on every platform makes all of that the same, and
    makes the Linux window the picture of the Windows and the Mac one.
  * **The palette.** Scroll bars, disabled icons, a menu's check marks and the
    selection in a text field are colored from the platform's palette: dark
    gray on a dark desktop, pale on a light one, the desktop's accent for the
    selection, whatever the program's own theme. A palette built from the
    theme makes them follow the theme and nothing else.

Neither reaches what the desktop itself draws, and none of it should: the
window's title bar, the Mac's menu bar, the file dialogs, the order of OK and
Cancel. The typeface is not here either; see the stylesheet's `font-family`.

GuildDraw and GuildModel carry this module with the same code
(`framedraft/look.py`, `guildmodel/gui/style/look.py`); keep the two in step.
`QT_STYLE_OVERRIDE` in the environment leaves the style to whoever set it.
"""
from __future__ import annotations

import os

from PySide6.QtGui import QColor, QPalette
from PySide6.QtWidgets import QApplication, QStyleFactory

#: The selection in a text field, and its text, on a light chrome and on a dark
#: one. The wheel guard's cue is the same pair (`wheel_guard.CUE_COLORS`), so
#: "this field is the one in hand" is one color.
SELECTION = {False: ("#0b76ac", "#ffffff"), True: ("#43c5e8", "#1a1a1a")}

_STYLED = "_guild_look_style"


def use_fusion(app: QApplication) -> bool:
    """Make Fusion the application's base style, once. True if it is."""
    if os.environ.get("QT_STYLE_OVERRIDE"):
        return False
    if app.property(_STYLED):
        return True
    style = QStyleFactory.create("Fusion")
    if style is None:                        # a Qt built without it
        return False
    app.setStyle(style)
    app.setProperty(_STYLED, True)
    return True


def build_palette(window: str, base: str, text: str, disabled_text: str,
                  placeholder: str) -> QPalette:
    """A palette from five of the theme's colors: the chrome, a field's
    ground, the ink, the ink of a disabled control and of a placeholder.

    Qt works the bevel shades (light, mid, dark, shadow) out of the first two,
    which is what Fusion paints a scroll bar and a disabled icon from.
    """
    dark = QColor(window).lightness() < 128
    highlight, on_highlight = SELECTION[dark]
    role, group = QPalette.ColorRole, QPalette.ColorGroup
    palette = QPalette(QColor(base), QColor(window))      # button, window
    for which, color in (
            (role.Window, window), (role.WindowText, text),
            (role.Base, base), (role.AlternateBase, base), (role.Text, text),
            (role.Button, base), (role.ButtonText, text),
            (role.ToolTipBase, base), (role.ToolTipText, text),
            (role.PlaceholderText, placeholder),
            (role.Highlight, highlight), (role.HighlightedText, on_highlight),
            (role.Link, highlight), (role.LinkVisited, highlight),
            (role.BrightText, on_highlight)):
        palette.setColor(which, QColor(color))            # every group
    for which in (role.WindowText, role.Text, role.ButtonText,
                  role.HighlightedText):
        palette.setColor(group.Disabled, which, QColor(disabled_text))
    palette.setColor(group.Disabled, role.Highlight, QColor(window))
    return palette


def apply(app: QApplication, colors: dict, stylesheet: str) -> None:
    """Style, palette, stylesheet, in that order. `colors` is the theme's
    answer for the mode in use: the keyword arguments of `build_palette`.

    The palette and the sheet are set only when they differ from the ones the
    application has. Qt does not look: given the same sheet again it polishes
    every widget again, and the Preferences apply the look at every OK,
    whatever was changed. The sheet names only files that ship with the
    program, so the same text is the same look."""
    use_fusion(app)
    palette = build_palette(**colors)
    if app.palette() != palette:
        app.setPalette(palette)
    if app.styleSheet() != stylesheet:
        app.setStyleSheet(stylesheet)
