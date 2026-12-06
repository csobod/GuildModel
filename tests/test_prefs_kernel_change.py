"""A kernel change in Preferences reaches the model on screen (2.3.2).

The report of 2026-12-05, C12: Preferences ▸ OK told the panel which kernel
was chosen and cleared the built model only when the preview resolution had
changed. After a change of kernel alone the picture, its verdict and a stored
program stayed the old kernel's until the next edit.
"""
import pytest
import trimesh


def _window(monkeypatch, tmp_path):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    from PySide6.QtWidgets import QApplication, QMessageBox
    QApplication.instance() or QApplication([])
    for name in ("warning", "critical", "information"):
        monkeypatch.setattr(QMessageBox, name, lambda *a, **k: None)
    try:
        from guildmodel.gui.app import MainWindow
        win = MainWindow()
    except Exception as exc:                                  # pragma: no cover
        pytest.skip(f"no usable Qt/VTK platform: {exc}")
    win.view3d.show_mesh = lambda *a, **k: None
    win.view3d.show_flat = lambda *a, **k: None
    return win


def _another_kernel(win) -> str:
    """A kernel that is not the one in use (the suite's preferences are one
    folder for the whole run, so an earlier test's choice is this one's start)."""
    return "raster" if win._model_kernel() != "raster" else "mesh"


def _choose_kernel(monkeypatch, win, kernel, also=None):
    from PySide6.QtWidgets import QDialog

    from guildmodel.gui import app as app_mod

    def in_the_dialog(dlg):
        combo = dlg._model_kernel_combo
        combo.setCurrentIndex(combo.findData(kernel))
        if also is not None:
            also(dlg)
        dlg._accept()
        return QDialog.DialogCode.Accepted

    monkeypatch.setattr(app_mod.PrefsDialog, "exec", in_the_dialog)
    win._open_preferences()


@pytest.mark.gui
def test_a_kernel_change_drops_the_built_front_and_builds_it_again(tmp_path, monkeypatch):
    win = _window(monkeypatch, tmp_path)
    other = _another_kernel(win)
    box = trimesh.creation.box([10.0, 10.0, 2.0])
    win._stage_cache["pockets"] = box
    win._edge_cache["pockets"] = [[(0, 0, 0), (1, 0, 0)]]
    win._mesh_built = True
    win._mesh_verdict = object()
    win._verdict_mesh = box
    win._program_stored = True
    win._program_fresh = True
    monkeypatch.setattr(win, "_castle_ready", lambda: True)
    win.stack.setCurrentIndex(1)                    # the 3D page is up
    cleared = []
    monkeypatch.setattr(win.view3d, "clear", lambda *a, **k: cleared.append(True))
    win._rebuild_timer.stop()

    _choose_kernel(monkeypatch, win, other)

    assert win._model_kernel() == other
    assert win._stage_cache == {} and win._edge_cache == {}
    assert win._mesh_verdict is None and win._verdict_mesh is None
    assert not win._program_stored and not win._program_fresh
    assert win._rebuild_timer.isActive()            # the build is on its way
    win._rebuild_timer.stop()

    # OK with nothing changed leaves the model and its program alone
    win._stage_cache["pockets"] = box
    win._program_stored = win._program_fresh = True
    _choose_kernel(monkeypatch, win, other)
    assert win._stage_cache == {"pockets": box} and win._program_stored
    assert not win._rebuild_timer.isActive()


@pytest.mark.gui
def test_a_kernel_change_reaches_a_front_that_is_not_the_tab_on_screen(tmp_path, monkeypatch):
    """The front built by the old kernel and then left for a temple's tab:
    its cached model, its verdict and its program go too, and a temple, which
    no kernel builds, keeps its own."""
    from guildmodel.core.project.schema import ComponentKind
    from guildmodel.gui.component_workspace import ComponentWorkspace
    win = _window(monkeypatch, tmp_path)
    box = trimesh.creation.box([10.0, 10.0, 2.0])
    front = ComponentWorkspace(kind=ComponentKind.FRAME_FRONT, label="Frame Front", layers={})
    temple = ComponentWorkspace(kind=ComponentKind.TEMPLE_RIGHT, label="Temple R", layers={})
    for ws in (front, temple):
        ws.stage_cache = {"pockets" if ws is front else "flat": box}
        ws.edge_cache = {}
        ws.mesh_built = True
        ws.mesh_verdict = object()
        ws.verdict_mesh = box
        ws.program_stored = ws.program_fresh = True
    win._workspaces = [front, temple]
    win._active_ws = 1
    win._stage_cache, win._edge_cache = temple.stage_cache, temple.edge_cache
    win._program_stored = win._program_fresh = True
    win._rebuild_timer.stop()

    _choose_kernel(monkeypatch, win, _another_kernel(win))

    assert front.stage_cache == {} and not front.mesh_built
    assert front.mesh_verdict is None and front.verdict_mesh is None
    assert not front.program_stored and not front.program_fresh
    assert temple.stage_cache == {"flat": box} and temple.mesh_built
    assert win._stage_cache == {"flat": box} and win._program_stored
    assert not win._rebuild_timer.isActive()
