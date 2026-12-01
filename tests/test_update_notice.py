"""A newer version, told without the program ever connecting
(2026-12-01, `gui/update_notice`).

The programs promise a practice's IT that they make no network connection, so
this one asks no server what the newest version is. It knows its own version
and the day it was released: a Help entry opens the download page in the
maker's browser, and a copy that has grown old says so at the foot of the
window. These tests hold the behavior, and they hold the promise: nothing in
the program imports a module that could connect. GuildDraw carries the same
module and the same tests.
"""
import datetime as dt
import re
from pathlib import Path

import pytest

pytest.importorskip("PySide6.QtWidgets")

from PySide6.QtCore import Qt                                    # noqa: E402
from PySide6.QtWidgets import QApplication, QPushButton, QToolBar  # noqa: E402

import guildmodel                                                # noqa: E402
from guildmodel.gui import update_notice as un                   # noqa: E402

PACKAGE = Path(guildmodel.__file__).parent
TITLE, SLUG = "GuildModel", "guildmodel"
RELEASED = dt.date(2026, 12, 1)


@pytest.fixture(scope="module")
def qt_app():
    import os

    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    return QApplication.instance() or QApplication([])


# ------------------------------------------------------------- the promise

_CONNECTS = re.compile(
    r"^\s*(?:import|from)\s+(socket|ssl|urllib\.request|urllib3|http\.client|"
    r"http\.server|requests|httpx|aiohttp|ftplib|smtplib|poplib|imaplib|"
    r"telnetlib|xmlrpc|webbrowser|PySide6\.QtNetwork\w*|PySide6\.QtWebSockets|"
    r"PySide6\.QtWebEngine\w*)\b", re.MULTILINE)


def test_nothing_in_the_program_can_connect():
    """No module imports anything that opens a connection. The newer-version
    notice is the reason to check: it is the feature that would tempt one."""
    found = []
    for path in sorted(PACKAGE.rglob("*.py")):
        for match in _CONNECTS.finditer(path.read_text(encoding="utf-8")):
            found.append(f"{path.relative_to(PACKAGE)}: {match.group(0).strip()}")
    assert not found, found


def test_the_release_date_is_a_day_that_has_come():
    released = un.parse_date(guildmodel.__release_date__)
    assert released is not None and released <= dt.date.today()


# ---------------------------------------------------------------- the page

def test_the_page_is_fixed_and_this_copy_goes_after_the_hash():
    """A fragment stays in the browser: the server is sent an ordinary visit,
    and the page's own script can still say which version is current."""
    url = un.page_url(TITLE, "2.3.2")
    assert url == f"https://guild.vision/software#app={SLUG}&version=2.3.2"
    assert url.split("#")[0] == un.SOFTWARE_URL
    assert "?" not in url                              # nothing in the request
    # whatever a version string might hold, the address stays the address
    odd = un.page_url(TITLE, "2.3.2 &x=<y>//evil.example")
    assert odd.startswith(f"{un.SOFTWARE_URL}#app={SLUG}&version=2.3.2")
    assert not set(odd.split("version=")[1]) & set(" &=<>/?#")


# ------------------------------------------------------------ the reminder

def test_a_copy_says_its_age_at_forty_five_days_and_not_before():
    prefs = {}
    day = lambda n: RELEASED + dt.timedelta(days=n)     # noqa: E731
    assert not un.due(prefs, "2.3.2", RELEASED.isoformat(), day(0))
    assert not un.due(prefs, "2.3.2", RELEASED.isoformat(), day(un.REMIND_AFTER_DAYS - 1))
    assert un.due(prefs, "2.3.2", RELEASED.isoformat(), day(un.REMIND_AFTER_DAYS))
    assert un.due(prefs, "2.3.2", RELEASED.isoformat(), day(400))
    assert not un.due(prefs, "2.3.2", RELEASED.isoformat(), day(-3))    # a clock set back


def test_the_reminder_can_be_turned_off_and_put_off():
    late = RELEASED + dt.timedelta(days=60)
    assert not un.due({un.PREF_ENABLED: False}, "2.3.2", RELEASED.isoformat(), late)
    snoozed = {un.PREF_SNOOZE: {"version": "2.3.2",
                                "until": (late + dt.timedelta(days=30)).isoformat()}}
    assert not un.due(snoozed, "2.3.2", RELEASED.isoformat(), late)
    assert not un.due(snoozed, "2.3.2", RELEASED.isoformat(), late + dt.timedelta(days=29))
    assert un.due(snoozed, "2.3.2", RELEASED.isoformat(), late + dt.timedelta(days=30))
    assert un.due(snoozed, "2.3.3", RELEASED.isoformat(), late)       # another version's
    for junk in ("soon", 7, [], {"version": "2.3.2", "until": "never"}):
        assert un.due({un.PREF_SNOOZE: junk}, "2.3.2", RELEASED.isoformat(), late)


def test_a_release_date_that_cannot_be_read_reminds_of_nothing():
    for junk in ("", None, "December", 7, []):
        assert not un.due({}, "2.3.2", junk, dt.date(2030, 1, 1))


def test_the_line_says_the_copys_age_and_claims_no_more():
    text = un.message(TITLE, "2.3.2", "2026-12-01")
    assert text == (f"This copy of {TITLE} 2.3.2 is from 1 December 2026. "
                    "Newer versions are published at guild.vision/software.")
    assert "available" not in text and "update" not in text.lower()


# -------------------------------------------------------------- the window

@pytest.mark.gui
def test_the_window_has_the_help_entry_the_line_and_the_preference(qt_app, monkeypatch):
    from guildmodel.gui import prefs as prefs_mod
    from guildmodel.gui.app import MainWindow, PrefsDialog

    opened = []
    monkeypatch.setattr(un.QDesktopServices, "openUrl",
                        lambda url: opened.append(url.toString()) or True)
    win = MainWindow()
    notice = win._newer_version
    here = un.page_url(TITLE, guildmodel.__version__)

    # Help ▸ Check for a Newer Version…: the fixed page, in the browser
    assert win._act_newer_version.text() == "Check for a &Newer Version…"
    win._act_newer_version.trigger()
    assert opened == [here]

    # the line: not on a new copy, there on an old one
    released = un.parse_date(guildmodel.__release_date__)
    now = [released + dt.timedelta(days=10)]
    notice.today = lambda: now[0]
    assert not notice.offer() and notice.bar() is None
    now[0] = released + dt.timedelta(days=un.REMIND_AFTER_DAYS)
    assert notice.offer()
    bar = notice.bar()
    assert isinstance(bar, QToolBar)
    assert win.toolBarArea(bar) == Qt.ToolBarArea.BottomToolBarArea
    buttons = {b.text(): b for b in bar.findChildren(QPushButton)}
    assert set(buttons) == {"Open guild.vision/software", "Later", "Don't remind me"}
    assert notice.offer() and notice.bar() is bar        # one line, not two

    # Later: put off for this version, and saved
    buttons["Later"].click()
    assert notice.bar() is None and not notice.offer()
    until = (now[0] + dt.timedelta(days=un.SNOOZE_DAYS)).isoformat()
    assert prefs_mod.load()[un.PREF_SNOOZE] == {
        "version": guildmodel.__version__, "until": until}
    now[0] += dt.timedelta(days=un.SNOOZE_DAYS)
    assert notice.offer()

    # Open: the page, and put off as Later does
    {b.text(): b for b in notice.bar().findChildren(QPushButton)}[
        "Open guild.vision/software"].click()
    assert opened == [here, here] and notice.bar() is None
    now[0] += dt.timedelta(days=un.SNOOZE_DAYS)
    assert notice.offer()

    # Don't remind me: the preference, off, and back on in Preferences ▸ Prompts
    {b.text(): b for b in notice.bar().findChildren(QPushButton)}[
        "Don't remind me"].click()
    assert notice.bar() is None and not notice.offer()
    assert prefs_mod.load()[un.PREF_ENABLED] is False
    dlg = PrefsDialog(dict(win._prefs), win)
    box = dlg._prompt_checks[un.PREF_ENABLED]
    assert not box.isChecked()
    box.setChecked(True)
    assert dlg.to_prefs()[un.PREF_ENABLED] is True
    dlg.deleteLater()
    assert prefs_mod.DEFAULTS[un.PREF_ENABLED] is True
