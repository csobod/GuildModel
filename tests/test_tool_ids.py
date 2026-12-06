"""A tool's Id can be changed (2.3.2).

The Id is what every tool list on the Cut tab shows and what a project
stores; the Name was the only editable field in Preferences ▸ Tools, so a tool
added there was `new_tool` in every list for good. Now: a tool added in a
sitting takes its Id from its Name as typed; a custom tool's Id can be typed;
a shipped tool keeps its own; an Id in use is refused; the tool remembers the
Ids it went by, so the open project follows a rename at once and a project
saved under the old Id follows it when opened.
"""
import pytest

from guildmodel.core.cam.tooling import ToolSpec, rename_tools, slug_tool_id
from guildmodel.core.project.schema import (CastleCamParams, ComponentKind, InlayFeature,
                                            ProjectSchema, TempleParams, ToolFeeds)
from guildmodel.gui import tool_store


@pytest.fixture
def library(tmp_path, monkeypatch):
    monkeypatch.setattr(tool_store, "_USER", tmp_path / "tools.yaml")
    monkeypatch.setattr(tool_store, "_cache", None)
    return tool_store


def _dialog(monkeypatch, tmp_path):
    pytest.importorskip("PySide6.QtWidgets")
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    from PySide6.QtWidgets import QApplication
    QApplication.instance() or QApplication([])
    from guildmodel.gui.app import PrefsDialog
    prefs = {"dark_mode": False, "show_log_on_start": False,
             "preview_resolution_mm": 0.3, "export_resolution_mm": 0.15,
             "last_output_dir": ""}
    return PrefsDialog(prefs, None)


def _select(dlg, name):
    from PySide6.QtCore import Qt
    for i in range(dlg._tool_list.count()):
        if dlg._tool_list.item(i).data(Qt.ItemDataRole.UserRole) == name:
            dlg._tool_list.setCurrentRow(i)
            return
    raise AssertionError(f"{name} is not in the list")


def _type_name(dlg, text):
    dlg._tw_display.setText(text)
    dlg._tw_display.textEdited.emit(text)


def _type_id(dlg, text):
    dlg._tw_name.setText(text)
    dlg._tw_name.editingFinished.emit()


# ------------------------------------------------------------------ the pieces

def test_an_id_is_lower_case_digits_and_underscores():
    assert slug_tool_id("Flat 2 mm") == "flat_2_mm"
    assert slug_tool_id("  Ball-nose, 1.5!  ") == "ball_nose_1_5"
    assert slug_tool_id("flat_3175") == "flat_3175"
    assert slug_tool_id("—") == "" and slug_tool_id(None) == ""


def test_a_rename_reaches_every_place_a_project_names_a_tool():
    proj = ProjectSchema(job_name="x")
    proj.cam_params = CastleCamParams(
        tool_name="new_tool", op_tools={"Perimeter": "new_tool", "Features": "ball_2mm"},
        tool_feeds={"new_tool": ToolFeeds(feed_rate_mmpm=900.0)})
    proj.castle.lens_groove.tool = "new_tool"
    proj.castle.inlays = [InlayFeature(id="a", tool="new_tool"), InlayFeature(id="b")]
    temple = TempleParams(engrave_tool="new_tool", profile_tool="new_tool")

    n = rename_tools(proj, {"new_tool": "flat_2_long"}) + rename_tools(
        temple, {"new_tool": "flat_2_long"})

    assert proj.cam_params.tool_name == "flat_2_long"
    assert proj.cam_params.op_tools == {"Perimeter": "flat_2_long", "Features": "ball_2mm"}
    assert list(proj.cam_params.tool_feeds) == ["flat_2_long"]
    assert proj.cam_params.tool_feeds["flat_2_long"].feed_rate_mmpm == 900.0
    assert proj.castle.lens_groove.tool == "flat_2_long"
    assert [f.tool for f in proj.castle.inlays] == ["flat_2_long", ""]
    assert temple.engrave_tool == temple.profile_tool == "flat_2_long"
    assert temple.hinge_tool == "flat_2mm"                 # another tool, left alone
    assert n == 7
    assert rename_tools(proj, {}) == 0


def test_a_rename_reaches_the_stored_part_defaults():
    stored = {"temple": {"profile_tool": "new_tool", "blank_length_mm": 170.0},
              "base_curve_block": {"drill_tool": "drill_m4_clear"}}
    assert rename_tools(stored, {"new_tool": "flat_2_long"}) == 1
    assert stored["temple"] == {"profile_tool": "flat_2_long", "blank_length_mm": 170.0}


def test_feeds_already_set_under_the_new_id_are_kept():
    cp = CastleCamParams(tool_feeds={"old": ToolFeeds(feed_rate_mmpm=500.0),
                                     "new": ToolFeeds(feed_rate_mmpm=900.0)})
    rename_tools(cp, {"old": "new"})
    assert list(cp.tool_feeds) == ["new"] and cp.tool_feeds["new"].feed_rate_mmpm == 900.0


def test_the_library_says_what_each_old_id_is_now(library):
    library.save_tool("flat_2_long", ToolSpec(display_name="Long 2 mm", diameter_mm=2.0,
                                              formerly=["new_tool", "flat_3175"]))
    # an old Id that is a tool's Id again belongs to that tool
    assert library.renamed() == {"new_tool": "flat_2_long"}
    assert library.tool("flat_2_long")["formerly"] == ["new_tool", "flat_3175"]
    # a tool that was never renamed writes no such key
    library.save_tool("plain", ToolSpec(display_name="Plain"))
    assert "formerly" not in library.tool("plain")
    assert ToolSpec.from_dict({"diameter_mm": 2.0, "formerly": None}).formerly == []


# ------------------------------------------------------------------ the editor

def test_a_new_tool_takes_its_id_from_the_name_typed(tmp_path, monkeypatch, library):
    dlg = _dialog(monkeypatch, tmp_path)
    dlg._on_tool_add()
    assert dlg._current_tool_name() == "new_tool"
    assert not dlg._tw_name.isReadOnly()

    _type_name(dlg, "Long 2 mm flat")
    assert dlg._current_tool_name() == "long_2_mm_flat"
    assert dlg._tw_name.text() == "long_2_mm_flat"
    assert "Long 2 mm flat" in dlg._tool_list.currentItem().text()
    # another field changed: the Id stays with the name
    dlg._tw["diameter_mm"].setValue(2.0)
    assert dlg._current_tool_name() == "long_2_mm_flat"

    assert dlg.tool_renames() == {}          # never anyone's old Id
    dlg._save_tools()
    assert "long_2_mm_flat" in library.names() and "new_tool" not in library.names()
    assert library.tool("long_2_mm_flat")["diameter_mm"] == 2.0
    assert "formerly" not in library.tool("long_2_mm_flat")


def test_a_typed_id_ends_the_following_and_a_second_new_tool_is_numbered(
        tmp_path, monkeypatch, library):
    dlg = _dialog(monkeypatch, tmp_path)
    dlg._on_tool_add()
    _type_id(dlg, "Flat 2000")
    assert dlg._current_tool_name() == "flat_2000"
    assert dlg._tw_id_note.text() == "Written as flat_2000."
    _type_name(dlg, "The long one")            # the Id was typed: it stays
    assert dlg._current_tool_name() == "flat_2000"

    dlg._on_tool_add()
    dlg._on_tool_add()
    assert dlg._current_tool_name() == "new_tool_2"
    # two tools given the same name: the second takes a number
    _type_name(dlg, "The long one")
    _select(dlg, "new_tool")
    _type_name(dlg, "The long one")
    assert {"the_long_one", "the_long_one_2"} <= set(dlg._tool_working)


def test_a_library_tool_called_new_tool_can_be_renamed(tmp_path, monkeypatch, library):
    library.save_tool("new_tool", ToolSpec(display_name="Long 2 mm", diameter_mm=2.0))
    dlg = _dialog(monkeypatch, tmp_path)
    _select(dlg, "new_tool")
    _type_name(dlg, "Long 2 mm flat")           # a saved tool's Id does not follow
    assert dlg._current_tool_name() == "new_tool"

    _type_id(dlg, "flat_2_long")
    assert dlg._current_tool_name() == "flat_2_long"
    assert dlg.tool_renames() == {"new_tool": "flat_2_long"}
    order = list(dlg._tool_working)
    assert order.index("flat_2_long") == len(order) - 1      # in its place

    dlg._save_tools()
    assert "new_tool" not in library.names()
    assert library.tool("flat_2_long")["formerly"] == ["new_tool"]
    assert library.renamed() == {"new_tool": "flat_2_long"}

    # renamed back: the tool no longer answers to an Id it has again
    dlg = _dialog(monkeypatch, tmp_path)
    _select(dlg, "flat_2_long")
    _type_id(dlg, "new_tool")
    dlg._save_tools()
    assert library.tool("new_tool")["formerly"] == ["flat_2_long"]
    assert library.renamed() == {"flat_2_long": "new_tool"}


def test_an_id_in_use_is_refused_and_a_shipped_tool_keeps_its_own(
        tmp_path, monkeypatch, library):
    library.save_tool("mine", ToolSpec(display_name="Mine"))
    dlg = _dialog(monkeypatch, tmp_path)
    _select(dlg, "mine")
    _type_id(dlg, "flat_3175")
    assert dlg._current_tool_name() == "mine" and dlg._tw_name.text() == "mine"
    assert "another tool's Id" in dlg._tw_id_note.text()
    _type_id(dlg, " !! ")
    assert dlg._current_tool_name() == "mine"
    assert "letter or a digit" in dlg._tw_id_note.text()

    _select(dlg, "flat_3175")
    assert dlg._tw_name.isReadOnly()
    assert dlg._tw_id_note.text() == ""         # a note belongs to the tool it was about
    _type_id(dlg, "renamed")
    assert dlg._current_tool_name() == "flat_3175"
    assert dlg.tool_renames() == {}


def test_a_copy_starts_without_its_sources_old_ids(tmp_path, monkeypatch, library):
    library.save_tool("flat_2_long", ToolSpec(display_name="Long", formerly=["new_tool"]))
    dlg = _dialog(monkeypatch, tmp_path)
    _select(dlg, "flat_2_long")
    dlg._on_tool_duplicate()
    copy = dlg._current_tool_name()
    assert copy == "long_copy" and dlg._tool_working[copy].formerly == []
    dlg._save_tools()
    assert library.renamed() == {"new_tool": "flat_2_long"}


def test_a_renamed_tools_old_id_is_never_handed_to_another_tool(
        tmp_path, monkeypatch, library):
    """The sweep of 2026-12-04, GuildModel 1: `new_tool` renamed, then Add:
    the new tool was `new_tool` again, `renamed()` dropped the mapping, and a
    project saved under `new_tool` opened on the new tool, with no log line.
    An Id a tool went by stays that tool's."""
    library.save_tool("new_tool", ToolSpec(display_name="Long 2 mm", diameter_mm=2.0))
    dlg = _dialog(monkeypatch, tmp_path)
    _select(dlg, "new_tool")
    _type_id(dlg, "long_2_mm_flat")

    # the same sitting: Add does not take the Id just left
    dlg._on_tool_add()
    added = dlg._current_tool_name()
    assert added == "new_tool_2"
    # ...its Name typed as the old Id's words does not either
    _type_name(dlg, "New tool")
    assert dlg._current_tool_name() == "new_tool_2"
    # ...and the old Id typed is refused, with the reason
    _type_id(dlg, "new_tool")
    assert dlg._current_tool_name() == "new_tool_2"
    assert "long_2_mm_flat" in dlg._tw_id_note.text()
    # a copy of the renamed tool, named like the old Id, is numbered too
    assert dlg._unique_tool_key("new tool") == "new_tool_3"

    dlg._save_tools()
    assert library.renamed() == {"new_tool": "long_2_mm_flat"}
    proj = ProjectSchema(job_name="older")
    proj.cam_params = CastleCamParams(tool_name="new_tool")
    assert rename_tools(proj, library.renamed()) == 1
    assert proj.cam_params.tool_name == "long_2_mm_flat"

    # a later sitting: the tool's `formerly` holds the Id
    dlg = _dialog(monkeypatch, tmp_path)
    dlg._on_tool_add()
    assert dlg._current_tool_name() == "new_tool_3"
    _type_id(dlg, "new_tool")
    assert dlg._current_tool_name() == "new_tool_3"
    assert "long_2_mm_flat" in dlg._tw_id_note.text()
    dlg._save_tools()
    assert library.renamed() == {"new_tool": "long_2_mm_flat"}

    # the tool itself may take its old Id back; a deleted tool frees its own
    dlg = _dialog(monkeypatch, tmp_path)
    _select(dlg, "long_2_mm_flat")
    _type_id(dlg, "new_tool")
    assert dlg._current_tool_name() == "new_tool"
    dlg._on_tool_delete()
    assert dlg._unique_tool_key("new tool") == "new_tool"
    assert dlg._unique_tool_key("long 2 mm flat") == "long_2_mm_flat"


def test_enter_in_the_id_field_commits_the_id_and_the_dialog_stays(
        tmp_path, monkeypatch, library):
    """The sweep of 2026-12-04, GuildModel 4: Enter in the Id field went on
    to the dialog's OK, so Preferences closed and a refusal was never seen."""
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    library.save_tool("mine", ToolSpec(display_name="Mine"))
    dlg = _dialog(monkeypatch, tmp_path)
    dlg.show()
    try:
        tabs = dlg._tabs
        tabs.setCurrentIndex(next(i for i in range(tabs.count()) if tabs.tabText(i) == "Tools"))
        ok = []
        dlg._ok_btn.clicked.connect(lambda *_a: ok.append(True))
        _select(dlg, "mine")
        dlg._tw_name.setFocus()
        dlg._tw_name.selectAll()
        QTest.keyClicks(dlg._tw_name, "flat_3175")          # a shipped tool's Id
        QTest.keyClick(dlg._tw_name, Qt.Key.Key_Return)
        assert not ok and dlg.isVisible()
        assert dlg._current_tool_name() == "mine" and dlg._tw_name.text() == "mine"
        assert "another tool's Id" in dlg._tw_id_note.text()
        assert dlg._tw_id_note.isVisible()

        # an Id that is free is taken on Enter, and the dialog still stays
        dlg._tw_name.selectAll()
        QTest.keyClicks(dlg._tw_name, "Mine 2")
        QTest.keyClick(dlg._tw_name, Qt.Key.Key_Enter)
        assert not ok and dlg._current_tool_name() == "mine_2"
        # Enter in another field is still the dialog's OK
        dlg._tw_display.setFocus()
        QTest.keyClick(dlg._tw_display, Qt.Key.Key_Return)
        assert ok
    finally:
        dlg.close()


# ------------------------------------------------------------------ the window

def _window(monkeypatch, tmp_path):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    from PySide6.QtWidgets import QApplication, QMessageBox
    QApplication.instance() or QApplication([])
    monkeypatch.setattr(QMessageBox, "warning", lambda *a, **k: None)
    monkeypatch.setattr(QMessageBox, "critical", lambda *a, **k: None)
    monkeypatch.setattr(QMessageBox, "information", lambda *a, **k: None)
    try:
        from guildmodel.gui.app import MainWindow
        win = MainWindow()
    except Exception as exc:                                  # pragma: no cover
        pytest.skip(f"no usable Qt/VTK platform: {exc}")
    win.view3d.show_mesh = lambda *a, **k: None
    win.view3d.show_flat = lambda *a, **k: None
    return win


@pytest.mark.gui
def test_the_open_project_follows_a_renamed_tool(tmp_path, monkeypatch, library):
    from PySide6.QtWidgets import QDialog

    from guildmodel.gui import app as app_mod

    library.save_tool("new_tool", ToolSpec(display_name="Long 2 mm", diameter_mm=2.0))
    win = _window(monkeypatch, tmp_path)
    win.params.refresh_tool_lists()
    win.params.cam_tool.setCurrentText("new_tool")
    win.params.op_tool_combos["Perimeter"].setCurrentText("new_tool")
    win.params.groove_tool.setCurrentText("new_tool")
    win.params._tool_feeds["new_tool"] = ToolFeeds(feed_rate_mmpm=900.0)
    assert win.params.cam_params().tool_name == "new_tool"
    # ...and it is the shop's default profile tool for a temple
    win._prefs["part_defaults"] = {"temple": {"params": {"profile_tool": "new_tool"}}}

    def rename_in_the_dialog(dlg):
        _select(dlg, "new_tool")
        _type_id(dlg, "flat_2_long")
        dlg._accept()
        return QDialog.DialogCode.Accepted

    monkeypatch.setattr(app_mod.PrefsDialog, "exec", rename_in_the_dialog)
    win._open_preferences()

    cp = win.params.cam_params()
    assert cp.tool_name == "flat_2_long"
    assert cp.op_tools["Perimeter"] == "flat_2_long"
    assert list(cp.tool_feeds) == ["flat_2_long"]
    assert win.params.groove_tool.currentText() == "flat_2_long"
    assert win.params.cam_tool.findText("new_tool") < 0
    # the stored default follows too: the Parts page was built before the
    # rename and still named the old Id
    from guildmodel.gui import part_defaults
    assert win._prefs["part_defaults"]["temple"]["params"]["profile_tool"] == "flat_2_long"
    assert part_defaults.default_params(
        win._prefs, ComponentKind.TEMPLE_RIGHT).profile_tool == "flat_2_long"

    # a project saved before the rename names the old Id; opened, it follows
    proj = ProjectSchema(job_name="older")
    proj.cam_params = CastleCamParams(tool_name="new_tool")
    assert rename_tools(proj, library.renamed()) == 1
    assert proj.cam_params.tool_name == "flat_2_long"


# ------------------------------------------------- the sweep's smaller findings

def test_a_click_in_the_id_field_with_nothing_typed_changes_nothing(
        tmp_path, monkeypatch, library):
    """The sweep of 2026-12-04, GuildModel 8: leaving the Id field untouched
    counted as an edit. A new tool's Id stopped following its Name, and an
    Id written before the rule (`My Tool`) was rewritten to `my_tool`."""
    library.save_tool("My Tool", ToolSpec(display_name="Mine", diameter_mm=2.0))
    dlg = _dialog(monkeypatch, tmp_path)
    dlg._on_tool_add()
    dlg._tw_name.editingFinished.emit()             # in and out, nothing typed
    _type_name(dlg, "Long 2 mm flat")
    assert dlg._current_tool_name() == "long_2_mm_flat", "the Id stopped following the Name"

    _select(dlg, "My Tool")
    dlg._tw_name.editingFinished.emit()
    assert dlg._current_tool_name() == "My Tool" and dlg.tool_renames() == {}
    # typed, the same text is a choice: the old Id is made an Id's form
    dlg._tw_name.setText("My Tool")
    dlg._tw_name.setModified(True)
    dlg._tw_name.editingFinished.emit()
    assert dlg._current_tool_name() == "my_tool"


def test_a_former_id_written_as_a_word_is_one_id(library):
    """`formerly: new_tool` in a hand-edited tools.yaml was read letter by
    letter: `n`, `e`, `w`... each an old Id of the tool."""
    import yaml
    library.save_tool("flat_2_long", ToolSpec(display_name="Long 2 mm", diameter_mm=2.0))
    data = yaml.safe_load(library._USER.read_text(encoding="utf-8"))
    data["flat_2_long"]["formerly"] = "new_tool"
    library._USER.write_text(yaml.safe_dump(data), encoding="utf-8")
    library._cache = None
    assert library.renamed() == {"new_tool": "flat_2_long"}


def test_two_ids_swapped_keep_both_tools_feeds():
    """Renames applied one after another lost a feed when two Ids traded
    places: `a` moved onto `b`'s entry, which then moved onto `a`'s."""
    cp = CastleCamParams(tool_feeds={"a": ToolFeeds(feed_rate_mmpm=500.0),
                                     "b": ToolFeeds(feed_rate_mmpm=900.0)})
    rename_tools(cp, {"a": "b", "b": "a"})
    assert cp.tool_feeds["b"].feed_rate_mmpm == 500.0
    assert cp.tool_feeds["a"].feed_rate_mmpm == 900.0


def test_a_rename_whose_old_id_was_imported_back_is_no_rename(
        tmp_path, monkeypatch, library):
    """`new_tool` renamed, then a library imported that holds a `new_tool`
    of its own: the project's `new_tool` is the imported tool and must not
    be rewritten to the renamed one."""
    import yaml
    library.save_tool("new_tool", ToolSpec(display_name="Long 2 mm", diameter_mm=2.0))
    dlg = _dialog(monkeypatch, tmp_path)
    _select(dlg, "new_tool")
    _type_id(dlg, "long_2_mm_flat")
    assert dlg.tool_renames() == {"new_tool": "long_2_mm_flat"}
    shop = tmp_path / "shop.tools"
    shop.write_text(yaml.safe_dump({"new_tool": ToolSpec(display_name="Shop's",
                                                         diameter_mm=1.0).to_yaml()}),
                    encoding="utf-8")
    from PySide6.QtWidgets import QFileDialog, QMessageBox
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *a, **k: (str(shop), ""))
    monkeypatch.setattr(QMessageBox, "information", lambda *a, **k: None)
    dlg._on_tool_import()
    assert "new_tool" in dlg._tool_working
    assert dlg.tool_renames() == {}
