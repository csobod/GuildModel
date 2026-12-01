"""
Persistent user preferences — stored in ~/.guildmodel/prefs.json.

Modeled line-for-line on GuildDraw's framedraft/prefs.py (the reference
behavior): all keys are listed in DEFAULTS, load() merges saved data over
defaults so future versions that add new keys always have a valid value,
and save() is silent on write errors.
"""

import copy
import logging
import json
import pathlib

_DIR = pathlib.Path.home() / ".guildmodel"
_FILE = _DIR / "prefs.json"

#: Bumped whenever a shipped default changes in a way an existing prefs file
#: should be carried over to rather than pinned away from. `load()` runs the
#: migrations between a file's version and this one, then stamps it.
#:
#: Needed because `save()` writes *every* key, so a maker who has ever opened
#: Preferences has every default frozen into their file — changing a default
#: then reaches new installs only, and there is no way to tell a value they
#: chose from one they inherited. A version says which defaults they could
#: possibly have had an opinion about.
#:
#: 1 — M-N3 (2026-08-08): the model kernel default moved raster -> mesh.
#: 2 — M20 (2026-10-14): Save As took Ctrl+Shift+S from Simulation (now F6);
#:     a saved override that binds that chord elsewhere is dropped.
#: 3 — 2.3 (2026-11-05): the Preferences dialog's size was saved on every
#:     close, from a default the Blueprint tab had inflated to the screen's
#:     height; a size saved before is dropped so the dialog opens at the
#:     corrected default. `draft.let_back_deg` (one day old) is `splay_deg`.
PREFS_VERSION = 3

DEFAULTS: dict = {
    "prefs_version":         PREFS_VERSION,
    # Appearance
    "dark_mode":             False,
    # UI scale. "auto" derives it from the panel's true DPI against the 96 Qt
    # assumes — necessary because VTK forces the app onto XWayland, where there
    # is no compositor scale to follow and everything renders ~68% too small on
    # a HiDPI panel. A number pins it; 1.0 turns it off. See gui/hidpi.py.
    "ui_scale":              "auto",
    # The interface's typeface: "bundled" is the Noto Sans the program ships,
    # the same on every platform; "system" is the computer's own faces, as
    # before 2.3.2 (gui/style/ui_font). GuildDraw keeps the same key.
    "ui_font":               "bundled",
    # Viewport backdrop preset for the 2D canvases + 3D viewport ("auto"
    # follows the UI mode; other presets pin the backdrop in both modes —
    # carried over from GuildDraw) — Preferences ▸ Appearance.
    "viewport":              {"preset": "auto", "custom_bg": "#faf6ee"},
    # 3D render: light rig (studio/directional/flat), key-light direction +
    # strength, and the model surface color ("" = theme default amber).
    "render3d":              {"rig": "studio", "azimuth_deg": -27.0,
                              "elevation_deg": 61.0, "intensity": 0.8,
                              "model_color": ""},
    # Toolpath-overlay color set: vivid | soft | bold | mono.
    "toolpath_palette":      "vivid",
    # Per-layer 2D drawing-color overrides, per UI mode — Preferences ▸ Layers
    # (GuildDraw parity). {layer: {"light": "#rrggbb"|"", "dark": ...}};
    # "" / absent = the shipped core.layers.LAYER_STYLES color.
    "layer_colors":          {},
    # 2D design-canvas grid — Preferences ▸ Appearance ▸ Grid (GuildDraw
    # parity). Shipped values reproduce the historical 10 mm dotted grid.
    "grid": {
        "visible":        True,
        "spacing_mm":     10.0,
        "major_every":    5,     # every Nth line heavier; 1 = all minor
        "minor_color":    "",    # "" = follow the theme
        "major_color":    "",    # "" = follow the minor color
        "major_width_px": 1.0,
    },
    # Tooltips on or off, app-wide — the ? at the end of the toolbar (2026-09-27).
    "tooltips":              True,
    # How long a clicked number field or slider waits before the mouse wheel
    # turns it, in seconds; 0 is no wait, which is what ships
    # (gui/wheel_guard, 2026-11-30). GuildDraw keeps the same setting under
    # the same key.
    "wheel_delay_s":         0.0,
    # Show the bottom log dock on startup (toggle the button to change it for
    # the session; this pref sets the default) — M4.6
    "show_log_on_start":     False,
    # Build the frame front when a drawing opens and land on the 3D page
    # (M20): the mesh kernel builds a front in a fraction of a second.
    "build_on_open":         True,
    # Ask, when saving / exporting a changed worktable, whether to make it the
    # default bed. The "Don't ask again" checkbox in that prompt sets this False.
    # Every prompt_* key is a checkbox under Preferences ▸ General ▸ Prompts, so a
    # silenced offer can be turned back on.
    "prompt_set_default_bed": True,
    # Ask, on Save, whether a project's part setup that differs from the shop
    # defaults — the program zero and stock per kind of part, the temples'
    # blank-end snap and stock side — should become the defaults
    # (Preferences ▸ Parts).
    "prompt_set_part_defaults": True,
    # Ask, on Generate, whether cut settings tuned away from the material's
    # defaults should be saved back to the material (Preferences ▸ Materials).
    "prompt_material_writeback": True,
    # Ask, on Generate, whether a project's per-tool feeds (the Cut tab's rows)
    # that differ from the tool library should be saved to it (Preferences ▸ Tools).
    "prompt_tool_feeds_writeback": True,
    # The reminder that a copy is old and where newer ones are published
    # (gui/update_notice): the check box, and what *Later* wrote,
    # {"version": ..., "until": an ISO date}. GuildDraw keeps the same keys.
    "prompt_newer_version":  True,
    "newer_version_snooze":  {},
    # Shop defaults per kind of part — Preferences ▸ Parts (2026-09-27). Each
    # group holds an optional "program_zero" (a ProgramZero dump) and an optional
    # sparse "params" dict of that kind's fields; absent = the schema default. A
    # freshly opened drawing or DXF starts every part from these
    # (gui/part_defaults.py); a reopened project's saved values win. Sparse on
    # purpose: a shipped default that moves later still reaches a maker who
    # never set that field (the PREFS_VERSION concern above).
    "part_defaults": {"frame_front": {}, "temple": {}, "base_curve": {}},
    # Recently opened files (most recent first)
    "recent_files":          [],
    # Which kernel builds the frame front's 3D model — one of
    # `gui.mesh_build.KERNELS`. "raster" is the M17 heightfield, "brep" is
    # OpenCASCADE (BUILDPLAN Stage 2), "mesh" is Manifold (BUILDPLAN-NEW M-N1).
    #
    # **"mesh" as of M-N3** (2026-08-08). The condition this line used to state
    # — posted G-code shown byte-equivalent — is met, and tracing why was worth
    # more than the gate: the CAM never sees a kernel. Every G-code path builds
    # a `CastleRelief` from the partition and posts from that, so this setting
    # governs the 3D model and the edges drawn on it, and nothing a machine
    # cuts. `test_kernel_flip_mn3` pins both the parity and that insulation.
    #
    # Parity over 12 feature combinations x 3 drawings: volume within 0.0413%,
    # silhouette within 0.3609%, every build verified on both kernels. It is
    # also 20-55x faster (0.23-0.70 s against 12.75-37.91 s) and, unlike the
    # raster, carries the feature edges the viewer's edge modes draw.
    #
    # Keeping all three alive is not indecision — building the same part three
    # ways is what has caught every silent defect this season.
    "model_kernel":          "mesh",
    # 3D viewer turntable speed, degrees per second. Persisted because it is a
    # working preference rather than part of a design — a maker who likes a slow
    # turn should not re-set it every session. The *engaged* state is not saved:
    # opening a project into a spinning viewport would be a surprise.
    "turntable_speed":       30,
    # Superseded by `model_kernel`; read once on load to carry a maker's
    # existing choice over, then dropped. See `_migrate`.
    "use_solid_model":       False,
    # 3D preview / STL export grid resolution (mm)
    "preview_resolution_mm": 0.3,
    "export_resolution_mm":  0.15,
    # Last folder used for G-code / STL output ("" = system default)
    "last_output_dir":       "",
    # The Preferences window's last size, [w, h] px; [] = size it to its content
    # within the screen (2026-09-27). Clamped to the screen on the way back in.
    "prefs_dialog_size":     [],
    # Which sections of the parameter dock are folded, by title (2026-10-15):
    # {"Zones": false, ...}. Only the folded ones are listed, so a section that
    # is new to a release opens, as every section does the first time.
    "dock_folds":            {},
    # Main-window geometry + dock/toolbar state (base64 QByteArray strings;
    # "" = first run, fall back to the coded default layout) — M4.6 Part A.5
    "main_window_geometry":  "",
    "main_window_state":     "",
    # CAM tab: persisted CastleCamParams (machine/tool/strategy/feeds) — M4.8.
    # {} = first run, fall back to the schema defaults.
    "cam_params":            {},
    # Selected material (drives feeds/speeds/stepover/stepdown) — M4.x.
    "material_name":         "acetate",
    # The shop's press and sheet (2.3; GuildDraw's Preferences ▸ Forming, the
    # same three): the tooling index behind the radius a base curve names off
    # a press row, (index − 1) × 1000 / D; the sheet the front is cut from;
    # and the length-keeping surface's depth as a fraction of it (research
    # §2.6; 0 = the anterior face, the map's own assumption). Every design
    # uses them; a drawing's own copy is read and these win.
    "forming": {
        "tooling_index":      1.53,
        "sheet_thickness_mm": 6.0,
        "neutral_fraction":   0.0,
    },
    # The draft view's defaults (2.3): what a new project's draft starts
    # from. "blueprint" is a sparse `BlueprintSettings` dump (the paper, the
    # projection, the views, the title block's cells, the tolerances);
    # "hinge" a sparse `DraftHinge` dump; the two angles the targets a new
    # project's temples hang at.
    "draft": {
        "angle_of_side_deg":  8.0,
        "splay_deg":       0.0,
        "hinge":              {},
        "blueprint":          {},
    },
    # Hotkey overrides (action-key → shortcut string) — M7.15. {} = shipped defaults.
    "hotkeys":               {},
    # Toolbar action order (list of action keys) — M7.15. [] = the default toolbar.
    "toolbar":               [],
}


# The depth per pass M12.4 shipped as the default. It was never validated on the
# machine and turned out to be a full-depth bite on a temple blank (M15), so a
# stored value at or above it is almost certainly the old default carried forward
# rather than a number the maker chose — a deliberate choice would have been
# *lower*, since 4.0 was already the ceiling acetate allowed.
_M124_STEPDOWN_MM = 4.0


def _retire_m124_stepdown(cam: dict) -> None:
    """Drop an M12.4-era `contour_stepdown_mm` so the upgrade actually takes.

    Prefs are restored over the schema defaults on every launch, so lowering the
    shipped default alone would have changed nothing for anyone who had already
    run GuildModel: their saved 4.0 would keep cutting temples in one pass. Values
    the maker really did tune (anything below the old default) are left alone.
    """
    try:
        if float(cam.get("contour_stepdown_mm", 0.0)) >= _M124_STEPDOWN_MM:
            cam.pop("contour_stepdown_mm", None)      # fall back to the schema default
    except (TypeError, ValueError):
        cam.pop("contour_stepdown_mm", None)


def _migrate_model_kernel(data: dict, merged: dict) -> None:
    """Carry a saved `use_solid_model` over to `model_kernel` (BUILDPLAN-NEW M-N2).

    A maker who had switched the B-Rep path on must not be silently moved back
    to the raster by an upgrade — prefs are restored over the schema defaults on
    every launch, so a new key with a new default would do exactly that.

    Only applies when the old key is present and the new one is not, so it
    cannot override a choice made since.
    """
    if "model_kernel" in data or not data.get("use_solid_model"):
        return
    merged["model_kernel"] = "brep"


def _migrate_kernel_flip(data: dict, merged: dict) -> None:
    """Carry a pre-M-N3 file onto the mesh kernel (BUILDPLAN-NEW M-N3).

    A file written before `PREFS_VERSION` existed has `"model_kernel":
    "raster"` in it whether the maker chose that or merely never opened
    Preferences, because `save()` writes every key. Left alone they would keep
    the old default forever and the flip would reach new installs only.

    So a *raster* setting from an unversioned file is treated as inherited and
    moved. `"brep"` is left exactly where it is: that one can only have got
    there by a deliberate choice or by `_migrate_model_kernel` carrying one
    over, and moving it would be the silent reassignment that migration exists
    to prevent.

    Only fires once — `load()` stamps the version, `save()` writes it back.
    """
    if data.get("prefs_version", 0) >= 1:
        return
    if merged.get("model_kernel") == "raster":
        merged["model_kernel"] = DEFAULTS["model_kernel"]


def _migrate_save_as_chord(data: dict, merged: dict) -> None:
    """Ctrl+Shift+S is Save As since M20 (it was Simulation, now F6). An
    override that binds the chord to any other action would collide with the
    new default, so it is dropped — that action goes back to its default — and
    said so in the log. Only overrides are stored, so a maker who never
    rebound anything is carried over by the defaults alone."""
    if data.get("prefs_version", 0) >= 2:
        return
    hk = merged.get("hotkeys")
    if not isinstance(hk, dict):
        return
    for key, chord in list(hk.items()):
        if key != "save_project_as" and str(chord).replace(" ", "") == "Ctrl+Shift+S":
            del hk[key]
            logging.getLogger(__name__).info(
                "hotkey override %s=Ctrl+Shift+S dropped: the chord is Save As since M20", key)


def _migrate_prefs_dialog_size(data: dict, merged: dict) -> None:
    """Before version 3 `_open_preferences` saved the dialog's size on every
    close, resized or not, and the default it saved was the tallest tab's
    demand clamped to the screen. Such a size says nothing about what the
    maker wanted, so it is dropped once; a size they set from here on is
    kept. The draft's `let_back_deg`, written for a day, is `splay_deg`."""
    if data.get("prefs_version", 0) >= 3:
        return
    merged["prefs_dialog_size"] = []
    draft = merged.get("draft")
    if isinstance(draft, dict) and "let_back_deg" in draft:
        if "splay_deg" not in (data.get("draft") or {}):
            draft["splay_deg"] = draft["let_back_deg"]
        del draft["let_back_deg"]


def load() -> dict:
    """Return prefs dict, merged with DEFAULTS so all keys are present.

    The result is the caller's to mutate, so it never shares a nested dict with
    `DEFAULTS`: a shallow copy did, and the first code to update a nested pref in
    place (`part_defaults.adopt`, 2026-09-27) wrote its value into the module's
    defaults, where every later `load()` in the process read it back."""
    try:
        if _FILE.exists():
            data = json.loads(_FILE.read_text(encoding="utf-8"))
            merged = {**copy.deepcopy(DEFAULTS), **data}
            _migrate_model_kernel(data, merged)
            _migrate_kernel_flip(data, merged)
            merged["prefs_version"] = PREFS_VERSION
            # Deep-merge nested dicts so new default keys survive old prefs
            # files (GuildDraw's rule). EVERY nested dict pref must be listed
            # here — a missing entry means old files silently clobber new
            # defaults. ("toolbar" is a list, not a dict — excluded.)
            for key in ("viewport", "render3d", "grid", "layer_colors",
                        "cam_params", "hotkeys", "part_defaults", "forming", "draft"):
                if isinstance(data.get(key), dict):
                    merged[key] = {**copy.deepcopy(DEFAULTS[key]), **data[key]}
                else:
                    merged[key] = copy.deepcopy(DEFAULTS[key])
            _retire_m124_stepdown(merged["cam_params"])
            _rename_aliased_layers(merged["layer_colors"])
            _migrate_save_as_chord(data, merged)
            _migrate_prefs_dialog_size(data, merged)
            return merged
    except Exception:
        pass
    return copy.deepcopy(DEFAULTS)


def _rename_aliased_layers(colors: dict) -> None:
    """A layer color set under a layer's old name colors it under its new
    one (`core.layers.LAYER_ALIASES`): HINGE's is COMPONENT's since 2.0."""
    from guildmodel.core.layers import LAYER_ALIASES
    for old, new in LAYER_ALIASES.items():
        if old in colors:
            colors.setdefault(new, colors[old])
            del colors[old]


def save(prefs: dict) -> None:
    """Write prefs dict to disk.  Silently ignores write errors.

    Written to a sibling and renamed over: ``write_text`` truncates first, so
    a crash or a full disk mid-write left an empty ``prefs.json``, which
    `load` reads as the defaults and the next save cements — recents,
    hotkeys, toolbar, CAM prefs and the window layout gone in one step."""
    try:
        _DIR.mkdir(parents=True, exist_ok=True)
        tmp = _FILE.with_name(_FILE.name + ".tmp")
        tmp.write_text(json.dumps(prefs, indent=2), encoding="utf-8")
        tmp.replace(_FILE)
    except Exception:
        pass
