"""Every test that builds a MainWindow has to say so.

The release workflows gate on `-m "not gui"` and run `-m gui` as a separate,
non-blocking step. That split is only worth anything if the marker is complete:
an unmarked MainWindow test lands back in the gating run, and the failure it
causes there is not a red assertion — it is a 300 s per-test timeout that
`--timeout-method=thread` turns into a killed process, so the whole gate dies
and the build produces no artifact. That cost 80 minutes of a Windows runner
and 79 of a macOS one before this file existed, on v1.5.0's first two attempts.

It is a real fault and it is not fixed; it is quarantined. What is known: two
different tests on two unrelated platforms parked at the *same* frame — the
first GIL-releasing call inside `MainWindow.__init__`, `read_text` on a camera
icon — which is the signature of the main thread waiting on a GIL something
else is holding, not of a slow file read. It does not reproduce on Linux or on
the macos-14 runner, both of which run the whole suite green.

So the marker is checked here rather than trusted. The scan is deliberately
syntactic — a test qualifies if it names `MainWindow` itself or calls a
module-level helper that does, which is how all 39 of the current ones reach
one. A test that gets there some other way (a fixture in `conftest`, say) would
slip past, and the cost of that is a wedged CI run, so put the mark on by hand
if you write one.
"""
import ast
from pathlib import Path

TESTS = Path(__file__).parent


def _builds_window(node):
    """True if this function *calls* `MainWindow(...)`.

    Calling it is the thing that costs — `test_model_kernel_mn2` reaches a
    method through `MainWindow.__new__(MainWindow)`, which never runs
    `__init__`, builds no widgets, and belongs in the gating run. So this looks
    for a call whose callee is the bare name, not for the name anywhere.
    """
    return any(isinstance(n, ast.Call) and isinstance(n.func, ast.Name)
               and n.func.id == "MainWindow" for n in ast.walk(node))


def _reaching_tests(tree):
    """Names of top-level tests that build a MainWindow, and their marks."""
    funcs = {n.name: n for n in tree.body
             if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}

    def calls(node):
        return {n.func.id for n in ast.walk(node)
                if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)}

    helpers = {name for name, n in funcs.items()
               if not name.startswith("test_") and _builds_window(n)}
    for _ in range(3):                      # helper calling helper
        for name, n in funcs.items():
            if not name.startswith("test_") and calls(n) & helpers:
                helpers.add(name)

    for name, n in funcs.items():
        if not name.startswith("test_"):
            continue
        if _builds_window(n) or calls(n) & helpers:
            marked = any(isinstance(d, ast.Attribute) and d.attr == "gui"
                         for d in n.decorator_list)
            yield name, marked


def test_every_mainwindow_test_carries_the_gui_marker():
    missing = []
    for path in sorted(TESTS.glob("test_*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for name, marked in _reaching_tests(tree):
            if not marked:
                missing.append(f"{path.name}::{name}")

    assert missing == [], (
        "these build a MainWindow but are not marked `gui`, so they would run "
        "in the gating job and can hang it:\n  " + "\n  ".join(missing))


def test_the_marker_is_not_over_applied():
    """The other half: a `gui` mark on a test that never builds a window quietly
    drops it out of the gate. 47 tests need it, out of a suite of ~1,360 — if
    that count climbs on a change that added no window tests, something is being
    excused rather than marked. (32 since 2026-09-16: Export STL gained a window
    test when it stopped being frame-front-only; 37 since M18's five.)"""
    marked = 0
    for path in sorted(TESTS.glob("test_*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        reaching = dict(_reaching_tests(tree))
        for node in tree.body:
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            if not node.name.startswith("test_"):
                continue
            if any(isinstance(d, ast.Attribute) and d.attr == "gui"
                   for d in node.decorator_list):
                marked += 1
                assert node.name in reaching, (
                    f"{path.name}::{node.name} is marked `gui` but does not "
                    "build a MainWindow — it belongs in the gating run")
    # 32 through v1.7.0; M18 (the Forming view) added five in
    # `test_forming_gui_m18`; the 2026-09-26 bug hunt two in
    # `test_bug_hunt_v180_gui` (a reopened project's programs, Cancel); the
    # 2026-09-27 part defaults five in `test_part_defaults` (a fresh drawing
    # seeded, the Save offer, Save itself committing a typed number, Don't ask
    # again, the material write-back), one in
    # `test_temples_link` (the temples' link; one, the Apply-to-both button, until 2026-11-02), one in
    # `test_tool_feeds_writeback` (the library offer on Generate), one in
    # `test_dialog_sizing` (Preferences opens within the screen) and one in
    # `test_tooltips_and_typing` (the ? switch at the toolbar's end); the
    # 2026-09-28 checkbox offer one more in `test_part_defaults` (only the
    # checked lines adopted, each asked once); the 2026-09-29 release check one
    # in `test_block_material_feeds` (the block posted from the front's tab);
    # v1.8.1 one in `test_engraving_graphics_v181` (a drawn logo and the text
    # objects kept apart from the moment a .gdraw opens); the 2026-10-14 origin
    # placement three in `test_origin_from_drawing` (the Stock tab switch
    # moving the active front and back, the Temple tab's switch following the
    # snap, a centered front saved, reopened and seeded from the shop); M19's
    # parts on the bed three in `test_parts_on_bed_m19` (the Parts rows and
    # the canvas following each other with Delete, Generate leaving a part
    # off and the sheet saying so, a part off the bed saved and reopened and
    # a fresh drawing seeded from the shop); M20's Worktable four in
    # `test_worktable_m20` (place, move, turn, generate, stale, save and
    # reopen; Reload Drawing and the watcher chip; a drop and the title;
    # Simulate Bed generating first), a fifth for the 1.8.x bed program
    # leaked onto a component, healed on open, and three from the maker's
    # first drive (the bed sim reading the posted program, the panel quiet
    # and iconed with the screws folded, a tab walk that stays in 3D).
    # …and one for the zone's stop: Snap registering a flipped, shorter blank.
    # One fewer on 2026-10-15: the retired Open in GuildSend action went, and
    # its enable-mirroring window test in `test_ecosystem_c` with it.
    # Two more on 2026-10-16: separated rims opened and activated in
    # `test_separated_rims`, and a drawing's guides seeding a new project's
    # blank, kept over a reload, in `test_gdraw_guides`. The same day's bug
    # hunt ten in `test_bug_hunt_v200_gui`: Export G-code from a component
    # tab; each part's program kept through save and reopen; an older
    # project's shared slot given only to its owner; Simulate in an unsaved
    # session; a stale program coming back stale; a quiet build leaving
    # Generate's dialog open; a program landing on its own part; a DXF
    # project's settings through a reopen; Reload Drawing keeping the
    # sculpts; and opening a project leaving the CAM preferences alone.
    # One more on 2026-11-01: a sculpt dropped under the cursor and dragged
    # over the frame, re-seated on the face the surface names, in
    # `test_sculpts_placement`.
    # Five more on 2026-11-02: the sidebar through hide, minimize and the
    # action in `test_housekeeping_2026_11`, and the temples' link, its
    # unlinking and its file in `test_temples_link` (which replaced the
    # Apply-to-both one). Five more on 2026-11-04: the draft view, its panel,
    # the Temple tab's tip bend, the blueprint and the preferences in
    # `test_draft_gui_v230`. One more on 2026-11-05: the Preferences dialog
    # opening at the General tab's height, there too. One more for 2.3.1, the
    # same day: a bed zeroed off its lower-left simulating where it cuts, in
    # `test_worktable_m20`, and one more there: the STEPCRAFT profile posting
    # the bed in UCCNC's words. Three more on 2026-11-30: in `test_wheel_guard`,
    # no field of the window left to take focus from the wheel, and the
    # wheel's delay read from the preferences and given back by the dialog; in
    # `test_look`, the window on Fusion with the theme's palette. One more on
    # 2026-12-01: the typeface as a preference, in `test_ui_font`; and one for
    # the newer-version entry, line and preference, in `test_update_notice`.
    # Two more on 2026-12-04: the open project following a tool whose Id was
    # changed in Preferences, in `test_tool_ids`; and the draft view showing
    # the married front, its readout and the project keeping it, in
    # `test_marriage`. Two more on 2026-12-05, in `test_prefs_kernel_change`:
    # a kernel chosen in Preferences dropping the built front and building it
    # again, on the tab on screen and on one that is not. Ten more the same
    # day. Six in `test_viewer_keeps_its_picture`: another part's pick
    # surface not drawn under this one (the ghost), the part staying up while
    # its own build is coming, a change of part clearing it, a build that
    # ends with nothing taking it down, *Move on the part* still on after its
    # drop and rebuild, and put away by a change of part. Four in
    # `test_build_digest`: a cutting setting on a temple building nothing, a
    # step up and back down, a drag's release, and a flat part changed out of
    # sight built when it is shown. Seven more, the same day, in
    # `test_sculpt_import`: the offer to simplify made at the placed size with
    # the file kept whole, No placing the whole mesh, the tolerance following
    # Size with no second read, the read off the window's thread under the
    # progress dialog, a file that does not read, a mesh with no flat face
    # said in the log, and a dropped mesh read after the drop has returned.
    # One more on 2026-12-06, in `test_temples_link`: a new drawing's temples
    # linked only when the guides left their blanks alike. And one in
    # `test_worktable_m20`: the bed program posted off the window's thread.
    # And one in `test_viewer_keeps_its_picture`: a Stock handle held moves
    # the ghost alone, and the viewer's build cue follows the build's thread.
    # And one in `test_sculpts_placement`: a drag keeps the sculpt on the face
    # Snap to names (the maker's report of 2026-12-06).
    assert marked == 121, f"{marked} tests marked `gui`, expected 121"
