"""Telling the maker a newer version may be out, without ever connecting.

The programs promise a practice's IT that they make no network connection of
any kind, and the networking modules are left out of the bundle so that the
promise can be checked. A program that asks a server "what is the newest
version?" cannot keep it. So this one does not ask. It knows two things about
itself, its version and the day that version was released, and it does two
things with them:

  * **Help ▸ Check for a Newer Version…** asks the operating system to open
    the download page in the maker's own browser. The address is fixed here,
    `SOFTWARE_URL`, and nothing read from anywhere can change it. The browser
    makes the connection, under whatever filtering the practice already has.
    What this copy is goes after a `#` (`page_url`): a fragment is kept by the
    browser for the page's own script and is never sent to the server, so the
    page can say "you have 2.3.1; 2.3.2 is current" and the server still
    learns nothing but an ordinary visit.
  * **A reminder by age.** Once a copy is `REMIND_AFTER_DAYS` old, a single
    line at the foot of the window says how old it is and where newer versions
    are published, with *Open the page*, *Later* (`SNOOZE_DAYS`) and *Don't
    remind me*. It claims nothing it cannot know: it says the copy's age, not
    that a newer one exists. The preference is in *Preferences ▸ General ▸
    Prompts*, with the other offers.

No socket, no request, no download, nothing sent, nothing to fail behind a
firewall, and nothing to keep current on a server. The cost is that the
reminder goes by the calendar: it may speak when nothing newer is out.

GuildDraw and GuildModel carry this module with the same code; keep the two
in step. `tests/test_update_notice.py` holds, besides the behavior, that no
module of the program imports anything that could connect.
"""
from __future__ import annotations

import datetime as _dt
import re

from PySide6.QtCore import QObject, Qt, QTimer, QUrl
from PySide6.QtGui import QAction, QDesktopServices
from PySide6.QtWidgets import (QLabel, QMainWindow, QPushButton, QSizePolicy,
                               QToolBar)

#: Where newer versions are published. Fixed; never read from anywhere.
SOFTWARE_URL = "https://guild.vision/software"
#: The same, as the maker reads it.
SOFTWARE_PAGE = "guild.vision/software"

#: A copy this many days old says so; *Later* puts it off this many more.
REMIND_AFTER_DAYS = 45
SNOOZE_DAYS = 30

#: The preference the reminder is kept under (a Prompts check box), and the
#: one *Later* writes: {"version": "2.3.1", "until": "2027-02-14"}.
PREF_ENABLED = "prompt_newer_version"
PREF_SNOOZE = "newer_version_snooze"

_MONTHS = ("January", "February", "March", "April", "May", "June", "July",
           "August", "September", "October", "November", "December")
_SAFE = re.compile(r"[^0-9A-Za-z.+-]")


def page_url(slug: str, version: str) -> str:
    """The download page, with what this copy is after the `#`."""
    return (f"{SOFTWARE_URL}#app={_SAFE.sub('', slug.lower())}"
            f"&version={_SAFE.sub('', version)}")


def parse_date(text) -> _dt.date | None:
    """An ISO date, or None for anything else a file may hold."""
    try:
        return _dt.date.fromisoformat(str(text))
    except (TypeError, ValueError):
        return None


def long_date(day: _dt.date) -> str:
    """1 December 2026, in English whatever the desktop's locale."""
    return f"{day.day} {_MONTHS[day.month - 1]} {day.year}"


def due(prefs: dict, version: str, release_date: str, today: _dt.date) -> bool:
    """True when this copy should say how old it is."""
    if not prefs.get(PREF_ENABLED, True):
        return False
    released = parse_date(release_date)
    if released is None or (today - released).days < REMIND_AFTER_DAYS:
        return False
    snooze = prefs.get(PREF_SNOOZE)
    if isinstance(snooze, dict) and snooze.get("version") == version:
        until = parse_date(snooze.get("until"))
        if until is not None and today < until:
            return False
    return True


def message(title: str, version: str, release_date: str) -> str:
    released = parse_date(release_date)
    when = f" is from {long_date(released)}" if released else " may not be the newest"
    return (f"This copy of {title} {version}{when}. "
            f"Newer versions are published at {SOFTWARE_PAGE}.")


class NewerVersionNotice(QObject):
    """The Help action and the reminder line of one main window.

    `prefs` returns the window's preferences dictionary (asked for each time,
    since a window may replace it) and `save` writes it; the reminder changes
    nothing else.
    """

    def __init__(self, window: QMainWindow, title: str, version: str,
                 release_date: str, prefs, save) -> None:
        super().__init__(window)
        self._window = window
        self._title = title
        self._version = version
        self._release_date = release_date
        self._prefs = prefs
        self._save = save
        self._bar: QToolBar | None = None
        self.today = _dt.date.today          # a test sets the day

    # ------------------------------------------------------------- the page

    def url(self) -> str:
        return page_url(self._title, self._version)

    def open_page(self) -> None:
        """Hand the address to the operating system, for the maker's browser."""
        QDesktopServices.openUrl(QUrl(self.url()))

    def add_help_action(self, menu) -> QAction:
        action = QAction("Check for a &Newer Version…", self._window)
        action.setToolTip(
            f"Opens {SOFTWARE_PAGE} in your browser. {self._title} itself "
            "never connects to the internet.")
        action.setStatusTip(action.toolTip())
        action.triggered.connect(lambda _checked=False: self.open_page())
        menu.addAction(action)
        return action

    # --------------------------------------------------------- the reminder

    def start(self, delay_ms: int = 1500) -> None:
        """Look once, a moment after the window is up. The program's entry
        point calls this; a window built any other way never reminds."""
        QTimer.singleShot(delay_ms, self.offer)

    def bar(self) -> QToolBar | None:
        return self._bar

    def offer(self) -> bool:
        """Show the line if it is due and not already there. True if shown."""
        if self._bar is not None:
            return True
        if not due(self._prefs(), self._version, self._release_date, self.today()):
            return False
        bar = QToolBar("Newer version", self._window)
        bar.setObjectName("newerVersionBar")
        bar.setMovable(False)
        bar.setFloatable(False)
        bar.toggleViewAction().setVisible(False)     # not one to switch off by menu
        label = QLabel(message(self._title, self._version, self._release_date))
        label.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        bar.addWidget(label)
        for text, slot in ((f"Open {SOFTWARE_PAGE}", self._on_open),
                           ("Later", self._on_later),
                           ("Don't remind me", self._on_never)):
            button = QPushButton(text)
            button.clicked.connect(slot)
            bar.addWidget(button)
        self._window.addToolBar(Qt.ToolBarArea.BottomToolBarArea, bar)
        self._bar = bar
        return True

    def dismiss(self) -> None:
        bar, self._bar = self._bar, None
        if bar is not None:
            self._window.removeToolBar(bar)
            bar.deleteLater()

    def _on_open(self) -> None:
        self.open_page()
        self._on_later()                     # looked; do not ask again tomorrow

    def _on_later(self) -> None:
        until = self.today() + _dt.timedelta(days=SNOOZE_DAYS)
        self._prefs()[PREF_SNOOZE] = {"version": self._version,
                                      "until": until.isoformat()}
        self._save()
        self.dismiss()

    def _on_never(self) -> None:
        self._prefs()[PREF_ENABLED] = False
        self._save()
        self.dismiss()
