"""Timing at real size (the 2026-12-05 efficiency hunt's last suggestion).

Both freezes of that season passed the suites because the fixtures were
small. These run at the size of the maker's work: a scan-sized mesh, a
front's relief at the cutting resolution. Each holds a ratio measured in
one process, not a time, so a slower machine or a laptop on battery (about
1.6 times slower) does not fail them; what fails them is a step that grows
faster than its input, or a cache that stops keeping.
"""
from __future__ import annotations

import time
from pathlib import Path

import pytest
import trimesh

ROOT = Path(__file__).parents[1]


def _best(fn, n=2):
    out = float("inf")
    for _ in range(n):
        t = time.perf_counter()
        fn()
        out = min(out, time.perf_counter() - t)
    return out


def _scan(subdivisions: int) -> bytes:
    """Most of a sphere 80 mm across, cut flat near its foot: 72,000
    triangles at 6 subdivisions, 288,000 at 7, the size of the maker's
    largest element (381,000)."""
    sph = trimesh.creation.icosphere(subdivisions=subdivisions, radius=40.0)
    cut = trimesh.intersections.slice_mesh_plane(
        sph, plane_normal=[0, 0, 1], plane_origin=[0, 0, -30.0], cap=True)
    return trimesh.exchange.stl.export_stl(cut)


def test_a_scan_sized_mesh_is_read_in_time_that_grows_with_its_triangles():
    """B2.3: reading a mesh, mending it and finding its back ran on the
    window's thread, 2.4 s on the largest element. The read is on a worker
    now; here it must also stay linear: four times the triangles in under
    eight times the time (0.7 s for 288,000 on the machine of 2026-12-06)."""
    from guildmodel.core.model import sculpt as S
    small, large = _scan(6), _scan(7)
    S.forget_sculpts()
    try:
        t_small = _best(lambda: S.load_sculpt(small, "small"))
        t_large = _best(lambda: S.load_sculpt(large, "large"))
    finally:
        S.forget_sculpts()
    assert t_large < 8.0 * t_small, (t_small, t_large)


@pytest.fixture(scope="module")
def demo():
    from guildmodel.core.geometry.regions import partition_zones
    from guildmodel.core.io_import.dxf import import_dxf
    from guildmodel.core.io_import.normalize import points_to_polygon
    raw = import_dxf(ROOT / "tests" / "fixtures" / "demo" / "GuildDraw DXF Export.dxf")
    outline = points_to_polygon(raw["OUTLINE"][0])
    lenses = [points_to_polygon(c) for c in raw["LENS"]]
    hinges = [points_to_polygon(c) for c in raw["COMPONENT"]]
    return partition_zones(outline, lenses, raw["SCULPT"]), hinges


def test_generate_and_simulate_share_one_relief_at_the_cutting_resolution(demo):
    """C14: Generate, Simulate and the bed each built the front's relief
    again, three kernel builds apiece: 1.1 s of a 2.4 s Generate. At the
    cutting resolution the second asking costs a copy, under a fifth of the
    first; asked again from nothing, it costs a whole build again."""
    from guildmodel.core import zmap
    from guildmodel.core.model import build
    from guildmodel.core.project.schema import CastleParams
    from guildmodel.core.relief.castle import CUT_RES_MM
    partition, hinges = demo
    castle = CastleParams()
    castle.pad_splay.enabled = True
    castle.eyewire_bezel.enabled = True

    def relief():
        return zmap.castle_relief(partition, castle, hinges, kernel="mesh",
                                  resolution=CUT_RES_MM)
    zmap.forget_reliefs()
    build.forget_bases()
    try:
        t = time.perf_counter()
        relief()
        cold = time.perf_counter() - t
        kept = _best(relief, n=3)
        zmap.forget_reliefs()
        build.forget_bases()
        t = time.perf_counter()
        relief()
        again = time.perf_counter() - t
    finally:
        zmap.forget_reliefs()
        build.forget_bases()
    assert kept < 0.2 * cold, (cold, kept)
    assert kept < 0.2 * again, (again, kept)
