"""The frame without its embossing is kept between builds (2026-12-05, the
report's B2.2).

A change that moves only a placed mesh (Sink, Size, a drag, a turn) used to
build the whole frame again before baking the mesh into it: 0.26 to 0.52 s of
every change on a real front. `gui/mesh_build` now keeps the last frames it
built, by what they were built from: the partition, the castle parameters
without their `sculpts`, the component pockets and the inlay seats. Anything
else that changes builds the frame again.
"""
import threading

import numpy as np
import pytest
import trimesh

from guildmodel.core.project.schema import CastleParams, SculptFeature, SculptMount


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
    return {"mode": "castle", "partition": partition_zones(outline, lenses, raw["SCULPT"]),
            "castle": CastleParams(), "hinge": hinges, "stage": "pockets", "inlay": []}


@pytest.fixture(scope="module")
def dome():
    from guildmodel.core.model.sculpt import load_sculpt
    sph = trimesh.creation.icosphere(subdivisions=3, radius=3.0)
    cut = trimesh.intersections.slice_mesh_plane(sph, plane_normal=[0, 0, 1],
                                                 plane_origin=[0, 0, 0], cap=True)
    data = trimesh.exchange.stl.export_stl(cut)
    return load_sculpt(data, "dome.stl"), data


@pytest.fixture
def frames(monkeypatch):
    """Count the frames built from nothing, with the kept ones dropped before
    and after."""
    from guildmodel.core import model
    from guildmodel.gui import mesh_build
    mesh_build.forget_hosts()
    real = model.build_castle_model
    built = []

    def counted(*a, **k):
        built.append(1)
        return real(*a, **k)

    monkeypatch.setattr(model, "build_castle_model", counted)
    yield built
    mesh_build.forget_hosts()


def _crest(src, x, y, z=4.0, sink=0.3):
    from guildmodel.core.model.sculpt import flat_back, mount_transform, snap_target
    back = flat_back(src.mesh)[0]
    plane = trimesh.creation.box([200.0, 200.0, 0.01])
    plane.apply_translation([0.0, 0.0, z - 0.005])
    target = snap_target(plane, "posterior", np.array([x, y]))
    mount = SculptMount(face="posterior", point=[float(x), float(y), float(target.point[2])],
                        normal=[0.0, 0.0, 1.0], overlap_mm=sink)
    return SculptFeature(id="crest", source_name="dome.stl", source_sha256=src.sha256,
                         mount=mount).with_transform(
                             mount_transform(back, target, overlap_mm=sink))


def _spec(demo, dome, feature, **castle):
    src, data = dome
    return dict(demo, castle=CastleParams(sculpts=[feature], **castle),
                sculpt_sources={src.sha256: data})


def _at(demo):
    """The middle of the frame's widest place (an endpiece), with the height
    of the surface there. Not the middle of the frame's bounds, which is the
    air over the bridge."""
    import shapely

    from guildmodel.core.model.sculpt import surface_z_at
    from guildmodel.gui import mesh_build
    plain, _, _ = mesh_build.build_component_mesh(demo, resolution=0.3, kernel="mesh")
    mesh_build.forget_hosts()                    # a test starts with nothing kept
    x, y = shapely.maximum_inscribed_circle(demo["partition"].body).coords[0]
    z = float(surface_z_at(plain, [[x, y]], face="top")[0])
    assert np.isfinite(z)
    return float(x), float(y), z


def test_a_change_to_the_mesh_alone_builds_no_frame(demo, dome, frames):
    from guildmodel.gui.mesh_build import build_component_mesh
    x, y, z = _at(demo)
    frames.clear()
    first, _, _ = build_component_mesh(_spec(demo, dome, _crest(dome[0], x, y, z)),
                                       resolution=0.3, kernel="mesh")
    assert len(frames) == 1
    moved, _, _ = build_component_mesh(_spec(demo, dome, _crest(dome[0], x + 0.5, y, z)),
                                       resolution=0.3, kernel="mesh")
    sunk, _, _ = build_component_mesh(_spec(demo, dome, _crest(dome[0], x, y, z, sink=0.8)),
                                      resolution=0.3, kernel="mesh")
    assert len(frames) == 1, "the frame was built again for a change to the mesh alone"
    # and the surface without the mesh is the one already made
    assert moved.metadata["sculpt_host"] is first.metadata["sculpt_host"]
    assert sunk.metadata["sculpt_host"] is first.metadata["sculpt_host"]
    assert moved is not first and sunk.volume < first.volume


def test_the_part_built_on_a_kept_frame_is_the_part_built_from_nothing(demo, dome, frames):
    from guildmodel.gui import mesh_build
    x, y, z = _at(demo)
    spec = _spec(demo, dome, _crest(dome[0], x + 0.5, y, z))
    mesh_build.build_component_mesh(_spec(demo, dome, _crest(dome[0], x, y, z)),
                                    resolution=0.3, kernel="mesh")
    kept, kept_edges, _ = mesh_build.build_component_mesh(spec, resolution=0.3, kernel="mesh")
    mesh_build.forget_hosts()
    fresh, fresh_edges, _ = mesh_build.build_component_mesh(spec, resolution=0.3, kernel="mesh")
    assert np.array_equal(kept.vertices, fresh.vertices)
    assert np.array_equal(kept.faces, fresh.faces)
    assert np.array_equal(np.asarray(kept_edges), np.asarray(fresh_edges))
    assert np.array_equal(kept.metadata["sculpt_host"].vertices,
                          fresh.metadata["sculpt_host"].vertices)


def test_whatever_shapes_the_frame_builds_it_again(demo, dome, frames):
    from shapely.affinity import translate

    from guildmodel.core.geometry.regions import CastlePartition
    from guildmodel.gui.mesh_build import build_component_mesh
    x, y, z = _at(demo)
    crest = _crest(dome[0], x, y, z)
    frames.clear()
    build_component_mesh(_spec(demo, dome, crest), resolution=0.3, kernel="mesh")
    assert len(frames) == 1
    # a castle parameter
    deeper = CastleParams().hinge_pocket_depth_mm + 0.5
    build_component_mesh(_spec(demo, dome, crest, hinge_pocket_depth_mm=deeper),
                         resolution=0.3, kernel="mesh")
    assert len(frames) == 2
    # a component pocket moved
    shifted = dict(_spec(demo, dome, crest),
                   hinge=[translate(p, 0.2, 0.0) for p in demo["hinge"]])
    build_component_mesh(shifted, resolution=0.3, kernel="mesh")
    assert len(frames) == 3
    # another partition, though it holds the same shapes
    p = demo["partition"]
    twin = CastlePartition(body=p.body, zones=list(p.zones), edges=list(p.edges),
                           matched=p.matched, holes=list(p.holes),
                           source_curves=dict(p.source_curves))
    build_component_mesh(dict(_spec(demo, dome, crest), partition=twin),
                         resolution=0.3, kernel="mesh")
    assert len(frames) == 4
    # and each of them is kept in its turn: the first is still there
    build_component_mesh(_spec(demo, dome, crest), resolution=0.3, kernel="mesh")
    assert len(frames) == 5, "only the last frames are kept, not every one"


def test_a_frame_with_no_mesh_on_it_is_kept_for_the_first_one_placed(demo, dome, frames):
    """The maker's first mesh lands on a frame that was built without one."""
    from guildmodel.gui.mesh_build import build_component_mesh
    x, y, z = _at(demo)
    frames.clear()
    plain, _, _ = build_component_mesh(demo, resolution=0.3, kernel="mesh")
    again, _, _ = build_component_mesh(demo, resolution=0.3, kernel="mesh")
    assert len(frames) == 1
    assert again is not plain                    # each build's mesh is its own
    assert "sculpt_host" not in plain.metadata
    with_one, _, _ = build_component_mesh(_spec(demo, dome, _crest(dome[0], x, y, z)),
                                          resolution=0.3, kernel="mesh")
    assert len(frames) == 1
    assert with_one.metadata["sculpt_host"].volume == pytest.approx(plain.volume, rel=1e-9)


def test_a_canceled_build_keeps_nothing(demo, dome, frames):
    from guildmodel.gui.mesh_build import build_component_mesh

    class Stop(Exception):
        pass

    def cancel(label, _frac):
        if label == "Component pockets":
            raise Stop

    frames.clear()
    with pytest.raises(Stop):
        build_component_mesh(demo, resolution=0.3, kernel="mesh", progress=cancel)
    build_component_mesh(demo, resolution=0.3, kernel="mesh")
    assert len(frames) == 2


def test_two_builds_at_once_share_the_kept_frame(demo, dome, frames):
    """The blueprint's worker and the preview's can both ask for the frame."""
    from guildmodel.gui.mesh_build import build_component_mesh
    x, y, z = _at(demo)
    build_component_mesh(_spec(demo, dome, _crest(dome[0], x, y, z)),
                         resolution=0.3, kernel="mesh")
    frames.clear()
    out, errors = [], []

    def work(dx):
        try:
            out.append(build_component_mesh(
                _spec(demo, dome, _crest(dome[0], x + dx, y, z)),
                resolution=0.3, kernel="mesh")[0])
        except Exception as exc:                                  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=work, args=(0.2 * i,)) for i in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not errors and len(out) == 4 and not frames
    assert all(m.is_watertight for m in out)
