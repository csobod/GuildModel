"""Marriage (2.3.2): the endpieces brought flush with the temples.

Marriage is the hand step after forming and assembly: with the temple
hung, the endpiece is filed until its outer end, its top and its bottom run
into the temple's without a step. The cut follows the temple, so it runs
along the temple's length through the endpiece, and after forming that is
not the direction the front was cut in; it cannot be made from the posterior
on the flat blank. So nothing here reaches the CAM. This is what the
finished frame looks like: the assembled model in the draft view and the
blueprint's dimensioned views.

The rule, per side, in the temple's own frame (`s` along the temple from the
butt, forward of it negative; `v` up across it; `w` through its thickness,
the outer face at ``-t/2``, the hinge face at ``+t/2``):

* The temple's top and bottom edges at the butt and its outer face are each
  continued forward as a plane through the endpiece.
* Each plane is decided at the joint. Where the butt sits, the endpiece
  stands proud of the plane by some amount, the joint's step. A step of up
  to `limit_mm`, a file's worth, is married: the endpiece is brought down
  onto the plane there. A greater one is a step the design means (a brow
  line carried past a lower temple) and that plane is left alone; where the
  temple is the proud one there is nothing of the front to take, and the
  readout says which.
* The front is read in columns along the plane's normal: the drawn outline
  says how far the material runs past the plane at each place. A column no
  prouder than the joint's step closes flat; a prouder one moves by less,
  and one prouder by `limit_mm` more does not move. So the edge is filed
  flush along the endpiece and faired back into the drawn outline where
  the outline leaves the temple's line, and an edge that runs away from
  the plane (the rim's outer edge under the endpiece) keeps its place. A
  column closes by one share through its height, so the faces beside a
  sliver are not dragged.
* The top and bottom trims reach `_REACH_MM` inboard of the hinge face,
  fading over the last of it; the outline is read far enough inboard for
  that fade to end inside what was read, whatever the splay. The outer trim
  acts on the endpiece's whole end, above and below the temple as over it:
  an end is filed flat. Where the top or the bottom is left as the design's
  (a cat-eye's horn above the temple), the end is filed over the temple's
  height and the trim fades out beyond that edge's line, so the horn keeps
  its corner.
* A top or bottom trim that would move a lens aperture (by more than
  `_LENS_SLACK_MM`), or leave less than `_MIN_RIM_MM` of rim between the
  aperture and the filed edge, is left as drawn, as a step over the limit
  is: filed flush, the edge would break into the lens or leave a rim too
  thin to hold it. The readout says so (`top left, reaches the lens`).

The trim is a map of points, flat to world, not a boolean: it applies alike
to the formed mesh (closed or not, split for display or not), to the edges
the blueprint draws and to the rings the measures read. A sliver brought
flush closes to nothing where it lay; the mesh keeps its triangles.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

import numpy as np
from shapely.geometry import LineString, Polygon

__all__ = ["DEFAULT_LIMIT_MM", "Marriage", "QUICK_REFINE_MM", "SideMarriage", "marry"]

DEFAULT_LIMIT_MM = 3.0

#: The trim reaches this far along the temple's line, mm: forward of the
#: butt through any front, and a little behind it for an endpiece's back
#: face that leans past the butt.
_S_FORWARD_MM = -40.0
_S_BEHIND_MM = 8.0
#: Where the temple's edges are read to continue them: this far from the
#: butt (past a rounded corner) and this far again.
_EDGE_NEAR_MM = 2.0
_EDGE_FAR_MM = 8.0
_MAX_SLOPE = math.tan(math.radians(15.0))
#: The mesh, the edges and the rings are refined to this within the joint
#: so the trim's easing is drawn, not chorded.
_REFINE_MM = 0.6
#: ...and to this while a handle is being dragged in the draft view: the
#: trim in the right place at a third of the triangles, the fine one on release.
QUICK_REFINE_MM = 1.6
_ZONE_MARGIN_MM = 1.5
#: How far inboard of the hinge face the top and bottom trims reach, and
#: the stretch at its end they fade over.
_REACH_MM = 15.0
_REACH_FADE_MM = 5.0
#: The drawn outline is read in cuts this far apart, over a box this far
#: inboard, outboard and above and below the hinge.
_CUT_STEP_MM = 0.25
_BOX_IN_MM = 26.0
_BOX_OUT_MM = 10.0
_BOX_HALF_HEIGHT_MM = 32.0
#: ...read farther inboard, in steps, while the trims still reach the box's
#: inboard end (a formed front at a splay of 20 degrees and more), to this.
_BOX_IN_STEP_MM = 10.0
_BOX_IN_MAX_MM = 96.0
#: A top or bottom trim that would move a lens aperture by more than the
#: slack, or leave less rim than this between the aperture and the filed
#: edge, is left as drawn.
_MIN_RIM_MM = 1.0
_LENS_SLACK_MM = 0.01
#: A point this close to a cut's material belongs to it (a vertex on the
#: outline, read a hair outside by the cut beside it).
_CUT_TOL_MM = 0.3
#: An inner edge's piece left standing between two the trim took, shorter
#: than this, is dropped with them.
_ISLAND_MM = 4.0
_REPORT_MM = 0.05


def _fade(x):
    """1 up to 0, 0 from 1, smooth between."""
    t = np.clip(np.asarray(x, dtype=np.float64), 0.0, 1.0)
    return 1.0 - t * t * (3.0 - 2.0 * t)


def _edge_lines(outline_norm):
    """The temple's top and bottom edges near the butt, each as (v at s = 0,
    slope): read a little way in, where the corner's round has ended, and
    continued straight. None without a usable outline."""
    P = np.asarray(outline_norm, dtype=np.float64)
    if len(P) < 3:
        return None
    poly = Polygon([(float(x), float(y)) for x, y in P])
    if not poly.is_valid:
        poly = poly.buffer(0)
    if poly.is_empty:
        return None
    s0 = float(P[:, 0].min())

    def span(s):
        cut = poly.intersection(LineString([(s, -1e4), (s, 1e4)]))
        if cut.is_empty:
            return None
        b = cut.bounds
        return float(b[1]), float(b[3])

    near, far = span(s0 + _EDGE_NEAR_MM), span(s0 + _EDGE_FAR_MM)
    if near is None:
        b = poly.bounds
        return (float(b[3]), 0.0), (float(b[1]), 0.0)
    run = _EDGE_FAR_MM - _EDGE_NEAR_MM
    m_top = m_bot = 0.0
    if far is not None:
        m_top = min(max((far[1] - near[1]) / run, -_MAX_SLOPE), _MAX_SLOPE)
        m_bot = min(max((far[0] - near[0]) / run, -_MAX_SLOPE), _MAX_SLOPE)
    s_near = s0 + _EDGE_NEAR_MM
    return (near[1] - m_top * s_near, m_top), (near[0] - m_bot * s_near, m_bot)


class _Cuts:
    """The drawn outline read along parallel lines: for a point, the ends
    of the run of material it lies in. `axis` 0 cuts at constant x (the
    runs are in y), 1 at constant y (the runs in x)."""

    def __init__(self, body, axis: int, lo: float, hi: float, span: tuple) -> None:
        self.axis = axis
        self.at = np.arange(lo, hi + _CUT_STEP_MM, _CUT_STEP_MM)
        runs = []
        for c in self.at:
            line = (LineString([(c, span[0]), (c, span[1])]) if axis == 0
                    else LineString([(span[0], c), (span[1], c)]))
            cut = line.intersection(body)
            row = []
            for g in getattr(cut, "geoms", [cut]):
                if g.is_empty or g.geom_type != "LineString":
                    continue
                a, b = g.coords[0][1 - axis], g.coords[-1][1 - axis]
                row.append((min(a, b), max(a, b)))
            runs.append(row)
        width = max((len(r) for r in runs), default=0) or 1
        self.lo = np.full((len(self.at), width), np.nan)
        self.hi = np.full((len(self.at), width), np.nan)
        for i, row in enumerate(runs):
            for k, (a, b) in enumerate(row):
                self.lo[i, k], self.hi[i, k] = a, b

    def run(self, at, along) -> tuple:
        """(lo, hi) of the run each point lies in, NaN where it lies in
        none: read at the cuts on either side and taken between them."""
        at = np.asarray(at, dtype=np.float64)
        along = np.asarray(along, dtype=np.float64)
        f = (at - self.at[0]) / _CUT_STEP_MM
        inside = (f >= 0.0) & (f <= len(self.at) - 1)
        i0 = np.clip(np.floor(f).astype(int), 0, len(self.at) - 1)
        i1 = np.clip(i0 + 1, 0, len(self.at) - 1)
        t = np.clip(f - i0, 0.0, 1.0)
        lo0, hi0 = self._pick(i0, along)
        lo1, hi1 = self._pick(i1, along)
        # a cut that misses the point's run (the outline ends between the
        # two) gives way to the other
        lo = np.where(np.isnan(lo0), lo1, np.where(np.isnan(lo1), lo0, lo0 + (lo1 - lo0) * t))
        hi = np.where(np.isnan(hi0), hi1, np.where(np.isnan(hi1), hi0, hi0 + (hi1 - hi0) * t))
        lo[~inside] = np.nan
        hi[~inside] = np.nan
        return lo, hi

    def _pick(self, i, along) -> tuple:
        lo, hi = self.lo[i], self.hi[i]                     # (N, K)
        hit = (along[:, None] >= lo - _CUT_TOL_MM) & (along[:, None] <= hi + _CUT_TOL_MM)
        k = np.argmax(hit, axis=1)
        rows = np.arange(len(along))
        any_hit = hit[rows, k]
        return (np.where(any_hit, lo[rows, k], np.nan),
                np.where(any_hit, hi[rows, k], np.nan))


@dataclass
class SideMarriage:
    """One temple's planes and what they take off its endpiece."""
    lateral: float
    origin: np.ndarray              # the hinge axis point, world
    basis: np.ndarray               # the temple's basis: columns along, up, toward the head
    axis_local: np.ndarray          # the axis in the temple's frame
    half_t: float                   # half the temple's thickness
    top: tuple                      # (v at s = 0, slope)
    bottom: tuple
    columns: _Cuts                  # the outline at constant x: its top and bottom
    rows: _Cuts                     # the outline at constant y: its end
    y_axis: float = 0.0             # the hinge's height, flat
    box: tuple = (0.0, 0.0, 0.0, 0.0)   # what was read of the outline, flat: x0, x1, y0, y1
    limit_mm: float = DEFAULT_LIMIT_MM
    #: The joint's step per plane, mm: how proud the endpiece stands of the
    #: plane where the butt sits (negative: the temple is the proud one).
    #: Read once, by `read_joint`, before anything moves.
    step: dict = field(default_factory=dict)
    #: Filled by `Marriage.report`: the most each plane takes off, mm.
    taken: dict = field(default_factory=lambda: {"outer": 0.0, "top": 0.0, "bottom": 0.0})
    #: The planes left because their trim would reach a lens (`spare_lenses`).
    blocked: set = field(default_factory=set)

    @property
    def label(self) -> str:
        return "R" if self.lateral > 0 else "L"

    # ------------------------------------------------------------ the frame

    def local(self, P) -> np.ndarray:
        """World (N, 3) -> the temple's frame (s, v, w)."""
        return (np.asarray(P, dtype=np.float64) - self.origin) @ self.basis + self.axis_local

    def world(self, Q) -> np.ndarray:
        return self.origin + (np.asarray(Q, dtype=np.float64) - self.axis_local) @ self.basis.T

    def _lines(self, s):
        return self.top[0] + self.top[1] * s, self.bottom[0] + self.bottom[1] * s

    def in_box(self, flat, margin: float = 0.0) -> np.ndarray:
        """True where a flat point lies in what was read of the outline:
        nothing outside it moves. Cheap; asked before anything is formed."""
        x0, x1, y0, y1 = self.box
        return ((flat[:, 0] > x0 - margin) & (flat[:, 0] < x1 + margin)
                & (flat[:, 1] > y0 - margin) & (flat[:, 1] < y1 + margin))

    def zone(self, formed, margin: float = 0.0) -> np.ndarray:
        """True where a formed point could be moved by this side's trim,
        give or take `margin`: the joint's box."""
        Q = self.local(formed)
        s, v, w = Q[:, 0], Q[:, 1], Q[:, 2]
        top, bot = self._lines(s)
        reach = 2.0 * self.limit_mm + margin
        low = -self.half_t - 2.0 * self.limit_mm - margin
        # the top and bottom trims' reach, and the end's whole height
        return ((s > _S_FORWARD_MM - margin) & (s < _S_BEHIND_MM + margin) & (w > low)
                & (((w < self.half_t + _REACH_MM + margin)
                    & (v < top + reach) & (v > bot - reach))
                   | ((w < -self.half_t + margin)
                      & (np.abs(v - 0.5 * (top + bot)) < _BOX_HALF_HEIGHT_MM + margin))))

    # ------------------------------------------------------------ the trim

    def married(self, key: str) -> bool:
        """Whether this plane is married: the joint's step a file's worth."""
        step = self.step.get(key)
        return (key not in self.blocked
                and step is not None and _REPORT_MM < step <= self.limit_mm + 1e-9)

    def left(self, key: str) -> bool:
        """Whether this plane is left as the design's: a step over the limit,
        or a trim that would reach a lens."""
        step = self.step.get(key)
        return key in self.blocked or (step is not None and step > self.limit_mm + 1e-9)

    def spare_lenses(self, lens_flat, form) -> None:
        """Leave the top or the bottom as drawn where its trim would move a
        lens aperture (`lens_flat`, the apertures' points, flat, at the
        front's depths) by more than `_LENS_SLACK_MM`, or leave less than
        `_MIN_RIM_MM` between the aperture and the filed edge. At a limit of
        8 mm a corpus front's top trim pushed its lens's edge down by a
        millimeter (the 2.3.2 sweep). A trim that only fairs the rim beside
        a lens, and leaves the lens and a millimeter of rim where they were,
        is kept."""
        P = np.asarray(lens_flat, dtype=np.float64).reshape(-1, 3)
        if len(P) == 0:
            return
        P = P[self.in_box(P)]
        if len(P) == 0:
            return
        Pf = form(P)
        Qp, dp_top, dp_bot, _o = self._moved(P, Pf, form)
        y_lo, y_hi = self.columns.run(P[:, 0], P[:, 1])
        for key, end, sign, dp in (("top", y_hi, 1.0, dp_top), ("bottom", y_lo, -1.0, dp_bot)):
            if not self.married(key):
                continue
            if dp.max(initial=0.0) > _LENS_SLACK_MM:
                self.blocked.add(key)
                continue
            have = ~np.isnan(end)
            if not have.any():
                continue
            E = np.column_stack([P[have, 0], end[have], P[have, 2]])    # the edge beyond the lens
            _q, de_top, de_bot, _o = self._moved(E, form(E), form)
            de = de_top if key == "top" else de_bot
            v_edge = self.local(form(E))[:, 1] - sign * de
            v_lens = Qp[have, 1] - sign * dp[have]
            rim = sign * (v_edge - v_lens)
            if ((de > 1e-6) & (rim < _MIN_RIM_MM - 1e-6)).any():
                self.blocked.add(key)

    def _inboard(self, x) -> np.ndarray:
        """1 inside what was read of the outline, falling to 0 over the last
        `_REACH_FADE_MM` at its inboard end: no trim ends in a step there.
        `_fit_box` reads far enough that this is 1 wherever a trim reaches."""
        x0, x1 = self.box[0], self.box[1]
        inner = x0 if self.lateral > 0 else x1
        return 1.0 - _fade(self.lateral * (np.asarray(x, dtype=np.float64) - inner)
                           / _REACH_FADE_MM)

    def _share(self, key: str, proud):
        """The share of a column left standing, given how proud its end is:
        0 a column no prouder than the joint's step, shut flat; 1 a column
        left alone, as is one that was not read (NaN) or is not proud."""
        if not self.married(key):
            return np.ones(len(proud))
        step = float(self.step[key])
        e = np.where(np.isnan(proud), np.inf, proud)
        moved = np.where(e <= step, e, step * _fade((e - step) / self.limit_mm))
        with np.errstate(invalid="ignore", divide="ignore"):
            k = np.where(np.isfinite(e) & (e > 1e-9), 1.0 - moved / e, 1.0)
        return np.clip(k, 0.0, 1.0)

    def _moved(self, flat, formed, form) -> tuple:
        """(the trimmed points in the temple's frame; what the top, the
        bottom and the outer plane took off each, mm, >= 0)."""
        Q = self.local(formed)
        s, v, w = Q[:, 0], Q[:, 1], Q[:, 2]
        n = len(Q)
        d_top, d_bot, d_out = np.zeros(n), np.zeros(n), np.zeros(n)
        near = self.zone(formed) & self.in_box(flat)
        if not near.any():
            return Q, d_top, d_bot, d_out
        idx = np.nonzero(near)[0]
        x, y, z = flat[idx, 0], flat[idx, 1], flat[idx, 2]
        s_n, v_n, w_n = s[idx], v[idx], w[idx]
        top, bot = self._lines(s_n)
        across = (_fade((w_n - self.half_t - (_REACH_MM - _REACH_FADE_MM)) / _REACH_FADE_MM)
                  * self._inboard(x))

        # the top and the bottom: the column through each point, its ends
        # read from the outline and formed as the point was
        y_lo, y_hi = self.columns.run(x, y)
        for key, end, sign, line, into in (("top", y_hi, 1.0, top, d_top),
                                           ("bottom", y_lo, -1.0, bot, d_bot)):
            if not self.married(key):
                continue
            have = ~np.isnan(end)
            proud = np.full(len(idx), np.nan)
            if have.any():
                C = self.local(form(np.column_stack([x[have], end[have], z[have]])))
                line_c = (self.top if sign > 0 else self.bottom)
                proud[have] = sign * (C[:, 1] - (line_c[0] + line_c[1] * C[:, 0]))
            e = sign * (v_n - line)
            into[idx] = np.where(e > 0.0, e * (1.0 - self._share(key, proud)) * across, 0.0)
        v2 = v_n - d_top[idx] + d_bot[idx]

        # the outer face: the row through each point, its lateral end. The
        # end is filed flat as far as it stands a file's worth proud, above
        # and below the temple as over it; the trim only fades toward the
        # limit of what was read.
        if self.married("outer"):
            over = _fade((np.abs(y - self.y_axis) - (_BOX_HALF_HEIGHT_MM - _REACH_FADE_MM))
                         / _REACH_FADE_MM)
            # beyond a top or a bottom left as the design's, the end is the
            # design's too: the trim fades out past that edge's line (the
            # 2.3.2 sweep: a cat-eye's horn lost its outer corner)
            for key, line, sign in (("top", top, 1.0), ("bottom", bot, -1.0)):
                if self.left(key):
                    over = over * _fade(sign * (v_n - line) / self.limit_mm)
            x_lo, x_hi = self.rows.run(y, x)
            end = x_hi if self.lateral > 0 else x_lo
            have = ~np.isnan(end)
            proud = np.full(len(idx), np.nan)
            if have.any():
                C = self.local(form(np.column_stack([end[have], y[have], z[have]])))
                proud[have] = -self.half_t - C[:, 2]
            e = -self.half_t - w_n
            d_out[idx] = np.where(e > 0.0, e * (1.0 - self._share("outer", proud)) * over, 0.0)

        Q2 = Q.copy()
        Q2[idx, 1] = v2
        Q2[idx, 2] = w_n + d_out[idx]
        return Q2, d_top, d_bot, d_out

    def apply(self, flat, formed, form) -> np.ndarray:
        """The formed points, trimmed. A point no plane takes anything off
        is returned as it came, to the bit: through the temple's frame and
        back it would differ in its last place, and a flat face seen
        edge-on, its facets then tipped to and from the viewer by that
        much, is drawn as a bundle of strokes (`silhouette_edges`)."""
        Q2, d_top, d_bot, d_out = self._moved(flat, formed, form)
        out = np.array(formed, dtype=np.float64)
        moved = (d_top > 0.0) | (d_bot > 0.0) | (d_out > 0.0)
        if moved.any():
            out[moved] = self.world(Q2[moved])
        return out

    def _read(self, flat, formed, form) -> None:
        """What the planes take off these points into `taken`."""
        if len(flat) == 0:
            return
        _q, d_top, d_bot, d_out = self._moved(flat, formed, form)
        for key, d in (("top", d_top), ("bottom", d_bot), ("outer", d_out)):
            self.taken[key] = max(self.taken[key], float(d.max()))

    def read_joint(self, form, x_end: float, y_axis: float, depths) -> None:
        """How the endpiece and the butt compare where they meet, into
        `step`: the endpiece's top, bottom and end over the butt's footprint
        against the temple's planes, at each depth through the front (the
        planes lean against the front, so its two faces differ). Positive:
        the endpiece stands proud there; negative: the temple does, and no
        trim of the front will close the step."""
        t = 2.0 * self.half_t
        xs = x_end - self.lateral * np.linspace(0.25, t, 12)
        y_lo, y_hi = self.columns.run(xs, np.full(len(xs), y_axis))
        for end, sign, key, line in ((y_hi, 1.0, "top", self.top), (y_lo, -1.0, "bottom", self.bottom)):
            have = ~np.isnan(end)
            if not have.any():
                continue
            worst = -math.inf
            for z in depths:
                C = self.local(form(np.column_stack([xs[have], end[have], np.full(int(have.sum()), z)])))
                worst = max(worst, float((sign * (C[:, 1] - (line[0] + line[1] * C[:, 0]))).max()))
            self.step[key] = worst
        # the end, over the temple's height
        ys = y_axis + np.linspace(-_BOX_HALF_HEIGHT_MM, _BOX_HALF_HEIGHT_MM, 257)
        x_lo, x_hi = self.rows.run(ys, np.full(len(ys), x_end - self.lateral * 0.5 * t))
        end = x_hi if self.lateral > 0 else x_lo
        have = ~np.isnan(end)
        worst = -math.inf
        for z in depths:
            if not have.any():
                break
            C = self.local(form(np.column_stack([end[have], ys[have], np.full(int(have.sum()), z)])))
            top, bot = self._lines(C[:, 0])
            tall = (C[:, 1] < top) & (C[:, 1] > bot)
            if tall.any():
                worst = max(worst, float((-self.half_t - C[tall, 2]).max()))
        if worst > -math.inf:
            self.step["outer"] = worst

    def word(self, key: str) -> str:
        """One plane in words: `outer 1.8`, `top flush`, `top left, 3.4
        proud`, `bottom, temple proud 0.6`."""
        step = self.step.get(key)
        if step is None:
            return f"{key} not read"
        if key in self.blocked:
            return f"{key} left, reaches the lens"
        if step > self.limit_mm + 1e-9:
            return f"{key} left, {step:.1f} proud"
        if step < -0.1:
            return f"{key}, temple proud {-step:.1f}"
        if step <= _REPORT_MM:
            return f"{key} flush"
        return f"{key} {step:.1f}"

    def text(self) -> str:
        """`R: outer 1.8, top left, 3.4 proud, bottom 0.6 mm`."""
        return f"{self.label}: " + ", ".join(self.word(k) for k in ("outer", "top", "bottom")) + " mm"

    @property
    def takes_anything(self) -> bool:
        return any(self.married(k) for k in ("outer", "top", "bottom"))


@dataclass
class Marriage:
    """Both sides' trims, one after the other (they never meet), over the
    forming map: `apply` takes flat points and gives the married frame's."""
    sides: list
    form: object                    # flat (N, 3) -> formed, the assembly's own
    limit_mm: float = DEFAULT_LIMIT_MM
    outline: object = None          # the drawn outline's boundary, flat (shapely)
    #: The outline's rings, flat, and the depths the front runs between
    #: (its anterior face and the endpiece's back): for `width_points`.
    flat_outline: list = field(default_factory=list)
    depths: tuple = (0.0, 0.0)

    def apply(self, flat, formed=None) -> np.ndarray:
        """Flat (N, 3) -> world, formed and married. `formed` saves the
        forming when the caller has it."""
        flat = np.asarray(flat, dtype=np.float64).reshape(-1, 3)
        if len(flat) == 0:
            return flat
        P = np.array(self.form(flat) if formed is None else formed, dtype=np.float64)
        for side in self.sides:
            near = side.in_box(flat)
            if near.any():
                P[near] = side.apply(flat[near], P[near], self.form)
        return P

    def zone(self, flat, margin: float = _ZONE_MARGIN_MM) -> np.ndarray:
        """True per flat point within a joint, give or take `margin`."""
        flat = np.asarray(flat, dtype=np.float64).reshape(-1, 3)
        mask = np.zeros(len(flat), dtype=bool)
        for side in self.sides:
            near = np.nonzero(side.in_box(flat, margin))[0]
            if len(near):
                mask[near[side.zone(self.form(flat[near]), margin)]] = True
        return mask

    def moves(self, flat) -> np.ndarray:
        """True per flat point the trim moves."""
        flat = np.asarray(flat, dtype=np.float64).reshape(-1, 3)
        out = np.zeros(len(flat), dtype=bool)
        for side in self.sides:
            near = np.nonzero(side.in_box(flat))[0]
            if len(near):
                formed = self.form(flat[near])
                moved = side.apply(flat[near], formed, self.form)
                out[near[np.linalg.norm(moved - formed, axis=1) > 1e-3]] = True
        return out

    # ------------------------------------------------------------ meshes

    def refined(self, V, F, refine_mm: float = _REFINE_MM) -> tuple:
        """Flat (V, F) with every edge the trim moves an end of halved until
        it is short enough to carry the trim's easing; the rest untouched,
        and no T-junction anywhere (`forming.tessellate.refine_band`). Only
        what moves: a finer mesh draws a wall seen edge-on in more strokes,
        and the walls the trim leaves alone should draw as they did."""
        from guildmodel.core.forming.tessellate import refine_band
        V = np.asarray(V, dtype=np.float64)
        F = np.asarray(F, dtype=np.int64)
        if not self.moves(V).any():
            return V, F

        def inside(V, edges):
            moved = self.moves(V)
            return moved[edges[:, 0]] | moved[edges[:, 1]]

        return refine_band(V, F, float(refine_mm), inside)

    def married_mesh(self, flat_vertices, faces, with_moved: bool = False, form=None,
                     refine_mm: float = _REFINE_MM):
        """The married front as a trimesh, from the flat mesh the forming
        would have formed: refined where the trim moves it, formed, trimmed.
        The index is the mesh's own, so a closed mesh stays closed and a
        mesh split for display stays split. `with_moved` returns, beside
        it, which vertices the trim moves (`DraftAssembly.married_vertices`);
        `form` forms the mesh by the caller's own map (the viewer's, which
        is the assembly's to within the sheet it was told); `refine_mm` is how fine the trim is drawn
        (`QUICK_REFINE_MM` while a handle moves)."""
        import trimesh
        V, F = self.refined(flat_vertices, faces, refine_mm)
        formed = (form or self.form)(V)
        P = self.apply(V, formed)
        mesh = trimesh.Trimesh(vertices=P, faces=F, process=False)
        if with_moved:
            # what the trim moves, and the ring of vertices about it (the
            # faces faired into a trim twist a little before they are left
            # alone). Not the joint whole: the zone and 4 mm about it took
            # the real silhouette off a rounded endpiece, on a side that
            # married no plane as well (2.3.2 sweep)
            moved = (P != np.asarray(formed, dtype=np.float64)).any(axis=1)
            if moved.any():
                F = np.asarray(F)
                about = F[moved[F].any(axis=1)].ravel()
                moved[about] = True
            return mesh, moved
        return mesh

    # ------------------------------------------------------------ polylines

    def _dense(self, pts, closed: bool) -> np.ndarray:
        """A flat polyline with the runs that cross a joint cut to short
        steps: a straight run's two ends are not enough to bend it."""
        P = np.asarray(pts, dtype=np.float64).reshape(-1, 3)
        if len(P) < 2:
            return P
        for step, margin in ((2.0, None), (_REFINE_MM, _ZONE_MARGIN_MM)):
            B = np.roll(P, -1, axis=0) if closed else P[1:]
            A = P if closed else P[:-1]
            length = np.linalg.norm(B - A, axis=1)
            near = (np.ones(len(A), dtype=bool) if margin is None
                    else self.zone(A, margin) | self.zone(B, margin))
            n = np.where(near, np.maximum(np.ceil(length / step), 1), 1).astype(int)
            if int(n.max()) == 1:
                continue
            out = [a + (b - a) * (np.arange(k)[:, None] / float(k)) for a, b, k in zip(A, B, n)]
            if not closed:
                out.append(P[-1:])
            P = np.vstack(out)
        return P

    def married_line(self, flat_pts, closed: bool = False) -> np.ndarray:
        """A flat polyline (N, 3), refined where it crosses a joint, formed
        and trimmed."""
        return self.apply(self._dense(flat_pts, closed))

    def married_edge(self, flat_pts) -> list:
        """One of the front's drawn edges, married: its runs as polylines.

        An edge of the outline itself moves with the trim and is the filed
        face's own edge. An edge inside the outline that the trim moves (a
        terrace's step, a zone's seam, an eyewire's blend near the rim) is
        material the file took or a face it ran across: left in, it shows
        as stray strokes on a face that is filed clean. So of the points
        the trim moves, only those on the outline are kept."""
        flat = self._dense(flat_pts, False)
        if len(flat) < 2:
            return []
        formed = self.form(flat)
        out = self.apply(flat, formed)
        moved = np.linalg.norm(out - formed, axis=1) > 0.02
        if not moved.any():
            return [out]
        keep = ~moved
        if self.outline is not None:
            import shapely
            idx = np.nonzero(moved)[0]
            d = shapely.distance(shapely.points(flat[idx, 0], flat[idx, 1]), self.outline)
            keep[idx[d < 0.03]] = True
        runs, start = [], None
        for i, k in enumerate(np.append(keep, False)):
            if k and start is None:
                start = i
            elif not k and start is not None:
                run = out[start:i]
                # a short piece left between two that went is a stroke on
                # its own, the seam it belonged to gone on both sides
                island = start > 0 and i < len(keep)
                length = float(np.linalg.norm(np.diff(run, axis=0), axis=1).sum()) if len(run) > 1 else 0.0
                if len(run) >= 2 and not (island and length < _ISLAND_MM):
                    runs.append(run)
                start = None
        return runs

    def width_points(self, n: int = 25) -> np.ndarray:
        """The married outline at `n` depths through the front, world
        (N, 3): what the front's width is read across when there is no
        solid to read it from. A filed end is widest somewhere within the
        thickness (the temple's outer plane leans against the formed
        endpiece), so neither face's ring says it."""
        z0, z1 = self.depths
        out = []
        for ring in self.flat_outline:
            xy = np.asarray(ring, dtype=np.float64)[:, :2]
            if len(xy) < 2:
                continue
            for z in np.linspace(z0, z1, n):
                out.append(self.married_line(
                    np.column_stack([xy, np.full(len(xy), z)]), closed=True))
        return np.vstack(out) if out else np.zeros((0, 3))

    # ------------------------------------------------------------ the words

    def report(self, flat) -> None:
        """Read what the trim takes off the front's flat points into each
        side."""
        flat = np.asarray(flat, dtype=np.float64).reshape(-1, 3)
        for side in self.sides:
            near = side.in_box(flat)
            if near.any():
                side._read(flat[near], self.form(flat[near]), self.form)

    def lines(self) -> list:
        return [side.text() for side in self.sides]

    def planes(self) -> list:
        """The planes married on either side, in the order they are said:
        `outer`, `top`, `bottom`."""
        return [k for k in ("outer", "top", "bottom")
                if any(side.married(k) for side in self.sides)]

    @property
    def takes_anything(self) -> bool:
        """Whether any plane of either side is married. Marriage can be on
        and find nothing a file's worth proud; the frame is then the formed
        frame, and nothing says it is married."""
        return any(side.takes_anything for side in self.sides)

    def summary(self) -> str:
        return "Marriage · " + " · ".join(self.lines())


#: The outline's cuts per joint, kept from one build to the next: a handle
#: dragged in the draft view rebuilds the assembly on every tick, and the
#: drawing under it has not changed. Keyed on the outline itself.
_cuts_cache: dict = {}
_CUTS_KEPT = 8


def _cuts(body, lateral: float, x_end: float, y_axis: float,
          box_in: float = _BOX_IN_MM) -> tuple:
    """(the columns, the rows, the box they were read over)."""
    key = (hash(body.wkb), lateral, round(x_end, 3), round(y_axis, 3), round(box_in, 3))
    hit = _cuts_cache.pop(key, None)
    if hit is None:
        x_in, x_out = x_end - lateral * box_in, x_end + lateral * _BOX_OUT_MM
        x0, x1 = min(x_in, x_out), max(x_in, x_out)
        y0, y1 = y_axis - _BOX_HALF_HEIGHT_MM, y_axis + _BOX_HALF_HEIGHT_MM
        hit = (_Cuts(body, 0, x0, x1, (y0 - 200.0, y1 + 200.0)),
               _Cuts(body, 1, y0, y1, (x0 - 200.0, x1 + 200.0)), (x0, x1, y0, y1))
    _cuts_cache[key] = hit                      # most recent last
    while len(_cuts_cache) > _CUTS_KEPT:
        _cuts_cache.pop(next(iter(_cuts_cache)))
    return hit


def _side(result, body, limit_mm: float) -> SideMarriage | None:
    t = result.temple
    if t is None:
        return None
    lines = _edge_lines(t.outline_norm)
    if lines is None:
        return None
    lateral = float(result.lateral)
    limit = float(limit_mm)
    # the endpiece's end at the hinge's height, flat, and a box about it
    x_end = float(result.axis_flat[0]) + lateral * float(result.axis_inset_mm)
    y_axis = float(result.axis_flat[1])
    columns, rows, box = _cuts(body, lateral, x_end, y_axis)
    return SideMarriage(
        lateral=lateral, origin=np.asarray(t.origin, dtype=np.float64),
        basis=np.asarray(t.basis, dtype=np.float64),
        axis_local=np.asarray(t.axis_local, dtype=np.float64),
        half_t=0.5 * float(t.thickness_mm), top=lines[0], bottom=lines[1],
        columns=columns, rows=rows, y_axis=y_axis, box=box, limit_mm=limit)


def _fit_box(side: SideMarriage, body, form, depths, x_end: float) -> None:
    """Read the outline far enough inboard that the top and bottom trims
    fade out inside what was read. At a splay of 20 degrees and more on a
    formed front they still reached the box's end, and the filed edge ended
    there in a step of up to 1.5 mm (the 2.3.2 sweep)."""
    box_in = _BOX_IN_MM
    ys = side.y_axis + np.linspace(-_BOX_HALF_HEIGHT_MM, _BOX_HALF_HEIGHT_MM, 65)
    while box_in < _BOX_IN_MAX_MM:
        x = x_end - side.lateral * (box_in - _REACH_FADE_MM)
        probe = np.array([(x, y, z) for z in depths for y in ys], dtype=np.float64)
        if not side.zone(form(probe)).any():
            break
        box_in += _BOX_IN_STEP_MM
    if box_in != _BOX_IN_MM:
        side.columns, side.rows, side.box = _cuts(body, side.lateral, x_end, side.y_axis,
                                                  min(box_in, _BOX_IN_MAX_MM))


def _lens_points(front, depths) -> np.ndarray:
    """The lens apertures' outlines, flat, at each depth, every 0.5 mm."""
    out = []
    for lens in (getattr(front, "lens_od", None), getattr(front, "lens_os", None)):
        if lens is None or lens.is_empty:
            continue
        for poly in getattr(lens, "geoms", [lens]):
            ring = poly.exterior
            n = max(int(math.ceil(ring.length / 0.5)), 8)
            xy = np.array([ring.interpolate(t, normalized=True).coords[0]
                           for t in np.linspace(0.0, 1.0, n, endpoint=False)])
            for z in depths:
                out.append(np.column_stack([xy, np.full(len(xy), z)]))
    return np.vstack(out) if out else np.zeros((0, 3))


def _back_face_z(pairs) -> float:
    """The endpiece's back face, flat: where the butts sit."""
    return max(float(result.face_z_flat) for _m, result in pairs)


def marry(asm, flat_rings: dict, limit_mm: float = DEFAULT_LIMIT_MM,
          forming_mesh=None, fmap=None) -> Marriage | None:
    """Trim an assembly's front to its temples, in place: the rings the
    views and the measures read (`flat_rings`: the assembly's ring lists by
    name, each ring flat (N, 3)), and the formed mesh and its edges when the
    front came with them (`forming_mesh`, a `FormingMesh`, and the map it
    was formed by). Returns the marriage, also left on the assembly
    (`asm.marriage`), or None when no temple is hung."""
    body = asm.front.outline
    if body is None or body.is_empty:
        return None
    hung = [s for s in asm.ordered_sides() if s.temple is not None]
    pairs = [(m, s) for m, s in ((_side(s, body, limit_mm), s) for s in hung) if m is not None]
    if not pairs:
        asm.notes.append("Marriage is on, but no temple is hung to marry the front to.")
        return None
    sides = [m for m, _s in pairs]
    marriage = Marriage(sides=sides, form=asm.formed, limit_mm=float(limit_mm),
                        outline=body.boundary)

    prep = None
    if asm.front_mesh is not None:
        try:
            prep = forming_mesh.prepared(fmap)
        except Exception as exc:                                  # noqa: BLE001
            # a solid that cannot be trimmed must not be drawn beside a note
            # that says it was: the views fall back to the curves, married
            asm.notes.append(f"The built front could not be married ({exc}); the views "
                             "are composed from the drawing's curves.")
            asm.front_mesh = None
            asm.front_edges = []

    # each joint's step, read off the front before anything moves; then
    # what the trim takes
    depths = sorted({0.0, float(asm.thickness_mm), _back_face_z(pairs)}
                    | {float(r[0, 2]) for r in flat_rings.get("posterior", []) if len(r)})
    for side, result in pairs:
        x_end = float(result.axis_flat[0]) + side.lateral * float(result.axis_inset_mm)
        side.read_joint(marriage.form, x_end, float(result.axis_flat[1]), depths)
        _fit_box(side, body, marriage.form, depths, x_end)
    lens_pts = _lens_points(asm.front, depths)
    for side in sides:
        side.spare_lenses(lens_pts, marriage.form)
    marriage.flat_outline = [r for r in flat_rings.get("outline", [])
                             if r is not None and len(r) >= 2]
    marriage.depths = (float(depths[0]), float(depths[-1]))
    if prep is not None:
        marriage.report(prep.V)
    else:
        dense = [marriage._dense(r, True) for key in ("outline", "posterior")
                 for r in flat_rings.get(key, []) if r is not None and len(r) >= 2]
        if dense:
            marriage.report(np.vstack(dense))

    def ring(r):
        return marriage.married_line(r, closed=True) if r is not None and len(r) >= 2 else r

    asm.outline_rings = [ring(r) for r in flat_rings.get("outline", [])]
    asm.posterior_rings = [ring(r) for r in flat_rings.get("posterior", [])]
    asm.terrace_rings = [(name, ring(r)) for name, r in flat_rings.get("terrace", [])]
    asm.terrace_pairs = [(ring(a), ring(b)) for a, b in flat_rings.get("terrace_pairs", [])]
    asm.zone_edges = [marriage.married_line(e) for e in flat_rings.get("zone_edges", [])]
    if prep is not None:
        from .hidden import chain_segments
        asm.front_mesh, asm.married_vertices = marriage.married_mesh(
            prep.V, prep.F, with_moved=True)
        segs = np.asarray(prep.V, dtype=np.float64)[prep.edge_pairs]
        asm.front_edges = [run for e in chain_segments(segs) for run in marriage.married_edge(e)]
    asm.marriage = marriage
    asm._depth_views.clear()
    return marriage
