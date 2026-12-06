"""The interactive worktable: a user-defined bed from DXF (BUILDPLAN M7.4).

A bed drawn in CAD is polygonized into candidate regions the maker tags by role
(frame-front / temple R-L / base-curve R-L / keep-out); the built-in Guild fixture
loads into the same `Worktable` model as the default bed, and bridges back onto the
M6.5 layout machinery via `to_fixture_dict()` so nesting/clearance keep working.
These tests cover the DXF intake, tag/untag, the fixture equivalence, and both the
`.bed` and `.gmodel` round-trips.
"""
from pathlib import Path

import pytest
import yaml

from guildmodel.core.project.schema import (
    BedRole, ProjectSchema, Worktable, WorktableZone, kind_for_role,
    role_for_kind, ComponentKind,
)
from guildmodel.core.cam.worktable import (
    WorktableError, build_worktable_from_dxf, clear_user_default_bed,
    default_worktable, load_bed, load_user_default_bed, polygonize_bed,
    read_bed_linework, save_bed, save_user_default_bed, startup_worktable,
    user_default_bed_path,
)
from guildmodel.core.cam.layout import (
    BedPart, nest_components_on_worktable, ops_bbox_center,
    place_ops_at_polygon_zone, worktable_clearance_violations,
)
from guildmodel.core.cam.castle_ops import CamOp

ROOT = Path(__file__).parents[1]
CONFIG = ROOT / "src" / "guildmodel" / "config"
FIXTURE = yaml.safe_load((CONFIG / "fixtures" / "guild_cnc.yaml").read_text())
TOOLS = yaml.safe_load((CONFIG / "tools.yaml").read_text())


# ------------------------------------------------------------------ DXF intake

def _bed_dxf(path: Path) -> Path:
    """A tiny synthetic bed: two rectangular blank zones + two screw circles."""
    import ezdxf
    doc = ezdxf.new("R2000")
    msp = doc.modelspace()
    # frame zone 10..180 x, 100..185 y; temple zone 10..180 x, 50..80 y
    msp.add_lwpolyline([(10, 100), (180, 100), (180, 185), (10, 185)], close=True)
    msp.add_lwpolyline([(10, 50), (180, 50), (180, 80), (10, 80)], close=True)
    # two hold-down screws (circles)
    msp.add_circle((95, 92), 5.0)
    msp.add_circle((95, 40), 5.0)
    doc.saveas(path)
    return path


def test_read_bed_linework_collects_polylines_and_circles(tmp_path):
    segs, circles = read_bed_linework(_bed_dxf(tmp_path / "bed.dxf"))
    assert len(segs) == 2                       # two closed rectangles
    assert len(circles) == 2                    # two screw circles
    assert all(r == pytest.approx(5.0) for _, _, r in circles)


def test_polygonize_bed_yields_regions_with_circle_radii(tmp_path):
    segs, circles = read_bed_linework(_bed_dxf(tmp_path / "bed.dxf"))
    faces = polygonize_bed(segs, circles)
    assert len(faces) == 4                       # 2 rectangles + 2 circles
    radii = sorted(r for _, r in faces if r is not None)
    assert radii == pytest.approx([5.0, 5.0])    # the two circles carry a radius
    assert sum(1 for _, r in faces if r is None) == 2   # rectangles: polygon-only


def test_build_worktable_from_dxf_is_all_untagged(tmp_path):
    wt = build_worktable_from_dxf(_bed_dxf(tmp_path / "bed.dxf"))
    assert len(wt.zones) == 4
    assert wt.untagged() == wt.zones             # nothing tagged on import
    assert wt.placement_zones() == []
    assert wt.keep_outs() == []
    assert wt.source_dxf == "bed.dxf"
    # work area spans the geometry's positive quadrant
    assert wt.work_area_width_mm == pytest.approx(180.0)
    assert wt.work_area_height_mm == pytest.approx(185.0)


def _bed_dxf_with_outline(path: Path) -> Path:
    """A bed with an outer outline enclosing two inner region rectangles."""
    import ezdxf
    doc = ezdxf.new("R2000")
    msp = doc.modelspace()
    msp.add_lwpolyline([(0, 0), (300, 0), (300, 200), (0, 200)], close=True)   # bed outline
    msp.add_lwpolyline([(20, 110), (180, 110), (180, 185), (20, 185)], close=True)
    msp.add_lwpolyline([(20, 20), (180, 20), (180, 80), (20, 80)], close=True)
    doc.saveas(path)
    return path


def test_outer_outline_becomes_the_work_envelope_not_a_region(tmp_path):
    """An enclosing bed outline defines the work area; only the inner loops are
    taggable regions (the perimeter is not a confusing 'matrix' face)."""
    wt = build_worktable_from_dxf(_bed_dxf_with_outline(tmp_path / "bed.dxf"))
    assert len(wt.zones) == 2                     # the two inner rectangles only
    assert wt.work_area_width_mm == pytest.approx(300.0)
    assert wt.work_area_height_mm == pytest.approx(200.0)
    # none of the retained regions spans the whole bed
    for z in wt.zones:
        assert z.width() < 300.0 and z.height() < 200.0


def test_disjoint_regions_keep_every_face(tmp_path):
    """Without an enclosing outline, no face is stripped (every region stays)."""
    wt = build_worktable_from_dxf(_bed_dxf(tmp_path / "bed.dxf"))
    assert len(wt.zones) == 4                     # 2 rectangles + 2 screws, all kept


def _bed_dxf_from_fusion(path: Path) -> Path:
    """A bed as Fusion exports it (a maker's, 2026-11-05): loose LINEs whose
    shared corner is written two ways, a reference line that stops short of a
    zone's sides, and a screw hole as three ARCs."""
    import ezdxf
    doc = ezdxf.new("R2010")
    msp = doc.modelspace()
    x0, x1 = -83.49999999999997, 86.50000000000003
    lo, lo_ = 70.78427124739899, 70.784271247399      # the one corner, twice
    hi = 95.784271247399
    msp.add_line((x0, lo), (x0, hi))
    msp.add_line((x1, hi), (x1, lo_))
    msp.add_line((x1, lo), (x0, lo))
    msp.add_line((x0, hi), (x1, hi))
    # a line across the zone 0.25 mm in, its ends 1e-14 short of the sides
    msp.add_line((-83.49999999999999, 71.0342712474), (86.5, 71.0342712474))
    for a0, a1 in ((2.29e-12, 119.9999999999978), (120.0000000000025, 239.9999999999977),
                   (240.0000000000026, 359.9999999999975)):
        msp.add_arc((75.0, 0.0), 3.2, a0, a1)
    doc.saveas(path)
    return path


def test_a_corner_written_two_ways_still_closes_its_zone(tmp_path):
    """The temple zone that never appeared: polygonize joins only identical
    points, so a 1e-14 mm gap at one corner dropped the whole region."""
    wt = build_worktable_from_dxf(_bed_dxf_from_fusion(tmp_path / "bed.dxf"))
    zones = sorted(wt.zones, key=lambda z: z.area())
    assert len(zones) == 2
    hole, temple = zones
    assert temple.area() == pytest.approx(170.0 * 25.0)
    # the line stopping short of the sides stays a dangle: the zone is whole
    assert temple.bbox() == pytest.approx((-83.5, 70.7843, 86.5, 95.7843), abs=1e-3)
    # the three arcs close into the screw hole
    assert hole.center() == pytest.approx((75.0, 0.0), abs=0.05)
    assert hole.width() == pytest.approx(6.4, abs=0.1)


def test_welding_leaves_distinct_ends_apart():
    """Two ends 0.05 mm apart are two points, and a segment welded to a point
    is dropped rather than handed to polygonize."""
    from guildmodel.core.cam.worktable import _weld_ends
    a = [(0.0, 0.0), (10.0, 0.0)]
    b = [(10.05, 0.0), (20.0, 0.0)]
    stub = [(20.0, 0.0), (20.0 + 1e-9, 0.0)]
    out = _weld_ends([a, b, stub])
    assert out[0][-1] == (10.0, 0.0) and out[1][0] == (10.05, 0.0)
    assert len(out) == 2


def test_empty_dxf_raises(tmp_path):
    import ezdxf
    p = tmp_path / "empty.dxf"
    ezdxf.new("R2000").saveas(p)
    with pytest.raises(WorktableError):
        build_worktable_from_dxf(p)


# ------------------------------------------------------------------ tagging

def test_tag_and_untag_round_trip(tmp_path):
    wt = build_worktable_from_dxf(_bed_dxf(tmp_path / "bed.dxf"))
    first = wt.zones[0].id
    wt.set_role(first, BedRole.FRAME_FRONT)
    assert wt.zone(first).role is BedRole.FRAME_FRONT
    assert wt.zone(first).label == "Frame Front"
    assert wt.zone(first) in wt.placement_zones()
    # re-tag as keep-out, then clear
    wt.set_role(first, BedRole.KEEP_OUT)
    assert wt.zone(first) in wt.keep_outs()
    assert wt.zone(first) not in wt.placement_zones()
    wt.set_role(first, BedRole.UNASSIGNED)
    assert wt.zone(first) in wt.untagged()


def test_role_kind_mapping_is_consistent():
    for kind in ComponentKind:
        role = role_for_kind(kind)
        assert role.value == kind.value
        assert kind_for_role(role) is kind
    assert kind_for_role(BedRole.KEEP_OUT) is None
    assert kind_for_role(BedRole.UNASSIGNED) is None


# ------------------------------------------------------------------ default bed

def test_default_worktable_matches_the_guild_fixture():
    wt = default_worktable()
    assert len(wt.placement_zones()) == 5        # front + 2 temples + 2 bc templates
    assert len(wt.keep_outs()) == 24             # the hold-down screws
    assert {z.role for z in wt.placement_zones()} == {
        BedRole.FRAME_FRONT, BedRole.TEMPLE_RIGHT, BedRole.TEMPLE_LEFT,
        BedRole.BASE_CURVE_RIGHT, BedRole.BASE_CURVE_LEFT,
    }
    # screw rings carry the fixture radius
    assert all(z.radius_mm == pytest.approx(5.0) for z in wt.keep_outs())
    # a zone's bbox reproduces the fixture rectangle
    front = wt.zone("front")
    fz = FIXTURE["blank_zones"]["front"]
    x0, y0, x1, y1 = front.bbox()
    assert (x0, y0) == pytest.approx((fz["x_mm"], fz["y_mm"]))
    assert (x1 - x0, y1 - y0) == pytest.approx((fz["width_mm"], fz["height_mm"]))
    # front-zone pass-through keys survive (two-sided flip axis + nosepad sub-zone)
    assert front.extra["flip_axis_x_mm"] == pytest.approx(fz["flip_axis_x_mm"])
    assert "nosepad_sub_zone" in front.extra
    assert front.stock_thickness_mm == pytest.approx(6.0)


def test_to_fixture_dict_reproduces_zones_and_screws():
    wt = Worktable.from_fixture_dict(FIXTURE)
    derived = wt.to_fixture_dict()
    # same blank-zone keys + geometry as the YAML fixture
    assert set(derived["blank_zones"]) == set(FIXTURE["blank_zones"])
    for key, z in FIXTURE["blank_zones"].items():
        d = derived["blank_zones"][key]
        for f in ("x_mm", "y_mm", "width_mm", "height_mm"):
            assert d[f] == pytest.approx(z[f])
    # screws + radius reproduce
    assert len(derived["hold_down_screws"]) == len(FIXTURE["hold_down_screws"])
    assert derived["hold_down_screw_radius_mm"] == pytest.approx(5.0)
    orig = sorted((s["x"], s["y"]) for s in FIXTURE["hold_down_screws"])
    got = sorted((s["x"], s["y"]) for s in derived["hold_down_screws"])
    for (ox, oy), (gx, gy) in zip(orig, got):
        assert (gx, gy) == pytest.approx((ox, oy))


def test_the_worktable_places_and_checks_where_the_fixture_did():
    """The bed built from the fixture dict places a part on the fixture's zone
    center and flags a cutting point parked on a screw — what the M6.5 fixture
    helpers did until M20 retired them for the tagged bed."""
    bed = Worktable.from_fixture_dict(FIXTURE)
    z = FIXTURE["blank_zones"]["front"]
    fixture_center = (z["x_mm"] + z["width_mm"] / 2.0, z["y_mm"] + z["height_mm"] / 2.0)
    assert bed.zone("front").bbox_center() == pytest.approx(fixture_center)

    op = CamOp("P", paths=[[(0.0, 0.0, 0.0), (20.0, 10.0, 0.0)]],
               tool={**TOOLS["flat_3175"], "name": "flat_3175"})
    placed, (dx, dy) = place_ops_at_polygon_zone([op], bed.zone("front"))
    assert ops_bbox_center(placed) == pytest.approx(fixture_center)
    nest = nest_components_on_worktable(
        [BedPart("frame_front", "Frame", "", [op], set(), set())], bed)
    assert (nest.placements[0].dx, nest.placements[0].dy) == pytest.approx((dx, dy), abs=1e-3)

    # a cutting point parked on a screw is flagged
    near = CamOp("Cut", paths=[[(126.146, 180.273, 0.0)]],   # a front screw center
                 tool={**TOOLS["flat_3175"], "name": "flat_3175"})
    assert worktable_clearance_violations([near], bed) != []


# ------------------------------------------------------------------ persistence

def test_bed_yaml_round_trip(tmp_path):
    wt = default_worktable()
    p = tmp_path / "guild.bed"
    save_bed(wt, p)
    back = load_bed(p)
    assert back.name == wt.name
    assert len(back.zones) == len(wt.zones)
    assert {z.role for z in back.placement_zones()} == {
        z.role for z in wt.placement_zones()}
    assert back.zone("front").extra["flip_axis_x_mm"] == pytest.approx(
        wt.zone("front").extra["flip_axis_x_mm"])


def test_a_beds_keys_this_version_does_not_know_are_kept(tmp_path):
    """GuildSend (M13) keeps a bed's place on each machine under
    `machine_origin_mm`, at the file's top level. GuildModel read the bed
    and wrote it back without the key, so a bed saved here lost what the
    operator had taught GuildSend. A key the model does not know rides
    through, as a zone's `extra` does; the model's own keys are untouched."""
    p = tmp_path / "taught.bed"
    save_bed(default_worktable(), p)
    data = yaml.safe_load(p.read_text(encoding="utf-8"))
    taught = {"guild_ultra": [12.5, 4.0]}
    data["machine_origin_mm"] = taught
    p.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    back = load_bed(p)
    assert back.name == "guild_cnc" and len(back.zones) == len(default_worktable().zones)
    out = tmp_path / "again.bed"
    save_bed(back, out)
    again = yaml.safe_load(out.read_text(encoding="utf-8"))
    assert again["machine_origin_mm"] == taught
    # and through a project
    from guildmodel.core.project.gmodel import save_gmodel, load_gmodel
    proj = ProjectSchema(job_name="Bed")
    proj.worktable = back
    path = tmp_path / "taught.gmodel"
    save_gmodel(path, project=proj, dxf_bytes=b"dxf")
    wt = load_gmodel(path).project.worktable
    assert wt.model_dump(mode="json")["machine_origin_mm"] == taught


def test_worktable_round_trips_through_gmodel(tmp_path):
    from guildmodel.core.project.gmodel import save_gmodel, load_gmodel
    proj = ProjectSchema(job_name="Bed")
    proj.worktable = default_worktable()
    path = tmp_path / "wt.gmodel"
    save_gmodel(path, project=proj, dxf_bytes=b"dxf")
    back = load_gmodel(path).project.worktable
    assert back is not None
    assert len(back.placement_zones()) == 5
    assert len(back.keep_outs()) == 24
    assert back.zone("front").role is BedRole.FRAME_FRONT


def test_worktable_defaults_to_none_on_legacy_projects():
    assert ProjectSchema().worktable is None


# ------------------------------------------------------------------ user default bed

def test_user_default_bed_round_trip(tmp_path, monkeypatch):
    """Saving a user default bed makes `startup_worktable` return it, not the Guild
    fixture; clearing it falls back to the shipped bed."""
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setattr("pathlib.Path.home", lambda: tmp_path)

    assert load_user_default_bed() is None                     # none set yet
    assert startup_worktable().name == default_worktable().name  # falls back to Guild

    custom = build_worktable_from_dxf(_bed_dxf(tmp_path / "bed.dxf"))
    custom.display_name = "My Shop Bed"
    save_user_default_bed(custom)
    assert user_default_bed_path().exists()

    got = startup_worktable()
    assert got.display_name == "My Shop Bed"
    assert len(got.zones) == len(custom.zones)

    clear_user_default_bed()
    assert load_user_default_bed() is None
    assert startup_worktable().name == default_worktable().name


def test_nest_worker_runs_frame_front_castle_branch(tmp_path, monkeypatch):
    """`NestWorker.run` builds + nests a real frame-front castle onto a bed with only
    a frame-front zone (regression: the worker's castle branch referenced an
    un-imported CASTLE_CONTOUR_OPS → NameError → 'Nesting failed'). Runs synchronously;
    skipped without Qt."""
    pytest.importorskip("PySide6.QtWidgets")
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    from PySide6.QtWidgets import QApplication
    QApplication.instance() or QApplication([])

    from guildmodel.core.geometry.regions import partition_zones
    from guildmodel.core.io_import.dxf import import_dxf
    from guildmodel.core.io_import.normalize import points_to_polygon
    from guildmodel.core.project.schema import CastleParams
    from guildmodel.gui.app import NestWorker

    demo = ROOT / "tests" / "fixtures" / "demo" / "GuildDraw DXF Export.dxf"
    raw = import_dxf(demo)
    part = partition_zones(points_to_polygon(raw["OUTLINE"][0]),
                           [points_to_polygon(c) for c in raw["LENS"]], raw["SCULPT"])
    hinges = [points_to_polygon(c) for c in raw["COMPONENT"]]
    spec = {"index": 0, "mode": "castle", "kind": "frame_front", "label": "Frame",
            "partition": part, "castle": CastleParams(),
            "hinge": list(hinges), "stage": "full"}

    bed = Worktable(zones=[WorktableZone(
        id="ff", role=BedRole.FRAME_FRONT,
        polygon=[(40, 50), (260, 50), (260, 150), (40, 150)])])

    worker = NestWorker([spec], bed)
    out = {}
    worker.finished.connect(lambda nest: out.setdefault("nest", nest))
    worker.error.connect(lambda tb: out.setdefault("err", tb))
    worker.run()                              # synchronous
    assert "err" not in out, out.get("err")
    assert len(out["nest"].placements) == 1   # the front placed on its zone


@pytest.mark.gui
def test_worktable_undo_redo_and_default_prompt(tmp_path, monkeypatch):
    """The Worktable tab: combined DXF/BED load, undo/redo a Remove Region, and the
    Set-as-Default button. Skipped without a Qt/VTK platform."""
    pytest.importorskip("PySide6.QtWidgets")
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setattr("pathlib.Path.home", lambda: tmp_path)
    from PySide6.QtWidgets import QApplication

    try:
        QApplication.instance() or QApplication([])
        from guildmodel.gui.app import MainWindow
        win = MainWindow()
    except Exception as exc:                                      # pragma: no cover
        pytest.skip(f"no usable Qt/VTK platform: {exc}")

    win._on_show_worktable()
    win._on_load_default_bed()
    n0 = len(win._worktable.zones)

    # remove a region, then undo → restored, then redo → gone again
    zid = win._worktable.zones[0].id
    win.bed_canvas.set_selected(zid)
    win._select_bed_region(zid)
    win._on_remove_region()
    assert len(win._worktable.zones) == n0 - 1
    assert win._bed_undo_btn.isEnabled()
    win._on_wt_undo()
    assert len(win._worktable.zones) == n0
    assert zid in {z.id for z in win._worktable.zones}
    assert win._bed_redo_btn.isEnabled()
    win._on_wt_redo()
    assert len(win._worktable.zones) == n0 - 1

    # set-as-default persists a user default that a fresh window picks up
    win._on_set_default_bed()
    assert user_default_bed_path().exists()
    from guildmodel.core.cam.worktable import load_user_default_bed as _lud
    assert len(_lud().zones) == n0 - 1


# ------------------------------------------------------------------ GUI smoke (guarded)

@pytest.mark.gui
def test_worktable_tab_loads_bed_and_tags_a_region(tmp_path, monkeypatch):
    """The Worktable tab loads the Guild bed, the canvas + list show its regions,
    and re-tagging a region updates the model. Skipped without a Qt/VTK platform."""
    pytest.importorskip("PySide6.QtWidgets")
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    from PySide6.QtWidgets import QApplication

    try:
        QApplication.instance() or QApplication([])
        from guildmodel.gui.app import MainWindow
        win = MainWindow()
    except Exception as exc:                                      # pragma: no cover
        pytest.skip(f"no usable Qt/VTK platform: {exc}")

    # Open the Worktable tab from a cold start → the bar gets a single Worktable tab
    win._on_show_worktable()
    assert win.stack.currentIndex() == win._worktable_page_index
    win._on_load_default_bed()
    assert win._worktable is not None
    assert win._bed_region_count() == len(win._worktable.zones)   # 5 + 24, the screws folded
    tree = win._bed_region_list
    assert tree.topLevelItemCount() == 2
    assert tree.topLevelItem(0).childCount() == 5 and tree.topLevelItem(0).isExpanded()
    assert tree.topLevelItem(1).childCount() == 24 and not tree.topLevelItem(1).isExpanded()

    # tag a known untagged region (force one to untagged, then re-tag via the model)
    untag = win._worktable.untagged()
    assert untag == []                          # the Guild bed is fully role-tagged
    # re-tag the front zone as a keep-out and back, exercising the handler path
    win.bed_canvas.set_selected("front")
    win._select_bed_region("front")
    idx = win._bed_role_combo.findData(BedRole.KEEP_OUT.value)
    win._bed_role_combo.setCurrentIndex(idx)    # fires _on_bed_role_changed
    assert win._worktable.zone("front").role is BedRole.KEEP_OUT
    assert win._worktable.zone("front") in win._worktable.keep_outs()


@pytest.mark.gui
def test_worktable_tab_load_bed_size_and_remove(tmp_path, monkeypatch):
    """The Worktable tab loads a saved .bed, edits the work envelope, selects the
    perimeter, and removes a region. Skipped without a Qt/VTK platform."""
    pytest.importorskip("PySide6.QtWidgets")
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    from PySide6.QtWidgets import QApplication, QFileDialog

    try:
        QApplication.instance() or QApplication([])
        from guildmodel.gui.app import MainWindow
        win = MainWindow()
    except Exception as exc:                                      # pragma: no cover
        pytest.skip(f"no usable Qt/VTK platform: {exc}")

    win._on_show_worktable()
    win._on_load_default_bed()
    bed_path = tmp_path / "saved.bed"
    save_bed(win._worktable, bed_path)

    # load .bed through the GUI handler
    monkeypatch.setattr(QFileDialog, "getOpenFileName",
                        staticmethod(lambda *a, **k: (str(bed_path), "")))
    win._on_load_bed()
    assert win._bed_region_count() == len(win._worktable.zones)

    # edit the work envelope
    win._bed_width_spin.setValue(250.0)
    win._bed_height_spin.setValue(150.0)
    assert win._worktable.work_area_width_mm == pytest.approx(250.0)
    assert win._worktable.work_area_height_mm == pytest.approx(150.0)

    # select + remove a region
    zid = win._worktable.zones[0].id
    win.bed_canvas.set_selected(zid)
    win._select_bed_region(zid)
    assert win._bed_remove_btn.isEnabled()
    n0 = len(win._worktable.zones)
    win._on_remove_region()
    assert len(win._worktable.zones) == n0 - 1
    assert zid not in {z.id for z in win._worktable.zones}


def test_the_nosepad_sub_zones_stock_is_a_floor_for_the_bed_programs_rapids():
    """The 2.3.2 sweep (A2): the Guild bed's front zone carries a nosepad
    sub-zone 10 mm thick (a 4 mm block on the 6 mm sheet), and nothing read
    it: the bed program's rapid height took the zone's 6 mm as its floor.
    A zone's stock tops are its own thickness and any sub-zone's."""
    wt = default_worktable()
    front = wt.zone("front")
    assert front.stock_thickness_mm == pytest.approx(6.0)
    assert sorted(front.stock_tops()) == pytest.approx([6.0, 10.0])
    temple = wt.zone("temple_right")
    assert temple.stock_tops() == pytest.approx([4.0])
    # a value that is not a thickness is not one
    odd = front.model_copy(update={"extra": {"a": {"stock_thickness_mm": "ten"}},
                                   "stock_thickness_mm": None})
    assert odd.stock_tops() == []
