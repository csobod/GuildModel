"""The five-operation posterior CAM recipe (BUILDPLAN M3).

Reproduces the maker's proven Fusion 360 program from the castle relief,
in order:

  1. Component Pockets — while the stock is rigid; ramp entry, no straight plunge
  2. Rough Relief  — castle surface + axial stock to leave, stock-aware
  3. Fine Relief   — final castle surface
  4. Eyewires      — through-cut contours, onion skin (no tabs)
  5. Perimeter     — same

Z is posterior height above the flat anterior face (the model/NC frame).
Through-cuts stop at the onion skin; contours leave the hand-finishing
allowance radially. Depth passes start from the stock's highest level
(blank + pad block), as the reference program does, because both contours
cross the pad-block zone.

Deliberate deviations from the reference NC (documented, both improvements):
  * relief ops are raster (boustrophedon drop-cutter), not constant-stepover
    contours — same surface, different pattern;
  * the rough pass skips regions with no stock above the target (the
    reference air-cut the whole blank at target+2), which is the point of
    the complex stock model.
"""
from __future__ import annotations
import math
from dataclasses import dataclass, field
from typing import Callable, Optional

import numpy as np
from shapely import contains_xy, prepare, segmentize
from shapely.geometry import LineString, MultiPolygon, Polygon

# Optional stage-boundary progress hook (BUILDPLAN M4.6 Part B); see
# relief.castle.ProgressFn. Default None — core never imports the GUI.
ProgressFn = Callable[[str, float], None]

from ..geometry.pocket_floor import aligned, castle_pocket_floors
from ..geometry.regions import body_interiors, body_parts
from ..project.schema import (
    CastleCamParams, CastleParams, HoldingParams, StockDefinition,
)
from ..relief.castle import CUT_RES_MM, CastleRelief, stock_top_heightfield
from ..relief.heightfield import Heightfield
from .dropcutter import cutter_location_surface
from .pocketing import _inward_offsets, _SCALE, core_rings
from .tabs import insert_tabs

Point3 = tuple[float, float, float]

# Facet-cusp target on the M13 posterior-feature chamfers: the feature-finish
# band's stepover is derived as cusp / tan(steepest feature angle).
FEATURE_CUSP_MM = 0.15

#: Floor on that stepover: two cells of the grid every posted path is built on.
#:
#: The band is finished by rings riding a heightfield of pitch `CUT_RES_MM`, and
#: each ring is densified at that pitch too, so two rings closer together than
#: two cells read the same samples. The cusp they would resolve is finer than the
#: surface's own reconstruction error — one cell on a slope θ is `res·tan(θ)` of
#: Z, which at 0.15 mm and 60° is 0.26 mm, already past the 0.15 mm cusp target.
#: Asking for a finer stepover than that buys no accuracy and costs a Z sawtooth:
#: the rings stop tracing the chamfer and start tracing the grid's quantization.
#:
#: Keyed to `CUT_RES_MM` rather than the relief's own `resolution` on purpose.
#: A relief handed to the CAM at a *preview* pitch (0.3 / 0.2) is not on a path
#: that ends in a `.nc` — see the note on `CUT_RES_MM` — and the toolpath must
#: not quietly change because of the grid someone happened to preview on.
#:
#: This floor used to be a bare `0.12` mm, chosen with no reference to
#: `CUT_RES_MM` and therefore *below* it. Corner Optical's Hyde Park frame posted
#: **966 Z reversals, 53.1 per 100 mm, and 1152 mm of Z travel** in the Features
#: op on rings whose Z should barely move at all — they are the chamfer's level
#: curves. At two cells that becomes 122 reversals and 198 mm of Z. The cut
#: simulator puts the finish cost at +6% uncut cells in the nosepad zone
#: (783 → 832) and +0.16 mm worst-proud, because the flat tool's reach into the
#: splay concavity — 2.5 mm proud at *any* stepover — is what actually limits
#: that surface, not the facet ridge.
#:
#: NOTE this does not bound the worst Z *amplitude*, which stays ~4.3 mm however
#: the stepover is set: that comes from feature rings crossing the nosepad tower
#: wall, and whether a ring lands on the wall is chaotic in the stepover (0.40 mm
#: measures worse than 0.12 mm). Slope-masking the relief is what owns that.
FEATURE_STEP_MIN_MM = 2.0 * CUT_RES_MM


@dataclass(frozen=True)
class OpCut:
    """The post context one op was generated under.

    On a bed program the parts come from different materials, and a tool the
    front and a block share cannot carry both materials' feeds in one
    `ToolSetting`; the block's depth per pass and its lead-in are its own as
    well. So each op says what it was built for, and the post adopts it as
    the op begins. A single-component program leaves this None and the
    program's tool settings rule, exactly as before.
    """
    feed_rate_mmpm: float
    plunge_rate_mmpm: float
    spindle_rpm: int
    contour_stepdown_mm: float
    contour_lead_in: str
    contour_ramp_angle_deg: float


@dataclass
class CamOp:
    name: str
    paths: list[list[Point3]] = field(default_factory=list)
    # The tool this op is cut with (a tools.yaml entry dict, with a "name" key).
    # None = the program's single global tool (BUILDPLAN M1–M5 behavior). Per-op
    # tools are assigned in generate_castle_program from CastleCamParams.op_tools
    # (multi-tool jobs, BUILDPLAN M6.1) — the post, sim, cut-time model and
    # fixture-clearance check all read it.
    tool: dict | None = None
    #: Per-component post context on a shared program (the bed): see `OpCut`.
    cut: OpCut | None = None
    #: What the generator left out and why — a hole narrower than the tool,
    #: say — in the maker's words. Every posting path logs these; they never
    #: reach the file.
    notes: list = field(default_factory=list)

    @property
    def tool_name(self) -> str | None:
        return self.tool.get("name") if self.tool else None

    def z_range(self) -> tuple[float, float]:
        zs = [p[2] for path in self.paths for p in path]
        return (min(zs), max(zs)) if zs else (np.nan, np.nan)

    def xy_bounds(self) -> tuple[float, float, float, float]:
        xs = [p[0] for path in self.paths for p in path]
        ys = [p[1] for path in self.paths for p in path]
        return min(xs), min(ys), max(xs), max(ys)

    def path_length_mm(self) -> float:
        """Total 3D cutting length over all paths (rapids between paths excluded)."""
        total = 0.0
        for path in self.paths:
            if len(path) > 1:
                pts = np.asarray(path, dtype=np.float64)
                total += float(np.linalg.norm(np.diff(pts, axis=0), axis=1).sum())
        return total


# CastleCamParams now lives in project.schema (persisted with the project and
# editable from the CAM tab, BUILDPLAN M4.8); re-exported here so existing
# callers keep importing it from cam.castle_ops.
_DEFAULT_CAM = CastleCamParams()

# What must precede what in the front's program (`cam.sequence`, 2026-09-27).
# The relief is a chain — the pockets into the flat blank, rough before fine
# before the features that finish it, then the inside through-cuts, the groove
# in the eyewire wall, and the perimeter that releases the part — so every tier
# holds one op and the least-work-first rule has nothing to trade. Wired for
# uniformity with the temple; a front posts unchanged whatever its tools. (The
# pockets shared a tier with the roughing at first; with the hinge tool also on
# the fine relief that tool outweighed the rough one and the pockets moved after
# the roughing, which the release notes had promised would not happen.)
CASTLE_OP_TIERS: tuple[frozenset[str], ...] = (
    frozenset({"Component Pockets"}),
    frozenset({"Rough Relief"}),
    frozenset({"Fine Relief"}),
    frozenset({"Features"}),
    frozenset({"Emboss Finish"}),   # the fine pass over a sculpt, after the band it stands in (M22)
    frozenset({"Inlays"}),       # the seats, after the relief finishes what they measure from (§8a)
    frozenset({"Eyewires"}),
    frozenset({"Holes"}),
    frozenset({"Lens Groove"}),
    frozenset({"Perimeter"}),
)


def resolve_tool(name: str, tools_cfg: dict, default: dict | None = None) -> dict:
    """A normalized tool dict for `name` from a tools.yaml mapping.

    Always carries a "name" key so downstream (post / sim / cut-time) can group
    by tool. Falls back to `default` (then the first available tool) when the
    name is unknown — generation never crashes on a stale assignment.
    """
    entry = tools_cfg.get(name)
    if entry is None:
        if default is not None:
            return default
        name, entry = next(iter(tools_cfg.items()))
    t = dict(entry)
    t.setdefault("name", name)
    return t


def _same_tool(a: dict, b: dict) -> bool:
    return (a.get("type") == b.get("type")
            and abs(a.get("radius_mm", 0.0) - b.get("radius_mm", 0.0)) < 1e-9)


# ------------------------------------------------------------------ helpers

#: A span of at most this many inner points is measured in plain floats; a
#: longer one in numpy. Below it numpy's cost of a call outweighs its speed
#: per point (measured over every span of a front's Generate, 2026-12-06).
_RDP_PLAIN_SPAN = 24


def _rdp(points: list[Point3], tol: float) -> list[Point3]:
    """Ramer–Douglas–Peucker on 3D polylines (iterative).

    **Every number is worked as it was by `np.cross` and `np.linalg.norm`**,
    in the same order of operations, so the points kept are the points that
    were kept, to the bit: the posted programs must not move. The cross
    product is the three differences of products; a distance is
    `sqrt((x*x + y*y) + z*z)`, the order `norm(..., axis=1)` sums in; plain
    floats and numpy round each operation alike. The chord's length is still
    `np.linalg.norm`, whose dot product may sum another way (it does on this
    machine's BLAS in one case in ten), and the first of equal distances
    still wins. A path holding a NaN or an infinity keeps numpy's arithmetic
    throughout, whose maximum treats a NaN otherwise than a comparison does.
    `tests/test_rdp_plain.py` holds it to the old simplifier, point for
    point and program for program.

    It was 12 % of a front's Generate at step-over 0.9 and 22 % at 0.2,
    nearly all of it numpy's cost of a call on spans a few points long.
    """
    if len(points) < 3:
        return points
    pts = np.asarray(points, dtype=float)
    n = len(pts)
    keep = np.zeros(n, dtype=bool)
    keep[0] = keep[-1] = True
    X, Y, Z = (np.ascontiguousarray(pts[:, k]) for k in range(3))
    xs, ys, zs = X.tolist(), Y.tolist(), Z.tolist()
    plain = _RDP_PLAIN_SPAN if np.isfinite(pts).all() else -1
    norm, sqrt, fsqrt = np.linalg.norm, np.sqrt, math.sqrt
    stack = [(0, n - 1)]
    while stack:
        i0, i1 = stack.pop()
        if i1 - i0 < 2:
            continue
        length = float(norm(pts[i1] - pts[i0]))
        x0, y0, z0 = xs[i0], ys[i0], zs[i0]
        if length != 0:
            ux, uy, uz = (xs[i1] - x0) / length, (ys[i1] - y0) / length, (zs[i1] - z0) / length
        if i1 - i0 - 1 <= plain:
            far, imax = -1.0, 0
            for j in range(i0 + 1, i1):
                ax, ay, az = xs[j] - x0, ys[j] - y0, zs[j] - z0
                if length != 0:
                    ax, ay, az = ay * uz - az * uy, az * ux - ax * uz, ax * uy - ay * ux
                dj = fsqrt(ax * ax + ay * ay + az * az)
                if dj > far:
                    far, imax = dj, j - i0 - 1
        else:
            ax, ay, az = X[i0 + 1:i1] - x0, Y[i0 + 1:i1] - y0, Z[i0 + 1:i1] - z0
            if length != 0:
                ax, ay, az = ay * uz - az * uy, az * ux - ax * uz, ax * uy - ay * ux
            d = sqrt(ax * ax + ay * ay + az * az)
            imax = int(d.argmax())
            far = d[imax]
        if far > tol:
            mid = i0 + 1 + imax
            keep[mid] = True
            stack += [(i0, mid), (mid, i1)]
    return [tuple(p) for p in pts[keep]]


#: How far past the tool-center region a link may stray, mm: the rings lie on
#: its boundary, and the slack keeps a link along one inside it.
_LINK_TOL_MM = 0.01


def _ramp_down(ring_xy, z_from: float, z_to: float, ramp_step: float) -> list[Point3]:
    """Laps of a closed ring (its first point repeated last), descending
    `ramp_step` per lap from `z_from` to `z_to`: no straight plunge into the
    material. Ends on the ring's first point at `z_to`."""
    path: list[Point3] = [(*ring_xy[0], z_from)]
    n = len(ring_xy)
    z = z_from
    while z > z_to + 1e-9:
        z_next = max(z_to, z - ramp_step)
        for i in range(1, n):
            t = i / (n - 1)
            path.append((*ring_xy[i], z + (z_next - z) * t))
        z = z_next
    return path


def _ring_to_points(scaled_ring: list[list[int]], z: float) -> list[Point3]:
    pts = [(p[0] / _SCALE, p[1] / _SCALE, z) for p in scaled_ring]
    pts.append(pts[0])          # close the loop
    return pts


def _poly_rings(poly: Polygon, tool_radius_mm: float, stepover_mm: float) -> list[list[list[int]]]:
    scaled = [[int(x * _SCALE), int(y * _SCALE)] for x, y in poly.exterior.coords]
    return _inward_offsets(scaled, tool_radius_mm, stepover_mm)


def fixture_screws(fixture: dict | None, blank: str = "front") -> list[tuple[float, float, float]]:
    """The fixture's hold-down screws under a blank, ``(x, y, head radius)`` in
    the blank's design frame (its zone's center at the origin, as
    `fixture_clearance_violations` reads it): the screws inside the zone."""
    if not fixture:
        return []
    zone = (fixture.get("blank_zones") or {}).get(blank)
    if not zone:
        return []
    x0, y0 = float(zone["x_mm"]), float(zone["y_mm"])
    x1, y1 = x0 + float(zone["width_mm"]), y0 + float(zone["height_mm"])
    cx, cy = 0.5 * (x0 + x1), 0.5 * (y0 + y1)
    r = float(fixture.get("hold_down_screw_radius_mm", 0.0) or 0.0)
    return [(float(sc["x"]) - cx, float(sc["y"]) - cy, r)
            for sc in fixture.get("hold_down_screws") or []
            if x0 <= float(sc["x"]) <= x1 and y0 <= float(sc["y"]) <= y1]


def work_holding_keepouts(
    body: Polygon, stock: StockDefinition, tool_radius_mm: float,
    *, screw_head_diameter_mm: float = 7.0, margin_mm: float = 2.0,
    is_hole=lambda ring: False, screws=(),
) -> list[tuple[float, float, float]]:
    """Keep-out circles ``(cx, cy, radius)`` the tool CENTER must stay outside when
    a pass-link retract is lowered below safe Z (BUILDPLAN M8). They mark the
    work-holding screws standing proud of the stock — the standard Guild fixture:
    one at each stock-blank corner and one at each lens center (the body's interior
    holes, every rim's on a front with separated rims). ``radius`` = screw radius +
    tool radius + margin, so the tool *edge* keeps ``margin`` clear of the head.
    Design coordinates (blank centered on origin).

    ``is_hole`` marks interior rings that are decorative OUTLINE openings rather
    than lens apertures — nothing is screwed through those, so they seed no
    keep-out (see geometry.regions.CastlePartition.is_hole).

    ``screws`` are the fixture's own (`fixture_screws`), each with its head's
    radius. The corners and the lens centers were the only keep-outs, and the
    Guild bed's screws stand at (±75, ±36) and (±32, 0): low hops passed
    straight over the inner pair on five of the eight corpus fronts, a cap
    head standing above the link plane (the 2.0 bug hunt). They are kept as
    well, the conservative reading."""
    keep_r = screw_head_diameter_mm / 2.0 + tool_radius_mm + margin_mm
    hl, hw = stock.blank_length_mm / 2.0, stock.blank_width_mm / 2.0
    centers = [(hl, hw), (-hl, hw), (hl, -hw), (-hl, -hw)]      # blank corners
    for ring in body_interiors(body):                           # lens centers
        if is_hole(ring):
            continue
        c = Polygon(ring).centroid
        centers.append((c.x, c.y))
    return ([(x, y, keep_r) for x, y in centers]
            + [(x, y, r + tool_radius_mm + margin_mm) for x, y, r in screws])


# ------------------------------------------------------------------ op 1: hinge pockets

def pocket_levels(start_z: float, floor_z: float, stepdown_mm: float) -> list[float]:
    """Axial levels a pocket is cleared at, from just under `start_z` to the floor.

    The same shape as `contour_passes` but for a blind floor: the last level is
    always exactly `floor_z`, so the pocket finishes at size no matter how the
    stepdown divides. A non-positive stepdown collapses to a single floor level
    (the guard `contour_passes` and `peck_drill` take — a hand-edited project must
    not hang the worker)."""
    if stepdown_mm <= 1e-9:
        return [floor_z]
    zs: list[float] = []
    z = start_z
    while True:
        z -= stepdown_mm
        if z <= floor_z + 1e-9:
            break
        zs.append(round(z, 6))
    zs.append(floor_z)
    return zs


def pad_footprint(stock: StockDefinition) -> Polygon | None:
    """The pad block's footprint in the design frame, or None without one."""
    from shapely.geometry import box
    if not (stock.use_pad_block and stock.pad_block_length_mm > 0
            and stock.pad_block_width_mm > 0):
        return None
    hl, hw = stock.pad_block_length_mm / 2.0, stock.pad_block_width_mm / 2.0
    return box(stock.pad_block_dx_mm - hl, stock.pad_block_dy_mm - hw,
               stock.pad_block_dx_mm + hl, stock.pad_block_dy_mm + hw)


def pocket_starts(polys: list[Polygon], stock: StockDefinition,
                  clearance_mm: float = 0.5) -> list[float]:
    """Where each pocket's descent begins on a flat blank: `clearance_mm` over
    the stock standing above it, the pad block's top where the pocket meets the
    pad block, else the blank's. The pockets are cut first, on raw stock."""
    top = float(stock.blank_thickness_mm)
    pad = pad_footprint(stock)
    return [(float(stock.total_pad_height_mm)
             if pad is not None and poly.intersects(pad) else top) + clearance_mm
            for poly in polys]


def formed_pocket_starts(polys: list[Polygon], relief: CastleRelief, tool_radius_mm: float,
                         clearance_mm: float = 0.5) -> list[float]:
    """`pocket_starts` on a pressed slab: `clearance_mm` over the slab's own
    top under each pocket and the tool's reach round it. Every pocket started
    over the slab's highest point, and four fifths of the op was air on the
    demo (the 2.0 bug hunt)."""
    from shapely import contains_xy
    top = relief.stock_top
    if top is None:
        return [float(np.nanmax(relief.field.z)) + clearance_mm for _ in polys]
    z = np.asarray(top.z, dtype=np.float64)
    rows, cols = z.shape
    xs = top.origin[0] + np.arange(cols) * top.resolution
    ys = top.origin[1] + np.arange(rows) * top.resolution
    X, Y = np.meshgrid(xs, ys)
    highest = float(np.nanmax(z))
    out = []
    for poly in polys:
        reach = poly.buffer(tool_radius_mm + top.resolution)
        under = contains_xy(reach, X.ravel(), Y.ravel()).reshape(z.shape) & np.isfinite(z)
        out.append((float(z[under].max()) if under.any() else highest) + clearance_mm)
    return out


def hinge_pocket_op(
    hinge_polys: list[Polygon],
    floor_z: float,
    start_z: float,
    tool_radius_mm: float,
    params: CastleCamParams,
    floors: list | None = None,
    starts: list | None = None,
) -> CamOp:
    """Pocket each hinge outline to floor_z in ramped levels.

    Each level is entered by lapping the outermost tool ring, descending
    ramp_step_mm per lap — no straight plunge into material — and is then cleared
    by the full inward cascade at that level. Levels are `pocket_stepdown_mm`
    apart: a pocket deeper than one stepdown used to ramp its outer ring down and
    then take the ENTIRE remaining depth in one full-depth cascade, which buries
    the cutter on anything but a shallow recess. A pocket no deeper than one
    stepdown is a single level and posts exactly the historical path.

    `floors` (one `geometry.pocket_floor.PocketFloor` or None per polygon) tilts
    a pocket's floor. The levels then run down to the lowest point the tool can
    reach, and every point is held at or above `floor + r·tan(angle)`: the
    height at which the flat end's uphill edge just touches the plane. The
    last level therefore follows the plane without gouging it. A tilted pocket
    then gets a finishing pass (`tilted_floor_finish`) that takes the cascade's
    `stepover·tan(angle)` ridges down to `pocket_finish_stepover_mm·tan(angle)`.
    Up to `2·r·tan(angle)` stays against the downhill wall, where the flat end
    cannot reach. A flat floor, or no `floors`, gets no finishing pass and posts
    exactly the historical path.

    `starts` (one height per polygon) is where each pocket's descent begins,
    above the stock that stands over it: a separated-rims mount sits under the
    pad block, where the stock is the pad's height and not the blank's
    (`pocket_starts`). Without it every pocket starts at `start_z`.
    """
    op = CamOp("Component Pockets")
    # A non-positive ramp step never descends (max(floor_z, z - 0) == z) — guard it
    # so a hand-edited project can't hang the worker (matching peck_drill): +inf ramps
    # straight to the level in one lap. The inward cascade's stepover is guarded in
    # _inward_offsets, the level spacing in pocket_levels.
    ramp_step = params.ramp_step_mm if params.ramp_step_mm > 1e-9 else float("inf")
    flat_levels = pocket_levels(start_z, floor_z, params.pocket_stepdown_mm)
    floors = list(floors) if floors is not None else [None] * len(hinge_polys)
    starts = list(starts) if starts is not None else [start_z] * len(hinge_polys)
    for poly, floor, start in zip(hinge_polys, floors, starts):
        rings = _poly_rings(poly, tool_radius_mm, params.pocket_stepover_mm)
        if not rings:
            continue
        # once more round a middle the cascade's passes do not overlap (2.0)
        rings += [[[int(round(x * _SCALE)), int(round(y * _SCALE))] for x, y in ring[:-1]]
                  for ring in core_rings(poly, tool_radius_mm, params.pocket_stepover_mm)]
        tilted = floor is not None and not floor.flat
        if floor is not None and floor.flat and floor.z_fixed != floor_z:
            # a mount, cut from its own terrace (`geometry.pocket_floor`)
            levels = pocket_levels(start, floor.z_fixed, params.pocket_stepdown_mm)
        elif tilted:
            lift = tool_radius_mm * abs(floor.slope)
            # The plane's low point over the region the tool *center* can
            # reach: over the whole pocket it sat r·tan lower than any point
            # the tool touches, and a last level under the reachable floor
            # clamped to the level before it and was posted twice.
            inset = poly.buffer(-tool_radius_mm)
            low, _ = floor.extremes(inset if not inset.is_empty else poly)
            levels = pocket_levels(start, low + lift, params.pocket_stepdown_mm)
        elif start != start_z:
            levels = pocket_levels(start, floor_z, params.pocket_stepdown_mm)
        else:
            levels = flat_levels
        ring_xy = [(p[0] / _SCALE, p[1] / _SCALE) for p in rings[0]]
        ring_xy.append(ring_xy[0])
        # Where the tool center may go: a link that leaves it cuts the wall.
        # A pocket whose first offset splits (a neck narrower than the tool)
        # linked its loops straight across the neck at full depth, and entered
        # every loop but the first sideways; such a link now ends the path,
        # and the next ring is entered as the outer one is, ramping down from
        # the level above, which the cascade has cleared (the 2.0 bug hunt).
        # A convex pocket's links all stay inside and post as before.
        reach = poly.buffer(-(tool_radius_mm - _LINK_TOL_MM), join_style="round")
        prepare(reach)

        def inside(a, b) -> bool:
            return bool(reach.covers(LineString([a[:2], b[:2]])))

        paths: list[list[Point3]] = []
        path = _ramp_down(ring_xy, start, levels[0], ramp_step) if levels else []
        above = start
        for k, level in enumerate(levels):
            if k:
                # down the outer ring from the level above, as the first level is
                path += _ramp_down(ring_xy, above, level, ramp_step)[1:]
            # level laps: outer ring once more flat, then the inward cascade
            path += [(*p, level) for p in ring_xy]
            for ring in rings[1:]:
                pts = _ring_to_points(ring, level)
                if inside(path[-1], pts[0]):
                    path += pts
                else:
                    paths.append(path)
                    ring_pts = [p[:2] for p in pts]
                    path = _ramp_down(ring_pts, above, level, ramp_step) + pts[1:]
            if k + 1 < len(levels):
                # The cascade ends on the innermost ring; come back out to the
                # outer ring's start to ramp the next level. The pocket is
                # cleared at this level, so a link that stays inside it is air.
                back = (*ring_xy[0], level)
                if inside(path[-1], back):
                    path.append(back)
                else:
                    paths.append(path)
                    path = [back]
            above = level
        paths.append(path)
        for path in paths:
            if tilted:
                pts = np.asarray(path, dtype=np.float64)
                pts[:, 2] = np.maximum(pts[:, 2],
                                       floor.z(pts[:, 0], pts[:, 1]) + lift)
                path = [tuple(p) for p in pts.tolist()]
            op.paths.append(_rdp(path, params.simplify_tol_mm))
        if tilted:
            op.paths += [_rdp(p, params.simplify_tol_mm) for p in
                         tilted_floor_finish(poly, floor, tool_radius_mm,
                                             params.pocket_finish_stepover_mm)]
    return op


def tilted_floor_finish(poly: Polygon, floor, tool_radius_mm: float,
                        stepover_mm: float) -> list[list[Point3]]:
    """Finishing lines across a tilted hinge pocket floor.

    The lines run along the floor's contours, perpendicular to its slope, so
    each line is level. Its height is `floor + r·tan(angle)`, the height at
    which the flat end's uphill edge touches the plane. The lines step
    `stepover_mm` apart from the fixed edge down the slope and zigzag. Each link
    is a straight move along the slope; it lies on the same gouge-safe surface,
    so it cuts too. A link that would leave the tool-center region (a pocket
    that is not convex) starts a new path instead. The pass follows the ramped
    cascade, so it takes only the ridges the cascade left.
    """
    # Round, like the cascade's outer ring (pyclipper JT_ROUND): a mitred
    # inset loses a sliver at every reflex corner that the cascade and the
    # simulation both treat as reachable, and the finish never visited it.
    region = poly.buffer(-tool_radius_mm, join_style="round")
    if region.is_empty:
        return []
    ax, ay = floor.axis
    tx, ty = -ay, ax                          # along the contours
    lift = tool_radius_mm * abs(floor.slope)
    xs, ys = np.asarray(poly.exterior.coords).T
    along = xs * ax + ys * ay
    across = xs * tx + ys * ty
    d0, d1 = float(along.min()), float(along.max())
    u0, u1 = float(across.min()) - 1.0, float(across.max()) + 1.0
    step = stepover_mm if stepover_mm > 1e-9 else (d1 - d0) or 1.0
    n = max(1, int(math.ceil((d1 - d0) / step)))
    reach = region.buffer(1e-6)

    def at(d: float, u: float) -> Point3:
        x, y = d * ax + u * tx, d * ay + u * ty
        return (x, y, float(floor.z(x, y)) + lift)

    paths: list[list[Point3]] = []
    path: list[Point3] = []
    flip = False
    for k in range(n + 1):
        d = d0 + (d1 - d0) * k / n
        cut = LineString([(d * ax + u0 * tx, d * ay + u0 * ty),
                          (d * ax + u1 * tx, d * ay + u1 * ty)]).intersection(region)
        segs = [g for g in getattr(cut, "geoms", [cut])
                if isinstance(g, LineString) and g.length > 1e-9]
        spans = []
        for g in segs:
            (xa, ya), (xb, yb) = g.coords[0], g.coords[-1]
            ua, ub = xa * tx + ya * ty, xb * tx + yb * ty
            spans.append((min(ua, ub), max(ua, ub)))
        spans.sort()
        if flip:
            spans = [(b, a) for a, b in reversed(spans)]
        for a, b in spans:
            start, end = at(d, a), at(d, b)
            if path and not LineString([path[-1][:2], start[:2]]).within(reach):
                paths.append(path)
                path = []
            path += [start, end]
        if spans:
            flip = not flip
    if path:
        paths.append(path)
    return paths


# ------------------------------------------------------------------ ops 2+3: relief

def _densify_xy(coords: list, spacing: float) -> np.ndarray:
    """Resample a 2D polyline to ~`spacing` point spacing (vectorised)."""
    pts = np.asarray(coords, dtype=np.float64)
    if len(pts) < 2:
        return pts
    seg = np.hypot(*np.diff(pts, axis=0).T)
    cum = np.concatenate([[0.0], np.cumsum(seg)])
    total = float(cum[-1])
    if total < spacing:
        return pts
    n = max(2, int(np.ceil(total / spacing)))
    s = np.linspace(0.0, total, n + 1)
    return np.column_stack([np.interp(s, cum, pts[:, 0]),
                            np.interp(s, cum, pts[:, 1])])


def _link_breaks(idx: np.ndarray, zline: np.ndarray,
                 gap_cells: int, max_rise_mm: float) -> np.ndarray:
    """Where to cut a relief ring into separate paths (M11 width, M-Z2 height).

    `idx` are the ring's cut-mask cells, in order; `zline` the drop-cutter height
    at every cell of the ring. Returns the split points for `np.split(idx, ...)`.

    A masked gap between two cut cells is **bridged** — the skipped cells are
    emitted at their drop-cutter height so the ring stays one sweep instead of a
    string of retract+plunge stubs. Two things disqualify a gap:

    * too **wide** (`gap_cells`) — the original M11 test;
    * too **tall** (`max_rise_mm`) — how far above its two cut neighbors the
      bridge would carry the tool. The linking was written for a thin cap, where
      that is nearly zero. Where the gap is a nosepad tower, masked out precisely
      because it stands at stock height, the bridge climbs the whole terrace step
      and comes back down at cutting feed: 5.8 mm on Corner Optical's frame.

    Consecutive cut cells have no gap between them and are never split. A gap of
    a single skipped cell does have an interior, and is judged like any other —
    one cell standing at the stock cap still lifts the tool the whole way.
    """
    span = np.diff(idx)
    rise = np.zeros(span.size)
    for t in np.flatnonzero(span > 1):
        lo, hi = int(idx[t]), int(idx[t + 1])
        rise[t] = float(zline[lo + 1:hi].max() - max(zline[lo], zline[hi]))
    return np.flatnonzero((span > gap_cells) | (rise > max_rise_mm)) + 1


def _bilinear_sample(zgrid: np.ndarray, xs: np.ndarray, ys: np.ndarray,
                     ox: float, oy: float, res: float) -> np.ndarray:
    """Bilinearly sample a heightfield at arbitrary world (xs, ys).

    The relief path runs at an angle across the grid; the nearest-cell sample
    (`zgrid[round(y), round(x)]`) snaps between adjacent rows/cols and aliases
    into a zig-zag on steep walls — the nosepad jitter the maker saw (BUILDPLAN
    M8). Bilinear follows the true cutter-location height smoothly and, being the
    faithful CL value at the exact xy, never dips below it (no convex-peak gouge —
    unlike a moving average, which lowers convex tops)."""
    cx = (xs - ox) / res
    cy = (ys - oy) / res
    x0 = np.clip(np.floor(cx).astype(int), 0, zgrid.shape[1] - 2)
    y0 = np.clip(np.floor(cy).astype(int), 0, zgrid.shape[0] - 2)
    fx = np.clip(cx - x0, 0.0, 1.0)
    fy = np.clip(cy - y0, 0.0, 1.0)
    return (zgrid[y0, x0] * (1 - fx) * (1 - fy) + zgrid[y0, x0 + 1] * fx * (1 - fy)
            + zgrid[y0 + 1, x0] * (1 - fx) * fy + zgrid[y0 + 1, x0 + 1] * fx * fy)


def contour_parallel_rings(body: Polygon, stepover_mm: float,
                           max_rings: int = 4000,
                           max_depth_mm: float | None = None) -> list[list]:
    """Concentric boundary-offset rings tiling `body` (Fusion 'Scallop' style).

    Successive inward erosions of the material polygon: the exterior shrinks and
    the lens holes grow, so the rings wrap the outline *and* every eyewire. The
    relief finish then follows the frame instead of raster-sweeping it.
    `max_depth_mm` caps the erosion (M13: the feature-finish band only needs
    rings as deep as the band reaches).
    """
    rings: list[list] = []
    d = 0.0
    for _ in range(max_rings):
        if max_depth_mm is not None and d > max_depth_mm:
            break
        region = body if d <= 0 else body.buffer(-d, join_style="round")
        if region.is_empty:
            break
        geoms = region.geoms if region.geom_type == "MultiPolygon" else [region]
        added = False
        for g in geoms:
            if g.is_empty or g.area <= 0:
                continue
            rings.append(list(g.exterior.coords))
            rings += [list(r.coords) for r in g.interiors]
            added = True
        if not added:
            break
        d += stepover_mm
    return rings


def _ring_is_ccw(coords) -> bool:
    """Shoelace sign: True when the closed ring winds counter-clockwise (M12.5)."""
    s = 0.0
    for (x0, y0), (x1, y1) in zip(coords, coords[1:]):
        s += float(x0) * float(y1) - float(x1) * float(y0)
    return s > 0.0


def order_paths_for_travel(paths: list, start: tuple = (0.0, 0.0)) -> list:
    """Greedily reorder paths so the air hop between them is short — at each step take
    the path whose START is nearest the previous path's END (M12.1).

    Only the visiting order changes: each path keeps its own points and direction, so
    the cut geometry is identical and climb/conventional sense is preserved (no
    reversal). Relief paths come out in contour-ring order, which interleaves the
    separate regions (each eyewire / bridge / nosepads) and sends the tool hopping
    across the part; this collapses that air. O(n^2), fine for per-op path counts.
    """
    n = len(paths)
    if n < 3:
        return list(paths)
    remaining = list(range(n))
    ordered: list = []
    cx, cy = start
    while remaining:
        j = min(remaining,
                key=lambda i: (paths[i][0][0] - cx) ** 2 + (paths[i][0][1] - cy) ** 2)
        p = paths[j]
        ordered.append(p)
        cx, cy = p[-1][0], p[-1][1]
        remaining.remove(j)
    return ordered


def _stitch_close_paths(paths: list, zgrid, ox: float, oy: float, res: float,
                        max_gap: float, max_rise_mm: float) -> list:
    """Merge consecutive paths whose end→start gap is ≤ `max_gap` into one continuous
    sweep, joined by a connector that rides the drop-cutter surface `zgrid` (M12.2).

    The cutter steps from one ring to the next without a retract+plunge; the connector
    follows the cutter-location surface so it never gouges (and rides over a thin cap
    just like the M11 gap-link). A wider gap — a jump to a separate region — stays its
    own path with its own entry. Run after `order_paths_for_travel`, so "close" means
    genuinely adjacent.

    **A connector has a height as well as a width** (M-Z3), for the same reason the
    M11 gap-link does and measured the same way: how far above the higher of the two
    path ends the surface between them stands. "Rides over a thin cap" is the identical
    piece of hand-waving that let `_link_breaks` drag a tool onto uncut stock — the two
    join points are cut, everything between them need not be. Over budget, the stitch
    is refused and the paths keep their own entries, which costs a retract and a plunge
    and removes exactly the same material.
    """
    if len(paths) < 2:
        return [list(p) for p in paths]
    g2 = max_gap * max_gap
    out = [list(paths[0])]
    for p in paths[1:]:
        ax, ay, az = out[-1][-1][:3]
        bx, by, bz = p[0][:3]
        d2 = (bx - ax) ** 2 + (by - ay) ** 2
        if 0.0 < d2 <= g2:
            n = max(1, int(float(np.sqrt(d2)) / res))
            zs = xs = ys = None
            if n > 1:                       # surface-riding connector, endpoints excluded
                ts = np.arange(1, n) / n
                xs = ax + (bx - ax) * ts
                ys = ay + (by - ay) * ts
                zs = _bilinear_sample(zgrid, xs, ys, ox, oy, res)
            if zs is not None and float(zs.max()) - max(az, bz) > max_rise_mm:
                out.append(list(p))         # too tall to ride: let it retract
                continue
            if zs is not None:
                out[-1].extend((float(x), float(y), float(z))
                               for x, y, z in zip(xs, ys, zs))
            out[-1].extend(p)
        elif d2 == 0.0 and abs(bz - az) <= 1e-9:
            # Coincident endpoints — the most stitchable gap there is. `0.0 < d2`
            # used to refuse it, posting a retract, a rapid that goes nowhere and
            # a plunge back to the same point: 25 dead Z cycles on Corner
            # Optical's frame. Continue the sweep, skipping the duplicate point.
            out[-1].extend(p[1:])
        else:
            out.append(list(p))
    return out


def relief_ops(
    relief: CastleRelief,
    stock: StockDefinition,
    fine_tool: dict,
    params: CastleCamParams,
    rough_tool: dict | None = None,
    feature_tool: dict | None = None,
) -> tuple[CamOp, CamOp, CamOp]:
    """Rough (surface + axial stock, stock-aware), fine (final surface), and the
    posterior-feature finish.

    `fine_tool` finishes the surface; `rough_tool` (defaults to `fine_tool`)
    bulk-removes above it. The machining region and rim-reach band are defined by
    the **finishing** tool (it has to reach every rim); each pass rides its own
    tool's drop-cutter surface — when the two tools are identical the surface is
    computed once (BUILDPLAN M6.1: drop-cutter CLS keys off the op's tool).

    **The feature band is its own op** *(2026-08-11, maker request)*. Its rings
    used to be emitted into Fine Relief, which meant they were cut with whatever
    tool finished the terraces — and the everyday intent is the opposite of
    that: a ball-nose for the chamfers and scoops, an end mill for the hinges,
    the footing and the posterior sculpting. `feature_tool` (defaults to
    `fine_tool`, so an unassigned job cuts exactly what it cut before) rides its
    own drop-cutter surface, which is the point — a ball's CLS is not a flat's,
    and emitting ball paths off a flat's surface would gouge.

    The op comes back empty when nothing is featured; the caller drops it.

    Both passes are **contour-parallel**: the toolpath is a set of boundary-
    offset rings that follow the outline and the eyewires, riding the drop-cutter
    surface — not an axis-aligned raster.

    **Rim-band clearing (BUILDPLAN M5).** A flat tool finishing a rim cannot get
    under the *not-yet-cut* lens openings / outside stock next to it — near those
    boundaries the drop-cutter rides up to stock height, leaving the rim floors
    uncut (badly so in the 10 mm pad-block zone, where the cut simulator measured
    ~14 % of the body left proud vs Fusion's ~4 %). The fix mirrors Fusion's
    rough: clear a tool-radius band of the to-be-removed material down to the
    neighboring rim level so the finish pass can reach the rim. Beyond the band
    the openings stay at stock height — the eyewire / perimeter contours cut them
    through later — so the extra clearing (and cut time) stays bounded.
    """
    from scipy.ndimage import distance_transform_edt
    rough_tool = rough_tool or fine_tool
    feature_tool = feature_tool or fine_tool
    fine_type, fine_r = fine_tool["type"], fine_tool["radius_mm"]
    rough_type, rough_r = rough_tool["type"], rough_tool["radius_mm"]
    f = relief.field
    # Relief passes follow the PRE-pocket surface so they sail over the already-cut
    # hinge pockets instead of re-diving to the floor (M8); the Component Pockets op cuts
    # the pockets, the sim verifies the full pocketed `field`.
    surf = relief.surface_field if relief.surface_field is not None else f
    res = f.resolution
    ox, oy = f.origin
    inside = relief.inside
    # A pre-formed blank (M25) brings its own top on the relief; a flat one
    # is the Stock tab's slab and pad block.
    stock_hf = (relief.stock_top if relief.stock_top is not None
                else stock_top_heightfield(stock, resolution=res, origin=f.origin,
                                           shape=f.z.shape))

    # Machining region = body grown by a finishing-tool-radius band; the band's
    # target is the relief level of the nearest body cell (so the rim floor is
    # reachable by the finishing tool). A pressed blank's surface tilts with
    # the curve (M25), and a flat tool finishes an edge that falls away from
    # it only when centered a radius past it, its whole disc over the band:
    # with one radius the uncut slab beyond held it r tan(slope) high there,
    # 0.5 to 0.8 mm along a lens opening's edge (the 2.0 bug hunt).
    tilted = float(getattr(relief, "wall_lean_mm", 0.0) or 0.0) > 0.0
    # The same holds wherever the stock past the part stands uncut, as on the
    # anterior cut first (2.0): the band takes the widest finishing tool's
    # disc beyond the edge, and the Features pass reaches its own radius past
    # it, or the uncut stock holds both tools off the feature's foot.
    beyond = bool(getattr(relief, "uncut_beyond_edge", False))
    reach_r = max(fine_r, float(feature_tool["radius_mm"]) if feature_tool else 0.0)
    band_mm = max((2.0 * reach_r) if beyond else fine_r * (2.0 if tilted else 1.0),
                  params.relief_stepover_mm)
    dist, (iy, ix) = distance_transform_edt(
        ~inside, sampling=res, return_indices=True
    )
    nearest_relief = surf.z[iy, ix]
    band = inside | (dist <= band_mm + 1e-9)
    cam_z = np.where(band, np.minimum(nearest_relief, stock_hf.z), stock_hf.z)
    cam_hf = Heightfield(z=cam_z, origin=f.origin, resolution=res)

    cls_fine = cutter_location_surface(cam_hf, fine_type, fine_r)
    if _same_tool(rough_tool, fine_tool):
        cls_rough_surf = cls_fine
    else:
        cls_rough_surf = cutter_location_surface(cam_hf, rough_type, rough_r)

    # Each op's cut mask compares its own tool's surface against its OWN tool's
    # stock ceiling (M-Z4). This used to be one `stock_cls` computed with the
    # rough tool and borrowed by everyone — harmless while every op ran the same
    # tool, wrong the moment they differ: a ball's ceiling rolls down the
    # pad-block cliff where a flat's plateaus over it, so a ball fine pass
    # measured against the flat's ceiling kept 172 cells (demo, ceiling delta up
    # to the full 4 mm cliff) that the ball itself had nothing to cut, and would
    # ride at its own stock height. With the tools reversed the same borrow
    # flips to material silently left standing. One surface per distinct tool;
    # the everyday single-tool job computes exactly one, as before.
    _ceilings: dict = {}

    def _stock_ceiling(ttype: str, r: float) -> np.ndarray:
        key = (ttype, round(r, 6))
        if key not in _ceilings:
            _ceilings[key] = cutter_location_surface(stock_hf, ttype, r).z
        return _ceilings[key]

    stock_fine_z = _stock_ceiling(fine_type, fine_r)
    stock_rough_z = _stock_ceiling(rough_type, rough_r)

    eps = params.skim_epsilon_mm
    fine = CamOp("Fine Relief")
    rough = CamOp("Rough Relief")
    features = CamOp("Features")

    rows, cols = cls_fine.z.shape
    z_fine = cls_fine.z
    z_rough = np.minimum(cls_rough_surf.z + params.rough_axial_stock_mm, stock_rough_z)
    # rough only where stock actually sits above the rough target
    cut_rough = band & ((cls_rough_surf.z + params.rough_axial_stock_mm) < stock_rough_z - eps)

    machining = relief.partition.body.buffer(band_mm, join_style="round")

    # Bridge a ring's masked gaps up to `relief_link_gap_mm` (the cutter rides over the
    # thin cap at its drop-cutter height) so a ring shattered by the cut mask becomes
    # one long sweep instead of a string of retract+plunge stubs ("drill holes"); a run
    # still shorter than `relief_min_run_mm` is dropped (negligible material).
    #
    # **A gap has a height as well as a width** (M-Z2). Bridging re-emits the skipped
    # cells at their drop-cutter height, and "the thin cap" in the paragraph above is
    # doing a lot of work: where the gap is the nosepad tower — masked out precisely
    # because it sits AT stock height — riding across it drives the tool from the
    # terrace up to the cap and back down at cutting feed. That is the residual left
    # after the M-Z1 stepover floor on Corner Optical's frame: 60% of the remaining
    # spike peaks land within 0.2 mm of the 10.00 mm stock top, the worst of them a
    # 5.8 mm climb out of the 4.2 mm eyewire terrace. The comment on the cut mask
    # below already names this failure ("Z bouncing 5↔10") — the mask prevents it and
    # the bridge put it back.
    gap_cells = max(1, int(round(params.relief_link_gap_mm / res)))
    min_cells = max(2, int(round(params.relief_min_run_mm / res)))
    max_rise = params.relief_link_max_rise_mm

    def _emit(op: CamOp, zgrid: np.ndarray, mask: np.ndarray,
              rings: list[list] | None = None) -> None:
        if rings is None:
            rings = contour_parallel_rings(machining, params.relief_stepover_mm)
        _emit_rings(op, zgrid, mask, rings, ox, oy, res, gap_cells, min_cells, max_rise,
                    params.simplify_tol_mm)

    # Finish only where the target sits BELOW the stock surface; skip every flat-top
    # cell that already sits at stock height (the nosepad tower caps + the outside
    # band). Cutting those removes zero material but makes the concentric rings weave
    # in and out of the cap — Z bouncing 5↔10 (back-and-forth) and short runs with a
    # retract between (pecking), slow and hard on the tool. The cap is the highest
    # point of the frame = the uncut blank back; to give it a machined top, lower the
    # nosepad height a hair (a design param) rather than skim at stock height.
    # Fine and rough tile the same machining region at the same stepover, so their
    # concentric ring set is identical — build it once and share it (each _emit only
    # reads the rings, reversing/densifying its own copies, so sharing is safe).
    base_rings = contour_parallel_rings(machining, params.relief_stepover_mm)
    _emit(fine, z_fine, band & (z_fine < stock_fine_z - eps), rings=base_rings)
    _emit(rough, z_rough, cut_rough, rings=base_rings)
    # Feature-finish band (M13): on a chamfer the contour rings are its level
    # curves, so a flat tool leaves facet ridges of stepover*tan(slope) between
    # them — 0.52 mm at 30°/0.9 mm, over the sim's 0.5 mm completeness gate.
    # Add fine rings CONFINED to the posterior-feature bands at a cusp-derived
    # stepover (the rim-band pattern): cost stays proportional to feature area.
    fb = relief.feature_band
    z_feat = z_fine
    if fb is not None and fb.any() and relief.feature_max_slope_deg > 0.0:
        from scipy.ndimage import binary_dilation
        slope = math.radians(min(85.0, max(5.0, relief.feature_max_slope_deg)))
        f_step = min(params.relief_stepover_mm,
                     max(FEATURE_STEP_MIN_MM, FEATURE_CUSP_MM / math.tan(slope)))
        # The feature op rides its OWN tool's drop-cutter surface. A ball and a
        # flat of the same radius have different cutter-location surfaces on
        # every sloped cell, which is the whole of the maker's reason for
        # wanting a separate tool here; emitting one tool's paths off the
        # other's surface would put the ball through the chamfer.
        stock_feat_z = stock_fine_z
        if not _same_tool(feature_tool, fine_tool):
            z_feat = cutter_location_surface(
                cam_hf, feature_tool["type"], feature_tool["radius_mm"]).z
            stock_feat_z = _stock_ceiling(feature_tool["type"],
                                          feature_tool["radius_mm"])
        # cover band-edge rounding; past an uncut edge, the tool's own radius
        reach_cells = 2
        if beyond:
            reach_cells = max(2, int(math.ceil((float(feature_tool["radius_mm"]) + res) / res)))
        fb_wide = binary_dilation(fb, iterations=reach_cells)
        dist_in = distance_transform_edt(inside, sampling=res)
        d_max = float(dist_in[fb_wide & inside].max()) + band_mm + f_step
        f_rings = contour_parallel_rings(machining, f_step, max_depth_mm=d_max)
        _emit(features, z_feat, fb_wide & band & (z_feat < stock_feat_z - eps),
              rings=f_rings)
    # Contour-ring emission interleaves the separate regions; reorder each pass so the
    # tool works the part in nearest-neighbor order instead of hopping across it (M12.1),
    # then stitch the now-adjacent rings into continuous surface-riding sweeps so a region
    # takes one entry instead of one plunge per ring (M12.2) — under the same rise budget
    # the gap links answer to, since a connector rides the same surface (M-Z3).
    link = params.relief_link_gap_mm
    fine.paths = _stitch_close_paths(order_paths_for_travel(fine.paths),
                                     z_fine, ox, oy, res, link, max_rise)
    rough.paths = _stitch_close_paths(order_paths_for_travel(rough.paths),
                                      z_rough, ox, oy, res, link, max_rise)
    features.paths = _stitch_close_paths(order_paths_for_travel(features.paths),
                                         z_feat, ox, oy, res, link, max_rise)
    return rough, fine, features


# ------------------------------------------------------------------ ops 4+5: contours

class NoOperationsError(ValueError):
    """Every operation in a program was switched off (M16 per-op enable).

    Its own type so the GUI can report the maker's own choice as a plain sentence
    instead of the IndexError traceback the posting paths used to raise on
    ``ops[0]``.
    """


def require_ops(ops: list[CamOp], what: str = "This part") -> list[CamOp]:
    """Return `ops`, or raise `NoOperationsError` when there is nothing to cut."""
    if not ops:
        raise NoOperationsError(
            f"{what} has no operations to cut — every operation is switched off "
            f"in the Cut tab, or the geometry produced no toolpaths. Re-enable at "
            f"least one operation and generate again."
        )
    return ops


#: How far past the pad block's footprint, beyond the tool's radius, a pass
#: over it starts and ends, mm: the tool goes down there in air.
AIR_ENTRY_MARGIN_MM = 0.5
#: The longest step along a contour ring when it is cut into runs, mm.
RUN_SAMPLE_MM = 0.5


def _keep_runs(keep: np.ndarray) -> list[np.ndarray] | None:
    """The stretches of a closed ring's vertices (the closing duplicate left
    off) where `keep` holds, as index runs in the ring's own direction, each
    widened by one vertex at either end, where the pass is in air. None when
    `keep` holds everywhere: the whole ring is cut, closed, as before."""
    n = len(keep)
    if n == 0 or keep.all():
        return None
    if not keep.any():
        return []
    s0 = int(np.flatnonzero(~keep)[0])              # start outside every run,
    order = (np.arange(n) + s0) % n                 # so none wraps the seam
    k = keep[order]
    runs, i = [], 1
    while i < n:
        if not k[i]:
            i += 1
            continue
        j = i
        while j < n and k[j]:
            j += 1
        runs.append(order[np.arange(i - 1, j + 1) % n])
        i = j
    return runs


def contour_passes(top_z: float, skin_z: float, stepdown_mm: float) -> list[float]:
    """Depth passes from the stock's top level down to the onion skin."""
    # A non-positive stepdown never advances the loop below — guard the primitive
    # (the schema/UI floor it, but a hand-edited project, or a material/machine with
    # max_doc_mm <= 0 clamped in through model_copy, must not hang the worker, the
    # same guard peck_drill takes): collapse to a single full-depth pass to the skin.
    if stepdown_mm <= 1e-9:
        stepdown_mm = max(top_z - skin_z, 1e-9)
    zs: list[float] = []
    z = top_z
    while True:
        z -= stepdown_mm
        if z <= skin_z + 1e-9:
            break
        zs.append(round(z, 6))
    zs.append(skin_z)
    return zs


def contour_op(
    name: str,
    polys: list[Polygon],
    side: str,                    # "inside" (eyewires) | "outside" (perimeter)
    tool_radius_mm: float,
    allowance_mm: float,
    top_z: float,
    skin_z: float,
    params: CastleCamParams,
    holding: "HoldingParams | None" = None,
    surface_top=None,
    surface_bottom=None,
    pad: Polygon | None = None,
    blank_top_z: float | None = None,
) -> CamOp:
    """Depth-stacked offset contour passes.

    `pad` and `blank_top_z` start each ring where the stock over it stands: a
    ring the tool keeps clear of the pad block's footprint starts at the
    blank's top, `blank_top_z`, not the pad's, `top_z` (the 2.0 bug hunt). A
    ring that crosses the pad is cut whole only below the blank's top; above
    it the pad alone has material, so each pass there cuts the ring's runs
    over the pad, going down and coming out in air past its edge. Whole
    rings there ran a quarter of the contours' feed through air, about a
    minute a front (2.0).

    On a pre-formed blank (M25) `surface_top` and `surface_bottom` are the
    pressed slab's envelopes (`Heightfield`s on the relief grid): each pass
    then follows the curve, a stepdown below the local top, and stops a skin
    above the local bottom — the skin measured along the local normal, so a
    tilted wall keeps the thickness the maker asked for. The tabs ride the
    local floor the same way. Without them the stack is flat, as before.

    `holding` (M16) applies only where the caller passes it — the op that RELEASES
    the part. With ``strategy="tabs"`` the stack runs to the anterior face (z = 0)
    instead of stopping at `skin_z`, and the last pass rises over the uncut
    bridges. Left None (or on ``skin``), the historical onion-skin stack is emitted
    unchanged. Inside contours deliberately never get tabs — see `HoldingParams`.
    """
    op = CamOp(name)
    offset = tool_radius_mm + allowance_mm
    # Climb (default): an inside contour runs CCW and an outside contour CW, so the
    # chip thins to zero against a uniform down-cut wall (M12.5). Conventional
    # reverses both — the choice on a machine whose backlash makes climb pull the
    # cutter in (M16). The buffered exterior's winding isn't guaranteed either way,
    # so the direction is forced here rather than assumed.
    want_ccw = (side == "inside") if params.cut_direction == "climb" else (side == "outside")
    rings: list[list[tuple[float, float]]] = []
    for poly in polys:
        buffered = poly.buffer(offset if side == "outside" else -offset, join_style="round")
        geoms = buffered.geoms if buffered.geom_type == "MultiPolygon" else [buffered]
        found = 0
        for g in geoms:
            if g.is_empty:
                continue
            coords = list(g.exterior.coords)
            if _ring_is_ccw(coords) != want_ccw:
                coords = coords[::-1]
            rings.append(coords)
            found += 1
        if not found and side == "inside":
            # An opening the tool cannot enter offsets away to nothing. Said,
            # not skipped in silence: the cut report cannot see a hole that
            # was never cut, and the maker found it on the part.
            x0, y0, x1, y1 = poly.bounds
            op.notes.append(
                f"{name}: an opening about {x1 - x0:.1f} x {y1 - y0:.1f} mm is narrower "
                f"than the {2.0 * offset:.2f} mm a {2.0 * tool_radius_mm:.3f} mm tool needs "
                f"with its {allowance_mm:.2f} mm allowance, and was skipped; cut it with a "
                "smaller tool")

    tabs = holding is not None and holding.tabs_on()
    if surface_top is not None and surface_bottom is not None:
        _curved_contour(op, rings, surface_top, surface_bottom, skin_z, params, holding, tabs)
        return op
    # Tabs hold the part instead of the skin, so the stack must reach the anterior
    # face. Never below it: the fixture's blank zone and hold-down screws are there.
    floor_z = 0.0 if tabs else skin_z
    # Ring-major ordering: finish one ring through its full depth stack before
    # moving to the next (Fusion's order). Depth-major (the old order)
    # alternated lenses at each level, adding a long OD<->OS traverse per pass
    # — the back-and-forth that dramatically inflates eyewire cut time.
    def ring_top(ring) -> float:
        if pad is None or blank_top_z is None or blank_top_z >= top_z:
            return top_z
        swept = LineString([(x, y) for x, y, *_ in ring]).buffer(tool_radius_mm)
        return top_z if swept.intersects(pad) else blank_top_z

    over_pad = None
    if pad is not None and blank_top_z is not None and blank_top_z < top_z:
        over_pad = pad.buffer(tool_radius_mm + AIR_ENTRY_MARGIN_MM)
        prepare(over_pad)

    for ring in rings:
        start = ring_top(ring)
        passes = contour_passes(start, floor_z, params.contour_stepdown_mm)
        tab_h = tab_height_for(passes, start, holding.tab_height_mm) if tabs else 0.0
        # A ring that crosses the pad: its runs over it, for the passes above
        # the blank's top (None when the whole ring lies over the pad). Cut from
        # the ring as the full passes simplify it, so a run lies on their path
        # exactly and the wall keeps one line through the blank's top.
        runs = dense = None
        if over_pad is not None and start > blank_top_z:
            simple = [(x, y) for x, y, _ in _rdp([(x, y, 0.0) for x, y in ring],
                                                 params.simplify_tol_mm)]
            dense = np.asarray(segmentize(LineString(simple), RUN_SAMPLE_MM).coords)[:-1, :2]
            runs = _keep_runs(contains_xy(over_pad, dense[:, 0], dense[:, 1]))
        for i, z in enumerate(passes):
            if tabs and i == len(passes) - 1:
                # Only the last pass carries the bridges; the passes above it are at
                # depth the tab tops don't reach, so tabbing them would cut air.
                pts = insert_tabs([(x, y) for x, y, *_ in ring], holding.tab_count,
                                  holding.tab_width_mm, tab_h, z)
            elif runs is not None and z >= blank_top_z - 1e-9:
                for idx in runs:
                    op.paths.append(_rdp([(float(dense[j, 0]), float(dense[j, 1]), z)
                                          for j in idx], params.simplify_tol_mm))
                continue
            else:
                pts = [(x, y, z) for x, y in ring]
            op.paths.append(_rdp(pts, params.simplify_tol_mm))
    return op


def _surface_along(field, xy: np.ndarray) -> np.ndarray:
    """A heightfield sampled along a ring, the cells outside it filled with
    the ring's own extreme so a point past the blank's edge rides level."""
    ox, oy = field.origin
    z = _bilinear_sample(field.z, xy[:, 0], xy[:, 1], ox, oy, field.resolution)
    if np.isnan(z).any():
        fill = np.nanmax(z) if np.isfinite(z).any() else 0.0
        z = np.where(np.isnan(z), fill, z)
    return z


def _curved_contour(op: CamOp, rings, surface_top, surface_bottom, skin_mm: float,
                    params: CastleCamParams, holding, tabs: bool) -> None:
    """The depth stack on a stock of varying top or bottom: a pre-formed blank
    (M25). See `contour_op`. (M24's side two on its spacer cut here too; since
    2.0 the anterior makes no through-cut.)

    Each pass cuts only where it goes deeper than the one before. Where the
    bottom is high, under a pressed slab's thin parts, the passes reach the
    floor early, and they rode it whole in air to the last (2.0). With tabs,
    the passes before the last stop over the tabs' tops, so the last pass is
    deep enough everywhere to leave them: the tab height was the least depth
    of that pass along the ring, which is nothing where the floor is reached
    early, and such a part was released with no tabs at all (2.0)."""
    res = float(surface_bottom.resolution)
    gy, gx = np.gradient(surface_bottom.z, res)
    tilt = np.sqrt(np.nan_to_num(gx) ** 2 + np.nan_to_num(gy) ** 2)
    from ..relief.heightfield import Heightfield
    tilt_field = Heightfield(z=tilt, origin=surface_bottom.origin, resolution=res)
    step = params.contour_stepdown_mm if params.contour_stepdown_mm > 1e-9 else 1e9
    for ring in rings:
        # sampled finely, so the floor's steps are where they are on the ring
        xy = np.asarray(segmentize(LineString([(x, y) for x, y, *_ in ring]),
                                   RUN_SAMPLE_MM).coords, dtype=np.float64)[:, :2]
        top = _surface_along(surface_top, xy)
        bottom = _surface_along(surface_bottom, xy)
        normal_skin = skin_mm * np.sqrt(1.0 + _surface_along(tilt_field, xy) ** 2)
        floor = bottom if tabs else bottom + normal_skin
        depth = float(np.max(top - floor))
        if depth <= 1e-9:
            continue
        n = max(1, int(math.ceil(depth / step - 1e-9)))
        tab_h = 0.0
        if tabs:
            tab_h = max(0.0, min(float(holding.tab_height_mm), step if n >= 2
                                 else float(np.min(top - floor))))
        hold = floor + tab_h
        passes = [np.maximum(top - k * step, hold) for k in range(1, n)] + [floor]
        prev = top
        for i, z in enumerate(passes):
            if tabs and i == n - 1 and tab_h > 0.0:
                raised = insert_tabs([(float(x), float(y)) for x, y in xy], holding.tab_count,
                                     holding.tab_width_mm, tab_h, 0.0)
                rxy = np.asarray([(x, y) for x, y, _ in raised], dtype=np.float64)
                local = _surface_along(surface_bottom, rxy)
                op.paths.append(_rdp([(float(x), float(y), float(local[k] + dz))
                                      for k, (x, y, dz) in enumerate(raised)],
                                     params.simplify_tol_mm))
            else:
                runs = _keep_runs((z < prev - 1e-6)[:-1])
                spans = [np.arange(len(xy))] if runs is None else runs
                for idx in spans:
                    op.paths.append(_rdp([(float(xy[j, 0]), float(xy[j, 1]), float(z[j]))
                                          for j in idx], params.simplify_tol_mm))
            prev = z


def split_across_rims(polys: list[Polygon], partition) -> list[Polygon]:
    """Each pocket that reaches both rims of a separated pair, cut in two at
    the line midway between the rims; every other pocket as it is.

    On a pre-formed blank a pocket's floor is a plane fitted to the formed
    part under it, and one plane cannot follow the curve through two rims: a
    bridge mount across the gap sat 1.3 mm under one rim's floor. Each half
    keeps its run into the gap, so its step stays open at the rim's edge.
    """
    from shapely.geometry import box

    parts = getattr(partition, "parts", [])
    if len(parts) != 2:
        return list(polys)
    left, right = sorted(parts, key=lambda q: q.centroid.x)
    axis = 0.5 * (left.bounds[2] + right.bounds[0])
    out = []
    for poly in polys:
        if not (poly.intersection(left).area > 1e-6 and poly.intersection(right).area > 1e-6):
            out.append(poly)
            continue
        x0, y0, x1, y1 = poly.bounds
        for half in (box(x0 - 1.0, y0 - 1.0, axis, y1 + 1.0),
                     box(axis, y0 - 1.0, x1 + 1.0, y1 + 1.0)):
            piece = poly.intersection(half)
            if piece.geom_type == "MultiPolygon":
                piece = max(piece.geoms, key=lambda g: g.area)
            if not piece.is_empty and piece.area > 0:
                out.append(piece)
    return out


def formed_pocket_floors(hinges, castle, relief: CastleRelief) -> list:
    """The hinge pockets' floors on a pre-formed blank (M25): the pocket as
    the formed model carries it, read off the relief's own surface over each
    pocket and fit as a plane, so the pocket op follows the curve at the
    pocket's depth. ``[(polygon, PocketFloor)]`` like `castle_pocket_floors`."""
    from shapely import contains_xy, prepare
    from ..geometry.pocket_floor import PocketFloor, castle_pocket_floors
    f = relief.field
    rows, cols = f.z.shape
    ox, oy = f.origin
    res = f.resolution
    out = []
    heights = None
    if relief.partition.classified:
        from ..geometry.heights import zone_heights
        heights = zone_heights(relief.partition, castle, None)
    for poly, flat_floor in castle_pocket_floors(hinges, castle, relief.partition, heights):
        x0, y0, x1, y1 = poly.bounds
        c0, c1 = max(0, int((x0 - ox) / res)), min(cols, int((x1 - ox) / res) + 2)
        r0, r1 = max(0, int((y0 - oy) / res)), min(rows, int((y1 - oy) / res) + 2)
        xs = ox + np.arange(c0, c1) * res
        ys = oy + np.arange(r0, r1) * res
        X, Y = np.meshgrid(xs, ys)
        prepare(poly)
        inside = contains_xy(poly.buffer(-0.3), X.ravel(), Y.ravel())
        Z = f.z[r0:r1, c0:c1].ravel()
        # Over the part only: a mount across separated rims, or any pocket
        # drawn past the outline, covers cells the relief holds at 0.
        ok = inside & np.isfinite(Z) & relief.inside[r0:r1, c0:c1].ravel()
        if ok.sum() < 6:
            out.append((poly, flat_floor))
            continue
        A = np.column_stack([X.ravel()[ok], Y.ravel()[ok], np.ones(int(ok.sum()))])
        (a, b, c), *_ = np.linalg.lstsq(A, Z[ok], rcond=None)
        g = math.hypot(a, b)
        if g < 1e-6:
            out.append((poly, PocketFloor(z_fixed=float(c))))
            continue
        axis = (-a / g, -b / g)
        vx, vy = np.asarray(poly.exterior.coords).T
        along = vx * axis[0] + vy * axis[1]
        k = int(np.argmin(along))
        edge = float(along[k])
        z_fixed = float(a * vx[k] + b * vy[k] + c)
        out.append((poly, PocketFloor(z_fixed=z_fixed, axis=axis, edge=edge, slope=g)))
    return out


def tab_height_for(passes: list[float], top_z: float, requested_mm: float) -> float:
    """The tab height that can physically exist, given the depth stack.

    A tab is what the LAST pass leaves behind, so it can be no taller than that
    pass is deep: the pass above already removed everything higher, and asking for
    a 2 mm tab under a 1.5 mm final pass yields a 1.5 mm one whatever the G-code
    says. Clamping here keeps the toolpath honest; `tab_height_warning` gives the
    caller the sentence to show the maker so the silent difference is visible.
    """
    if not passes:
        return requested_mm
    prev = passes[-2] if len(passes) >= 2 else top_z
    return max(0.0, min(requested_mm, prev - passes[-1]))


def tab_height_warning(passes: list[float], top_z: float, requested_mm: float) -> str | None:
    """A one-line warning when the depth stack cannot deliver the tab asked for."""
    actual = tab_height_for(passes, top_z, requested_mm)
    if actual >= requested_mm - 1e-9:
        return None
    return (f"tab height {requested_mm:.2f} mm exceeds the final pass depth — tabs "
            f"will be {actual:.2f} mm tall; lower the depth per pass to get the "
            f"full height")


# ------------------------------------------------------------------ fixture safety

def fixture_clearance_violations(
    ops: list[CamOp],
    fixture: dict,
    tool_radius_mm: float,
    blank: str = "front",
) -> list[str]:
    """Check every toolpath point against the hold-down screw keep-outs.

    Frame coordinates are centered on the blank: frame (0,0) maps to the
    blank-zone center in machine coordinates.
    """
    zone = fixture["blank_zones"][blank]
    cx = zone["x_mm"] + zone["width_mm"] / 2.0
    cy = zone["y_mm"] + zone["height_mm"] / 2.0
    screw_r = fixture["hold_down_screw_radius_mm"]
    screws = np.array([[s["x"], s["y"]] for s in fixture["hold_down_screws"]])

    violations: list[str] = []
    for op in ops:
        # each op's own tool radius (multi-tool jobs, M6.1), else the default
        op_r = op.tool["radius_mm"] if op.tool else tool_radius_mm
        keep_r = screw_r + op_r
        for path in op.paths:
            pts = np.asarray([(p[0] + cx, p[1] + cy) for p in path])
            d2 = ((pts[:, None, :] - screws[None, :, :]) ** 2).sum(axis=2)
            hit = np.flatnonzero((d2 < keep_r**2).any(axis=1))
            if hit.size:
                x, y = pts[hit[0]]
                violations.append(
                    f"{op.name}: toolpath enters screw keep-out near "
                    f"machine ({x:.1f}, {y:.1f})"
                )
                break
    return violations


# ------------------------------------------------------------------ tool-reach gating

@dataclass
class ReachWarning:
    """An op whose assigned tool is too large to reach a feature (M6.1 task 3)."""
    op_name: str
    feature: str                 # human description, e.g. "hinge pocket"
    tool_name: str
    tool_radius_mm: float
    fits_radius_mm: float        # the largest tool radius the feature admits
    suggested_tool: str | None   # a tools.yaml entry that fits, if any

    def message(self) -> str:
        msg = (f"{self.op_name}: tool {self.tool_name} (r={self.tool_radius_mm:.2f} mm) "
               f"is too large to reach the {self.feature} "
               f"(needs r ≤ {self.fits_radius_mm:.2f} mm)")
        if self.suggested_tool:
            msg += f" — try {self.suggested_tool}"
        return msg


def _inscribed_radius(poly: Polygon, tol: float = 0.02) -> float:
    """Max inscribed-circle radius of `poly` — the largest tool that can enter
    the feature at all (the largest r with poly.buffer(-r) non-empty)."""
    if poly.is_empty or poly.area <= 0:
        return 0.0
    minx, miny, maxx, maxy = poly.bounds
    hi = 0.5 * min(maxx - minx, maxy - miny) + tol   # inradius ≤ half the min side
    lo = 0.0
    while hi - lo > tol:
        mid = 0.5 * (lo + hi)
        if poly.buffer(-mid).is_empty:
            hi = mid
        else:
            lo = mid
    return lo


def _suggest_fitting_tool(fits_radius_mm: float, tools_cfg: dict,
                          prefer_type: str | None = None) -> str | None:
    """The largest tool whose radius fits within `fits_radius_mm` (same type
    preferred). None if nothing in the table is small enough."""
    best: str | None = None
    best_r = -1.0
    for name, t in tools_cfg.items():
        r = t.get("radius_mm")
        if r is None or r > fits_radius_mm + 1e-9:
            continue
        score = r + (0.001 if prefer_type and t.get("type") == prefer_type else 0.0)
        if score > best_r:
            best, best_r = name, score
    return best


def reach_warnings(
    features: list[tuple[str, str, list[Polygon], dict]],
    tools_cfg: dict | None = None,
) -> list[ReachWarning]:
    """Warn when an op's tool can't enter a closed pocket-like feature.

    `features`: ``(op_name, feature_label, polys, tool_dict)`` per checked op.
    The check is the can-it-enter test (tool radius ≤ the feature's inscribed
    radius); when it fails and `tools_cfg` is given, a fitting tool is suggested.
    """
    out: list[ReachWarning] = []
    for op_name, label, polys, tool in features:
        good = [p for p in polys if not p.is_empty and p.area > 0]
        if not good:
            continue
        R = float(tool["radius_mm"])
        fits = min(_inscribed_radius(p) for p in good)
        if R > fits + 1e-6:
            suggested = (_suggest_fitting_tool(fits, tools_cfg, tool.get("type"))
                         if tools_cfg else None)
            out.append(ReachWarning(
                op_name, label, tool.get("name", "tool"), R, fits, suggested))
    return out


def analyze_program_reach(
    ops: list[CamOp],
    hinge_polys: list[Polygon],
    tools_cfg: dict | None = None,
    inlay_groups=(),
) -> list[ReachWarning]:
    """Reach check for a generated program: the hinge pockets (the case where
    a 2 mm pocket can't admit the 3.175 mm bulk tool) and the inlay seats
    (`inlay_groups`, what `inlay_ops.inlay_op_groups` returns: each Inlays op
    with its tool and seats, whether or not the seats admitted it — a seat the
    tool could not enter was left out of the program, and this is where that
    is said, with a tool that fits)."""
    by_name = {op.name: op for op in ops}
    features: list[tuple[str, str, list[Polygon], dict]] = []
    hinge_op = by_name.get("Component Pockets")
    if hinge_op is not None and hinge_op.tool and hinge_polys:
        features.append(("Component Pockets", "component pocket", list(hinge_polys), hinge_op.tool))
    for name, tool, seats in inlay_groups:
        for seat in seats:
            label = seat.feature.label or seat.feature.id
            features.append((name, f"inlay seat '{label}'", [seat.region], tool))
    return reach_warnings(features, tools_cfg)


@dataclass
class DepthReachWarning:
    """An op that cuts deeper than its tool's usable flute length (BUILDPLAN M7.9)."""
    op_name: str
    tool_name: str
    flute_length_mm: float
    cut_depth_mm: float

    def message(self) -> str:
        return (f"{self.op_name}: cut depth {self.cut_depth_mm:.1f} mm exceeds "
                f"{self.tool_name}'s {self.flute_length_mm:.1f} mm flute length — "
                f"the shank would rub (use a longer tool or a shallower pass)")


# Radial clearance the drageoir head keeps off the channel walls when it
# plunges (each side), before feeding out into the rim (V1 lens groove).
GROOVE_ENTRY_CLEARANCE_MM = 0.3


def lens_groove_op(
    lens_polys: list[Polygon],
    groove,                        # LensGrooveParams
    tool: dict,
) -> CamOp:
    """Side-cut the lens-bevel V with a drageoir (V1): one constant-Z climb
    loop per lens, tool center offset so the form's apex lands ON the lens
    contour — the groove bottom IS the boxed dimension. The path plunges
    inside the already-widened eyewire channel (clear of both walls), feeds
    radially out to engagement, runs the loop, and feeds back in; the posted Z
    is the TOOL TIP (the maker touches off the tip on the datum), apex =
    tip + form half-width."""
    op = CamOp("Lens Groove", tool=tool)
    head_r = float(tool.get("radius_mm") or 2.75)
    form_w = float(tool.get("groove_width_mm") or groove.width_mm)
    depth = float(groove.depth_mm)
    tip_z = float(groove.anterior_offset_mm) - form_w / 2.0
    pull = depth + GROOVE_ENTRY_CLEARANCE_MM
    for lens in lens_polys:
        center = lens.buffer(-head_r, join_style="round")
        if center.is_empty:
            continue
        if center.geom_type == "MultiPolygon":
            center = max(center.geoms, key=lambda g: g.area)
        ring = [(float(x), float(y)) for x, y in center.exterior.coords]
        # Climb (CW spindle): an inside contour runs CCW — the eyewire sense
        # (M12.5); the buffered exterior's winding isn't guaranteed.
        area2 = sum(x0 * y1 - x1 * y0
                    for (x0, y0), (x1, y1) in zip(ring, ring[1:]))
        if area2 < 0:
            ring.reverse()
        cx, cy = center.centroid.x, center.centroid.y
        sx, sy = ring[0]
        d = math.hypot(sx - cx, sy - cy) or 1.0
        entry = (sx + (cx - sx) / d * pull, sy + (cy - sy) / d * pull)
        pts = [entry] + ring + [entry]
        op.paths.append([(x, y, tip_z) for x, y in pts])
    return op


def verify_groove_op(op: CamOp, lens_polys: list[Polygon], groove,
                     tool: dict) -> list[str]:
    """Exact geometric verification of the side-cut Lens Groove op (V1).

    The top-down sim sweep deliberately skips this op — its removal is an
    undercut a Z-buffer cannot represent — so it is verified symbolically
    instead, which is STRONGER for this op class: one constant-Z loop per
    lens whose form apex lands ON the lens contour (the groove bottom is the
    boxed dimension), entered radially clear of the wall. Empty result =
    verified; any string is a defect in the generated geometry."""
    from shapely.geometry import Point
    out: list[str] = []
    head_r = float(tool.get("radius_mm") or 2.75)
    form_w = float(tool.get("groove_width_mm") or groove.width_mm)
    want_tip = float(groove.anterior_offset_mm) - form_w / 2.0
    if len(op.paths) != len(lens_polys):
        out.append(f"Lens Groove: {len(op.paths)} loop(s) for "
                   f"{len(lens_polys)} lens(es)")
    for i, (path, lens) in enumerate(zip(op.paths, lens_polys), start=1):
        zs = {round(p[2], 6) for p in path}
        if len(zs) != 1 or abs(next(iter(zs)) - want_tip) > 1e-6:
            out.append(f"Lens Groove loop {i}: not one constant-Z pass at "
                       f"the form tip ({want_tip:.3f} mm)")
        ring = path[1:-1]
        if len(ring) < 3:
            out.append(f"Lens Groove loop {i}: degenerate loop")
            continue
        dev = max(abs(lens.exterior.distance(Point(p[0], p[1])) - head_r)
                  for p in ring)
        if dev > 0.08:
            out.append(f"Lens Groove loop {i}: form apex misses the lens "
                       f"contour by up to {dev:.2f} mm")
        ex, ey = path[0][0], path[0][1]
        pull = math.hypot(ex - ring[0][0], ey - ring[0][1])
        if pull < float(groove.depth_mm):
            out.append(f"Lens Groove loop {i}: entry not pulled clear of "
                       f"the wall ({pull:.2f} mm)")
    return out


def groove_channel_width_mm(tool: dict) -> float:
    """The eyewire-channel width the drageoir needs to descend freely: its
    head plus entry clearance on both sides (feeding out only ADDS inner
    clearance, so the requirement is depth-independent)."""
    return (float(tool.get("diameter_mm") or 5.5)
            + 2.0 * GROOVE_ENTRY_CLEARANCE_MM)


def groove_warnings(groove, tool: dict, wall_top_z: float) -> list[str]:
    """Soft checks the GUI/log surface before cutting a groove (V1)."""
    out: list[str] = []
    if (tool.get("type") or "") != "groove":
        out.append(
            f"Lens Groove is assigned '{tool.get('display_name') or '?'}' — "
            "assign a groove-type (drageoir) form cutter.")
    form_d = float(tool.get("groove_depth_mm") or 0.0)
    form_w = float(tool.get("groove_width_mm") or 0.0)
    if form_d and groove.depth_mm > form_d + 1e-6:
        out.append(
            f"Groove depth {groove.depth_mm:.2f} mm exceeds the tool form's "
            f"{form_d:.2f} mm — the cut groove will be the tool's shape.")
    if form_w and abs(groove.width_mm - form_w) > 0.05:
        out.append(
            f"Groove width {groove.width_mm:.2f} mm ≠ the tool form's "
            f"{form_w:.2f} mm — the cut groove will be the tool's shape.")
    if groove.anterior_offset_mm + groove.width_mm / 2.0 >= wall_top_z:
        out.append(
            "Groove flank reaches the eyewire wall top — lower the anterior "
            "offset or narrow the groove.")
    if groove.anterior_offset_mm - groove.width_mm / 2.0 <= 0.0:
        out.append(
            "Groove flank reaches the anterior face — raise the anterior "
            "offset or narrow the groove.")
    return out


def depth_reach_warnings(
    ops: list[CamOp], stock_top_mm: float,
) -> list[DepthReachWarning]:
    """Warn when an op's deepest cut drops further below the stock top than its
    tool's flute length allows — the depth-axis sibling of `reach_warnings` (M7.9).

    Only tools that declare a `flute_length_mm` (> 0) are checked, so shipped jobs
    raise nothing new until a tool's reach is filled in.
    """
    out: list[DepthReachWarning] = []
    for op in ops:
        t = op.tool
        if not t:
            continue
        if (t.get("type") or "") == "groove":
            continue   # side cutter: its head rides at depth by design (V1)
        flute = float(t.get("flute_length_mm") or 0.0)
        if flute <= 0:
            continue
        zmin, _zmax = op.z_range()
        if not math.isfinite(zmin):
            continue
        depth = stock_top_mm - zmin
        if depth > flute + 1e-6:
            out.append(DepthReachWarning(
                op.name, t.get("name", "tool"), flute, depth))
    return out


@dataclass
class UnmachinedTopWarning:
    """A zone standing at (or above) the stock top, so its cap is never cut.

    The relief passes deliberately skip every cell already at stock height:
    cutting them removes nothing and makes the concentric rings weave in and out
    of the cap, bouncing Z and pecking. The consequence is that such a zone comes
    off the machine as **raw blank**, standing proud of the machined surface
    around it with a hard edge where the cut begins — which is what a maker sees
    and reports as a protrusion.

    It is not a modeling error: the tower really is that tall, and every kernel
    agrees. It is a machining outcome of the heights and the stock coinciding,
    and the shipped defaults coincide **exactly** — nosepad 10.0 mm on a 6.0 mm
    blank plus a 4.0 mm pad block. So this fires on a default project, which is
    the point: it explains the surface before the part is cut instead of after.

    The fix is the maker's to choose — drop the zone a few tenths, or thicken the
    stock — so this says which numbers are equal rather than picking for them.
    """
    zone: str
    height_mm: float
    stock_top_mm: float
    cells: int = 0

    def message(self) -> str:
        return (f"{self.zone} stands at {self.height_mm:g} mm and the stock top "
                f"is {self.stock_top_mm:g} mm, so its cap is left as uncut blank "
                f"and will stand proud of the machined surface around it. Lower "
                f"the zone (0.3 mm is enough) or use thicker stock to have the "
                f"tool face it.")


def unmachined_top_warnings(
    relief: CastleRelief,
    castle: CastleParams,
) -> list[UnmachinedTopWarning]:
    """Which zones come off the machine with an uncut cap — see the dataclass.

    Measured against the relief the program is actually posted from rather than
    from the parameters alone, because the stock top is not one number: the pad
    block only covers part of the blank, so whether a zone reaches it depends on
    where the zone sits.
    """
    f = relief.field
    stock = (relief.stock_top if relief.stock_top is not None
             else stock_top_heightfield(castle.stock, resolution=f.resolution,
                                        origin=f.origin, shape=f.z.shape))
    at_top = relief.inside & (f.z >= stock.z - 1e-9)
    if not at_top.any():
        return []

    out: list[UnmachinedTopWarning] = []
    zone_index = relief.zone_index
    for i, zone in enumerate(relief.partition.zones):
        sel = at_top & (zone_index == i)
        n = int(sel.sum())
        if n == 0:
            continue
        out.append(UnmachinedTopWarning(
            zone.name, float(castle.zones.for_kind(zone.kind)),
            float(np.max(stock.z[sel])), n))
    return out


@dataclass
class FeatureReachWarning:
    """An M13 posterior feature the feature-finishing tool can't fully finish
    (BUILDPLAN M13.3): the scoop's U root needs a ball no larger than the
    root radius, and a chamfer falling INTO a rim (splay toe at the outline,
    bezel toe at a lens opening) needs a ball — a flat's trailing edge rides
    the slope behind it and leaves ~radius*tan(angle) proud at the rim edge."""
    detail: str
    tool_name: str
    tool_type: str
    suggested: str | None = None
    op_name: str = "Features"

    def message(self) -> str:
        hint = f" (try {self.suggested})" if self.suggested else ""
        return (f"{self.op_name}: {self.detail} — {self.tool_name} "
                f"({self.tool_type}) leaves it proud{hint}")


@dataclass
class ReliefToolWarning:
    """A ball-nose assigned to a terrace op (M-Z5, from the v1.6 bug hunt).

    A ball on Rough or Fine Relief is legal and the sim gates pass it, but
    nobody had ever measured how such a program MOVES: on the demo fixture a
    ball fine pass posts 671 significant Z reversals (32 per 100 mm, 7% of
    moves near-plunge) against 3 for the flat — not a defect, the ball's CLS
    genuinely rolls down every terrace wall a flat's plateaus over, plus it
    leaves ~0.1 mm scallop ridges on the flat terraces a flat cuts dead flat.
    The Z-profile guard will score such a program `error` and the export hold
    will fire; this warning tells the maker WHY before that dialog does. The
    ball's home is Features (measured cleaner than the flat there: 0.35 vs
    2.25 per 100 mm on a maker's frame) — which is what the per-op tools
    exist for."""
    op_name: str
    tool_name: str

    def message(self) -> str:
        return (f"{self.op_name}: {self.tool_name} (ball) rolls down every "
                f"terrace wall and leaves scallop on the flats — expect a "
                f"Z-heavy program the guard will flag; a flat tool cuts the "
                f"terraces, a ball belongs on Features")


def relief_tool_warnings(ops: list[CamOp]) -> list[ReliefToolWarning]:
    """Flag ball-nose tools on the terrace ops, before the Z guard has to."""
    return [ReliefToolWarning(op.name, op.tool.get("display_name")
                              or op.tool.get("name", "tool"))
            for op in ops
            if op.name in ("Rough Relief", "Fine Relief")
            and op.tool and op.tool.get("type") == "ball"]


def feature_reach_warnings(
    castle: CastleParams,
    ops: list[CamOp],
    tools_cfg: dict | None = None,
) -> list[FeatureReachWarning]:
    """M13 posterior-feature reach for the tool that finishes them: the
    bridge-relief root wants a ball <= the root radius; the splay/bezel chamfer
    toes at the rims want a ball of any size (the feature-finish band handles
    their mid-band facets, but no flat tool can finish a downhill slope to an
    edge).

    Reads the **Features** op where there is one and falls back to Fine Relief,
    which is where these rings were cut before they became an op of their own —
    so a program posted either way is judged against the tool that actually
    touches the feature."""
    op = next((o for o in ops if o.name == "Features"), None)
    if op is None or not op.tool:
        op = next((o for o in ops if o.name == "Fine Relief"), None)
    tool = op.tool if op is not None and op.tool else None
    if tool is None:
        return []
    op_name = op.name
    name = tool.get("name", "tool")
    ttype = str(tool.get("type", "?"))
    radius = float(tool["radius_mm"])
    is_ball = tool.get("type") == "ball"
    out: list[FeatureReachWarning] = []
    if castle.bridge_relief.enabled:
        # The trough is now a named radius rather than the cosine bell's
        # curvature, so the tool that fits it is the one the maker set: a ball
        # no larger than `interior_radius_mm`. A sharp V (radius 0) has no such
        # tool at all, and saying so is more use than naming an impossible one.
        r_c = castle.bridge_relief.trough_radius_mm()
        if not (is_ball and radius <= r_c + 1e-6):
            balls = ({n: t for n, t in tools_cfg.items()
                      if t.get("type") == "ball"} if tools_cfg else None)
            suggested = (_suggest_fitting_tool(r_c, balls, "ball")
                         if balls and r_c > 0 else None)
            detail = (
                "the bridge-relief trough is a sharp V, which no ball tool can "
                "finish — give it an interior radius to machine it clean"
                if r_c <= 1e-6 else
                f"the bridge-relief trough (R{r_c:.2f}) needs a ball tool "
                f"with radius <= {r_c:.2f} mm")
            out.append(FeatureReachWarning(detail, name, ttype, suggested,
                                           op_name))
    if (castle.pad_splay.enabled or castle.eyewire_bezel.enabled) and not is_ball:
        which = " / ".join(w for w, on in (
            ("pad-splay", castle.pad_splay.enabled),
            ("eyewire-bezel", castle.eyewire_bezel.enabled)) if on)
        angles = []
        if castle.pad_splay.enabled:
            s = castle.pad_splay
            angles += ([s.angle_center_deg, s.angle_middle_deg, s.angle_end_deg]
                       if s.toric else [s.angle_center_deg])
        if castle.eyewire_bezel.enabled:
            angles.append(castle.eyewire_bezel.angle_deg)
        lip = radius * math.tan(math.radians(max(angles)))
        balls = ({n: t for n, t in tools_cfg.items() if t.get("type") == "ball"}
                 if tools_cfg else None)
        suggested = _suggest_fitting_tool(radius, balls, "ball") if balls else None
        out.append(FeatureReachWarning(
            f"the {which} chamfer toe at the rim needs a ball tool "
            f"(a flat leaves ~{lip:.1f} mm at the rim edge)",
            name, ttype, suggested, op_name))
    return out


# ------------------------------------------------------------------ program assembly

def _emit_rings(op: CamOp, zgrid: np.ndarray, mask: np.ndarray, rings: list,
                ox: float, oy: float, res: float, gap_cells: int, min_cells: int,
                max_rise: float, simplify_tol: float) -> None:
    """Ride `rings` over `zgrid` where `mask` says, in climb direction, the
    small gaps linked and the short runs dropped: the relief passes' emitter,
    shared with the sculpt finish (M22)."""
    rows, cols = zgrid.shape
    for ring in rings:
        if not _ring_is_ccw(ring):        # uniform climb direction on the finish (M12.5)
            ring = list(reversed(ring))
        dp = _densify_xy(ring, res)
        if len(dp) < 2:
            continue
        ci = np.clip(((dp[:, 0] - ox) / res).round().astype(int), 0, cols - 1)
        ri = np.clip(((dp[:, 1] - oy) / res).round().astype(int), 0, rows - 1)
        m = mask[ri, ci]
        idx = np.flatnonzero(m)
        if idx.size < 2:
            continue
        zline = _bilinear_sample(zgrid, dp[:, 0], dp[:, 1], ox, oy, res)
        breaks = _link_breaks(idx, zline, gap_cells, max_rise)
        for grp in np.split(idx, breaks):
            a, b = int(grp[0]), int(grp[-1])      # span the small internal gaps too
            if b - a + 1 < min_cells:
                continue
            pts = [(float(dp[k, 0]), float(dp[k, 1]), float(zline[k]))
                   for k in range(a, b + 1)]
            op.paths.append(_rdp(pts, simplify_tol))


#: The cusp the Sculpt Finish pass leaves between its rings, mm (M22 §7.5):
#: fine detail, an order under the feature pass's.
SCULPT_CUSP_MM = 0.015


def sculpt_stepover(tool: dict, cusp_mm: float = SCULPT_CUSP_MM) -> float:
    """The stepover that leaves `cusp_mm` between passes: on a ball, the
    chord at the cusp height; on anything else, the feature pass's rule at a
    sculpt's slope. Never under the finest step the grid can carry."""
    r = float(tool.get("radius_mm", 0.0) or 0.0)
    h = max(1e-4, min(float(cusp_mm), r if r > 0 else cusp_mm))
    if tool.get("type") == "ball" and r > 0:
        step = 2.0 * math.sqrt(h * (2.0 * r - h))
    else:
        from ..project.schema import SCULPT_SLOPE_DEG
        step = h / math.tan(math.radians(SCULPT_SLOPE_DEG))
    return max(FEATURE_STEP_MIN_MM, step)


def sculpt_finish_op(relief: CastleRelief, stock, tool: dict, params: CastleCamParams,
                     footprints, cusp_mm: float = SCULPT_CUSP_MM) -> CamOp:
    """The fine pass over the sculpts' footprints (M22 §7.5): contour rings
    at `sculpt_stepover`, riding the tool's own drop-cutter surface, confined
    to the footprints grown by the tool's radius. Empty when there is
    nothing to ride; the caller drops it."""
    from scipy.ndimage import distance_transform_edt
    from shapely.ops import unary_union

    op = CamOp("Emboss Finish")
    shadows = [p for p in footprints if p is not None and not p.is_empty]
    if not shadows:
        return op
    f = relief.field
    # a flat part's relief (a temple's, since 2026-11-02) has neither field
    surf = getattr(relief, "surface_field", None)
    surf = surf if surf is not None else f
    res = f.resolution
    ox, oy = f.origin
    inside = relief.inside
    r = float(tool["radius_mm"])
    stock_hf = getattr(relief, "stock_top", None)
    if stock_hf is None:
        stock_hf = stock_top_heightfield(stock, resolution=res, origin=f.origin, shape=f.z.shape)
    band_mm = max(r, params.relief_stepover_mm)
    dist, (iy, ix) = distance_transform_edt(~inside, sampling=res, return_indices=True)
    band = inside | (dist <= band_mm + 1e-9)
    cam_z = np.where(band, np.minimum(surf.z[iy, ix], stock_hf.z), stock_hf.z)
    cam_hf = Heightfield(z=cam_z, origin=f.origin, resolution=res)
    cls = cutter_location_surface(cam_hf, tool["type"], r).z
    ceiling = cutter_location_surface(stock_hf, tool["type"], r).z
    region = unary_union([p.buffer(r + res, join_style="round") for p in shadows])
    rows, cols = f.z.shape
    xs = ox + np.arange(cols) * res
    ys = oy + np.arange(rows) * res
    X, Y = np.meshgrid(xs, ys)
    from shapely import contains_xy, prepare
    prepare(region)
    footprint = contains_xy(region, X.ravel(), Y.ravel()).reshape(rows, cols)
    mask = footprint & band & (cls < ceiling - params.skim_epsilon_mm)
    if not mask.any():
        return op
    step = sculpt_stepover(tool, cusp_mm)
    machining = relief.partition.body.buffer(band_mm, join_style="round")
    d_in = distance_transform_edt(inside, sampling=res)
    d_max = float(d_in[mask & inside].max()) + band_mm + step if (mask & inside).any() else band_mm + step
    rings = contour_parallel_rings(machining, step, max_depth_mm=d_max)
    gap_cells = max(1, int(round(params.relief_link_gap_mm / res)))
    min_cells = max(2, int(round(params.relief_min_run_mm / res)))
    _emit_rings(op, cls, mask, rings, ox, oy, res, gap_cells, min_cells,
                params.relief_link_max_rise_mm, params.simplify_tol_mm)
    op.paths = _stitch_close_paths(order_paths_for_travel(op.paths), cls, ox, oy, res,
                                   params.relief_link_gap_mm, params.relief_link_max_rise_mm)
    return op


def generate_castle_program(
    relief: CastleRelief,
    castle: CastleParams,
    hinge_polys: list[Polygon],
    tool: dict,
    params: CastleCamParams | None = None,
    progress: Optional[ProgressFn] = None,
    tools_cfg: dict | None = None,
    inlay_polys: list[Polygon] = (),
) -> list[CamOp]:
    """The five ops, in machining order, from the castle relief.

    `tool` is the global/default tool. When `tools_cfg` is given, each op resolves
    its own tool from `params.op_tools` (BUILDPLAN M6.1 multi-tool jobs) and
    carries it on `CamOp.tool`; otherwise every op uses `tool` (single-tool, the
    M1–M5 behavior). progress: optional per-op stage hook (BUILDPLAN M4.6 Part B).

    `inlay_polys` are the INLAY seats, index-aligned with `castle.inlays` (§8a):
    the posterior ones become the Inlays op, after the relief and before the
    eyewires; the anterior ones are modeled and not posted, so a front with
    only those posts byte-identically.
    """
    params = params or CastleCamParams()
    stock = castle.stock
    if relief.hinge_polys_formed is not None:
        # a pre-formed blank (M25): the pockets and the seats where the
        # pressed part has them, not where the flat drawing had them, and a
        # mount across separated rims cut as a half per rim
        hinge_polys = split_across_rims(relief.hinge_polys_formed, relief.partition)
        if relief.inlay_polys_formed is not None and inlay_polys:
            inlay_polys = list(relief.inlay_polys_formed)
    body = relief.mask_body           # aperture holes when the lens groove is on
    groove = relief.groove            # LensGrooveParams | None (V1)
    skin = castle.onion_skin_mm
    allowance = castle.hand_finishing_allowance_mm
    top_z = stock.total_pad_height_mm

    def _tool_for(op_name: str) -> dict:
        # tool_for_op() now defaults small features (hinge pockets) to a fine tool
        # rather than the bulk global tool, so corners aren't over-rounded (M11).
        if tools_cfg is None:
            return tool
        return resolve_tool(params.tool_for_op(op_name), tools_cfg, default=tool)

    ops: list[CamOp] = []

    def _p(label: str, k: int) -> None:
        if progress is not None:
            progress(f"Op {k}/5 · {label}", k / 5.0)

    # 1 — hinge pockets (cut first, stock rigid). Hinges sit on the blank
    # outside the pad block, so the local stock top is the blank thickness.
    _p("Component pockets", 1)
    hinge_tool = _tool_for("Component Pockets")
    floor_z = castle.zones.endpiece_mm - castle.hinge_pocket_depth_mm
    # The zones' heights, for a mount's floor (`geometry.pocket_floor`) and
    # for the seats below; a relief is only ever built on named zones.
    from ..geometry.heights import zone_heights
    heights = (zone_heights(relief.partition, castle, None)
               if relief.partition.classified else None)
    preformed = relief.stock_top is not None
    if preformed:
        # The pressed blank (M25): the pocket floor follows the curve as the
        # formed model carries it, and the pocket starts above the local top.
        floors_formed = formed_pocket_floors(hinge_polys, castle, relief)
        floors = aligned(floors_formed, hinge_polys)
        lows = [fl.extremes(p)[0] for p, fl in floors_formed]
        floor_z = min(lows) if lows else floor_z
        start_z = float(np.nanmax(relief.stock_top.z)) + 0.5
    else:
        floors = aligned(castle_pocket_floors(hinge_polys, castle, relief.partition,
                                              heights), hinge_polys)
        start_z = stock.blank_thickness_mm + 0.5
    op1 = hinge_pocket_op(
        hinge_polys, floor_z,
        start_z=start_z,
        tool_radius_mm=hinge_tool["radius_mm"], params=params,
        floors=floors,
        starts=(formed_pocket_starts(hinge_polys, relief, hinge_tool["radius_mm"])
                if preformed else pocket_starts(hinge_polys, stock)),
    )
    op1.tool = hinge_tool
    ops.append(op1)

    # 2 + 3 — rough then fine relief, then the posterior features
    _p("Rough + fine relief", 3)
    rough_tool = _tool_for("Rough Relief")
    fine_tool = _tool_for("Fine Relief")
    # Features take their own tool, a ball by default (`DEFAULT_OP_TOOLS`):
    # their surfaces are slopes, and the fine tool, the flat 3.175, left up to
    # a millimeter on them. Without a tool library, the fine tool as before.
    from ..project.schema import DEFAULT_OP_TOOLS
    feature_name = params.op_tools.get("Features") or DEFAULT_OP_TOOLS.get("Features")
    feature_tool = (resolve_tool(feature_name, tools_cfg, default=fine_tool)
                    if feature_name and tools_cfg else fine_tool)
    rough, fine, features = relief_ops(relief, stock, fine_tool, params,
                                       rough_tool=rough_tool,
                                       feature_tool=feature_tool)
    rough.tool, fine.tool, features.tool = rough_tool, fine_tool, feature_tool
    ops += [rough, fine]
    # Cut after the fine pass finishes the surface the features are measured
    # from, and before the eyewires open the apertures — the same place in the
    # order these rings occupied inside Fine Relief.
    if features.paths:
        ops.append(features)

    # 3b — the fine pass over the sculpts (M22 §7.5), off unless the maker
    # ticks it: the band under a sculpt is finished by Features already.
    if (relief.sculpt_footprints and params.is_op_enabled("Emboss Finish")
            and any(s.mount.face != "anterior" for s in castle.resolved_sculpts())):
        sculpt_tool = _tool_for("Emboss Finish")
        op3b = sculpt_finish_op(relief, stock, sculpt_tool, params, relief.sculpt_footprints)
        if op3b.paths:
            op3b.tool = sculpt_tool
            ops.append(op3b)

    # 3a — inlay seats (§8a): after the relief has finished the surface each
    # seat is measured from, before the eyewires open the apertures. One list
    # from the params, the same one the kernels cut.
    if castle.inlays and inlay_polys:
        from ..geometry.inlays import inlay_cuts, zone_reference
        from .inlay_ops import inlay_ops
        seats = inlay_cuts(
            castle.inlays, list(inlay_polys),
            castle_pocket_floors(hinge_polys, castle, relief.partition, heights),
            posterior_reference=zone_reference(
                relief.partition, zone_heights(relief.partition, castle, None)))
        ops += inlay_ops(seats, params, tools_cfg, _tool_for("Inlays"))

    # 4 — eyewires (lens holes are the body's interior rings; with the groove
    # on these are the UNDERSIZED apertures — the rim lip)
    _p("Eyewires", 4)
    eyewire_tool = _tool_for("Eyewires")
    # Decorative OUTLINE openings share `body.interiors` with the lens apertures
    # but are a separate op: no groove, no rim-lip widening, just an inside
    # through-cut (see normalize.assemble_outline).
    is_hole = relief.partition.is_hole
    apertures = [Polygon(r) for r in body_interiors(body) if not is_hole(r)]
    hole_polys = [Polygon(r) for r in body_interiors(body) if is_hole(r)]

    def _groove_tool() -> dict:
        # Explicit op_tools wins, then the groove param's tool, then the
        # shipped drageoir. (Not in POSTERIOR_OPS — see the schema note.)
        name = (params.op_tools.get("Lens Groove")
                or getattr(groove, "tool", "") or "groove_drageoir")
        return resolve_tool(name, tools_cfg or {}, default=tool)

    contour_polys: list[Polygon] = []
    if groove is not None:
        # Widen the channel so the drageoir head descends freely: extra inner
        # rings, interleaved per lens so each eyewire finishes ring-major.
        groove_tool = _groove_tool()
        need = groove_channel_width_mm(groove_tool)
        slot = eyewire_tool["radius_mm"] * 2.0
        widen = max(0.0, need - slot)
        n_extra = int(math.ceil(widen / (slot * 0.9))) if widen > 0 else 0
        for ap in apertures:
            contour_polys.append(ap)
            for k in range(1, n_extra + 1):
                inner = ap.buffer(-(widen * k / n_extra), join_style="round")
                if inner.is_empty:
                    continue
                if inner.geom_type == "MultiPolygon":
                    inner = max(inner.geoms, key=lambda g: g.area)
                contour_polys.append(inner)
    else:
        contour_polys = apertures
    # A pressed slab's contours follow its own envelopes; a flat blank's start
    # each ring at the stock standing over it, the pad block's or the blank's.
    surfaces = ({"surface_top": relief.stock_top, "surface_bottom": relief.stock_bottom}
                if preformed else
                {"pad": pad_footprint(stock), "blank_top_z": float(stock.blank_thickness_mm)})
    op4 = contour_op(
        "Eyewires", contour_polys, "inside", eyewire_tool["radius_mm"],
        allowance, top_z, skin, params, **surfaces,
    )
    op4.tool = eyewire_tool
    if preformed and groove is not None and not getattr(castle.stock, "apertures_first", False):
        op4.notes.append(
            "Lens Groove left out: the drageoir cannot follow a curved rim in three axes. "
            "Groove by hand after forming, or cut the apertures flat first (Stock tab, "
            "Apertures and groove first).")
    ops.append(op4)

    # 4a — decorative OUTLINE holes, cut with the eyewire strategy right after
    # the eyewires so they share a tool (no extra change) while the part is
    # still held by its perimeter.
    if hole_polys:
        # Defaults to the eyewire tool (same inside-contour strategy) rather than
        # the global bulk tool, so holes add no tool change unless pinned. Like
        # "Lens Groove" this stays out of POSTERIOR_OPS — see the schema note.
        pinned = params.op_tools.get("Holes")
        holes_tool = (resolve_tool(pinned, tools_cfg or {}, default=eyewire_tool)
                      if pinned else eyewire_tool)
        op4a = contour_op(
            "Holes", hole_polys, "inside", holes_tool["radius_mm"],
            allowance, top_z, skin, params, **surfaces,
        )
        op4a.tool = holes_tool
        ops.append(op4a)

    # 4b — lens bevel groove (V1, optional): side-cut the V into each rim lip
    # with the drageoir, bottoming exactly on the original LENS contour. Runs
    # AFTER the eyewires open the channel, BEFORE the perimeter releases the
    # part. Not a contour op: entry is a radial feed, never a ramp.
    if groove is not None and relief.groove_lens_polys and not preformed:
        op4b = lens_groove_op(relief.groove_lens_polys, groove, _groove_tool())
        if op4b.paths:
            ops.append(op4b)

    # 5 — perimeter. The op that releases the frame, so it is the one that carries
    # the hold-down strategy (M16): onion skin by default, tabs when the maker has
    # chosen them. The inside contours above keep the skin either way.
    _p("Perimeter", 5)
    perimeter_tool = _tool_for("Perimeter")
    # Separated rims go in as one MultiPolygon, so their offsets merge where
    # the gap between them is too narrow for the tool: one ring around both,
    # never one rim's ring cutting into the other.
    shells = [Polygon(part.exterior) for part in body_parts(body)]
    outline = shells[0] if len(shells) == 1 else MultiPolygon(shells)
    op5 = contour_op(
        "Perimeter", [outline], "outside",
        perimeter_tool["radius_mm"], allowance, top_z, skin, params,
        holding=castle.holding, **surfaces,
    )
    op5.tool = perimeter_tool
    if len(shells) > 1:
        reach = perimeter_tool["radius_mm"] + allowance
        merged = outline.buffer(reach, join_style="round")
        if merged.geom_type != "MultiPolygon" or len(merged.geoms) < len(shells):
            gap = min(a.distance(b) for i, a in enumerate(shells)
                      for b in shells[i + 1:])
            op5.notes.append(
                f"Perimeter: the rims are {gap:.2f} mm apart, closer than the "
                f"{2.0 * reach:.2f} mm a {2.0 * perimeter_tool['radius_mm']:.3f} mm "
                "tool needs with its allowance, so one ring goes around both and "
                "the stock between them stays; cut the gap with a smaller tool")
    ops.append(op5)
    from .sequence import order_by_tool_work
    return order_by_tool_work(params.enabled_ops(ops), CASTLE_OP_TIERS)


# Strategy descriptions for the in-app setup sheet, keyed by op name.
_OP_STRATEGIES = {
    "Component Pockets": "Pocket 2D · ramped lap entry",
    "Inlays": "Pocket 2D · ramped lap entry · seats, parents first",
    "Rough Relief": "Raster drop-cutter · stock-aware, +axial stock",
    "Fine Relief": "Raster drop-cutter",
    "Features": "Drop-cutter · feature band, cusp stepover",
    "Eyewires": "Contour 2D (inside) · onion skin",
    "Holes": "Contour 2D (inside) · onion skin",
    "Lens Groove": "Groove side-cut · radial entry (drageoir)",
    "Perimeter": "Contour 2D (outside) · onion skin",
    "Engraving": "Engrave · trace at depth",
    "Temple Profile": "Contour 2D (outside) · onion skin",
    "Drill Holes": "Peck drill · G83 full-retract",
    "Block Profile": "Contour 2D (outside) · onion skin",
}


def op_summaries(
    ops: list[CamOp], feed_rate_mmpm: float | None = None,
    tool_settings: dict | None = None,
) -> list[dict]:
    """Setup-sheet rows for the op-summary dialog (BUILDPLAN M4.6).

    Each row: name, strategy, paths, floor_z_mm, cut_length_mm, and
    est_minutes when a feed rate is known (cutting only — rapids excluded, so
    it is a lower bound). With `tool_settings` each op is timed at its own
    tool's feed (2026-09-27); `feed_rate_mmpm` covers the rest.
    """
    rows: list[dict] = []
    for op in ops:
        floor_z, _ = op.z_range()
        length = op.path_length_mm()
        row = {
            "name": op.name,
            "strategy": (_OP_STRATEGIES.get(op.name)
                         or (_OP_STRATEGIES["Inlays"] if op.name.startswith("Inlays ")
                             else "—")),
            "paths": len(op.paths),
            "floor_z_mm": floor_z,
            "cut_length_mm": length,
        }
        feed = feed_rate_mmpm
        ts = (tool_settings or {}).get(op.tool_name) if op.tool_name else None
        if ts is not None and getattr(ts, "feed_rate_mmpm", 0):
            feed = ts.feed_rate_mmpm
        # A bed op carries its own component's feeds (`stamp_cut_settings`):
        # a block in acetal is timed at acetal's feed, not the frame's.
        cut = getattr(op, "cut", None)
        if cut is not None and getattr(cut, "feed_rate_mmpm", 0):
            feed = cut.feed_rate_mmpm
        if feed:
            row["est_minutes"] = length / feed
        rows.append(row)
    return rows


def count_tool_changes(ops: list[CamOp]) -> int:
    """Number of tool-change blocks the program will emit (op-order transitions)."""
    changes = 0
    current: str | None = None
    for op in ops:
        nm = op.tool_name
        if nm is None:
            continue
        if current is not None and nm != current:
            changes += 1
        current = nm
    return changes


def build_tool_settings(
    ops: list[CamOp],
    tools_cfg: dict,
    *,
    default_feed: float,
    default_plunge: float,
    default_spindle: float,
    machine=None,
    tool_feeds: dict | None = None,
) -> tuple[dict, list[str]]:
    """Assemble a name → ToolSetting map for a multi-tool program (M6.1).

    Each distinct tool (in machining order) gets a Tn number; its feeds resolve
    through `feeds.resolve_tool_feeds` — the project's per-tool setting
    (`tool_feeds`, `CastleCamParams.tool_feeds`), else the tool's own tools.yaml
    feeds, else the supplied defaults (material/CAM) — then clamp to the machine
    profile. Returns (settings, warnings).
    """
    from ..post.grbl import ToolSetting
    from .feeds import resolve_tool_feeds

    settings: dict[str, ToolSetting] = {}
    warnings: list[str] = []
    # Stable T-numbers from the tool specs (M7.8), each claimed by the first
    # tool in machining order to carry it, and all of them reserved before any
    # is made up: a tool without one, cutting first, took T1 from a later tool
    # whose pocket is 1 (2.3.1). Shipped tools carry none, so unchanged.
    own: dict[str, int] = {}
    for op in ops:
        nm = op.tool_name
        if nm is None or nm in own:
            continue
        n = int((op.tool or tools_cfg.get(nm, {})).get("number") or 0)
        if n > 0 and n not in own.values():
            own[nm] = n
    number = 0
    used: set[int] = set(own.values())
    for op in ops:
        nm = op.tool_name
        if nm is None or nm in settings:
            continue
        t = op.tool or tools_cfg.get(nm, {})
        numbered = nm in own                   # its own, not made up (2.3.1)
        if numbered:
            n = own[nm]
        else:
            number += 1
            while number in used:
                number += 1
            n = number
            used.add(n)
        resolved = resolve_tool_feeds(
            t, default_feed=default_feed, default_plunge=default_plunge,
            default_spindle=default_spindle, override=(tool_feeds or {}).get(nm))
        feed = resolved.feed_rate_mmpm
        plunge = resolved.plunge_rate_mmpm
        spindle = float(resolved.spindle_rpm)
        if machine is not None:
            if feed > machine.max_feed_mmpm:
                warnings.append(f"{nm}: feed {feed:.0f} > machine max "
                                f"{machine.max_feed_mmpm:.0f} mm/min — clamped")
                feed = machine.max_feed_mmpm
            if plunge > machine.max_plunge_mmpm:
                warnings.append(f"{nm}: plunge {plunge:.0f} > machine max "
                                f"{machine.max_plunge_mmpm:.0f} mm/min — clamped")
                plunge = machine.max_plunge_mmpm
            if spindle > machine.max_spindle_rpm:
                warnings.append(f"{nm}: spindle {spindle:.0f} > machine max "
                                f"{machine.max_spindle_rpm:.0f} RPM — clamped")
                spindle = machine.max_spindle_rpm
            elif machine.min_spindle_rpm and spindle < machine.min_spindle_rpm:
                spindle = machine.min_spindle_rpm
        diameter = float(t.get("diameter_mm", 2.0 * t.get("radius_mm", 1.0)))
        settings[nm] = ToolSetting(
            number=n, name=nm, diameter_mm=diameter,
            feed_rate_mmpm=float(feed), plunge_rate_mmpm=float(plunge),
            spindle_rpm=int(round(spindle)), numbered=numbered,
        )
    return settings, warnings


def stamp_cut_settings(ops: list[CamOp], tools_cfg: dict, cam, clamp, *,
                       machine=None) -> list[str]:
    """Give every op of one component its own post context (`OpCut`).

    `cam` and `clamp` are that component's: its overrides layered on the
    project's, clamped through *its* material and the machine
    (`component.resolve_component_cam` or the bed paths' equivalent). Feeds
    per op follow the same precedence a single-component program uses — the
    tool's own tools.yaml feeds when set, else the component's material's —
    and the depth per pass and the lead-in are the component's. Returns the
    tool-clamp warnings, to log.
    """
    settings, warnings = build_tool_settings(
        ops, tools_cfg, default_feed=clamp.feed_rate_mmpm,
        default_plunge=clamp.plunge_rate_mmpm, default_spindle=clamp.spindle_rpm,
        machine=machine, tool_feeds=getattr(cam, "tool_feeds", None))
    for op in ops:
        ts = settings.get(op.tool_name) if op.tool_name else None
        op.cut = OpCut(
            feed_rate_mmpm=ts.feed_rate_mmpm if ts else float(clamp.feed_rate_mmpm),
            plunge_rate_mmpm=ts.plunge_rate_mmpm if ts else float(clamp.plunge_rate_mmpm),
            spindle_rpm=int(ts.spindle_rpm if ts else clamp.spindle_rpm),
            contour_stepdown_mm=float(cam.contour_stepdown_mm),
            contour_lead_in=str(cam.contour_lead_in),
            contour_ramp_angle_deg=float(cam.contour_ramp_angle_deg))
    return warnings


def op_notes(ops: list[CamOp]) -> list[str]:
    """Everything the generators left out and said so (`CamOp.notes`), in
    op order, for the log and the Inspector."""
    return [n for op in ops for n in op.notes]


def write_castle_program(
    ops: list[CamOp],
    post: "GRBLPost",  # noqa: F821
    side: str = "Posterior Cut",
    arc_tol_mm: float = 0.01,
    contour_stepdown_mm: float = _DEFAULT_CAM.contour_stepdown_mm,
    contour_ramp_angle_deg: float = _DEFAULT_CAM.contour_ramp_angle_deg,
    tool_settings: dict | None = None,
    tool_change_mode: str = "m0",
    contour_op_names: set | None = None,
    drill_op_names: set | None = None,
    peck_depth_mm: float = 1.5,
    contour_lead_in: str = _DEFAULT_CAM.contour_lead_in,
    start: bool = True,
    end: bool = True,
    pause: str | None = None,
    current_tool: str | None = None,
) -> None:
    """Emit the ops into a single GRBL program (the castle's five ops, or any
    op list — e.g. a temple's engrave + profile, BUILDPLAN M6.3).

    `start` and `end` (M24) let a two-sided single-file program carry both
    setups (2.0): the first written with ``end=False`` and its `pause`, the
    flip, which `GRBLPost.end_side` emits after the spindle stops; the next
    with ``start=False``, which names its work offset (`GRBLPost.begin_side`)
    and changes tools when its first one is not `current_tool`, the one the
    setup before ended with.

    `contour_op_names` are the through-cut ops that get the partial-lap ramped
    lead-in (default the castle's Eyewires / Perimeter); every other op is emitted
    as plain plunge-and-feed polylines (relief rasters, engraving strokes).

    arc_tol_mm > 0 fits G2/G3 arcs to the curved passes (smooth motion, smaller
    files). The through-cut contours (Eyewires / Perimeter) get a partial-lap
    ramped lead-in over the stepdown instead of a straight slot-plunge.

    Multi-tool jobs (BUILDPLAN M6.1): when `tool_settings` (a name → ToolSetting
    map) is given, the program announces the first op's tool and emits a
    tool-change block whenever a following op's tool differs — so a change costs
    one block, and the fixed machining order (pockets → relief → contours) keeps
    same-tool ops naturally grouped. When `tool_settings` is None the program is
    single-tool, exactly as before.
    """
    # "Holes" (decorative OUTLINE openings) is an inside through-cut exactly like
    # Eyewires — it needs the same ramped lead-in, not a full-depth plunge.
    contour_ops = contour_op_names if contour_op_names is not None else {"Eyewires", "Holes", "Perimeter"}
    drill_ops = drill_op_names or set()
    # An op with nothing to cut posts nothing. Hinge pockets too small for
    # their tool led the program with that tool and paused for a change to
    # the next, and cut nothing (the 2.0 bug hunt). Its notes stay with it.
    ops = [op for op in ops if op.paths]
    # the dialect's word on the tools this program will cut with, all at once
    used = {op.tool_name for op in ops}
    post.check_tools({n: ts for n, ts in (tool_settings or {}).items() if n in used},
                     tool_change_mode)
    # On an auto-tool-change machine the M6 that follows the header raises Z itself, so
    # the header's safe-Z retract is a wasted bob before the tool change — skip it there
    # (the first cutting pass still takes its own full retract after the M6).
    if start:
        post.header(side, initial_retract=(tool_change_mode != "m6"))
    else:
        post.begin_side(side)
    current: str | None = None
    first = ops[0].tool_name if ops else None
    changed = False
    if tool_settings and first in tool_settings:
        if not start and current_tool is not None and first != current_tool:
            # the setup before ended on another tool: change it, spindle and all
            post.tool_change(tool_settings[first], mode=tool_change_mode)
            changed = True
        else:
            post.apply_tool(tool_settings[first])
        current = first
    # Auto-tool-change machines (Carbide Motion + probe) want the first tool loaded
    # and measured up front — emit M6 so it probes before cutting (BUILDPLAN M8).
    if start and tool_change_mode == "m6":
        n = tool_settings[first].number if (tool_settings and first in tool_settings) else 1
        post.initial_tool_load(n)
    if not changed:
        post.spindle_on()
    for op in ops:
        nm = op.tool_name
        if tool_settings and nm is not None and nm != current and nm in tool_settings:
            post.tool_change(tool_settings[nm], mode=tool_change_mode)
            current = nm
        post.comment(f"--- {op.name} ---")
        # A bed program's ops carry their own component's context (`OpCut`):
        # feeds for its material, its depth per pass, its lead-in.
        if op.cut is not None:
            post.apply_cut(op.cut)
        stepdown = op.cut.contour_stepdown_mm if op.cut is not None else contour_stepdown_mm
        lead_in = op.cut.contour_lead_in if op.cut is not None else contour_lead_in
        ramp_angle = (op.cut.contour_ramp_angle_deg if op.cut is not None
                      else contour_ramp_angle_deg)
        if op.name in drill_ops:
            # each path is a hole, stored as [(x, y, z_top), (x, y, z_bottom)]
            for path in op.paths:
                (x, y, z_top), (_, _, z_bottom) = path[0], path[-1]
                post.peck_drill(x, y, z_top, z_bottom, peck_depth_mm)
            post.safe_retract()
            continue
        # ramp_height 0 makes the post plunge-and-lap instead of taking the
        # partial-lap ramped lead-in — which is exactly `contour_lead_in="plunge"`.
        # A zero ramp ANGLE would not do this: the post reads that as "ramp the
        # whole lap" (see `_emit_ramped_loop`), which is the opposite request.
        ramp = stepdown if op.name in contour_ops and lead_in != "plunge" else 0.0
        for path in op.paths:
            post.emit_polyline(path, arc_tol=arc_tol_mm, ramp_height=ramp,
                               ramp_angle_deg=ramp_angle)
        post.safe_retract()
    if end:
        post.end_program()
    else:
        post.end_side(pause)
