"""What the 3D view holds between one picture and the next (2026-12-05).

Three faults of one kind, each a thing the viewer kept or dropped at the
wrong moment:

* **The ghost.** A part with a mesh embossed on it carries its surface
  without the mesh, drawn all but transparent, for a drag or a drop to land
  on. A tab switch showed the next part's model and left that surface where
  it was: a faint frame front behind every temple, and a drop on the temple
  read the front. The surface now comes and goes with the model it belongs
  to.
* **The blank viewer** (the report's C1). Every change emptied the viewer
  until the new build landed, and put the display mode back to Shaded. The
  part as it last was now stays up while its own build runs; a change of
  part, or a build that ends with nothing, still clears it; the maker's
  display mode comes back with the next model that has edges.
* ***Move on the part* unticked itself** (A4.3 with B2.4). The list of
  meshes was cleared and its row selected again at every change, which told
  the panel the selection had moved and put the drag away. The list's lines
  are now rewritten where they stand, and the overlay is one prepared
  picture a source, posed by a matrix.
"""
import numpy as np
import pytest
import trimesh

from guildmodel.core.project.schema import SculptFeature, SculptMount

pytest.importorskip("PySide6.QtWidgets")
from PySide6.QtWidgets import QWidget                          # noqa: E402

from guildmodel.gui.widgets.viewer_3d import Viewer3D as _Viewer3D  # noqa: E402

_REAL_DRAW_ZERO = _Viewer3D._draw_program_zero                # before any stand-in


class _Actor:
    def __init__(self):
        self.user_matrix = np.eye(4)


class _Plotter(QWidget):
    """Enough of a QtInteractor: actors by name and a count of renders."""

    def __init__(self):
        super().__init__()
        self.actors: dict = {}
        self.renders = 0
        self.renderer = object()
        self.camera = type("Cam", (), {"position": (0.0, 0.0, 100.0)})()
        self.resize(400, 300)

    def clear(self):
        self.actors.clear()

    def add_mesh(self, mesh, name=None, **kw):
        a = _Actor()
        a.data = mesh
        self.actors[name or f"actor{len(self.actors)}"] = a
        return a

    def remove_actor(self, name, render=True, reset_camera=False):
        if isinstance(name, str):
            self.actors.pop(name, None)
        else:                                       # an actor, as pyvista takes too
            self.actors = {k: a for k, a in self.actors.items() if a is not name}

    def reset_camera(self, render=False):
        pass

    def render(self):
        self.renders += 1

    def set_background(self, *a, **k):
        pass

    def enable_anti_aliasing(self):
        pass


@pytest.fixture
def qapp(monkeypatch, tmp_path):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    monkeypatch.setenv("HOME", str(tmp_path))
    from guildmodel.gui import material_store, tool_store
    monkeypatch.setattr(material_store, "_USER", tmp_path / "materials.yaml")
    monkeypatch.setattr(tool_store, "_USER", tmp_path / "tools.yaml")
    from PySide6.QtWidgets import QApplication, QMessageBox
    for name in ("warning", "critical", "information"):
        monkeypatch.setattr(QMessageBox, name, lambda *a, **k: None)
    return QApplication.instance() or QApplication([])


@pytest.fixture
def stand_in(qapp, monkeypatch):
    """Every Viewer3D made in the test draws on the stand-in plotter."""
    from guildmodel.gui.widgets.viewer_3d import Viewer3D

    def fake_ensure(self):
        if self._plotter is None:
            self._plotter = _Plotter()
            self._plotter.installEventFilter(self)
        return True
    monkeypatch.setattr(Viewer3D, "_ensure_plotter", fake_ensure)
    monkeypatch.setattr(Viewer3D, "_safe_render", lambda self: self._plotter.render())
    monkeypatch.setattr(Viewer3D, "_apply_scene_lights", lambda self: None)
    monkeypatch.setattr(Viewer3D, "_draw_program_zero", lambda self, *a, **k: None)
    monkeypatch.setattr(Viewer3D, "_keep_camera", lambda self, *a, **k: True)
    monkeypatch.setattr(Viewer3D, "_camera_snapshot", lambda self: None)
    monkeypatch.setattr(Viewer3D, "_camera_restore", lambda self, cam: None)
    return Viewer3D


@pytest.fixture
def viewer(stand_in):
    v = stand_in()
    v._ensure_plotter()
    return v


def _box(size=(40.0, 20.0, 4.0), at=(0.0, 0.0, 0.0)):
    m = trimesh.creation.box(size)
    m.apply_translation(at)
    return m


EDGES = [np.array([[0.0, 0.0, 0.0], [1.0, 0.0, 0.0]])]


# ------------------------------------------------------------- the viewer

def test_the_pick_surface_comes_and_goes_with_the_model_it_belongs_to(viewer):
    """The ghost: the front's surface stayed in the scene under the temple."""
    v = viewer
    host = _box()
    front = _box()
    front.metadata["sculpt_host"] = host
    v.show_mesh(front)
    assert v._sculpt_host_pv is not None and "sculptHost" in v._plotter.actors
    temple = _box((140.0, 12.0, 4.0))
    v.show_mesh(temple)
    assert v._sculpt_host_pv is None, "another part's surface is still held"
    assert "sculptHost" not in v._plotter.actors, "and still drawn"
    assert v._pick_host() is v._model_actor                  # a drop reads this part
    # back on the front, its own surface again, prepared once
    v.show_mesh(front)
    first = v._sculpt_host_pv
    assert first is not None and "sculptHost" in v._plotter.actors
    again = _box()
    again.metadata["sculpt_host"] = host                     # a rebuild on the kept frame
    v.show_mesh(again)
    assert v._sculpt_host_pv is first


def test_the_display_mode_is_the_makers_through_a_clear_and_a_part_without_edges(viewer):
    v = viewer
    v.show_mesh(_box(), edges=EDGES)
    v.set_display_mode("shaded_hidden")
    assert v.display_mode() == "shaded_hidden"
    v.clear()
    assert not v._display_combo.isEnabled()
    v.show_mesh(_box(), edges=EDGES)
    assert v.display_mode() == "shaded_hidden", "a clear put the display mode back"
    assert v._display_combo.isEnabled()
    assert v._display_combo.currentData() == "shaded_hidden"
    # a part with no edges is drawn shaded and says so, and the choice waits
    v.show_mesh(_box((140.0, 12.0, 4.0)))
    assert v.display_mode() == "shaded" and not v._display_combo.isEnabled()
    assert v._display_combo.currentData() == "shaded"
    v.show_mesh(_box(), edges=EDGES)
    assert v.display_mode() == "shaded_hidden"
    # a choice made is the choice kept
    v.set_display_mode("wireframe")
    v.show_mesh(_box((140.0, 12.0, 4.0)))
    v.show_mesh(_box(), edges=EDGES)
    assert v.display_mode() == "wireframe"


def test_a_model_shown_again_is_not_prepared_again(viewer, monkeypatch):
    """A tab switch, and the push before every flat rebuild, show the very
    mesh the viewer already holds."""
    v = viewer
    made = []
    real = type(v)._polydata

    def counted(mesh, normals=None):
        made.append(mesh)
        return real(mesh, normals)
    monkeypatch.setattr(type(v), "_polydata", staticmethod(counted))
    part = _box()
    v.show_mesh(part)
    v.show_mesh(part, program_zero=(1.0, 2.0, 3.0))
    assert made == [part]
    other = _box()
    v.show_mesh(other)
    assert made == [part, other]
    v.clear()
    v.show_mesh(other)
    assert made == [part, other, other]                      # a cleared viewer holds nothing


def test_the_overlay_is_one_prepared_picture_posed_by_a_matrix(viewer, monkeypatch):
    v = viewer
    made = []
    real = type(v)._polydata

    def counted(mesh, normals=None):
        made.append(mesh)
        return real(mesh, normals)
    monkeypatch.setattr(type(v), "_polydata", staticmethod(counted))
    v.show_mesh(_box())
    made.clear()
    source = trimesh.creation.icosphere(subdivisions=2, radius=3.0)
    T0 = np.eye(4)
    T0[:3, 3] = [5.0, 6.0, 4.0]
    v.show_sculpt_overlay(source, anchor=[5.0, 6.0, 4.0], preview=None, commit=None, pose=T0)
    assert made == [source]
    assert np.allclose(v._plotter.actors["sculptHandle"].user_matrix, T0)
    # moved: the same picture under another matrix
    T1 = T0.copy()
    T1[:3, 3] = [9.0, 6.0, 4.0]
    v.show_sculpt_overlay(source, anchor=[9.0, 6.0, 4.0], preview=None, commit=None, pose=T1)
    assert made == [source], "the overlay was prepared again for a move"
    assert np.allclose(v._plotter.actors["sculptHandle"].user_matrix, T1)
    # a rebuilt model redraws the scene, and the overlay rides along, posed
    v.show_mesh(_box())
    assert v.sculpt_overlay_active
    assert np.allclose(v._plotter.actors["sculptHandle"].user_matrix, T1)
    # put away and taken out again: still the one picture
    v.clear_sculpt_overlay()
    assert not v.sculpt_overlay_active and "sculptHandle" not in v._plotter.actors
    v.show_sculpt_overlay(source, anchor=[9.0, 6.0, 4.0], preview=None, commit=None, pose=T1)
    assert [m for m in made if m is source] == [source]
    # another source is another picture
    other = trimesh.creation.icosphere(subdivisions=1, radius=2.0)
    v.show_sculpt_overlay(other, anchor=[0.0, 0.0, 4.0], preview=None, commit=None, pose=T0)
    assert [m for m in made if m is other] == [other]


def test_a_drag_previews_from_the_pose(viewer, monkeypatch):
    """The preview's matrix is the move from where the mesh sits; under a
    posed picture it is applied after the pose."""
    from PySide6.QtCore import QEvent, QPointF, Qt
    from PySide6.QtGui import QMouseEvent
    v = viewer
    v._model_actor = _Actor()
    source = trimesh.creation.icosphere(subdivisions=2, radius=3.0)
    T0 = np.eye(4)
    T0[:3, 3] = [5.0, 6.0, 4.0]
    hits = {"overlay": ([5.0, 6.0, 4.0], [0, 0, 1]), "model": ([8.0, 6.0, 4.0], [0, 0, 1])}

    def fake_pick(self, x, y, actors):
        key = "overlay" if actors[0] is self._sculpt_actor else "model"
        h = hits[key]
        return np.asarray(h[0], float), np.asarray(h[1], float), actors[0]
    monkeypatch.setattr(type(v), "_pick", fake_pick)

    def preview(point, normal, offset):
        M = np.eye(4)
        M[:3, 3] = [3.0, 0.0, 0.0]                           # three to the right of where it sat
        return M
    v.show_sculpt_overlay(source, anchor=[5.0, 6.0, 4.0], preview=preview,
                          commit=lambda *a: None, pose=T0)

    def mouse(kind, x, y):
        left = Qt.MouseButton.LeftButton
        return QMouseEvent(kind, QPointF(x, y), QPointF(x, y), left,
                           left if kind != QEvent.Type.MouseButtonRelease
                           else Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier)
    assert v.eventFilter(v._plotter, mouse(QEvent.Type.MouseButtonPress, 10, 10)) is True
    assert v.eventFilter(v._plotter, mouse(QEvent.Type.MouseMove, 20, 10)) is True
    assert np.allclose(v._sculpt_actor.user_matrix[:3, 3], [8.0, 6.0, 4.0])


def test_the_ray_is_followed_through_the_part_to_the_face_asked_for():
    """The maker's report of 2026-12-06: a sculpt set to the anterior went
    back to the posterior at the first move in the view from above. The
    drag now follows the cursor's ray to where it crosses the face the
    sculpt keeps to, seen or behind the part; a wall it crosses is never
    that face. VTK's geometry only: no window, no render."""
    import vtk
    data = _Viewer3D._polydata(_box(size=(40.0, 20.0, 4.0)))[0]   # z from -2 to 2
    loc = vtk.vtkStaticCellLocator()
    loc.SetDataSet(data)
    loc.BuildLocator()
    cross = _Viewer3D._face_crossing
    above, below = [3.0, 1.0, 100.0], [3.0, 1.0, -100.0]
    # seen from above: the posterior where the ray goes in, the anterior
    # where it comes out
    p, n = cross(data, loc, above, below, "anterior")
    assert np.allclose(p, [3.0, 1.0, -2.0], atol=1e-5) and np.allclose(n, [0, 0, -1])
    p, n = cross(data, loc, above, below, "posterior")
    assert np.allclose(p, [3.0, 1.0, 2.0], atol=1e-5) and np.allclose(n, [0, 0, 1])
    # seen from below, the same two faces
    p, _ = cross(data, loc, below, above, "posterior")
    assert np.allclose(p, [3.0, 1.0, 2.0], atol=1e-5)
    p, _ = cross(data, loc, below, above, "anterior")
    assert np.allclose(p, [3.0, 1.0, -2.0], atol=1e-5)
    # a slanted ray that goes in at the top and out through the end wall
    # crosses no anterior: no place, and the sculpt stays
    assert cross(data, loc, [15.0, 0.0, 6.0], [30.0, 0.0, -1.0], "anterior") is None
    # a ray beside the part crosses nothing
    assert cross(data, loc, [60.0, 0.0, 100.0], [60.0, 0.0, -100.0], "posterior") is None


def test_a_drag_keeps_to_the_face_it_was_given(viewer, monkeypatch):
    """With a face, each move reads the point on that face through the part
    (`_pick_on_face`), not the surface seen; without one (the rim), the
    surface seen, as before."""
    from PySide6.QtCore import QEvent, QPointF, Qt
    from PySide6.QtGui import QMouseEvent
    v = viewer
    v._model_actor = _Actor()
    source = trimesh.creation.icosphere(subdivisions=2, radius=3.0)
    asked = []

    def fake_pick(self, x, y, actors):
        if actors[0] is self._sculpt_actor:
            return np.array([5.0, 6.0, 0.0]), np.array([0.0, 0.0, -1.0]), actors[0]
        asked.append("seen")
        return np.array([8.0, 6.0, 4.0]), np.array([0.0, 0.0, 1.0]), actors[0]

    def fake_on_face(self, x, y, actor, face):
        asked.append(face)
        return np.array([8.0, 6.0, 0.0]), np.array([0.0, 0.0, -1.0]), actor
    monkeypatch.setattr(type(v), "_pick", fake_pick)
    monkeypatch.setattr(type(v), "_pick_on_face", fake_on_face)
    got = []

    def preview(point, normal, offset):
        got.append((np.asarray(point), np.asarray(normal)))
        return np.eye(4)

    def mouse(kind, x, y):
        left = Qt.MouseButton.LeftButton
        return QMouseEvent(kind, QPointF(x, y), QPointF(x, y), left,
                           left if kind != QEvent.Type.MouseButtonRelease
                           else Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier)
    for face, want in (("anterior", "anterior"), ("posterior", "posterior"), ("rim", "seen")):
        asked.clear()
        got.clear()
        v.show_sculpt_overlay(source, anchor=[5.0, 6.0, 0.0], preview=preview,
                              commit=lambda *a: None, face=face)
        assert v.eventFilter(v._plotter, mouse(QEvent.Type.MouseButtonPress, 10, 10)) is True
        assert v.eventFilter(v._plotter, mouse(QEvent.Type.MouseMove, 20, 10)) is True
        assert v.eventFilter(v._plotter, mouse(QEvent.Type.MouseButtonRelease, 20, 10)) is True
        assert asked == [want], face
        assert len(got) == 1
    v.clear_sculpt_overlay()
    assert v._sculpt_face is None


# ------------------------------------------------------------- the panel

def _feature(i=1, **kw):
    base = dict(id=f"sculpt_{i}", label=f"Crest {i}", source_name="dome.stl",
                source_sha256="a" * 64, triangles=2686,
                mount=SculptMount(face="posterior", point=[1.0, 2.0, 4.0],
                                  normal=[0.0, 0.0, 1.0], overlap_mm=0.05))
    base.update(kw)
    return SculptFeature(**base)


def test_move_on_the_part_stays_ticked_through_the_move_it_makes(qapp):
    from guildmodel.gui.widgets.embossing_group import EmbossingGroup
    g = EmbossingGroup("front")
    g.set_sculpts([_feature(1), _feature(2)])
    asked = []
    g.handle_requested.connect(lambda row, on: asked.append((row, on)))
    g.sculpt_list.setCurrentRow(0)
    g.sc_handle.setChecked(True)
    assert asked == [(0, True)]
    # the window records where the drag let go
    moved = _feature(1, mount=SculptMount(face="posterior", point=[4.0, 2.0, 4.0],
                                          normal=[0.0, 0.0, 1.0], overlap_mm=0.40))
    g.set_sculpt(0, moved)
    assert g.sc_handle.isChecked(), "Move on the part unticked itself after a move"
    assert asked == [(0, True)]
    assert g.sc_overlap.value() == pytest.approx(0.40)       # and the fields follow the record
    # a field turned while the drag is on
    g.sc_spin.setValue(30.0)
    assert g.sc_handle.isChecked() and asked == [(0, True)]
    assert g.sculpts()[0].spin_deg == pytest.approx(30.0)
    g.sc_label.setText("Lion")
    g.sc_label.textEdited.emit("Lion")
    assert g.sc_handle.isChecked() and "Lion" in g.sculpt_list.item(0).text()
    assert g.sculpt_list.currentRow() == 0
    # another row chosen is still the end of the drag
    g.sculpt_list.setCurrentRow(1)
    assert not g.sc_handle.isChecked() and asked[-1] == (0, False)


def test_a_record_set_from_outside_shows_in_every_field(qapp):
    """A drop on a wall changes the face; the box follows without asking for
    the placement again."""
    from guildmodel.gui.widgets.embossing_group import EmbossingGroup
    g = EmbossingGroup("front")
    g.set_sculpts([_feature(1)])
    said = []
    g.mount_changed.connect(lambda *a: said.append(a))
    g.changed.connect(lambda *a: said.append("changed"))
    on_wall = _feature(1, mount=SculptMount(face="rim", point=[60.0, 0.0, 2.0],
                                            normal=[1.0, 0.0, 0.0], overlap_mm=0.05))
    g.set_sculpt(0, on_wall)
    assert g.sc_face.currentIndex() == 2 and not said
    assert "rim" in g.sculpt_list.item(0).text()


# ------------------------------------------------------------- the window

def _line(layer, pts, closed=False):
    return {"kind": "line", "layer": layer, "closed": closed,
            "nodes": [{"x": x, "y": y} for x, y in pts]}


def _gdraw(path):
    """A front and a right temple the window builds."""
    import json
    import xml.etree.ElementTree as ET
    import zipfile
    ns = "http://www.w3.org/2000/svg"
    front = {"mirror": {"enabled": False}, "curves": [
        _line("OUTLINE", [(-60, -20), (60, -20), (60, 20), (-60, 20)], closed=True),
        _line("LENS", [(20, -12), (45, -12), (45, 12), (20, 12)], closed=True),
        _line("LENS", [(-45, -12), (-20, -12), (-20, 12), (-45, 12)], closed=True),
        _line("SCULPT", [(0, -20), (0, 20)]),
        _line("SCULPT", [(30, -20), (30, 20)]),
    ]}
    temple = {"curves": [
        _line("OUTLINE", [(0, -5), (130, -5), (130, 5), (0, 5)], closed=True)]}
    states = {"front": front, "temple_r": temple, "temple_l": {"curves": []},
              "hinge": {"curves": []}}
    ET.register_namespace("", ns)
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("manifest.json", json.dumps({"active_tab": "front"}))
        for tab, st in states.items():
            root = ET.Element(f"{{{ns}}}svg")
            ET.SubElement(root, f"{{{ns}}}metadata").text = json.dumps(st)
            zf.writestr(f"{tab}.svg", ET.tostring(root, xml_declaration=True, encoding="utf-8"))
    return path


def _window(tmp_path):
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


def _built(win, front, temple):
    """Both parts with a model in their caches; the front's carries the
    surface its mesh sits on."""
    host = _box((120.0, 40.0, 4.0), at=(0.0, 0.0, 2.0))
    baked = host.copy()
    baked.metadata["sculpt_host"] = host
    win._workspaces[front].stage_cache[win._workspaces[front].stage] = baked
    win._workspaces[front].mesh_built = True
    flat = _box((130.0, 10.0, 4.0), at=(65.0, 0.0, 2.0))
    win._workspaces[temple].stage_cache["flat"] = flat
    win._workspaces[temple].mesh_built = True
    return host, baked, flat


@pytest.mark.gui
def test_another_parts_pick_surface_is_not_under_this_part(stand_in, tmp_path):
    win, front, temple = _window(tmp_path)
    host, baked, flat = _built(win, front, temple)
    V = win.view3d
    win._activate_workspace(front)
    win._switch_view(1)
    assert V._sculpt_host_pv is not None and "sculptHost" in V._plotter.actors
    assert win._sculpt_host_mesh() is host
    win._activate_workspace(temple)
    win._switch_view(1)
    assert V._model_src is flat
    assert V._sculpt_host_pv is None and "sculptHost" not in V._plotter.actors, \
        "the front's surface is drawn behind the temple"
    assert win._sculpt_host_mesh() is flat
    # a part with nothing built has no surface to read either, not the last part's
    win._stage_cache.clear()
    win._show_active_3d()
    assert win._sculpt_host_mesh() is None
    win._rebuild_timer.stop()


@pytest.mark.gui
def test_the_part_stays_on_screen_while_its_own_build_is_coming(stand_in, tmp_path, monkeypatch):
    win, front, temple = _window(tmp_path)
    host, baked, flat = _built(win, front, temple)
    V = win.view3d
    win._activate_workspace(front)
    win._switch_view(1)
    assert V._model_src is baked
    monkeypatch.setattr(win, "_castle_ready", lambda: True)
    win._on_castle_params_changed()               # the cache is dropped; a build is owed
    assert win._rebuild_timer.isActive() and not win._has_active_3d()
    win._show_active_3d()                         # as the build's start pushes the view
    assert V._model_src is baked and V._model_pv is not None, \
        "the viewer went blank for the rebuild"
    assert win._sculpt_host_mesh() is host        # a drag still reads the part
    # nothing coming: an old picture is not the part
    win._rebuild_timer.stop()
    win._show_active_3d()
    assert V._model_pv is None and win._mesh_verdict is None
    assert win._sculpt_host_mesh() is None


@pytest.mark.gui
def test_a_change_of_part_clears_the_picture_whatever_is_owed(stand_in, tmp_path, monkeypatch):
    win, front, temple = _window(tmp_path)
    host, baked, flat = _built(win, front, temple)
    win._workspaces[temple].stage_cache.clear()   # the temple has no model yet
    V = win.view3d
    win._activate_workspace(front)
    win._switch_view(1)
    assert V._model_src is baked
    win._rebuild_timer.start()                    # a build of the front is owed
    win._activate_workspace(temple)
    win._switch_view(1)
    assert V._model_pv is None, "the front's picture stood under the temple's tab"
    win._rebuild_timer.stop()


@pytest.mark.gui
def test_a_build_that_ends_with_nothing_takes_the_kept_picture_down(stand_in, tmp_path, monkeypatch):
    win, front, temple = _window(tmp_path)
    host, baked, flat = _built(win, front, temple)
    V = win.view3d
    win._activate_workspace(front)
    win._switch_view(1)
    monkeypatch.setattr(win, "_castle_ready", lambda: True)
    win._on_castle_params_changed()
    win._show_active_3d()
    assert V._model_pv is not None                # kept: the build is owed
    # the build has ended (failed, or canceled) and no other follows
    win._rebuild_timer.stop()
    win._settle_kept_picture()
    assert V._model_pv is None
    # while a build of this part is in hand the picture is left alone
    win._stage_cache[win._stage] = baked
    win._show_active_3d()
    win._stage_cache.clear()
    win._rebuild_timer.start()
    win._settle_kept_picture()
    assert V._model_src is baked
    win._rebuild_timer.stop()


@pytest.mark.gui
def test_move_on_the_part_is_still_on_after_the_drop_and_the_rebuild(stand_in, tmp_path, monkeypatch):
    from guildmodel.core.model import build_castle_model, to_trimesh
    from guildmodel.core.model.kernel import surface_z_at
    win, front, temple = _window(tmp_path)
    win._activate_workspace(front)
    assert win._castle_ready()
    host = to_trimesh(build_castle_model(win._partition, win.params.castle_params(), []))
    win._stage_cache[win._stage] = host
    win._switch_view(1)
    V = win.view3d
    dome = trimesh.intersections.slice_mesh_plane(
        trimesh.creation.icosphere(subdivisions=3, radius=3.0),
        plane_normal=[0, 0, 1], plane_origin=[0, 0, 0], cap=True)
    path = tmp_path / "crest.stl"
    path.write_bytes(trimesh.exchange.stl.export_stl(dome))
    z0 = surface_z_at(host, [(-10.0, 16.0)], face="top")[0]
    win._add_sculpt_from_path(str(path), at=(np.array([-10.0, 16.0, z0]),
                                             np.array([0.0, 0.0, 1.0])))
    win.params.sc_handle.setChecked(True)
    assert win._sculpt_handle_row == 0 and V.sculpt_overlay_active
    was = np.array(V._plotter.actors["sculptHandle"].user_matrix)
    win._on_sculpt_dropped(0, np.array([-7.0, 16.0, z0]), np.array([0.0, 0.0, 1.0]),
                           np.zeros(3))
    assert win.params.sc_handle.isChecked(), "Move on the part unticked itself"
    assert win._sculpt_handle_row == 0 and V.sculpt_overlay_active
    now = np.array(V._plotter.actors["sculptHandle"].user_matrix)
    assert np.allclose(now, win.params.sculpt_at(0).transform_matrix())
    assert now[0, 3] == pytest.approx(was[0, 3] + 3.0, abs=1e-6)
    # the rebuild the drop started: its push of the view, then its model
    assert win._rebuild_timer.isActive()
    win._show_active_3d()
    assert V.sculpt_overlay_active and "sculptHandle" in V._plotter.actors
    rebuilt = host.copy()
    rebuilt.metadata["sculpt_host"] = host
    win._stage_cache[win._stage] = rebuilt
    win._show_stage_mesh(rebuilt)
    assert win.params.sc_handle.isChecked() and V.sculpt_overlay_active
    assert np.allclose(V._plotter.actors["sculptHandle"].user_matrix, now)
    win._rebuild_timer.stop()


@pytest.mark.gui
def test_a_change_of_part_puts_the_drag_away(stand_in, tmp_path):
    """Now that *Move on the part* stays on, its overlay must not follow the
    maker to the next part."""
    from guildmodel.core.model import build_castle_model, to_trimesh
    from guildmodel.core.model.kernel import surface_z_at
    win, front, temple = _window(tmp_path)
    _built(win, front, temple)
    win._activate_workspace(front)
    host = to_trimesh(build_castle_model(win._partition, win.params.castle_params(), []))
    win._stage_cache[win._stage] = host
    win._switch_view(1)
    V = win.view3d
    dome = trimesh.intersections.slice_mesh_plane(
        trimesh.creation.icosphere(subdivisions=3, radius=3.0),
        plane_normal=[0, 0, 1], plane_origin=[0, 0, 0], cap=True)
    path = tmp_path / "crest.stl"
    path.write_bytes(trimesh.exchange.stl.export_stl(dome))
    z0 = surface_z_at(host, [(-10.0, 16.0)], face="top")[0]
    win._add_sculpt_from_path(str(path), at=(np.array([-10.0, 16.0, z0]),
                                             np.array([0.0, 0.0, 1.0])))
    win._rebuild_timer.stop()
    win._stage_cache[win._stage] = host
    group = win.params.embossing_front
    group.sc_handle.setChecked(True)
    assert win._sculpt_handle_row == 0 and V.sculpt_overlay_active
    win._activate_workspace(temple)
    win._switch_view(1)
    assert not group.sc_handle.isChecked() and win._sculpt_handle_row is None
    assert not V.sculpt_overlay_active and "sculptHandle" not in V._plotter.actors


# ------------------------------------------- one render a picture (C6, C9)

def _stock(length=150.0, width=50.0, thick=6.0):
    from guildmodel.core.project.schema import StockDefinition
    return StockDefinition(blank_length_mm=length, blank_width_mm=width,
                           blank_thickness_mm=thick, use_pad_block=False)


def test_a_picture_is_rendered_once_with_its_datum(viewer, monkeypatch):
    """C6 of the 2026-12-05 hunt: the program zero rendered on its own after
    the scene had, so every show rendered twice."""
    from guildmodel.gui.widgets import viewer_3d
    monkeypatch.setattr(viewer_3d.Viewer3D, "_draw_program_zero", _REAL_DRAW_ZERO)
    v = viewer
    v.show_mesh(_box(), stock=_stock(), program_zero=(0.0, 0.0, 6.0), edges=EDGES)
    before = v._plotter.renders
    v.show_mesh(_box(), stock=_stock(), program_zero=(1.0, 0.0, 6.0), edges=EDGES)
    assert v._plotter.renders - before == 1
    assert len(v._zero_actors) >= 4                          # the triad was drawn
    # a sidebar change of the datum alone still renders, once
    before = v._plotter.renders
    v.set_program_zero((2.0, 0.0, 6.0), _stock())
    assert v._plotter.renders - before == 1


def test_a_stock_change_moves_the_ghost_and_leaves_the_model(viewer):
    """C6: a stock field redrew the whole scene to move the ghost box, 49 ms
    a step on a front. The ghost's boxes are replaced and the model stays."""
    v = viewer
    v.show_mesh(_box(), stock=_stock(), program_zero=(0.0, 0.0, 6.0))
    model = v._model_actor
    old = list(v._stock_actors)
    assert old and all(a in v._plotter.actors.values() for a in old)
    before = v._plotter.renders
    v.set_stock(_stock(length=170.0), program_zero=(0.0, 0.0, 6.0))
    assert v._plotter.renders - before == 1
    assert v._model_actor is model and model in v._plotter.actors.values()
    assert v._stock_actors and not any(a in v._plotter.actors.values() for a in old)
    box = v._stock_actors[0].data
    assert box.bounds[1] - box.bounds[0] == pytest.approx(170.0)
    assert v._model_stock.blank_length_mm == 170.0           # the next full picture agrees
    # under a formed front there is no stock to move: nothing drawn
    v.show_formed(_box((40.0, 20.0, 8.0)))
    before = v._plotter.renders
    v.set_stock(_stock(length=180.0))
    assert v._plotter.renders == before and v._model_stock.blank_length_mm == 180.0


def test_the_flat_prepared_under_a_formed_front_is_not_rendered(viewer):
    """C9: with Formed or Draft on, a build's flat model was drawn and then
    drawn over at once. Prepared and not drawn, it is still there for
    the ghost beneath and for View Formed off."""
    v = viewer
    v.show_mesh(_box(), stock=_stock())
    v.show_formed(_box((40.0, 20.0, 8.0)))
    before = v._plotter.renders
    rebuilt = _box((42.0, 20.0, 4.0))
    v.show_mesh(rebuilt, stock=_stock(), render=False)
    assert v._plotter.renders == before
    assert v._model_src is rebuilt and v._model_pv is not None
    v.show_formed(_box((42.0, 20.0, 8.0)))
    assert v._plotter.renders - before == 1
    v.show_flat()
    assert v._plotter.actors["model"].data is v._model_pv


def test_a_playback_tick_recolors_what_it_cut_and_the_colors_are_the_whole_blocks(viewer):
    """C8 of the 2026-12-05 hunt: every tick of a simulation recolored the
    whole grid, 15.2 ms of a 19.7 ms tick on a front. Only the points whose
    height or undercut changed are recolored, and the block's colors are
    what a whole recolor gives, tick after tick."""
    import time
    from types import SimpleNamespace

    import pyvista as pv
    v = viewer
    rows, cols = 500, 1500                                   # a front at 0.1 mm
    n = rows * cols
    rng = np.random.default_rng(4)
    yy, xx = np.mgrid[0:rows, 0:cols]
    top = np.full(n, 6.0)
    pts = np.column_stack([xx.ravel() * 0.1, yy.ravel() * 0.1, top])
    pts = np.vstack([pts, pts[:cols] * [1.0, 1.0, 0.0]])     # a wall's points below the sheet
    stock = SimpleNamespace(count=np.ones((rows, cols), dtype=np.int32))
    stock.undercut = lambda: stock.count > 1
    v._plan = SimpleNamespace(stock=stock)
    v._removal_grid = pv.PolyData(pts)
    v._removal_n = n
    v._removal_zmax = 6.0
    v._removal_grid["colors"] = v._block_colors(v._plan)
    v._colored_under = stock.undercut().ravel().copy()

    def whole():
        return v._block_colors(v._plan)
    floor = top.copy()
    took = []
    for tick in range(6):
        r0, c0 = rng.integers(0, rows - 20), rng.integers(0, cols - 60)
        cut = np.zeros((rows, cols), dtype=bool)
        cut[r0:r0 + 20, c0:c0 + 60] = True                     # a pass of the tool
        floor = np.where(cut.ravel(), np.minimum(floor, rng.uniform(1.0, 5.0)), floor)
        if tick == 3:
            stock.count[r0, c0 + 70] = 2                      # an undercut, its top unchanged
        t0 = time.perf_counter()
        v._recolor_top(floor)
        took.append(time.perf_counter() - t0)
        assert np.array_equal(np.asarray(v._removal_grid["colors"]), whole())
        assert np.array_equal(np.asarray(v._removal_grid.points[:n, 2]), floor)
    t0 = time.perf_counter()
    whole()
    full = time.perf_counter() - t0
    assert min(took) < full / 3.0, (took, full)


def test_a_build_in_hand_is_shown_in_the_viewer_and_costs_no_render(viewer):
    """C13 of the 2026-12-05 hunt: only the status bar said a build was
    running, while the picture kept from before it stayed up. The viewer
    says so beside the picture's own label, and saying it draws nothing."""
    v = viewer
    v.show_mesh(_box(), stock=_stock())
    assert v._build_lbl.isHidden()
    before = v._plotter.renders
    v.set_building(True)
    assert not v._build_lbl.isHidden() and v._build_lbl.text()
    v.set_building(False)
    assert v._build_lbl.isHidden()
    assert v._plotter.renders == before


@pytest.mark.gui
def test_a_stock_drag_moves_the_ghost_and_the_build_cue_follows_the_thread(stand_in, tmp_path,
                                                                          monkeypatch):
    """C13 of the 2026-12-05 hunt, in the window: a Stock handle held moves
    the ghost box and leaves the stored program, the limits and the unsaved
    mark for the settled value; and the viewer's build cue is lit when a
    build is stamped and put out when its thread ends with none after it."""
    win, front, temple = _window(tmp_path)
    host, baked, flat = _built(win, front, temple)
    V = win.view3d
    win._activate_workspace(front)
    win._switch_view(1)
    gen = getattr(win, "_program_gen", 0)
    dirty = win.isWindowModified()
    s = win.params.blank_length
    s.slider.sliderPressed.emit()
    s.slider.setValue(s.slider.value() + 50)
    held = s.value()
    box = V._stock_actors[0].data
    assert box.bounds[1] - box.bounds[0] == pytest.approx(held)
    assert getattr(win, "_program_gen", 0) == gen and win.isWindowModified() == dirty
    s.slider.sliderReleased.emit()
    assert win._program_gen == gen + 1                  # the settled value, once
    # the cue
    class _Thread:
        def __init__(self, running):
            self.running = running
        def isRunning(self):
            return self.running
        def wait(self, ms):
            return True
        finished = None
    class _Worker:
        pass
    monkeypatch.setattr(win, "_drain_pending_rebuild", lambda: None)
    t = _Thread(True)
    t.finished = type("S", (), {"connect": lambda self, f: None})()
    win._mesh_thread = t
    win._stamp_build(_Worker(), t)
    assert not V._build_lbl.isHidden()
    t.running = False
    win._on_mesh_thread_finished(t)
    assert V._build_lbl.isHidden()
    win._rebuild_timer.stop()


def test_the_finished_solid_is_the_one_the_worker_made_and_a_pause_partway_contours(viewer,
                                                                                    monkeypatch):
    """C8 of the 2026-12-05 hunt, its second half: the finished stock was
    contoured on the window's thread as a simulation landed (502 ms of a
    front's 841). At rest the viewer draws the surface the worker made with
    the plan; a pause partway still contours the stock as it stands."""
    from guildmodel.core.stock import DexelStock, Run, ToolShape
    from guildmodel.core.stock import surface as surface_mod
    from guildmodel.core.stock.playback import build_stock_plan, prepare_rest_solid
    groove = ToolShape.from_tool(dict(type="groove", radius_mm=2.75, flute_length_mm=2.0,
                                      groove_depth_mm=0.75, groove_width_mm=2.0,
                                      neck_diameter_mm=3.5))
    stock = DexelStock.from_box(-5, -5, 5, 5, 0.0, 6.0, 0.25)
    run = Run("Lens Groove", "groove_drageoir", True, 300.0,
              [(0, 0, 2.0, 0), (0.5, 0, 2.0, 0)])
    plan = build_stock_plan([(run, groove)], stock, keyframes=2)
    prepare_rest_solid(plan)
    made = plan.rest_solid
    assert made is not None
    contoured = []
    real = surface_mod.solid_surface
    monkeypatch.setattr(surface_mod, "solid_surface",
                        lambda st: contoured.append(st) or real(st))
    v = viewer
    monkeypatch.setattr(v, "_update_cut_tool_at", lambda pos: None)   # no cutter here
    v._mode = "sim"
    v.set_plan(plan)
    assert v._solid_actor is not None and v._solid_actor.data is made
    assert contoured == []
    v._on_scrub(plan.n_positions // 2)                       # a pause partway
    v._render_pos(v._play_pos, solid=True)
    assert len(contoured) == 1 and v._solid_actor.data is not made
