"""`castle_ops._rdp` in plain arithmetic, its answers unchanged (2026-12-06,
the report's C16).

The simplifier was 12 % of a front's Generate at step-over 0.9 and 22 % at
0.2, nearly all of it numpy's cost of a call per split (`np.cross`,
`np.linalg.norm`) on spans a few points long. It now works the short spans in
plain floats and the long ones in numpy without the per-call wrappers, and it
must keep every point it kept: the programs are the machine's, and a point
moved by a rounding is a program changed.

`_reference` below is the simplifier as it was, kept here as the measure.
"""
from __future__ import annotations

import glob
import os
from pathlib import Path

import numpy as np
import pytest

from guildmodel.core.project.schema import CastleCamParams, CastleParams


def _reference(points, tol):
    """`castle_ops._rdp` before 2026-12-06, word for word."""
    if len(points) < 3:
        return points
    pts = np.asarray(points, dtype=float)
    keep = np.zeros(len(pts), dtype=bool)
    keep[0] = keep[-1] = True
    stack = [(0, len(pts) - 1)]
    while stack:
        i0, i1 = stack.pop()
        if i1 - i0 < 2:
            continue
        seg = pts[i1] - pts[i0]
        norm = np.linalg.norm(seg)
        if norm == 0:
            d = np.linalg.norm(pts[i0 + 1:i1] - pts[i0], axis=1)
        else:
            d = np.linalg.norm(np.cross(pts[i0 + 1:i1] - pts[i0], seg / norm), axis=1)
        imax = int(np.argmax(d))
        if d[imax] > tol:
            mid = i0 + 1 + imax
            keep[mid] = True
            stack += [(i0, mid), (mid, i1)]
    return [tuple(p) for p in pts[keep]]


def _identical(a, b) -> bool:
    """The same points, the same numbers to the bit, the same types."""
    if a is b:
        return True
    if len(a) != len(b):
        return False
    for p, q in zip(a, b):
        if len(p) != len(q):
            return False
        for x, y in zip(p, q):
            if type(x) is not type(y):
                return False
            if not (x == y or (x != x and y != y)):
                return False
            if x == 0.0 and np.signbit(x) != np.signbit(y):
                return False
    return True


def _polylines():
    rng = np.random.default_rng(20261206)
    out = []
    for n in (3, 4, 5, 8, 20, 25, 26, 27, 60, 200, 1500):
        t = np.linspace(0.0, 1.0, n)
        out.append(np.column_stack([40 * t, 3 * np.sin(9 * t), 1.5 * np.cos(5 * t)]))
        out.append(np.cumsum(rng.normal(scale=0.05, size=(n, 3)), axis=0))
        flat = np.column_stack([t * 10, t * 0, np.full(n, 2.5)])
        out.append(flat)                                         # every point on the chord
    ring = np.column_stack([np.cos(np.linspace(0, 2 * np.pi, 80)),
                            np.sin(np.linspace(0, 2 * np.pi, 80)), np.zeros(80)]) * 7.0
    out.append(ring)                                             # closed: a zero-length chord
    stutter = np.repeat(np.cumsum(rng.normal(scale=0.2, size=(40, 3)), axis=0), 3, axis=0)
    out.append(stutter)                                          # repeated points
    ties = np.array([[0, 0, 0], [1, 1, 0], [2, -1, 0], [3, 1, 0], [4, -1, 0], [5, 0, 0]], float)
    out.append(ties)                                             # equal distances: the first wins
    big = np.cumsum(rng.normal(scale=0.01, size=(3000, 3)), axis=0) + 1e3
    out.append(big)
    return out


@pytest.mark.parametrize("tol", [0.0, 1e-4, 0.005, 0.05, 1.0])
def test_the_simplifier_keeps_the_points_it_kept(tol):
    from guildmodel.core.cam.castle_ops import _rdp
    for pts in _polylines():
        for given in (pts.tolist(), [tuple(p) for p in pts.tolist()],
                      [tuple(p) for p in pts]):          # Python floats, tuples, numpy floats
            assert _identical(_rdp(given, tol), _reference(given, tol))


def test_a_short_list_comes_back_as_it_came():
    from guildmodel.core.cam.castle_ops import _rdp
    for pts in ([], [(0.0, 0.0, 0.0)], [(0.0, 0.0, 0.0), (1.0, 2.0, 3.0)]):
        assert _rdp(pts, 0.01) is pts


def test_a_number_that_is_not_one_is_treated_as_before():
    """A NaN in a path is a fault upstream; whatever the simplifier did with
    it, it still does."""
    from guildmodel.core.cam.castle_ops import _rdp
    t = np.linspace(0, 1, 30)
    pts = np.column_stack([t * 10, np.sin(6 * t), t * 0])
    for bad in (np.nan, np.inf, -np.inf):
        for i in (0, 7, 29):
            p = pts.copy()
            p[i, 1] = bad
            given = [tuple(q) for q in p.tolist()]
            with np.errstate(all="ignore"):
                assert _identical(_rdp(given, 0.01), _reference(given, 0.01))


# ------------------------------------------------------------------ whole programs

_CORPUS = Path(__file__).parent / "corpus"


def _fronts():
    """The demo front (shipped), then every corpus front this machine has."""
    from guildmodel.core.geometry.regions import partition_zones
    from guildmodel.core.io_import.dxf import import_dxf
    from guildmodel.core.io_import.normalize import points_to_polygon
    root = Path(__file__).parents[1]
    raw = import_dxf(root / "tests" / "fixtures" / "demo" / "GuildDraw DXF Export.dxf")
    outline = points_to_polygon(raw["OUTLINE"][0])
    lenses = [points_to_polygon(c) for c in raw["LENS"]]
    hinges = [points_to_polygon(c) for c in raw["COMPONENT"]]
    featured = CastleParams()
    featured.pad_splay.enabled = True
    featured.eyewire_bezel.enabled = True
    featured.lens_groove.enabled = True
    yield "demo", partition_zones(outline, lenses, raw["SCULPT"]), hinges, featured
    from guildmodel.gui.component_workspace import build_workspaces_from_gdraw
    for path in sorted(glob.glob(str(_CORPUS / "*.gdraw"))):
        try:
            wss, _ = build_workspaces_from_gdraw(path)
        except Exception:                                         # noqa: BLE001
            continue
        ws = next((w for w in wss if w.castle_ready), None)
        if ws is not None:
            yield (os.path.basename(path).split()[0], ws.partition, list(ws.hinge_polys),
                   ws.castle_params or CastleParams())


def _posted(relief, castle, hinges, cam, tools):
    from guildmodel.core.cam.castle_ops import generate_castle_program, write_castle_program
    from guildmodel.core.post.grbl import GRBLPost
    tool = tools.get(cam.tool_name, tools.get("flat_3175"))
    ops = generate_castle_program(relief, castle, hinges, tool, params=cam, tools_cfg=tools)
    post = GRBLPost(job_name="rdp", material="acetate", tool_diameter_mm=3.175,
                    spindle_rpm=10000, feed_rate_mmpm=750, plunge_rate_mmpm=333,
                    safe_z_mm=castle.stock.total_pad_height_mm + 5.0)
    write_castle_program(ops, post)
    return post.to_string()


def test_every_front_posts_the_same_program_at_two_step_overs(monkeypatch):
    """The demo front, featured, and each front of the local corpus
    (`tests/corpus/`, not in the repository; absent, the demo alone), at
    step-over 0.9 and 0.2: the program posted with the simplifier as it was
    and with it now, byte for byte."""
    import yaml

    from guildmodel.core.cam import castle_ops
    from guildmodel.core.relief.castle import CUT_RES_MM
    from guildmodel.core.zmap import castle_relief

    config = Path(__file__).parents[1] / "src" / "guildmodel" / "config"
    tools_cfg = yaml.safe_load((config / "tools.yaml").read_text(encoding="utf-8"))
    tools = tools_cfg.get("tools", tools_cfg)
    plain = castle_ops._rdp
    seen = []
    for name, partition, hinges, castle in _fronts():
        relief = castle_relief(partition, castle, hinges, kernel="mesh", resolution=CUT_RES_MM)
        for stepover in (0.9, 0.2):
            cam = CastleCamParams(relief_stepover_mm=stepover)
            monkeypatch.setattr(castle_ops, "_rdp", _reference)
            before = _posted(relief, castle, hinges, cam, tools)
            monkeypatch.setattr(castle_ops, "_rdp", plain)
            after = _posted(relief, castle, hinges, cam, tools)
            assert after == before, f"{name} at step-over {stepover} posts another program"
            assert "M30" in after
        seen.append(name)
    assert seen[0] == "demo"
