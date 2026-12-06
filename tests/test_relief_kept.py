"""The last reliefs are kept (2026-12-06, the report's C14).

Generate, Simulate and the worktable each asked `core.zmap.castle_relief` for
the same front's relief and each built it again: three kernel builds a time,
more than half of a Simulate. The last few are now kept by everything the
relief is made from (`_relief_key`), and each caller is handed its own copy.

These tests hold the three things that make that safe: a kept relief is the
relief built again, field for field and bit for bit; each input changed in
turn builds it again; and what one caller does to its copy reaches neither
the kept relief nor the next caller.
"""
from __future__ import annotations

import dataclasses
import threading

import numpy as np
import pytest
import trimesh

from guildmodel.core.project.schema import CastleParams

RES = 0.3


@pytest.fixture(scope="module")
def demo():
    from pathlib import Path

    from guildmodel.core.geometry.regions import partition_zones
    from guildmodel.core.io_import.dxf import import_dxf
    from guildmodel.core.io_import.normalize import points_to_polygon
    root = Path(__file__).parents[1]
    raw = import_dxf(root / "tests" / "fixtures" / "demo" / "GuildDraw DXF Export.dxf")
    outline = points_to_polygon(raw["OUTLINE"][0])
    lenses = [points_to_polygon(c) for c in raw["LENS"]]
    hinges = [points_to_polygon(c) for c in raw["COMPONENT"]]
    return partition_zones(outline, lenses, raw["SCULPT"]), hinges


@pytest.fixture(autouse=True)
def nothing_kept():
    from guildmodel.core import zmap
    zmap.forget_reliefs()
    yield
    zmap.forget_reliefs()


@pytest.fixture
def built(monkeypatch):
    """Count the mesh reliefs built from nothing (a kept one is not built)."""
    from guildmodel.core.model import zmap as mesh_zmap
    real = mesh_zmap.mesh_cam_relief
    count = []

    def counted(*a, **k):
        count.append(1)
        return real(*a, **k)

    monkeypatch.setattr(mesh_zmap, "mesh_cam_relief", counted)
    return count


def _featured():
    c = CastleParams()
    c.pad_splay.enabled = True
    c.eyewire_bezel.enabled = True
    c.lens_groove.enabled = True
    return c


def _relief(partition, castle, hinges, **kw):
    from guildmodel.core.zmap import castle_relief
    kw.setdefault("resolution", RES)
    return castle_relief(partition, castle, hinges, kernel=kw.pop("kernel", "mesh"), **kw)


def _value(x):
    """A field's value, comparable to the bit."""
    from guildmodel.core.relief.heightfield import Heightfield
    if x is None or isinstance(x, (bool, int, float, str)):
        return x
    if isinstance(x, np.ndarray):
        return (x.shape, str(x.dtype), np.ascontiguousarray(x).tobytes())
    if isinstance(x, Heightfield):
        return ("hf", _value(x.z), tuple(map(float, x.origin)), float(x.resolution))
    if isinstance(x, (list, tuple)):
        return tuple(_value(v) for v in x)
    wkb = getattr(x, "wkb", None)
    if wkb is not None:
        return wkb
    if hasattr(x, "model_dump_json"):
        return x.model_dump_json()
    return ("same", id(x))


def _fields(relief):
    return {f.name: _value(getattr(relief, f.name)) for f in dataclasses.fields(relief)}


# ------------------------------------------------------------------ the same relief

def test_a_kept_relief_is_the_relief_built_again(demo, built):
    from guildmodel.core import zmap
    partition, hinges = demo
    castle = _featured()
    first = _relief(partition, castle, hinges)
    kept = _relief(partition, castle.model_copy(deep=True), list(hinges))
    assert len(built) == 1, "the second asking built the relief again"
    assert kept is not first
    zmap.forget_reliefs()
    again = _relief(partition, castle, hinges)
    assert len(built) == 2
    assert _fields(kept) == _fields(first) == _fields(again)
    assert kept.feature_band is not None and kept.surface_field is not None   # it is a full relief


def test_what_a_caller_does_to_its_copy_stays_with_it(demo, built):
    partition, hinges = demo
    castle = CastleParams()
    first = _relief(partition, castle, hinges)
    want = _fields(first)
    first.field.z[:] = 99.0
    first.inside[:] = False
    first.zone_index[:] = -7
    if first.surface_field is not None:
        first.surface_field.z[:] = -1.0
    first.pocket_polys.clear()
    first.partition = None
    second = _relief(partition, castle, hinges)
    assert len(built) == 1
    assert _fields(second) == want
    second.field.z[:] = 5.0
    assert _fields(_relief(partition, castle, hinges)) == want


def test_a_kept_relief_says_it_is_ready(demo):
    partition, hinges = demo
    _relief(partition, CastleParams(), hinges)
    said = []
    _relief(partition, CastleParams(), hinges, progress=lambda label, f: said.append((label, f)))
    assert said and said[-1][0] == "Relief ready"


# ------------------------------------------------------------------ the key

def _restarted(poly):
    from shapely.geometry import Polygon
    ring = list(poly.exterior.coords)[:-1]
    return Polygon(ring[1:] + ring[:1], [list(r.coords) for r in poly.interiors])


def _dome_bytes(radius=3.0):
    sph = trimesh.creation.icosphere(subdivisions=3, radius=radius)
    cut = trimesh.intersections.slice_mesh_plane(sph, plane_normal=[0, 0, 1],
                                                 plane_origin=[0, 0, 0], cap=True)
    return trimesh.exchange.stl.export_stl(cut)


def _zone_thicker(c):
    c.zones.bridge_mm += 0.5


def _bezel_on(c):
    c.eyewire_bezel.enabled = True


def _stock_taller(c):
    c.stock.blank_thickness_mm += 1.0


CASTLE_CHANGES = {"a zone's thickness": _zone_thicker, "a feature": _bezel_on,
                  "the stock": _stock_taller}


@pytest.mark.parametrize("change", sorted(CASTLE_CHANGES))
def test_a_castle_parameter_builds_the_relief_again(demo, built, change):
    partition, hinges = demo
    _relief(partition, CastleParams(), hinges)
    _relief(partition, CastleParams(), list(hinges))          # unchanged: kept
    assert len(built) == 1
    c = CastleParams()
    CASTLE_CHANGES[change](c)
    _relief(partition, c, hinges)
    assert len(built) == 2


@pytest.mark.parametrize("change", ["fewer pockets", "a pocket moved", "the resolution",
                                    "the margin", "another partition", "the partition changed in place"])
def test_each_other_input_builds_the_relief_again(demo, built, change):
    import copy

    from shapely import affinity
    partition, hinges = demo
    castle = CastleParams()
    _relief(partition, castle, hinges)
    _relief(partition, castle.model_copy(deep=True), list(hinges))      # unchanged: kept
    assert len(built) == 1
    kw = {}
    part, used = partition, list(hinges)
    if change == "fewer pockets":
        used = used[:1]
    elif change == "a pocket moved":
        used = [affinity.translate(used[0], 0.1, 0.0)] + used[1:]
    elif change == "the resolution":
        kw["resolution"] = RES * 1.5
    elif change == "the margin":
        kw["margin"] = 3.0
    elif change == "another partition":
        part = copy.deepcopy(partition)
    elif change == "the partition changed in place":
        part = copy.deepcopy(partition)
        _relief(part, castle, hinges)
        assert len(built) == 2
        part.zones[0] = dataclasses.replace(part.zones[0], polygon=_restarted(part.zones[0].polygon))
    _relief(part, castle, used, **kw)
    assert len(built) == (3 if change == "the partition changed in place" else 2)


def test_the_kernel_is_in_the_key(demo, built):
    partition, hinges = demo
    mesh = _relief(partition, CastleParams(), hinges)
    raster = _relief(partition, CastleParams(), hinges, kernel="raster")
    assert _fields(raster) != _fields(mesh)
    again = _relief(partition, CastleParams(), hinges)
    assert len(built) == 1 and _fields(again) == _fields(mesh)


def test_the_sculpts_sources_are_in_the_key(demo, built):
    from guildmodel.core import zmap
    from guildmodel.core.model.sculpt import load_sculpt
    from tests.test_host_kept import _crest
    partition, hinges = demo
    data = _dome_bytes()
    src = load_sculpt(data, "dome.stl")
    zone = next(z for z in partition.zones if z.name.startswith("eyewire_superior"))
    pt = zone.polygon.representative_point()
    castle = CastleParams(sculpts=[_crest(src, pt.x, pt.y, z=CastleParams().zones.eyewire_superior_mm)])
    with_it = _relief(partition, castle, hinges, sculpt_sources={src.sha256: data})
    without = _relief(partition, castle, hinges, sculpt_sources={})
    assert len(built) == 2
    assert _fields(with_it) != _fields(without)
    _relief(partition, castle, hinges, sculpt_sources={src.sha256: bytes(data)})   # equal bytes
    assert len(built) == 2
    other = _dome_bytes(radius=2.5)
    _relief(partition, castle, hinges, sculpt_sources={src.sha256: other})   # a lying name
    assert len(built) == 3
    key = zmap._relief_key(partition, castle, hinges, "mesh", RES, 2.0, [], {src.sha256: src}, None, None)
    assert key == zmap._relief_key(partition, castle, hinges, "mesh", RES, 2.0, [], {src.sha256: src},
                                   None, None)
    assert key != zmap._relief_key(partition, castle, hinges, "mesh", RES, 2.0, [],
                                   {src.sha256: load_sculpt(data, "dome.stl")}, None, None)


def test_the_forming_is_in_the_key_only_for_a_pressed_blank(demo):
    from guildmodel.core import zmap
    from guildmodel.core.forming import bridge_geometry
    from guildmodel.core.project.schema import FormingMetadata
    partition, hinges = demo
    flat = CastleParams()
    pressed = CastleParams()
    pressed.stock.preformed = True
    f1 = FormingMetadata()
    f2 = FormingMetadata().with_base_curve(4.0, 163.97, radius_mm=144.0)
    b1 = bridge_geometry(partition)
    b2 = dataclasses.replace(b1, apex_y=b1.apex_y + 0.5)

    def key(castle, forming, bridge):
        return zmap._relief_key(partition, castle, hinges, "mesh", RES, 2.0, [], {}, forming, bridge)

    # a flat blank never reads them: one relief whatever is passed
    assert key(flat, f1, b1) == key(flat, f2, b2) == key(flat, None, None)
    # a pressed one reads both
    assert key(pressed, f1, b1) != key(pressed, f2, b1)
    assert key(pressed, f1, b1) != key(pressed, f1, b2)
    assert key(pressed, f1, None) != key(pressed, f1, b1)


@pytest.mark.parametrize("constant", ["FEATURE_BAND_MM", "FORMED_WALL_MM", "_MAX_PAIRS"])
def test_each_constant_the_relief_reads_builds_it_again(demo, built, monkeypatch, constant):
    from guildmodel.core import zmap
    partition, hinges = demo
    _relief(partition, CastleParams(), hinges)
    _relief(partition, CastleParams(), hinges)                # unchanged: kept
    assert len(built) == 1
    value = getattr(zmap, constant)
    monkeypatch.setattr(zmap, constant, value * 2)
    _relief(partition, CastleParams(), hinges)
    assert len(built) == 2


def test_only_a_few_reliefs_are_kept(demo, built):
    from guildmodel.core import zmap
    partition, hinges = demo
    margins = [2.0 + 0.5 * i for i in range(zmap.RELIEFS_KEPT + 1)]
    for m in margins:
        _relief(partition, CastleParams(), hinges, margin=m)
    assert len(built) == zmap.RELIEFS_KEPT + 1
    _relief(partition, CastleParams(), hinges, margin=margins[-1])
    assert len(built) == zmap.RELIEFS_KEPT + 1
    _relief(partition, CastleParams(), hinges, margin=margins[0])
    assert len(built) == zmap.RELIEFS_KEPT + 2


def test_no_relief_is_kept_when_none_may_be(demo, built, monkeypatch):
    from guildmodel.core import zmap
    monkeypatch.setattr(zmap, "RELIEFS_KEPT", 0)
    partition, hinges = demo
    _relief(partition, CastleParams(), hinges)
    _relief(partition, CastleParams(), hinges)
    assert len(built) == 2


def test_callers_on_several_threads_agree(demo):
    from guildmodel.core import zmap
    partition, hinges = demo
    castle = _featured()
    want = _fields(_relief(partition, castle, hinges))
    zmap.forget_reliefs()
    got, errors = [], []

    def run():
        try:
            got.append(_fields(_relief(partition, castle, hinges)))
        except Exception as exc:                                  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=run) for _ in range(3)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not errors
    assert len(got) == 3 and all(g == want for g in got)
