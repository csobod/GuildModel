"""A mesh is read off the window's thread, and simplified at the size it is
placed at (2026-12-05; the report's B2.3 and B2.5).

* The offer to simplify was made above 250,000 triangles, to 0.02 mm in the
  file's own units. The maker's largest element is 381,000 triangles placed
  at a twentieth of its size: 0.02 mm of the file is a micron on the part,
  and the copy kept nearly every triangle. The maker's ruling: 0.01 mm at
  the placed size, the file's bytes kept whole in the project. The tolerance
  is recorded in the file's units, on a ladder of half octaves of Scale, so
  a nudge of Size keeps the working copy and a real change of size makes
  the next one from the whole reading, never from the file again.
* Reading the file, mending it, finding its back and making the working copy
  all ran on the window's thread, inside the drop: 2.4 s on the largest
  element with the file manager held as well. They run on a worker under the
  builds' progress dialog, and a drop returns before the read starts.
"""
import threading
import time

import numpy as np
import pytest
import trimesh

from guildmodel.core.model import sculpt as S


def _stl(mesh) -> bytes:
    return trimesh.exchange.stl.export_stl(mesh)


def _dome(radius: float = 3.0) -> bytes:
    sph = trimesh.creation.icosphere(subdivisions=3, radius=radius)
    return _stl(trimesh.intersections.slice_mesh_plane(
        sph, plane_normal=[0, 0, 1], plane_origin=[0, 0, 0], cap=True))


def _dense_mesh(radius: float = 40.0):
    """A scan's worth of triangles on a simple shape: most of a sphere, cut
    flat near its foot, 80 mm across."""
    sph = trimesh.creation.icosphere(subdivisions=6, radius=radius)
    return trimesh.intersections.slice_mesh_plane(
        sph, plane_normal=[0, 0, 1], plane_origin=[0, 0, -0.75 * radius], cap=True)


@pytest.fixture(scope="module")
def dense() -> bytes:
    return _stl(_dense_mesh())


@pytest.fixture
def reads(monkeypatch):
    """How many times a file was really read, the store emptied first."""
    S.forget_sculpts()
    count = []
    real = S.load_sculpt

    def counting(data, name="", **kw):
        count.append((name, kw.get("simplify_tol", 0.0)))
        return real(data, name, **kw)

    monkeypatch.setattr(S, "load_sculpt", counting)
    yield count
    S.forget_sculpts()


# ------------------------------------------------------------- the tolerance

def test_the_placed_tolerance_is_a_hundredth_at_the_placed_size():
    for scale in np.geomspace(0.01, 10.0, 240):
        at_size = S.placed_tolerance(scale) * scale
        assert at_size <= S.SIMPLIFY_PLACED_MM * (1 + 1e-9), scale
        assert at_size > S.SIMPLIFY_PLACED_MM / np.sqrt(2.0) * (1 - 1e-9), scale
    assert S.placed_tolerance(1.0) == pytest.approx(0.01)
    # a nudge of Size keeps the working copy; a doubling makes another
    assert S.placed_tolerance(0.30) == S.placed_tolerance(0.33)
    assert S.placed_tolerance(0.60) < S.placed_tolerance(0.30)
    # nothing to divide by is not an error in a slot
    assert S.placed_tolerance(0.0) > 0 and np.isfinite(S.placed_tolerance(0.0))


def test_a_working_copy_is_the_whole_reading_simplified(reads, dense):
    full = S.loaded_sculpt(dense, "dense.stl")
    assert full.triangles > S.SIMPLIFY_OFFER_ABOVE
    a = S.loaded_sculpt(dense, "dense.stl", simplify_tol=0.04)
    b = S.loaded_sculpt(dense, "dense.stl", simplify_tol=0.01, sha256=full.sha256)
    assert reads == [("dense.stl", 0.0)], "the file was read again for a tolerance"
    assert a.triangles < b.triangles < full.triangles
    assert a.simplify_tol == 0.04 and a.sha256 == full.sha256
    assert a.triangles == full.simplified(0.04).triangles
    assert S.loaded_sculpt(dense, "dense.stl", simplify_tol=0.04) is a
    # a build that gets there first (a reopened project) reads the file once too
    S.forget_sculpts()
    del reads[:]
    S.loaded_sculpt(dense, "dense.stl", simplify_tol=0.04, sha256=full.sha256)
    S.loaded_sculpt(dense, "dense.stl", sha256=full.sha256)
    assert reads == [("dense.stl", 0.0)]


def test_the_whole_reading_outlives_its_working_copies(reads):
    """The store is counted in files: a size tried five ways must not push the
    whole reading out, or the sixth reads a large file again."""
    files = [_dome(radius=2.0 + 0.1 * i) for i in range(S.LOADED_KEPT)]
    for d in files:
        S.loaded_sculpt(d, "dome.stl")
    for tol in (0.5, 0.35, 0.25, 0.18, 0.12, 0.09):
        S.loaded_sculpt(files[0], "dome.stl", simplify_tol=tol)
    n = len(reads)
    for d in files:
        S.loaded_sculpt(d, "dome.stl")                       # every file still held
    assert len(reads) == n == S.LOADED_KEPT
    copies = [k for k in S._loaded if k[1] > 0]
    assert 1 <= len(copies) <= S.COPIES_KEPT                 # ...and not every copy of one
    S.loaded_sculpt(_dome(radius=9.0), "dome.stl")           # one file more: the oldest goes whole
    assert len({k[0] for k in S._loaded}) == S.LOADED_KEPT


# ------------------------------------------------------------- the reading

def test_a_small_mesh_is_read_with_its_back_and_no_copy(reads):
    said = []
    got = S.read_for_placing(_dome(), "dome.stl", 15.0,
                             progress=lambda label, frac: said.append((label, frac)))
    assert got.copy is None and got.tol == 0.0
    assert got.full.back is not None and got.full.back.exact
    assert got.working is got.full
    assert got.scale == 1.0                                  # 6 mm across: placed as it is
    assert said and all(0.0 <= f <= 1.0 for _, f in said)
    assert [f for _, f in said] == sorted(f for _, f in said)


def test_a_dense_mesh_comes_with_the_copy_for_its_placed_size(reads, dense):
    got = S.read_for_placing(dense, "dense.stl", 15.0)
    full, copy = got.full, got.copy
    assert got.scale == pytest.approx(15.0 / full.extent_mm)
    assert got.tol == S.placed_tolerance(got.scale)
    assert copy is not None and copy.simplify_tol == got.tol
    assert copy.triangles <= S.SIMPLIFY_PAYS * full.triangles
    assert got.working is copy
    # the same seat: the back facing the way the whole reading's does, as
    # near as the tolerance leaves it (the rim's vertices moved by it too)
    assert copy.back is not None
    assert float(copy.back.normal @ full.back.normal) > np.cos(np.radians(0.5))
    lean = float(np.linalg.norm(np.cross(copy.back.normal, full.back.normal)))
    assert lean * 0.5 * full.extent_mm * got.scale < 4.0 * S.SIMPLIFY_PLACED_MM
    # no farther from the file than a hundredth at the placed size
    pts = np.asarray(full.mesh.vertices)[::17]
    _, far, _ = trimesh.proximity.closest_point(copy.mesh, pts)
    assert float(far.max()) * got.scale <= S.SIMPLIFY_PLACED_MM + 1e-9
    assert reads == [("dense.stl", 0.0)]
    # the builds take the same copy: nothing is made twice
    assert S.loaded_sculpt(dense, "dense.stl", simplify_tol=got.tol, sha256=full.sha256) is copy


def test_a_copy_that_does_not_pay_is_not_offered(reads, monkeypatch):
    """A mesh already as coarse as the placed size allows keeps its triangles:
    there is nothing to ask the maker."""
    monkeypatch.setattr(S, "SIMPLIFY_OFFER_ABOVE", 100)
    rough = trimesh.creation.icosphere(subdivisions=2, radius=5.0)
    got = S.read_for_placing(_stl(rough), "rough.stl", 15.0)
    assert got.full.triangles > 100 and got.copy is None and got.tol == 0.0


def test_a_read_stopped_at_a_stage_leaves_nothing_half_made(reads):
    class Stop(Exception):
        pass

    def stop_at_the_back(label, frac):
        if "back" in label.lower():
            raise Stop()
    data = _dome()
    with pytest.raises(Stop):
        S.read_for_placing(data, "dome.stl", 15.0, progress=stop_at_the_back)
    got = S.read_for_placing(data, "dome.stl", 15.0)         # and again, whole
    assert got.full.back is not None


def test_the_notes_say_the_tolerance_at_the_placed_size(dense):
    S.forget_sculpts()
    got = S.read_for_placing(dense, "dense.stl", 15.0)
    notes = "; ".join(got.copy.notes(scale=got.scale))
    assert "at the placed size" in notes
    said = float(notes.split("simplified to ")[1].split(" mm")[0])
    assert said == pytest.approx(got.tol * got.scale, rel=0.06)
    # a source at the file's own size says the plain number, as it did
    assert "simplified to 0.05 mm" in got.full.simplified(0.05).notes()
    S.forget_sculpts()


# ------------------------------------------------------------- the window

from tests.test_viewer_keeps_its_picture import _gdraw, qapp, stand_in  # noqa: E402,F401


def _window(tmp_path):
    """A window with a front and a right temple open (built here, not
    borrowed: `test_gui_marker` reads this file for who builds a window)."""
    from guildmodel.core.project.schema import ComponentKind as K
    from guildmodel.gui.app import MainWindow
    try:
        win = MainWindow()
    except Exception as exc:                                   # pragma: no cover
        pytest.skip(f"no usable Qt/VTK platform: {exc}")
    win._load_model(_gdraw(tmp_path / "m.gdraw"))
    front = next(i for i, w in enumerate(win._workspaces) if w.kind == K.FRAME_FRONT)
    temple = next(i for i, w in enumerate(win._workspaces) if w.kind == K.TEMPLE_RIGHT)
    return win, front, temple


def _front_with_a_host(win, front):
    from guildmodel.core.model import build_castle_model, to_trimesh
    win._activate_workspace(front)
    assert win._castle_ready()
    host = to_trimesh(build_castle_model(win._partition, win.params.castle_params(), []))
    win._stage_cache[win._stage] = host
    return host


def _answer(monkeypatch, button):
    """The offer's answer, and what it said."""
    from PySide6.QtWidgets import QMessageBox
    asked = []

    def question(parent, title, text, *a, **k):
        asked.append((title, text))
        return button
    monkeypatch.setattr(QMessageBox, "question", question)
    return asked


@pytest.mark.gui
def test_the_offer_is_at_the_placed_size_and_the_file_is_kept_whole(stand_in, tmp_path,
                                                                    monkeypatch, dense):
    import hashlib
    from PySide6.QtWidgets import QMessageBox
    S.forget_sculpts()
    win, front, temple = _window(tmp_path)
    _front_with_a_host(win, front)
    asked = _answer(monkeypatch, QMessageBox.StandardButton.Yes)
    path = tmp_path / "dense.stl"
    path.write_bytes(dense)
    log = []
    win.append_log = lambda m: log.append(m)
    win._add_sculpt_from_path(str(path))
    assert len(asked) == 1
    text = asked[0][1]
    assert "0.01 mm" in text and "15 mm" in text and "kept whole" in text
    f = win.params.sculpt_at(0)
    full = S.loaded_sculpt(dense, "dense.stl")
    assert f.scale == pytest.approx(15.0 / full.extent_mm, rel=1e-3)
    assert f.simplify_tol == S.placed_tolerance(f.scale)
    assert f.triangles < S.SIMPLIFY_PAYS * full.triangles
    # both counts were said, and they are the real ones
    assert f"{full.triangles:,}" in text and f"{f.triangles:,}" in text
    # the project holds the file as it came
    ws = win._workspaces[front]
    assert ws.sculpt_sources[f.source_sha256] == dense
    assert hashlib.sha256(dense).hexdigest() == f.source_sha256
    assert any("at the placed size" in m for m in log if m.startswith("[emboss]"))
    win._rebuild_timer.stop()
    S.forget_sculpts()


@pytest.mark.gui
def test_no_to_the_offer_places_the_whole_mesh(stand_in, tmp_path, monkeypatch, dense):
    from PySide6.QtWidgets import QMessageBox
    S.forget_sculpts()
    win, front, temple = _window(tmp_path)
    _front_with_a_host(win, front)
    asked = _answer(monkeypatch, QMessageBox.StandardButton.No)
    path = tmp_path / "dense.stl"
    path.write_bytes(dense)
    win._add_sculpt_from_path(str(path))
    f = win.params.sculpt_at(0)
    assert len(asked) == 1 and f.simplify_tol == 0.0
    assert f.triangles == S.loaded_sculpt(dense, "dense.stl").triangles
    # ...and a change of Size leaves it whole
    win.params.sc_size.setValue(30.0)
    assert win.params.sculpt_at(0).simplify_tol == 0.0
    win._rebuild_timer.stop()
    S.forget_sculpts()


@pytest.mark.gui
def test_the_tolerance_follows_size_without_reading_the_file_again(stand_in, tmp_path,
                                                                   monkeypatch, dense, reads):
    from PySide6.QtWidgets import QMessageBox
    win, front, temple = _window(tmp_path)
    _front_with_a_host(win, front)
    _answer(monkeypatch, QMessageBox.StandardButton.Yes)
    path = tmp_path / "dense.stl"
    path.write_bytes(dense)
    win._add_sculpt_from_path(str(path))
    was = win.params.sculpt_at(0)
    assert reads == [("dense.stl", 0.0)]
    win.params.sc_size.setValue(15.5)                         # a nudge: the same copy
    nudged = win.params.sculpt_at(0)
    assert nudged.simplify_tol == was.simplify_tol and nudged.triangles == was.triangles
    win.params.sc_size.setValue(60.0)                         # four times the size
    now = win.params.sculpt_at(0)
    assert now.scale == pytest.approx(4.0 * was.scale, rel=0.01)
    assert now.simplify_tol == S.placed_tolerance(now.scale) < was.simplify_tol
    assert now.triangles > was.triangles                      # finer in the file, the same on the part
    assert now.simplify_tol * now.scale <= S.SIMPLIFY_PLACED_MM * (1 + 1e-9)
    assert reads == [("dense.stl", 0.0)], "a change of Size read the file again"
    # the seat did not turn over with the copy
    src = win._sculpt_source(now)
    assert src.simplify_tol == now.simplify_tol and src.back.normal[2] < -0.99
    win._rebuild_timer.stop()


@pytest.mark.gui
def test_the_read_runs_off_the_windows_thread_under_the_progress_dialog(stand_in, tmp_path,
                                                                        monkeypatch):
    S.forget_sculpts()
    win, front, temple = _window(tmp_path)
    _front_with_a_host(win, front)
    seen = {}
    real = S.read_for_placing

    def watched(data, name, size, progress=None):
        seen["thread"] = threading.current_thread()
        seen["dialog"] = win._progress_dialog is not None and win._progress_owner
        return real(data, name, size, progress=progress)
    monkeypatch.setattr(S, "read_for_placing", watched)
    path = tmp_path / "crest.stl"
    path.write_bytes(_dome())
    # a file of a few hundred triangles is read where it is asked for: no
    # dialog flashed for a hundredth of a second
    assert path.stat().st_size < win.SCULPT_READ_INLINE_BYTES
    win._add_sculpt_from_path(str(path))
    assert seen["thread"] is threading.main_thread() and seen["dialog"] is False
    assert win.params.sculpt_at(0) is not None
    # anything larger: on a worker, under the dialog
    win.SCULPT_READ_INLINE_BYTES = 0
    other = tmp_path / "crest2.stl"
    other.write_bytes(_dome(radius=4.0))
    win._add_sculpt_from_path(str(other))
    assert seen["thread"] is not threading.main_thread()
    assert seen["dialog"] == "sculpt"
    assert win._progress_dialog is None and win._job_thread is None   # closed when the read ended
    assert win.params.sculpt_at(1) is not None                # ...and the caller had its answer
    win._rebuild_timer.stop()
    S.forget_sculpts()


@pytest.mark.gui
def test_a_file_that_does_not_read_is_said_and_adds_nothing(stand_in, tmp_path, monkeypatch):
    win, front, temple = _window(tmp_path)
    _front_with_a_host(win, front)
    win.SCULPT_READ_INLINE_BYTES = 0                          # the worker's way, which has more to lose
    said = []
    monkeypatch.setattr(win, "_report_failure", lambda *a, **k: said.append(a))
    path = tmp_path / "bad.stl"
    path.write_bytes(b"not an stl at all")
    win._add_sculpt_from_path(str(path))
    assert len(said) == 1 and said[0][0] == "Mesh import" and "bad.stl" in said[0][2]
    assert win.params.sculpt_at(0) is None and win._progress_dialog is None
    # a read the maker cancels says nothing and adds nothing
    from guildmodel.gui import app as A

    def canceled(data, name, size, progress=None):
        raise A._Canceled()
    monkeypatch.setattr(S, "read_for_placing", canceled)
    good = tmp_path / "crest.stl"
    good.write_bytes(_dome())
    win._add_sculpt_from_path(str(good))
    assert len(said) == 1 and win.params.sculpt_at(0) is None


@pytest.mark.gui
def test_a_mesh_with_no_flat_face_is_said_in_the_log(stand_in, tmp_path):
    S.forget_sculpts()
    win, front, temple = _window(tmp_path)
    _front_with_a_host(win, front)
    m = trimesh.creation.icosphere(subdivisions=4, radius=1.0)
    V = np.asarray(m.vertices) * [5.0, 7.0, 1.5]
    V[:, 2] += 0.4 * np.sin(V[:, 0] / 1.2) * np.cos(V[:, 1] / 1.5)
    path = tmp_path / "blob.stl"
    path.write_bytes(_stl(trimesh.Trimesh(V, m.faces, process=False)))
    log = []
    win.append_log = lambda msg: log.append(msg)
    win._add_sculpt_from_path(str(path))
    assert win.params.sculpt_at(0) is not None
    line = next(msg for msg in log if "no flat face" in msg)
    assert "thinnest" in line and "Flip" in line
    win._rebuild_timer.stop()
    S.forget_sculpts()


@pytest.mark.gui
def test_a_dropped_mesh_is_read_after_the_drop_has_returned(stand_in, tmp_path, monkeypatch):
    from PySide6.QtCore import QMimeData, QPointF, QUrl
    from PySide6.QtWidgets import QApplication
    win, front, temple = _window(tmp_path)
    _front_with_a_host(win, front)
    path = tmp_path / "crest.stl"
    path.write_bytes(_dome())
    calls = []
    real = win._add_sculpt_from_path
    monkeypatch.setattr(win, "_add_sculpt_from_path",
                        lambda p, at=None: (calls.append((p, at)), real(p, at=at)))

    class Drop:
        accepted = False

        def __init__(self):
            self._mime = QMimeData()
            self._mime.setUrls([QUrl.fromLocalFile(str(path))])

        def mimeData(self):
            return self._mime

        def position(self):
            return QPointF(50.0, 50.0)

        def acceptProposedAction(self):
            self.accepted = True

        def ignore(self):
            self.accepted = False

    ev = Drop()
    win.dropEvent(ev)
    assert ev.accepted and calls == [], "the file was read inside the drop"
    end = time.monotonic() + 20.0
    while not calls and time.monotonic() < end:
        QApplication.processEvents()
        time.sleep(0.01)
    # a path, not a string: Qt hands Windows's path over with forward slashes
    from pathlib import Path
    assert len(calls) == 1 and Path(calls[0][0]) == path
    assert win.params.sculpt_at(0) is not None
    win._rebuild_timer.stop()
