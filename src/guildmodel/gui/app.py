"""GuildModel main window — thin PySide6 shell over guildmodel.core.

Window architecture (BUILDPLAN M4.6 Part A): one right tabbed dock
(ParamsPanel: Frame / Castle / Stock / CAM), a top icon toolbar, and a
bottom log dock — GuildDraw's pattern. Long operations (Build 3D / Export
STL / Generate G-code) drive a determinate progress dialog with stage
labels and stage-boundary cancellation (Part B).
"""
from __future__ import annotations
import datetime
import json
import logging
import math
import os
import sys
import traceback
from pathlib import Path
from typing import Optional

from PySide6.QtWidgets import (
    QApplication, QMainWindow, QWidget,
    QVBoxLayout, QHBoxLayout, QLabel, QPushButton,
    QFileDialog, QStatusBar, QGroupBox, QTextEdit,
    QSizePolicy, QMessageBox, QStackedWidget,
    QDialog, QDialogButtonBox, QTableWidget, QTableWidgetItem,
    QHeaderView, QTabWidget, QCheckBox, QFormLayout,
    QDoubleSpinBox, QLineEdit, QScrollArea, QDockWidget, QFrame,
    QToolBar, QProgressDialog, QTabBar, QComboBox, QToolButton,
    QListWidget, QListWidgetItem, QSpinBox, QSplitter, QTreeWidget, QTreeWidgetItem,
    QSlider, QColorDialog, QStyle, QAbstractSpinBox,
)
from PySide6.QtCore import Qt, QThread, QTimer, Signal, QObject, QByteArray, QSize, QPointF
from PySide6.QtGui import QAction, QKeySequence, QColor, QPainter, QPen, QPixmap, QIcon

from guildmodel.core.layers import ALL_LAYERS as SUPPORTED_LAYERS
from guildmodel.gui import prefs as prefs_mod
from guildmodel.gui import part_defaults as part_defaults_mod
from guildmodel.gui import icons as icons_mod
from guildmodel.gui import hidpi
from guildmodel.gui.tooltips import TooltipFilter
from guildmodel.gui.mesh_build import build_component_mesh, judge_mesh
from guildmodel.gui.style import theme
from guildmodel.gui.widgets.dxf_canvas import DxfCanvas
from guildmodel.gui.widgets.params_panel import ParamsPanel
from guildmodel.gui.widgets.viewer_3d import Viewer3D
from guildmodel.gui.widgets import readiness_dot
from guildmodel.gui.widgets.readiness_dot import ReadinessDot
from guildmodel.gui.component_workspace import (
    ComponentWorkspace, build_workspaces_from_gdraw, component_ids, derive_workspace,
    seed_inlay_features,
)


class _Canceled(Exception):
    """Raised inside a worker's progress callback to abort at a stage boundary."""


# Saved dock/toolbar layout version (QMainWindow.save/restoreState). Bump whenever
# the default dock arrangement changes so a stale saved layout is dropped rather than
# overriding the new default. v2 (M11): the inspector is split beside the toolpaths.
_DOCK_STATE_VERSION = 3   # 3: bottom-row split re-established (rc2 dock fix)


class ToolSep(QWidget):
    """A crisp, uniform toolbar group divider (BUILDPLAN M7.12 UI).

    A stylesheet ``QToolBar::separator`` with a 1 px width rounds inconsistently on
    fractional-DPI displays — each separator lands at a different sub-pixel position
    and rasterizes to 0/1/2 device px, so they look mismatched. This paints the line
    itself with a *cosmetic* pen (width is transform-independent → exactly one device
    pixel everywhere), giving identical, hairline-crisp dividers at any scale, and
    flips its axis with the toolbar's orientation."""

    def __init__(self, toolbar: QToolBar):
        super().__init__(toolbar)
        self._tb = toolbar
        self._color = QColor("#383838")
        self._pad = 4          # logical-px inset at the line's ends
        self._cell = 13        # logical-px thickness of the spacing cell
        self._apply_policy()

    def _apply_policy(self) -> None:
        # Fixed along the toolbar axis (the spacing cell); stretch across it so the
        # line spans the button height.
        if self._tb.orientation() == Qt.Orientation.Horizontal:
            self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Expanding)
        else:
            self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    def set_color(self, color) -> None:
        self._color = QColor(color)
        self.update()

    def refresh(self) -> None:
        self._apply_policy()
        self.updateGeometry()
        self.update()

    def sizeHint(self) -> QSize:
        cross = 24             # span most of the button height even if not stretched
        if self._tb.orientation() == Qt.Orientation.Horizontal:
            return QSize(self._cell, cross)
        return QSize(cross, self._cell)

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, False)
        pen = QPen(self._color)
        pen.setCosmetic(True)              # 1 device px regardless of DPI / position
        p.setPen(pen)
        r = self.rect()
        if self._tb.orientation() == Qt.Orientation.Horizontal:
            x = r.center().x() + 0.5       # pixel-center for a crisp vertical line
            p.drawLine(QPointF(x, r.top() + self._pad), QPointF(x, r.bottom() - self._pad))
        else:
            y = r.center().y() + 0.5
            p.drawLine(QPointF(r.left() + self._pad, y), QPointF(r.right() - self._pad, y))


# ------------------------------------------------------------------ DXF import worker

class ImportWorker(QObject):
    """Runs DXF import + boxing measurement off the GUI thread."""

    # layers, boxing|None, raw_summary, unrecognized, curves
    finished = Signal(dict, object, dict, list, dict)
    error = Signal(str)

    def __init__(self, path: Path) -> None:
        super().__init__()
        self.path = path

    def run(self) -> None:
        try:
            import ezdxf as _ezdxf
            from collections import Counter as _Counter
            from guildmodel.core.io_import.dxf import import_curves
            from guildmodel.core.io_import.normalize import points_to_polygon
            from guildmodel.core.geometry.boxing import measure_from_polygon

            raw_doc = _ezdxf.readfile(str(self.path))
            raw_layers: dict[str, list[str]] = {}
            for e in raw_doc.modelspace():
                raw_layers.setdefault(e.dxf.layer, []).append(e.dxftype())
            raw_summary = {
                lyr: dict(_Counter(types))
                for lyr, types in raw_layers.items()
            }
            unrecognized = [
                lyr for lyr in raw_layers
                if lyr.upper() not in SUPPORTED_LAYERS
            ]

            # `import_curves`, not `import_dxf`: same points, plus the exact
            # SPLINE definitions behind them for the B-Rep path.
            layers, curves = import_curves(self.path)

            boxing = None
            lens_curves = layers.get("LENS", [])
            if len(lens_curves) >= 2:
                polys = [points_to_polygon(c) for c in lens_curves if len(c) >= 3]
                valid = [p for p in polys if p.is_valid and p.area > 1.0]
                if len(valid) >= 2:
                    boxing = measure_from_polygon(valid[0], valid[1])

            self.finished.emit(layers, boxing, raw_summary, unrecognized, curves)
        except Exception:
            self.error.emit(traceback.format_exc())


# ------------------------------------------------------------------ worker progress mixin

class _ProgressWorker(QObject):
    """Shared stage-progress + stage-boundary cancellation (M4.6 Part B).

    Subclasses call ``self._progress(label, frac)`` (passed as the ``progress=``
    hook to core); it relays to the ``stage`` signal and raises :class:`_Canceled`
    if :meth:`cancel` was called between stages.
    """

    stage = Signal(str, int)   # human label, percent 0..100
    canceled = Signal()

    #: Which kernel builds the surface this worker cuts from — one of
    #: `mesh_build.KERNELS`. Set by the window from `_model_kernel()` after
    #: construction, on the class rather than in five constructors because
    #: every worker that reaches the CAM needs the same answer and the failure
    #: mode of two of them disagreeing is a program that does not match the
    #: model on screen. "raster" is the default so a worker built by a test,
    #: or by a path that has not been threaded yet, behaves as it always did.
    kernel: str = "raster"

    def __init__(self) -> None:
        super().__init__()
        self._cancel = False
        #: Per-op `zprofile.OpProfile` for the program this worker posted (M-Z1);
        #: the window reads it into the inspector, like `machine_warnings`.
        self.z_profiles: list = []

    def cancel(self) -> None:
        # Connected from the progress dialog with `DirectConnection`, on
        # purpose: the worker lives in its thread, and a queued call to a
        # thread that is inside `run()` is delivered when `run()` returns —
        # which made every Cancel button a no-op until the job had finished
        # anyway. Setting one bool from the GUI thread is safe.
        self._cancel = True

    def _progress(self, label: str, frac: float) -> None:
        if self._cancel:
            raise _Canceled()
        self.stage.emit(label, int(round(frac * 100)))

    def _ready_rest_solid(self, plan) -> None:
        """Contour a simulation's finished stock here, on the worker, for the
        viewer's rest state (`prepare_rest_solid`; C8 of the 2026-12-05
        hunt: 502 ms of a front's landing on the window's thread). Should it
        fail, the viewer contours the stock itself, as it always did."""
        from guildmodel.core.stock.playback import prepare_rest_solid
        if plan is None or not getattr(plan, "has_undercut", lambda: False)():
            return
        self._progress("Preparing the finished solid", 0.98)
        try:
            prepare_rest_solid(plan)
        except Exception:                                    # noqa: BLE001
            plan.rest_solid = None

    def _check_z_profile(self, text: str, *, more: bool = False) -> str:
        """Measure the posted program's Z behavior, log it, and stamp it in.

        Every worker that posts runs this — the Hyde Park sawtooth hid for four
        releases in an operation nobody was measuring, so the guard measures all
        of them or it is worth nothing. Returns the program with its profile in
        the header, so the file a maker emails back carries its own numbers.
        `more` adds a job's further program to the profiles (the anterior of a
        two-sided job, the hybrid's flat program), which skipped the guard
        until the 2.0 bug hunt.
        """
        from guildmodel.core.cam.zprofile import annotate, measure_program, warnings
        profiles = measure_program(text)
        self.z_profiles = ((list(getattr(self, "z_profiles", [])) if more else [])
                           + list(profiles.values()))
        for w in warnings(profiles):
            self.progress.emit(f"[gcode] ⚠ Z profile: {w}")
        return annotate(text, profiles)


class _JobWorker(_ProgressWorker):
    """One function run off the GUI thread under the progress dialog
    (`MainWindow._run_job`): `fn(progress)`, its result or its exception
    handed back as they are."""

    finished = Signal(object)
    error = Signal(object)           # the exception itself, for the caller to word

    def __init__(self, fn) -> None:
        super().__init__()
        self._fn = fn

    def run(self) -> None:
        try:
            self.finished.emit(self._fn(self._progress))
        except _Canceled:
            self.canceled.emit()
        except Exception as exc:                             # noqa: BLE001
            self.error.emit(exc)


# ------------------------------------------------------------------ blueprint worker (2.3)

class BlueprintWorker(_ProgressWorker):
    """Assemble the frame and compose the blueprint's sheets off the GUI
    thread: the front built through the kernel when it is not cached, the
    forming map, the temples, the depth test of every view (the slow part,
    a few seconds), the sheets. The window paints them to the file or the
    printer when `finished` lands, on its own thread, as Qt asks."""

    finished = Signal(object)        # the sheets
    error = Signal(str)
    progress = Signal(str)           # log lines

    def __init__(self, front_input, temples, draft, settings, *, build_spec=None,
                 resolution: float = 0.3, job_name: str = "", material: str = "") -> None:
        super().__init__()
        self.front_input = front_input
        self.temples = temples
        self.draft = draft
        self.settings = settings
        self.build_spec = build_spec
        self.resolution = resolution
        self.job_name = job_name
        self.material = material

    def run(self) -> None:
        import datetime
        try:
            from guildmodel.core.draft import build_assembly, compose_sheets, measure
            if self.front_input.mesh is None and self.build_spec is not None:
                self._progress("Building the front…", 0.05)
                from guildmodel.gui.mesh_build import build_component_mesh
                mesh, _edges, _core = build_component_mesh(
                    self.build_spec, resolution=self.resolution, kernel=self.kernel)
                self.front_input.mesh = mesh
            self._progress("Forming the front and hanging the temples…", 0.2)
            asm = build_assembly(self.front_input, self.temples, self.draft)
            for n in asm.notes:
                self.progress.emit(f"[draft] {n}")
            self._progress("Measuring…", 0.35)
            m = measure(asm)
            self._progress("Composing the views (the depth test takes a moment)…", 0.45)
            sheets = compose_sheets(
                asm, m, self.settings, job_name=self.job_name, material=self.material,
                issue_date=datetime.date.today().isoformat())
            self._progress("Done", 1.0)
            self.finished.emit(sheets)
        except _Canceled:
            self.canceled.emit()
        except Exception:                                         # noqa: BLE001
            self.error.emit(traceback.format_exc())


# ------------------------------------------------------------------ 3D mesh build worker

class MeshWorker(_ProgressWorker):
    """Builds one castle relief mesh off the GUI thread (matched SCULPT
    zone layouts only — the spike's distance-based fallback is retired)."""

    finished = Signal(object, str, object)   # trimesh.Trimesh, stage, edges|None
    error = Signal(str)

    def __init__(
        self, partition, castle, hinge_polys=(), stage: str = "pockets",
        resolution: float = 0.3, kernel: str = "raster", inlay_polys=(),
        sculpt_sources=None,
    ) -> None:
        super().__init__()
        self.spec = {"mode": "castle", "partition": partition, "castle": castle,
                     "hinge": list(hinge_polys), "stage": stage,
                     "inlay": list(inlay_polys),
                     "sculpt_sources": dict(sculpt_sources or {})}   # the sculpts' STL bytes (M22)
        self.stage_name = stage
        self.resolution = resolution
        self.kernel = kernel

    def run(self) -> None:
        try:
            mesh, edges, _guide = build_component_mesh(
                self.spec, resolution=self.resolution, kernel=self.kernel,
                progress=self._progress)
            # the checks of the mesh, here and not in the window's slot
            judge_mesh(mesh, self.spec, resolution=self.resolution, progress=self._progress)
            self.finished.emit(mesh, self.stage_name, edges)
        except _Canceled:
            self.canceled.emit()
        except Exception:
            self.error.emit(traceback.format_exc())


class FlatMeshWorker(_ProgressWorker):
    """Builds a flat-part solid (temple or base-curve block) off the GUI thread.

    A temple is the outline extruded with HINGE pockets + ENGRAVING grooves
    (snapped to the blank end when asked), a block is the blank box with the lens
    scribed on top and the M4 holes as through-holes. Emits the mesh + the temple
    core-guide bounds (a 3D visual reference, or None for a block).
    """

    finished = Signal(object, object)   # trimesh.Trimesh, core_guide bounds | None
    error = Signal(str)

    def __init__(self, mode: str, *, outline=None, temple=None, hinge_polys=(),
                 engraving=(), graphics=(), lens=None, block=None,
                 resolution: float = 0.3, inlay_polys=(), sculpt_sources=None) -> None:
        super().__init__()
        self.spec = {"mode": mode, "outline": outline, "temple": temple,
                     "hinge": list(hinge_polys), "engraving": list(engraving),
                     "graphics": list(graphics), "lens": lens, "block": block,
                     "inlay": list(inlay_polys),
                     "sculpt_sources": dict(sculpt_sources or {})}   # the temple's meshes
        self.resolution = resolution

    def run(self) -> None:
        try:
            mesh, _edges, guide = build_component_mesh(
                self.spec, resolution=self.resolution, progress=self._progress)
            judge_mesh(mesh, self.spec, resolution=self.resolution, progress=self._progress)
            self.finished.emit(mesh, guide)
        except _Canceled:
            self.canceled.emit()
        except Exception:
            self.error.emit(traceback.format_exc())


class MultiMeshWorker(_ProgressWorker):
    """Builds **every** loaded component's mesh in a *single* thread (BUILDPLAN M7
    UX: Build 3D builds all components). One worker / one thread for the whole run —
    never reassigned mid-flight — so there is no "QThread destroyed while running"
    crash. Emits ``built(index, mesh, edges|None, core_guide|None)`` as each
    finishes, then ``finished``. ``specs`` are plain build descriptions (see
    _build_spec).

    `kernel` reaches this worker too. It did not used to, and that was the whole
    of the 2026-08-07 finding 2: Build 3D came through here and so always
    produced raster meshes with no edges, which left the display-mode combo
    correctly disabled and apparently dead, while changing a parameter went
    through `MeshWorker` and did build a solid.
    """

    built = Signal(int, object, object, object)   # index, mesh, edges|None, guide|None
    finished = Signal()
    error = Signal(str)

    def __init__(self, specs: list[dict], resolution: float,
                 kernel: str = "raster") -> None:
        super().__init__()
        self.specs = specs
        self.resolution = resolution
        self.kernel = kernel

    def run(self) -> None:
        try:
            n = max(1, len(self.specs))
            for k, spec in enumerate(self.specs):
                label = spec["label"]

                def sub(lbl, frac, _k=k, _label=label):
                    self._progress(f"{_label}: {lbl}", (_k + frac) / n)

                sub("starting", 0.0)
                mesh, edges, guide = build_component_mesh(
                    spec, resolution=self.resolution, kernel=self.kernel,
                    progress=sub)
                judge_mesh(mesh, spec, resolution=self.resolution, progress=sub)
                self.built.emit(spec["index"], mesh, edges, guide)
            self.finished.emit()
        except _Canceled:
            self.canceled.emit()
        except Exception:
            self.error.emit(traceback.format_exc())


# ------------------------------------------------------------------ STL export worker

class ExportWorker(_ProgressWorker):
    """Rebuilds components at export resolution and writes their STL files.

    Never the preview cache (M4.5 Part B): export quality is controlled by
    the export_resolution_mm preference, independent of the 3D view.

    **It builds through `mesh_build.build_component_mesh`**, the one builder the
    viewer and Build 3D already use, and that is two fixes rather than a tidy-up.

    It used to call `castle_relief` + `build_castle_mesh` itself, which meant it
    could only ever export a frame front — a temple and a base-curve template had
    no export path at all, and the single `mesh.export` in the app sat behind a
    castle-only gate. It also meant the chosen kernel never reached the file:
    `castle_relief` uses the kernel to build a solid and then rasterizes it back
    into a heightfield, so `mesh`/`brep` exports were a raster remesh of an exact
    model. The Inspector could read "Model verified" off a Manifold build while
    the maker received something that had been through the grid. Now the exact
    kernels export their own triangles, and the verdict describes the file.

    The verdict is logged per component rather than gating the write: a maker who
    asks for the mesh gets the mesh, and is told what is wrong with it.
    """

    finished = Signal(list)  # written paths
    progress = Signal(str)   # log line
    error = Signal(str)

    def __init__(self, specs: list[dict], resolution: float,
                 paths: list[Path]) -> None:
        super().__init__()
        self.specs = list(specs)
        self.paths = [Path(p) for p in paths]
        self.resolution = resolution

    def run(self) -> None:
        try:
            from guildmodel.core.mesh_check import verify_mesh
            from guildmodel.gui.mesh_build import (KERNEL_MODES,
                                                   build_component_mesh)

            written: list[str] = []
            total = max(1, len(self.specs))
            for k, (spec, path) in enumerate(zip(self.specs, self.paths)):
                label = spec.get("label") or spec.get("kind") or "part"
                # The kernel applies to a frame front only — flat or formed; a
                # temple and a base-curve template are flat parts the raster
                # builds exactly.
                kernel = (self.kernel if spec["mode"] in KERNEL_MODES
                          else "raster")
                how = (f"at {self.resolution} mm" if kernel == "raster" else
                       "exact (the resolution setting is a raster control)")
                self.progress.emit(f"[export] {label}: {kernel}, {how}…")
                mesh, _, _ = build_component_mesh(
                    spec, resolution=self.resolution, kernel=kernel,
                    progress=lambda lbl, f, _k=k: self._progress(
                        lbl, (_k + f) / total),
                )
                partition = spec.get("partition")
                bodies = (len(partition.parts) if spec["mode"] in KERNEL_MODES
                          and partition is not None else 1)
                verdict = verify_mesh(mesh, expected_bodies=bodies)
                self.progress.emit(
                    f"[export] {label}: {len(mesh.vertices):,} verts, "
                    f"{len(mesh.faces):,} tris, {verdict.volume_mm3:,.1f} mm3 "
                    f"— {verdict.summary}"
                )
                for problem in verdict.problems:
                    self.progress.emit(f"[export] ⚠ {problem}")
                # A base-curve template can be a perfectly closed solid and still
                # be the wrong part: `verify_mesh` cannot see that a mounting hole
                # broke through the rim, because the breach leaves a clean notch.
                if spec["mode"] == "block":
                    from guildmodel.core.cam.block_ops import hole_fit_warnings
                    for w in hole_fit_warnings(spec["lens"], spec["block"]):
                        self.progress.emit(f"[export] ⚠ {w}")
                mesh.export(str(path))
                written.append(str(path))
            self.finished.emit(written)
        except _Canceled:
            self.canceled.emit()
        except Exception:
            self.error.emit(traceback.format_exc())


# ------------------------------------------------------------------ tool library

def _tools_cfg() -> dict:
    """The effective tool table: shipped ``config/tools.yaml`` merged with the
    user's library (``~/.guildmodel/tools.yaml``) — the single tool source for the
    CAM combos, generation, the post, and the sim (BUILDPLAN M7.8)."""
    from guildmodel.gui import tool_store
    return tool_store.effective()


def _apply_appearance_prefs(prefs: dict) -> None:
    """Push the persisted Appearance prefs into the theme module (startup and
    Preferences-OK): viewport preset, 3D light rig, model surface color, and
    the toolpath-overlay palette. Surfaces re-pull on their next refresh."""
    vp = prefs.get("viewport") or {}
    theme.apply_viewport(vp.get("preset", "auto"), vp.get("custom_bg"))
    r3 = prefs.get("render3d") or {}
    theme.set_lighting(r3)
    theme.set_mesh_color(r3.get("model_color") or None)
    theme.set_toolpath_palette(prefs.get("toolpath_palette"))
    theme.set_layer_overrides(prefs.get("layer_colors"))
    theme.set_grid(prefs.get("grid"))


def _castle_inlay_seats(relief, castle, hinge_polys, inlay_polys, cam, tools_cfg, tool):
    """The front's inlay seats as the program cuts them, and the Inlays op
    groups the reach check reads (§8a). Empty without the layer."""
    if not (castle.inlays and inlay_polys):
        return [], []
    from guildmodel.core.cam.castle_ops import resolve_tool
    from guildmodel.core.cam.inlay_ops import inlay_op_groups
    from guildmodel.core.geometry.heights import zone_heights
    from guildmodel.core.geometry.inlays import inlay_cuts, zone_reference
    from guildmodel.core.geometry.pocket_floor import castle_pocket_floors
    heights = zone_heights(relief.partition, castle, None)
    seats = inlay_cuts(
        castle.inlays, list(inlay_polys),
        castle_pocket_floors(hinge_polys, castle, relief.partition, heights),
        posterior_reference=zone_reference(relief.partition, heights))
    default = resolve_tool(cam.tool_for_op("Inlays"), tools_cfg, default=tool)
    return seats, inlay_op_groups(seats, tools_cfg, default)


def _temple_inlay_seats(outline, temple, hinge_polys, inlay_polys, tools_cfg):
    """A temple's inlay seats on its placed blank, and the Inlays op groups."""
    if not (temple.inlays and inlay_polys):
        return [], []
    from guildmodel.core.cam.castle_ops import resolve_tool
    from guildmodel.core.cam.inlay_ops import inlay_op_groups
    from guildmodel.core.geometry.inlays import inlay_cuts
    from guildmodel.core.geometry.pocket_floor import temple_pocket_floors
    seats = inlay_cuts(temple.inlays, list(inlay_polys),
                       temple_pocket_floors(hinge_polys, temple, outline),
                       posterior_reference=temple.blank_thickness_mm)
    return seats, inlay_op_groups(seats, tools_cfg,
                                  resolve_tool(temple.hinge_tool, tools_cfg))


def _inlay_sheet(seats, thin, anterior_posted: bool = False) -> list[dict]:
    """The setup sheet's inlay rows: each seat, its face and depth, what it is
    relative to, whether this program posts it, and whether its floor keeps
    the minimum thickness (`thin` names the ones that do not)."""
    failing = {w.seat for w in thin}
    rows = []
    for seat in seats:
        f = seat.feature
        name = f.label or f.id
        rows.append({
            "seat": name, "face": seat.face, "depth_mm": round(seat.depth_mm, 3),
            "relative_to": f.relative_to, "mode": f.mode,
            "posted": bool(seat.posterior) or anterior_posted,
            "thickness_ok": name not in failing,
        })
    return rows


def _op_overlay(ops) -> list[dict]:
    """Per-op cutting paths (design mm) for the 2D toolpath overlay (M7.11)."""
    return [{"name": op.name, "tool": op.tool_name or "",
             "paths": [[(float(p[0]), float(p[1])) for p in path] for path in op.paths]}
            for op in ops]


def _op_tool_geom(ops, default_tool: dict | None) -> dict:
    """Per-op tool geometry for the moving-tool render (BUILDPLAN M7.12.2): the
    cutting shape (type / radius / V-angle) plus shank & flute length from the op's
    tools.yaml entry (or the global default), keyed by op name to match
    ``RemovalPlayback.frame_labels``."""
    out: dict = {}
    for op in ops:
        t = op.tool or default_tool or {}
        r = t.get("radius_mm")
        if r is None:
            d = t.get("diameter_mm")
            r = (d / 2.0) if d else 1.5875
        out[op.name] = {
            "type": t.get("type", "flat"),
            "radius_mm": float(r),
            "included_angle_deg": float(t.get("included_angle_deg", 0.0) or 0.0),
            "flute_length_mm": float(t.get("flute_length_mm", 0.0) or 0.0),
            "shank_diameter_mm": float(t.get("shank_diameter_mm", 0.0) or 0.0),
        }
    return out


def _run_tool_geom(runs, tools_cfg: dict, default_tool: dict | None) -> dict:
    """`_op_tool_geom` for a program's runs: the op labels the post wrote, each
    with the geometry of the tool announced over it."""
    class _Op:
        def __init__(self, name, tool):
            self.name, self.tool = name, tool
    seen: dict = {}
    for r in runs:
        if r.label and r.label not in seen:
            seen[r.label] = tools_cfg.get(r.tool) if r.tool else None
    return _op_tool_geom([_Op(n, t) for n, t in seen.items()], default_tool)


#: Where the verdict's stock and target both end, below the part: the volumes
#: are measured between the two, so what lies under both counts for nothing,
#: and a column cut below it is cut through.
VERDICT_BOTTOM_MM = -1.0
#: How closely a rapid is tested against the stock, mm along its path; a
#: rapid through stock crosses far more than this.
RAPID_CHECK_MM = 0.5
#: How closely a cut's shank is tested, mm along the cut; the shank is a
#: cylinder wider than this, so what it enters it enters for longer.
SHANK_CHECK_MM = 1.0


#: The program a two-sided job in one file is stored as (2.0): the anterior,
#: the flip's pause, the posterior.
TWO_SIDED_ONE_FILE = "two_sided_cut.nc"


def split_two_sided(text: str) -> tuple[str, str]:
    """A two-sided program in one file as its two setups' programs: the
    anterior, through the flip's pause, and the posterior from its own
    ``; Side:`` line, given the header's modes so it reads alone."""
    lines = text.splitlines()
    sides = [i for i, ln in enumerate(lines) if ln.startswith("; Side:")]
    if len(sides) < 2:
        return text, ""
    cut = sides[1]
    return ("\n".join(lines[:cut]) + "\n",
            "G90\nG21\nG17\n" + "\n".join(lines[cut:]) + "\n")


def frame_programs(programs: dict) -> tuple[str | None, str | None]:
    """The frame front's posterior program and, on a two-sided job, its
    anterior's, from what the job stored (2.0): ``posterior_cut.nc`` and
    ``anterior_cut.nc``, or both from ``two_sided_cut.nc``."""
    if TWO_SIDED_ONE_FILE in programs:
        anterior, posterior = split_two_sided(programs[TWO_SIDED_ONE_FILE])
        return posterior, anterior or None
    return programs.get("posterior_cut.nc"), programs.get("anterior_cut.nc")


def temple_programs(programs: dict) -> tuple[str | None, str | None]:
    """A temple's program and, on a two-sided job, its anterior's, from what
    the job stored (2.1): ``temple_cut.nc`` and ``temple_anterior_cut.nc``,
    or both from ``temple_two_sided_cut.nc``. A one-file temple job had no
    program the simulation would read."""
    from guildmodel.core.cam.two_sided import (
        TEMPLE_ANTERIOR_PROGRAM, TEMPLE_ONE_FILE, TEMPLE_POSTERIOR_PROGRAM)
    if TEMPLE_ONE_FILE in programs:
        anterior, posterior = split_two_sided(programs[TEMPLE_ONE_FILE])
        return posterior, anterior or None
    return programs.get(TEMPLE_POSTERIOR_PROGRAM), programs.get(TEMPLE_ANTERIOR_PROGRAM)


def join_setups(report, lines, status_a: str, lines_a: list, plan_a, plan, flip_desc: dict):
    """A two-sided job's two simulations as one (2.0; shared by the front
    and a temple since 2.1): the lines prefixed by their setup, the
    anterior's failure or warning carried onto the posterior's report, and
    one `SetupsPlan` with the flip between. Returns ``(report, lines, plan)``."""
    import dataclasses
    from guildmodel.core.stock.playback import SetupsPlan
    lines = [f"Anterior: {ln}" for ln in lines_a] + [f"Posterior: {ln}" for ln in lines]
    if status_a == "fail" and report.status() != "fail":
        report = dataclasses.replace(
            report, faults=tuple(report.faults) + ("Anterior: the cut is incomplete",))
    elif status_a == "warn" and report.status() == "ok":
        # the anterior's warning was dropped with its report
        report = dataclasses.replace(
            report, warnings=tuple(report.warnings)
            + ("Anterior: short of the model or gouged; see its lines",))
    plan = SetupsPlan([plan_a, plan], names=["Anterior", ""], flips=[flip_desc])
    return report, lines, plan


def sculpts_left_off(castle, kernel: str) -> str:
    """The sentence for a front whose sculpts the kernel in use does not build,
    or "": sculpts (M22) are the mesh kernel's alone, and the B-Rep and raster
    kernels build and cut the front without them."""
    sculpts = (castle.resolved_sculpts()
               if castle is not None and hasattr(castle, "resolved_sculpts") else [])
    if kernel == "mesh" or not sculpts:
        return ""
    name = {"brep": "B-Rep", "raster": "raster"}.get(kernel, kernel)
    n = len(sculpts)
    return (f"The {name} kernel builds no sculpts: this front's {n} sculpt"
            f"{'s are' if n != 1 else ' is'} left off, and kept for the mesh kernel.")


def _release_faults(verdict, relief, level_mm: float, *, perimeter: bool = True,
                    eyewires: bool = True) -> list[str]:
    """Whether the program released the part and opened its lenses, read off
    the stock it left: above `level_mm` over the stock's bottom (the skin, or
    the tabs' height), the body may join neither the stock round the grid's
    edge, past the perimeter's cut, nor the core of a lens opening, past the
    eyewire's. The verdict looks inside the body only, so a through-cut that
    stopped short, or skipped an opening, passed it (the 2.0 bug hunt).
    `perimeter` and `eyewires` say which cuts this side is to make: a cut the
    maker switched off, or one left to the other side, is not asked for."""
    import numpy as np
    from scipy.ndimage import label
    from shapely import contains_xy, prepare
    from shapely.geometry import Polygon
    from guildmodel.core.geometry.regions import body_interiors

    f = relief.field
    top = verdict.top(empty=-np.inf).z
    bottom = relief.stock_bottom.z if relief.stock_bottom is not None else 0.0
    solid = top > bottom + level_mm
    lab, _n = label(solid, structure=np.ones((3, 3), dtype=bool))
    body = set(np.unique(lab[relief.inside & solid])) - {0}
    rows, cols = f.z.shape
    xs = f.origin[0] + np.arange(cols) * f.resolution
    ys = f.origin[1] + np.arange(rows) * f.resolution
    X, Y = np.meshgrid(xs, ys)
    part = relief.partition
    out = []
    if perimeter:
        edge = np.zeros_like(solid)
        edge[0, :] = edge[-1, :] = edge[:, 0] = edge[:, -1] = True
        # Only the edge past the part is the blank. A pressed blank's grid is
        # the back's footprint with its margin, and its leaning walls carry
        # the front's footprint past it at the two ends (M25): the part's own
        # material stands on the grid's edge there, with the cut beyond it.
        reach = part.body.buffer(f.resolution)
        prepare(reach)
        edge &= ~contains_xy(reach, X.ravel(), Y.ravel()).reshape(rows, cols)
        if body & set(np.unique(lab[edge & solid])):
            out.append("The part is not released: the perimeter leaves it joined to the blank")
    if eyewires and body:
        for ring in body_interiors(part.body):
            if part.is_hole(ring):
                continue
            core = Polygon(ring).buffer(-4.0)          # past any eyewire's cut
            if core.is_empty:
                continue
            prepare(core)
            m = contains_xy(core, X.ravel(), Y.ravel()).reshape(rows, cols) & solid
            if body & set(np.unique(lab[m])):
                out.append("A lens opening is not cut out: the eyewire leaves it joined to the rim")
                break
    return out


def _simulate_program(program: str, relief, tools_cfg: dict, default_tool: dict, *,
                      init_z: float, stock_field, feed_mmpm: float, partition=None,
                      progress=None, verdict0=None, blank0=None, carry: dict | None = None,
                      work_offset=(0.0, 0.0, 0.0), release_level_mm: float | None = None,
                      release_cuts: tuple = (True, True)):
    """The simulation of a posted program (BUILDPLAN M21 §6.5): the verdict on
    the relief's grid, and the playback over the blank, both from one parse.

    The verdict stock starts at `init_z` over the relief grid, with its
    bottom where the target's is, and is compared with the
    relief's surface by `core.stock.compare` — today's `CutReport`, cell for
    cell, with the volumes added. On the way, each rapid is tested against the
    stock as it stands and each cut's shank against what its flutes left: a
    rapid through stock or a shank in it is a fault that fails the verdict
    (§6.5), reported, never stamped. The playback is a `StockPlan` over
    `stock_field`, the blank as listed, cut by the same runs; the viewer plays
    it. Returns ``(report, lines, plan, runs)``.

    For a setup of a two-sided job (2.0) `verdict0` and `blank0` are the
    stock as that setup finds it, turned over: the fresh blank for the
    anterior, the anterior's result for the posterior. The verdict and the
    playback start from them rather than from a box and the listed blank.
    `carry`, when given,
    receives the finished verdict stock and the playback's final stock so a
    caller can hand them on.

    `work_offset` is the program zero the program was posted with
    (`ProgramZero.work_offset`): its coordinates are the design frame's plus
    the offset, and the relief is in the design frame. A stored program with
    a corner or a top-face zero was read unshifted and failed its verdict.
    """
    import numpy as np
    from guildmodel.core.relief.heightfield import Heightfield
    from guildmodel.core.stock import (DexelStock, ToolShape, collisions, compare, cut,
                                       parse_program, poses_for_run, shank_shape)
    from guildmodel.core.stock.playback import build_stock_plan

    runs = parse_program(program, work_offset=work_offset)
    shapes: dict = {}
    shanks: dict = {}

    def tool_of(name):
        t = tools_cfg.get(name) if name else None
        return t or default_tool

    def shape_of(name):
        if name not in shapes:
            shapes[name] = ToolShape.from_tool(tool_of(name))
        return shapes[name]

    def shank_of(name):
        if name not in shanks:
            shanks[name] = shank_shape(tool_of(name))
        return shanks[name]

    f = relief.field
    rows, cols = f.z.shape
    if progress is not None:
        progress("Reading the program onto the stock", 0.6)
    if verdict0 is not None:
        if verdict0.shape != (rows, cols):
            raise ValueError("the carried stock is not on the relief's grid")
        verdict = verdict0
    else:
        verdict = DexelStock.from_box(-1e9, -1e9, 1e9, 1e9, VERDICT_BOTTOM_MM, float(init_z),
                                      f.resolution, origin=f.origin, shape=(rows, cols))
    # the stock before the program, so a deep gouge is measured in what was cut
    top0 = verdict.top(empty=np.nan).z.copy()
    bottom0 = verdict.bottom(empty=np.nan).z.copy()
    footprints: dict = {}

    def footprint_of(shp):
        if shp not in footprints:
            footprints[shp] = shp.footprint(f.resolution)
        return footprints[shp]

    rapid_spacing = max(f.resolution, RAPID_CHECK_MM)
    shank_stride = max(1, int(round(SHANK_CHECK_MM / f.resolution)))
    rapid_hits: dict = {}
    shank_hits: dict = {}
    for i, run in enumerate(runs):
        shp = shape_of(run.tool)
        if not run.is_cut:
            if i == 0:
                continue        # from the parser's assumed start, not a move the machine makes
            hit = collisions(verdict, poses_for_run(run, rapid_spacing), shp,
                             footprint=footprint_of(shp))
            if hit.any():
                rapid_hits[run.label] = rapid_hits.get(run.label, 0) + int(hit.sum())
            continue
        poses = poses_for_run(run, f.resolution)
        cut(verdict, poses, shp, footprint=footprint_of(shp))
        shank = shank_of(run.tool)
        if shank is not None:
            hit = collisions(verdict, poses[::shank_stride], shank, lift=shank.flute_length_mm,
                             footprint=footprint_of(shank))
            if hit.any():
                shank_hits[run.label] = shank_hits.get(run.label, 0) + int(hit.sum())
    faults = []
    if rapid_hits:
        faults.append(f"Rapid through stock: {sum(rapid_hits.values())} positions in "
                      + ", ".join(rapid_hits))
    if shank_hits:
        faults.append(f"Shank in stock: {sum(shank_hits.values())} positions in "
                      + ", ".join(shank_hits))
    if release_level_mm is not None:
        faults += _release_faults(verdict, relief, release_level_mm,
                                  perimeter=release_cuts[0], eyewires=release_cuts[1])
    inside = relief.inside
    target = DexelStock.from_heightfield(
        Heightfield(z=np.where(inside, f.z, 0.0), origin=f.origin, resolution=f.resolution),
        inside=inside, z_bottom=VERDICT_BOTTOM_MM, k=1)
    # The part reaches down to the stock's own bottom: the anterior of a
    # pressed blank turns the slab over (M25), its underside below the fixed bottom,
    # and the verdict counted the part's own material there as left standing.
    live = target.count > 0
    target.z_bot[0][live] = np.fmin(bottom0, VERDICT_BOTTOM_MM)[live]
    # On a pressed blank (M25) the three-axis cut makes the walls vertical at
    # the front edge where the formed part's lean; the back's rim loses that
    # much by design, and the verdict's rim band allows it.
    lean = float(getattr(relief, "wall_lean_mm", 0.0) or 0.0)
    sreport = compare(verdict, target, inside, partition=partition,
                      gouge_rim_margin_mm=1.7 + lean, wall_lean_mm=lean, top0=top0)
    report = sreport.to_cut_report(np.where(inside, f.z, np.nan), verdict.top(empty=init_z).z,
                                   faults=faults)
    if progress is not None:
        progress("Building playback", 0.85)
    blank = blank0 if blank0 is not None else DexelStock.from_heightfield(stock_field, z_bottom=0.0)
    plan = build_stock_plan([(r, shape_of(r.tool)) for r in runs], blank, feed_mmpm=feed_mmpm)
    plan.op_tool_geom = _run_tool_geom(runs, tools_cfg, default_tool)
    if carry is not None:
        carry["verdict"] = verdict
        carry["stock"] = plan.stock
    return report, report.summary_lines(), plan, runs


# ------------------------------------------------------------------ G-code generation worker

class GCodeWorker(_ProgressWorker):
    """Builds posterior_cut.nc (castle) or front_profile.nc (fallback)
    off the GUI thread."""

    finished = Signal(str, object)   # summary message, op-summary rows | None
    progress = Signal(str)           # log line
    error = Signal(str)              # traceback

    def __init__(
        self, outline, castle, params: dict,
        partition=None, hinge_polys=(), cam_params=None,
        engraving=(), temple=None, is_temple=False, graphics=(),
        inlay_polys=(), sculpt_sources=None, forming=None, bridge=None,
    ) -> None:
        super().__init__()
        self.outline = outline
        self.castle = castle
        # The project's forming (M25): with a pre-formed blank the target is
        # the formed model and the stock the pressed slab.
        self.forming = forming
        self.bridge = bridge
        self.params = params
        self.cam_params = cam_params
        self.partition = partition
        self.hinge_polys = list(hinge_polys)
        self.inlay_polys = list(inlay_polys)   # the INLAY seats (§8a)
        self.sculpt_sources = dict(sculpt_sources or {})   # the sculpts' sources (M22)
        self.engraving = list(engraving)     # ENGRAVING text contours (M6.3 temples)
        self.graphics = list(graphics)       # ENGRAVING curves drawn by hand (engraved as drawn)
        self.temple = temple                 # TempleParams | None
        self.is_temple = is_temple
        self.block_lens = None               # a LENS interior (M6.4 base-curve block)
        self.block = None                    # BaseCurveBlockParams | None
        self.block_overrides = None          # the block component's ComponentCamOverrides (M16)
        self.is_block = False
        self.op_overlay = None               # per-op toolpaths for the 2D overlay (M7.11)
        # inspector inputs (M7.14): captured by the finish handler into the dock
        self.reach_warnings: list = []
        self.clearance_violations: list = []
        self.machine_warnings: list = []
        # .gmodel artifacts (filled by the castle path on success)
        self.programs: dict = {}
        self.machine_dump = None
        self.setup_dict = None

    def run(self) -> None:
        try:
            self._generate()
        except _Canceled:
            self.canceled.emit()
        except Exception as exc:
            # "Every operation is switched off" is the maker's own setting, not a
            # crash — report the sentence, not a traceback (M16 per-op enable).
            from guildmodel.core.cam.castle_ops import NoOperationsError
            from guildmodel.core.cam.two_sided import FlipRefused
            self.error.emit(str(exc) if isinstance(exc, (NoOperationsError, FlipRefused))
                            else traceback.format_exc())

    def _generate_castle(self, tools_cfg: dict, mats_cfg: dict, config_dir: Path) -> None:
        """Five-op posterior program: hinge pockets -> rough -> fine ->
        eyewires -> perimeter, single .nc, onion skin instead of tabs."""
        import numpy as np
        import yaml
        from guildmodel.core.cam.castle_ops import (
            CastleCamParams, fixture_clearance_violations, generate_castle_program,
            op_summaries, require_ops, write_castle_program,
        )
        from guildmodel.core.cam.cuttime import MachineDynamics, estimate_program, format_report
        from guildmodel.core.post import make_post
        from guildmodel.core.post.machine import (
            clamp_cam_to_machine, lint_program, load_machine_profile,
        )
        from guildmodel.core.relief.castle import CUT_RES_MM
        from guildmodel.core.zmap import castle_relief

        p = self.params
        castle = self.castle
        cam = self.cam_params or CastleCamParams()
        tool = tools_cfg.get(cam.tool_name, tools_cfg.get("flat_3175", next(iter(tools_cfg.values()))))
        mat_key = p["material_name"].split()[0].lower()
        mat = mats_cfg.get(mat_key, mats_cfg["acetate"])
        machine = load_machine_profile(cam.machine_name, config_dir)
        self.progress.emit(f"[gcode] Machine: {machine.display_name} · Tool: {cam.tool_name}")

        # Clamp requested feeds / spindle / depth-of-cut to the machine (the
        # material caps DOC too); choose arc vs. linearized output.
        cam, clamp = clamp_cam_to_machine(cam, machine, mat)
        for w in clamp.warnings:
            self.progress.emit(f"[gcode] machine: {w}")

        self.progress.emit(f"[gcode] Castle: building relief ({self.kernel})…")
        relief = castle_relief(
            self.partition, castle, self.hinge_polys, kernel=self.kernel,
            resolution=CUT_RES_MM, progress=self._progress,
            inlays=self.inlay_polys, sculpt_sources=self.sculpt_sources,
            forming=self.forming, bridge=self.bridge,
        )
        flat_programs: dict = {}
        flat_setups: list = []
        if relief.preformed:
            # A pressed blank (M25): the pressed slab is the stock, the formed
            # model the target, the walls lean, the groove waits. A second
            # side on the curved blank waits for the nest fixture work.
            self.progress.emit(
                f"[gcode] Pre-formed blank: the target is the formed model; the walls lean "
                f"{relief.wall_lean_mm:.2f} mm between the front's edge and the back's, and "
                "a three-axis cut makes them vertical at the front's.")
            if cam.two_sided != "off":
                self.progress.emit("[gcode] Two-sided on the pressed blank: the anterior first, "
                                   "the slab back down over the dome nest, then the flip into "
                                   "the cup, front down, for the posterior.")
            if getattr(castle.stock, "apertures_first", False):
                # The hybrid: the eyewires, the holes and the groove cut flat
                # before pressing, in a program of their own; the pressed
                # blank arrives with its apertures open.
                flat_castle = castle.model_copy(update={"stock": castle.stock.model_copy(
                    update={"preformed": False, "apertures_first": False})})
                flat_relief = castle_relief(
                    self.partition, flat_castle, self.hinge_polys, kernel=self.kernel,
                    resolution=CUT_RES_MM, progress=self._progress,
                    inlays=self.inlay_polys, sculpt_sources=self.sculpt_sources)
                keep = {"Eyewires", "Holes", "Lens Groove"}
                flat_cam = cam.model_copy(update={"op_enabled": {
                    **{n: False for n in ("Component Pockets", "Rough Relief", "Fine Relief",
                                          "Features", "Emboss Finish", "Inlays", "Perimeter")},
                    **{n: True for n in keep}}})
                flat_ops = generate_castle_program(
                    flat_relief, flat_castle, self.hinge_polys, tool, params=flat_cam,
                    progress=self._progress, tools_cfg=tools_cfg, inlay_polys=self.inlay_polys)
                flat_ops = [op for op in flat_ops if op.paths]
                if flat_ops:
                    flat_programs["apertures_cut.nc"] = flat_ops
                    from guildmodel.core.project.schema import Setup
                    flat_setups.append(Setup(
                        side="posterior", wcs="G54", program="apertures_cut.nc",
                        stock_top_mm=flat_castle.stock.total_pad_height_mm,
                        notes=["flat, before pressing: the apertures and the groove"]))
                    self.progress.emit("[gcode] Apertures first: eyewires, holes and the groove "
                                       "cut flat in apertures_cut.nc, before pressing.")
                cam = cam.model_copy(update={"op_enabled": {
                    **cam.op_enabled, "Eyewires": False, "Holes": False, "Lens Groove": False}})
        self.progress.emit("[gcode] Castle: generating the operations…")
        note = sculpts_left_off(castle, self.kernel)
        if note:
            self.progress.emit(f"[gcode] {note}")
        from guildmodel.core.cam.two_sided import plan_two_sided
        # The flip (M26): by the machine's rotary when the profile has one and
        # the blank is on the rotary bar; by hand about the fixture's flip line
        # otherwise. A test or a dialog may name the mount directly.
        with open(config_dir / "fixtures" / "guild_cnc.yaml", encoding="utf-8") as fh:
            fixture = yaml.safe_load(fh) or {}
        mount = getattr(self, "fixture_mount", None) or fixture.get("mount", "flat")
        flip = "rotary" if (machine.has_rotary and mount == "rotary_bar") else "manual"
        job = plan_two_sided(relief, castle, self.hinge_polys, tool, cam, tools_cfg,
                             inlay_polys=self.inlay_polys, progress=self._progress,
                             flip=flip, rotary=machine.rotary if flip == "rotary" else None)
        if job.two_sided and flip == "rotary":
            # The turn sweeps the blank's radius about the axis: refuse to post a
            # flip whose swing the profile cannot show clears the tool.
            from guildmodel.core.cam.two_sided import FlipRefused, rotary_swing_problem
            problem = rotary_swing_problem(machine, castle.stock, fixture.get("rotary_bar"))
            if problem:
                raise FlipRefused(problem)
            self.progress.emit(
                f"[gcode] Indexed flip: the rotary turns the blank {job.setups[-2].a_deg:+.0f} "
                f"degrees about {machine.rotary.about} for the anterior, and back for the "
                "posterior; no pause.")
        if flat_setups:
            job.setups = flat_setups + job.setups
            job.setups[-1].notes = list(job.setups[-1].notes) + ["on the pressed blank, in the nest"]
        for note in job.notes:
            self.progress.emit(f"[gcode] {note}")
        ops = require_ops(job.posterior, "The frame front")
        skin_lost = 0
        if job.two_sided:
            # The anterior first, front face up, and only what its features
            # need; then the flip, and the posterior as a one-sided job cuts
            # it (the maker, 2026-10-17).
            self.progress.emit(
                f"[gcode] Two-sided job: the anterior first, front face up, "
                f"{len(job.anterior)} ops in G55 (" + ", ".join(job.setups[-2].notes)
                + f"); then the flip, and the posterior as a one-sided job cuts it, "
                f"{len(ops)} ops in G54.")
            for op in job.anterior:
                zmin, zmax = op.z_range()
                self.progress.emit(
                    f"[gcode]   Anterior · {op.name}: {len(op.paths)} paths, "
                    f"Z {zmin:.2f}..{zmax:.2f}" + (f" · {op.tool_name}" if op.tool_name else ""))
            # what the anterior leaves of the hold the posterior relies on
            from guildmodel.core.cam.two_sided import skin_hold_notes, skin_holds
            for warn, line in skin_hold_notes(skin_holds(relief, castle, cam)):
                self.progress.emit(f"[gcode] {'⚠ ' if warn else ''}{line}")
                skin_lost += int(warn)
        for op in ops:
            zmin, zmax = op.z_range()
            tag = f" · {op.tool_name}" if (cam.is_multi_tool() and op.tool_name) else ""
            self.progress.emit(
                f"[gcode]   {op.name}: {len(op.paths)} paths, Z {zmin:.2f}..{zmax:.2f}{tag}"
            )

        # Tool-reach gating (BUILDPLAN M6.1 task 3): warn when an op's tool can't
        # reach its feature, suggesting a fitting tool.
        from guildmodel.core.cam.castle_ops import (
            analyze_program_reach, build_tool_settings, count_tool_changes,
            depth_reach_warnings, feature_reach_warnings, relief_tool_warnings,
            unmachined_top_warnings,
        )
        # The inlay seats (§8a): a seat its tool cannot enter is named with
        # one that fits; a seat too near the other face is named too, and an
        # anterior seat is said to be modeled and not posted.
        from guildmodel.core.cam.inlay_ops import (
            anterior_inlay_notes, inlay_thickness_warnings)
        seats, groups = _castle_inlay_seats(relief, castle, self.hinge_polys,
                                            self.inlay_polys, cam, tools_cfg, tool)
        reach = analyze_program_reach(ops, self.hinge_polys, tools_cfg,
                                      inlay_groups=groups)
        reach = list(reach) + depth_reach_warnings(ops, self.castle.stock.total_pad_height_mm)
        reach += feature_reach_warnings(self.castle, ops, tools_cfg)
        # A ball on a terrace op posts a Z-heavy program the guard will flag;
        # say why here, before the export hold's dialog does (M-Z5).
        reach += relief_tool_warnings(ops)
        thin = inlay_thickness_warnings(relief, seats)
        reach += thin
        for r in reach:
            self.progress.emit(f"[gcode] ⚠ reach: {r.message()}")
        from guildmodel.core.cam.castle_ops import op_notes
        # an anterior seat is the anterior setup's on a two-sided job (2.0)
        for w in op_notes(ops) + ([] if job.two_sided else anterior_inlay_notes(
                seats, "Two-sided on the Cut tab cuts it first, front face up")):
            self.progress.emit(f"[gcode] ⚠ {w}")

        # A zone standing at the stock top keeps an uncut cap — raw blank
        # standing proud of everything machined around it. The shipped defaults
        # coincide exactly (nosepad 10.0 on 6.0 + 4.0), so say so before the cut
        # rather than let it be discovered on the part.
        for w in unmachined_top_warnings(relief, self.castle):
            self.progress.emit(f"[gcode] ⚠ uncut cap: {w.message()}")

        with open(config_dir / "fixtures" / "guild_cnc.yaml", encoding="utf-8") as fh:
            fixture = yaml.safe_load(fh)
        violations = fixture_clearance_violations(ops, fixture, tool["radius_mm"])
        for v in violations:
            self.progress.emit(f"[gcode] WARNING: {v}")

        # Lens bevel groove (V1): soft checks — form-tool mismatch, flanks
        # breaking the wall top / anterior face.
        if getattr(relief, "groove", None) is not None:
            from guildmodel.core.cam.castle_ops import groove_warnings
            g_tool = next((op.tool for op in ops if op.name == "Lens Groove"),
                          None) or tool
            heights = [castle.zones.for_kind(z.kind)
                       for z in relief.partition.zones]
            for w in groove_warnings(relief.groove, g_tool,
                                     min(heights) if heights else 0.0):
                self.progress.emit(f"[gcode] WARNING groove: {w}")

        # Multi-tool jobs (BUILDPLAN M6.1): assemble per-tool feeds (tool override
        # or material, clamped to the machine) and the Tn map; single-tool jobs
        # leave tool_settings None and post exactly as before. A lens-groove job
        # is ALWAYS multi-tool: the drageoir op is not in POSTERIOR_OPS, so
        # is_multi_tool() alone can't see it (V1).
        # Every tool's feeds resolve one way — the project's row for the tool,
        # else the tool's library feeds, else the material row — and clamp to
        # the machine (2026-09-27). A single-tool job still posts without a
        # tool block, but at *its* tool's resolved feeds: it took the material
        # row while the Cut tab's row for that tool read "this project".
        resolved, ts_warns = build_tool_settings(
            ops, tools_cfg,
            default_feed=clamp.feed_rate_mmpm,
            default_plunge=clamp.plunge_rate_mmpm,
            default_spindle=clamp.spindle_rpm,
            machine=machine,
            tool_feeds=cam.tool_feeds,
        )
        for w in ts_warns:
            self.progress.emit(f"[gcode] tool: {w}")
        tool_settings = None
        # ...or a seat on its own tool (§8a): the ops say what they carry.
        if (cam.is_multi_tool() or getattr(relief, "groove", None) is not None
                or len({op.tool_name for op in ops if op.tool_name}) > 1):
            tool_settings = resolved
            n_changes = count_tool_changes(ops)
            tools_list = ", ".join(f"T{s.number} {n}" for n, s in tool_settings.items())
            self.progress.emit(
                f"[gcode] Multi-tool: {tools_list} · {n_changes} tool change(s) "
                f"({machine.tool_change_mode.upper()})"
            )
        # Program zero / G54 datum (BUILDPLAN M6.2): a post-time offset so the
        # chosen stock-box datum lands at work zero; geometry/sim stay in the
        # design frame. Fixture mode = identity.
        work_offset = cam.program_zero.work_offset(castle.stock)
        datum = cam.program_zero.datum_world(castle.stock)
        self.progress.emit(
            f"[gcode] Program zero: {cam.program_zero.label()} · "
            f"offset ({work_offset[0]:+.2f}, {work_offset[1]:+.2f}, {work_offset[2]:+.2f}) mm"
        )

        # The stock's top: the slab and its pad block, or on a pressed blank
        # (M25) the slab's own highest point, which the safe plane must clear.
        stock_top_mm = (float(np.nanmax(relief.stock_top.z)) if relief.preformed
                        else castle.stock.total_pad_height_mm)
        from guildmodel.core.cam.castle_ops import fixture_screws, work_holding_keepouts
        from guildmodel.core.cam.two_sided import flip_pause_text, pad_on, spacer_note

        def keepouts(body, stock, settings, first_dia, is_hole, screws):
            # the fixture's screws, and every tool in the program: the
            # keep-outs were sized for the first op's tool alone
            widest = max([first_dia] + [ts.diameter_mm for ts in settings.values()])
            return tuple(work_holding_keepouts(
                body, stock, widest / 2.0,
                screw_head_diameter_mm=cam.screw_head_diameter_mm,
                margin_mm=cam.screw_keepout_margin_mm, is_hole=is_hole, screws=screws))

        # the fixture's flip line, machine X, on every setup before anything
        # quotes it
        flip = (fixture.get("blank_zones", {}).get("front", {}).get("flip_axis_x_mm"))
        for st in job.setups:
            st.flip_axis_x_mm = flip
        one_file = job.two_sided and cam.two_sided_output == "one_file"
        setup_p = job.setups[-1]
        # In a two-sided job the posterior follows the flip: its program says
        # so, and the probe, when it is on, re-establishes Z after the turn.
        preamble_p: list = []
        if job.two_sided:
            if not one_file and setup_p.flip != "rotary":
                preamble_p.append(f"; After anterior_cut.nc: {flip_pause_text(setup_p)}")
            # the face the posterior's Z is taken from after the turn: the
            # blank's back, or a pressed slab's highest point (M25)
            if relief.preformed:
                where, z_face = "the slab's highest point", stock_top_mm
            else:
                where = ("the blank's back, off the pad block" if pad_on(castle.stock)
                         else "the blank's back")
                z_face = float(castle.stock.blank_thickness_mm)
            zpost = make_post(machine, job_name="", material="", tool_diameter_mm=0.0,
                              spindle_rpm=0, feed_rate_mmpm=0.0, plunge_rate_mmpm=0.0,
                              safe_z_mm=cam.safe_z_for(stock_top_mm), work_offset=work_offset)
            if "Z" in setup_p.reprobe:
                preamble_p += zpost.probe_z_block(z_face, cam.probe_plate_mm,
                                                  where=where, wcs_slot=1)
            elif setup_p.flip != "rotary":
                # a zero on the blank's bottom is the bed, which the flip does
                # not move; a top-face zero is the face now on top, the back
                preamble_p.append("; Z0: the bed, as for the anterior; the flip does not move it"
                                  if abs(work_offset[2]) < 5e-4
                                  else zpost.rezero_note(z_face, where))

        def post_posterior(*, start=True, preamble=(), current_tool=None,
                           settings=None, multi=None) -> str:
            """The posterior as a one-sided job posts it, or its part of a
            two-sided program in one file (`start` False)."""
            settings = resolved if settings is None else settings
            multi = (tool_settings is not None) if multi is None else multi
            first = settings.get(ops[0].tool_name) if ops else None
            post = make_post(machine,
                job_name="posterior_cut",
                material=p["material_name"],
                tool_diameter_mm=first.diameter_mm if first else tool["diameter_mm"],
                spindle_rpm=first.spindle_rpm if first else clamp.spindle_rpm,
                feed_rate_mmpm=first.feed_rate_mmpm if first else clamp.feed_rate_mmpm,
                plunge_rate_mmpm=first.plunge_rate_mmpm if first else clamp.plunge_rate_mmpm,
                safe_z_mm=cam.safe_z_for(stock_top_mm),
                feed_plane_mm=stock_top_mm + 1.0,   # rapid-descent floor
                work_offset=work_offset,
                spindle_spinup_s=machine.spindle_spinup_s,
                preamble=list(preamble),
            )
            if cam.link_retracts:
                post.link_clearance_z_mm = stock_top_mm + cam.link_clearance_mm
                post.link_keepouts = keepouts(relief.partition.body, castle.stock, settings,
                                              post.tool_diameter_mm, relief.partition.is_hole,
                                              fixture_screws(fixture, "front"))
            write_castle_program(
                ops, post, side="Posterior Cut" if start else "Posterior Cut (after the flip)",
                arc_tol_mm=clamp.arc_tol_mm,
                contour_stepdown_mm=cam.contour_stepdown_mm,
                contour_ramp_angle_deg=cam.contour_ramp_angle_deg,
                contour_lead_in=cam.contour_lead_in,
                tool_settings=settings if (multi or post.names_every_tool) else None,
                tool_change_mode=machine.tool_change_mode,
                start=start, current_tool=current_tool,
            )
            return post.to_string()

        self._progress("Writing program", 0.95)
        # The program is kept in the project (.gmodel) by default — no loose .nc
        # is written here; File ▸ Export G-code writes a standalone file on
        # demand (mirrors Export STL).
        text = post_posterior(preamble=preamble_p)
        self.progress.emit(f"[gcode] posterior_cut.nc generated ({len(text):,} bytes)")

        # Lint against the machine + estimate cut time (machine dynamics).
        text = self._check_z_profile(text)          # M-Z1 Z-profile guard
        machine_warnings = lint_program(text, machine)
        for w in machine_warnings:
            self.progress.emit(f"[gcode] ⚠ machine: {w}")
        self.reach_warnings = list(reach)                 # M7.14 inspector inputs
        self.clearance_violations = list(violations)
        self.machine_warnings = list(machine_warnings)
        report = estimate_program(
            text, MachineDynamics.from_profile(machine),
            tool_change_seconds=machine.tool_change_seconds,
        )
        self.progress.emit("[gcode] Estimated cut time —\n" + format_report(report))

        summary = ("Posterior program generated and stored in the project.\n"
                   "Save the project (Ctrl+S) to keep it in the .gmodel, or "
                   "File ▸ Export G-code for a standalone .nc.")
        summary += (f"\n\nMachine: {machine.display_name}"
                    f"\nProgram zero: {cam.program_zero.label()}"
                    f"\nEstimated cycle: {report.cycle_seconds / 60:.1f} min "
                    f"(cut {report.cutting_only_seconds / 60:.1f} min)")
        if tool_settings:
            summary += (f"\nMulti-tool: {len(tool_settings)} tools, "
                        f"{report.n_tool_changes} change(s) — "
                        f"{report.total_seconds / 60:.1f} min incl. changes")
        if reach:
            summary += f"\n\n⚠ {len(reach)} tool-reach warning(s) — see log."
        if thin:
            summary += ("\n⚠ " + ", ".join(f"seat '{w.seat}'" for w in thin)
                        + " too close to the other face — see the Inspector.")
        if violations:
            summary += f"\n⚠ {len(violations)} fixture clearance warning(s) — see log."
        if machine_warnings:
            summary += f"\n⚠ {len(machine_warnings)} machine compliance warning(s) — see log."
        if skin_lost:
            summary += (f"\n⚠ The anterior takes the hold off {skin_lost} whole ring(s) "
                        "— see log.")
        rows = op_summaries(ops, feed_rate_mmpm=clamp.feed_rate_mmpm,
                            tool_settings=resolved)
        self.op_overlay = _op_overlay(ops)

        # Stash artifacts for the .gmodel container (M5.1); read on the GUI thread.
        self.programs = {"posterior_cut.nc": text}
        for name, flat_ops in flat_programs.items():
            # the hybrid's flat program (M25), posted with the same settings
            first_f = resolved.get(flat_ops[0].tool_name) if flat_ops else None
            post_f = make_post(machine,
                job_name=name.replace(".nc", ""), material=p["material_name"],
                tool_diameter_mm=first_f.diameter_mm if first_f else tool["diameter_mm"],
                spindle_rpm=first_f.spindle_rpm if first_f else clamp.spindle_rpm,
                feed_rate_mmpm=first_f.feed_rate_mmpm if first_f else clamp.feed_rate_mmpm,
                plunge_rate_mmpm=(first_f.plunge_rate_mmpm if first_f
                                  else clamp.plunge_rate_mmpm),
                safe_z_mm=cam.safe_z_for(castle.stock.total_pad_height_mm),
                feed_plane_mm=castle.stock.total_pad_height_mm + 1.0, work_offset=work_offset,
                spindle_spinup_s=machine.spindle_spinup_s)
            # clamped to the machine as the posterior is: the feeds as asked went
            # out to a program the machine could not run (the 2.0 bug hunt)
            settings_f, _ = build_tool_settings(
                flat_ops, tools_cfg,
                default_feed=clamp.feed_rate_mmpm, default_plunge=clamp.plunge_rate_mmpm,
                default_spindle=clamp.spindle_rpm, machine=machine,
                tool_feeds=cam.tool_feeds)
            write_castle_program(
                flat_ops, post_f, side="Apertures Cut (flat, before pressing)",
                arc_tol_mm=clamp.arc_tol_mm, contour_stepdown_mm=cam.contour_stepdown_mm,
                contour_ramp_angle_deg=cam.contour_ramp_angle_deg,
                contour_lead_in=cam.contour_lead_in,
                tool_settings=(settings_f if (len(settings_f) > 1 or post_f.names_every_tool)
                               else None),
                tool_change_mode=machine.tool_change_mode)
            text_f = self._check_z_profile(post_f.to_string(), more=True)
            for w in lint_program(text_f, machine):
                self.progress.emit(f"[gcode] ⚠ machine ({name}): {w}")
                self.machine_warnings.append(w)
            self.programs[name] = text_f
            self.progress.emit(f"[gcode] {name} generated ({len(self.programs[name]):,} bytes)")
        self.machine_dump = machine.model_dump()
        anterior_report = None
        if job.two_sided:
            # The anterior (2.0): cut first, front face up, in G55; its own
            # program, or the first part of one with the flip's pause.
            castle_a, relief_a = job.castle_anterior, job.relief_anterior
            setup_a = job.setups[-2]
            # the front face's height: the stack's on its spacer, the sheet's,
            # or a pressed slab's bottom turned over (M25)
            top_a = (float(np.nanmax(relief_a.stock_top.z)) if relief_a.stock_top is not None
                     else castle_a.stock.total_pad_height_mm)
            settings_a, _ = build_tool_settings(
                job.anterior, tools_cfg,
                default_feed=clamp.feed_rate_mmpm, default_plunge=clamp.plunge_rate_mmpm,
                default_spindle=clamp.spindle_rpm, machine=machine,
                tool_feeds=cam.tool_feeds)
            multi_a = (cam.is_multi_tool()
                       or len({op.tool_name for op in job.anterior if op.tool_name}) > 1)
            offset_a = cam.program_zero.work_offset(castle_a.stock)
            rotary_kw = {}
            if setup_a.flip == "rotary" and machine.rotary is not None:
                rotary_kw = dict(
                    axes=machine.axes, rotary_letter=machine.rotary.letter,
                    rotary_travel_deg=float(machine.rotary.travel_deg),
                    rotary_max_rate_degpm=float(machine.rotary.max_rate_degpm),
                    supports_g93=bool(machine.supports_g93),
                    index_a_deg=float(setup_a.a_deg if setup_a.a_deg is not None else 180.0),
                    rotary_unwind="g53" if not machine.rotary.travel_deg else "g28")
            # the bed's screws stay where they are; the blank front face up is
            # mirrored about the flip line, so they are in its frame mirrored
            # too (a rotary flip takes the blank off the bed)
            screws_a = ([] if setup_a.flip == "rotary" else
                        [(2.0 * float(setup_a.mirror_x_mm or 0.0) - x, y, r)
                         for x, y, r in fixture_screws(fixture, "front")])
            preamble_a = ["; Front face up: the anterior first, its seats and its features alone"]
            spacer = "" if setup_a.flip == "rotary" else spacer_note(castle.stock)
            if spacer:
                preamble_a.append("; " + spacer[0].upper() + spacer[1:])
            if abs(offset_a[2]) < 5e-4 and setup_a.flip != "rotary":
                preamble_a.append("; Z0: " + ("the bed, under the pad block" if pad_on(castle.stock)
                                              else "the blank's bottom, on the bed"))

            def post_anterior(*, end=True, pause=None, settings=None, multi=None,
                              job_name="anterior_cut") -> str:
                settings = settings_a if settings is None else settings
                multi = multi_a if multi is None else multi
                first = settings.get(job.anterior[0].tool_name)
                post_a = make_post(machine,
                    job_name=job_name, material=p["material_name"],
                    tool_diameter_mm=first.diameter_mm if first else tool["diameter_mm"],
                    spindle_rpm=first.spindle_rpm if first else clamp.spindle_rpm,
                    feed_rate_mmpm=first.feed_rate_mmpm if first else clamp.feed_rate_mmpm,
                    plunge_rate_mmpm=(first.plunge_rate_mmpm if first
                                      else clamp.plunge_rate_mmpm),
                    safe_z_mm=cam.safe_z_for(top_a),
                    feed_plane_mm=top_a + 1.0,
                    work_offset=offset_a, wcs="G55", **rotary_kw,
                    spindle_spinup_s=machine.spindle_spinup_s,
                    preamble=list(preamble_a))
                if cam.link_retracts:
                    post_a.link_clearance_z_mm = top_a + cam.link_clearance_mm
                    post_a.link_keepouts = keepouts(relief_a.partition.body, castle_a.stock,
                                                    settings, post_a.tool_diameter_mm,
                                                    relief_a.partition.is_hole, screws_a)
                write_castle_program(
                    job.anterior, post_a, side="Anterior Cut (front face up, cut first)",
                    arc_tol_mm=clamp.arc_tol_mm,
                    contour_stepdown_mm=cam.contour_stepdown_mm,
                    contour_ramp_angle_deg=cam.contour_ramp_angle_deg,
                    contour_lead_in=cam.contour_lead_in,
                    tool_settings=settings if (multi or post_a.names_every_tool) else None,
                    tool_change_mode=machine.tool_change_mode, end=end, pause=pause)
                return post_a.to_string()

            text_a = self._check_z_profile(post_anterior(), more=True)
            for w in lint_program(text_a, machine):
                self.progress.emit(f"[gcode] ⚠ machine (anterior): {w}")
                self.machine_warnings.append(w)
            anterior_report = estimate_program(
                text_a, MachineDynamics.from_profile(machine),
                tool_change_seconds=machine.tool_change_seconds)
            self.progress.emit("[gcode] The anterior, estimated cut time —\n"
                               + format_report(anterior_report))
            if one_file:
                # One program (2.0): the anterior, the flip's pause, then the
                # posterior; one tool table for both, so a tool keeps its number.
                shared, _ = build_tool_settings(
                    job.anterior + ops, tools_cfg,
                    default_feed=clamp.feed_rate_mmpm, default_plunge=clamp.plunge_rate_mmpm,
                    default_spindle=clamp.spindle_rpm, machine=machine,
                    tool_feeds=cam.tool_feeds)
                multi_s = (cam.is_multi_tool() or len(shared) > 1)
                pause = None if setup_p.flip == "rotary" else flip_pause_text(setup_p)
                combined = (post_anterior(end=False, pause=pause, settings=shared, multi=multi_s,
                                          job_name="two_sided_cut")
                            + post_posterior(start=False, preamble=preamble_p,
                                             current_tool=job.anterior[-1].tool_name,
                                             settings=shared, multi=multi_s))
                combined = self._check_z_profile(combined, more=True)
                for w in lint_program(combined, machine):
                    if w not in self.machine_warnings:
                        self.progress.emit(f"[gcode] ⚠ machine (two_sided_cut): {w}")
                        self.machine_warnings.append(w)
                del self.programs["posterior_cut.nc"]
                self.programs[TWO_SIDED_ONE_FILE] = combined
                for st in job.setups[-2:]:
                    st.program = TWO_SIDED_ONE_FILE
                self.progress.emit(f"[gcode] two_sided_cut.nc generated ({len(combined):,} bytes): "
                                   "the anterior, the flip's pause, the posterior")
                summary += (f"\n\nTwo-sided job in one program: two_sided_cut.nc cuts the "
                            "anterior front face up, pauses for the flip, then cuts the "
                            f"posterior; the anterior {anterior_report.cycle_seconds / 60:.1f} min.")
            else:
                self.programs = {"anterior_cut.nc": text_a, **self.programs}
                self.progress.emit(f"[gcode] anterior_cut.nc generated ({len(text_a):,} bytes)")
                summary += (f"\n\nTwo-sided job: anterior_cut.nc first, front face up ("
                            f"{', '.join(setup_a.notes)}); then the flip, and posterior_cut.nc, "
                            "the one-sided program; the anterior "
                            f"{anterior_report.cycle_seconds / 60:.1f} min.")
            rows = [dict(r, name=f"Anterior · {r['name']}")
                    for r in op_summaries(job.anterior, feed_rate_mmpm=clamp.feed_rate_mmpm,
                                          tool_settings=settings_a)] + rows
            # the anterior's paths on the 2D view, named as its rows are, so the
            # inspector colors them and names their tools; drawn in the design
            # frame the view shows, turned back over the flip line (or the
            # rotary's centerline), and after the posterior's, which keep
            # their colors
            from guildmodel.core.cam.two_sided import mirror_points
            rotary_a = setup_a.flip == "rotary" and machine.rotary is not None
            m_a = (float(machine.rotary.center_y_mm) if rotary_a
                   else float(setup_a.mirror_x_mm or 0.0))
            self.op_overlay = list(self.op_overlay or []) + [
                dict(entry, name=f"Anterior · {entry['name']}",
                     paths=[mirror_points(path, m_a, "y" if rotary_a else "x")
                            for path in entry["paths"]])
                for entry in _op_overlay(job.anterior)]
        self.setup_dict = {
            "tool": tool.get("display_name", cam.tool_name),
            "tool_name": cam.tool_name,
            "material": p["material_name"],
            "machine": machine.display_name,
            "spindle_rpm": clamp.spindle_rpm,
            "feed_rate_mmpm": clamp.feed_rate_mmpm,
            "plunge_rate_mmpm": clamp.plunge_rate_mmpm,
            "contour_stepdown_mm": cam.contour_stepdown_mm,
            "onion_skin_mm": castle.onion_skin_mm,
            "hand_finishing_allowance_mm": castle.hand_finishing_allowance_mm,
            "flip_axis_x_mm": flip,
            "setups": [s.model_dump() for s in job.setups],
            "two_sided": job.two_sided,
            "run_mode": ("rotary_indexed" if (job.two_sided and job.setups[-1].flip == "rotary")
                         else "single_file" if one_file else "two_file"),
            "est_cycle_min_anterior": (round(anterior_report.cycle_seconds / 60, 2)
                                       if anterior_report is not None else None),
            "inlays": _inlay_sheet(seats, thin, anterior_posted=job.two_sided),
            "program_zero": cam.program_zero.label(),
            "program_zero_mode": cam.program_zero.mode,
            "work_offset_mm": [round(v, 3) for v in work_offset],
            "datum_world_mm": [round(v, 3) for v in datum],
            "est_cut_min": round(report.cutting_only_seconds / 60, 2),
            "est_cycle_min": round(report.cycle_seconds / 60, 2),
            "ops": rows,
        }
        if tool_settings:
            self.setup_dict.update({
                "op_tools": {op.name: op.tool_name for op in ops},
                "tools": [
                    {"number": s.number, "name": n, "diameter_mm": s.diameter_mm,
                     "spindle_rpm": s.spindle_rpm, "feed_rate_mmpm": s.feed_rate_mmpm,
                     "plunge_rate_mmpm": s.plunge_rate_mmpm}
                    for n, s in tool_settings.items()
                ],
                "tool_change_mode": machine.tool_change_mode,
                "n_tool_changes": report.n_tool_changes,
                "est_total_min": round(report.total_seconds / 60, 2),
            })
        self.finished.emit(summary, rows)

    def _generate_temple(self, tools_cfg: dict, mats_cfg: dict, config_dir: Path) -> None:
        """Temple program (BUILDPLAN M6.3): engrave the ENGRAVING curves at depth
        with a small tool, then profile-cut the outline with the bulk tool — one
        tool change between them, posted through the same multi-tool machinery and
        program-zero offset as the frame front."""
        import yaml
        from guildmodel.core.cam.castle_ops import (
            CastleCamParams, build_tool_settings, count_tool_changes,
            fixture_clearance_violations, op_summaries, require_ops, resolve_tool,
            write_castle_program,
        )
        from guildmodel.core.cam.cuttime import MachineDynamics, estimate_program, format_report
        from guildmodel.core.cam.temple_ops import TEMPLE_CONTOUR_OPS, generate_temple_program
        from guildmodel.core.post import make_post
        from guildmodel.core.post.machine import (
            clamp_cam_to_machine, lint_program, load_machine_profile,
        )
        from guildmodel.core.project.schema import TempleParams

        p = self.params
        cam = self.cam_params or CastleCamParams()
        temple = self.temple or TempleParams()
        machine = load_machine_profile(cam.machine_name, config_dir)
        mat_key = p["material_name"].split()[0].lower()
        mat = mats_cfg.get(mat_key, mats_cfg["acetate"])
        self.progress.emit(
            f"[gcode] Temple · Machine: {machine.display_name} · "
            f"engrave {temple.engrave_tool} → profile {temple.profile_tool}"
        )

        # The temple posts through the SAME machine/material clamp as the frame and
        # the bed. It was the last single-component path that did not: its ops were
        # generated from an unclamped stepdown, and its post was handed
        # cam.arc_tolerance_mm rather than the clamped tolerance, so a controller
        # declared to have no reliable G2/G3 still got arcs (the other half of
        # INCIDENT-2026-07-29).
        cam, clamp = clamp_cam_to_machine(cam, machine, mat)
        for w in clamp.warnings:
            self.progress.emit(f"[gcode] machine: {w}")

        from guildmodel.core.relief.flat import place_temple_curves, place_temple_on_blank
        outline, hinge_polys, engraving = place_temple_on_blank(
            self.outline, self.hinge_polys, self.engraving, temple.blank_length_mm,
            stock_side=temple.stock_side, snap=temple.snap_to_blank_end,
            origin_from_drawing=temple.origin_from_drawing)
        graphics = place_temple_curves(
            self.graphics, self.outline, self.hinge_polys, temple.blank_length_mm,
            stock_side=temple.stock_side, snap=temple.snap_to_blank_end,
            origin_from_drawing=temple.origin_from_drawing)
        from guildmodel.core.relief.flat import place_temple_polygons
        seats_xy = place_temple_polygons(
            self.inlay_polys, self.outline, self.hinge_polys, temple.blank_length_mm,
            stock_side=temple.stock_side, snap=temple.snap_to_blank_end,
            origin_from_drawing=temple.origin_from_drawing)
        from guildmodel.core.cam.castle_ops import analyze_program_reach, op_notes
        from guildmodel.core.cam.inlay_ops import (
            anterior_inlay_notes, inlay_thickness_warnings)
        seats, groups = _temple_inlay_seats(outline, temple, hinge_polys, seats_xy,
                                            tools_cfg)
        t_relief = None
        if seats or temple.sculpts:
            # The relief the program is cut from: the thickness check reads it,
            # and the meshes are baked into it (2026-11-02); a temple's is a
            # flat part and costs well under a second.
            from guildmodel.core.relief.castle import CUT_RES_MM
            from guildmodel.core.relief.flat import build_temple_relief, emboss_flat_relief
            t_relief = build_temple_relief(
                outline, temple, hinge_polys, engraving, graphic_curves=graphics,
                inlay_polys=seats_xy, resolution=CUT_RES_MM)
            if temple.sculpts and self.sculpt_sources:
                baked = emboss_flat_relief(t_relief, temple.resolved_sculpts(),
                                           self.sculpt_sources)
                t_relief = baked.relief
                for note in baked.notes:
                    self.progress.emit(f"[gcode] ⚠ {note}")
                n_post = len(t_relief.sculpt_footprints)
                n_ant = len(t_relief.anterior_sculpt_footprints)
                if n_post or n_ant:
                    self.progress.emit(
                        f"[gcode] Embossing: {n_post} deboss(es) on the hinge face, "
                        f"{n_ant} on the outer face.")
        ops = require_ops(
            generate_temple_program(outline, engraving, temple, tools_cfg, cam,
                                    hinge_polys=hinge_polys, graphic_curves=graphics,
                                    inlay_polys=seats_xy, relief=t_relief),
            "This temple")
        reach = list(analyze_program_reach(ops, hinge_polys, tools_cfg,
                                           inlay_groups=groups))
        thin = []
        if seats:
            thin = inlay_thickness_warnings(t_relief, seats)
            reach += thin
        for r in reach:
            self.progress.emit(f"[gcode] ⚠ reach: {r.message()}")
        # Two-sided (2026-11-02): the outer face first, as the front's anterior
        # is, when it carries a seat or a deboss; then the flip, and the temple
        # program as a one-sided job cuts it.
        from guildmodel.core.cam.two_sided import (
            TEMPLE_ANTERIOR_PROGRAM, TEMPLE_ONE_FILE, flip_pause_text,
            plan_temple_two_sided, temple_flip_line)
        with open(config_dir / "fixtures" / "guild_cnc.yaml", encoding="utf-8") as fh:
            fixture = yaml.safe_load(fh)
        zone = temple.fixture_zone if temple.fixture_zone in fixture.get("blank_zones", {}) else "temple_right"
        # how the blank turns over on its zone: over its length by default
        # (Y mirrored about the blank's center line, the hinge end staying
        # put), or about the zone's vertical line when the fixture says so
        flip_mirror, flip_line = temple_flip_line(fixture, zone)
        if t_relief is None and cam.two_sided != "off":
            from guildmodel.core.relief.castle import CUT_RES_MM
            from guildmodel.core.relief.flat import build_temple_relief
            t_relief = build_temple_relief(
                outline, temple, hinge_polys, engraving, graphic_curves=graphics,
                inlay_polys=seats_xy, resolution=CUT_RES_MM)
        job = plan_temple_two_sided(
            t_relief, temple, ops, cam, tools_cfg, outline=outline, inlay_polys=seats_xy,
            mirror=flip_mirror, mirror_at=0.0, flip_axis_mm=flip_line)
        for note in job.notes:
            self.progress.emit(f"[gcode] {note}")
        if job.two_sided:
            self.progress.emit(
                f"[gcode] Two-sided job: the outer face first, {len(job.anterior)} ops in G55; "
                f"then the flip, and the temple program, {len(ops)} ops in G54.")
            for op in job.anterior:
                zmin, zmax = op.z_range()
                self.progress.emit(
                    f"[gcode]   Anterior · {op.name}: {len(op.paths)} paths, "
                    f"Z {zmin:.2f}..{zmax:.2f}" + (f" · {op.tool_name}" if op.tool_name else ""))
        for w in op_notes(ops) + ([] if job.two_sided else anterior_inlay_notes(
                seats, "cut it in a two-sided job, Cut tab")):
            self.progress.emit(f"[gcode] ⚠ {w}")
        self.reach_warnings = list(reach)                 # M7.14 inspector inputs
        for op in ops:
            zmin, zmax = op.z_range()
            self.progress.emit(
                f"[gcode]   {op.name}: {len(op.paths)} paths, "
                f"Z {zmin:.2f}..{zmax:.2f} · {op.tool_name}"
            )

        # The clamp's feeds are the Cut tab's material row (or the preset when
        # the tab leaves them unset), as the front has always posted; this path
        # used to reach past the tab to the raw preset. A temple cut from another
        # material than the project's arrives without the row, so it takes that
        # material's preset (`ParamsPanel.cam_params_for`). The project's
        # per-tool feeds ride on top (2026-09-27).
        tool_settings, ts_warns = build_tool_settings(
            ops, tools_cfg, default_feed=clamp.feed_rate_mmpm,
            default_plunge=clamp.plunge_rate_mmpm, default_spindle=clamp.spindle_rpm,
            machine=machine, tool_feeds=cam.tool_feeds)
        for w in ts_warns:
            self.progress.emit(f"[gcode] tool: {w}")
        n_changes = count_tool_changes(ops)
        self.progress.emit(
            f"[gcode] {', '.join(f'T{s.number} {n}' for n, s in tool_settings.items())} "
            f"· {n_changes} tool change(s) ({machine.tool_change_mode.upper()})"
        )

        # program zero from the temple blank box
        tstock = temple.stock()
        work_offset = cam.program_zero.work_offset(tstock)
        datum = cam.program_zero.datum_world(tstock)
        self.progress.emit(
            f"[gcode] Program zero: {cam.program_zero.label()} · "
            f"offset ({work_offset[0]:+.2f}, {work_offset[1]:+.2f}, {work_offset[2]:+.2f}) mm"
        )

        profile_r = resolve_tool(temple.profile_tool, tools_cfg)["radius_mm"]
        violations = fixture_clearance_violations(ops, fixture, profile_r, blank=zone)
        for v in violations:
            self.progress.emit(f"[gcode] WARNING: {v}")

        first_ts = tool_settings[ops[0].tool_name]
        one_file = job.two_sided and cam.two_sided_output == "one_file"
        T_mm = float(temple.blank_thickness_mm)
        preamble_p: list = []
        if job.two_sided and not one_file:
            preamble_p.append(f"; After {TEMPLE_ANTERIOR_PROGRAM}: {flip_pause_text(job.setups[-1])}")

        def post_posterior(*, start=True, current_tool=None, settings=None) -> str:
            settings = tool_settings if settings is None else settings
            post = make_post(machine,
                job_name="temple_cut", material=p["material_name"],
                tool_diameter_mm=first_ts.diameter_mm, spindle_rpm=first_ts.spindle_rpm,
                feed_rate_mmpm=first_ts.feed_rate_mmpm, plunge_rate_mmpm=first_ts.plunge_rate_mmpm,
                safe_z_mm=cam.safe_z_for(T_mm),
                feed_plane_mm=T_mm + 1.0,
                work_offset=work_offset,
                spindle_spinup_s=machine.spindle_spinup_s,
                preamble=list(preamble_p),
            )
            write_castle_program(
                ops, post, side="Temple" if start else "Temple (after the flip)",
                arc_tol_mm=clamp.arc_tol_mm,
                contour_stepdown_mm=cam.contour_stepdown_mm,
                contour_ramp_angle_deg=cam.contour_ramp_angle_deg,
                contour_lead_in=cam.contour_lead_in,
                tool_settings=settings, tool_change_mode=machine.tool_change_mode,
                contour_op_names=TEMPLE_CONTOUR_OPS, start=start, current_tool=current_tool)
            return post.to_string()

        self._progress("Writing temple program", 0.9)
        text = post_posterior()
        self.progress.emit(f"[gcode] temple_cut.nc generated ({len(text):,} bytes)")

        text = self._check_z_profile(text)          # M-Z1 Z-profile guard
        machine_warnings = lint_program(text, machine)
        for w in machine_warnings:
            self.progress.emit(f"[gcode] ⚠ machine: {w}")
        self.clearance_violations = list(violations)      # M7.14 inspector inputs
        self.machine_warnings = list(machine_warnings)
        report = estimate_program(text, MachineDynamics.from_profile(machine),
                                  tool_change_seconds=machine.tool_change_seconds)
        self.progress.emit("[gcode] Estimated cut time —\n" + format_report(report))
        rows = op_summaries(ops, feed_rate_mmpm=first_ts.feed_rate_mmpm,
                            tool_settings=tool_settings)
        # The ops live in the BLANK frame (snapped); back-project the overlay into
        # the design frame so it draws on the part in the 2D view (2026-07-09).
        self.op_overlay = _op_overlay(ops)
        if temple.snap_to_blank_end:
            from guildmodel.core.relief.flat import temple_snap_transform
            flipped, sdx, sdy = temple_snap_transform(
                self.outline, self.hinge_polys, temple.blank_length_mm,
                stock_side=temple.stock_side, snap=True,
                origin_from_drawing=temple.origin_from_drawing)
            sgn = -1.0 if flipped else 1.0
            for entry in self.op_overlay:
                entry["paths"] = [[(sgn * (x - sdx), sgn * (y - sdy)) for x, y in path]
                                  for path in entry["paths"]]

        summary = ("Temple program (engrave + profile) generated and stored in the "
                   "project.\nSave the project (Ctrl+S) or File ▸ Export G-code for a "
                   "standalone .nc.")
        summary += (f"\n\nMachine: {machine.display_name}"
                    f"\nProgram zero: {cam.program_zero.label()}"
                    f"\nTools: {len(tool_settings)} ({n_changes} change) — "
                    f"{report.total_seconds / 60:.1f} min incl. changes")
        if reach:
            summary += f"\n\n⚠ {len(reach)} tool-reach warning(s) — see log."
        if thin:
            summary += ("\n⚠ " + ", ".join(f"seat '{w.seat}'" for w in thin)
                        + " too close to the other face — see the Inspector.")
        if violations:
            summary += f"\n\n⚠ {len(violations)} fixture clearance warning(s) — see log."
        if machine_warnings:
            summary += f"\n⚠ {len(machine_warnings)} machine compliance warning(s) — see log."

        self.programs = {"temple_cut.nc": text}
        anterior_report = None
        if job.two_sided:
            # The outer face first (2026-11-02), in G55: its own program, or
            # the first part of one with the flip's pause, as the front posts.
            setup_a = job.setups[-2]
            settings_a, _ = build_tool_settings(
                job.anterior, tools_cfg,
                default_feed=clamp.feed_rate_mmpm, default_plunge=clamp.plunge_rate_mmpm,
                default_spindle=clamp.spindle_rpm, machine=machine,
                tool_feeds=cam.tool_feeds)
            offset_a = cam.program_zero.work_offset(tstock)
            preamble_a = ["; Outer face up: the anterior first, its seats and its debosses alone"]

            def post_anterior(*, end=True, pause=None, settings=None,
                              job_name="temple_anterior_cut") -> str:
                settings = settings_a if settings is None else settings
                first = settings.get(job.anterior[0].tool_name)
                post_a = make_post(machine,
                    job_name=job_name, material=p["material_name"],
                    tool_diameter_mm=first.diameter_mm if first else first_ts.diameter_mm,
                    spindle_rpm=first.spindle_rpm if first else clamp.spindle_rpm,
                    feed_rate_mmpm=first.feed_rate_mmpm if first else clamp.feed_rate_mmpm,
                    plunge_rate_mmpm=(first.plunge_rate_mmpm if first
                                      else clamp.plunge_rate_mmpm),
                    safe_z_mm=cam.safe_z_for(T_mm),
                    feed_plane_mm=T_mm + 1.0,
                    work_offset=offset_a, wcs="G55",
                    spindle_spinup_s=machine.spindle_spinup_s,
                    preamble=list(preamble_a))
                write_castle_program(
                    job.anterior, post_a, side="Anterior Cut (outer face up, cut first)",
                    arc_tol_mm=clamp.arc_tol_mm,
                    contour_stepdown_mm=cam.contour_stepdown_mm,
                    contour_ramp_angle_deg=cam.contour_ramp_angle_deg,
                    contour_lead_in=cam.contour_lead_in,
                    tool_settings=settings, tool_change_mode=machine.tool_change_mode,
                    contour_op_names=TEMPLE_CONTOUR_OPS, end=end, pause=pause)
                return post_a.to_string()

            text_a = self._check_z_profile(post_anterior(), more=True)
            for w in lint_program(text_a, machine):
                self.progress.emit(f"[gcode] ⚠ machine (anterior): {w}")
                self.machine_warnings.append(w)
            anterior_report = estimate_program(
                text_a, MachineDynamics.from_profile(machine),
                tool_change_seconds=machine.tool_change_seconds)
            self.progress.emit("[gcode] The anterior, estimated cut time —\n"
                               + format_report(anterior_report))
            if one_file:
                shared, _ = build_tool_settings(
                    job.anterior + ops, tools_cfg,
                    default_feed=clamp.feed_rate_mmpm, default_plunge=clamp.plunge_rate_mmpm,
                    default_spindle=clamp.spindle_rpm, machine=machine,
                    tool_feeds=cam.tool_feeds)
                combined = (post_anterior(end=False, pause=flip_pause_text(job.setups[-1]),
                                          settings=shared, job_name="temple_two_sided_cut")
                            + post_posterior(start=False,
                                             current_tool=job.anterior[-1].tool_name,
                                             settings=shared))
                combined = self._check_z_profile(combined, more=True)
                for w in lint_program(combined, machine):
                    if w not in self.machine_warnings:
                        self.progress.emit(f"[gcode] ⚠ machine (two-sided): {w}")
                        self.machine_warnings.append(w)
                self.programs = {TEMPLE_ONE_FILE: combined}
                for st in job.setups:
                    st.program = TEMPLE_ONE_FILE
                self.progress.emit(f"[gcode] {TEMPLE_ONE_FILE} generated "
                                   f"({len(combined):,} bytes): the anterior, the flip's "
                                   "pause, the temple program")
                summary += (f"\n\nTwo-sided job in one program: {TEMPLE_ONE_FILE} cuts the "
                            "outer face up, pauses for the flip, then cuts the temple; "
                            f"the anterior {anterior_report.cycle_seconds / 60:.1f} min.")
            else:
                self.programs = {TEMPLE_ANTERIOR_PROGRAM: text_a, **self.programs}
                self.progress.emit(f"[gcode] {TEMPLE_ANTERIOR_PROGRAM} generated "
                                   f"({len(text_a):,} bytes)")
                summary += (f"\n\nTwo-sided job: {TEMPLE_ANTERIOR_PROGRAM} first, outer face "
                            "up (" + ", ".join(setup_a.notes) + "); then the flip, and "
                            "temple_cut.nc, the one-sided program; the anterior "
                            f"{anterior_report.cycle_seconds / 60:.1f} min.")
            rows = [dict(r, name=f"Anterior · {r['name']}")
                    for r in op_summaries(job.anterior, feed_rate_mmpm=clamp.feed_rate_mmpm,
                                          tool_settings=settings_a)] + rows
            # the anterior's paths on the 2D view, turned back over the flip
            # line and then, like the posterior's, out of the blank frame
            from guildmodel.core.cam.two_sided import mirror_points
            overlay_a = [dict(entry, name=f"Anterior · {entry['name']}",
                              paths=[mirror_points(path, setup_a.mirror_at_mm, setup_a.mirror)
                                     for path in entry["paths"]])
                         for entry in _op_overlay(job.anterior)]
            if temple.snap_to_blank_end:
                for entry in overlay_a:
                    entry["paths"] = [[(sgn * (x - sdx), sgn * (y - sdy)) for x, y in path]
                                      for path in entry["paths"]]
            self.op_overlay = list(self.op_overlay or []) + overlay_a
        self.machine_dump = machine.model_dump()
        self.setup_dict = {
            "component": "temple",
            "material": p["material_name"],
            "machine": machine.display_name,
            "engrave_tool": temple.engrave_tool,
            "profile_tool": temple.profile_tool,
            "engrave_depth_mm": temple.engrave_depth_mm,
            "inlays": _inlay_sheet(seats, thin, anterior_posted=job.two_sided),
            "setups": [s.model_dump() for s in job.setups],
            "two_sided": job.two_sided,
            "run_mode": ("single_file" if one_file else "two_file" if job.two_sided
                         else "two_file"),
            # the flip line on the sheet: a temple's is along X by default,
            # its Y mirrored (2.1); `flip_axis_x_mm` stays for a zone that
            # flips about its vertical line, as the front does
            "flip_mirror": flip_mirror,
            "flip_axis_x_mm": flip_line if flip_mirror == "x" else None,
            "flip_axis_y_mm": flip_line if flip_mirror == "y" else None,
            "est_cycle_min_anterior": (round(anterior_report.cycle_seconds / 60, 2)
                                       if anterior_report is not None else None),
            "onion_skin_mm": temple.onion_skin_mm,
            "program_zero": cam.program_zero.label(),
            "work_offset_mm": [round(v, 3) for v in work_offset],
            "datum_world_mm": [round(v, 3) for v in datum],
            "tools": [
                {"number": s.number, "name": n, "diameter_mm": s.diameter_mm,
                 "spindle_rpm": s.spindle_rpm, "feed_rate_mmpm": s.feed_rate_mmpm}
                for n, s in tool_settings.items()
            ],
            "n_tool_changes": n_changes,
            "est_cut_min": round(report.cutting_only_seconds / 60, 2),
            "est_total_min": round(report.total_seconds / 60, 2),
            "ops": rows,
        }
        self.finished.emit(summary, rows)

    def _generate_block(self, tools_cfg: dict, mats_cfg: dict, config_dir: Path) -> None:
        """Base-curve forming block (BUILDPLAN M6.4): peck-drill 3 mounting holes,
        scribe the lens-interior footprint, profile-cut the acetal blank — one
        tool change (drill → bulk), posted through the shared multi-tool machinery
        and program-zero offset."""
        import yaml
        from guildmodel.core.cam.block_ops import (
            BLOCK_CONTOUR_OPS, BLOCK_DRILL_OPS, generate_block_program,
            hole_fit_warnings,
        )
        from guildmodel.core.cam.castle_ops import (
            CastleCamParams, build_tool_settings, count_tool_changes,
            fixture_clearance_violations, op_summaries, require_ops, resolve_tool,
            write_castle_program,
        )
        from guildmodel.core.cam.cuttime import MachineDynamics, estimate_program, format_report
        from guildmodel.core.post import make_post
        from guildmodel.core.post.machine import (
            clamp_cam_to_machine, lint_program, load_machine_profile,
        )
        from guildmodel.core.project.schema import BaseCurveBlockParams

        cam = self.cam_params or CastleCamParams()
        block = self.block or BaseCurveBlockParams()
        machine = load_machine_profile(cam.machine_name, config_dir)
        mat = mats_cfg.get(block.material, mats_cfg.get("acetate"))
        self.progress.emit(
            f"[gcode] Base-curve block · Machine: {machine.display_name} · "
            f"material {block.material} · drill {block.drill_tool}"
        )

        # Clamp BEFORE generating the ops. This path used to compute a clamped
        # stepdown and hand it only to write_castle_program, which sets the lead-in
        # ramp depth — the contour passes themselves were already cut from the
        # unclamped value, so the clamp was cosmetic. The block's material (acetal,
        # max_doc 2.0) is usually stricter than the frame's, which is exactly when
        # that mattered.
        cam, clamp = clamp_cam_to_machine(cam, machine, mat)
        for w in clamp.warnings:
            self.progress.emit(f"[gcode] machine: {w}")

        ops = require_ops(
            generate_block_program(self.block_lens, block, tools_cfg, cam),
            "This base-curve block")
        from guildmodel.core.cam.castle_ops import op_notes
        for w in op_notes(ops):
            self.progress.emit(f"[gcode] ⚠ {w}")
        for op in ops:
            zmin, zmax = op.z_range()
            self.progress.emit(
                f"[gcode]   {op.name}: {len(op.paths)} paths, "
                f"Z {zmin:.2f}..{zmax:.2f} · {op.tool_name}"
            )

        # The clamp's feeds are the block's override, else its material's preset:
        # the window hands this path the Cut tab's row only when the block is cut
        # from the project material (`ParamsPanel.cam_params_for`). The project's
        # per-tool feeds ride on top (2026-09-27).
        tool_settings, ts_warns = build_tool_settings(
            ops, tools_cfg, default_feed=clamp.feed_rate_mmpm,
            default_plunge=clamp.plunge_rate_mmpm, default_spindle=clamp.spindle_rpm,
            machine=machine, tool_feeds=cam.tool_feeds)
        for w in ts_warns:
            self.progress.emit(f"[gcode] tool: {w}")
        n_changes = count_tool_changes(ops)
        self.progress.emit(
            f"[gcode] {', '.join(f'T{s.number} {n}' for n, s in tool_settings.items())} "
            f"· {n_changes} tool change(s) ({machine.tool_change_mode.upper()})"
        )

        bstock = block.stock()
        work_offset = cam.program_zero.work_offset(bstock)
        datum = cam.program_zero.datum_world(bstock)
        self.progress.emit(
            f"[gcode] Program zero: {cam.program_zero.label()} · "
            f"offset ({work_offset[0]:+.2f}, {work_offset[1]:+.2f}, {work_offset[2]:+.2f}) mm"
        )

        with open(config_dir / "fixtures" / "guild_cnc.yaml", encoding="utf-8") as fh:
            fixture = yaml.safe_load(fh)
        zone = block.fixture_zone if block.fixture_zone in fixture.get("blank_zones", {}) else "bc_template_right"
        profile_r = resolve_tool(block.profile_tool, tools_cfg)["radius_mm"]
        violations = list(fixture_clearance_violations(ops, fixture, profile_r, blank=zone))
        # Does the mounting pattern actually fit this lens? Nothing asked until
        # 2026-09-16, and the failure is silent at every other gate: a hole that
        # breaks the rim leaves a clean notch, so the mesh stays watertight, the
        # viewer draws it and the program drills it. 10 of the frame library's
        # 96 templates fail it — see `block_ops.hole_fit_warnings`.
        violations += hole_fit_warnings(self.block_lens, block)
        for v in violations:
            self.progress.emit(f"[gcode] WARNING: {v}")

        first_ts = tool_settings[ops[0].tool_name]
        post = make_post(machine,
            job_name="base_curve_block", material=block.material,
            tool_diameter_mm=first_ts.diameter_mm, spindle_rpm=first_ts.spindle_rpm,
            feed_rate_mmpm=first_ts.feed_rate_mmpm, plunge_rate_mmpm=first_ts.plunge_rate_mmpm,
            safe_z_mm=cam.safe_z_for(block.blank_thickness_mm),
            feed_plane_mm=block.blank_thickness_mm + 1.0,
            work_offset=work_offset,
            spindle_spinup_s=machine.spindle_spinup_s,
        )
        self._progress("Writing block program", 0.9)
        write_castle_program(
            ops, post, side="Base-Curve Block", arc_tol_mm=clamp.arc_tol_mm,
            contour_stepdown_mm=cam.contour_stepdown_mm,
            contour_ramp_angle_deg=cam.contour_ramp_angle_deg,
            contour_lead_in=cam.contour_lead_in,
            tool_settings=tool_settings, tool_change_mode=machine.tool_change_mode,
            contour_op_names=BLOCK_CONTOUR_OPS, drill_op_names=BLOCK_DRILL_OPS,
            peck_depth_mm=block.peck_depth_mm)
        text = post.to_string()
        self.progress.emit(f"[gcode] base_curve_block.nc generated ({len(text):,} bytes)")

        text = self._check_z_profile(text)          # M-Z1 Z-profile guard
        machine_warnings = lint_program(text, machine)
        for w in machine_warnings:
            self.progress.emit(f"[gcode] ⚠ machine: {w}")
        self.clearance_violations = list(violations)      # M7.14 inspector inputs
        self.machine_warnings = list(machine_warnings)
        report = estimate_program(text, MachineDynamics.from_profile(machine),
                                  tool_change_seconds=machine.tool_change_seconds)
        self.progress.emit("[gcode] Estimated cut time —\n" + format_report(report))
        rows = op_summaries(ops, feed_rate_mmpm=first_ts.feed_rate_mmpm,
                            tool_settings=tool_settings)
        # Block ops are centerd on the origin (center_on_origin); shift the overlay
        # back onto the lens as drawn so it lands on the part in the 2D view.
        self.op_overlay = _op_overlay(ops)
        if self.block_lens is not None:
            bx0, by0, bx1, by1 = self.block_lens.bounds
            bcx, bcy = (bx0 + bx1) / 2.0, (by0 + by1) / 2.0
            for entry in self.op_overlay:
                entry["paths"] = [[(x + bcx, y + bcy) for x, y in path]
                                  for path in entry["paths"]]

        summary = ("Base-curve forming block (drill + forming scribe + profile) "
                   "generated and stored in the project.\nSave the project (Ctrl+S) "
                   "or File ▸ Export G-code for a standalone .nc.")
        summary += (f"\n\nMachine: {machine.display_name} · {block.material}"
                    f"\nProgram zero: {cam.program_zero.label()}"
                    f"\n{block.hole_count} × M4 holes ({block.hole_arrangement}, "
                    f"{block.hole_spacing_mm:.0f} mm, Ø{block.hole_diameter_mm:.1f}); "
                    f"{n_changes} tool change — {report.total_seconds / 60:.1f} min")
        if violations:
            summary += f"\n\n⚠ {len(violations)} fixture clearance warning(s) — see log."
        if machine_warnings:
            summary += f"\n⚠ {len(machine_warnings)} machine compliance warning(s) — see log."

        self.programs = {"base_curve_block.nc": text}
        self.machine_dump = machine.model_dump()
        self.setup_dict = {
            "component": "base_curve_block",
            "material": block.material,
            "machine": machine.display_name,
            "blank_mm": [block.blank_length_mm, block.blank_width_mm, block.blank_thickness_mm],
            "drill_tool": block.drill_tool,
            "hole_count": block.hole_count,
            "hole_arrangement": block.hole_arrangement,
            "hole_spacing_mm": block.hole_spacing_mm,
            "hole_diameter_mm": block.hole_diameter_mm,
            "program_zero": cam.program_zero.label(),
            "work_offset_mm": [round(v, 3) for v in work_offset],
            "datum_world_mm": [round(v, 3) for v in datum],
            "tools": [
                {"number": s.number, "name": n, "diameter_mm": s.diameter_mm,
                 "spindle_rpm": s.spindle_rpm, "feed_rate_mmpm": s.feed_rate_mmpm}
                for n, s in tool_settings.items()
            ],
            "n_tool_changes": n_changes,
            "est_cut_min": round(report.cutting_only_seconds / 60, 2),
            "est_total_min": round(report.total_seconds / 60, 2),
            "ops": rows,
        }
        self.finished.emit(summary, rows)

    def _generate(self) -> None:
        import yaml
        from guildmodel.core.cam.castle_ops import CastleCamParams
        from guildmodel.core.cam.profile import profile_cut
        from guildmodel.core.post import make_post
        from guildmodel.core.post.grbl import ToolSetting
        from guildmodel.core.post.machine import load_machine_profile

        p = self.params
        config_dir = Path(__file__).parent.parent / "config"

        tools_cfg = _tools_cfg()
        with open(config_dir / "materials.yaml", encoding="utf-8") as f:
            mats_cfg = yaml.safe_load(f)

        # ---- Base-curve block path: drill + forming scribe + profile (M6.4) ----
        if self.is_block:
            self._generate_block(tools_cfg, mats_cfg, config_dir)
            return

        # ---- Temple path: engrave + profile (M6.3) ----
        if self.is_temple:
            self._generate_temple(tools_cfg, mats_cfg, config_dir)
            return

        # ---- Castle path: the five-operation posterior program (M3) ----
        if self.partition is not None and self.partition.classified:
            self._generate_castle(tools_cfg, mats_cfg, config_dir)
            return

        # ---- Fallback for DXFs without SCULPT zones: profile cut only ----
        # Cut with the default tool, the Cut tab's depth per pass and the Holding
        # group, as every other through-cut is (2026-11-02; the group of its own
        # with a hard-coded tool list went).
        profile_tool = tools_cfg.get(p["profile_tool_name"], tools_cfg["flat_3175"])

        mat_key = p["material_name"].split()[0].lower()
        mat = mats_cfg.get(mat_key, mats_cfg["acetate"])
        spindle_rpm = mat["spindle_rpm"]
        feed_rate = mat["feed_rate_mmpm"]
        plunge_rate = mat["plunge_rate_mmpm"]

        self.progress.emit(
            "[gcode] No matched SCULPT zones — emitting profile cut only "
            "(draw 5 section cuts per side on the SCULPT layer in GuildDraw "
            "for the five-op castle program)."
        )
        self.progress.emit("[gcode] Computing front profile passes…")
        tabs = bool(p["tab_count"])
        passes = profile_cut(
            outline=self.outline,
            tool_radius_mm=profile_tool["radius_mm"],
            # tabs hold the part through the bottom face; the skin stops above it
            stock_thickness_mm=p["stock_thickness"] - (0.0 if tabs else p["onion_skin"]),
            stepdown_mm=p["stepdown_profile"],
            tab_count=p["tab_count"],
            tab_width_mm=p["tab_width"],
            tab_height_mm=p["tab_height"],
        )
        self.progress.emit(f"[gcode] Front profile: {len(passes)} depth passes")

        machine = load_machine_profile(
            (self.cam_params or CastleCamParams()).machine_name, config_dir)
        post_front = make_post(
            machine,
            job_name="frame_front_profile",
            material=p["material_name"],
            tool_diameter_mm=profile_tool["diameter_mm"],
            spindle_rpm=spindle_rpm,
            feed_rate_mmpm=feed_rate,
            plunge_rate_mmpm=plunge_rate,
        )
        post_front.header("Front Profile")
        if post_front.names_every_tool:
            # a tool changer fetches the profile tool by its own number (2.3.1)
            n = int(profile_tool.get("number") or 0)
            ts = ToolSetting(
                number=n, name=p["profile_tool_name"] if p["profile_tool_name"] in tools_cfg
                else "flat_3175", diameter_mm=float(profile_tool["diameter_mm"]),
                feed_rate_mmpm=float(feed_rate), plunge_rate_mmpm=float(plunge_rate),
                spindle_rpm=int(spindle_rpm), numbered=n > 0)
            post_front.check_tools({ts.name: ts}, machine.tool_change_mode)
            post_front.apply_tool(ts)
            if machine.tool_change_mode == "m6":
                post_front.initial_tool_load(n)
        post_front.spindle_on()
        for depth_pass in passes:
            for polyline in depth_pass:
                post_front.emit_polyline(polyline)
        post_front.end_program()

        # Kept in the project by default; Export G-code writes a loose .nc.
        text = post_front.to_string()
        self.progress.emit(f"[gcode] front_profile.nc generated ({len(text):,} bytes)")
        self.programs = {"front_profile.nc": text}
        self.finished.emit(
            "Front profile program generated and stored in the project.\n"
            "Save the project (Ctrl+S) or File ▸ Export G-code for a standalone .nc.",
            None,
        )


# ------------------------------------------------------------------ cut simulation worker

class SimWorker(_ProgressWorker):
    """Simulates the machined result from the *posted* program (BUILDPLAN M5).

    Builds the relief and the five-op program, posts it (arcs + ramped lead-ins,
    exactly what runs), sweeps the tool along every cutting move to get the
    achieved floor, and verifies it against the target relief surface — so the
    simulation catches both strategy and post-processing defects before cutting.
    """

    finished = Signal(object, object, object)   # CutReport, summary lines, FloorSnapshot[]
    progress = Signal(str)
    error = Signal(str)

    def __init__(self, partition, castle, cam_params, hinge_polys=(),
                 material_name="acetate", resolution: float = 0.3,
                 inlay_polys=(), program_text: str | None = None,
                 sculpt_sources=None, anterior_program_text: str | None = None,
                 forming=None, bridge=None, anterior_setup=None) -> None:
        super().__init__()
        self.partition = partition
        self.castle = castle
        self.cam_params = cam_params
        self.forming = forming           # the project's forming, for a pre-formed blank (M25)
        self.bridge = bridge
        # The anterior's setup record (M24/M26, the anterior first since
        # 2.0): how the blank lies front face up, turned by hand about the
        # fixture's line or by the rotary about its centerline.
        self.anterior_setup = dict(anterior_setup) if isinstance(anterior_setup, dict) else (
            anterior_setup.model_dump() if anterior_setup is not None else None)
        self.hinge_polys = list(hinge_polys)
        self.inlay_polys = list(inlay_polys)
        self.sculpt_sources = dict(sculpt_sources or {})   # the sculpts' sources (M22)
        # The anterior's stored program: simulated first, on the blank turned
        # front face up; the posterior is then cut from the stock it leaves,
        # turned back.
        self.anterior_program_text = anterior_program_text
        self.material_name = material_name
        # The stored program, when the tab has a fresh one (M21 §6.5): the
        # simulation then reads it at the posting grid, `CUT_RES_MM`, and
        # regenerates nothing. Without it the program is generated here, as
        # before, at `resolution`.
        self.program_text = program_text
        self.resolution = resolution

    def run(self) -> None:
        try:
            import numpy as np
            import yaml
            from guildmodel.core.relief.castle import stock_top_heightfield
            from guildmodel.core.zmap import castle_relief
            from guildmodel.core.cam.castle_ops import (
                CastleCamParams, build_tool_settings, generate_castle_program,
                write_castle_program,
            )
            from guildmodel.core.post.grbl import GRBLPost
            from guildmodel.core.sim import (
                ToolProfile, achieved_floor, achieved_floor_grouped,
                cutting_paths_from_program, cutting_paths_from_program_grouped, verify,
                build_removal_plan, motion_steps_from_program,
            )

            cam = self.cam_params or CastleCamParams()
            config_dir = Path(__file__).parent.parent / "config"
            tools_cfg = _tools_cfg()
            mats_cfg = yaml.safe_load((config_dir / "materials.yaml").read_text(encoding="utf-8"))
            tool = tools_cfg.get(cam.tool_name, tools_cfg.get("flat_3175"))
            mat = mats_cfg.get(self.material_name.split()[0].lower(), mats_cfg["acetate"])

            from guildmodel.core.relief.castle import CUT_RES_MM
            res = CUT_RES_MM if self.program_text else self.resolution
            self.progress.emit(f"[sim] Building relief at {res} mm ({self.kernel})…")
            relief = castle_relief(
                self.partition, self.castle, self.hinge_polys,
                kernel=self.kernel, resolution=res,
                progress=self._progress, inlays=self.inlay_polys,
                sculpt_sources=self.sculpt_sources,
                forming=self.forming, bridge=self.bridge,
            )
            ops = None
            if self.program_text:
                program = self.program_text
                feed_mmpm = float(cam.feed_rate_mmpm or mat["feed_rate_mmpm"])
                self.progress.emit("[sim] Simulating the stored program…")
            else:
                self._progress("Generating program", 0.55)
                ops = generate_castle_program(
                    relief, self.castle, self.hinge_polys, tool, params=cam,
                    tools_cfg=tools_cfg, inlay_polys=self.inlay_polys)
                resolved, _ = build_tool_settings(
                    ops, tools_cfg,
                    default_feed=cam.feed_rate_mmpm or mat["feed_rate_mmpm"],
                    default_plunge=cam.plunge_rate_mmpm or mat["plunge_rate_mmpm"],
                    default_spindle=cam.spindle_rpm or mat["spindle_rpm"],
                    tool_feeds=cam.tool_feeds)
                tool_settings = None
                if (cam.is_multi_tool() or getattr(relief, "groove", None) is not None
                        or len({op.tool_name for op in ops if op.tool_name}) > 1):
                    tool_settings = resolved
                first = resolved.get(ops[0].tool_name) if ops else None
                post = GRBLPost(
                    job_name="sim", material=self.material_name,
                    tool_diameter_mm=(first.diameter_mm if first else tool["diameter_mm"]),
                    spindle_rpm=(first.spindle_rpm if first else mat["spindle_rpm"]),
                    feed_rate_mmpm=(first.feed_rate_mmpm if first else mat["feed_rate_mmpm"]),
                    plunge_rate_mmpm=(first.plunge_rate_mmpm if first else mat["plunge_rate_mmpm"]),
                    safe_z_mm=cam.safe_z_for(
                        float(np.nanmax(relief.stock_top.z)) if relief.preformed
                        else self.castle.stock.total_pad_height_mm),
                )
                if cam.link_retracts:
                    from guildmodel.core.cam.castle_ops import work_holding_keepouts
                    post.link_clearance_z_mm = (
                        (float(np.nanmax(relief.stock_top.z)) if relief.preformed
                         else self.castle.stock.total_pad_height_mm) + cam.link_clearance_mm)
                    post.link_keepouts = tuple(work_holding_keepouts(
                        relief.partition.body, self.castle.stock,
                        (first.diameter_mm if first else tool["diameter_mm"]) / 2.0,
                        screw_head_diameter_mm=cam.screw_head_diameter_mm,
                        margin_mm=cam.screw_keepout_margin_mm,
                        is_hole=relief.partition.is_hole))
                write_castle_program(
                    ops, post, arc_tol_mm=cam.arc_tolerance_mm,
                    contour_stepdown_mm=cam.contour_stepdown_mm,
                    contour_ramp_angle_deg=cam.contour_ramp_angle_deg,
                    contour_lead_in=cam.contour_lead_in,
                    tool_settings=tool_settings)
                program = post.to_string()
                feed_mmpm = float(post.feed_rate_mmpm)

            # The stock engine (M21): the verdict on the relief grid and the
            # playback over the blank as listed on the Stock tab, from one parse
            # of the program the machine will run.
            f = relief.field
            init_z = self.castle.stock.total_pad_height_mm
            stock_hf = stock_top_heightfield(self.castle.stock, resolution=f.resolution)
            carry: dict = {}
            pressed: dict = {}
            if not relief.preformed:
                # The verdict starts from the stock as it is, the sheet and the
                # pad block over its footprint. It started from a box a
                # millimeter over the pad's top, and every zone at the stock's
                # top, the nosepads on the shipped stock, read that millimeter
                # of air as uncut (the 2.0 bug hunt).
                from guildmodel.core.stock import DexelStock
                pressed["verdict0"] = DexelStock.from_heightfield(
                    stock_top_heightfield(self.castle.stock, resolution=f.resolution,
                                          origin=f.origin, shape=f.z.shape),
                    z_bottom=VERDICT_BOTTOM_MM)
            if relief.preformed and self.forming is not None:
                # The pressed slab is the stock (M25): the verdict and the
                # playback both start from its mesh, apertures open on a hybrid.
                import numpy as np
                from shapely.geometry import Polygon
                from guildmodel.core.forming import ThermoformMap
                from guildmodel.core.forming.blank import formed_blank_mesh
                from guildmodel.core.stock import DexelStock
                fmap = ThermoformMap.from_metadata(self.forming.pressed(), bridge=self.bridge)
                apertures = ()
                if getattr(self.castle.stock, "apertures_first", False):
                    from guildmodel.core.geometry.regions import body_interiors
                    is_hole = self.partition.is_hole
                    apertures = [Polygon(r) for r in body_interiors(self.partition.body)
                                 if not is_hole(r)]
                mesh = formed_blank_mesh(self.castle.stock, fmap, apertures=apertures)
                v, fc = np.asarray(mesh.vertices), np.asarray(mesh.faces)
                rows, cols = f.z.shape
                pressed["verdict0"] = DexelStock.from_mesh(v, fc, f.origin, rows, cols, f.resolution)
                pressed["blank0"] = DexelStock.from_mesh(v, fc, stock_hf.origin, *stock_hf.z.shape,
                                                         f.resolution)
                init_z = float(np.nanmax(relief.stock_top.z)) + 0.5
                self.progress.emit("[sim] The stock is the pressed slab; the walls lean "
                                   f"{relief.wall_lean_mm:.2f} mm and the rim band allows it.")
            # a stored program carries the program zero; one posted here does not
            offset = (cam.program_zero.work_offset(self.castle.stock) if self.program_text
                      else (0.0, 0.0, 0.0))
            def release_level(castle) -> float:
                # what holds the part when the through-cuts are done: the
                # skin, or the tabs, and half a millimeter over either
                held = castle.holding.tab_height_mm if castle.holding.tabs_on() else 0.0
                return max(castle.onion_skin_mm, held) + 0.5

            # Two-sided (2.0): the anterior first, front face up on the blank
            # turned over, then the stock it leaves turned back and the
            # posterior cut from it as a one-sided job cuts it; the playback
            # runs both, with the flip between.
            cuts_on = (cam.is_op_enabled("Perimeter"), cam.is_op_enabled("Eyewires"))
            two_sided = bool(self.program_text and self.anterior_program_text)
            plan_a = None
            lines_a: list = []
            status_a = "ok"
            flip_desc: dict = {}
            if two_sided:
                from guildmodel.core.cam.two_sided import (
                    anterior_castle, anterior_setup_relief, flip_height)
                from guildmodel.core.stock import DexelStock
                flip = "rotary" if (self.anterior_setup or {}).get("flip") == "rotary" else "manual"
                rotary = None
                if flip == "rotary":
                    try:
                        from guildmodel.core.post.machine import load_machine_profile
                        rotary = load_machine_profile(cam.machine_name, config_dir).rotary
                    except Exception:                        # noqa: BLE001
                        rotary = None
                    if rotary is None:
                        flip = "manual"
                T = float(self.castle.stock.blank_thickness_mm)
                cy = float(rotary.center_y_mm) if rotary is not None else 0.0
                cz = float(rotary.center_z_mm) if rotary is not None else T / 2.0
                zf = flip_height(self.castle.stock)
                relief_a = anterior_setup_relief(relief, self.castle, flip=flip,
                                                 center_y=cy, center_z=cz, force=True)

                def turned(stock):
                    # the blank turned over: about the rotary's centerline, or
                    # the stack about the flip line
                    if flip == "rotary":
                        return stock.mirrored(cy, z_flip=2 * cz, axis="y")
                    return stock.mirrored(0.0, z_flip=zf)

                if relief.preformed:
                    hi, lo = relief.stock_top.z, relief.stock_bottom.z
                else:
                    hi = stock_top_heightfield(self.castle.stock, resolution=f.resolution,
                                               origin=f.origin, shape=f.z.shape).z
                    lo = 0.0
                verdict0 = pressed.get("verdict0")
                if verdict0 is None:
                    verdict0 = DexelStock.from_box(-1e9, -1e9, 1e9, 1e9, 0.0, float(init_z),
                                                   f.resolution, origin=f.origin,
                                                   shape=f.z.shape)
                blank0 = pressed.get("blank0")
                if blank0 is None:
                    blank0 = DexelStock.from_heightfield(stock_hf, z_bottom=0.0)
                carry_a: dict = {}
                self.progress.emit("[sim] The anterior, front face up…")
                init_a = (float(np.nanmax(relief_a.stock_top.z)) + 0.5
                          if relief_a.stock_top is not None else T)
                report_a, lines_a, plan_a, _ = _simulate_program(
                    self.anterior_program_text, relief_a, tools_cfg, tool, init_z=init_a,
                    stock_field=stock_hf, feed_mmpm=feed_mmpm, partition=relief_a.partition,
                    progress=self._progress,
                    verdict0=turned(verdict0.clipped(lo, hi)), blank0=turned(blank0),
                    carry=carry_a,
                    work_offset=(cam.program_zero.work_offset(anterior_castle(self.castle).stock)
                                 if self.program_text else (0.0, 0.0, 0.0)))
                status_a = report_a.status()
                # the posterior is cut from what the anterior left, turned back
                pressed = dict(pressed, verdict0=turned(carry_a["verdict"]),
                               blank0=turned(carry_a["stock"]))
                flip_desc = ({"label": "The rotary turns the blank back: the posterior up",
                              "axis": "x", "point": (0.0, cy, cz)} if flip == "rotary" else
                             {"label": "Flip: the blank turns over onto its front face, "
                                       "re-registered on the dowel pins",
                              "axis": "y", "point": (0.0, 0.0, zf / 2.0)})
                self.progress.emit("[sim] The flip, then the posterior…")
            report, lines, plan, runs = _simulate_program(
                program, relief, tools_cfg, tool, init_z=init_z, stock_field=stock_hf,
                feed_mmpm=feed_mmpm, partition=self.partition, progress=self._progress,
                carry=carry, work_offset=offset, release_level_mm=release_level(self.castle),
                release_cuts=cuts_on, **pressed)
            if ops is not None:
                plan.op_tool_geom = _op_tool_geom(ops, tool)

            # Lens groove (V1 → M21): the side-cut V is simulated as an undercut
            # now — the Solid view shows the slot — and still checked
            # geometrically where the ops are in hand.
            if getattr(relief, "groove", None) is not None:
                g_op = next((o for o in (ops or []) if o.name == "Lens Groove"), None)
                if g_op is not None:
                    from guildmodel.core.cam.castle_ops import verify_groove_op
                    issues = verify_groove_op(
                        g_op, relief.groove_lens_polys, relief.groove,
                        g_op.tool or tool)
                    lines += [f"⚠ {w}" for w in issues]
                if plan.has_undercut():
                    lines.append("Lens Groove: the side-cut V is simulated as an "
                                 "undercut (see Solid in the Simulation view)")
                z_apex = float(relief.groove.anterior_offset_mm)
                plan.groove_rings = [
                    [(float(x), float(y), z_apex)
                     for x, y in lens.exterior.coords]
                    for lens in relief.groove_lens_polys]

            if two_sided:
                report, lines, plan = join_setups(report, lines, status_a, lines_a,
                                                  plan_a, plan, flip_desc)

            self._ready_rest_solid(plan)
            self.finished.emit(report, lines, plan)
        except _Canceled:
            self.canceled.emit()
        except Exception:
            self.error.emit(traceback.format_exc())


class FlatSimWorker(_ProgressWorker):
    """Simulates the machined result of a flat part — a temple or a base-curve
    block (BUILDPLAN M7: machine simulation on every component). Builds the flat
    relief as the target surface, generates + posts the same program the tab cuts,
    sweeps each tool along the cutting moves, and verifies the achieved floor
    against the target — reusing the castle sim's `achieved_floor`/`verify`.
    """

    finished = Signal(object, object, object)   # CutReport, summary lines, FloorSnapshot[]
    progress = Signal(str)
    error = Signal(str)

    def __init__(self, mode: str, *, outline=None, temple=None, hinge_polys=(),
                 engraving=(), graphics=(), lens=None, block=None, cam_params=None,
                 material_name: str = "acetate", resolution: float = 0.3,
                 inlay_polys=(), program_text: str | None = None,
                 sculpt_sources=None, anterior_program_text: str | None = None,
                 anterior_setup: dict | None = None) -> None:
        super().__init__()
        self.mode = mode
        self.program_text = program_text       # the stored program, when fresh (M21)
        # a temple's two-sided job (2.1): the outer face's program, cut first,
        # and its setup record from the sheet, which says how the blank turns
        self.anterior_program_text = anterior_program_text
        self.anterior_setup = dict(anterior_setup or {})
        self.sculpt_sources = dict(sculpt_sources or {})   # the temple's meshes
        self.outline = outline
        self.temple = temple
        self.hinge_polys = list(hinge_polys)
        self.inlay_polys = list(inlay_polys)
        self.engraving = list(engraving)
        self.graphics = list(graphics)
        self.lens = lens
        self.block = block
        self.cam_params = cam_params
        self.material_name = material_name
        self.resolution = resolution

    def run(self) -> None:
        try:
            import numpy as np
            import yaml
            from guildmodel.core.cam.block_ops import (
                BLOCK_CONTOUR_OPS, BLOCK_DRILL_OPS, generate_block_program,
            )
            from guildmodel.core.cam.castle_ops import (
                CastleCamParams, build_tool_settings, resolve_tool, write_castle_program,
            )
            from guildmodel.core.cam.component import CASTLE_CONTOUR_OPS
            from guildmodel.core.cam.temple_ops import (
                TEMPLE_CONTOUR_OPS, generate_temple_program,
            )
            from guildmodel.core.post.grbl import GRBLPost
            from guildmodel.core.relief.flat import build_block_relief, build_temple_relief
            from guildmodel.core.sim import (
                ToolProfile, achieved_floor_grouped,
                cutting_paths_from_program_grouped, verify,
                build_removal_plan, motion_steps_from_program,
            )

            cam = self.cam_params or CastleCamParams()
            config_dir = Path(__file__).parent.parent / "config"
            tools_cfg = _tools_cfg()
            mats_cfg = yaml.safe_load((config_dir / "materials.yaml").read_text(encoding="utf-8"))
            mat_key = self.material_name.split()[0].lower()
            mat = mats_cfg.get(mat_key, mats_cfg["acetate"])
            # Simulate the program the tab actually posts — same clamp, so the pass
            # structure the maker watches is the pass structure they cut.
            try:
                from guildmodel.core.post.machine import (
                    clamp_cam_to_machine, load_machine_profile,
                )
                cam, _clamp = clamp_cam_to_machine(
                    cam, load_machine_profile(cam.machine_name, config_dir), mat)
            except Exception:
                pass                     # unknown machine: simulate unclamped, as before

            if self.program_text:
                from guildmodel.core.relief.castle import CUT_RES_MM
                self.resolution = CUT_RES_MM   # the posting grid, as the program was cut
            self.progress.emit(f"[sim] Building the {self.mode} relief at {self.resolution} mm…")
            if self.mode == "temple":
                t = self.temple
                # The sim target matches what the PROGRAM cuts: the temple program
                # now mills the HINGE pockets (BUILDPLAN M7), so the relief carves
                # them too — model, sim, and posted G-code agree on the recess. Place
                # the temple on its blank (M11 stock-side) first so all three agree.
                from guildmodel.core.relief.flat import (
                    place_temple_curves, place_temple_on_blank,
                    place_temple_polygons)
                outline, hinge_polys, engraving = place_temple_on_blank(
                    self.outline, self.hinge_polys, self.engraving, t.blank_length_mm,
                    stock_side=t.stock_side, snap=t.snap_to_blank_end,
                    origin_from_drawing=t.origin_from_drawing)
                graphics = place_temple_curves(
                    self.graphics, self.outline, self.hinge_polys, t.blank_length_mm,
                    stock_side=t.stock_side, snap=t.snap_to_blank_end,
                    origin_from_drawing=t.origin_from_drawing)
                seats = place_temple_polygons(
                    self.inlay_polys, self.outline, self.hinge_polys, t.blank_length_mm,
                    stock_side=t.stock_side, snap=t.snap_to_blank_end,
                    origin_from_drawing=t.origin_from_drawing)
                relief = build_temple_relief(
                    outline, t, hinge_polys, engraving, graphic_curves=graphics,
                    inlay_polys=seats, resolution=self.resolution,
                    progress=self._progress)
                if t.sculpts and self.sculpt_sources:
                    from guildmodel.core.relief.flat import emboss_flat_relief
                    relief = emboss_flat_relief(relief, t.resolved_sculpts(),
                                                self.sculpt_sources).relief
                ops = generate_temple_program(outline, engraving, t, tools_cfg, cam,
                                              hinge_polys=hinge_polys,
                                              graphic_curves=graphics,
                                              inlay_polys=seats, relief=relief)
                contour_names, drill_names = TEMPLE_CONTOUR_OPS, set()
                top_z, peck = t.blank_thickness_mm, 1.5
                blank_length, blank_width = t.blank_length_mm, t.blank_width_mm
                fallback_tool = resolve_tool(t.profile_tool, tools_cfg)
            else:
                b = self.block
                relief = build_block_relief(
                    self.lens, b, resolution=self.resolution, progress=self._progress)
                ops = generate_block_program(self.lens, b, tools_cfg, cam)
                contour_names, drill_names = BLOCK_CONTOUR_OPS, BLOCK_DRILL_OPS
                top_z, peck = b.blank_thickness_mm, b.peck_depth_mm
                blank_length, blank_width = b.blank_length_mm, b.blank_width_mm
                fallback_tool = resolve_tool(b.profile_tool, tools_cfg)

            if self.program_text:
                program = self.program_text
                feed_mmpm = float(cam.feed_rate_mmpm or mat["feed_rate_mmpm"])
                self.progress.emit("[sim] Simulating the stored program…")
            else:
                self._progress("Posting the program", 0.55)
                tool_settings, _ = build_tool_settings(
                    ops, tools_cfg,
                    default_feed=cam.feed_rate_mmpm or mat["feed_rate_mmpm"],
                    default_plunge=cam.plunge_rate_mmpm or mat["plunge_rate_mmpm"],
                    default_spindle=cam.spindle_rpm or mat["spindle_rpm"],
                    tool_feeds=cam.tool_feeds)
                first = tool_settings[ops[0].tool_name]
                post = GRBLPost(
                    job_name="sim", material=self.material_name,
                    tool_diameter_mm=first.diameter_mm, spindle_rpm=first.spindle_rpm,
                    feed_rate_mmpm=first.feed_rate_mmpm, plunge_rate_mmpm=first.plunge_rate_mmpm,
                    safe_z_mm=cam.safe_z_for(top_z))                 # work_offset (0,0,0): sim stays in the design frame
                write_castle_program(
                    ops, post, arc_tol_mm=cam.arc_tolerance_mm,
                    contour_stepdown_mm=cam.contour_stepdown_mm,
                    contour_ramp_angle_deg=cam.contour_ramp_angle_deg,
                    contour_lead_in=cam.contour_lead_in,
                    tool_settings=tool_settings, contour_op_names=contour_names,
                    drill_op_names=drill_names, peck_depth_mm=peck)
                program = post.to_string()
                feed_mmpm = float(post.feed_rate_mmpm)

            # The stock engine (M21): the verdict on the relief grid, the
            # playback over the single-level blank as listed on the part's tab,
            # centered on the design origin the ops are in (a snapped temple
            # sits at its end), from one parse of the program.
            f = relief.field
            from guildmodel.core.relief.heightfield import Heightfield
            from guildmodel.core.sim.bed import flat_blank_heightfield
            stock_top, stock_origin = flat_blank_heightfield(
                blank_length, blank_width, float(top_z), f.resolution)
            # a stored program carries the part's program zero (its blank box)
            offset = (0.0, 0.0, 0.0)
            if self.program_text:
                part = self.temple if self.mode == "temple" else self.block
                offset = cam.program_zero.work_offset(part.stock())
            stock_hf = Heightfield(z=stock_top, origin=stock_origin, resolution=f.resolution)
            # Two-sided (2.1): a temple's outer face first, the blank turned
            # over its length, then the stock it leaves turned back and the
            # temple program cut from it; the playback runs both, with the
            # flip between, as the front's does.
            two_sided = bool(self.mode == "temple" and self.program_text
                             and self.anterior_program_text)
            pressed: dict = {}
            plan_a, lines_a, status_a, flip_desc = None, [], "ok", {}
            if two_sided:
                from guildmodel.core.cam.two_sided import temple_anterior_relief
                from guildmodel.core.stock import DexelStock
                T = float(top_z)
                mirror = "x" if self.anterior_setup.get("mirror") == "x" else "y"
                at = float(self.anterior_setup.get(
                    "mirror_x_mm" if mirror == "x" else "mirror_y_mm") or 0.0)
                relief_a = temple_anterior_relief(relief, outline, T, mirror=mirror, mirror_at=at)

                def turned(stock):
                    return stock.mirrored(at, z_flip=T, axis=mirror)

                verdict0 = DexelStock.from_box(-1e9, -1e9, 1e9, 1e9, 0.0, T, f.resolution,
                                               origin=f.origin, shape=f.z.shape)
                blank0 = DexelStock.from_heightfield(stock_hf, z_bottom=0.0)
                carry_a: dict = {}
                self.progress.emit("[sim] The anterior, outer face up…")
                report_a, lines_a, plan_a, _ = _simulate_program(
                    self.anterior_program_text, relief_a, tools_cfg, fallback_tool, init_z=T,
                    stock_field=stock_hf, feed_mmpm=feed_mmpm, progress=self._progress,
                    verdict0=turned(verdict0), blank0=turned(blank0), carry=carry_a,
                    work_offset=offset)
                status_a = report_a.status()
                # the temple program is cut from what the anterior left, turned back
                pressed = dict(verdict0=turned(carry_a["verdict"]), blank0=turned(carry_a["stock"]))
                flip_desc = {"label": ("Flip: the blank turns over its length onto its outer "
                                       "face, re-registered on the dowel pins" if mirror == "y"
                                       else "Flip: the blank turns over about the zone's vertical "
                                       "line onto its outer face, re-registered on the dowel pins"),
                             # the line the playback turns about: along X for a Y mirror
                             "axis": "x" if mirror == "y" else "y",
                             "point": ((0.0, at, T / 2.0) if mirror == "y" else (at, 0.0, T / 2.0))}
                self.progress.emit("[sim] The flip, then the temple program…")
            report, lines, plan, runs = _simulate_program(
                program, relief, tools_cfg, fallback_tool, init_z=float(top_z),
                stock_field=stock_hf, feed_mmpm=feed_mmpm, progress=self._progress,
                work_offset=offset, **pressed)
            if self.program_text is None:
                plan.op_tool_geom = _op_tool_geom(ops, fallback_tool)
            if two_sided:
                report, lines, plan = join_setups(report, lines, status_a, lines_a,
                                                  plan_a, plan, flip_desc)
            self._ready_rest_solid(plan)
            self.finished.emit(report, lines, plan)
        except _Canceled:
            self.canceled.emit()
        except Exception:
            self.error.emit(traceback.format_exc())


# ------------------------------------------------------------------ worktable nest worker

def _spec_cam(spec: dict, cam, machine, mats_cfg: dict, material_name: str):
    """One component's CAM on a shared bed program (M16, on the bed).

    The component's `cam_overrides` layered on the project's params, then
    clamped through *its* material — a base-curve block in acetal on the
    same bed as an acetate front cuts at acetal's feeds and depth per pass,
    not the front's. Returns ``(cam, clamp, material_name)``; `clamp` is None
    without a machine profile. Mirrors `core.cam.component.resolve_component_cam`
    for a build spec rather than a schema Component.
    """
    from guildmodel.core.cam.feeds import for_material
    from guildmodel.core.project.schema import ComponentCamOverrides
    ov = spec.get("cam_overrides") or ComponentCamOverrides()
    # A block's material is its own (acetal as shipped), as on its own program;
    # the bed read only the override, so a block without one cut as the project.
    block = spec.get("block") if spec.get("mode") == "block" else None
    name = ov.material or getattr(block, "material", None) or material_name or "acetate"
    cam = ov.apply(for_material(cam, name, material_name))
    mats = mats_cfg or {}
    mat = mats.get((name.split() or ["acetate"])[0].lower()) or mats.get("acetate") or {}
    clamp = None
    if machine is not None:
        from guildmodel.core.post.machine import clamp_cam_to_machine
        cam, clamp = clamp_cam_to_machine(cam, machine, mat)
    return cam, clamp, name


class PartsWorker(_ProgressWorker):
    """Generate each spec's program in its design frame → ``list[BedPart]``
    (BUILDPLAN M20): Generate's first half, off-thread because the frame
    relief build is the slow part. The window turns the parts into the
    machine-coordinate nest with its saved placements.

    These ops are **posted verbatim** as `worktable.nc` (`build_nest_program`),
    so they are built at `CUT_RES_MM` and against machine-clamped CAM params —
    the same grid and the same limits as the single-component posting. This
    worker used to take its grid from the 3D-preview preference, floored at
    0.4 mm, which put a preview-grade toolpath on real hardware
    (INCIDENT-2026-07-29). There is deliberately no `resolution` parameter:
    nothing that ends in a `.nc` gets to choose its own grid.
    """

    finished = Signal(object)    # list[core.cam.layout.BedPart]
    progress = Signal(str)
    error = Signal(str)

    def __init__(self, specs, *, cam_params=None, machine=None,
                 material: dict | None = None, materials: dict | None = None,
                 material_name: str = "acetate") -> None:
        super().__init__()
        self.specs = specs
        self.cam_params = cam_params
        self.machine = machine
        self.material = material            # the project's preset (older callers)
        self.materials = materials          # every preset, for a component's own
        self.material_name = material_name

    def run(self) -> None:
        try:
            self.finished.emit(self._generate_parts())
        except _Canceled:
            self.canceled.emit()
        except Exception:
            self.error.emit(traceback.format_exc())

    def _generate_parts(self) -> list:
        from guildmodel.core.cam.block_ops import (
            BLOCK_CONTOUR_OPS, BLOCK_DRILL_OPS, generate_block_program,
        )
        from guildmodel.core.cam.castle_ops import (
            CastleCamParams, generate_castle_program, op_notes,
            stamp_cut_settings,
        )
        from guildmodel.core.cam.temple_ops import (
            TEMPLE_CONTOUR_OPS, generate_temple_program,
        )
        from guildmodel.core.cam.layout import BedPart
        from guildmodel.core.cam.component import CASTLE_CONTOUR_OPS
        from guildmodel.core.relief.castle import CUT_RES_MM
        from guildmodel.core.zmap import castle_relief

        cam = self.cam_params or CastleCamParams()
        mats = self.materials or (
            {} if self.material is None else {"acetate": self.material})
        tools = _tools_cfg()
        n = max(len(self.specs), 1)
        parts: list = []
        for k, spec in enumerate(self.specs):
            base = k / n
            # Each component under its own CAM: its overrides, its material's
            # feeds and depth per pass, clamped to the machine. One clamp
            # against the project material used to serve every part, so a
            # block nested with the front cut at the front's feeds.
            cam_i, clamp_i, mat_i = _spec_cam(spec, cam, self.machine, mats,
                                              self.material_name)
            if clamp_i is not None:
                self.progress.emit(
                    f"[nest] {spec['label']}: {mat_i}, feed {clamp_i.feed_rate_mmpm:.0f} / "
                    f"plunge {clamp_i.plunge_rate_mmpm:.0f} mm/min, {clamp_i.spindle_rpm} RPM, "
                    f"{cam_i.contour_stepdown_mm:.2f} mm per pass")
                for w in clamp_i.warnings:
                    self.progress.emit(f"[nest] {spec['label']}: machine: {w}")
            default_tool = tools.get(cam_i.tool_name, tools["flat_3175"])
            self.progress.emit(f"[nest] {spec['label']}: generating program…")
            mode = spec["mode"]
            cid = spec.get("component_id", "")
            if mode == "castle" and getattr(spec["castle"].stock, "preformed", False):
                self.progress.emit(f"[nest] {spec['label']}: a pre-formed front is cut in its "
                                   "nest, not on the bed; take it off the bed or press after")
                raise ValueError(f"{spec['label']} is a pre-formed front: cut it in its nest, "
                                 "not on the bed (uncheck On the bed)")
            if mode == "castle":
                relief = castle_relief(
                    spec["partition"], spec["castle"], spec["hinge"],
                    kernel=self.kernel, resolution=CUT_RES_MM,
                    progress=lambda lbl, f, b=base: self._progress(lbl, b + f / n),
                    inlays=spec.get("inlay", ()),
                    sculpt_sources=spec.get("sculpt_sources"))
                ops = generate_castle_program(
                    relief, spec["castle"], spec["hinge"], default_tool,
                    params=cam_i, tools_cfg=tools,
                    inlay_polys=spec.get("inlay", ()))
                parts.append(BedPart(spec["kind"], spec["label"], "", ops,
                                     set(CASTLE_CONTOUR_OPS), set(), component_id=cid,
                                     relief=relief))
            elif mode == "temple":
                from guildmodel.core.relief.flat import (
                    place_temple_curves, place_temple_on_blank,
                    place_temple_polygons)
                t = spec["temple"]
                t_outline, t_hinge, t_eng = place_temple_on_blank(
                    spec["outline"], spec["hinge"], spec["engraving"],
                    t.blank_length_mm, stock_side=t.stock_side,
                    snap=t.snap_to_blank_end,
                    origin_from_drawing=t.origin_from_drawing)
                t_gfx = place_temple_curves(
                    spec.get("graphics", ()), spec["outline"], spec["hinge"],
                    t.blank_length_mm, stock_side=t.stock_side,
                    snap=t.snap_to_blank_end,
                    origin_from_drawing=t.origin_from_drawing)
                t_seats = place_temple_polygons(
                    spec.get("inlay", ()), spec["outline"], spec["hinge"],
                    t.blank_length_mm, stock_side=t.stock_side,
                    snap=t.snap_to_blank_end,
                    origin_from_drawing=t.origin_from_drawing)
                t_relief = None
                if t.sculpts and spec.get("sculpt_sources"):
                    # the temple's debosses on the bed too (2026-11-02)
                    from guildmodel.core.relief.castle import CUT_RES_MM
                    from guildmodel.core.relief.flat import (
                        build_temple_relief, emboss_flat_relief)
                    t_relief = emboss_flat_relief(
                        build_temple_relief(t_outline, t, t_hinge, t_eng,
                                            graphic_curves=t_gfx, inlay_polys=t_seats,
                                            resolution=CUT_RES_MM),
                        t.resolved_sculpts(), spec["sculpt_sources"]).relief
                ops = generate_temple_program(
                    t_outline, t_eng, t, tools, cam_i, hinge_polys=t_hinge,
                    graphic_curves=t_gfx, inlay_polys=t_seats, relief=t_relief)
                # A snapped temple's ops live in its blank frame: place blank
                # center → zone center so the core end stays registered against
                # the zone end, matching how the blank slides into its slot.
                parts.append(BedPart(spec["kind"], spec["label"], "", ops,
                                     set(TEMPLE_CONTOUR_OPS), set(),
                                     place_by_origin=t.snap_to_blank_end, component_id=cid))
            else:  # block
                ops = generate_block_program(spec["lens"], spec["block"], tools, cam_i)
                parts.append(BedPart(spec["kind"], spec["label"], "", ops,
                                     set(BLOCK_CONTOUR_OPS), set(BLOCK_DRILL_OPS),
                                     component_id=cid))
            parts[-1].part_key = spec.get("part_key", "")
            # the ops carry their component's context to the post (`OpCut`)
            if clamp_i is not None:
                for w in stamp_cut_settings(parts[-1].ops, tools, cam_i, clamp_i,
                                            machine=self.machine):
                    self.progress.emit(f"[nest] {spec['label']}: tool: {w}")
            for w in op_notes(parts[-1].ops):
                self.progress.emit(f"[nest] ⚠ {spec['label']}: {w}")
        return parts


class NestWorker(PartsWorker):
    """Generate every part's program and nest them onto the worktable by role
    (BUILDPLAN M7.6): the one-shot flow from before M20, kept for the tests
    that drive it and as the shortest route to a nest with ops. The window
    places first (`cam.placement.auto_place`) and generates at Generate
    (`PartsWorker`)."""

    finished = Signal(object)    # core.cam.layout.BedNest

    def __init__(self, specs, worktable, **kw) -> None:
        super().__init__(specs, **kw)
        self.worktable = worktable

    def run(self) -> None:
        try:
            from guildmodel.core.cam.layout import (
                default_nest_rotation, nest_components_on_worktable,
            )
            parts = self._generate_parts()
            # Seed each part's bed orientation (an UN-snapped temple_left flips 180°
            # to face the right temple); the maker then rotates any placement freely
            # (M-UX). A snapped temple's orientation is authoritative — stock_side
            # already faced its core end, and a default spin would break the
            # core-aligned loading the snap exists for.
            for part in parts:
                if not part.place_by_origin:
                    part.rotation_deg = default_nest_rotation(part.kind)
            self._progress("Nesting onto the bed", 0.95)
            self.finished.emit(nest_components_on_worktable(parts, self.worktable))
        except _Canceled:
            self.canceled.emit()
        except Exception:
            self.error.emit(traceback.format_exc())


class BedSimWorker(_ProgressWorker):
    """Simulate the whole nested bed (BUILDPLAN M7.7 → M20 session two).

    Given the posted ``worktable.nc`` (`program_text`), the verdict is read from
    it: the program's cutting moves are stamped onto one machine-coordinate
    grid and compared with each part's relief under its placement
    (`bed_report_from_program`). The front's relief comes from Generate's cache
    (`reliefs`, by label); a temple's or a block's is a flat build. Nothing is
    regenerated, which is what made the bed simulation sluggish: it used to
    rebuild every relief and every program a second time. Since M21 the
    program is cut once, into each part's blank as listed — the pad block on
    the front's — placed on the bed on the posting grid, and that one cut is
    the verdict and the playback.

    Without `program_text` (the one-shot tests) it falls back to the pre-M20
    path, `simulate_component` per part, composited, with the playback on
    `playback_resolution`.

    `work_offset` is the bed zero `program_text` was posted with: the program
    is read back into bed coordinates, where the blanks stand.
    """

    finished = Signal(object, object, object)   # CutReport, summary lines, RemovalPlayback
    progress = Signal(str)
    error = Signal(str)

    def __init__(self, specs, placements, work_area, *, cam_params=None,
                 material_name: str = "acetate", program_text: str | None = None,
                 reliefs: dict | None = None, playback_resolution: float | None = None,
                 work_offset: tuple = (0.0, 0.0, 0.0)) -> None:
        super().__init__()
        self.specs = specs
        self.placements = placements          # list[BedPlacement] (label → dx/dy/kind)
        self.work_area = work_area
        self.cam_params = cam_params
        self.material_name = material_name
        self.program_text = program_text
        self.work_offset = tuple(work_offset)
        self.reliefs = reliefs or {}
        self.playback_resolution = playback_resolution

    def run(self) -> None:
        try:
            import numpy as np
            import yaml
            from guildmodel.core.cam.castle_ops import CastleCamParams
            from guildmodel.core.post.uccnc import program_label
            from guildmodel.core.sim import (
                BedRemovalPart, ComponentSim, ToolProfile, bed_stock_plan,
                build_bed_removal_plan, composite_bed_report, composite_bed_targets,
                relief_for_spec, simulate_component, steps_from_ops, stock_for_spec,
                verify,
            )
            from guildmodel.core.relief.castle import CUT_RES_MM

            cam = self.cam_params or CastleCamParams()
            config_dir = Path(__file__).parent.parent / "config"
            tools_cfg = _tools_cfg()
            mats_cfg = yaml.safe_load((config_dir / "materials.yaml").read_text(encoding="utf-8"))
            try:
                from guildmodel.core.post.machine import load_machine_profile
                machine = load_machine_profile(cam.machine_name, config_dir)
            except Exception:
                machine = None           # unknown machine: simulate unclamped, as before
            place = {pl.label: pl for pl in self.placements}
            specs = [s for s in self.specs if s["label"] in place]
            play_res = self.playback_resolution or CUT_RES_MM
            comps: list = []
            stock_parts: list = []        # the blanks on the posting grid (the floor's start)
            bed_parts: list = []          # the blanks on the playback grid, with the steps
            geom: dict = {}
            n = max(len(specs), 1)
            for k, spec in enumerate(specs):
                base = k / n
                pl = place[spec["label"]]
                self.progress.emit(f"[bed-sim] {spec['label']}: "
                                   + ("target…" if self.program_text else "simulating…"))
                cam_i, _clamp_i, mat_i = _spec_cam(spec, cam, machine, mats_cfg,
                                                   self.material_name)
                prog = lambda lbl, fr, b=base: self._progress(lbl, b + fr / n)
                if self.program_text:
                    relief = self.reliefs.get(spec["label"])
                    if relief is None:
                        relief = relief_for_spec(spec, resolution=CUT_RES_MM,
                                                 kernel=self.kernel, progress=prog)
                    f = relief.field
                    target = np.where(relief.inside, f.z, np.nan)
                    comps.append(ComponentSim(target, target, relief.inside, f.origin,
                                              f.resolution, dx=pl.dx, dy=pl.dy,
                                              label=pl.label, kind=pl.kind,
                                              rotation_deg=pl.rotation_deg))
                else:
                    floor, target, inside, origin, res = simulate_component(
                        spec, cam=cam_i, tools_cfg=tools_cfg, mats_cfg=mats_cfg,
                        material_name=mat_i, resolution=CUT_RES_MM,
                        kernel=self.kernel, progress=prog)
                    comps.append(ComponentSim(floor, target, inside, origin, res,
                                              dx=pl.dx, dy=pl.dy, label=pl.label,
                                              kind=pl.kind, rotation_deg=pl.rotation_deg))
                stock_cut, origin_cut = stock_for_spec(spec, CUT_RES_MM)
                stock_parts.append(BedRemovalPart([], stock_cut, origin_cut, pl.dx, pl.dy,
                                                  rotation_deg=pl.rotation_deg))
                stock_play, origin_play = stock_for_spec(spec, play_res)
                part_steps = [(f"{pl.label} · {lbl}", prof, paths)
                              for (lbl, prof, paths) in steps_from_ops(pl.ops, ToolProfile())]
                for op_lbl, gv in _op_tool_geom(pl.ops, None).items():
                    geom[f"{pl.label} · {op_lbl}"] = gv
                    # as an ASCII program's comment carries it (UCCNC, 2.3.1):
                    # the hold-down check finds its tool by that label
                    geom[program_label(f"{pl.label} · {op_lbl}")] = gv
                bed_parts.append(BedRemovalPart(part_steps, stock_play, origin_play,
                                                pl.dx, pl.dy, rotation_deg=pl.rotation_deg))

            if self.program_text:
                # The stock engine (M21 §6.5): ``worktable.nc`` cut once over the
                # placed blanks on the posting grid, the verdict read off the
                # result against the composited targets, the same plan played.
                self._progress("Reading the program onto the bed", 0.6)
                fallback = tools_cfg.get(cam.tool_name, tools_cfg["flat_3175"])
                plan = bed_stock_plan(
                    self.program_text, stock_parts, resolution=CUT_RES_MM,
                    tools_cfg=tools_cfg, fallback_tool=fallback,
                    work_offset=self.work_offset,
                    progress=lambda fr: self._progress("Cutting the bed", 0.6 + 0.3 * fr))
                bed_target, bed_inside = composite_bed_targets(
                    comps, plan.origin, plan.shape, CUT_RES_MM)
                report = verify(plan.final_top(), bed_target, bed_inside, plan.origin,
                                CUT_RES_MM, partition=None)
            else:
                self._progress("Compositing the bed", 0.9)
                report = composite_bed_report(comps, self.work_area, resolution=CUT_RES_MM)
                self._progress("Building playback", 0.95)
                plan = build_bed_removal_plan(bed_parts, resolution=play_res)
            plan.op_tool_geom = geom
            self._ready_rest_solid(plan)
            self.finished.emit(report, report.summary_lines(), plan)
        except _Canceled:
            self.canceled.emit()
        except Exception:
            self.error.emit(traceback.format_exc())


# ------------------------------------------------------------------ dialog sizing

def _available_screen(widget):
    """The usable area of the screen `widget` (or its parent) will show on — what
    a pop-up's size is bounded by. Falls back to the primary screen, and to a
    plain rectangle when there is no screen at all (a headless import)."""
    from PySide6.QtCore import QRect
    parent = widget.parentWidget() if widget is not None else None
    screen = None
    try:
        screen = (parent.screen() if parent is not None else None) or QApplication.primaryScreen()
    except Exception:
        screen = None
    return screen.availableGeometry() if screen is not None else QRect(0, 0, 1280, 800)


# ------------------------------------------------------------------ op summary dialog

class OpSummaryDialog(QDialog):
    """The in-app setup sheet (BUILDPLAN M4): one row per CAM operation."""

    def __init__(self, rows: list[dict], summary: str, parent=None, *,
                 title: str = "Posterior program — operation summary") -> None:
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setMinimumWidth(560)

        lay = QVBoxLayout(self)

        head = QLabel(summary.replace("\n", "<br>"))
        head.setTextFormat(Qt.TextFormat.RichText)
        head.setWordWrap(True)
        lay.addWidget(head)

        table = QTableWidget(len(rows), 5)
        table.setHorizontalHeaderLabels(
            ["Operation", "Strategy", "Z floor", "Cut length", "Est. time*"]
        )
        table.verticalHeader().setVisible(False)
        table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        table.setSelectionMode(QTableWidget.SelectionMode.NoSelection)
        for r, row in enumerate(rows):
            cells = [
                row["name"],
                row["strategy"],
                f"{row['floor_z_mm']:.2f} mm",
                f"{row['cut_length_mm'] / 1000.0:.2f} m",
                f"{row['est_minutes']:.1f} min" if "est_minutes" in row else "—",
            ]
            for c, text in enumerate(cells):
                item = QTableWidgetItem(text)
                if c >= 2:
                    item.setTextAlignment(
                        Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
                    )
                table.setItem(r, c, item)
        table.resizeColumnsToContents()
        table.horizontalHeader().setSectionResizeMode(
            1, QHeaderView.ResizeMode.Stretch
        )
        # Tall enough to show every row, but never more than half the screen:
        # a bed program's thirty operations scroll instead of pushing the OK
        # button off the bottom (2026-09-27 dialog sizing).
        natural = (table.horizontalHeader().height()
                   + sum(table.rowHeight(r) for r in range(len(rows))) + 8)
        table.setFixedHeight(min(natural, _available_screen(self).height() // 2))
        lay.addWidget(table)

        foot = QLabel("* cutting moves at the material feed rate; rapids excluded.")
        foot.setObjectName("hintLabel")
        lay.addWidget(foot)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok)
        buttons.accepted.connect(self.accept)
        lay.addWidget(buttons)


# ------------------------------------------------------------------ preferences dialog

class _CommitEdit(QLineEdit):
    """A line edit whose Return or Enter commits the field and goes no
    further. Qt's own hands the key on to the dialog, whose default button
    takes it: Enter in the tool's Id field closed Preferences with OK, and
    the note that says why an Id was refused was never seen (2.3.2 sweep)."""

    def keyPressEvent(self, event) -> None:                       # noqa: N802
        super().keyPressEvent(event)        # emits editingFinished on Return
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            event.accept()


class PrefsDialog(QDialog):
    """Application preferences (M4.5 Part A) — patterned on GuildDraw's
    SettingsDialog: tabbed with OK/Cancel.  General tab only for now; the
    structure leaves room for more tabs as GuildModel grows."""

    def __init__(self, prefs: dict, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Preferences")
        self.setMinimumWidth(380)
        # GuildDraw's floor, for parity — bounded by the screen: on a short panel
        # with the OS scale up the floor beat `_initial_size`'s 80 % clamp and
        # put the OK row back under the screen edge.
        self.setMinimumHeight(min(480, _available_screen(self).height()))
        self.setSizeGripEnabled(True)

        root_layout = QVBoxLayout(self)
        root_layout.setContentsMargins(0, 0, 0, 0)
        root_layout.setSpacing(0)

        tabs = QTabWidget()
        self._tabs = tabs
        root_layout.addWidget(tabs)

        btn_row = QHBoxLayout()
        btn_row.setContentsMargins(16, 8, 16, 16)
        ok_btn = QPushButton("OK")
        cancel_btn = QPushButton("Cancel")
        ok_btn.setDefault(True)
        ok_btn.clicked.connect(self._accept)
        cancel_btn.clicked.connect(self.reject)
        btn_row.addStretch()
        btn_row.addWidget(ok_btn)
        btn_row.addWidget(cancel_btn)
        root_layout.addLayout(btn_row)
        self._ok_btn = ok_btn
        if hasattr(self, "_hotkey_rows"):
            self._check_hotkey_conflicts()      # the button exists now; hold it on a conflict

        # ── Tab 0 — General ───────────────────────────────────────────────
        gen_scroll = QScrollArea()
        gen_scroll.setWidgetResizable(True)
        gen_scroll.setFrameShape(gen_scroll.Shape.NoFrame)
        gen_inner = QWidget()
        gen_lay = QVBoxLayout(gen_inner)
        gen_lay.setSpacing(12)
        gen_lay.setContentsMargins(16, 16, 16, 8)
        gen_scroll.setWidget(gen_inner)
        tabs.addTab(gen_scroll, "General")

        # Startup (dark mode + the rest of the look moved to the Appearance tab)
        app_box = QGroupBox("Startup")
        app_form = QFormLayout(app_box)
        self._log_check = QCheckBox("Show log panel on startup")
        self._log_check.setChecked(prefs["show_log_on_start"])
        self._log_check.setToolTip(
            "The toolbar button still toggles the log for the current session."
        )
        app_form.addRow(self._log_check)
        self._build_open_check = QCheckBox("Build the frame front when a drawing opens")
        self._build_open_check.setChecked(bool(prefs.get("build_on_open", True)))
        self._build_open_check.setToolTip(
            "Open a drawing and see it in 3D: the front is built and the 3D page "
            "shown. The temples and blocks wait for Build 3D.")
        app_form.addRow(self._build_open_check)
        gen_lay.addWidget(app_box)

        # The mouse wheel (gui/wheel_guard): how long a clicked field waits
        # before the wheel turns it. GuildDraw has the same setting.
        from guildmodel.gui import wheel_guard
        wheel_box = QGroupBox("Mouse wheel")
        wheel_form = QFormLayout(wheel_box)
        self._wheel_delay = QDoubleSpinBox()
        self._wheel_delay.setRange(0.0, wheel_guard.MAX_DELAY_SECONDS)
        self._wheel_delay.setSingleStep(0.1)
        self._wheel_delay.setDecimals(2)
        self._wheel_delay.setSuffix(" s")
        self._wheel_delay.setSpecialValueText("No delay")
        self._wheel_delay.setKeyboardTracking(False)
        self._wheel_delay.setValue(
            wheel_guard.clamp_delay(prefs.get(wheel_guard.PREF_KEY)))
        self._wheel_delay.setToolTip(
            "The mouse wheel scrolls a panel and never changes a value it only\n"
            "passes over. Click a number field or a slider, and the wheel turns\n"
            "that one value while the pointer stays on it.\n"
            "With no delay, the click takes the field at once. Set a delay to\n"
            "keep a click made by mistake, followed at once by a scroll, from\n"
            "changing anything: a line then grows along the field while it\n"
            "waits, and once the line is whole the wheel is the field's.")
        wheel_form.addRow("Field select delay:", self._wheel_delay)
        gen_lay.addWidget(wheel_box)

        # The offers GuildModel makes, each with a "Don't ask again" on the box
        # itself; this is where a silenced one is turned back on.
        prompt_box = QGroupBox("Prompts")
        prompt_form = QFormLayout(prompt_box)
        self._prompt_checks: dict[str, QCheckBox] = {}
        for key, label, tip in (
            ("prompt_set_default_bed",
             "Offer to make a changed worktable the default bed",
             "Asked when a project whose bed differs from the default is saved or "
             "its worktable program exported."),
            ("prompt_set_part_defaults",
             "Offer to adopt a project's part zeros, stock and temple alignment as defaults",
             "Asked on Save when a part's program zero or stock size, or the "
             "temples' snap to blank end or stock side, differs from "
             "Preferences ▸ Parts."),
            ("prompt_material_writeback",
             "Offer to save tuned cut settings back to the material",
             "Asked on Generate when feeds, speeds, stepover or stepdown differ "
             "from the selected material's defaults."),
            ("prompt_tool_feeds_writeback",
             "Offer to save a project's per-tool feeds to the tool library",
             "Asked on Generate when a tool's feed, plunge or spindle on the Cut "
             "tab differs from the tool's own library feeds."),
            ("prompt_newer_version",
             "Remind me to look for a newer version",
             "Once a copy is 45 days old, a line at the foot of the window says so "
             "and points to guild.vision/software. GuildModel never connects to the "
             "internet: it goes by the date of its own release, and the page opens "
             "in your browser."),
        ):
            cb = QCheckBox(label)
            cb.setChecked(bool(prefs.get(key, True)))
            cb.setToolTip(tip)
            prompt_form.addRow(cb)
            self._prompt_checks[key] = cb
        gen_lay.addWidget(prompt_box)

        # Preview / export mesh resolution
        def _res_spin(value: float) -> QDoubleSpinBox:
            s = QDoubleSpinBox()
            s.setRange(0.05, 1.0)
            s.setSingleStep(0.05)
            s.setDecimals(2)
            s.setSuffix(" mm")
            s.setValue(value)
            return s

        prev_box = QGroupBox("Preview")
        prev_form = QFormLayout(prev_box)
        self._preview_res = _res_spin(prefs["preview_resolution_mm"])
        self._preview_res.setToolTip(
            "Grid resolution of the live 3D preview (coarser = faster rebuilds)."
        )
        self._export_res = _res_spin(prefs["export_resolution_mm"])
        self._export_res.setToolTip(
            "Grid resolution used when exporting STL (finer = smoother file)."
        )
        prev_form.addRow("Preview resolution:", self._preview_res)
        prev_form.addRow("Export resolution:", self._export_res)

        # BUILDPLAN Stage 2, then M-N2, then M-N4. The B-Rep is demoted: it
        # only appears where it is installed *and* `GUILDMODEL_BREP` is set,
        # because a developer has 264 MB of OCCT installed permanently for the
        # parity gates and that is no reason to offer a maker a third kernel.
        # See `core.kernels`.
        from guildmodel.core.kernels import available_kernels, resolve_kernel

        kernels = available_kernels()
        labels = {"raster": "Raster heightfield",
                  "brep": "B-Rep solid (OpenCASCADE)",
                  "mesh": "Mesh solid (Manifold)"}
        self._model_kernel_combo = QComboBox()
        for key in kernels:
            self._model_kernel_combo.addItem(labels[key], key)
        current = resolve_kernel(str(prefs.get("model_kernel",
                                               prefs_mod.DEFAULTS["model_kernel"])))
        if current not in kernels:
            current = prefs_mod.DEFAULTS["model_kernel"]
        self._model_kernel_combo.setCurrentIndex(kernels.index(current))
        tip = ["Which kernel builds the frame front's 3D model — and, since\n"
               "the model is what the CAM now posts from, what a machine cuts.\n\n"
               "Mesh solid (the default) — closed by construction rather than\n"
               "by luck, and much the fastest to rebuild. It carries feature\n"
               "edges, so the wireframe and hidden-edge display modes work.\n\n"
               "Raster heightfield — the original. Fast and grid-based; the\n"
               "resolution settings above apply to it and to nothing else. It\n"
               "approximates chamfers the solid kernels cut exactly, and has\n"
               "no edges, so the wireframe and hidden-edge modes stay off."]
        if "brep" in kernels:
            tip.append("\n\nB-Rep solid — OpenCASCADE. Exact surfaces and slow:\n"
                       "20-35 s for a full rebuild against well under a second.\n"
                       "An optional extra, shown because GUILDMODEL_BREP is set;\n"
                       "it exists as the third opinion the parity gates measure\n"
                       "the mesh against, not as a working choice.")
        self._model_kernel_combo.setToolTip("".join(tip))
        prev_form.addRow("3D model kernel:", self._model_kernel_combo)
        gen_lay.addWidget(prev_box)

        # The shop's press and sheet (2.3): GuildDraw's Preferences ▸ Forming,
        # the same three values, so the two apps form a front alike.
        from guildmodel.core.project.schema import TOOLING_INDEX_RANGE
        forming = prefs.get("forming") if isinstance(prefs.get("forming"), dict) else {}
        forming = {**prefs_mod.DEFAULTS["forming"], **forming}
        form_box = QGroupBox("Forming")
        form_form = QFormLayout(form_box)
        self._tooling_index = QDoubleSpinBox()
        self._tooling_index.setRange(*TOOLING_INDEX_RANGE)
        self._tooling_index.setSingleStep(0.01)
        self._tooling_index.setDecimals(3)
        self._tooling_index.setValue(float(forming["tooling_index"]))
        self._tooling_index.setToolTip(
            "The index behind the radius a base curve names off a press row: "
            "(index − 1) × 1000 / D. 1.53 is the historical standard, 530 / D; "
            "a press row's own die radius still wins.")
        form_form.addRow("Tooling index:", self._tooling_index)
        self._sheet_thickness = QDoubleSpinBox()
        self._sheet_thickness.setRange(1.0, 12.0)
        self._sheet_thickness.setSingleStep(0.5)
        self._sheet_thickness.setDecimals(1)
        self._sheet_thickness.setSuffix(" mm")
        self._sheet_thickness.setValue(float(forming["sheet_thickness_mm"]))
        self._sheet_thickness.setToolTip(
            "The sheet a front is cut from, for the forming values a drawing "
            "carries; the front's own blank thickness is what the model forms.")
        form_form.addRow("Sheet thickness:", self._sheet_thickness)
        self._neutral_fraction = QDoubleSpinBox()
        self._neutral_fraction.setRange(0.0, 1.0)
        self._neutral_fraction.setSingleStep(0.05)
        self._neutral_fraction.setDecimals(2)
        self._neutral_fraction.setValue(float(forming["neutral_fraction"]))
        self._neutral_fraction.setToolTip(
            "Which surface of the sheet keeps its length in the press, as a "
            "fraction of the thickness behind the anterior face: 0 the front "
            "face (the model's assumption), 0.5 mid-thickness as textbook "
            "bending says. A pressed test coupon settles it; every design uses "
            "the value here, and a drawing's own copy is read for the record.")
        form_form.addRow("Neutral surface:", self._neutral_fraction)
        gen_lay.addWidget(form_box)

        # Paths
        path_box = QGroupBox("Paths")
        path_form = QFormLayout(path_box)
        path_row = QHBoxLayout()
        self._out_dir = QLineEdit(prefs["last_output_dir"])
        self._out_dir.setPlaceholderText("(ask every time)")
        browse_btn = QPushButton("Browse…")
        browse_btn.clicked.connect(self._browse_out_dir)
        path_row.addWidget(self._out_dir)
        path_row.addWidget(browse_btn)
        path_form.addRow("Output folder:", path_row)
        gen_lay.addWidget(path_box)

        gen_lay.addStretch()

        # ── Tab 1 — Parts (the shop defaults a fresh drawing starts from) ──
        from guildmodel.gui.widgets.part_defaults_page import PartDefaultsPage
        parts_scroll = QScrollArea()
        parts_scroll.setWidgetResizable(True)
        parts_scroll.setFrameShape(parts_scroll.Shape.NoFrame)
        self._parts_page = PartDefaultsPage(prefs)
        parts_scroll.setWidget(self._parts_page)
        tabs.addTab(parts_scroll, "Parts")

        # ── Blueprint (2.3): the draft view's defaults and the blueprint's ──
        from guildmodel.gui.widgets.blueprint_widgets import (
            BlueprintSettingsWidget, DraftDefaultsWidget, draft_defaults)
        bp_inner = QWidget()
        bp_lay = QVBoxLayout(bp_inner)
        bp_lay.setSpacing(12)
        bp_lay.setContentsMargins(16, 16, 16, 8)
        self._draft_defaults = DraftDefaultsWidget()
        self._blueprint_defaults = BlueprintSettingsWidget(show_cells=False)
        side, splay, hinge, bp = draft_defaults(prefs)
        self._draft_defaults.set_values(side, splay, hinge)
        self._blueprint_defaults.set_settings(bp)
        bp_lay.addWidget(self._draft_defaults)
        bp_lay.addWidget(self._blueprint_defaults)
        bp_lay.addStretch()
        tabs.addTab(self._scrolled(bp_inner), "Blueprint")

        # ── Tab 2 — Appearance (mode / viewport / 3D render / toolpaths) ───
        # Must precede the Tools tab: its ToolView preview reads _dark_check.
        self._build_appearance_tab(tabs, prefs)

        # ── Tab 2 — Layers (per-layer color overrides, GuildDraw parity) ──
        self._build_layers_tab(tabs, prefs)

        # ── Tab 3 — Materials ─────────────────────────────────────────────
        self._build_materials_tab(tabs)

        # ── Tab 3 — Tools (the editable tool library, BUILDPLAN M7.8) ──────
        self._build_tools_tab(tabs)

        # ── Tabs 4–5 — Hotkeys + Toolbar (customization, BUILDPLAN M7.15) ──
        self._action_specs = list(getattr(parent, "_action_specs", []))
        self._hotkey_overrides = dict(prefs.get("hotkeys", {}))
        self._saved_toolbar = list(prefs.get("toolbar", []) or [])
        self._hotkey_rows = []
        self._toolbar_list = None
        if self._action_specs:
            self._build_hotkeys_tab(tabs)
            self._build_toolbar_tab(tabs)

        # Open at the size the maker left it, else at the content's own size,
        # within the screen — see `_initial_size`. Until 2026-09-27 the dialog
        # opened at Qt's fallback (two thirds of the screen width) and its
        # height was whatever the one non-scrolling tab demanded, which on a
        # panel with the UI scale up put the OK button below the screen edge.
        self._opened_size = self._initial_size(prefs)
        self.resize(self._opened_size)

        # A typed number settles when the typing is done, here as in the dock:
        # the tool editor rebuilt and redrew its tool on every digit otherwise.
        for box in self.findChildren(QAbstractSpinBox):
            box.setKeyboardTracking(False)

    @staticmethod
    def _scrolled(inner: QWidget) -> QScrollArea:
        """Wrap a tab's column so no tab dictates the dialog's minimum size."""
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(scroll.Shape.NoFrame)
        scroll.setWidget(inner)
        return scroll

    def _initial_size(self, prefs: dict) -> QSize:
        """The size the maker set (`prefs_dialog_size`, saved when they
        resized the dialog), else the widest tab's content for the width
        and the General tab's for the height, plus the scroll bar and the
        chrome; either way no more than 80 % of the screen the dialog will
        show on, and never under the minimums.

        The height follows the tab the dialog opens on: every tab scrolls,
        and the tallest (Blueprint, with its tolerance table) asked for
        more than a screen until 2.3, which opened the dialog at the 80 %
        clamp and then saved that as the maker's choice."""
        avail = _available_screen(self)
        max_w, max_h = int(avail.width() * 0.8), int(avail.height() * 0.8)
        floor_w, floor_h = self.minimumWidth(), self.minimumHeight()
        saved = prefs.get("prefs_dialog_size")
        if (isinstance(saved, (list, tuple)) and len(saved) == 2
                and all(isinstance(v, (int, float)) and math.isfinite(v) and v > 0
                        for v in saved)):
            return QSize(max(min(int(saved[0]), max_w), floor_w),
                         max(min(int(saved[1]), max_h), floor_h))
        w = h = 0
        for i in range(self._tabs.count()):
            page = self._tabs.widget(i)
            inner = page.widget() if isinstance(page, QScrollArea) else page
            hint = inner.sizeHint()
            w = max(w, hint.width())
            if i == 0:
                h = hint.height()
        bar = self.style().pixelMetric(QStyle.PixelMetric.PM_ScrollBarExtent)
        chrome = self._tabs.tabBar().sizeHint().height() + 72     # tab bar + OK row
        return QSize(max(min(w + bar + 8, max_w), floor_w),
                     max(min(h + chrome, max_h), floor_h))

    # ── Appearance tab (viewport preset / 3D light rig / overlays) ────────

    def _build_appearance_tab(self, tabs, prefs: dict) -> None:
        ap_scroll = QScrollArea()
        ap_scroll.setWidgetResizable(True)
        ap_scroll.setFrameShape(ap_scroll.Shape.NoFrame)
        ap_inner = QWidget()
        ap_lay = QVBoxLayout(ap_inner)
        ap_lay.setSpacing(12)
        ap_lay.setContentsMargins(16, 16, 16, 8)
        ap_scroll.setWidget(ap_inner)
        tabs.addTab(ap_scroll, "Appearance")

        mode_box = QGroupBox("Mode")
        mode_form = QFormLayout(mode_box)
        self._dark_check = QCheckBox("Enable dark mode")
        self._dark_check.setChecked(prefs["dark_mode"])
        mode_form.addRow(self._dark_check)

        # UI scale (BUILDPLAN-NEW UI-0). The escape hatch that keeps any future
        # scaling bug from stranding the maker in an unusable UI: Auto follows
        # the desktop's own convention (see gui/hidpi._decide), a number pins
        # it. The sample label previews the chosen size live.
        self._scale_choices = [
            ("auto", "Auto (follow the desktop)"),
            ("1.0", "100%"), ("1.1", "110%"), ("1.25", "125%"),
            ("1.5", "150%"), ("1.75", "175%"), ("2.0", "200%"),
        ]
        self._scale_combo = QComboBox()
        for _k, label in self._scale_choices:
            self._scale_combo.addItem(label)
        cur_scale = str(prefs.get("ui_scale", "auto"))
        self._scale_combo.setCurrentIndex(next(
            (i for i, (k, _l) in enumerate(self._scale_choices)
             if k == cur_scale), 0))
        self._scale_combo.setToolTip(
            "Size of the whole interface (fonts and controls).\n"
            "Auto follows your desktop's scaling setting; pick a number to\n"
            "override just this app. Takes effect immediately on OK.")
        self._scale_sample = QLabel("Sample — Aa 12.5 mm")
        self._scale_sample.setToolTip("Preview of interface text at the chosen scale.")
        self._scale_base_pt = self.font().pointSizeF() or 10.0
        self._scale_combo.currentIndexChanged.connect(self._on_scale_preview)
        self._on_scale_preview(self._scale_combo.currentIndex())
        mode_form.addRow("UI scale:", self._scale_combo)
        mode_form.addRow("", self._scale_sample)
        # The typeface (gui/style/ui_font): the one the program ships, or the
        # computer's own. GuildDraw has the same setting.
        from guildmodel.gui.style import ui_font
        self._font_combo = QComboBox()
        self._font_combo.addItem(
            f"{ui_font.FAMILY} (the same on every computer)", ui_font.BUNDLED)
        self._font_combo.addItem("This computer's own", ui_font.SYSTEM)
        self._font_combo.setCurrentIndex(
            0 if ui_font.wants_bundled(prefs.get(ui_font.PREF_KEY)) else 1)
        self._font_combo.setToolTip(
            "The face the whole interface is drawn in.\n"
            "Noto Sans comes with the program, so GuildModel and GuildDraw look\n"
            "the same on Windows, macOS and Linux. If it does not read well on\n"
            "your screen, choose this computer's own.")
        mode_form.addRow("Typeface:", self._font_combo)
        ap_lay.addWidget(mode_box)

        # Viewport preset — GuildDraw's canvas themes, shared verbatim so the
        # two apps feel like one product (theme.VIEWPORT_PRESETS).
        vp = prefs.get("viewport") or {}
        vp_box = QGroupBox("Viewport")
        vp_form = QFormLayout(vp_box)
        self._vp_choices = [
            ("auto",      "Follow UI theme"),
            ("parchment", "Parchment"),
            ("dimmed",    "Dimmed"),
            ("blueprint", "Blueprint"),
            ("matte",     "Matte Dark"),
            ("white",     "Plain White"),
            ("custom",    "Custom…"),
        ]
        self._vp_combo = QComboBox()
        for _key, label in self._vp_choices:
            self._vp_combo.addItem(label)
        cur_preset = vp.get("preset", "auto")
        self._vp_combo.setCurrentIndex(next(
            (i for i, (k, _l) in enumerate(self._vp_choices) if k == cur_preset),
            0))
        self._vp_combo.setToolTip(
            "Backdrop + drawing ink for the 2D canvases and the 3D viewport,\n"
            "independent of the UI mode. Follow UI theme = parchment in light\n"
            "mode, matte in dark mode.")
        self._vp_combo.currentIndexChanged.connect(self._on_vp_preset_changed)
        vp_form.addRow("Canvas preset:", self._vp_combo)

        self._vp_custom_color = vp.get("custom_bg") or "#faf6ee"
        self._vp_color_btn = QPushButton("Canvas color…")
        self._vp_color_btn.setToolTip(
            "Custom canvas color; drawing ink is derived automatically.")
        self._vp_color_btn.clicked.connect(self._pick_vp_color)
        self._vp_color_btn.setEnabled(cur_preset == "custom")
        self._update_vp_swatch()
        vp_form.addRow("Custom:", self._vp_color_btn)
        ap_lay.addWidget(vp_box)

        # 3D render — light rig + key-light direction/strength + part color.
        r3 = prefs.get("render3d") or {}
        r3_box = QGroupBox("3D render")
        r3_form = QFormLayout(r3_box)
        self._rig_choices = [
            ("studio",      "Studio (soft, default)"),
            ("directional", "Directional (dramatic)"),
            ("flat",        "Flat (no shading)"),
        ]
        self._rig_combo = QComboBox()
        for _key, label in self._rig_choices:
            self._rig_combo.addItem(label)
        cur_rig = r3.get("rig", "studio")
        self._rig_combo.setCurrentIndex(next(
            (i for i, (k, _l) in enumerate(self._rig_choices) if k == cur_rig),
            0))
        self._rig_combo.setToolTip(
            "Studio adds a movable key light over VTK's soft light kit;\n"
            "Directional keeps only the key light, for strong relief-reading\n"
            "shadows; Flat renders unshaded silhouettes.")
        self._rig_combo.currentIndexChanged.connect(self._on_rig_changed)
        r3_form.addRow("Light rig:", self._rig_combo)

        def _slider(lo: int, hi: int, val: float, fmt, tip: str):
            row = QWidget()
            lay = QHBoxLayout(row)
            lay.setContentsMargins(0, 0, 0, 0)
            lay.setSpacing(8)
            s = QSlider(Qt.Orientation.Horizontal)
            s.setRange(lo, hi)
            s.setValue(int(round(val)))
            s.setToolTip(tip)
            lbl = QLabel(fmt(s.value()))
            lbl.setMinimumWidth(44)
            s.valueChanged.connect(lambda v, f=fmt, l=lbl: l.setText(f(v)))
            lay.addWidget(s, 1)
            lay.addWidget(lbl)
            return row, s

        az_row, self._light_az = _slider(
            -180, 180, float(r3.get("azimuth_deg", -27.0)),
            lambda v: f"{v}°",
            "Where the key light stands around the part\n"
            "(0° = from the right, +X; 90° = from the back).")
        el_row, self._light_el = _slider(
            5, 90, float(r3.get("elevation_deg", 61.0)),
            lambda v: f"{v}°",
            "How high the key light sits above the table (90° = overhead).")
        in_row, self._light_in = _slider(
            0, 200, float(r3.get("intensity", 0.8)) * 100.0,
            lambda v: f"{v}%",
            "Key-light strength (the shipped default is 80%).")
        r3_form.addRow("Light direction:", az_row)
        r3_form.addRow("Light height:", el_row)
        r3_form.addRow("Light intensity:", in_row)

        self._model_color = str(r3.get("model_color") or "")
        self._model_color_btn = QPushButton("Model color…")
        self._model_color_btn.setToolTip(
            "Surface color of the 3D part (default: the theme's amber\n"
            "acetate look).")
        self._model_color_btn.clicked.connect(self._pick_model_color)
        mc_reset = QPushButton("Default")
        mc_reset.setToolTip("Back to the theme's amber part color.")
        mc_reset.clicked.connect(self._reset_model_color)
        mc_row = QWidget()
        mc_lay = QHBoxLayout(mc_row)
        mc_lay.setContentsMargins(0, 0, 0, 0)
        mc_lay.setSpacing(8)
        mc_lay.addWidget(self._model_color_btn, 1)
        mc_lay.addWidget(mc_reset)
        self._update_model_swatch()
        r3_form.addRow("Model color:", mc_row)
        ap_lay.addWidget(r3_box)
        self._on_rig_changed(self._rig_combo.currentIndex())

        # Toolpath overlay palette (M7.11 overlay colors)
        tp_box = QGroupBox("Toolpath overlay")
        tp_form = QFormLayout(tp_box)
        self._tp_choices = [
            ("vivid", "Vivid (default)"),
            ("soft",  "Soft"),
            ("bold",  "Bold"),
            ("mono",  "Monochrome blue"),
        ]
        self._tp_combo = QComboBox()
        self._tp_combo.setIconSize(QSize(64, 12))
        for key, label in self._tp_choices:
            self._tp_combo.addItem(
                self._palette_icon(theme.TOOLPATH_PALETTES[key]), label)
        cur_tp = prefs.get("toolpath_palette", "vivid")
        self._tp_combo.setCurrentIndex(next(
            (i for i, (k, _l) in enumerate(self._tp_choices) if k == cur_tp),
            0))
        self._tp_combo.setToolTip(
            "Color set cycled across a program's operations on the 2D\n"
            "toolpath overlay.")
        tp_form.addRow("Path colors:", self._tp_combo)
        ap_lay.addWidget(tp_box)

        # 2D-canvas grid (GuildDraw parity). Shipped values = the historical
        # 10 mm dotted grid, plus a heavier major line every 5th.
        gr = prefs.get("grid") or {}
        grid_box = QGroupBox("Grid  (2D canvas)")
        grid_form = QFormLayout(grid_box)
        self._grid_visible = QCheckBox("Show grid")
        self._grid_visible.setChecked(bool(gr.get("visible", True)))
        grid_form.addRow(self._grid_visible)
        self._grid_spacing = QDoubleSpinBox()
        self._grid_spacing.setRange(0.5, 100.0)
        self._grid_spacing.setSingleStep(0.5)
        self._grid_spacing.setDecimals(1)
        self._grid_spacing.setSuffix(" mm")
        self._grid_spacing.setValue(float(gr.get("spacing_mm", 10.0)))
        self._grid_spacing.setToolTip("Grid line spacing on the design canvas.")
        grid_form.addRow("Spacing:", self._grid_spacing)
        self._grid_major = QSpinBox()
        self._grid_major.setRange(1, 20)
        self._grid_major.setValue(int(gr.get("major_every", 5)))
        self._grid_major.setToolTip(
            "Every Nth line is drawn heavier (a major division).\n"
            "1 = a uniform grid with no major lines.")
        grid_form.addRow("Major every:", self._grid_major)
        self._grid_width = QDoubleSpinBox()
        self._grid_width.setRange(0.5, 4.0)
        self._grid_width.setSingleStep(0.5)
        self._grid_width.setDecimals(1)
        self._grid_width.setSuffix(" px")
        self._grid_width.setValue(float(gr.get("major_width_px", 1.0)))
        self._grid_width.setToolTip("Line weight of the major grid lines (screen pixels).")
        grid_form.addRow("Major width:", self._grid_width)
        # Grid line colors: "" = follow the theme (mirrors the model-color swatch).
        self._grid_minor_color = str(gr.get("minor_color") or "")
        self._grid_major_color = str(gr.get("major_color") or "")
        self._grid_minor_btn = QPushButton("Minor color…")
        self._grid_minor_btn.clicked.connect(lambda: self._pick_grid_color("minor"))
        self._grid_major_btn = QPushButton("Major color…")
        self._grid_major_btn.clicked.connect(lambda: self._pick_grid_color("major"))
        grid_reset = QPushButton("Theme default")
        grid_reset.setToolTip("Clear both grid color overrides — the grid "
                              "follows the theme again.")
        grid_reset.clicked.connect(self._reset_grid_colors)
        grid_colors_row = QWidget()
        gc_lay = QHBoxLayout(grid_colors_row)
        gc_lay.setContentsMargins(0, 0, 0, 0)
        gc_lay.setSpacing(6)
        gc_lay.addWidget(self._grid_minor_btn)
        gc_lay.addWidget(self._grid_major_btn)
        gc_lay.addWidget(grid_reset)
        gc_lay.addStretch()
        grid_form.addRow("Colors:", grid_colors_row)
        self._update_grid_swatches()
        ap_lay.addWidget(grid_box)

        ap_lay.addStretch()

    @staticmethod
    def _palette_icon(colors: list[str]) -> QIcon:
        pm = QPixmap(64, 12)
        pm.fill(Qt.GlobalColor.transparent)
        p = QPainter(pm)
        w = 64 // len(colors)
        for i, c in enumerate(colors):
            p.fillRect(i * w, 0, w, 12, QColor(c))
        p.end()
        return QIcon(pm)

    def _on_vp_preset_changed(self, idx: int) -> None:
        self._vp_color_btn.setEnabled(self._vp_choices[idx][0] == "custom")

    def _pick_vp_color(self) -> None:
        c = QColorDialog.getColor(QColor(self._vp_custom_color), self,
                                  "Canvas color")
        if c.isValid():
            self._vp_custom_color = c.name()
            self._update_vp_swatch()

    def _update_vp_swatch(self) -> None:
        pm = QPixmap(16, 16)
        pm.fill(QColor(self._vp_custom_color))
        self._vp_color_btn.setIcon(QIcon(pm))

    def _on_rig_changed(self, idx: int) -> None:
        lit = self._rig_choices[idx][0] != "flat"
        for s in (self._light_az, self._light_el, self._light_in):
            s.setEnabled(lit)

    def _pick_model_color(self) -> None:
        current = self._model_color or theme.LIGHT.mesh_surface
        c = QColorDialog.getColor(QColor(current), self, "Model surface color")
        if c.isValid():
            self._model_color = c.name()
            self._update_model_swatch()

    def _reset_model_color(self) -> None:
        self._model_color = ""
        self._update_model_swatch()

    def _update_model_swatch(self) -> None:
        pm = QPixmap(16, 16)
        pm.fill(QColor(self._model_color or theme.LIGHT.mesh_surface))
        self._model_color_btn.setIcon(QIcon(pm))

    # ── Grid colors (Appearance ▸ Grid) ──────────────────────────────────

    def _pick_grid_color(self, which: str) -> None:
        current = (self._grid_minor_color if which == "minor"
                   else self._grid_major_color) or theme.LIGHT.grid
        c = QColorDialog.getColor(QColor(current), self,
                                  f"Grid {which} color")
        if not c.isValid():
            return
        if which == "minor":
            self._grid_minor_color = c.name()
        else:
            self._grid_major_color = c.name()
        self._update_grid_swatches()

    def _reset_grid_colors(self) -> None:
        self._grid_minor_color = ""
        self._grid_major_color = ""
        self._update_grid_swatches()

    def _update_grid_swatches(self) -> None:
        for color, btn in ((self._grid_minor_color, self._grid_minor_btn),
                           (self._grid_major_color, self._grid_major_btn)):
            pm = QPixmap(16, 16)
            pm.fill(QColor(color or theme.LIGHT.grid))
            btn.setIcon(QIcon(pm))

    # ── Layers tab (per-layer color overrides — GuildDraw parity) ────────

    def _build_layers_tab(self, tabs, prefs: dict) -> None:
        from guildmodel.core.layers import LAYER_STYLES
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(scroll.Shape.NoFrame)
        inner = QWidget()
        lay = QVBoxLayout(inner)
        lay.setSpacing(10)
        lay.setContentsMargins(16, 16, 16, 8)
        scroll.setWidget(inner)
        tabs.addTab(scroll, "Layers")

        note = QLabel(
            "Drawing color per design layer, for each UI mode. Reset returns "
            "a layer to the shipped color. With a pinned viewport preset the "
            "override matching the backdrop's brightness applies.")
        note.setWordWrap(True)
        lay.addWidget(note)

        # {layer: {"light": "#rrggbb"|"", "dark": ...}} — only real overrides
        # survive into to_prefs().
        self._layer_colors: dict[str, dict] = {}
        for layer, cfg in (prefs.get("layer_colors") or {}).items():
            if isinstance(cfg, dict) and (cfg.get("light") or cfg.get("dark")):
                self._layer_colors[layer] = {"light": cfg.get("light") or "",
                                             "dark": cfg.get("dark") or ""}

        grp = QGroupBox("Layer colors")
        form = QFormLayout(grp)
        self._layer_btns: dict[tuple[str, str], QPushButton] = {}
        for layer in LAYER_STYLES:
            row = QWidget()
            h = QHBoxLayout(row)
            h.setContentsMargins(0, 0, 0, 0)
            h.setSpacing(6)
            for mode, label in (("light", "Light…"), ("dark", "Dark…")):
                btn = QPushButton(label)
                btn.clicked.connect(
                    lambda _=False, l=layer, m=mode: self._pick_layer_color(l, m))
                self._layer_btns[(layer, mode)] = btn
                h.addWidget(btn)
            reset = QPushButton("Reset")
            reset.setToolTip("Back to the shipped color in both modes.")
            reset.clicked.connect(
                lambda _=False, l=layer: self._reset_layer_color(l))
            h.addWidget(reset)
            h.addStretch()
            form.addRow(f"{layer}:", row)
            self._update_layer_swatches(layer)
        lay.addWidget(grp)
        lay.addStretch()

    def _layer_swatch_color(self, layer: str, mode: str) -> str:
        """The color the swatch shows: the pending override for that mode, or
        the shipped per-mode color (raw — the dialog edits per-mode values)."""
        ov = (self._layer_colors.get(layer) or {}).get(mode) or ""
        if ov:
            return ov
        from guildmodel.core.layers import LAYER_STYLES
        return theme.layer_color(LAYER_STYLES[layer][0], mode == "dark")

    def _pick_layer_color(self, layer: str, mode: str) -> None:
        c = QColorDialog.getColor(
            QColor(self._layer_swatch_color(layer, mode)), self,
            f"{layer} color ({mode} mode)")
        if not c.isValid():
            return
        self._layer_colors.setdefault(layer, {"light": "", "dark": ""})[mode] = c.name()
        self._update_layer_swatches(layer)

    def _reset_layer_color(self, layer: str) -> None:
        self._layer_colors.pop(layer, None)
        self._update_layer_swatches(layer)

    def _update_layer_swatches(self, layer: str) -> None:
        for mode in ("light", "dark"):
            pm = QPixmap(16, 16)
            pm.fill(QColor(self._layer_swatch_color(layer, mode)))
            self._layer_btns[(layer, mode)].setIcon(QIcon(pm))

    # ── Hotkeys tab (rebindable shortcuts, M7.15) ─────────────────────────

    def _build_hotkeys_tab(self, tabs) -> None:
        from PySide6.QtWidgets import QKeySequenceEdit
        from PySide6.QtGui import QKeySequence
        from guildmodel.gui.shortcuts import effective_shortcuts

        outer = QWidget()
        col = QVBoxLayout(outer)
        col.setContentsMargins(16, 16, 16, 8)
        col.setSpacing(8)
        hint = QLabel(
            "Rebind keyboard shortcuts. Click a cell and press the new combination; "
            "↺ resets one binding.")
        hint.setWordWrap(True)          # unwrapped, this line set the dialog's width
        col.addWidget(hint)

        eff = effective_shortcuts(self._action_specs, self._hotkey_overrides)
        table = QTableWidget(len(self._action_specs), 3)
        table.setHorizontalHeaderLabels(["Action", "Shortcut", ""])
        table.verticalHeader().setVisible(False)
        table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        table.horizontalHeader().setStretchLastSection(False)
        table.setColumnWidth(0, 220)
        table.setColumnWidth(1, 160)
        table.setColumnWidth(2, 36)

        for i, spec in enumerate(self._action_specs):
            name = QTableWidgetItem(spec.label)
            name.setFlags(Qt.ItemFlag.ItemIsEnabled)
            table.setItem(i, 0, name)
            edit = QKeySequenceEdit(QKeySequence(eff[spec.key]))
            try:
                edit.setMaximumSequenceLength(1)      # single shortcut, not a chord chain
            except AttributeError:
                pass
            edit.keySequenceChanged.connect(self._check_hotkey_conflicts)
            table.setCellWidget(i, 1, edit)
            rb = QPushButton("↺")
            rb.setToolTip(f"Reset to default ({spec.default_shortcut or 'none'})")
            rb.setFixedWidth(30)
            rb.clicked.connect(
                lambda _=False, e=edit, d=spec.default_shortcut: (
                    e.setKeySequence(QKeySequence(d)), self._check_hotkey_conflicts()))
            table.setCellWidget(i, 2, rb)
            self._hotkey_rows.append((spec.key, spec.default_shortcut, edit))
        col.addWidget(table, 1)

        self._hotkey_conflict_lbl = QLabel("")
        self._hotkey_conflict_lbl.setWordWrap(True)
        col.addWidget(self._hotkey_conflict_lbl)

        reset_all = QPushButton("Reset all shortcuts to defaults")
        reset_all.clicked.connect(self._reset_all_hotkeys)
        col.addWidget(reset_all, 0, Qt.AlignmentFlag.AlignLeft)

        tabs.addTab(self._scrolled(outer), "Hotkeys")
        self._check_hotkey_conflicts()

    def _check_hotkey_conflicts(self) -> dict:
        """Duplicate bindings, and a binding on a reserved built-in (Quit,
        Preferences): Qt fires neither action on an ambiguous key, so OK is
        held until the maker resolves it."""
        from PySide6.QtGui import QKeySequence
        from guildmodel.gui.shortcuts import find_conflicts
        bindings = {
            key: e.keySequence().toString(QKeySequence.SequenceFormat.PortableText)
            for key, _d, e in self._hotkey_rows}
        labels = {s.key: s.label for s in self._action_specs}
        conflicts = find_conflicts(bindings)
        if conflicts:
            parts = [f"{sc} — {', '.join(labels.get(k, k) for k in keys)}"
                     for sc, keys in conflicts.items()]
            self._hotkey_conflict_lbl.setText(
                "⚠ Duplicate shortcuts (OK is held until they are resolved): "
                + "; ".join(parts))
            self._hotkey_conflict_lbl.setStyleSheet("color: #c0392b; font-weight: 600;")
        else:
            self._hotkey_conflict_lbl.setText("")
        ok = getattr(self, "_ok_btn", None)
        if ok is not None:
            ok.setEnabled(not conflicts)
        return conflicts

    def _reset_all_hotkeys(self) -> None:
        from PySide6.QtGui import QKeySequence
        for (_key, default, edit) in self._hotkey_rows:
            edit.setKeySequence(QKeySequence(default))
        self._check_hotkey_conflicts()

    def hotkey_overrides(self) -> dict:
        """Collect only genuine overrides (a binding that differs from its default)."""
        from PySide6.QtGui import QKeySequence
        out: dict = {}
        for (key, default, edit) in self._hotkey_rows:
            cur = edit.keySequence().toString(QKeySequence.SequenceFormat.PortableText)
            if cur != default:
                out[key] = cur
        return out

    # ── Toolbar tab (which buttons show + their order, M7.15) ─────────────

    def _build_toolbar_tab(self, tabs) -> None:
        from guildmodel.gui.shortcuts import effective_toolbar
        spec_by_key = {s.key: s for s in self._action_specs}
        shown = effective_toolbar(self._action_specs, self._saved_toolbar)
        shown_set = set(shown)
        # checked (toolbar) items first in their order, then the rest in registry order
        ordered = shown + [s.key for s in self._action_specs if s.key not in shown_set]

        outer = QWidget()
        col = QVBoxLayout(outer)
        col.setContentsMargins(16, 16, 16, 8)
        col.setSpacing(8)
        hint = QLabel(
            "Choose which buttons appear on the toolbar and their order. Check to show; "
            "use ▲ / ▼ to reorder. Dividers between groups are added automatically.")
        hint.setWordWrap(True)          # unwrapped, this line set the dialog's width
        col.addWidget(hint)

        self._toolbar_list = QListWidget()
        for key in ordered:
            spec = spec_by_key[key]
            item = QListWidgetItem(f"{spec.label}   ·   {spec.group}")
            item.setData(Qt.ItemDataRole.UserRole, key)
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(Qt.CheckState.Checked if key in shown_set
                               else Qt.CheckState.Unchecked)
            self._toolbar_list.addItem(item)
        col.addWidget(self._toolbar_list, 1)

        row = QHBoxLayout()
        up = QPushButton("▲ Up")
        down = QPushButton("▼ Down")
        up.clicked.connect(lambda: self._move_toolbar_item(-1))
        down.clicked.connect(lambda: self._move_toolbar_item(1))
        reset = QPushButton("Reset toolbar to default")
        reset.clicked.connect(self._reset_toolbar)
        row.addWidget(up)
        row.addWidget(down)
        row.addStretch()
        row.addWidget(reset)
        col.addLayout(row)

        tabs.addTab(self._scrolled(outer), "Toolbar")

    def _move_toolbar_item(self, delta: int) -> None:
        lw = self._toolbar_list
        row = lw.currentRow()
        new = row + delta
        if row < 0 or not (0 <= new < lw.count()):
            return
        item = lw.takeItem(row)
        lw.insertItem(new, item)
        lw.setCurrentRow(new)

    def _reset_toolbar(self) -> None:
        lw = self._toolbar_list
        lw.clear()
        # default order: toolbar_default specs (in registry order), then the rest
        defaults = [s for s in self._action_specs if s.toolbar_default]
        rest = [s for s in self._action_specs if not s.toolbar_default]
        for spec in defaults + rest:
            item = QListWidgetItem(f"{spec.label}   ·   {spec.group}")
            item.setData(Qt.ItemDataRole.UserRole, spec.key)
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(Qt.CheckState.Checked if spec.toolbar_default
                               else Qt.CheckState.Unchecked)
            lw.addItem(item)

    def toolbar_order(self) -> list:
        """The checked action keys in list order; [] when it equals the shipped
        default (so a future default change still reaches unchanged users)."""
        lw = self._toolbar_list
        out = []
        for i in range(lw.count()):
            item = lw.item(i)
            if item.checkState() == Qt.CheckState.Checked:
                out.append(item.data(Qt.ItemDataRole.UserRole))
        default = [s.key for s in self._action_specs if s.toolbar_default]
        return [] if out == default else out

    # ── Materials tab (feeds/speeds/stepover/stepdown defaults) ───────────

    _MAT_FIELDS = [
        ("spindle_rpm", "Spindle", 0, 60000, 500, 0, " RPM"),
        ("feed_rate_mmpm", "Feed", 0, 10000, 50, 0, " mm/min"),
        ("plunge_rate_mmpm", "Plunge", 0, 5000, 25, 0, " mm/min"),
        ("relief_stepover_mm", "Relief stepover", 0.05, 3.0, 0.05, 2, " mm"),
        ("contour_stepdown_mm", "Contour stepdown", 0.1, 6.0, 0.1, 2, " mm"),
        ("rough_axial_stock_mm", "Rough axial stock", 0.0, 5.0, 0.1, 2, " mm"),
    ]

    def _build_materials_tab(self, tabs) -> None:
        from guildmodel.gui import material_store
        self._mat_widgets: dict = {}
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(scroll.Shape.NoFrame)
        inner = QWidget()
        lay = QVBoxLayout(inner)
        lay.setSpacing(12)
        lay.setContentsMargins(16, 16, 16, 8)
        scroll.setWidget(inner)
        tabs.addTab(scroll, "Materials")

        eff = material_store.effective()
        for name, vals in eff.items():
            box = QGroupBox(vals.get("display_name", name))
            form = QFormLayout(box)
            self._mat_widgets[name] = {}
            for key, label, lo, hi, step, dec, suffix in self._MAT_FIELDS:
                if key not in vals:
                    continue
                sb = QDoubleSpinBox()
                sb.setRange(lo, hi); sb.setSingleStep(step); sb.setDecimals(dec)
                sb.setSuffix(suffix); sb.setValue(float(vals[key]))
                form.addRow(label + ":", sb)
                self._mat_widgets[name][key] = sb
            reset = QPushButton("Reset to shipped")
            reset.clicked.connect(lambda _=False, n=name: self._reset_material(n))
            form.addRow(reset)
            lay.addWidget(box)
        lay.addStretch()

    def _reset_material(self, name: str) -> None:
        from guildmodel.gui import material_store
        material_store.reset_material(name)
        shipped = material_store.shipped_material(name)
        for key, sb in self._mat_widgets.get(name, {}).items():
            if key in shipped:
                sb.setValue(float(shipped[key]))

    def _save_materials(self) -> None:
        """Persist edited material values: store overrides that differ from
        shipped, drop overrides that now match shipped."""
        from guildmodel.gui import material_store
        for name, widgets in getattr(self, "_mat_widgets", {}).items():
            shipped = material_store.shipped_material(name)
            values = {k: sb.value() for k, sb in widgets.items()}
            differs = any(abs(values[k] - float(shipped.get(k, values[k]))) > 1e-6
                          for k in values)
            if differs:
                material_store.save_override(name, values)
            else:
                material_store.reset_material(name)

    # ── Tools tab (the editable tool library, BUILDPLAN M7.8) ─────────────

    # (field, label, kind, lo, hi, step, dec, suffix); kind: int | float | feed
    _TOOL_FIELDS = [
        ("diameter_mm", "Diameter", "float", 0.05, 25.0, 0.05, 3, " mm"),
        ("corner_radius_mm", "Corner radius (toroid)", "float", 0.0, 12.0, 0.05, 3, " mm"),
        ("included_angle_deg", "Included angle (V-bit)", "float", 0.0, 180.0, 1.0, 1, "°"),
        ("flutes", "Flutes", "int", 1, 8, 1, 0, ""),
        ("flute_length_mm", "Flute length", "float", 0.0, 80.0, 0.5, 2, " mm"),
        ("shank_diameter_mm", "Shank diameter", "float", 0.0, 12.0, 0.5, 2, " mm"),
        ("number", "Tool number (0 = auto)", "int", 0, 99, 1, 0, ""),
        ("feed_rate_mmpm", "Feed (0 = material)", "feed", 0.0, 10000.0, 50.0, 0, " mm/min"),
        ("plunge_rate_mmpm", "Plunge (0 = material)", "feed", 0.0, 5000.0, 25.0, 0, " mm/min"),
        ("spindle_rpm", "Spindle (0 = material)", "feed", 0.0, 60000.0, 500.0, 0, " RPM"),
        ("max_doc_mm", "Max DOC (0 = material)", "feed", 0.0, 10.0, 0.1, 2, " mm"),
    ]
    _TOOL_FEED_KEYS = ("feed_rate_mmpm", "plunge_rate_mmpm", "spindle_rpm", "max_doc_mm")

    def _build_tools_tab(self, tabs) -> None:
        from guildmodel.gui import tool_store
        from guildmodel.core.cam.tooling import TOOL_TYPES
        # staged working copy (name → ToolSpec); committed to the user library on OK.
        self._tool_working = {n: tool_store.spec(n) for n in tool_store.names()}
        # A custom tool's Id can be changed (2.3.2). `_tool_origin` is each
        # staged id's id when the dialog opened, so OK can say what was renamed;
        # `_tool_auto_id` holds the tools added in this sitting whose Id still
        # follows their Name, until the maker types an Id.
        self._tool_origin = {n: n for n in self._tool_working}
        self._tool_auto_id: set = set()

        outer = QWidget()
        col = QVBoxLayout(outer)
        col.setContentsMargins(16, 16, 16, 8)
        col.setSpacing(8)
        tabs.addTab(self._scrolled(outer), "Tools")

        hint = QLabel("Your tool library. Add, edit, or remove tools here — no file "
                      "editing needed. Shipped tools can be reset; share a set with "
                      "Import / Export. The Id is the name the Cut tab's tool lists "
                      "show; a tool you added takes its Id from its Name, or type one.")
        hint.setWordWrap(True)
        hint.setObjectName("mutedSmallLabel")
        col.addWidget(hint)

        split = QSplitter()
        col.addWidget(split, 1)

        self._tool_list = QListWidget()
        self._tool_list.setMinimumWidth(170)
        self._tool_list.currentRowChanged.connect(self._on_tool_selected)
        split.addWidget(self._tool_list)

        form_host = QWidget()
        fl = QFormLayout(form_host)
        self._tw: dict = {}
        self._tw_name = _CommitEdit()        # Enter takes the Id; OK is a click
        self._tw_name.setToolTip(
            "The name every tool list shows, and what a project stores. A tool "
            "you added can be given another: type it here (lower case, digits "
            "and underscores; anything else becomes an underscore). The open "
            "project follows, and a project saved under the old Id still finds "
            "the tool. A shipped tool keeps its Id.")
        self._tw_name.editingFinished.connect(self._on_tool_id_edited)
        fl.addRow("Id:", self._tw_name)
        self._tw_id_note = QLabel("")
        self._tw_id_note.setObjectName("mutedSmallLabel")
        self._tw_id_note.setWordWrap(True)
        self._tw_id_note.setVisible(False)
        fl.addRow("", self._tw_id_note)
        self._tw_display = QLineEdit()
        self._tw_display.textEdited.connect(self._on_tool_field_changed)
        fl.addRow("Name:", self._tw_display)
        self._tw_type = QComboBox()
        self._tw_type.addItems(TOOL_TYPES)
        self._tw_type.currentIndexChanged.connect(self._on_tool_field_changed)
        fl.addRow("Type:", self._tw_type)
        for key, label, kind, lo, hi, step, dec, suffix in self._TOOL_FIELDS:
            if kind == "int":
                sb = QSpinBox()
                sb.setRange(int(lo), int(hi))
                sb.setSingleStep(int(step))
            else:
                sb = QDoubleSpinBox()
                sb.setRange(lo, hi)
                sb.setSingleStep(step)
                sb.setDecimals(dec)
            if suffix:
                sb.setSuffix(suffix)
            sb.valueChanged.connect(self._on_tool_field_changed)
            fl.addRow(label + ":", sb)
            self._tw[key] = sb
        self._tw_notes = QLineEdit()
        self._tw_notes.textEdited.connect(self._on_tool_field_changed)
        fl.addRow("Notes:", self._tw_notes)
        split.addWidget(form_host)
        split.setStretchFactor(1, 1)

        from guildmodel.gui.widgets.tool_view import ToolView
        self._tool_view = ToolView()
        self._tool_view.set_dark_mode(self._dark_check.isChecked())
        split.addWidget(self._tool_view)

        row = QHBoxLayout()
        for label, slot in (("Add", self._on_tool_add),
                            ("Duplicate", self._on_tool_duplicate),
                            ("Delete", self._on_tool_delete),
                            ("Reset to shipped", self._on_tool_reset)):
            b = QPushButton(label)
            b.clicked.connect(slot)
            row.addWidget(b)
        col.addLayout(row)
        row2 = QHBoxLayout()
        imp = QPushButton("Import…")
        imp.clicked.connect(self._on_tool_import)
        exp = QPushButton("Export…")
        exp.clicked.connect(self._on_tool_export)
        row2.addWidget(imp)
        row2.addWidget(exp)
        row2.addStretch()
        col.addLayout(row2)

        self._refresh_tool_list()

    def _current_tool_name(self):
        it = self._tool_list.currentItem()
        return it.data(Qt.ItemDataRole.UserRole) if it else None

    def _refresh_tool_list(self, select: str | None = None) -> None:
        from guildmodel.gui import tool_store
        target = select or self._current_tool_name()
        self._tool_list.blockSignals(True)
        self._tool_list.clear()
        for name, spec in self._tool_working.items():
            tag = "" if tool_store.is_shipped(name) else "  (custom)"
            it = QListWidgetItem((spec.display_name or name) + tag)
            it.setData(Qt.ItemDataRole.UserRole, name)
            self._tool_list.addItem(it)
        self._tool_list.blockSignals(False)
        rows = {self._tool_list.item(i).data(Qt.ItemDataRole.UserRole): i
                for i in range(self._tool_list.count())}
        self._tool_list.setCurrentRow(rows.get(target, 0) if rows else -1)

    def _on_tool_selected(self, _row: int) -> None:
        name = self._current_tool_name()
        if name is None:
            return
        spec = self._tool_working[name]
        block = [self._tw_display, self._tw_type, self._tw_notes, *self._tw.values()]
        for w in block:
            w.blockSignals(True)
        from guildmodel.gui import tool_store
        self._tw_name.setText(name)
        self._tw_name.setReadOnly(tool_store.is_shipped(name))
        self._set_tool_id_note("")
        self._tw_display.setText(spec.display_name)
        self._tw_type.setCurrentText(spec.type)
        for key, sb in self._tw.items():
            val = getattr(spec, key)
            sb.setValue(float(val) if val is not None else 0.0)
        self._tw_notes.setText(spec.notes)
        for w in block:
            w.blockSignals(False)
        self._tool_view.set_spec(spec)

    def _on_tool_field_changed(self, *_a) -> None:
        from guildmodel.core.cam.tooling import ToolSpec
        from guildmodel.gui import tool_store
        name = self._current_tool_name()
        if name is None:
            return
        d = {"display_name": self._tw_display.text(),
             "type": self._tw_type.currentText(),
             "notes": self._tw_notes.text()}
        for key, sb in self._tw.items():
            d[key] = sb.value()
        for f in self._TOOL_FEED_KEYS:
            if not d.get(f):
                d[f] = None
        d["flutes"], d["number"] = int(d["flutes"]), int(d["number"])
        # The form's fields over the tool as it was, never the form alone: the
        # groove cutter's V and neck have no widget here, and rebuilding from
        # the form zeroed them on any edit (2.3.1: a Tool number typed in
        # flattened the lens-groove cutter, in the view and in the library).
        spec = ToolSpec.from_dict({**self._tool_working[name].model_dump(), **d})
        self._tool_working[name] = spec
        self._tool_view.set_spec(spec)
        it = self._tool_list.currentItem()
        if it is not None:
            tag = "" if tool_store.is_shipped(name) else "  (custom)"
            it.setText((d["display_name"] or name) + tag)
        if name in self._tool_auto_id:
            # A tool added in this sitting: its Id follows its Name as typed,
            # so the tool lists never show "new_tool" for a tool that was
            # named. The Id the maker types ends the following.
            want = self._unique_tool_key(d["display_name"], own=name)
            if want != name:
                self._rekey_tool(name, want)

    def _unique_tool_key(self, base: str, own: str | None = None) -> str:
        """An unused Id from `base`; `own` is the Id the tool has now, which
        it may keep."""
        from guildmodel.core.cam.tooling import slug_tool_id
        from guildmodel.gui import tool_store
        slug = slug_tool_id(base) or "tool"
        key, i = slug, 2
        while key != own and (self._tool_id_owner(key, own) is not None
                              or tool_store.is_shipped(key)):
            key, i = f"{slug}_{i}", i + 1
        return key

    def _tool_id_owner(self, key: str, own: str | None = None) -> str | None:
        """The staged tool, other than `own`, that the Id `key` belongs to:
        the tool of that Id, or the one that went by it (its `formerly`, or
        its Id when this dialog opened). A project saved under an old Id
        finds its tool through it, so an old Id is never handed to another
        tool: `new_tool` renamed and then Add clicked gave a second
        `new_tool`, and an older project cut with it (2.3.2 sweep). A tool
        may take its own old Id back, and a deleted tool frees its Ids."""
        if key != own and key in self._tool_working:
            return key
        for name, spec in self._tool_working.items():
            if name != own and (key in spec.formerly
                                or self._tool_origin.get(name) == key):
                return name
        return None

    def _set_tool_id_note(self, text: str) -> None:
        self._tw_id_note.setText(text)
        self._tw_id_note.setVisible(bool(text))

    def _rekey_tool(self, old: str, new: str) -> None:
        """Give the staged tool `old` the Id `new`, in its place in the list."""
        self._tool_working = {(new if k == old else k): v
                              for k, v in self._tool_working.items()}
        if old in self._tool_origin:
            self._tool_origin[new] = self._tool_origin.pop(old)
        if old in self._tool_auto_id:
            self._tool_auto_id.discard(old)
            self._tool_auto_id.add(new)
        for i in range(self._tool_list.count()):
            it = self._tool_list.item(i)
            if it.data(Qt.ItemDataRole.UserRole) == old:
                it.setData(Qt.ItemDataRole.UserRole, new)
                it.setText((self._tool_working[new].display_name or new) + "  (custom)")
        if self._current_tool_name() == new:
            self._tw_name.setText(new)

    def _on_tool_id_edited(self) -> None:
        """The Id field, on Enter or on leaving it: a custom tool takes the
        Id typed, made into an id's form; one in use is refused and said."""
        from guildmodel.core.cam.tooling import slug_tool_id
        from guildmodel.gui import tool_store
        name = self._current_tool_name()
        if name is None:
            return
        typed = self._tw_name.text()
        if typed == name and not self._tw_name.isModified():
            # in and out with nothing typed is no edit: the Id keeps
            # following the Name, and an Id written before the rule keeps
            # its form (the 2.3.2 sweep)
            return
        want = slug_tool_id(typed)
        if tool_store.is_shipped(name) or want == name:
            self._tw_name.setText(name)
            if want == name:
                self._tool_auto_id.discard(name)   # the maker confirmed this Id
                self._set_tool_id_note("")
            return
        if not want:
            self._tw_name.setText(name)
            self._set_tool_id_note("An Id needs a letter or a digit.")
            return
        owner = self._tool_id_owner(want, own=name)
        if owner is not None or tool_store.is_shipped(want):
            self._tw_name.setText(name)
            if owner is not None and owner != want:
                self._set_tool_id_note(
                    f"{want} was the Id of {owner}; older projects still "
                    f"find that tool by it.")
            else:
                self._set_tool_id_note(f"{want} is another tool's Id.")
            return
        self._tool_auto_id.discard(name)
        self._rekey_tool(name, want)
        self._set_tool_id_note("" if want == typed else f"Written as {want}.")

    def tool_renames(self) -> dict:
        """Old Id -> new Id for the library's tools renamed in this sitting
        (a tool added and renamed in one sitting was never anyone's old Id).
        An old Id that names a tool again, one imported since, is that
        tool's: a project naming it keeps it."""
        return {old: new for new, old in self._tool_origin.items()
                if old != new and new in self._tool_working
                and old not in self._tool_working}

    def _on_tool_add(self) -> None:
        from guildmodel.core.cam.tooling import ToolSpec
        key = self._unique_tool_key("new tool")
        self._tool_working[key] = ToolSpec(display_name="New Tool", type="flat",
                                           diameter_mm=3.0, flutes=2)
        self._tool_auto_id.add(key)
        self._refresh_tool_list(select=key)
        # The name is the first thing to give it: selected, ready to type over.
        self._tw_display.setFocus()
        self._tw_display.selectAll()

    def _on_tool_duplicate(self) -> None:
        name = self._current_tool_name()
        if name is None:
            return
        src = self._tool_working[name]
        label = src.display_name or name
        key = self._unique_tool_key(label + " copy")
        self._tool_working[key] = src.model_copy(
            update={"display_name": label + " (copy)", "number": 0, "formerly": []})
        self._tool_auto_id.add(key)
        self._refresh_tool_list(select=key)

    def _on_tool_delete(self) -> None:
        name = self._current_tool_name()
        if name is None:
            return
        del self._tool_working[name]
        self._tool_origin.pop(name, None)
        self._tool_auto_id.discard(name)
        self._refresh_tool_list()

    def _on_tool_reset(self) -> None:
        from guildmodel.core.cam.tooling import ToolSpec
        from guildmodel.gui import tool_store
        name = self._current_tool_name()
        if name is None or not tool_store.is_shipped(name):
            return
        self._tool_working[name] = ToolSpec.from_dict(tool_store.shipped_tool(name))
        self._refresh_tool_list(select=name)
        self._on_tool_selected(self._tool_list.currentRow())

    def _on_tool_export(self) -> None:
        import yaml
        path, _ = QFileDialog.getSaveFileName(
            self, "Export tool library", "tools.tools",
            "Tool library (*.tools *.yaml);;All files (*)")
        if not path:
            return
        data = {n: s.to_yaml() for n, s in self._tool_working.items()}
        try:
            Path(path).write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
        except Exception:
            QMessageBox.warning(self, "Export failed", "Could not write the library file.")

    def _on_tool_import(self) -> None:
        import yaml
        from guildmodel.core.cam.tooling import ToolSpec
        path, _ = QFileDialog.getOpenFileName(
            self, "Import tool library", "",
            "Tool library (*.tools *.yaml);;All files (*)")
        if not path:
            return
        try:
            incoming = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
        except Exception:
            QMessageBox.warning(self, "Import failed", "Could not read the library file.")
            return
        n = 0
        for name, vals in (incoming.items() if isinstance(incoming, dict) else ()):
            if not isinstance(vals, dict) or vals.get("_deleted"):
                continue
            self._tool_working[name] = ToolSpec.from_dict(vals)
            n += 1
        self._refresh_tool_list()
        QMessageBox.information(self, "Import tools",
                               f"Imported {n} tool(s). Click OK to keep them.")

    def _save_tools(self) -> None:
        """Commit the staged tool library to the user overrides (BUILDPLAN M7.8):
        write entries that differ from shipped, drop those that match (reset),
        tombstone shipped tools the user removed, omit deleted custom tools."""
        from guildmodel.gui import tool_store
        from guildmodel.core.cam.tooling import ToolSpec
        shipped = tool_store.shipped()
        new_user: dict = {}
        origin = getattr(self, "_tool_origin", {})
        for name, spec in getattr(self, "_tool_working", {}).items():
            # A renamed tool keeps the Ids it went by, so a project saved
            # under one still finds it; its present Id is never among them.
            was = [o for o in (*spec.formerly, origin.get(name)) if o and o != name]
            was = list(dict.fromkeys(was))
            if was != list(spec.formerly):
                spec = spec.model_copy(update={"formerly": was})
                self._tool_working[name] = spec
            target = spec.to_yaml()
            if name in shipped:
                if target != ToolSpec.from_dict(shipped[name]).to_yaml():
                    new_user[name] = target
            else:
                new_user[name] = target
        for name in shipped:
            if name not in self._tool_working:
                new_user[name] = {"_deleted": True}
        tool_store.replace_user(new_user)

    def _on_scale_preview(self, index: int) -> None:
        """Resize the sample label to the chosen scale — live, dialog-local."""
        from guildmodel.gui import hidpi
        key = self._scale_choices[index][0]
        if key == "auto":
            app = QApplication.instance()
            scale = hidpi.ui_scale(app.primaryScreen() if app else None, {})
        else:
            scale = float(key)
        font = self._scale_sample.font()
        font.setPointSizeF(self._scale_base_pt * scale)
        self._scale_sample.setFont(font)

    def _accept(self) -> None:
        if hasattr(self, "_hotkey_rows") and self._check_hotkey_conflicts():
            return                            # the label says which; the button is held
        self._save_materials()
        self._save_tools()
        self.accept()

    def _browse_out_dir(self) -> None:
        d = QFileDialog.getExistingDirectory(
            self, "Default output folder", self._out_dir.text()
        )
        if d:
            self._out_dir.setText(d)

    def _draft_prefs(self) -> dict:
        from guildmodel.core.project.schema import BlueprintSettings, DraftHinge
        from guildmodel.gui.widgets.blueprint_widgets import sparse_dump
        side, splay, hinge = self._draft_defaults.values()
        bp = self._blueprint_defaults.settings()
        return {
            "angle_of_side_deg": round(side, 2),
            "splay_deg": round(splay, 2),
            "hinge": sparse_dump(hinge, DraftHinge()),
            "blueprint": sparse_dump(bp, BlueprintSettings()),
        }

    def to_prefs(self) -> dict:
        scale_key = self._scale_choices[self._scale_combo.currentIndex()][0]
        out = {
            "dark_mode": self._dark_check.isChecked(),
            "ui_scale": scale_key if scale_key == "auto" else float(scale_key),
            "ui_font": self._font_combo.currentData(),
            "show_log_on_start": self._log_check.isChecked(),
            "build_on_open": self._build_open_check.isChecked(),
            "wheel_delay_s": round(self._wheel_delay.value(), 2),
            "model_kernel": self._model_kernel_combo.currentData(),
            "preview_resolution_mm": round(self._preview_res.value(), 2),
            "export_resolution_mm": round(self._export_res.value(), 2),
            "last_output_dir": self._out_dir.text(),
            # Parts tab: the shop defaults, sparse against the schema.
            "part_defaults": self._parts_page.to_prefs(),
            # General ▸ Forming (2.3)
            "forming": {
                "tooling_index": round(self._tooling_index.value(), 3),
                "sheet_thickness_mm": round(self._sheet_thickness.value(), 2),
                "neutral_fraction": round(self._neutral_fraction.value(), 3),
            },
            # Blueprint (2.3): sparse against the schema, as the parts are
            "draft": self._draft_prefs(),
            # Appearance tab (viewport preset / 3D light rig / path palette)
            "viewport": {
                "preset": self._vp_choices[self._vp_combo.currentIndex()][0],
                "custom_bg": self._vp_custom_color,
            },
            "render3d": {
                "rig": self._rig_choices[self._rig_combo.currentIndex()][0],
                "azimuth_deg": float(self._light_az.value()),
                "elevation_deg": float(self._light_el.value()),
                "intensity": round(self._light_in.value() / 100.0, 2),
                "model_color": self._model_color,
            },
            "toolpath_palette": self._tp_choices[self._tp_combo.currentIndex()][0],
            "grid": {
                "visible": self._grid_visible.isChecked(),
                "spacing_mm": round(self._grid_spacing.value(), 1),
                "major_every": int(self._grid_major.value()),
                "minor_color": self._grid_minor_color,
                "major_color": self._grid_major_color,
                "major_width_px": round(self._grid_width.value(), 1),
            },
            # Only genuine overrides persist (an all-"" entry is a reset).
            "layer_colors": {k: dict(v) for k, v in self._layer_colors.items()
                             if (v.get("light") or v.get("dark"))},
        }
        for key, cb in self._prompt_checks.items():   # General ▸ Prompts
            out[key] = cb.isChecked()
        if self._hotkey_rows:                     # M7.15 — only genuine overrides
            out["hotkeys"] = self.hotkey_overrides()
        if self._toolbar_list is not None:        # M7.15 — [] = default toolbar
            out["toolbar"] = self.toolbar_order()
        return out


# ------------------------------------------------------------------ main window

class MainWindow(QMainWindow):
    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle("GuildModel  —  Frame CAM")
        self.setMinimumSize(1200, 780)

        # Unsaved-changes tracking (GuildDraw pattern): _dirty drives the title
        # star, the close/open guards, and the autosave timer. _restoring > 0
        # suppresses _mark_dirty during programmatic restores (startup prefs,
        # project open, component-tab activation) so only real user edits count.
        self._dirty = False
        self._restoring = 1          # released at the end of __init__
        self._baseline_dirty_once = False   # recovery: next load baselines dirty

        # Persistent preferences (~/.guildmodel/prefs.json — GuildDraw pattern)
        self._prefs = prefs_mod.load()
        self._dark_mode = bool(self._prefs["dark_mode"])
        from guildmodel.gui.style import ui_font
        theme.set_ui_font(ui_font.wants_bundled(self._prefs.get(ui_font.PREF_KEY)))
        # The base style every platform shares, before a single widget is
        # built: a widget sized under the platform's own style keeps that size
        # (gui/style/look). `boot` has done this already; a window made any
        # other way gets it here.
        from guildmodel.gui.style import look
        look.use_fusion(QApplication.instance())
        # Tooltips: wrapped to a readable width app-wide, and off altogether
        # when the maker says so — the ? at the end of the toolbar (gui/tooltips).
        self._tooltip_filter = TooltipFilter(
            enabled=bool(self._prefs.get("tooltips", True)), parent=self)
        QApplication.instance().installEventFilter(self._tooltip_filter)
        # The wheel scrolls a panel; it turns a value only after a click and a
        # rest, in every tab, panel and dialog (gui/wheel_guard; GuildDraw's,
        # shared).
        from guildmodel.gui.wheel_guard import PREF_KEY as _WHEEL_KEY, WheelGuard
        self._wheel_guard = WheelGuard(
            QApplication.instance(), parent=self,
            delay_seconds=self._prefs.get(_WHEEL_KEY))
        # Appearance prefs go into the theme module before any surface is
        # built, so the first paint already honors them.
        _apply_appearance_prefs(self._prefs)
        self._recent_files: list[str] = [
            p for p in self._prefs.get("recent_files", []) if isinstance(p, str)
        ]

        # Readiness traffic-light inputs (M5.2). The dot is a pure function of
        # these three flags (see _refresh_readiness): a DXF is loaded, a 3D
        # model has been built for the current design, and the current program
        # has been stored into the open .gmodel. A design/CAM change that
        # invalidates the stored program clears _program_stored so green never
        # outlives the toolpaths it stood for. Initialized before _connect_signals,
        # which can emit cam_changed during startup restore.
        self._dxf_loaded = False
        self._mesh_built = False
        self._program_stored = False
        # The program on the window matches the design and its CAM settings:
        # set when one is generated, cleared by `_invalidate_program`. Stored
        # (green) is fresh *and* in the .gmodel; the simulation needs only
        # fresh, and an unsaved session's program is fresh from the moment
        # it posts (the 2.0 bug hunt: Simulate generated again, forever).
        self._program_fresh = False
        # The tessellation's verdict on the current model (BUILDPLAN-NEW UI-0).
        # None = nothing built yet; set by `_set_mesh_verdict` on every build.
        self._mesh_verdict = None

        # The Forming view (BUILDPLAN M18). `_act_forming` owns the on/off
        # state; these are the caches behind the live warp. `_forming_mesh_cache`
        # is the flat model prepared for the preview (`core.forming.tessellate`),
        # keyed by the very mesh it came from; `_formed_source` is the base
        # rebuilt with the eyewire groove override when the Model tab disagrees
        # with the panel. Both belong to the active component and are dropped
        # on a tab switch.
        self._forming_mesh_cache: tuple | None = None
        self._formed_source = None
        self._formed_source_ws = -1
        self._formed_thread: Optional[QThread] = None
        self._formed_gen = 0              # bumps whenever the formed base is invalidated
        self._formed_source_stamp = None  # the (design, component, gen) an override build started under
        self._formed_source_failed = None # the stamp whose override build failed: not retried per tick
        self._formed_quick = False        # the viewer shows a layout drag's uncut base
        # The draft view (2.3): the project's draft settings (the splay,
        # the hinge, the blueprint); the angle-of-side target lives on the
        # front's forming. `_act_draft` owns the on/off state.
        from guildmodel.core.project.schema import DraftParams
        self._draft = DraftParams()
        self._blueprint_worker = None
        self._blueprint_thread: Optional[QThread] = None
        # one function run under the progress dialog (`_run_job`)
        self._job_thread: Optional[QThread] = None
        self._job_worker = None
        self._blueprint_action: str | None = None
        # Every open bumps this, and every build carries the value it started
        # under, so a result for a design that has since been closed is dropped
        # rather than filed under the new one (`_build_is_current`).
        self._design_token = 0
        # A reopened project's program sets, held until the workspaces the
        # embedded drawing rebuilds exist to receive them (`_seed_workspace_artifacts`).
        self._pending_artifacts = None
        self._pending_component_artifacts: dict = {}
        self._pending_flagged: list = []
        self._formed_worker: Optional[MeshWorker] = None

        self._build_ui()
        self._build_toolbar()                     # builds the action registry + toolbar
        self._build_menu()
        self._apply_hotkeys()                     # M7.15 customizable hotkeys

        # Apply the persisted theme to every surface (QSS is set app-wide
        # in main(); the painter/VTK surfaces + toolbar icons need the call).
        if self._dark_mode:
            self._act_dark.setChecked(True)
        self._apply_dark_mode(self._dark_mode)

        self._restore_window_state()
        # Dock visibility has explicit startup defaults (M4.6), independent of
        # the persisted state (which still supplies dock sizes + window
        # geometry): the params sidebar is always shown; the log is hidden
        # unless the user opts in via Preferences. Either can be toggled for
        # the session with its toolbar button.
        self._right_dock.setVisible(True)
        self._act_sidebar.setChecked(True)
        self._log_dock.setVisible(bool(self._prefs["show_log_on_start"]))
        self._act_log.setChecked(self._log_dock.isVisible())

        self._import_thread: Optional[QThread] = None
        self._import_worker: Optional[ImportWorker] = None
        self._mesh_thread: Optional[QThread] = None
        self._mesh_worker: Optional[MeshWorker] = None
        self._gcode_thread: Optional[QThread] = None
        self._gcode_worker: Optional[GCodeWorker] = None
        self._sim_thread: Optional[QThread] = None
        self._sim_worker: Optional[SimWorker] = None
        self._export_thread: Optional[QThread] = None
        self._export_worker: Optional[ExportWorker] = None
        self._progress_dialog: Optional[QProgressDialog] = None
        self._progress_owner: Optional[str] = None

        # The component notebook (BUILDPLAN M7.3): a project is N role-typed
        # components, one active at a time. The `self._*` geometry/artifacts below
        # mirror `self._workspaces[self._active_ws]`; a component-tab switch swaps
        # them, so the build/generate/simulate code operates on the active
        # component transparently. A plain DXF import is a one-component project.
        self._workspaces: list[ComponentWorkspace] = []
        self._active_ws = -1

        # The interactive worktable bed (BUILDPLAN M7.4): a peer tab after the
        # components. `None` until first shown, then the default Guild fixture or
        # an imported bed DXF; persisted with the project.
        self._worktable = None
        self._worktable_tab_index = -1
        # Worktable undo/redo (M7.4 UX): snapshots of the Worktable taken before a
        # structural edit (remove region / re-tag / load a different bed).
        self._wt_undo: list = []
        self._wt_redo: list = []
        # Set once the maker has answered the "make this the default bed?" prompt for
        # the current bed state; reset on any bed change so a genuinely new bed re-asks.
        self._bed_prompt_answered = False
        self._part_defaults_offered = set()  # keys of the part-defaults lines asked about
        self._tool_feeds_offered = None      # signature of the last tool-feeds offer
        self._nest = None                 # core.cam.layout.BedNest: the ops nest Generate built (M7.6 → M20)
        self._nest_specs = None           # build specs behind the nest (M7.7 bed sim)
        self._nest_thread = None
        self._nest_worker = None
        # The project's placements on the bed (M20): saved with the project and
        # independent of any program; `_nest` above is built from them at
        # Generate, for the bed simulation. The worktable program has its own
        # artifact set here — until M20 it was written onto whichever component
        # was active behind the Worktable tab, on save and on a tab switch.
        from guildmodel.core.project.schema import WorktableNest
        self._wt_nest = WorktableNest()
        # The temples' link (2026-11-02): linked, the open temple's Temple, Cut
        # and Machine settings are the other temple's too, copied whenever the
        # dock is read back (`_sync_active_workspace`); unlinked, each keeps
        # its own. Saved with the project.
        self._temples_linked = True
        self._wt_programs: dict = {}
        self._wt_setup = None
        self._wt_machine = None
        self._wt_report = None
        self._wt_after_generate = None    # what runs once the bed program is posted
        self._wt_last_violations: list = []
        self._parts_worker = None
        self._parts_thread = None
        self._source_path = None          # the drawing on disk: Reload and the watcher (M20)
        self._source_watcher = None
        self._reload_components = None    # a DXF reload applies these once the import lands
        self._selected_placement_zone = None   # zone id of the footprint being rotated (M-UX)

        # Active component's geometry (mirrors the active workspace)
        self._outline_poly = None
        self._lens_od = None
        self._lens_os = None
        self._partition = None
        self._hinge_polys = []
        self._inlay_polys = []          # the INLAY seats (§8a), containment order
        self._engraving_curves = []      # ENGRAVING text contours (M6.3 temples)
        self._engraving_graphics = []    # ENGRAVING curves drawn by hand — engraved as drawn
        self._is_temple = False          # outline + no lenses => temple component

        # .gmodel project state (M5.1): the source DXF bytes, the current project
        # file, and the artifacts that go into the container (the last generated
        # program, its setup sheet + machine snapshot, and the last cut report).
        self._source_dxf_bytes: Optional[bytes] = None
        # A whole-model .gdraw is the source for a multi-component project (it has no
        # single DXF); embedding its bytes lets a .gmodel round-trip the whole session.
        self._source_gdraw_bytes: Optional[bytes] = None
        self._source_name = ""
        self._project_path: Optional[Path] = None
        self._last_programs: dict = {}
        self._last_setup: Optional[dict] = None
        self._last_machine: Optional[dict] = None
        self._last_report: Optional[dict] = None

        # Inspector inputs (M7.14): the latest generate warnings + the cut-report
        # object, folded into severity-tagged issues for the Inspector dock. Component
        # diag (per workspace) vs the worktable's own bed diag (clearance + collisions).
        self._diag_reach: list = []
        self._diag_clearance: list = []
        self._diag_lint: list = []
        self._diag_zprofile: list = []
        self._diag_cut_report = None
        self._diag_bed_clearance: list = []
        self._diag_bed_lint: list = []
        self._diag_bed_zprofile: list = []
        self._diag_bed_collisions: list = []

        # Castle preview state: current teaching stage + per-stage mesh cache
        # (cache invalidated whenever a castle parameter changes)
        self._stage = "pockets"
        self._stage_cache: dict[str, object] = {}
        # Real topological edges per stage, from the solid path (Stage 2).
        # None on the raster path — a heightfield mesh has no edges to draw.
        self._edge_cache: dict[str, object] = {}

        # The active view (0 = 2D, 1 = 3D, 2 = Sim) — the single axis the toolbar
        # toggles drive, persisted across tab switches so the chosen view follows you
        # (BUILDPLAN M7.12 unified tab/view model). Each tab maps the three views to
        # its own content: a component → outline / mesh / cut-sim; the Worktable →
        # bed canvas / (no 3D) / bed cut-sim. `_switch_view` is the single source of
        # truth and always re-renders, so a (tab, view) combination is never stale.
        self._current_view = 0
        # The view the maker chose on a component tab, kept across a visit to
        # the Worktable (which has no 3D) and across a tab whose model is not
        # built yet, so a tab-to-tab walk stays in 3D (session two of M20).
        self._component_view = 0
        self._lazy_built: set = set()     # workspaces a tab switch has tried to build
        # Cached cut-sim results so toggling back to Sim is instant; re-run only when
        # the design/CAM (component) or the nest (bed) changes. Active-component cache
        # is cleared on a tab switch (it belonged to the part we left).
        self._active_sim_removal = None
        self._active_sim_report = None
        self._bed_removal = None
        self._bed_report = None
        self._active_core_guide = None

        # Debounce for a value being *typed* — every spin-box keystroke would
        # otherwise queue a build. A dragged handle does not go through here:
        # it is already continuous, so waiting for 350 ms of stillness would
        # show nothing until the drag stopped. `_drain_pending_rebuild` paces
        # that case at the build's own rate instead.
        self._rebuild_pending = False
        # Whose model the 3D view holds: (design, part, mesh key), or None
        # when it holds none. With it the view can keep the part as it last
        # was while that part's own build runs (`_show_active_3d`).
        self._shown_part = None
        self._build_starting = False     # inside a build's own push of the view
        # The last model a build of the open part handed over, with whose it
        # is: a settled value drops the caches, and when the state asked for
        # next is the one this was built from it is put back, not built
        # again (`_already_built`).
        self._last_landed = None
        self._sculpt_host_last = None    # the surface the open part's meshes sit on
        # True while a handle is being dragged. Only silences the per-build log
        # lines: at one to five rebuilds a second a drag would otherwise bury
        # everything else in the log under its own frames.
        self._live_preview = False
        self._rebuild_timer = QTimer(self)
        self._rebuild_timer.setSingleShot(True)
        self._rebuild_timer.setInterval(350)
        self._rebuild_timer.timeout.connect(
            lambda: self._start_mesh_build(show_progress=False)
        )

        # Connect signals LAST: _connect_signals() restores the persisted material /
        # CAM params, which fires cam_changed → handlers that read the geometry state
        # above. Connecting earlier crashed at startup ('_is_temple' not yet set).
        self._connect_signals()
        self._restoring = 0          # startup restore done — edits now mark dirty

        # Autosave + crash recovery (GuildDraw pattern): snapshot dirty work to
        # a recovery slot every few minutes; offer to restore it on startup.
        self._cam_prefs_timer = QTimer(self)
        self._cam_prefs_timer.setSingleShot(True)
        self._cam_prefs_timer.setInterval(500)
        self._cam_prefs_timer.timeout.connect(self._save_cam_prefs)
        self._autosave_timer = QTimer(self)
        self._autosave_timer.setInterval(self._AUTOSAVE_MS)
        self._autosave_timer.timeout.connect(self._do_autosave)
        self._autosave_timer.start()
        QTimer.singleShot(400, self._offer_recovery)

        # Diagnostic only (BUILDPLAN known issue): snapshot window state when
        # VTK logs its once-per-session 0×0-framebuffer error.
        self._fbo_probe = _FboProbe(self)
        logging.getLogger().addHandler(self._fbo_probe)

        # The scale decision boot made, into the log pane (BUILDPLAN-NEW UI-0):
        # any wrong-size report becomes diagnosable from a log paste.
        _decision = QApplication.instance().property("guildmodel_scale_decision")
        if _decision:
            self.append_log(f"[ui] {_decision}")

    # ------------------------------------------------------------------ theme

    def _apply_dark_mode(self, dark: bool) -> None:
        """Restyle every surface live (mirrors GuildDraw's _toggle_dark_mode)."""
        self._dark_mode = dark
        app = QApplication.instance()
        if app is not None:
            # Re-derive the scale rather than defaulting it: the stylesheet
            # carries the scaled font sizes, so restyling without it would snap
            # the whole UI back to the design baseline on a theme toggle.
            # The whole look, not the sheet alone: the palette is this mode's
            # too, and the base style is every platform's (gui/style/look).
            theme.apply_look(app, dark, hidpi.stylesheet_scale(app, self._prefs))
        self.canvas.set_dark_mode(dark)
        self.view3d.set_dark_mode(dark)
        self.bed_canvas.set_dark_mode(dark)
        self.params.set_dark_mode(dark)
        self.readiness.set_dark_mode(dark)
        self._inspector.set_dark_mode(dark)
        icons_mod.apply_toolbar_icons(self._icon_actions, dark)
        self._apply_worktable_icons(dark)         # the Worktable panel's buttons (M20)
        self._fit_toolbar_button_styles()         # icons now set → icon-only vs text
        self._style_toolbar_separators()          # re-tint for the new theme

    def _on_toggle_dark_mode(self, dark: bool) -> None:
        self._apply_dark_mode(dark)
        self._prefs["dark_mode"] = dark
        prefs_mod.save(self._prefs)

    # -------------------------------------------------------------- readiness

    def _refresh_readiness(self) -> None:
        """Drive the status-bar dot from the three readiness flags (M5.2).

        A model the tessellation rejects does not count as built, however
        cheerfully the kernel reported it (BUILDPLAN-NEW UI-0) — the dot is the
        one thing a maker glances at before cutting metal.
        """
        verdict = getattr(self, "_mesh_verdict", None)
        built = self._mesh_built and (verdict is None or verdict.ok)
        self.readiness.set_state(readiness_dot.state_for(
            self._dxf_loaded, built, self._program_stored,
            model_ok=not (self._mesh_built and verdict is not None and not verdict.ok),
        ))

    def _invalidate_program(self) -> None:
        """A design/CAM change makes any stored program stale → drop to yellow."""
        self._program_fresh = False
        self._program_gen = getattr(self, "_program_gen", 0) + 1
        if self._program_stored:
            self._program_stored = False
            self._refresh_readiness()
        # The drawn toolpaths no longer match the design — clear the overlay (M7.11).
        if getattr(self, "_toolpath_table", None) is not None:
            self._clear_toolpath_overlay()
        # The cached cut sim no longer matches the design/CAM — drop it so the Sim
        # view re-runs (M7.12).
        self._active_sim_removal = None
        self._active_sim_report = None
        if getattr(self, "_act_simulate", None) is not None:
            self._update_view_toggles()

    # ------------------------------------------------------------------ layout

    def _build_ui(self) -> None:
        # Center: a stacked 2D canvas / unified 3D viewer / worktable. The 3D model
        # preview and the cut sim share ONE VTK window (Viewer3D, model|sim modes)
        # so toggling between them never hides a render window — the dual-context
        # corruption is gone (BUILDPLAN M7 VTK-context fix). Camera presets + stage
        # stepper live on the viewer's own strip.
        self.stack = QStackedWidget()
        self.canvas = DxfCanvas()
        self.view3d = Viewer3D()
        self._wire_turntable()
        self.stack.addWidget(self.canvas)        # 0 — 2D outline
        self.stack.addWidget(self.view3d)        # 1 — 3D model + cut sim (one VTK window)
        # 2 — the interactive worktable bed (BUILDPLAN M7.4)
        self._worktable_page_index = self.stack.addWidget(self._build_worktable_page())

        # Component notebook (M7.3): a tab bar over the shared view stack — one tab
        # per component (Frame Front / Temple R / Temple L / Base Curve R / L).
        # Hidden until a component is loaded; a plain DXF shows a single tab.
        self.component_tabs = QTabBar()
        self.component_tabs.setObjectName("componentTabs")
        self.component_tabs.setExpanding(False)
        self.component_tabs.setDrawBase(True)
        self.component_tabs.setVisible(False)
        self.component_tabs.currentChanged.connect(self._on_component_tab_changed)

        central = QWidget()
        cv = QVBoxLayout(central)
        cv.setContentsMargins(0, 0, 0, 0)
        cv.setSpacing(0)
        cv.addWidget(self.component_tabs)
        cv.addWidget(self.stack, 1)
        # The Forming panel (M18): a plain child frame under the 3D viewport,
        # shown only while View ▸ Forming is on and the 3D page is current.
        from guildmodel.gui.widgets.forming_panel import FormingPanel
        self._forming_panel = FormingPanel()
        self._forming_panel.setVisible(False)
        cv.addWidget(self._forming_panel)
        # The Draft panel (2.3): the same idiom, shown while View ▸ Draft is on.
        from guildmodel.gui.widgets.draft_panel import DraftPanel
        self._draft_panel = DraftPanel()
        self._draft_panel.setVisible(False)
        cv.addWidget(self._draft_panel)
        self.setCentralWidget(central)

        # Right dock: the tabbed params panel (title bar hidden, GuildDraw look)
        self.params = ParamsPanel()
        self.params.set_model_kernel(self._model_kernel())
        self._right_dock = QDockWidget("Parameters", self)
        self._right_dock.setObjectName("paramsDock")
        # Context-aware sidebar (BUILDPLAN M7.12 + UX pass): the dock follows both the
        # active tab AND the active view. Component params on a component tab, the
        # worktable controls on the Worktable tab, and a read-only cut verdict while
        # the Simulation view is up — `_sync_dock_page` is the single authority.
        self._dock_stack = QStackedWidget()
        self._dock_stack.addWidget(self.params)              # 0 — component params
        # The worktable panel is tall (file ops, size, region list, nest, rotate,
        # generate) — wrap it in a scroll area so it never forces the right dock's
        # minimum height up (which starved the bottom docks, glitching them over the
        # status bar). The params panel scrolls per-tab for the same reason.
        _wt_scroll = QScrollArea()
        _wt_scroll.setWidgetResizable(True)
        _wt_scroll.setFrameShape(QFrame.Shape.NoFrame)
        _wt_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        _wt_scroll.setWidget(self._worktable_panel)
        self._dock_stack.addWidget(_wt_scroll)               # 1 — worktable controls
        self._dock_stack.addWidget(self._build_sim_panel())  # 2 — simulation verdict
        self._right_dock.setWidget(self._dock_stack)
        self._right_dock.setTitleBarWidget(QWidget())   # hide the title bar
        self._right_dock.setFeatures(
            QDockWidget.DockWidgetFeature.DockWidgetMovable
            | QDockWidget.DockWidgetFeature.DockWidgetClosable
        )
        self.addDockWidget(Qt.DockWidgetArea.RightDockWidgetArea, self._right_dock)

        # Bottom dock: the log (amber-on-dark monospace in both themes)
        self.log = QTextEdit()
        self.log.setReadOnly(True)
        self.log.setObjectName("logView")
        self._log_dock = QDockWidget("Log", self)
        self._log_dock.setObjectName("logDock")
        self._log_dock.setWidget(self.log)
        self._log_dock.setMinimumHeight(120)
        self.addDockWidget(Qt.DockWidgetArea.BottomDockWidgetArea, self._log_dock)

        # Bottom-area docks (M11): Log + Toolpaths tabbed together on the LEFT, the
        # Inspector split BESIDE them on the RIGHT so toolpaths and inspector can be
        # open at once. ORDER MATTERS: establish the log|inspector split FIRST, then
        # tab the toolpaths onto the log — splitting into an already-full tab group
        # only re-tabs (Qt gives the group the whole area, no room to split).
        self._toolpath_table = QTableWidget(0, 5)
        self._toolpath_table.setHorizontalHeaderLabels(
            ["Op", "Tool", "Z floor", "Length", "Est. time"])
        self._toolpath_table.verticalHeader().setVisible(False)
        self._toolpath_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self._toolpath_table.setSelectionBehavior(
            QTableWidget.SelectionBehavior.SelectRows)
        self._toolpath_table.setSelectionMode(
            QTableWidget.SelectionMode.SingleSelection)
        self._toolpath_table.itemChanged.connect(self._on_toolpath_item_changed)
        self._toolpath_table.itemSelectionChanged.connect(self._on_toolpath_selection)
        # Fit beside the Inspector: wrap text and let the op column absorb the
        # width instead of forcing a wide fixed table (rc2 dock fix).
        self._toolpath_table.setWordWrap(True)
        tp_hh = self._toolpath_table.horizontalHeader()
        tp_hh.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        tp_hh.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)

        from guildmodel.gui.widgets.inspector import InspectorPanel
        self._inspector = InspectorPanel()
        self._inspector.issue_activated.connect(self._on_issue_activated)
        self._inspector_dock = QDockWidget("Inspector", self)
        self._inspector_dock.setObjectName("inspectorDock")
        self._inspector_dock.setWidget(self._inspector)
        self._inspector_dock.setMinimumHeight(120)
        self.splitDockWidget(self._log_dock, self._inspector_dock,
                             Qt.Orientation.Horizontal)        # log | inspector

        self._toolpath_dock = QDockWidget("Toolpaths", self)
        self._toolpath_dock.setObjectName("toolpathDock")
        self._toolpath_dock.setWidget(self._toolpath_table)
        self._toolpath_dock.setMinimumHeight(120)
        self.tabifyDockWidget(self._log_dock, self._toolpath_dock)  # tab onto the log

        self._toolpath_dock.setVisible(False)
        self._inspector_dock.setVisible(False)
        self._log_dock.raise_()                  # keep the log as the front tab by default

        # Status bar: transient message (left) + zoom read-out (permanent right)
        sb = QStatusBar()
        self.status_lbl = QLabel("Ready — open a GuildDraw drawing (.gdraw) or a DXF to begin")
        sb.addWidget(self.status_lbl)
        # measure-tool read-out (M7.13): distance / angle, shown only while measuring
        self._measure_lbl = QLabel("")
        self._measure_lbl.setObjectName("measureLabel")
        self._measure_lbl.setVisible(False)
        # "drawing changed · reload": lit by the watcher on the source file (M20);
        # a click reloads. Never a dialog — the maker is mid-edit in GuildDraw.
        self._reload_chip = QToolButton()
        self._reload_chip.setObjectName("reloadChip")
        self._reload_chip.setText("drawing changed · reload")
        self._reload_chip.setToolTip(
            "The drawing was saved again on disk. Click to reload it (Ctrl+R).")
        self._reload_chip.setAutoRaise(True)
        self._reload_chip.setVisible(False)
        self._reload_chip.clicked.connect(self._on_reload_drawing)
        sb.addPermanentWidget(self._reload_chip)
        sb.addPermanentWidget(self._measure_lbl)
        self.zoom_label = QLabel("")
        self.zoom_label.setObjectName("mutedSmallLabel")
        sb.addPermanentWidget(self.zoom_label)
        # Readiness traffic-light (M5.2): rightmost corner of the status bar.
        self.readiness = ReadinessDot()
        sb.addPermanentWidget(self.readiness)
        self.setStatusBar(sb)

    # -------------------------------------------------------- worktable (M7.4)

    def _build_worktable_page(self) -> QWidget:
        """The Worktable page: the bed canvas, with its controls in the right
        dock in four groups — Bed, Zones, Parts, Program — each collapsible
        (BUILDPLAN M20 §5.2.6). The bed is the `Worktable` model (M7.4); the
        parts on it are the project's saved placements (M20)."""
        from guildmodel.gui.widgets.bed_canvas import BedCanvas
        from guildmodel.gui.widgets.collapsible import CollapsibleGroup
        from guildmodel.core.project.schema import BedRole, bed_role_label

        page = QWidget()
        h = QHBoxLayout(page)
        h.setContentsMargins(0, 0, 0, 0)
        h.setSpacing(0)

        self.bed_canvas = BedCanvas()
        self.bed_canvas.region_clicked.connect(self._on_bed_region_clicked)
        self.bed_canvas.component_nudged.connect(self._on_component_nudged)
        self.bed_canvas.component_stepped.connect(self._on_component_stepped)
        self.bed_canvas.component_selected.connect(self._on_bed_placement_selected)
        self.bed_canvas.component_removed.connect(self._on_bed_component_removed)
        self.bed_canvas.component_rotated.connect(self._on_component_rotated)
        self.bed_canvas.component_snapped.connect(self._on_component_snapped)
        self.bed_canvas.component_sent.connect(self._on_component_sent)
        self.bed_canvas.perimeter_clicked.connect(self._on_perimeter_selected)
        h.addWidget(self.bed_canvas, 1)

        # The worktable controls live in the right dock (the sidebar), so they're
        # available across the bed's 2D + Simulation views — a context-aware sidebar
        # (BUILDPLAN M7.12). The central page is just the bed canvas.
        self._worktable_panel = QWidget()
        self._worktable_panel.setObjectName("worktablePanel")
        v = QVBoxLayout(self._worktable_panel)
        v.setContentsMargins(10, 10, 10, 10)
        v.setSpacing(6)

        title = QLabel("Worktable")
        title.setObjectName("sectionTitle")
        v.addWidget(title)
        desc = QLabel("The machine bed: its zones and keep-outs, the parts placed on "
                      "it, and the one program that cuts them.")
        desc.setWordWrap(True)
        desc.setObjectName("mutedSmallLabel")
        v.addWidget(desc)

        def muted(text: str = "") -> QLabel:
            lbl = QLabel(text)
            lbl.setObjectName("mutedSmallLabel")
            lbl.setWordWrap(True)
            return lbl

        # ── Bed: load, save, default, size, zero, hold-down ─────────────────
        # Icon buttons with their words in the tooltip (session two of M20):
        # the sidebar is narrow, and the four bed verbs read at a glance.
        self._wt_icon_buttons: list = []
        grp = CollapsibleGroup("Bed")
        b = grp.body_layout
        self._bed_load_btn = self._wt_icon_button(
            "bed-load", "Load DXF/BED… — import a bed DXF or open a saved .bed file",
            self._on_load_bed_or_dxf)
        self._bed_default_btn = self._wt_icon_button(
            "bed-guild", "Load Guild Bed — the shipped Guild CNC fixture",
            self._on_load_default_bed)
        self._bed_save_btn = self._wt_icon_button(
            "bed-save", "Save Bed… — save this worktable to a .bed file", self._on_save_bed)
        self._bed_setdefault_btn = self._wt_icon_button(
            "bed-default", "Set as Default — the bed that loads with every new session",
            self._on_set_default_bed)
        file_row = QHBoxLayout()
        for btn in (self._bed_load_btn, self._bed_default_btn, self._bed_save_btn,
                    self._bed_setdefault_btn):
            file_row.addWidget(btn)
        file_row.addStretch(1)
        b.addLayout(file_row)

        # Bed size = the work envelope (BUILDPLAN M7.4). Click the bed perimeter to
        # select it; edit W × H here. A DXF's outer outline seeds this on import.
        b.addWidget(QLabel("Bed size (work envelope):"))
        size_row = QHBoxLayout()
        self._bed_width_spin = QDoubleSpinBox()
        self._bed_width_spin.setKeyboardTracking(False)   # settles on Enter or a click away
        self._bed_height_spin = QDoubleSpinBox()
        self._bed_height_spin.setKeyboardTracking(False)   # settles on Enter or a click away
        for sp, suffix in ((self._bed_width_spin, " mm W"), (self._bed_height_spin, " mm H")):
            sp.setRange(1.0, 5000.0)
            sp.setDecimals(1)
            sp.setSingleStep(1.0)
            sp.setSuffix(suffix)
            sp.setEnabled(False)
            sp.valueChanged.connect(self._on_bed_size_changed)
        size_row.addWidget(self._bed_width_spin)
        size_row.addWidget(self._bed_height_spin)
        b.addLayout(size_row)

        bz_row = QHBoxLayout()
        bz_row.addWidget(QLabel("Bed zero:"))
        self._bed_zero_combo = QComboBox()
        for label, data in (
            ("Lower-left (bed origin)", ("stock_box", "left", "bottom")),
            ("Lower-right", ("stock_box", "right", "bottom")),
            ("Upper-left", ("stock_box", "left", "top")),
            ("Upper-right", ("stock_box", "right", "top")),
            ("Center", ("stock_box", "center", "center")),
            ("Raw bed coordinates", ("fixture", "left", "bottom")),
        ):
            self._bed_zero_combo.addItem(label, data)
        self._bed_zero_combo.setToolTip(
            "Where the whole-bed worktable.nc touches off G54: a corner or the "
            "center of the work area (the bed size above), not of a blank.")
        self._bed_zero_combo.currentIndexChanged.connect(self._on_bed_zero_changed)
        bz_row.addWidget(self._bed_zero_combo)
        b.addLayout(bz_row)
        # the point itself, in bed coordinates (2.3.1): a shift saved in a
        # .bed has no combo item, and "Center" is the work area's
        self._bed_zero_note = muted()
        b.addWidget(self._bed_zero_note)

        hd_row = QHBoxLayout()
        hd_row.addWidget(QLabel("Hold-down height:"))
        self._bed_holddown_spin = QDoubleSpinBox()
        self._bed_holddown_spin.setKeyboardTracking(False)   # settles on Enter or a click away
        self._bed_holddown_spin.setRange(0.0, 80.0)
        self._bed_holddown_spin.setSingleStep(0.5)
        self._bed_holddown_spin.setDecimals(1)
        self._bed_holddown_spin.setSuffix(" mm")
        self._bed_holddown_spin.setValue(8.0)
        self._bed_holddown_spin.setToolTip(
            "Height of the hold-downs (screw heads / clamps) above the bed.")
        self._bed_holddown_spin.valueChanged.connect(self._on_holddown_height_changed)
        hd_row.addWidget(self._bed_holddown_spin)
        b.addLayout(hd_row)
        v.addWidget(grp)
        self._wt_group_bed = grp

        # ── Zones: the regions and their roles ──────────────────────────────
        grp = CollapsibleGroup("Zones")
        b = grp.body_layout
        b.addWidget(muted("Click a region on the bed and tag its role. An outer outline "
                          "around the regions is the work envelope; keep-outs are "
                          "hold-downs the cutter must avoid."))
        b.addWidget(QLabel("Selected region role:"))
        self._bed_role_combo = QComboBox()
        for role in BedRole:
            self._bed_role_combo.addItem(bed_role_label(role), role.value)
        self._bed_role_combo.setEnabled(False)
        self._bed_role_combo.currentIndexChanged.connect(self._on_bed_role_changed)
        b.addWidget(self._bed_role_combo)

        # The fixture's stop (session two of M20): the zone edge the stock
        # registers against. A temple zone cut for 170 mm blanks with a stop at
        # one end takes a 160 mm blank flush to it; Auto-place, a drag that ends
        # near it and the Snap action all register there, orientation kept.
        stop_row = QHBoxLayout()
        stop_row.addWidget(QLabel("Stop:"))
        self._bed_stop_x = QComboBox()
        for label, key in (("X: centered", "none"), ("X: left end", "left"),
                           ("X: right end", "right")):
            self._bed_stop_x.addItem(label, key)
        self._bed_stop_y = QComboBox()
        for label, key in (("Y: centered", "none"), ("Y: bottom", "bottom"),
                           ("Y: top", "top")):
            self._bed_stop_y.addItem(label, key)
        for cb in (self._bed_stop_x, self._bed_stop_y):
            cb.setToolTip(
                "The zone edge the stock registers against — the fixture's stop. "
                "Centered places the blank in the middle of the zone on that axis.")
            cb.setEnabled(False)
            cb.currentIndexChanged.connect(self._on_zone_stop_changed)
            stop_row.addWidget(cb, 1)
        b.addLayout(stop_row)

        # The regions as a tree (session two of M20): the zones, then the
        # hold-downs folded away — the Guild bed has five zones and
        # twenty-four screws, and the screws are rarely what is being tagged.
        self._bed_region_list = QTreeWidget()
        self._bed_region_list.setHeaderHidden(True)
        self._bed_region_list.setRootIsDecorated(True)
        self._bed_region_list.setIndentation(14)
        self._bed_region_list.currentItemChanged.connect(self._on_bed_tree_current)
        self._bed_region_list.itemExpanded.connect(self._on_bed_tree_folded)
        self._bed_region_list.itemCollapsed.connect(self._on_bed_tree_folded)
        self._bed_keepouts_expanded = False
        row_h = self._bed_region_list.fontMetrics().height() + 6
        self._bed_region_list.setMinimumHeight(4 * row_h)
        self._bed_region_list.setMaximumHeight(9 * row_h + 6)
        b.addWidget(self._bed_region_list)

        self._bed_remove_btn = self._wt_icon_button(
            "zone-remove", "Remove Region — delete the selected region (a polygonize "
            "sliver, a leftover face)", self._on_remove_region)
        self._bed_remove_btn.setEnabled(False)
        self._bed_undo_btn = self._wt_icon_button(
            "edit-undo", "Undo the last bed edit (remove / tag / load)", self._on_wt_undo)
        self._bed_undo_btn.setEnabled(False)
        self._bed_redo_btn = self._wt_icon_button(
            "edit-redo", "Redo the last undone bed edit", self._on_wt_redo)
        self._bed_redo_btn.setEnabled(False)
        edit_row = QHBoxLayout()
        for btn in (self._bed_remove_btn, self._bed_undo_btn, self._bed_redo_btn):
            edit_row.addWidget(btn)
        edit_row.addStretch(1)
        self._bed_counts = muted("No bed loaded")
        edit_row.addWidget(self._bed_counts, 2)
        b.addLayout(edit_row)
        v.addWidget(grp)
        self._wt_group_zones = grp

        # ── Parts: on the bed or not, where, and the selected one's controls ─
        # One row per enabled component (BUILDPLAN M19): its box bound to
        # `on_bed`, the zone it sits on and its chip — placed, unplaced, stale,
        # collision (M20 §5.2.3). Unchecking leaves the part out of the program,
        # the setup sheet and the bed simulation; its placement is kept.
        grp = CollapsibleGroup("Parts")
        b = grp.body_layout
        self._bed_parts_list = QListWidget()
        self._bed_parts_list.setToolTip(
            "Which parts this bed program cuts. Uncheck a part to leave it off the "
            "bed; its placement is kept, and checking it puts it back where it was. "
            "Delete on a selected footprint does the same. The chip says whether "
            "the part is placed, unplaced, stale (needs Generate) or in collision.")
        self._bed_parts_list.setSelectionMode(QListWidget.SelectionMode.SingleSelection)
        row_h = self._bed_parts_list.fontMetrics().height() + 6
        self._bed_parts_list.setFixedHeight(5 * row_h + 6)
        self._bed_parts_list.itemChanged.connect(self._on_bed_part_item_changed)
        self._bed_parts_list.currentRowChanged.connect(self._on_bed_parts_row)
        b.addWidget(self._bed_parts_list)

        self._bed_sel_label = muted("Click a footprint on the bed, or a row above, to select it.")
        b.addWidget(self._bed_sel_label)

        zone_row = QHBoxLayout()
        zone_row.addWidget(QLabel("Zone:"))
        self._bed_part_zone_combo = QComboBox()
        self._bed_part_zone_combo.setToolTip(
            "Send the selected part to another free zone of its role.")
        self._bed_part_zone_combo.currentIndexChanged.connect(self._on_bed_part_zone_combo)
        zone_row.addWidget(self._bed_part_zone_combo, 1)
        b.addLayout(zone_row)

        # Rotate the selected placement (M-UX): spin a temple so it loads into a
        # slot, or flip the left temple 180° to face the right.
        rot_row = QHBoxLayout()
        self._bed_snap_btn = self._wt_icon_button(
            "nest-snap", "Snap to end (S) — push the selected part flush to its zone's "
            "stop, or to whichever end it is nearer, keeping its orientation",
            self._on_snap_selected_placement)
        rot_row.addWidget(self._bed_snap_btn)
        self._bed_rot_ccw = QPushButton("⟲ 90°")
        self._bed_rot_cw = QPushButton("⟳ 90°")
        self._bed_rot_180 = QPushButton("180°")
        self._bed_rot_ccw.setToolTip("Rotate the selected part 90° counter-clockwise (Shift+R).")
        self._bed_rot_cw.setToolTip("Rotate the selected part 90° clockwise (R).")
        self._bed_rot_180.setToolTip("Flip the selected part 180°.")
        self._bed_rot_ccw.clicked.connect(lambda: self._rotate_selected_placement(-90.0))
        self._bed_rot_cw.clicked.connect(lambda: self._rotate_selected_placement(90.0))
        self._bed_rot_180.clicked.connect(lambda: self._rotate_selected_placement(180.0))
        for btn in (self._bed_rot_ccw, self._bed_rot_cw, self._bed_rot_180):
            rot_row.addWidget(btn)
        b.addLayout(rot_row)

        ang_row = QHBoxLayout()
        ang_row.addWidget(QLabel("Angle:"))
        self._bed_rot_spin = QDoubleSpinBox()
        self._bed_rot_spin.setKeyboardTracking(False)   # settles on Enter or a click away
        self._bed_rot_spin.setRange(0.0, 359.9)
        self._bed_rot_spin.setDecimals(1)
        self._bed_rot_spin.setSingleStep(5.0)
        self._bed_rot_spin.setWrapping(True)
        self._bed_rot_spin.setSuffix(" °")
        self._bed_rot_spin.setToolTip("The selected part's rotation on the bed.")
        self._bed_rot_spin.editingFinished.connect(self._on_bed_rot_spin)
        ang_row.addWidget(self._bed_rot_spin)
        b.addLayout(ang_row)

        off_row = QHBoxLayout()
        off_row.addWidget(QLabel("Offset:"))
        self._bed_nudge_x = QDoubleSpinBox()
        self._bed_nudge_y = QDoubleSpinBox()
        for sp, prefix in ((self._bed_nudge_x, "X "), (self._bed_nudge_y, "Y ")):
            sp.setKeyboardTracking(False)
            sp.setRange(-5000.0, 5000.0)
            sp.setDecimals(3)                 # a placement is kept to the micron
            sp.setSingleStep(0.1)
            sp.setPrefix(prefix)
            sp.setSuffix(" mm")
            sp.setToolTip("Where the part's design origin sits on the bed; the arrow "
                          "keys nudge it by 0.1 mm (Shift: 1 mm).")
            sp.editingFinished.connect(self._on_bed_nudge_spin)
            off_row.addWidget(sp)
        b.addLayout(off_row)
        v.addWidget(grp)
        self._wt_group_parts = grp
        self._set_rotation_controls_enabled(False)

        # ── Program: place, generate, simulate, the sheet ───────────────────
        grp = CollapsibleGroup("Program")
        b = grp.body_layout
        self._bed_nest_btn = self._wt_icon_button(
            "nest-place", "Auto-place — put every part that has no placement on a free "
            "zone of its role, at once; the placed ones stay where they are",
            self._on_nest_components)
        self._bed_replace_btn = self._wt_icon_button(
            "nest-replace", "Re-place all — forget every placement, nudges and turns "
            "included, and place every part again on its zone", self._on_replace_all)
        self._bed_replace_btn.setEnabled(False)
        self._bed_sheet_btn = self._wt_icon_button(
            "sheet", "Setup sheet… — the last bed program's operations, tools and time",
            self._on_show_bed_sheet)
        self._bed_sheet_btn.setEnabled(False)
        place_row = QHBoxLayout()
        for btn in (self._bed_nest_btn, self._bed_replace_btn, self._bed_sheet_btn):
            place_row.addWidget(btn)
        place_row.addStretch(1)
        b.addLayout(place_row)

        gen_row = QHBoxLayout()
        self._bed_gen_btn = QPushButton("Generate")
        self._bed_gen_btn.setToolTip(
            "Post the parts on the bed as one worktable.nc: a part whose settings "
            "did not change is not rebuilt.")
        self._bed_gen_btn.setEnabled(False)
        self._bed_gen_btn.clicked.connect(self._on_generate_worktable_nest)
        self._wt_icon_buttons.append((self._bed_gen_btn, "op-gcode"))
        self._bed_sim_btn = QPushButton("Simulate Bed")
        self._bed_sim_btn.setToolTip(
            "Simulate the whole bed's cut and verify it; generates the program "
            "first when it is stale.")
        self._bed_sim_btn.setEnabled(False)
        self._bed_sim_btn.clicked.connect(self._on_simulate_bed)
        self._wt_icon_buttons.append((self._bed_sim_btn, "sim-cut"))
        gen_row.addWidget(self._bed_gen_btn)
        gen_row.addWidget(self._bed_sim_btn)
        b.addLayout(gen_row)

        self._bed_program_label = muted("No parts on the bed.")
        b.addWidget(self._bed_program_label)
        self._bed_nest_status = muted("")
        b.addWidget(self._bed_nest_status)
        v.addWidget(grp)
        self._wt_group_program = grp

        # A field in a scrolling sidebar must not take the wheel until it is
        # clicked (session two of M20): a scroll down the panel rewrote the bed
        # zero, a rotation, an offset. Since 2.3.2 that is the application's
        # rule and these fields need no guard of their own (gui/wheel_guard).
        self._apply_worktable_icons(getattr(self, "_dark_mode", False))
        v.addStretch(0)
        return page

    def _wt_icon_button(self, icon: str, tip: str, slot) -> QToolButton:
        """An icon-only button for the Worktable panel; its words live in the
        tooltip, and its icon follows the theme (`_apply_worktable_icons`)."""
        btn = QToolButton()
        btn.setToolTip(tip)
        btn.setIconSize(QSize(20, 20))
        btn.clicked.connect(slot)
        self._wt_icon_buttons.append((btn, icon))
        return btn

    def _apply_worktable_icons(self, dark: bool) -> None:
        from guildmodel.gui import icons as icons_mod
        for btn, name in getattr(self, "_wt_icon_buttons", []):
            icon = icons_mod.themed_icon(name, dark)
            if icon is not None:
                btn.setIcon(icon)
                btn.setIconSize(QSize(20, 20))

    def _bed_region_items(self) -> list:
        """The region rows of the tree, zones first, then the hold-downs."""
        out = []
        tree = self._bed_region_list
        for t in range(tree.topLevelItemCount()):
            top = tree.topLevelItem(t)
            for c in range(top.childCount()):
                out.append(top.child(c))
        return out

    def _bed_region_count(self) -> int:
        return len(self._bed_region_items())

    def _on_bed_tree_current(self, cur, _prev) -> None:
        if cur is None:
            return
        zone_id = cur.data(0, Qt.ItemDataRole.UserRole)
        if zone_id:
            self._select_bed_region(zone_id)

    def _on_bed_tree_folded(self, item) -> None:
        if item is not None and item.data(0, Qt.ItemDataRole.UserRole) == "__keepouts__":
            self._bed_keepouts_expanded = item.isExpanded()

    def _ensure_worktable(self):
        """The active bed, defaulting to the user's saved default bed if any, else the
        built-in Guild fixture (M7.4)."""
        if self._worktable is None:
            from guildmodel.core.cam.worktable import startup_worktable as default_worktable
            try:
                self._worktable = default_worktable()
            except Exception:
                self.append_log("[worktable] could not load the default Guild bed:\n"
                                + traceback.format_exc())
                from guildmodel.core.project.schema import Worktable
                self._worktable = Worktable()
        return self._worktable

    def _activate_worktable_tab(self) -> None:
        """Show the Worktable bed. Its views map 2D → bed canvas, Sim → bed cut-sim
        (3D is N/A); the unified `_switch_view` routes to the active view."""
        if 0 <= self._active_ws < len(self._workspaces):
            self._sync_active_workspace()        # persist the component we leave
        self._ensure_worktable()
        self.bed_canvas.set_worktable(self._worktable)
        self._bed_holddown_spin.blockSignals(True)
        self._bed_holddown_spin.setValue(self._worktable.hold_down_height_mm)
        self._bed_holddown_spin.blockSignals(False)
        self._refresh_worktable_panel()
        self._refresh_nest_render()                # the placements and their chips (M20)
        self._act_export_nc.setEnabled(bool(self._wt_programs))   # the bed's own program (M20)
        self._right_dock.setVisible(self._act_sidebar.isChecked())
        # The dock page (→ worktable controls) is set by _switch_view / _sync_dock_page.
        self._switch_view(self._current_view)     # bed canvas, or the bed sim if cached
        self._refresh_inspector()                 # show the bed's diagnostics (M7.14)
        self.status_lbl.setText(f"Worktable — {self._worktable.display_name}")

    def _on_show_worktable(self) -> None:
        """Jump to the Worktable tab (toolbar / View menu)."""
        if self._worktable_tab_index < 0 or self.component_tabs.count() == 0:
            self._populate_component_tabs()        # a bar with just the Worktable tab
        self.component_tabs.blockSignals(True)
        self.component_tabs.setCurrentIndex(self._worktable_tab_index)
        self.component_tabs.blockSignals(False)
        self._activate_worktable_tab()

    # ---- bed loading -------------------------------------------------------

    def _apply_new_worktable(self, wt, *, log_msg: str = "", status_msg: str = "") -> None:
        """Replace the active bed (import / load / default), snapshotting the old bed
        for undo and re-arming the default-bed prompt for this new bed (M7.4)."""
        self._wt_snapshot()                # remember the outgoing bed for Undo
        self._worktable = wt
        self._clear_nest()                 # a new bed invalidates any prior nest
        self.bed_canvas.set_worktable(wt)
        self._refresh_worktable_panel()
        self._refresh_nest_render()        # the placements against the new zones (M20)
        self._bed_prompt_answered = False
        self._mark_dirty()
        if log_msg:
            self.append_log(log_msg)
        if status_msg:
            self.status_lbl.setText(status_msg)

    def _import_bed_dxf(self, path: Path) -> None:
        from guildmodel.core.cam.worktable import WorktableError, build_worktable_from_dxf
        try:
            wt = build_worktable_from_dxf(path)
        except WorktableError as exc:
            QMessageBox.warning(self, "Import bed failed", str(exc))
            return
        except Exception:
            self.append_log("[worktable] import failed:\n" + traceback.format_exc())
            QMessageBox.critical(self, "Import bed failed", "See the log for details.")
            return
        self._apply_new_worktable(
            wt,
            log_msg=f"[worktable] {path.name}: {len(wt.zones)} regions — "
                    "click each and tag its role.",
            status_msg=f"Imported bed: {path.name}  ({len(wt.zones)} regions)")

    def _load_bed_file(self, path: Path) -> None:
        from guildmodel.core.cam.worktable import load_bed
        try:
            wt = load_bed(path)
        except Exception:
            self.append_log("[worktable] load failed:\n" + traceback.format_exc())
            QMessageBox.critical(
                self, "Load bed failed",
                f"Could not read {path.name}. See the log for details.")
            return
        self._apply_new_worktable(
            wt,
            log_msg=f"[worktable] loaded {path.name}: {len(wt.zones)} regions",
            status_msg=f"Loaded bed: {path.name}  ({len(wt.zones)} regions)")

    def _on_load_bed_or_dxf(self) -> None:
        """Load a bed from either a DXF (polygonized) or a saved `.bed`; the dialog
        dispatches on the chosen file's extension (M7.4 UX consolidation)."""
        path_str, _ = QFileDialog.getOpenFileName(
            self, "Load bed (DXF or .bed)", self._prefs.get("last_output_dir") or "",
            "Bed files (*.dxf *.bed);;DXF files (*.dxf);;Bed files (*.bed);;All files (*)")
        if not path_str:
            return
        p = Path(path_str)
        if p.suffix.lower() == ".bed":
            self._load_bed_file(p)
        else:
            self._import_bed_dxf(p)

    def _on_import_bed(self) -> None:
        """Import a bed DXF (kept for the menu / tests; the toolbar uses the combined
        Load DXF/BED button)."""
        path_str, _ = QFileDialog.getOpenFileName(
            self, "Import bed DXF", self._prefs.get("last_output_dir") or "",
            "DXF files (*.dxf);;All files (*)")
        if path_str:
            self._import_bed_dxf(Path(path_str))

    def _on_load_bed(self) -> None:
        """Open a saved `.bed` worktable file (kept for the menu / tests)."""
        path_str, _ = QFileDialog.getOpenFileName(
            self, "Load bed", self._prefs.get("last_output_dir") or "",
            "Bed files (*.bed);;All files (*)")
        if path_str:
            self._load_bed_file(Path(path_str))

    def _on_load_default_bed(self) -> None:
        """Load the shipped Guild fixture (always the built-in bed, not the user
        default — this is the explicit 'reset to Guild' action)."""
        from guildmodel.core.cam.worktable import default_worktable
        try:
            wt = default_worktable()
        except Exception:
            self.append_log("[worktable] could not load the Guild bed:\n"
                            + traceback.format_exc())
            return
        self._apply_new_worktable(wt, status_msg="Loaded the Guild standard bed")

    def _on_set_default_bed(self) -> None:
        """Make the current bed the user's default (loads in every new session)."""
        if self._worktable is None:
            return
        from guildmodel.core.cam.worktable import save_user_default_bed
        try:
            save_user_default_bed(self._worktable)
        except Exception:
            self.append_log("[worktable] set-default failed:\n" + traceback.format_exc())
            QMessageBox.critical(self, "Set default failed", "See the log for details.")
            return
        self._bed_prompt_answered = True      # current == default; the save prompt is moot
        self.append_log("[worktable] saved as the default bed")
        self.status_lbl.setText("This bed is now the default")

    # ---- worktable undo / redo (M7.4 UX) -----------------------------------

    def _wt_snapshot(self) -> None:
        """Push the current bed onto the undo stack before a structural edit; clears
        the redo stack and caps the history."""
        if self._worktable is None:
            return
        self._wt_undo.append(self._worktable.model_copy(deep=True))
        del self._wt_undo[:-30]               # keep the last 30 edits
        self._wt_redo.clear()
        self._refresh_wt_undo_buttons()

    def _refresh_wt_undo_buttons(self) -> None:
        if hasattr(self, "_bed_undo_btn"):
            self._bed_undo_btn.setEnabled(bool(self._wt_undo))
            self._bed_redo_btn.setEnabled(bool(self._wt_redo))

    def _on_wt_undo(self) -> None:
        if not self._wt_undo or self._worktable is None:
            return
        self._wt_redo.append(self._worktable.model_copy(deep=True))
        self._worktable = self._wt_undo.pop()
        self._after_wt_restore("Undo")

    def _on_wt_redo(self) -> None:
        if not self._wt_redo or self._worktable is None:
            return
        self._wt_undo.append(self._worktable.model_copy(deep=True))
        self._worktable = self._wt_redo.pop()
        self._after_wt_restore("Redo")

    def _after_wt_restore(self, label: str) -> None:
        """Re-bind the canvas/panel to a bed restored by undo/redo (keeps the maker's
        zoom — a structural change doesn't need a refit)."""
        self._clear_nest()
        self.bed_canvas.set_selected(None)
        self.bed_canvas.refresh(self._worktable)
        self.bed_canvas.update_work_area(
            self._worktable.work_area_width_mm, self._worktable.work_area_height_mm)
        self._refresh_worktable_panel()
        self._bed_prompt_answered = False
        self._mark_dirty()
        self._refresh_wt_undo_buttons()
        self.append_log(f"[worktable] {label}")

    # ---- default-bed prompt (M7.4 UX) --------------------------------------

    def _bed_differs_from_default(self) -> bool:
        """True when the current bed is not the session default (user default, else the
        shipped Guild bed) — the condition to offer 'set as default'."""
        from guildmodel.core.cam.worktable import default_worktable, load_user_default_bed
        if self._worktable is None:
            return False
        try:
            base = (load_user_default_bed() or default_worktable()).model_dump(mode="json")
        except Exception:
            return False
        return self._worktable.model_dump(mode="json") != base

    def _maybe_prompt_default_bed(self) -> None:
        """On save / nested-NC export of a changed bed, offer to make it the default —
        once per bed change, and only while the maker hasn't opted out (M7.4)."""
        if self._worktable is None or self._bed_prompt_answered:
            return
        if not self._prefs.get("prompt_set_default_bed", True):
            return
        if not self._bed_differs_from_default():
            return
        from guildmodel.core.cam.worktable import save_user_default_bed
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Question)
        box.setWindowTitle("Set default bed?")
        box.setText("This worktable differs from your default bed.")
        box.setInformativeText(
            "Make it your default so it loads automatically in new sessions?")
        box.setStandardButtons(
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
        box.setDefaultButton(QMessageBox.StandardButton.No)
        cb = QCheckBox("Don't ask again")
        box.setCheckBox(cb)
        res = box.exec()
        self._bed_prompt_answered = True
        if cb.isChecked():
            self._prefs["prompt_set_default_bed"] = False
            prefs_mod.save(self._prefs)
        if res == QMessageBox.StandardButton.Yes:
            try:
                save_user_default_bed(self._worktable)
                self.append_log("[worktable] set as the default bed")
                self.status_lbl.setText("Default bed updated")
            except Exception:
                self.append_log("[worktable] could not write the default bed:\n"
                                + traceback.format_exc())

    def _maybe_prompt_part_defaults(self) -> None:
        """On an explicit Save, offer to adopt this project's part setup — each
        part's program zero and stock, the temples' snap to blank end and stock
        side — as the shop defaults (Preferences ▸ Parts), when it differs from
        them.

        One checkbox per departure (`PartDefaultsOffer`), and once per line:
        every line shown is remembered for the session, adopted or left, so
        saving again asks nothing and a further change asks about that change
        alone. "Don't ask again" clears `prompt_set_part_defaults`, which
        Preferences ▸ General ▸ Prompts turns back on. Not asked on autosave or
        on the silent save after a worktable program — those are not the maker
        saving their work."""
        if not self._prefs.get("prompt_set_part_defaults", True):
            return
        offered = getattr(self, "_part_defaults_offered", None) or set()
        deps = [d for d in part_defaults_mod.departures(self._workspaces, self._prefs)
                if d.key() not in offered]
        if not deps:
            return
        from guildmodel.gui.widgets.part_defaults_page import PartDefaultsOffer
        dlg = PartDefaultsOffer(deps, self)
        accepted = dlg.exec() == QDialog.DialogCode.Accepted
        self._part_defaults_offered = offered | {d.key() for d in deps}
        if dlg.dont_ask.isChecked():
            self._prefs["prompt_set_part_defaults"] = False
        chosen = dlg.chosen() if accepted else []
        if chosen:
            part_defaults_mod.adopt(self._prefs, chosen)
            self.append_log("[parts] Defaults updated: "
                            + "; ".join(d.text() for d in chosen))
            self.status_lbl.setText("Part defaults updated")
        prefs_mod.save(self._prefs)

    def _on_bed_size_changed(self, _val: float = 0.0) -> None:
        """Bed work-envelope W/H edited — resize the worktable in place (M7.4)."""
        if self._worktable is None:
            return
        w = float(self._bed_width_spin.value())
        h = float(self._bed_height_spin.value())
        self._worktable.work_area_width_mm = w
        self._worktable.work_area_height_mm = h
        self._refresh_bed_zero_note()           # a center or far-corner zero moves with it
        self.bed_canvas.update_work_area(w, h)
        self._bed_removal = None            # bed sim / nest bounds depend on the envelope
        self._bed_report = None
        self._bed_prompt_answered = False   # a changed bed re-arms the default prompt
        self._mark_dirty()

    def _on_perimeter_selected(self) -> None:
        """The maker clicked the bed perimeter — select the work envelope: clear any
        region selection and focus the size fields (M7.4)."""
        if self._worktable is None:
            return
        self._bed_region_list.blockSignals(True)
        self._bed_region_list.clearSelection()
        self._bed_region_list.setCurrentItem(None)
        self._bed_region_list.blockSignals(False)
        self._bed_role_combo.setEnabled(False)
        self._bed_remove_btn.setEnabled(False)
        if self._bed_width_spin.isEnabled():
            self._bed_width_spin.setFocus()
        self.status_lbl.setText(
            f"Bed work envelope: {self._worktable.work_area_width_mm:.0f} × "
            f"{self._worktable.work_area_height_mm:.0f} mm")

    def _on_remove_region(self) -> None:
        """Delete the selected region from the bed (a sliver or a leftover face)."""
        zid = self.bed_canvas.selected_id()
        if zid is None or self._worktable is None:
            return
        try:
            z = self._worktable.zone(zid)
        except KeyError:
            return
        self._wt_snapshot()                # undoable
        self._worktable.zones = [zz for zz in self._worktable.zones if zz.id != zid]
        self._clear_nest()                 # the nest referenced the old zone set
        self.bed_canvas.set_selected(None)
        self.bed_canvas.refresh(self._worktable)
        self._refresh_worktable_panel()
        self._bed_prompt_answered = False
        self._mark_dirty()
        self.append_log(f"[worktable] removed region {z.label or z.id}")

    # ---- nesting (BUILDPLAN M7.6) ------------------------------------------

    def _clear_nest(self) -> None:
        """Drop the ops nest the last Generate built and the bed simulation it
        fed (M20). The saved placements stay; `_clear_placements` is the one
        that forgets them."""
        self._nest = None
        self._nest_specs = None
        self._bed_removal = None              # the bed sim no longer matches
        self._bed_report = None
        self._update_view_toggles()

    def _clear_placements(self) -> None:
        """A new drawing: no placements and no bed program (M20)."""
        from guildmodel.core.project.schema import WorktableNest
        self._wt_nest = WorktableNest()
        self._wt_programs = {}
        self._wt_setup = self._wt_machine = self._wt_report = None
        self._wt_last_violations = []
        self._selected_placement_zone = None
        self._clear_nest()
        if hasattr(self, "_bed_nest_status"):
            self._bed_nest_status.setText("")
        self.bed_canvas.clear_nest()
        self._refresh_bed_parts_list()
        self._refresh_bed_program_state()

    # ---- parts on the bed: ids, footprints, keys, chips (BUILDPLAN M19 / M20)

    def _component_id(self, ws) -> str:
        """The id a saved placement is matched by: the part's kind, numbered
        when a kind repeats (`component_workspace.component_ids`), unique in a
        project and stable across a reopen. Not the source workspace — both
        base-curve blocks come from the front's drawing."""
        for w, cid in zip(self._workspaces, component_ids(self._workspaces)):
            if w is ws:
                return cid
        return ws.kind.value

    def _workspace_by_id(self, cid: str):
        return next((w for w in self._workspaces if self._component_id(w) == cid), None)

    def _workspace_by_zone(self, zone_id: str):
        pl = self._wt_nest.on_zone(zone_id)
        return self._workspace_by_id(pl.component_id) if pl is not None else None

    def _bed_workspaces(self) -> list:
        """The buildable components on the bed, in tab order."""
        return [self._workspaces[i] for i in self._buildable_workspaces()
                if self._workspaces[i].on_bed]

    def _parts_off_bed(self) -> list:
        """The buildable components left off the bed, for the setup sheet."""
        return [self._workspaces[i] for i in self._buildable_workspaces()
                if not self._workspaces[i].on_bed]

    def _bed_targets(self) -> list:
        """The parts the bed program cuts: on the bed, placed on a zone that exists."""
        out = []
        for ws in self._bed_workspaces():
            pl = self._wt_nest.get(self._component_id(ws))
            if pl is not None and self._zone_or_none(pl.zone_id) is not None:
                out.append(ws)
        return out

    def _bed_can_generate(self) -> bool:
        return bool(self._bed_targets())

    def _bed_placements(self) -> list:
        """The ops nest's placements for the parts on the bed (M19), once
        Generate has built it; a placement no workspace speaks for is on the
        bed."""
        if self._nest is None:
            return []
        off = {ws.label for ws in self._workspaces if not ws.on_bed}
        return [pl for pl in self._nest.placements if pl.label not in off]

    def _params_of(self, ws):
        """The part's parameters: the dock's for the active component, the
        workspace's otherwise — the rule `_stock_top_for_kind` keeps."""
        from guildmodel.core.project.schema import component_param_field
        field = component_param_field(ws.kind)
        active = ws is self._active_workspace()
        if field == "castle":
            return (self.params.castle_params() if active or ws.castle_params is None
                    else ws.castle_params)
        if field == "temple":
            return (self.params.temple_params() if active or ws.temple_params is None
                    else ws.temple_params)
        return (self.params.block_params() if active or ws.block_params is None
                else ws.block_params)

    def _overrides_of(self, ws):
        return (self.params.cam_overrides() if ws is self._active_workspace()
                else ws.cam_overrides)

    def _footprint_for(self, ws):
        """The part's blank and cut in its design frame (`cam.placement`), or
        None when it cannot be built."""
        from guildmodel.core.cam.placement import (
            footprint_block, footprint_front, footprint_temple)
        from guildmodel.core.project.schema import ComponentKind
        cid = self._component_id(ws)
        tools = _tools_cfg()
        try:
            if ws.kind == ComponentKind.FRAME_FRONT and ws.castle_ready:
                return footprint_front(cid, ws.label, ws.outline_poly, self._params_of(ws),
                                       self.params.cam_params(), tools,
                                       lenses=(ws.lens_od, ws.lens_os))
            if ws.is_temple:
                return footprint_temple(cid, ws.kind.value, ws.label, ws.outline_poly,
                                        ws.hinge_polys, self._params_of(ws), tools)
            if self._is_block_workspace(ws):
                return footprint_block(cid, ws.kind.value, ws.label, ws.lens_od,
                                       self._params_of(ws), tools)
        except Exception:                                    # noqa: BLE001
            self.append_log(f"[nest] {ws.label}: no footprint:\n" + traceback.format_exc())
        return None

    def _zone_or_none(self, zone_id: str):
        if self._worktable is None or not zone_id:
            return None
        try:
            return self._worktable.zone(zone_id)
        except KeyError:
            return None

    def _part_key(self, ws) -> str:
        """What the part's design-frame ops depend on (`cam.placement`)."""
        from guildmodel.core.cam.placement import geometry_fingerprint, part_program_key
        cam = self.params.cam_params()
        return part_program_key(
            ws.kind.value, self._params_of(ws), cam, cam_overrides=self._overrides_of(ws),
            material=self.params.material_name(), machine=cam.machine_name,
            geometry=geometry_fingerprint(ws.layers, ws.engraving_text, ws.drawing_offset),
            tools=_tools_cfg())

    def _program_key_for(self, ws, pl) -> str:
        from guildmodel.core.cam.placement import placement_key, program_key
        return program_key(self._part_key(ws),
                           placement_key(pl, self._zone_or_none(pl.zone_id), self._worktable))

    def _current_bed_key(self) -> str:
        """The key the whole bed program has now: every target's."""
        from guildmodel.core.cam.placement import bed_program_key
        return bed_program_key([
            self._program_key_for(ws, self._wt_nest.get(self._component_id(ws)))
            for ws in self._bed_targets()])

    def _placement_state(self, ws, *, keep_outs=None) -> tuple[str, str]:
        """``(chip, where)`` for a component — *unplaced*, *off*, *collision*,
        *stale* or *placed* (M20 §5.2.3) — and the zone it sits on."""
        from guildmodel.core.cam.placement import footprint_violations, off_bed_violations
        pl = self._wt_nest.get(self._component_id(ws))
        if pl is None:
            return ("unplaced", "not placed")
        zone = self._zone_or_none(pl.zone_id)
        if zone is None:
            return ("unplaced", f"zone {pl.zone_id} is gone")
        where = zone.label or zone.id
        if not ws.on_bed:
            return ("off", f"{where} (off)")
        fp = self._footprint_for(ws)
        if fp is None:
            return ("unplaced", f"{where} · cannot be built")
        if (footprint_violations(fp, pl, self._worktable, keep_outs)
                or off_bed_violations(fp, pl, self._worktable)):
            return ("collision", f"{where} · collision")
        if not self._wt_programs or pl.program_key != self._program_key_for(ws, pl):
            return ("stale", f"{where} · needs Generate")
        return ("placed", where)

    def _bed_program_state(self) -> tuple[str, str]:
        """The worst chip over the parts on the bed, and what to do about it."""
        states = [self._placement_state(ws)[0] for ws in self._bed_workspaces()]
        if not states:
            return ("none", "No parts on the bed.")
        for chip, text in (
                ("collision", "A part reaches a keep-out: move it, then Generate."),
                ("unplaced", "A part is not placed: Auto-place, then Generate."),
                ("stale", "The bed program needs Generate.")):
            if chip in states:
                return (chip, text)
        if not self._wt_programs or self._wt_nest.program_key != self._current_bed_key():
            return ("stale", "The bed program needs Generate.")
        return ("placed", "The bed program is current.")

    def _refresh_bed_parts_list(self) -> None:
        """Rebuild the Parts rows: every enabled component, its box bound to
        `on_bed`, where it sits and its chip (M19, M20)."""
        if not hasattr(self, "_bed_parts_list"):
            return
        from guildmodel.core.cam.placement import keep_out_shapes
        lst = self._bed_parts_list
        keep = keep_out_shapes(self._worktable) if self._worktable is not None else []
        rows: list[tuple[int, str, bool]] = []
        for i, ws in enumerate(self._workspaces):
            if not ws.enabled:
                continue
            _chip, where = self._placement_state(ws, keep_outs=keep)
            rows.append((i, f"{ws.label}  ·  {where}", ws.on_bed))
        lst.blockSignals(True)
        have = [lst.item(r).data(Qt.ItemDataRole.UserRole) for r in range(lst.count())]
        if have == [i for i, _, _ in rows]:
            # The same parts: update the rows in place. A rebuild here would
            # delete the very item whose check just changed, under its signal.
            for r, (_, text, on) in enumerate(rows):
                it = lst.item(r)
                it.setText(text)
                it.setCheckState(Qt.CheckState.Checked if on else Qt.CheckState.Unchecked)
        else:
            cur = lst.currentItem()
            current = cur.data(Qt.ItemDataRole.UserRole) if cur is not None else None
            lst.clear()
            for i, text, on in rows:
                it = QListWidgetItem(text)
                it.setFlags(it.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                it.setCheckState(Qt.CheckState.Checked if on else Qt.CheckState.Unchecked)
                it.setData(Qt.ItemDataRole.UserRole, i)
                lst.addItem(it)
                if i == current:
                    lst.setCurrentItem(it)
        lst.blockSignals(False)

    def _refresh_bed_program_state(self) -> None:
        """The Program group's line and its buttons follow the chips (M20)."""
        if not hasattr(self, "_bed_program_label"):
            return
        _state, text = self._bed_program_state()
        self._bed_program_label.setText(text)
        can = self._bed_can_generate()
        self._bed_gen_btn.setEnabled(can)
        self._bed_sim_btn.setEnabled(can)
        self._bed_sheet_btn.setEnabled(bool(self._wt_setup))
        self._bed_replace_btn.setEnabled(bool(self._wt_nest.placements))
        if self._on_worktable_tab():
            self._act_export_nc.setEnabled(bool(self._wt_programs))
        self._update_view_toggles()

    def _bed_parts_item(self, label: str):
        for r in range(self._bed_parts_list.count()):
            it = self._bed_parts_list.item(r)
            i = it.data(Qt.ItemDataRole.UserRole)
            if 0 <= i < len(self._workspaces) and self._workspaces[i].label == label:
                return it
        return None

    def _on_bed_part_item_changed(self, item) -> None:
        i = item.data(Qt.ItemDataRole.UserRole)
        if not (0 <= i < len(self._workspaces)):
            return
        on = item.checkState() == Qt.CheckState.Checked
        ws = self._workspaces[i]
        if on != ws.on_bed:
            self._set_part_on_bed(ws, on)

    def _set_part_on_bed(self, ws, on: bool) -> None:
        """Put a part on the bed or take it off: the one path the Parts box,
        Delete on a footprint and the footprint's menu all go through."""
        ws.on_bed = bool(on)
        self.append_log(f"[nest] {ws.label}: {'on the bed' if on else 'off the bed'}.")
        if not on:
            pl = self._wt_nest.get(self._component_id(ws))
            if pl is not None and pl.zone_id == self._selected_placement_zone:
                self._selected_placement_zone = None
        self._after_placement_change()

    def _on_bed_parts_row(self, row: int) -> None:
        """A Parts row was picked — select that part's footprint on the bed."""
        if row < 0:
            return
        it = self._bed_parts_list.item(row)
        i = it.data(Qt.ItemDataRole.UserRole) if it is not None else -1
        if not (0 <= i < len(self._workspaces)):
            return
        ws = self._workspaces[i]
        pl = self._wt_nest.get(self._component_id(ws)) if ws.on_bed else None
        zone = pl.zone_id if pl is not None and self._zone_or_none(pl.zone_id) else None
        self._selected_placement_zone = zone
        self.bed_canvas.set_selected_placement(zone)
        self._sync_rotation_controls()

    def _on_bed_component_removed(self, zone_id: str) -> None:
        """Delete on a selected footprint, or Remove from bed in its menu: the
        same as unchecking the part's box."""
        ws = self._workspace_by_zone(zone_id)
        if ws is not None:
            self._set_part_on_bed(ws, False)

    def _materials_cfg(self) -> dict:
        """Every material preset, as the posting paths read them."""
        import yaml
        config_dir = Path(__file__).parent.parent / "config"
        return yaml.safe_load((config_dir / "materials.yaml").read_text(encoding="utf-8"))

    def _posting_limits(self, cam):
        """The (machine profile, material dict) any posting path must clamp against.

        Nesting builds the ops and the worktable post consumes them, so both have to
        resolve the same pair — one place to read it from (INCIDENT-2026-07-29)."""
        import yaml
        config_dir = Path(__file__).parent.parent / "config"
        from guildmodel.core.post.machine import load_machine_profile
        mats_cfg = yaml.safe_load((config_dir / "materials.yaml").read_text(encoding="utf-8"))
        mat_name = self.params.material_name()
        return (load_machine_profile(cam.machine_name, config_dir),
                mats_cfg.get(mat_name.split()[0].lower(), mats_cfg["acetate"]))

    def _on_nest_components(self) -> None:
        """Auto-place (BUILDPLAN M20): put every part without a placement on a
        free zone of its role, at once and with no program in hand. Nest
        Components used to generate every program first; generation is
        Generate's now."""
        from guildmodel.core.cam.placement import auto_place
        self._ensure_worktable()
        if not self._worktable.placement_zones():
            QMessageBox.information(
                self, "No placement zones",
                "Tag at least one zone with a part's role (frame-front, temple, "
                "base-curve) before placing. Keep-outs alone hold nothing.")
            return
        self._sync_active_workspace()        # the active component's dock edits
        fps = [fp for fp in (self._footprint_for(self._workspaces[i])
                             for i in self._buildable_workspaces()) if fp is not None]
        if not fps:
            QMessageBox.information(
                self, "Nothing to place",
                "Open a drawing (or a matched frame) so there are parts to place "
                "on the bed.")
            return
        made = auto_place(fps, self._worktable, self._wt_nest)
        for pl in made:
            ws = self._workspace_by_id(pl.component_id)
            self.append_log(f"[nest] {ws.label if ws else pl.component_id} → {pl.zone_id} "
                            f"at ({pl.dx:.1f}, {pl.dy:.1f}) mm, {pl.rotation_deg:.0f}°")
        for fp in fps:
            pl = self._wt_nest.get(fp.component_id)
            if pl is None or self._zone_or_none(pl.zone_id) is None:
                self.append_log(f"[nest]   {fp.label}: no free {fp.kind} zone — unplaced")
        if not made:
            self.append_log("[nest] Every part that has a zone is already placed.")
        self._after_placement_change()

    def _on_replace_all(self) -> None:
        """Re-place all: forget every placement, nudges and turns included, and
        auto-place afresh — behind a confirmation."""
        from guildmodel.core.project.schema import WorktableNest
        if self._wt_nest.placements:
            res = QMessageBox.question(
                self, "Re-place all",
                "Forget every placement on the bed — nudges and rotations included — "
                "and place every part again on its zone?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No)
            if res != QMessageBox.StandardButton.Yes:
                return
        self._wt_nest = WorktableNest()
        self._selected_placement_zone = None
        self._on_nest_components()

    def _after_placement_change(self) -> None:
        """A placement moved, turned, came or went: the ops nest and the bed
        simulation describe a bed that no longer exists."""
        self._clear_nest()
        self._refresh_nest_render()
        self._mark_dirty()

    def _refresh_nest_render(self) -> None:
        """The canvas footprints from the saved placements (M20): the blank and
        the cut of every part on the bed under its placement, the live
        clearance per footprint, then the status line, the rows and the
        Program line."""
        from guildmodel.core.cam.placement import (
            footprint_violations, keep_out_shapes, off_bed_violations, placed)
        if not hasattr(self, "bed_canvas"):
            return
        if self._worktable is None:
            self.bed_canvas.clear_nest()
            self._refresh_bed_parts_list()
            self._refresh_bed_program_state()
            return
        keep = keep_out_shapes(self._worktable)
        dicts: list[dict] = []
        all_viol: list[str] = []
        n_on = n_off = n_unplaced = 0
        for i in self._buildable_workspaces():
            ws = self._workspaces[i]
            pl = self._wt_nest.get(self._component_id(ws))
            if pl is None or self._zone_or_none(pl.zone_id) is None:
                n_unplaced += 1
                continue
            if not ws.on_bed:
                n_off += 1
                continue
            fp = self._footprint_for(ws)
            if fp is None:
                continue
            n_on += 1
            viol = (footprint_violations(fp, pl, self._worktable, keep)
                    + off_bed_violations(fp, pl, self._worktable))
            all_viol += viol
            cut = placed(fp.cut, pl)
            geoms = list(getattr(cut, "geoms", [cut]))
            paths = ([[(x, y) for x, y in g.exterior.coords] for g in geoms]
                     + [[(x, y) for x, y in r.coords] for g in geoms for r in g.interiors])
            blanks = ([[(x, y) for x, y in placed(fp.blank, pl).exterior.coords]]
                      + [[(x, y) for x, y in placed(e, pl).exterior.coords] for e in fp.extras])
            dicts.append({"zone_id": pl.zone_id, "component_id": pl.component_id,
                          "role": ws.kind.value, "label": ws.label, "paths": paths,
                          "blank": blanks, "violated": bool(viol)})
        self.bed_canvas.set_nest(dicts)
        for v in all_viol:
            if v not in self._wt_last_violations:
                self.append_log(f"[nest] ⚠ {v}")
        self._wt_last_violations = list(all_viol)
        if hasattr(self, "_bed_nest_status"):
            if n_on or n_off or n_unplaced:
                bits = [f"{n_on} on the bed"]
                if n_off:
                    bits.append(f"{n_off} off")
                if n_unplaced:
                    bits.append(f"{n_unplaced} unplaced")
                bits.append("clear" if not all_viol else f"{len(all_viol)} collision(s)")
                self._bed_nest_status.setText(
                    " · ".join(bits) + ".  Drag a footprint to move it; R turns it.")
            else:
                self._bed_nest_status.setText("")
        if n_on and self._on_worktable_tab():
            self.status_lbl.setText(
                "Bed — " + ("all clear" if not all_viol
                            else f"{len(all_viol)} keep-out collision(s)"))
        if self._selected_placement() is None:
            self._selected_placement_zone = None
        self.bed_canvas.set_selected_placement(self._selected_placement_zone)
        self._sync_rotation_controls()
        self._refresh_bed_parts_list()
        self._refresh_bed_program_state()

    def _on_component_nudged(self, zone_id: str, dx: float, dy: float,
                             snap: bool = True) -> None:
        """A footprint was dragged on the bed: move its placement and settle it
        (M20 session two): a blank pushed past the pocket's wall comes back
        flush to it, and one dropped within 3 mm of an end, the center or the
        stop snaps there; Shift drops it exactly where it is. An arrow-key step
        (`_on_component_stepped`) is never snapped, or a 0.1 mm step would be
        undone at once."""
        from guildmodel.core.cam.placement import nudge, snap_to_zone
        pl = self._wt_nest.on_zone(zone_id)
        ws = self._workspace_by_zone(zone_id)
        if pl is None or ws is None:
            return
        nudge(pl, dx, dy)
        shift = bool(QApplication.keyboardModifiers() & Qt.KeyboardModifier.ShiftModifier)
        zone = self._zone_or_none(pl.zone_id)
        fp = self._footprint_for(ws) if (snap and not shift) else None
        if zone is not None and fp is not None and snap_to_zone(fp, pl, zone):
            self.append_log(f"[nest] {ws.label}: settled on {zone.label or zone.id}.")
        self._after_placement_change()

    def _on_component_stepped(self, zone_id: str, dx: float, dy: float) -> None:
        self._on_component_nudged(zone_id, dx, dy, snap=False)

    # ---- the selected placement: rotate, nudge, send (M-UX → M20) ----------

    def _selected_placement(self):
        """The saved placement selected on the bed, or None. A part off the bed
        is not on the canvas and cannot be selected."""
        if not self._selected_placement_zone:
            return None
        pl = self._wt_nest.on_zone(self._selected_placement_zone)
        ws = self._workspace_by_id(pl.component_id) if pl is not None else None
        if (pl is None or ws is None or not ws.on_bed
                or self._zone_or_none(pl.zone_id) is None):
            return None
        return pl

    def _selected_workspace(self):
        pl = self._selected_placement()
        return self._workspace_by_id(pl.component_id) if pl is not None else None

    def _set_rotation_controls_enabled(self, on: bool) -> None:
        for w in (self._bed_rot_ccw, self._bed_rot_cw, self._bed_rot_180,
                  self._bed_rot_spin, self._bed_nudge_x, self._bed_nudge_y,
                  self._bed_part_zone_combo, self._bed_snap_btn):
            w.setEnabled(on)

    def _sync_rotation_controls(self) -> None:
        """Reflect the selected placement on the part controls: the label, the
        angle, the offset, and the zones it could go to."""
        if not hasattr(self, "_bed_sel_label"):
            return
        pl = self._selected_placement()
        ws = self._selected_workspace()
        cb = self._bed_part_zone_combo
        if pl is None or ws is None:
            self._bed_sel_label.setText(
                "Click a footprint on the bed, or a row above, to select it.")
            self._set_rotation_controls_enabled(False)
            cb.blockSignals(True)
            cb.clear()
            cb.blockSignals(False)
            return
        self._set_rotation_controls_enabled(True)
        self._bed_sel_label.setText(f"Selected: {ws.label}  ·  {pl.rotation_deg:.0f}°")
        for sp, val in ((self._bed_rot_spin, pl.rotation_deg % 360.0),
                        (self._bed_nudge_x, pl.dx), (self._bed_nudge_y, pl.dy)):
            sp.blockSignals(True)
            sp.setValue(val)
            sp.blockSignals(False)
        from guildmodel.core.project.schema import BedRole
        taken = {p.zone_id for p in self._wt_nest.placements if p is not pl}
        cb.blockSignals(True)
        cb.clear()
        for z in self._worktable.placement_zones():
            if z.role != BedRole(ws.kind.value) or z.id in taken:
                continue
            cb.addItem(z.label or z.id, z.id)
        idx = cb.findData(pl.zone_id)
        cb.setCurrentIndex(idx if idx >= 0 else 0)
        cb.blockSignals(False)

    def _on_bed_placement_selected(self, zone_id: str) -> None:
        """A footprint was clicked on the bed — target the part controls at it,
        and show the same part picked on the Parts rows (M19)."""
        self._selected_placement_zone = zone_id or None
        self._sync_rotation_controls()
        if hasattr(self, "_bed_parts_list"):
            ws = self._selected_workspace()
            it = self._bed_parts_item(ws.label) if ws is not None else None
            self._bed_parts_list.blockSignals(True)
            self._bed_parts_list.setCurrentItem(it)
            self._bed_parts_list.blockSignals(False)

    def _rotate_selected_placement(self, ddeg: float) -> None:
        pl = self._selected_placement()
        ws = self._selected_workspace()
        if pl is None or ws is None:
            return
        self._rotate_placement(ws, pl, ddeg)

    def _rotate_placement(self, ws, pl, ddeg: float) -> None:
        """Spin a placement about its blank's center, so it stays in its pocket."""
        from guildmodel.core.cam.placement import rotate_about_center
        fp = self._footprint_for(ws)
        if fp is None:
            return
        rotate_about_center(fp, pl, ddeg)
        self.append_log(f"[nest] Rotated {ws.label} to {pl.rotation_deg:.0f}°.")
        self._after_placement_change()

    def _on_snap_selected_placement(self) -> None:
        pl = self._selected_placement()
        if pl is not None:
            self._snap_placement(pl.zone_id)

    def _on_component_snapped(self, zone_id: str) -> None:
        """S on the canvas, or its menu (M20 session two)."""
        self._snap_placement(zone_id)

    def _snap_placement(self, zone_id: str) -> None:
        """Push the part flush to its zone's stop, else to the end it is nearer,
        keeping the orientation — the Snap the maker asked for: a 160 mm blank
        flipped 180° in a 170 mm zone goes flush to either end as it is."""
        from guildmodel.core.cam.placement import register_to_zone
        pl = self._wt_nest.on_zone(zone_id)
        ws = self._workspace_by_zone(zone_id)
        zone = self._zone_or_none(zone_id)
        if pl is None or ws is None or zone is None:
            return
        from guildmodel.core.cam.placement import zone_targets
        fp = self._footprint_for(ws)
        if fp is None:
            return
        self._selected_placement_zone = zone_id
        tx, ty = zone_targets(fp, pl, zone)
        if register_to_zone(fp, pl, zone, nearest=True):
            name_x = min(tx.items(), key=lambda kv: abs(kv[1]))[0]
            name_y = min(ty.items(), key=lambda kv: abs(kv[1]))[0]
            where = {"left": "the left end", "right": "the right end"}.get(name_x) or {
                "bottom": "the bottom", "top": "the top"}.get(name_y, "the center")
            self.append_log(f"[nest] {ws.label}: snapped to {where} of {zone.label or zone.id}.")
            self._after_placement_change()
        else:
            self._sync_rotation_controls()

    def _on_component_rotated(self, zone_id: str, ddeg: float) -> None:
        """R / Shift+R on the canvas, or its menu (M20)."""
        pl = self._wt_nest.on_zone(zone_id)
        ws = self._workspace_by_zone(zone_id)
        if pl is None or ws is None:
            return
        self._selected_placement_zone = zone_id
        self._rotate_placement(ws, pl, ddeg)

    def _on_component_sent(self, zone_id: str, target_zone_id: str) -> None:
        """Send to zone… from the canvas menu (M20)."""
        self._send_placement_to(zone_id, target_zone_id)

    def _send_placement_to(self, zone_id: str, target_zone_id: str) -> None:
        from guildmodel.core.cam.placement import send_to_zone
        pl = self._wt_nest.on_zone(zone_id)
        ws = self._workspace_by_zone(zone_id)
        zone = self._zone_or_none(target_zone_id)
        if pl is None or ws is None or zone is None or target_zone_id == zone_id:
            return
        if self._wt_nest.on_zone(target_zone_id) is not None:
            QMessageBox.information(self, "Zone taken",
                                    f"{zone.label or zone.id} already holds a part.")
            return
        fp = self._footprint_for(ws)
        if fp is None:
            return
        send_to_zone(fp, pl, zone)
        self._selected_placement_zone = target_zone_id
        self.append_log(f"[nest] {ws.label} → {zone.label or zone.id}.")
        self._after_placement_change()

    def _on_bed_part_zone_combo(self, idx: int) -> None:
        pl = self._selected_placement()
        if pl is None or idx < 0:
            return
        target = self._bed_part_zone_combo.itemData(idx)
        if target and target != pl.zone_id:
            self._send_placement_to(pl.zone_id, target)

    def _on_bed_rot_spin(self) -> None:
        """The absolute-angle spinbox was edited — rotate to that bed angle."""
        pl = self._selected_placement()
        if pl is None:
            return
        delta = float(self._bed_rot_spin.value()) - pl.rotation_deg
        if abs(delta) > 1e-6:
            self._rotate_selected_placement(delta)

    def _on_bed_nudge_spin(self) -> None:
        """The X / Y offset spins: an absolute placement."""
        from guildmodel.core.cam.placement import nudge
        pl = self._selected_placement()
        if pl is None:
            return
        dx = float(self._bed_nudge_x.value()) - pl.dx
        dy = float(self._bed_nudge_y.value()) - pl.dy
        if abs(dx) > 1e-6 or abs(dy) > 1e-6:
            nudge(pl, dx, dy)
            self._after_placement_change()

    def _bed_safe_z(self, cam, placed=None) -> float:
        """Safe rapid height above the tallest obstacle on the bed — the tallest
        stock OR the hold-downs (so rapids clear the screw heads / clamps, M7.12.3).

        The stock is the *placed parts'* stock: the front's blank plus its pad
        block, a temple's or a template's blank thickness — the numbers the
        single-part programs already post against. The bed's zone thickness,
        and a sub-zone's (the nosepad block's, since 2.3.2), is the fixture's
        nominal and is kept as a floor; until 2026-09-26 it
        was the only input, and an 8 mm blank on a 6 mm pad block put every
        rapid of the bed program 1 mm inside the pad block.

        `placed` is ``(kind, zone id)`` for each part the program will place;
        the nest on hand when not given. A program about to be posted names
        its own: worked out from the nest of the last program, the first post
        of a session found no part and cleared the hold-downs alone (the
        release check of 2026-12-06, 13 mm over a 10 mm front).
        """
        if placed is None:
            placed = [(pl.kind, pl.zone_id) for pl in self._bed_placements()]
        tops: list[float] = []
        for kind, zone_id in placed:
            z = self._worktable.zone(zone_id) if self._worktable else None
            if z is not None:
                tops.extend(z.stock_tops())        # the zone's and its sub-zone's
            top = self._stock_top_for_kind(kind)
            if top is not None:
                tops.append(top)
        if self._worktable is not None:
            tops.append(float(self._worktable.hold_down_height_mm))
        return (max(tops) if tops else 12.0) + cam.safe_z_clearance_mm

    def _stock_top_for_kind(self, kind: str) -> float | None:
        """The stock top of the component of this kind, from its own params
        (the panel's for the active one, the workspace's otherwise)."""
        from guildmodel.core.project.schema import component_param_field
        ws = next((w for w in self._workspaces if w.kind.value == kind), None)
        if ws is None:
            return None
        field = component_param_field(ws.kind)
        active = ws is self._active_workspace()
        try:
            if field == "castle":
                p = self.params.castle_params() if active or ws.castle_params is None else ws.castle_params
                return float(p.stock.total_pad_height_mm)
            if field == "temple":
                p = self.params.temple_params() if active or ws.temple_params is None else ws.temple_params
                return float(p.blank_thickness_mm)
            p = self.params.block_params() if active or ws.block_params is None else ws.block_params
            return float(p.blank_thickness_mm)
        except Exception:                                    # noqa: BLE001
            return None

    def _on_holddown_height_changed(self, val: float) -> None:
        """Hold-down height edited — store it on the bed and drop the cached bed sim
        (the collision check + the program's safe-Z depend on it, M7.12.3)."""
        if self._worktable is not None:
            self._worktable.hold_down_height_mm = float(val)
            self._mark_dirty()
        self._bed_removal = None
        self._bed_report = None
        self._update_view_toggles()
        self._refresh_nest_render()                # the keys moved (M20)

    def _on_bed_zero_changed(self, idx: int) -> None:
        """Bed-zero datum edited (M11) — store it on the worktable. The whole-bed
        worktable.nc touches off here; each component keeps its own separate zero."""
        if self._worktable is None or idx < 0:
            return
        from guildmodel.core.project.schema import ProgramZero
        mode, x_ref, y_ref = self._bed_zero_combo.itemData(idx)
        self._worktable.program_zero = ProgramZero(mode=mode, x_ref=x_ref, y_ref=y_ref)
        self._refresh_bed_zero_note()
        self._mark_dirty()
        self._refresh_nest_render()                # the keys moved (M20)

    def _refresh_bed_zero_note(self) -> None:
        """The line under Bed zero: where the bed program touches off, in bed
        coordinates, any shift included (2.3.1)."""
        wt = self._worktable
        self._bed_zero_note.setText(wt.zero_label() if wt is not None else "")

    def _on_generate_worktable_nest(self, *, sync: bool = False, then=None) -> None:
        """Generate (BUILDPLAN M20): post the parts on the bed as one
        ``worktable.nc``.

        Two halves. First, every target part whose design-frame ops are missing
        or whose key moved is regenerated — off-thread behind the progress
        dialog, or inline for ``sync`` — and cached on its workspace; a part
        whose key still matches is not rebuilt. Then the saved placements turn
        the ops into the machine-coordinate nest, which is scheduled, posted,
        linted, checked against the keep-outs op by op and cut-timed exactly as
        before, and stored in the worktable's own slot. ``then`` runs once the
        program is posted (Simulate Bed). Nest Components used to do the first
        half for every part on every nest; the component tabs still Generate
        each part on its own."""
        self._commit_typed_value()
        self._ensure_worktable()
        targets = self._bed_targets()
        if not targets:
            QMessageBox.information(
                self, "Place first",
                "Auto-place the parts on the bed, with at least one checked on the "
                "Parts list, then generate the worktable program.")
            return
        if self._parts_thread is not None and self._parts_thread.isRunning():
            return
        self._sync_active_workspace()        # the active component's dock edits
        todo = [ws for ws in targets
                if not ws.bed_ops or ws.bed_ops.get("key") != self._part_key(ws)]
        self._wt_after_generate = then
        self._wt_sync = sync                 # the post, inline too
        if not todo:
            self._finish_bed_generate()
            return
        specs = []
        for ws in todo:
            spec = self._build_spec(self._workspaces.index(ws))
            spec["component_id"] = self._component_id(ws)
            spec["part_key"] = self._part_key(ws)
            specs.append(spec)
        self.append_log(f"[gcode] Worktable: generating {len(specs)} of {len(targets)} "
                        "part program(s)…")
        cam = self.params.cam_params()
        machine, mat = self._posting_limits(cam)
        worker = PartsWorker(specs, cam_params=cam, machine=machine, material=mat,
                             materials=self._materials_cfg(),
                             material_name=self.params.material_name())
        worker.kernel = self._model_kernel()
        worker.progress.connect(self.append_log)
        worker.finished.connect(self._on_bed_parts_ready)
        worker.error.connect(self._on_bed_parts_error)
        worker.canceled.connect(self._on_bed_parts_canceled)
        self._parts_worker = worker
        if sync:
            worker.run()
            return
        self._bed_gen_btn.setEnabled(False)
        self._parts_thread = QThread()
        worker.moveToThread(self._parts_thread)
        self._parts_thread.started.connect(worker.run)
        worker.finished.connect(self._parts_thread.quit)
        worker.error.connect(self._parts_thread.quit)
        worker.canceled.connect(self._parts_thread.quit)
        dlg = self._open_progress("Generating the worktable program", "parts")
        worker.stage.connect(self._on_stage)
        dlg.canceled.connect(worker.cancel, Qt.ConnectionType.DirectConnection)
        self._parts_thread.start()

    def _on_bed_parts_ready(self, parts) -> None:
        self._close_progress("parts")
        for part in parts:
            ws = self._workspace_by_id(part.component_id)
            if ws is None:
                continue
            ws.bed_ops = {"key": part.part_key, "ops": part.ops,
                          "contour": set(part.contour_names), "drill": set(part.drill_names),
                          "relief": part.relief}      # the bed sim's target (M20)
        self._finish_bed_generate()

    def _on_bed_parts_error(self, tb: str) -> None:
        self._close_progress("parts")
        self._wt_after_generate = None
        self._refresh_bed_program_state()
        self._report_failure("Worktable program", "gcode", tb)

    def _on_bed_parts_canceled(self) -> None:
        self._close_progress("parts")
        self._wt_after_generate = None
        self._refresh_bed_program_state()
        self.append_log("[gcode] Worktable program canceled.")

    def _finish_bed_generate(self) -> None:
        """The second half: the saved placements, the cached ops, one program.
        Posted on a worker behind the progress dialog (`core.cam.bed_post`:
        370 ms of the window's thread for a 295 KB program until 2.3.2, C10
        of the 2026-12-05 hunt); inline when Generate was asked to be."""
        from guildmodel.core.cam.bed_post import post_bed
        from guildmodel.core.cam.castle_ops import CastleCamParams
        from guildmodel.core.cam.layout import BedPart
        from guildmodel.core.cam.placement import saved_placement
        from guildmodel.core.post.grbl import PostError
        from guildmodel.core.post.machine import clamp_cam_to_machine

        then, self._wt_after_generate = self._wt_after_generate, None
        targets = self._bed_targets()
        parts = []
        for ws in targets:
            c = ws.bed_ops
            if not c or c.get("key") != self._part_key(ws):
                self.append_log(f"[gcode] {ws.label}: its program is not current — "
                                "Generate again.")
                self._refresh_bed_program_state()
                return
            parts.append(BedPart(ws.kind.value, ws.label, "", c["ops"],
                                 set(c["contour"]), set(c["drill"]),
                                 component_id=self._component_id(ws)))
        try:
            nest_specs = [self._build_spec(self._workspaces.index(ws)) for ws in targets]
            cam = self.params.cam_params() or CastleCamParams()
            tools_cfg = _tools_cfg()
            machine, mat = self._posting_limits(cam)
            mat_name = self.params.material_name()
            # The same clamp the parts were generated under — the post must not
            # re-open feeds/stepdown the ops were built to respect.
            cam, clamp = clamp_cam_to_machine(cam, machine, mat)
            for w in clamp.warnings:
                self.append_log(f"[gcode] machine: {w}")
            # the parts this program places, by the rule the nest places them
            zone_ids = {z.id for z in self._worktable.zones}
            placed = [(part.kind, pl.zone_id) for part in parts
                      if (pl := saved_placement(part, self._wt_nest, zone_ids)) is not None]
            safe_z = self._bed_safe_z(cam, placed)
        except Exception:
            self.append_log("[gcode ERROR]\n" + traceback.format_exc())
            QMessageBox.critical(self, "Worktable program failed",
                                 "Could not post the worktable program — see the log.")
            return
        wt_nest, worktable = self._wt_nest, self._worktable
        made, exc = self._run_job(
            "Posting the worktable program", "bedpost",
            lambda progress: post_bed(parts, wt_nest, worktable, cam=cam, clamp=clamp,
                                      machine=machine, tools_cfg=tools_cfg,
                                      material_name=mat_name, safe_z_mm=safe_z,
                                      progress=progress),
            inline=bool(getattr(self, "_wt_sync", False)))
        if exc is not None:
            # the post's refusals are sentences for the maker (a feed of 0, a
            # safe Z inside the stock, a tool with no pocket on a changer)
            self.append_log("[gcode ERROR]\n" + "".join(
                traceback.format_exception(type(exc), exc, exc.__traceback__)))
            QMessageBox.critical(
                self, "Worktable program failed",
                f"Could not post the worktable program: {exc}." if isinstance(exc, PostError)
                else "Could not post the worktable program — see the log.")
            return
        if made is None:                                   # canceled
            self.append_log("[gcode] Worktable program canceled.")
            self._refresh_bed_program_state()
            return
        self._nest = made.nest
        self._nest_specs = nest_specs
        for line in made.log:
            self.append_log(line)
        bed = made.bed
        if not bed.ops:
            QMessageBox.information(self, "Nothing to cut",
                                    "The placed parts produced no toolpaths.")
            return
        text, tool_settings, report, rows = made.text, made.tool_settings, made.report, made.rows
        violations, machine_warnings = made.violations, made.machine_warnings
        bed_offset = made.bed_offset
        self._diag_bed_zprofile = list(made.zprofile)
        self._diag_bed_clearance = list(violations)    # feed the Inspector (M7.14)
        self._diag_bed_lint = list(machine_warnings)
        self._diag_bed_collisions = []                 # stale until the bed re-sims
        self._refresh_inspector()

        off_bed = self._parts_off_bed()
        unplaced = [ws.label for ws in self._bed_workspaces() if ws not in targets]
        self._wt_programs = {"worktable.nc": text}
        self._wt_machine = machine.model_dump()
        self._wt_report = None
        self._wt_setup = {
            "component": "worktable",
            "material": mat_name,
            "machine": machine.display_name,
            # where the operator touches off, as every part's sheet says it
            # (2.3.1); GuildSend shows it and reads its face
            "program_zero": self._worktable.zero_label(),
            "work_offset_mm": [round(v, 3) for v in bed_offset],
            "parts": [
                {"label": pl.label, "kind": pl.kind, "zone": pl.zone_id,
                 "x_mm": pl.dx, "y_mm": pl.dy, "rotation_deg": pl.rotation_deg}
                for pl in bed.placements],
            # The parts left off on purpose (M19), so the operator reading the
            # sheet knows the program is partial by choice, not by accident.
            "not_on_bed": [{"label": ws.label, "kind": ws.kind.value} for ws in off_bed],
            "clearance_warnings": list(violations),
            "tools": [
                {"number": s.number, "name": n, "diameter_mm": s.diameter_mm,
                 "spindle_rpm": s.spindle_rpm, "feed_rate_mmpm": s.feed_rate_mmpm}
                for n, s in tool_settings.items()],
            "n_tool_changes": report.n_tool_changes,
            "est_total_min": round(report.total_seconds / 60, 2),
            "ops": rows,
        }
        self._wt_rows = rows
        # The keys the program was posted under: the chips read "placed"
        # against them, here and on reopen.
        for ws in targets:
            pl = self._wt_nest.get(self._component_id(ws))
            pl.program_key = self._program_key_for(ws, pl)
        self._wt_nest.program_key = self._current_bed_key()
        self._bed_removal = None              # a simulation of the old program
        self._bed_report = None
        self._act_export_nc.setEnabled(True)
        self.append_log(f"[gcode] worktable.nc generated ({len(text):,} bytes).")

        summary = (f"Worktable program generated — {len(bed.placements)} part(s), "
                   f"{len(tool_settings)} tool(s), {report.n_tool_changes} change(s), "
                   f"{report.total_seconds / 60:.1f} min incl. changes.\n\n"
                   f"Bed zero: {self._worktable.zero_label()}.\n\n"
                   "Stored in the project (Ctrl+S to save) or File ▸ Export G-code "
                   "for a standalone .nc.")
        if off_bed:
            summary += ("\n\nNot on this bed: "
                        + ", ".join(ws.label for ws in off_bed) + ".")
        warn_bits = []
        if unplaced:
            warn_bits.append(f"{len(unplaced)} part(s) unplaced")
        if violations:
            warn_bits.append(f"{len(violations)} clearance warning(s)")
        if machine_warnings:
            warn_bits.append(f"{len(machine_warnings)} machine warning(s)")
        if warn_bits:
            summary += "\n\n⚠ " + " · ".join(warn_bits) + " — see log."
        self._wt_summary = summary

        # Fold straight into an open project (single DXF or whole .gdraw model — both
        # are embedded, so the container stays self-contained).
        if self._project_path is not None and (
                self._source_dxf_bytes is not None or self._source_gdraw_bytes is not None):
            if self._save_gmodel_to(self._project_path, announce=False):
                self.append_log(
                    f"[project] Updated {self._project_path.name} with the worktable program.")
            else:
                self._mark_dirty()   # held in memory; the title says so
        else:
            self._mark_dirty()       # program held in memory until Save Project
        self.status_lbl.setText("Worktable G-code ready")
        self._refresh_nest_render()
        if then is not None:
            then()
        else:
            self._on_show_bed_sheet()

    def _on_show_bed_sheet(self) -> None:
        """The last bed program's setup sheet, the same dialog the component
        path shows (M20 §5.2.4), bounded to half the screen."""
        if not self._wt_setup:
            return
        rows = self._wt_setup.get("ops") or []
        summary = getattr(self, "_wt_summary", None) or (
            f"Worktable program — {len(self._wt_setup.get('parts') or [])} part(s), "
            f"{self._wt_setup.get('est_total_min', 0):.1f} min incl. changes.")
        OpSummaryDialog(rows, summary, self,
                        title="Worktable program — operation summary").exec()

    def _on_simulate_bed(self) -> None:
        """Simulate Bed on the panel (M20 §5.2.4): the Simulation view of the
        whole bed, generated first when the program is stale."""
        self._switch_view(2, run=True)

    def _start_bed_sim(self) -> None:
        """Run the whole nested bed's cut sim off-thread (driven by the Sim view on
        the Worktable tab, BUILDPLAN M7.12). The Sim toggle is only enabled when the
        bed is nested and the view is already in sim mode (the caller switched it)."""
        if not self._bed_can_generate():
            return
        if self._sim_thread is not None and self._sim_thread.isRunning():
            return
        # The simulation is of the posted program: a stale or missing bed
        # program is generated first, and the sim follows (M20).
        if (self._nest is None or not self._wt_programs or not self._nest_specs
                or self._wt_nest.program_key != self._current_bed_key()):
            self._on_generate_worktable_nest(then=self._start_bed_sim)
            return
        placements = self._bed_placements()
        if not placements:
            return
        self.view3d.clear_sim()                   # no stale block while this runs
        self.status_lbl.setText("Simulating bed…")
        self.append_log("[bed-sim] Simulating the whole nested bed…")

        from guildmodel.core.relief.castle import PREVIEW_RES_MM
        reliefs = {ws.label: ws.bed_ops["relief"] for ws in self._bed_targets()
                   if ws.bed_ops and ws.bed_ops.get("relief") is not None}
        self._sim_worker = BedSimWorker(
            self._nest_specs, placements,
            (self._worktable.work_area_width_mm, self._worktable.work_area_height_mm),
            cam_params=self.params.effective_cam_params(),
            material_name=self.params.effective_material_name(),
            program_text=self._wt_programs.get("worktable.nc"), reliefs=reliefs,
            playback_resolution=PREVIEW_RES_MM,
            # the program is current (the key above holds the bed zero), so
            # the bed's zero is the one it was posted with
            work_offset=self._worktable.bed_work_offset())
        self._sim_worker.kernel = self._model_kernel()
        self._sim_thread = QThread()
        self._sim_worker.moveToThread(self._sim_thread)
        self._sim_thread.started.connect(self._sim_worker.run)
        self._sim_worker.progress.connect(self.append_log)
        self._sim_worker.finished.connect(self._on_sim_bed_finished)
        self._sim_worker.error.connect(self._on_sim_bed_error)
        self._sim_worker.canceled.connect(self._on_sim_bed_canceled)
        self._sim_worker.finished.connect(self._sim_thread.quit)
        self._sim_worker.error.connect(self._sim_thread.quit)
        self._sim_worker.canceled.connect(self._sim_thread.quit)
        dlg = self._open_progress("Simulating bed", "bed_sim")
        self._sim_worker.stage.connect(self._on_stage)
        dlg.canceled.connect(self._sim_worker.cancel, Qt.ConnectionType.DirectConnection)
        self._sim_thread.start()

    def _on_sim_bed_finished(self, report, lines, plan=None) -> None:
        self._close_progress("bed_sim")
        # Hold-down collision check (M7.12.3): the tool/holder envelope vs the bed's
        # keep-outs, flagged per toolpath position and rendered on the bed.
        if plan is not None and self._worktable is not None:
            from guildmodel.core.sim import plan_collisions
            h = float(self._worktable.hold_down_height_mm)
            keep_outs = []
            for z in self._worktable.keep_outs():
                cx, cy = z.center()
                r = z.radius_mm if z.radius_mm else max(z.width(), z.height()) / 2.0
                keep_outs.append((cx, cy, float(r)))
            plan.keep_outs = keep_outs
            plan.hold_down_height_mm = h
            plan.collision_pos = plan_collisions(plan, keep_outs, h)
            ncol = int(plan.collision_pos.sum())
            self._diag_bed_collisions = (                 # feed the Inspector (M7.14)
                [f"The tool or its holder passes over a hold-down at {ncol} point(s) "
                 f"of the bed cut — raise the hold-down height ({h:.1f} mm now) or "
                 "reposition the part"] if ncol else [])
            self._refresh_inspector()
            if ncol:
                self.append_log(
                    "[bed-sim] ⚠ the tool or its holder passes over a hold-down — "
                    "check clearance (highlighted red in the 3D view).")
                # Robust warning up front (the per-frame pause needs you to press play).
                QTimer.singleShot(0, lambda: QMessageBox.warning(
                    self, "Hold-down collision",
                    "The tool or its holder reaches a hold-down during this bed cut "
                    "(flagged on the badge; the tool turns red there).\n\n"
                    "Play or scrub the Simulation to see where, then reposition the part, "
                    "raise the hold-down height, or adjust the toolpath before cutting."))
        self._bed_report = report                 # cache for instant Sim re-toggle (M7.12)
        self._bed_removal = plan
        self.view3d.show_report(report)           # badge
        self.view3d.set_plan(plan)                # volumetric bed block (M7.12.3)
        self._update_view_toggles()
        for line in lines:
            self.append_log("[bed-sim] " + line)
        self.status_lbl.setText({
            "ok": "Bed verified — every part reached",
            "warn": "Bed simulated — review the flagged regions",
            "fail": "Bed incomplete — see the flagged regions",
        }.get(report.status(), "Bed simulated"))

    def _on_sim_bed_error(self, tb: str) -> None:
        self._close_progress("bed_sim")
        self._report_failure("Bed simulation", "bed-sim", tb)
        self._update_view_toggles()

    def _on_sim_bed_canceled(self) -> None:
        self._close_progress("bed_sim")
        self.append_log("[bed-sim] Canceled.")
        self.status_lbl.setText("Bed simulation canceled")
        self._update_view_toggles()

    def _on_save_bed(self) -> None:
        if self._worktable is None:
            return
        path_str, _ = QFileDialog.getSaveFileName(
            self, "Save worktable", "worktable.bed",
            "Bed files (*.bed);;All files (*)")
        if not path_str:
            return
        from guildmodel.core.cam.worktable import save_bed
        try:
            save_bed(self._worktable, Path(path_str))
        except Exception:
            self.append_log("[worktable] save failed:\n" + traceback.format_exc())
            QMessageBox.critical(self, "Save bed failed", "See the log for details.")
            return
        self.append_log(f"[worktable] saved {Path(path_str).name}")
        self.status_lbl.setText(f"Saved bed: {Path(path_str).name}")

    # ---- tagging -----------------------------------------------------------

    def _on_bed_region_clicked(self, zone_id: str) -> None:
        self._select_bed_region(zone_id or None)

    def _select_bed_region(self, zone_id) -> None:
        from guildmodel.core.project.schema import BedRole, bed_role_label
        self.bed_canvas.set_selected(zone_id)
        tree = self._bed_region_list
        tree.blockSignals(True)
        matched = False
        for it in self._bed_region_items():
            if it.data(0, Qt.ItemDataRole.UserRole) == zone_id:
                parent = it.parent()
                if parent is not None and not parent.isExpanded():
                    parent.setExpanded(True)       # a screw picked on the bed unfolds its group
                tree.setCurrentItem(it)
                matched = True
                break
        if not matched:
            tree.clearSelection()
            tree.setCurrentItem(None)
        tree.blockSignals(False)

        self._bed_role_combo.setEnabled(zone_id is not None)
        self._bed_remove_btn.setEnabled(zone_id is not None)
        z = (self._worktable.zone(zone_id)
             if zone_id is not None and self._worktable is not None else None)
        for cb, val in ((self._bed_stop_x, z.stop_x if z else "none"),
                        (self._bed_stop_y, z.stop_y if z else "none")):
            cb.setEnabled(z is not None and z.is_placement())
            cb.blockSignals(True)
            cb.setCurrentIndex(max(0, cb.findData(val)))
            cb.blockSignals(False)
        if z is not None:
            self._bed_role_combo.blockSignals(True)
            idx = self._bed_role_combo.findData(BedRole(z.role).value)
            if idx >= 0:
                self._bed_role_combo.setCurrentIndex(idx)
            self._bed_role_combo.blockSignals(False)
            self.status_lbl.setText(f"Region {zone_id}: {bed_role_label(z.role)}")

    def _on_bed_role_changed(self, idx: int) -> None:
        from guildmodel.core.project.schema import BedRole, bed_role_label
        zid = self.bed_canvas.selected_id()
        if zid is None or self._worktable is None or idx < 0:
            return
        role = self._bed_role_combo.itemData(idx)
        if self._worktable.zone(zid).role == BedRole(role):
            return                          # no-op (e.g. reselecting the same role)
        self._wt_snapshot()                 # undoable
        z = self._worktable.set_role(zid, BedRole(role))
        self.bed_canvas.refresh(self._worktable)
        self._refresh_worktable_panel(keep_selection=zid)
        self._bed_prompt_answered = False
        self.append_log(f"[worktable] {zid} → {bed_role_label(z.role)}")
        self._mark_dirty()

    def _on_zone_stop_changed(self, _idx: int) -> None:
        """The selected zone's stop edge (M20 session two): an undoable bed
        edit, saved with the bed. The parts on it move at the next Snap or
        Auto-place, not by themselves."""
        zid = self.bed_canvas.selected_id()
        if zid is None or self._worktable is None:
            return
        z = self._worktable.zone(zid)
        sx = self._bed_stop_x.currentData()
        sy = self._bed_stop_y.currentData()
        if (sx, sy) == (z.stop_x, z.stop_y):
            return
        self._wt_snapshot()                 # undoable
        z.stop_x, z.stop_y = sx, sy
        self._bed_prompt_answered = False
        self.append_log(f"[worktable] {zid}: stop X {sx}, Y {sy}")
        self._mark_dirty()
        self._sync_rotation_controls()

    def _refresh_worktable_panel(self, keep_selection=None) -> None:
        from guildmodel.core.project.schema import bed_role_label
        from guildmodel.core.project.schema import BedRole
        wt = self._worktable
        tree = self._bed_region_list
        tree.blockSignals(True)
        tree.clear()
        if wt is not None:
            zones = [z for z in wt.zones if z.role != BedRole.KEEP_OUT]
            keeps = [z for z in wt.zones if z.role == BedRole.KEEP_OUT]
            for title, members, key, expanded in (
                    (f"Zones ({len(zones)})", zones, "__zones__", True),
                    (f"Hold-downs ({len(keeps)})", keeps, "__keepouts__",
                     self._bed_keepouts_expanded)):
                if not members:
                    continue
                top = QTreeWidgetItem([title])
                top.setData(0, Qt.ItemDataRole.UserRole, key)
                top.setFlags(top.flags() & ~Qt.ItemFlag.ItemIsSelectable)
                for z in members:
                    it = QTreeWidgetItem([f"{z.label or z.id}  ·  {bed_role_label(z.role)}"])
                    it.setData(0, Qt.ItemDataRole.UserRole, z.id)
                    top.addChild(it)
                tree.addTopLevelItem(top)
                top.setExpanded(expanded)
        tree.blockSignals(False)

        for btn in (self._bed_save_btn, self._bed_setdefault_btn):
            btn.setEnabled(wt is not None)
        self._bed_remove_btn.setEnabled(False)     # re-enabled below if a region stays selected
        for sp in (self._bed_width_spin, self._bed_height_spin):
            sp.setEnabled(wt is not None)
            sp.blockSignals(True)
        if wt is not None:
            self._bed_width_spin.setValue(wt.work_area_width_mm)
            self._bed_height_spin.setValue(wt.work_area_height_mm)
        for sp in (self._bed_width_spin, self._bed_height_spin):
            sp.blockSignals(False)
        self._bed_zero_combo.setEnabled(wt is not None)
        self._bed_zero_combo.blockSignals(True)
        if wt is not None:
            pz = wt.program_zero
            want = (("fixture", "left", "bottom") if pz.mode == "fixture"
                    else (pz.mode, pz.x_ref, pz.y_ref))
            for i in range(self._bed_zero_combo.count()):
                if self._bed_zero_combo.itemData(i) == want:
                    self._bed_zero_combo.setCurrentIndex(i)
                    break
        self._bed_zero_combo.blockSignals(False)
        self._refresh_bed_zero_note()
        if wt is not None:
            self._bed_counts.setText(
                f"{len(wt.zones)} regions · {len(wt.placement_zones())} tagged · "
                f"{len(wt.keep_outs())} keep-out · {len(wt.untagged())} untagged")
        else:
            self._bed_counts.setText("No bed loaded")

        sel = keep_selection or self.bed_canvas.selected_id()
        if wt is not None and sel and sel in {z.id for z in wt.zones}:
            self._select_bed_region(sel)

    # ------------------------------------------------------------------ toolbar

    def _build_toolbar(self) -> None:
        tb = QToolBar("Main")
        tb.setObjectName("mainToolbar")
        tb.setMovable(False)
        # Left-anchored, icon-only with tooltips — GuildDraw's vertical icon
        # sidebar. Few enough buttons that they stack attractively; identity
        # lives in the tooltips.
        tb.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonIconOnly)
        tb.setIconSize(QSize(20, 20))
        self.addToolBar(Qt.ToolBarArea.LeftToolBarArea, tb)
        self._toolbar = tb
        # The tooltip switch (2026-09-27): a ? at the far end of the toolbar,
        # outside the customizable set so it is always where it was.
        self._act_tooltips = QAction("Tooltips", self)
        self._act_tooltips.setCheckable(True)
        self._act_tooltips.setChecked(bool(self._prefs.get("tooltips", True)))
        self._act_tooltips.toggled.connect(self._on_tooltips_toggled)
        self._on_tooltips_toggled(self._act_tooltips.isChecked(), announce=False)
        # A horizontal toolbar's separators are vertical (thickness = width); a vertical
        # toolbar's are horizontal (thickness = height). One static QSS rule can't serve
        # both, so we restyle live whenever the toolbar is re-docked (restoreState may
        # move it from the default left edge to the top).
        tb.orientationChanged.connect(lambda *_: self._style_toolbar_separators())

        # The .gdraw drawing is the featured open (Ctrl+O, toolbar) — GuildDraw
        # is the ecosystem's native design source; a bare DXF stays available
        # on Ctrl+Shift+O for makers with their own CAD workflow (rc2).
        self._act_open = QAction("Open DXF", self)
        self._act_open.setShortcut("Ctrl+Shift+O")
        self._act_open.setToolTip("Open a DXF…  (Ctrl+Shift+O)")
        self._act_open.triggered.connect(self._on_open)

        self._act_open_model = QAction("Open Drawing…", self)
        self._act_open_model.setShortcut(QKeySequence.StandardKey.Open)
        self._act_open_model.setToolTip(
            "Open a GuildDraw drawing (.gdraw)  (Ctrl+O)")
        self._act_open_model.triggered.connect(self._on_open_model)

        self._act_open_project = QAction("Open Project…", self)
        self._act_open_project.setToolTip("Open a GuildModel .gmodel project")
        self._act_open_project.triggered.connect(self._on_open_project)
        self._act_save_project = QAction("Save Project", self)
        self._act_save_project.setShortcut("Ctrl+S")
        self._act_save_project.setToolTip("Save the project  (Ctrl+S)")
        self._act_save_project.triggered.connect(self._on_save_project)
        self._act_save_project_as = QAction("Save Project As…", self)
        self._act_save_project_as.setShortcut("Ctrl+Shift+S")
        self._act_save_project_as.setToolTip(
            "Save the project to a new .gmodel file  (Ctrl+Shift+S)")
        self._act_save_project_as.triggered.connect(self._on_save_project_as)

        # Re-read the open drawing from disk (M20): the loop a maker lives in
        # is tweak in GuildDraw, save, see it here. Every part's settings and
        # placement survive; the geometry is re-derived.
        self._act_reload = QAction("Reload Drawing", self)
        self._act_reload.setShortcut("Ctrl+R")
        self._act_reload.setToolTip(
            "Re-read the open drawing from disk, keeping every part's settings  (Ctrl+R)")
        self._act_reload.setEnabled(False)
        self._act_reload.triggered.connect(self._on_reload_drawing)

        self._act_build = QAction("Build 3D Model", self)
        self._act_build.setShortcut("F5")
        self._act_build.setToolTip("Build the 3D model  (F5)")
        self._act_build.setEnabled(False)
        self._act_build.triggered.connect(self._on_build_3d)

        self._act_gcode = QAction("Generate G-code", self)
        self._act_gcode.setShortcut("Ctrl+G")
        self._act_gcode.setToolTip("Generate the G-code program  (Ctrl+G)")
        self._act_gcode.setEnabled(False)
        self._act_gcode.triggered.connect(self._on_generate)

        self._act_export = QAction("Export STL", self)
        self._act_export.setShortcut("Ctrl+E")
        self._act_export.setToolTip(
            "Export this part's watertight STL mesh…  (Ctrl+E)")
        self._act_export.setEnabled(False)
        self._act_export.triggered.connect(self._on_export_stl)

        self._act_export_all = QAction("Export All STL", self)
        self._act_export_all.setShortcut("Ctrl+Shift+E")
        self._act_export_all.setToolTip(
            "Export every part's STL to one folder…  (Ctrl+Shift+E)")
        self._act_export_all.setEnabled(False)
        self._act_export_all.triggered.connect(self._on_export_all_stl)

        self._act_export_nc = QAction("Export G-code", self)
        self._act_export_nc.setShortcut("Ctrl+Shift+G")
        self._act_export_nc.setToolTip(
            "Export the program to a .nc file…  (Ctrl+Shift+G)")
        self._act_export_nc.setEnabled(False)
        self._act_export_nc.triggered.connect(self._on_export_nc)

        self._act_block = QAction("Generate Base-Curve Block", self)
        self._act_block.setToolTip(
            "Generate the base-curve heat-forming block from the frame's lens")
        self._act_block.setEnabled(False)
        self._act_block.triggered.connect(self._on_generate_block)

        # There is no "Open in GuildSend" (retired in rc2, removed 2026-10-15):
        # the three apps never find or start each other. GuildSend opens the
        # saved .gmodel itself, as GuildModel opens a .gdraw — the handoff is
        # always a file the user opens.

        self._act_view2d = QAction("2D Outline", self, checkable=True)
        self._act_view2d.setChecked(True)
        self._act_view2d.setToolTip("2D outline view")
        self._act_view2d.triggered.connect(lambda: self._switch_view(0))
        self._act_view3d = QAction("3D Preview", self, checkable=True)
        self._act_view3d.setToolTip("3D preview view")
        self._act_view3d.triggered.connect(lambda: self._switch_view(1))

        # The Simulation view — the third view toggle (2D / 3D / Sim). On a component
        # it cut-sims that part; on the Worktable tab it cut-sims the whole bed.
        # Disabled until there's something to simulate, guiding the maker (M7.12).
        self._act_simulate = QAction("Simulation", self, checkable=True)
        self._act_simulate.setShortcut("F6")
        self._act_simulate.setToolTip(
            "Simulate the cut and verify the result  (F6)")
        self._act_simulate.setEnabled(False)
        self._act_simulate.triggered.connect(lambda: self._switch_view(2, run=True))

        # Measure tool (M7.13) — a 2D-canvas inspect mode: click points (snapped to
        # curve vertices) to read a distance or a corner angle. Only the component
        # outline view; toggling it on switches there.
        self._act_measure = QAction("Measure", self, checkable=True)
        self._act_measure.setShortcut("M")
        self._act_measure.setToolTip(
            "Measure distance / angle on the 2D outline  (M)")
        self._act_measure.setEnabled(False)
        self._act_measure.toggled.connect(self._on_toggle_measure)

        self._act_show_worktable = QAction("Worktable", self)
        self._act_show_worktable.setShortcut("Ctrl+B")
        self._act_show_worktable.setToolTip(
            "Open the worktable bed  (Ctrl+B)")
        self._act_show_worktable.triggered.connect(self._on_show_worktable)

        self._act_fit = QAction("Fit", self)
        self._act_fit.setShortcut("Ctrl+0")
        self._act_fit.setToolTip("Fit to view  (Ctrl+0)")
        self._act_fit.triggered.connect(self._on_fit)

        # The turntable's button lives on the 3D viewer's own strip, next to the
        # camera presets it belongs with. This action exists so it has a hotkey
        # and so it appears in Preferences ▸ Hotkeys like every other binding —
        # it is checkable and mirrors the button rather than owning the state.
        self._act_turntable = QAction("Turntable", self, checkable=True)
        self._act_turntable.setShortcut("Alt+T")
        self._act_turntable.setToolTip(
            "Turntable — spin the 3D view about its own up axis  (Alt+T)")
        self._act_turntable.setEnabled(False)
        # Resolved at call time on purpose: the toolbar is built before the
        # central stack, so `self.view3d` does not exist yet. The reverse
        # direction is wired in `_wire_turntable`, right after it does.
        self._act_turntable.toggled.connect(
            lambda on: self.view3d.set_turntable(on))

        # The Forming view (BUILDPLAN M18): the front as it will be after the
        # press and the bench — base curve, face form, bridge projection —
        # a view state of the one 3D viewer, driven by the panel under it.
        # Not a component tab (tabs are things the machine cuts) and not a
        # Model-tab group (the cut model does not change).
        self._act_forming = QAction("Forming", self, checkable=True)
        self._act_forming.setShortcut("F")
        self._act_forming.setToolTip(
            "Forming — see the front as it will be after forming: base curve,\n"
            "face form and bridge projection  (F)")
        self._act_forming.setEnabled(False)
        self._act_forming.toggled.connect(self._on_forming_toggled)

        self._act_export_formed = QAction("Export Formed STL…", self)
        self._act_export_formed.setToolTip(
            "Write the formed front, with the lens bevel groove, as a\n"
            "watertight STL for printing")
        self._act_export_formed.setEnabled(False)
        self._act_export_formed.triggered.connect(self._on_export_formed_stl)

        # The draft view (2.3): the rough assembly after forming, the temples
        # bent and opened to the panto and splay targets, with the hinge
        # filled in; a view state of the one 3D viewer, like Forming, driven
        # by the panel under it. The blueprint is written from it.
        self._act_draft = QAction("Draft", self, checkable=True)
        self._act_draft.setShortcut("D")
        self._act_draft.setToolTip(
            "Draft — the assembled frame after forming: the temples bent and\n"
            "opened at the pantoscopic angle and the splay, the hinge filled in,\n"
            "the bench checks; the way to the blueprint  (D)")
        self._act_draft.setEnabled(False)
        self._act_draft.toggled.connect(self._on_draft_toggled)

        self._act_blueprint = QAction("Export Blueprint…", self)
        self._act_blueprint.setToolTip(
            "Write the dimensioned drawing of the assembled, formed frame:\n"
            "sheet 1 with the views, the hinge detail, the tolerances and the\n"
            "title block; sheet 2 the 1:1 alignment template; PDF, SVG, DXF\n"
            "or a printer")
        self._act_blueprint.setEnabled(False)
        self._act_blueprint.triggered.connect(self._on_export_blueprint)

        self._act_sidebar = QAction("Parameters", self, checkable=True)
        self._act_sidebar.setChecked(True)
        self._act_sidebar.setToolTip("Show/hide the parameters panel")
        # triggered, not toggled, and checked from `isHidden()` rather than
        # from the visibility signal (2026-11-02): minimizing the window makes
        # Qt report every dock not-visible, so `visibilityChanged(False)`
        # unchecked the action, `toggled` hid the dock for real, and the
        # restored window came back without its sidebar.
        self._act_sidebar.triggered.connect(self._toggle_sidebar)
        self._right_dock.visibilityChanged.connect(self._on_sidebar_visibility)

        self._act_log = QAction("Log", self, checkable=True)
        self._act_log.setChecked(True)
        self._act_log.setToolTip("Show/hide the log panel")
        self._act_log.triggered.connect(self._toggle_log_dock)
        self._log_dock.visibilityChanged.connect(self._act_log.setChecked)

        # triggered, NOT toggled: dragging a dock makes Qt hide/re-show it
        # mid-drag → visibilityChanged → setChecked → toggled — and a
        # splitDockWidget from inside that cascade re-docks the widget out
        # from under Qt's drag handler (native crash). `triggered` only fires
        # on a real user click, never from programmatic setChecked.
        self._act_toolpaths = QAction("Toolpaths", self, checkable=True)
        self._act_toolpaths.setToolTip("Show/hide the toolpaths panel")
        self._act_toolpaths.triggered.connect(self._toggle_toolpath_dock)
        self._toolpath_dock.visibilityChanged.connect(self._act_toolpaths.setChecked)

        self._act_inspector = QAction("Inspector", self, checkable=True)
        self._act_inspector.setToolTip("Show/hide the inspector panel")
        self._act_inspector.triggered.connect(self._toggle_inspector_dock)
        self._inspector_dock.visibilityChanged.connect(self._act_inspector.setChecked)

        # (action, icon-name) for the runtime recolor hook (text fallback if
        # the SVG is missing). op-fit / view-sidebar are reused from GuildDraw.
        self._icon_actions = [
            (self._act_tooltips, "toggle-tooltips"),  # the ? at the toolbar's end
            (self._act_open_model, "op-open-dxf"),   # toolbar: open a .gdraw model
            (self._act_open, "op-open-dxf"),         # File menu: open a DXF
            (self._act_build, "op-build-3d"),
            (self._act_gcode, "op-gcode"),
            (self._act_export_nc, "op-export-gcode"),
            (self._act_export, "op-export-stl"),
            (self._act_view2d, "view-2d"),
            (self._act_view3d, "view-3d"),
            (self._act_simulate, "sim-cut"),
            (self._act_measure, "measure"),
            (self._act_forming, "view-forming"),
            (self._act_draft, "view-draft"),
            # Worktable is reached via its own component tab (and View ▸ Worktable /
            # Ctrl+B); it deliberately has no toolbar icon, so if the maker adds it to
            # the toolbar it reads as a text label rather than a second Fit magnifier.
            (self._act_fit, "op-fit"),
            (self._act_log, "toggle-log"),
            (self._act_toolpaths, "toggle-toolpaths"),
            (self._act_inspector, "toggle-inspector"),
            (self._act_sidebar, "view-sidebar"),
        ]
        # Build the customizable action registry, then assemble the toolbar from the
        # saved/default order (M7.15). Groups get auto-inserted ToolSep dividers
        # (painted, not stylesheet → identical on fractional-DPI screens).
        self._tool_seps: list[ToolSep] = []
        self._build_action_registry()
        self._rebuild_toolbar()

    # Bottom-row dock arrangement (rc2 fix): a dragged or stale-saved layout
    # could leave Toolpaths and Inspector in ONE tab group, making them
    # impossible to show side-by-side. Every user-driven show re-asserts the
    # canonical arrangement — Log+Toolpaths tabbed on the left, Inspector
    # split beside them — so both can share the row; with only one visible,
    # Qt gives it the whole row. The re-arrangement is DEFERRED (singleShot 0)
    # so it can never run inside a Qt dock-drag cascade, and a floating panel
    # is left where the user put it.

    def _toggle_sidebar(self, on: bool) -> None:
        """The Parameters action: the maker's word on the sidebar."""
        self._right_dock.setVisible(on)

    def _on_sidebar_visibility(self, _visible: bool) -> None:
        """Only an explicit hide (the action, a restored layout) unchecks the
        action: a minimized or hidden window reports the dock not-visible
        without hiding it, and it comes back with the window."""
        self._act_sidebar.setChecked(not self._right_dock.isHidden())

    def _toggle_log_dock(self, on: bool) -> None:
        # The log shares a tab group with Toolpaths: shown BEHIND the front
        # tab, Qt reports it not-visible — isVisible() can't express the
        # user's intent there, so track it explicitly. Same triggered +
        # deferred-arrange pattern as the other bottom panels.
        self._log_want = on
        self._log_dock.setVisible(on)
        if on:
            QTimer.singleShot(0, self._arrange_log_dock)

    def _arrange_log_dock(self) -> None:
        # Deferred by a zero timer, so it can outlive the window it was
        # queued on (a test that closes right after Show Log; a quit in the
        # same tick): a dead window is nothing to arrange.
        import shiboken6
        if not shiboken6.isValid(self) or not shiboken6.isValid(self._log_dock):
            return
        if not getattr(self, "_log_want", True):
            return
        if not self._log_dock.isFloating():
            self._log_dock.setVisible(True)
            self._log_dock.raise_()             # front tab → visible → checked
        self._act_log.setChecked(True)

    def _toggle_toolpath_dock(self, on: bool) -> None:
        self._toolpath_dock.setVisible(on)
        if on:
            QTimer.singleShot(0, self._arrange_toolpath_dock)

    def _arrange_toolpath_dock(self) -> None:
        # Deferred like `_arrange_log_dock`, and guarded like it: the zero
        # timer can fire after the window is gone (2026-09-27, caught by a test
        # that pumped events after an earlier test's window had closed).
        import shiboken6
        if not shiboken6.isValid(self) or not shiboken6.isValid(self._toolpath_dock):
            return
        if self._toolpath_dock.isVisible() and not self._toolpath_dock.isFloating():
            self.tabifyDockWidget(self._log_dock, self._toolpath_dock)
            self._toolpath_dock.raise_()

    def _toggle_inspector_dock(self, on: bool) -> None:
        self._inspector_dock.setVisible(on)
        if on:
            QTimer.singleShot(0, self._arrange_inspector_dock)

    def _arrange_inspector_dock(self) -> None:
        import shiboken6
        if not shiboken6.isValid(self) or not shiboken6.isValid(self._inspector_dock):
            return
        if self._inspector_dock.isVisible() and not self._inspector_dock.isFloating():
            self.splitDockWidget(self._log_dock, self._inspector_dock,
                                 Qt.Orientation.Horizontal)
            self._inspector_dock.raise_()

    def _rebuild_toolbar(self) -> None:
        """(Re)assemble the toolbar from the effective action order (M7.15): the saved
        selection/order from prefs, or the shipped default. A ToolSep divider is added
        at every group boundary, so grouping survives reordering; an action without an
        icon falls back to its text label so it isn't a blank button."""
        from guildmodel.gui.shortcuts import effective_toolbar
        tb = self._toolbar
        tb.clear()
        self._tool_seps = []
        spec_by_key = {s.key: s for s in self._action_specs}
        order = effective_toolbar(self._action_specs, self._prefs.get("toolbar", []))
        prev_group = None
        for key in order:
            spec = spec_by_key.get(key)
            act = self._actions_by_key.get(key)
            if spec is None or act is None:
                continue
            if prev_group is not None and spec.group != prev_group:
                sep = ToolSep(tb)
                self._tool_seps.append(sep)
                tb.addWidget(sep)
            tb.addAction(act)
            prev_group = spec.group
        # The tooltip switch sits at the far end, past a spacer that takes the
        # rest of the bar (the right on a top toolbar, the bottom on the left
        # one), outside the customizable set; its own tooltip shows even when
        # tooltips are off, or nobody could find out what it does.
        spacer = QWidget(tb)
        spacer.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        tb.addWidget(spacer)
        tb.addAction(self._act_tooltips)
        self._tooltip_filter.set_exempt([tb.widgetForAction(self._act_tooltips)])
        self._fit_toolbar_button_styles()
        self._style_toolbar_separators()

    def _on_tooltips_toggled(self, on: bool, announce: bool = True) -> None:
        """The ? button: tooltips on or off, app-wide, remembered."""
        self._tooltip_filter.enabled = bool(on)
        self._act_tooltips.setToolTip(
            "Tooltips are on \u2014 click to hide them everywhere" if on
            else "Tooltips are off \u2014 click to show them again")
        if self._prefs.get("tooltips") != bool(on):
            self._prefs["tooltips"] = bool(on)
            prefs_mod.save(self._prefs)
        if announce and getattr(self, "status_lbl", None) is not None:
            self.status_lbl.setText(
                "Tooltips on" if on else "Tooltips off \u2014 the ? button turns them back on")

    def _fit_toolbar_button_styles(self) -> None:
        """Icon-only where the action has an icon, text-only where it doesn't (so a
        user-added iconless action shows a label rather than a blank button)."""
        from PySide6.QtWidgets import QToolButton
        for act in self._toolbar.actions():
            btn = self._toolbar.widgetForAction(act)
            if isinstance(btn, QToolButton):
                btn.setToolButtonStyle(
                    Qt.ToolButtonStyle.ToolButtonIconOnly if not act.icon().isNull()
                    else Qt.ToolButtonStyle.ToolButtonTextOnly)

    def _style_toolbar_separators(self) -> None:
        """Re-tint + re-orient the custom ToolSep dividers (BUILDPLAN M7.12 UI). Run on
        re-dock + theme change. Charcoal on light / a darker amber on dark keeps them
        subtle but well-defined against either toolbar background."""
        color = "#8d7030" if self._dark_mode else "#383838"
        for sep in getattr(self, "_tool_seps", []):
            sep.set_color(color)
            sep.refresh()                             # flip axis for the new orientation

    # -------------------------------------------------- customizable actions (M7.15)

    def _build_action_registry(self) -> None:
        """The customizable action set for Preferences ▸ Hotkeys / Toolbar (M7.15).
        Default shortcuts are captured live from the actions, so the table always
        mirrors the shipped bindings; `group` drives the rebuilt toolbar's dividers."""
        from guildmodel.gui.shortcuts import ActionSpec
        # (key, action, label, group, on-default-toolbar)
        rows = [
            ("open_model", self._act_open_model, "Open Drawing", "input", True),
            ("open", self._act_open, "Open DXF", "input", False),
            ("open_project", self._act_open_project, "Open Project", "input", False),
            ("save_project", self._act_save_project, "Save Project", "input", False),
            ("save_project_as", self._act_save_project_as, "Save Project As", "input", False),
            ("reload", self._act_reload, "Reload Drawing", "input", False),
            ("build", self._act_build, "Build 3D Model", "build", True),
            ("gcode", self._act_gcode, "Generate G-code", "build", True),
            ("export_nc", self._act_export_nc, "Export G-code", "build", True),
            ("export", self._act_export, "Export STL", "build", True),
            # Off the default toolbar (the single-component export is the one a
            # maker reaches for while iterating), but rebindable like the rest.
            ("export_all", self._act_export_all, "Export All STL", "build", False),
            ("export_formed", self._act_export_formed, "Export Formed STL", "build", False),
            ("block", self._act_block, "Generate Base-Curve Block", "build", False),
            ("view2d", self._act_view2d, "2D View", "view", True),
            ("view3d", self._act_view3d, "3D View", "view", True),
            ("simulate", self._act_simulate, "Simulation", "view", True),
            ("measure", self._act_measure, "Measure", "view", True),
            ("turntable", self._act_turntable, "Turntable", "view", False),
            ("forming", self._act_forming, "Forming", "view", True),
            ("draft", self._act_draft, "Draft", "view", True),
            ("blueprint", self._act_blueprint, "Export Blueprint", "build", False),
            ("show_worktable", self._act_show_worktable, "Worktable", "view", False),
            ("fit", self._act_fit, "Fit to View", "view", True),
            ("log", self._act_log, "Log Panel", "panels", True),
            ("toolpaths", self._act_toolpaths, "Toolpaths Panel", "panels", True),
            ("inspector", self._act_inspector, "Inspector Panel", "panels", True),
            ("sidebar", self._act_sidebar, "Parameters Panel", "panels", True),
        ]
        self._actions_by_key = {key: act for key, act, *_ in rows}
        self._action_specs = [
            ActionSpec(key, label, act.shortcut().toString(), group, tb_default)
            for key, act, label, group, tb_default in rows
        ]
        # A QAction's shortcut only fires while the action belongs to a widget in
        # the active window — parenting it to the window is not enough, and
        # neither is registering it here. Every other action got that for free by
        # sitting in a menu; `turntable` lives only on the viewer's own strip, so
        # it had no widget at all and Alt+T did nothing (rebinding it in
        # Preferences did nothing either, for the same reason). Claiming them all
        # on the window makes "registered for rebinding" and "the binding
        # actually fires" one fact instead of two that can drift apart. Adding an
        # action to a second widget is safe: Qt keeps one shortcut entry per
        # action and only widens the set of contexts it will match in.
        for act in self._actions_by_key.values():
            if act not in self.actions():
                self.addAction(act)

    def _apply_hotkeys(self) -> None:
        """Bind every registered action's shortcut from prefs (override or default)."""
        from guildmodel.gui.shortcuts import effective_shortcuts
        from PySide6.QtGui import QKeySequence
        from guildmodel.gui.shortcuts import RESERVED_SHORTCUTS
        eff = effective_shortcuts(self._action_specs, self._prefs.get("hotkeys", {}))
        defaults = {s.key: s.default_shortcut for s in self._action_specs}
        for key, sc in eff.items():
            act = self._actions_by_key.get(key)
            if act is None:
                continue
            if sc in RESERVED_SHORTCUTS:
                # a prefs file from before the dialog refused these: both
                # actions would go dead on an ambiguous key
                self.append_log(f"[prefs] {key}: {sc} is {RESERVED_SHORTCUTS[sc]}'s "
                                "and cannot be rebound; the default is used")
                sc = defaults.get(key, "")
            act.setShortcut(QKeySequence(sc) if sc else QKeySequence())

    # ------------------------------------------------------------------ menu

    def _build_menu(self) -> None:
        mb = self.menuBar()

        file_menu = mb.addMenu("&File")
        file_menu.addAction(self._act_open)
        file_menu.addAction(self._act_open_model)
        self._recent_menu = file_menu.addMenu("Open &Recent")
        self._rebuild_recent_menu()
        file_menu.addAction(self._act_reload)
        file_menu.addSeparator()
        file_menu.addAction(self._act_open_project)
        file_menu.addAction(self._act_save_project)
        file_menu.addAction(self._act_save_project_as)
        file_menu.addSeparator()
        file_menu.addAction(self._act_build)
        file_menu.addAction(self._act_gcode)
        file_menu.addAction(self._act_block)
        file_menu.addAction(self._act_export_nc)
        file_menu.addAction(self._act_export)
        file_menu.addAction(self._act_export_all)
        file_menu.addAction(self._act_export_formed)
        file_menu.addAction(self._act_blueprint)
        file_menu.addSeparator()
        quit_act = QAction("&Quit", self)
        quit_act.setShortcut("Ctrl+Q")
        quit_act.triggered.connect(self.close)
        file_menu.addAction(quit_act)

        view_menu = mb.addMenu("&View")
        view_menu.addAction(self._act_view2d)
        view_menu.addAction(self._act_view3d)
        view_menu.addAction(self._act_simulate)
        view_menu.addAction(self._act_measure)
        view_menu.addAction(self._act_forming)
        view_menu.addAction(self._act_draft)
        view_menu.addAction(self._act_show_worktable)
        view_menu.addAction(self._act_fit)
        view_menu.addSeparator()
        view_menu.addAction(self._act_sidebar)
        view_menu.addAction(self._act_log)
        view_menu.addAction(self._act_toolpaths)
        view_menu.addAction(self._act_inspector)

        # Settings menu mirrors GuildDraw: Dark Mode toggle + Preferences…
        settings_menu = mb.addMenu("&Settings")
        self._act_dark = QAction("Dark Mode", self, checkable=True, checked=False)
        self._act_dark.triggered.connect(self._on_toggle_dark_mode)
        settings_menu.addAction(self._act_dark)
        settings_menu.addSeparator()
        # Ctrl+, — the ecosystem-wide Preferences shortcut (GuildSend set the
        # convention; GuildDraw and GuildModel now match). Kept on self: a
        # text+slot addAction's wrapper is Python-owned in PySide6, and losing
        # the last reference deletes the underlying QAction.
        self._act_prefs = settings_menu.addAction(
            "Preferences…", self._open_preferences)
        self._act_prefs.setShortcut(QKeySequence("Ctrl+,"))

        help_menu = mb.addMenu("&Help")
        # A newer version: the page in the maker's browser, and a reminder by
        # this copy's age. The program asks no server (gui/update_notice).
        from guildmodel import __release_date__, __version__
        from guildmodel.gui.update_notice import NewerVersionNotice
        self._newer_version = NewerVersionNotice(
            self, "GuildModel", __version__, __release_date__,
            lambda: self._prefs, lambda: prefs_mod.save(self._prefs))
        self._act_newer_version = self._newer_version.add_help_action(help_menu)
        help_menu.addSeparator()
        about_act = QAction("&About GuildModel", self)
        about_act.triggered.connect(self._on_about)
        help_menu.addAction(about_act)

    # ------------------------------------------------------------------ window state

    def _restore_window_state(self) -> None:
        geo = self._prefs.get("main_window_geometry", "")
        state = self._prefs.get("main_window_state", "")
        if geo:
            self.restoreGeometry(QByteArray.fromBase64(geo.encode()))
        # restoreState reinstates dock sizes/visibility — but ONLY when the saved
        # layout version matches. Bumping _DOCK_STATE_VERSION invalidates a stale
        # saved layout (e.g. the pre-M11 tabbed inspector) so the new code default
        # (inspector split beside the toolpaths) takes effect; restoreState then
        # returns False and we keep the default.
        if state and self.restoreState(
                QByteArray.fromBase64(state.encode()), _DOCK_STATE_VERSION):
            self._act_sidebar.setChecked(not self._right_dock.isHidden())
            self._act_log.setChecked(self._log_dock.isVisible())
        self._style_toolbar_separators()          # match the restored dock orientation
        # The dock's folded sections, remembered with the layout (2026-10-15).
        if hasattr(self, "params"):
            self.params.set_fold_state(self._prefs.get("dock_folds") or {})

    def _save_window_state(self) -> None:
        if self._cam_prefs_timer.isActive():         # a CAM edit not yet written
            self._cam_prefs_timer.stop()
            self._save_cam_prefs()
        self._prefs["main_window_geometry"] = bytes(
            self.saveGeometry().toBase64()
        ).decode()
        self._prefs["main_window_state"] = bytes(
            self.saveState(_DOCK_STATE_VERSION).toBase64()
        ).decode()
        self._prefs["turntable_speed"] = self.view3d.turntable_speed()
        self._prefs["dock_folds"] = self.params.fold_state()
        prefs_mod.save(self._prefs)

    def closeEvent(self, event) -> None:  # noqa: N802
        if not self._confirm_discard():
            event.ignore()
            return
        self._clear_autosave()
        self._save_window_state()
        self._wind_down_threads()
        self._drop_formed_caches()        # Manifold objects do not like outliving the interpreter
        super().closeEvent(event)

    def _wind_down_threads(self) -> None:
        """Stop every worker before the window goes.

        A `QThread` destroyed while its thread runs aborts the process — a
        core dump at exit on Linux, a crash dialog on Windows — and closing
        during a live rebuild, an import, an export or the formed base's
        build did exactly that. Cancel makes a worker raise at its next
        checkpoint, `quit` ends the thread's loop, and `wait` holds the close
        until it is gone; a stage that never checks in is given 15 s.
        """
        pairs = [("_import_thread", "_import_worker"), ("_mesh_thread", "_mesh_worker"),
                 ("_gcode_thread", "_gcode_worker"), ("_sim_thread", "_sim_worker"),
                 ("_export_thread", "_export_worker"), ("_nest_thread", "_nest_worker"),
                 ("_parts_thread", "_parts_worker"), ("_formed_thread", "_formed_worker"),
                 ("_job_thread", "_job_worker")]
        for t_name, w_name in pairs:
            thread = getattr(self, t_name, None)
            if thread is None or not thread.isRunning():
                continue
            worker = getattr(self, w_name, None)
            if worker is not None and hasattr(worker, "cancel"):
                worker.cancel()
            thread.quit()
            if not thread.wait(15000):
                self.append_log(f"[close] {t_name[1:-7]} worker still running after 15 s")

    # ------------------------------------------------------------------ unsaved changes

    def _update_title(self) -> None:
        """Window title: the open project (or source design) plus a dirty star."""
        if self._project_path is not None:
            name = self._project_path.name
        else:
            name = self._source_name or "Frame CAM"
        from guildmodel import __version__
        star = "*" if self._dirty else ""
        self.setWindowTitle(f"GuildModel {__version__} — {name}{star}")

    def _mark_dirty(self) -> None:
        if self._restoring:
            return
        if not self._dirty:
            self._dirty = True
            self._update_title()

    def _clear_dirty(self) -> None:
        self._dirty = False
        self._update_title()

    def _confirm_discard(self) -> bool:
        """If there are unsaved changes, offer Save / Discard / Cancel.

        Returns True when it is safe to proceed (saved, discarded, or clean).
        """
        if not self._dirty:
            return True
        r = QMessageBox.warning(
            self, "Unsaved changes",
            "This project has unsaved changes.",
            QMessageBox.StandardButton.Save
            | QMessageBox.StandardButton.Discard
            | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Save,
        )
        if r == QMessageBox.StandardButton.Cancel:
            return False
        if r == QMessageBox.StandardButton.Save:
            self._on_save_project()
            return not self._dirty   # False if the save dialog was canceled
        return True   # Discard

    def _post_load_baseline(self) -> None:
        """Set the dirty baseline after a design finishes loading: clean for a
        fresh open/import or a project reopen; dirty when the load restored the
        crash-recovery snapshot (recovered work is unsaved by definition)."""
        if self._baseline_dirty_once:
            self._baseline_dirty_once = False
            self._dirty = True
            self._update_title()
        else:
            self._clear_dirty()

    # ------------------------------------------------------------------ autosave + crash recovery

    _AUTOSAVE_MS = 180_000   # 3 minutes

    @staticmethod
    def _autosave_dir() -> Path:
        # Resolved lazily (not a class constant) so a redirected home — e.g.
        # the test harness's per-test HOME — is honored.
        return Path.home() / ".guildmodel" / "autosave"

    def _autosave_paths(self) -> tuple[Path, Path]:
        d = self._autosave_dir()
        return d / "recovery.gmodel", d / "recovery.json"

    def _do_autosave(self) -> None:
        """Timer tick: snapshot dirty work to the recovery slot.

        Must never interrupt the user — failures are silent; success shows a
        brief status note.
        """
        if not self._dirty:
            return
        if self._source_dxf_bytes is None and self._source_gdraw_bytes is None:
            return                    # nothing loaded — nothing worth recovering
        rec, meta = self._autosave_paths()
        try:
            self._autosave_dir().mkdir(parents=True, exist_ok=True)
            tmp = Path(str(rec) + ".tmp")
            self._write_gmodel(tmp)
            os.replace(tmp, rec)
            meta.write_text(json.dumps({
                "source_path": str(self._project_path) if self._project_path else None,
                "saved_at": datetime.datetime.now().isoformat(timespec="seconds"),
            }), encoding="utf-8")
            self.statusBar().showMessage("Autosaved", 2000)
        except Exception:
            pass

    def _clear_autosave(self) -> None:
        for p in self._autosave_paths():
            try:
                p.unlink(missing_ok=True)
            except OSError:
                pass

    def _offer_recovery(self) -> None:
        """On startup: if a recovery autosave exists, offer to restore it."""
        rec, meta = self._autosave_paths()
        if not rec.exists():
            return
        source = None
        when = "an unknown time"
        try:
            info = json.loads(meta.read_text(encoding="utf-8"))
            source = info.get("source_path")
            when = info.get("saved_at", when)
        except Exception:
            pass
        name = os.path.basename(source) if source else "an unsaved project"
        r = QMessageBox.question(
            self, "Recover unsaved work?",
            f"GuildModel found autosaved work from {when}\n({name}).\n\n"
            "Restore it?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if r != QMessageBox.StandardButton.Yes:
            self._clear_autosave()
            return
        self._baseline_dirty_once = True   # recovered work is unsaved
        self._open_project(rec, remember=False)
        # The recovered content belongs to the original project, not the
        # recovery file: restore the real path and mark it unsaved.
        self._project_path = (Path(source) if source and os.path.isfile(source)
                              else None)
        self._update_title()

    # ------------------------------------------------------------------ log

    def append_log(self, message: str) -> None:
        self.log.append(message)
        self.log.ensureCursorVisible()

    # ------------------------------------------------------------------ recent files

    _MAX_RECENT = 8

    def _add_recent(self, path: str) -> None:
        path = os.path.abspath(path)
        self._recent_files = ([path]
                              + [p for p in self._recent_files if p != path])
        del self._recent_files[self._MAX_RECENT:]
        self._prefs["recent_files"] = list(self._recent_files)
        prefs_mod.save(self._prefs)
        self._rebuild_recent_menu()

    def _rebuild_recent_menu(self) -> None:
        m = self._recent_menu
        m.clear()
        if not self._recent_files:
            empty = m.addAction("(empty)")
            empty.setEnabled(False)
            return
        for p in self._recent_files:
            act = m.addAction(os.path.basename(p),
                              lambda checked=False, p=p: self._open_recent(p))
            act.setToolTip(p)
        m.addSeparator()
        m.addAction("Clear Recent", self._clear_recent)

    def _clear_recent(self) -> None:
        self._recent_files = []
        self._prefs["recent_files"] = []
        prefs_mod.save(self._prefs)
        self._rebuild_recent_menu()

    def _open_recent(self, path: str) -> None:
        if not os.path.isfile(path):
            QMessageBox.warning(self, "File not found",
                                f"{path}\n\nno longer exists.")
            self._recent_files = [p for p in self._recent_files if p != path]
            self._prefs["recent_files"] = list(self._recent_files)
            prefs_mod.save(self._prefs)
            self._rebuild_recent_menu()
            return
        if not self._confirm_discard():
            return
        self.open_path(path)

    # ------------------------------------------------------------------ reload, drops, build on open (M20)

    def _watch_source(self, path) -> None:
        """Watch the drawing on disk; a change lights the status-bar chip."""
        from PySide6.QtCore import QFileSystemWatcher
        if self._source_watcher is None:
            self._source_watcher = QFileSystemWatcher(self)
            self._source_watcher.fileChanged.connect(self._on_source_file_changed)
        for f in self._source_watcher.files():
            self._source_watcher.removePath(f)
        if hasattr(self, "_reload_chip"):
            self._reload_chip.setVisible(False)
        self._act_reload.setEnabled(path is not None)
        if path is not None and Path(path).is_file():
            self._source_watcher.addPath(str(path))

    def _on_source_file_changed(self, _changed: str) -> None:
        if self._source_path is None or not Path(self._source_path).is_file():
            return
        # An editor saves by replacing the file, which drops it from the watch.
        if str(self._source_path) not in self._source_watcher.files():
            self._source_watcher.addPath(str(self._source_path))
        self._reload_chip.setVisible(True)
        self.append_log(f"[model] {Path(self._source_path).name} changed on disk — "
                        "Reload Drawing (Ctrl+R) re-reads it.")

    def _on_reload_drawing(self) -> None:
        """File ▸ Reload Drawing (Ctrl+R): re-read the drawing from disk and keep
        every component's parameters, overrides, zero, forming, bed switch and
        placement. The geometry is re-derived; every model and program described
        the old drawing and is dropped."""
        path = self._source_path
        if path is None or not Path(path).is_file():
            QMessageBox.information(
                self, "Reload Drawing",
                "There is no drawing on disk to reload: this design came from a "
                "project's embedded copy, or the file has moved.")
            return
        for th in (self._mesh_thread, self._gcode_thread, self._import_thread,
                   self._parts_thread, self._nest_thread, self._sim_thread):
            if th is not None and th.isRunning():
                QMessageBox.information(
                    self, "Reload Drawing",
                    "A build or a program is in progress; reload when it has finished.")
                return
        comps = self._build_project_schema().components
        active = self._active_ws
        # What the old drawing drew, by component: a part that was empty then
        # (a temple not yet drawn) takes the new drawing's switch, not its old
        # "off" (the 2.0 bug hunt: a temple drawn since stayed disabled).
        drawn = {cid for ws, cid in zip(self._workspaces, component_ids(self._workspaces))
                 if ws.outline_poly is not None or ws.lens_od is not None}
        # The sculpts' meshes live on the workspaces, not in the drawing, and
        # are carried across like the params; a reload dropped them.
        self._pending_sculpt_sources = {}
        for ws in self._workspaces:
            self._pending_sculpt_sources.update(ws.sculpt_sources or {})
        self._pending_artifacts = None
        self._pending_component_artifacts = {}
        self._pending_flagged = []
        self._pending_components = []
        if str(path).lower().endswith((".gdraw", ".svg")):
            self._load_model(Path(path), from_project=True)
            self._source_path = Path(path)
            undrawn = {cid for cid in component_ids(self._workspaces) if cid not in drawn}
            self._apply_components_to_workspaces(comps, new_switch=undrawn)
            if 0 <= active < len(self._workspaces):
                self._activate_workspace(active)
        else:
            self._reload_components = comps     # applied when the import lands
            self._load_dxf(Path(path), from_project=True)
            self._source_path = Path(path)
        self._watch_source(Path(path))
        self._clear_nest()
        self._mark_dirty()
        self.append_log(f"[model] Reloaded {Path(path).name}: settings kept, geometry "
                        "re-derived; the models and programs are stale.")
        self.status_lbl.setText(f"Reloaded {Path(path).name} — rebuild and regenerate")

    def _build_on_open(self) -> None:
        """Build the frame front when a drawing opens and land on the 3D page
        (M20; Preferences ▸ General). Deferred a tick, and only for a window on
        screen, so a headless open costs nothing."""
        if not self._prefs.get("build_on_open", True):
            return
        from guildmodel.core.project.schema import ComponentKind
        token = self._design_token

        def go() -> None:
            if token != self._design_token or not self.isVisible():
                return
            front = next((i for i in self._buildable_workspaces()
                          if self._workspaces[i].kind == ComponentKind.FRAME_FRONT), None)
            if front is not None and not self._workspaces[front].mesh_built:
                self._build_all([front])

        # A timer the window owns: a bare single-shot outlives a window closed
        # before the loop spins and fires into a deleted widget.
        timer = QTimer(self)
        timer.setSingleShot(True)
        timer.timeout.connect(go)
        timer.timeout.connect(timer.deleteLater)
        timer.start(0)

    def _add_sculpt_soon(self, path: str, at=None) -> None:
        """Add a dropped mesh once the loop spins, and after any read that is
        under way. A timer the window owns, as `_build_on_open` has."""
        timer = QTimer(self)
        timer.setSingleShot(True)

        def go() -> None:
            if self._job_thread is not None:
                timer.start(150)
                return
            timer.deleteLater()
            self._add_sculpt_from_path(path, at=at)

        timer.timeout.connect(go)
        timer.start(0)

    @staticmethod
    def _droppable_path(mime) -> str | None:
        if not mime.hasUrls():
            return None
        for url in mime.urls():
            p = url.toLocalFile()
            if p and p.lower().endswith((".gdraw", ".gmodel", ".dxf", ".svg", ".stl")):
                return p
        return None

    def dragEnterEvent(self, event) -> None:          # noqa: N802 (Qt)
        if self._droppable_path(event.mimeData()):
            event.acceptProposedAction()
        else:
            event.ignore()

    def dragMoveEvent(self, event) -> None:           # noqa: N802 (Qt)
        self.dragEnterEvent(event)

    def dropEvent(self, event) -> None:               # noqa: N802 (Qt)
        """A .gdraw, .gmodel, .dxf or .svg from the file manager opens as the
        menu would (M20)."""
        p = self._droppable_path(event.mimeData())
        if p is None:
            event.ignore()
            return
        event.acceptProposedAction()
        if p.lower().endswith(".stl"):
            # a sculpt onto the frame (M22), under the cursor when it was
            # dropped on the model in the 3D view
            at = None
            try:
                if self.stack.currentIndex() == 1:
                    at = self.view3d.pick_surface(
                        self.view3d.mapFrom(self, event.position().toPoint()))
            except Exception:                                # noqa: BLE001
                at = None
            # after the drop has returned: the file manager waits for it, and
            # a large mesh is seconds of reading (it stood still with the
            # window until 2026-12-05)
            self._add_sculpt_soon(p, at)
            return
        if self._confirm_discard():
            self.open_path(p)

    def open_path(self, path: str) -> None:
        """Open any supported file by suffix — a .gmodel project, a .gdraw/.svg
        drawing, or a DXF. Used by the recent-files menu and by a file passed on
        the command line (the installer's file association)."""
        lower = path.lower()
        if lower.endswith(".stl"):
            self._add_sculpt_from_path(path)
        elif lower.endswith(".gmodel"):
            self._open_project(Path(path))
        elif lower.endswith((".gdraw", ".svg")):
            self._load_model(Path(path))
            self._build_on_open()
        else:
            self._load_dxf(Path(path))

    # ------------------------------------------------------------------ .gmodel project I/O (M5.1)

    def _build_project_schema(self):
        from guildmodel.core.project.schema import (
            Component, MachineRef, MaterialRef, ProjectSchema, component_param_field)
        self._sync_active_workspace()     # capture the active component's live dock edits
        cam = self.params.cam_params()
        job = self._source_name.rsplit(".", 1)[0] if self._source_name else "Untitled Frame"
        proj = ProjectSchema(
            job_name=job,
            source_file=self._source_name,
            castle=self.params.castle_params(),
            cam_params=cam,
            machine=MachineRef(name=cam.machine_name,
                               preset_file=f"machines/{cam.machine_name}.yaml"),
        )
        proj.cam.material = MaterialRef(name=self.params.material_name())
        proj.worktable = self._worktable          # the tagged bed, if any (M7.4)
        proj.worktable_nest = self._wt_nest.model_copy(deep=True)   # the placements (M20)
        proj.temples_linked = self._temples_linked                  # the temples' link
        # One Component per workspace, carrying its kind + edited params, so a whole-
        # model (.gdraw) session round-trips — not just the active frame (M7.1).
        comps = []
        ws_param = {"castle": "castle_params", "temple": "temple_params",
                    "base_curve_block": "block_params"}
        ids = component_ids(self._workspaces)
        for ws, cid in zip(self._workspaces, ids):
            field = component_param_field(ws.kind)
            param = getattr(ws, ws_param[field], None)
            kwargs = dict(
                id=cid, kind=ws.kind,
                label=ws.label, enabled=ws.enabled, on_bed=ws.on_bed,
                source_workspace=ws.source_workspace, source_file=self._source_name,
                has_program=bool(ws.last_programs),
                program_stale=bool(ws.last_programs) and not ws.program_fresh)
            if param is not None:
                kwargs[field] = param
            if ws.program_zero is not None:
                kwargs["program_zero"] = ws.program_zero       # per-component datum (M11)
            if ws.cam_overrides is not None:
                kwargs["cam_overrides"] = ws.cam_overrides     # per-component CAM (M16)
            if ws.forming is not None:
                kwargs["forming"] = ws.forming                 # the maker's forming (M18)
            comps.append(Component(**kwargs))
        if comps:
            proj.components = comps
        proj.draft = self._draft.model_copy(deep=True)         # the draft view (2.3)
        return proj

    def _write_gmodel(self, path: Path) -> None:
        """Assemble the current session and write it to ``path``. No UI side
        effects (raises on failure) — shared by Save and the autosave snapshot."""
        from guildmodel.core.project.gmodel import save_gmodel
        from guildmodel.core.post.machine import load_machine_profile
        cam = self.params.cam_params()
        config_dir = Path(__file__).parent.parent / "config"
        machine = self._last_machine
        if machine is None:
            try:
                machine = load_machine_profile(cam.machine_name, config_dir).model_dump()
            except Exception:
                machine = None
        # The active component's artifacts live on the window until a tab
        # switch copies them back; a save between the two wrote the file with
        # the workspace's stale copy of them, so copy first.
        self._sync_active_workspace()
        # Every component's program set rides in the file, not only the active
        # tab's: a whole-model project used to keep the front's program and
        # stamp `has_program` on the temples whose programs it had dropped.
        component_artifacts = {}
        for ws, cid in zip(self._workspaces, component_ids(self._workspaces)):
            if ws.last_programs:
                component_artifacts[cid] = {
                    "programs": dict(ws.last_programs), "setup": ws.last_setup,
                    "machine": ws.last_machine, "report": ws.last_report}
        # The worktable program in a slot of its own (M20), and at the top
        # level — the job GuildSend streams — whenever there is one: the whole
        # bed is the job once the maker has made it. Else the active component's.
        from guildmodel.core.project.gmodel import WORKTABLE_ID
        if self._wt_programs:
            top = component_artifacts[WORKTABLE_ID] = {
                "programs": dict(self._wt_programs), "setup": self._wt_setup,
                "machine": self._wt_machine, "report": self._wt_report}
            top_programs, top_setup = top["programs"], top["setup"]
            top_machine, top_report = top["machine"] or machine, top["report"]
        else:
            top_programs, top_setup = self._last_programs, self._last_setup
            top_machine, top_report = machine, self._last_report
        save_gmodel(
            path, project=self._build_project_schema(),
            dxf_bytes=self._source_dxf_bytes,
            gdraw_bytes=self._source_gdraw_bytes,
            programs=top_programs or None,
            machine=top_machine, setup=top_setup, report=top_report,
            component_artifacts=component_artifacts or None,
            features=self._sculpt_feature_bytes() or None,
            run_mode=((top_setup or {}).get("run_mode") if isinstance(top_setup, dict) else None)
                     or "two_file",
        )

    def _save_gmodel_to(self, path: Path, announce: bool = True) -> bool:
        if self._source_dxf_bytes is None and self._source_gdraw_bytes is None:
            QMessageBox.warning(self, "No design",
                                "Open a drawing (.gdraw) or import a DXF before saving a project.")
            return False
        try:
            self._write_gmodel(path)
        except Exception as exc:
            QMessageBox.critical(self, "Save failed", str(exc))
            return False
        self._project_path = path
        self._add_recent(str(path))
        self._clear_dirty()          # saved — title refreshes without the star
        # The recovery snapshot is older than the file now: a crash before
        # the next edit offered it on the next start, and taking it lost the
        # save (the 2.0 bug hunt).
        self._clear_autosave()
        # Green only once a program is actually stored in the .gmodel (M5.2),
        # and only a fresh one: a stale program rides in the file, flagged.
        self._program_stored = bool(self._last_programs) and self._program_fresh
        for ws in self._workspaces:
            ws.program_stored = bool(ws.last_programs) and ws.program_fresh
        self._refresh_readiness()
        if announce:
            self.append_log(f"[project] Saved {path.name}")
            self.status_lbl.setText(f"Project saved — {path.name}")
        return True

    @staticmethod
    def _commit_typed_value() -> None:
        """Apply a number the maker typed but has not yet committed.

        A spin box applies on Enter, Tab or a click away (2026-09-27), and a
        toolbar button and a keyboard shortcut are neither — a toolbar's
        buttons take no focus — so the field read 1500 while `value()` still
        said 300, and Ctrl+G posted the old feed. Every action that reads the
        panel calls this first: Generate, Build, Save, Export, the handoff.
        Not autosave, which must never touch what is being typed.
        """
        w = QApplication.focusWidget()
        if isinstance(w, QAbstractSpinBox):
            w.interpretText()

    def _on_save_project(self) -> None:
        """Save (Ctrl+S): write straight back to the open .gmodel — no overwrite
        prompt — and only fall through to Save As when the project has never been
        saved (mirrors GuildDraw's plain Save)."""
        self._commit_typed_value()
        if self._source_dxf_bytes is None and self._source_gdraw_bytes is None:
            QMessageBox.warning(self, "No design",
                                "Open a drawing (.gdraw) or import a DXF before saving a project.")
            return
        if self._project_path is not None:
            if self._save_gmodel_to(self._project_path):
                self._maybe_prompt_default_bed()
                self._maybe_prompt_part_defaults()
            return
        self._on_save_project_as()

    def _on_save_project_as(self) -> None:
        """Save As…: always prompt for a new .gmodel path, then save there."""
        self._commit_typed_value()
        if self._source_dxf_bytes is None and self._source_gdraw_bytes is None:
            QMessageBox.warning(self, "No design",
                                "Open a drawing (.gdraw) or import a DXF before saving a project.")
            return
        default = self._project_path or (
            Path(self._prefs["last_output_dir"] or ".")
            / ((self._source_name.rsplit(".", 1)[0] if self._source_name else "frame") + ".gmodel"))
        path_str, _ = QFileDialog.getSaveFileName(
            self, "Save GuildModel project", str(default), "GuildModel project (*.gmodel)")
        if not path_str:
            return
        if not path_str.lower().endswith(".gmodel"):
            path_str += ".gmodel"
        if self._save_gmodel_to(Path(path_str)):
            self._prefs["last_output_dir"] = str(Path(path_str).parent)
            prefs_mod.save(self._prefs)
            self._maybe_prompt_default_bed()
            self._maybe_prompt_part_defaults()

    def _on_open_project(self) -> None:
        if not self._confirm_discard():
            return
        path_str, _ = QFileDialog.getOpenFileName(
            self, "Open GuildModel project", self._prefs["last_output_dir"],
            "GuildModel project (*.gmodel);;All files (*)")
        if path_str:
            self._open_project(Path(path_str))

    def _open_project(self, path: Path, *, remember: bool = True) -> None:
        from guildmodel.core.project.gmodel import GModelError, load_gmodel
        try:
            bundle = load_gmodel(path)
        except GModelError as exc:
            QMessageBox.critical(self, "Open failed", f"{path.name}:\n{exc}")
            return
        proj = bundle.project
        # A tool renamed in Preferences ▸ Tools since this project was saved:
        # the project's uses of the old Id are read as the tool's present one,
        # before the tabs look the names up.
        from guildmodel.core.cam.tooling import rename_tools
        from guildmodel.gui import tool_store
        renamed = tool_store.renamed()
        if renamed and rename_tools(proj, renamed):
            self.append_log(f"[project] {path.name}: a tool it names has a new Id "
                            "in this library; the project follows it.")
        if bundle.gdraw_bytes:
            # The drawing is read before anything here changes: one that did
            # not parse left the window half opened, the old design under the
            # new file's name and settings, and a save wrote the mixture over
            # the file (the 2.0 bug hunt).
            import tempfile
            tmp = Path(tempfile.gettempdir()) / f"gmodel_{path.stem}.gdraw"
            try:
                tmp.write_bytes(bundle.gdraw_bytes)
                build_workspaces_from_gdraw(tmp)
            except Exception as exc:                          # noqa: BLE001
                QMessageBox.critical(self, "Open failed",
                                     f"{path.name}: its drawing could not be read:\n{exc}")
                return
        # A programmatic restore, not user edits — don't let the param setters
        # or the rebuild below mark the freshly-opened project dirty.
        self._restoring += 1
        try:
            self._open_project_body(bundle, proj, path, remember)
        finally:
            self._restoring -= 1

    def _open_project_body(self, bundle, proj, path: Path, remember: bool) -> None:
        for line in self.params.missing_from_library(proj.cam_params, proj.cam.material.name):
            self.append_log(f"[warn]  {path.name} names {line}: not in this machine's library.")
        for line in bundle.migrated:
            self.append_log(f"[project] {path.name}: {line}.")
        # Restore params first so the post-import rebuild uses them.
        self.params.set_material(proj.cam.material.name)
        self.params.set_castle_params(proj.castle)
        self.params.set_cam_params(proj.cam_params)
        self._worktable = proj.worktable          # restore the tagged bed (M7.4)
        self._wt_undo.clear()                     # a fresh project starts a clean history
        self._wt_redo.clear()
        self._bed_prompt_answered = False
        self._part_defaults_offered = set()  # a reopened project is a fresh offer
        self._tool_feeds_offered = None
        self._refresh_wt_undo_buttons()
        # The worktable's own program set (M20), out of the component sets. A
        # file from 1.8.x can carry a worktable.nc as a component's program (it
        # was written onto whichever component sat behind the Worktable tab);
        # one of those is taken as the bed's and not handed back to a component
        # that never cut it.
        from guildmodel.core.cam.placement import legacy_layout_to_nest
        from guildmodel.core.project.gmodel import WORKTABLE_ID
        comp_art = dict(bundle.component_artifacts)
        wt_art = comp_art.pop(WORKTABLE_ID, None)
        if wt_art is None:
            for cid, art in list(comp_art.items()):
                if set(art.get("programs") or {}) == {"worktable.nc"}:
                    wt_art = comp_art.pop(cid)
                    break
        top_is_bed = bool(bundle.programs) and set(bundle.programs) == {"worktable.nc"}
        if wt_art is None and top_is_bed:
            wt_art = {"programs": dict(bundle.programs), "setup": bundle.setup,
                      "machine": bundle.machine, "report": bundle.report}
        self._wt_programs = dict(wt_art["programs"]) if wt_art else {}
        self._wt_setup = wt_art.get("setup") if wt_art else None
        self._wt_machine = wt_art.get("machine") if wt_art else None
        self._wt_report = wt_art.get("report") if wt_art else None
        self._wt_nest = (proj.worktable_nest.model_copy(deep=True)
                         if proj.worktable_nest.placements
                         else legacy_layout_to_nest(proj.bed_layout, proj.components))
        self._clear_nest()
        top = None if top_is_bed else {
            "programs": dict(bundle.programs), "setup": bundle.setup,
            "machine": bundle.machine, "report": bundle.report}
        self._last_programs = dict(top["programs"]) if top else {}
        self._last_setup = top["setup"] if top else None
        self._last_machine = top["machine"] if top else None
        self._last_report = top["report"] if top else None
        # The workspaces the embedded drawing rebuilds below take these over
        # (`_seed_workspace_artifacts`); until 2026-09-26 they did not, and
        # activating the first fresh workspace wiped the lines above, so every
        # reopen lost the stored program and the next save dropped it from the
        # file.
        self._pending_artifacts = top if (top and top["programs"]) else None
        self._pending_component_artifacts = comp_art
        # The sculpts' bytes (M22), by sha256: every castle workspace rebuilt
        # below takes the whole set, and finds its own by the records' hashes.
        self._pending_sculpt_sources = {}
        for comp in (proj.components or []):
            params = comp.castle if comp.castle is not None else comp.temple
            for f in (getattr(params, "sculpts", None) or []):
                data = bundle.features.get(f.id)
                if data and f.source_sha256:
                    self._pending_sculpt_sources[f.source_sha256] = data
        self._pending_flagged = [c.id for c in (proj.components or []) if c.has_program]
        self._pending_components = list(proj.components or [])
        self._pending_temples_linked = proj.temples_linked
        self._pending_draft = proj.draft.model_copy(deep=True)   # the draft view (2.3)
        self._project_path = path
        # Readiness: a stored program means the reopened job is transmittable
        # (green) as soon as its DXF finishes importing below; otherwise the
        # import drops it to red. The model is rebuilt lazily from the DXF.
        self._mesh_built = False
        # A DXF project's one component says whether its program went stale
        # before the save; a drawing's workspaces each say so on activation.
        first = (proj.components or [None])[0]
        self._program_fresh = bundle.has_program() and not (
            first is not None and first.program_stale)
        self._program_stored = self._program_fresh
        self._act_export_nc.setEnabled(bundle.has_program())
        if remember:
            self._add_recent(str(path))
        self._update_title()
        self.append_log(
            f"[project] Opened {path.name} "
            f"({'with program' if bundle.has_program() else 'no program yet'})")
        if bundle.gdraw_bytes:
            # Whole-model project: rebuild every component from the embedded drawing,
            # then overlay the saved per-component params (M7.1 round-trip).
            import tempfile
            tmp = Path(tempfile.gettempdir()) / f"gmodel_{path.stem}.gdraw"
            tmp.write_bytes(bundle.gdraw_bytes)
            self._source_gdraw_bytes = bundle.gdraw_bytes
            self._source_dxf_bytes = None
            self._load_model(tmp, from_project=True)
            self._source_name = proj.source_file or tmp.name
            self._apply_components_to_workspaces(proj.components)
        elif bundle.dxf_bytes:
            import tempfile
            tmp = Path(tempfile.gettempdir()) / f"gmodel_{path.stem}.dxf"
            tmp.write_bytes(bundle.dxf_bytes)
            self._load_dxf(tmp, from_project=True)
            self._source_dxf_bytes = bundle.dxf_bytes
            self._source_name = proj.source_file or tmp.name
        else:
            QMessageBox.warning(self, "No DXF",
                                "This project has no embedded design; parameters restored only.")
            self._post_load_baseline()

    # ------------------------------------------------------------------ preferences

    def _follow_tool_renames(self, renames: dict) -> int:
        """A tool's Id changed in Preferences ▸ Tools (old Id -> new): every
        part of the open project that names the old Id names the new one, the
        parts not on screen included. The dock's own lists follow in
        `refresh_tool_lists`. Returns how many uses changed."""
        if not renames:
            return 0
        from guildmodel.core.cam.tooling import rename_tools
        n = 0
        for ws in self._workspaces:
            for attr in ("castle_params", "temple_params", "block_params"):
                n += rename_tools(getattr(ws, attr, None), renames)
        for old, new in renames.items():
            self.append_log(f"[tools] {old} is now {new}.")
        return n

    def _open_preferences(self) -> None:
        current = {**self._prefs, "dark_mode": self._dark_mode}
        dlg = PrefsDialog(current, self)
        accepted = dlg.exec() == QDialog.DialogCode.Accepted
        # A size the maker set is theirs to keep, Cancel or OK; the size it
        # opened at is not a choice and is not saved (2.3: the saved default
        # had been the tallest tab's demand).
        opened = getattr(dlg, "_opened_size", None)
        if opened is None or (int(dlg.width()), int(dlg.height())) != (opened.width(), opened.height()):
            self._prefs["prefs_dialog_size"] = [int(dlg.width()), int(dlg.height())]
        if not accepted:
            prefs_mod.save(self._prefs)
            return
        p = dlg.to_prefs()
        tool_renames = dlg.tool_renames()
        if tool_renames:
            # The Parts page was built before the Id changed and still names
            # the old one; left so, the stored default would be dropped as a
            # tool the library no longer has.
            from guildmodel.core.cam.tooling import rename_tools
            rename_tools(p.get("part_defaults"), tool_renames)
        old_preview_res = self._prefs["preview_resolution_mm"]
        kernel_was = self._model_kernel()
        scale_changed = p.get("ui_scale") != self._prefs.get("ui_scale")
        font_changed = p.get("ui_font") != self._prefs.get("ui_font")
        appearance_changed = any(
            p.get(k) != self._prefs.get(k)
            for k in ("viewport", "render3d", "toolpath_palette",
                      "layer_colors", "grid"))
        forming_changed = p.get("forming") != self._prefs.get("forming")
        self._prefs.update(p)
        prefs_mod.save(self._prefs)
        self._wheel_guard.set_delay(self._prefs.get("wheel_delay_s"))
        if forming_changed:
            # Preferences ▸ Forming (2.3): the radius rule into the panel,
            # the neutral surface into whatever formed view is up.
            self._forming_panel.set_tooling_index(self._forming_setup()["tooling_index"])
            self._drop_formed_caches()
            if self._forming_applies():
                self._show_formed()
            elif self._draft_applies():
                self._show_draft()

        # UI scale (BUILDPLAN-NEW UI-0): re-derive and re-apply immediately —
        # font here, stylesheet via the restyle below. `apply_ui_scale` is
        # idempotent (absolute, from the platform base), so this is safe to
        # run any number of times.
        if font_changed:
            from guildmodel.gui.style import ui_font
            theme.set_ui_font(ui_font.wants_bundled(self._prefs.get(ui_font.PREF_KEY)))
            appearance_changed = True     # the stylesheet names the face
        if scale_changed:
            app = QApplication.instance()
            hidpi.apply_ui_scale(
                app, hidpi.ui_scale(app.primaryScreen(), self._prefs))
            self.append_log("[ui] " + hidpi.scale_decision(
                app.primaryScreen(), self._prefs, app))
            appearance_changed = True     # force the stylesheet re-apply below

        # Re-bind shortcuts + rebuild the toolbar from the (possibly edited) prefs (M7.15).
        if "hotkeys" in p:
            self._apply_hotkeys()
        self.setAcceptDrops(True)             # a drawing or project dropped on the window (M20)
        if "toolbar" in p:
            self._rebuild_toolbar()

        # The tool library may have changed (Preferences ▸ Tools) — refresh every
        # tool combo so new/edited tools appear without a restart (M7.8). A
        # tool whose Id changed takes the open project's uses of it along.
        self._follow_tool_renames(tool_renames)
        self.params.refresh_tool_lists(renamed=tool_renames)

        # Appearance (viewport preset / light rig / model color / path palette):
        # push into the theme module, then refresh every surface. A dark-mode
        # flip refreshes them anyway; otherwise re-apply the current mode.
        if appearance_changed:
            _apply_appearance_prefs(self._prefs)
        if p["dark_mode"] != self._dark_mode:
            self._act_dark.setChecked(p["dark_mode"])
            self._apply_dark_mode(p["dark_mode"])
        elif appearance_changed:
            self._apply_dark_mode(self._dark_mode)
        if appearance_changed:
            self._recolor_toolpath_table(
                self.canvas.recolor_toolpaths(theme.toolpath_colors()))
        self.params.set_model_kernel(self._model_kernel())
        kernel_changed = self._model_kernel() != kernel_was
        if kernel_changed:
            # Every built front is the old kernel's: its picture, its edges,
            # its verdict and a program posted from it stayed on screen until
            # the next edit (2.3.2).
            self._drop_front_builds()
        if p["preview_resolution_mm"] != old_preview_res:
            # Cached stage meshes were built at the old resolution.
            self._stage_cache.clear()
            self._edge_cache.clear()
        if kernel_changed or p["preview_resolution_mm"] != old_preview_res:
            if self.stack.currentIndex() == 1 and self._castle_ready():
                self._rebuild_timer.start()

    def _drop_front_builds(self) -> None:
        """Forget every frame front's built model, with what was read off it
        (the verdict, the formed view's source, a stored program): the model
        kernel changed, and a front is what a kernel builds. A temple and a
        template are built the same way by any kernel and keep theirs."""
        from guildmodel.core.project.schema import ComponentKind
        active = self._active_ws
        if not self._workspaces:
            fronts_active = not self._active_is_flat()      # a plain drawing: one front
        else:
            fronts_active = (0 <= active < len(self._workspaces)
                             and self._workspaces[active].kind == ComponentKind.FRAME_FRONT)
        for i, ws in enumerate(self._workspaces):
            if ws.kind != ComponentKind.FRAME_FRONT or i == active:
                continue
            ws.stage_cache.clear()
            ws.edge_cache.clear()
            ws.mesh_built = False
            ws.mesh_verdict = None
            ws.verdict_mesh = None
            ws.program_stored = False
            ws.program_fresh = False
        if fronts_active:
            self._stage_cache.clear()
            self._edge_cache.clear()
            self._mesh_built = False
            self._mesh_verdict = None
            self._verdict_mesh = None
            self._drop_formed_caches()
            self._invalidate_program()
            if self.stack.currentIndex() == 1:
                self._show_active_3d()          # nothing built: the viewer says so
            self._refresh_readiness()

    # ------------------------------------------------------------------ connections

    def _connect_signals(self) -> None:
        self.canvas.zoom_changed.connect(self._on_zoom_changed)
        self.canvas.measure_changed.connect(self._on_measure_changed)

        for layer, cb in self.params.layer_checks.items():
            cb.toggled.connect(
                lambda checked, lyr=layer: self.canvas.set_layer_visible(lyr, checked)
            )

        # Live parametric rebuild (debounced; only while the 3D view is up)
        self.params.castle_changed.connect(self._on_castle_params_changed)
        self.params.sculpt_add_requested.connect(self._on_sculpt_add)        # M22
        self.params.sculpt_mount_changed.connect(self._on_sculpt_mount_changed)
        self.params.sculpt_resnap_requested.connect(self._on_sculpt_resnap)
        self.params.sculpt_handle_requested.connect(self._on_sculpt_handle)
        self.params.sculpts_changed.connect(self._on_sculpts_changed)      # a temple's records
        self.params.sculpts_changed.connect(self._mark_dirty)
        self.params.castle_sliding.connect(self._on_castle_sliding)
        self.params.stock_changed.connect(self._on_stock_changed)
        self.params.stock_sliding.connect(self._on_stock_sliding)
        self.params.zone_hovered.connect(self._on_zone_hover)
        self.params.cam_changed.connect(self._on_cam_changed)
        self.params.temples_link_requested.connect(self._on_temples_link_requested)
        self.params.front_placement_changed.connect(self._on_front_placement_changed)
        # Any user param edit means unsaved work (suppressed during restores).
        self.params.castle_changed.connect(self._mark_dirty)
        self.params.stock_changed.connect(self._mark_dirty)
        self.params.cam_changed.connect(self._mark_dirty)
        self.view3d.stage_changed.connect(self._on_stage_changed)
        self.view3d.playback_step_changed.connect(self._on_playback_step)
        self.view3d.collision_paused.connect(self._on_collision_paused)
        # The Forming panel (M18): a handle moving re-warps and nothing else;
        # a settled value is written to the component and marks the project.
        self._forming_panel.sliding.connect(self._on_forming_sliding)
        self._forming_panel.layout_sliding.connect(self._on_forming_layout_sliding)
        self._forming_panel.layout_released.connect(self._on_forming_layout_released)
        self._forming_panel.changed.connect(self._on_forming_changed)
        self._forming_panel.groove_toggled.connect(self._on_forming_groove)
        self._forming_panel.ghost_toggled.connect(self.view3d.set_formed_ghost)
        self._forming_panel.export_requested.connect(self._on_export_formed_stl)
        self._forming_panel.dies_changed.connect(self._on_dies_changed)           # M23
        self._forming_panel.dies_export_requested.connect(self._on_export_dies)
        self._forming_panel.nest_export_requested.connect(self._on_export_nests)   # M25
        self._forming_panel.set_tooling_index(self._forming_setup()["tooling_index"])
        # The Draft panel (2.3)
        self._draft_panel.changed.connect(self._on_draft_changed)
        self._draft_panel.sliding.connect(self._on_draft_sliding)
        self._draft_panel.tip_bend_changed.connect(self._on_draft_tip_bend)
        self._draft_panel.match_pocket_requested.connect(self._on_match_pocket)
        self._draft_panel.blueprint_requested.connect(self._on_export_blueprint)
        self.params.tip_bend_changed.connect(self._on_tip_bend_edited)

        # Restore persisted material + CAM params (machine / tool / strategy /
        # feeds). Set the material first (without repopulating), then apply the
        # persisted CAM values so the user's last edits survive the restart.
        self.params.set_material(self._prefs.get("material_name") or "acetate")
        saved_cam = self._prefs.get("cam_params") or {}
        if saved_cam:
            from guildmodel.core.project.schema import CastleCamParams
            try:
                self.params.set_cam_params(CastleCamParams(**saved_cam))
            except Exception:
                pass

    # ------------------------------------------------------------------ view switch

    def _on_worktable_tab(self) -> bool:
        return (self._worktable_tab_index >= 0
                and self.component_tabs.currentIndex() == self._worktable_tab_index)

    def _component_sim_enabled(self) -> bool:
        """The active component can be cut-simulated (a buildable castle frame or
        a flat part)."""
        castle_ready = self._partition is not None and self._partition.classified
        return castle_ready or self._active_is_flat()

    def _bed_sim_enabled(self) -> bool:
        """A placed part on the bed: the sim generates the program first (M20)."""
        return self._bed_can_generate()

    # ------------------------------------------------ view-aware sidebar (UX pass)

    def _build_sim_panel(self) -> QWidget:
        """The dock's Simulation page — shown while the Simulation view is active on a
        component (BUILDPLAN UX pass — view-aware sidebar). A read-only cut verdict so
        the result sits where the maker's eyes already are, plus a re-run and a scrub
        hint; the editable parameters return the moment they switch back to 2D / 3D."""
        page = QWidget()
        page.setObjectName("simPanel")
        v = QVBoxLayout(page)
        v.setContentsMargins(10, 10, 10, 10)
        v.setSpacing(8)

        title = QLabel("Simulation")
        title.setObjectName("sectionTitle")
        v.addWidget(title)

        self._sim_verdict_lbl = QLabel("No cut simulated yet.")
        self._sim_verdict_lbl.setWordWrap(True)
        v.addWidget(self._sim_verdict_lbl)

        self._sim_summary_lbl = QLabel("")
        self._sim_summary_lbl.setObjectName("smallLabel")
        self._sim_summary_lbl.setWordWrap(True)
        v.addWidget(self._sim_summary_lbl)

        v.addSpacing(6)
        self._sim_rerun_btn = QPushButton("Re-run simulation")
        self._sim_rerun_btn.setToolTip("Re-simulate the cut for the active part.")
        self._sim_rerun_btn.clicked.connect(lambda: self._switch_view(2, run=True))
        v.addWidget(self._sim_rerun_btn)

        hint = QLabel("Use the ▶ play control below the view to scrub the cut "
                      "op by op. Warnings are listed in the Inspector.")
        hint.setObjectName("mutedSmallLabel")
        hint.setWordWrap(True)
        v.addWidget(hint)
        v.addStretch(1)
        return page

    def _update_sim_panel(self) -> None:
        """Fill the Simulation dock page from the active component's cut report."""
        if getattr(self, "_sim_verdict_lbl", None) is None:
            return
        report = self._active_sim_report
        if report is None:
            self._sim_verdict_lbl.setText("No cut simulated yet — press Re-run.")
            self._sim_verdict_lbl.setStyleSheet("font-weight: 700;")
            self._sim_summary_lbl.setText("")
            return
        try:
            status = report.status()
            lines = report.summary_lines()
        except Exception:               # a shape without the CutReport helpers
            self._sim_verdict_lbl.setText("Cut simulated.")
            self._sim_verdict_lbl.setStyleSheet("font-weight: 700;")
            self._sim_summary_lbl.setText("")
            return
        text, color = {
            "ok": ("✓ Cut verified", "#3a8c3a"),
            "warn": ("⚠ Cut needs attention", "#c08a00"),
            "fail": ("✗ Cut incomplete", "#c0392b"),
        }.get(status, ("Cut result", ""))
        if getattr(report, "faults", ()):
            text = "✗ Tool meets stock"
        self._sim_verdict_lbl.setText(text)
        self._sim_verdict_lbl.setStyleSheet(
            f"font-weight: 700; color: {color};" if color else "font-weight: 700;")
        self._sim_summary_lbl.setText("\n".join(lines))

    def _sync_dock_page(self) -> None:
        """Point the right dock at the page matching the active tab + view (UX pass —
        view-aware sidebar): worktable controls on the bed, the Simulation verdict in
        Sim view, else the component parameters. The single authority for the dock
        page, called at the end of every `_switch_view`."""
        if self._on_worktable_tab():
            self._dock_stack.setCurrentIndex(1)
        elif self._current_view == 2:
            self._update_sim_panel()
            self._dock_stack.setCurrentIndex(2)
        else:
            self._dock_stack.setCurrentIndex(0)

    def _switch_view(self, view: int, *, run: bool = False, remember: bool = True) -> None:
        """Single source of truth for the central view. Renders `view`
        (0 = 2D, 1 = 3D, 2 = Sim) for the ACTIVE tab and always re-pushes that tab's
        content, so a (tab, view) combination is never stale (BUILDPLAN M7.12).

        Tab mapping — a component: outline / mesh / cut-sim; the Worktable: bed canvas
        / (no 3D) / bed cut-sim. `run=True` (an explicit Sim-toggle click) starts the
        sim when no fresh result is cached; a passive switch (tab change, build done)
        falls back to 2D rather than auto-running an expensive sim."""
        # Push the viewer's content BEFORE making its page current: while the page is
        # hidden the renders are skipped (no framebuffer error), so the showEvent on
        # `setCurrentIndex` draws the new content directly — no one-frame flash of the
        # previous component's view (BUILDPLAN M7.12).
        if self._on_worktable_tab():
            if view == 2 and self._show_bed_sim(run):
                self.view3d.set_mode("sim")
                self.stack.setCurrentIndex(1)
            else:                                 # 2D bed (3D N/A on the bed)
                view = 0
                self.stack.setCurrentIndex(self._worktable_page_index)
        else:
            if view == 1:
                self.view3d.set_mode("model")
                self._show_active_3d()            # re-push the active component's mesh
                self.stack.setCurrentIndex(1)
            elif view == 2 and self._show_component_sim(run):
                self.view3d.set_mode("sim")
                self.stack.setCurrentIndex(1)
            else:
                view = 0
                self.stack.setCurrentIndex(0)
        self._current_view = view
        if remember and not self._on_worktable_tab():
            self._component_view = view   # the view the maker chose (M20 session two)
        self._sync_dock_page()            # dock follows the view (view-aware sidebar)
        self._update_view_toggles()

    def _update_view_toggles(self) -> None:
        """Reflect the active view + per-tab availability on the toolbar toggles. The
        Sim toggle disables when nothing's ready — guiding the user to load / build /
        nest first; 3D disables on the Worktable (the bed has no model view)."""
        on_wt = self._on_worktable_tab()
        self._act_view2d.setChecked(self._current_view == 0)
        self._act_view3d.setChecked(self._current_view == 1)
        self._act_simulate.setChecked(self._current_view == 2)
        self._act_view3d.setEnabled(not on_wt)
        self._act_simulate.setEnabled(
            self._bed_sim_enabled() if on_wt else self._component_sim_enabled())
        self.zoom_label.setVisible(self._current_view == 0 and not on_wt)
        # Measure: only on the component 2D outline, and only with geometry loaded.
        # Leaving that view ends measure mode (uncheck fires _on_toggle_measure).
        measure_ok = self._current_view == 0 and not on_wt and self.canvas.has_layers()
        self._act_measure.setEnabled(measure_ok)
        if not measure_ok and self._act_measure.isChecked():
            self._act_measure.setChecked(False)
        # Turntable: a 3D-viewer control, so it is live on either 3D page and
        # inert on the 2D outline and the bed. It is *not* stopped on the way
        # out — the viewer's own `hideEvent` parks it and `showEvent` picks it
        # up, so a trip to the 2D view and back does not cost the maker a click.
        self._act_turntable.setEnabled(self._current_view in (1, 2))
        # Forming: a frame-front view state. The action stays checked across
        # tabs like the turntable does; the panel and the formed scene follow
        # the active component (M18).
        self._act_forming.setEnabled(self._forming_available())
        self._sync_forming_panel()
        # Draft (2.3): the same kind of view state, exclusive with Forming.
        self._act_draft.setEnabled(self._draft_available())
        self._act_blueprint.setEnabled(self._draft_available())
        self._sync_draft_panel()

    def _show_component_sim(self, run: bool) -> bool:
        """Show the active component's cut-sim — the cached result, or start it when
        `run` and it's runnable. Returns True if the sim view should be shown."""
        if self._active_sim_removal is not None:
            self.view3d.show_report(self._active_sim_report)
            self.view3d.set_plan(self._active_sim_removal)
            return True
        if run and self._component_sim_enabled():
            self._start_component_sim()
            return True
        return False

    def _show_bed_sim(self, run: bool) -> bool:
        """Show the bed cut-sim — the cached result, or start it when `run`."""
        if self._bed_removal is not None:
            self.view3d.show_report(self._bed_report)
            self.view3d.set_plan(self._bed_removal)
            return True
        if run and self._bed_sim_enabled():
            self._start_bed_sim()
            return True
        return False

    # -------------------------------------------------------- active 3D preview

    def _active_workspace(self):
        """The active component's workspace, or None before anything is loaded."""
        i = self._active_ws
        return self._workspaces[i] if 0 <= i < len(self._workspaces) else None

    def _active_is_flat(self) -> bool:
        """The active component is a flat part (temple / base-curve block)."""
        ws = self._active_workspace()
        if ws is None:
            return self._is_temple
        return bool(ws.is_temple or self._is_block_workspace(ws))

    def _active_mesh_key(self) -> str:
        """The active component's mesh cache key (its teaching stage, or 'flat')."""
        return "flat" if self._active_is_flat() else self._stage

    def _has_active_3d(self) -> bool:
        """True if the active component already has a built mesh to show."""
        return self._stage_cache.get(self._active_mesh_key()) is not None

    def _active_program_zero_3d(self):
        """(datum_xyz, stock) for the active part's G54 work-zero in the design
        frame — drives the 3D axis-triad marker — or (None, None)."""
        pz = self.params.cam_params().program_zero
        if self._active_is_flat():
            stock = self._flat_stock()
        elif self._outline_poly is not None:
            stock = self.params.castle_params().stock
        else:
            return None, None
        return pz.datum_world(stock), stock

    def _show_active_3d(self) -> None:
        """Show the active component's built mesh in the 3D preview (cached). Clears
        the view if nothing is built yet, so the 3D always reflects the active tab.

        Verifies here as well as at the two `finished` handlers, because this is
        the path Build 3D and every component-tab switch take. Without it the
        toolbar button displayed unverified meshes, and switching tabs left the
        *previous* component's verdict in the status bar and the Inspector —
        UI-0's hole reopening in the third worker, which is the exact failure
        `gui/mesh_build.py` was created to stop repeating.
        """
        mesh = self._stage_cache.get(self._active_mesh_key())
        if mesh is None:
            if self._shown_part == self._open_part_key() and self._rebuild_in_hand():
                # The part as it last was, until its build lands (2026-12-05,
                # the report's C1). A change clears the caches first and
                # builds after, and emptying the viewer between the two left
                # it blank for the whole of every rebuild, the overlay of
                # *Move on the part* gone with it. `_settle_kept_picture`
                # takes the picture down if the build ends with nothing.
                return
            self._shown_part = None
            self._sculpt_host_last = None
            self.view3d.clear()
            # Nothing on screen to have an opinion about. Without this, the
            # verdict from whichever component was shown last would keep
            # flagging problems against an empty viewer.
            self._mesh_verdict = None
            self._refresh_inspector()
            return
        if (self._active_is_flat() and self._built_from(mesh) is not None
                and not self._rebuild_in_hand() and self.stack.currentIndex() != 1
                and not self._cached_is_current()):
            # A flat part changed while the 2D view was up: no build was
            # started for it (nobody was looking) and its old model stayed in
            # the cache, to be shown as the part. Shown, and built behind it.
            self._rebuild_timer.start()
        zero, _ = self._active_program_zero_3d()
        edges = self._edge_cache.get(self._active_mesh_key())
        forming = self._forming_applies()
        draft = self._draft_applies()
        if not forming and not draft and self.view3d.formed_active:
            self.view3d.show_flat()         # a temple or a template: never formed
        if self._active_is_flat():
            self.view3d.show_mesh(mesh, stock=self._flat_stock(),
                                  core_guide=self._active_core_guide,
                                  program_zero=zero, edges=edges)
        else:
            self.view3d.show_mesh(mesh, stock=self.params.castle_params().stock,
                                  program_zero=zero, edges=edges)
        self._note_shown(mesh)
        self._set_mesh_verdict(mesh)
        if forming:
            self._show_formed()
        elif draft:
            self._show_draft()

    def _open_part_key(self) -> tuple:
        """What names the open part's model: the design, the part, the mesh."""
        return (getattr(self, "_design_token", 0), self._active_ws, self._active_mesh_key())

    def _note_shown(self, mesh) -> None:
        """The viewer now holds the open part's model: whose picture it is,
        and the surface that part's meshes sit on (its own without them when
        it has any, which `Viewer3D.show_mesh` took from the same place)."""
        self._shown_part = self._open_part_key()
        host = (getattr(mesh, "metadata", None) or {}).get("sculpt_host")
        self._sculpt_host_last = host if host is not None else mesh

    def _rebuild_in_hand(self) -> bool:
        """A build of the open part is starting, running, or owed once the
        debounce or the build before it ends."""
        if self._build_starting or self._rebuild_pending or self._rebuild_timer.isActive():
            return True
        if not self._mesh_busy():
            return False
        worker = getattr(self, "_mesh_worker", None)
        if getattr(worker, "_design_token", None) != getattr(self, "_design_token", 0):
            return False
        parts = getattr(worker, "_design_parts", None)
        if parts is not None:
            return self._active_ws in parts
        return getattr(worker, "_design_ws", None) == self._active_ws

    def _settle_kept_picture(self) -> None:
        """A build has ended. If the open part has no model and none is
        coming (the build failed, or was canceled), the picture kept through
        it is of a part that no longer is: it goes."""
        if (self._shown_part is not None and not self._on_worktable_tab()
                and not self._has_active_3d() and not self._rebuild_in_hand()):
            self._show_active_3d()

    # -------------------------------------------------------- component notebook

    def _populate_component_tabs(self) -> None:
        """Rebuild the component tab bar from ``self._workspaces`` (M7.3), with a
        trailing **Worktable** tab — the interactive bed, a peer of the components
        (BUILDPLAN M7.4)."""
        tb = self.component_tabs
        tb.blockSignals(True)
        while tb.count():
            tb.removeTab(0)
        for ws in self._workspaces:
            idx = tb.addTab(ws.label)
            tb.setTabEnabled(idx, ws.enabled)
            if not ws.enabled:
                tb.setTabToolTip(idx, f"{ws.label}: not in this model")
        self._worktable_tab_index = tb.addTab("Worktable")
        tb.setTabToolTip(self._worktable_tab_index,
                         "The cutting bed — import a bed DXF, tag role zones + keep-outs")
        tb.blockSignals(False)
        tb.setVisible(True)
        self._lazy_built = set()                        # a new set of parts (M20)
        self._refresh_bed_parts_list()                  # the Parts rows (M19)
        self._refresh_temple_link_button()

    def _temple_workspaces(self) -> list:
        """The enabled temple workspaces, in tab order."""
        from guildmodel.core.project.schema import ComponentKind
        return [ws for ws in self._workspaces
                if ws.kind in (ComponentKind.TEMPLE_RIGHT, ComponentKind.TEMPLE_LEFT)
                and ws.enabled]

    # The temple settings the link shares: everything on the Temple tab but
    # the fixture zone and the seats (the drawing's), the part's program zero
    # (Machine tab) and its overrides (Cut tab).
    _TEMPLE_OWN = ("fixture_zone", "inlays")

    def _temple_shared_settings(self, ws) -> dict:
        """What the link copies from `ws`, as plain data, for a comparison."""
        t = ws.temple_params
        return {
            "temple": (t.model_dump(exclude=set(self._TEMPLE_OWN)) if t is not None else None),
            "program_zero": (ws.program_zero.model_dump() if ws.program_zero is not None
                             else None),
            "cam_overrides": (ws.cam_overrides.model_dump() if ws.cam_overrides is not None
                              else None),
        }

    def _temples_match(self) -> bool:
        """True when every temple carries the same shared settings."""
        temples = self._temple_workspaces()
        if len(temples) < 2:
            return True
        first = self._temple_shared_settings(temples[0])
        return all(self._temple_shared_settings(ws) == first for ws in temples[1:])

    def _mirror_temple_settings(self, src) -> list[str]:
        """Copy `src`'s shared settings onto the other temples (2026-11-02; the
        Apply-to-both button's copy until then). Each keeps its own fixture
        zone and seats. A temple that changes has its model and program
        marked stale, as an edit on its own tab would; returns their labels."""
        from guildmodel.core.project.schema import component_fixture_zone
        if src.temple_params is None:
            return []
        changed = []
        for ws in self._temple_workspaces():
            if ws is src:
                continue
            zone = ((ws.temple_params.fixture_zone if ws.temple_params is not None else "")
                    or component_fixture_zone(ws.kind))
            new = src.temple_params.model_copy(update={
                "fixture_zone": zone,
                "inlays": list(ws.temple_params.inlays) if ws.temple_params is not None else []})
            same = (ws.temple_params is not None
                    and new.model_dump() == ws.temple_params.model_dump()
                    and ws.program_zero == src.program_zero
                    and ws.cam_overrides == src.cam_overrides)
            if same:
                continue
            ws.temple_params = new
            ws.program_zero = (src.program_zero.model_copy() if src.program_zero is not None
                               else None)
            ws.cam_overrides = (src.cam_overrides.model_copy() if src.cam_overrides is not None
                                else None)
            # the meshes' bytes travel with their records: a copied record
            # without its source built, posted and saved nothing (the 2.1
            # bug hunt)
            for f in new.sculpts:
                data = src.sculpt_sources.get(f.source_sha256)
                if data is not None and f.source_sha256 not in ws.sculpt_sources:
                    ws.sculpt_sources[f.source_sha256] = data
            ws.mesh_built = False
            ws.stage_cache = {}
            ws.edge_cache = {}
            ws.core_guide = None
            ws.program_stored = ws.program_fresh = False
            changed.append(ws.label)
        return changed

    def _refresh_temple_link_button(self) -> None:
        """The link's switch: on the dock while a temple is open and the
        project has another temple to link it to; showing the link's state."""
        ws = self._active_workspace()
        show = (ws is not None and ws in self._temple_workspaces()
                and len(self._temple_workspaces()) >= 2)
        self.params.set_temples_linked(self._temples_linked)
        self.params.set_temple_link_visible(show)

    def _on_temples_link_requested(self, on: bool) -> None:
        """The link's switch clicked. Off: each temple keeps its own settings
        from here. On: the other temple takes this one's settings, after
        asking, since that is what re-linking means."""
        from PySide6.QtWidgets import QMessageBox
        if not on:
            self._temples_linked = False
            self.params.set_temples_linked(False)
            self._mark_dirty()
            self.append_log("[temple] Temples unlinked: each temple keeps its own "
                            "Temple, Cut and Machine settings from here.")
            self.status_lbl.setText("Temples unlinked")
            return
        self._sync_active_workspace()          # the open temple's tab, as edited
        active = self._active_workspace()
        others = [ws for ws in self._temple_workspaces() if ws is not active]
        if active is None or active not in self._temple_workspaces() or not others:
            self.params.set_temples_linked(self._temples_linked)
            return
        if not self._temples_match():
            names = " and ".join(ws.label for ws in others)
            ans = QMessageBox.question(
                self, "Link the temples",
                f"Linking the temples again will change {names} to {active.label}'s "
                "settings: the Temple tab, the program zero and the part overrides. "
                f"{names} keeps its own seats and fixture zone.\n\nContinue?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
                QMessageBox.StandardButton.Cancel)
            if ans != QMessageBox.StandardButton.Yes:
                self.params.set_temples_linked(False)
                return
        self._temples_linked = True
        self.params.set_temples_linked(True)
        changed = self._mirror_temple_settings(active)
        self._mark_dirty()
        if changed:
            self.append_log(f"[temple] Temples linked: {', '.join(changed)} now cut as "
                            f"{active.label} does (seats and fixture zone kept per temple).")
            self.status_lbl.setText("Temples linked; " + ", ".join(changed) + " updated")
        else:
            self.append_log("[temple] Temples linked.")
            self.status_lbl.setText("Temples linked")

    def _resolve_temples_link(self, saved) -> None:
        """The link's state for a reopened project: what the file says, or,
        for a file from before the link, linked when its temples match and
        unlinked when they were set apart."""
        if saved is None:
            saved = self._temples_match()
            if not saved and len(self._temple_workspaces()) >= 2:
                self.append_log("[temple] The temples of this project differ, so they "
                                "open unlinked; link them from the dock to make them alike.")
        self._temples_linked = bool(saved)
        self._refresh_temple_link_button()

    def _place_fronts(self, workspaces, *, saved: bool = False) -> None:
        """Place every frame front on its blank as its params say (2026-10-14):
        as drawn, or centered on the blank (`place_front_on_blank`). Geometry
        only, done before the views draw it. A front whose params are still the
        dock's (a plain DXF) takes the dock's word. `saved` params came from a
        file, their seats already where the front is going."""
        from guildmodel.core.project.schema import ComponentKind
        from guildmodel.gui.component_workspace import place_front_on_blank
        for ws in workspaces:
            if ws.kind != ComponentKind.FRAME_FRONT:
                continue
            params = ws.castle_params or self.params.castle_params()
            if place_front_on_blank(ws, params.origin_from_drawing, carry_seats=not saved):
                ox, oy = ws.drawing_offset
                self.append_log(
                    f"[model] {ws.label or 'Frame front'}: centered on the blank "
                    f"(drawing moved {ox:+.2f}, {oy:+.2f} mm).")

    def _on_front_placement_changed(self, origin_from_drawing: bool) -> None:
        """Stock tab ▸ Origin from drawing (2026-10-14).

        The front is placed by moving the drawing, so for the active front this
        is a geometry reload: every cached mesh, the stored program, the toolpath
        overlay and the inspector inputs described the old frame, and the 2D
        canvas, the hinge and zone lists and the stock box are redrawn from the
        new one. A temple's own checkbox lives on its tab and is applied at
        build time instead (`relief.flat.place_temple_on_blank`)."""
        from guildmodel.core.project.schema import ComponentKind
        from guildmodel.gui.component_workspace import place_front_on_blank
        ws = self._active_workspace()
        if ws is None or ws.kind != ComponentKind.FRAME_FRONT:
            return
        self._sync_active_workspace()            # the dock's new value onto the workspace
        self._mark_dirty()
        if not place_front_on_blank(ws, origin_from_drawing):
            return                               # already there: a drawing on its origin
        self._design_token += 1                  # a build in flight is for the frame we left
        ws.mesh_built = False
        ws.stage_cache = {}
        ws.edge_cache = {}
        ws.program_stored = ws.program_fresh = False
        ws.diag = {}
        self._drop_formed_caches()
        self._restoring += 1                     # the dock is re-filled, not edited
        try:
            self._load_active_geometry(ws)
            self._apply_workspace_to_ui(ws)
        finally:
            self._restoring -= 1
        self._invalidate_program()
        self._refresh_readiness()
        ox, oy = ws.drawing_offset
        where = ("as drawn" if origin_from_drawing
                 else f"centered on the blank (drawing moved {ox:+.2f}, {oy:+.2f} mm)")
        self.append_log(f"[model] {ws.label or 'Frame front'}: {where}.")

    def _on_component_tab_changed(self, index: int) -> None:
        if index == self._worktable_tab_index:
            self._activate_worktable_tab()
        elif 0 <= index < len(self._workspaces):
            self._activate_workspace(index)

    def _sync_active_workspace(self) -> None:
        """Persist the active component's mutable artifacts (mesh / programs /
        readiness — written by the workers onto ``self._*``) back into its
        workspace before switching away."""
        i = self._active_ws
        if not (0 <= i < len(self._workspaces)):
            return
        from guildmodel.core.project.schema import ComponentKind
        ws = self._workspaces[i]
        ws.stage = self._stage
        ws.stage_cache = self._stage_cache
        ws.edge_cache = self._edge_cache
        ws.mesh_built = self._mesh_built
        ws.core_guide = self._active_core_guide
        ws.last_programs = self._last_programs
        ws.last_setup = self._last_setup
        ws.last_machine = self._last_machine
        ws.last_report = self._last_report
        ws.program_stored = self._program_stored
        ws.program_fresh = self._program_fresh
        ws.mesh_verdict = self._mesh_verdict
        ws.verdict_mesh = getattr(self, "_verdict_mesh", None)
        ws.diag = {                               # M7.14 inspector inputs per component
            "reach": self._diag_reach, "clearance": self._diag_clearance,
            "lint": self._diag_lint, "cut_report": self._diag_cut_report,
            "zprofile": self._diag_zprofile,
        }
        # Capture this component's editable params from the kind-aware dock (M7.3).
        if ws.kind == ComponentKind.FRAME_FRONT:
            ws.castle_params = self.params.castle_params()
        elif ws.kind in (ComponentKind.TEMPLE_RIGHT, ComponentKind.TEMPLE_LEFT):
            ws.temple_params = self.params.temple_params()
        elif ws.kind in (ComponentKind.BASE_CURVE_RIGHT, ComponentKind.BASE_CURVE_LEFT):
            ws.block_params = self.params.block_params()
        ws.program_zero = self.params._program_zero()    # per-component G54 datum (M11)
        ws.cam_overrides = self.params.cam_overrides()   # per-component CAM (M16)
        if (ws.kind in (ComponentKind.TEMPLE_RIGHT, ComponentKind.TEMPLE_LEFT)
                and self._temples_linked):
            self._mirror_temple_settings(ws)             # the temples' link (2026-11-02)

    def _load_active_geometry(self, ws: ComponentWorkspace) -> None:
        """Point the active ``self._*`` working set at ``ws``."""
        self._outline_poly = ws.outline_poly
        self._lens_od = ws.lens_od
        self._lens_os = ws.lens_os
        self._partition = ws.partition
        self._hinge_polys = ws.hinge_polys
        self._inlay_polys = ws.inlay_polys
        self._engraving_curves, self._engraving_graphics = ws.engraving_split()
        self._is_temple = ws.is_temple
        self._stage = ws.stage
        self._stage_cache = ws.stage_cache
        self._edge_cache = ws.edge_cache
        self._mesh_built = ws.mesh_built
        self._active_core_guide = ws.core_guide
        self._last_programs = ws.last_programs
        self._last_setup = ws.last_setup
        self._last_machine = ws.last_machine
        self._last_report = ws.last_report
        self._program_stored = ws.program_stored
        self._program_fresh = ws.program_fresh
        # the part's own verdict: the 2D view's tab switch kept the last one's
        self._mesh_verdict = ws.mesh_verdict
        self._verdict_mesh = ws.verdict_mesh
        d = ws.diag or {}                         # M7.14 inspector inputs per component
        self._diag_reach = d.get("reach", [])
        self._diag_clearance = d.get("clearance", [])
        self._diag_lint = d.get("lint", [])
        self._diag_zprofile = d.get("zprofile", [])
        self._diag_cut_report = d.get("cut_report")
        self._refresh_inspector()

    def _apply_workspace_to_ui(self, ws: ComponentWorkspace) -> None:
        """Re-render the shared views + dock + actions for the active component."""
        from guildmodel.core.project.schema import ComponentKind

        self._clear_toolpath_overlay()       # the overlay belonged to the old tab (M7.11)
        self.canvas.set_layers(ws.display_layers())
        # The 2D view is the back of the frame: the intake mirrors the drawing
        # into posterior coordinates, so an asymmetric front arrives flipped
        # from what GuildDraw showed a moment ago (M20).
        self.canvas.set_caption(
            "Back view (posterior), mirrored from the drawing"
            if ws.kind == ComponentKind.FRAME_FRONT and ws.outline_poly is not None else "")
        non_empty = [k for k, v in ws.layers.items() if v]
        self.params.set_file(
            ws.label,
            "Layers: " + ", ".join(non_empty) if non_empty else "No recognized layers")
        self.params.set_hinges(ws.hinge_polys, ws.outline_poly)
        self.params.set_zones(ws.partition)

        # Kind-aware param dock (M7.3): show this component's tabs and push its
        # stored params in (signals blocked so activation never triggers a
        # rebuild; a plain-DXF frame has None params → the dock is left as-is).
        self.params.set_component_kind(ws.kind)
        self._refresh_temple_link_button()
        self.params.blockSignals(True)
        try:
            if ws.kind == ComponentKind.FRAME_FRONT and ws.castle_params is not None:
                self.params.set_castle_params(ws.castle_params)
            if ws.kind == ComponentKind.FRAME_FRONT and ws.forming is not None:
                # Seed the pad-splay angle from the drawing's bridge angle (M13.1)
                # — a no-op once the maker has touched the splay controls.
                self.params.seed_pad_splay_angle(
                    getattr(ws.forming, "bridge_angle_deg", 0.0) or 0.0)
            if ws.kind == ComponentKind.FRAME_FRONT and ws.partition is not None:
                # Seed the splay run from this frame: bottom-center to just past
                # the lower nosepad SCULPT line (user rule, M13 fixes).
                from guildmodel.core.relief.features import default_splay_run_mm
                run = default_splay_run_mm(ws.partition)
                if run is not None:
                    self.params.seed_pad_splay_run(run)
            elif (ws.kind in (ComponentKind.TEMPLE_RIGHT, ComponentKind.TEMPLE_LEFT)
                  and ws.temple_params is not None):
                self.params.set_temple_params(ws.temple_params)
                self._update_tip_bend_readout(ws)
            elif (ws.kind in (ComponentKind.BASE_CURVE_RIGHT, ComponentKind.BASE_CURVE_LEFT)
                  and ws.block_params is not None):
                self.params.set_block_params(ws.block_params)
            if ws.program_zero is not None:          # restore this part's G54 datum (M11)
                self.params._set_program_zero(ws.program_zero)
            self.params.set_cam_overrides(ws.cam_overrides)   # this part's CAM (M16)
            # This part's seats (§8a): the dock's rows follow the drawing's
            # INLAY curves, each feature matched to its seat.
            self.params.set_inlay_geometry(ws.inlay_polys, ws.hinge_polys)
            if ws.kind == ComponentKind.FRAME_FRONT:
                # This front's forming into the panel (M18); a drawing that
                # carries none is flat, with the press combo one click away.
                from guildmodel.core.project.schema import FormingMetadata
                if ws.forming is None:
                    ws.forming = FormingMetadata()
                if ws.forming.crease_gap_mm <= 0.0 and ws.castle_ready:
                    # The creases start at the bridge's upper corners, so the
                    # gap defaults to the drawing's own bridge width there.
                    from guildmodel.core.forming import bridge_geometry
                    geom = bridge_geometry(ws.partition, ws.lens_od, ws.lens_os)
                    ws.forming = ws.forming.model_copy(
                        update={"crease_gap_mm": round(geom.top_width, 1)})
                # Separated rims and a monocle have no bridge to project: the
                # map ignores a projection, so the front does not carry one.
                # A monocle has no second eye to wrap toward either; its wrap
                # is kept, since the press row is named by the pair.
                projects = ws.partition is None or not ws.partition.halves
                if not projects and ws.forming.bridge_projection_mm:
                    ws.forming = ws.forming.model_copy(update={"bridge_projection_mm": 0.0})
                self._forming_panel.set_bridge_projects(
                    projects, wraps=projects or ws.partition.separated)
                self._forming_panel.set_forming(ws.forming)
        finally:
            self.params.blockSignals(False)
        self.view3d.set_stage_enabled(ws.castle_ready)
        self.view3d.set_stage(ws.stage)

        has_outline = ws.outline_poly is not None
        # Build 3D: a matched frame castle, or a flat part — a temple (outline) or
        # a base-curve block (its lens) — via the flat-extrusion mesher (M7).
        flat_buildable = ws.is_temple or self._is_block_workspace(ws)
        self._act_build.setEnabled(ws.castle_ready or flat_buildable)
        # Anything that can be built can be exported — a temple and a base-curve
        # template included. This read `ws.castle_ready` until 2026-09-16.
        self._act_export.setEnabled(self._workspace_buildable(ws))
        self._act_export_all.setEnabled(bool(self._buildable_workspaces()))
        self._act_export_formed.setEnabled(bool(ws.castle_ready))   # M18
        # Cut simulation now runs on every component — a matched frame, a temple, or
        # a base-curve block (BUILDPLAN M7: machine sim on multiple components).
        self._act_simulate.setEnabled(ws.castle_ready or flat_buildable)
        self._act_gcode.setEnabled(has_outline)          # frame castle or temple profile
        self._act_block.setEnabled(ws.lens_od is not None)
        self._act_export_nc.setEnabled(bool(ws.last_programs))

        if ws.boxing is not None:
            b = ws.boxing
            self.params.update_boxing(b.a, b.b, b.dbl, b.ed)
        self._update_stock_canvas()
        # Re-apply the view the maker chose on a component to THIS component,
        # refreshing its content (session two of M20: `_component_view`, not the
        # bed's forced 2D). A tab visited in 3D whose model is not built yet is
        # built now, in the background, and shows the 3D page it will fill — a
        # fall-back to 2D was the "reset" the maker kept meeting. A Sim with no
        # cached result falls back to the model, never auto-runs.
        view = self._component_view
        lazy = None
        if view == 1 and not self._has_active_3d():
            idx = self._workspaces.index(ws)
            if (idx in self._buildable_workspaces() and idx not in self._lazy_built
                    and not (self._mesh_thread is not None and self._mesh_thread.isRunning())):
                lazy = idx
            else:
                view = 0
        elif view == 2 and self._active_sim_removal is None:
            view = 1 if self._has_active_3d() else 0
        self._switch_view(view, remember=False)
        if lazy is not None:
            self._lazy_built.add(lazy)
            timer = QTimer(self)
            timer.setSingleShot(True)
            timer.timeout.connect(lambda: self._lazy_build(lazy))
            timer.timeout.connect(timer.deleteLater)
            timer.start(0)

    def _activate_workspace(self, index: int) -> None:
        """Make component ``index`` active: persist the current one, swap the
        working set, and re-render the shared views/dock/actions (M7.3)."""
        # Activation pushes the component's stored params into the dock — a
        # programmatic restore, not a user edit; it must not mark the project
        # dirty even where a setter's change signal slips through.
        self._restoring += 1
        try:
            self._activate_workspace_body(index)
        finally:
            self._restoring -= 1

    def _activate_workspace_body(self, index: int) -> None:
        if not (0 <= index < len(self._workspaces)):
            return
        if self._active_ws != index:
            # Persist the outgoing component only when there really is one (a fresh
            # file leaves _active_ws at the -1 sentinel — nothing to sync)…
            if 0 <= self._active_ws < len(self._workspaces):
                self._sync_active_workspace()
            # …but always drop the transient cut-sim cache: it belonged to whatever
            # was shown before — a sibling component OR the previous file. Not doing
            # this on a new-file open left the old sim on screen (Sim view never
            # refreshed; an inspector click flashed the stale render).
            self._active_sim_removal = None
            self._active_sim_report = None
            self._drop_formed_caches()       # they belonged to the part we left (M18)
            # *Move on the part* belongs to the part left behind. It used to
            # untick itself at every move, so this was rarely met; now that
            # it stays on, its overlay would be drawn over the next part.
            self.params.put_sculpt_drag_away()
        self._active_ws = index
        ws = self._workspaces[index]
        # The tab bar first: `_switch_view` asks whether the Worktable tab is
        # current to decide between the bed's 2D and the component's view, and
        # a component activated from the bed (a reopen, a reload, a test) was
        # answered "the bed" and forced to 2D (session two of M20).
        if self.component_tabs.currentIndex() != index:
            self.component_tabs.blockSignals(True)
            self.component_tabs.setCurrentIndex(index)
            self.component_tabs.blockSignals(False)
        self._load_active_geometry(ws)
        self._apply_workspace_to_ui(ws)
        # The dock PAGE is chosen by _switch_view (called from _apply_workspace_to_ui)
        # so it follows the active view; here we only honor the sidebar toggle.
        self._right_dock.setVisible(self._act_sidebar.isChecked())
        self._refresh_readiness()

    # ------------------------------------------------------------------ DXF import

    def _on_open(self) -> None:
        if not self._confirm_discard():
            return
        path_str, _ = QFileDialog.getOpenFileName(
            self, "Open DXF file", "", "DXF files (*.dxf);;All files (*)",
        )
        if not path_str:
            return
        self._load_dxf(Path(path_str))

    def _on_open_model(self) -> None:
        if not self._confirm_discard():
            return
        path_str, _ = QFileDialog.getOpenFileName(
            self, "Open GuildDraw drawing", self._prefs.get("last_output_dir") or "",
            "GuildDraw drawing (*.gdraw);;GuildDraw SVG (*.svg);;All files (*)")
        if path_str:
            self._load_model(Path(path_str))
            self._build_on_open()

    def _load_model(self, path: Path, *, from_project: bool = False) -> None:
        """Import a GuildDraw ``.gdraw`` as a multi-component project (M7.3): one
        workspace tab per component (frame front + temples + base-curve templates).

        ``from_project`` rebuilds the workspaces from a ``.gmodel``'s embedded drawing
        (a temp file): the caller keeps the project path / window title / recents and
        overlays the saved per-component params, so we skip those here."""
        from guildmodel.core.io_import.gdraw import GdrawError
        self.status_lbl.setText(f"Loading {path.name}…")
        self.append_log(f"[model] {path.name}")
        try:
            workspaces, _active = build_workspaces_from_gdraw(path)
        except GdrawError as exc:
            self.append_log("[ERROR] Drawing import failed:\n" + str(exc))
            QMessageBox.critical(self, "Open Drawing failed", f"{path.name}:\n{exc}")
            return
        except Exception:
            self.append_log("[ERROR] Drawing import failed:\n" + traceback.format_exc())
            QMessageBox.critical(self, "Open Drawing failed", "See log for details.")
            return
        if not workspaces:
            QMessageBox.warning(self, "Empty model", "No parts found in this model.")
            return

        self._source_name = path.name
        # Retain the .gdraw bytes so a saved .gmodel is self-contained: reopening
        # rebuilds every component's geometry from this embedded drawing, then
        # overlays the saved per-component params (see _build_project_schema /
        # _open_project). The single-DXF source does not apply to a whole model.
        try:
            self._source_gdraw_bytes = path.read_bytes()
        except Exception:
            self._source_gdraw_bytes = None
        self._source_dxf_bytes = None
        if not from_project:
            self._project_path = None
        if from_project:
            self._clear_nest()             # the project's placements are restored after this
        else:
            self._clear_placements()       # a new drawing: no placements, no bed program (M20)
            self._temples_linked = True    # and its temples alike (2026-11-02)
        self._source_path = None if from_project else Path(path)
        self._watch_source(self._source_path)
        # Every part starts from the shop's own defaults (Preferences ▸ Parts):
        # its program zero, the temples' blank-end snap and stock side, blank
        # sizes, the block's hole pattern, tools. A reopened project overlays its
        # saved values right after this (_apply_components_to_workspaces), so
        # what a project saved is what it shows.
        part_defaults_mod.seed_workspaces(workspaces, self._prefs)
        if not from_project:
            self._seed_draft_defaults(workspaces)      # the draft view (2.3)
            # A new project's blanks are the ones the drawing was made against.
            from guildmodel.core.project.schema import ComponentKind
            from guildmodel.gui.component_workspace import seed_blank_from_guides
            for w in workspaces:
                seeded = seed_blank_from_guides(w)
                if seeded:
                    self.append_log(f"[stock] {w.label}: {seeded}, from the drawing's guides")
            # linked only when the guides left the temples alike: temples drawn
            # on different blanks, linked, gave one's blank to the other on the
            # first edit (2.3.2 sweep)
            temples = [w for w in workspaces if w.enabled and w.kind in (
                ComponentKind.TEMPLE_RIGHT, ComponentKind.TEMPLE_LEFT)]
            first = self._temple_shared_settings(temples[0]) if temples else None
            if any(self._temple_shared_settings(w) != first for w in temples[1:]):
                self._temples_linked = False
                self.append_log("[temple] The drawing's temples are drawn on different "
                                "blanks, so they open unlinked; link them from the dock "
                                "to make them alike.")
        self._part_defaults_offered = set()
        self._tool_feeds_offered = None
        self._inject_gdraw_engraving(workspaces)
        self._place_fronts(workspaces)
        self._design_token += 1            # any build in flight is for the design we are leaving
        self._workspaces = workspaces
        self._active_ws = -1
        self._populate_component_tabs()

        populated = [w.label for w in workspaces if w.enabled]
        self.append_log(
            f"[model] {len(workspaces)} parts, {len(populated)} populated: "
            + ", ".join(populated))
        for w in workspaces:
            self._log_outline_holes(w, prefix=f"{w.label}: ")
        self._dxf_loaded = True
        self._activate_workspace(0)
        if not from_project:
            self._update_title()
            self.status_lbl.setText(
                f"Loaded drawing: {path.name}  ({len(populated)} of {len(workspaces)} "
                f"parts) — Build 3D to model them all")
            self._add_recent(str(path))
        self._post_load_baseline()   # a just-loaded design is the clean baseline

    def _log_outline_holes(self, ws, prefix: str = "") -> None:
        """Report the decorative OUTLINE openings by name (Hole1…), plus any
        closed OUTLINE curve that fell outside the profile (an authoring
        mistake — it is ignored rather than cut). Separated rims and a lens no
        body holds are reported too."""
        from guildmodel.core.geometry.regions import body_parts
        from guildmodel.core.io_import.normalize import hole_label

        rims = len(body_parts(ws.outline_poly))
        if rims > 1 and not ws.is_temple:
            self.append_log(
                f"[rims]  {prefix}separated rims — {rims} bodies cut from one front "
                "blank; the pad splay and the bridge relief need a one-piece "
                "bridge and are left off.")
        elif ws.partition is not None and ws.partition.halves:
            self.append_log(
                f"[rims]  {prefix}one rim and one lens, a monocle; the pad splay and "
                "the bridge relief need a one-piece bridge and are left off.")
        if ws.lens_outside:
            self.append_log(
                f"[warn]  {prefix}{len(ws.lens_outside)} LENS curve(s) outside every "
                "OUTLINE body, or crossing its edge — never cut; draw the lens inside "
                "its rim.")
        if ws.extra_lenses:
            self.append_log(
                f"[warn]  {prefix}{ws.extra_lenses + 2} LENS curves; a front holds two, "
                "a monocle one. Delete the extra ones in GuildDraw; nothing is cut "
                "until then.")
        if ws.half_drawn:
            self.append_log(
                f"[warn]  {prefix}one lens in an outline drawn for two: the other eye "
                "would be cut solid. Draw the second lens, or bake the Ghost with "
                "Mirror in GuildDraw; a monocle's outline is one rim. Nothing is cut "
                "until then.")
        if ws.one_eye:
            self.append_log(
                f"[warn]  {prefix}both lenses on one eye: the other eye would be cut "
                "solid. Delete the extra lens in GuildDraw, then draw the other eye's "
                "or bake it with Mirror. Nothing is cut until then.")
        if ws.empty_rims:
            self.append_log(
                f"[warn]  {prefix}{ws.empty_rims} rim(s) drawn without a lens. Draw "
                "the lens, or bake the other rim's with Mirror, in GuildDraw. Nothing "
                "is cut until then.")
        if ws.unreadable:
            self.append_log(
                f"[warn]  {prefix}{ws.unreadable} curve(s) the file describes wrongly "
                "(a coordinate that is not a number, a circle of no radius) were "
                "skipped; open the drawing in GuildDraw and redraw them.")
        if ws.open_outline:
            self.append_log(
                f"[warn]  {prefix}{ws.open_outline} OUTLINE curve(s) drawn open — each "
                "is closed with a straight line from end to end. A contour drawn in "
                "pieces reads as pieces: select them in GuildDraw and Join them.")
        if ws.outline_holes:
            named = ", ".join(
                f"{hole_label(i)} {h.area:.1f} mm²"
                for i, h in enumerate(ws.outline_holes))
            self.append_log(
                f"[holes] {prefix}{len(ws.outline_holes)} opening(s) inside the "
                f"outline — {named} (cut, not grooved)")
        if ws.outline_stray:
            self.append_log(
                f"[warn]  {prefix}{len(ws.outline_stray)} closed OUTLINE curve(s) "
                "outside every body — ignored. The largest curve is the profile, and "
                "a curve that holds a lens is a separated rim.")

    def _inject_gdraw_engraving(self, workspaces) -> None:
        """Outline GuildDraw engraving *text objects* into ENGRAVING polylines.

        A ``.gdraw`` stores engraving as a text object (string + font), not curves, so
        the Qt-free core reader can't produce geometry for it — this fills that gap here
        (fonts need Qt). Temples only for now (the frame-front castle relief/CAM don't
        consume engraving): a temple is drawn posterior in GuildDraw, so its engraving
        lands on the interior — the same top face the hinge pocket and the temple relief
        already cut. The glyphs go into ``ws.engraving_text``, aligned with the
        outline/hinge; the canvas shows them beside the drawn ENGRAVING curves
        (``ws.display_layers``) and the builds take the two apart
        (``ws.engraving_split``): text is engraved as stroke centerlines, a drawn
        closed curve — a logo — as a filled shape, a drawn open curve as a stroke.
        Until 2026-10-05 the glyphs were merged into the layer, and a drawn logo
        went through the text centerline and came out a forked stick figure."""
        from guildmodel.core.project.schema import ComponentKind
        from guildmodel.gui.text_outline import engraving_polylines_from_texts

        temple_kinds = (ComponentKind.TEMPLE_RIGHT, ComponentKind.TEMPLE_LEFT)
        for ws in workspaces:
            texts = getattr(ws, "texts", None)
            if not texts or ws.kind not in temple_kinds:
                continue
            try:
                polys = engraving_polylines_from_texts(
                    texts, posterior=getattr(ws, "posterior", True))
            except Exception:
                self.append_log(
                    f"[engraving] {ws.label}: could not outline engraving text — skipped.")
                continue
            if not polys:
                continue
            # derive_workspace already reflected the temple's other layers across the
            # Y axis (temples are drawn posterior); flip the engraving to match so the
            # glyphs land on the part and read correctly on the interior face.
            polys = [[(-x, y) for x, y in poly] for poly in polys]
            ws.engraving_text = list(polys)
            drawn = (f"; {len(ws.engraving_curves)} drawn curve(s) on ENGRAVING "
                     f"cut as drawn (closed shapes filled)" if ws.engraving_curves else "")
            self.append_log(
                f"[engraving] {ws.label}: outlined {len(polys)} glyph contour(s) "
                f"from {len(texts)} text object(s){drawn}.")

    def _apply_components_to_workspaces(self, components, new_switch=()) -> None:
        """Overlay saved per-component params (from a reopened .gmodel) onto the
        freshly-rebuilt workspaces, matched by kind (M7.1). The components whose
        ids are in `new_switch` keep the switch the drawing gave them: a part
        a reloaded drawing draws for the first time."""
        from collections import Counter

        from guildmodel.core.project.schema import component_param_field
        ws_attr = {"castle": "castle_params", "temple": "temple_params",
                   "base_curve_block": "block_params"}
        components = list(components or [])
        # By id where the file has this workspace's (`component_ids`); a file
        # from before 2026-10-16 keyed by source workspace, the front and both
        # blocks all as "front", so it is matched by kind, the n-th of a kind
        # to the n-th, which also keeps four Base Curve R apart.
        by_id = {c.id: c for c in components}
        if len(by_id) < len(components):
            by_id = {}
        of_kind: dict = {}
        for c in components:
            of_kind.setdefault(c.kind, []).append(c)
        nth: Counter = Counter()
        for ws, cid in zip(self._workspaces, component_ids(self._workspaces)):
            same = of_kind.get(ws.kind, [])
            comp = by_id.get(cid)
            if comp is None or comp.kind != ws.kind:
                comp = same[nth[ws.kind]] if nth[ws.kind] < len(same) else None
            nth[ws.kind] += 1
            if comp is None:
                continue
            if cid not in new_switch:
                ws.enabled = comp.enabled
            ws.on_bed = comp.on_bed                      # on the worktable (M19)
            ws.program_zero = comp.program_zero          # restore per-component datum (M11)
            ws.cam_overrides = comp.cam_overrides        # restore per-component CAM (M16)
            ws.forming = self._merge_saved_forming(ws.forming, comp.forming)   # M18
            field = component_param_field(ws.kind)
            setattr(ws, ws_attr[field], getattr(comp, field))
            ws.sculpt_sources.update(getattr(self, "_pending_sculpt_sources", {}))   # M22
            self._seed_workspace_artifacts(ws, comp)
        self._pending_artifacts = None
        self._pending_component_artifacts = {}
        self._pending_components = []
        self._resolve_temples_link(getattr(self, "_pending_temples_linked", None))
        self._pending_temples_linked = None
        pending_draft = getattr(self, "_pending_draft", None)
        if pending_draft is not None:
            self._draft = pending_draft
            self._pending_draft = None
        self._place_fronts(self._workspaces, saved=True)   # the saved placement (2026-10-14)
        # The saved seats follow the drawing (§8a), paired once the front is
        # where it was saved: their centroids are in that frame, and paired
        # before the move, two seats near each other could swap settings.
        for ws in self._workspaces:
            seed_inlay_features(ws)
        self._populate_component_tabs()             # the tabs follow the saved switches
        self._refresh_bed_parts_list()              # the rows were built before the restore (M19)
        self._refresh_nest_render()                 # the saved placements (M20)
        if 0 <= self._active_ws < len(self._workspaces):
            self._activate_workspace(self._active_ws)   # push restored params into the dock

    def _seed_workspace_artifacts(self, ws, comp) -> None:
        """Give a workspace rebuilt from a reopened project the program set
        the file holds for it.

        A v1.8.0 file carries one set per component (`components/<id>/`); an
        older file carries one set at the top level, for the component it
        flags with `has_program` — or, in a legacy single-component project
        that flags none, for its only component.
        """
        from guildmodel.core.project.gmodel import component_key
        cid = comp.id if comp is not None else (ws.source_workspace or ws.kind.value)
        sharing = [c for c in (getattr(self, "_pending_components", None) or [])
                   if c.id == cid]
        if len(sharing) > 1:
            # A file from before 2026-10-16 kept the front's and the blocks'
            # programs in one slot, the last writer's. It is this part's only
            # when this part is the one of them that had a program.
            owners = [c for c in sharing if c.has_program]
            if len(owners) != 1 or owners[0] is not comp:
                if comp is not None and comp.has_program:
                    self.append_log(
                        f"[project] {ws.label}: this older project kept its program "
                        "in a slot another part shared; generate it again.")
                return
        art = self._pending_component_artifacts.get(component_key(cid))
        if art is None and self._pending_artifacts is not None:
            flagged = self._pending_flagged
            if (flagged and flagged[0] == cid) or (not flagged and ws is self._workspaces[0]):
                art = self._pending_artifacts
        if not art or not art.get("programs"):
            return
        ws.last_programs = dict(art["programs"])
        ws.last_setup = art.get("setup")
        ws.last_machine = art.get("machine")
        ws.last_report = art.get("report")
        # A program saved after the design moved on comes back stale.
        ws.program_fresh = not (comp is not None and comp.program_stale)
        ws.program_stored = ws.program_fresh

    def _load_dxf(self, path: Path, *, from_project: bool = False) -> None:
        if self._import_thread is not None and self._import_thread.isRunning():
            return                            # an import is already in flight
        self._design_token += 1               # any build in flight is for the design we are leaving
        self.status_lbl.setText(f"Loading {path.name}…")
        self.append_log(f"[import] {path.name}")

        # Retain the source DXF bytes so a .gmodel is self-contained (M5.1).
        try:
            self._source_dxf_bytes = Path(path).read_bytes()
            self._source_name = path.name
        except Exception:
            self._source_dxf_bytes = None
        self._source_gdraw_bytes = None        # a DXF is a single frame front, not a model
        if not from_project:
            # A fresh DXF starts a new (unsaved) project; drop stale artifacts.
            self._project_path = None
            self._last_programs = {}
            self._last_setup = self._last_machine = self._last_report = None
            # Readiness restarts at red once the import lands (no model/program).
            self._mesh_built = False
            self._program_stored = self._program_fresh = False
            # No program for the fresh design yet — disable loose export.
            self._act_export_nc.setEnabled(False)

        # Remembered for _on_import_finished: a .gmodel re-import of the embedded
        # DXF (a temp file) must not land in the recent-files menu.
        self._import_from_project = from_project
        self._source_path = None if from_project else Path(path)
        self._watch_source(self._source_path)
        self._import_worker = ImportWorker(path)
        self._import_thread = QThread()
        self._import_worker.moveToThread(self._import_thread)
        self._import_thread.started.connect(self._import_worker.run)
        self._import_worker.finished.connect(self._on_import_finished)
        self._import_worker.error.connect(self._on_import_error)
        self._import_worker.finished.connect(self._import_thread.quit)
        self._import_worker.error.connect(self._import_thread.quit)
        self._import_thread.start()

    def _on_import_finished(
        self, layers: dict, boxing, raw_summary: dict, unrecognized: list,
        curves: dict | None = None,
    ) -> None:
        from guildmodel.core.project.schema import ComponentKind, component_label

        fname = self._import_worker.path.name if self._import_worker else "?"

        # raw DXF layer report
        self.append_log(
            "[dxf]  Layers: "
            + ", ".join(
                f"{lyr}({','.join(t for t in types)})"
                for lyr, types in raw_summary.items()
            )
        )
        if unrecognized:
            self.append_log(
                "[warn] Unrecognized layers (ignored): "
                + ", ".join(repr(l) for l in unrecognized)
                + "  (expected: " + " ".join(sorted(SUPPORTED_LAYERS)) + ")"
            )

        # A plain DXF is a one-component project: a frame front, or a temple when
        # it is an outline with no lenses (M6.3). The derived geometry + actions
        # are applied by _activate_workspace below (M7.3).
        ws = ComponentWorkspace(kind=ComponentKind.FRAME_FRONT, label="", layers=layers,
                                curves=curves or {})
        derive_workspace(ws, boxing=boxing)
        if ws.is_temple:
            ws.kind = ComponentKind.TEMPLE_RIGHT
        ws.label = component_label(ws.kind)
        if not self._import_from_project:
            # A fresh DXF starts from the shop defaults too (Preferences ▸ Parts).
            # A reopened project restored its own zero and params into the panel
            # before this import, and None here leaves the panel as it is.
            self._part_defaults_offered = set()
            self._tool_feeds_offered = None
            ws.program_zero = part_defaults_mod.default_program_zero(self._prefs, ws.kind)
            ws.on_bed = part_defaults_mod.default_on_bed(self._prefs, ws.kind)
            if ws.is_temple:
                ws.temple_params = part_defaults_mod.default_params(self._prefs, ws.kind)
            else:
                # The Model tab keeps its state across DXFs in a session; only the
                # stock — a shop constant — is re-seeded, and only when a default
                # for it is set, so a maker who set none sees no change.
                stock = part_defaults_mod.param_overrides(self._prefs, "frame_front")
                if stock:
                    ws.castle_params = part_defaults_mod.with_overrides(
                        self.params.castle_params(), "frame_front", stock)
        saved = list(getattr(self, "_pending_components", None) or []) \
            if self._import_from_project else []
        if self._import_from_project and not saved:
            self._seed_workspace_artifacts(ws, None)      # a file from before components
            self._pending_artifacts = None
            self._pending_component_artifacts = {}
        self._place_fronts([ws])
        if self._import_from_project:
            self._clear_nest()
        else:
            self._clear_placements()       # a new drawing: no placements, no bed program (M20)
        self._workspaces = [ws]
        self._active_ws = -1
        self._populate_component_tabs()
        if saved:
            # The saved component's own settings, as a drawing's reopen applies
            # them: its program zero, CAM overrides, forming, params and the
            # sculpts' meshes. A DXF project restored only the project-level
            # castle and CAM, and lost the rest (the 2.0 bug hunt).
            self._apply_components_to_workspaces(saved)
        if self._reload_components is not None:         # Reload Drawing on a DXF (M20)
            comps, self._reload_components = self._reload_components, None
            self._apply_components_to_workspaces(comps)

        if ws.is_temple:
            text, graphics = ws.engraving_split()
            drawn = f" ({len(graphics)} drawn as graphics)" if graphics else ""
            self.append_log(
                f"[temple] Temple: outline + "
                f"{len(text) + len(graphics)} engraving curve(s){drawn} — "
                f"engrave + profile program on Generate G-code."
            )
        self._log_outline_holes(ws)
        if ws.partition is not None:
            if ws.partition.matched:
                layout = ("standard castle layout, a standard half per rim"
                          if ws.partition.halves else "standard castle layout")
            elif ws.partition.classified:
                layout = "non-standard layout — builds; override zone heights as needed"
            else:
                layout = "generic zones — castle relief needs lenses + section cuts"
            self.append_log(
                f"[castle] {len(ws.partition.zones)} zones from "
                f"{len(layers.get('SCULPT', []))} SCULPT cuts ({layout})"
            )

        if boxing is not None:
            self.append_log(
                f"[boxing] A={boxing.a:.1f}  B={boxing.b:.1f}"
                f"  DBL={boxing.dbl:.1f}  ED={boxing.ed:.1f} mm"
            )
        else:
            self.append_log(
                f"[boxing] Skipped — {len(layers.get('LENS', []))} LENS curve(s) found, need ≥2."
            )

        curve_counts = {k: len(v) for k, v in layers.items() if v}
        if curve_counts:
            self.append_log(
                "[curves] " + "  ".join(f"{k}:{n}" for k, n in curve_counts.items())
            )

        self._dxf_loaded = True
        self._activate_workspace(0)
        self.status_lbl.setText(f"Loaded: {fname}")
        if self._import_worker is not None and not self._import_from_project:
            self._add_recent(str(self._import_worker.path))
            self._update_title()
        self._post_load_baseline()   # a just-loaded design is the clean baseline

    def _on_import_error(self, tb: str) -> None:
        self.append_log("[ERROR] Import failed:\n" + tb)
        self.status_lbl.setText("Import failed — see log")
        QMessageBox.critical(self, "Import error", "DXF import failed.\n\nSee log for details.")

    # ------------------------------------------------------------------ progress dialog

    def _open_progress(self, title: str, owner: str) -> QProgressDialog:
        """Open the progress dialog for ``owner``'s job; `_close_progress`
        closes it only for the same owner."""
        if self._progress_dialog is not None:
            self._close_progress(self._progress_owner)     # never two on screen
        dlg = QProgressDialog(title, "Cancel", 0, 100, self)
        dlg.setWindowTitle(title)
        dlg.setWindowModality(Qt.WindowModality.WindowModal)
        dlg.setAutoClose(False)
        dlg.setAutoReset(False)
        dlg.setMinimumDuration(0)
        dlg.setValue(0)
        self._progress_dialog = dlg
        self._progress_owner = owner
        return dlg

    def _on_stage(self, label: str, pct: int) -> None:
        if self._progress_dialog is not None:
            self._progress_dialog.setLabelText(label)
            self._progress_dialog.setValue(pct)

    def _run_job(self, title: str, owner: str, fn, *, inline: bool = False):
        """Run `fn(progress)` on a worker thread under the progress dialog and
        hand back what it made: the caller reads on as if it had called `fn`,
        the window keeps painting meanwhile, and Cancel stops the job at its
        next stage.

        Returns `(result, None)`; `(None, exc)` when `fn` raised; `(None,
        None)` when the maker canceled. The dialog is window-modal, so the
        maker starts nothing else from the window while the job runs; what
        was already on its way (a build landing) is handled as it comes.
        `inline` runs `fn` here and now instead, for a job known to be quick
        (no dialog flashed for a twentieth of a second).
        """
        if inline:
            try:
                return fn(lambda label, frac: None), None
            except _Canceled:
                return None, None
            except Exception as exc:                         # noqa: BLE001
                return None, exc
        if self._job_thread is not None:                     # one at a time
            return None, None
        from PySide6.QtCore import QEventLoop
        out: dict = {}
        worker = _JobWorker(fn)
        thread = QThread()
        worker.moveToThread(thread)
        thread.started.connect(worker.run)
        loop = QEventLoop()
        worker.stage.connect(self._on_stage)
        # (plain callables: run on the worker's thread, which only fills a dict)
        worker.finished.connect(lambda result: out.__setitem__("result", result))
        worker.error.connect(lambda exc: out.__setitem__("error", exc))
        for sig in (worker.finished, worker.error, worker.canceled):
            sig.connect(thread.quit)
        thread.finished.connect(loop.quit)
        dlg = self._open_progress(title, owner)
        dlg.canceled.connect(worker.cancel, Qt.ConnectionType.DirectConnection)
        self._job_thread, self._job_worker = thread, worker
        try:
            thread.start()
            loop.exec()
            thread.wait()
        finally:
            self._close_progress(owner)
            self._job_thread = self._job_worker = None
        return out.get("result"), out.get("error")

    def _close_progress(self, owner: str) -> None:
        """Close the progress dialog if ``owner``'s job opened it.

        Every job shared one dialog, and any job's end closed it: a quiet
        build that finished under Generate's let the window take input while
        the program was still being made (the 2.0 bug hunt).
        """
        if self._progress_dialog is not None and self._progress_owner == owner:
            self._progress_dialog.reset()
            self._progress_dialog.deleteLater()
            self._progress_dialog = None
            self._progress_owner = None

    def _stamp_job(self, worker) -> None:
        """Record what a G-code or simulation job is for: this design, this
        component, and this state of its settings (see `_build_is_current`,
        which asks the same of a mesh)."""
        worker._design_token = self._design_token
        worker._design_ws = self._active_ws
        worker._program_gen = getattr(self, "_program_gen", 0)

    def _job_is_on_screen(self, worker) -> bool:
        """Whether a landed job belongs to the design and component on screen."""
        token = getattr(worker, "_design_token", None)
        if token is None:
            return True                       # a worker a test built by hand
        return token == self._design_token and worker._design_ws == self._active_ws

    def _job_is_fresh(self, worker) -> bool:
        """Nothing invalidated the program while the job was making it."""
        gen = getattr(worker, "_program_gen", None)
        return gen is None or gen == getattr(self, "_program_gen", 0)

    def _file_offscreen_program(self, worker) -> None:
        """A program that landed after the maker left its design or its tab.
        One for a design since closed is dropped; one for another component
        of this design is filed on that component, unshown, as a mesh is."""
        if worker is None or not getattr(worker, "programs", None):
            return
        idx = worker._design_ws
        if worker._design_token != self._design_token or not (
                0 <= idx < len(self._workspaces)):
            self.append_log("[gcode] Dropped a program for a design that is no longer open.")
            return
        ws = self._workspaces[idx]
        ws.last_programs = worker.programs
        ws.last_setup = worker.setup_dict
        ws.last_machine = worker.machine_dump
        ws.last_report = None
        ws.program_fresh = self._job_is_fresh(worker)
        ws.program_stored = False
        ws.diag = {
            "reach": list(getattr(worker, "reach_warnings", [])),
            "clearance": list(getattr(worker, "clearance_violations", [])),
            "lint": list(getattr(worker, "machine_warnings", [])),
            "zprofile": list(getattr(worker, "z_profiles", [])),
            "cut_report": None,
        }
        self._mark_dirty()
        self.append_log(f"[gcode] {ws.label}: the program is kept on its own tab.")

    # ------------------------------------------------------------------ 3D build

    def _castle_ready(self) -> bool:
        # A lens outside every body is never cut: Build and Export refused it
        # through `ws.castle_ready`, and Generate and Simulate asked only
        # whether the zones were named (the 2.0 bug hunt).
        ws = self._active_workspace()
        if ws is not None and getattr(ws, "lens_outside", None):
            return False
        return self._partition is not None and self._partition.classified

    def _flat_build_mode(self) -> str | None:
        """Which flat-part 3D to build for the active component, or None for a
        castle frame front (BUILDPLAN M7 per-component 3D)."""
        if self._is_temple and self._outline_poly is not None:
            return "temple"
        ws = self._active_workspace()
        if ws is not None and self._is_block_workspace(ws):
            return "block"
        return None

    @staticmethod
    def _is_block_workspace(ws) -> bool:
        """A lone lens and nothing else — a base-curve template.

        Not "whatever is left over after castle and temple". That fallthrough
        built a half-drawn **frame front** as a base-curve block: the drawing
        had five SCULPT cuts and one LENS but no OUTLINE, so it was not
        castle-ready, `is_temple` wants an outline and does not match either,
        and the last branch took it. The frame-front tab rendered a base-curve
        template, and once Export STL followed buildability it would have
        written one out under that name.

        Tested on the geometry rather than `ws.kind` because a DXF import is a
        single workspace that is always tagged FRAME_FRONT (`_load_dxf`), so the
        kind cannot tell a temple drawing from a frame one. A real base-curve
        component carries only its LENS — `build_project_from_gdraw` gives it an
        otherwise empty layer set — so "no outline and no sculpt" is exactly the
        shape of one, and a half-drawn front is excluded by its SCULPT.
        """
        return bool(ws.lens_od is not None
                    and ws.outline_poly is None
                    and not ws.layers.get("SCULPT"))

    @staticmethod
    def _workspace_buildable(ws) -> bool:
        """Can this component's 3D be built — a matched frame, a temple, or a
        base-curve block?

        One definition because three call sites want it: Build 3D's target list,
        the per-component action enables, and Export STL. Export used to ask
        `castle_ready` instead, which is how a base-curve template ended up with
        a working preview and no way out to a file.
        """
        return bool(ws.castle_ready or ws.is_temple
                    or MainWindow._is_block_workspace(ws))

    def _buildable_workspaces(self) -> list[int]:
        """Indices of every enabled component whose 3D can be built — a matched
        frame, a temple, or a base-curve block (BUILDPLAN M7 UX: Build 3D builds
        *all* loaded components, not just the active one)."""
        return [i for i, ws in enumerate(self._workspaces)
                if ws.enabled and self._workspace_buildable(ws)]

    def _on_build_3d(self) -> None:
        self._commit_typed_value()
        targets = self._buildable_workspaces()
        if not targets:
            self.append_log(
                "[3D] Nothing to build yet — a frame needs its SCULPT zone layout "
                "(5 section cuts per side); a drawing also builds its temples and "
                "base-curve blocks. Draw the zones in GuildDraw and re-export."
            )
            return
        self._build_all(targets)

    # ---- build every component (ONE worker, ONE thread) --------------------

    def _build_spec(self, i: int) -> dict:
        """A plain build description for component *i* (geometry + params), so the
        single MultiMeshWorker can build any component off-thread without touching
        the active working set."""
        ws = self._workspaces[i]
        kind = ws.kind.value
        if ws.castle_ready:
            return {"index": i, "mode": "castle", "kind": kind, "label": ws.label,
                    "partition": ws.partition,
                    "castle": ws.castle_params or self.params.castle_params(),
                    "hinge": list(ws.hinge_polys), "stage": ws.stage,
                    "inlay": list(ws.inlay_polys),
                    "sculpt_sources": dict(ws.sculpt_sources),
                    "cam_overrides": ws.cam_overrides}
        if ws.is_temple:
            text, graphics = ws.engraving_split()
            return {"index": i, "mode": "temple", "kind": kind, "label": ws.label,
                    "outline": ws.outline_poly,
                    "temple": ws.temple_params or self.params.temple_params(),
                    "hinge": list(ws.hinge_polys),
                    "inlay": list(ws.inlay_polys),
                    "engraving": text, "graphics": graphics,
                    "sculpt_sources": dict(ws.sculpt_sources),
                    "cam_overrides": ws.cam_overrides}
        if not self._is_block_workspace(ws):
            # Every caller draws its targets from `_buildable_workspaces`, so
            # reaching here means that gate and this dispatch have drifted apart.
            # Say so rather than returning a base-curve block for whatever the
            # component actually was — that silent fallthrough is what rendered
            # a half-drawn frame front as a template.
            raise ValueError(
                f"{ws.label or kind} cannot be built: it is not a matched frame, "
                "a temple, or a lone lens")
        return {"index": i, "mode": "block", "kind": kind, "label": ws.label,
                "lens": ws.lens_od,
                "block": ws.block_params or self.params.block_params(),
                "cam_overrides": ws.cam_overrides}

    def _model_kernel(self) -> str:
        """Which kernel builds the frame front — one of `mesh_build.KERNELS`.

        Read here rather than at each call site so the two build paths cannot
        end up disagreeing, which is the shape of the 2026-08-07 finding this
        module has already been bitten by once.
        """
        from guildmodel.core.kernels import resolve_kernel
        from guildmodel.gui import prefs as prefs_mod

        return resolve_kernel(str(self._prefs.get(
            "model_kernel", prefs_mod.DEFAULTS["model_kernel"])))

    def _lazy_build(self, index: int) -> None:
        """Build the component a tab switch landed on in 3D (M20 session two):
        quietly, no progress dialog for a build of a fraction of a second."""
        if (self._active_ws != index or self._has_active_3d()
                or not (0 <= index < len(self._workspaces))):
            return
        self._build_all([index], quiet=True)

    def _build_all(self, targets: list[int], *, quiet: bool = False) -> None:
        """Build every target component's mesh in a single background thread."""
        if self._mesh_thread is not None and self._mesh_thread.isRunning():
            return                            # a build is already in flight
        self._sync_active_workspace()        # capture the active component's dock edits
        specs = [self._build_spec(i) for i in targets]
        n = len(specs)
        self._act_build.setEnabled(False)
        self._push_view_for_build(self._active_ws in targets)
        self.append_log(f"[3D] Building {n} part model{'s' if n != 1 else ''}…")

        for spec in specs:
            note = sculpts_left_off(spec.get("castle"), self._model_kernel())
            if note:
                self.append_log(f"[3D] {note}")
        self._mesh_worker = MultiMeshWorker(
            specs, self._prefs["preview_resolution_mm"],
            kernel=self._model_kernel())
        self._mesh_thread = QThread()
        self._mesh_worker.moveToThread(self._mesh_thread)
        self._mesh_thread.started.connect(self._mesh_worker.run)
        self._mesh_worker.built.connect(self._on_multi_mesh_built)
        self._mesh_worker.finished.connect(self._on_multi_mesh_finished)
        self._mesh_worker.error.connect(self._on_multi_mesh_error)
        self._mesh_worker.canceled.connect(self._on_multi_mesh_canceled)
        self._mesh_worker.finished.connect(self._mesh_thread.quit)
        self._mesh_worker.error.connect(self._mesh_thread.quit)
        self._mesh_worker.canceled.connect(self._mesh_thread.quit)
        self._stamp_build(self._mesh_worker, self._mesh_thread)
        self._mesh_worker._design_parts = frozenset(targets)
        from guildmodel.gui.mesh_build import spec_digest
        self._mesh_worker._spec_digests = {
            spec["index"]: spec_digest(spec, resolution=self._mesh_worker.resolution,
                                       kernel=self._mesh_worker.kernel)
            for spec in specs}
        if not quiet:
            self._mesh_worker.stage.connect(self._on_stage)
            dlg = self._open_progress("Building 3D models", "mesh")
            dlg.canceled.connect(self._mesh_worker.cancel, Qt.ConnectionType.DirectConnection)
        self._mesh_thread.start()

    def _on_multi_mesh_built(self, i: int, mesh, edges, core_guide) -> None:
        """One component's mesh is ready — cache it into that component (M7 UX)."""
        if not self._multi_build_is_current():
            return                            # the workspaces are another design's now
        ws = self._workspaces[i]
        digest = getattr(self._mesh_worker, "_spec_digests", {}).get(i)
        if digest is not None:
            mesh.metadata["built_from"] = digest
        if ws.castle_ready:
            key = ws.stage
            ws.stage_cache[key] = mesh            # shared with self._stage_cache iff active
        else:
            key = "flat"
            ws.stage_cache[key] = mesh
            ws.core_guide = core_guide
            if i == self._active_ws:
                self._active_core_guide = core_guide
        # Edges belong to the component, not the window — see `edge_cache` on
        # ComponentWorkspace. Keeping them in a window-level dict was survivable
        # only while exactly one component could produce them. Shared with
        # self._edge_cache iff active, exactly like stage_cache above.
        ws.edge_cache[key] = edges
        ws.mesh_built = True
        self.append_log(
            f"[3D]   {ws.label}: {len(mesh.vertices):,} verts"
            + (f", {len(edges):,} edges" if edges else ""))

    def _multi_build_is_current(self) -> bool:
        """Build All files results by workspace index, so a design opened
        while it ran would receive the previous design's meshes."""
        token = getattr(getattr(self, "_mesh_worker", None), "_design_token", None)
        return token is None or token == getattr(self, "_design_token", 0)

    def _on_multi_mesh_finished(self) -> None:
        self._close_progress("mesh")
        self._act_build.setEnabled(True)
        if not self._multi_build_is_current():
            self.append_log("[3D] Dropped a build for a design that is no longer open.")
            return
        self._mesh_built = True
        self._show_active_3d()                    # show whichever component is active
        self._refresh_readiness()
        verdict = self._mesh_verdict
        if verdict is not None and not verdict.ok:
            self.status_lbl.setText("⚠ 3D model has problems")
        self.append_log("[3D] All part models built.")

    def _on_multi_mesh_error(self, tb: str) -> None:
        self._close_progress("mesh")
        self._report_failure("3D build", "3D", tb)
        self._act_build.setEnabled(True)

    def _on_multi_mesh_canceled(self) -> None:
        self._close_progress("mesh")
        self._act_build.setEnabled(True)
        self._show_active_3d()
        self.append_log("[3D] Build canceled.")

    def _on_castle_sliding(self) -> None:
        """A Model-tab handle is moving: show the shape, and nothing else.

        Everything `_on_castle_params_changed` does besides the rebuild belongs
        to a *settled* value. Invalidating a stored program on every pixel would
        strobe the readiness light from green to yellow while the maker is still
        deciding what the number should be, and a log line per frame would bury
        the log. The commit that follows the drag does all of it once.

        No debounce, deliberately — see `_rebuild_timer`. Measured on the demo,
        one full rebuild is 224 ms bare and 753 ms with every feature on, so a
        drag redraws between one and five times a second. That is the kernel's
        rate, not a chosen one: the next lever is `build_castle_model`, where
        `build_base` alone is 284 ms of a bare castle's 296 and does not change
        when a *feature* parameter moves.
        """
        self._live_preview = True
        self._stage_cache.clear()
        self._edge_cache.clear()
        self._drop_formed_caches()
        if self.stack.currentIndex() == 1 and self._castle_ready():
            self._start_mesh_build(show_progress=False)

    def _on_castle_params_changed(self) -> None:
        # Parameters changed: every cached stage is stale, and so is any stored
        # program (the relief it rode just changed) — drop green back to yellow.
        # This is also where a drag ends: the handle's settled value arrives
        # here, so the log goes back to recording builds.
        self._live_preview = False
        self._stage_cache.clear()
        self._edge_cache.clear()
        self._drop_formed_caches()
        self._invalidate_program()
        if self.stack.currentIndex() == 1 and self._castle_ready():
            self._rebuild_timer.start()

    # ------------------------------------------------------------------ sculpts (M22)

    _MESH_KINDS = ("frame_front", "temple_right", "temple_left")

    def _sculpt_ws(self):
        """The active workspace when it can carry meshes (a front; a temple
        since 2026-11-02): it owns their bytes."""
        i = self._active_ws
        if 0 <= i < len(self._workspaces):
            ws = self._workspaces[i]
            if ws.kind.value in self._MESH_KINDS:
                return ws
        return None

    def _sculpt_ready(self, ws) -> bool:
        """Whether `ws` has a part to seat a mesh on."""
        from guildmodel.core.project.schema import ComponentKind
        if ws.kind == ComponentKind.FRAME_FRONT:
            return self._castle_ready()
        return ws.is_temple and ws.outline_poly is not None

    @staticmethod
    def _ws_sculpts(ws) -> list:
        """The mesh records a workspace carries, whichever params hold them."""
        params = (getattr(ws, "castle_params", None)
                  if ws.kind.value == "frame_front" else getattr(ws, "temple_params", None))
        return list(getattr(params, "sculpts", None) or [])

    def _sculpt_sources(self) -> dict:
        """The active front's sculpt sources by sha256, bytes as they came in;
        a build gets a copy so loading never replaces the bytes a save needs."""
        ws = self._sculpt_ws()
        return dict(ws.sculpt_sources) if ws is not None else {}

    def _sculpt_feature_bytes(self) -> dict:
        """``features/<id>.stl`` for the project file: every castle's sculpts
        with the bytes their workspace holds."""
        out: dict = {}
        for ws in self._workspaces:
            for f in self._ws_sculpts(ws):
                data = (ws.sculpt_sources or {}).get(f.source_sha256)
                if isinstance(data, (bytes, bytearray)):
                    out[f.id] = bytes(data)
        return out

    def _sculpt_source(self, feature, like=None):
        """The loaded `SculptSource` for a record, with its flat back found
        once and kept on it; None when the bytes are not in hand. A record
        with a tolerance has the whole reading simplified to it, made from
        the reading in hand and never from the file again; `like` is the
        copy it replaces, whose seat the new one takes."""
        from guildmodel.core.model.kernel import ManifoldError
        from guildmodel.core.model.sculpt import (_same_back, flat_back, loaded_sculpt,
                                                  remember_sculpt)
        cache = getattr(self, "_sculpt_cache", None)
        if cache is None:
            cache = self._sculpt_cache = {}
        tol = round(float(feature.simplify_tol), 9)
        key = (feature.source_sha256, tol)
        src = cache.get(key)
        if src is None:
            whole = cache.get((feature.source_sha256, 0.0)) if tol > 0 else None
            data = self._sculpt_sources().get(feature.source_sha256)
            if whole is None and not isinstance(data, (bytes, bytearray)):
                return None
            try:
                if whole is not None:
                    # the window's own reading: the store may have let it go
                    src = whole.simplified(tol)
                    remember_sculpt(src)                     # the builds take this one
                else:
                    # the one a build read, when a build got there first (a
                    # reopened project): reading a large file twice is minutes
                    src = loaded_sculpt(data, feature.source_name,
                                        simplify_tol=feature.simplify_tol,
                                        sha256=feature.source_sha256)
                if src.back is None:
                    seat = getattr(like, "back", None)
                    if seat is not None:
                        src.back = _same_back(src.mesh, seat)
                    if src.back is None:
                        src.back = flat_back(src.mesh)[0]
            except (ManifoldError, ValueError):
                return None                   # bytes that no longer load, or no back
            cache[key] = src
        return src

    def _sculpt_host_mesh(self):
        """The frame's surface without its sculpts, for a snap, a drag or a
        drop: the built model's `metadata["sculpt_host"]` when it has
        sculpts, else the model itself; the last one seen is kept through a
        rebuild (only the sculpts change on a drag). None before the first
        build."""
        mesh = self._stage_cache.get(self._active_mesh_key())
        if mesh is not None:
            host = getattr(mesh, "metadata", {}).get("sculpt_host") or mesh
            self._sculpt_host_last = host
            return host
        # this part's, kept through its rebuild; a change of part drops it
        # (`_show_active_3d`), so an unbuilt part is never read off the last
        return getattr(self, "_sculpt_host_last", None)

    def _sculpt_target(self, feature, point_xy=None):
        """Where the sculpt's back goes, read off the host for the mount's
        face: the model under the point when one is built, else a flat
        target on the tallest terrace of the castle parameters."""
        import numpy as np
        from guildmodel.core.model.sculpt import SnapTarget, snap_target
        mount = feature.mount
        face = mount.face if mount.face in ("posterior", "anterior", "rim") else "posterior"
        p = point_xy if point_xy is not None else (mount.point[:2] if mount.point else None)
        host = self._sculpt_host_mesh()
        if host is not None:
            return snap_target(host, face, p, outline=self._outline_poly)
        if self._active_is_flat():
            top = float(self.params.temple_params().blank_thickness_mm)
        else:
            castle = self.params.castle_params()
            z = castle.zones
            top = max(z.endpiece_mm, z.bridge_mm, z.nosepad_mm, z.eyewire_superior_mm,
                      z.eyewire_inferior_mm)
        if p is None:
            from guildmodel.core.geometry.regions import point_on_body
            body = (self._partition.body if self._partition is not None
                    else self._outline_poly)
            c = body.centroid if body is not None else None
            p = (c.x, c.y) if c is not None else (0.0, 0.0)
            if self._partition is not None and self._partition.separated:
                p = point_on_body(body, *p)      # a rim, not the gap between them
        if face == "anterior":
            return SnapTarget("anterior", np.array([p[0], p[1], 0.0]), np.array([0.0, 0.0, -1.0]))
        return SnapTarget("posterior", np.array([p[0], p[1], float(top)]), np.array([0.0, 0.0, 1.0]))

    #: A sculpt wider than this at import is scaled to it; *Size* changes it.
    SCULPT_DEFAULT_SIZE_MM = 15.0

    @staticmethod
    def _face_of_normal(normal) -> str:
        """Which face of the frame a surface normal belongs to: the back, the
        front, or the rim between them. What a drag and a drop record, so
        the CAM posts a sculpt in the right program and the list names the
        face."""
        import numpy as np
        n = np.asarray(normal, dtype=float)
        if n[2] > 0.5:
            return "posterior"
        if n[2] < -0.5:
            return "anterior"
        return "rim"

    @classmethod
    def _picked_target(cls, point, normal):
        """A `SnapTarget` for a picked surface point: the face its normal
        names, and on the two faces the axis itself as the normal (a pick
        on a splay or a bevel reads a leaning shaded normal; the back sits
        level, as `snap_target` seats it, and the sag is read vertically)."""
        import numpy as np
        from guildmodel.core.model.sculpt import SnapTarget
        point = np.asarray(point, dtype=float)
        normal = np.asarray(normal, dtype=float)
        face = cls._face_of_normal(normal)
        if face == "posterior":
            normal = np.array([0.0, 0.0, 1.0])
        elif face == "anterior":
            normal = np.array([0.0, 0.0, -1.0])
        return SnapTarget(face, point, normal)

    def _place_sculpt(self, feature, src, target, *, read_sag: bool):
        """The record with its transform from `target`: sunk by the mount's
        overlap, or, with `read_sag` on a relief-out mount, by the sag the
        host shows under the back plus the minimum, which the mount then
        keeps. Relief in (`flip`), the overlap is the imprint's depth and
        the back stands clear of the surface."""
        from guildmodel.core.model.sculpt import (default_overlap, mount_transform,
                                                  sag_under)
        mount = feature.mount
        overlap = 0.0 if mount.flush else mount.overlap_mm
        if read_sag and not mount.flush and not mount.flip:
            # at least the sag plus the minimum, so the seat holds on the new
            # surface; never less than the maker set (a deliberate deeper sink)
            host = self._sculpt_host_mesh()
            T0 = mount_transform(src.back, target, overlap_mm=0.0, scale=feature.scale,
                                 spin_deg=feature.spin_deg)
            sag = sag_under(host, src.back, src.mesh, T0, target) if host is not None else 0.0
            overlap = max(float(mount.overlap_mm), default_overlap(sag))
        T = mount_transform(src.back, target, overlap_mm=overlap,
                            spin_deg=feature.spin_deg, scale=feature.scale,
                            flip=mount.flip, height_mm=feature.height_mm or src.height_mm)
        new_mount = mount.model_copy(update=dict(
            face=target.face, point=[float(v) for v in target.point],
            normal=[float(v) for v in target.normal], overlap_mm=float(overlap)))
        return feature.with_transform(T).model_copy(update={"mount": new_mount})

    #: A file smaller than this is read where it is asked for (ten thousand
    #: triangles, a few hundredths of a second); a larger one on a worker,
    #: under the progress dialog.
    SCULPT_READ_INLINE_BYTES = 500_000

    def _add_sculpt_from_path(self, path: str, at=None) -> None:
        """An STL from a drop or the dialog: loaded, repaired, sized to the
        frame, and snapped to the back of the frame at `at` — the surface
        point and normal under the cursor when it was dropped on the model
        — or at the frame's center. The reading, the back and the copy for
        the placed size are made off this thread (`_run_job`)."""
        from guildmodel.core.model import sculpt as _sculpt
        from guildmodel.core.model.kernel import ManifoldError
        from guildmodel.core.project.schema import SculptFeature, SculptMount
        ws = self._sculpt_ws()
        if ws is None or not self._sculpt_ready(ws):
            QMessageBox.information(
                self, "Embossing",
                "Open a frame front or a temple first; a mesh sits on the part.")
            return
        if self._job_thread is not None:
            self.status_lbl.setText("A mesh is being read; add the next when it is in")
            return
        name = Path(path).name
        try:
            data = Path(path).read_bytes()
        except OSError as exc:
            self._report_failure("Mesh import", "emboss", f"{name}: {exc}")
            return
        size = self.SCULPT_DEFAULT_SIZE_MM
        # read once: the build that follows, and every build after a change
        # to it, takes this reading (or the copy made from it here)
        reading, exc = self._run_job(
            f"Reading {name}", "sculpt",
            lambda progress: _sculpt.read_for_placing(data, name, size, progress=progress),
            inline=len(data) < self.SCULPT_READ_INLINE_BYTES)
        if exc is not None:
            if not isinstance(exc, (ManifoldError, OSError, ValueError)):
                # not a file's fault: the whole of it to the log
                self.append_log("[ERROR] Mesh import:\n" + "".join(
                    traceback.format_exception(type(exc), exc, exc.__traceback__)))
            # (a mesh with no face to mount on raised out of Add: the 2.0 bug hunt)
            self._report_failure("Mesh import", "emboss", f"{name}: {exc}")
            return
        if reading is None:                                  # canceled
            self.status_lbl.setText(f"{name} was not added")
            return
        if self._sculpt_ws() is not ws:                      # the part changed meanwhile
            return
        src, tol = reading.full, 0.0
        if reading.copy is not None:
            across = min(src.extent_mm, size)
            ans = QMessageBox.question(
                self, "A dense mesh",
                f"{name} has {src.triangles:,} triangles and is placed {across:.0f} mm "
                f"across. Simplified to {_sculpt.SIMPLIFY_PLACED_MM:g} mm at that size it "
                f"has {reading.copy.triangles:,}, and every change to it is quicker.\n\n"
                "Use the simplified mesh? The file is kept whole in the project, and the "
                "mesh is made from it again when Size changes.",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
            if ans == QMessageBox.StandardButton.Yes:
                src, tol = reading.copy, reading.tol         # the builds take the same copy
        ws.sculpt_sources[src.sha256] = data
        cache = getattr(self, "_sculpt_cache", None)
        if cache is None:
            cache = self._sculpt_cache = {}
        cache[(src.sha256, 0.0)] = reading.full
        cache[(src.sha256, round(float(tol), 9))] = src
        # a crest the size of the frame is scaled to fit it; Size says what it is
        extent = src.extent_mm
        scale = 1.0
        if extent > size:
            scale = size / extent
        feature = SculptFeature(
            id="", label=Path(path).stem, source_name=name,
            source_sha256=src.sha256, simplify_tol=tol, triangles=src.triangles,
            height_mm=src.height_mm, extent_mm=extent, scale=scale,
            mount=SculptMount(face="posterior"))
        if at is not None:
            target = self._picked_target(*at)
        else:
            target = self._sculpt_target(feature)
        feature = self._place_sculpt(feature, src, target, read_sag=True)
        row = self.params.add_sculpt(feature)
        notes = "; ".join(src.notes(scale))
        where = {"posterior": "the back", "anterior": "the front", "rim": "the rim"}
        self.append_log(f"[emboss] {name}: {src.triangles:,} triangles, "
                        f"{src.volume:.1f} mm³, {extent:.1f} mm across, relief "
                        f"{src.height_mm:.2f} mm high" + (f" ({notes})" if notes else "")
                        + (f"; scaled to {feature.size_mm:.0f} mm" if scale != 1.0 else "")
                        + f"; snapped to {where.get(target.face, target.face)}, sunk "
                        f"{feature.mount.overlap_mm:.2f} mm")
        if src.back is not None and src.back.bounding:
            self.append_log(f"[emboss] {name} has no flat face to sit on: it is seated on "
                            "the side of its box across its thinnest axis. Flip turns it "
                            "over; Spin and a drag on the part place it from there.")
        self.params.set_sculpt_info(row, self._sculpt_info(src, feature))
        self._mark_dirty()

    @staticmethod
    def _sculpt_info(src, feature) -> str:
        """The panel's line under a mesh: its triangles and what import did."""
        notes = "; ".join(src.notes(feature.scale))
        return f"{src.triangles:,} triangles" + (f"; {notes}" if notes else "")

    def _with_placed_tolerance(self, row: int, feature):
        """A simplified record at the tolerance of the size it now has
        (`placed_tolerance`: a hundredth of a millimeter on the part). The
        tolerance is in the file's units, so it follows Size; it moves by
        half octaves, so a nudge keeps the working copy. A record never
        simplified stays whole."""
        from guildmodel.core.model.sculpt import placed_tolerance
        if feature.simplify_tol <= 0:
            return feature
        tol = placed_tolerance(feature.scale)
        if abs(tol - feature.simplify_tol) <= 1e-9 * tol:
            return feature
        was = self._sculpt_source(feature)
        follows = feature.model_copy(update={"simplify_tol": tol})
        src = self._sculpt_source(follows, like=was)
        if src is None:
            return feature
        follows = follows.model_copy(update={"triangles": src.triangles})
        self.params.set_sculpt_info(row, self._sculpt_info(src, follows))
        return follows

    def _on_sculpt_add(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "Add a mesh to emboss or deboss", "", "Meshes (*.stl);;All files (*)")
        if path:
            self._add_sculpt_from_path(path)

    def _on_sculpt_mount_changed(self, row: int, requery: bool) -> None:
        """Scale, spin, overlap, flush, flip or the face moved on a record:
        the placement is recomputed from the stored target, or from the host
        again when the face changed or no target was kept."""
        import numpy as np
        from guildmodel.core.model.sculpt import SnapTarget
        f = self.params.sculpt_at(row)
        if f is not None:
            f = self._with_placed_tolerance(row, f)
        src = self._sculpt_source(f) if f is not None else None
        if src is None:
            return
        m = f.mount
        if requery or not m.point or not m.normal or len(m.point) < 3:
            target = self._sculpt_target(f)
            placed = self._place_sculpt(f, src, target, read_sag=True)
        else:
            target = SnapTarget(m.face, np.asarray(m.point, dtype=float),
                                np.asarray(m.normal, dtype=float))
            placed = self._place_sculpt(f, src, target, read_sag=False)
        self.params.set_sculpt(row, placed)
        self._on_sculpts_changed()
        self._mark_dirty()
        self._refresh_sculpt_overlay(row)

    def _on_sculpts_changed(self) -> None:
        """A mesh moved or changed: the open part rebuilds, the front's way or
        a flat part's (2026-11-02)."""
        if self._active_is_flat():
            self._on_cam_changed()
            if self.stack.currentIndex() != 1:
                self._stage_cache.pop("flat", None)
                self._mesh_built = False
                self._refresh_readiness()
        else:
            self._on_castle_params_changed()

    def _on_sculpt_resnap(self, row: int) -> None:
        """Read the host again under the sculpt's point and sit it there."""
        f = self.params.sculpt_at(row)
        src = self._sculpt_source(f) if f is not None else None
        if src is None:
            return
        placed = self._place_sculpt(f, src, self._sculpt_target(f), read_sag=True)
        self.params.set_sculpt(row, placed)
        self.append_log(f"[emboss] {f.label or f.id}: re-snapped, sunk "
                        f"{placed.mount.overlap_mm:.2f} mm")
        self._on_sculpts_changed()
        self._mark_dirty()
        self._refresh_sculpt_overlay(row)

    def _on_sculpt_handle(self, row: int, on: bool) -> None:
        """*Move on the part*: the overlay in the 3D view, dragged over the
        surface."""
        self._sculpt_handle_row = row if on else None
        if not on:
            self.view3d.clear_sculpt_overlay()
            return
        self._switch_view(1)
        self._refresh_sculpt_overlay(row)

    def _drag_target(self, feature, src, point, normal, offset):
        """Where a dragged sculpt goes for the cursor's point: on the face
        *Snap to* names, never another. On the two faces the point, shifted
        by the grab offset, is read again on the host along the face's axis
        so the leading face sits on the surface there; on the rim, the hit
        itself, on a wall only. None when the cursor gives no place on that
        face (the sculpt stays where it is).

        The face was chosen from the surface under the cursor until the
        maker's report of 2026-12-06: in the usual view from above, a
        sculpt set to the anterior went back to the posterior at the first
        move, and seen from below at a slant it hopped onto the lens walls
        it crossed. A face is changed with *Snap to*; a record with no
        known face still takes the one its normal names."""
        import numpy as np
        from guildmodel.core.model.kernel import surface_z_at
        from guildmodel.core.model.sculpt import SnapTarget
        target = self._picked_target(point, normal)
        face = feature.mount.face
        if face not in ("posterior", "anterior", "rim"):
            face = target.face
        if face == "rim":
            return target if target.face == "rim" else None
        host = self._sculpt_host_mesh()
        if host is not None:
            xy = (target.point + np.asarray(offset, dtype=float))[:2]
            z = surface_z_at(host, [xy], face="top" if face == "posterior" else "bottom")[0]
            if np.isfinite(z):
                axis = np.array([0.0, 0.0, 1.0 if face == "posterior" else -1.0])
                return SnapTarget(face, np.array([xy[0], xy[1], float(z)]), axis)
        # the offset carried it off the part (grabbed near an edge), or no
        # host yet: the point itself, when it is on the face
        return target if target.face == face else None

    def _refresh_sculpt_overlay(self, row: int) -> None:
        """The overlay on the selected sculpt, with the drag's arithmetic:
        the preview puts the sculpt on the surface under the cursor with
        its own mount settings, and the commit records that placement."""
        if getattr(self, "_sculpt_handle_row", None) != row:
            return
        import numpy as np
        from guildmodel.core.model.sculpt import mount_transform
        f = self.params.sculpt_at(row)
        src = self._sculpt_source(f) if f is not None else None
        if src is None:
            self.view3d.clear_sculpt_overlay()
            return
        # The source as it was read, drawn under the placement: the viewer
        # prepares its picture once and a move is a matrix (copying the mesh,
        # transforming it and shading it again was 0.45 s a change on a
        # large relief, on the window's thread).
        T0 = np.asarray(f.transform_matrix(), dtype=float).reshape(4, 4)
        if f.mount.point and len(f.mount.point) == 3:
            anchor = np.asarray(f.mount.point, dtype=float)
        else:
            mid = np.append(np.asarray(src.mesh.bounds, dtype=float).mean(axis=0), 1.0)
            anchor = (T0 @ mid)[:3]
        try:
            T0_inv = np.linalg.inv(T0)
        except np.linalg.LinAlgError:
            T0_inv = np.eye(4)

        def preview(point, normal, offset, r=row, feature=f, source=src, inv=T0_inv):
            target = self._drag_target(feature, source, point, normal, offset)
            if target is None:
                return None                     # no place on its face: it stays
            m = feature.mount
            T = mount_transform(source.back, target,
                                overlap_mm=0.0 if m.flush else m.overlap_mm,
                                spin_deg=feature.spin_deg, scale=feature.scale,
                                flip=m.flip, height_mm=feature.height_mm or source.height_mm)
            return T @ inv

        def commit(point, normal, offset, r=row):
            self._on_sculpt_dropped(r, point, normal, offset)

        # the drag keeps to the face Snap to names (see _drag_target)
        self.view3d.show_sculpt_overlay(src.mesh, anchor, preview, commit, pose=T0,
                                        face=f.mount.face)

    def _on_sculpt_dropped(self, row: int, point, normal, offset) -> None:
        """The drag let go on the model: the sculpt is re-seated where the
        cursor left it, on its own face (`_drag_target`), and the model
        rebuilds."""
        f = self.params.sculpt_at(row)
        src = self._sculpt_source(f) if f is not None else None
        if src is None:
            return
        target = self._drag_target(f, src, point, normal, offset)
        if target is None:
            self._refresh_sculpt_overlay(row)            # back where it sits
            return
        placed = self._place_sculpt(f, src, target, read_sag=True)
        self.params.set_sculpt(row, placed)
        where = {"posterior": "the back", "anterior": "the front", "rim": "the rim"}
        self.append_log(f"[emboss] {f.label or f.id}: moved to ({target.point[0]:.1f}, "
                        f"{target.point[1]:.1f}) on {where.get(target.face, target.face)}, "
                        f"sunk {placed.mount.overlap_mm:.2f} mm")
        self._on_sculpts_changed()
        self._mark_dirty()
        self._refresh_sculpt_overlay(row)

    def _report_sculpts(self, mesh) -> None:
        """After a build with sculpts: what a three-axis tool cannot reach,
        an emboss left clear of the frame, a deboss that touches nothing.
        The figures are the worker's (`_sculpt_report`); this only says them."""
        sculpts = [f for f in self.params.sculpts() if f.enabled]
        if not sculpts:
            return
        for note in (getattr(mesh, "metadata", None) or {}).get("emboss_notes") or []:
            self.append_log(f"[emboss] {note}")
        report = self._sculpt_report(mesh, sculpts)
        for fault in report.faults:
            # said, never swallowed: a bare `except` here kept the deboss
            # notice silent from 2.3.0 to 2.3.1
            self.append_log(f"[emboss] {fault}")
        row = self.params.sculpt_list.currentRow()
        if row < 0:
            return
        verdict = getattr(self, "_mesh_verdict", None)
        if (verdict is not None and not verdict.ok
                and any("separate pieces" in p for p in verdict.problems)
                and any(s.op == "emboss" for s in sculpts)):
            self.append_log("[emboss] an emboss stands clear of the part: the model is in "
                            "pieces. Lower it (Sink), or Re-snap it to the surface.")
            self.params.set_sculpt_info(row, "Clear of the part: lower it or re-snap")
            return
        idle = self._report_deboss_contact(report, row)
        rep = report.undercut
        if rep is None:
            return
        if rep:
            self.append_log(f"[emboss] {rep.area_mm2:.1f} mm² of the sculpted surface faces "
                            "down between the envelopes: a three-axis tool cannot reach "
                            "it, and the program cuts the envelope over it.")
        if idle:
            return              # the row says it cuts nothing; that is the news
        if rep:
            self.params.set_sculpt_info(row, f"Undercut: {rep.area_mm2:.1f} mm² unreachable")
        else:
            self.params.set_sculpt_info(row, "No undercut: every face is reachable")

    def _sculpt_report(self, mesh, sculpts):
        """The build's own report (`mesh_build.judge_mesh` leaves it on the
        mesh), or, for a mesh that came without one, the same worked out
        here."""
        report = (getattr(mesh, "metadata", None) or {}).get("sculpt_report")
        if report is not None:
            return report
        from guildmodel.core.model.sculpt import sculpt_report
        sources = {}
        for f in sculpts:
            if f.op == "deboss" and f.source_sha256 not in sources:
                src = self._sculpt_source(f)
                if src is not None:
                    sources[f.source_sha256] = src
        return sculpt_report(mesh, sculpts, sources,
                             float(self._prefs.get("preview_resolution_mm", 0.3)))

    def _report_deboss_contact(self, report, row: int) -> bool:
        """A deboss that does not touch the frame cuts nothing: said once per
        build, with the gap, for the selected sculpt. True when it was said."""
        from guildmodel.core.model.sculpt import HOVER_MM
        f = self.params.sculpt_at(row)
        if f is None or f.op != "deboss" or not f.enabled:
            return False
        gap = report.gaps.get(f.id)
        if gap is None or gap <= HOVER_MM:
            return False
        self.append_log(f"[emboss] {f.label or f.id}: the deboss is {gap:.2f} mm clear of "
                        "the part and cuts nothing. Raise Sink, or Re-snap it.")
        self.params.set_sculpt_info(row, f"Cuts nothing: {gap:.2f} mm clear of the part")
        return True

    def _on_stage_changed(self, stage: str) -> None:
        self._stage = stage
        cached = self._stage_cache.get(stage)
        if cached is not None:
            self._show_stage_mesh(cached, self._edge_cache.get(stage))
        elif self._castle_ready():
            self._start_mesh_build(show_progress=False)

    def _on_stock_changed(self) -> None:
        self._invalidate_program()
        self._redraw_stock_ghost()

    def _on_stock_sliding(self) -> None:
        """A Stock-tab handle is moving (C13 of 2026-12-05): the ghost box
        follows it. The stored program, the limits and the unsaved mark wait
        for the settled value, which arrives on `stock_changed`."""
        self._redraw_stock_ghost()

    def _redraw_stock_ghost(self) -> None:
        self._update_stock_canvas()
        # Re-draw the stock ghost around the currently shown stage, if any:
        # the ghost and the datum alone, the model as it is (C6: the stage
        # shown again, 49 ms a step, and re-formed under Formed)
        cached = self._stage_cache.get(self._stage)
        if cached is not None and self.stack.currentIndex() == 1:
            zero, _ = self._active_program_zero_3d()
            try:
                stock_mesh = self._pressed_blank_mesh()
            except Exception:                                    # noqa: BLE001
                stock_mesh = None
            self.view3d.set_stock(self.params.castle_params().stock,
                                  stock_mesh=stock_mesh, program_zero=zero)

    def _on_cam_changed(self) -> None:
        """Persist the CAM tab (material / machine / tool / strategy / feeds).

        A frame's CAM params don't change its model, so no rebuild — but a flat part
        (temple / base-curve block) puts its GEOMETRY on its own kind tab (blank size,
        the blank-end snap + stock side, engrave depth, holes), and those controls also
        fire cam_changed. They DO change the solid, so the flat preview must rebuild
        live — otherwise toggling e.g. 'Snap to blank end' looks like it does nothing."""
        # Feeds/tool/strategy changes invalidate any stored program (M5.2).
        self._invalidate_program()
        if self._active_is_flat():
            self._update_stock_canvas()      # blank box follows size / snap / side
        self._update_program_zero_marker()   # 2D datum marker may have moved
        # Live-update the 3D datum triad too (no camera reset) when viewing 3D.
        if self.stack.currentIndex() == 1:
            zero, stock_z = self._active_program_zero_3d()
            self.view3d.set_program_zero(zero, stock_z)
            # A flat part's geometry rides cam_changed → rebuild its preview (debounced;
            # the worker reads the live temple/block params, snap included). Only
            # when a field its builder reads has moved: a cutting setting used to
            # rebuild the solid too, 2.5 s a step on an engraved temple (the
            # report's C3, 2026-12-05).
            if self._active_is_flat() and not self._cached_is_current():
                self._rebuild_timer.start()
        # The CAM tab is remembered for the next drawing, but only what the
        # maker sets: an opened project's settings are a restore, and they
        # became the next new drawing's, a Perimeter switched off included
        # (the 2.0 bug hunt). Written once the edits settle, not per step.
        if not self._restoring:
            self._cam_prefs_timer.start()

    def _save_cam_prefs(self) -> None:
        try:
            self._prefs["cam_params"] = self.params.cam_params().model_dump()
            self._prefs["material_name"] = self.params.material_name()
            prefs_mod.save(self._prefs)
        except Exception:
            pass

    def _temple_snap_frame(self):
        """The active temple's design→blank-frame snap transform ``(flipped, dx, dy)``
        (a design point q lands on the blank at ``(−q if flipped else q) + (dx, dy)``),
        or None when the active part is not a snapped temple. Drives the 2D
        back-projection: blank box, datum marker and toolpath overlay draw in the
        DESIGN frame exactly where the cut lands on the blank."""
        if not self._is_temple or self._outline_poly is None:
            return None
        t = self.params.temple_params()
        if not t.snap_to_blank_end:
            return None
        from guildmodel.core.relief.flat import temple_snap_transform
        return temple_snap_transform(
            self._outline_poly, self._hinge_polys, t.blank_length_mm,
            stock_side=t.stock_side, snap=True,
            origin_from_drawing=t.origin_from_drawing)

    @staticmethod
    def _snap_to_design(q, frame):
        """Map a blank-frame XY point back into the design frame (see
        `_temple_snap_frame`): p = ±(q − (dx, dy))."""
        flipped, dx, dy = frame
        x, y = q[0] - dx, q[1] - dy
        return (-x, -y) if flipped else (x, y)

    def _update_stock_canvas(self) -> None:
        # Flat parts (temple / base-curve block): a single-level blank framed around
        # the part (the temple's 170×30 blank, the block's 70×70 blank) — not the
        # frame's two-level stock (BUILDPLAN M7 UX fix). A SNAPPED temple's blank
        # draws where the blank really sits relative to the drawing (the butt end
        # flush on its short edge), via the inverse snap transform.
        if self._active_is_flat():
            if self._is_temple:
                s = self.params.temple_params().stock()
                geom = self._outline_poly
            else:
                s = self.params.block_params().stock()
                geom = self._lens_od
            frame = self._temple_snap_frame()
            if frame is not None:
                cx, cy = self._snap_to_design((0.0, 0.0), frame)  # the blank center
            else:
                cx, cy = 0.0, 0.0
                if geom is not None:
                    x0, y0, x1, y1 = geom.bounds
                    cx, cy = (x0 + x1) / 2.0, (y0 + y1) / 2.0
            hl, hw = s.blank_length_mm / 2.0, s.blank_width_mm / 2.0
            self.canvas.set_stock([(cx - hl, cy - hw, cx + hl, cy + hw)])
            self._update_program_zero_marker()
            return
        if self._outline_poly is None:
            self.canvas.set_stock([])
            return
        s = self.params.castle_params().stock
        self.canvas.set_stock([
            (-s.blank_length_mm / 2.0, -s.blank_width_mm / 2.0,
             s.blank_length_mm / 2.0, s.blank_width_mm / 2.0),
            (s.pad_block_dx_mm - s.pad_block_length_mm / 2.0,
             s.pad_block_dy_mm - s.pad_block_width_mm / 2.0,
             s.pad_block_dx_mm + s.pad_block_length_mm / 2.0,
             s.pad_block_dy_mm + s.pad_block_width_mm / 2.0),
        ])
        self._update_program_zero_marker()

    def _update_program_zero_marker(self) -> None:
        """Draw the G54 datum where posted (0,0) lands in the design frame
        (= -work_offset): the stock-box datum, or the design origin in fixture
        mode (BUILDPLAN M6.2). Flat parts draw it too (2026-07-09): a snapped
        temple back-projects the blank-frame datum through the inverse snap, a
        block offsets it by the lens center its CAM frame is centerd on."""
        if self._active_is_flat():
            pz = self.params.cam_params().program_zero
            label = pz.label()
            stock = self._flat_stock()
            q = pz.datum_world(stock)
            if self._is_temple:
                frame = self._temple_snap_frame()
                if frame is None:      # un-snapped temple: the datum frame is ambiguous
                    self.canvas.set_program_zero(None)
                    return
                self.canvas.set_program_zero(self._snap_to_design(q, frame), label)
            else:
                cx, cy = 0.0, 0.0
                if self._lens_od is not None:
                    x0, y0, x1, y1 = self._lens_od.bounds
                    cx, cy = (x0 + x1) / 2.0, (y0 + y1) / 2.0
                self.canvas.set_program_zero((q[0] + cx, q[1] + cy), label)
            return
        if self._outline_poly is None:
            self.canvas.set_program_zero(None)
            return
        s = self.params.castle_params().stock
        pz = self.params.cam_params().program_zero
        ox, oy, _ = pz.work_offset(s)
        label = "G54" if pz.mode == "stock_box" else "G54 (fixture)"
        self.canvas.set_program_zero((-ox, -oy), label)

    def _on_zone_hover(self, name: str) -> None:
        if not name or self._partition is None:
            self.canvas.set_zone_highlight(None)
            return
        try:
            poly = self._partition.zone(name).polygon
        except KeyError:
            self.canvas.set_zone_highlight(None)
            return
        rings = [list(poly.exterior.coords)]
        rings += [list(r.coords) for r in poly.interiors]
        self.canvas.set_zone_highlight(rings)

    def _mesh_busy(self) -> bool:
        thread = getattr(self, "_mesh_thread", None)
        return thread is not None and thread.isRunning()

    def _stamp_build(self, worker, thread) -> None:
        """Mark a build with what it is for, and arrange the drain that runs
        once its thread has actually stopped.

        The worker's `finished` reaches `_on_mesh_finished` *before* the
        queued `thread.quit` is processed, so inside that handler the thread
        still reports running: a rebuild owed from during the build was
        re-remembered there and never started (the M-N4 defect back in a
        different form). `QThread.finished` fires when the loop has stopped,
        and `wait` covers the last microseconds of the run.
        """
        worker._design_token = self._design_token
        worker._design_ws = self._active_ws
        self.view3d.set_building(True)
        # what it builds, to mark its mesh with (`spec_digest`); the one
        # worker for every part carries a digest a part instead
        if isinstance(getattr(worker, "spec", None), dict):
            from guildmodel.gui.mesh_build import spec_digest
            worker._spec_digest = spec_digest(
                worker.spec, resolution=worker.resolution,
                kernel=getattr(worker, "kernel", "raster"))
        thread.finished.connect(lambda t=thread: self._on_mesh_thread_finished(t))

    def _on_mesh_thread_finished(self, thread) -> None:
        thread.wait(5000)
        self._drain_pending_rebuild()
        self._settle_kept_picture()
        self.view3d.set_building(self._mesh_busy())

    def _active_build_spec(self) -> dict | None:
        """The open part's build description from the live panel: what its
        worker would be given now (`_build_spec` is the same for a part read
        from its workspace)."""
        mode = self._flat_build_mode()
        if mode == "temple":
            return {"mode": "temple", "outline": self._outline_poly,
                    "temple": self.params.temple_params(), "hinge": self._hinge_polys,
                    "inlay": self._inlay_polys, "engraving": self._engraving_curves,
                    "graphics": self._engraving_graphics,
                    "sculpt_sources": self._sculpt_sources()}
        if mode == "block":
            return {"mode": "block", "lens": self._lens_od,
                    "block": self.params.block_params()}
        if not self._castle_ready():
            return None
        return {"mode": "castle", "partition": self._partition,
                "castle": self.params.castle_params(), "hinge": self._hinge_polys,
                "inlay": self._inlay_polys, "stage": self._stage,
                "sculpt_sources": self._sculpt_sources()}

    def _build_digest(self):
        """What the open part's model would be built from now
        (`mesh_build.spec_digest`), or None."""
        from guildmodel.gui.mesh_build import spec_digest
        try:
            spec = self._active_build_spec()
            if spec is None:
                return None
            return spec_digest(spec, resolution=self._prefs["preview_resolution_mm"],
                               kernel=self._model_kernel())
        except Exception:                                         # noqa: BLE001
            return None

    @staticmethod
    def _built_from(mesh):
        return (getattr(mesh, "metadata", None) or {}).get("built_from")

    def _cached_is_current(self) -> bool:
        """The open part's cached model was built from the state the panel
        shows now."""
        mesh = self._stage_cache.get(self._active_mesh_key())
        digest = self._build_digest()
        return mesh is not None and digest is not None and self._built_from(mesh) == digest

    def _already_built(self) -> bool:
        """The state asked for is one already built: the cached model's, or
        the last one landed for this part, which is put back as it landed.
        A drag's release and a step up and back down both ask for this
        (2026-12-05, the report's C4)."""
        digest = self._build_digest()
        if digest is None:
            return False
        key = self._active_mesh_key()
        if self._built_from(self._stage_cache.get(key)) == digest:
            return True
        last = self._last_landed
        if (last is None or last[0] != self._open_part_key()
                or self._built_from(last[1]) != digest):
            return False
        _, mesh, edges = last
        self._stage_cache[key] = mesh
        self._edge_cache[key] = edges
        self._mesh_built = True
        if self.stack.currentIndex() == 1 and not self._on_worktable_tab():
            self._show_active_3d()          # the view, its verdict, the formed front
        self._refresh_readiness()
        return True

    def _push_view_for_build(self, of_open_part: bool = True) -> None:
        """Bring the 3D view up for a build that is about to start. The view
        pushes the open part's model as it does so, and finds none (the
        change that asked for the build dropped it): said here, so the part
        as it last was stays up meanwhile."""
        self._build_starting = bool(of_open_part)
        try:
            self._switch_view(1)
        finally:
            self._build_starting = False

    @staticmethod
    def _mark_built(worker, mesh) -> None:
        """Write on a landed mesh what it was built from."""
        digest = getattr(worker, "_spec_digest", None)
        if digest is not None and getattr(mesh, "metadata", None) is not None:
            mesh.metadata["built_from"] = digest

    def _build_is_current(self, worker, stage: str, mesh, edges) -> bool:
        """Whether a landed build belongs to the design and component on screen.

        A result for a design that has since been closed is dropped: it used
        to land in the new file's cache and show under its name. A result for
        another component of the same design is filed in that component's own
        cache, unshown, so a tab switch during a build costs nothing.
        """
        token = getattr(worker, "_design_token", None)
        ws_idx = getattr(worker, "_design_ws", None)
        if token is None:
            return True                       # a worker a test built by hand
        if token != getattr(self, "_design_token", token):
            self.append_log("[3D] Dropped a build for a design that is no longer open.")
            self._act_build.setEnabled(True)
            return False
        if ws_idx != self._active_ws and 0 <= ws_idx < len(self._workspaces):
            ws = self._workspaces[ws_idx]
            ws.stage_cache[stage] = mesh
            ws.edge_cache[stage] = edges
            ws.mesh_built = True
            self._act_build.setEnabled(True)
            return False
        return True

    def _drain_pending_rebuild(self) -> None:
        """Run the rebuild that was asked for while the last one was building.

        One flag rather than a queue, because the worker snapshots the live
        parameters when it starts: however many changes arrived during a build,
        what is owed afterwards is one build of the current state. That also
        paces a drag at exactly the kernel's rate — start one, and when it lands
        start another if anything moved — with no interval to tune and no way to
        livelock by canceling faster than a build can finish.
        """
        if not self._rebuild_pending:
            return
        self._rebuild_pending = False
        # Only the "is anyone looking" test belongs here. Whether there is
        # anything to build — a classified castle, a temple, a block — is
        # `_start_mesh_build`'s own decision, and duplicating a castle check
        # here would drop the drain after every flat part's build.
        if self.stack.currentIndex() == 1:
            self._start_mesh_build(show_progress=False)

    def _start_mesh_build(self, show_progress: bool = False) -> None:
        if self._mesh_busy():
            # Remembered, not dropped. Returning here used to lose the change
            # outright: nothing looked again, so a parameter edited during a
            # build never reached the preview until something else happened to
            # trigger one. Rare behind a 350 ms debounce on a spin box; the
            # normal case for a handle that emits as it moves.
            self._rebuild_pending = True
            return
        if self._already_built():
            return
        mode = self._flat_build_mode()
        if mode is not None:
            self._start_flat_build(mode, show_progress)
            return
        if not self._castle_ready():
            return
        self.status_lbl.setText("Building 3D model…")
        self._act_build.setEnabled(False)
        if not self._live_preview:
            self.append_log(f"[3D] Building castle ({self._stage})…")
        self._push_view_for_build()

        self._mesh_worker = MeshWorker(
            self._partition, self.params.castle_params(),
            hinge_polys=self._hinge_polys, stage=self._stage,
            resolution=self._prefs["preview_resolution_mm"],
            kernel=self._model_kernel(), inlay_polys=self._inlay_polys,
            sculpt_sources=self._sculpt_sources(),
        )
        self._mesh_thread = QThread()
        self._mesh_worker.moveToThread(self._mesh_thread)
        self._mesh_thread.started.connect(self._mesh_worker.run)
        self._mesh_worker.finished.connect(self._on_mesh_finished)
        self._mesh_worker.error.connect(self._on_mesh_error)
        self._mesh_worker.canceled.connect(self._on_mesh_canceled)
        self._mesh_worker.finished.connect(self._mesh_thread.quit)
        self._mesh_worker.error.connect(self._mesh_thread.quit)
        self._mesh_worker.canceled.connect(self._mesh_thread.quit)
        self._stamp_build(self._mesh_worker, self._mesh_thread)

        if show_progress:
            dlg = self._open_progress("Building 3D model", "mesh")
            self._mesh_worker.stage.connect(self._on_stage)
            dlg.canceled.connect(self._mesh_worker.cancel, Qt.ConnectionType.DirectConnection)
        self._mesh_thread.start()

    def _flat_stock(self):
        """The single-level stock for the active flat part (temple / block)."""
        if self._is_temple:
            return self.params.temple_params().stock()
        return self.params.block_params().stock()

    def _start_flat_build(self, mode: str, show_progress: bool = False) -> None:
        """Build a temple / base-curve-block solid (BUILDPLAN M7 per-component 3D)."""
        self.status_lbl.setText("Building 3D model…")
        self._act_build.setEnabled(False)
        self.append_log(f"[3D] Building {mode}…")
        self._push_view_for_build()
        res = self._prefs["preview_resolution_mm"]

        if mode == "temple":
            self._mesh_worker = FlatMeshWorker(
                "temple", outline=self._outline_poly,
                temple=self.params.temple_params(), hinge_polys=self._hinge_polys,
                engraving=self._engraving_curves, graphics=self._engraving_graphics,
                resolution=res, inlay_polys=self._inlay_polys,
                sculpt_sources=self._sculpt_sources())
        else:
            self._mesh_worker = FlatMeshWorker(
                "block", lens=self._lens_od, block=self.params.block_params(),
                resolution=res)

        self._mesh_thread = QThread()
        self._mesh_worker.moveToThread(self._mesh_thread)
        self._mesh_thread.started.connect(self._mesh_worker.run)
        self._mesh_worker.finished.connect(self._on_flat_mesh_finished)
        self._mesh_worker.error.connect(self._on_mesh_error)
        self._mesh_worker.canceled.connect(self._on_mesh_canceled)
        self._mesh_worker.finished.connect(self._mesh_thread.quit)
        self._mesh_worker.error.connect(self._mesh_thread.quit)
        self._mesh_worker.canceled.connect(self._mesh_thread.quit)
        self._stamp_build(self._mesh_worker, self._mesh_thread)

        if show_progress:
            dlg = self._open_progress("Building 3D model", "mesh")
            self._mesh_worker.stage.connect(self._on_stage)
            dlg.canceled.connect(self._mesh_worker.cancel, Qt.ConnectionType.DirectConnection)
        self._mesh_thread.start()

    def _on_flat_mesh_finished(self, mesh, core_guide) -> None:
        self._close_progress("mesh")
        self._mark_built(self._mesh_worker, mesh)
        if not self._build_is_current(self._mesh_worker, "flat", mesh, None):
            return
        self._last_landed = (self._open_part_key(), mesh, None)
        self._stage_cache["flat"] = mesh
        self._edge_cache["flat"] = None      # flat parts are raster-built: no edges
        self._active_core_guide = core_guide
        zero, _ = self._active_program_zero_3d()
        self.view3d.show_mesh(mesh, stock=self._flat_stock(),
                              core_guide=core_guide, program_zero=zero)
        # the surface this part's meshes sit on rides with the mesh
        # (`_note_shown`, `Viewer3D.show_mesh`): the front's stayed in the
        # viewer and a drop on a temple read it (the 2.1 bug hunt), and after
        # that fix a tab switch still left it there (2026-12-05)
        self._note_shown(mesh)
        n_v, n_t = len(mesh.vertices), len(mesh.faces)
        self._set_mesh_verdict(mesh)          # same honest gate as the castle path
        state = ("3D model ready" if self._mesh_verdict.ok
                 else "⚠ 3D model has problems")
        self.status_lbl.setText(f"{state} — {n_v:,} verts · {n_t:,} tris")
        self.append_log(f"[3D] Done — {n_v:,} verts, {n_t:,} tris")
        self._act_build.setEnabled(True)
        self._mesh_built = True
        if self._is_temple:
            self._report_sculpts(mesh)       # the temple's meshes (2026-11-02)
        self._refresh_readiness()
        self._drain_pending_rebuild()

    def _show_stage_mesh(self, mesh, edges=None) -> None:
        zero, _ = self._active_program_zero_3d()
        try:
            stock_mesh = self._pressed_blank_mesh()
        except Exception:                                    # noqa: BLE001
            stock_mesh = None
        # With Formed or Draft on, the flat scene is prepared and not drawn:
        # the formed front or the assembly is drawn over it at once (C9)
        over = self._forming_applies() or self._draft_applies()
        stock = self.params.castle_params().stock
        self.view3d.show_mesh(mesh, stock=stock, program_zero=zero, edges=edges,
                              stock_mesh=stock_mesh, render=not over)
        # the surface the sculpts sit on, for the viewer's picks (the overlay
        # drag and a drop read it, not the baked model), rides with the mesh
        self._note_shown(mesh)
        if self._forming_applies():
            self._show_formed()             # a rebuilt base re-forms (M18)
        elif self._draft_applies():
            self._show_draft()              # and re-assembles (2.3)
        if over and not self.view3d.formed_active:
            # the formed front or the draft could not be drawn: the flat is
            self.view3d.show_mesh(mesh, stock=stock, program_zero=zero, edges=edges,
                                  stock_mesh=stock_mesh)
        n_v = len(mesh.vertices)
        n_t = len(mesh.faces)
        extra = f" · {len(edges):,} edges" if edges else ""
        # "Ready" has to mean *verified* (BUILDPLAN-NEW UI-0). The screenshot
        # that started this work showed a visibly broken model over this exact
        # label, because the label only ever meant "the builder returned".
        self._set_mesh_verdict(mesh)
        state = ("3D model ready" if self._mesh_verdict.ok
                 else "⚠ 3D model has problems")
        self.status_lbl.setText(
            f"{state} — {n_v:,} verts · {n_t:,} tris{extra}")

    def _set_mesh_verdict(self, mesh) -> None:
        """Run the tessellation oracle and surface it (status + Inspector).

        The kernel's own `IsValid` is not consulted: it returns True for the
        empty results, the order-dependent boolean corruption and the leaking
        shells catalogd in BUILDPLAN-NEW §3.1. The mesh is the only check
        that has caught any of them.
        """
        from guildmodel.core.mesh_check import verify_mesh

        if mesh is getattr(self, "_verdict_mesh", None) and self._mesh_verdict is not None:
            # this very mesh was judged when it was built: a tab switch that
            # shows it again re-ran the check, most of the switch's time
            self._refresh_inspector()
            return
        # A front with separated rims is one body per rim.
        bodies = (1 if self._active_is_flat() or self._partition is None
                  else len(self._partition.parts))
        carried = (getattr(mesh, "metadata", None) or {}).get("verdict")
        if carried is not None and carried[0] == bodies:
            # judged where it was built (`mesh_build.judge_mesh`): the check
            # is 1.5 s at 400 thousand triangles and this is the window
            self._mesh_verdict = carried[1]
        else:
            self._mesh_verdict = verify_mesh(mesh, expected_bodies=bodies)
        self._verdict_mesh = mesh
        if not self._mesh_verdict.ok:
            self.append_log("[verify] " + self._mesh_verdict.summary)
            for problem in self._mesh_verdict.problems[1:]:
                self.append_log("[verify] " + problem)
        self._refresh_inspector()

    def _on_mesh_finished(self, mesh, stage: str, edges=None) -> None:
        self._close_progress("mesh")
        self._mark_built(self._mesh_worker, mesh)
        if not self._build_is_current(self._mesh_worker, stage, mesh, edges):
            return
        if stage == self._stage:
            self._last_landed = (self._open_part_key(), mesh, edges)
        self._stage_cache[stage] = mesh
        self._edge_cache[stage] = edges
        if stage == self._stage:
            self._show_stage_mesh(mesh, edges)
            self._report_sculpts(mesh)
        if not self._live_preview:
            self.append_log(
                f"[3D] Done ({stage}) — {len(mesh.vertices):,} verts, "
                f"{len(mesh.faces):,} tris"
                + (f", {len(edges):,} edges" if edges else "")
            )
        self._act_build.setEnabled(True)
        self._mesh_built = True
        self._refresh_readiness()
        self._drain_pending_rebuild()

    def _report_failure(self, what: str, tag: str, tb: str) -> None:
        """A build, post, export, simulation or nest failed.

        The log gets the traceback and the status bar a line, as before; and
        the maker gets a dialog naming the failure with the exception's own
        last line, and a button that opens the Log panel — which is hidden
        by default, so "see log" used to point at a pane that was not there.
        Non-modal and one at a time: a failure must not block the window,
        and a rebuild that fails per tick must not stack dialogs.
        """
        self.append_log(f"[{tag} ERROR]\n" + tb)
        self.status_lbl.setText(f"{what} failed — see log")
        reason = next((ln.strip() for ln in reversed(tb.strip().splitlines()) if ln.strip()),
                      "unknown error")
        try:
            box = getattr(self, "_failure_box", None)
            if box is None:
                box = QMessageBox(self)
                box.setIcon(QMessageBox.Icon.Warning)
                box.setWindowModality(Qt.WindowModality.NonModal)
                self._failure_show_log = box.addButton(
                    "Show Log", QMessageBox.ButtonRole.ActionRole)
                box.addButton(QMessageBox.StandardButton.Close)
                box.buttonClicked.connect(self._on_failure_box_clicked)
                self._failure_box = box
            box.setWindowTitle(f"{what} failed")
            box.setText(f"{what} failed.")
            box.setInformativeText(reason + "\n\nThe full traceback is in the Log panel.")
            box.show()
            box.raise_()
        except Exception:                                    # noqa: BLE001
            pass          # a window built without its constructor (the tests' stubs)

    def _on_failure_box_clicked(self, button) -> None:
        if button is getattr(self, "_failure_show_log", None):
            self._act_log.setChecked(True)
            self._toggle_log_dock(True)

    def _on_mesh_error(self, tb: str) -> None:
        self._close_progress("mesh")
        self._report_failure("3D build", "3D", tb)
        self._act_build.setEnabled(True)
        # Still drain: the parameters have moved on since the build that failed,
        # and the state they have moved to may well build. Leaving the flag set
        # would also wedge every later rebuild behind one bad one.
        self._drain_pending_rebuild()

    def _on_mesh_canceled(self) -> None:
        self._close_progress("mesh")
        self.append_log("[3D] Build canceled.")
        self.status_lbl.setText("Build canceled")
        self._act_build.setEnabled(True)
        # Dropped, not drained. Cancel is the one case where the maker has said
        # they do not want this build — starting the next one straight away
        # would make the button look broken.
        self._rebuild_pending = False

    # ------------------------------------------------------------ forming (M18)

    def _forming_available(self) -> bool:
        """The Forming view applies: a castle-ready frame front is active."""
        ws = self._active_workspace()
        return (ws is not None and bool(ws.castle_ready)
                and not self._on_worktable_tab())

    def _forming_applies(self) -> bool:
        """Forming is on *and* applies to the active component."""
        act = getattr(self, "_act_forming", None)
        return act is not None and act.isChecked() and self._forming_available()

    def _sync_forming_panel(self) -> None:
        panel = getattr(self, "_forming_panel", None)
        if panel is None:
            return
        panel.setVisible(self._forming_applies() and self._current_view == 1)

    def _drop_formed_caches(self) -> None:
        self._forming_mesh_cache = None
        self._formed_source = None
        # `getattr`: the live-rebuild tests drive a window built without its
        # constructor, and this is one of the few paths they reach.
        self._formed_gen = getattr(self, "_formed_gen", 0) + 1

    def _on_forming_toggled(self, on: bool) -> None:
        """View ▸ Forming (F). On: the formed front replaces the flat one in
        the viewer, building the model first if it has not been built. Off:
        the flat model comes back from cache, instantly."""
        if on:
            if not self._forming_available():
                return
            if self._act_draft.isChecked():
                self._act_draft.setChecked(False)      # one formed view at a time (2.3)
            if self._current_view != 1:
                self._switch_view(1)        # `_show_active_3d` forms a cached front itself
            # The formed front is the full posterior: a teaching stage (towers,
            # walls, footing) has no bridge to bend, so forming steps the viewer
            # to the pockets stage first and holds the stage buttons while it
            # is on — clicking Towers under a formed front built a mesh the
            # viewer then did not show.
            if self._stage != "pockets":
                self._stage = "pockets"
                self.view3d.set_stage("pockets")
            self.view3d.set_stage_enabled(False)
            if self.view3d.formed_active:
                pass                        # the view switch above formed it
            elif self._stage_cache.get(self._active_mesh_key()) is None:
                self._start_mesh_build(show_progress=True)   # forms when it lands
            else:
                self._show_formed()
        else:
            self.view3d.show_flat()
            ws = self._active_workspace()
            self.view3d.set_stage_enabled(ws is not None and bool(ws.castle_ready))
        self._sync_forming_panel()

    def _active_forming(self):
        """The active front's forming, as the panel currently has it, with
        the shop's neutral surface (Preferences ▸ Forming wins over a file's
        copy, as in GuildDraw; 2.3)."""
        from guildmodel.core.project.schema import FormingMetadata
        ws = self._active_workspace()
        base = (ws.forming if ws is not None and ws.forming is not None
                else FormingMetadata())
        return self._forming_panel.forming(base).model_copy(
            update={"neutral_fraction": self._forming_setup()["neutral_fraction"]})

    def _forming_setup(self) -> dict:
        """Preferences ▸ Forming, held to its bounds."""
        from guildmodel.core.project.schema import TOOLING_INDEX_RANGE
        raw = self._prefs.get("forming") if isinstance(self._prefs.get("forming"), dict) else {}
        out = dict(prefs_mod.DEFAULTS["forming"])
        for key, lo, hi in (("tooling_index", *TOOLING_INDEX_RANGE),
                            ("sheet_thickness_mm", 1.0, 12.0),
                            ("neutral_fraction", 0.0, 1.0)):
            try:
                out[key] = min(max(float(raw.get(key, out[key])), lo), hi)
            except (TypeError, ValueError):
                pass
        return out

    def _sheet_thickness_mm(self) -> float:
        """The sheet the front is cut from: the blank's thickness."""
        try:
            return float(self.params.castle_params().stock.blank_thickness_mm)
        except Exception:                                    # noqa: BLE001
            return float(self._forming_setup()["sheet_thickness_mm"])

    def _preformed_forming(self):
        """The active front's forming when its blank is pressed first (M25),
        else None: the workers then cut the flat blank as always."""
        ws = self._active_workspace()
        if ws is None or not ws.castle_ready:
            return None
        castle = self.params.castle_params()
        if not getattr(castle.stock, "preformed", False):
            return None
        from guildmodel.core.project.schema import FormingMetadata
        return self._active_forming() if ws.forming is not None else FormingMetadata()

    def _preformed_bridge(self):
        ws = self._active_workspace()
        if ws is None or not ws.castle_ready or ws.partition is None:
            return None
        return self._bridge_geometry()

    def _pressed_blank_mesh(self):
        """The pressed slab as a trimesh, for the 3D view's stock ghost on a
        pre-formed blank (M25); None on a flat one."""
        forming = self._preformed_forming()
        if forming is None or forming.pressed().is_flat:
            return None
        from guildmodel.core.forming import ThermoformMap
        from guildmodel.core.forming.blank import formed_blank_mesh
        castle = self.params.castle_params()
        fmap = ThermoformMap.from_metadata(forming.pressed(), bridge=self._preformed_bridge())
        return formed_blank_mesh(castle.stock, fmap)

    def _bridge_geometry(self):
        """Where the active front's bends live, read off its partition."""
        from guildmodel.core.forming import bridge_geometry
        ws = self._active_workspace()
        return bridge_geometry(ws.partition, ws.lens_od, ws.lens_os)

    def _forming_map(self, mesh, forming):
        """The map for the active front, the length-keeping surface applied
        around it (`neutral_map`; Preferences ▸ Forming, 2.3)."""
        from guildmodel.core.forming import ThermoformMap, neutral_map
        fmap = ThermoformMap.from_metadata(forming, bridge=self._bridge_geometry())
        return neutral_map(fmap, forming, self._sheet_thickness_mm())

    def _formed_source_mesh(self):
        """The flat mesh the warp starts from, and whether it is a stand-in.

        The formed front carries the eyewire groove whenever the panel says
        so, whether or not the cutting model has it on. When the two agree
        the cached full-posterior build is the source; when they disagree a
        base with the override is built once through the ordinary worker
        (`_start_formed_source_build`) and cached until a parameter moves.
        Until that lands, the cached build stands in so the drag never stalls.
        """
        mesh = self._stage_cache.get("pockets")
        castle = self.params.castle_params()
        want = bool(self._forming_panel.groove.isChecked())
        if want == bool(castle.lens_groove.enabled):
            return mesh, False
        if self._formed_source is not None:
            return self._formed_source, False
        return mesh, True

    def _forming_mesh(self, mesh):
        """The flat mesh prepared for forming (`core.forming.tessellate`),
        cached against the very mesh it came from — so a slider tick pays
        for the warp and the normals alone, and a change of the crease
        layout for one re-cut. Whether the mesh is closed (the exact path)
        or a B-Rep tessellation the object sorts out itself."""
        from guildmodel.core.forming import FormingMesh

        if self._forming_mesh_cache is not None and self._forming_mesh_cache[0] is mesh:
            return self._forming_mesh_cache[1]
        fm = FormingMesh(mesh)
        self._forming_mesh_cache = (mesh, fm)
        return fm

    def _show_formed(self, *, quick: bool = False) -> None:
        """Warp the active front and show it. This is the live path: no
        worker, no debounce, no pending flag — under 100 ms end to end on a
        part that takes 240 ms to build (BUILDPLAN §0.4). `quick` is for a
        handle that moves the crease layout: the uncut base, so the drag
        stays live; the release re-cuts."""
        mesh, stand_in = self._formed_source_mesh()
        if mesh is None:
            return
        # The override base is built once per (design, component, invalidation):
        # not during a live drag, which lands a build per tick and would spawn
        # one override build per landing, and not again after it failed for
        # this same state — the log said so once, and a kernel build per
        # slider tick is not a way to say it again.
        if (stand_in and not self._formed_build_busy() and not self._live_preview
                and self._formed_source_failed != self._formed_stamp()):
            self._start_formed_source_build()
        forming = self._active_forming()
        fmap = self._forming_map(mesh, forming)
        try:
            fm = self._forming_mesh(mesh)
            formed = fm.formed(fmap, display=True, quick=quick)
            # the edges by index, warped: the part's own creases and the
            # crease lines; a detector pass on the formed surface found the
            # same set at 51 ms a tick
            edges = (list(fm.formed_edges(fmap, quick=quick))
                     if self._edge_cache.get("pockets") else None)
        except Exception as exc:                                  # noqa: BLE001
            self.append_log(f"[forming] Could not form the front: {exc}")
            return
        self._formed_quick = bool(quick)
        self.view3d.show_formed(formed, edges,
                                badge=self._forming_badge(forming),
                                ghost=self._forming_panel.ghost.isChecked(),
                                normals=formed.vertex_normals)
        readout = self._forming_readout(formed, fmap)
        # The rims are spheres apexed at the lens centers, so between them the
        # surface bends the other way; at a steep base curve that reverse bend
        # can be tighter than the castle is thick, and the map folds there.
        # Said rather than hidden: the readout carries it and the log once.
        thickness = float(mesh.bounds[1][2] - mesh.bounds[0][2])
        fold = fmap.fold_warning(thickness)
        if fold is not None:
            readout += " · ⚠ " + fold
            if getattr(self, "_forming_fold_logged", None) != fold:
                self._forming_fold_logged = fold
                self.append_log(
                    f"[forming] The preview folds through itself at the bridge: {fold}; "
                    "ease the base curve, the face form or the projection.")
        else:
            self._forming_fold_logged = None
        self._forming_panel.set_readout(readout)

    @staticmethod
    def _forming_badge(forming) -> str:
        """FORMED · SBT base 4 · 4.00 D · 164° · +4 mm — the strip label."""
        if forming.is_flat:
            return "FORMED · Flat"
        # the press the combo names; a flat press with a bridge set is "Flat"
        # there too, not "Custom"
        press = (forming.press_preset
                 or ("Flat" if forming.base_curve <= 0.0
                     and forming.face_form_wrap_deg == 0.0 else "Custom")
                 ).split(" / ")[0]
        parts = ["FORMED", press]
        if forming.base_curve > 0:
            parts.append(f"{forming.base_curve:.2f} D")
        parts.append(f"{forming.face_form_deg:.0f}°")
        parts.append(f"{forming.bridge_projection_mm:+.0f} mm")
        return " · ".join(parts)

    @staticmethod
    def _forming_readout(mesh, fmap) -> str:
        lo, hi = mesh.bounds
        s = fmap.bridge_set_mm()
        bridge = (f"bridge {-s:.1f} mm forward" if s < -0.05
                  else f"bridge {s:.1f} mm back" if s > 0.05 else "bridge level")
        out = (f"{hi[0] - lo[0]:.1f} × {hi[1] - lo[1]:.1f} mm · "
               f"{hi[2] - lo[2]:.1f} mm deep · {bridge}")
        apex = abs(fmap.apex_mm())
        if abs(fmap.p) > 0.0 and apex < abs(fmap.p) - 0.05:
            # a die too wide for the gap rests on the V plate's edges before
            # it reaches the projection; say so rather than draw a shallower
            # bump with a deeper number under it
            out += f" · die rests on the V plate at {apex:.1f} mm"
        return out

    def _on_forming_sliding(self) -> None:
        """A Forming handle is moving: re-warp, and nothing else."""
        if self._forming_applies():
            self._show_formed()

    def _on_forming_layout_sliding(self) -> None:
        """A handle that moves the crease layout (gap, angle, offset, blend)
        is moving: re-warp the uncut base so the drag stays live, and let
        the release re-cut."""
        if self._forming_applies():
            self._show_formed(quick=True)

    def _on_forming_layout_released(self) -> None:
        """A layout handle was let go. The settled value, when there is one,
        has already re-cut the front through `_on_forming_changed`; a drag
        that ended where it began settles nothing, and without this the
        uncut base it showed while moving stayed on screen."""
        if self._formed_quick and self._forming_applies():
            self._show_formed()

    def _on_forming_changed(self) -> None:
        """A settled Forming value: it belongs to the component now."""
        ws = self._active_workspace()
        if ws is None:
            return
        forming = self._active_forming()
        if ws.forming != forming:
            ws.forming = forming
            self._mark_dirty()
            self.append_log(
                f"[forming] {forming.press_preset or 'Custom'} — "
                f"base {forming.base_curve:.2f} D (R{forming.base_radius_mm:.0f} mm), "
                f"{forming.face_form_deg:.2f}°, bridge {forming.bridge_projection_mm:+.1f} mm "
                f"over {forming.crease_gap_mm:.1f} mm at {forming.crease_angle_deg:.0f}°"
                + (f", offset {forming.bridge_offset_mm:+.1f} mm"
                   if forming.bridge_offset_mm else "")
                + ("" if forming.formed_groove else ", no groove")
                if not forming.is_flat else "[forming] Flat")
        if self._forming_applies():
            self._show_formed()

    # ------------------------------------------------------------------ press dies (M23)

    def _on_dies_changed(self) -> None:
        """A die parameter moved: it belongs to the component's forming now,
        and the readout follows. Nothing on screen rebuilds: the dies are
        not the model."""
        ws = self._active_workspace()
        if ws is None:
            return
        forming = self._active_forming()
        if ws.forming != forming:
            ws.forming = forming
            self._mark_dirty()
        self._refresh_die_readout()

    def _refresh_die_readout(self) -> None:
        ws = self._active_workspace()
        if ws is None or not ws.castle_ready or ws.partition is None:
            self._forming_panel.set_die_readout("")
            return
        try:
            from guildmodel.core.forming import die_map, forming_readouts
            from guildmodel.core.geometry.heights import zone_heights
            forming = self._active_forming()
            castle = ws.castle_params or self.params.castle_params()
            fmap = die_map(forming, ws.partition, ws.lens_od, ws.lens_os)
            h = zone_heights(ws.partition, castle, None)
            eyewires = [v for k, v in h.items() if k.startswith("eyewire")]
            t = max(eyewires) if eyewires else max(h.values())
            d = forming.dies
            r = forming_readouts(fmap, ws.partition, ws.lens_od, ws.lens_os)
            text = (f"Closed gap {t + d.mat_thickness_mm + d.clearance_mm:.2f} mm "
                    f"(terrace {t:.2f} + mat {d.mat_thickness_mm:g} + {d.clearance_mm:g})")
            if "dbl_flat_mm" in r:
                text += (f" · DBL {r['dbl_flat_mm']:g} → {r['dbl_formed_mm']:g}"
                         f" · PD {r['pd_flat_mm']:g} → {r['pd_formed_mm']:g}")
            text += f" · width {r['width_flat_mm']:g} → {r['width_formed_mm']:g}"
            self._forming_panel.set_die_readout(text)
        except Exception:                                    # noqa: BLE001
            self._forming_panel.set_die_readout("")

    def _write_dies(self, i: int, folder: Path) -> list[Path]:
        """Build component *i*'s dies and write them to `folder`; the
        written paths, or an empty list with the failure reported."""
        from guildmodel.core.forming import build_dies
        from guildmodel.core.model.kernel import to_trimesh
        from guildmodel.core.project.schema import FormingMetadata
        ws = self._workspaces[i]
        if not ws.castle_ready or ws.partition is None:
            return []
        forming = ws.forming if ws.forming is not None else FormingMetadata()
        if i == self._active_ws:
            forming = self._active_forming()
        castle = ws.castle_params or self.params.castle_params()
        try:
            ds = build_dies(ws.partition, castle, forming, ws.lens_od, ws.lens_os)
        except Exception:                                    # noqa: BLE001
            self._report_failure("Die build", "dies", traceback.format_exc())
            return []
        stem = self._export_filenames()[i].replace(".stl", "")
        written = []
        for name, man in ds.parts().items():
            path = folder / f"{stem}_{name}.stl"
            mesh = to_trimesh(man)
            mesh.export(str(path))
            self.append_log(f"[dies] {path.name}: {len(mesh.faces):,} tris, "
                            f"{man.volume():.0f} mm³")
            written.append(path)
        r = ds.report
        cut = ", ".join(f"{c[0]} {c[1]:g} mm" for c in r.get("cutaways", []))
        self.append_log(f"[dies] {ds.label}")
        self.append_log(f"[dies] closed gap {r['closed_gap_mm']:.2f} mm "
                        f"(terrace {r['terrace_mm']:.2f} + mat {r['mat_mm']:g} + "
                        f"{r['clearance_mm']:g}); outer {r['outer_mm'][0]:g} × {r['outer_mm'][1]:g} mm"
                        + (f"; cutaways: {cut}" if cut else "; no cutaways")
                        + (f"; eyewires relieved" if r.get("eyewire_relief") else ""))
        if "dbl_flat_mm" in r:
            self.append_log(f"[dies] flat → formed: DBL {r['dbl_flat_mm']:g} → {r['dbl_formed_mm']:g}, "
                            f"A {r['a_flat_mm']:g} → {r['a_formed_mm']:g}, PD {r['pd_flat_mm']:g} → "
                            f"{r['pd_formed_mm']:g}, width {r['width_flat_mm']:g} → {r['width_formed_mm']:g}")
        return written

    def _write_nests(self, i: int, folder: Path) -> list[Path]:
        """The nest fixture for a pressed blank (M25 §10.2): the post-cut
        dome, cut away under the taller zones, under the slab's back for the
        anterior, cut first (2.0); the pre-cut dies' cup holding it front
        down for the posterior after the flip. Both carry the dowels, so the
        flip registers. Written like the dies. The dome was shaped for a
        carved back and holds the uncut one where it is not cut away
        (BUILDPLAN §11b.3)."""
        from guildmodel.core.forming import build_dies
        from guildmodel.core.model.kernel import to_trimesh
        from guildmodel.core.project.schema import FormingMetadata, PressDieParams
        ws = self._workspaces[i]
        if not ws.castle_ready or ws.partition is None:
            return []
        forming = ws.forming if ws.forming is not None else FormingMetadata()
        if i == self._active_ws:
            forming = self._active_forming()
        castle = ws.castle_params or self.params.castle_params()
        written = []
        try:
            cup = build_dies(ws.partition, castle,
                             forming.model_copy(update={"dies": forming.dies.model_copy(
                                 update={"mode": "pre_cut"})}), ws.lens_od, ws.lens_os)
            dome = build_dies(ws.partition, castle,
                              forming.model_copy(update={"dies": forming.dies.model_copy(
                                  update={"mode": "post_cut"})}), ws.lens_od, ws.lens_os)
        except Exception:                                    # noqa: BLE001
            self._report_failure("Nest build", "nest", traceback.format_exc())
            return []
        stem = self._export_filenames()[i].replace(".stl", "")
        for name, man in (("nest_back_down", dome.posterior), ("nest_front_down", cup.anterior)):
            path = folder / f"{stem}_{name}.stl"
            mesh = to_trimesh(man)
            mesh.export(str(path))
            self.append_log(f"[nest] {path.name}: {len(mesh.faces):,} tris, {man.volume():.0f} mm³")
            written.append(path)
        self.append_log("[nest] the anterior first: the pressed slab back down over the dome; "
                        "the posterior after the flip: front down in the cup, turned about the "
                        "blank's center line on the dowels")
        return written

    def _on_export_nests(self) -> None:
        """Export Nest… (M25): the active front's nest fixture to a folder."""
        self._commit_typed_value()
        i = self._active_ws
        ws = self._workspaces[i] if 0 <= i < len(self._workspaces) else None
        if ws is None or not ws.castle_ready:
            QMessageBox.information(
                self, "Export Nest",
                "The nest is cut to a frame front with its SCULPT zone layout. "
                + self._export_blocked_reason(ws))
            return
        self._sync_active_workspace()
        folder = QFileDialog.getExistingDirectory(
            self, "Export the nest fixture", self._prefs["last_output_dir"] or ".")
        if not folder:
            return
        self._prefs["last_output_dir"] = folder
        prefs_mod.save(self._prefs)
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            written = self._write_nests(i, Path(folder))
        finally:
            QApplication.restoreOverrideCursor()
        if written:
            self.status_lbl.setText(f"Wrote {len(written)} nest file(s) to {folder}")

    def _on_export_dies(self) -> None:
        """Export Dies… (M23): the active front's dies to a folder."""
        self._commit_typed_value()
        i = self._active_ws
        ws = self._workspaces[i] if 0 <= i < len(self._workspaces) else None
        if ws is None or not ws.castle_ready:
            QMessageBox.information(
                self, "Export Dies",
                "The dies are cut to a frame front with its SCULPT zone layout. "
                + self._export_blocked_reason(ws))
            return
        self._sync_active_workspace()
        folder = QFileDialog.getExistingDirectory(
            self, "Export the press dies", self._prefs["last_output_dir"] or ".")
        if not folder:
            return
        self._prefs["last_output_dir"] = folder
        prefs_mod.save(self._prefs)
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            written = self._write_dies(i, Path(folder))
        finally:
            QApplication.restoreOverrideCursor()
        if written:
            self.status_lbl.setText(f"Wrote {len(written)} die file(s) to {folder}")

    def _on_forming_groove(self, _on: bool) -> None:
        """The groove override flipped: the base is rebuilt once with it."""
        self._formed_source = None
        self._formed_gen += 1
        if self._forming_applies():
            self._show_formed()

    def _formed_build_busy(self) -> bool:
        thread = self._formed_thread
        return thread is not None and thread.isRunning()

    # ------------------------------------------------------------ the draft view (2.3)

    def _front_workspace(self):
        """The frame front's workspace, or None."""
        from guildmodel.core.project.schema import ComponentKind
        for ws in self._workspaces:
            if ws.kind == ComponentKind.FRAME_FRONT:
                return ws
        return None

    def _draft_available(self) -> bool:
        """The draft view applies: a castle-ready frame front is active."""
        return self._forming_available()

    def _draft_applies(self) -> bool:
        act = getattr(self, "_act_draft", None)
        return act is not None and act.isChecked() and self._draft_available()

    def _sync_draft_panel(self) -> None:
        panel = getattr(self, "_draft_panel", None)
        if panel is None:
            return
        panel.setVisible(self._draft_applies() and self._current_view == 1)

    def _on_draft_toggled(self, on: bool) -> None:
        """View ▸ Draft (D). On: the assembled, formed frame replaces the flat
        front in the viewer, the front's model built first if it has not
        been; the Draft panel opens under it. Off: the flat model is back."""
        if on:
            front = self._front_workspace()
            if front is None or not front.castle_ready:
                self._act_draft.setChecked(False)
                return
            if self._act_forming.isChecked():
                self._act_forming.setChecked(False)
            if self._active_workspace() is not front:
                self._activate_workspace(self._workspaces.index(front))
            if self._current_view != 1:
                self._switch_view(1)        # `_show_active_3d` assembles a cached front itself
            if self._stage != "pockets":
                self._stage = "pockets"
                self.view3d.set_stage("pockets")
            self.view3d.set_stage_enabled(False)
            self._push_draft_to_panel()
            if self._stage_cache.get(self._active_mesh_key()) is None:
                self._start_mesh_build(show_progress=True)   # assembles when it lands
            else:
                self._show_draft()
        else:
            self.view3d.show_flat()
            ws = self._active_workspace()
            self.view3d.set_stage_enabled(ws is not None and bool(ws.castle_ready))
        self._sync_draft_panel()

    def _push_draft_to_panel(self) -> None:
        """The project's draft and the front's target into the panel, without
        emitting."""
        from guildmodel.core.project.schema import FormingMetadata
        front = self._front_workspace()
        forming = (front.forming if front is not None and front.forming is not None
                   else FormingMetadata())
        temples = self._temple_workspaces()
        tb = temples[0].temple_params.tip_bend if temples and temples[0].temple_params else None
        self._draft_panel.set_draft(self._draft, forming.pantoscopic_tilt_deg, tb)

    def _seed_draft_defaults(self, workspaces) -> None:
        """A new project's draft starts from Preferences ▸ Blueprint: the
        targets, the hinge and the blueprint's page and cells."""
        from guildmodel.gui.widgets.blueprint_widgets import draft_defaults
        from guildmodel.core.project.schema import ComponentKind, DraftParams
        side, splay, hinge, bp = draft_defaults(self._prefs)
        self._draft = DraftParams(splay_deg=splay, hinge=hinge, blueprint=bp)
        for ws in workspaces:
            if ws.kind == ComponentKind.FRAME_FRONT and ws.forming is not None:
                ws.forming = ws.forming.model_copy(update={"pantoscopic_tilt_deg": side})

    def _draft_forming(self):
        """The front's forming for the draft: the Forming panel's values,
        the panel's pantoscopic angle, the shop's neutral surface."""
        forming = self._active_forming()
        return forming.model_copy(update={"pantoscopic_tilt_deg": self._draft_panel.side_target()})

    def _draft_inputs(self, build_if_missing: bool = True):
        """(FrontInput, [TempleInput]) from the workspaces, the dock's live
        values for the active front; None without a front. The front's built
        mesh rides along when it is cached, or is built here unless
        `build_if_missing` is off (the blueprint worker builds its own)."""
        from guildmodel.core.draft import FrontInput, TempleInput
        from guildmodel.core.project.schema import TempleParams
        front = self._front_workspace()
        if front is None or front.outline_poly is None:
            return None, []
        self._sync_active_workspace()
        castle = (self.params.castle_params() if self._active_workspace() is front
                  else front.castle_params) or self.params.castle_params()
        forming = (self._draft_forming() if self._active_workspace() is front
                   else front.forming)
        fi = FrontInput(outline=front.outline_poly, lens_od=front.lens_od,
                        lens_os=front.lens_os, hinge_polys=front.hinge_polys,
                        component_kinds=front.component_kinds, partition=front.partition,
                        castle=castle, forming=forming, boxing=front.boxing,
                        guides=front.guides,
                        job_name=self._source_name.rsplit(".", 1)[0] if self._source_name else "",
                        material=self.params.material_name(),
                        mesh=self._draft_front_mesh(front, build=build_if_missing))
        temples = [TempleInput(kind=ws.kind, outline=ws.outline_poly,
                               hinge_polys=ws.hinge_polys,
                               params=ws.temple_params or TempleParams(), enabled=ws.enabled)
                   for ws in self._temple_workspaces()]
        return fi, temples

    def _draft_front_mesh(self, front, build: bool = True):
        """The front as built, flat, for the blueprint's edges: the cached
        model when the front is active and built, else built here through
        the choke point when `build` (an export is worth the half second);
        None when it cannot be, in which case the views are composed from
        the curves."""
        if self._active_workspace() is front:
            mesh, _stand_in = self._formed_source_mesh()
            if mesh is not None:
                return mesh
        cached = (front.stage_cache or {}).get("pockets")
        if cached is not None:
            return cached
        if not build or not front.castle_ready or front not in self._workspaces:
            return None
        try:
            from guildmodel.gui.mesh_build import build_component_mesh
            spec = dict(self._build_spec(self._workspaces.index(front)))
            spec["stage"] = "pockets"          # the whole posterior, whatever stage is shown
            mesh, _edges, _core = build_component_mesh(
                spec, resolution=self._prefs["preview_resolution_mm"], kernel=self._model_kernel())
            return mesh
        except Exception as exc:                                  # noqa: BLE001
            self.append_log(f"[draft] The front could not be built for the blueprint: {exc}")
            return None

    def _build_draft_assembly(self, with_mesh: bool = True):
        """The assembly of the front and its temples, or None without a
        front; a failure is logged, not raised. `with_mesh` off leaves the
        built front out (the 3D view forms it itself)."""
        from guildmodel.core.draft import build_assembly
        fi, temples = self._draft_inputs(build_if_missing=with_mesh)
        if fi is not None and not with_mesh:
            fi.mesh = None
        if fi is None:
            return None
        try:
            return build_assembly(fi, temples, self._draft)
        except Exception as exc:                                  # noqa: BLE001
            self.append_log(f"[draft] Could not assemble the frame: {exc}")
            return None

    def _show_draft(self, quick: bool = False) -> None:
        """Form the active front, place the temples and show the assembly.
        `quick` is a handle on the move: a married front's trim is drawn
        coarser until the handle is let go."""
        mesh, stand_in = self._formed_source_mesh()
        if mesh is None:
            return
        if (stand_in and not self._formed_build_busy() and not self._live_preview
                and self._formed_source_failed != self._formed_stamp()):
            self._start_formed_source_build()
        forming = self._draft_forming()
        fmap = self._forming_map(mesh, forming)
        asm = self._build_draft_assembly(with_mesh=False)
        try:
            import trimesh
            fm = self._forming_mesh(mesh)
            marriage = asm.marriage if asm is not None else None
            if marriage is not None and marriage.takes_anything:
                # the endpieces trimmed to the temples: the same flat mesh
                # the viewer would form, refined where the trim moves it
                from guildmodel.core.draft.marriage import QUICK_REFINE_MM
                prep = fm.prepared(fmap)
                fine = {"refine_mm": QUICK_REFINE_MM} if quick else {}
                formed = marriage.married_mesh(prep.V[prep.origin], prep.F2, form=fmap, **fine)
            else:
                formed = fm.formed(fmap, display=True)
            parts = [formed] + (asm.temple_meshes() if asm is not None else [])
            scene = trimesh.util.concatenate(parts) if len(parts) > 1 else formed
        except Exception as exc:                                  # noqa: BLE001
            self.append_log(f"[draft] Could not form the front: {exc}")
            return
        self._formed_quick = False
        self.view3d.show_formed(scene, None, badge=self._draft_badge(asm, forming), ghost=False)
        self._draft_panel.set_readouts(asm)
        if asm is not None:
            bad = [c for c in asm.checks if not c.ok]
            self._draft_panel.set_readout(
                self._draft_badge(asm, forming) + (f" · ⚠ {len(bad)} check(s)" if bad else ""))
            for n in asm.notes:
                if getattr(self, "_draft_noted", None) != n:
                    self._draft_noted = n
                    self.append_log(f"[draft] {n}")

    @staticmethod
    def _draft_badge(asm, forming) -> str:
        """DRAFT · panto 8.0° · splay 0.0° · Rivet, 5 barrels — the strip label."""
        parts = ["DRAFT", f"panto {forming.pantoscopic_tilt_deg:.1f}°"]
        if asm is not None:
            parts.append(f"splay {asm.draft.splay_deg:.1f}°")
            if asm.marriage is not None and asm.marriage.takes_anything:
                parts.append("married")
            s = asm.right or asm.left
            if s is not None:
                parts.append(f"{s.hinge.spec.label}, {s.hinge.spec.barrels} barrels")
        return " · ".join(parts)

    def _on_draft_changed(self) -> None:
        """A target, the splay or a hinge field settled: into the project
        and the front's forming, then redraw."""
        self._draft = self._draft_panel.draft(self._draft)
        front = self._front_workspace()
        if front is not None and front.forming is not None:
            front.forming = front.forming.model_copy(
                update={"pantoscopic_tilt_deg": self._draft_panel.side_target()})
        self._mark_dirty()
        if self._draft_applies():
            self._show_draft()

    def _on_draft_sliding(self) -> None:
        if self._draft_applies():
            self._show_draft(quick=True)

    def _on_draft_tip_bend(self) -> None:
        """The panel's tip bend: both temples take it (the dock's Temple tab
        holds one temple's own)."""
        for ws in self._temple_workspaces():
            if ws.temple_params is not None:
                tb = self._draft_panel.tip_bend(ws.temple_params.tip_bend)
                ws.temple_params = ws.temple_params.model_copy(update={"tip_bend": tb})
        self._mark_dirty()
        if self._draft_applies():
            self._show_draft()

    def _on_tip_bend_edited(self) -> None:
        """A tip-bend field on the Temple tab: the readout, the dirty flag;
        the linked temples copy it on the dock's read-back."""
        ws = self._active_workspace()
        if ws is not None:
            self._update_tip_bend_readout(ws, self.params.tip_bend_params())
        self._mark_dirty()

    def _update_tip_bend_readout(self, ws, tb=None) -> None:
        from guildmodel.core.draft import resolve_tip_bend
        tb = tb if tb is not None else (ws.temple_params.tip_bend if ws.temple_params else None)
        if tb is None or ws.outline_poly is None:
            self.params.set_tip_bend_readout("")
            return
        bend = resolve_tip_bend(tb, ws.outline_poly, ws.hinge_polys, ws.kind)
        if bend is None:
            self.params.set_tip_bend_readout("")
        elif bend.out_of_range():
            self.params.set_tip_bend_readout("Out of range: " + bend.out_of_range() + ".")
        elif bend.is_straight:
            self.params.set_tip_bend_readout(f"Straight; overall {bend.overall_mm:.1f} mm.")
        else:
            self.params.set_tip_bend_readout(
                f"Ear point at {bend.length_to_bend_mm:.1f} mm"
                + (" (auto)" if tb.length_to_bend_mm <= 0 else "")
                + f"; drop {bend.drop_mm:.1f} mm; overall {bend.overall_mm:.1f} mm; "
                f"reach {bend.reach_mm:.1f} mm, tip {bend.tip_drop_mm:.1f} mm down.")

    def _on_match_pocket(self) -> None:
        """Set the front's pocket angle so the hinge alone gives the target."""
        asm = self._build_draft_assembly(with_mesh=False)
        if asm is None or not asm.ordered_sides():
            return
        angle = sum(s.floor_angle_for_target for s in asm.ordered_sides()) / len(asm.ordered_sides())
        angle = round(min(max(angle, -15.0), 15.0), 1)
        self.params.set_hinge_pocket_angle(angle)
        self.append_log(f"[draft] Component pocket angle set to {angle:.1f}° so the hinge "
                        f"hangs the temples at {self._draft_panel.side_target():.1f}°.")

    def _on_export_blueprint(self) -> None:
        """File ▸ Export Blueprint… (2.3): the dialog, then the worker, then
        the file or the printer."""
        from guildmodel.gui.blueprint_dialog import BlueprintDialog
        self._commit_typed_value()
        front = self._front_workspace()
        if front is None or not front.castle_ready:
            QMessageBox.information(
                self, "Export Blueprint",
                "The blueprint needs a frame front with its SCULPT zone layout. "
                + self._export_blocked_reason(front))
            return
        asm = self._build_draft_assembly(with_mesh=False)
        if asm is None:
            QMessageBox.information(self, "Export Blueprint",
                                    "The frame could not be assembled; see the log.")
            return
        dlg = BlueprintDialog(self._draft.blueprint, self)
        if dlg.exec() != QDialog.DialogCode.Accepted or not dlg.action:
            return
        settings = dlg.settings()
        # the project keeps the dialog's settings; an export that changed
        # nothing leaves the project clean
        if settings != self._draft.blueprint:
            self._draft = self._draft.model_copy(update={"blueprint": settings})
            self._mark_dirty()
        if dlg.save_defaults:
            self._adopt_blueprint_defaults(settings)
        # the chosen font's average glyph width, for the sheet's layout: a
        # measure of this machine's font, for the worker, not the file
        from guildmodel.gui.draft_render import measure_text_width_em
        composed = settings.model_copy(
            update={"text_width_em": measure_text_width_em(settings.font_family)})
        self._start_blueprint(dlg.action, composed)

    def _start_blueprint(self, action: str, settings) -> None:
        """Compose the blueprint on a worker under the progress dialog; the
        file or the print job follows on the GUI thread when it lands."""
        if self._blueprint_thread is not None and self._blueprint_thread.isRunning():
            QMessageBox.information(self, "Export Blueprint",
                                    "A blueprint is being composed; wait for it to finish.")
            return
        fi, temples = self._draft_inputs(build_if_missing=False)
        if fi is None:
            return
        front = self._front_workspace()
        spec = None
        if fi.mesh is None and front is not None and front in self._workspaces:
            spec = dict(self._build_spec(self._workspaces.index(front)))
            spec["stage"] = "pockets"
        thickness = self._sheet_thickness_mm()
        worker = BlueprintWorker(
            fi, temples, self._draft, settings, build_spec=spec,
            resolution=self._prefs["preview_resolution_mm"], job_name=fi.job_name,
            material=f"{fi.material}, {thickness:g} mm sheet")
        worker.kernel = self._model_kernel()
        self._blueprint_action = action
        self._blueprint_worker = worker
        self._blueprint_thread = QThread()
        worker.moveToThread(self._blueprint_thread)
        self._blueprint_thread.started.connect(worker.run)
        worker.progress.connect(self.append_log)
        worker.stage.connect(self._on_stage)
        worker.finished.connect(self._on_blueprint_finished)
        worker.error.connect(self._on_blueprint_error)
        worker.canceled.connect(self._on_blueprint_canceled)
        for sig in (worker.finished, worker.error, worker.canceled):
            sig.connect(self._blueprint_thread.quit)
        dlg = self._open_progress("Composing the blueprint", "blueprint")
        dlg.canceled.connect(worker.cancel, Qt.ConnectionType.DirectConnection)
        self.status_lbl.setText("Composing the blueprint…")
        self._blueprint_thread.start()

    def _on_blueprint_finished(self, sheets) -> None:
        self._close_progress("blueprint")
        action, self._blueprint_action = self._blueprint_action, None
        worker = self._blueprint_worker
        settings = worker.settings if worker is not None else self._draft.blueprint
        if not sheets or not action:
            return
        self._write_blueprint(action, sheets, settings)

    def _on_blueprint_error(self, tb: str) -> None:
        self._close_progress("blueprint")
        self._blueprint_action = None
        self._report_failure("Blueprint", "blueprint", tb)

    def _on_blueprint_canceled(self) -> None:
        self._close_progress("blueprint")
        self._blueprint_action = None
        self.append_log("[blueprint] Canceled.")
        self.status_lbl.setText("Blueprint canceled")

    def _adopt_blueprint_defaults(self, settings) -> None:
        """Everything in the dialog but this design's name, number, revision,
        approver and date into Preferences ▸ Blueprint: the page, the
        lettering, the colors, the views, the shop's cells, the material,
        the notes and the tolerances."""
        from guildmodel.core.project.schema import BlueprintSettings
        from guildmodel.gui.widgets.blueprint_widgets import sparse_dump
        keep = settings.model_copy(update={"design_name": "", "id_number": "", "issue_date": "",
                                           "approver": "", "revision": BlueprintSettings().revision,
                                           "text_width_em": BlueprintSettings().text_width_em})
        draft = self._prefs.setdefault("draft", {})
        if not isinstance(draft, dict):
            draft = self._prefs["draft"] = {}
        draft["blueprint"] = sparse_dump(keep, BlueprintSettings())
        prefs_mod.save(self._prefs)

    def _write_blueprint(self, action: str, sheets, settings) -> None:
        from guildmodel.core.draft.dxf_out import write_dxf
        from guildmodel.gui.draft_render import (RenderStyle, export_pdf, export_svg,
                                                 print_sheets)
        stem = (self._source_name.rsplit(".", 1)[0] if self._source_name else "frame") + "_blueprint"
        style = RenderStyle.from_settings(settings)
        if action == "print":
            from PySide6.QtPrintSupport import QPrintDialog, QPrinter
            printer = QPrinter(QPrinter.PrinterMode.HighResolution)
            printer.setDocName(stem)
            dlg = QPrintDialog(printer, self)
            dlg.setWindowTitle("Print Blueprint")
            if dlg.exec() != QDialog.DialogCode.Accepted:
                return
            try:
                n = print_sheets(printer, sheets, style=style)
            except OSError as exc:
                QMessageBox.warning(self, "Print Blueprint", str(exc))
                return
            self.append_log(f"[blueprint] Printed {n} sheet(s) to {printer.printerName() or 'PDF'}.")
            self.status_lbl.setText(f"Blueprint printed: {n} sheet(s)")
            return
        suffix = {"pdf": ("PDF files (*.pdf)", ".pdf"), "svg": ("SVG files (*.svg)", ".svg"),
                  "dxf": ("DXF files (*.dxf)", ".dxf")}[action]
        start = str(Path(self._prefs["last_output_dir"] or ".") / (stem + suffix[1]))
        path_str, _ = QFileDialog.getSaveFileName(self, "Export Blueprint", start, suffix[0])
        if not path_str:
            return
        path = Path(path_str)
        self._prefs["last_output_dir"] = str(path.parent)
        prefs_mod.save(self._prefs)
        written = []
        try:
            if action == "pdf":
                export_pdf(path, sheets, style=style)
                written.append(path)
            elif action == "svg":
                # sheet 1 under the chosen name, which the file dialog
                # guarded; the sheets after it beside it
                for sheet in sheets:
                    p = (path if sheet.number == 1
                         else path.with_name(f"{path.stem}_sheet{sheet.number}{path.suffix}"))
                    export_svg(p, sheet, style=style)
                    written.append(p)
            else:
                write_dxf(path, sheets, settings.font_family)
                written.append(path)
        except OSError as exc:
            QMessageBox.warning(self, "Export Blueprint", str(exc))
            return
        names = ", ".join(p.name for p in written)
        clipped = any(getattr(sh, "clipped", False) for sh in sheets)
        if sheets[0].scale < 0.5:
            self.append_log("[blueprint] The views fit this paper at "
                            f"1:{round(1.0 / sheets[0].scale, 2):g}; A3 or tabloid holds them "
                            "at 1:1, and legal does with the hinge detail and the notes off.")
        self.append_log(f"[blueprint] Wrote {names}: {len(sheets)} sheet(s), sheet 1 at "
                        f"1:{1.0 / sheets[0].scale:g}" if sheets[0].scale < 1 else
                        f"[blueprint] Wrote {names}: {len(sheets)} sheet(s), sheet 1 at "
                        f"{sheets[0].scale:g}:1")
        if clipped:
            self.append_log("[blueprint] The 1:1 template is larger than the page and is "
                            "cropped at the margin; a larger paper holds it whole.")
        if any(sh.preform_cut for sh in sheets):
            self.append_log("[blueprint] On this paper the dotted frame before forming runs off "
                            "the sheet at the temple tips; tabloid or A3 holds it whole.")
        self.status_lbl.setText(f"Blueprint written: {names}")

    def _formed_stamp(self) -> tuple:
        """What an override build is *for*: this design, this component, and
        this invalidation of the formed caches. A build that lands with any
        of the three changed is stale — it used to become the base of every
        warp until the next edit, and once put the previous file's front
        under the next file's name."""
        return (getattr(self, "_design_token", 0), self._active_ws,
                getattr(self, "_formed_gen", 0))

    def _start_formed_source_build(self) -> None:
        """Build the base with the groove override, once, off the GUI thread,
        through the same builder every other build uses."""
        castle = self.params.castle_params()
        castle = castle.model_copy(update={
            "lens_groove": castle.lens_groove.model_copy(
                update={"enabled": bool(self._forming_panel.groove.isChecked())})})
        self._formed_source_stamp = self._formed_stamp()
        self._formed_worker = MeshWorker(
            self._partition, castle, hinge_polys=self._hinge_polys,
            stage="pockets", resolution=self._prefs["preview_resolution_mm"],
            kernel=self._model_kernel(), inlay_polys=self._inlay_polys,
            sculpt_sources=self._sculpt_sources())
        self._formed_thread = QThread()
        self._formed_worker.moveToThread(self._formed_thread)
        self._formed_thread.started.connect(self._formed_worker.run)
        self._formed_worker.finished.connect(self._on_formed_source_built)
        self._formed_worker.error.connect(self._on_formed_source_error)
        for sig in (self._formed_worker.finished, self._formed_worker.error,
                    self._formed_worker.canceled):
            sig.connect(self._formed_thread.quit)
        self._formed_thread.start()

    def _on_formed_source_built(self, mesh, _stage: str, _edges=None) -> None:
        if self._formed_source_stamp != self._formed_stamp():
            return                          # for a state that has since moved on
        self._formed_source = mesh
        if self._forming_applies():
            self._show_formed()

    def _on_formed_source_error(self, tb: str) -> None:
        self._formed_source_failed = self._formed_source_stamp
        self.append_log("[forming ERROR] The base with the groove override did not "
                        "build; the cutting model stands in for it until a "
                        "parameter changes.\n" + tb)

    def _formed_export_spec(self, i: int, *, only_if_formed: bool = False):
        """The export build description for component *i*'s formed front, or
        None when it is not a frame front (or, with `only_if_formed`, when
        its forming is flat)."""
        from guildmodel.core.forming import bridge_geometry
        from guildmodel.core.project.schema import FormingMetadata
        from guildmodel.gui.mesh_build import formed_spec

        ws = self._workspaces[i]
        if not ws.castle_ready:
            return None
        forming = ws.forming if ws.forming is not None else FormingMetadata()
        if only_if_formed and forming.is_flat:
            return None
        return formed_spec(self._build_spec(i), forming,
                           bridge=bridge_geometry(ws.partition, ws.lens_od,
                                                  ws.lens_os))

    @staticmethod
    def _merge_saved_forming(drawing, saved):
        """A reopened project's forming over the drawing's (M18).

        The forming values are the maker's and live in the `.gmodel`; the
        two fields that come from the drawing (`apical_radius_mm`,
        `bridge_angle_deg`) were never written by a project before v1.8.0, so
        zeros there mean "not recorded" and the drawing's own values stand.
        """
        if saved is None:
            return drawing
        if drawing is None:
            return saved
        keep = {k: getattr(drawing, k) for k in ("apical_radius_mm",
                                                 "bridge_angle_deg")
                if not getattr(saved, k)}
        return saved.model_copy(update=keep) if keep else saved

    # ------------------------------------------------------------------ other slots

    def _on_fit(self) -> None:
        idx = self.stack.currentIndex()
        if idx == self._worktable_page_index:
            self.bed_canvas.fit_to_view()
        elif idx == 0:
            self.canvas.fit_to_view()
        else:                                  # the unified 3D viewer (model or sim)
            self.view3d._cam_reset()

    def _wire_turntable(self) -> None:
        """Point the viewer's own button back at the Alt+T action.

        The forward direction is bound when the action is created; this is the
        half that needs the viewer to exist, so it runs the moment it does — and
        so does restoring the saved speed, which `_restore_window_state` runs too
        early to do (the toolbar and window state are both built before the
        central stack).
        """
        self.view3d._turn_btn.toggled.connect(self._on_turntable_toggled)
        try:
            self.view3d.set_turntable_speed(
                int(self._prefs.get("turntable_speed",
                                    prefs_mod.DEFAULTS["turntable_speed"])))
        except (TypeError, ValueError):
            pass                      # a hand-edited prefs file keeps the default

    def _on_turntable_toggled(self, on: bool) -> None:
        """Keep the menu action in step when the viewer's own button is clicked.

        One state, two ways in. `QAction.setChecked` does not re-emit when the
        value is unchanged, so this cannot loop back through `set_turntable`.
        """
        if self._act_turntable.isChecked() != bool(on):
            self._act_turntable.setChecked(bool(on))

    def _on_zoom_changed(self, scale: float) -> None:
        self.zoom_label.setText(f"Zoom: {scale:.1f} px/mm")

    # ------------------------------------------------------------------ measure (M7.13)

    def _on_toggle_measure(self, on: bool) -> None:
        """Toggle the 2D measure tool. Turning it on snaps to the component outline
        view first so the maker is actually looking at what they're measuring."""
        if on and self._current_view != 0:
            self._switch_view(0)                  # measure lives on the 2D outline
        self.canvas.set_measure_mode(on)
        self._measure_lbl.setVisible(on)
        if on:
            self._measure_lbl.setText("Measure: click a point")
            self.status_lbl.setText("Measure — click points on the outline; Esc clears")
        else:
            self._measure_lbl.setText("")

    def _on_measure_changed(self, text: str) -> None:
        self._measure_lbl.setText(text)

    # ------------------------------------------------------------ inspector (M7.14)

    def _refresh_inspector(self) -> None:
        """Fold the latest engine checks into the Inspector dock + its title badge.
        Reach/depth are pre-combined in `_diag_reach`; the cut report is the live
        `CutReport` object (or None when superseded by a fresh program)."""
        if not hasattr(self, "_inspector"):
            return
        from guildmodel.core.diagnostics import collect_issues, severity_counts
        if self._on_worktable_tab():               # the bed has its own diagnostics
            issues = collect_issues(
                clearance_violations=self._diag_bed_clearance,
                machine_lint=self._diag_bed_lint,
                z_profiles=self._diag_bed_zprofile,
                collisions=self._diag_bed_collisions,
            )
        else:
            issues = collect_issues(
                reach_warnings=self._diag_reach,
                clearance_violations=self._diag_clearance,
                machine_lint=self._diag_lint,
                cut_report=self._diag_cut_report,
                z_profiles=self._diag_zprofile,
            )
            # The model's own verdict leads the list (BUILDPLAN-NEW UI-0): a
            # broken model makes every downstream check meaningless, so it must
            # not sit below a tool-reach warning.
            verdict = getattr(self, "_mesh_verdict", None)
            if verdict is not None and not verdict.ok:
                from guildmodel.core.diagnostics import Issue
                issues = [Issue("error", "Model", p, ("view", "3d"))
                          for p in verdict.problems] + issues
        self._inspector.set_issues(issues)
        counts = severity_counts(issues)
        n = counts["error"] + counts["warning"]
        self._inspector_dock.setWindowTitle("Inspector" if n == 0 else f"Inspector ({n})")

    def _on_issue_activated(self, target) -> None:
        """Jump to the place an inspector issue points at (best-effort navigation)."""
        if not target:
            return
        kind, ref = target
        if kind == "op" and ref:
            if self._current_view != 0:
                self._switch_view(0)
            self.canvas.set_toolpath_highlight(ref)
            self._toggle_toolpath_dock(True)       # canonical bottom-row arrangement
        elif kind == "view" and ref == "sim":
            self._switch_view(2, run=True)
        elif kind == "collision":
            # open the bed cut sim and scrub to the first fouling position (red tool)
            self._switch_view(2, run=True)
            if not self.view3d.goto_first_collision():
                self.status_lbl.setText("No collision position in the current sim")
        elif kind == "view" and ref == "worktable":
            self._on_show_worktable()

    # ------------------------------------------------------------------ cut simulation

    def _start_component_sim(self, *, generated: bool = False) -> None:
        """Run the active component's cut sim off-thread (driven by the Sim view,
        BUILDPLAN M7.12). The Sim toggle is only enabled when runnable and the view
        is already in sim mode (the caller switched it), so this just starts the work
        and caches + shows the result on finish. ``generated`` is set when the
        program was just generated for it, which is never asked for twice."""
        mode = self._flat_build_mode()
        if mode is None and not self._castle_ready():
            return
        if self._sim_thread is not None and self._sim_thread.isRunning():
            return
        self.view3d.clear_sim()                   # no stale block while this runs
        self.status_lbl.setText("Simulating cut…")
        self.append_log(f"[sim] Simulating the machined result ({mode or 'frame'})…")

        res = self._prefs["preview_resolution_mm"]
        # The simulation simulates the posted program (M21 §6.5): the stored
        # one when it is fresh, read at the posting grid; otherwise the program
        # is generated first and the simulation follows, as the bed's does.
        key = {"temple": "temple_cut.nc", "block": "base_curve_block.nc"}.get(
            mode, "posterior_cut.nc")
        program = self._last_programs.get(key) if self._program_fresh else None
        anterior = None
        if mode is None and self._program_fresh:
            # a two-sided job's programs: two files, or one with the flip (2.0)
            program, anterior = frame_programs(self._last_programs)
        elif mode == "temple" and self._program_fresh:
            # a temple's likewise (2.1): temple_two_sided_cut.nc held no
            # temple_cut.nc, and the simulation found nothing to simulate
            program, anterior = temple_programs(self._last_programs)
        setup_a = (next((st for st in (self._last_setup or {}).get("setups") or []
                         if isinstance(st, dict) and st.get("side") == "anterior"), None)
                   if anterior else None)
        if program is None and self._outline_poly is not None:
            if generated:
                self.append_log(f"[sim] The generated program has no {key}; "
                                "nothing to simulate.")
                self.status_lbl.setText("Nothing to simulate")
                return
            self.append_log("[sim] No fresh program — generating it first.")
            self._on_generate(then=lambda: self._start_component_sim(generated=True))
            return
        # The sim must simulate the program the tab posts, overrides and all (M16).
        cam = self.params.effective_cam_params()
        mat = self.params.effective_material_name()
        if mode == "temple":
            self._sim_worker = FlatSimWorker(
                "temple", outline=self._outline_poly, temple=self.params.temple_params(),
                hinge_polys=self._hinge_polys, engraving=self._engraving_curves,
                graphics=self._engraving_graphics, inlay_polys=self._inlay_polys,
                cam_params=cam, material_name=mat, resolution=res, program_text=program,
                sculpt_sources=self._sculpt_sources(),
                anterior_program_text=anterior if program else None,
                anterior_setup=setup_a)
        elif mode == "block":
            self._sim_worker = FlatSimWorker(
                "block", lens=self._lens_od, block=self.params.block_params(),
                cam_params=cam, material_name=mat, resolution=res, program_text=program)
        else:
            self._sim_worker = SimWorker(
                self._partition, self.params.castle_params(), cam_params=cam,
                hinge_polys=self._hinge_polys, material_name=mat, resolution=res,
                inlay_polys=self._inlay_polys, program_text=program,
                sculpt_sources=self._sculpt_sources(),
                anterior_program_text=anterior if program else None,
                anterior_setup=setup_a,
                forming=self._preformed_forming(), bridge=self._preformed_bridge())
        self._sim_worker.kernel = self._model_kernel()
        self._stamp_job(self._sim_worker)
        self._sim_thread = QThread()
        self._sim_worker.moveToThread(self._sim_thread)
        self._sim_thread.started.connect(self._sim_worker.run)
        self._sim_worker.progress.connect(self.append_log)
        self._sim_worker.finished.connect(self._on_sim_finished)
        self._sim_worker.error.connect(self._on_sim_error)
        self._sim_worker.canceled.connect(self._on_sim_canceled)
        self._sim_worker.finished.connect(self._sim_thread.quit)
        self._sim_worker.error.connect(self._sim_thread.quit)
        self._sim_worker.canceled.connect(self._sim_thread.quit)

        dlg = self._open_progress("Simulating cut", "sim")
        self._sim_worker.stage.connect(self._on_stage)
        dlg.canceled.connect(self._sim_worker.cancel, Qt.ConnectionType.DirectConnection)
        self._sim_thread.start()

    def _on_sim_finished(self, report, lines, plan=None) -> None:
        self._close_progress("sim")
        if not self._job_is_on_screen(self._sim_worker):
            self.append_log("[sim] Dropped a simulation of a part no longer on screen.")
            self.status_lbl.setText("Simulation dropped")
            return
        self._active_sim_report = report          # cache for instant Sim re-toggle (M7.12)
        self._active_sim_removal = plan
        self._diag_cut_report = report            # feed cut completeness/gouge to M7.14
        self._refresh_inspector()
        self._update_sim_panel()                  # fill the dock's Simulation verdict
        self.view3d.show_report(report)           # badge + (bed) floor sheet fallback
        self.view3d.set_plan(plan)                # volumetric block, carved along the path
        self._update_view_toggles()
        for line in lines:
            self.append_log("[sim] " + line)
        self.status_lbl.setText(
            "Tool meets stock — see the log" if getattr(report, "faults", ()) else {
                "ok": "Cut verified — surface fully reached",
                "warn": "Cut simulated — review the flagged regions",
                "fail": "Cut incomplete — see the flagged regions",
            }.get(report.status(), "Cut simulated"))
        # Keep a serializable summary for the .gmodel (no numpy masks).
        c, g = report.completeness, report.gouge
        self._last_report = {
            "status": report.status(),
            "uncut_fraction": round(c.uncut_fraction, 5),
            "max_excess_mm": round(c.max_excess_mm, 3),
            "gouge_cells": g.gouge_cells,
            "gouge_max_mm": round(g.max_depth_mm, 3),
            "summary": lines,
        }
        if self._project_path is not None:
            if not self._save_gmodel_to(self._project_path, announce=False):
                self._mark_dirty()

    def _on_sim_error(self, tb: str) -> None:
        self._close_progress("sim")
        self._report_failure("Simulation", "sim", tb)
        self._update_view_toggles()

    def _on_sim_canceled(self) -> None:
        self._close_progress("sim")
        self.append_log("[sim] Canceled.")
        self.status_lbl.setText("Simulation canceled")
        self._update_view_toggles()

    def _on_generate(self, _checked: bool = False, *, then=None) -> None:
        """Generate the active component's program. ``then`` runs once it is
        stored (the simulation that asked for it, M21)."""
        self._commit_typed_value()
        if self._gcode_thread is not None and self._gcode_thread.isRunning():
            return                            # a G-code job is already in flight
        self._gcode_then = then
        if self._outline_poly is None:
            QMessageBox.warning(
                self,
                "No frame outline",
                "Load a DXF with an OUTLINE layer before generating G-code.",
            )
            return

        params = self._collect_gcode_params()
        self._maybe_write_back_material()
        self._maybe_write_back_tool_feeds()

        self._act_gcode.setEnabled(False)
        self.append_log("[gcode] Generating — the program is stored in the project.")

        self._gcode_worker = GCodeWorker(
            outline=self._outline_poly,
            castle=self.params.castle_params(),
            params=params,
            partition=self._partition,
            hinge_polys=self._hinge_polys,
            inlay_polys=self._inlay_polys,                   # the seats (§8a)
            sculpt_sources=self._sculpt_sources(),           # the sculpts (M22)
            forming=self._preformed_forming(),               # a pressed blank (M25)
            bridge=self._preformed_bridge(),
            cam_params=self.params.effective_cam_params(),   # per-component CAM (M16)
            engraving=self._engraving_curves,
            graphics=self._engraving_graphics,
            temple=self.params.temple_params(),
            is_temple=self._is_temple,
        )
        self._gcode_worker.kernel = self._model_kernel()
        self._stamp_job(self._gcode_worker)
        self._gcode_thread = QThread()
        self._gcode_worker.moveToThread(self._gcode_thread)
        self._gcode_thread.started.connect(self._gcode_worker.run)
        self._gcode_worker.progress.connect(self.append_log)
        self._gcode_worker.finished.connect(self._on_gcode_finished)
        self._gcode_worker.error.connect(self._on_gcode_error)
        self._gcode_worker.canceled.connect(self._on_gcode_canceled)
        self._gcode_worker.finished.connect(self._gcode_thread.quit)
        self._gcode_worker.error.connect(self._gcode_thread.quit)
        self._gcode_worker.canceled.connect(self._gcode_thread.quit)

        dlg = self._open_progress("Generating G-code", "gcode")
        self._gcode_worker.stage.connect(self._on_stage)
        dlg.canceled.connect(self._gcode_worker.cancel, Qt.ConnectionType.DirectConnection)
        self._gcode_thread.start()

    def _on_generate_block(self) -> None:
        """Generate the base-curve forming block from the loaded frame's lens
        interior (BUILDPLAN M6.4) — its own program, folded into the .gmodel."""
        self._commit_typed_value()
        if self._gcode_thread is not None and self._gcode_thread.isRunning():
            return                            # a G-code job is already in flight
        from guildmodel.core.project.schema import ComponentKind
        active = self._active_workspace()
        blocks = sorted((w for w in self._workspaces if w.kind in (
            ComponentKind.BASE_CURVE_RIGHT, ComponentKind.BASE_CURVE_LEFT)),
            key=lambda w: w.kind != ComponentKind.BASE_CURVE_RIGHT)
        if blocks and active not in blocks:
            # The block has a tab of its own, with its own program zero,
            # material and settings: it is posted there. From the Front tab
            # it replaced the front's program and took the front's datum
            # (the 2.0 bug hunt).
            self._activate_workspace(self._workspaces.index(blocks[0]))
        if self._lens_od is None:
            QMessageBox.warning(
                self, "No lens",
                "Load a frame DXF with a LENS layer before generating a "
                "base-curve forming block.")
            return
        self._act_block.setEnabled(False)
        self.append_log("[gcode] Generating the base-curve forming block from the lens interior.")

        # The block's own CAM from whichever tab is open: its overrides, not the
        # open tab's, and its own material's feeds, not the project material's
        # Cut row (`cam_params_for`).
        block = self.params.block_params()
        worker = GCodeWorker(
            outline=self._outline_poly, castle=self.params.castle_params(),
            params=self._collect_gcode_params(),
            cam_params=self.params.cam_params_for(
                block.material, self._block_component_overrides()))
        worker.block_lens = self._lens_od
        worker.block = block
        worker.is_block = True
        worker.kernel = self._model_kernel()
        self._stamp_job(worker)
        self._gcode_worker = worker

        self._gcode_thread = QThread()
        worker.moveToThread(self._gcode_thread)
        self._gcode_thread.started.connect(worker.run)
        worker.progress.connect(self.append_log)
        worker.finished.connect(self._on_gcode_finished)
        worker.error.connect(self._on_gcode_error)
        worker.canceled.connect(self._on_gcode_canceled)
        worker.finished.connect(self._gcode_thread.quit)
        worker.error.connect(self._gcode_thread.quit)
        worker.canceled.connect(self._gcode_thread.quit)

        dlg = self._open_progress("Generating base-curve block", "gcode")
        worker.stage.connect(self._on_stage)
        dlg.canceled.connect(worker.cancel, Qt.ConnectionType.DirectConnection)
        self._gcode_thread.start()

    def _block_component_overrides(self):
        """The base-curve block component's own CAM overrides (its material,
        typically acetal), from its workspace; the panel's when it is the
        active tab; None when the project has no block component."""
        from guildmodel.core.project.schema import ComponentKind
        kinds = (ComponentKind.BASE_CURVE_RIGHT, ComponentKind.BASE_CURVE_LEFT)
        for ws in self._workspaces:
            if ws.kind in kinds:
                if ws is self._active_workspace():
                    return self.params.cam_overrides()
                return ws.cam_overrides
        return None

    def _collect_gcode_params(self) -> dict:
        """What the no-SCULPT profile fallback cuts with: the Machine tab's
        default tool, the Cut tab's through-cut depth per pass and the Holding
        group (2026-11-02; it had a group of controls of its own before)."""
        p = self.params
        holding = p.holding_params()
        tabs = holding.tabs_on()
        return {
            "profile_tool_name": p.cam_tool.currentText(),
            "material_name":     p.effective_material_name(),   # per-component (M16)
            "stock_thickness":   p.blank_thickness.value(),
            "onion_skin":        p.onion_skin.value(),
            "stepdown_profile":  p.contour_stepdown.value(),
            "tab_count":         holding.tab_count if tabs else 0,
            "tab_width":         holding.tab_width_mm,
            "tab_height":        holding.tab_height_mm,
        }

    def _maybe_write_back_material(self) -> None:
        """If the CAM tab's feeds/speeds/stepover/stepdown differ from the
        selected material's stored defaults, offer to save them back."""
        from guildmodel.gui import material_store
        name = self.params.material_name()
        values = self.params.current_material_values()
        changed = material_store.changed_keys(name, values)
        if not changed:
            return
        labels = {
            "spindle_rpm": "spindle", "feed_rate_mmpm": "feed",
            "plunge_rate_mmpm": "plunge", "relief_stepover_mm": "stepover",
            "contour_stepdown_mm": "stepdown", "rough_axial_stock_mm": "rough stock",
        }
        what = ", ".join(labels.get(k, k) for k in changed)
        if not self._prefs.get("prompt_material_writeback", True):
            return
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Question)
        box.setWindowTitle("Update material defaults?")
        box.setText(f"You changed {what} from the “{name}” defaults.")
        box.setInformativeText(f"Save these as the new defaults for {name}?")
        box.setStandardButtons(
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
        box.setDefaultButton(QMessageBox.StandardButton.No)
        cb = QCheckBox("Don't ask again")
        box.setCheckBox(cb)
        resp = box.exec()
        if cb.isChecked():
            # Turned back on under Preferences ▸ General ▸ Prompts; the Materials
            # tab still edits the defaults by hand.
            self._prefs["prompt_material_writeback"] = False
            prefs_mod.save(self._prefs)
        if resp == QMessageBox.StandardButton.Yes:
            material_store.save_override(name, values)
            self.append_log(f"[material] Saved new {name} defaults: {what}.")

    def _maybe_write_back_tool_feeds(self) -> None:
        """On Generate, offer to save this project's per-tool feeds — the Cut
        tab's rows — to the tool library where they differ from it, for the
        tools this component's program uses (2026-09-27).

        Once per distinct set of departures: No, and generating again with the
        same values, asks nothing more. "Don't ask again" clears
        `prompt_tool_feeds_writeback`, which Preferences ▸ General ▸ Prompts
        turns back on. The project keeps its own values either way, so it still
        describes itself on a machine whose library never saw them."""
        if not self._prefs.get("prompt_tool_feeds_writeback", True):
            return
        from guildmodel.gui import tool_store
        cam = self.params.cam_params()
        if not cam.tool_feeds:
            return
        deps = {}
        for name, _ops in self.params.tools_for_active_component():
            if name in cam.tool_feeds:
                d = tool_store.feed_departures(name, cam.tool_feeds[name])
                if d:
                    deps[name] = d
        if not deps:
            return
        key = tuple(sorted((name, tuple(sorted(vals.items()))) for name, vals in deps.items()))
        if key == getattr(self, "_tool_feeds_offered", None):
            return
        labels = {"feed_rate_mmpm": "feed", "plunge_rate_mmpm": "plunge",
                  "spindle_rpm": "spindle"}
        lines = ["\u2022 " + name + ": "
                 + ", ".join(f"{labels[f]} {v:g}" for f, v in vals.items())
                 for name, vals in deps.items()]
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Question)
        box.setWindowTitle("Update tool library?")
        box.setText("This project's feeds for "
                    + (f"{len(deps)} tools" if len(deps) > 1 else "one tool")
                    + " differ from your tool library.")
        box.setInformativeText(
            "\n".join(lines)
            + "\n\nSave them as the library's own feeds for "
            + ("these tools" if len(deps) > 1 else "this tool")
            + "? (Preferences \u25b8 Tools)")
        box.setStandardButtons(
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
        box.setDefaultButton(QMessageBox.StandardButton.No)
        cb = QCheckBox("Don't ask again")
        box.setCheckBox(cb)
        resp = box.exec()
        self._tool_feeds_offered = key
        if cb.isChecked():
            self._prefs["prompt_tool_feeds_writeback"] = False
            prefs_mod.save(self._prefs)
        if resp == QMessageBox.StandardButton.Yes:
            for name, vals in deps.items():
                try:
                    tool_store.save_feeds(name, vals)
                    self.append_log(f"[tools] {name}: library feeds updated ("
                                    + ", ".join(f"{labels[f]} {v:g}" for f, v in vals.items())
                                    + ").")
                except Exception:
                    self.append_log(f"[tools] could not update {name}:\n"
                                    + traceback.format_exc())
            self.params.refresh_tool_lists()    # the rows and combos re-read the library
            self.status_lbl.setText("Tool library updated")

    # -------------------------------------------------- toolpath overlay (M7.11)

    def _show_toolpath_overlay(self, overlay: list, rows: list) -> None:
        """Color the program's ops, draw them over the 2D design, and fill the
        toolpath inspector (BUILDPLAN M7.11)."""
        colors = theme.toolpath_colors()
        for i, op in enumerate(overlay):
            op["color"] = colors[i % len(colors)]
        self.canvas.set_toolpaths(overlay)
        self._populate_toolpath_inspector(rows, overlay)
        self._toggle_toolpath_dock(True)           # canonical bottom-row arrangement
        if self._act_toolpaths is not None:
            self._act_toolpaths.setChecked(True)
        self._switch_view(0)                       # 2D outline so the paths show

    def _populate_toolpath_inspector(self, rows: list, overlay: list) -> None:
        tool_by = {op["name"]: op.get("tool", "") for op in overlay}
        color_by = {op["name"]: op.get("color", "") for op in overlay}
        t = self._toolpath_table
        t.blockSignals(True)
        t.setRowCount(len(rows))
        total_len = total_min = 0.0
        for r, row in enumerate(rows):
            name = row["name"]
            op_item = QTableWidgetItem(name)
            op_item.setFlags(Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsEnabled
                             | Qt.ItemFlag.ItemIsSelectable)
            op_item.setCheckState(Qt.CheckState.Checked)
            op_item.setData(Qt.ItemDataRole.UserRole, name)
            if color_by.get(name):
                op_item.setForeground(QColor(color_by[name]))
            t.setItem(r, 0, op_item)
            t.setItem(r, 1, QTableWidgetItem(tool_by.get(name) or "—"))
            t.setItem(r, 2, QTableWidgetItem(f"{row['floor_z_mm']:.2f} mm"))
            total_len += row["cut_length_mm"]
            t.setItem(r, 3, QTableWidgetItem(f"{row['cut_length_mm'] / 1000.0:.2f} m"))
            if "est_minutes" in row:
                total_min += row["est_minutes"]
                t.setItem(r, 4, QTableWidgetItem(f"{row['est_minutes']:.1f} min"))
            else:
                t.setItem(r, 4, QTableWidgetItem("—"))
            for c in (2, 3, 4):
                t.item(r, c).setTextAlignment(
                    Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        t.blockSignals(False)
        t.resizeColumnsToContents()
        self._toolpath_dock.setWindowTitle(
            f"Toolpaths — {len(rows)} ops · {total_len / 1000.0:.2f} m · "
            f"{total_min:.1f} min")

    def _recolor_toolpath_table(self, color_by: dict[str, str]) -> None:
        """Follow a toolpath-palette change onto the inspector's op names
        (Preferences ▸ Appearance); no-op while no program is shown."""
        t = getattr(self, "_toolpath_table", None)
        if t is None or not color_by:
            return
        for r in range(t.rowCount()):
            it = t.item(r, 0)
            name = it.data(Qt.ItemDataRole.UserRole) if it else None
            if name and color_by.get(name):
                it.setForeground(QColor(color_by[name]))

    def _on_toolpath_item_changed(self, item) -> None:
        if item.column() != 0:
            return
        name = item.data(Qt.ItemDataRole.UserRole)
        if name is not None:
            self.canvas.set_toolpath_visible(
                name, item.checkState() == Qt.CheckState.Checked)

    def _on_toolpath_selection(self) -> None:
        items = self._toolpath_table.selectedItems()
        name = None
        if items:
            cell = self._toolpath_table.item(items[0].row(), 0)
            name = cell.data(Qt.ItemDataRole.UserRole) if cell else None
        self.canvas.set_toolpath_highlight(name)

    def _on_playback_step(self, op_index: int, label: str) -> None:
        """Sync the M7.11 toolpath inspector to the scrubber cursor (M7.12): when
        the Toolpaths table lists the op now being cut, select its row (which
        highlights it on the 2D overlay). Best-effort — the table is only populated
        after Generate, so a sim-only session simply shows the viewer's step label."""
        t = getattr(self, "_toolpath_table", None)
        if t is None or t.rowCount() == 0:
            return
        selected_rows = {i.row() for i in t.selectedItems()}
        for r in range(t.rowCount()):
            cell = t.item(r, 0)
            if cell is not None and cell.data(Qt.ItemDataRole.UserRole) == label:
                if r not in selected_rows:
                    t.selectRow(r)
                return

    def _on_collision_paused(self, frame: int) -> None:
        """Bed playback hit a hold-down — it paused on the collision frame; warn the
        maker (BUILDPLAN M7.12.3). Resuming plays through the rest of this run."""
        label = ""
        if self._bed_removal is not None:
            label = self._bed_removal.label_at(frame)
        self.status_lbl.setText("Cut paused — hold-down collision")
        # Defer the modal out of the play-timer/signal callback — a QMessageBox shown
        # from inside a timer tick can be swallowed (so it never appeared).
        QTimer.singleShot(0, lambda: QMessageBox.warning(
            self, "Hold-down collision",
            "The tool or its holder reaches a hold-down at this point in the cut "
            f"({label}) — the simulation paused here (the tool is red).\n\n"
            "Reposition the part on the bed, raise the hold-down height if it's set "
            "too low, or adjust the toolpath before cutting. Press play to continue."))

    def _clear_toolpath_overlay(self) -> None:
        """Drop the 2D toolpath overlay + inspector (a new component or a stale
        program)."""
        self.canvas.clear_toolpaths()
        self._toolpath_table.blockSignals(True)
        self._toolpath_table.setRowCount(0)
        self._toolpath_table.blockSignals(False)
        self._toolpath_dock.setWindowTitle("Toolpaths")

    def _on_gcode_finished(self, summary: str, rows) -> None:
        self._close_progress("gcode")
        self.append_log("[gcode] Done.")
        self._act_gcode.setEnabled(True)
        self._act_block.setEnabled(self._lens_od is not None)
        w = self._gcode_worker
        if not self._job_is_on_screen(w):
            self._gcode_then = None
            self._file_offscreen_program(w)
            return
        self.status_lbl.setText("G-code ready")
        # Capture the program + setup for the .gmodel container (M5.1). A new
        # program supersedes any stale cut report.
        active = self._active_workspace()
        beside = (w is not None and getattr(w, "is_block", False) and self._last_programs
                  and not (active is not None and self._is_block_workspace(active)))
        if w is not None and getattr(w, "programs", None):
            if beside:
                # A drawing with no block tab (a DXF): the block's program
                # joins the front's, which it used to replace.
                self._last_programs = {**self._last_programs, **w.programs}
            else:
                self._last_programs = w.programs
                self._last_setup = w.setup_dict
                self._last_machine = w.machine_dump
                self._last_report = None
                self._program_fresh = self._job_is_fresh(w)
            self._act_export_nc.setEnabled(True)
            # If a project file is open, fold the new program straight into it.
            if self._project_path is not None:
                if self._save_gmodel_to(self._project_path, announce=False):
                    self.append_log(f"[project] Updated {self._project_path.name} with the new program.")
                else:
                    self._mark_dirty()   # held in memory; the title says so
            else:
                self._mark_dirty()   # program held in memory until Save Project
        # Fold this program's checks into the Inspector (M7.14). A fresh program
        # supersedes any prior cut report, so clear it until the sim re-runs.
        if w is not None:
            # a block beside the front's program adds its checks to the front's
            def fold(old, new):
                return (list(old) if beside else []) + list(new)
            self._diag_reach = fold(self._diag_reach, getattr(w, "reach_warnings", []))
            self._diag_clearance = fold(self._diag_clearance,
                                        getattr(w, "clearance_violations", []))
            self._diag_lint = fold(self._diag_lint, getattr(w, "machine_warnings", []))
            self._diag_zprofile = fold(self._diag_zprofile, getattr(w, "z_profiles", []))
            if not beside:
                self._diag_cut_report = None
            self._refresh_inspector()
        # Draw the toolpaths over the 2D design + fill the inspector (M7.11); the
        # worktable bed has its own render, so only per-component programs overlay.
        overlay = (getattr(w, "op_overlay", None)
                   if w is not None and not beside else None)
        if overlay:
            self._show_toolpath_overlay(overlay, rows)
        then, self._gcode_then = getattr(self, "_gcode_then", None), None
        if then is not None:
            # a simulation asked for the program: it follows, without the sheet
            QTimer.singleShot(0, then)
        elif rows:
            OpSummaryDialog(rows, summary, self).exec()
        else:
            QMessageBox.information(self, "G-code generated", summary)

    def _on_gcode_error(self, tb: str) -> None:
        self._close_progress("gcode")
        self._gcode_then = None
        self._report_failure("G-code generation", "gcode", tb)
        self._act_gcode.setEnabled(True)
        self._act_block.setEnabled(self._lens_od is not None)

    def _on_gcode_canceled(self) -> None:
        self._close_progress("gcode")
        self._gcode_then = None
        self.append_log("[gcode] Canceled.")
        self._act_gcode.setEnabled(True)
        self._act_block.setEnabled(self._lens_od is not None)
        self.status_lbl.setText("G-code canceled")

    def _z_profile_hold(self, what: str) -> bool:
        """Ask before a program with a flagged Z profile leaves the app (M-Z1).

        **A confirmation and not a refusal, settled deliberately** *(2026-08-15)*
        — the question was put and answered: a maker needs the result for test
        cuts and for edge cases we have not thought of, so a warning is enough
        and clicking past it must stay possible. Do not promote this to a hard
        block. What it removes is the failure mode this whole investigation came
        from: a program leaving here with nobody having looked at the number.
        Returns True when the caller should stop.
        """
        profs = list(getattr(self, "_diag_zprofile", []))
        if self._on_worktable_tab():
            profs = list(getattr(self, "_diag_bed_zprofile", []))
        bad = [pr for pr in profs if pr.severity() == "error"]
        if not bad:
            return False
        detail = "\n".join(f"  \u2022 {pr.message()}" for pr in bad)
        ans = QMessageBox.warning(
            self, f"Z profile \u2014 {what}?",
            f"This program reverses Z under load harder than the guard allows:\n\n"
            f"{detail}\n\n"
            "A Z axis reversing at cutting feed is hard on the machine and can "
            "leave witness marks. Review the toolpath before running it.",
            QMessageBox.StandardButton.Cancel | QMessageBox.StandardButton.Ok,
            QMessageBox.StandardButton.Cancel)
        return ans != QMessageBox.StandardButton.Ok

    def _on_export_nc(self) -> None:
        """Write the generated program(s) to standalone .nc file(s) on demand
        (the program lives in the project by default; this is the opt-in loose
        export, mirroring Export STL)."""
        self._commit_typed_value()
        # From the Worktable tab the bed's own program is what is exported (M20).
        programs = (self._wt_programs if self._on_worktable_tab() and self._wt_programs
                    else self._last_programs)
        if not programs:
            QMessageBox.information(
                self, "Export G-code",
                "Generate G-code first (Ctrl+G) — then export it to a .nc file.",
            )
            return
        if programs is self._last_programs and not self._program_fresh:
            # A confirmation and not a refusal, as the Z profile's is: the
            # maker may want the older program, but not without knowing.
            ans = QMessageBox.warning(
                self, "Export G-code \u2014 an older program?",
                "The design or its CAM settings changed after this program was "
                "generated, so it does not cut what the tabs now show. Generate "
                "it again (Ctrl+G) to export the current one.",
                QMessageBox.StandardButton.Cancel | QMessageBox.StandardButton.Ok,
                QMessageBox.StandardButton.Cancel)
            if ans != QMessageBox.StandardButton.Ok:
                return
        if self._z_profile_hold("export anyway"):
            return
        base = Path(self._prefs["last_output_dir"] or ".")
        if len(programs) == 1:
            name, text = next(iter(programs.items()))
            path_str, _ = QFileDialog.getSaveFileName(
                self, "Export G-code", str(base / name), "G-code (*.nc);;All files (*)"
            )
            if not path_str:
                return
            out = Path(path_str)
            try:
                out.write_text(text, encoding="utf-8")
            except OSError as exc:
                QMessageBox.critical(self, "Export failed", str(exc))
                return
            self._prefs["last_output_dir"] = str(out.parent)
            written = [out]
        else:
            # Multiple programs (a two-sided job's two files): pick a folder.
            d = QFileDialog.getExistingDirectory(
                self, "Export G-code — choose folder", str(base)
            )
            if not d:
                return
            written = []
            try:
                for name, text in programs.items():
                    p = Path(d) / name
                    p.write_text(text, encoding="utf-8")
                    written.append(p)
            except OSError as exc:
                QMessageBox.critical(self, "Export failed", str(exc))
                return
            self._prefs["last_output_dir"] = d
        prefs_mod.save(self._prefs)
        for p in written:
            self.append_log(f"[export] Wrote {p}")
        self.status_lbl.setText(
            f"G-code exported — {written[0].name}"
            + (f" (+{len(written) - 1} more)" if len(written) > 1 else "")
        )

    @staticmethod
    def _export_blocked_reason(ws) -> str:
        """Why *this* component cannot be exported, in terms that apply to it.

        The SCULPT-zone hint is only ever true of a frame front. A base-curve
        template is a single LENS curve with no OUTLINE and no SCULPT layer by
        definition, so showing it that message told the maker to go and draw
        five section cuts that the component would never have — an instruction
        that could not be followed, on a part whose 3D preview was working. That
        is how "cannot export a base-curve template" read as a drawing problem.
        """
        from guildmodel.core.project.schema import ComponentKind

        if ws is None:
            return "Open a drawing or a project first."
        if ws.kind == ComponentKind.FRAME_FRONT:
            # Name what is actually absent. "Draw the SCULPT zones" is the usual
            # answer but not always the true one: a drawing can have all five
            # section cuts and no OUTLINE at all, and telling its maker to draw
            # the zones again would send them to the one layer that is fine.
            missing = []
            if ws.outline_poly is None:
                missing.append("an OUTLINE")
            if ws.lens_od is None and ws.lens_os is None:
                missing.append("a LENS curve (two for a pair, one for a monocle)")
            if not ws.layers.get("SCULPT"):
                missing.append("a SCULPT zone layout (5 section cuts per side)")
            if missing:
                return ("This frame front is missing " + ", ".join(missing)
                        + ". Draw it in GuildDraw and re-export.")
            if ws.lens_outside:
                return ("A LENS curve lies outside every OUTLINE body, or crosses its "
                        "edge, so it would never be cut. Draw each lens inside its "
                        "rim in GuildDraw and re-export.")
            if getattr(ws, "extra_lenses", 0):
                return (f"The front has {ws.extra_lenses + 2} LENS curves; it holds two, "
                        "a monocle one. Delete the extra ones in GuildDraw and re-export.")
            if getattr(ws, "half_drawn", False):
                return ("One lens in an outline drawn for two: the other eye would be "
                        "cut solid. Draw the second lens, or bake the Ghost with Mirror, "
                        "in GuildDraw and re-export.")
            if getattr(ws, "one_eye", False):
                return ("Both lenses are on one eye: the other eye would be cut solid. "
                        "Delete the extra lens in GuildDraw, draw the other eye's or "
                        "bake it with Mirror, and re-export.")
            if getattr(ws, "empty_rims", 0):
                return ("A rim is drawn without its lens. Draw the lens, or bake the "
                        "other rim's with Mirror, in GuildDraw and re-export.")
            return ("This frame front's SCULPT cuts do not resolve into zones. "
                    "Check that there are 5 section cuts per side.")
        if ws.kind in (ComponentKind.TEMPLE_RIGHT, ComponentKind.TEMPLE_LEFT):
            return "This temple has no OUTLINE curve to build from."
        return "This base-curve template has no LENS curve to build from."

    def _export_filenames(self) -> list[str]:
        """One `.stl` name per workspace, unique across the whole project.

        **A kind is not a unique name.** `build_project_from_gdraw` makes one
        base-curve template *per LENS curve in the front*, split right/left by
        centroid — so a drawing that carries decorative lens shapes has several
        of a kind. One drawing in the maker's library builds ten components,
        four of them Base Curve R. Naming by kind alone gave those four a single
        path: Export All built all ten and wrote four files, so six meshes were
        computed, exported over, and gone — with a "Wrote …" line logged for
        each of them. Silent, because every individual write succeeds.

        Repeated kinds are numbered in component order. A kind that appears once
        keeps its plain name, so the canonical five-component project still
        exports `frame_front.stl`, `temple_right.stl` and the rest unchanged.
        Numbering spans every workspace rather than the exported batch, so a
        component's filename does not move when a sibling is disabled or when it
        is exported on its own.
        """
        from collections import Counter

        kinds = [ws.kind.value for ws in self._workspaces]
        totals = Counter(kinds)
        seen: Counter = Counter()
        out: list[str] = []
        for k in kinds:
            if totals[k] == 1:
                out.append(f"{k}.stl")
            else:
                seen[k] += 1
                out.append(f"{k}_{seen[k]}.stl")
        return out

    def _on_export_stl(self) -> None:
        self._commit_typed_value()
        i = self._active_ws
        ws = self._workspaces[i] if 0 <= i < len(self._workspaces) else None
        if ws is None or not self._workspace_buildable(ws):
            QMessageBox.information(
                self, "Export STL", self._export_blocked_reason(ws))
            return
        self._sync_active_workspace()      # capture the dock's pending edits
        start = str(Path(self._prefs["last_output_dir"] or ".")
                    / self._export_filenames()[i])
        path_str, _ = QFileDialog.getSaveFileName(
            self, "Export STL", start, "STL files (*.stl)"
        )
        if not path_str:
            return
        self._prefs["last_output_dir"] = str(Path(path_str).parent)
        prefs_mod.save(self._prefs)
        self._start_export([self._build_spec(i)], [Path(path_str)],
                           title="Exporting STL")

    def _on_export_all_stl(self) -> None:
        """Write every buildable component to one folder, one file each.

        Build 3D has always built all of them; a project is five components and
        base-curve templates come in pairs, so exporting them one dialog at a
        time was the slow half of the same job. Names come from
        `_export_filenames`, which is what keeps a drawing with four Base Curve R
        components from writing one file and discarding three builds.
        """
        self._commit_typed_value()
        targets = self._buildable_workspaces()
        if not targets:
            QMessageBox.information(
                self, "Export All STL",
                "Nothing can be built yet — a frame needs its SCULPT zone "
                "layout (5 section cuts per side); a drawing also builds its "
                "temples and base-curve templates.")
            return
        self._sync_active_workspace()
        folder = QFileDialog.getExistingDirectory(
            self, "Export every part as STL",
            self._prefs["last_output_dir"] or ".")
        if not folder:
            return
        names = self._export_filenames()
        specs = [self._build_spec(i) for i in targets]
        paths = [Path(folder) / names[i] for i in targets]
        # A print job is one folder: the formed front rides along whenever the
        # project's forming is not flat (M18).
        for i in targets:
            spec = self._formed_export_spec(i, only_if_formed=True)
            if spec is not None:
                specs.append(spec)
                paths.append(Path(folder) / self._formed_filename(i))
        clash = [p.name for p in paths if p.exists()]
        if clash and QMessageBox.question(
            self, "Export All STL",
            "These files already exist in that folder and will be "
            "overwritten:\n\n  " + "\n  ".join(clash) + "\n\nContinue?",
        ) != QMessageBox.StandardButton.Yes:
            return
        self._prefs["last_output_dir"] = folder
        prefs_mod.save(self._prefs)
        # The dies ride along when a front asks for them (M23): written here,
        # before the parts' builds start off-thread.
        for i in targets:
            ws = self._workspaces[i]
            forming = ws.forming
            if ws.castle_ready and forming is not None and forming.dies.export_with_all:
                self._write_dies(i, Path(folder))
        self._start_export(specs, paths, title="Exporting STL files")

    def _formed_filename(self, i: int) -> str:
        """`frame_front_formed.stl`, numbered like its flat sibling."""
        return self._export_filenames()[i].replace(".stl", "_formed.stl")

    def _on_export_formed_stl(self) -> None:
        """File ▸ Export Formed STL… (M18): the active front after forming,
        with the groove, as one closed solid a slicer can print."""
        self._commit_typed_value()
        i = self._active_ws
        ws = self._workspaces[i] if 0 <= i < len(self._workspaces) else None
        if ws is None or not ws.castle_ready:
            QMessageBox.information(
                self, "Export Formed STL",
                "Forming applies to a frame front with its SCULPT zone layout. "
                + self._export_blocked_reason(ws))
            return
        self._sync_active_workspace()
        start = str(Path(self._prefs["last_output_dir"] or ".")
                    / self._formed_filename(i))
        path_str, _ = QFileDialog.getSaveFileName(
            self, "Export Formed STL", start, "STL files (*.stl)")
        if not path_str:
            return
        self._prefs["last_output_dir"] = str(Path(path_str).parent)
        prefs_mod.save(self._prefs)
        self._start_export([self._formed_export_spec(i)], [Path(path_str)],
                           title="Exporting formed STL")

    def _start_export(self, specs: list[dict], paths: list[Path], *,
                      title: str) -> None:
        """Run an export off the GUI thread. Always a fresh build at export
        resolution — never the preview cache (M4.5 Part B)."""
        self._act_export.setEnabled(False)
        self._act_export_all.setEnabled(False)
        self._act_export_formed.setEnabled(False)
        self._forming_panel.set_export_enabled(False)
        self.status_lbl.setText(f"{title}…")
        self._export_worker = ExportWorker(
            specs, resolution=self._prefs["export_resolution_mm"], paths=paths)
        self._export_worker.kernel = self._model_kernel()
        self._export_thread = QThread()
        self._export_worker.moveToThread(self._export_thread)
        self._export_thread.started.connect(self._export_worker.run)
        self._export_worker.progress.connect(self.append_log)
        self._export_worker.finished.connect(self._on_export_finished)
        self._export_worker.error.connect(self._on_export_error)
        self._export_worker.canceled.connect(self._on_export_canceled)
        self._export_worker.finished.connect(self._export_thread.quit)
        self._export_worker.error.connect(self._export_thread.quit)
        self._export_worker.canceled.connect(self._export_thread.quit)

        dlg = self._open_progress(title, "export")
        self._export_worker.stage.connect(self._on_stage)
        dlg.canceled.connect(self._export_worker.cancel, Qt.ConnectionType.DirectConnection)
        self._export_thread.start()

    def _restore_export_actions(self) -> None:
        """Re-enable the export actions against current readiness, rather than
        unconditionally — an export that ran on a component the maker has since
        navigated away from must not light up a button for one that cannot."""
        i = self._active_ws
        ws = self._workspaces[i] if 0 <= i < len(self._workspaces) else None
        self._act_export.setEnabled(ws is not None
                                    and self._workspace_buildable(ws))
        self._act_export_all.setEnabled(bool(self._buildable_workspaces()))
        formed_ok = ws is not None and bool(ws.castle_ready)
        self._act_export_formed.setEnabled(formed_ok)
        self._forming_panel.set_export_enabled(formed_ok)

    def _on_export_finished(self, paths: list) -> None:
        self._close_progress("export")
        for p in paths:
            self.append_log(f"[export] Wrote {p}")
        self._restore_export_actions()
        if not paths:
            self.status_lbl.setText("STL export wrote nothing")
            return
        more = f" (+{len(paths) - 1} more)" if len(paths) > 1 else ""
        self.status_lbl.setText(f"STL exported — {Path(paths[0]).name}{more}")

    def _on_export_error(self, tb: str) -> None:
        self._close_progress("export")
        self._report_failure("STL export", "export", tb)
        self._restore_export_actions()

    def _on_export_canceled(self) -> None:
        self._close_progress("export")
        self.append_log("[export] Canceled.")
        self._restore_export_actions()
        self.status_lbl.setText("STL export canceled")

    def _on_about(self) -> None:
        from guildmodel import __version__

        QMessageBox.about(
            self,
            "About GuildModel",
            f"<b>GuildModel</b> v{__version__}<br><br>"
            "Free, open-source CAM tool for spectacle frame cutting on GRBL CNCs.<br>"
            "Companion to the Guild CNC and gSender fork.<br><br>"
            "The frame-front workflow is hardware-proven on real acetate. The "
            "temple, base-curve-block, and worktable-nesting paths are "
            "<i>beta</i> — built and cut-sim-verified, not yet fully "
            "hardware-validated.<br><br>"
            "GPLv3 — see LICENSE for details.",
        )


# ------------------------------------------------------------------ entry point

class _FboProbe(logging.Handler):
    """Diagnostic for the once-per-session VTK 0×0-framebuffer error (see the
    BUILDPLAN known issue). VTK routes render errors through Python logging;
    when the framebuffer one arrives, snapshot what the window was doing so
    the next occurrence pinpoints the trigger. Remove once root-caused."""

    def __init__(self, win) -> None:
        super().__init__()
        self._win = win

    def emit(self, record) -> None:  # noqa: D102
        try:
            if "ramebuffer" not in record.getMessage():
                return
            w = self._win
            v = w.view3d
            msg = (f"[fbo-probe] view={w._current_view} "
                   f"tab={w.component_tabs.currentIndex()} "
                   f"minimized={w.isMinimized()} active={w.isActiveWindow()} "
                   f"v3d hidden={v.isHidden()} size={v.width()}x{v.height()} "
                   f"mode={v.mode()}")
            print(msg, file=sys.__stderr__)
            QTimer.singleShot(0, lambda m=msg: w.append_log(m))
        except Exception:
            pass   # a diagnostic must never break a render


def _app_icon():
    """The GuildModel app/window icon, or None if the asset is missing.

    Prefers the multi-resolution ``.ico`` (crisp at every taskbar size); falls
    back to the source ``.svg``. The ``assets/`` dir sits beside the package and
    is bundled by the PyInstaller build (see build_common.py)."""
    from pathlib import Path
    from PySide6.QtGui import QIcon

    assets = Path(__file__).resolve().parents[1] / "assets"
    for name in ("icon.ico", "icon.svg"):
        p = assets / name
        if p.exists():
            return QIcon(str(p))
    return None


def main() -> None:
    """Back-compat entry (``python -m guildmodel.gui.app``). The real boot
    sequence — splash before the heavy VTK import — lives in gui/boot.py,
    which the ``guildmodel`` entry point and main.py use directly."""
    from guildmodel.gui.boot import main as boot_main
    boot_main()


if __name__ == "__main__":
    main()
