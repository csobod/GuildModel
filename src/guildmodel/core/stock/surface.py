"""What the viewer draws of a stock (BUILDPLAN M21 §6.4).

**The playback path** is one closed block: the top surface as a sheet of
quads over the blank's footprint, a flat bottom under it, and walls along the
footprint's edge. Its points are updated in place as the playhead moves —
only the top's Z changes — which the research measured at twice the frame
rate of the structured grid the viewer held before. A column cut through
drops its top onto the bottom, so the block stays closed. Columns that hold
more than one interval are tinted: the undercut is visible while it is cut,
even though the sheet can only show the top.

**The solid path**, at a pause and at the end, rasterizes the columns into an
occupancy volume and runs Flying Edges over it, which shows the walls and the
undercuts themselves. It is the only honest picture of a groove, and it is
built when a plan has an undercut to show.

Everything here is NumPy in and NumPy out; the one caller that turns it into
VTK objects is the viewer, through `pyvista`, imported there.
"""
from __future__ import annotations

import numpy as np

from .dexel import DexelStock

__all__ = ["block_faces", "block_points", "elevation_colors", "occupancy_grid",
           "solid_surface", "undercut_tint", "vertex_normals"]

#: The elevation ramp the viewer has drawn since M7.12.1: deep cut dark, the
#: uncut top amber.
_LO = np.array([0.13, 0.08, 0.04])
_HI = np.array([0.86, 0.69, 0.32])
#: The tint of a column holding an undercut: toward the measure blue.
_UNDERCUT = np.array([0.30, 0.45, 0.80])


def block_points(top: np.ndarray, origin: tuple[float, float], resolution: float,
                 z_bottom: float) -> np.ndarray:
    """``(2 n, 3)`` points: the top sheet's, then the bottom's, in grid order.
    `top` is the top surface, ``(rows, cols)``; the viewer rewrites the first
    ``n`` z values as the playhead moves."""
    rows, cols = top.shape
    xs = origin[0] + np.arange(cols) * resolution
    ys = origin[1] + np.arange(rows) * resolution
    X, Y = np.meshgrid(xs, ys)
    base = np.column_stack([X.ravel(), Y.ravel()])
    n = rows * cols
    return np.vstack([np.column_stack([base, np.asarray(top, dtype=np.float64).ravel()]),
                      np.column_stack([base, np.full(n, float(z_bottom))])])


def block_faces(footprint: np.ndarray) -> np.ndarray:
    """The block's faces for `block_points`, as VTK's flat face array: quads
    over the top where all four corners stand on the footprint, the same
    quads under the bottom, and a wall quad on every edge the top sheet does
    not share with a neighbor — its boundary, which closes the block.

    The boundary is read off the grid of quads: a quad's edge is on it when
    the quad across that edge is absent. Counting every quad's four edges
    instead (`np.unique`) was 98 ms of a front's landing (C8 of the
    2026-12-05 efficiency hunt); this is 17 ms and the same faces."""
    fp = np.asarray(footprint, dtype=bool)
    rows, cols = fp.shape
    n = rows * cols
    idx = np.arange(n).reshape(rows, cols)
    c00, c01, c10, c11 = idx[:-1, :-1], idx[:-1, 1:], idx[1:, :-1], idx[1:, 1:]
    quad = fp[:-1, :-1] & fp[:-1, 1:] & fp[1:, :-1] & fp[1:, 1:]
    ok = quad.ravel()
    a, b, c, d = c00.ravel()[ok], c01.ravel()[ok], c11.ravel()[ok], c10.ravel()[ok]
    four = np.full(a.shape, 4)
    top = np.column_stack([four, a, b, c, d])
    bottom = np.column_stack([four, a + n, d + n, c + n, b + n])
    # the sheet's boundary, each edge the way its one quad runs it
    qp = np.pad(quad, 1)                     # a quad off the grid is absent
    sides = []
    for across, start, end in ((qp[:-2, 1:-1], c00, c01),     # a→b: the quad above
                               (qp[1:-1, 2:], c01, c11),      # b→c: to the right
                               (qp[2:, 1:-1], c11, c10),      # c→d: below
                               (qp[1:-1, :-2], c10, c00)):    # d→a: to the left
        on = quad & ~across
        sides.append(np.column_stack([start[on], end[on]]))
    rim = np.vstack(sides)
    # down the near edge, along the bottom, up the far edge: outward, since the
    # exterior lies to the right of a counter-clockwise sheet's rim
    walls = np.column_stack([np.full(len(rim), 4), rim[:, 0], rim[:, 0] + n,
                             rim[:, 1] + n, rim[:, 1]]) if len(rim) else np.zeros((0, 5), int)
    return np.vstack([top, bottom, walls]).ravel()


def elevation_colors(z: np.ndarray, z_max: float) -> np.ndarray:
    """Per-point RGB on the elevation ramp, uint8."""
    t = np.clip(np.asarray(z, dtype=np.float64) / max(float(z_max), 1e-6), 0.0, 1.0)
    rgb = _LO[None, :] + (_HI - _LO)[None, :] * t[:, None]
    return (rgb * 255.0).astype(np.uint8)


def tinted(colors: np.ndarray) -> np.ndarray:
    """`colors` (uint8 RGB rows) pulled toward the undercut tint."""
    c = np.asarray(colors).astype(np.float64) / 255.0
    return ((0.4 * c + 0.6 * _UNDERCUT[None, :]) * 255.0).astype(np.uint8)


def undercut_tint(colors: np.ndarray, stock: DexelStock, n_top: int) -> np.ndarray:
    """`colors` with the top points of columns holding more than one
    interval pulled toward the undercut tint, in place."""
    under = stock.undercut().ravel()
    if under.any():
        colors[:n_top][under] = tinted(colors[:n_top][under])
    return colors


def occupancy_grid(stock: DexelStock, pitch: float | None = None,
                   max_cells: int = 60_000_000):
    """The occupancy volume for Flying Edges: ``(occ, origin, spacing)`` with
    `occ` ``(nz, rows, cols)`` bool, or None when the volume would be larger
    than `max_cells` at the coarsest pitch worth drawing (the grid step)."""
    pitch = stock.resolution if pitch is None else float(pitch)
    live = stock.count > 0
    if not live.any():
        return None
    # asked before the volume is made: the bed's is too large, and making it
    # to refuse it cost 338 ms at each Simulate Bed (2026-12-06)
    if stock.volume_cells(pitch) > max_cells:
        return None
    occ, origin3 = stock.to_volume(pitch)
    return occ, origin3, (stock.resolution, stock.resolution, pitch)


def vertex_normals(points: np.ndarray, triangles: np.ndarray) -> np.ndarray:
    """Unit point normals of a triangle mesh, ``(n, 3)`` float32: the sum of
    the unit normals of the triangles at each point, as VTK's
    `vtkPolyDataNormals` makes them with no splitting (the same to 1e-7).

    In numpy rather than VTK because VTK holds Python's lock while it works:
    on a worker its 225 ms of normals stopped the window as surely as on the
    window's own thread, where numpy's left it 18 ms at most."""
    p = np.asarray(points, dtype=np.float64)
    tri = np.asarray(triangles)
    fn = np.cross(p[tri[:, 1]] - p[tri[:, 0]], p[tri[:, 2]] - p[tri[:, 0]])
    length = np.linalg.norm(fn, axis=1)
    length[length == 0.0] = 1.0
    fn /= length[:, None]
    n = len(p)
    acc = np.empty((n, 3))
    corners = tri.ravel()
    for k in range(3):
        acc[:, k] = np.bincount(corners, weights=np.repeat(fn[:, k], 3), minlength=n)
    length = np.linalg.norm(acc, axis=1)
    length[length == 0.0] = 1.0
    return (acc / length[:, None]).astype(np.float32)


def solid_surface(stock: DexelStock):
    """The stock as a closed surface (M21 §6.4): Flying Edges over its
    occupancy, with the point normals smooth shading reads, so a viewer
    handed it computes nothing more (pyvista's smooth shading passes given
    normals through). A pyvista ``PolyData``, or None when there is nothing
    to contour or the volume is too large (`occupancy_grid`). It makes data,
    not a picture, so it may run off the window's thread; the contour holds
    Python's lock there (66 to 135 ms on a front), the rest mostly not."""
    import pyvista as pv
    got = occupancy_grid(stock)
    if got is None:
        return None
    occ, origin3, spacing = got
    nz, rows, cols = occ.shape
    img = pv.ImageData(dimensions=(cols, rows, nz), spacing=spacing, origin=origin3)
    img.point_data["occ"] = occ.transpose(2, 1, 0).ravel(order="F").astype(np.float32)
    try:
        surf = img.contour([0.5], scalars="occ", method="flying_edges")
    except Exception:                                         # noqa: BLE001
        return None
    if surf.n_points == 0:
        return None
    if not surf.is_all_triangles:                             # pragma: no cover
        return surf.compute_normals(cell_normals=False, split_vertices=False)
    surf.point_data["Normals"] = vertex_normals(surf.points, surf.faces.reshape(-1, 4)[:, 1:])
    surf.point_data.active_normals_name = "Normals"
    return surf
