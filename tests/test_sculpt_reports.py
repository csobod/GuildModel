"""What is said about a build with embossing, and where it is worked out.

Two faults of 2.3.x and one cost (the report of 2026-12-05, A4.1 and B2.1):

* The "deboss cuts nothing" notice never spoke. `manifold_from_arrays` was
  handed the built model's arrays; a mesh-kernel build's vertex array is a
  read-only view of Manifold's own buffer, the constructor refuses one, and
  `_report_sculpts` swallowed every exception.
* The mesh check, the undercut report and the contact gap ran on the window's
  thread after every build: 2.3 s of a frozen window for one change to a
  large ornament, 1.4 s on every engraved temple. They are pure functions of
  the mesh the worker has just made, so the worker makes them and the window
  reads them.
"""
import types

import numpy as np
import pytest
import trimesh
from manifold3d import Manifold

from guildmodel.core.model import to_trimesh
from guildmodel.core.model import sculpt as S
from guildmodel.core.project.schema import SculptFeature


def _dome() -> bytes:
    dome = trimesh.intersections.slice_mesh_plane(
        trimesh.creation.icosphere(3, 3.0), [0, 0, 1], [0, 0, 0], cap=True)
    return trimesh.exchange.stl.export_stl(dome)


@pytest.fixture
def stamp():
    S.forget_sculpts()
    data = _dome()
    src = S.load_sculpt(data, "dome.stl")
    yield src, data
    S.forget_sculpts()


def _deboss(src, z: float, ident: str = "d") -> SculptFeature:
    T = np.eye(4)
    T[:3, 3] = [20.0, 10.0, z]
    return SculptFeature(id=ident, source_name="dome.stl", source_sha256=src.sha256,
                         op="deboss").with_transform(T)


class _Window:
    """What `_report_sculpts` reads of the window, and what it says."""

    def __init__(self, features, sources, row=0):
        from guildmodel.gui.app import MainWindow
        self.said: list = []
        self.info: dict = {}
        self._mesh_verdict = None
        self._prefs = {"preview_resolution_mm": 0.3}
        self._features = list(features)
        self._sources = dict(sources)
        self.params = types.SimpleNamespace(
            sculpts=lambda: list(self._features),
            sculpt_at=lambda r: self._features[r] if 0 <= r < len(self._features) else None,
            sculpt_list=types.SimpleNamespace(currentRow=lambda: row),
            set_sculpt_info=lambda r, text: self.info.__setitem__(r, text))
        for name in ("_report_sculpts", "_report_deboss_contact", "_sculpt_report"):
            fn = getattr(MainWindow, name, None)
            if fn is not None:
                setattr(self, name, types.MethodType(fn, self))

    def append_log(self, text):
        self.said.append(text)

    def _sculpt_source(self, feature):
        return self._sources.get(feature.source_sha256)

    def _sculpt_sources(self):
        return {k: v for k, v in self._sources.items()}


# ------------------------------------------------------------------ A4.1

def test_a_built_models_read_only_arrays_make_a_manifold():
    mesh = to_trimesh(Manifold.cube([40.0, 20.0, 4.0]))
    assert not np.asarray(mesh.vertices).flags.writeable        # the trap itself
    man = S.manifold_from_arrays(mesh.vertices, mesh.faces)
    assert man.num_tri() == 12 and man.volume() == pytest.approx(3200.0)
    assert not np.asarray(mesh.vertices).flags.writeable        # and left as it came


def test_a_deboss_clear_of_the_part_is_said(stamp):
    """The real method, on what a mesh-kernel build hands the window: a dome
    2 mm above the part cuts nothing, and the log and the row say so."""
    src, _data = stamp
    f = _deboss(src, 6.0)                       # the part's top is z = 4
    mesh = to_trimesh(Manifold.cube([40.0, 20.0, 4.0]))
    win = _Window([f], {src.sha256: src})
    win._report_sculpts(mesh)
    assert any("2.00 mm clear of the part and cuts nothing" in line for line in win.said), win.said
    assert win.info[0] == "Cuts nothing: 2.00 mm clear of the part"


def test_a_deboss_that_cuts_is_not_called_idle(stamp):
    src, _data = stamp
    f = _deboss(src, 3.0)                       # sunk a millimeter into the top
    host = Manifold.cube([40.0, 20.0, 4.0])
    placed = S.placed_sculpts([f], {src.sha256: src})
    mesh = to_trimesh(S.bake(host, placed))
    win = _Window([f], {src.sha256: src})
    win._report_sculpts(mesh)
    assert not any("cuts nothing" in line for line in win.said)
    assert "Cuts nothing" not in win.info.get(0, "")


def test_a_fault_in_a_report_is_logged_not_swallowed(stamp, monkeypatch):
    """The notice was dead for three versions because the report's `except`
    took everything without a word."""
    src, _data = stamp
    f = _deboss(src, 6.0)
    mesh = to_trimesh(Manifold.cube([40.0, 20.0, 4.0]))

    def broken(*_a, **_k):
        raise TypeError("the gap could not be read")

    monkeypatch.setattr(S, "contact_gap", broken)
    win = _Window([f], {src.sha256: src})
    win._report_sculpts(mesh)
    assert any("the gap could not be read" in line for line in win.said), win.said


def test_the_undercut_does_not_write_over_cuts_nothing(stamp):
    """The row's one line of news: a deboss that cuts nothing says so, and
    the whole model's undercut figure, read after it, used to replace it."""
    src, _data = stamp
    f = _deboss(src, 6.0)
    mesh = to_trimesh(Manifold.cube([40.0, 20.0, 4.0]))
    win = _Window([f], {src.sha256: src})
    win._report_sculpts(mesh)
    assert win.info[0].startswith("Cuts nothing")
    # a deboss that cuts takes the undercut line as before
    cut = _deboss(src, 3.0)
    baked = to_trimesh(S.bake(Manifold.cube([40.0, 20.0, 4.0]),
                              S.placed_sculpts([cut], {src.sha256: src})))
    win = _Window([cut], {src.sha256: src})
    win._report_sculpts(baked)
    assert "ndercut" in win.info[0]


# ------------------------------------------------------------------ B2.1 with C2

def _reference_counts(edges_sorted):
    return np.unique(np.asarray(edges_sorted), axis=0, return_counts=True)[1]


@pytest.mark.parametrize("make", [
    lambda: trimesh.creation.icosphere(4, 10.0),                       # closed
    lambda: trimesh.creation.box([4.0, 5.0, 6.0]),
    lambda: trimesh.Trimesh(*_open_box(), process=False),              # a hole
    lambda: trimesh.util.concatenate([trimesh.creation.box([2, 2, 2]),  # overlaps
                                      trimesh.creation.box([2, 2, 2])]),
], ids=["sphere", "box", "open box", "doubled box"])
def test_the_packed_edge_count_is_the_row_wise_one(make):
    from guildmodel.core.mesh_check import edge_use_counts, welded_surfaces
    mesh = make()
    assert np.array_equal(edge_use_counts(mesh.edges_sorted), _reference_counts(mesh.edges_sorted))
    pair = welded_surfaces(mesh)
    for surface in pair:
        assert np.array_equal(edge_use_counts(surface.edges_sorted),
                              _reference_counts(surface.edges_sorted))
    assert len(edge_use_counts(np.zeros((0, 2), dtype=np.int64))) == 0


def _open_box():
    box = trimesh.creation.box([4.0, 5.0, 6.0])
    return np.asarray(box.vertices), np.asarray(box.faces)[:-2]


def test_the_verdicts_are_what_they_were():
    from guildmodel.core.mesh_check import verify_mesh
    assert verify_mesh(trimesh.creation.icosphere(3, 10.0)).ok
    hole = verify_mesh(trimesh.Trimesh(*_open_box(), process=False))
    assert not hole.ok and "gaps along 4 edges" in hole.problems[0]
    doubled = trimesh.creation.box([2, 2, 2])
    doubled = trimesh.Trimesh(np.asarray(doubled.vertices),
                              np.vstack([doubled.faces, doubled.faces]), process=False)
    twice = verify_mesh(doubled)
    assert not twice.ok and any("overlaps itself along 18 edges" in p for p in twice.problems)


def test_the_worker_judges_what_it_built_and_the_window_only_reads(stamp, monkeypatch):
    """`judge_mesh` leaves the verdict and the sculpt report on the mesh; with
    them there, the window's slot calls neither `verify_mesh` nor a report."""
    from guildmodel.core import mesh_check
    from guildmodel.gui import mesh_build
    from guildmodel.gui.app import MainWindow
    src, data = stamp
    f = _deboss(src, 6.0)
    castle = types.SimpleNamespace(sculpts=[f], resolved_sculpts=lambda: [f])
    spec = {"mode": "castle", "castle": castle, "partition": None,
            "sculpt_sources": {src.sha256: data}}
    mesh = to_trimesh(Manifold.cube([40.0, 20.0, 4.0]))
    said = []
    mesh_build.judge_mesh(mesh, spec, resolution=0.3, progress=lambda l, v: said.append(l))
    bodies, verdict = mesh.metadata["verdict"]
    assert bodies == 1 and verdict.ok and said == ["Checking"]
    report = mesh.metadata["sculpt_report"]
    assert report.gaps == {"d": pytest.approx(2.0)} and not report.faults
    assert report.undercut is not None and not report.undercut

    def never(*_a, **_k):
        raise AssertionError("worked out on the window's thread")

    monkeypatch.setattr(mesh_check, "verify_mesh", never)
    monkeypatch.setattr(S, "sculpt_report", never)
    monkeypatch.setattr(S, "undercuts", never)
    monkeypatch.setattr(S, "contact_gap", never)
    win = _Window([f], {})                              # no source in the window's hands
    win._report_sculpts(mesh)
    assert any("2.00 mm clear of the part and cuts nothing" in line for line in win.said)
    # the verdict: the slot takes the mesh's own
    stub = types.SimpleNamespace(
        _verdict_mesh=None, _mesh_verdict=None, _partition=None,
        _active_is_flat=lambda: False, append_log=said.append,
        _refresh_inspector=lambda: None)
    MainWindow._set_mesh_verdict(stub, mesh)
    assert stub._mesh_verdict is verdict and stub._verdict_mesh is mesh


def test_a_verdict_for_another_body_count_is_not_taken(monkeypatch):
    """A front with separated rims is one body per rim; a verdict worked out
    for one count is not the answer for another."""
    from guildmodel.gui import mesh_build
    from guildmodel.gui.app import MainWindow
    two = types.SimpleNamespace(parts=[object(), object()])
    assert mesh_build.expected_bodies({"mode": "castle", "partition": two}) == 2
    assert mesh_build.expected_bodies({"mode": "temple", "partition": two}) == 1
    assert mesh_build.expected_bodies({"mode": "castle", "partition": None}) == 1
    mesh = to_trimesh(Manifold.cube([40.0, 20.0, 4.0]))
    mesh_build.judge_mesh(mesh, {"mode": "castle", "partition": None}, resolution=0.3)
    assert mesh.metadata["verdict"][1].ok
    stub = types.SimpleNamespace(
        _verdict_mesh=None, _mesh_verdict=None, _partition=two,
        _active_is_flat=lambda: False, append_log=lambda *_a: None,
        _refresh_inspector=lambda: None)
    MainWindow._set_mesh_verdict(stub, mesh)
    assert not stub._mesh_verdict.ok                    # one body where two were meant

