"""What a mesh is seated on when it has no flat face, and the grouping of
facets at any size (2026-12-05; the report's A4.2 and B2.5).

* A free-form piece has no planar face. `flat_back` then grew a plane from
  its largest run of like-facing triangles: on the maker's third element 52
  triangles, 0.05 % of the surface, tilted five degrees, with 13 mm of the
  piece on the wrong side. The maker's ruling: when no candidate reaches the
  least share of the surface, or the mesh passes through the candidate's
  plane, the mesh sits on the side of its box across its thinnest axis, and
  the log says so.
* Facets are grouped by normal, each joining the first group it fits. Done
  as one product against every group so far, that was worse than linear:
  0.34 s at 33 thousand facets, 3.2 s at 132 thousand. Above a count the
  groups are now found through a grid, and are the same groups.
"""
import numpy as np
import pytest
import trimesh

from guildmodel.core.model import sculpt as S
from guildmodel.core.model.kernel import to_trimesh
from guildmodel.core.model.sculpt import flat_back, manifold_from_arrays, relief_height


def _blob(radii=(20.0, 30.0, 6.0), lump=True):
    """A free-form piece: an ellipsoid with a wave through it, and no flat
    face. (trimesh still reads its flattest patches as facets: they are a
    few percent of the surface, and the piece stands on both sides of each.)"""
    m = trimesh.creation.icosphere(subdivisions=4, radius=1.0)
    V = np.asarray(m.vertices) * np.asarray(radii)
    if lump:
        V[:, 2] += 1.5 * np.sin(V[:, 0] / 5.0) * np.cos(V[:, 1] / 6.0)
    return trimesh.Trimesh(V, m.faces, process=False)


def test_a_mesh_with_no_flat_face_sits_on_the_side_of_its_box():
    blob = _blob()
    cands = flat_back(blob)
    assert len(cands) == 1
    back = cands[0]
    assert back.bounding and not back.exact and len(back.faces) == 0
    # across the thinnest axis, the whole piece behind the plane
    assert abs(back.normal[2]) == pytest.approx(1.0) and np.allclose(back.normal[:2], 0.0)
    V = np.asarray(blob.vertices)
    d = (V - back.point) @ back.normal
    assert d.max() <= 1e-9
    thick = float(np.ptp(V[:, 2]))
    assert relief_height(blob, back) == pytest.approx(thick)
    # the rim a snap reads the surface under: the piece's footprint, in the plane
    rim = back.boundary_points(blob)
    assert np.allclose((rim - back.point) @ back.normal, 0.0, atol=1e-9)
    assert np.ptp(rim[:, 0]) == pytest.approx(np.ptp(V[:, 0]), rel=0.02)
    assert np.ptp(rim[:, 1]) == pytest.approx(np.ptp(V[:, 1]), rel=0.02)
    assert len(rim) < 400                                    # a hull, not every vertex


def test_the_side_with_more_of_the_surface_near_it_is_the_back():
    """A dome whose base is rounded, not flat: the broad side is the back,
    whichever way up the file has it."""
    m = trimesh.creation.icosphere(subdivisions=4, radius=1.0)
    V = np.asarray(m.vertices) * [15.0, 15.0, 6.0]
    V[V[:, 2] < 0, 2] *= 0.15                               # a shallow belly under a dome
    up = trimesh.Trimesh(V, m.faces, process=False)
    assert S.bounding_back(up).normal[2] == pytest.approx(-1.0)
    down = trimesh.Trimesh(V * [1.0, 1.0, -1.0], m.faces[:, ::-1], process=False)
    assert S.bounding_back(down).normal[2] == pytest.approx(1.0)
    # and whatever `flat_back` makes of the belly, it faces that way
    assert flat_back(up)[0].normal[2] < -0.99 and flat_back(down)[0].normal[2] > 0.99


def test_a_patch_too_small_to_be_a_back_is_not_one():
    """A flat spot of half a percent of the surface is a detail of the piece."""
    sphere = trimesh.creation.icosphere(subdivisions=4, radius=10.0)
    cut = trimesh.intersections.slice_mesh_plane(sphere, plane_normal=[0, 0, -1],
                                                 plane_origin=[0, 0, 9.9], cap=True)
    cap_share = float(np.pi * (10.0 ** 2 - 9.9 ** 2) / cut.area)
    assert cap_share < 0.02
    back = flat_back(cut)[0]
    assert back.bounding, "seated on a flat spot of half a percent of the surface"


def test_a_plane_the_mesh_passes_through_is_not_a_back():
    """Grown planes only: a patch with the piece on both sides of it."""
    blob = _blob(radii=(30.0, 30.0, 8.0), lump=False)
    V = np.asarray(blob.vertices).copy()
    low = V[:, 2] < -2.0
    V[low, 2] = -2.0                                        # a flat floor inside the piece...
    V[:, 2] += np.where(np.hypot(V[:, 0], V[:, 1]) > 24.0, -6.0, 0.0)   # ...and a rim below it
    piece = trimesh.Trimesh(V, blob.faces, process=False)
    for cand in flat_back(piece):
        d = (np.asarray(piece.vertices) - cand.point) @ cand.normal
        assert cand.bounding or d.max() < 0.5, "seated on a plane the piece passes through"


def test_a_cut_back_and_a_scanned_back_are_found_as_before():
    sph = trimesh.creation.icosphere(subdivisions=3, radius=5.0)
    dome = trimesh.intersections.slice_mesh_plane(sph, plane_normal=[0, 0, 1],
                                                  plane_origin=[0, 0, 0], cap=True)
    back = flat_back(dome)[0]
    assert back.exact and not back.bounding and back.normal[2] == pytest.approx(-1.0)
    # a scan: the back's vertices ten microns off the plane
    rng = np.random.default_rng(3)
    fine = trimesh.intersections.slice_mesh_plane(
        trimesh.creation.icosphere(subdivisions=4, radius=5.0),
        plane_normal=[0, 0, 1], plane_origin=[0, 0, 0], cap=True)
    fine = fine.subdivide()
    V = np.asarray(fine.vertices).copy()
    on = np.abs(V[:, 2]) < 1e-9
    V[on, 2] += rng.normal(0.0, 0.004, int(on.sum()))
    scan = trimesh.Trimesh(V, fine.faces, process=False)
    back = flat_back(scan)[0]
    assert not back.bounding and back.normal[2] < -0.99


def test_a_simplified_copy_sits_on_the_same_side():
    blob = _blob()
    man = manifold_from_arrays(np.asarray(blob.vertices), np.asarray(blob.faces))
    src = S.SculptSource(manifold=man, mesh=to_trimesh(man), name="blob.stl", sha256="b" * 64,
                         triangles=int(man.num_tri()))
    src.back = flat_back(src.mesh)[0]
    assert src.back.bounding
    for normal in (src.back.normal, -src.back.normal):
        src.back = S.bounding_back(src.mesh, normal=normal)
        coarse = src.simplified(0.05)
        assert coarse.triangles < src.triangles
        assert coarse.back.bounding and np.allclose(coarse.back.normal, normal)


# ------------------------------------------------------------- the grouping

def _normals(rng, n_clusters, per_cluster, scattered, spread_deg=0.2):
    """Unit normals: clusters tighter than the merge angle, and a scatter."""
    out = []
    centers = rng.normal(size=(n_clusters, 3))
    centers /= np.linalg.norm(centers, axis=1, keepdims=True)
    for c in centers:
        pts = c + rng.normal(scale=np.radians(spread_deg), size=(per_cluster, 3))
        out.append(pts / np.linalg.norm(pts, axis=1, keepdims=True))
    loose = rng.normal(size=(scattered, 3))
    out.append(loose / np.linalg.norm(loose, axis=1, keepdims=True))
    all_ = np.vstack(out)
    return all_[rng.permutation(len(all_))]


@pytest.mark.parametrize("seed, clusters, per, scattered", [
    (1, 40, 30, 3000), (2, 3, 800, 500), (3, 0, 0, 6000), (4, 600, 6, 0), (5, 1, 4000, 10),
])
def test_the_grid_finds_the_groups_the_loop_finds(seed, clusters, per, scattered):
    rng = np.random.default_rng(seed)
    normals = _normals(rng, clusters, per, scattered)
    cos_tol = float(np.cos(np.radians(S.FACET_MERGE_DEG)))
    by_loop = S._first_fit_loop(normals, cos_tol)
    by_grid = S._first_fit_grid(normals, cos_tol)
    assert np.array_equal(by_loop, by_grid)
    assert by_loop.max() + 1 >= max(clusters, 1)


def test_a_scan_of_many_facets_is_grouped_in_time_that_grows_with_its_size():
    """Not a stopwatch on one machine: the larger costs what its size says."""
    import time
    rng = np.random.default_rng(9)
    cos_tol = float(np.cos(np.radians(S.FACET_MERGE_DEG)))

    def took(n):
        normals = _normals(rng, 0, 0, n)
        best = float("inf")
        for _ in range(3):                                  # the best of three: a busy
            t0 = time.perf_counter()                        # runner slows one run, not all
            S.first_fit_groups(normals, cos_tol)
            best = min(best, time.perf_counter() - t0)
        return best
    took(2000)                                              # warm
    small, large = took(20_000), took(160_000)
    # Eight times the facets: about 14 times the time here (2026-12-06), 17
    # once with 22 suites beside it. A loop that compared every facet with
    # every group, as before, takes about 64 times; 24 lies between the two.
    assert large < 24.0 * max(small, 0.02), (small, large)
    assert large < 6.0, large                               # the loop took over 4 s here
