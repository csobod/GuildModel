"""One builder for every component's 3D preview.

There used to be three. `MeshWorker` built a frame front and knew about the
B-Rep solid path; `FlatMeshWorker` built a temple or a base-curve block;
`MultiMeshWorker` built *all* components for the Build 3D toolbar button and
carried its own second copy of both — a copy that had never been given the solid
branch.

That gap was the whole of the 2026-08-07 review's finding 2. Build 3D went
through `MultiMeshWorker`, so it always returned raster meshes with no edges;
the viewer correctly saw no edges, disabled the display-mode combo and pinned it
to Shaded. Changing a *parameter* went through `MeshWorker` instead and did
build a solid, which is why the dropdown looked broken only sometimes.

So the fix is not "add the solid branch to the third worker" — that leaves three
copies and the next feature lands in one or two of them. The workers keep their
own signals and threading, and all of them call `build_component_mesh` here.

Deliberately Qt-free: this module is importable and testable without a display,
and it defers the heavy imports (OCP is 264 MB) to call time.
"""
from __future__ import annotations

import threading
from collections import OrderedDict
from typing import Callable, Optional

ProgressFn = Optional[Callable[[str, float], None]]

#: The three ways to build a frame front, newest last.
#:
#: * `raster` — the M17 heightfield. No edges, and the resolution settings apply.
#: * `brep` — OpenCASCADE (BUILDPLAN Stage 2). Exact, and the reason
#:   BUILDPLAN-NEW exists: see its §3 for what it costs.
#: * `mesh` — Manifold (BUILDPLAN-NEW M-N1). Agrees with `brep` on every parity
#:   gate and builds the base in 2.4 s against 12.7 s.
#:
#: All three are kept while the migration runs, because being able to build the
#: same part three ways is what has caught every silent defect this season.
KERNELS = ("raster", "brep", "mesh")

#: Preview grid step for an engraved temple. The engraving v-groove is ~0.5 mm
#: wide, so at the frame-front preview resolution (0.3 mm) it spans <2 cells and
#: the 3D groove looks blocky. A temple is a small part (a ~135 mm strip), so
#: refining the WHOLE temple to this step still builds in ~0.5 s while the big
#: frame front stays coarse.
ENGRAVE_PREVIEW_RES_MM = 0.1


def temple_preview_res(base_res: float, engraving) -> float:
    """The preview grid step for a temple: refined to `ENGRAVE_PREVIEW_RES_MM`
    when it carries engraving (so the grooves aren't pixellated), else the coarse
    `base_res`. Never coarsens a user resolution that is already finer."""
    return min(base_res, ENGRAVE_PREVIEW_RES_MM) if engraving else base_res


def build_component_mesh(spec: dict, *, resolution: float,
                         kernel: str = "raster", progress: ProgressFn = None):
    """Build one component's preview mesh from a plain build description.

    `spec` is what `MainWindow._build_spec` produces — geometry and parameters
    only, no live widget state — so any worker can build any component off the
    GUI thread without touching the active working set.

    `kernel` is one of `KERNELS` and applies to the frame front only; a temple
    and a base-curve block are flat parts the raster builds exactly.

    Returns `(mesh, edges, core_guide)`:

    * `edges` is the part's feature edge polylines, or None on the raster path.
      The four Fusion-parity display modes are drawings *of the edges*, so a
      None here is what makes the viewer disable the combo.
    * `core_guide` is the temple injected-core bar bounds, or None for anything
      else.
    """
    mode = spec["mode"]
    if mode == "castle":
        return _build_castle(spec, resolution, kernel, progress)
    if mode == "formed":
        return _build_formed(spec, resolution, kernel, progress)
    if mode == "temple":
        return _build_temple(spec, resolution, progress)
    return _build_block(spec, resolution, progress)


def expected_bodies(spec: dict) -> int:
    """How many closed bodies a build of `spec` is meant to be: one per rim
    for a front with separated rims (`CastlePartition.parts`), one for
    everything else."""
    if spec.get("mode") in KERNEL_MODES:
        parts = getattr(spec.get("partition"), "parts", None)
        if parts:
            return len(parts)
    return 1


def spec_sculpts(spec: dict) -> list:
    """The enabled sculpt records of the part a spec builds (a front's
    castle or a temple), as its build bakes them."""
    part = spec.get("castle") if spec.get("mode") in KERNEL_MODES else spec.get("temple")
    if part is None or not getattr(part, "sculpts", None):
        return []
    return list(part.resolved_sculpts())


def judge_mesh(mesh, spec: dict, *, resolution: float, progress: ProgressFn = None):
    """Check the mesh a build has just made and leave the answers on it.

    * ``mesh.metadata["verdict"]``: ``(expected bodies, MeshVerdict)``, the
      tessellation oracle (`core.mesh_check.verify_mesh`).
    * ``mesh.metadata["sculpt_report"]``: a `SculptReport`, when the part
      carries enabled sculpts and their sources (the undercut area, and each
      deboss's gap to the part).

    These are pure functions of the mesh. The window ran them on its own
    thread when the build landed, after every build and on a part's first
    showing: 1.5 s at 400 thousand triangles, which an engraved temple
    reaches at its 0.1 mm preview, and 2.3 s with a large ornament baked in
    (the report of 2026-12-05). The workers call this; the window reads the
    metadata and computes only what is not there. Returns the mesh."""
    from guildmodel.core.mesh_check import verify_mesh

    if mesh is None:
        return mesh
    if progress is not None:
        progress("Checking", 0.98)
    bodies = expected_bodies(spec)
    mesh.metadata["verdict"] = (bodies, verify_mesh(mesh, expected_bodies=bodies))
    sculpts = spec_sculpts(spec)
    sources = spec.get("sculpt_sources") or {}
    if sculpts and sources:
        from guildmodel.core.model.sculpt import sculpt_report
        mesh.metadata["sculpt_report"] = sculpt_report(mesh, sculpts, sources, resolution)
    return mesh


#: The build modes the model kernel applies to. A temple and a base-curve
#: template are flat parts the raster builds exactly; a frame front, flat or
#: formed, is built by the chosen kernel.
KERNEL_MODES = ("castle", "formed")


def formed_spec(spec: dict, forming, *, bridge) -> dict:
    """The formed-front build description derived from a castle spec (M18).

    Returns a **new** dict with a **copied** `CastleParams`: the formed build
    enables the lens bevel groove whenever the forming asks for it, because
    the printed part is the finished piece, and that override must never
    reach the castle the cutting model and the CAM read. Pydantic models are
    mutable and `spec["castle"]` is the panel's own snapshot, so an in-place
    `castle.lens_groove.enabled = True` here would have switched the groove on
    for the next G-code build. `test_forming_m18` posts before and after and
    compares the bytes.
    """
    castle = spec["castle"]
    if bool(forming.formed_groove) != bool(castle.lens_groove.enabled):
        castle = castle.model_copy(update={
            "lens_groove": castle.lens_groove.model_copy(
                update={"enabled": bool(forming.formed_groove)})})
    out = dict(spec)
    out.update(mode="formed", castle=castle, forming=forming, bridge=bridge,
               label=f"{spec.get('label') or spec.get('kind') or 'frame front'} (formed)")
    return out


def _build_castle(spec, resolution, kernel, progress):
    from guildmodel.core.relief.castle import build_castle_mesh, build_castle_stage

    stage = spec.get("stage", "pockets")
    if kernel != "raster" and stage == "pockets":
        # The modeled paths only build the FULL posterior. The teaching
        # stepper's partial stages stay on the raster builder — they are a
        # pedagogical decomposition of the raster construction, not states a
        # solid passes through.
        builder = _build_castle_mesh if kernel == "mesh" else _build_castle_solid
        return builder(spec, progress)

    relief = build_castle_stage(
        spec["partition"], spec["castle"], spec["hinge"],
        stage=stage, resolution=resolution, progress=progress,
        inlay_polys=spec.get("inlay", ()))
    return build_castle_mesh(relief, progress=progress), None, None


def _build_castle_solid(spec, progress):
    """The B-Rep path: a solid, tessellated with its real edges."""
    from guildmodel.core.solid import build_castle_solid
    from guildmodel.core.solid.tessellate import tessellate

    solid = build_castle_solid(
        spec["partition"], spec["castle"], spec["hinge"], progress=progress,
        inlays=spec.get("inlay", ()))
    if progress is not None:
        progress("Tessellating", 0.95)
    tess = tessellate(solid)
    return tess.to_trimesh(), tess.edges, None


#: A temple's fields that no builder reads: its cutting settings, kept on the
#: same record as its shape. Read only by `core/cam`, the bed simulation and
#: the draft view. A change to one of them builds nothing
#: (`spec_digest`); `tests/test_build_digest.py` builds the temple both ways
#: for every name here, and a name added without its proof fails there.
TEMPLE_CAM_ONLY = frozenset({
    "engrave_stepdown_mm", "engrave_tool", "hinge_tool", "profile_tool", "emboss_tool",
    "onion_skin_mm", "hand_finishing_allowance_mm", "holding", "fixture_zone", "tip_bend",
})

#: The same for a base-curve template.
BLOCK_CAM_ONLY = frozenset({
    "material", "profile_tool", "onion_skin_mm", "hand_finishing_allowance_mm", "holding",
    "drill_tool", "peck_depth_mm", "drill_breakthrough_mm", "fixture_zone",
})


class _Same:
    """An object standing for itself in a digest: equal only to itself, and
    held, so its `id` cannot pass to another while the digest lives."""

    __slots__ = ("obj",)

    def __init__(self, obj) -> None:
        self.obj = obj

    def __eq__(self, other) -> bool:
        return isinstance(other, _Same) and other.obj is self.obj

    def __hash__(self) -> int:
        return id(self.obj)


def _content_key(value):
    """A drawing's geometry by what it holds: a polygon by its coordinates,
    an array by its numbers, a list by its members; anything else by
    itself."""
    import hashlib

    import numpy as np
    if value is None or isinstance(value, (str, bytes, int, float, bool)):
        return value
    wkb = getattr(value, "wkb", None)
    if wkb is not None:
        return wkb
    if isinstance(value, np.ndarray):
        return (value.shape, str(value.dtype),
                hashlib.blake2b(np.ascontiguousarray(value).tobytes(), digest_size=16).digest())
    if isinstance(value, (list, tuple)):
        return tuple(_content_key(v) for v in value)
    return _Same(value)


def spec_digest(spec: dict, *, resolution: float, kernel: str = "raster"):
    """What a build of `spec` is made from. Two specs with equal digests
    build the same mesh, so the second need not be built; None when it
    cannot be said, and then nothing is skipped.

    A flat part's digest leaves out the fields no builder reads
    (`TEMPLE_CAM_ONLY`, `BLOCK_CAM_ONLY`). A front's takes its castle
    parameters whole: some of them shape nothing (the stock, the onion
    skin), but the viewer draws the stock with the model, so a change to
    one is shown by the same path as any other. The partition is itself
    (the window holds one object a part); the sculpts' sources go by their
    names, which are their contents' sha256.
    """
    try:
        mode = spec.get("mode", "castle")
        sources = tuple(sorted(spec.get("sculpt_sources") or ()))
        res = float(resolution)
        if mode == "temple":
            out = ("temple", _content_key(spec["outline"]),
                   spec["temple"].model_dump_json(exclude=set(TEMPLE_CAM_ONLY)),
                   _content_key(list(spec.get("hinge") or ())),
                   _content_key(list(spec.get("inlay") or ())),
                   _content_key(list(spec.get("engraving") or ())),
                   _content_key(list(spec.get("graphics") or ())), res, sources)
        elif mode == "block":
            out = ("block", _content_key(spec["lens"]),
                   spec["block"].model_dump_json(exclude=set(BLOCK_CAM_ONLY)), res)
        else:
            out = (mode, _Same(spec["partition"]), spec["castle"].model_dump_json(),
                   _content_key(list(spec.get("hinge") or ())),
                   _content_key(list(spec.get("inlay") or ())),
                   str(spec.get("stage", "pockets")), res, str(kernel), sources)
        hash(out)
        return out
    except Exception:                                             # noqa: BLE001
        return None


#: How many frames without their sculpts are kept. Two: the part on screen
#: and one other (the blueprint and the export build the same front; a second
#: front in the project takes the other place).
HOSTS_KEPT = 2


class _KeptHost:
    """One frame front built without its sculpts: the Manifold the sculpts are
    baked into, and its surface as a trimesh, made the first time a build
    asks for it.

    Both are read and never written after this is made. The Manifold is
    evaluated before it is kept (`_keep_host`), because a tree of operations
    not yet carried out is worked out on first use, and two builds may reach
    it at once. The trimesh is the one object every build hands on as
    `metadata["sculpt_host"]`; the window casts rays at it and draws it, and
    changes nothing in it.
    """

    __slots__ = ("partition", "model", "_trimesh", "_lock")

    def __init__(self, partition, model) -> None:
        self.partition = partition      # held, so its `id` in the key stays its own
        self.model = model
        self._trimesh = None
        self._lock = threading.Lock()

    def trimesh(self):
        from guildmodel.core.model import to_trimesh
        with self._lock:
            if self._trimesh is None:
                self._trimesh = to_trimesh(self.model)
            return self._trimesh


_hosts: "OrderedDict[tuple, _KeptHost]" = OrderedDict()
_hosts_lock = threading.Lock()


def _shape_key(shape):
    """A polygon by its coordinates; anything else by itself."""
    wkb = getattr(shape, "wkb", None)
    return wkb if wkb is not None else shape


def _host_key(spec, castle):
    """What the frame without its sculpts is built from, or None when it
    cannot be said (and then nothing is kept).

    The partition is taken by identity: the window holds one object for a
    part from its import to the next, nothing changes one in place, and
    writing out its rings at every build would cost more than it saves. The
    castle parameters go whole but for `sculpts`; some of them shape nothing
    (the stock, the onion skin), and a change to one of those builds the
    frame once more than it need, which is the safe side to err on.
    """
    try:
        bare = castle.model_copy(update={"sculpts": []})
        key = (id(spec["partition"]), bare.model_dump_json(),
               tuple(_shape_key(p) for p in (spec.get("hinge") or ())),
               tuple(_shape_key(p) for p in (spec.get("inlay") or ())))
        hash(key)
        return key
    except Exception:                                             # noqa: BLE001
        return None


def _kept_host(key, partition):
    if key is None:
        return None
    with _hosts_lock:
        kept = _hosts.get(key)
        if kept is None or kept.partition is not partition:
            return None
        _hosts.move_to_end(key)
        return kept


def _keep_host(key, partition, model) -> _KeptHost:
    kept = _KeptHost(partition, model)
    if key is None:
        return kept
    model.num_tri()                     # carried out here, on the thread that built it
    with _hosts_lock:
        _hosts[key] = kept
        _hosts.move_to_end(key)
        while len(_hosts) > HOSTS_KEPT:
            _hosts.popitem(last=False)
    return kept


def forget_hosts() -> None:
    """Drop the kept frames (a new project; the tests)."""
    with _hosts_lock:
        _hosts.clear()


def _build_castle_mesh(spec, progress):
    """The Manifold path: closed by construction, with its creases for edges.

    No tessellation step, because there is nothing to tessellate — the model is
    already triangles, and `to_trimesh` only re-indexes them through the
    library's own merge map.

    The edges are read back off the surface by dihedral angle
    (`core.model.edges`). That was built and backed out once, on a measurement
    saying only 44% of what it drew was a real edge; the surplus turned out to
    be zero-area triangles, whose normal is the zero vector and so reads as a
    right-angle crease against anything. With those gone it draws 98.6% real
    against the B-Rep tessellation's own 98.2%, and finds 100% of what the same
    detector finds there. BUILDPLAN-NEW §8.2 carries the table.
    """
    from guildmodel.core.model import (build_castle_model, feature_edges,
                                       placed_sculpts, to_trimesh)

    # The frame without its sculpts: kept from the last build when nothing
    # that shapes it has changed (`_KeptHost`), so a mesh that only moved is
    # baked into the frame already made.
    castle = spec["castle"]
    key = _host_key(spec, castle)
    kept = _kept_host(key, spec["partition"])
    if kept is None:
        model = build_castle_model(
            spec["partition"], castle, spec["hinge"], progress=progress,
            inlays=spec.get("inlay", ()))
        kept = _keep_host(key, spec["partition"], model)
    model = kept.model
    # The sculpts (M22): the castle's records under their transforms, from
    # the sources the spec carries by sha256 (bytes or loaded). Placed after
    # the frame is in hand, kept or new: the kernel lists a result's
    # triangles by the age of what they came from, and placed first on a new
    # frame and last on a kept one, the same part came out in two orders.
    sculpts = (placed_sculpts(castle.resolved_sculpts(), spec.get("sculpt_sources") or {})
               if getattr(castle, "sculpts", None) else None)
    host = None
    if sculpts:
        # The bake is the build's last step (build.py does the same when
        # handed the sculpts); done here so the surface *without* them rides
        # along as `metadata["sculpt_host"]`: what a snap, a drag or a drop
        # reads the frame off. Read off the baked model, a short drag lands
        # on the sculpt's own old copy (the 2026-11-01 review).
        from guildmodel.core.model.kernel import drop_degenerate
        from guildmodel.core.model.sculpt import bake
        if progress is not None:
            progress("Embossing", 0.92)
        host = kept.trimesh()
        model = drop_degenerate(bake(model, list(sculpts)))
    if progress is not None:
        progress("Edges", 0.97)
    mesh = to_trimesh(model)
    if host is not None:
        mesh.metadata["sculpt_host"] = host
    return mesh, feature_edges(mesh), None


def _build_formed(spec, resolution, kernel, progress):
    """The frame front after forming (M18): the flat build, cut along the
    creases, refined in the band, and warped.

    Every kernel hands over its flat trimesh and `core.forming.tessellate`
    takes it from there: the mesh kernel's output (and a closed raster) goes
    through Manifold to be simplified and coarsely refined, which is the
    exact path and the one the fixtures verify on; a B-Rep tessellation,
    usually open, is subdivided in place (see `form_trimesh`). At the export
    lengths: this is the path the STL takes, and the preview forms the cached
    mesh in the window with the same code at its own lengths.
    """
    from guildmodel.core.forming import FormingMesh, ThermoformMap, weld_for_file
    from guildmodel.core.model import feature_edges

    fmap = ThermoformMap.from_metadata(spec["forming"], bridge=spec["bridge"])
    # The flat build's own fractions run to 1.0; scaled into the first 90 %
    # so the bar does not reach the end and then walk back for the forming,
    # and with a checkpoint between the steps so Cancel is heard during them.
    sub = None if progress is None else (lambda lbl, f: progress(lbl, 0.9 * f))
    flat, _, _ = _build_castle(dict(spec, mode="castle", stage="pockets"),
                               resolution, kernel, sub)
    if progress is not None:
        progress("Forming", 0.92)
    formed = FormingMesh.for_export(flat).formed(fmap)
    if progress is not None:
        progress("Welding", 0.96)
    mesh = weld_for_file(formed)
    if progress is not None:
        progress("Edges", 0.98)
    return mesh, feature_edges(mesh), None


def _build_temple(spec, resolution, progress):
    from guildmodel.core.relief.castle import build_castle_mesh
    from guildmodel.core.relief.flat import (
        build_temple_relief, place_temple_curves, place_temple_on_blank,
        place_temple_polygons, temple_core_guide)

    temple = spec["temple"]
    outline, hinge, eng = place_temple_on_blank(
        spec["outline"], spec["hinge"], spec["engraving"],
        temple.blank_length_mm, stock_side=temple.stock_side,
        snap=temple.snap_to_blank_end,
        origin_from_drawing=temple.origin_from_drawing)
    gfx = place_temple_curves(
        spec.get("graphics", ()), spec["outline"], spec["hinge"],
        temple.blank_length_mm, stock_side=temple.stock_side,
        snap=temple.snap_to_blank_end,
        origin_from_drawing=temple.origin_from_drawing)
    seats = place_temple_polygons(
        spec.get("inlay", ()), spec["outline"], spec["hinge"],
        temple.blank_length_mm, stock_side=temple.stock_side,
        snap=temple.snap_to_blank_end,
        origin_from_drawing=temple.origin_from_drawing)
    relief = build_temple_relief(
        outline, temple, hinge, eng, graphic_curves=gfx, inlay_polys=seats,
        resolution=temple_preview_res(resolution, eng or gfx), progress=progress)
    guide = temple_core_guide(outline, hinge, temple).bounds
    sculpts = getattr(temple, "sculpts", None)
    if sculpts and spec.get("sculpt_sources"):
        # The maker's meshes (2026-11-02): the solid with them baked in, and
        # the surface without them riding along for a snap or a drag, as the
        # front's does (`_build_castle_mesh`).
        from guildmodel.core.relief.flat import emboss_flat_relief
        baked = emboss_flat_relief(relief, temple.resolved_sculpts(),
                                   spec["sculpt_sources"], progress=progress)
        if baked.host is not None:
            baked.mesh.metadata["sculpt_host"] = baked.host
        baked.mesh.metadata["emboss_notes"] = list(baked.notes)
        return baked.mesh, None, guide
    return build_castle_mesh(relief, progress=progress), None, guide


def _build_block(spec, resolution, progress):
    from guildmodel.core.relief.castle import build_castle_mesh
    from guildmodel.core.relief.flat import build_block_relief

    relief = build_block_relief(
        spec["lens"], spec["block"], resolution=resolution, progress=progress)
    return build_castle_mesh(relief, progress=progress), None, None
