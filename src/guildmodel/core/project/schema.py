"""Pydantic schema for .guildmodel project files (JSON under the hood)."""
from __future__ import annotations
import contextvars as _contextvars
import math as _math
from datetime import datetime
from enum import Enum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


# ------------------------------------------------------------------ sane values at the door
#
# A value a cut is made with is corrected when a model is built, not refused:
# a skin of -2 posted a block's profile inside its lens, a feed of -500 passed,
# and a NaN, written back as null, left a file that no longer opened (the 2.0
# bug hunt). A refusal would turn a hand-edited file that opens today away,
# so the value is replaced, by the field's default or, for an optional feed,
# by none, and the file says so on open (`collect_corrections`). The panel
# never sets these out of range; only a file can.

_CORRECTIONS: _contextvars.ContextVar = _contextvars.ContextVar(
    "guildmodel_corrections", default=None)


class collect_corrections:
    """Gather what the models corrected while a file was read::

        with collect_corrections() as notes:
            project = ProjectSchema.model_validate_json(text)
    """

    def __enter__(self) -> list:
        self._token = _CORRECTIONS.set([])
        return _CORRECTIONS.get()

    def __exit__(self, *exc) -> bool:
        _CORRECTIONS.reset(self._token)
        return False


def _sane(model, rules: dict):
    """Correct `model`'s fields by `rules`: ``"gt0"`` positive, ``"ge0"`` not
    negative, ``"fin"`` any finite value, ``"opt"`` positive or None."""
    for name, rule in rules.items():
        v = getattr(model, name)
        if v is None:
            continue
        x = float(v)
        ok = _math.isfinite(x) and (x > 0 if rule in ("gt0", "opt")
                                    else x >= 0 if rule == "ge0" else True)
        if ok:
            continue
        new = (None if rule == "opt"
               else type(model).model_fields[name].get_default(call_default_factory=True))
        setattr(model, name, new)
        notes = _CORRECTIONS.get()
        if notes is not None:
            notes.append(f"{type(model).__name__}.{name} was {v!r}; {new!r} is used")
    return model


class BoxingParams(BaseModel):
    a: float = 50.0
    b: float = 38.0
    dbl: float = 18.0
    ed: float = 54.0
    frame_width: float = 0.0
    frame_height: float = 0.0
    bridge_depth: float = 4.0
    bridge_width: float = 5.0
    endpiece_width: float = 8.0
    temple_length: float = 145.0
    symmetric: bool = True


class ZoneThicknesses(BaseModel):
    """Posterior height of each castle zone (mm from the flat anterior face).

    Keys match Zone.kind from geometry.regions. Towers: endpiece, bridge,
    nosepad. Walls: eyewire_superior, eyewire_inferior — a wall spanning both
    eyes (an aviator's unified brow, side "ou") is still an eyewire and rides
    the same control. Defaults are the Demo Project reference values
    (vendored under tests/fixtures/demo/).
    """
    endpiece_mm: float = 5.5
    bridge_mm: float = 5.3
    nosepad_mm: float = 10.0
    eyewire_superior_mm: float = 4.8
    eyewire_inferior_mm: float = 4.2

    def for_kind(self, kind: str) -> float:
        return getattr(self, f"{kind}_mm")


class FootingFillet(BaseModel):
    """Rolling-ball blend pair for one step edge: exterior = convex round-over
    at the top of the step, interior = concave fillet at its base.

    `first` records which fillet is applied first — it changes the blend
    geometry whenever the radii are larger than the step (the first fillet
    rolls through the step corner, the second lands tangent to it). Verified
    against the Demo Project STL: profiles match the Fusion timeline order to
    < 0.01 mm rms (interior-first on endpiece/bridge edges, exterior-first on
    nosepad edges).
    """
    exterior_mm: float
    interior_mm: float
    first: Literal["interior", "exterior"] = "interior"


class FootingSchedule(BaseModel):
    """Per-edge footing fillets, keyed by ZoneEdge.canonical (OD/OS share).

    Defaults are the Demo Project reference values, including
    the Fusion application order (timeline features 7-16).
    """
    endpiece_superior: FootingFillet = Field(default_factory=lambda: FootingFillet(exterior_mm=32.0, interior_mm=48.0, first="interior"))
    endpiece_inferior: FootingFillet = Field(default_factory=lambda: FootingFillet(exterior_mm=16.0, interior_mm=32.0, first="interior"))
    bridge_superior: FootingFillet = Field(default_factory=lambda: FootingFillet(exterior_mm=24.0, interior_mm=32.0, first="interior"))
    nosepad_superior: FootingFillet = Field(default_factory=lambda: FootingFillet(exterior_mm=6.0, interior_mm=4.0, first="exterior"))
    nosepad_inferior: FootingFillet = Field(default_factory=lambda: FootingFillet(exterior_mm=9.0, interior_mm=10.0, first="exterior"))

    def for_edge(self, canonical: str) -> FootingFillet:
        return getattr(self, canonical)


class StockDefinition(BaseModel):
    """Two-level stock: blank sheet + pad block stacked centrally on top.

    The heightfield analog of the complex Fusion stock model — CAM and
    preview both read it so toolpaths never cut air at the wrong height.
    Defaults match the GuildDraw stock/pad guides and guild_cnc.yaml.
    """

    @model_validator(mode="after")
    def _sane_values(self) -> "StockDefinition":
        return _sane(self, {"blank_length_mm": "gt0", "blank_width_mm": "gt0",
                            "blank_thickness_mm": "gt0",
                            "pad_block_length_mm": "ge0",
                            "pad_block_width_mm": "ge0",
                            "pad_block_thickness_mm": "ge0",
                            "pad_block_dx_mm": "fin", "pad_block_dy_mm": "fin"})

    blank_length_mm: float = 170.0
    blank_width_mm: float = 85.0
    blank_thickness_mm: float = 6.0
    pad_block_length_mm: float = 45.0
    pad_block_width_mm: float = 45.0
    pad_block_thickness_mm: float = 4.0
    # Pad block center offset from the blank center (0,0 = centrally located).
    pad_block_dx_mm: float = 0.0
    pad_block_dy_mm: float = 0.0
    # The blank is pressed to the project's forming before it is cut (M25):
    # the stock is the formed slab, the target the formed model, and the
    # eyewires and the perimeter follow the curve. The pad block does not
    # ride on a pressed sheet. `apertures_first` is the hybrid: the eyewires
    # and the groove are cut flat first, the part is pressed, and the curved
    # blank is nested for the rest.
    preformed: bool = False
    apertures_first: bool = False
    # Whether the raised nosepad pad-block sits on the blank (M11). Off ⇒ a single
    # flat blank whose thickness the user sets directly (mill the model to the blank
    # alone). When off, total_pad_height and the stock-top surface are blank-only.
    use_pad_block: bool = True

    @property
    def total_pad_height_mm(self) -> float:
        pad = self.pad_block_thickness_mm if self.use_pad_block else 0.0
        return self.blank_thickness_mm + pad


class LensGrooveParams(BaseModel):
    """Lens bevel groove — the drageoir V-groove in each eyewire wall (V1).

    The groove seats the lens bevel: its BOTTOM lands exactly on the LENS
    contour (the boxed dimension stays honest), so with the groove enabled the
    visible aperture (the rim lip) is cut smaller by ``depth_mm`` and the
    groove is cut outward from it with a side-cutting grooving tool (fraise
    drageoir). The eyewire channel is widened automatically so the tool's head
    can descend into the open channel and feed radially into the wall.
    ``anterior_offset_mm`` positions the groove APEX above the anterior face
    (Z = 0, the design-frame convention). ``width_mm``/``depth_mm`` describe
    the V (included angle = 2·atan((width/2)/depth), shown read-only in the
    GUI); defaults match the shipped ``groove_drageoir`` form cutter. Off by
    default: the bare-castle gates hold, and many makers groove by hand.
    """
    enabled: bool = False
    anterior_offset_mm: float = 1.5   # apex height above the anterior face
    depth_mm: float = 0.75            # radial cut into the rim (= lip undersize)
    width_mm: float = 2.0             # V opening height at the rim face
    tool: str = "groove_drageoir"     # side-cutting form tool


class PadSplayParams(BaseModel):
    """Posterior chamfer under the bridge — the frame's "pad splay" (M13.1).

    A crest line is drawn as an inward offset of the OUTLINE, centered on the
    outline's bottom-center point and running `run_mm` of arc length along the
    outline per side; the chamfer surface falls from the crest (anchored on the
    local relief) toward the outline edge at the splay angle. Toric mode blends
    three angles — center ("start") / half-run ("middle") / run-end ("end") —
    mirror-symmetric about the centerline. Angles are measured from the anterior
    plane (0° = flat). Off by default: many makers cut theirs by hand.

    The maker's order by hand (2026-10-17): the angle cut first, then the seam
    nearest the anterior, where that cut meets the frame's edge, rounded over
    (`seam_blend_mm`). The crest, the most posterior seam, is left sharp for
    tumbling, so no kernel rounds it.
    """

    @model_validator(mode="after")
    def _sane_values(self) -> "PadSplayParams":
        return _sane(self, {"seam_blend_mm": "ge0"})

    enabled: bool = False
    run_mm: float = 18.0                     # arc distance per side from bottom-center
    crest_deviation_center_mm: float = 6.0   # inward crest offset at bottom-center
    crest_deviation_end_mm: float = 2.0      # at each run end (interpolated along the run)
    toric: bool = False                      # off = angle_center everywhere
    angle_center_deg: float = 30.0
    angle_middle_deg: float = 30.0
    angle_end_deg: float = 30.0
    anterior_clamp_mm: float = 1.5           # cut floor above the anterior face (no knife edge)
    feather_mm: float = 3.0                  # depth feather over the last mm of each run end
    # Round-over radius at the anterior seam, where the angle cut (or its floor
    # at the clamp) meets the frame's edge: the seam the maker rounds by hand
    # after the angle cut. 0 leaves it sharp; at most the clamp, so the round
    # never runs out through the front face. Replaces `crest_blend_mm`, the
    # raster's round-over at the crest, which an older file may still carry
    # and which is ignored on load (2.0).
    seam_blend_mm: float = 1.0
    # Start the cut away from bottom-center, leaving the middle uncut (2026-08-11).
    # A **keyhole** bridge carries its own shape across the centerline and a splay
    # run through it planes that shape off; the maker wants the two halves of the
    # splay and nothing between them. `gap_mm` is the total uncut width, measured
    # as arc length along the outline and split evenly either side of bottom-center,
    # so each side now runs from `gap_mm / 2` out to `run_mm`.
    #
    # Not a separate feature: it is the same crest, the same angles and the same
    # feather, with the middle of the station table taken out. That keeps the two
    # halves guaranteed symmetric and keeps one set of controls to learn — and it
    # is why `feather_mm` applies at the inner ends too, so the cut runs out to
    # nothing at the keyhole instead of stopping in a wall.
    non_contiguous: bool = False
    gap_mm: float = Field(8.0, gt=0)

    def spans(self) -> list[tuple[float, float]]:
        """The signed station intervals the splay covers, in mm from bottom-center.

        One interval `(-run, run)` normally; two, mirror-image, when the cut is
        non-contiguous. Empty when the gap has swallowed the whole run, which is a
        splay the maker has switched off by the back door rather than an error.
        """
        run = float(self.run_mm)
        if not self.non_contiguous:
            return [(-run, run)]
        half = float(self.gap_mm) / 2.0
        if half >= run:
            return []
        return [(-run, -half), (half, run)]


class EyewireBezelParams(BaseModel):
    """Constant-width chamfer band around each lens opening's rim — the "bezeled
    eyewire" (M13.2). Depth below the local surface at the rim is
    width_mm * tan(angle_deg); the anterior clamp floors the cut.

    `face` (M17) picks which side of the frame the band is cut into. The
    posterior band is the historical one and stays the default; `anterior` moves
    it to the front face and `both` cuts a matching band on each side — the
    "instead of or in addition to" the maker asked for. An anterior band is
    modeled and previewed now; machining it needs the flip setup (M9/V2).
    """
    enabled: bool = False
    width_mm: float = 2.5
    angle_deg: float = 30.0
    anterior_clamp_mm: float = 1.5
    face: Literal["posterior", "anterior", "both"] = "posterior"
    # Anterior band geometry, used when `face` is anterior/both. Separate from the
    # posterior numbers because the two sides are different jobs: the posterior
    # bezel seats the lens, the anterior one is cosmetic and usually shallower.
    anterior_width_mm: float = 1.5
    anterior_angle_deg: float = 45.0
    # The anterior cut may never leave the frame thinner than this at any point.
    min_thickness_mm: float = 1.0

    def cuts_posterior(self) -> bool:
        return self.enabled and self.face in ("posterior", "both")

    def cuts_anterior(self) -> bool:
        return self.enabled and self.face in ("anterior", "both")

    def as_edge_features(self) -> list["EdgeFeature"]:
        """The anterior band, expressed as whole-ring `EdgeFeature`s.

        The anterior band *is* a chamfer round a whole ring, so describing it as
        one leaves a single chamfer implementation to trust instead of a copy of
        the same maths per kernel. It lives on the params rather than in any one
        kernel because all three paths need the identical list: the raster
        (`relief.edges.carve_anterior_bezel`), the B-Rep
        (`solid.features.bezel_cutters`) and the mesh
        (`model.features.bezel_cutters`). Two of them had their own copy and the
        third had none, which is how `face="anterior"` came to model on one
        kernel and silently not on the other.

        Empty `zones` is the whole ring — see `relief.edges.spans_whole_ring`,
        which the solid kernels need because of it. `blend_mm=0` because the
        band does not feather out; it closes on itself.

        The posterior band is *not* here. It is a purpose-built loft anchored on
        the surface it seats the lens against, and it is only cut around lens
        apertures — a decorative OUTLINE opening seats no lens.
        """
        if not self.cuts_anterior() or self.anterior_width_mm <= 0:
            return []
        return [
            EdgeFeature(
                id=f"anterior-bezel-{edge}", label="Anterior eyewire bezel",
                face="anterior", edge=edge, profile="chamfer",
                width_mm=self.anterior_width_mm,
                angle_deg=self.anterior_angle_deg,
                min_thickness_mm=self.min_thickness_mm,
                zones=[], blend_mm=0.0, mirror=False,
            )
            for edge in ("lens_od", "lens_os")
        ]


class EdgeFeature(BaseModel):
    """One chamfer or fillet run along part of an edge (BUILDPLAN M17).

    The feature the thick modern frames need: a chamfer on the **anterior brow**,
    over each eyewire, *not* carried across the bridge. That shape is impossible
    to describe with the M13 bezel, which is a constant band all the way round a
    ring — hence a feature with a span, a profile, and a taper.

    **The span is named by zones, not by numbers along the ring.** `zones` lists
    the castle zones the run covers (empty = the whole ring); the run is the part
    of the ring those zones own. That survives re-importing a tweaked drawing —
    an arc-length fraction would silently point somewhere else — it reads as the
    maker already thinks ("over the brow, not the bridge"), and it mirrors by
    swapping `_od` for `_os`. `trim_start_mm` / `trim_end_mm` then nudge each end
    along the ring for the last few millimeters of control, and `blend_mm` tapers
    the cut to nothing at each end so it feathers out instead of stopping dead.

    `width_end_mm` makes the run **variable**: the chamfer widens or narrows
    along its length. Left None it is constant at `width_mm`.
    """
    id: str = ""
    label: str = ""
    enabled: bool = True

    # Which face and which edge ring.
    face: Literal["anterior", "posterior"] = "anterior"
    edge: Literal["outline", "lens_od", "lens_os"] = "outline"

    # The span, in castle-zone vocabulary. Empty `zones` = the whole ring.
    zones: list[str] = Field(default_factory=list)
    trim_start_mm: float = 0.0     # + pulls the start in, - pushes it out
    trim_end_mm: float = 0.0
    blend_mm: float = Field(4.0, ge=0)   # taper to nothing over this run-in

    # Profile.
    profile: Literal["chamfer", "fillet"] = "chamfer"
    width_mm: float = Field(2.0, gt=0)          # chamfer's radial run at the start
    width_end_mm: float | None = Field(None, gt=0)   # None = constant width
    angle_deg: float = Field(45.0, gt=0, lt=90)
    radius_mm: float = Field(2.0, gt=0)         # fillet radius
    depth_limit_mm: float | None = Field(None, gt=0)  # cap the axial cut

    # Never leave the frame thinner than this where the feature cuts.
    min_thickness_mm: float = Field(1.0, ge=0)

    # Emit the x-mirrored twin automatically (OD ↔ OS). The brow chamfer is
    # always a pair, and keeping it one feature means one edit, not two.
    mirror: bool = True

    def width_at(self, t: float) -> float:
        """Chamfer width at normalized station `t` (0 at the run's start)."""
        if self.width_end_mm is None:
            return self.width_mm
        return self.width_mm + (self.width_end_mm - self.width_mm) * min(max(t, 0.0), 1.0)

    def max_width_mm(self) -> float:
        """The widest the feature ever reaches — the search radius the carver needs."""
        if self.profile == "fillet":
            return self.radius_mm
        return max(self.width_mm, self.width_end_mm or self.width_mm)

    def mirrored(self) -> "EdgeFeature":
        """The x-mirrored twin: OD zones become OS (and vice versa), and a lens
        edge swaps sides. A center zone (`bridge`) is its own mirror, so a run
        that legitimately spans the center mirrors onto itself."""
        def swap(name: str) -> str:
            if name.endswith("_od"):
                return name[:-3] + "_os"
            if name.endswith("_os"):
                return name[:-3] + "_od"
            return name
        edge = {"lens_od": "lens_os", "lens_os": "lens_od"}.get(self.edge, self.edge)
        return self.model_copy(update={
            "id": f"{self.id}_mirror" if self.id else "",
            "label": f"{self.label} (mirrored)" if self.label else "",
            "zones": [swap(z) for z in self.zones],
            "edge": edge,
            "mirror": False,          # the twin never mirrors again
        })


#: The slope a sculpt on the back is finished as (M22): steep, so the
#: feature pass under it steps at its floor.
SCULPT_SLOPE_DEG = 75.0


class SculptMount(BaseModel):
    """Where a sculpt's flat back sits on the frame (BUILDPLAN M22 §7.3)."""
    face: Literal["anterior", "posterior", "rim", "pick"] = "posterior"
    # The snap point in the castle frame (x, y[, z]); None is the host's center.
    point: list[float] | None = None
    # The host's outward normal at the point, as the snap read it; a scale or
    # spin edit recomputes the placement from these two without the host.
    normal: list[float] | None = None
    # How far the sculpt is sunk into the host, measured at its leading face:
    # relief out, the back (so the union is one body; the snap sets it to the
    # sag under the back plus the minimum); relief in (`flip`), the crown,
    # which is the depth of the imprint.
    overlap_mm: float = Field(0.05, ge=0)
    flush: bool = False            # coplanar on a flat host (overlap 0)
    conform: bool = False          # warp the back onto a curved host (2.0)
    # The relief turned into the frame, the back up (2026-11-01): a deboss so
    # mounted imprints the relief as a stamp; the default for a deboss.
    flip: bool = False


class SculptFeature(BaseModel):
    """One sculpt — an STL the maker made elsewhere — embossed onto or
    debossed into the frame (BUILDPLAN M22).

    The bytes are not here: they live in the project file as
    ``features/<id>.stl`` and are found again by `source_sha256`. `transform`
    is the whole placement of the source mesh into the castle frame, scale
    and spin included, as sixteen row-major floats: the snap computes it and
    the viewer's widget edits it after. `mirror` derives the x-mirrored twin
    at build time, as `EdgeFeature.mirror` does; the twin is never stored.
    """
    id: str = ""
    label: str = ""
    enabled: bool = True
    source_name: str = ""
    source_sha256: str = ""
    transform: list[float] = Field(default_factory=lambda: [
        1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 1.0])
    mount: SculptMount = Field(default_factory=SculptMount)
    op: Literal["emboss", "deboss"] = "emboss"
    mirror: bool = False
    scale: float = Field(1.0, gt=0)
    spin_deg: float = 0.0          # the turn about the host normal, at the snap
    simplify_tol: float = Field(0.0, ge=0)   # recorded when import simplified it
    triangles: int = 0             # of the loaded source, for the panel
    # Of the loaded source, in its own units, recorded at import so the panel
    # can range *Sink* and show *Size* without the mesh in hand: the relief's
    # height off the back, and the longest side of its box.
    height_mm: float = Field(0.0, ge=0)
    extent_mm: float = Field(0.0, ge=0)

    @property
    def size_mm(self) -> float:
        """The longest side of the placed sculpt's box, mm."""
        return float(self.extent_mm) * float(self.scale)

    @property
    def placed_height_mm(self) -> float:
        """The relief's height as placed, mm."""
        return float(self.height_mm) * float(self.scale)

    def transform_matrix(self):
        """The placement as a 4 x 4 numpy array."""
        import numpy as np
        t = list(self.transform) if len(self.transform) == 16 else [
            1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 1.0]
        return np.asarray(t, dtype=float).reshape(4, 4)

    def with_transform(self, matrix) -> "SculptFeature":
        import numpy as np
        flat = [float(x) for x in np.asarray(matrix, dtype=float).reshape(16)]
        return self.model_copy(update={"transform": flat})


class InlayFeature(BaseModel):
    """One seat for a plaque, a laminate or a plate: a closed INLAY curve from the
    drawing, with what the drawing does not carry (BUILDPLAN §8a, 2026-10-15).

    GuildDraw sends geometry only. One of these exists per INLAY curve, made at
    intake and matched on a re-import by containment order and centroid
    (`geometry.inlays.reconcile`), the way an edge feature is matched by zone:
    a tweaked drawing keeps every seat's depth and face.

    **The containment tree decides what a seat is relative to**, and that is
    derived, never typed. A seat on its own is cut into a face: the anterior by
    default, which is the visible side of a front and the outer side of a
    temple, where a plaque goes. A seat drawn inside another seat is a step
    down from the parent's floor and inherits the parent's face. A seat drawn
    inside a HINGE curve is a step in the hinge pocket's floor: it inherits the
    pocket's plane, tilt and all, and so sits on the hinge's face.

    `mode`: a *step* is cut down from its reference; an *island* is left
    standing inside its parent, the parent pocketed around it, a raised
    monogram on a plaque. An island's own depth then sinks its top below the
    parent's reference, and 0 leaves it at the surrounding surface.

    `depth_mm` is the insert's thickness; `flush_mm` cuts the seat shallower
    (+, the insert proud) or deeper (−, sunk) than that. `tool` and
    `stepdown_mm` empty mean the part's pocket tool and the cut setting.

    `centroid` and `level` are the drawing-side identity the match reads; the
    polygons themselves are derived from the drawing and never stored here.
    """
    id: str = ""
    label: str = ""
    enabled: bool = True
    # Which face the seat is cut into. Derived for a nested seat and for one in a
    # hinge; the maker's choice for a seat on its own.
    face: Literal["anterior", "posterior"] = "anterior"
    depth_mm: float = Field(1.0, ge=0)          # the insert's thickness
    flush_mm: float = 0.0                       # + proud of the surface, − sunk
    mode: Literal["step", "island"] = "step"
    tool: str = ""                              # "" = the part's pocket tool
    stepdown_mm: float | None = Field(None, gt=0)   # None = the cut setting
    # The seat's floor never comes closer than this to the other face.
    min_thickness_mm: float = Field(1.0, ge=0)

    # What the seat is relative to, read off the containment tree at intake:
    # "face", "seat" (its parent seat) or "hinge" (the pocket it sits in).
    relative_to: Literal["face", "seat", "hinge"] = "face"
    level: int = 0                              # containment depth, 0 = on the face
    centroid: tuple[float, float] = (0.0, 0.0)  # of the curve, design frame
    area_mm2: float = 0.0

    def cut_depth_mm(self) -> float:
        """How deep the seat is cut: the insert's thickness less the flush."""
        return max(0.0, float(self.depth_mm) - float(self.flush_mm))

    def posted(self) -> bool:
        """True when the single posterior setup cuts this seat: enabled and on
        the back. An anterior seat is modeled and previewed until M24."""
        return self.enabled and self.face == "posterior"


class BridgeReliefParams(BaseModel):
    """Bridge projection relief (M13.3, reworked 2026-07-02): a CONIC scoop on
    the posterior bridge, running on Y — the base (widest, deepest cut of the
    cone section) opens through the top edge of the frame over the bridge, and
    the sides taper at `taper_angle_deg` per side to a rounded tip down the
    lower bridge. The depth scales with the local width (a true cone imprint
    feathering to nothing at the tip), so the cut flows with the smooth footing.

    **The cross-section is a footing-style U** *(2026-08-11, field report)*. It
    was a tangent cosine bell, which is smooth but has no numbers in it: a maker
    who wanted the trough tighter, or the rim to blend further out into the
    bridge, had nothing to turn. `exterior_radius_mm` and `interior_radius_mm`
    are the same pair `FootingFillet` already uses and mean the same things — a
    convex round-over where the cut leaves the surrounding face, a concave
    fillet where it lands on the floor — with a straight ramp between them.
    `geometry.blends.scoop_drop` builds it and all three kernels call that one
    function.

    Both radii at 0 is a straight V, which is a legitimate thing to ask for. The
    defaults are the pair that most nearly reproduces the cosine bell this
    replaced (23.6 degrees of ramp against its 25.2), so an existing project
    opens looking like itself.
    """
    enabled: bool = False
    width_mm: float = 8.0                    # scoop width at its base (the top edge)
    depth_mm: float = 1.2                    # cut depth at the base centerline
    taper_angle_deg: float = 30.0            # per-side taper of the cone toward the tip
    # Convex round-over at the rim, where the scoop leaves the bridge surface.
    exterior_radius_mm: float = Field(3.0, ge=0)
    # Concave fillet at the trough, where the scoop lands on its floor.
    interior_radius_mm: float = Field(3.0, ge=0)
    anterior_clamp_mm: float = 1.5

    def max_slope_deg(self) -> float:
        """The steepest slope on the scoop — the ramp between the two arcs."""
        from ..geometry.blends import scoop_max_slope_deg
        return scoop_max_slope_deg(self.width_mm, self.depth_mm,
                                   self.exterior_radius_mm,
                                   self.interior_radius_mm)

    def trough_radius_mm(self) -> float:
        """Concave radius at the bottom of the U at its widest station — the
        largest ball that can reach the root, and 0 for a sharp V, which no ball
        can finish. The radii shrink toward the tip along with the section, so
        this is the base figure; the CAM warns against it because that is where
        the maker's tool choice is decided."""
        from ..geometry.blends import scoop_ramp_angle
        _theta, _re, ri = scoop_ramp_angle(
            max(self.width_mm / 2.0, 1e-9), max(self.depth_mm, 1e-9),
            self.exterior_radius_mm, self.interior_radius_mm)
        return float(ri)


class HoldingParams(BaseModel):
    """How a released part is held in the blank until the cut finishes (M16).

    Two strategies, and they are **alternatives, not additions** — the reason the
    tab machinery in `cam/tabs.py` sat unused since it was written:

    * ``skin`` (default, the historical behavior) — the through-cut stops
      ``onion_skin_mm`` above the anterior face and the part is snapped/sanded off
      that wafer by hand. Nothing to program around; the whole part edge is cut at
      full depth.
    * ``tabs`` — the through-cut goes to the anterior face (z = 0, never below: the
      Guild fixture's hold-down screws and blank zone live under the stock) and the
      **last depth pass** rises over `tab_count` uncut bridges. The part is free
      except at the tabs, which are cut off and filed. Choose this when the onion
      skin is fighting you — a thin or brittle blank that cracks when the wafer is
      broken, or a part small enough that the skin distorts it.

    Tabs apply only to the op that **releases the part** (the outside profile).
    Inside through-cuts — eyewires, decorative holes — always keep the onion skin:
    their waste slug is dropping into the fixture either way, and a tabbed slug is
    a loose piece for the cutter to catch rather than a part worth saving.
    """
    strategy: Literal["skin", "tabs"] = "skin"
    tab_count: int = Field(4, ge=0, le=16)
    tab_width_mm: float = Field(3.0, gt=0)
    # Uncut bridge height, measured up from the anterior face. Must stay under the
    # blank thickness or the "tab" is the whole part.
    tab_height_mm: float = Field(1.0, gt=0)

    def tabs_on(self) -> bool:
        return self.strategy == "tabs" and self.tab_count > 0


class CastleParams(BaseModel):
    """The parametric castle (BUILDPLAN §2): towers, walls, footing, stock.

    UI presents these staged Towers -> Walls -> Footing; this schema is the
    API surface and keeps anatomical vocabulary.
    """

    @model_validator(mode="after")
    def _sane_values(self) -> "CastleParams":
        return _sane(self, {"hinge_pocket_depth_mm": "ge0", "onion_skin_mm": "ge0",
                            "hand_finishing_allowance_mm": "ge0"})

    zones: ZoneThicknesses = Field(default_factory=ZoneThicknesses)
    # Per-zone height overrides keyed by Zone.name (not kind), for the zones a
    # drawing produces that the per-kind defaults don't suit — a second bridge
    # bar under a decorative opening, an asymmetric wall. Empty = use `zones`.
    zone_height_overrides: dict[str, float] = Field(default_factory=dict)
    footing: FootingSchedule = Field(default_factory=FootingSchedule)
    hinge_pocket_depth_mm: float = 1.0       # below the endpiece zone height
    # Tilt of the pocket floor (geometry.pocket_floor). The superior edge keeps
    # the depth; + sinks the inferior edge, changing the temple's pantoscopic
    # angle at the hinge. 0 = the flat floor every earlier project has.
    hinge_pocket_angle_deg: float = Field(0.0, ge=-15.0, le=15.0)
    # The depth a seat starts at when its INLAY curve first arrives (§8a): a
    # plaque's common thickness. Each seat then keeps its own `depth_mm`.
    inlay_depth_mm: float = Field(1.0, ge=0)
    stock: StockDefinition = Field(default_factory=StockDefinition)
    # Where the drawing sits on the blank (2026-10-14). The blank is centered on
    # the design origin (relief.castle.stock_top_heightfield), and GuildDraw's
    # stock blank guide is centered on the scene origin, so by default the front
    # is cut exactly where it was drawn: a maker who lays out several drawings
    # against one origin gets the same registration on the blank. Off moves the
    # OUTLINE's bounding-box center onto the origin at intake, for a drawing
    # made somewhere else that was never drawn on its blank.
    origin_from_drawing: bool = True
    onion_skin_mm: float = 0.4               # axial stock left under through-cuts (skin holding)
    hand_finishing_allowance_mm: float = 0.1  # radial leave-behind stock on contour operations
    holding: HoldingParams = Field(default_factory=HoldingParams)   # skin | tabs (M16)
    # Posterior finishing features (M13, all default-off — the M2/M3/M4 gates
    # machine the bare castle; each is a min-carve into the footed surface).
    pad_splay: PadSplayParams = Field(default_factory=PadSplayParams)
    eyewire_bezel: EyewireBezelParams = Field(default_factory=EyewireBezelParams)
    bridge_relief: BridgeReliefParams = Field(default_factory=BridgeReliefParams)
    lens_groove: LensGrooveParams = Field(default_factory=lambda: LensGrooveParams())
    # Partial-span chamfers / fillets on either face (M17). Empty = none, so every
    # existing project models exactly as before.
    edge_features: list[EdgeFeature] = Field(default_factory=list)
    # One per INLAY curve in the drawing (§8a), in containment order, parents
    # first; index-aligned with the polygons the intake derived. Empty for every
    # drawing without the layer, so nothing before 2.0 changes.
    inlays: list[InlayFeature] = Field(default_factory=list)
    # The maker's own meshes on the frame (M22), embossed or debossed; their
    # bytes travel in the project file. Empty for every project before 1.9.
    sculpts: list[SculptFeature] = Field(default_factory=list)

    def resolved_sculpts(self) -> list[SculptFeature]:
        """Every enabled sculpt; the mirror twin is derived where it is baked."""
        return [s for s in self.sculpts if s.enabled]

    def resolved_edge_features(self) -> list[EdgeFeature]:
        """Every enabled edge feature, each followed by its mirrored twin where
        `mirror` is set — the list the carver actually walks."""
        out: list[EdgeFeature] = []
        for f in self.edge_features:
            if not f.enabled:
                continue
            out.append(f)
            if f.mirror:
                out.append(f.mirrored())
        return out

    def cuts_anterior(self) -> bool:
        """True when anything in this castle removes material from the front face
        — the flag the relief build uses to decide whether an anterior surface is
        needed at all (M17). False keeps the historical single-surface fast path."""
        return (self.eyewire_bezel.cuts_anterior()
                or any(f.face == "anterior" for f in self.resolved_edge_features())
                or any(i.enabled and i.face == "anterior" for i in self.inlays))

    def cuts_posterior_features(self) -> bool:
        """True when any posterior finishing feature is on — the condition for
        there being a feature band at all (M13/M17), a sculpt among them (M22)."""
        return (self.pad_splay.enabled or self.eyewire_bezel.cuts_posterior()
                or self.bridge_relief.enabled
                or any(f.face == "posterior"
                       for f in self.resolved_edge_features())
                or any(s.mount.face != "anterior" for s in self.resolved_sculpts()))

    def anterior_feature_slope(self) -> float:
        """The steepest enabled feature on the front, in degrees: what side
        two's Features pass steps for (M24). The bezel's anterior angle, the
        anterior edge features, a sculpt on the front."""
        slope = 0.0
        bezel = self.eyewire_bezel
        if bezel.enabled and bezel.cuts_anterior():
            slope = max(slope, float(getattr(bezel, "anterior_angle_deg", bezel.angle_deg)))
        for f in self.resolved_edge_features():
            if f.face != "anterior":
                continue
            slope = max(slope, 90.0 if f.profile == "fillet" else float(f.angle_deg))
        if any(s.mount.face == "anterior" for s in self.resolved_sculpts()):
            slope = max(slope, SCULPT_SLOPE_DEG)
        if any(i.enabled and i.face == "anterior" for i in self.inlays):
            slope = max(slope, 90.0)
        return slope

    def posterior_feature_slope(self) -> float:
        """The steepest enabled posterior finishing feature, in degrees.

        The CAM turns this into a stepover: on a chamfer the contour rings are
        its level curves, so a flat tool leaves facet ridges of
        `stepover * tan(slope)` between them, and the feature-finish pass picks
        a stepover from a cusp height instead (`cam.castle_ops`).

        Here on the params, in the pattern `EyewireBezelParams.as_edge_features`
        set, because more than one path needs the identical number and a second
        copy of a derivation is how this project has repeatedly ended up with
        two answers. The raster accumulates the same figures as it carves, so it
        drops a feature that turned out to carve nothing; this cannot know that
        and reports the enabled one. The difference is a finer stepover in the
        one case where a feature is on and removes nothing, never a coarser one.
        """
        import math

        slope = 0.0
        splay = self.pad_splay
        if splay.enabled:
            slope = max(slope, splay.angle_center_deg,
                        *((splay.angle_middle_deg, splay.angle_end_deg)
                          if splay.toric else ()))
        if self.eyewire_bezel.cuts_posterior():
            slope = max(slope, self.eyewire_bezel.angle_deg)
        scoop = self.bridge_relief
        if scoop.enabled:
            # The U's straight ramp: both arcs are tangent to it at one end and
            # to a horizontal at the other, so nothing on the scoop is steeper.
            slope = max(slope, scoop.max_slope_deg())
        # A sculpt on the back (M22): its walls can stand at any angle, so the
        # band under it is finished at the finest stepover the feature pass
        # has; the Sculpt Finish op, when on, goes finer still.
        if any(s.mount.face != "anterior" for s in self.resolved_sculpts()):
            slope = max(slope, SCULPT_SLOPE_DEG)
        for f in self.resolved_edge_features():
            if f.face != "posterior":
                continue
            # A round-over's steepest tangent is vertical at the edge; the
            # useful number for a finishing stepover is its 45 degree mid-slope.
            slope = max(slope, 45.0 if f.profile == "fillet" else f.angle_deg)
        return float(slope)


# Canonical posterior op names, in machining order. These are the keys for the
# per-operation tool assignment (BUILDPLAN M6.1) and the labels the post / sim /
# cut-time model already canonicalize on.
#
# The **optional** ops — "Features" (only present when a posterior feature is
# on), "Holes" (only when the drawing has decorative openings) and "Lens Groove"
# (V1) — are deliberately NOT listed. Each of them has a sensible per-op default
# that is another op's tool rather than the global one, and listing them here
# would make every job read as multi-tool even with the feature off. They are
# still first-class where it counts: `tools_in_use` scans pinned `op_tools`
# alongside this tuple, and the GUI offers a selector for each.
POSTERIOR_OPS: tuple[str, ...] = (
    "Component Pockets", "Rough Relief", "Fine Relief", "Eyewires", "Perimeter",
)

# Per-op tool defaults when a job hasn't pinned one (M11): small precise features
# get a fine tool rather than the bulk global tool. Hinge pockets cut with the
# 3.175 mm default leave ~1.6 mm corners instead of ~1 mm. An explicit op_tools
# entry always overrides this; it only changes the otherwise-global fallback.
DEFAULT_OP_TOOLS: dict[str, str] = {"Component Pockets": "flat_2mm",
                                    "Inlays": "flat_2mm",
                                    # chamfers, bezels, splays and round-overs are
                                    # slopes: the flat 3.175 left up to a
                                    # millimeter on them, 14 % of a beveled front
                                    # short; a 2 mm ball cuts them to 0.1 %
                                    # (the 2.0 bug hunt)
                                    "Features": "ball_2mm",
                                    "Emboss Finish": "ball_1mm"}   # fine detail (M22)
#: Ops renamed since a file may have been written, old name to new: Hinge
#: Pockets became Component Pockets with the COMPONENT layer (2.0).
#: `CastleCamParams` reads an old file's per-op settings under the new name.
RENAMED_OPS: dict[str, str] = {"Hinge Pockets": "Component Pockets",
                               # the fine pass over the meshes: Sculpt Finish
                               # until 2026-11-02, when "sculpt" left the screen
                               "Sculpt Finish": "Emboss Finish"}

#: Ops a job does not post unless the maker ticks them: the Emboss Finish
#: pass is for fine detail the feature pass under it does not need (M22).
OFF_BY_DEFAULT_OPS: frozenset[str] = frozenset({"Emboss Finish"})


class ProgramZero(BaseModel):
    """Where the program's G54 work zero lands (BUILDPLAN M6.2, §11c).

    `stock_box` zeroes to a datum on the stock blank box — a corner or center
    in X/Y and the top or bottom face in Z — what a maker touches off on the
    blank; the shifts then move the zero from that datum, in the blank's own
    axes, for a maker who touches off on a stop, a pin or an edge that is not
    the blank's corner, on a blank larger than the stock box, or on the
    spoilboard under a spacer (`shift_z_mm` negative by the spacer's height).
    Applied as a rigid post-time offset only; geometry / CLS / sim stay in the
    design frame, so the M2/M3 envelopes and the cut simulator are unaffected.

    `fixture` is the Worktable's alone (`Worktable.bed_work_offset`: raw bed
    coordinates). On a part it was the identity offset, the same program as
    the default stock-box datum with the lists grayed, and since 2026-11-02 a
    part's `fixture` reads as that datum (`part_program_zero`).

    Design-frame convention (relief.castle.stock_top_heightfield): the blank is
    centered on the world origin and the anterior face is Z = 0, so the blank box
    spans x ∈ [-L/2, L/2], y ∈ [-W/2, W/2], z ∈ [0, blank_thickness].
    """
    mode: Literal["fixture", "stock_box"] = "stock_box"
    x_ref: Literal["left", "center", "right"] = "center"
    y_ref: Literal["bottom", "center", "top"] = "center"
    z_ref: Literal["top", "bottom"] = "bottom"
    # The zero's distance from the datum, mm, along the blank's axes as it
    # lies: +X right, +Y away, +Z up. 0 = the datum itself.
    shift_x_mm: float = Field(0.0, ge=-1000.0, le=1000.0)
    shift_y_mm: float = Field(0.0, ge=-1000.0, le=1000.0)
    shift_z_mm: float = Field(0.0, ge=-1000.0, le=1000.0)

    @property
    def shift(self) -> tuple[float, float, float]:
        return (float(self.shift_x_mm), float(self.shift_y_mm), float(self.shift_z_mm))

    def is_shifted(self) -> bool:
        return any(abs(v) > 1e-9 for v in self.shift)

    def datum_world(self, stock: "StockDefinition") -> tuple[float, float, float]:
        """The zero point in design-frame (world) coordinates: the datum on the
        stock box, plus the shift."""
        hl = stock.blank_length_mm / 2.0
        hw = stock.blank_width_mm / 2.0
        x = {"left": -hl, "center": 0.0, "right": hl}[self.x_ref]
        y = {"bottom": -hw, "center": 0.0, "top": hw}[self.y_ref]
        z = {"bottom": 0.0, "top": stock.blank_thickness_mm}[self.z_ref]
        sx, sy, sz = self.shift
        return (x + sx, y + sy, z + sz)

    def work_offset(self, stock: "StockDefinition") -> tuple[float, float, float]:
        """Rigid offset added to every posted coordinate so the zero maps to 0.
        Fixture mode is the identity (the design frame is unchanged)."""
        if self.mode == "fixture":
            return (0.0, 0.0, 0.0)
        dx, dy, dz = self.datum_world(stock)
        return (-dx + 0.0, -dy + 0.0, -dz + 0.0)   # +0.0 normalizes -0.0

    def corner_words(self) -> str:
        """The X/Y datum in words: "lower-left", "center", "top/left"…; the
        part's label and the bed's (`Worktable.zero_label`) both say it so."""
        return {
            ("left", "bottom"): "lower-left", ("right", "bottom"): "lower-right",
            ("left", "top"): "upper-left", ("right", "top"): "upper-right",
            ("center", "center"): "center",
        }.get((self.x_ref, self.y_ref), f"{self.y_ref}/{self.x_ref}")

    def label(self) -> str:
        """The zero in words, as the log, the setup sheet and the 2D marker say
        it. GuildSend reads "top face" out of it (`job.gmodel.program_zero_at_bed`),
        so the face stays the last words of the datum."""
        if self.mode == "fixture":
            return "Fixture (design frame: blank center, anterior face)"
        text = f"Stock blank {self.corner_words()}, {self.z_ref} face"
        if self.is_shifted():
            sx, sy, sz = self.shift
            text += f", shifted ({sx:+.2f}, {sy:+.2f}, {sz:+.2f}) mm"
        return text


def part_program_zero(raw) -> dict:
    """A part's `program_zero` as it is read: the stock-box datum, with a
    pre-2.0.1 `fixture` — the identity offset, which is the default datum,
    center / center / bottom — read as that datum, so the file posts the same
    program it always did (BUILDPLAN §11c.2). `raw` is the stored dict or a
    `ProgramZero`; a dict comes back, for a before-validator."""
    if isinstance(raw, ProgramZero):
        raw = raw.model_dump()
    if not isinstance(raw, dict):
        return raw
    if raw.get("mode") == "fixture":
        return {"mode": "stock_box", "x_ref": "center", "y_ref": "center",
                "z_ref": "bottom"}
    return {**raw, "mode": "stock_box"}


class ToolFeeds(BaseModel):
    """Feeds and speed a project sets for one tool (2026-09-27). None = inherit.

    The Cut tab's material row gives every tool its feeds; a tool in the library
    may carry its own (an engraving bit's slender tip wants a gentler feed than
    the bulk end mill, and `tools.yaml` says so); this is the project's word on
    top of both — the Cut tab's per-tool rows — resolved field by field by
    `core.cam.feeds.resolve_tool_feeds` and clamped to the machine at post.
    """
    feed_rate_mmpm: float | None = Field(None, gt=0)
    plunge_rate_mmpm: float | None = Field(None, gt=0)
    spindle_rpm: int | None = Field(None, gt=0)

    def is_empty(self) -> bool:
        return not self.model_dump(exclude_none=True)


class Setup(BaseModel):
    """One setup of a component's program (BUILDPLAN M24 §9.2): which face is
    up, which work offset the side runs in, how the blank got there, and
    what to re-probe after the flip. A one-setup job is the posterior in
    G54, as every program before 2.0."""
    side: Literal["posterior", "anterior"] = "posterior"
    wcs: Literal["G54", "G55"] = "G54"
    program: str = "posterior_cut.nc"
    flip: Literal["none", "manual", "rotary"] = "none"
    # The part the setup belongs to: the front turns over about the fixture's
    # vertical line, front face down on the bed; a temple turns over about
    # its own length (2.1), hinge face up.
    part: Literal["front", "temple"] = "front"
    # The coordinate the manual flip reverses: ``x`` for a flip about a line
    # along Y (the front's vertical flip line, the pins above and below the
    # blank), ``y`` for a flip about a line along X (a temple's, the pins at
    # either end of the blank). The flip line is `flip_axis_x_mm` /
    # `mirror_x_mm` for the one and `flip_axis_y_mm` / `mirror_y_mm` for the
    # other; `flip_line_mm` and `mirror_at_mm` read whichever applies.
    mirror: Literal["x", "y"] = "x"
    flip_axis_x_mm: float | None = None      # the fixture's flip line, machine X
    mirror_x_mm: float = 0.0                 # the flip line in the design frame
    flip_axis_y_mm: float | None = None      # the fixture's flip line, machine Y (2.1)
    mirror_y_mm: float = 0.0                 # that line in the design frame
    reprobe: list[str] = Field(default_factory=list)   # "Z", "XY"
    a_deg: float | None = None               # the rotary's angle (M26)
    stock_top_mm: float = 0.0                # the stock top this side cuts from
    notes: list[str] = Field(default_factory=list)

    @property
    def flip_line_mm(self) -> float | None:
        """The fixture's flip line on the mirrored axis, machine coordinates."""
        return self.flip_axis_y_mm if self.mirror == "y" else self.flip_axis_x_mm

    @property
    def mirror_at_mm(self) -> float:
        """The flip line in the design frame, on the mirrored axis."""
        return float(self.mirror_y_mm if self.mirror == "y" else self.mirror_x_mm)


class CastleCamParams(BaseModel):
    """Operation parameters for the five-op posterior program (BUILDPLAN M4.8).

    The knobs that drive cut time and finish, persisted with the project and
    editable from the CAM tab. Defaults are the Demo Project reference values
    (proven on the Guild CNC); the relief stepover (0.9) matches the Fusion
    Scallop's effective coverage. Feed/plunge/spindle overrides are optional —
    when None the active material preset supplies them — and are clamped to the
    active machine profile at post time.
    """

    @model_validator(mode="before")
    @classmethod
    def _renamed_ops(cls, data):
        """An older file's per-op settings under the ops' current names
        (`RENAMED_OPS`): a project or a preference from before 2.0 kept its
        Hinge Pockets tool and its switch. A `fixture` program zero reads as
        the stock-box datum it always posted as (`part_program_zero`)."""
        if isinstance(data, dict):
            for key in ("op_tools", "op_enabled"):
                d = data.get(key)
                if isinstance(d, dict) and any(old in d for old in RENAMED_OPS):
                    data = {**data, key: {RENAMED_OPS.get(k, k): v for k, v in d.items()}}
            if isinstance(data.get("program_zero"), (dict, ProgramZero)):
                data = {**data, "program_zero": part_program_zero(data["program_zero"])}
        return data

    @model_validator(mode="after")
    def _sane_values(self) -> "CastleCamParams":
        return _sane(self, {"rough_axial_stock_mm": "ge0", "feed_rate_mmpm": "opt",
                            "plunge_rate_mmpm": "opt", "spindle_rpm": "opt",
                            "screw_head_diameter_mm": "ge0",
                            "screw_keepout_margin_mm": "ge0"})

    tool_name: str = "flat_3175"          # default / fallback tool for any op
    machine_name: str = "guild_cnc"

    # Per-operation tool override (BUILDPLAN M6.1): op name -> tool name from
    # tools.yaml. Empty = every op uses tool_name (single-tool, M1–M5 behavior).
    # The everyday multi-tool case: a small tool clears the hinge pockets, the
    # bulk tool does relief / eyewires / perimeter.
    op_tools: dict[str, str] = Field(default_factory=dict)

    # Per-operation enable/skip (M16): op name -> False to leave it out of the
    # program. Absent = enabled, so an empty dict is the historical "cut everything"
    # and old projects load unchanged. The everyday use is cutting a job in stages —
    # pocket and engrave today, release the part after the inserts go in — or
    # re-posting one operation after a tool change without re-cutting the rest.
    # Disabling the releasing profile deliberately leaves the part in the blank.
    op_enabled: dict[str, bool] = Field(default_factory=dict)

    # Two-sided machining (M24; the anterior first since 2.0): ``auto`` cuts the
    # anterior first when the front takes material off it or seats something
    # there; ``on`` always; ``off`` never. The anterior is cut front face up
    # and only as much as its features need; then the blank is flipped and the
    # posterior is cut as a one-sided job cuts it, through-cuts and onion skin
    # and all (the maker, 2026-10-17). `two_sided_output` writes the two
    # setups as two programs, or as one with a pause for the flip. The probe
    # block emits a G38.2 touch-off for Z after the flip when the machine has a
    # probe; XY re-registration is the pins' job. The plate lies on the stock
    # top, and its thickness is taken off where it touched: 0 is a probe that
    # touches the stock itself. `through_cuts_side`, which moved the
    # through-cuts to the side cut last, is gone: the posterior makes them,
    # and an older file's value is dropped on load.
    two_sided: Literal["auto", "off", "on"] = "auto"
    two_sided_output: Literal["two_files", "one_file"] = "two_files"
    probe_block: bool = False
    probe_plate_mm: float = Field(default=0.0, ge=0.0, le=50.0)
    reprobe_xy: bool = False

    # Program zero / G54 work datum (BUILDPLAN M6.2). Default = stock-box
    # center/center, bottom (anterior) face — i.e. the blank center, which is the
    # design-frame origin (a zero offset); pick a corner + top face to touch off
    # there instead.
    program_zero: ProgramZero = Field(default_factory=ProgramZero)

    def tool_for_op(self, op_name: str) -> str:
        """The tool assigned to `op_name`: an explicit op_tools entry, else a per-op
        fine-tool default (M11), else the global tool."""
        return (self.op_tools.get(op_name)
                or DEFAULT_OP_TOOLS.get(op_name)
                or self.tool_name)

    def tools_in_use(self) -> list[str]:
        """Distinct tool names across the program's ops, in machining order.

        The canonical five, **plus every op the maker has explicitly pinned**.
        The optional ops — "Features", "Holes", "Lens Groove" — are deliberately
        not in `POSTERIOR_OPS` (see the note there), and scanning only that tuple
        meant a pinned tool on one of them was invisible to `is_multi_tool`,
        which is what decides whether the post emits tool-change blocks and
        per-tool feeds at all. A ball pinned to "Features" would then have been
        run at the end mill's feeds with no change block: the lens groove's
        `or relief.groove is not None` at each call site is a workaround for the
        same gap, and this closes it for every optional op at once.

        An op pinned to the tool it would have used anyway does not count — the
        comparison is on resolved names, not on whether an entry exists.
        """
        seen: list[str] = []
        for op in (*POSTERIOR_OPS, *self.op_tools):
            name = self.tool_for_op(op)
            if name not in seen:
                seen.append(name)
        return seen

    def is_multi_tool(self) -> bool:
        return len(self.tools_in_use()) > 1

    def is_op_enabled(self, op_name: str) -> bool:
        """Whether `op_name` should be emitted (M16). Unknown/absent = enabled,
        but for the ops in `OFF_BY_DEFAULT_OPS`, which the maker switches on."""
        return bool(self.op_enabled.get(op_name, op_name not in OFF_BY_DEFAULT_OPS))

    def enabled_ops(self, ops: list) -> list:
        """`ops` minus the operations the maker has switched off."""
        return [op for op in ops if self.is_op_enabled(op.name)]

    # strategy / geometry. The step / stepover fields drive `while`-loops that only
    # advance by their value, so 0 or negative would spin forever — reject them at
    # load with a clear error (the generators also floor them defensively). `gt=0`
    # is deliberately NOT on rough_axial_stock_mm (0 = leave no extra roughing stock).
    pocket_stepover_mm: float = Field(1.2, gt=0)
    # Line spacing of the finishing pass a *tilted* hinge pocket floor gets
    # (cam.castle_ops.tilted_floor_finish); a flat floor has no such pass. The
    # ridge it leaves is spacing x tan(angle): 0.02 mm at 5 degrees.
    pocket_finish_stepover_mm: float = Field(0.25, gt=0)
    # 1.0 mm = 31% of the 3.175 flat (v1.6, was 0.9 "matches Fusion Scallop
    # coverage"). A flat tool leaves zero scallop on the flat terraces at any
    # stepover under its diameter; sloped surfaces are the feature band's job at
    # its own cusp-derived step. Against the shipped 0.9 this is 35 s off Corner
    # Optical's 11.9-minute cycle at identical cut-sim coverage (6.14% uncut
    # either way, zero gouge) and equivalent worst-case Z amplitude across the
    # whole fixture corpus (0.943 -> 0.967 mm, every op `ok`).
    #
    # **1.2 was tried first and rejected on evidence**: it saves a further 16 s
    # and makes the `gabriel` fixture post a WARNING — Fine Relief worst
    # amplitude 1.118 mm, over the guard's own 1.0 threshold, in a *finishing*
    # pass. Corner Optical's rough pass went to 0.946 with it, a 5% margin.
    #
    # Do NOT tune this by searching for a minimum. Worst amplitude against
    # stepover is chaotic, the same trap `FEATURE_STEP_MIN_MM` documents:
    # gabriel runs 0.364 / 0.967 / 1.118 at 0.9 / 1.0 / 1.2 while aviator runs
    # 0.943 / 0.961 / 0.852. 1.0 is defensible only because it DOMINATES the
    # incumbent 0.9 — faster, same coverage, same worst case across the corpus —
    # not because it is optimal. Coverage also has a hard cliff at 1.4 (ring
    # spacing outruns the rim band; 34% uncut), so re-run the sim AND
    # `test_every_shipped_fixture_posts_a_clean_program` for any change here.
    relief_stepover_mm: float = Field(1.0, gt=0)
    rough_axial_stock_mm: float = 2.0
    # Requested through-cut depth per pass, clamped down per material+machine by
    # `max_doc`. M12.4 set this to 4.0 ("cut as deep as the material allows") on the
    # strength of an unvalidated acetate DOC ceiling; the field verdict is that a
    # full-depth pass is far too much bite. 1.5 is the conservative baseline — a 4 mm
    # temple blank cuts in three passes rather than one — and the maker raises it per
    # job from the Cut tab, which now shows the resulting pass count.
    contour_stepdown_mm: float = Field(1.5, gt=0)
    # Axial depth per pocket level (hinge recesses). The outer ring ramps in at
    # `ramp_step_mm` per lap; the floor cascade that follows used to clear the whole
    # remaining depth in ONE full-depth pass, so a deep pocket buried the cutter. Now
    # the pocket is cut in levels this deep, each with its own cascade.
    pocket_stepdown_mm: float = Field(1.0, gt=0)
    ramp_step_mm: float = Field(0.6, gt=0)  # pocket ramp descent per lap
    contour_ramp_angle_deg: float = 8.0    # through-cut lead-in ramp (partial lap)
    # How a through-cut pass enters the material (M16). `ramp` is the historical
    # partial-lap ramped lead-in — no slot-plunge, at the cost of the lead-in
    # distance every pass. `plunge` drops straight to depth at the pass start and
    # cuts one clean lap: shorter and perfectly serviceable for a small tool in
    # acetate, and the only option that makes sense with a slow plunge rate and a
    # center-cutting endmill. NOTE this is not a duplicate of a zero ramp angle —
    # `_emit_ramped_loop` treats a non-positive angle as "ramp the WHOLE lap", so
    # before this field there was no way to ask for a straight entry at all.
    contour_lead_in: Literal["ramp", "plunge"] = "ramp"
    # Milling direction for the through-cut contours (M16). `climb` (default, the
    # M12.5 behavior) runs the cutter so the chip thins to zero — the cleaner wall
    # on acetate, and what the Fusion reference program does. `conventional`
    # reverses every ring: the choice for a machine with backlash it cannot take
    # out, where climb milling pulls the cutter into the work.
    cut_direction: Literal["climb", "conventional"] = "climb"
    skim_epsilon_mm: float = 0.05          # "nothing to cut" threshold for roughing
    # Contour-relief linking (M11): bridge a contour ring's masked gaps up to this
    # width by riding the cutter over the thin cap instead of retract+plunging across
    # it — turns a ring shattered into tiny stub paths ("drill holes" over caps/bands)
    # into one long sweep, like a Fusion contour. A run still shorter than
    # `relief_min_run_mm` after linking is dropped (negligible material, hand-finished).
    relief_link_gap_mm: float = 4.0
    # How far ABOVE its two cut ends the tool may be carried when it rides the
    # drop-cutter surface between them (M-Z2, M-Z3). Two places do that: the gap
    # linking above, and the M12.2 stitch that joins adjacent paths into one sweep.
    # Both were written for "a thin cap" and neither asked how tall it was — wrong
    # wherever the ground between two cut points is masked *precisely because it
    # stands at stock height*, which is what the rim band does next to uncut stock.
    # Corner Optical's frame climbed 5.8 mm out of the eyewire terrace that way.
    # 0.5 mm still rides a thin cap; over it, the link or the stitch is refused and
    # the paths keep their own entries — a retract and a plunge, removing exactly the
    # same material, which is what the cut mask intended in the first place.
    relief_link_max_rise_mm: float = Field(0.5, ge=0)
    relief_min_run_mm: float = 1.0
    simplify_tol_mm: float = 0.01
    arc_tolerance_mm: float = 0.01         # 0 disables arc fitting (linearized G1)

    # output / feeds (None -> use the material preset)
    feed_rate_mmpm: float | None = None
    plunge_rate_mmpm: float | None = None
    spindle_rpm: int | None = None
    # Per-tool feeds this project sets (2026-09-27): tool name -> ToolFeeds. The
    # Cut tab shows one row per tool the active component uses and writes here
    # when a row departs from the tool's library feeds or the material's. Empty
    # = every tool inherits, which is what every earlier project has.
    tool_feeds: dict[str, ToolFeeds] = Field(default_factory=dict)
    safe_z_clearance_mm: float = Field(5.0, gt=0)   # rapid clearance above the tallest obstacle
    # Height of the work-holding screws / clamps above the table (z = 0). Single-part
    # rapids retract above the TALLER of the stock and this, so travels clear the
    # hold-downs even when only one part is cut (M8 prep). 0 = flush work-holding.
    hold_down_height_mm: float = 0.0
    # Collision-aware pass linking (M8): between cutting passes, retract only to
    # `link_clearance_mm` above the stock instead of the full safe Z — except where
    # the hop would pass near a work-holding screw (the standard Guild fixture: one
    # at each stock-blank corner + one at each lens center, `screw_head_diameter_mm`
    # across), which keeps the full safe-Z retract. Cuts the many full retracts of
    # the small relief/rough passes. Set False to always retract to safe Z.
    link_retracts: bool = True
    link_clearance_mm: float = Field(1.5, gt=0)     # low-retract height above the stock top
    screw_head_diameter_mm: float = 7.0
    screw_keepout_margin_mm: float = 2.0   # extra clearance the tool edge keeps off a head

    def safe_z_for(self, stock_top_mm: float) -> float:
        """Rapid retract height above the table: clears the taller of the stock top
        and the work-holding screws/clamps, plus the clearance margin. The program
        zero offset re-references this to the touch-off datum at post time."""
        return max(float(stock_top_mm), self.hold_down_height_mm) + self.safe_z_clearance_mm


class TipBendParams(BaseModel):
    """A temple's tip bend, as GuildDraw stores it under ``tip_bend`` on each
    temple tab (2.3, research section 5): the length to bend from the hinge
    end of the OUTLINE to the ear point (0 = auto, the drawn length less
    37 mm), the downward angle of the drop (0 = straight, a library temple)
    and the bend's radius at the core, which keeps its length.

    Never machined: a temple is cut flat and bent at the bench. The draft
    view and the blueprint draw it bent. A value out of range is held to the
    field's bounds, as GuildDraw's reader holds it.
    """
    model_config = ConfigDict(allow_inf_nan=False)

    length_to_bend_mm: float = 0.0
    drop_angle_deg: float = 50.0
    bend_radius_mm: float = 15.0
    # The inward bend seen from above (GuildModel's own, 2.3; ISO 8624's
    # inward angle of drop, which the temple tab cannot draw): the temple's
    # core turns toward the head by this much between `inward_start_mm` from
    # the hinge end (0 = auto, 40 % of the length to bend) and the ear point,
    # and the drop keeps that heading. 0 leaves the temple straight in plan.
    # The trade bends 10-20 degrees.
    inward_angle_deg: float = 15.0
    inward_start_mm: float = 0.0

    @model_validator(mode="after")
    def _held(self) -> "TipBendParams":
        self.length_to_bend_mm = min(max(float(self.length_to_bend_mm), 0.0), 300.0)
        self.drop_angle_deg = min(max(float(self.drop_angle_deg), 0.0), 90.0)
        self.bend_radius_mm = min(max(float(self.bend_radius_mm), 0.5), 100.0)
        self.inward_angle_deg = min(max(float(self.inward_angle_deg), 0.0), 45.0)
        self.inward_start_mm = min(max(float(self.inward_start_mm), 0.0), 300.0)
        return self

    @property
    def is_straight(self) -> bool:
        return self.drop_angle_deg <= 0.0


class TempleParams(BaseModel):
    """A temple component: a flat outline cut plus engraving (BUILDPLAN M6.3).

    Unlike the frame front there is no castle relief — a temple is a flat blank
    that gets shallow ENGRAVING grooves on its top face and an OUTLINE through-cut
    (onion skin, like the perimeter). The engraving uses a small tool and the
    profile a larger one, so the program carries one tool change (M6.1). The blank
    box (assumed centerd on the design origin, like the frame blank) feeds the
    program-zero offset and the safe-Z; defaults match the `temple_right` fixture
    zone (170 × 30 × 4 mm).
    """

    @model_validator(mode="after")
    def _sane_values(self) -> "TempleParams":
        return _sane(self, {"blank_length_mm": "gt0", "blank_width_mm": "gt0",
                            "blank_thickness_mm": "gt0",
                            "hinge_pocket_depth_mm": "ge0",
                            "engrave_depth_mm": "ge0", "onion_skin_mm": "ge0",
                            "hand_finishing_allowance_mm": "ge0"})

    blank_length_mm: float = 170.0
    blank_width_mm: float = 30.0
    blank_thickness_mm: float = 4.0
    hinge_pocket_depth_mm: float = 1.0     # HINGE pocket floor below the top face
    # Tilt of the pocket floor (geometry.pocket_floor). The anterior (hinge-end)
    # edge keeps the depth; + sinks the posterior edge, offsetting splay built
    # into the hinge. 0 = the flat floor every earlier project has.
    hinge_pocket_angle_deg: float = Field(0.0, ge=-15.0, le=15.0)
    # The depth a seat starts at when its INLAY curve first arrives (§8a).
    inlay_depth_mm: float = Field(1.0, ge=0)
    # One per INLAY curve on this temple, in containment order (§8a). The
    # anterior face here is the temple's OUTER side, the one without the hinge.
    inlays: list[InlayFeature] = Field(default_factory=list)
    engrave_depth_mm: float = 0.3          # groove depth below the top face
    # Axial depth per engraving pass. A groove deeper than this is cut in several
    # passes instead of one plunge to full depth — a 1.5 mm channel with a slender
    # V-bit or 1 mm endmill snaps the tool otherwise. The 0.3 mm default groove is
    # one pass either way, so shallow engraving is unchanged.
    engrave_stepdown_mm: float = Field(0.5, gt=0)
    engrave_tool: str = "engrave_vbit"     # small tool for the ENGRAVING passes
    hinge_tool: str = "flat_2mm"           # endmill that clears the HINGE pockets
    # M11 #7: engrave a single fixed-depth line down each stroke's CENTER (medial
    # axis of the closed glyph outlines) instead of tracing the outlines — one pass
    # per stroke, no double-cut ridge. Off = trace the raw ENGRAVING outlines.
    engrave_centerline: bool = True
    profile_tool: str = "flat_3175"        # outline through-cut tool
    # The maker's own meshes, embossed or debossed (2026-11-02; the front's
    # since M22). A deboss is cut: on the hinge face by the temple program's
    # Embossing op, on the outer face by the anterior setup of a two-sided
    # job. An emboss stands above the blank's face and is modeled only.
    sculpts: list[SculptFeature] = Field(default_factory=list)
    emboss_tool: str = "ball_1mm"          # the Embossing op's ball nose
    onion_skin_mm: float = 0.4             # axial stock left under the profile
    hand_finishing_allowance_mm: float = 0.1
    holding: HoldingParams = Field(default_factory=HoldingParams)   # skin | tabs (M16)
    fixture_zone: str = "temple_right"     # fixture blank zone (clearance check)

    # Snap the temple to one end of the blank so the injected metal core (a wire
    # set into the blank along its length) runs through the whole temple — the
    # HINGE/butt end registers to a short edge of the 170 mm blank (BUILDPLAN M7).
    # ON by default (workflow decision 2026-07-09): blanks are slid into the fixture
    # with their core ends against one stop, so the cut is always plotted from the
    # snapped position — the 2D view back-projects the blank/datum/toolpath so it
    # still matches the drawing. OFF leaves the part at its DESIGN alignment (legacy;
    # the program-zero datum then assumes the drawing is centerd on the blank).
    snap_to_blank_end: bool = True
    # Which short end of the blank the HINGE/butt end registers to (M11). Cores are
    # sometimes shot from the left of the stock instead of the right; flipping the
    # side rotates the temple 180° in-plane (hinge pocket stays up) so it butts the
    # chosen end with the body running inward.
    stock_side: Literal["right", "left"] = "right"
    # Where the temple sits ACROSS the blank when snapped (2026-10-14). The core
    # runs down the blank's center line, and a maker draws the temple with the
    # core on the drawing's zero line: GuildDraw's stock blank guide is centered
    # on the origin, and the import keeps the origin. So by default the drawing's
    # y = 0 lands on the blank's center line and an asymmetric temple (a dropped
    # tip, more material above the core than below) sits exactly where it was
    # drawn. Off centers the temple's bounding box across the blank, which is
    # what every project did before and puts the core through the middle of
    # the tip-to-shaft span rather than along the shaft. The snap along the
    # blank (`snap_to_blank_end`, `stock_side`) is unaffected either way.
    origin_from_drawing: bool = True
    # The injected core is a 3D *visual reference* only (not machined): a bar this
    # wide and long, laid down the blank's center line from the hinge end.
    core_guide_width_mm: float = Field(2.0, gt=0)
    core_guide_length_mm: float = Field(135.0, gt=0)
    # The tip bend (2.3): read from the drawing's `tip_bend` block, edited in
    # the draft view; never machined. A file from before carries none and
    # opens with the library's straight temple (a 50 degree drop by default,
    # which the draft view draws only when the view is on).
    tip_bend: TipBendParams = Field(default_factory=TipBendParams)

    def stock(self) -> "StockDefinition":
        """A single-level StockDefinition for the blank (no pad block) — used for
        the program-zero datum and the safe-Z height."""
        return StockDefinition(
            blank_length_mm=self.blank_length_mm,
            blank_width_mm=self.blank_width_mm,
            blank_thickness_mm=self.blank_thickness_mm,
            pad_block_length_mm=0.0, pad_block_width_mm=0.0,
            pad_block_thickness_mm=0.0,
        )

    def resolved_sculpts(self) -> list[SculptFeature]:
        """Every enabled mesh, never mirrored: a temple has no center line to
        mirror about (its other side is the other temple, which the link
        copies), and a twin at x -> -x landed at the other end of the same
        temple (the 2.1 bug hunt)."""
        return [s.model_copy(update={"mirror": False}) if s.mirror else s
                for s in self.sculpts if s.enabled]


class BaseCurveBlockParams(BaseModel):
    """An auto-generated base-curve holding block (BUILDPLAN M6.4).

    Cut from an acetal blank straight off the frame DXF: the **lens exterior shape**
    is profile-cut free from the blank and three M4 mounting holes bolt it to a jig.
    The block is the lens shape — it sits on the base-curve press and holds the
    eyewire so the frame doesn't distort while thermoforming. There is no other cut:
    just the holes and the lens-shape release (confirmed with the user 2026-06-19).

    Defaults confirmed with the user 2026-06-16: **in-line** holes at **10 mm**
    pitch, **M4 clearance (≈4.5 mm)** — a bolt passes through the block into a
    tapped jig below. Arrangement and drill Ø stay parameters.
    """

    @model_validator(mode="after")
    def _sane_values(self) -> "BaseCurveBlockParams":
        return _sane(self, {"blank_length_mm": "gt0", "blank_width_mm": "gt0",
                            "blank_thickness_mm": "gt0", "onion_skin_mm": "ge0",
                            "hand_finishing_allowance_mm": "ge0"})

    blank_length_mm: float = 70.0
    blank_width_mm: float = 70.0
    blank_thickness_mm: float = 4.7625     # 3/16"
    material: str = "acetal"

    # lens-shape through-cut (the lens exterior, profile-cut free like a frame outline)
    profile_tool: str = "flat_3175"
    onion_skin_mm: float = 0.4
    hand_finishing_allowance_mm: float = 0.1
    holding: HoldingParams = Field(default_factory=HoldingParams)   # skin | tabs (M16)

    # mounting holes
    hole_count: int = 3
    hole_spacing_mm: float = 10.0          # pitch between adjacent holes
    hole_diameter_mm: float = 4.5          # M4 clearance (tapped ≈ 3.3)
    hole_arrangement: Literal["inline", "triangle"] = "inline"
    drill_tool: str = "drill_m4_clear"
    peck_depth_mm: float = 1.5             # per-peck plunge (GRBL has no G83)
    drill_breakthrough_mm: float = 1.0     # drill this far past the bottom face

    fixture_zone: str = "bc_template_right"

    def stock(self) -> "StockDefinition":
        return StockDefinition(
            blank_length_mm=self.blank_length_mm,
            blank_width_mm=self.blank_width_mm,
            blank_thickness_mm=self.blank_thickness_mm,
            pad_block_length_mm=0.0, pad_block_width_mm=0.0,
            pad_block_thickness_mm=0.0,
        )

    def hole_centers(self) -> list[tuple[float, float]]:
        """Mounting-hole centers in the block frame (centerd on the origin)."""
        n = self.hole_count
        s = self.hole_spacing_mm
        if self.hole_arrangement == "triangle" and n == 3:
            # equilateral triangle, side = spacing, centroid at the origin
            h = s * (3 ** 0.5) / 2.0
            cy = h / 3.0
            return [(-s / 2.0, -cy), (s / 2.0, -cy), (0.0, h - cy)]
        # in-line, centerd: pitch = spacing along x
        x0 = -(n - 1) * s / 2.0
        return [(x0 + i * s, 0.0) for i in range(n)]


class RotaryAxis(BaseModel):
    """A fourth axis on the machine (BUILDPLAN M26 §11.2): what it is called,
    what it turns about, which way, where its centerline lies in the design
    frame, and how fast it goes. The sign convention has flipped in a shipped
    firmware, so `direction_sign` is a field to verify at the bench, never a
    constant."""
    letter: Literal["A", "B", "C"] = "A"
    about: Literal["X", "Y"] = "X"
    direction_sign: Literal[1, -1] = 1
    # The centerline in the design frame: a blank centered on it flips about
    # y = center_y_mm and z = center_z_mm, so the anterior setup is the
    # posterior's with Y and Z negated about them (§11.1). The fixture carries
    # the bed coordinates.
    center_y_mm: float = 0.0
    center_z_mm: float = 3.0
    max_rate_degpm: float = 3600.0
    accel_degps2: float = 200.0
    travel_deg: float = 0.0                 # 0 = unlimited rotation
    steps_per_deg: float = 0.0
    is_rotary_flag: bool = True
    homing: Literal["switch", "hard_stop", "none"] = "none"
    index_repeatability_deg: float = 0.1


class MachineProfile(BaseModel):
    """A GRBL-family machine's capabilities (BUILDPLAN M4.8 task 3).

    The post validates against and adapts to this: feeds, plunge, spindle and
    depth-of-cut are clamped to the machine's limits; arcs are linearized for
    controllers without reliable G2/G3; the work envelope bounds soft-limit
    checks; and the motion dynamics drive the cut-time estimate. Shipped as
    user-editable YAML under config/machines/; the default is the Guild CNC.
    """
    name: str = "guild_cnc"
    display_name: str = "Guild CNC"

    # work envelope (mm), origin lower-left, Z+ above stock: the Guild CNC's,
    # a Genmitsu 3030-PROVer Ultra (guild_cnc.yaml)
    work_area_x_mm: float = 300.0
    work_area_y_mm: float = 300.0
    work_area_z_mm: float = 80.0

    # feed / speed limits
    max_feed_mmpm: float = 2000.0
    max_plunge_mmpm: float = 1000.0
    max_spindle_rpm: float = 24000.0
    min_spindle_rpm: float = 0.0

    # depth of cut
    max_doc_mm: float = 2.5

    # motion dynamics (GRBL $110/$111, $120/$121, $11) — feed the cut-time model
    rapid_rate_mmpm: float = 3000.0
    max_accel_mmps2: float = 500.0
    junction_deviation_mm: float = 0.01

    # output dialect
    supports_arcs: bool = True             # G2/G3; linearize when False
    units: Literal["mm", "inch"] = "mm"
    enforce_soft_limits: bool = True

    # tool-change policy (BUILDPLAN M6.1): "m6" = automatic ATC (M6 Tn),
    # "m0" = manual change behind an M0 pause with an operator prompt. The
    # Guild CNC has no ATC, so manual is the default.
    tool_change_mode: Literal["m6", "m0"] = "m0"
    tool_change_seconds: float = 20.0      # nominal dwell per change, cut-time model
    # Seconds the spindle takes to reach speed. GRBL 1.1 does not wait for it,
    # and the first move after M3 reached the stock half a second later (the
    # 2.0 bug hunt). Each M3 that starts the spindle is followed by G4 P this
    # long; 0 writes none, as every program before 2.0. Set it at the bench.
    spindle_spinup_s: float = Field(default=0.0, ge=0.0, le=60.0)

    # The controller and its axes (M26), additive and off by default: GRBL
    # 1.1 is three-axis; a fourth axis needs grblHAL, FluidNC or grbl-Mega-5X.
    # It also picks the post's dialect (2.3.1, `post.make_post`): "uccnc"
    # writes UCCNC's words (STEPCRAFT); every other writes GRBL's.
    controller: Literal["grbl11", "grblhal", "fluidnc", "grbl_mega_5x", "smoothie",
                        "uccnc", "other"] = "grbl11"
    axes: str = "XYZ"
    rotary: RotaryAxis | None = None
    rotary_feed_mode: Literal["g93", "deg_per_min", "linear_dominant"] = "g93"
    supports_g93: bool = True
    # Spindle nose to table at Z max, mm: what a rotary's swing must fit under.
    spindle_nose_to_table_mm: float | None = None
    # The longest a tool hangs below the spindle nose, mm: the swing has to
    # clear the tool's tip at Z max, not the nose.
    max_tool_stickout_mm: float = 30.0

    @property
    def has_rotary(self) -> bool:
        return self.rotary is not None and self.rotary.letter in self.axes.upper()

    def max_swing_radius_mm(self, center_height_mm: float) -> float | None:
        """The largest swing a blank may have on a rotary whose centerline
        stands `center_height_mm` over the table: the nose-to-table height
        less that and less the longest tool's stick-out, or None when the
        height is not measured (§11.4 step 0)."""
        if self.spindle_nose_to_table_mm is None:
            return None
        return (float(self.spindle_nose_to_table_mm) - float(center_height_mm)
                - float(self.max_tool_stickout_mm))
    notes: str = ""


class ComponentPlacement(BaseModel):
    """One component placed on the worktable bed (BUILDPLAN M6.5).

    `kind` selects the program (frame front / temple / base-curve block); the
    part is generated in its own design frame, then translated by (x_mm, y_mm)
    (and optionally rotated) onto the bed — by default the center of its
    `fixture_zone`. Positions are in machine/bed coordinates.
    """
    kind: Literal["frame_front", "temple", "base_curve_block"]
    label: str = ""
    fixture_zone: str = "front"
    x_mm: float = 0.0
    y_mm: float = 0.0
    rotation_deg: float = 0.0


class BedLayout(BaseModel):
    """A multi-part worktable layout cut in one program (BUILDPLAN M6.5).

    Read for compatibility and no longer written (M20): the nest a project
    keeps is `WorktableNest`.
    """
    fixture: str = "guild_cnc"
    placements: list[ComponentPlacement] = Field(default_factory=list)


class WorktablePlacement(BaseModel):
    """Where one component sits on the worktable (BUILDPLAN M20).

    The placement is the affine ``p ↦ R(rotation_deg)·p + (dx, dy)`` from the
    part's design frame to the bed, the same map `cam.layout.BedPlacement`
    carries with its ops; here without the ops, so it can be saved, reopened
    and moved about with no program in hand. `zone_id` is the zone it was
    placed on; a zone that no longer exists leaves the part unplaced.
    `program_key` is the key the last Generate posted this placement under
    (`cam.placement.program_key`), "" when it never was; a key that no longer
    matches is what the Worktable panel shows as *stale*.
    """
    component_id: str
    zone_id: str
    dx: float = 0.0
    dy: float = 0.0
    rotation_deg: float = 0.0
    program_key: str = ""


class WorktableNest(BaseModel):
    """The project's placements on its worktable (BUILDPLAN M20), one per
    component at most, beside the bed itself (`ProjectSchema.worktable`).
    `program_key` is the key of the whole bed program as last generated, so a
    reopened project knows whether its stored ``worktable.nc`` is current."""
    placements: list[WorktablePlacement] = Field(default_factory=list)
    program_key: str = ""

    def get(self, component_id: str) -> WorktablePlacement | None:
        for pl in self.placements:
            if pl.component_id == component_id:
                return pl
        return None

    def put(self, placement: WorktablePlacement) -> WorktablePlacement:
        """Add or replace the placement for its component."""
        for i, pl in enumerate(self.placements):
            if pl.component_id == placement.component_id:
                self.placements[i] = placement
                return placement
        self.placements.append(placement)
        return placement

    def remove(self, component_id: str) -> bool:
        before = len(self.placements)
        self.placements = [pl for pl in self.placements if pl.component_id != component_id]
        return len(self.placements) != before

    def on_zone(self, zone_id: str) -> WorktablePlacement | None:
        for pl in self.placements:
            if pl.zone_id == zone_id:
                return pl
        return None


class MachineRef(BaseModel):
    name: str = "guild_cnc"
    preset_file: str = "machines/guild_cnc.yaml"


#: The optical convention: a lens base curve in diopters is 530 mm over the
#: radius. Here rather than in `core.forming` because the schema is imported
#: by the CAM, and the CAM must not be able to reach the forming code even
#: through a lazy import in a method it calls.
DIOPTER_MM = 530.0


def radius_for(base_curve: float, rule_mm: float = DIOPTER_MM) -> float:
    """The radius the optical convention gives a base curve, 0 for flat.

    `rule_mm` is the constant over D: (tooling index - 1) x 1000, 530 at the
    historical 1.53 (Preferences > Forming since 2.3, as in GuildDraw)."""
    if not (base_curve and base_curve > 0):
        return 0.0
    rule = float(rule_mm) if rule_mm and rule_mm > 0 else DIOPTER_MM
    return rule / base_curve


def rule_for_index(tooling_index: float) -> float:
    """The constant over D a tooling index names: 530 at 1.53."""
    return round((float(tooling_index) - 1.0) * 1000.0, 6)


#: The tooling index GuildDraw and GuildModel default to, and the bounds the
#: Preferences field holds it to (1.4 to 2.0: 400 / D to 1000 / D).
TOOLING_INDEX_DEFAULT = 1.53
TOOLING_INDEX_RANGE = (1.4, 2.0)


class PressDieParams(BaseModel):
    """The press dies cut to a project's forming (BUILDPLAN M23 §8).

    The dies come from the forming map and the silhouette, never from the
    featured model (the maker, 2026-10-15): the posterior die follows the
    eyewire terrace with a cutaway under any taller zone, the nosepads
    first; the anterior die is the plain negative, set back by the silicone
    mat rolled over the dome and by the clearance. The closed gap is the
    terrace height plus `mat_thickness_mm` plus `clearance_mm`, and the dies
    close flange to flange.
    """
    mode: Literal["post_cut", "pre_cut"] = "post_cut"
    clearance_mm: float = Field(0.08, ge=0)          # hot acetate grows about this much
    mat_thickness_mm: float = Field(3.0, ge=0)       # the silicone mat over the dome
    over_bend: float = Field(1.0, gt=0.9, le=1.0)    # radius multiplier; no source quantifies it
    face_form_in_die: bool = True
    bridge_in_die: bool = False                      # the projection as a ridge and a valley (pre-cut)
    cutaways: bool = True                            # pockets under the zones taller than the terrace
    cutaway_clearance_mm: float = Field(1.0, ge=0)
    relief_depth_mm: float = Field(1.0, ge=0)        # post-cut: inside each eyewire
    relief_rim_mm: float = Field(8.0, ge=0)          # the rim band left supported
    trim_mm: float = Field(6.0, ge=0)                # post-cut: the face past the silhouette
    margin_mm: float = Field(10.0, ge=0)             # pre-cut: the face past the blank
    flange_mm: float = Field(12.0, ge=4)             # the flange's width
    flange_thickness_mm: float = Field(12.0, ge=4)
    draft_deg: float = Field(2.0, ge=0, le=15)
    dowel_mm: float = Field(6.0, gt=0)
    dowel_fit_mm: float = Field(0.1, ge=0)           # the anterior's clearance on the dowel
    vent_mm: float = Field(1.0, gt=0)
    mounting_pattern: bool = False                   # the base-curve block's three M4 holes
    punch_radius_mm: float = Field(0.0, ge=0)        # 0 = the forming view's die radius
    v_angle_deg: float = Field(0.0, ge=0, lt=180)    # 0 = the forming view's crease angle
    export_with_all: bool = False                    # the dies ride with Export All STL


class FormingMetadata(BaseModel):
    """How the frame front is formed after cutting (BUILDPLAN M18).

    Never machined: forming is after cutting, so nothing here reaches the CAM
    or the readiness dot. It drives the Forming view and the formed STL.

    Two fields come from GuildDraw's *Construction guides* through the `.gdraw`
    intake and are carried losslessly (BUILDPLAN M7.2): `apical_radius_mm` is
    the **Apical radius** (2-24 mm), the crest of the bridge in the frontal
    plane that GuildDraw draws as an arc over the nose — it is **not** the base
    curve, whatever an older comment here said — and `bridge_angle_deg` is the
    **Frontal angle**. The forming values are the maker's, from the press, and
    live in the `.gmodel`; GuildDraw does not carry them.

    `base_curve` is the maker's number — the lens base curve in diopters, in
    the quarter steps a frame is ordered in — and `base_radius_mm` is the
    radius the model bends to: a press row's own die radius when the values
    name one, else the optical convention's 530 / D. `with_base_curve` keeps
    the two in step; 0 is flat. `face_form_wrap_deg` holds 180 minus the face
    form the press states, so a flat front is 0 here and 180 on the panel.

    The bridge is projected between two creases (the V plate's edges): a gap
    apart at the bridge's top edge, converging toward the nose at the V's
    angle, centered a chosen offset from the frame's axis for a bridge that is
    not drawn centered. A gap of 0 means the drawing's own bridge width. The
    die's convex face has its own radius, `die_radius_mm`, 0 meaning the
    largest die that still reaches the projection through the gap; and the
    fold at each crease is sharp unless `crease_blend_mm` rounds it.
    """
    # A file may carry the `NaN` and `Infinity` tokens; neither the forward-only
    # rule nor `is_flat` can see them, so they are refused at the door.
    model_config = ConfigDict(allow_inf_nan=False)

    base_curve: float = 0.0          # lens base curve, diopters; 0 = flat
    pantoscopic_tilt_deg: float = 0.0
    face_form_wrap_deg: float = 0.0  # 180 − face form; 0 = flat
    apical_radius_mm: float = 0.0    # GuildDraw's Apical radius: the bridge crest, not the base curve
    bridge_angle_deg: float = 0.0    # GuildDraw's Frontal angle
    # M18 — the maker's forming. All default to flat, so every earlier .gmodel
    # opens exactly as it did.
    base_radius_mm: float = 0.0      # the radius bent to: a press row's die, else 530 / base_curve
    bridge_projection_mm: float = 0.0  # forward set of the bridge, mm, away from the face; never negative
    crease_gap_mm: float = 0.0       # distance between the creases at the bridge's top edge; 0 = the drawing's
    crease_angle_deg: float = 45.0   # the V's included angle; 0 = parallel creases
    bridge_offset_mm: float = 0.0    # the V's center line off the frame's axis, mm
    die_radius_mm: float = 0.0       # the die's convex face; 0 = the arc through both creases
    crease_blend_mm: float = 0.0     # fillet at each crease; 0 = a sharp fold
    formed_groove: bool = True       # the formed export carries the lens bevel groove
    press_preset: str = ""           # the press row these values came from; "" = custom
    # The press dies (M23); every default makes the dies the maker described,
    # and a file from before opens with them.
    dies: PressDieParams = Field(default_factory=PressDieParams)
    # The length-keeping surface's depth as a fraction of the sheet's
    # thickness behind the anterior face (research section 2.6; 2.3): 0 is
    # the anterior face, the map's own assumption, 0.5 mid-thickness. Read
    # from the drawing's `thermoform` block and from Preferences > Forming,
    # which wins; applied around the map, never inside it, so the two apps'
    # maps stay identical (GuildDraw's parity test).
    neutral_fraction: float = 0.0

    @model_validator(mode="after")
    def _forward_only(self) -> "FormingMetadata":
        """The die only presses forward: a negative projection, which no panel
        can set, is read as none. The neutral surface lies within the sheet."""
        if self.bridge_projection_mm < 0.0:
            self.bridge_projection_mm = 0.0
        self.neutral_fraction = min(max(float(self.neutral_fraction), 0.0), 1.0)
        return self

    @property
    def face_form_deg(self) -> float:
        """The included angle between the eyewire planes, as the press states it."""
        return 180.0 - self.face_form_wrap_deg

    @property
    def is_flat(self) -> bool:
        """No curve, no wrap, no projection: the formed part is the flat part."""
        return (self.base_radius_mm <= 0.0 and self.face_form_wrap_deg == 0.0
                and self.bridge_projection_mm == 0.0)

    def with_base_curve(self, base_curve: float, face_form_deg: float, *,
                        radius_mm: float | None = None,
                        **update) -> "FormingMetadata":
        """A copy with the base curve and face form set together — the way the
        press pairs them — and the radius in step: `radius_mm` when a press
        row supplies its die's, else the optical convention's 530 / D.

        Validated, not `model_copy`'d: a copy skips the validators, and the
        forward-only rule and the field bounds have to hold for a value that
        arrives here as much as for one read from a file."""
        d = max(0.0, float(base_curve))
        r = float(radius_mm) if radius_mm and d > 0 else radius_for(d)
        return type(self).model_validate({
            **self.model_dump(),
            "base_curve": d, "base_radius_mm": max(0.0, r),
            "face_form_wrap_deg": 180.0 - float(face_form_deg), **update})

    def pressed(self) -> "FormingMetadata":
        """The forming a blank pressed before it is cut takes (M25): the face
        form and the bridge projection only when the dies carry them
        (`PressDieParams.face_form_in_die`, `.bridge_in_die`), as `die_map`
        cuts them. The pre-formed CAM modeled the slab with both whatever the
        dies did, and with the shipped dies, which leave the projection to the
        bench, it cut the bridge and the perimeter against a slab 3 mm off
        the one in the nest (the 2.0 bug hunt). The radius is the target's:
        the over-bend is the die's allowance for the spring back."""
        update = {}
        if not self.dies.bridge_in_die:
            update["bridge_projection_mm"] = 0.0
        if not self.dies.face_form_in_die:
            update["face_form_wrap_deg"] = 0.0
        return self.model_copy(update=update) if update else self


# ── The draft view and the blueprint (2.3; research section 6) ──────────────

class HingeKind(str, Enum):
    """How the hinge mounts in the acetate: the maker marks the pair."""
    RIVET = "rivet"          # a plate riveted into the pocket
    HEAT_SET = "heat_set"    # a cleat (insert) hinge, heat-set into the pocket
    SPRING = "spring"        # a spring (flex) hinge with its box on the temple


HINGE_KIND_LABELS: dict[HingeKind, str] = {
    HingeKind.RIVET: "Rivet",
    HingeKind.HEAT_SET: "Heat-set cleat",
    HingeKind.SPRING: "Spring",
}

#: ISO 11381 frame screw threads and the catalog's length step, mm.
SCREW_THREADS = ("M1.2", "M1.4", "M1.6")
SCREW_LENGTH_STEP_MM = 0.5
BARREL_COUNTS = (3, 5, 7)


class DraftHinge(BaseModel):
    """The hinge the draft view fills in from the drawn pocket (research
    section 6.4): what the pocket cannot say. Reference only; nothing here is
    machined. The pocket gives the plate's size and the width along the axis;
    these give the kind, the barrels, the screw, where the barrel axis sits
    and how far the hinge opens."""
    model_config = ConfigDict(allow_inf_nan=False)

    kind: HingeKind = HingeKind.RIVET
    barrels: int = 5                       # knuckles across both halves: 3, 5 or 7
    screw_thread: str = "M1.4"             # ISO 11381
    screw_head_mm: float = 2.0
    screw_length_mm: float = 0.0           # 0 = the width along the axis + 0.5, snapped
    barrel_diameter_mm: float = 3.0
    # Where the barrel axis sits: `axis_offset_mm` behind the endpiece's back
    # face and beyond the temple's hinge face, `axis_setback_mm` beyond the
    # endpiece's end face and the temple's butt (the library entry's datum).
    # Both 0: the axis at the endpiece's back corner, the temple's butt face
    # through it, which is the butt joint an acetate frame closes on; the
    # butt is then cut by exactly the panto and the splay.
    axis_offset_mm: float = 0.0
    axis_setback_mm: float = 0.0
    # How far the temple's outer face sits inside the frame's edge (the
    # endpiece's end face): 0 flush with it, as an acetate temple is hung;
    # positive tucks the temple toward the center, negative stands it out.
    temple_inset_mm: float = 0.0
    slant_deg: float = 0.0                 # 0, or 6 on a slanted insert hinge
    open_deg: float = 90.0                 # the stop; 180 is a flush (wrap) hinge
    rivet_count: int = 2                   # rivet hinges
    rivet_diameter_mm: float = 1.6
    spring_box_length_mm: float = 10.5     # spring hinges: the box on the temple
    spring_box_depth_mm: float = 2.2

    @model_validator(mode="after")
    def _held(self) -> "DraftHinge":
        self.barrels = int(self.barrels) if int(self.barrels) in BARREL_COUNTS else 5
        if self.screw_thread not in SCREW_THREADS:
            self.screw_thread = "M1.4"
        self.screw_head_mm = min(max(float(self.screw_head_mm), 0.5), 5.0)
        self.screw_length_mm = min(max(float(self.screw_length_mm), 0.0), 20.0)
        self.barrel_diameter_mm = min(max(float(self.barrel_diameter_mm), 1.0), 8.0)
        self.axis_offset_mm = min(max(float(self.axis_offset_mm), -5.0), 10.0)
        self.axis_setback_mm = min(max(float(self.axis_setback_mm), -5.0), 10.0)
        self.temple_inset_mm = min(max(float(self.temple_inset_mm), -5.0), 15.0)
        self.slant_deg = min(max(float(self.slant_deg), -15.0), 15.0)
        self.open_deg = min(max(float(self.open_deg), 80.0), 180.0)
        self.rivet_count = min(max(int(self.rivet_count), 1), 4)
        self.rivet_diameter_mm = min(max(float(self.rivet_diameter_mm), 0.5), 4.0)
        self.spring_box_length_mm = min(max(float(self.spring_box_length_mm), 4.0), 30.0)
        self.spring_box_depth_mm = min(max(float(self.spring_box_depth_mm), 0.5), 6.0)
        return self

    @property
    def label(self) -> str:
        return HINGE_KIND_LABELS[HingeKind(self.kind)]


class ToleranceRow(BaseModel):
    """One row of the blueprint's tolerance table: what, how much, whose."""
    name: str
    value: str
    source: Literal["ISO", "customer", "internal"] = "ISO"


def default_tolerances() -> list[ToleranceRow]:
    """ISO 12870's rows and the factory QC rows the research gathered
    (section 6.5); every one is editable in the blueprint dialog."""
    return [
        ToleranceRow(name="Lens size A", value="±0.5 mm", source="ISO"),
        ToleranceRow(name="Distance between lenses", value="±0.5 mm", source="ISO"),
        ToleranceRow(name="Temple length", value="±2.0 mm", source="ISO"),
        ToleranceRow(name="Front curve", value="±1°", source="internal"),
        ToleranceRow(name="Pantoscopic angle", value="±1°", source="internal"),
        ToleranceRow(name="Temple open position", value="±2 mm", source="internal"),
        ToleranceRow(name="Tip curve", value="±2°", source="internal"),
        ToleranceRow(name="Closed temples crossing", value="±1°", source="internal"),
    ]


#: The paper sizes the blueprint offers, portrait (width, height) in mm.
PAPER_SIZES: dict[str, tuple[str, float, float]] = {
    "letter":      ("US Letter (8.5 × 11 in)",    215.9, 279.4),
    "legal":       ("US Legal (8.5 × 14 in)",     215.9, 355.6),
    "tabloid":     ("Tabloid (11 × 17 in)",       279.4, 431.8),
    "a4":          ("A4",                         210.0, 297.0),
    "a3":          ("A3",                         297.0, 420.0),
}
#: The drawing scales the auto choice picks from, largest first: ISO 5455's
#: with 1:1.25, 1:1.5 and 1:2.5 between, as eyewear sheets use them to fit a
#: page.
STANDARD_SCALES = (2.0, 1.0, 0.8, 2.0 / 3.0, 0.5, 0.4, 0.2)

#: The blueprint's color presets, (line, paper) as hex: the drawing office's
#: black on white, the true blueprint (white lines on Prussian blue, the
#: cyanotype), and blue lines on white.
BLUEPRINT_COLOR_PRESETS: dict[str, tuple[str, str, str]] = {
    "black":     ("Black on white",            "#000000", "#ffffff"),
    "blueprint": ("Blueprint (white on blue)", "#ffffff", "#163a7a"),
    "blue":      ("Blue on white",             "#1f3f8f", "#ffffff"),
}


def hex_color(value, default: str) -> str:
    """A color as #rrggbb, lower case; `default` for anything else."""
    text = str(value or "").strip().lower()
    if len(text) == 4 and text[0] == "#" and all(c in "0123456789abcdef" for c in text[1:]):
        text = "#" + "".join(c * 2 for c in text[1:])
    if len(text) == 7 and text[0] == "#" and all(c in "0123456789abcdef" for c in text[1:]):
        return text
    return default


def lettering_colors(line: str, paper: str) -> tuple[str, str, str]:
    """The lettering a preset (or a project written before the lettering had
    its own colors) starts from: (text, labels, warnings). The text is the
    line color; the labels are the line color faded 40 % toward the paper;
    a warning is amber on a dark paper and red on a light one."""
    ink = [int(line[i:i + 2], 16) for i in (1, 3, 5)]
    back = [int(paper[i:i + 2], 16) for i in (1, 3, 5)]
    label = "#" + "".join(f"{int(0.6 * a + 0.4 * b):02x}" for a, b in zip(ink, back))
    dark = (max(back) + min(back)) / 510.0 < 0.5      # HSL lightness
    return line, label, "#ffb74d" if dark else "#a03020"


class BlueprintSettings(BaseModel):
    """How the blueprint is laid out: the paper, the projection, the views
    and the title block's cells. The shop's defaults live in Preferences >
    Blueprint; a project keeps its own copy, seeded from them."""
    model_config = ConfigDict(allow_inf_nan=False)

    paper: str = "letter"
    # Portrait: the three views stack down the page, as eyewear drawings do,
    # the plan's temples running up or down it and the side view's temple
    # across; auto takes whichever orientation gives the larger scale.
    orientation: Literal["auto", "portrait", "landscape"] = "portrait"
    # Where the plan and the side view sit: third angle puts the plan above
    # the front view with the temples running up, and the side view below;
    # first angle the side view above and the plan below, temples down.
    projection: Literal["first", "third"] = "third"
    view_front: bool = True
    view_top: bool = True
    view_side: bool = True
    view_hinge: bool = True        # the hinge detail, reference only
    view_notes: bool = True        # the notes, the tolerance table, the checks
    view_folded: bool = False      # the folded temples dashed in the front view
    sheet_template: bool = True    # sheet 2: the 1:1 alignment template
    # On sheet 2, dotted: the frame before forming, the front flat and the
    # temples straight at the splay forming takes back; the guide for temple
    # marriage. Nothing is drawn for a flat frame.
    template_preform: bool = True
    scale: float = 0.0             # 0 = auto, else the drawing scale (0.5 = 1:2)
    border: bool = True
    line_weight_mm: float = 0.35
    # The lettering: a font family the machine has ("" = Helvetica, or the
    # nearest sans the machine offers), and the average glyph advance of
    # that family as a fraction of its em, measured by the window from the
    # font itself so the sheet's layout (the dimension breaks, the notes
    # column) sizes its texts right. Not a control.
    font_family: str = ""
    text_width_em: float = 0.52
    # Where a dimension's value sits: in a break in the dimension line
    # (ASME Y14.5's unidirectional practice, the value centered in the
    # interrupted line) or above the line (ISO 129's).
    dim_text: Literal["inline", "above"] = "inline"
    # The ink and the paper, #rrggbb: black on white, or a true blueprint
    # (`BLUEPRINT_COLOR_PRESETS`). The DXF carries neither.
    line_color: str = "#000000"
    paper_color: str = "#ffffff"
    # The lettering's own colors: the text (the dimensions, the title block's
    # entries, the notes), the labels (the view titles, the title block's
    # captions, the sheet's captions) and a warning (a check that failed).
    # Empty in a file written before 2.3.2: `_held` fills them from the two
    # colors above, so such a file draws as it did (`lettering_colors`).
    text_color: str = ""
    label_color: str = ""
    warning_color: str = ""
    # Paint no background: only the lines and the text reach the page, for
    # colored paper or a printer with white toner. `paper_color` stays.
    paper_transparent: bool = False
    # ISO 7200's cells
    owner: str = ""                # the legal owner (the shop)
    author: str = ""               # the creator
    design_name: str = ""          # "" = the project's job name
    id_number: str = ""
    revision: str = "A"
    document_type: str = "Assembly drawing, after forming"
    approver: str = ""
    issue_date: str = ""           # "" = the day the blueprint is written
    material: str = ""             # "" = the project's material and sheet
    finish: str = ""
    notes: str = ""
    tolerances: list[ToleranceRow] = Field(default_factory=default_tolerances)

    @model_validator(mode="after")
    def _held(self) -> "BlueprintSettings":
        if self.paper not in PAPER_SIZES:
            self.paper = "letter"
        self.scale = min(max(float(self.scale), 0.0), 10.0)
        self.line_weight_mm = min(max(float(self.line_weight_mm), 0.1), 1.0)
        self.font_family = str(self.font_family or "").strip()
        self.text_width_em = min(max(float(self.text_width_em), 0.3), 0.9)
        self.line_color = hex_color(self.line_color, "#000000")
        self.paper_color = hex_color(self.paper_color, "#ffffff")
        text, label, warning = lettering_colors(self.line_color, self.paper_color)
        self.text_color = hex_color(self.text_color, text)
        self.label_color = hex_color(self.label_color, label)
        self.warning_color = hex_color(self.warning_color, warning)
        return self

    @property
    def color_preset(self) -> str:
        """The preset the colors match, else "custom"; the transparent
        paper is a separate switch."""
        for key, (_label, line, paper) in BLUEPRINT_COLOR_PRESETS.items():
            if (line, paper) == (self.line_color, self.paper_color) and lettering_colors(
                    line, paper) == (self.text_color, self.label_color, self.warning_color):
                return key
        return "custom"

    def page_size_mm(self) -> tuple[float, float]:
        """(width, height) portrait, mm."""
        _label, w, h = PAPER_SIZES[self.paper]
        return w, h


class DraftParams(BaseModel):
    """The draft view's own settings (2.3): the intended splay, the hinge
    and the blueprint. The angle of side's target is the front's
    `FormingMetadata.pantoscopic_tilt_deg`, as the research proposed."""
    model_config = ConfigDict(allow_inf_nan=False)

    splay_deg: float = 0.0                 # the intended splay per side, from the front plane's normal
    side_tolerance_deg: float = 1.0        # the check: angle of side, left against right
    # Marriage (2.3.2): the endpieces shown trimmed to the temples as hung,
    # the hand step after forming and assembly (`core.draft.marriage`). It
    # is the finished frame's look in the draft view and on the blueprint;
    # no program cuts it. `marriage_limit_mm` is how proud a point may stand
    # and still be brought flush: a file's worth.
    marriage: bool = False
    marriage_limit_mm: float = 3.0
    hinge: DraftHinge = Field(default_factory=DraftHinge)
    blueprint: BlueprintSettings = Field(default_factory=BlueprintSettings)

    @model_validator(mode="before")
    @classmethod
    def _splay_was_let_back(cls, data):
        """The splay was `let_back_deg` for a day (2026-11-04); a file saved
        then reads."""
        if isinstance(data, dict) and "let_back_deg" in data and "splay_deg" not in data:
            data = {**data, "splay_deg": data["let_back_deg"]}
            data.pop("let_back_deg", None)
        return data

    @model_validator(mode="after")
    def _held(self) -> "DraftParams":
        self.splay_deg = min(max(float(self.splay_deg), -20.0), 30.0)
        self.side_tolerance_deg = min(max(float(self.side_tolerance_deg), 0.1), 5.0)
        self.marriage_limit_mm = min(max(float(self.marriage_limit_mm), 0.5), 8.0)
        return self


class MaterialRef(BaseModel):
    name: str = "acetate"
    preset_file: str = "materials.yaml"


class ToolRef(BaseModel):
    name: str
    preset_file: str = "tools.yaml"


class FixtureRef(BaseModel):
    name: str = "guild_cnc"
    preset_file: str = "fixtures/guild_cnc.yaml"


class CAMSettings(BaseModel):
    two_file_output: bool = True      # False = single file with M0 pause
    relief_stepover_mm: float = 0.4
    relief_stepdown_mm: float = 0.5
    profile_stepdown_mm: float = 1.5
    tab_count: int = 4
    tab_width_mm: float = 3.0
    tab_height_mm: float = 1.0
    material: MaterialRef = Field(default_factory=MaterialRef)
    tool_relief: ToolRef = Field(default_factory=lambda: ToolRef(name="ball_2mm"))
    tool_profile: ToolRef = Field(default_factory=lambda: ToolRef(name="flat_3mm"))
    fixture: FixtureRef = Field(default_factory=FixtureRef)


class ComponentKind(str, Enum):
    """The role-typed parts of a complete eyewear model (BUILDPLAN M7.1).

    One shared enum used by the project model (this file), the worktable bed
    roles (M7.4) and the role-matched nesting (M7.5). A canonical project carries
    one of each; a custom-bed run may carry several of a kind.
    """
    FRAME_FRONT = "frame_front"
    TEMPLE_RIGHT = "temple_right"
    TEMPLE_LEFT = "temple_left"
    BASE_CURVE_RIGHT = "base_curve_right"
    BASE_CURVE_LEFT = "base_curve_left"


# Kind → presentation label (the component tab / bed-zone title, M7.3/M7.4).
_COMPONENT_LABELS: dict[ComponentKind, str] = {
    ComponentKind.FRAME_FRONT: "Frame Front",
    ComponentKind.TEMPLE_RIGHT: "Temple R",
    ComponentKind.TEMPLE_LEFT: "Temple L",
    ComponentKind.BASE_CURVE_RIGHT: "Base Curve R",
    ComponentKind.BASE_CURVE_LEFT: "Base Curve L",
}

# Kind → default fixture/bed zone name (config/fixtures/guild_cnc.yaml; M7.4/M7.5).
_COMPONENT_FIXTURE_ZONES: dict[ComponentKind, str] = {
    ComponentKind.FRAME_FRONT: "front",
    ComponentKind.TEMPLE_RIGHT: "temple_right",
    ComponentKind.TEMPLE_LEFT: "temple_left",
    ComponentKind.BASE_CURVE_RIGHT: "bc_template_right",
    ComponentKind.BASE_CURVE_LEFT: "bc_template_left",
}

# Kind → the ProjectSchema/Component param field that drives its CAM.
_COMPONENT_PARAM_FIELD: dict[ComponentKind, str] = {
    ComponentKind.FRAME_FRONT: "castle",
    ComponentKind.TEMPLE_RIGHT: "temple",
    ComponentKind.TEMPLE_LEFT: "temple",
    ComponentKind.BASE_CURVE_RIGHT: "base_curve_block",
    ComponentKind.BASE_CURVE_LEFT: "base_curve_block",
}


def component_label(kind: ComponentKind) -> str:
    """The human label for a kind (the component tab / bed-zone title)."""
    return _COMPONENT_LABELS[ComponentKind(kind)]


def component_fixture_zone(kind: ComponentKind) -> str:
    """The default fixture/bed zone a kind nests onto (the bed *role*, M7.5)."""
    return _COMPONENT_FIXTURE_ZONES[ComponentKind(kind)]


def component_param_field(kind: ComponentKind) -> str:
    """Which of castle / temple / base_curve_block drives this kind's CAM."""
    return _COMPONENT_PARAM_FIELD[ComponentKind(kind)]


def lens_side(kind: ComponentKind) -> Literal["right", "left"] | None:
    """For a base-curve template, which lens it is built from; else None."""
    return {
        ComponentKind.BASE_CURVE_RIGHT: "right",
        ComponentKind.BASE_CURVE_LEFT: "left",
    }.get(ComponentKind(kind))


# ── Worktable (the interactive bed, BUILDPLAN M7.4) ──────────────────────────

class BedRole(str, Enum):
    """The role a tagged worktable zone plays (BUILDPLAN M7.4).

    The five placement roles match `ComponentKind` value-for-value, so
    `BedRole(kind.value)` maps a built component to the zone that holds it.
    `KEEP_OUT` marks a hold-down the cutter must avoid (a screw is a circle, but
    any enclosed region qualifies); `UNASSIGNED` is a freshly polygonized region
    the maker has not tagged yet.
    """
    UNASSIGNED = "unassigned"
    FRAME_FRONT = "frame_front"
    TEMPLE_RIGHT = "temple_right"
    TEMPLE_LEFT = "temple_left"
    BASE_CURVE_RIGHT = "base_curve_right"
    BASE_CURVE_LEFT = "base_curve_left"
    KEEP_OUT = "keep_out"


_BED_ROLE_LABELS: dict[BedRole, str] = {
    BedRole.UNASSIGNED: "Untagged",
    BedRole.FRAME_FRONT: "Frame Front",
    BedRole.TEMPLE_RIGHT: "Temple Right",
    BedRole.TEMPLE_LEFT: "Temple Left",
    BedRole.BASE_CURVE_RIGHT: "Base Curve R",
    BedRole.BASE_CURVE_LEFT: "Base Curve L",
    BedRole.KEEP_OUT: "Keep-out",
}

# Default fixture/bed zone key per role — the inverse of _COMPONENT_FIXTURE_ZONES,
# used to load the YAML fixture into a Worktable and back (M7.4).
_FIXTURE_ZONE_BY_ROLE: dict[BedRole, str] = {
    BedRole.FRAME_FRONT: "front",
    BedRole.TEMPLE_RIGHT: "temple_right",
    BedRole.TEMPLE_LEFT: "temple_left",
    BedRole.BASE_CURVE_RIGHT: "bc_template_right",
    BedRole.BASE_CURVE_LEFT: "bc_template_left",
}
_ROLE_BY_FIXTURE_ZONE: dict[str, BedRole] = {
    v: k for k, v in _FIXTURE_ZONE_BY_ROLE.items()
}


def bed_role_label(role: BedRole) -> str:
    """The human label for a bed role (the tag-menu / zone title)."""
    return _BED_ROLE_LABELS[BedRole(role)]


def role_for_kind(kind: ComponentKind) -> BedRole:
    """The bed role that holds a built component of `kind` (M7.5 nesting)."""
    return BedRole(ComponentKind(kind).value)


def kind_for_role(role: BedRole) -> ComponentKind | None:
    """The component kind a placement role accepts (None for keep-out / untagged)."""
    try:
        return ComponentKind(BedRole(role).value)
    except ValueError:
        return None


class WorktableZone(BaseModel):
    """One tagged region on the worktable (BUILDPLAN M7.4).

    A closed polygon in **machine coordinates** (origin lower-left, mm) plus the
    `role` the maker assigned it. A placement role holds a built component; a
    KEEP_OUT zone is a hold-down the cutter must avoid. `radius_mm` is set when the
    region is a true circle (a screw) so the legacy circular-clearance check
    round-trips exactly; `extra` carries any pass-through fixture keys
    (`flip_axis_x_mm`, `nosepad_sub_zone`) so the default Guild bed is lossless.
    """
    id: str
    role: BedRole = BedRole.UNASSIGNED
    label: str = ""
    polygon: list[tuple[float, float]] = Field(default_factory=list)
    stock_thickness_mm: float | None = None
    radius_mm: float | None = None
    source: str = ""
    extra: dict[str, Any] = Field(default_factory=dict)
    # The fixture's stop (M20 session two): the zone edge the stock registers
    # against, per axis. A temple zone cut for 170 mm blanks with a stop at its
    # left end takes a 160 mm blank flush left; "none" centers the blank on
    # that axis, as every placement did before. Saved in the .bed with the
    # zone: the stop is the fixture's, not the project's.
    stop_x: Literal["none", "left", "right"] = "none"
    stop_y: Literal["none", "bottom", "top"] = "none"

    def is_placement(self) -> bool:
        """True for a role that holds a component (not untagged / keep-out)."""
        return self.role not in (BedRole.UNASSIGNED, BedRole.KEEP_OUT)

    def stock_tops(self) -> list[float]:
        """The fixture's nominal stock tops on this zone, mm: its own
        thickness and any sub-zone's in `extra` (the Guild bed's nosepad
        block, 10 mm over the front's 6 mm sheet, which nothing read until
        2.3.2). Floors for a bed program's rapid height."""
        tops = [float(self.stock_thickness_mm)] if self.stock_thickness_mm else []
        for sub in self.extra.values():
            if isinstance(sub, dict):
                t = sub.get("stock_thickness_mm")
                if isinstance(t, (int, float)) and not isinstance(t, bool) and t > 0:
                    tops.append(float(t))
        return tops

    def bbox(self) -> tuple[float, float, float, float]:
        xs = [p[0] for p in self.polygon]
        ys = [p[1] for p in self.polygon]
        if not xs:
            return (0.0, 0.0, 0.0, 0.0)
        return (min(xs), min(ys), max(xs), max(ys))

    def width(self) -> float:
        x0, _, x1, _ = self.bbox()
        return x1 - x0

    def height(self) -> float:
        _, y0, _, y1 = self.bbox()
        return y1 - y0

    def center(self) -> tuple[float, float]:
        """Vertex mean — the exact center of a regular ring (a screw) and a
        reasonable handle for any region."""
        pts = self.polygon
        if not pts:
            return (0.0, 0.0)
        n = len(pts)
        return (sum(p[0] for p in pts) / n, sum(p[1] for p in pts) / n)

    def bbox_center(self) -> tuple[float, float]:
        x0, y0, x1, y1 = self.bbox()
        return ((x0 + x1) / 2.0, (y0 + y1) / 2.0)

    def area(self) -> float:
        """Shoelace area of the ring (mm²); 0 for a degenerate region."""
        pts = self.polygon
        if len(pts) < 3:
            return 0.0
        s = 0.0
        for i in range(len(pts)):
            x0, y0 = pts[i]
            x1, y1 = pts[(i + 1) % len(pts)]
            s += x0 * y1 - x1 * y0
        return abs(s) / 2.0


class Worktable(BaseModel):
    """A user-defined cutting bed (BUILDPLAN M7.4).

    Supersedes the fixture-name coupling in `BedLayout`: rather than naming a YAML
    fixture, the bed *is* a set of role-tagged zone polygons + keep-out polygons in
    machine coordinates — drawn in CAD and imported from a DXF, or the built-in
    Guild fixture via `from_fixture_dict`. The M6.5 layout machinery still consumes
    a fixture dict, so `to_fixture_dict()` bridges this model onto it until M7.5
    nests directly on the tagged zones.

    A top-level key this version does not know rides through a load and a
    save (GuildSend's `machine_origin_mm`, M13), as a zone's `extra` does.
    """
    model_config = ConfigDict(extra="allow")

    name: str = "guild_cnc"
    display_name: str = "Guild CNC (standard fixture)"
    work_area_width_mm: float = 300.0
    work_area_height_mm: float = 200.0
    safe_z_mm: float = 5.0
    max_z_mm: float = 80.0
    # Height of the hold-downs (screw heads / clamps) above the bed (z = 0). Drives
    # the bed-sim collision check (the tool only fouls a hold-down it's low enough to
    # reach) and the rapid safe-Z (rapids must clear the tallest hold-down) — M7.12.3.
    hold_down_height_mm: float = 8.0
    zones: list[WorktableZone] = Field(default_factory=list)
    source_dxf: str = ""
    # Where the whole-bed program's G54 work zero touches off (M11). Reuses the
    # ProgramZero datum picker over the work-area box; default = bed lower-left (the
    # historical bed origin, offset 0). Independent of each component's own zero so a
    # combined bed program and a separately exported part can touch off differently.
    program_zero: ProgramZero = Field(
        default_factory=lambda: ProgramZero(x_ref="left", y_ref="bottom"))

    # ── accessors ────────────────────────────────────────────────────────────
    def bed_work_offset(self) -> tuple[float, float, float]:
        """G54 offset (mm) for the whole-bed program (M11): the negative of the datum
        the maker touches off, over the work-area box [0,W]×[0,H] (machine coords,
        lower-left origin — unlike a stock box, which is centered). `fixture` mode
        keeps raw bed coordinates; Z is left unshifted (touched off on the stock)."""
        pz = self.program_zero
        if pz.mode != "stock_box":
            return (0.0, 0.0, 0.0)
        w, h = self.work_area_width_mm, self.work_area_height_mm
        dx = {"left": 0.0, "center": w / 2.0, "right": w}[pz.x_ref] + pz.shift_x_mm
        dy = {"bottom": 0.0, "center": h / 2.0, "top": h}[pz.y_ref] + pz.shift_y_mm
        return (-dx + 0.0, -dy + 0.0, 0.0)

    def zero_label(self) -> str:
        """The bed zero in words, for the log, the setup sheet and the Bed
        panel (2.3.1): the datum over the work-area box, any shift, and the
        point on the bed the operator touches off. `ProgramZero.label` says
        "Stock blank", which on the bed is not where the zero is; a shift no
        combo item shows was invisible. The bed's Z0 is the bed itself, and
        GuildSend reads "top face" out of a sheet's zero, so it ends "bottom
        face"."""
        pz = self.program_zero
        if pz.mode != "stock_box":
            return "Raw bed coordinates: the bed origin, bottom face"
        text = f"Work area {pz.corner_words()}"
        # X and Y only: the bed's offset leaves Z where the stock puts it
        if abs(pz.shift_x_mm) > 1e-9 or abs(pz.shift_y_mm) > 1e-9:
            text += f", shifted ({pz.shift_x_mm:+.2f}, {pz.shift_y_mm:+.2f}) mm"
        dx, dy, _ = self.bed_work_offset()
        return f"{text}: touch off at bed X{-dx + 0.0:.2f} Y{-dy + 0.0:.2f}, bottom face"

    def zone(self, zone_id: str) -> WorktableZone:
        for z in self.zones:
            if z.id == zone_id:
                return z
        raise KeyError(zone_id)

    def zones_with_role(self, role: BedRole) -> list[WorktableZone]:
        role = BedRole(role)
        return [z for z in self.zones if z.role == role]

    def placement_zones(self) -> list[WorktableZone]:
        """Every tagged component-holding zone (not untagged / keep-out)."""
        return [z for z in self.zones if z.is_placement()]

    def keep_outs(self) -> list[WorktableZone]:
        return self.zones_with_role(BedRole.KEEP_OUT)

    def untagged(self) -> list[WorktableZone]:
        return self.zones_with_role(BedRole.UNASSIGNED)

    def zone_for_role(self, role: BedRole) -> WorktableZone | None:
        zs = self.zones_with_role(role)
        return zs[0] if zs else None

    # ── tagging ──────────────────────────────────────────────────────────────
    def set_role(self, zone_id: str, role: BedRole) -> WorktableZone:
        """Tag (or re-tag) a zone; refresh its label if it was a role default."""
        z = self.zone(zone_id)
        role = BedRole(role)
        if not z.label or z.label in _BED_ROLE_LABELS.values():
            z.label = bed_role_label(role)
        z.role = role
        return z

    # ── the M6.5 bridge ──────────────────────────────────────────────────────
    def to_fixture_dict(self) -> dict:
        """A fixture dict in the shape the M6.5 layout code consumes
        (`blank_zones` + `hold_down_screws` + radius), so the existing nesting /
        clearance machinery runs on this bed unchanged (BUILDPLAN M7.4)."""
        blank_zones: dict[str, dict] = {}
        for z in self.placement_zones():
            x0, y0, x1, y1 = z.bbox()
            entry: dict = {
                "label": z.label or bed_role_label(z.role),
                "role": z.role.value,
                "x_mm": x0, "y_mm": y0,
                "width_mm": x1 - x0, "height_mm": y1 - y0,
            }
            if z.stock_thickness_mm is not None:
                entry["stock_thickness_mm"] = z.stock_thickness_mm
            entry.update(z.extra)
            blank_zones[z.id] = entry

        keep = self.keep_outs()
        screws = [{"x": z.center()[0], "y": z.center()[1]} for z in keep]
        radii = [z.radius_mm for z in keep if z.radius_mm is not None]
        radius = max(radii) if radii else (keep[0].width() / 2.0 if keep else 0.0)

        return {
            "display_name": self.display_name,
            "work_area_width_mm": self.work_area_width_mm,
            "work_area_height_mm": self.work_area_height_mm,
            "safe_z_mm": self.safe_z_mm,
            "max_z_mm": self.max_z_mm,
            "blank_zones": blank_zones,
            "hold_down_screws": screws,
            "hold_down_screw_radius_mm": radius,
        }

    @classmethod
    def from_fixture_dict(cls, fixture: dict, *, name: str = "guild_cnc",
                          circle_segments: int = 48) -> "Worktable":
        """Load a YAML fixture dict (config/fixtures/*.yaml) into a Worktable: each
        blank zone becomes a role-tagged rectangle, each hold-down screw a KEEP_OUT
        circle ring — the built-in default Guild bed (BUILDPLAN M7.4)."""
        import math

        zones: list[WorktableZone] = []
        _passthrough = {"label", "x_mm", "y_mm", "width_mm", "height_mm",
                        "stock_thickness_mm"}
        for key, z in (fixture.get("blank_zones") or {}).items():
            x, y = float(z["x_mm"]), float(z["y_mm"])
            w, h = float(z["width_mm"]), float(z["height_mm"])
            ring = [(x, y), (x + w, y), (x + w, y + h), (x, y + h)]
            role = _ROLE_BY_FIXTURE_ZONE.get(key, BedRole.UNASSIGNED)
            extra = {k: v for k, v in z.items() if k not in _passthrough}
            zones.append(WorktableZone(
                id=key, role=role, label=z.get("label", bed_role_label(role)),
                polygon=ring, stock_thickness_mm=z.get("stock_thickness_mm"),
                source=f"fixture:{key}", extra=extra))

        r = float(fixture.get("hold_down_screw_radius_mm", 5.0))
        for i, s in enumerate(fixture.get("hold_down_screws") or []):
            cx, cy = float(s["x"]), float(s["y"])
            ring = [(cx + r * math.cos(2 * math.pi * k / circle_segments),
                     cy + r * math.sin(2 * math.pi * k / circle_segments))
                    for k in range(circle_segments)]
            zones.append(WorktableZone(
                id=f"screw_{i + 1}", role=BedRole.KEEP_OUT, label="Hold-down screw",
                polygon=ring, radius_mm=r, source="fixture:screw"))

        return cls(
            name=name,
            display_name=fixture.get("display_name", name),
            work_area_width_mm=float(fixture.get("work_area_width_mm", 300.0)),
            work_area_height_mm=float(fixture.get("work_area_height_mm", 200.0)),
            safe_z_mm=float(fixture.get("safe_z_mm", 5.0)),
            max_z_mm=float(fixture.get("max_z_mm", 80.0)),
            zones=zones,
        )


class ComponentCamOverrides(BaseModel):
    """Per-component departures from the project-global `CastleCamParams` (M16).

    `cam_params` is one model for the whole project — sensible while every part is
    the same acetate on the same machine, and wrong the moment a project mixes
    stock. The standard job already does: the frame front and both temples are
    acetate, the base-curve forming blocks are **acetal**, whose depth-of-cut
    ceiling is half acetate's. Before this, only the block's *feeds* re-read its own
    material; its depth per pass came from whatever the frame was set to.

    Every field is optional and ``None`` means "inherit". `material` is the
    important one — it re-clamps the depth per pass through that material's own
    `max_doc_mm` at post time — and the rest are escape hatches for a part that
    needs a lighter cut than its material's defaults imply (a fragile small piece,
    a worn tool kept in service for one component).
    """
    material: str | None = None
    contour_stepdown_mm: float | None = Field(None, gt=0)
    pocket_stepdown_mm: float | None = Field(None, gt=0)
    feed_rate_mmpm: float | None = Field(None, gt=0)
    spindle_rpm: int | None = Field(None, gt=0)
    cut_direction: Literal["climb", "conventional"] | None = None
    # The part's own two-sided choice (2.1): the Two-sided fold shows for the
    # front and for a temple and reads as the open part's, so it is. None
    # inherits the project's `cam_params.two_sided`, Auto as shipped; a 2.0
    # project, whose parts carry none, cuts as it did.
    two_sided: Literal["auto", "off", "on"] | None = None
    two_sided_output: Literal["two_files", "one_file"] | None = None

    def is_empty(self) -> bool:
        """True when nothing is overridden — the component inherits everything."""
        return not self.model_dump(exclude_none=True)

    def apply(self, cam: "CastleCamParams") -> "CastleCamParams":
        """`cam` with this component's overrides layered on (material excluded —
        that one selects the preset the caller clamps against, it is not a CAM
        field). Returns `cam` unchanged when nothing is set."""
        update = self.model_dump(exclude_none=True)
        update.pop("material", None)
        return cam.model_copy(update=update) if update else cam


class Component(BaseModel):
    """One role-typed part of a project (BUILDPLAN M7.1).

    Ties a `kind` to its per-kind parameters and provenance. Geometry is *not*
    stored here — it is derived from the project's embedded source file(s) (the
    DXF / `.gdraw`), matching the M1–M6 single-component pattern — so a Component
    is the params + identity + generated-output record for one part. Exactly one
    of `castle` / `temple` / `base_curve_block` is populated, selected by `kind`
    (the param matching the kind is default-constructed if absent).
    """
    id: str
    kind: ComponentKind
    label: str = ""
    enabled: bool = True
    # Whether the part is cut by the worktable program (BUILDPLAN M19). Distinct
    # from `enabled`, which means "in this model": a part off the bed still has
    # its tab, builds, exports and posts on its own; it is only left out of the
    # nest's program, its setup sheet and the bed simulation. A shop in batch
    # production cuts its base-curve templates once and leaves them off after.
    # Absent in a file from before M19, so every existing project opens with
    # every part on the bed.
    on_bed: bool = True

    # per-kind parameters — exactly one populated, per `kind` (see params())
    castle: CastleParams | None = None
    temple: TempleParams | None = None
    base_curve_block: BaseCurveBlockParams | None = None
    # Per-component G54 work zero (M11): each part keeps its own datum so separately
    # exported NC files (front, each temple) don't all share one zero.
    program_zero: ProgramZero = Field(default_factory=ProgramZero)

    @model_validator(mode="before")
    @classmethod
    def _part_zero(cls, data):
        """A part's `fixture` zero reads as the stock-box datum it posted as
        (`part_program_zero`, 2026-11-02)."""
        if isinstance(data, dict) and isinstance(data.get("program_zero"), (dict, ProgramZero)):
            data = {**data, "program_zero": part_program_zero(data["program_zero"])}
        return data
    # Per-component departures from the project-global cam_params (M16) — most
    # usefully the material, since a base-curve block is acetal among acetate parts.
    cam_overrides: ComponentCamOverrides = Field(default_factory=ComponentCamOverrides)

    forming: FormingMetadata = Field(default_factory=FormingMetadata)

    # provenance
    source_file: str = ""        # the DXF / .gdraw this component came from
    source_workspace: str = ""   # .gdraw workspace (front/temple_r/temple_l/hinge), if any

    # generated-output record (files under the .gmodel components/<id>/ tree, M7.1)
    program_files: list[str] = Field(default_factory=list)
    has_program: bool = False
    # The program in the file was generated before the design or its CAM
    # settings last changed (2.0): a reopen does not offer it as current.
    program_stale: bool = False

    @model_validator(mode="after")
    def _populate_kind_defaults(self) -> "Component":
        """Make the model total for its kind: default-construct the matching
        param if absent (with the kind's fixture zone), and fill the label."""
        field = component_param_field(self.kind)
        if getattr(self, field) is None:
            if field == "castle":
                setattr(self, field, CastleParams())
            elif field == "temple":
                setattr(self, field, TempleParams(
                    fixture_zone=component_fixture_zone(self.kind)))
            else:
                setattr(self, field, BaseCurveBlockParams(
                    fixture_zone=component_fixture_zone(self.kind)))
        if not self.label:
            self.label = component_label(self.kind)
        return self

    def params(self) -> CastleParams | TempleParams | BaseCurveBlockParams:
        """The param model that drives this component's CAM (per `kind`)."""
        return getattr(self, component_param_field(self.kind))

    def fixture_zone(self) -> str:
        """The component's own fixture zone, falling back to the kind default."""
        p = self.params()
        return getattr(p, "fixture_zone", None) or component_fixture_zone(self.kind)

    @classmethod
    def for_kind(cls, kind: ComponentKind, *, id: str | None = None,
                 label: str | None = None, **kw) -> "Component":
        """A default Component for `kind` (its matching param default-built)."""
        kind = ComponentKind(kind)
        return cls(id=id or kind.value, kind=kind,
                   label=label or component_label(kind), **kw)


class ProjectSchema(BaseModel):
    version: str = "0.1"
    created_at: datetime = Field(default_factory=datetime.now)
    modified_at: datetime = Field(default_factory=datetime.now)
    job_name: str = "Untitled Frame"
    source_file: str = ""            # original imported DXF/SVG path
    stock_thickness_mm: float = 6.0
    stock_width_mm: float = 80.0
    stock_height_mm: float = 50.0
    boxing: BoxingParams = Field(default_factory=BoxingParams)
    castle: CastleParams = Field(default_factory=CastleParams)
    forming: FormingMetadata = Field(default_factory=FormingMetadata)
    cam: CAMSettings = Field(default_factory=CAMSettings)
    cam_params: CastleCamParams = Field(default_factory=CastleCamParams)
    temple: TempleParams = Field(default_factory=TempleParams)   # BUILDPLAN M6.3
    base_curve_block: BaseCurveBlockParams = Field(default_factory=BaseCurveBlockParams)  # M6.4
    bed_layout: BedLayout = Field(default_factory=BedLayout)      # BUILDPLAN M6.5 (read only)
    worktable: Worktable | None = None                           # BUILDPLAN M7.4
    worktable_nest: WorktableNest = Field(default_factory=WorktableNest)   # BUILDPLAN M20
    machine: MachineRef = Field(default_factory=MachineRef)
    # The temples' link (2026-11-02): True, the temples cut alike, the open
    # one's Temple, Cut and Machine settings copied to the other whenever the
    # dock is read back; False, each keeps its own. None in a file from
    # before the link: read as linked when the temples match.
    temples_linked: bool | None = None
    # The draft view and the blueprint (2.3). A file from before carries none
    # and opens with the shop's defaults.
    draft: DraftParams = Field(default_factory=DraftParams)

    # The multi-component model (BUILDPLAN M7.1). A project is an ordered list of
    # role-typed components (frame front + temples + per-lens base-curve
    # templates). Empty = a legacy single-component project; call
    # `ensure_components()` to migrate it to a one-component (frame_front) project.
    # The flat `castle` / `temple` / `base_curve_block` fields above remain for the
    # M1–M6 single-component paths until they are migrated to read a component.
    components: list[Component] = Field(default_factory=list)

    def components_of_kind(self, kind: ComponentKind) -> list[Component]:
        """Every component of `kind`, in project order."""
        kind = ComponentKind(kind)
        return [c for c in self.components if c.kind == kind]

    def component(self, kind: ComponentKind) -> Component | None:
        """The first component of `kind`, or None."""
        comps = self.components_of_kind(kind)
        return comps[0] if comps else None

    def frame_front(self) -> Component | None:
        return self.component(ComponentKind.FRAME_FRONT)

    def add_component(self, comp: Component) -> Component:
        """Append `comp`, making its id unique within the project."""
        existing = {c.id for c in self.components}
        if comp.id in existing:
            base, n = comp.id, 2
            while f"{base}_{n}" in existing:
                n += 1
            comp.id = f"{base}_{n}"
        self.components.append(comp)
        return comp

    def ensure_components(self) -> "ProjectSchema":
        """Migrate a legacy single-component project (BUILDPLAN M7.1).

        If `components` is empty, synthesize one `frame_front` Component from the
        flat `castle` / `forming` / `source_file` fields — so an M1–M6 `.gmodel` or
        project loads as a one-component project. Idempotent; returns self.
        """
        if not self.components:
            self.components.append(Component(
                id=ComponentKind.FRAME_FRONT.value,
                kind=ComponentKind.FRAME_FRONT,
                castle=self.castle,
                forming=self.forming,
                source_file=self.source_file,
            ))
        return self
