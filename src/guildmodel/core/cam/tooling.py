"""Typed tool model (BUILDPLAN M7.8).

Promotes the loose ``config/tools.yaml`` entries to a validated `ToolSpec` so the
tool library (the `gui.tool_store` + the Preferences ▸ Tools editor) and the M7.9
visualizer have one definition of a tool. `ToolSpec.to_tool_dict()` emits exactly
the dict shape the existing consumers read (`resolve_tool`, `build_tool_settings`,
`ToolProfile.from_tool`, the drop-cutter) — `type` / `diameter_mm` / `radius_mm` /
`corner_radius_mm` / `flutes` / optional per-tool feeds — so the typed model is a
drop-in over the raw YAML, never a break.

`radius_mm` is always derived from the diameter (every shipped tool already has
``radius == diameter / 2``); the model is the single source of that truth.
"""
from __future__ import annotations

import re

from pydantic import BaseModel, Field

# tool types the geometry understands. `vbit` carries an included angle for the
# M7.9 visualizer / engraving profile; `groove` is a side-cutting V-form (the
# lens-bevel drageoir, V1) — never swept by the top-down cut sim; the others
# map to ToolProfile kinds.
TOOL_TYPES = ("flat", "ball", "toroid", "vbit", "groove")

# Optional per-tool feed/limit fields (None = fall back to the material preset).
_FEED_FIELDS = ("feed_rate_mmpm", "plunge_rate_mmpm", "spindle_rpm", "max_doc_mm")


class ToolSpec(BaseModel):
    """One cutting tool. The library key (its stable id) is stored alongside, in
    the tool_store map; this model holds the geometry + feeds."""

    display_name: str = ""
    type: str = "flat"                       # flat | ball | toroid | vbit | groove
    diameter_mm: float = 3.175
    corner_radius_mm: float = 0.0            # toroid corner radius
    included_angle_deg: float = 0.0          # vbit included (tip) angle
    groove_depth_mm: float = 0.0             # groove form: radial V depth
    groove_width_mm: float = 0.0             # groove form: V opening height
    neck_diameter_mm: float = 0.0            # groove form: relieved neck above the head
    neck_length_mm: float = 0.0              # groove form: the neck's length, the shank above it
    flutes: int = 1
    flute_length_mm: float = 0.0             # usable cutting depth (0 = unspecified)
    shank_diameter_mm: float = 0.0
    number: int = 0                          # stable T-number (0 = auto-assign)
    feed_rate_mmpm: float | None = None
    plunge_rate_mmpm: float | None = None
    spindle_rpm: float | None = None
    max_doc_mm: float | None = None
    notes: str = ""
    # The ids this tool has gone by (2.3.2). The id is what the Cut tab lists
    # and what a project stores; a custom tool's can be changed in
    # Preferences ▸ Tools, and the old one is kept here so a project saved
    # under it still finds the tool (`tool_store.renamed`).
    formerly: list[str] = Field(default_factory=list)

    @property
    def radius_mm(self) -> float:
        return self.diameter_mm / 2.0

    @classmethod
    def from_dict(cls, data: dict) -> "ToolSpec":
        """Read one ``tools.yaml`` entry (back-compatible: the new fields are
        optional and default; ``radius_mm`` in the file is ignored — derived)."""
        d = dict(data or {})
        d.pop("radius_mm", None)             # derived from diameter
        d.pop("_deleted", None)              # a store tombstone, never a field
        if not isinstance(d.get("formerly"), list):
            d.pop("formerly", None)          # a hand-edited null, or a word
        known = set(cls.model_fields)
        return cls(**{k: v for k, v in d.items() if k in known})

    def to_tool_dict(self) -> dict:
        """The dict the existing CAM/post/sim consumers read (incl. the derived
        ``radius_mm``); feeds/limits are omitted when unset, matching today's YAML."""
        out: dict = {
            "display_name": self.display_name or "",
            "type": self.type,
            "diameter_mm": self.diameter_mm,
            "radius_mm": self.radius_mm,
            "corner_radius_mm": self.corner_radius_mm,
            "flutes": self.flutes,
        }
        if self.type == "vbit" and self.included_angle_deg:
            out["included_angle_deg"] = self.included_angle_deg
        if self.type == "groove":
            out["groove_depth_mm"] = self.groove_depth_mm
            out["groove_width_mm"] = self.groove_width_mm
            if self.neck_diameter_mm:
                out["neck_diameter_mm"] = self.neck_diameter_mm
            if self.neck_length_mm:
                out["neck_length_mm"] = self.neck_length_mm
        if self.flute_length_mm:
            out["flute_length_mm"] = self.flute_length_mm
        if self.shank_diameter_mm:
            out["shank_diameter_mm"] = self.shank_diameter_mm
        if self.number:
            out["number"] = self.number
        for f in _FEED_FIELDS:
            v = getattr(self, f)
            if v is not None:
                out[f] = v
        if self.notes:
            out["notes"] = self.notes
        if self.formerly:
            out["formerly"] = list(self.formerly)
        return out

    def to_yaml(self) -> dict:
        """The dict persisted to ``~/.guildmodel/tools.yaml`` (same shape as a shipped
        entry, so the raw shipped+user merge stays consumer-complete)."""
        return self.to_tool_dict()


# --------------------------------------------------------------- tool ids

def slug_tool_id(text: str) -> str:
    """A tool id from what the maker typed: lower case, digits and
    underscores, as the shipped ids are (``Flat 2 mm`` gives ``flat_2_mm``).
    Empty when nothing usable was typed."""
    return re.sub(r"[^a-z0-9]+", "_", str(text or "").lower()).strip("_")


#: The fields that hold a tool's id, wherever they sit: the Cut tab's tool,
#: a temple's and a block's tools, an inlay seat's own, the groove cutter.
TOOL_ID_FIELDS: frozenset[str] = frozenset({
    "tool_name", "tool", "engrave_tool", "hinge_tool", "profile_tool",
    "emboss_tool", "drill_tool"})


def rename_tools(obj, mapping: dict) -> int:
    """Rewrite every tool id in `obj` through `mapping` (old id -> new id),
    in place; returns how many changed. `obj` is a pydantic model, a dict or
    a list of either: a whole project, one part's parameters, the stored part
    defaults. The ids are found by field name (`TOOL_ID_FIELDS`), plus the
    per-operation tools (`op_tools`, by value) and the per-tool feeds
    (`tool_feeds`, by key; feeds already set under the new id win)."""
    if not mapping:
        return 0
    if isinstance(obj, (list, tuple)):
        return sum(rename_tools(v, mapping) for v in obj)
    if isinstance(obj, BaseModel):
        items = [(k, getattr(obj, k, None)) for k in type(obj).model_fields]

        def put(key, value):
            setattr(obj, key, value)
    elif isinstance(obj, dict):
        items = list(obj.items())
        put = obj.__setitem__
    else:
        return 0
    n = 0
    for key, val in items:
        if key in TOOL_ID_FIELDS and isinstance(val, str):
            if val in mapping:
                put(key, mapping[val])
                n += 1
        elif key == "op_tools" and isinstance(val, dict):
            for op, name in list(val.items()):
                if name in mapping:
                    val[op] = mapping[name]
                    n += 1
        elif key == "tool_feeds" and isinstance(val, dict):
            # every renamed entry lifted out first, then put back: one after
            # another, two Ids that trade places lost one tool's feeds
            moved = [(mapping[k], val.pop(k)) for k in [k for k in val if k in mapping]]
            for new, feeds in moved:
                val.setdefault(new, feeds)
                n += 1
        elif isinstance(val, (BaseModel, dict, list, tuple)):
            n += rename_tools(val, mapping)
    return n
