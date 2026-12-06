"""The mesh kernel keeps the base it built (2026-12-06, the report's C5).

`core.model.build.build_base`, the terraces with the footing blends cut into
them, was 87 to 90 % of a plain front's build, and it reads no feature,
pocket, inlay or sculpt parameter; a change to any of those built it again
for nothing. It is now kept by what it is built from (`_base_key`), as the
B-Rep kernel keeps its own (`core.solid.build._BASE_CACHE`).

Two things make that safe, and these tests hold both. The key covers
everything the base reads: what the construction reads off its inputs is
watched and must lie inside the key, and each of those inputs changed in turn
must build again. And a part built on a kept base is the part built on a new
one, to the bit, triangles in the same order.
"""
from __future__ import annotations

import dataclasses
import threading

import numpy as np
import pytest
import trimesh

from guildmodel.core.project.schema import CastleParams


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
def no_kept_bases():
    from guildmodel.core.model import build
    build.forget_bases()
    yield
    build.forget_bases()


@pytest.fixture
def made(monkeypatch):
    """Count the bases made from nothing (a kept one is not made)."""
    from guildmodel.core.model import build
    real = build._make_base
    count = []

    def counted(*a, **k):
        count.append(1)
        return real(*a, **k)

    monkeypatch.setattr(build, "_make_base", counted)
    return count


def _heights_top(partition, castle):
    from guildmodel.core.geometry.heights import SWEEP_MARGIN_MM, zone_heights
    h = zone_heights(partition, castle, None)
    return h, max(h.values()) + SWEEP_MARGIN_MM


def _bits(man):
    """The part as its triangles: vertices and faces, in order, to the bit."""
    from guildmodel.core.model import to_trimesh
    m = to_trimesh(man)
    v = np.ascontiguousarray(m.vertices, dtype=np.float64)
    f = np.ascontiguousarray(m.faces, dtype=np.int64)
    return v.shape, v.tobytes(), f.shape, f.tobytes()


def _featured():
    c = CastleParams()
    c.pad_splay.enabled = True
    c.eyewire_bezel.enabled = True
    c.bridge_relief.enabled = True
    return c


def _grooved():
    c = CastleParams()
    c.lens_groove.enabled = True
    return c


CASTLES = {"plain": CastleParams, "featured": _featured, "grooved": _grooved}


# ------------------------------------------------------------------ the same part

@pytest.mark.parametrize("name", sorted(CASTLES))
def test_a_part_on_a_kept_base_is_the_part_on_a_new_one(demo, made, name):
    from guildmodel.core.model import build, build_castle_model
    partition, hinges = demo
    castle = CASTLES[name]()
    new = _bits(build_castle_model(partition, castle, hinges))
    kept = _bits(build_castle_model(partition, castle, hinges))
    assert len(made) == 1, "the second build made its base again"
    assert kept == new
    # and from nothing once more: the kept answer is the answer
    build.forget_bases()
    assert _bits(build_castle_model(partition, castle, hinges)) == new


def test_a_kept_base_serves_another_finish_bit_for_bit(demo, made):
    """The case the cache is for: the base built for one set of features,
    then a part with other features on it, against that part from nothing."""
    from guildmodel.core.model import build, build_castle_model
    partition, hinges = demo
    build_castle_model(partition, CastleParams(), [])
    on_kept = _bits(build_castle_model(partition, _featured(), hinges))
    assert len(made) == 1
    build.forget_bases()
    assert on_kept == _bits(build_castle_model(partition, _featured(), hinges))


def test_a_sculpt_placed_at_the_bake_lists_the_same_triangles(demo, made):
    """The kernel lists a result's triangles by the age of what they came
    from. A sculpt placed before the build is younger than a kept base and
    older than a new one, so it came out in two orders; handed its sources,
    the build places it at the bake, after everything else, either way."""
    from guildmodel.core.model import build, build_castle_model
    from guildmodel.core.model.sculpt import load_sculpt
    from tests.test_host_kept import _crest
    partition, hinges = demo
    sph = trimesh.creation.icosphere(subdivisions=3, radius=3.0)
    cut = trimesh.intersections.slice_mesh_plane(sph, plane_normal=[0, 0, 1],
                                                 plane_origin=[0, 0, 0], cap=True)
    data = trimesh.exchange.stl.export_stl(cut)
    src = load_sculpt(data, "dome.stl")
    h, _top = _heights_top(partition, CastleParams())
    zone = next(z for z in partition.zones if z.name.startswith("eyewire_superior"))
    pt = zone.polygon.representative_point()
    castle = CastleParams(sculpts=[_crest(src, pt.x, pt.y, z=h[zone.name])])
    sources = {src.sha256: data}
    new = _bits(build_castle_model(partition, castle, hinges, sculpt_sources=sources))
    kept = _bits(build_castle_model(partition, castle, hinges, sculpt_sources=sources))
    assert len(made) == 1
    assert kept == new
    bare = _bits(build_castle_model(partition, CastleParams(), hinges))
    assert bare != new, "the sculpt was not baked in"


# ------------------------------------------------------------------ the key

class _Watched:
    """Stands in for an object and writes down every attribute read off it;
    `wrap` may hand back a watched stand-in for what was read."""

    def __init__(self, target, label, reads, wrap=None):
        object.__setattr__(self, "_target", target)
        object.__setattr__(self, "_label", label)
        object.__setattr__(self, "_reads", reads)
        object.__setattr__(self, "_wrap", wrap)

    def __getattr__(self, name):
        self._reads.add((self._label, name))
        value = getattr(self._target, name)
        return self._wrap(name, value) if self._wrap is not None else value


def _watched_partition(partition, reads):
    zones = [_Watched(z, "zone", reads) for z in partition.zones]
    edges = [_Watched(e, "edge", reads) for e in partition.edges]

    def zone(name):
        for z in zones:
            if z.name == name:
                return z
        raise KeyError(name)

    def wrap(name, value):
        return {"zones": zones, "edges": edges, "zone": zone}.get(name, value)

    return _Watched(partition, "partition", reads, wrap)


def _watched_castle(castle, reads):
    footing = castle.footing

    def footing_wrap(name, value):
        if name == "for_edge":
            return lambda canonical: _Watched(footing.for_edge(canonical), "fillet", reads)
        return value

    return _Watched(castle, "castle", reads,
                    lambda name, value: (_Watched(footing, "footing", reads, footing_wrap)
                                         if name == "footing" else value))


#: What `_base_key` covers, read for read: the partition's body, its zones by
#: name and polygon in order, its seams by canonical name, neighbors and cut;
#: the castle's footing schedule, whole (so any read of it is covered).
COVERED = {
    "partition": {"body", "zones", "edges", "zone"},
    "zone": {"name", "polygon"},
    "edge": {"canonical", "zone_names", "cut"},
    "castle": {"footing"},
    "footing": None,          # dumped whole
    "fillet": None,           # part of the footing
}


@pytest.mark.parametrize("name", sorted(CASTLES))
def test_the_base_reads_nothing_its_key_leaves_out(demo, name):
    from guildmodel.core.geometry.rings import lip_partition
    from guildmodel.core.model import build
    partition, _hinges = demo
    castle = CASTLES[name]()
    if castle.lens_groove.enabled:
        partition = lip_partition(partition, castle.lens_groove.depth_mm)
    h, top = _heights_top(partition, castle)
    reads = set()
    heights_read = set()

    class _Heights(dict):
        def __getitem__(self, key):
            heights_read.add(key)
            return dict.__getitem__(self, key)

    watched = build._make_base(_watched_partition(partition, reads),
                               _watched_castle(castle, reads), _Heights(h), top)
    outside = {(label, attr) for label, attr in reads
               if COVERED[label] is not None and attr not in COVERED[label]}
    assert not outside, f"the base reads {sorted(outside)}, which its key does not cover"
    assert ("castle", "footing") in reads and ("edge", "cut") in reads   # the watch saw it
    assert heights_read <= set(h)
    # the stand-ins changed nothing about what was built
    assert _bits(watched) == _bits(build._make_base(partition, castle, h, top))


def _restarted(poly):
    """The same polygon, its exterior starting one vertex on."""
    from shapely.geometry import Polygon
    ring = list(poly.exterior.coords)[:-1]
    return Polygon(ring[1:] + ring[:1], [list(r.coords) for r in poly.interiors])


def _with_zone(partition, i, **change):
    zones = list(partition.zones)
    zones[i] = dataclasses.replace(zones[i], **change)
    return dataclasses.replace(partition, zones=zones)


def _with_edge(partition, i, **change):
    edges = list(partition.edges)
    edges[i] = dataclasses.replace(edges[i], **change)
    return dataclasses.replace(partition, edges=edges)


def _renamed(partition, h, i):
    old = partition.zones[i].name
    new = old + "_renamed"
    zones = list(partition.zones)
    zones[i] = dataclasses.replace(zones[i], name=new)
    edges = [dataclasses.replace(e, zone_names=tuple(new if n == old else n for n in e.zone_names))
             for e in partition.edges]
    heights = {(new if k == old else k): v for k, v in h.items()}
    return dataclasses.replace(partition, zones=zones, edges=edges), heights


def _dropped(partition, h):
    gone = partition.zones[-1].name
    zones = list(partition.zones[:-1])
    edges = [e for e in partition.edges if gone not in e.zone_names]
    return (dataclasses.replace(partition, zones=zones, edges=edges),
            {k: v for k, v in h.items() if k != gone})


def _seam(partition):
    """The first seam that carries a blend, and its fillet's name."""
    for i, e in enumerate(partition.edges):
        if e.canonical:
            return i, e.canonical
    raise AssertionError("the demo has no named seam")


def _fillet(castle, canonical, **change):
    c = castle.model_copy(deep=True)
    f = c.footing.for_edge(canonical)
    setattr(c.footing, canonical, f.model_copy(update=change))
    return c


CHANGES = {
    "a zone's polygon": lambda p, c, h, t: (_with_zone(p, 0, polygon=_restarted(p.zones[0].polygon)), c, h, t),
    "a zone's name": lambda p, c, h, t: (*(lambda q, hh: (q, c, hh))(*_renamed(p, h, 0)), t),
    "the zones' order": lambda p, c, h, t: (dataclasses.replace(p, zones=list(reversed(p.zones))), c, h, t),
    "a zone fewer": lambda p, c, h, t: (*(lambda q, hh: (q, c, hh))(*_dropped(p, h)), t),
    "a seam's cut": lambda p, c, h, t: (_with_edge(p, _seam(p)[0], cut=type(p.edges[0].cut)(
        list(reversed(p.edges[_seam(p)[0]].cut.coords)))), c, h, t),
    "a seam's name": lambda p, c, h, t: (_with_edge(p, _seam(p)[0], canonical=""), c, h, t),
    "a seam's neighbors": lambda p, c, h, t: (_with_edge(p, _seam(p)[0], zone_names=tuple(
        reversed(p.edges[_seam(p)[0]].zone_names))), c, h, t),
    "the seams' order": lambda p, c, h, t: (dataclasses.replace(p, edges=list(reversed(p.edges))), c, h, t),
    "the body": lambda p, c, h, t: (dataclasses.replace(p, body=_restarted(p.body)), c, h, t),
    "a fillet's exterior": lambda p, c, h, t: (p, _fillet(c, _seam(p)[1], exterior_mm=c.footing.for_edge(
        _seam(p)[1]).exterior_mm + 1.0), h, t),
    "a fillet's interior": lambda p, c, h, t: (p, _fillet(c, _seam(p)[1], interior_mm=c.footing.for_edge(
        _seam(p)[1]).interior_mm + 1.0), h, t),
    "a fillet's order": lambda p, c, h, t: (p, _fillet(c, _seam(p)[1], first=(
        "exterior" if c.footing.for_edge(_seam(p)[1]).first == "interior" else "interior")), h, t),
    "a height": lambda p, c, h, t: (p, c, {**h, p.zones[0].name: h[p.zones[0].name] + 0.25}, t),
    "the top": lambda p, c, h, t: (p, c, h, t + 0.5),
}


@pytest.mark.parametrize("change", sorted(CHANGES))
def test_each_thing_the_base_reads_builds_it_again(demo, made, change):
    from guildmodel.core.model import build_base
    partition, _hinges = demo
    castle = CastleParams()
    h, top = _heights_top(partition, castle)
    first = build_base(partition, castle, h, top)
    assert build_base(partition, castle, dict(h), top) is first      # unchanged: kept
    assert len(made) == 1
    p2, c2, h2, t2 = CHANGES[change](partition, castle, h, top)
    second = build_base(p2, c2, h2, t2)
    assert second is not first
    assert len(made) == 2


@pytest.mark.parametrize("constant", ["CUT_MARGIN_MM", "FOOTING_SECTION_POINTS", "FOOTING_LEAD_MM",
                                      "FOOTING_CROSS_MM", "ZONE_WELD_MM", "SLAB_MARGIN_MM"])
def test_each_constant_the_base_reads_builds_it_again(demo, made, monkeypatch, constant):
    """The construction reads these when it runs, so a test that patches
    one is given a base made with it, not a kept one."""
    from guildmodel.core.model import build
    partition, _hinges = demo
    castle = CastleParams()
    h, top = _heights_top(partition, castle)
    first = build.build_base(partition, castle, h, top)
    value = getattr(build, constant)
    monkeypatch.setattr(build, constant, value + 1 if isinstance(value, int) else value * 1.5)
    assert build.build_base(partition, castle, h, top) is not first
    assert len(made) == 2


def test_an_equal_partition_is_the_same_base(demo, made):
    """By value, not by identity: the lens groove builds against a lip
    partition made new at every build, and that must still be kept."""
    import copy

    from guildmodel.core.model import build_base, build_castle_model
    partition, hinges = demo
    castle = CastleParams()
    h, top = _heights_top(partition, castle)
    first = build_base(partition, castle, h, top)
    assert build_base(copy.deepcopy(partition), castle.model_copy(deep=True), dict(h), top) is first
    build_castle_model(partition, _grooved(), hinges)
    build_castle_model(partition, _grooved(), [])
    assert len(made) == 2        # the plain base, then the grooved one once


@pytest.mark.parametrize("change", [
    "bezel", "splay", "bridge relief", "edge feature", "pockets", "stock", "sculpts off"])
def test_what_the_base_does_not_read_keeps_it(demo, made, change):
    from guildmodel.core.model import build_castle_model
    partition, hinges = demo
    build_castle_model(partition, CastleParams(), [])
    c = CastleParams()
    used = hinges
    if change == "bezel":
        c.eyewire_bezel.enabled = True
    elif change == "splay":
        c.pad_splay.enabled = True
    elif change == "bridge relief":
        c.bridge_relief.enabled = True
    elif change == "edge feature":
        from guildmodel.core.project.schema import EdgeFeature
        c.edge_features = [EdgeFeature(id="brow", face="posterior", edge="outline")]
    elif change == "pockets":
        used = hinges[:1]
    elif change == "stock":
        c.stock.blank_thickness_mm += 1.0
    elif change == "sculpts off":
        c.sculpts = []
    build_castle_model(partition, c, used)
    assert len(made) == 1


def test_a_zone_thickness_builds_the_base_again(demo, made):
    from guildmodel.core.model import build_castle_model
    partition, hinges = demo
    build_castle_model(partition, CastleParams(), hinges)
    c = CastleParams()
    c.zones.bridge_mm += 0.5
    build_castle_model(partition, c, hinges)
    assert len(made) == 2


def test_only_a_few_bases_are_kept(demo, made):
    from guildmodel.core.model import build
    partition, _hinges = demo
    castle = CastleParams()
    h, top = _heights_top(partition, castle)
    tops = [top + 0.1 * i for i in range(build.BASES_KEPT + 1)]
    for t in tops:
        build.build_base(partition, castle, h, t)
    assert len(made) == build.BASES_KEPT + 1
    build.build_base(partition, castle, h, tops[-1])            # the newest: kept
    assert len(made) == build.BASES_KEPT + 1
    build.build_base(partition, castle, h, tops[0])             # the oldest: dropped
    assert len(made) == build.BASES_KEPT + 2


def test_no_base_is_kept_when_none_may_be(demo, made, monkeypatch):
    from guildmodel.core.model import build
    monkeypatch.setattr(build, "BASES_KEPT", 0)
    partition, _hinges = demo
    castle = CastleParams()
    h, top = _heights_top(partition, castle)
    a = build.build_base(partition, castle, h, top)
    b = build.build_base(partition, castle, h, top)
    assert a is not b and len(made) == 2


def test_builds_on_several_threads_share_one_base_and_agree(demo):
    """Builds run on worker threads; the kept base is read by several at once."""
    from guildmodel.core.model import build, build_castle_model
    partition, hinges = demo
    castle = _featured()
    want = _bits(build_castle_model(partition, castle, hinges))
    build.forget_bases()
    got, errors = [], []

    def run():
        try:
            got.append(_bits(build_castle_model(partition, castle, hinges)))
        except Exception as exc:                                  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=run) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not errors
    assert len(got) == 4 and all(g == want for g in got)
