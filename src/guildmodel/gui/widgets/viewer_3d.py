"""Unified 3D viewer — ONE PyVista/VTK render window for both the model preview
and the cut simulation (BUILDPLAN M7 VTK-context fix).

Earlier builds put the 3D model preview and the cut-sim in two *separate*
``QtInteractor`` windows inside the central ``QStackedWidget``. On Windows, hiding
one (navigating to the other view, or to another component tab) invalidated its
native OpenGL context and corrupted the surviving one — a burst of
``wglMakeCurrent: handle invalid`` and a blanked/frozen viewport.

This widget eliminates the second context: the cut-sim is a **mode** of the single
viewer, not a separate page. ``set_mode("model"|"sim")`` swaps the toolbar's
mode-specific section and the actors drawn into the shared plotter. There is only
ever one VTK window, so toggling model↔sim never hides a render window; the only
hide is the normal single-context case of leaving the 3D page entirely (handled by
``showEvent`` re-rendering on return).

Model mode shows the trimesh solid + stock ghost + program-zero triad + the temple
core-guide; sim mode shows the achieved cut floor tinted Uncut (red) / Gouge
(orange) with the pass/warn/fail badge. Both drive the same plotter.
"""
from __future__ import annotations

from typing import Optional

import numpy as np

from PySide6.QtWidgets import (
    QComboBox,
    QWidget, QVBoxLayout, QHBoxLayout, QStackedWidget, QPushButton,
    QButtonGroup, QLabel, QCheckBox, QSizePolicy, QSlider,
)
from PySide6.QtCore import Qt, QEvent, QSize, Signal, QTimer, QPointF
from PySide6.QtGui import QColor, QPainter, QPen

from guildmodel.gui.style import theme
from guildmodel.gui import icons as icons_mod

#: Turntable step rate, ms. 40 ms is 25 steps a second — smooth enough that the
#: motion reads as rotation rather than stepping, and slow enough that a frame
#: which takes 20 ms to draw still keeps up. The step *angle* is derived from
#: this and the chosen speed, so a dropped frame slows the spin rather than
#: skipping part of it.
TURNTABLE_INTERVAL_MS = 40

#: Turntable speed range and default, degrees per second.
#:
#: A record deck's 33 1/3 rpm is 200 deg/s, which is far too fast to inspect a
#: surface by — the icon is the joke, not the specification. The default is one
#: revolution every 12 seconds; the slow end is one a minute, for watching a
#: single blend run past the light.
TURNTABLE_MIN_DEG_S = 6
TURNTABLE_MAX_DEG_S = 90
TURNTABLE_DEFAULT_DEG_S = 30

_MODEL_PLACEHOLDER = "Click 'Build 3D' to generate the preview mesh"
_UNCUT_RGB = (0.85, 0.33, 0.31)      # red — material left proud of the target
_GOUGE_RGB = (0.94, 0.68, 0.31)      # orange — cut below the target surface
_BADGE = {
    "ok":   ("✓  Cut verified", "#2e7d32"),
    "warn": ("⚠  Review cut",    "#b8860b"),
    "fail": ("✕  Incomplete cut", "#c0392b"),
}


def _hex_rgb(h: str) -> tuple[float, float, float]:
    h = h.lstrip("#")
    return tuple(int(h[i:i + 2], 16) / 255.0 for i in (0, 2, 4))


class _StripSep(QWidget):
    """View-strip group divider with the main toolbar's ToolSep look: a crisp
    1-device-px cosmetic line, inset from both ends (smaller and centered)
    instead of a full-height QFrame, re-tinted per theme — darker amber on the
    dark strip, charcoal on light (a bare QFrame VLine rendered white on dark)."""

    _PAD = 4          # logical-px inset at the line's ends

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._color = QColor("#383838")
        self.setFixedSize(13, 24)     # spacing cell × line span

    def set_color(self, color) -> None:
        self._color = QColor(color)
        self.update()

    def paintEvent(self, _event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, False)
        pen = QPen(self._color)
        pen.setCosmetic(True)          # exactly one device px at any DPI
        p.setPen(pen)
        r = self.rect()
        x = r.center().x() + 0.5       # pixel-center for a crisp vertical line
        p.drawLine(QPointF(x, r.top() + self._PAD),
                   QPointF(x, r.bottom() - self._PAD))


class Viewer3D(QWidget):
    """One embedded VTK viewport with a **model** mode and a **sim** mode.

    The ``QtInteractor`` is created lazily on first use. Model and sim scenes are
    cached separately, so ``set_mode`` re-draws the stored scene without a rebuild.
    """

    stage_changed = Signal(str)   # relief.castle.CASTLE_STAGES value (model mode)
    playback_step_changed = Signal(int, str)   # op index, op label (sim scrubber, M7.12)
    collision_paused = Signal(int)              # frame where play paused on a hold-down (M7.12.3)

    #: Display modes, in Fusion's vocabulary (BUILDPLAN Stage 2).
    #:
    #: All but the last are drawings *of the edges*, which is why they could not
    #: exist before the solid did: a heightfield mesh has 263,800 triangles and
    #: ~396,000 triangle borders, none of which is an edge of the frame. The
    #: solid carries the outline, each lens ring, each terrace step and each
    #: feature boundary as real topological curves.
    #:
    #: Hidden-edge handling falls out of depth testing rather than a heuristic:
    #: an opaque surface occludes the lines behind it, a translucent one does
    #: not, and wireframe draws no surface at all.
    _DISPLAY_MODES = [
        ("Shaded",                   "shaded"),
        ("Shaded with visible edges", "shaded_visible"),
        ("Shaded with hidden edges",  "shaded_hidden"),
        ("Wireframe",                 "wireframe"),
    ]

    # the teaching stepper (model mode): (label, stage value, icon, tooltip)
    _STAGE_BUTTONS = [
        ("Towers",   "towers",  "stage-towers",  "Towers only"),
        ("+Walls",   "walls",   "stage-walls",   "Towers + walls"),
        ("+Footing", "footing", "stage-footing", "Towers + walls + footing"),
        ("Full",     "pockets", "stage-full",    "Full posterior (with pockets)"),
    ]

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)

        self._palette = theme.palette(False)
        self._dark = False
        self._mode = "model"
        # Set before the toolbar is built: `_build_model_section` seeds the
        # display-mode combo from it.
        self._display_mode = "shaded_visible"      # see _DISPLAY_MODES
        # What the maker chose, kept apart from what is drawn: a part with no
        # edges is drawn Shaded whatever the choice, and the choice comes back
        # with the next model that has them (`_sync_display_combo`).
        self._display_choice = self._display_mode
        self._model_edges = None

        self._layout = QVBoxLayout(self)
        self._layout.setContentsMargins(0, 0, 0, 0)
        self._layout.setSpacing(0)

        # ---- toolbar: shared camera presets + a mode-specific section ----------
        toolbar = QWidget()
        toolbar.setObjectName("toolbarStrip")
        toolbar.setFixedHeight(30)
        tb = QHBoxLayout(toolbar)
        tb.setContentsMargins(6, 2, 6, 2)
        tb.setSpacing(4)

        self._cam_buttons: dict[str, tuple[QPushButton, str]] = {}
        for icon_name, label, slot in [
            ("view-iso", "Iso", "_cam_iso"), ("view-top", "Top", "_cam_top"),
            ("view-front", "Front", "_cam_front"), ("view-reset", "Reset", "_cam_reset"),
        ]:
            b = QPushButton(); b.setFixedHeight(22); b.setFixedWidth(24)
            b.setIconSize(QSize(18, 18))
            b.setToolTip("Reset camera" if icon_name == "view-reset" else f"{label} view")
            b.clicked.connect(getattr(self, slot))
            tb.addWidget(b)
            self._cam_buttons[icon_name] = (b, label)
        self._apply_camera_icons()

        # Turntable (2026-08-12): spin the part about the view's own up axis so
        # a maker can watch a surface run past the light instead of dragging back
        # and forth over it. Lives beside the camera presets because it is a
        # camera control and belongs to both viewer modes.
        self._turn_btn = QPushButton()
        self._turn_btn.setCheckable(True)
        self._turn_btn.setFixedHeight(22); self._turn_btn.setFixedWidth(24)
        self._turn_btn.setIconSize(QSize(18, 18))
        self._turn_btn.toggled.connect(self.set_turntable)
        tb.addSpacing(4)
        tb.addWidget(self._turn_btn)

        self._turn_speed = QSlider(Qt.Orientation.Horizontal)
        self._turn_speed.setRange(TURNTABLE_MIN_DEG_S, TURNTABLE_MAX_DEG_S)
        self._turn_speed.setValue(TURNTABLE_DEFAULT_DEG_S)
        self._turn_speed.setFixedWidth(58)
        self._turn_speed.setFixedHeight(18)
        # A view control: its wheel changes nothing in the project, so the
        # wheel guard leaves it alone (gui/wheel_guard).
        self._turn_speed.setProperty("wheelFree", True)
        self._turn_speed.valueChanged.connect(self._on_turn_speed)
        tb.addWidget(self._turn_speed)
        self._apply_turntable_icon()
        self._on_turn_speed(TURNTABLE_DEFAULT_DEG_S)

        #: Fires the turntable's steps. Started only while the button is checked
        #: *and* the viewer is on screen — see `hideEvent`.
        self._turn_timer = QTimer(self)
        self._turn_timer.setInterval(TURNTABLE_INTERVAL_MS)
        self._turn_timer.timeout.connect(self._turn_step)

        self._strip_sep = _StripSep()
        tb.addSpacing(6); tb.addWidget(self._strip_sep); tb.addSpacing(6)

        # the mode-specific section swaps with the viewer mode (plain Qt widgets —
        # no native GL, so the stacked-widget hide is harmless)
        self._mode_stack = QStackedWidget()
        self._mode_stack.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self._mode_stack.addWidget(self._build_model_section())   # 0 — model
        self._mode_stack.addWidget(self._build_sim_section())     # 1 — sim
        tb.addWidget(self._mode_stack, 1)
        self._layout.addWidget(toolbar)

        # ---- placeholder until the plotter is created --------------------------
        self._placeholder = QLabel(_MODEL_PLACEHOLDER)
        self._placeholder.setObjectName("placeholderLabel")
        self._placeholder.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._layout.addWidget(self._placeholder)

        self._plotter: Optional[object] = None    # pyvistaqt.QtInteractor (shared)
        self._aa_pending = False                  # AA deferred until first sized render
        self._scene_bounds = None                 # XY footprint of the last scene

        # model-mode scene cache
        self._model_pv = None                     # pv.PolyData (computed normals)
        self._model_src = None                    # the trimesh it was prepared from
        self._model_verts = None
        # The sculpt overlay (M22 §7.4, redone 2026-11-01): the placed sculpt
        # drawn translucent over the model, dragged over the frame's surface
        # with the cursor's ray; re-added after every model render, since a
        # render clears the plotter.
        self._sculpt_pv = None
        self._sculpt_actor = None
        self._sculpt_pose = None                  # 4 x 4 the picture is drawn under, or None
        self._sculpt_prepared = None              # (source trimesh, its polydata): made once
        self._sculpt_anchor = None                # the mount point, world
        self._sculpt_preview = None               # (point, normal, offset) -> 4 x 4
        self._sculpt_commit = None                # (point, normal, offset) -> None
        self._sculpt_face = None                  # the face a drag keeps to, or None: the one seen
        self._sculpt_drag = None                  # {"offset", "last"} while the button is down
        self._model_actor = None                  # the surface the sculpt rides
        self._sculpt_host_pv = None               # the frame without its sculpts (M22 §7.8)
        self._sculpt_host_src = None              # the trimesh it was prepared from
        self._sculpt_host_actor = None            # drawn invisible, picked instead of the model
        self._locators: dict = {}                 # id(polydata) -> vtkStaticCellLocator
        self._model_stock = None
        self._model_core_guide = None
        self._model_zero = None
        self._zero_actors: list = []
        self._zero_xyz: Optional[tuple] = None
        self._model_label_text = "No mesh"
        self._section_on = False                  # 3D section cutting plane (M7.13)

        self._stock_actors: list = []   # the stock ghost's actors (`set_stock`)
        # The formed front (BUILDPLAN M18): a second model-mode scene drawn
        # *instead of* the flat one while the Forming view is on. The flat
        # cache above is never touched by it, so toggling forming off is a
        # re-render from cache with nothing to rebuild.
        self._formed_on = False
        self._formed_pv = None                    # pv.PolyData of the warped front
        self._formed_edges = None                 # its creases, warped with it
        self._formed_badge = ""                   # the strip label while formed
        self._formed_ghost = False                # draw the flat part under it

        # sim-mode scene cache
        self._report = None
        self._sim_mesh = None                     # pv.PolyData (cut floor)
        self._sim_inside = None                   # bool grid: body cells (triangulation mask)

        # playback scrubber — volumetric removal (BUILDPLAN M7.12.1, was M7.12 sheet)
        self._plan = None                         # core.sim.RemovalPlan (positions)
        self._floor = None                        # current remaining-stock heightfield
        self._removal_grid = None                 # pv.PolyData: the closed block (M21 §6.4)
        self._removal_n = 0                        # points on the top sheet (= [:n])
        self._colored_under = None                 # the undercut the colors show (C8)
        self._solid_actor = None                   # the Flying Edges solid at a pause (M21)
        self._removal_zmax = 1.0                   # stock height — fixes the elevation ramp
        self._tool_actor = None                    # the moving cutter+holder (M7.12.2)
        self._tool_op = None                       # op whose tool is currently built
        self._play_idx = 0                         # integer frame (slider / label / collision)
        self._play_pos = 0.0                       # float playhead — interpolated between frames
        self._play_speed = 1.0                     # frames advanced per tick
        self._play_timer = QTimer(self)
        self._play_timer.setInterval(16)           # ~60 fps; the block is lerped between frames
        self._play_timer.timeout.connect(self._advance_play)
        # A two-sided cut's flip (2.0): play stops on it, and going on turns
        # the block over about the flip's line before the next setup plays.
        self._flip_timer = QTimer(self)
        self._flip_timer.setInterval(30)
        self._flip_timer.timeout.connect(self._flip_tick)
        self._flip_pending = False
        self._flip_step = 0
        self._flip_actor = None
        self._flip_axis = "y"

    # ------------------------------------------------------------------ toolbar build

    def _build_model_section(self) -> QWidget:
        w = QWidget()
        lay = QHBoxLayout(w)
        lay.setContentsMargins(0, 0, 0, 0); lay.setSpacing(4)

        self._stage_group = QButtonGroup(self)
        self._stage_group.setExclusive(True)
        self._stage_buttons: dict[str, QPushButton] = {}
        self._stage_icons: dict[str, tuple[QPushButton, str]] = {}
        for label, stage, icon_name, tip in self._STAGE_BUTTONS:
            b = QPushButton(); b.setFixedHeight(22); b.setFixedWidth(24)
            b.setIconSize(QSize(18, 18)); b.setCheckable(True); b.setEnabled(False)
            b.setToolTip(tip)
            b.clicked.connect(lambda _=False, s=stage: self.stage_changed.emit(s))
            self._stage_group.addButton(b)
            lay.addWidget(b)
            self._stage_buttons[stage] = b
            self._stage_icons[icon_name] = (b, label)
        self._stage_buttons["pockets"].setChecked(True)

        # Section tool (M7.13): a draggable cutting plane that slices the model so the
        # maker can read terrace heights + footing depths.
        self._section_btn = QPushButton()
        self._section_btn.setCheckable(True)
        self._section_btn.setFixedHeight(22)
        self._section_btn.setFixedWidth(24)
        self._section_btn.setIconSize(QSize(18, 18))
        self._section_btn.setEnabled(False)
        self._section_btn.setToolTip(
            "Section — slice the model with a draggable plane to inspect depths.")
        self._section_btn.toggled.connect(self._on_toggle_section)
        self._stage_icons["view-section"] = (self._section_btn, "Section")
        self._apply_stage_icons()
        lay.addSpacing(8)
        lay.addWidget(self._section_btn)

        # Display mode (Stage 2). Only meaningful once the model carries real
        # edges; with a raster mesh the edge set is empty and the edge-drawing
        # modes fall back to plain shading rather than drawing 396,000 triangle
        # borders, which is noise rather than a wireframe.
        #
        # Both solid kernels supply them now: the B-Rep its own topological
        # curves, the Manifold path its creases (`core.model.edges`). Only the
        # raster preview goes without.
        lay.addSpacing(8)
        self._display_combo = QComboBox()
        self._display_combo.setFixedHeight(22)
        self._display_combo.setToolTip(
            "Display mode — how the model is drawn.\n"
            "The edge modes draw the part's real edges, so they need a model\n"
            "that has some: either solid kernel does, the raster preview\n"
            "does not.")
        for label, value in self._DISPLAY_MODES:
            self._display_combo.addItem(label, value)
        self._display_combo.setCurrentIndex(
            [v for _, v in self._DISPLAY_MODES].index(self._display_mode))
        self._display_combo.currentIndexChanged.connect(self._on_display_mode)
        self._display_combo.setEnabled(False)
        lay.addWidget(self._display_combo)

        lay.addStretch()
        # A build in hand (C13 of 2026-12-05): the picture kept through a
        # rebuild is the part as it was, and only the status bar said so.
        self._build_lbl = QLabel("Building…"); self._build_lbl.setObjectName("hintLabel")
        self._build_lbl.setToolTip("The model is being built again; the picture is the "
                                   "part as it was until the new one lands.")
        self._build_lbl.setVisible(False)
        lay.addWidget(self._build_lbl)
        self._mesh_label = QLabel("No mesh"); self._mesh_label.setObjectName("hintLabel")
        lay.addWidget(self._mesh_label)
        return w

    def _build_sim_section(self) -> QWidget:
        w = QWidget()
        lay = QHBoxLayout(w)
        lay.setContentsMargins(0, 0, 0, 0); lay.setSpacing(4)

        self._chk_uncut = QCheckBox("Uncut"); self._chk_uncut.setChecked(True)
        self._chk_uncut.setToolTip("Highlight regions the toolpaths leave proud of the target")
        self._chk_gouge = QCheckBox("Gouge"); self._chk_gouge.setChecked(True)
        self._chk_gouge.setToolTip("Highlight regions cut below the target surface")
        self._chk_uncut.toggled.connect(self._refresh_colors)
        self._chk_gouge.toggled.connect(self._refresh_colors)
        lay.addWidget(self._chk_uncut); lay.addWidget(self._chk_gouge)
        # The solid stock at a pause (M21 §6.4): the walls and the undercuts a
        # top sheet cannot show. Offered when the cut has an undercut.
        self._chk_solid = QCheckBox("Solid"); self._chk_solid.setChecked(True)
        self._chk_solid.setToolTip(
            "At a pause and at the end, show the stock as a solid — its walls and "
            "any undercut, such as the lens groove's slot — instead of its top.")
        self._chk_solid.toggled.connect(self._on_solid_toggled)
        self._chk_solid.setVisible(False)
        lay.addWidget(self._chk_solid)

        # ---- playback scrubber (BUILDPLAN M7.12) — hidden until snapshots set ----
        self._play_btn = QPushButton("▶")
        # Sized + font-sized by the #playButton rules in style/theme.py — the
        # strip-scoped QSS shrinks ordinary buttons to 24-px camera squares,
        # which left the play glyph tiny. No setFixedSize here: QSS min-width /
        # min-height beat a fixed size in the stylesheet box model.
        self._play_btn.setObjectName("playButton")
        self._play_btn.setToolTip("Play / pause the cut, op by op")
        self._play_btn.clicked.connect(self._toggle_play)
        self._scrub = QSlider(Qt.Orientation.Horizontal)
        self._scrub.setToolTip("Scrub the cut to any op boundary")
        self._scrub.setMinimumWidth(120)
        self._scrub.setProperty("wheelFree", True)    # as the turntable's speed
        self._scrub.valueChanged.connect(self._on_scrub)
        self._step_label = QLabel(""); self._step_label.setObjectName("hintLabel")
        self._step_label.setMinimumWidth(96)
        lay.addSpacing(8)
        lay.addWidget(self._play_btn); lay.addWidget(self._scrub, 1)
        lay.addWidget(self._step_label)
        for wdg in (self._play_btn, self._scrub, self._step_label):
            wdg.setVisible(False)

        lay.addStretch()
        self._badge = QLabel(""); self._badge.setObjectName("hintLabel")
        lay.addWidget(self._badge)
        return w

    # ------------------------------------------------------------------ icons/theme

    def _apply_camera_icons(self) -> None:
        for icon_name, (btn, label) in self._cam_buttons.items():
            icon = icons_mod.themed_icon(icon_name, self._dark)
            if icon is not None:
                btn.setIcon(icon); btn.setText("")
            else:
                btn.setText(label)

    def _apply_stage_icons(self) -> None:
        for icon_name, (btn, label) in self._stage_icons.items():
            icon = icons_mod.themed_icon(icon_name, self._dark)
            if icon is not None:
                btn.setIcon(icon); btn.setText("")
            else:
                btn.setText(label)

    def set_dark_mode(self, dark: bool) -> None:
        self._dark = dark
        self._apply_camera_icons()
        self._apply_stage_icons()
        self._apply_turntable_icon()
        # Match the main toolbar's ToolSep tints (_style_toolbar_separators).
        self._strip_sep.set_color("#8d7030" if dark else "#383838")
        self.refresh_appearance()

    def refresh_appearance(self) -> None:
        """Re-pull the theme palette + light rig and re-draw the current scene
        in place, keeping the camera (dark-mode toggle / Preferences ▸
        Appearance). Safe before the plotter exists."""
        self._palette = theme.palette(self._dark)
        if self._plotter is None:
            return
        self._plotter.set_background(self._palette.canvas_bg)
        if self._mode == "model":
            self._render_model(reset_camera=False)
        else:
            self._render_sim(reset_camera=False)

    # ------------------------------------------------------------------ lighting

    def _flat_shaded(self) -> bool:
        return theme.lighting().get("rig") == "flat"

    def _apply_scene_lights(self) -> None:
        """Set the plotter's lights from the theme's rig (Preferences ▸
        Appearance): studio = VTK's default kit + the configurable key light
        (the shipped look); directional = the key light with only a dim
        headlight fill, for dramatic relief-reading shadows; flat = kit only
        (the primary surfaces render unlit via ``lighting=False``)."""
        import pyvista as pv

        cfg = theme.lighting()
        try:
            self._plotter.remove_all_lights()
        except Exception:
            pass
        if cfg["rig"] == "directional":
            self._plotter.add_light(pv.Light(
                position=theme.light_position(), focal_point=(0, 0, 0),
                intensity=max(0.1, float(cfg["intensity"]))))
            self._plotter.add_light(pv.Light(light_type="headlight",
                                             intensity=0.25))
            return
        try:
            self._plotter.enable_lightkit()
        except Exception:
            pass
        if cfg["rig"] == "studio":
            self._plotter.add_light(pv.Light(
                position=theme.light_position(), focal_point=(0, 0, 0),
                intensity=float(cfg["intensity"])))

    # ------------------------------------------------------------------ plotter

    def _keep_camera(self, bounds) -> bool:
        """Whether the camera survives this scene update: True when the new
        content covers roughly the last footprint — a param edit, stage step,
        or re-sim of the same part must NOT zoom the maker back out (the M13
        fine-tuning UX bug). A first show, or a different part (component tab
        switch: temple vs front), still resets. `bounds` = (x0, x1, y0, y1)."""
        prev, self._scene_bounds = self._scene_bounds, bounds
        if prev is None or bounds is None:
            return False
        px0, px1, py0, py1 = prev
        nx0, nx1, ny0, ny1 = bounds
        pd = float(np.hypot(px1 - px0, py1 - py0))
        nd = float(np.hypot(nx1 - nx0, ny1 - ny0))
        if pd <= 0.0 or nd <= 0.0:
            return False
        shift = float(np.hypot((nx0 + nx1 - px0 - px1) / 2.0,
                               (ny0 + ny1 - py0 - py1) / 2.0))
        tol = 0.25 * max(pd, nd)
        return abs(nd - pd) <= tol and shift <= tol

    def _camera_snapshot(self):
        """Full camera state (position / focal / up + parallel scale). PyVista's
        clear() + add_mesh auto-refits the camera distance even when our own
        reset is suppressed — orientation survived but the ZOOM still reset on
        every rebuild. Snapshot before clearing, restore after the adds."""
        try:
            cp = self._plotter.camera_position
            return ([tuple(cp[0]), tuple(cp[1]), tuple(cp[2])],
                    float(self._plotter.camera.parallel_scale))
        except Exception:
            return None

    def _camera_restore(self, snap) -> None:
        if snap is None:
            return
        try:
            self._plotter.camera_position = snap[0]
            self._plotter.camera.parallel_scale = snap[1]
        except Exception:
            pass

    def _ensure_plotter(self) -> bool:
        if self._plotter is not None:
            return True
        try:
            from pyvistaqt import QtInteractor
            self._plotter = QtInteractor(self)
            self._scene_bounds = None             # fresh GL context, default camera
            self._plotter.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
            # Lay the interactor out BEFORE any call that renders: a freshly
            # constructed QtInteractor has a 0×0 render window, and rendering
            # into it raises VTK's paired FRAMEBUFFER_INCOMPLETE_ATTACHMENT
            # errors (logged once per session, at the first Build 3D).
            self._layout.removeWidget(self._placeholder)
            self._placeholder.hide()
            self._layout.addWidget(self._plotter)
            self._layout.activate()               # size it now, not next event-loop pass
            self._plotter.set_background(self._palette.canvas_bg)
            # the sculpt drag reads the mouse before VTK's camera does
            self._plotter.installEventFilter(self)
            self._aa_pending = True               # AA renders immediately — defer
            self._enable_aa_if_sized()
            return True
        except Exception as exc:
            self._placeholder.setText(f"3D viewer unavailable:\n{exc}")
            return False

    def _enable_aa_if_sized(self) -> None:
        """`enable_anti_aliasing` triggers an immediate render, so it must wait
        until the viewport is visible with real pixels (the viewer may be built
        while another stack page / tab is current). Runs from _ensure_plotter
        and again from _safe_render until it succeeds once."""
        if not self._aa_pending or self._plotter is None:
            return
        if not self.isHidden() and self.width() > 1 and self.height() > 1:
            self._aa_pending = False
            try:
                self._plotter.enable_anti_aliasing()
            except Exception:
                pass

    def _safe_render(self) -> None:
        """Render only when this widget is the visible, non-zero-size stack page.
        Rendering a hidden or zero-size QtInteractor throws `wglMakeCurrent: handle
        invalid` / an incomplete-framebuffer error (e.g. a play tick during a view
        switch, minimize, or teardown)."""
        if (self._plotter is not None and not self.isHidden()
                and self.width() > 1 and self.height() > 1):
            self._enable_aa_if_sized()            # deferred from _ensure_plotter
            try:
                self._plotter.render()
            except Exception:
                pass

    def showEvent(self, event) -> None:
        """Re-render when this page becomes current — the QtInteractor loses its GL
        context while hidden (the first frame after a view switch is otherwise blank)."""
        super().showEvent(event)
        if self.turntable_active() and not self._turn_timer.isActive():
            self._turn_timer.start()
        self._safe_render()

    def hideEvent(self, event) -> None:
        """Pause playback when the viewer leaves the screen (a view switch / minimize
        / close): animating an invisible viewport renders into a zero-size buffer
        (incomplete-framebuffer noise) and wastes cycles.

        The turntable stops for the same reason and on the same terms — the button
        stays checked, so it picks up again in `showEvent` rather than making the
        maker re-arm it after every trip to the 2D view."""
        if self._play_timer.isActive():
            self._play_timer.stop()
            self._play_btn.setText("▶")
        self._turn_timer.stop()
        super().hideEvent(event)

    # ------------------------------------------------------------------ mode

    def mode(self) -> str:
        return self._mode

    def set_mode(self, mode: str) -> None:
        """Switch between the model and sim scenes in the *same* render window.

        Re-draws only when the mode actually changes; the new component's content
        is pushed right after via show_mesh/show_report, so a same-mode tab switch
        skips a redundant (and briefly stale) render."""
        if mode not in ("model", "sim") or mode == self._mode:
            self._mode = mode
            self._mode_stack.setCurrentIndex(0 if mode == "model" else 1)
            return
        self._mode = mode
        self._mode_stack.setCurrentIndex(0 if mode == "model" else 1)
        if mode == "model":
            self._render_model(reset_camera=False)
        else:
            self._clear_plane_widgets()           # drop the section plane in sim mode
            self._render_sim(reset_camera=False)

    # ------------------------------------------------------------------ model mode

    def set_stage_enabled(self, enabled: bool) -> None:
        for btn in self._stage_buttons.values():
            btn.setEnabled(enabled)
        self._section_btn.setEnabled(enabled)     # section needs a mesh too (M7.13)

    def set_stage(self, stage: str) -> None:
        btn = self._stage_buttons.get(stage)
        if btn is not None:
            btn.setChecked(True)

    def show_mesh(self, mesh, stock=None, core_guide=None, program_zero=None,
                  edges=None, stock_mesh=None, render: bool = True) -> None:
        """Cache a trimesh.Trimesh as the model scene and draw it if model mode is
        current. `stock`/`core_guide`/`program_zero` match the old Preview3D API.
        `render` off prepares the flat scene and draws nothing: the caller
        is about to draw the formed front or the draft over it (C9 of the
        2026-12-05 hunt: the flat drawn, then drawn over, at every build).

        `edges`: the model's **real** topological edges, as a list of (k, 3)
        polylines from `core.solid.tessellate`. Present only on the solid path.
        Without them the edge display modes have nothing honest to draw — a
        raster mesh's triangle borders are not edges of the frame — so they are
        disabled rather than shown drawing noise.
        """
        if not self._ensure_plotter():
            return
        if mesh is self._model_src and self._model_pv is not None:
            # the very mesh already held (a tab switch back, the push before
            # a flat part's rebuild): its picture is made, 0.3 s at 400
            # thousand triangles
            pv_mesh, verts = self._model_pv, self._model_verts
        else:
            pv_mesh, verts = self._polydata(mesh)
        faces = mesh.faces
        self._model_src, self._model_verts = mesh, verts
        # The surface a drag or a drop lands on belongs to this model: the
        # part without its embossing when it has any, else nothing (the model
        # itself is picked). Set here and nowhere else, so the last part's
        # can never stay under this one (the ghost of 2026-12-05).
        self._hold_sculpt_host((getattr(mesh, "metadata", None) or {}).get("sculpt_host"))

        self._model_edges = self._edges_polydata(edges)
        if not self._formed_on:
            self._sync_display_combo(self._model_edges is not None)

        self._model_pv = pv_mesh
        self._model_stock = stock
        # A pressed blank's slab (M25), drawn in place of the stock box.
        self._model_stock_mesh = (self._polydata(stock_mesh)[0] if stock_mesh is not None
                                  else None)
        self._model_core_guide = core_guide
        self._model_zero = tuple(program_zero) if program_zero is not None else None
        self._model_label_text = f"{len(verts):,} verts · {len(faces):,} tris"
        if edges:
            self._model_label_text += f" · {len(edges):,} edges"
        if not render:
            return
        keep = self._keep_camera(self._xy_bounds(verts))
        if self._mode == "model":
            self._render_model(reset_camera=not keep)
        else:
            self._mesh_label.setText(self._model_label_text)

    @staticmethod
    def _polydata(mesh, normals=None):
        """A trimesh as VTK polydata with split-crease normals, plus its
        float32 vertices (for the camera decision).

        With `normals` given (one per vertex, as the formed front supplies —
        `core.forming.tessellate` on why) they are used as they are and VTK
        computes none: the mesh already has its vertices split where the
        shading should break, and a formed crease is sharp at any angle.
        """
        import pyvista as pv

        verts = np.array(mesh.vertices, dtype=np.float32)
        faces = mesh.faces
        pv_faces = np.hstack([
            np.full((len(faces), 1), 3, dtype=np.int32), faces.astype(np.int32),
        ]).ravel()
        pv_mesh = pv.PolyData(verts, pv_faces)
        if normals is not None:
            pv_mesh.point_data.active_normals = np.asarray(normals, dtype=np.float32)
            return pv_mesh, verts
        # split sharp creases so smooth shading keeps the footing blends soft
        return pv_mesh.compute_normals(split_vertices=True, feature_angle=40.0), verts

    @staticmethod
    def _xy_bounds(verts):
        if not len(verts):
            return None
        return (float(verts[:, 0].min()), float(verts[:, 0].max()),
                float(verts[:, 1].min()), float(verts[:, 1].max()))

    def _sync_display_combo(self, has_edges: bool) -> None:
        """The edge display modes need a model with edges; without them the
        combo is disabled and pinned to Shaded rather than drawing noise."""
        self._display_combo.setEnabled(has_edges)
        want = self._display_choice if has_edges else "shaded"
        if self._display_mode != want:
            self._display_mode = want
            self._display_combo.blockSignals(True)
            self._display_combo.setCurrentIndex(
                [v for _, v in self._DISPLAY_MODES].index(want))
            self._display_combo.blockSignals(False)

    # ------------------------------------------------------- formed front (M18)

    @property
    def formed_active(self) -> bool:
        return self._formed_on

    def show_formed(self, mesh, edges=None, badge: str = "",
                    ghost: bool = False, normals=None) -> None:
        """Draw the formed front in place of the flat model (BUILDPLAN M18).

        Simply another mesh, so every display mode, camera preset, the section
        plane and the turntable keep working. The stock ghost and the program
        zero are *not* drawn: they belong to the flat part on the fixture, and
        drawing them under a bent front would assert something false. The
        strip label carries `badge` — the press and the numbers — instead of
        the triangle count. `ghost` draws the flat part translucent beneath.
        `normals`, when given, are drawn with instead of computed (see
        `_polydata`).

        The flat scene's cache is left exactly as `show_mesh` set it, which is
        what makes `show_flat` instant.
        """
        if not self._ensure_plotter():
            return
        pv_mesh, verts = self._polydata(mesh, normals)
        self._formed_pv = pv_mesh
        self._formed_edges = self._edges_polydata(edges)
        self._formed_badge = badge or "FORMED"
        self._formed_ghost = bool(ghost)
        self._formed_on = True
        self._sync_display_combo(self._formed_edges is not None)
        keep = self._keep_camera(self._xy_bounds(verts))
        if self._mode == "model":
            self._render_model(reset_camera=not keep)
        else:
            self._mesh_label.setText(self._formed_badge)

    def set_building(self, on: bool) -> None:
        """Say beside the picture's label that a build is in hand. A label,
        not a render: the picture stays as it is."""
        self._build_lbl.setVisible(bool(on))

    def set_formed_ghost(self, on: bool) -> None:
        """Toggle the translucent flat part under the formed one, live."""
        self._formed_ghost = bool(on)
        if self._formed_on and self._mode == "model":
            self._render_model(reset_camera=False)

    def show_flat(self) -> None:
        """Back to the flat model, from cache, with nothing rebuilt."""
        if not self._formed_on:
            return
        self._formed_on = False
        self._formed_pv = None
        self._formed_edges = None
        self._formed_badge = ""
        self._sync_display_combo(self._model_edges is not None)
        if self._mode == "model" and self._plotter is not None:
            self._render_model(reset_camera=False)

    @staticmethod
    def _edges_polydata(edges):
        """A VTK line set from `core.solid.tessellate`'s edge polylines.

        One polyline per topological edge, kept whole rather than exploded into
        segments so VTK draws each edge as a single continuous line.
        """
        if not edges:
            return None
        import pyvista as pv

        pts, cells, offset = [], [], 0
        for poly in edges:
            n = len(poly)
            if n < 2:
                continue
            pts.append(np.asarray(poly, dtype=np.float32))
            cells.append(np.concatenate(([n], np.arange(offset, offset + n))))
            offset += n
        if not pts:
            return None
        return pv.PolyData(np.vstack(pts),
                           lines=np.concatenate(cells).astype(np.int32))

    def _on_display_mode(self, index: int) -> None:
        value = self._display_combo.itemData(index)
        self._display_choice = value              # the maker's, or the window's for them
        if value == self._display_mode:
            return
        self._display_mode = value
        if self._mode == "model":
            self._render_model(reset_camera=False)

    def display_mode(self) -> str:
        return self._display_mode

    def set_display_mode(self, value: str) -> None:
        values = [v for _, v in self._DISPLAY_MODES]
        if value not in values:
            return
        self._display_choice = value
        self._display_combo.setCurrentIndex(values.index(value))

    def _render_model(self, reset_camera: bool) -> None:
        # A bare mode switch must not eagerly create a GL context — only re-draw an
        # existing plotter. The plotter is created on demand by show_mesh/show_report.
        if self._plotter is None:
            return
        import pyvista as pv

        cam = None if reset_camera else self._camera_snapshot()
        self._plotter.clear()
        self._clear_plane_widgets()
        self._zero_actors = []
        # the cleared scene has no model and no overlay to pick until they
        # are added again below (the formed view adds neither: a sculpt is
        # placed on the flat front)
        self._model_actor = None
        self._sculpt_actor = None
        self._sculpt_host_actor = None
        # The formed front (M18) stands in for the flat model wholesale: same
        # surface and edge drawing, no stock, no guide, no datum, its own label.
        formed = self._formed_on and self._formed_pv is not None
        scene_pv = self._formed_pv if formed else self._model_pv
        scene_edges = self._formed_edges if formed else self._model_edges
        if scene_pv is None:
            self._mesh_label.setText("No mesh")
            self._safe_render()
            return

        lit = not self._flat_shaded()
        mode = self._display_mode if scene_edges is not None else "shaded"
        lit = lit and mode != "wireframe"
        mesh_kwargs = dict(
            color=self._palette.mesh_surface, smooth_shading=True,
            show_edges=False, lighting=lit, specular=0.3 if lit else 0.0,
            specular_power=20)
        if mode == "shaded_hidden":
            # Translucent, so the lines behind the surface come through: this is
            # the "visible and invisible edges" reading. Depth testing does the
            # occlusion work either way — nothing here classifies edges.
            mesh_kwargs["opacity"] = 0.35
        sectioned = False
        if self._section_on:
            # a draggable clip plane carves the model live so the maker can inspect the
            # interior profile (M7.13); fall back to the full mesh if the widget fails
            try:
                self._plotter.add_mesh_clip_plane(
                    scene_pv, normal="x", invert=False,
                    widget_color=self._palette.measure, **mesh_kwargs)
                sectioned = True
            except Exception:
                sectioned = False
        self._model_actor = None
        if not sectioned and mode != "wireframe":
            self._model_actor = self._plotter.add_mesh(scene_pv, name="model", **mesh_kwargs)
        if mode != "shaded" and scene_edges is not None:
            self._plotter.add_mesh(
                scene_edges, color=self._palette.mesh_edge,
                line_width=1.6, lighting=False, render_lines_as_tubes=False,
                pickable=False)
        self._apply_scene_lights()

        if formed:
            if self._formed_ghost and self._model_pv is not None:
                self._plotter.add_mesh(
                    self._model_pv, color=self._palette.stock_ghost,
                    opacity=0.22, lighting=False, pickable=False)
            if reset_camera:
                self._plotter.reset_camera(render=False)
            else:
                self._camera_restore(cam)
            self._safe_render()
            self._mesh_label.setText(self._formed_badge)
            return

        stock = self._model_stock
        self._add_stock_actors()
        self._draw_program_zero(self._model_zero, stock, render=False)
        self._add_sculpt_host()
        self._add_sculpt_overlay()
        if reset_camera:
            self._plotter.reset_camera(render=False)
        else:
            self._camera_restore(cam)
        self._safe_render()
        self._mesh_label.setText(self._model_label_text)

    def _add_stock_actors(self) -> None:
        """The stock ghost (the blank's boxes, or a pressed blank's slab) and
        the core guide, as `_stock_actors`, so a stock change can replace
        them alone (`set_stock`)."""
        import pyvista as pv

        self._stock_actors = []
        add = lambda *a, **k: self._stock_actors.append(self._plotter.add_mesh(*a, **k))  # noqa: E731
        stock = self._model_stock
        stock_mesh = getattr(self, "_model_stock_mesh", None)
        if stock_mesh is not None:
            add(stock_mesh, color=self._palette.stock_ghost, opacity=0.18,
                lighting=False, pickable=False)
            add(stock_mesh.extract_feature_edges(feature_angle=30.0),
                color=self._palette.stock_ghost, line_width=1, pickable=False)
        elif stock is not None:
            half_l = stock.blank_length_mm / 2.0
            half_w = stock.blank_width_mm / 2.0
            boxes = [pv.Box(bounds=(
                -half_l, half_l, -half_w, half_w, 0.0, stock.blank_thickness_mm))]
            if (stock.use_pad_block and stock.pad_block_length_mm > 0
                    and stock.pad_block_width_mm > 0
                    and stock.pad_block_thickness_mm > 0):
                half_pl = stock.pad_block_length_mm / 2.0
                half_pw = stock.pad_block_width_mm / 2.0
                dx, dy = stock.pad_block_dx_mm, stock.pad_block_dy_mm
                boxes.append(pv.Box(bounds=(
                    dx - half_pl, dx + half_pl, dy - half_pw, dy + half_pw,
                    stock.blank_thickness_mm, stock.total_pad_height_mm)))
            for b in boxes:
                add(b.extract_all_edges(), color=self._palette.stock_ghost, line_width=1)

        if self._model_core_guide is not None and stock is not None:
            x0, y0, x1, y1 = self._model_core_guide
            zc = stock.blank_thickness_mm / 2.0
            half_h = min(0.8, stock.blank_thickness_mm / 3.0)
            add(pv.Box(bounds=(x0, x1, y0, y1, zc - half_h, zc + half_h)),
                color="#7a7a7a", opacity=0.45, show_edges=True, edge_color="#555555")

    def set_stock(self, stock, stock_mesh=None, program_zero=...) -> None:
        """The stock changed: its ghost and the datum on it are redrawn, the
        model left where it is, one render (C6 of the 2026-12-05 hunt: the
        whole scene redrawn to move a box, 49 ms a step on a front). Under a
        formed front, where no stock is drawn, it is kept for the flat."""
        self._model_stock = stock
        self._model_stock_mesh = (self._polydata(stock_mesh)[0] if stock_mesh is not None
                                  else None)
        if program_zero is not ...:                           # None: no datum to draw
            self._model_zero = tuple(program_zero) if program_zero is not None else None
        if (self._plotter is None or self._mode != "model" or self._formed_on
                or self._model_pv is None):
            return
        for a in self._stock_actors:
            try:
                self._plotter.remove_actor(a, reset_camera=False, render=False)
            except Exception:                                    # noqa: BLE001
                pass
        self._add_stock_actors()
        self._draw_program_zero(self._model_zero, stock, render=False)
        self._safe_render()

    # ------------------------------------------- sculpt overlay (M22, redone 2026-11-01)

    def show_sculpt_overlay(self, mesh, anchor, preview, commit, pose=None,
                            face=None) -> None:
        """The placed sculpt drawn translucent over the model, and a drag that
        slides it over the frame (BUILDPLAN §7.8).

        `mesh` is the sculpt as a trimesh and `anchor` its mount point in
        the world (where its leading face meets the surface). With `pose`,
        a 4 x 4, `mesh` is the source as it was read and the picture is
        drawn under that matrix: the picture is prepared once a source and
        only the matrix changes when the sculpt moves, turns or is sized
        (0.45 s a change on a large relief before, 2026-12-05). Without it
        `mesh` is the sculpt already placed.

        A left press on the overlay starts a drag, and VTK's camera does not
        see it; at every move the cursor's ray is cast on the model, and
        `preview(point, normal, offset)` — the host surface under the
        cursor, its outward normal there, and the anchor's offset from the
        grabbed point at the press — returns the 4 x 4 that carries the
        sculpt from where it sits to where the cursor has it, the caller's
        own placement arithmetic. Where the button goes up on the model,
        `commit(point, normal, offset)` is called once; the caller re-places
        the sculpt, rebuilds, and calls this again with the new placement,
        so the overlay rides along. A press beside the overlay turns the
        camera as before.

        `face`, ``posterior`` or ``anterior``, keeps the drag to that face:
        the cursor's ray is followed through the part to where it crosses a
        surface turned that way (`_pick_on_face`), so the sculpt stays on
        its face seen from either side, and the walls it passes over are not
        landed on. Otherwise (the rim) the surface seen under the cursor is
        handed on.
        """
        if not self._ensure_plotter():
            return
        prepared = self._sculpt_prepared
        if prepared is None or prepared[0] is not mesh:
            prepared = self._sculpt_prepared = (mesh, self._polydata(mesh)[0])
        fresh = self._sculpt_pv is not prepared[1] or self._sculpt_actor is None
        if fresh:
            self.clear_sculpt_overlay()
        self._sculpt_pv = prepared[1]
        self._sculpt_pose = (None if pose is None
                             else np.array(pose, dtype=float).reshape(4, 4))
        self._sculpt_anchor = np.asarray(anchor, dtype=float).reshape(3)
        self._sculpt_preview = preview
        self._sculpt_commit = commit
        self._sculpt_face = face if face in ("posterior", "anterior") else None
        if fresh:
            self._add_sculpt_overlay()
        else:
            self._pose_sculpt_overlay()
        self._safe_render()

    def set_sculpt_host(self, mesh) -> None:
        """The frame's surface without its sculpts (a trimesh, or None): what
        the overlay drag and a drop pick on, so a short move never lands on
        the sculpt's own copy in the baked model. Drawn all but transparent:
        VTK's pickers skip an actor at opacity 0, and the eye cannot tell
        1 % on a surface the model already covers.

        `show_mesh` sets it from the model's own `metadata["sculpt_host"]`,
        which is the way it should arrive; this is for a caller with a
        surface and no model to show."""
        if mesh is not None and not self._ensure_plotter():
            return
        self._hold_sculpt_host(mesh)
        if mesh is None:
            if self._plotter is not None:
                try:
                    self._plotter.remove_actor("sculptHost", render=False)
                except Exception:                           # noqa: BLE001
                    pass
            return
        self._add_sculpt_host()

    def _hold_sculpt_host(self, mesh) -> None:
        """Keep `mesh` (or nothing) as the pick surface; the scene's next
        render draws it. The same trimesh as last time keeps its picture: a
        rebuild on a kept frame hands the same surface on."""
        if mesh is None:
            self._sculpt_host_pv = None
            self._sculpt_host_src = None
            self._sculpt_host_actor = None
            return
        if mesh is not self._sculpt_host_src or self._sculpt_host_pv is None:
            self._sculpt_host_pv, _ = self._polydata(mesh)
            self._sculpt_host_src = mesh

    def _add_sculpt_host(self) -> None:
        if self._plotter is None or self._sculpt_host_pv is None:
            return
        try:
            self._plotter.remove_actor("sculptHost", render=False)
        except Exception:                                   # noqa: BLE001
            pass
        try:
            self._sculpt_host_actor = self._plotter.add_mesh(
                self._sculpt_host_pv, name="sculptHost", opacity=0.01, pickable=True,
                lighting=False)
        except Exception:                                   # noqa: BLE001
            self._sculpt_host_actor = None

    def _pick_host(self):
        """What a surface pick reads: the sculpt-free host when there is
        one, else the model."""
        return self._sculpt_host_actor if self._sculpt_host_actor is not None else self._model_actor

    def _add_sculpt_overlay(self) -> None:
        if self._plotter is None or self._sculpt_pv is None:
            return
        try:
            self._sculpt_actor = self._plotter.add_mesh(
                self._sculpt_pv, name="sculptHandle", color=self._palette.measure,
                opacity=0.45, smooth_shading=True, pickable=True)
        except Exception:                                   # noqa: BLE001
            self._sculpt_actor = None
        self._pose_sculpt_overlay()

    def _pose_sculpt_overlay(self, move=None) -> None:
        """Draw the overlay under its pose, after `move` (the drag's 4 x 4
        from where the sculpt sits) when there is one."""
        if self._sculpt_actor is None:
            return
        M = np.eye(4) if self._sculpt_pose is None else self._sculpt_pose
        if move is not None:
            M = np.asarray(move, dtype=float).reshape(4, 4) @ M
        try:
            self._sculpt_actor.user_matrix = M
        except Exception:                                   # noqa: BLE001
            pass

    def clear_sculpt_overlay(self) -> None:
        """Take the overlay down (the sculpt is baked, or the maker is done
        moving it); a drag in flight is dropped. The prepared picture is
        kept for the next time this source is shown."""
        self._sculpt_pv = None
        self._sculpt_actor = None
        self._sculpt_pose = None
        self._sculpt_anchor = None
        self._sculpt_preview = None
        self._sculpt_commit = None
        self._sculpt_face = None
        self._end_sculpt_drag()
        if self._plotter is not None:
            try:
                self._plotter.remove_actor("sculptHandle", render=False)
            except Exception:                               # noqa: BLE001
                pass

    @property
    def sculpt_overlay_active(self) -> bool:
        return self._sculpt_pv is not None


    def _display_xy(self, pos) -> tuple[float, float]:
        """VTK display coordinates of a point of the plotter widget (Qt's
        origin is the top left, VTK's the bottom left; HiDPI scales both)."""
        try:
            ratio = float(self._plotter.devicePixelRatioF())
        except Exception:                                   # noqa: BLE001
            ratio = 1.0
        h = self._plotter.height()
        return float(pos.x()) * ratio, float(h - pos.y() - 1) * ratio

    def _locator(self, actor):
        """A static cell locator on the actor's polydata, built once, so a
        pick on a 200k-triangle model costs a tree walk, not a sweep."""
        try:
            data = actor.mapper.dataset if hasattr(actor, "mapper") else actor.GetMapper().GetInput()
        except Exception:                                   # noqa: BLE001
            return None
        key = id(data)
        cached = self._locators.get(key)
        if cached is not None and cached[1] is data:        # the same polydata, not a reused id
            return cached[0]
        try:
            import vtk
            loc = vtk.vtkStaticCellLocator()
            loc.SetDataSet(data)
            loc.BuildLocator()
        except Exception:                                   # noqa: BLE001
            return None
        if len(self._locators) > 4:
            self._locators.clear()
        self._locators[key] = (loc, data)
        return loc

    def _pick(self, x: float, y: float, actors) -> tuple | None:
        """The nearest surface point of `actors` under VTK display point
        (x, y): (point, outward unit normal, actor), or None when the ray
        misses them all. A cell picker restricted to the list, so the
        overlay never hides the model it is dragged over."""
        if self._plotter is None:
            return None
        actors = [a for a in actors if a is not None]
        if not actors:
            return None
        try:
            import vtk
            picker = vtk.vtkCellPicker()
            picker.SetTolerance(0.0005)
            picker.PickFromListOn()
            for a in actors:
                picker.AddPickList(a)
                loc = self._locator(a)
                if loc is not None:
                    picker.AddLocator(loc)
            picker.Pick(float(x), float(y), 0.0, self._plotter.renderer)
            if picker.GetCellId() < 0:
                return None
            p = np.asarray(picker.GetPickPosition(), dtype=float)
            n = np.asarray(picker.GetPickNormal(), dtype=float)
            if not np.all(np.isfinite(n)) or np.linalg.norm(n) < 1e-9:
                n = np.array([0.0, 0.0, 1.0])
            n = n / np.linalg.norm(n)
            # outward is toward the eye: the face the ray hit is the one seen
            try:
                eye = np.asarray(self._plotter.camera.position, dtype=float)
                if float(n @ (eye - p)) < 0:
                    n = -n
            except Exception:                               # noqa: BLE001
                pass
            return p, n, picker.GetActor()
        except Exception:                                   # noqa: BLE001
            return None

    def _cursor_ray(self, x: float, y: float):
        """The cursor's ray in the world, as its two ends: VTK display point
        (x, y) on the near plane and on the far plane. None before a camera."""
        try:
            ren = self._plotter.renderer
            ends = []
            for depth in (0.0, 1.0):
                ren.SetDisplayPoint(float(x), float(y), depth)
                ren.DisplayToWorld()
                w = np.asarray(ren.GetWorldPoint(), dtype=float)
                if abs(w[3]) < 1e-12:
                    return None
                ends.append(w[:3] / w[3])
            return ends[0], ends[1]
        except Exception:                                   # noqa: BLE001
            return None

    @staticmethod
    def _face_crossing(data, locator, p1, p2, face: str):
        """Where the segment p1 → p2 first crosses a surface of `data` turned
        to `face`: outward normal up (more than half) for ``posterior``, down
        for ``anterior``. Every crossing counts, seen or behind the part:
        from above, the ray into a front comes out through its anterior.
        (point, outward unit normal), or None when it crosses none.

        The normals are the polydata's cell normals (`_polydata` computes
        them, outward on a closed model); a triangle without them is read
        from its corners."""
        import vtk
        p1 = np.asarray(p1, dtype=float)
        p2 = np.asarray(p2, dtype=float)
        pts, ids = vtk.vtkPoints(), vtk.vtkIdList()
        locator.IntersectWithLine(p1, p2, 0.0, pts, ids, None)
        try:
            normals = np.asarray(data.cell_data["Normals"], dtype=float)
        except Exception:                                   # noqa: BLE001
            normals = None
        want = 1.0 if face == "posterior" else -1.0
        along = p2 - p1
        best = None
        for i in range(ids.GetNumberOfIds()):
            cid = ids.GetId(i)
            if normals is not None and cid < len(normals):
                n = normals[cid]
            else:
                c = np.asarray([data.GetPoint(data.GetCell(cid).GetPointId(k))
                                for k in range(3)], dtype=float)
                n = np.cross(c[1] - c[0], c[2] - c[0])
            length = float(np.linalg.norm(n))
            if length < 1e-12 or want * n[2] / length <= 0.5:
                continue
            p = np.asarray(pts.GetPoint(i), dtype=float)
            t = float((p - p1) @ along)
            if best is None or t < best[0]:
                best = (t, p, n / length)
        return None if best is None else (best[1], best[2])

    def _pick_on_face(self, x: float, y: float, actor, face: str) -> tuple | None:
        """The surface point of `actor` on `face` under VTK display point
        (x, y), seen or behind the part (`_face_crossing`): (point, outward
        unit normal, actor), or None. What a drag reads when the sculpt
        keeps to its face (the maker's report of 2026-12-06: a sculpt set to
        the anterior went back to the posterior in the view from above, and
        hopped onto the lens walls seen from below at a slant)."""
        if self._plotter is None or actor is None:
            return None
        ray = self._cursor_ray(x, y)
        loc = self._locator(actor)
        if ray is None or loc is None:
            return None
        try:
            data = actor.mapper.dataset if hasattr(actor, "mapper") else actor.GetMapper().GetInput()
            m = actor.GetMatrix()
            M = np.array([[m.GetElement(i, j) for j in range(4)] for i in range(4)])
        except Exception:                                   # noqa: BLE001
            return None
        p1, p2 = ray
        moved = not np.allclose(M, np.eye(4))
        if moved:                                   # the host is never moved; read it anyway
            Mi = np.linalg.inv(M)
            p1, p2 = ((Mi @ np.append(p, 1.0))[:3] for p in (p1, p2))
        try:
            hit = self._face_crossing(data, loc, p1, p2, face)
        except Exception:                                   # noqa: BLE001
            return None
        if hit is None:
            return None
        p, n = hit
        if moved:
            p = (M @ np.append(p, 1.0))[:3]
            n = np.linalg.inv(M[:3, :3]).T @ n
            n = n / np.linalg.norm(n)
        return p, n, actor

    def pick_surface(self, pos):
        """The model's surface under `pos` (a QPoint in this widget's
        coordinates): (point, outward normal), or None off the model or
        before a model is drawn. What a dropped STL lands under."""
        if self._plotter is None or self._pick_host() is None:
            return None
        local = self._plotter.mapFrom(self, pos)
        if not self._plotter.rect().contains(local):
            return None
        hit = self._pick(*self._display_xy(local), [self._pick_host()])
        return None if hit is None else (hit[0], hit[1])

    def _end_sculpt_drag(self) -> None:
        self._sculpt_drag = None
        if self._plotter is not None:
            try:
                self._plotter.unsetCursor()
            except Exception:                               # noqa: BLE001
                pass

    def eventFilter(self, obj, event) -> bool:              # noqa: N802 (Qt)
        """The sculpt drag, ahead of VTK's camera: a press on the overlay
        takes the mouse until the release; a move with the button down
        slides the overlay to the surface under the cursor, on the face it
        keeps to when it has one (`show_sculpt_overlay`); the release on the
        model commits. Anything else passes through."""
        if obj is not self._plotter or self._sculpt_pv is None or self._sculpt_actor is None:
            return super().eventFilter(obj, event)
        t = event.type()
        if t == QEvent.Type.MouseButtonPress:
            if event.button() != Qt.MouseButton.LeftButton:
                return super().eventFilter(obj, event)
            pos = event.position().toPoint()
            hit = self._pick(*self._display_xy(pos), [self._sculpt_actor])
            if hit is None:
                return super().eventFilter(obj, event)
            anchor = self._sculpt_anchor if self._sculpt_anchor is not None else hit[0]
            self._sculpt_drag = {"offset": anchor - hit[0], "last": None}
            try:
                self._plotter.setCursor(Qt.CursorShape.ClosedHandCursor)
            except Exception:                               # noqa: BLE001
                pass
            return True
        if t == QEvent.Type.MouseMove:
            pos = event.position().toPoint()
            if self._sculpt_drag is None:
                # hover: an open hand over the overlay says it can be dragged
                over = self._pick(*self._display_xy(pos), [self._sculpt_actor]) is not None
                try:
                    if over:
                        self._plotter.setCursor(Qt.CursorShape.OpenHandCursor)
                    else:
                        self._plotter.unsetCursor()
                except Exception:                           # noqa: BLE001
                    pass
                return super().eventFilter(obj, event)
            if self._sculpt_face is not None:
                hit = self._pick_on_face(*self._display_xy(pos), self._pick_host(),
                                         self._sculpt_face)
            else:
                hit = self._pick(*self._display_xy(pos), [self._pick_host()])
            if hit is not None and self._sculpt_preview is not None:
                point, normal, _ = hit
                offset = self._sculpt_drag["offset"]
                try:
                    M = self._sculpt_preview(point, normal, offset)
                except Exception:                           # noqa: BLE001
                    M = None
                if M is not None:
                    self._pose_sculpt_overlay(M)
                    self._sculpt_drag["last"] = (point, normal, offset)
                    self._safe_render()
            return True
        if t == QEvent.Type.MouseButtonRelease and self._sculpt_drag is not None:
            last = self._sculpt_drag.get("last")
            commit = self._sculpt_commit
            self._end_sculpt_drag()
            if last is not None and commit is not None:
                commit(*last)
            return True
        return super().eventFilter(obj, event)

    # -------------------------------------------------------- section (M7.13)
    def _on_toggle_section(self, on: bool) -> None:
        self._section_on = bool(on)
        if self._mode == "model":
            self._render_model(reset_camera=False)

    def clear_section(self) -> None:
        """Turn the section plane off (e.g. on a component / view switch)."""
        if self._section_btn.isChecked():
            self._section_btn.setChecked(False)   # fires _on_toggle_section → re-render
        else:
            self._section_on = False
            self._clear_plane_widgets()

    def _clear_plane_widgets(self) -> None:
        if self._plotter is not None and hasattr(self._plotter, "clear_plane_widgets"):
            try:
                self._plotter.clear_plane_widgets()
            except Exception:
                pass

    def _axis_length(self, stock) -> float:
        if stock is not None:
            return max(8.0, min(stock.blank_length_mm, stock.blank_width_mm) * 0.18)
        return 12.0

    def _draw_program_zero(self, point, stock=None, render: bool = True) -> None:
        """(Re)draw the program-zero axis triad at `point` (design-frame x,y,z) —
        +X red, +Y green, +Z blue, plus a sphere + 'G54 zero' label. Never resets
        the camera, so it updates live on a sidebar change. `render` off when
        the caller renders the scene after (`_render_model`): the scene was
        rendered twice for every show (C6)."""
        if self._plotter is None:
            return
        import pyvista as pv

        for a in self._zero_actors:
            try:
                self._plotter.remove_actor(a, reset_camera=False, render=False)
            except Exception:
                pass
        self._zero_actors = []
        self._zero_xyz = tuple(point) if point is not None else None
        if point is None or self._formed_on:
            # A datum belongs to the flat part on the fixture; under a formed
            # front it would assert something false (M18).
            if render:
                self._safe_render()
            return

        x, y, z = point
        length = self._axis_length(stock)
        for (dx, dy, dz), color in (((length, 0, 0), "#d83a3a"),
                                    ((0, length, 0), "#3aa83a"),
                                    ((0, 0, length), "#3a6ed8")):
            self._zero_actors.append(self._plotter.add_mesh(
                pv.Line((x, y, z), (x + dx, y + dy, z + dz)),
                color=color, line_width=4, reset_camera=False))
        self._zero_actors.append(self._plotter.add_mesh(
            pv.Sphere(radius=length * 0.09, center=(x, y, z)),
            color="#222222", reset_camera=False))
        try:
            self._zero_actors.append(self._plotter.add_point_labels(
                [(x, y, z)], ["G54 zero"], font_size=11, point_size=1,
                text_color=self._palette.annotation, shape=None,
                reset_camera=False, render=False))
        except Exception:
            pass
        if render:
            self._safe_render()

    def set_program_zero(self, point, stock=None) -> None:
        """Live-update the datum triad (sidebar change) without reloading the mesh.
        Only meaningful in model mode; the cached value is kept for the next render."""
        self._model_zero = tuple(point) if point is not None else None
        self._model_stock = stock if stock is not None else self._model_stock
        if self._mode == "model" and self._model_pv is not None:
            self._draw_program_zero(self._model_zero, self._model_stock)

    # ------------------------------------------------------------------ sim mode

    def show_report(self, report) -> None:
        """Cache a core.sim.CutReport as the sim scene and draw it if sim mode is
        current (matches the old CutSimView API). Resets any playback scrubber —
        a fresh report (e.g. the whole-bed sim) has no per-op sequence until
        ``set_playback`` provides one."""
        self._report = report
        self._reset_playback()
        status = report.status()
        text, color = _BADGE.get(status, ("", "#888"))
        c = report.completeness
        self._badge.setText(f"{text} — {100 * (1 - c.uncut_fraction):.1f}% reached")
        self._badge.setStyleSheet(f"color: {color}; font-weight: 600;")
        if not self._ensure_plotter():
            return
        self._sim_inside = np.isfinite(report.target)
        self._sim_mesh = self._floor_polydata(report.floor)
        rows, cols = report.floor.shape
        ox, oy = report.origin
        keep = self._keep_camera((ox, ox + cols * report.resolution,
                                  oy, oy + rows * report.resolution))
        if self._mode == "sim":
            self._render_sim(reset_camera=not keep)

    def _floor_polydata(self, floor):
        """Triangulate an achieved-floor grid into a pv.PolyData (body cells only),
        using the cached `report.origin/resolution` + the inside mask. Shared by the
        final report and every playback snapshot (BUILDPLAN M7.12)."""
        import pyvista as pv
        inside = self._sim_inside
        rows, cols = floor.shape
        ox, oy = self._report.origin
        res = self._report.resolution
        xs = ox + np.arange(cols) * res
        ys = oy + np.arange(rows) * res
        X, Y = np.meshgrid(xs, ys)
        pts = np.column_stack([X.ravel(), Y.ravel(), floor.ravel()]).astype(np.float32)

        idx = np.arange(rows * cols).reshape(rows, cols)
        c00 = idx[:-1, :-1]; c10 = idx[1:, :-1]; c01 = idx[:-1, 1:]; c11 = idx[1:, 1:]
        quad_ok = (inside[:-1, :-1] & inside[1:, :-1] &
                   inside[:-1, 1:] & inside[1:, 1:])
        q = quad_ok.ravel()
        tris = np.empty((quad_ok.sum() * 2, 4), dtype=np.int64)
        a, b, c2, d = c00.ravel()[q], c10.ravel()[q], c11.ravel()[q], c01.ravel()[q]
        tris[0::2] = np.column_stack([np.full(a.shape, 3), a, b, c2])
        tris[1::2] = np.column_stack([np.full(a.shape, 3), a, c2, d])
        return pv.PolyData(pts, tris.ravel())

    def _render_sim(self, reset_camera: bool) -> None:
        # Like _render_model: a bare mode switch never creates the GL context.
        if self._plotter is None:
            return
        # A removal playback (single-component) renders the volumetric block; a bare
        # report (bed sim) renders the floor sheet. On a model→sim switch the plotter
        # was cleared, so rebuild the block actors before re-carving to the cursor.
        if self._plan is not None:
            self._build_block_scene(self._plan)
            self._render_pos(self._play_pos, reset_camera=reset_camera, solid=True)
            return
        if self._sim_mesh is None or self._report is None:
            self._plotter.clear()
            self._safe_render()
            return
        cam = None if reset_camera else self._camera_snapshot()
        self._apply_sim_colors()
        if reset_camera:
            self._plotter.reset_camera(render=False)
        else:
            self._camera_restore(cam)
        self._safe_render()

    def _apply_sim_colors(self) -> None:
        rep = self._report
        n = self._sim_mesh.n_points
        base = np.array(_hex_rgb(self._palette.mesh_surface))
        rgb = np.tile(base, (n, 1))
        if self._chk_uncut.isChecked():
            rgb[rep.completeness.uncut_mask.ravel()] = _UNCUT_RGB
        if self._chk_gouge.isChecked():
            rgb[rep.gouge.gouge_mask.ravel()] = _GOUGE_RGB
        self._sim_mesh["colors"] = (rgb * 255).astype(np.uint8)
        self._plotter.clear()
        self._plotter.add_mesh(self._sim_mesh, scalars="colors", rgb=True,
                               smooth_shading=False, show_edges=False,
                               lighting=not self._flat_shaded())
        self._apply_scene_lights()

    def _refresh_colors(self) -> None:
        """Uncut/Gouge toggle — the floor-sheet view (bed sim) only; the volumetric
        block carries no uncut/gouge tint in v1."""
        if (self._plotter is None or self._mode != "sim" or self._sim_mesh is None
                or self._report is None or self._plan is not None):
            return
        self._apply_sim_colors()
        self._safe_render()

    # ------------------------------------------------------------------ removal playback (M7.12.1)

    def set_plan(self, plan) -> None:
        """Render the cut as a solid stock block carved along the exact toolpath
        (BUILDPLAN M7.12). `plan` is a `core.sim.RemovalPlan` — the full densified
        positions + sparse keyframes. Playing stamps the material **up to the tool's
        position**, so the tool and the removal stay in sync; scrubbing recomputes the
        floor from the nearest keyframe. None/empty hides the scrubber."""
        self._reset_playback()
        if plan is None or plan.n_positions == 0 or not self._ensure_plotter():
            return
        from guildmodel.core.sim.playback import plan_final_floor
        self._plan = plan
        self._floor = plan_final_floor(plan)          # the fully-cut floor (rest state)
        self._chk_uncut.setVisible(False)             # the block has no uncut/gouge tint
        self._chk_gouge.setVisible(False)
        has_under = bool(getattr(plan, "has_undercut", lambda: False)())
        self._chk_solid.setVisible(has_under)
        last = plan.n_positions
        self._play_idx = last
        self._play_pos = float(last)
        # advance so the whole cut plays in ~8 s at 60 fps (smoother + in sync)
        self._play_speed = max(0.5, plan.n_positions / 480.0)
        self._build_block_scene(plan)                 # opaque carved top + stock envelope
        self._scrub.blockSignals(True)
        self._scrub.setRange(0, last)
        self._scrub.setValue(last)                    # rest on the finished part
        self._scrub.blockSignals(False)
        for wdg in (self._play_btn, self._scrub, self._step_label):
            wdg.setVisible(True)
        # Surface a hold-down collision count on the badge (M7.12.3).
        cp = plan.collision_pos
        ncol = int(cp.sum()) if cp is not None else 0
        if ncol:
            self._badge.setText("⚠  tool fouls a hold-down")
            self._badge.setStyleSheet("color: #c0392b; font-weight: 600;")
        if self._mode == "sim":
            self._render_pos(self._play_pos, reset_camera=True, solid=True)
        self._update_step_label()

    def clear_sim(self) -> None:
        """Empty the sim scene — a new cut sim is starting, so no stale block/sheet
        shows while the worker runs (BUILDPLAN M7.12)."""
        self._reset_playback()
        self._report = None
        self._sim_mesh = None
        self._sim_inside = None
        if self._plotter is not None and self._mode == "sim":
            self._plotter.clear()
            self._safe_render()

    def _reset_playback(self) -> None:
        self._play_timer.stop()
        self._flip_timer.stop()
        self._flip_pending = False
        self._flip_actor = None
        self._plan = None
        self._floor = None
        self._removal_grid = None
        self._solid_actor = None
        self._tool_actor = None
        self._chk_solid.setVisible(False)
        self._tool_op = None
        self._play_idx = 0
        self._play_pos = 0.0
        self._play_btn.setText("▶")
        self._chk_uncut.setVisible(True)
        self._chk_gouge.setVisible(True)
        for wdg in (self._play_btn, self._scrub, self._step_label):
            wdg.setVisible(False)

    def _build_block_scene(self, pb) -> None:
        """Build the stock as ONE closed opaque solid (BUILDPLAN M7.12.1, M21 §6.4):
        a PolyData of the carved top sheet, a flat bottom and the walls along the
        sheet's rim, from `core.stock.surface`. Only the top's Z is rewritten per
        tick, in place, which renders at about twice the rate of the structured
        grid this was. A column cut through drops onto the bottom, so the block
        stays closed; a column holding an undercut is tinted."""
        import pyvista as pv
        from guildmodel.core.stock.surface import block_faces, block_points
        self._plotter.clear()
        self._tool_actor = None                   # cleared with the scene; rebuilt on next frame
        self._tool_op = None
        self._solid_actor = None
        stock_top = np.asarray(pb.stock_top, dtype=np.float64)
        rows, cols = stock_top.shape
        z_bottom = float(getattr(pb, "z_bottom", 0.0))
        pts = block_points(self._floor, pb.origin, pb.resolution, z_bottom)
        n = rows * cols
        self._removal_n = n
        footprint = stock_top > z_bottom + 1e-9
        if not footprint.any():
            footprint = np.ones((rows, cols), dtype=bool)
        poly = pv.PolyData(pts, block_faces(footprint))
        self._removal_grid = poly
        self._removal_zmax = float(stock_top.max())
        # Color by elevation so cut depth reads at a glance (deep = dark, uncut =
        # bright); a fixed ramp means a region visibly darkens as it's carved away.
        poly["colors"] = self._block_colors(pb)
        stock = getattr(pb, "stock", None)
        self._colored_under = (np.asarray(stock.undercut()).ravel().copy()
                               if stock is not None and hasattr(stock, "undercut") else None)
        lit = not self._flat_shaded()
        self._plotter.add_mesh(poly, scalars="colors", rgb=True,
                               smooth_shading=True, show_edges=False, lighting=lit,
                               specular=0.15 if lit else 0.0, specular_power=12,
                               name="stockBlock")
        self._apply_scene_lights()

        # Hold-downs (keep-outs) as red posts on the bed at the set hold-down height,
        # so the maker sees the tool + holder pass relative to them (BUILDPLAN M7.12.3).
        kh = float(getattr(pb, "hold_down_height_mm", 0.0)) or max(self._removal_zmax, 8.0)
        for cx, cy, kr in getattr(pb, "keep_outs", None) or []:
            post = pv.Cylinder(center=(cx, cy, kh / 2.0), direction=(0, 0, 1),
                               radius=kr, height=kh, resolution=24)
            self._plotter.add_mesh(post, color="#c83c32", opacity=0.9,
                                   smooth_shading=True)

        # Verified lens-groove rings (V1): the groove bottom ON the lens contour
        # at apex height, as a thin ring in the measure blue — annotation, not
        # material; the solid view (M21) shows the slot itself.
        for k, ring in enumerate(getattr(pb, "groove_rings", None) or []):
            pts = np.asarray(ring, dtype=np.float64)
            if len(pts) >= 2 and np.allclose(pts[0], pts[-1]):
                pts = pts[:-1]                    # shapely rings repeat the seam
            if len(pts) < 3:
                continue
            tube = pv.lines_from_points(pts, close=True).tube(radius=0.3)
            self._plotter.add_mesh(tube, color=self._palette.measure,
                                   opacity=0.95, name=f"grooveRing{k}",
                                   smooth_shading=True)

    def _block_colors(self, pb) -> np.ndarray:
        """The block's per-point colors: the elevation ramp, and the undercut
        tint on a stock plan's split columns (M21 §6.4)."""
        from guildmodel.core.stock.surface import elevation_colors, undercut_tint
        colors = elevation_colors(self._removal_grid.points[:, 2], self._removal_zmax)
        stock = getattr(pb, "stock", None)
        if stock is not None and hasattr(stock, "undercut"):
            undercut_tint(colors, stock, self._removal_n)
        return colors

    def _recolor_top(self, top) -> None:
        """Write the top sheet's Z for this tick and recolor only the points
        whose Z, or whose column's undercut, changed since the last: the
        colors are those `_block_colors` gives the whole block. C8 of the
        2026-12-05 hunt: the whole grid recolored at every tick, 15.2 ms of
        a 19.7 ms tick on a front, where a tick cuts a few hundred columns."""
        from guildmodel.core.stock.surface import elevation_colors, tinted
        grid, n = self._removal_grid, self._removal_n
        pts = grid.points
        new = np.asarray(top).astype(pts.dtype, copy=False)
        changed = np.asarray(pts[:n, 2]) != new
        stock = getattr(self._plan, "stock", None)
        under = (np.asarray(stock.undercut()).ravel()
                 if stock is not None and hasattr(stock, "undercut") else None)
        prev = self._colored_under
        whole = (under is not None) != (prev is not None) or (
            under is not None and prev.shape != under.shape)
        if under is not None and not whole:
            changed |= under != prev
        pts[:n, 2] = new
        idx = np.flatnonzero(changed)
        if whole or idx.size > n // 2:
            grid["colors"] = self._block_colors(self._plan)
        elif idx.size:
            sub = elevation_colors(new[idx], self._removal_zmax)
            if under is not None:
                hit = under[idx]
                if hit.any():
                    sub[hit] = tinted(sub[hit])
            grid.point_data["colors"][idx] = sub
        self._colored_under = None if under is None else under.copy()

    def _solid_wanted(self) -> bool:
        plan = self._plan
        return (plan is not None and not self._chk_solid.isHidden() and self._chk_solid.isChecked()
                and getattr(plan, "stock", None) is not None
                and not self._play_timer.isActive())

    def _show_solid(self) -> None:
        """At a pause: the stock as a solid through Flying Edges over its
        occupancy (M21 §6.4), in place of the top sheet; the sheet comes back
        when play resumes. Skipped, with the sheet kept, when the volume would
        be too large to contour at the grid's pitch.

        At rest, the playhead at the end, the surface is the one the
        simulation's worker made with the plan (`prepare_rest_solid`), its
        normals with it: C8 of the 2026-12-05 hunt, 502 ms of a front's
        landing that was spent here. A pause partway is contoured here."""
        from guildmodel.core.stock.surface import solid_surface
        plan = self._plan
        if self._removal_grid is None or plan is None:
            return
        surf = (getattr(plan, "rest_solid", None)
                if self._play_pos >= plan.n_positions else None)
        if surf is None:
            surf = solid_surface(plan.stock)
        if surf is None:
            return
        surf["colors"] = self._elev_colors(surf.points[:, 2], self._removal_zmax)
        self._plotter.remove_actor("stockBlock", render=False)
        self._solid_actor = self._plotter.add_mesh(
            surf, scalars="colors", rgb=True, smooth_shading=True, show_edges=False,
            lighting=not self._flat_shaded(), name="stockSolid")

    def _hide_solid(self) -> None:
        if self._solid_actor is None or self._removal_grid is None:
            return
        self._plotter.remove_actor("stockSolid", render=False)
        self._solid_actor = None
        lit = not self._flat_shaded()
        self._plotter.add_mesh(self._removal_grid, scalars="colors", rgb=True,
                               smooth_shading=True, show_edges=False, lighting=lit,
                               specular=0.15 if lit else 0.0, specular_power=12,
                               name="stockBlock")

    def _on_solid_toggled(self, on: bool) -> None:
        if self._plotter is None or self._plan is None:
            return
        self._render_pos(self._play_pos, solid=on)
        self._safe_render()

    def _update_step_label(self) -> None:
        if self._plan is None:
            self._step_label.setText("")
            return
        i = max(0, min(self._play_idx, self._plan.n_positions))
        pct = 100.0 * i / max(1, self._plan.n_positions)
        label = self._plan.label_at(min(i, self._plan.n_positions - 1))
        flip = getattr(self._plan, "flip_label_at", lambda _i: "")(i)
        if flip:
            # the boundary between two setups: what happens to the blank there
            label = f"⟲ {flip}" + ("  (▶ to go on)" if self._flip_pending else "")
        cp = self._plan.collision_pos
        warn = ("   ⚠ hold-down!" if cp is not None and i < len(cp) and cp[i] else "")
        self._step_label.setText(f"{pct:.0f}% · {label}{warn}")

    def _on_scrub(self, idx: int) -> None:
        if self._plan is None:
            return
        from guildmodel.core.sim.playback import plan_floor_to
        self._play_idx = max(0, min(idx, self._plan.n_positions))
        self._play_pos = float(self._play_idx)
        self._floor = plan_floor_to(self._plan, self._play_pos)   # recompute via keyframe
        self._render_pos(self._play_pos)
        self._update_step_label()
        self.playback_step_changed.emit(
            min(self._play_idx, self._plan.n_positions - 1),
            self._plan.label_at(min(self._play_idx, self._plan.n_positions - 1)))

    def goto_first_collision(self) -> bool:
        """Scrub the cut sim to the first toolpath position that fouls a hold-down so
        the maker lands right on the red tool (M7.14 inspector navigation). Returns
        True if there was a collision to jump to."""
        plan = self._plan
        cp = getattr(plan, "collision_pos", None) if plan is not None else None
        if cp is None or not bool(cp.any()):
            return False
        idx = int(np.argmax(cp))
        self._play_timer.stop()
        self._play_btn.setText("▶")
        if self._scrub.value() == idx:            # setValue wouldn't re-fire — force it
            self._on_scrub(idx)
        else:
            self._scrub.setValue(idx)
        return True

    def _render_pos(self, pos: float, reset_camera: bool = False,
                    solid: bool = False) -> None:
        """Draw the block at the current floor (carved up to the playhead) + the tool
        at its exact toolpath position (BUILDPLAN M7.12 — tool & removal in sync).
        With `solid`, a pause or the rest state, the stock is contoured as a
        solid where the cut has an undercut (M21 §6.4); a scrub and a play tick
        draw the sheet, which is what keeps them quick."""
        if (self._plotter is None or self._plan is None or self._removal_grid is None
                or self._floor is None):
            return
        self._recolor_top(self._floor.ravel(order="C"))
        self._removal_grid.Modified()
        if solid and self._solid_wanted():
            self._show_solid()
        elif self._solid_actor is not None:
            self._hide_solid()
        self._update_cut_tool_at(pos)
        if reset_camera:
            self._plotter.reset_camera(render=False)
        self._safe_render()

    def _update_cut_tool_at(self, pos: float) -> None:
        """Place the cutter+holder exactly on the toolpath at the playhead `pos`,
        rebuilding the mesh only when the op (and tool) changes — M7.12.2."""
        plan = self._plan
        m = plan.n_positions
        i = max(0, min(int(pos), m - 1))
        p = plan.positions[i]
        if not np.all(np.isfinite(p)):
            if self._tool_actor is not None:
                self._tool_actor.SetVisibility(False)
            return
        op = plan.label_at(i)
        if op != self._tool_op or self._tool_actor is None:
            geom = plan.op_tool_geom.get(op)
            self._tool_actor = self._plotter.add_mesh(
                self._tool_mesh(geom), name="cuttool", color="#9aa0a6",
                smooth_shading=True, specular=0.5, specular_power=20, lighting=True)
            self._tool_op = op
        self._tool_actor.SetVisibility(True)
        self._tool_actor.SetPosition(float(p[0]), float(p[1]), float(p[2]))
        cp = plan.collision_pos
        collide = cp is not None and i < len(cp) and cp[i]
        self._tool_actor.GetProperty().SetColor(
            *((0.85, 0.20, 0.18) if collide else (0.60, 0.63, 0.65)))

    @staticmethod
    def _tool_mesh(geom):
        """A cutter (flat cylinder / ball / V-cone) + shank + collet/holder, tip at
        the local origin pointing up +Z, sized from the op's tool geom (M7.12.2)."""
        import math
        import pyvista as pv
        g = geom or {}
        R = max(0.2, float(g.get("radius_mm", 1.5875)))
        kind = g.get("type", "flat")
        flute_h = float(g.get("flute_length_mm") or 0.0) or max(8.0, 4.0 * R)
        shank_r = max(R, (float(g.get("shank_diameter_mm") or 0.0) / 2.0) or max(R, 3.0))
        holder_r = max(shank_r * 2.2, 8.0)
        shank_h = max(10.0, flute_h)
        holder_h = 14.0
        parts: list = []
        if kind == "vbit" and (g.get("included_angle_deg") or 0) > 0:
            half = math.radians(float(g["included_angle_deg"]) / 2.0)
            cone_h = R / max(math.tan(half), 1e-3)
            parts.append(pv.Cone(center=(0, 0, cone_h / 2.0), direction=(0, 0, -1.0),
                                 height=cone_h, radius=R, resolution=28))
            flute_top = cone_h
        elif kind == "ball":
            parts.append(pv.Sphere(radius=R, center=(0, 0, R),
                                   theta_resolution=24, phi_resolution=24))
            parts.append(pv.Cylinder(center=(0, 0, (R + flute_h) / 2.0), direction=(0, 0, 1),
                                     radius=R, height=max(flute_h - R, 0.1), resolution=28))
            flute_top = flute_h
        else:                                     # flat / toroid
            parts.append(pv.Cylinder(center=(0, 0, flute_h / 2.0), direction=(0, 0, 1),
                                     radius=R, height=flute_h, resolution=28))
            flute_top = flute_h
        parts.append(pv.Cylinder(center=(0, 0, flute_top + shank_h / 2.0), direction=(0, 0, 1),
                                 radius=shank_r, height=shank_h, resolution=24))
        top = flute_top + shank_h
        parts.append(pv.Cylinder(center=(0, 0, top + holder_h / 2.0), direction=(0, 0, 1),
                                 radius=holder_r, height=holder_h, resolution=24))
        return pv.merge(parts)

    @staticmethod
    def _elev_colors(z, zmax) -> np.ndarray:
        """Per-vertex RGB on a dark-brown→amber elevation ramp (BUILDPLAN M7.12.1):
        the lower (more deeply cut) a point, the darker — so depth reads as color
        and a carved region darkens as it drops. No matplotlib dependency."""
        t = np.clip(z / max(float(zmax), 1e-6), 0.0, 1.0)
        lo = np.array([0.13, 0.08, 0.04])         # deep cut / base — in shadow
        hi = np.array([0.86, 0.69, 0.32])         # uncut top — amber
        rgb = lo[None, :] + (hi - lo)[None, :] * t[:, None]
        return (rgb * 255.0).astype(np.uint8)

    def _sync_progress(self, idx: int) -> None:
        """Reflect the playhead on the slider + step label + inspector (no re-render)."""
        m = self._plan.n_positions
        self._play_idx = idx
        self._scrub.blockSignals(True)
        self._scrub.setValue(min(idx, m))
        self._scrub.blockSignals(False)
        self._update_step_label()
        ni = min(idx, m - 1)
        self.playback_step_changed.emit(ni, self._plan.label_at(ni))

    def _toggle_play(self) -> None:
        if self._plan is None or self._flip_timer.isActive():
            return
        if self._play_timer.isActive():
            self._play_timer.stop()
            self._play_btn.setText("▶")
            self._render_pos(self._play_pos, solid=True)   # the pause shows the solid
            return
        if self._flip_pending:
            # resuming from a flip: turn the block over first
            self._flip_pending = False
            self._play_btn.setText("▮▮")
            self._start_flip()
            return
        if self._play_pos >= self._plan.n_positions:     # replay from the uncut block
            from guildmodel.core.sim.playback import plan_floor_to
            self._play_idx = 0
            self._play_pos = 0.0
            self._floor = plan_floor_to(self._plan, 0)
            self._scrub.blockSignals(True)
            self._scrub.setValue(0)
            self._scrub.blockSignals(False)
            self._render_pos(0.0)
        self._play_btn.setText("▮▮")
        self._play_timer.start()

    def _advance_play(self) -> None:
        from guildmodel.core.sim.playback import plan_stamp_forward
        plan = self._plan
        m = plan.n_positions if plan is not None else 0
        if plan is None or self._floor is None or self._play_pos >= m:
            self._play_timer.stop()
            self._play_btn.setText("▶")
            return
        old = int(self._play_pos)
        target = min(self._play_pos + self._play_speed, float(m))
        new = int(target)
        ends = target >= m                                 # the last tick rests on the solid
        # A flip between two setups (2.0): carve to the end of the setup and
        # stop there; going on turns the block over.
        flip_at = next((f for f in (getattr(plan, "flip_indices", None) or [])
                        if old < f <= new), None)
        if flip_at is not None:
            if flip_at > old:
                plan_stamp_forward(plan, self._floor, old, flip_at - 1)
            self._play_pos = float(flip_at)
            self._play_timer.stop()
            self._play_btn.setText("▶")
            self._flip_pending = True
            self._render_pos(self._play_pos, solid=True)
            self._sync_progress(flip_at)
            return
        # Pause + warn on the rising edge into a hold-down collision run (M7.12.3) —
        # checks the whole [old, new) span so a fast jump can't skip past it.
        cp = plan.collision_pos
        if (cp is not None and new > old and cp[old:new].any()
                and not (old > 0 and bool(cp[old - 1]))):
            first = old + int(np.argmax(cp[old:new]))
            plan_stamp_forward(plan, self._floor, old, first + 1)
            self._play_pos = float(first + 1)
            self._render_pos(self._play_pos, solid=True)   # a pause, so the solid
            self._sync_progress(first)
            self._play_timer.stop()
            self._play_btn.setText("▶")
            self.collision_paused.emit(first)
            return
        if new > old:
            plan_stamp_forward(plan, self._floor, old, new)    # incremental, in place
        self._play_pos = target
        self._render_pos(self._play_pos, solid=ends)
        if new != self._play_idx:
            self._sync_progress(min(new, m))

    def _start_flip(self) -> None:
        """Turn the block over about the flip's own line (2.0): the blank as
        the operator turns it, then the next setup's blank, which is the last
        one's result turned over, and play goes on."""
        plan = self._plan
        flips = getattr(plan, "flips", None) or []
        at = int(self._play_pos)
        k = next((i for i, f in enumerate(getattr(plan, "flip_indices", None) or []) if f == at),
                 None)
        desc = flips[k] if (k is not None and k < len(flips)) else None
        actor = None
        if self._plotter is not None:
            actor = (self._plotter.actors.get("stockSolid")
                     or self._plotter.actors.get("stockBlock"))
        if actor is None or not desc:
            self._finish_flip()
            return
        self._flip_actor = actor
        self._flip_axis = str(desc.get("axis", "y"))
        actor.SetOrigin(*[float(v) for v in desc.get("point", (0.0, 0.0, 0.0))])
        if self._tool_actor is not None:
            self._tool_actor.SetVisibility(False)
        self._flip_step = 0
        self._flip_timer.start()

    def _flip_tick(self) -> None:
        steps = 20
        self._flip_step += 1
        angle = 180.0 * min(self._flip_step, steps) / steps
        actor = self._flip_actor
        if actor is not None:
            if self._flip_axis == "x":
                actor.SetOrientation(angle, 0.0, 0.0)
            else:
                actor.SetOrientation(0.0, angle, 0.0)
            self._safe_render()
        if self._flip_step >= steps:
            self._flip_timer.stop()
            if actor is not None:
                actor.SetOrientation(0.0, 0.0, 0.0)
            self._finish_flip()

    def _finish_flip(self) -> None:
        from guildmodel.core.sim.playback import plan_floor_to
        self._flip_actor = None
        if self._plan is None:
            return
        if self._solid_actor is not None:
            self._hide_solid()
        self._floor = plan_floor_to(self._plan, self._play_pos)   # the next setup's blank
        self._render_pos(self._play_pos)
        self._update_step_label()
        self._play_btn.setText("▮▮")
        self._play_timer.start()

    # ------------------------------------------------------------------ clear

    def clear(self) -> None:
        """Drop the model scene (called when the active component has no mesh). The
        sim scene is left cached; sim isn't shared across tabs anyway."""
        self.clear_sculpt_overlay()
        self._sculpt_prepared = None
        self.set_sculpt_host(None)       # the last part's surface is not this one's
        self._model_pv = None
        self._model_src = None
        self._model_verts = None
        self._model_stock = None
        self._model_core_guide = None
        self._model_zero = None
        self._model_label_text = "No mesh"
        self._zero_actors = []
        self._formed_pv = None
        self._formed_edges = None
        self._formed_badge = ""
        # A cleared scene is a flat scene: leaving `_formed_on` set here made
        # the next `show_mesh` (a temple built on a tab the front had been
        # formed on) skip its datum triad and its display combo.
        self._formed_on = False
        self._formed_ghost = False
        self._model_edges = None
        self._sync_display_combo(False)
        if self._plotter is not None and self._mode == "model":
            self._clear_plane_widgets()
            self._plotter.clear()
            self._mesh_label.setText("No mesh")
            self._safe_render()

    # ------------------------------------------------------------------ camera

    def _cam_iso(self):
        if self._plotter: self._plotter.view_isometric()

    def _cam_top(self):
        if self._plotter: self._plotter.view_xy()

    def _cam_front(self):
        if self._plotter: self._plotter.view_xz()

    def _cam_reset(self):
        if self._plotter: self._plotter.reset_camera()

    # -------------------------------------------------------------- turntable

    def _apply_turntable_icon(self) -> None:
        icon = icons_mod.themed_icon("view-turntable", self._dark)
        if icon is not None:
            self._turn_btn.setIcon(icon)
            self._turn_btn.setText("")
        else:
            self._turn_btn.setText("LP")

    def _on_turn_speed(self, value: int) -> None:
        secs = 360.0 / max(int(value), 1)
        self._turn_speed.setToolTip(
            f"Turntable speed — {int(value)}°/s, one turn every {secs:.0f} s")
        self._turn_btn.setToolTip(
            "Turntable — spin the view about its own up axis  (Alt+T)\n"
            f"{int(value)}°/s, one turn every {secs:.0f} s")

    def turntable_speed(self) -> int:
        """Degrees per second, as the slider currently reads."""
        return int(self._turn_speed.value())

    def set_turntable_speed(self, value: int) -> None:
        self._turn_speed.setValue(
            max(TURNTABLE_MIN_DEG_S, min(TURNTABLE_MAX_DEG_S, int(value))))

    def turntable_active(self) -> bool:
        """Whether the turntable is *engaged* — not whether it is stepping.

        The two differ while the viewer is off screen: the timer stops so nothing
        renders into a hidden buffer, but the maker's choice is still on and
        resumes when the page comes back.
        """
        return self._turn_btn.isChecked()

    def set_turntable(self, on: bool) -> None:
        """Engage or release the turntable.

        Idempotent, and safe before the plotter exists — the timer simply finds
        nothing to turn and `_turn_step` returns.
        """
        on = bool(on)
        if self._turn_btn.isChecked() != on:
            self._turn_btn.setChecked(on)     # re-enters through the toggle
            return
        if on and self.isVisible():
            self._turn_timer.start()
        elif not on:
            self._turn_timer.stop()

    def toggle_turntable(self) -> None:
        self.set_turntable(not self.turntable_active())

    def _turn_step(self) -> None:
        """One step of the spin.

        `Azimuth` rotates the camera about its **view-up vector through the focal
        point**, which is what makes this a turntable in the maker's current view
        rather than a spin about world Z: the up vector is whatever the view has,
        so tipping the part first turns it about the axis it looks like it
        should.

        **VTK's `Azimuth`, not PyVista's `azimuth`.** They are not two spellings
        of one thing. `Camera.azimuth` is a *property* holding an absolute angle,
        and its setter rewinds the previous value before applying the new one
        (`self.Azimuth(-self._azimuth)`), so driving a continuous spin through it
        would both accumulate forever and undo whatever the maker had just done
        with the mouse. `Azimuth(delta)` is the relative rotation a turntable
        wants, and it composes with a drag instead of fighting it.

        **And no `OrthogonalizeViewUp`.** It reads like cheap insurance against
        the up vector drifting, and it is the difference between a turntable and
        a tumble. `Azimuth` preserves the angle between the view direction and
        the up vector, so nothing drifts and there is nothing to guard; squaring
        the up vector to the view direction *first* re-aims the axis every step,
        and the camera walks off its own elevation. Measured from an iso-ish pose
        (0, -120, 90) over a 90-degree sweep: with it, the camera ends at height
        4.8 mm having swept 90.2 degrees; without it, height holds at 90.0 and
        the sweep is 90.000. The distance to the focal point is exact either way,
        which is why this needs a tipped camera to see at all.
        """
        if self._plotter is None:
            return
        try:
            cam = self._plotter.camera
            cam.Azimuth(self.turntable_speed() * TURNTABLE_INTERVAL_MS / 1000.0)
            self._safe_render()
        except Exception as exc:                                 # noqa: BLE001
            # A spinning camera must never be able to take the app down: the
            # plotter can be torn down between the timer firing and this running.
            #
            # **Stopping quietly is how the first version of this shipped broken.**
            # `cam.azimuth(...)` raised `TypeError: 'float' object is not callable`
            # on every tick, this swallowed it, and the symptom was a button that
            # toggled and a part that did not move. So the guard stays and the
            # silence does not.
            self._turn_timer.stop()
            self._turn_btn.setChecked(False)
            print(f"[viewer] turntable stopped: {type(exc).__name__}: {exc}")
