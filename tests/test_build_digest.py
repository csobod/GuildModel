"""A part is built once for one state (2026-12-05, the report's C3 and C4).

`gui/mesh_build.spec_digest` says what a build is made from. Two specs with
one digest build the same mesh, so the window can tell a change that needs
a build from one that does not:

* A temple or a template keeps its cutting settings on the same record as
  its shape. Every one of them (hand allowance, a tool, the tip bend) used
  to rebuild the solid: 2.5 s a step on an engraved temple, 1.6 s of it with
  the window dead. The digest leaves out the fields no builder reads, and
  the tests here build the part both ways to prove each of them.
* A state already built is not built again: a step up and back down inside
  the wait, or the release of a drag whose last build already had the final
  value.
"""
import numpy as np
import pytest
import trimesh
from shapely.geometry import Polygon, box

from guildmodel.core.project.schema import (BaseCurveBlockParams, CastleParams,
                                            HoldingParams, TempleParams, TipBendParams)
from guildmodel.gui import mesh_build
from guildmodel.gui.mesh_build import (BLOCK_CAM_ONLY, TEMPLE_CAM_ONLY, build_component_mesh,
                                       spec_digest)


def _temple_spec(**fields):
    outline = Polygon([(0, -5), (120, -4), (135, -2), (135, 2), (120, 4), (0, 5)])
    hinge = [box(4.0, -2.0, 12.0, 2.0)]
    engraving = [np.array([[40.0, -1.0], [60.0, -1.0], [60.0, 1.0], [40.0, 1.0], [40.0, -1.0]])]
    return {"mode": "temple", "outline": outline, "temple": TempleParams(**fields),
            "hinge": hinge, "inlay": [], "engraving": engraving, "graphics": [],
            "sculpt_sources": {}}


def _block_spec(**fields):
    lens = Polygon([(0, 0), (50, 0), (52, 20), (48, 38), (2, 38), (-2, 20)])
    return {"mode": "block", "lens": lens, "block": BaseCurveBlockParams(**fields)}


#: Another value for every field the digest leaves out.
TEMPLE_OTHER = {
    "engrave_stepdown_mm": 0.25, "engrave_tool": "another_bit", "hinge_tool": "flat_1mm",
    "profile_tool": "flat_2mm", "emboss_tool": "ball_2mm", "onion_skin_mm": 0.8,
    "hand_finishing_allowance_mm": 0.3, "holding": HoldingParams(strategy="tabs"),
    "fixture_zone": "temple_left",
    "tip_bend": TipBendParams(length_to_bend_mm=88.0, drop_angle_deg=30.0),
}
BLOCK_OTHER = {
    "material": "aluminum", "profile_tool": "flat_2mm", "onion_skin_mm": 0.8,
    "hand_finishing_allowance_mm": 0.3, "holding": HoldingParams(strategy="tabs"),
    "drill_tool": "another_drill", "peck_depth_mm": 0.75, "drill_breakthrough_mm": 2.0,
    "fixture_zone": "bc_template_left",
}


def test_every_field_left_out_has_another_value_here():
    """A field added to a list must be proved by the builds below."""
    assert set(TEMPLE_OTHER) == set(TEMPLE_CAM_ONLY)
    assert set(BLOCK_OTHER) == set(BLOCK_CAM_ONLY)
    assert TEMPLE_CAM_ONLY <= set(TempleParams.model_fields)
    assert BLOCK_CAM_ONLY <= set(BaseCurveBlockParams.model_fields)


def _same_mesh(a, b) -> bool:
    return (np.array_equal(a.vertices, b.vertices) and np.array_equal(a.faces, b.faces))


@pytest.mark.parametrize("field", sorted(TEMPLE_OTHER))
def test_a_temple_field_the_digest_leaves_out_builds_the_same_temple(field):
    base = _temple_spec()
    other = _temple_spec(**{field: TEMPLE_OTHER[field]})
    assert getattr(other["temple"], field) != getattr(base["temple"], field)
    assert spec_digest(other, resolution=0.4) == spec_digest(base, resolution=0.4)
    a, _, guide_a = build_component_mesh(base, resolution=0.4)
    b, _, guide_b = build_component_mesh(other, resolution=0.4)
    assert _same_mesh(a, b) and guide_a == guide_b


@pytest.mark.parametrize("field", sorted(BLOCK_OTHER))
def test_a_template_field_the_digest_leaves_out_builds_the_same_template(field):
    base = _block_spec()
    other = _block_spec(**{field: BLOCK_OTHER[field]})
    assert getattr(other["block"], field) != getattr(base["block"], field)
    assert spec_digest(other, resolution=0.4) == spec_digest(base, resolution=0.4)
    a, _, _ = build_component_mesh(base, resolution=0.4)
    b, _, _ = build_component_mesh(other, resolution=0.4)
    assert _same_mesh(a, b)


def test_whatever_shapes_a_flat_part_changes_its_digest():
    base = spec_digest(_temple_spec(), resolution=0.3)
    assert base is not None and base == spec_digest(_temple_spec(), resolution=0.3)
    for field, value in (("blank_length_mm", 160.0), ("blank_width_mm", 25.0),
                         ("blank_thickness_mm", 5.0), ("hinge_pocket_depth_mm", 1.4),
                         ("hinge_pocket_angle_deg", 3.0), ("engrave_depth_mm", 0.5),
                         ("engrave_centerline", False), ("snap_to_blank_end", False),
                         ("stock_side", "left"), ("origin_from_drawing", False),
                         ("core_guide_width_mm", 1.5), ("core_guide_length_mm", 120.0)):
        assert spec_digest(_temple_spec(**{field: value}), resolution=0.3) != base, field
    assert spec_digest(_temple_spec(), resolution=0.2) != base
    moved = _temple_spec()
    moved["hinge"] = [box(5.0, -2.0, 13.0, 2.0)]
    assert spec_digest(moved, resolution=0.3) != base
    drawn = _temple_spec()
    drawn["engraving"] = [drawn["engraving"][0] + [1.0, 0.0]]
    assert spec_digest(drawn, resolution=0.3) != base
    logo = _temple_spec()
    logo["graphics"] = [np.array([[70.0, 0.0], [72.0, 1.0], [74.0, 0.0]])]
    assert spec_digest(logo, resolution=0.3) != base
    meshed = _temple_spec()
    meshed["sculpt_sources"] = {"a" * 64: b"stl"}
    assert spec_digest(meshed, resolution=0.3) != base
    other_outline = _temple_spec()
    other_outline["outline"] = other_outline["outline"].buffer(0.1)
    assert spec_digest(other_outline, resolution=0.3) != base
    # a template
    block = spec_digest(_block_spec(), resolution=0.3)
    assert block == spec_digest(_block_spec(), resolution=0.3) and block != base
    for field, value in (("blank_thickness_mm", 6.0), ("hole_count", 2),
                         ("hole_spacing_mm", 12.0), ("hole_diameter_mm", 5.0),
                         ("hole_arrangement", "triangle"), ("blank_length_mm", 80.0)):
        assert spec_digest(_block_spec(**{field: value}), resolution=0.3) != block, field


def test_a_fronts_digest_is_everything_its_build_is_given():
    part = object()
    spec = {"mode": "castle", "partition": part, "castle": CastleParams(),
            "hinge": [box(0, 0, 2, 2)], "inlay": [], "stage": "pockets", "sculpt_sources": {}}
    base = spec_digest(spec, resolution=0.3, kernel="mesh")
    assert base is not None
    assert base == spec_digest(dict(spec), resolution=0.3, kernel="mesh")
    assert spec_digest(spec, resolution=0.3, kernel="brep") != base
    assert spec_digest(spec, resolution=0.2, kernel="mesh") != base
    assert spec_digest(dict(spec, stage="terraces"), resolution=0.3, kernel="mesh") != base
    assert spec_digest(dict(spec, partition=object()), resolution=0.3, kernel="mesh") != base
    assert spec_digest(dict(spec, castle=CastleParams(hinge_pocket_depth_mm=1.5)),
                       resolution=0.3, kernel="mesh") != base
    assert spec_digest(dict(spec, hinge=[box(0, 0, 2, 3)]), resolution=0.3, kernel="mesh") != base
    # what cannot be said is not guessed: nothing is skipped on a None
    assert spec_digest({"mode": "castle"}, resolution=0.3) is None
    assert spec_digest({"mode": "temple", "temple": object()}, resolution=0.3) is None


# ------------------------------------------------------------- the window

def _line(layer, pts, closed=False):
    return {"kind": "line", "layer": layer, "closed": closed,
            "nodes": [{"x": x, "y": y} for x, y in pts]}


def _gdraw(path):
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


def _window(monkeypatch, tmp_path):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    monkeypatch.setenv("HOME", str(tmp_path))
    from PySide6.QtWidgets import QApplication, QMessageBox
    QApplication.instance() or QApplication([])
    for name in ("warning", "critical", "information"):
        monkeypatch.setattr(QMessageBox, name, lambda *a, **k: None)
    from guildmodel.core.project.schema import ComponentKind as K
    from guildmodel.gui.app import MainWindow
    try:
        win = MainWindow()
    except Exception as exc:                                   # pragma: no cover
        pytest.skip(f"no usable Qt/VTK platform: {exc}")
    for name in ("show_mesh", "show_flat", "clear", "set_program_zero"):
        monkeypatch.setattr(win.view3d, name, lambda *a, **k: None)
    win._load_model(_gdraw(tmp_path / "m.gdraw"))
    front = next(i for i, w in enumerate(win._workspaces) if w.kind == K.FRAME_FRONT)
    temple = next(i for i, w in enumerate(win._workspaces) if w.kind == K.TEMPLE_RIGHT)
    started = []
    monkeypatch.setattr(win, "_start_flat_build", lambda *a, **k: started.append("flat"))
    return win, front, temple, started


def _a_built_temple(win, temple):
    win._activate_workspace(temple)
    win._switch_view(1)
    mesh = trimesh.creation.box([130.0, 10.0, 4.0])
    mesh.metadata["built_from"] = win._build_digest()
    assert mesh.metadata["built_from"] is not None
    win._stage_cache["flat"] = mesh
    win._mesh_built = True
    win._rebuild_timer.stop()
    return mesh


@pytest.mark.gui
def test_a_cutting_setting_on_a_temple_builds_nothing(tmp_path, monkeypatch):
    win, front, temple, started = _window(monkeypatch, tmp_path)
    _a_built_temple(win, temple)
    win.params.hand_allowance.setValue(win.params.hand_allowance.value() + 0.1)
    win.params.onion_skin.setValue(win.params.onion_skin.value() + 0.1)
    win.params.temple_bend_angle.setValue(win.params.temple_bend_angle.value() + 2.0)
    win.params.temple_engrave_stepdown.setValue(win.params.temple_engrave_stepdown.value() + 0.1)
    assert not win._rebuild_timer.isActive(), "a cutting setting asked for a rebuild"
    # a setting that shapes the temple still does
    win.params.temple_blank_thickness.setValue(win.params.temple_blank_thickness.value() + 1.0)
    assert win._rebuild_timer.isActive()
    win._rebuild_timer.stop()


@pytest.mark.gui
def test_a_step_up_and_back_down_builds_nothing(tmp_path, monkeypatch):
    win, front, temple, started = _window(monkeypatch, tmp_path)
    _a_built_temple(win, temple)
    was = win.params.temple_blank_thickness.value()
    win.params.temple_blank_thickness.setValue(was + 1.0)
    win.params.temple_blank_thickness.setValue(was)
    win._rebuild_timer.stop()
    win._start_mesh_build()                       # as the wait's end does
    assert started == [], "the state on screen was built again"
    win.params.temple_blank_thickness.setValue(was + 1.0)
    win._rebuild_timer.stop()
    win._start_mesh_build()
    assert started == ["flat"]


@pytest.mark.gui
def test_a_drags_release_does_not_build_what_just_landed(tmp_path, monkeypatch):
    """The front: the settled value drops the caches, and the build that
    landed a moment before was already of that value."""
    win, front, temple, started = _window(monkeypatch, tmp_path)
    win._activate_workspace(front)
    win._switch_view(1)
    assert win._castle_ready()
    digest = win._build_digest()
    assert digest is not None
    landed = trimesh.creation.box([120.0, 40.0, 4.0])
    worker = type("W", (), {})()
    worker._design_token, worker._design_ws = win._design_token, win._active_ws
    worker._spec_digest = digest
    win._mesh_worker = worker
    monkeypatch.setattr(win, "_report_sculpts", lambda *a, **k: None)
    win._on_mesh_finished(landed, win._stage, None)
    assert landed.metadata["built_from"] == digest
    made = []
    from guildmodel.gui import app as app_mod
    monkeypatch.setattr(app_mod, "MeshWorker",
                        lambda *a, **k: made.append(1) or (_ for _ in ()).throw(RuntimeError))
    win._on_castle_params_changed()               # the release: caches dropped
    assert not win._has_active_3d()
    win._rebuild_timer.stop()
    win._start_mesh_build()
    assert made == [] and win._stage_cache.get(win._stage) is landed
    assert win._mesh_built
    # a value that did move is built
    win.params.hinge_pocket_depth.setValue(win.params.hinge_pocket_depth.value() + 0.2)
    win._rebuild_timer.stop()
    with pytest.raises(RuntimeError):
        win._start_mesh_build()
    assert made == [1]


@pytest.mark.gui
def test_a_flat_part_changed_out_of_sight_is_built_when_it_is_shown(tmp_path, monkeypatch):
    """A temple's blank changed in the 2D view started no build and left the
    old model in the cache; the 3D view then showed it as the part."""
    win, front, temple, started = _window(monkeypatch, tmp_path)
    _a_built_temple(win, temple)
    win._switch_view(0)
    win.params.temple_blank_thickness.setValue(win.params.temple_blank_thickness.value() + 1.0)
    assert not win._rebuild_timer.isActive()      # nobody is looking
    win._switch_view(1)
    assert win._rebuild_timer.isActive(), "the stale model was shown and left"
    win._rebuild_timer.stop()
