"""An embossed mesh is read once (2.3.2).

Reading a sculpt (the file welded, split into shells, each shell made a
solid or mended) is the dear part of anything done with one; a large scan
takes minutes. Every build used to read its sculpts again from their bytes,
so each change to one (its face, Flush, a drag) paid that again on a worker
that held the interpreter while the window stood still. Now a file is read
once for a session: the builds and the window share the one reading.
"""
import numpy as np
import pytest
import trimesh

from guildmodel.core.model import sculpt
from guildmodel.core.project.schema import SculptFeature


def _stl(mesh) -> bytes:
    return trimesh.exchange.stl.export_stl(mesh)


def _dome(radius: float = 3.0) -> bytes:
    sph = trimesh.creation.icosphere(subdivisions=3, radius=radius)
    return _stl(trimesh.intersections.slice_mesh_plane(
        sph, plane_normal=[0, 0, 1], plane_origin=[0, 0, 0], cap=True))


@pytest.fixture
def reads(monkeypatch):
    """How many times a file was really read, the store emptied first."""
    sculpt.forget_sculpts()
    count = []
    real = sculpt.load_sculpt

    def counting(data, name="", **kw):
        count.append((name, kw.get("simplify_tol", 0.0)))
        return real(data, name, **kw)

    monkeypatch.setattr(sculpt, "load_sculpt", counting)
    yield count
    sculpt.forget_sculpts()


def _feature(src, **kw):
    return SculptFeature(id="crest", source_name="dome.stl", source_sha256=src.sha256,
                         **kw).with_transform(np.eye(4))


def test_every_build_after_the_first_takes_the_sculpt_already_read(reads):
    data = _dome()
    src = sculpt.loaded_sculpt(data, "dome.stl")
    assert len(reads) == 1
    feature = _feature(src)
    first = sculpt.placed_sculpts([feature], {src.sha256: data})
    moved = feature.with_transform(np.diag([1.0, 1.0, 1.0, 1.0]) + np.array(
        [[0, 0, 0, 2.0], [0, 0, 0, 0], [0, 0, 0, 0], [0, 0, 0, 0]]))
    second = sculpt.placed_sculpts([moved], {src.sha256: data})
    assert len(reads) == 1                       # the file was not read again
    a = np.asarray(first[0].manifold.bounding_box()).reshape(2, 3)
    b = np.asarray(second[0].manifold.bounding_box()).reshape(2, 3)
    assert b[0, 0] == pytest.approx(a[0, 0] + 2.0)        # ...and the move still moved it
    # the bytes are left as they came: a save needs them
    assert isinstance({src.sha256: data}[src.sha256], bytes)


def test_a_build_reads_a_file_the_window_never_did(reads):
    data = _dome()
    sha = sculpt.hashlib.sha256(data).hexdigest()
    feature = SculptFeature(id="crest", source_name="dome.stl",
                            source_sha256=sha).with_transform(np.eye(4))
    sculpt.placed_sculpts([feature], {sha: data})          # a reopened project's first build
    sculpt.placed_sculpts([feature], {sha: bytearray(data)})
    assert len(reads) == 1
    # the window then takes the build's reading, the back still to find
    src = sculpt.loaded_sculpt(data, "dome.stl", sha256=sha)
    assert len(reads) == 1 and src.back is None


def test_a_tolerance_is_made_from_the_reading_and_a_simplified_copy_is_remembered(reads):
    data = _dome()
    src = sculpt.loaded_sculpt(data, "dome.stl")
    coarse = src.simplified(0.02)
    sculpt.remember_sculpt(coarse)
    feature = _feature(src, simplify_tol=0.02)
    out = sculpt.placed_sculpts([feature], {src.sha256: data})
    assert len(reads) == 1                       # the window's simplified copy, not a second read
    assert out[0].manifold.num_tri() == coarse.manifold.num_tri()
    # another tolerance was never made: it is made from the reading in hand
    # (until 2026-12-05 the file was read again for it)
    out = sculpt.placed_sculpts([_feature(src, simplify_tol=0.05)], {src.sha256: data})
    assert reads == [("dome.stl", 0.0)]
    assert out[0].manifold.num_tri() == src.simplified(0.05).manifold.num_tri()


def test_only_the_last_few_are_kept(reads):
    files = [_dome(radius=2.0 + 0.1 * i) for i in range(sculpt.LOADED_KEPT + 2)]
    for d in files:
        sculpt.loaded_sculpt(d, "dome.stl")
    assert len(sculpt._loaded) == sculpt.LOADED_KEPT
    n = len(reads)
    sculpt.loaded_sculpt(files[-1], "dome.stl")            # still held
    assert len(reads) == n
    sculpt.loaded_sculpt(files[0], "dome.stl")             # long gone: read again
    assert len(reads) == n + 1


def test_a_file_that_does_not_load_is_not_kept(reads):
    with pytest.raises(Exception):
        sculpt.loaded_sculpt(b"not an stl at all", "bad.stl")
    assert len(sculpt._loaded) == 0


# ------------------------------------------------------------------ the flat back, quickly

def _faceted_dome(count: int):
    """A dome of flat quads, each a facet with a normal of its own, as a
    scanned ornament has by the ten thousand, capped flat at its equator."""
    sph = trimesh.creation.uv_sphere(radius=5.0, count=[count, count])
    return trimesh.intersections.slice_mesh_plane(
        sph, plane_normal=[0, 0, 1], plane_origin=[0, 0, 0.0], cap=True)


def test_the_back_of_a_many_faceted_mesh_is_found_quickly_and_is_the_cap():
    """Grouping the facets by direction was a Python loop of every facet
    against every group so far: 33 s to four minutes on the maker's three
    ornaments, on the window's own thread. On arrays it is under a second;
    the bound here is loose enough for a slow runner and tight enough that
    the loop could not meet it (it took over a minute on this mesh)."""
    import time
    mesh = _faceted_dome(160)
    assert len(mesh.facets) > 10_000
    t = time.perf_counter()
    cands = sculpt.flat_back(mesh)
    took = time.perf_counter() - t
    assert took < 15.0, f"flat_back took {took:.1f} s"
    back = cands[0]
    assert back.exact and abs(float(back.normal[2])) == pytest.approx(1.0, abs=1e-9)
    assert back.area == pytest.approx(np.pi * 25.0, rel=5e-3)
    assert float(back.point[2]) == pytest.approx(0.0, abs=1e-9)


def test_pieces_capped_on_one_plane_are_one_back_and_a_plane_apart_is_another():
    def piece(x, z):
        m = _faceted_dome(24)
        m.apply_scale(0.2)
        m.apply_translation([x, 0.0, z])
        return m

    one = trimesh.util.concatenate([piece(3.0 * k, 0.0) for k in range(5)])
    (back,) = [c for c in sculpt.flat_back(one) if abs(c.normal[2]) > 0.99]
    assert back.exact and back.area == pytest.approx(5 * np.pi, rel=2e-2)
    # (the step was 0.1 mm until 2026-12-05: exactly twice the plane
    # tolerance, where the rule against a plane the mesh passes through
    # turns, and a float's last digit decided the count)
    two = trimesh.util.concatenate([piece(3.0 * k, 0.08 * (k % 2)) for k in range(6)])
    caps = sorted((c for c in sculpt.flat_back(two) if abs(c.normal[2]) > 0.99),
                  key=lambda c: float(c.point[2]))
    assert len(caps) == 2
    assert float(caps[0].point[2]) == pytest.approx(0.0, abs=1e-9)
    assert float(caps[1].point[2]) == pytest.approx(0.08, abs=1e-9)
    assert caps[0].area == pytest.approx(caps[1].area, rel=1e-6)
    # a real step: the planes are still two, and the upper one, with the
    # other pieces standing beyond it, is no back (the maker's ruling)
    stepped = trimesh.util.concatenate([piece(3.0 * k, 0.3 * (k % 2)) for k in range(6)])
    (low,) = [c for c in sculpt.flat_back(stepped) if abs(c.normal[2]) > 0.99]
    assert float(low.point[2]) == pytest.approx(0.0, abs=1e-9)
    assert low.area == pytest.approx(3 * np.pi, rel=2e-2)
