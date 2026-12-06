"""Right-dock parameter panel — a tabbed container (BUILDPLAN M4.6 Part A).

``ParamsPanel`` is a ``QTabWidget`` whose tabs are shown per active component
kind (``set_component_kind``), each its own scroll area (no fixed width, no
horizontal clipping):

  * **Info**    — file identity, raw layer summary, layer-visibility checks, and
                  (frame only) the Boxing read-outs (ISO 8624);
  * **Castle**  — the parametric castle (Towers / Walls / Footing) + the Zones
                  inspector (frame only);
  * **Stock**   — blank + pad block (frame only);
  * **Temple** / **Base Curve** — that component's own blank + tools;
  * **Cut**     — the everyday cut choices: material, feeds & speeds, the
                  chip-load check, and the hand-finishing allowances;
  * **Machine** — set-once machine setup: controller, Program Zero, and (frame
                  only) per-op tools, cut strategy and the no-SCULPT fallback.

Info / Cut / Machine are universal; the rest are kind-specific. The everyday
"Cut" and the setup "Machine" tabs are the old catch-all "CAM" tab, split so a
bench optician's routine choices aren't buried under machine setup (UX pass).

Castle vocabulary (towers / walls / footing) appears only in tab/group titles
and labels — the teaching frame. Widget identifiers and the schema built by
:meth:`castle_params` keep the anatomical/boxing vocabulary (BUILDPLAN §2).

Signals fire whenever the user changes a value.  The owning window connects
them to rebuild the preview and redraw the stock outline.
"""
from __future__ import annotations
from pathlib import Path
from typing import Optional

import yaml

from PySide6.QtWidgets import (
    QWidget, QScrollArea, QVBoxLayout, QHBoxLayout,
    QGroupBox, QFormLayout, QLabel, QPushButton,
    QDoubleSpinBox, QSpinBox, QCheckBox, QComboBox,
    QLineEdit, QListWidget, QListWidgetItem, QFrame, QTabWidget,
    QInputDialog, QMessageBox, QToolButton,
)
from PySide6.QtCore import Qt, Signal

from guildmodel.core.cam.feeds import (
    chip_load_mm, chip_load_status, for_material, material_key, resolve_tool_feeds,
    surface_speed_m_per_min,
)
from guildmodel.core.layers import LAYER_STYLES
from guildmodel.gui.style import theme
from guildmodel.gui import material_store
from guildmodel.gui.widgets.collapsible import CollapsibleBox
from guildmodel.gui.widgets.embossing_group import EmbossingGroup
from guildmodel.gui.widgets.inlays_group import InlaysGroup
from guildmodel.gui.widgets.param_slider import ParamSlider
from guildmodel.core.post.machine import available_machines
from guildmodel.core.project.schema import (
    BaseCurveBlockParams, BridgeReliefParams, CastleCamParams, CastleParams,
    ComponentCamOverrides, ComponentKind, DEFAULT_OP_TOOLS, EdgeFeature, OFF_BY_DEFAULT_OPS,
    SculptFeature,
    EyewireBezelParams, FootingFillet, FootingSchedule, HoldingParams, LensGrooveParams,
    PadSplayParams, POSTERIOR_OPS, ProgramZero, StockDefinition, TempleParams, part_program_zero,
    ToolFeeds, ZoneThicknesses,
)

# Sentinel shown in a per-op tool combo meaning "use the global Tool above".
_SAME_AS_GLOBAL = "(same as Tool)"
#: The Embossing section's title (the maker's own meshes, embossed or
#: debossed; "sculpt" in the code and the files, since 2026-11-02 not on the
#: screen, where a SCULPT is the posterior's scalloping), which
#: `set_model_kernel` shows or hides on a front.
SCULPTS_FOLD = "Embossing (front)"
EMBOSSING_TEMPLE_FOLD = "Embossing (temple)"
#: The two Inlays sections, titled alike and told apart by these keys.
INLAYS_FRONT_FOLD = "Inlays (front)"
INLAYS_TEMPLE_FOLD = "Inlays (temple)"
TIP_BEND_FOLD = "Tip Bend"       # the temple's Forming section, as GuildDraw keys it

_CONFIG_DIR = Path(__file__).resolve().parents[2] / "config"


def _tool_names() -> list[str]:
    """Every tool in the effective library — shipped + the user's own (M7.8)."""
    try:
        from guildmodel.gui import tool_store
        return tool_store.names() or ["flat_3175"]
    except Exception:
        try:
            data = yaml.safe_load((_CONFIG_DIR / "tools.yaml").read_text(encoding="utf-8"))
            return list(data.keys())
        except Exception:
            return ["flat_3175"]


def _ro_field(value: str = "—") -> QLineEdit:
    """Read-only display field."""
    f = QLineEdit(value)
    f.setReadOnly(True)
    f.setAlignment(Qt.AlignmentFlag.AlignRight)
    return f


#: Anything the panel reads a millimeter out of. `ParamSlider` is a drop-in for
#: the spin box everywhere the panel touches one, so the two are interchangeable
#: at every call site and only the constructor picks between them.
Numeric = QDoubleSpinBox | ParamSlider


def _spinbox(
    value: float,
    min_: float,
    max_: float,
    step: float = 0.1,
    decimals: int = 2,
    suffix: str = " mm",
) -> QDoubleSpinBox:
    sb = QDoubleSpinBox()
    sb.setRange(min_, max_)
    sb.setSingleStep(step)
    sb.setDecimals(decimals)
    sb.setValue(value)
    sb.setSuffix(suffix)
    # The value settles on Enter, Tab or a click away, not on every keystroke:
    # typing "1500" into a feed used to fire 1, 15, 150 and 1500, and each one
    # invalidated the program, dropped the cut sim and wrote the prefs file.
    sb.setKeyboardTracking(False)
    return sb


def _slider(
    value: float,
    min_: float,
    max_: float,
    step: float = 0.1,
    decimals: int = 2,
    suffix: str = " mm",
) -> ParamSlider:
    """A `_spinbox` you can also drag — same arguments, same API.

    Used for the numbers that describe the *shape*: the Model tab and the Stock
    tab. A frame is found by feel and then recorded, and you cannot feel a
    footing radius by typing 6.0 and waiting for a rebuild.

    Deliberately **not** used on the Cut and Machine tabs. A feed rate or a safe
    Z is a decision, not a shape — there is nothing to scrub for, and a slider
    there would only make an exact number harder to hit. The footing pairs keep
    their spin boxes too: two of them share one row, which leaves no width for a
    handle worth dragging, and neither radius has a derived limit to show.
    """
    return ParamSlider(value, min_, max_, step=step, decimals=decimals,
                       suffix=suffix)


def _section_label(text: str) -> QLabel:
    lbl = QLabel(text)
    lbl.setObjectName("sectionLabel")
    return lbl


class _ZoneList(QListWidget):
    """QListWidget that reports when the pointer leaves it."""

    pointer_left = Signal()

    def leaveEvent(self, event) -> None:  # noqa: N802
        self.pointer_left.emit()
        super().leaveEvent(event)


class _ToolFeedRow(QFrame):
    """One tool's feeds on the Cut tab (2026-09-27): the values it will cut at,
    where they come from, and the chip load they make. The spin boxes show the
    *resolved* values; typing writes the project's own for that field, and
    Reset gives the tool back to its library feeds or the material's."""

    edited = Signal(str, str, float)      # tool, field, value (0 = clear the field)
    reset = Signal(str)

    _STATUS = {
        "ok": ("\u2713 within the material's window", "#3a8c3a"),
        "low": ("\u26a0 light cut \u2014 chip too thin (rubbing)", "#c08a00"),
        "high": ("\u26a0 heavy cut \u2014 chip too thick", "#c0392b"),
        "unknown": ("", ""),
    }

    def __init__(self, name: str, ops: list[str], parent=None) -> None:
        super().__init__(parent)
        self.name = name
        self.ops = list(ops)
        self.setFrameShape(QFrame.Shape.StyledPanel)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(8, 6, 8, 6)
        lay.setSpacing(4)
        head = QHBoxLayout()
        self.title = QLabel(f"<b>{name}</b> \u00b7 {', '.join(ops)}")
        self.title.setTextFormat(Qt.TextFormat.RichText)
        self.title.setWordWrap(True)
        self.source = QLabel("")
        self.source.setObjectName("hintLabel")
        self.reset_btn = QPushButton("Reset")
        self.reset_btn.setToolTip(
            "Drop this project's feeds for the tool; it cuts at its library feeds, "
            "or the material's.")
        head.addWidget(self.title, 1)
        head.addWidget(self.source)
        head.addWidget(self.reset_btn)
        lay.addLayout(head)
        row = QHBoxLayout()
        row.setSpacing(4)
        self.feed = QDoubleSpinBox()
        self.feed.setRange(0.0, 10000.0)
        self.feed.setSingleStep(50.0)
        self.feed.setDecimals(0)
        self.plunge = QDoubleSpinBox()
        self.plunge.setRange(0.0, 5000.0)
        self.plunge.setSingleStep(25.0)
        self.plunge.setDecimals(0)
        self.spindle = QSpinBox()
        self.spindle.setRange(0, 60000)
        self.spindle.setSingleStep(500)
        for w in (self.feed, self.plunge, self.spindle):
            # A typed number settles on Enter, Tab or a click away — typing 1500
            # must not post 1, 15 and 150 first, each one a CAM change, a prefs
            # write and, on a temple, a preview rebuild.
            w.setKeyboardTracking(False)
        for label, w, tip in (("Feed", self.feed, "Cutting feed, mm/min"),
                              ("Plunge", self.plunge, "Plunge feed, mm/min"),
                              ("RPM", self.spindle, "Spindle speed")):
            w.setToolTip(tip + " \u2014 0 gives the field back to the tool or the material.")
            w.setMinimumWidth(64)
            row.addWidget(QLabel(label + ":"))
            row.addWidget(w, 1)
        lay.addLayout(row)
        self.chip = QLabel("")
        self.chip.setWordWrap(True)
        lay.addWidget(self.chip)
        self.feed.valueChanged.connect(
            lambda v: self.edited.emit(self.name, "feed_rate_mmpm", float(v)))
        self.plunge.valueChanged.connect(
            lambda v: self.edited.emit(self.name, "plunge_rate_mmpm", float(v)))
        self.spindle.valueChanged.connect(
            lambda v: self.edited.emit(self.name, "spindle_rpm", float(v)))
        self.reset_btn.clicked.connect(lambda: self.reset.emit(self.name))

    def show_values(self, resolved, flutes: int, diameter_mm: float,
                    window: tuple) -> None:
        for w, v in ((self.feed, resolved.feed_rate_mmpm),
                     (self.plunge, resolved.plunge_rate_mmpm),
                     (self.spindle, resolved.spindle_rpm)):
            w.blockSignals(True)
            w.setValue(v)
            w.blockSignals(False)
        self.source.setText(resolved.source_label())
        self.reset_btn.setEnabled("project" in resolved.sources)
        cl = chip_load_mm(resolved.feed_rate_mmpm, resolved.spindle_rpm, int(flutes or 0))
        vc = surface_speed_m_per_min(float(diameter_mm or 0.0), resolved.spindle_rpm)
        text, color = self._STATUS[chip_load_status(cl, window[0], window[1])]
        bits = [f"{cl:.4f} mm/tooth" if cl is not None else "\u2014 mm/tooth"]
        if vc:
            bits.append(f"{vc:.0f} m/min")
        if text:
            bits.append(text)
        self.chip.setText(" \u00b7 ".join(bits))
        self.chip.setStyleSheet(f"color: {color}; font-weight: 600;" if color else "")


class ParamsPanel(QTabWidget):
    """Tabbed parameter panel (Info / Model / Stock / Temple / Base Curve / Cut /
    Machine), shown per component kind. The Model tab carries the castle
    parameters (towers / walls / footing)."""

    # --- signals emitted when values change ---
    castle_changed = Signal()      # any zone height / footing / pocket depth
    stock_changed = Signal()       # blank / pad block dimensions
    cam_changed = Signal()         # tool / material / allowances / fallback
    tip_bend_changed = Signal()    # a tip-bend field on the Temple tab (2.3): the draft re-shows
    temples_link_requested = Signal(bool)   # the temples' link clicked (2026-11-02)
    fold_changed = Signal()        # a section folded or unfolded (2026-10-15)
    # Sculpts (M22): the window owns the files, the host mesh and the snap.
    sculpt_add_requested = Signal()              # "+ Add STL…"
    sculpt_mount_changed = Signal(int, bool)     # row; True when the face moved (re-read the host)
    sculpt_resnap_requested = Signal(int)        # row: read the host again at the stored point
    sculpt_handle_requested = Signal(int, bool)  # row, on: the transform widget in the 3D view
    sculpts_changed = Signal()                   # a flat part's mesh records edited (2.1)
    front_placement_changed = Signal(bool)   # Stock tab ▸ Origin from drawing (2026-10-14)
    zone_hovered = Signal(str)     # zone name under the cursor, "" on leave
    # A Model-tab handle is being dragged: the value is not settled, but the
    # shape it describes is worth showing. Separate from `castle_changed`
    # because the two want different work — see `_connect_live_handles`.
    castle_sliding = Signal()
    # A Stock-tab handle is being dragged (C13 of 2026-12-05): the ghost box
    # follows it; the settled value still arrives on `stock_changed`.
    stock_sliding = Signal()

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setMinimumWidth(300)

        self._partition = None    # CastlePartition from the last import
        # `_refresh_limits` reads widgets from every tab, and a few of the
        # per-group setup calls (the groove toggle) reach it while those tabs are
        # still being built. Set true once, at the end of __init__.
        self._limits_ready = False
        # Per-zone height overrides keyed by Zone.name, for zones the per-kind
        # defaults don't suit. Cleared when the drawing no longer has the zone.
        self._zone_overrides: dict[str, float] = {}
        self._temple_fixture_zone = "temple_right"
        self._block_fixture_zone = "bc_template_right"
        self._block_material = "acetal"

        # Each tab is an independently scrolling column; no fixed width so the
        # Footing label + spinbox-pair rows never clip at the right edge. Tabs are
        # shown per active component kind (set_component_kind): Info / Cut / Machine
        # apply to every component; Model (castle) + Stock are frame-only, Temple
        # and Base Curve their own. The old catch-all "CAM" tab split into the
        # everyday "Cut" and the setup-once "Machine" (BUILDPLAN UX pass).
        # Per-tool feeds this project sets (2026-09-27): tool name -> ToolFeeds;
        # the Cut tab's Feeds & Speeds rows show and edit them.
        self._tool_feeds: dict = {}
        self._tool_rows: dict = {}
        self._tool_rows_key = None
        # Every section of the dock folds under its header (2026-10-15), by
        # title; the window saves which are folded with the rest of its layout.
        self._folds: dict[str, CollapsibleBox] = {}
        self._fold_defaults: dict[str, bool] = {}
        self._tab_info = self.addTab(self._scroll_tab(self._build_info_tab), "Info")
        self._tab_castle = self.addTab(self._scroll_tab(self._build_castle_tab), "Model")
        self._tab_stock = self.addTab(self._scroll_tab(self._build_stock_tab), "Stock")
        self._tab_temple = self.addTab(self._scroll_tab(self._build_temple_tab), "Temple")
        self._tab_block = self.addTab(self._scroll_tab(self._build_block_tab), "Base Curve")
        self._tab_cut = self.addTab(self._scroll_tab(self._build_cut_tab), "Cut")
        self._tab_machine = self.addTab(self._scroll_tab(self._build_machine_tab), "Machine")
        self._build_temple_link()

        # The material seed writes across the Cut tab (feeds) and the Machine tab
        # (stepovers), and the chip read-out reads the Machine tab's tool — so both
        # must run only after every tab's widgets exist.
        self.apply_material_values(material_store.cam_values(self.material.currentText()))
        # The per-tool feed rows follow every CAM edit (a tool combo, the
        # material row, an override) and the Model tab's groove tool (M7.10 →
        # 2026-09-27).
        self.cam_changed.connect(self._refresh_tool_feed_rows)
        self.castle_changed.connect(self._refresh_tool_feed_rows)
        self._refresh_tool_feed_rows()

        # What each Model / Stock number is allowed to be depends on the others,
        # so it is re-derived after every change rather than only at build time.
        # Connected here, before the window connects its rebuild, so the ranges a
        # rebuild is about to be measured against are already current.
        self._groove_ceilings: list = []   # (partition, ceiling), newest first
        self._limits_ready = True
        self.castle_changed.connect(self._refresh_limits)
        self.stock_changed.connect(self._refresh_limits)
        self._refresh_limits()

        self._connect_live_handles()
        self.set_component_kind(ComponentKind.FRAME_FRONT)

    # ------------------------------------------------------------ kind-aware tabs

    # Layers that only exist on a frame front (a temple / base curve has no lens).
    _LENS_ONLY_LAYERS = ("LENS", "BRIDGE", "SCULPT")

    def showEvent(self, event) -> None:  # noqa: N802 (Qt)
        super().showEvent(event)
        self._relayout_tab_bar()

    def _relayout_tab_bar(self) -> None:
        """Make the tab bar lay its tabs out again (session two of M20).

        `QTabBar.setTabVisible` on a hidden bar only marks its layout dirty, and
        the next call that changes nothing clears the mark — so a kind switched
        while the panel sat behind the Worktable page came back with its new
        tab marked visible and never drawn (the Temple tab after a visit to
        the bed), until a switch to another kind redrew the bar. Hiding and
        showing a tab that is not current, while the bar is on screen, is a
        change the bar lays out at once; the current tab is left alone so the
        current index cannot move.
        """
        if not self.isVisible():
            return
        bar = self.tabBar()
        current = self.currentIndex()
        for i in range(self.count()):
            if i != current and self.isTabVisible(i):
                bar.setTabVisible(i, False)
                bar.setTabVisible(i, True)
                break

    def set_component_kind(self, kind) -> None:
        """Show only what applies to the active component's kind (M7.3 + UX pass).

        Info / Cut / Machine are universal; Model + Stock are frame-only, Temple
        and Base Curve their own. Inside the universal tabs the frame-lens-only
        content also hides for a temple / base-curve component: the ISO-8624 boxing
        and lens layers on Info, the two-sided setup on Cut, and the default tool,
        the per-op tools and the relief strategy on Machine (those describe the
        frame's posterior toolpaths; a temple and a block name their own tools).

        Depth per pass (Cut) and the through-cut lead-in (Machine) are deliberately
        NOT in that hidden set: they drive every kind's through-cuts. Hiding them
        with the frame's relief strategy is what left a temple with no way to say how
        deep each pass should bite."""
        kind = ComponentKind(kind)
        self._component_kind = kind
        is_frame = kind == ComponentKind.FRAME_FRONT
        is_temple = kind in (ComponentKind.TEMPLE_RIGHT, ComponentKind.TEMPLE_LEFT)
        is_block = kind in (ComponentKind.BASE_CURVE_RIGHT, ComponentKind.BASE_CURVE_LEFT)
        self.setTabVisible(self._tab_castle, is_frame)
        self.setTabVisible(self._tab_stock, is_frame)
        self.setTabVisible(self._tab_temple, is_temple)
        self.setTabVisible(self._tab_block, is_block)
        self._relayout_tab_bar()
        # Frame-lens-only content inside the universal Info / Machine tabs.
        self._boxing_group.setVisible(is_frame)
        for layer in self._LENS_ONLY_LAYERS:
            cb = self._layer_checks.get(layer)
            if cb is not None:
                cb.setVisible(is_frame)
        for grp in (self._op_tools_group, self._strategy_group):
            grp.setVisible(is_frame)
        # a temple is two-sided too since 2026-11-02 (its outer face's seats
        # and debosses); a base-curve block never is
        self._two_sided_group.setVisible(is_frame or is_temple)
        self.two_sided.setItemText(
            0, "Auto (when the outer face is cut)" if is_temple
            else "Auto (when the front face is cut)")
        # The default tool is the front's: a temple and a block name their own
        # tools on their tabs and never read it (2026-11-02).
        self.cam_tool.setVisible(is_frame)
        self._cam_tool_label.setVisible(is_frame)
        self._update_passes_readout()        # the read-out is per-kind
        self._refresh_operations_hint()      # so is the operation list (M16)
        self._refresh_tool_feed_rows()       # and the tools it is cut with (2026-09-27)
        if not self.isTabVisible(self.currentIndex()):
            self.setCurrentIndex(self._tab_info)

    # ------------------------------------------------------------------ sections

    def _fold(self, title: str, lay: QVBoxLayout, tip: str = "",
              key: str = "") -> QWidget:
        """A section of the dock: a collapsible box added to `lay` now, so the
        builders' order holds, whose bare body the caller lays out as it laid
        out the group box this replaces. `tip` goes on the header: what the
        title used to say in parentheses (2026-11-02). `key` names the section
        where the title is not unique (the two Inlays sections); it is what
        `_folds` and `fold_state` know the section by."""
        box = CollapsibleBox(title)
        if tip:
            box.header.setToolTip(tip)
        self._register_fold(key or title, box)
        lay.addWidget(box)
        return box.body

    def _register_fold(self, title: str, box: CollapsibleBox) -> None:
        self._folds[title] = box
        self._fold_defaults[title] = box.is_expanded()
        box.toggled.connect(lambda _on: self.fold_changed.emit())

    def _fold_inlays(self, title: str, lay: QVBoxLayout, group: InlaysGroup,
                     key: str = "") -> None:
        """An Inlays section: the group in a fold, its explanation on the
        header, and its own *Cut details* fold remembered beside it."""
        body = self._fold(title, lay, tip=InlaysGroup.TIP, key=key)
        inner = QVBoxLayout(body)
        inner.setContentsMargins(0, 0, 0, 0)
        inner.addWidget(group)
        self._register_fold(f"{key or title} · cut details", group.details)

    def fold_state(self) -> dict:
        """The sections whose fold differs from how they open the first time,
        by title — only those, so a section added later still opens as it
        was built to, and a fold the maker never touched is not written down."""
        return {title: box.is_expanded() for title, box in self._folds.items()
                if box.is_expanded() != self._fold_defaults[title]}

    def set_fold_state(self, state: dict | None) -> None:
        """Fold or open the sections `state` names; the rest as built."""
        state = state or {}
        for title, box in self._folds.items():
            box.set_expanded(bool(state.get(title, self._fold_defaults[title])))

    # ------------------------------------------------------------------ tab scaffold

    def _scroll_tab(self, build) -> QScrollArea:
        """Wrap a tab-builder's column in a vertically scrolling area."""
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        container = QWidget()
        lay = QVBoxLayout(container)
        lay.setContentsMargins(8, 8, 8, 8)
        lay.setSpacing(8)
        build(lay)
        lay.addStretch()
        scroll.setWidget(container)
        return scroll

    # ------------------------------------------------------------------ Frame tab

    def _build_info_tab(self, lay: QVBoxLayout) -> None:
        self._build_file_group(lay)
        self._build_boxing_group(lay)

    def _build_file_group(self, lay: QVBoxLayout) -> None:
        grp = self._fold("File", lay)
        glay = QVBoxLayout(grp)

        self.source_label = QLabel("No file loaded")
        self.source_label.setWordWrap(True)
        self.source_label.setObjectName("smallLabel")
        glay.addWidget(self.source_label)

        self.raw_layers_label = QLabel("Layers: —")
        self.raw_layers_label.setWordWrap(True)
        self.raw_layers_label.setObjectName("mutedSmallLabel")
        glay.addWidget(self.raw_layers_label)

        # layer visibility checkboxes (tinted with the layer color)
        glay.addWidget(_section_label("Layer visibility:"))

        self._layer_checks: dict[str, QCheckBox] = {}
        for layer in LAYER_STYLES:
            cb = QCheckBox(layer)
            cb.setChecked(True)
            glay.addWidget(cb)
            self._layer_checks[layer] = cb
        self._tint_layer_checks(dark=False)


    def _tint_layer_checks(self, dark: bool) -> None:
        for layer, cb in self._layer_checks.items():
            # By NAME, so a Preferences ▸ Layers override tints the checkbox too.
            color = theme.layer_color_for(layer, dark)
            cb.setStyleSheet(f"color: {color}; font-size: 11px;")

    def set_dark_mode(self, dark: bool) -> None:
        """Re-tint the layer checkboxes and the temples' link (everything else
        restyles via QSS)."""
        self._dark = bool(dark)
        self._tint_layer_checks(dark)
        self._refresh_temple_link()

    def set_file(self, name: str, layer_summary: str) -> None:
        """Update the Frame tab's file identity (called on import)."""
        self.source_label.setText(name)
        self.raw_layers_label.setText(layer_summary)

    # ------------------------------------------------------------------ boxing

    def _build_boxing_group(self, lay: QVBoxLayout) -> None:
        grp = self._fold("Boxing Dimensions", lay,
                         "The ISO 8624 boxing system: the lens boxes, the DBL "
                         "and the temple length, read from the drawing.")
        # Lens-only measurements — hidden on temple / base-curve components, which
        # have no lens outline (set_component_kind).
        self._boxing_group = self._folds["Boxing Dimensions"]
        glay = QVBoxLayout(grp)

        form = QFormLayout()
        form.setLabelAlignment(Qt.AlignmentFlag.AlignRight)

        self.field_a   = _ro_field()
        self.field_b   = _ro_field()
        self.field_dbl = _ro_field()
        self.field_ed  = _ro_field()

        form.addRow("A  (lens width):", self.field_a)
        form.addRow("B  (lens height):", self.field_b)
        form.addRow("DBL  (bridge gap):", self.field_dbl)
        form.addRow("ED  (eff. dia.):", self.field_ed)
        glay.addLayout(form)

        note = QLabel("Auto-calculated from lens outline on import.")
        note.setObjectName("hintLabel")
        note.setWordWrap(True)
        glay.addWidget(note)


    def update_boxing(
        self, a: float, b: float, dbl: float, ed: float
    ) -> None:
        """Populate boxing fields from measured values."""
        self.field_a.setText(f"{a:.2f} mm")
        self.field_b.setText(f"{b:.2f} mm")
        self.field_dbl.setText(f"{dbl:.2f} mm")
        self.field_ed.setText(f"{ed:.2f} mm")

    # ------------------------------------------------------------------ Castle tab

    def _build_castle_tab(self, lay: QVBoxLayout) -> None:
        self._build_style_preset_group(lay)
        self._build_castle_group(lay)
        self._build_posterior_finishing_group(lay)
        self._build_edge_features_group(lay)      # partial-span chamfers/fillets (M17)
        self._build_sculpts_group(lay)            # the maker's own meshes, baked in (M22)
        # The seats the drawing carries on its INLAY layer (§8a): one row per
        # curve, the derived facts shown; the depth a new one starts at is the
        # Model Properties' inlay depth.
        self.inlays_front = InlaysGroup("front", _tool_names())
        self.inlays_front.changed.connect(self.castle_changed)
        self._fold_inlays("Inlays", lay, self.inlays_front, key=INLAYS_FRONT_FOLD)
        self._build_zones_group(lay)

    # ------------------------------------------------- edge features (M17)

    def _build_edge_features_group(self, lay: QVBoxLayout) -> None:
        """Partial-span chamfers and fillets on either face (BUILDPLAN M17).

        A list plus one editor, rather than a fixed set of named features, because
        this is the open-ended one: a frame may want an anterior brow chamfer, a
        posterior fillet along the lower rim, and a taper at one endpiece, all at
        once. The span is chosen by castle zone (see `EdgeFeature`), so the list
        reads in the maker's own vocabulary and mirrors by name.
        """
        grp = self._fold("Edge Features", lay,
                         "A chamfer or a fillet along part of an edge: the brow "
                         "over each eyewire, a lens rim, the whole outline.")
        v = QVBoxLayout(grp)

        hint = QLabel(
            "Chamfer or round part of an edge — e.g. the anterior brow over each "
            "eyewire, stopping short of the bridge. Mirrored features cut both sides.")
        hint.setWordWrap(True)
        hint.setObjectName("hintLabel")
        v.addWidget(hint)

        self.edge_list = QListWidget()
        self.edge_list.setFixedHeight(96)
        self.edge_list.currentRowChanged.connect(self._on_edge_selected)
        v.addWidget(self.edge_list)

        row = QHBoxLayout()
        for text, slot in (("+ Add", self._on_edge_add),
                           ("Duplicate", self._on_edge_duplicate),
                           ("Remove", self._on_edge_remove)):
            btn = QPushButton(text)
            btn.clicked.connect(slot)
            row.addWidget(btn)
        v.addLayout(row)

        self._edge_editor = QWidget()
        form = QFormLayout(self._edge_editor)
        form.setContentsMargins(8, 4, 0, 0)
        form.setLabelAlignment(Qt.AlignmentFlag.AlignRight)
        d = EdgeFeature()

        self.ef_enabled = QCheckBox("Enabled")
        self.ef_enabled.setChecked(True)
        form.addRow("", self.ef_enabled)
        self.ef_label = QLineEdit()
        self.ef_label.setPlaceholderText("Anterior brow chamfer")
        form.addRow("Name:", self.ef_label)

        self.ef_face = QComboBox()
        self.ef_face.addItems(["Anterior (front)", "Posterior (back)"])
        self.ef_face.setToolTip(
            "Anterior features are modeled and shown in 3D now; machining them "
            "needs the flip setup.")
        form.addRow("Face:", self.ef_face)

        self.ef_edge = QComboBox()
        self.ef_edge.addItems(["Outline", "Lens OD", "Lens OS"])
        form.addRow("Edge:", self.ef_edge)

        self.ef_zones = QListWidget()
        self.ef_zones.setSelectionMode(QListWidget.SelectionMode.MultiSelection)
        self.ef_zones.setFixedHeight(92)
        self.ef_zones.setToolTip(
            "Which castle zones the run covers. Select none for the whole edge.\n"
            "Leaving 'bridge' out is what keeps a brow chamfer from crossing the nose.")
        form.addRow("Spans zones:", self.ef_zones)

        self.ef_profile = QComboBox()
        self.ef_profile.addItems(["Chamfer", "Fillet (round-over)"])
        form.addRow("Profile:", self.ef_profile)

        self.ef_width = _slider(d.width_mm, 0.1, 12.0, step=0.1, decimals=2)
        self.ef_width.setToolTip("How far in from the edge the chamfer runs.")
        form.addRow("Width:", self.ef_width)
        self.ef_width_end = _slider(0.0, 0.0, 12.0, step=0.1, decimals=2)
        self.ef_width_end.setSpecialValueText("(constant)")
        self.ef_width_end.setToolTip(
            "Width at the far end of the run — set it to taper the chamfer along "
            "its length. '(constant)' keeps the width above all the way.")
        form.addRow("Width at end:", self.ef_width_end)
        self.ef_angle = _slider(d.angle_deg, 5.0, 85.0, step=1.0, decimals=1, suffix="°")
        form.addRow("Angle:", self.ef_angle)
        self.ef_radius = _slider(d.radius_mm, 0.1, 12.0, step=0.1, decimals=2)
        form.addRow("Fillet radius:", self.ef_radius)

        _TRIM_TIP = (
            "Pull the {which} of the run in (+) or out (−) along the edge.\n\n"
            "With no zones selected the run goes all the way round, and "
            "trimming is how you give it two real ends — each one then gets a "
            "cap and the taper set by Blend. Pushing out (−) past the whole "
            "ring just leaves it closed.")
        self.ef_trim_start = _slider(0.0, -50.0, 50.0, step=0.5, decimals=1)
        self.ef_trim_start.setToolTip(_TRIM_TIP.format(which="start"))
        form.addRow("Trim start:", self.ef_trim_start)
        self.ef_trim_end = _slider(0.0, -50.0, 50.0, step=0.5, decimals=1)
        self.ef_trim_end.setToolTip(_TRIM_TIP.format(which="end"))
        form.addRow("Trim end:", self.ef_trim_end)
        self.ef_blend = _slider(d.blend_mm, 0.0, 30.0, step=0.5, decimals=1)
        self.ef_blend.setToolTip(
            "Taper the cut to nothing over this distance at each end, so it "
            "feathers out instead of stopping at full depth.")
        form.addRow("Blend:", self.ef_blend)
        self.ef_min_thickness = _slider(d.min_thickness_mm, 0.0, 8.0, step=0.1, decimals=2)
        self.ef_min_thickness.setToolTip(
            "The frame is never cut thinner than this where the feature runs.")
        form.addRow("Min thickness:", self.ef_min_thickness)

        self.ef_mirror = QCheckBox("Mirror to the other side")
        self.ef_mirror.setChecked(True)
        self.ef_mirror.setToolTip(
            "Cut the matching feature on the opposite side (OD ↔ OS zone names).")
        form.addRow("", self.ef_mirror)
        v.addWidget(self._edge_editor)

        self._edge_features: list[EdgeFeature] = []
        self._edge_loading = False
        for w in (self.ef_width, self.ef_width_end, self.ef_angle, self.ef_radius,
                  self.ef_trim_start, self.ef_trim_end, self.ef_blend,
                  self.ef_min_thickness):
            w.valueChanged.connect(self._on_edge_edited)
        for cb in (self.ef_face, self.ef_edge, self.ef_profile):
            cb.currentIndexChanged.connect(self._on_edge_edited)
        for chk in (self.ef_enabled, self.ef_mirror):
            chk.toggled.connect(self._on_edge_edited)
        self.ef_label.textEdited.connect(self._on_edge_edited)
        self.ef_zones.itemSelectionChanged.connect(self._on_edge_edited)
        self._refresh_edge_list()

    _EF_FACES = ("anterior", "posterior")
    _EF_EDGES = ("outline", "lens_od", "lens_os")
    _EF_PROFILES = ("chamfer", "fillet")

    def _refresh_edge_zone_choices(self) -> None:
        """Offer the zones the LOADED drawing actually has — a stale name from a
        different frame would silently match nothing and the run would vanish."""
        chosen = {i.data(Qt.ItemDataRole.UserRole) for i in self.ef_zones.selectedItems()}
        self.ef_zones.blockSignals(True)
        self.ef_zones.clear()
        names = ([z.name for z in self._partition.zones]
                 if getattr(self, "_partition", None) is not None else [])
        for name in names:
            item = QListWidgetItem(name)
            item.setData(Qt.ItemDataRole.UserRole, name)
            self.ef_zones.addItem(item)
            item.setSelected(name in chosen)
        self.ef_zones.blockSignals(False)

    def _edge_summary(self, f: EdgeFeature) -> str:
        where = "front" if f.face == "anterior" else "back"
        what = (f"fillet R{f.radius_mm:g}" if f.profile == "fillet"
                else f"chamfer {f.width_mm:g}mm@{f.angle_deg:g}°")
        span = ", ".join(f.zones) if f.zones else "whole edge"
        name = f.label or f"{f.edge} {what}"
        flag = "" if f.enabled else "  (off)"
        return f"{name} — {where} · {span}{'  ⇔' if f.mirror else ''}{flag}"

    def _refresh_edge_list(self) -> None:
        row = self.edge_list.currentRow()
        self.edge_list.blockSignals(True)
        self.edge_list.clear()
        for f in self._edge_features:
            self.edge_list.addItem(self._edge_summary(f))
        self.edge_list.blockSignals(False)
        if self._edge_features:
            self.edge_list.setCurrentRow(min(max(row, 0), len(self._edge_features) - 1))
        self._edge_editor.setEnabled(bool(self._edge_features))

    def _on_edge_selected(self, row: int) -> None:
        if not (0 <= row < len(self._edge_features)):
            return
        f = self._edge_features[row]
        self._edge_loading = True
        self._refresh_edge_zone_choices()
        self.ef_enabled.setChecked(f.enabled)
        self.ef_label.setText(f.label)
        self.ef_face.setCurrentIndex(self._EF_FACES.index(f.face))
        self.ef_edge.setCurrentIndex(self._EF_EDGES.index(f.edge))
        self.ef_profile.setCurrentIndex(self._EF_PROFILES.index(f.profile))
        for i in range(self.ef_zones.count()):
            item = self.ef_zones.item(i)
            item.setSelected(item.data(Qt.ItemDataRole.UserRole) in f.zones)
        self.ef_width.setValue(f.width_mm)
        self.ef_width_end.setValue(f.width_end_mm or 0.0)
        self.ef_angle.setValue(f.angle_deg)
        self.ef_radius.setValue(f.radius_mm)
        self.ef_trim_start.setValue(f.trim_start_mm)
        self.ef_trim_end.setValue(f.trim_end_mm)
        self.ef_blend.setValue(f.blend_mm)
        self.ef_min_thickness.setValue(f.min_thickness_mm)
        self.ef_mirror.setChecked(f.mirror)
        self._edge_loading = False
        self._update_edge_editor_enabled()
        self._refresh_limits()      # a different feature runs along a different wall

    def _update_edge_editor_enabled(self) -> None:
        """Only the profile's own numbers stay live — a fillet has no angle."""
        fillet = self.ef_profile.currentIndex() == 1
        for w in (self.ef_width, self.ef_width_end, self.ef_angle):
            w.setEnabled(not fillet)
        self.ef_radius.setEnabled(fillet)

    def _on_edge_edited(self, *_a) -> None:
        if self._edge_loading:
            return
        row = self.edge_list.currentRow()
        if not (0 <= row < len(self._edge_features)):
            return
        end = self.ef_width_end.value()
        self._edge_features[row] = self._edge_features[row].model_copy(update=dict(
            enabled=self.ef_enabled.isChecked(),
            label=self.ef_label.text(),
            face=self._EF_FACES[self.ef_face.currentIndex()],
            edge=self._EF_EDGES[self.ef_edge.currentIndex()],
            profile=self._EF_PROFILES[self.ef_profile.currentIndex()],
            zones=[i.data(Qt.ItemDataRole.UserRole) for i in self.ef_zones.selectedItems()],
            width_mm=self.ef_width.value(),
            width_end_mm=end if end > 0 else None,
            angle_deg=self.ef_angle.value(),
            radius_mm=self.ef_radius.value(),
            trim_start_mm=self.ef_trim_start.value(),
            trim_end_mm=self.ef_trim_end.value(),
            blend_mm=self.ef_blend.value(),
            min_thickness_mm=self.ef_min_thickness.value(),
            mirror=self.ef_mirror.isChecked(),
        ))
        self._update_edge_editor_enabled()
        self._refresh_edge_list()
        self.castle_changed.emit()

    def _unique_edge_id(self, base: str = "edge") -> str:
        taken = {f.id for f in self._edge_features}
        n = 1
        while f"{base}_{n}" in taken:
            n += 1
        return f"{base}_{n}"

    def _on_edge_add(self) -> None:
        """A new feature starts as the brow chamfer — the case this exists for —
        pre-aimed at whichever superior-eyewire zone the drawing has."""
        zones = [z.name for z in getattr(self, "_partition", None).zones] \
            if getattr(self, "_partition", None) is not None else []
        brow = [z for z in zones if z.startswith("eyewire_superior")][:1]
        self._edge_features.append(EdgeFeature(
            id=self._unique_edge_id(), label="Brow chamfer",
            face="anterior", edge="outline", zones=brow,
            profile="chamfer", width_mm=2.0, angle_deg=45.0, blend_mm=6.0,
            mirror=True,
        ))
        self._refresh_edge_list()
        self.edge_list.setCurrentRow(len(self._edge_features) - 1)
        self.castle_changed.emit()

    def _on_edge_duplicate(self) -> None:
        row = self.edge_list.currentRow()
        if not (0 <= row < len(self._edge_features)):
            return
        src = self._edge_features[row]
        self._edge_features.insert(row + 1, src.model_copy(update={
            "id": self._unique_edge_id(),
            "label": f"{src.label} copy" if src.label else "",
        }))
        self._refresh_edge_list()
        self.edge_list.setCurrentRow(row + 1)
        self.castle_changed.emit()

    def _on_edge_remove(self) -> None:
        row = self.edge_list.currentRow()
        if not (0 <= row < len(self._edge_features)):
            return
        self._edge_features.pop(row)
        self._refresh_edge_list()
        if self._edge_features:
            self._on_edge_selected(self.edge_list.currentRow())
        self.castle_changed.emit()

    def edge_features(self) -> list[EdgeFeature]:
        return [f.model_copy() for f in self._edge_features]

    # ------------------------------------------------------------- sculpts (M22)

    def _build_sculpts_group(self, lay: QVBoxLayout) -> None:
        """The front's Embossing section (BUILDPLAN M22 §7.4): an
        `EmbossingGroup` in a fold, its requests forwarded as the panel's own
        signals; the Temple tab carries its own (2026-11-02)."""
        self.embossing_front = EmbossingGroup("front")
        self._fold_embossing(SCULPTS_FOLD, lay, self.embossing_front, self.castle_changed)

    def _fold_embossing(self, key: str, lay: QVBoxLayout, group, changed) -> None:
        body = self._fold("Embossing", lay, EmbossingGroup.TIP, key=key)
        inner = QVBoxLayout(body)
        inner.setContentsMargins(0, 0, 0, 0)
        inner.addWidget(group)
        group.changed.connect(changed)
        group.add_requested.connect(self.sculpt_add_requested)
        group.mount_changed.connect(self.sculpt_mount_changed)
        group.resnap_requested.connect(self.sculpt_resnap_requested)
        group.handle_requested.connect(self.sculpt_handle_requested)

    @property
    def embossing(self):
        """The open part's Embossing group: the front's or the temple's."""
        kind = getattr(self, "_component_kind", ComponentKind.FRAME_FRONT)
        if kind in (ComponentKind.TEMPLE_RIGHT, ComponentKind.TEMPLE_LEFT):
            return self.embossing_temple
        return self.embossing_front

    # The window's view of the open part's meshes, whichever group holds them.
    @property
    def sculpt_list(self):
        return self.embossing.sculpt_list

    def __getattr__(self, name: str):
        # The Embossing editor's rows moved into `EmbossingGroup` (2026-11-02);
        # `sc_size`, `_sculpts` and the rest still answer here, through the
        # open part's group. `__getattr__` runs for missing names only, so
        # the panel's own attributes are untouched.
        if (name.startswith("sc_") or name.startswith("_sculpt") or name.startswith("_on_sculpt_")
                or name.startswith("_load_sculpt_") or name in ("_sculpts", "_refresh_sculpt_list")):
            try:
                group = object.__getattribute__(self, "embossing")
            except AttributeError:
                raise AttributeError(name) from None
            return getattr(group, name)
        raise AttributeError(f"{type(self).__name__!r} object has no attribute {name!r}")

    def add_sculpt(self, feature: SculptFeature) -> int:
        return self.embossing.add_sculpt(feature)

    def sculpt_at(self, row: int) -> SculptFeature | None:
        return self.embossing.sculpt_at(row)

    def set_sculpt(self, row: int, feature: SculptFeature) -> None:
        self.embossing.set_sculpt(row, feature)

    def set_sculpt_info(self, row: int, text: str) -> None:
        self.embossing.set_sculpt_info(row, text)

    def sculpts(self) -> list[SculptFeature]:
        return self.embossing.sculpts()

    def set_sculpts(self, features: list[SculptFeature]) -> None:
        self.embossing.set_sculpts(features)

    def put_sculpt_drag_away(self) -> None:
        """Untick *Move on the part* on either Embossing group, saying so to
        the window (a change of part: the overlay belongs to the part left)."""
        for group in (self.embossing_front, self.embossing_temple):
            group.put_drag_away()

    def set_edge_features(self, features: list[EdgeFeature]) -> None:
        self._edge_features = [f.model_copy() for f in (features or [])]
        self._refresh_edge_list()
        if self._edge_features:
            self._on_edge_selected(self.edge_list.currentRow())

    # ---------------------------------------------- frame-style presets (M7.16)

    def _build_style_preset_group(self, lay: QVBoxLayout) -> None:
        """Save / recall a whole CastleParams as a named house style (BUILDPLAN M7.16).
        Selecting a preset seeds the dock (one live rebuild); Save as… / Update / Delete
        manage the maker's library (shipped 'Guild demo' is the reference)."""
        grp = self._fold("Frame Style", lay)
        v = QVBoxLayout(grp)

        self.style_combo = QComboBox()
        self.style_combo.setToolTip("Recall a saved frame style.")
        self.style_combo.activated.connect(self._on_style_selected)
        v.addWidget(self.style_combo)

        row = QHBoxLayout()
        self._style_save_btn = QPushButton("Save as…")
        self._style_update_btn = QPushButton("Update")
        self._style_delete_btn = QPushButton("Delete")
        self._style_save_btn.setToolTip("Save the current parameters as a new frame style")
        self._style_update_btn.setToolTip("Overwrite the selected style with the current parameters")
        self._style_delete_btn.setToolTip("Delete the selected frame style")
        self._style_save_btn.clicked.connect(self._on_style_save_as)
        self._style_update_btn.clicked.connect(self._on_style_update)
        self._style_delete_btn.clicked.connect(self._on_style_delete)
        row.addWidget(self._style_save_btn)
        row.addWidget(self._style_update_btn)
        row.addWidget(self._style_delete_btn)
        v.addLayout(row)

        self._refresh_style_combo()

    def _refresh_style_combo(self, select: str | None = None) -> None:
        from guildmodel.gui import style_store
        self.style_combo.blockSignals(True)
        self.style_combo.clear()
        self.style_combo.addItem("— Frame style —")        # index 0: no selection
        for name in style_store.names():
            self.style_combo.addItem(name)
        if select is not None:
            i = self.style_combo.findText(select)
            self.style_combo.setCurrentIndex(max(0, i))
        self.style_combo.blockSignals(False)
        self._update_style_buttons()

    def _selected_style(self) -> str | None:
        return self.style_combo.currentText() if self.style_combo.currentIndex() > 0 else None

    def _update_style_buttons(self) -> None:
        name = self._selected_style()
        self._style_update_btn.setEnabled(name is not None)
        # a shipped preset can be re-hidden but not "updated" in place (fork instead)
        self._style_delete_btn.setEnabled(name is not None)

    def _on_style_selected(self, index: int) -> None:
        from guildmodel.gui import style_store
        self._update_style_buttons()
        if index <= 0:
            return
        preset = style_store.style(self.style_combo.itemText(index))
        if preset is not None:
            self.set_castle_params(preset)            # one live rebuild, like material apply

    def _on_style_save_as(self) -> None:
        from guildmodel.gui import style_store
        name, ok = QInputDialog.getText(self, "Save frame style", "Style name:")
        name = name.strip()
        if not ok or not name:
            return
        if name in style_store.names() and QMessageBox.question(
                self, "Replace style", f"A style named “{name}” exists. Replace it?"
                ) != QMessageBox.StandardButton.Yes:
            return
        style_store.save_style(name, self.castle_params())
        self._refresh_style_combo(select=name)

    def _on_style_update(self) -> None:
        from guildmodel.gui import style_store
        name = self._selected_style()
        if name is None:
            return
        if style_store.is_shipped(name) and QMessageBox.question(
                self, "Update shipped style",
                f"“{name}” is a built-in reference. Save your edits over it "
                "(you can reset it later)?") != QMessageBox.StandardButton.Yes:
            return
        style_store.save_style(name, self.castle_params())
        self._refresh_style_combo(select=name)

    def _on_style_delete(self) -> None:
        from guildmodel.gui import style_store
        name = self._selected_style()
        if name is None:
            return
        if QMessageBox.question(
                self, "Delete style", f"Delete the frame style “{name}”?"
                ) != QMessageBox.StandardButton.Yes:
            return
        style_store.delete_style(name)
        self._refresh_style_combo()

    def _build_castle_group(self, lay: QVBoxLayout) -> None:
        grp = self._fold("Model Properties", lay)
        glay = QVBoxLayout(grp)

        # --- Towers: the high load-bearing masses ---
        glay.addWidget(_section_label("Towers"))
        towers = QFormLayout()
        towers.setContentsMargins(8, 0, 0, 0)
        towers.setLabelAlignment(Qt.AlignmentFlag.AlignRight)
        self.zone_endpiece = _slider(5.5, 0.5, 12.0, decimals=1)
        self.zone_bridge = _slider(5.3, 0.5, 12.0, decimals=1)
        self.zone_nosepad = _slider(10.0, 0.5, 15.0, decimals=1)
        self.hinge_pocket_depth = _slider(1.0, 0.0, 3.0, decimals=1)
        towers.addRow("Endpieces:", self.zone_endpiece)
        towers.addRow("Bridge:", self.zone_bridge)
        towers.addRow("Nosepads:", self.zone_nosepad)
        towers.addRow("Component pocket depth:", self.hinge_pocket_depth)
        self.hinge_pocket_depth.setToolTip(
            "Each COMPONENT pocket's floor sits this far below the surface it is\n"
            "cut from: the endpiece height for a hinge, the highest terrace it\n"
            "touches for a mount such as a bridge."
        )
        self.hinge_pocket_angle = _slider(0.0, -15.0, 15.0, step=0.5, decimals=1,
                                          suffix="°")
        towers.addRow("Component pocket angle:", self.hinge_pocket_angle)
        self.hinge_pocket_angle.setToolTip(
            "Tilts the floor of the pockets on the endpieces, the hinges', to\n"
            "adjust the pantoscopic angle at the hinge. The superior edge stays at\n"
            "the pocket depth; a positive angle makes the inferior edge deeper,\n"
            "and a negative angle makes it shallower."
        )
        self.inlay_depth = _slider(1.0, 0.0, 6.0, step=0.05, decimals=2)
        towers.addRow("Inlay depth:", self.inlay_depth)
        self.inlay_depth.setToolTip(
            "The depth a seat starts at when its INLAY curve first arrives from the "
            "drawing — a plaque's thickness. Each seat then keeps its own depth in "
            "the Inlays list below. The shop default is in Preferences ▸ Parts.")
        glay.addLayout(towers)

        # --- Walls: the eyewires spanning between the towers ---
        glay.addWidget(_section_label("Walls"))
        walls = QFormLayout()
        walls.setContentsMargins(8, 0, 0, 0)
        walls.setLabelAlignment(Qt.AlignmentFlag.AlignRight)
        self.zone_eyewire_superior = _slider(4.8, 0.5, 12.0, decimals=1)
        self.zone_eyewire_inferior = _slider(4.2, 0.5, 12.0, decimals=1)
        walls.addRow("Superior eyewires:", self.zone_eyewire_superior)
        walls.addRow("Inferior eyewires:", self.zone_eyewire_inferior)
        self.zone_eyewire_superior.setToolTip(
            "Also drives a unified (OU) superior eyewire spanning both eyes — an "
            "aviator's brow bar. Double-click it in the Zones list to override."
        )
        glay.addLayout(walls)

        # --- Footing: rolling-ball fillet pairs per step edge ---
        glay.addWidget(_section_label("Footing  (exterior / interior)"))
        footing = QFormLayout()
        footing.setContentsMargins(8, 0, 0, 0)
        footing.setLabelAlignment(Qt.AlignmentFlag.AlignRight)

        # canonical edge -> (label, ext default, int default); the application
        # order ("first") is not exposed — defaults follow the Fusion timeline.
        edge_rows = [
            ("endpiece_superior", "Endpiece sup.:", 32.0, 48.0),
            ("endpiece_inferior", "Endpiece inf.:", 16.0, 32.0),
            ("bridge_superior", "Bridge sup.:", 24.0, 32.0),
            ("nosepad_superior", "Nosepad sup.:", 6.0, 4.0),
            ("nosepad_inferior", "Nosepad inf.:", 9.0, 10.0),
        ]
        self.footing_spins: dict[str, tuple[QDoubleSpinBox, QDoubleSpinBox]] = {}
        for canonical, label, ext, intr in edge_rows:
            ext_sb = _spinbox(ext, 0.0, 60.0, step=1.0, decimals=1, suffix="")
            int_sb = _spinbox(intr, 0.0, 60.0, step=1.0, decimals=1, suffix="")
            ext_sb.setToolTip("Exterior (convex) radius at the top of the step, mm")
            int_sb.setToolTip("Interior (concave) radius at the base of the step, mm")
            pair = QHBoxLayout()
            pair.setSpacing(4)
            pair.addWidget(ext_sb)
            pair.addWidget(int_sb)
            footing.addRow(label, pair)
            self.footing_spins[canonical] = (ext_sb, int_sb)
        glay.addLayout(footing)

        for sb in self._castle_spinboxes():
            sb.valueChanged.connect(self._on_castle_spin)


    # ------------------------------------------ posterior finishing (M13)

    def _build_posterior_finishing_group(self, lay: QVBoxLayout) -> None:
        """Pad splay / eyewire bezel / bridge relief — the posterior features a
        maker otherwise cuts by hand (BUILDPLAN M13). Each is off by default."""
        d = PadSplayParams()
        grp = self._fold("Posterior Finishing", lay)
        glay = QVBoxLayout(grp)

        # --- Pad splay: chamfer under the bridge (M13.1) ---
        glay.addWidget(_section_label("Pad Splay"))
        self.splay_enable = QCheckBox("Cut pad splay chamfer")
        self.splay_enable.setChecked(d.enabled)
        self.splay_enable.setToolTip(
            "Chamfer the bridge underside so the frame sits on the nose.")
        glay.addWidget(self.splay_enable)
        splay = QFormLayout()
        splay.setContentsMargins(8, 0, 0, 0)
        splay.setLabelAlignment(Qt.AlignmentFlag.AlignRight)
        self.splay_run = _slider(d.run_mm, 2.0, 60.0, step=1.0, decimals=1)
        self.splay_run.setToolTip(
            "How far the chamfer runs along the outline each side of bottom-center.")
        self.splay_dev_center = _slider(d.crest_deviation_center_mm, 0.0, 20.0,
                                        step=0.5, decimals=1)
        self.splay_dev_center.setToolTip(
            "Crest inset from the outline at the bottom-center point.")
        self.splay_dev_end = _slider(d.crest_deviation_end_mm, 0.0, 20.0,
                                     step=0.5, decimals=1)
        self.splay_dev_end.setToolTip("Crest inset at each end of the run.")
        self.splay_angle_center = _slider(d.angle_center_deg, 5.0, 60.0,
                                          step=1.0, decimals=1, suffix="°")
        self.splay_angle_middle = _slider(d.angle_middle_deg, 5.0, 60.0,
                                          step=1.0, decimals=1, suffix="°")
        self.splay_angle_end = _slider(d.angle_end_deg, 5.0, 60.0,
                                       step=1.0, decimals=1, suffix="°")
        self.splay_toric = QCheckBox("Toric (blend three angles)")
        self.splay_toric.setChecked(d.toric)
        self.splay_toric.setToolTip(
            "Blend the splay from a center angle through a middle to an end angle.")
        self.splay_clamp = _slider(d.anterior_clamp_mm, 0.2, 5.0, step=0.1, decimals=1)
        self.splay_clamp.setToolTip(
            "Cut floor above the anterior face: the angle cut never leaves the edge\n"
            "thinner than this. The seam blend then rounds the edge's corner.")
        self.splay_feather = _slider(d.feather_mm, 0.0, 10.0, step=0.5, decimals=1)
        self.splay_feather.setToolTip(
            "Run the cut out to nothing over this distance at EVERY end of the "
            "run — including the two inner ends facing the keyhole when the "
            "splay is non-contiguous.\n"
            "The chamfer keeps its angle and lifts out of the surface, so the "
            "cut narrows away instead of flattening into a shelf and stopping.")
        self.splay_seam = _slider(d.seam_blend_mm, 0.0, 3.0, step=0.1, decimals=1)
        self.splay_seam.setToolTip(
            "Round-over radius at the seam nearest the front, where the angle cut\n"
            "meets the frame's edge: the seam you round by hand after the angle cut.\n"
            "The crest, at the back, is left sharp for tumbling. 0 leaves the seam sharp.")
        self.splay_noncontig = QCheckBox("Non-contiguous (keyhole bridge)")
        self.splay_noncontig.setChecked(d.non_contiguous)
        self.splay_noncontig.setToolTip(
            "Start the cut away from bottom-center, leaving the middle uncut — "
            "so a keyhole bridge keeps its shape instead of being planed off.")
        self.splay_gap = _slider(d.gap_mm, 1.0, 40.0, step=0.5, decimals=1)
        self.splay_gap.setToolTip(
            "Total uncut width at bottom-center, split evenly either side. "
            "Each half then runs from here out to the run length.")
        splay.addRow("Run per side:", self.splay_run)
        splay.addRow("Crest at center:", self.splay_dev_center)
        splay.addRow("Crest at ends:", self.splay_dev_end)
        splay.addRow("Splay angle:", self.splay_angle_center)
        splay.addRow("", self.splay_toric)
        splay.addRow("Middle angle:", self.splay_angle_middle)
        splay.addRow("End angle:", self.splay_angle_end)
        splay.addRow("Min edge thickness:", self.splay_clamp)
        splay.addRow("Seam blend:", self.splay_seam)
        splay.addRow("End feather:", self.splay_feather)
        splay.addRow("", self.splay_noncontig)
        splay.addRow("Center gap:", self.splay_gap)
        glay.addLayout(splay)

        self.splay_enable.toggled.connect(self._on_splay_toggled)
        self.splay_enable.toggled.connect(self.castle_changed)
        self.splay_toric.toggled.connect(self._on_splay_toric_toggled)
        self.splay_toric.toggled.connect(self.castle_changed)
        self.splay_noncontig.toggled.connect(self._on_splay_noncontig_toggled)
        self.splay_noncontig.toggled.connect(self.castle_changed)
        for sb in self._splay_spinboxes():
            sb.valueChanged.connect(self.castle_changed)
        self._on_splay_toggled(d.enabled)

        # --- Eyewire bezel: chamfer band around each lens opening (M13.2) ---
        b = EyewireBezelParams()
        glay.addWidget(_section_label("Eyewire Bezel"))
        self.bezel_enable = QCheckBox("Cut bezeled eyewire")
        self.bezel_enable.setChecked(b.enabled)
        self.bezel_enable.setToolTip(
            "Chamfer the posterior rim of each lens opening.")
        glay.addWidget(self.bezel_enable)
        bezel = QFormLayout()
        bezel.setContentsMargins(8, 0, 0, 0)
        bezel.setLabelAlignment(Qt.AlignmentFlag.AlignRight)
        self.bezel_width = _slider(b.width_mm, 0.2, 8.0, step=0.1, decimals=1)
        self.bezel_width.setToolTip("Band width from the lens rim inward.")
        self.bezel_angle = _slider(b.angle_deg, 5.0, 60.0, step=1.0,
                                   decimals=1, suffix="°")
        self.bezel_clamp = _slider(b.anterior_clamp_mm, 0.2, 5.0, step=0.1, decimals=1)
        self.bezel_clamp.setToolTip(
            "Cut floor above the anterior face — the rim never gets thinner than this.")
        # Which face the band is cut into (M17). The posterior band seats the lens;
        # the anterior one is cosmetic, so it carries its own width and angle.
        self.bezel_face = QComboBox()
        self.bezel_face.addItems(["Posterior", "Anterior", "Both faces"])
        self.bezel_face.setToolTip(
            "Which side of the frame the bezel is cut into.\nAn anterior band is "
            "modeled and shown in 3D now; machining it needs the flip setup.")
        self.bezel_ant_width = _slider(b.anterior_width_mm, 0.2, 8.0, step=0.1, decimals=1)
        self.bezel_ant_angle = _slider(b.anterior_angle_deg, 5.0, 80.0, step=1.0,
                                       decimals=1, suffix="°")
        bezel.addRow("Cut into:", self.bezel_face)
        bezel.addRow("Band width:", self.bezel_width)
        bezel.addRow("Bezel angle:", self.bezel_angle)
        bezel.addRow("Min edge thickness:", self.bezel_clamp)
        bezel.addRow("Anterior width:", self.bezel_ant_width)
        bezel.addRow("Anterior angle:", self.bezel_ant_angle)
        glay.addLayout(bezel)

        self.bezel_enable.toggled.connect(self._on_bezel_toggled)
        self.bezel_enable.toggled.connect(self.castle_changed)
        self.bezel_face.currentIndexChanged.connect(self._on_bezel_toggled)
        self.bezel_face.currentIndexChanged.connect(self.castle_changed)
        for sb in (self.bezel_width, self.bezel_angle, self.bezel_clamp,
                   self.bezel_ant_width, self.bezel_ant_angle):
            sb.valueChanged.connect(self.castle_changed)
        self._on_bezel_toggled(b.enabled)

        # --- Bridge relief: conic scoop down the posterior bridge (M13.3) ---
        g = BridgeReliefParams()
        glay.addWidget(_section_label("Bridge Relief"))
        self.bridge_relief_enable = QCheckBox("Cut bridge projection relief")
        self.bridge_relief_enable.setChecked(g.enabled)
        self.bridge_relief_enable.setToolTip(
            "Scoop a conic relief down the posterior bridge — wide at the top "
            "edge, tapering to a rounded tip on the lower bridge.")
        glay.addWidget(self.bridge_relief_enable)
        groove = QFormLayout()
        groove.setContentsMargins(8, 0, 0, 0)
        groove.setLabelAlignment(Qt.AlignmentFlag.AlignRight)
        self.bridge_relief_width = _slider(g.width_mm, 1.0, 24.0, step=0.5, decimals=1)
        self.bridge_relief_width.setToolTip("Scoop width at its base (the top edge).")
        self.bridge_relief_depth = _slider(g.depth_mm, 0.1, 4.0, step=0.1, decimals=1)
        self.bridge_relief_depth.setToolTip("Cut depth at the base centerline.")
        self.bridge_relief_taper = _slider(g.taper_angle_deg, 5.0, 80.0,
                                           step=1.0, decimals=1, suffix="°")
        self.bridge_relief_taper.setToolTip(
            "Side taper of the cone — steeper reaches the tip sooner.")
        self.bridge_relief_clamp = _slider(g.anterior_clamp_mm, 0.2, 5.0,
                                           step=0.1, decimals=1)
        self.bridge_relief_rext = _slider(g.exterior_radius_mm, 0.0, 20.0,
                                          step=0.5, decimals=1)
        self.bridge_relief_rext.setToolTip(
            "Convex round-over where the scoop leaves the bridge face — the "
            "footing's exterior radius, applied to the rim of the depression.")
        self.bridge_relief_rint = _slider(g.interior_radius_mm, 0.0, 20.0,
                                          step=0.5, decimals=1)
        self.bridge_relief_rint.setToolTip(
            "Concave fillet at the bottom of the U — the footing's interior "
            "radius. 0 is a sharp V, which no ball tool can finish.")
        groove.addRow("Width:", self.bridge_relief_width)
        groove.addRow("Depth:", self.bridge_relief_depth)
        groove.addRow("Taper angle:", self.bridge_relief_taper)
        groove.addRow("Exterior radius:", self.bridge_relief_rext)
        groove.addRow("Interior radius:", self.bridge_relief_rint)
        groove.addRow("Min edge thickness:", self.bridge_relief_clamp)
        self._bridge_relief_shape = QLabel("")
        self._bridge_relief_shape.setObjectName("mutedSmallLabel")
        self._bridge_relief_shape.setWordWrap(True)
        groove.addRow("", self._bridge_relief_shape)
        glay.addLayout(groove)

        self.bridge_relief_enable.toggled.connect(self._on_bridge_relief_toggled)
        self.bridge_relief_enable.toggled.connect(self.castle_changed)
        for sb in self._bridge_relief_spinboxes():
            sb.valueChanged.connect(self.castle_changed)
            sb.valueChanged.connect(self._refresh_bridge_relief_shape)
        self._on_bridge_relief_toggled(g.enabled)
        self._refresh_bridge_relief_shape()


        # --- Lens bevel groove (V1): the drageoir V in each eyewire wall ---
        grp = self._fold("Lens Bevel Groove", lay)
        glay = QVBoxLayout(grp)
        lg = LensGrooveParams()
        self.groove_enable = QCheckBox("Cut lens bevel groove")
        self.groove_enable.setChecked(lg.enabled)
        self.groove_enable.setToolTip(
            "V-groove each eyewire wall to seat the lens bevel. The visible\n"
            "aperture (the rim lip) is cut smaller by the groove depth so the\n"
            "groove bottom lands exactly on the drawn LENS contour, and the\n"
            "eyewire channel is widened so the grooving tool's head can enter.\n"
            "Needs a groove-type form cutter — the shipped 5.5 mm fraise drageoir.")
        glay.addWidget(self.groove_enable)
        gform = QFormLayout()
        gform.setContentsMargins(8, 0, 0, 0)
        gform.setLabelAlignment(Qt.AlignmentFlag.AlignRight)
        self.groove_offset = _slider(lg.anterior_offset_mm, 0.3, 6.0,
                                     step=0.1, decimals=2)
        self.groove_offset.setToolTip(
            "Groove apex height above the anterior (front) face.")
        self.groove_depth = _slider(lg.depth_mm, 0.2, 2.0, step=0.05, decimals=2)
        self.groove_depth.setToolTip(
            "Radial depth into the rim — also how much smaller the visible\n"
            "aperture is than the drawn lens.")
        self.groove_width = _slider(lg.width_mm, 0.5, 4.0, step=0.1, decimals=2)
        self.groove_width.setToolTip("V opening height at the rim face.")
        self.groove_angle_lbl = QLabel("")
        self.groove_angle_lbl.setObjectName("hintLabel")
        self.groove_angle_lbl.setToolTip(
            "Included V angle, derived from depth and width — match it to the\n"
            "grooving tool's form (the shipped drageoir is ≈106°).")
        self.groove_tool = QComboBox()
        self.groove_tool.addItems(_tool_names())
        idx = self.groove_tool.findText(lg.tool)
        if idx >= 0:
            self.groove_tool.setCurrentIndex(idx)
        self.groove_tool.setToolTip(
            "The side-cutting form tool for the groove (a groove-type tool).")
        gform.addRow("Apex from anterior:", self.groove_offset)
        gform.addRow("Depth:", self.groove_depth)
        gform.addRow("Width:", self.groove_width)
        gform.addRow("Included angle:", self.groove_angle_lbl)
        gform.addRow("Tool:", self.groove_tool)
        glay.addLayout(gform)

        self.groove_enable.toggled.connect(self._on_groove_toggled)
        self.groove_enable.toggled.connect(self.castle_changed)
        for sb in (self.groove_offset, self.groove_depth, self.groove_width):
            sb.valueChanged.connect(self._update_groove_angle)
            sb.valueChanged.connect(self.castle_changed)
        self.groove_tool.currentIndexChanged.connect(self.castle_changed)
        self._on_groove_toggled(lg.enabled)
        self._update_groove_angle()


    def _on_groove_toggled(self, on: bool) -> None:
        """Gray out the groove controls when the groove is off."""
        for w in (self.groove_offset, self.groove_depth, self.groove_width,
                  self.groove_tool):
            w.setEnabled(on)
        if on:
            self._refresh_limits()   # the depth ceiling is measured on first use

    def _update_groove_angle(self) -> None:
        """Included V angle read-out: 2·atan((width/2) / depth)."""
        import math as _math
        d = max(self.groove_depth.value(), 1e-6)
        ang = 2.0 * _math.degrees(_math.atan((self.groove_width.value() / 2.0) / d))
        self.groove_angle_lbl.setText(f"{ang:.0f}°")

    def _bridge_relief_spinboxes(self) -> list[Numeric]:
        return [self.bridge_relief_width, self.bridge_relief_depth,
                self.bridge_relief_taper, self.bridge_relief_clamp,
                self.bridge_relief_rext, self.bridge_relief_rint]

    def _refresh_bridge_relief_shape(self, *_a) -> None:
        """Say what the U the numbers describe actually comes out as.

        The two radii do not act independently of the width and depth: past
        `(a**2 + d**2) / 2d` on their sum the section has no straight ramp left
        and `blends._fit_radii` shrinks both to fit. A maker turning the radius
        up and seeing the shape stop changing deserves to be told why, and the
        ramp angle is the number that decides the finishing stepover anyway."""
        if not hasattr(self, "_bridge_relief_shape"):
            return
        from guildmodel.core.geometry.blends import scoop_ramp_angle
        import math
        w = self.bridge_relief_width.value()
        d = self.bridge_relief_depth.value()
        asked_e = self.bridge_relief_rext.value()
        asked_i = self.bridge_relief_rint.value()
        theta, re, ri = scoop_ramp_angle(max(w / 2.0, 1e-9), max(d, 1e-9),
                                          asked_e, asked_i)
        txt = f"U wall {math.degrees(float(theta)):.1f}°"
        if abs(float(re) - asked_e) > 0.05 or abs(float(ri) - asked_i) > 0.05:
            txt += (f" · radii capped to {float(re):.2f} / {float(ri):.2f} mm "
                    f"by this width and depth")
        self._bridge_relief_shape.setText(txt)

    def _on_bridge_relief_toggled(self, on: bool) -> None:
        """Gray out the bridge-relief controls when the groove is off."""
        for sb in self._bridge_relief_spinboxes():
            sb.setEnabled(on)

    def _on_bezel_toggled(self, *_a) -> None:
        """Gray out the bezel controls when it is off, and each face's own numbers
        when that face is not being cut — so the enabled fields are exactly the
        ones that reach the model."""
        on = self.bezel_enable.isChecked()
        face = self.bezel_face.currentIndex()          # 0 post · 1 ant · 2 both
        self.bezel_face.setEnabled(on)
        for sb in (self.bezel_width, self.bezel_angle, self.bezel_clamp):
            sb.setEnabled(on and face in (0, 2))
        for sb in (self.bezel_ant_width, self.bezel_ant_angle):
            sb.setEnabled(on and face in (1, 2))

    def _splay_spinboxes(self) -> list[Numeric]:
        return [self.splay_run, self.splay_dev_center, self.splay_dev_end,
                self.splay_angle_center, self.splay_angle_middle,
                self.splay_angle_end, self.splay_seam, self.splay_clamp,
                self.splay_feather, self.splay_gap]

    def _on_splay_toggled(self, on: bool) -> None:
        """Gray out the pad-splay controls when the chamfer is off."""
        for sb in self._splay_spinboxes():
            sb.setEnabled(on)
        self.splay_toric.setEnabled(on)
        self.splay_noncontig.setEnabled(on)
        self._on_splay_toric_toggled(self.splay_toric.isChecked())
        self._on_splay_noncontig_toggled(self.splay_noncontig.isChecked())

    def _on_splay_toric_toggled(self, toric: bool) -> None:
        """Middle/end angles only apply in toric mode."""
        on = self.splay_enable.isChecked() and toric
        self.splay_angle_middle.setEnabled(on)
        self.splay_angle_end.setEnabled(on)

    def _on_splay_noncontig_toggled(self, split: bool) -> None:
        """The center gap only means anything once the cut is non-contiguous."""
        self.splay_gap.setEnabled(self.splay_enable.isChecked() and split)

    def seed_pad_splay_angle(self, deg: float) -> None:
        """Seed the splay angle from the drawing's forming bridge angle — only
        while the splay is untouched (disabled and all angles at the default)."""
        d = PadSplayParams()
        if self.splay_enable.isChecked() or deg <= 0.0:
            return
        if any(sb.value() != default for sb, default in (
                (self.splay_angle_center, d.angle_center_deg),
                (self.splay_angle_middle, d.angle_middle_deg),
                (self.splay_angle_end, d.angle_end_deg))):
            return
        for sb in (self.splay_angle_center, self.splay_angle_middle,
                   self.splay_angle_end):
            sb.blockSignals(True)
            sb.setValue(deg)
            sb.blockSignals(False)

    def seed_pad_splay_run(self, run_mm: float) -> None:
        """Seed the splay run from THIS frame's geometry (bottom-center to just
        past the lower nosepad SCULPT line) — only while untouched, same guard
        as the angle seed."""
        d = PadSplayParams()
        if (self.splay_enable.isChecked() or run_mm <= 0.0
                or self.splay_run.value() != d.run_mm):
            return
        self.splay_run.blockSignals(True)
        self.splay_run.setValue(run_mm)
        self.splay_run.blockSignals(False)

    def _castle_spinboxes(self) -> list[Numeric]:
        boxes = [
            self.zone_endpiece, self.zone_bridge, self.zone_nosepad,
            self.hinge_pocket_depth, self.hinge_pocket_angle, self.inlay_depth,
            self.zone_eyewire_superior, self.zone_eyewire_inferior,
        ]
        for ext_sb, int_sb in self.footing_spins.values():
            boxes += [ext_sb, int_sb]
        return boxes

    def _on_castle_spin(self) -> None:
        self._refresh_zone_list()
        self.castle_changed.emit()

    # ------------------------------------------------------- what fits (limits)
    #
    # `core.project.limits` derives the safe range of every Model / Stock number
    # from the rest of the project; this is the part that knows which widget each
    # of its keys belongs to and when to ask again. Nothing here writes a value:
    # a number that no longer fits is marked by its own `ParamSlider`, never
    # rewritten, so opening a project whose nosepad no longer fits its stock says
    # so instead of quietly shortening the tower.

    def _limit_targets(self) -> dict[str, Numeric]:
        """Widget per `core.project.limits` key."""
        return {
            "zones.endpiece_mm": self.zone_endpiece,
            "zones.bridge_mm": self.zone_bridge,
            "zones.nosepad_mm": self.zone_nosepad,
            "zones.eyewire_superior_mm": self.zone_eyewire_superior,
            "zones.eyewire_inferior_mm": self.zone_eyewire_inferior,
            "hinge_pocket_depth_mm": self.hinge_pocket_depth,
            "hinge_pocket_angle_deg": self.hinge_pocket_angle,
            "pad_splay.anterior_clamp_mm": self.splay_clamp,
            "pad_splay.seam_blend_mm": self.splay_seam,
            "pad_splay.gap_mm": self.splay_gap,
            "eyewire_bezel.anterior_clamp_mm": self.bezel_clamp,
            "eyewire_bezel.anterior_width_mm": self.bezel_ant_width,
            "bridge_relief.anterior_clamp_mm": self.bridge_relief_clamp,
            "bridge_relief.depth_mm": self.bridge_relief_depth,
            "bridge_relief.exterior_radius_mm": self.bridge_relief_rext,
            "bridge_relief.interior_radius_mm": self.bridge_relief_rint,
            "lens_groove.anterior_offset_mm": self.groove_offset,
            "lens_groove.depth_mm": self.groove_depth,
            "lens_groove.width_mm": self.groove_width,
            "stock.pad_block_length_mm": self.pad_length,
            "stock.pad_block_width_mm": self.pad_width,
        }

    #: Partitions whose groove ceiling is kept: the fronts of a project.
    _GROOVE_KEPT = 4

    def _groove_depth_ceiling(self) -> float | None:
        """The deepest groove this drawing's apertures survive, or None.

        Costs a castle re-partition per probe — about 0.6 s for the search — so
        it is computed only when the groove is actually on, and cached against
        the partition it was measured from: the last few, so a switch to a
        temple's tab and back does not probe again (C7 of the 2026-12-05 hunt:
        84 to 104 ms of a 150 to 164 ms switch). None while the groove is off
        leaves the depth control its full range; nothing is being built from it.
        """
        part = getattr(self, "_partition", None)
        if part is None or not self.groove_enable.isChecked():
            return None
        for seen, ceiling in self._groove_ceilings:
            if seen is part:
                return ceiling
        from guildmodel.core.project import limits

        try:
            ceiling = limits.max_groove_depth(part, high=self.groove_depth.hard_range()[1])
        except Exception:
            ceiling = None        # never let a probe stop the panel from painting
        # the partition is held, so an id is never another's
        self._groove_ceilings = [(part, ceiling)] + self._groove_ceilings[:self._GROOVE_KEPT - 1]
        return ceiling

    def _refresh_limits(self) -> None:
        """Re-derive every safe range. Cheap, and idempotent.

        Writes no values, so it cannot loop back through the signals that call
        it — which is what lets it hang off `castle_changed` and `stock_changed`
        rather than needing a list of everything that might have moved.
        """
        if not self._limits_ready:
            return                # tabs still under construction
        from guildmodel.core.project.limits import (castle_limits,
                                                    edge_feature_limits)

        castle = self.castle_params()
        bounds = dict(castle_limits(castle, getattr(self, "_partition", None),
                                    self._groove_depth_ceiling(),
                                    getattr(self, "_hinge_polys", None)))
        widgets = dict(self._limit_targets())

        row = self.edge_list.currentRow()
        if 0 <= row < len(self._edge_features):
            for key, limit in edge_feature_limits(
                    castle, self._edge_features[row]).items():
                bounds[f"edge.{key}"] = limit
            widgets.update({"edge.width_mm": self.ef_width,
                            "edge.angle_deg": self.ef_angle,
                            "edge.radius_mm": self.ef_radius,
                            "edge.min_thickness_mm": self.ef_min_thickness})

        for path, widget in widgets.items():
            limit = bounds.get(path)
            if limit is not None and isinstance(widget, ParamSlider):
                widget.set_safe_range(limit.low, limit.high, limit.reason)

    def _refresh_temple_limits(self) -> None:
        """The Temple tab's pocket depth and angle, each against the other and
        the blank thickness (`limits.temple_limits`). Writes no values."""
        if not hasattr(self, "temple_hinge_angle"):
            return                # tabs still under construction
        from guildmodel.core.project.limits import temple_limits

        bounds = temple_limits(TempleParams(
                                   blank_thickness_mm=self.temple_blank_thickness.value(),
                                   hinge_pocket_depth_mm=self.temple_hinge_depth.value(),
                                   hinge_pocket_angle_deg=self.temple_hinge_angle.value()),
                               getattr(self, "_hinge_polys", None),
                               getattr(self, "_hinge_outline", None))
        for path, widget in (("hinge_pocket_depth_mm", self.temple_hinge_depth),
                             ("hinge_pocket_angle_deg", self.temple_hinge_angle)):
            limit = bounds.get(path)
            if limit is not None:
                widget.set_safe_range(limit.low, limit.high, limit.reason)
            else:
                widget.set_safe_range(*widget.hard_range())

    def _connect_live_handles(self) -> None:
        """Every Model-tab handle reports while it is being dragged.

        Found by walking the tab rather than listed, so a control added later is
        live without anyone remembering this method — the failure mode of a list
        is one slider that drags dead, which looks like a broken slider rather
        than a missing connection.

        The **Stock** tab is deliberately not walked. Its numbers move the ghost
        box drawn around the part, not the part. Feeding them into the model
        rebuild would make dragging a blank dimension the most expensive thing
        here and buy nothing; they report on `stock_sliding` instead, which
        moves the ghost alone.
        """
        for handle in self.widget(self._tab_castle).findChildren(ParamSlider):
            handle.sliding.connect(self.castle_sliding)

    def out_of_range_paths(self) -> list[tuple[str, str]]:
        """`(schema path, what is wrong)` for every control outside its safe range.

        The panel marks each one in place; this is how the rest of the app can
        say the same thing in a job's issue list, where a maker looks before
        posting rather than while dragging.
        """
        out: list[tuple[str, str]] = []
        for path, widget in self._limit_targets().items():
            if isinstance(widget, ParamSlider) and widget.out_of_range():
                lo, hi = widget.safe_range()
                out.append((path, f"{widget.value():g} is outside {lo:g}–{hi:g}"))
        return out

    # ------------------------------------------------------------------ Stock tab

    def _build_stock_tab(self, lay: QVBoxLayout) -> None:
        self._build_stock_group(lay)

    def _build_stock_group(self, lay: QVBoxLayout) -> None:
        grp = self._fold("Stock", lay)
        form = QFormLayout(grp)
        form.setLabelAlignment(Qt.AlignmentFlag.AlignRight)

        self.blank_length = _slider(170.0, 50.0, 300.0, step=1.0, decimals=1)
        self.blank_width = _slider(85.0, 30.0, 200.0, step=1.0, decimals=1)
        self.blank_thickness = _slider(6.0, 1.0, 12.0, step=0.5, decimals=1)
        form.addRow("Blank length:", self.blank_length)
        form.addRow("Blank width:", self.blank_width)
        form.addRow("Blank thickness:", self.blank_thickness)

        # Where the drawing sits on the blank (2026-10-14). Not wired to
        # stock_changed: moving the drawing is a geometry reload, which the
        # window does (`_on_front_placement_changed`).
        self.front_origin_from_drawing = QCheckBox("Origin from drawing")
        self.front_origin_from_drawing.setChecked(True)
        self.front_origin_from_drawing.setToolTip(
            "Cut the front where it was drawn: the drawing's origin is the blank's "
            "center, as GuildDraw's stock blank guide shows it, so drawings laid out "
            "against one origin register alike.\nOff centers the outline on the blank, "
            "for a drawing that was not drawn on its blank.")
        self.front_origin_from_drawing.toggled.connect(self.front_placement_changed)
        form.addRow("", self.front_origin_from_drawing)

        # The pre-formed blank (M25): the sheet pressed to the Forming view's
        # curve before it is cut; the target is the formed model, the stock
        # the formed slab, and the eyewires and the perimeter follow the curve.
        # A short label: a checkbox does not wrap, and the long one set the tab's
        # least width a hundred pixels past every other tab's
        self.preformed = QCheckBox("Pre-formed blank")
        self.preformed.setToolTip(
            "Cut the front after pressing: the blank is the slab pressed to the\n"
            "Forming view's base curve and face form, the target the formed model,\n"
            "and the eyewires and the perimeter follow the curve, so nothing\n"
            "ovalizes and the bridge does not draw in. A pressed sheet carries no\n"
            "pad block. The lens groove cannot follow a curved rim in three axes:\n"
            "groove by hand after forming, or cut the apertures first.")
        self.preformed.toggled.connect(self._on_preformed_toggled)
        self.preformed.toggled.connect(self.stock_changed)
        form.addRow("", self.preformed)
        self.apertures_first = QCheckBox("Apertures and groove first")
        self.apertures_first.setToolTip(
            "The hybrid: cut the eyewires and the groove flat, press the part\n"
            "in the post-cut dies, and nest the curved blank for the rest.\n"
            "Trades the bridge's draw-in for a correct groove.")
        self.apertures_first.setEnabled(False)
        self.apertures_first.toggled.connect(self.stock_changed)
        form.addRow("", self.apertures_first)

        self.use_pad_block = QCheckBox("Add nosepad pad block")
        self.use_pad_block.setChecked(True)
        self.use_pad_block.setToolTip(
            "Add a raised pad block for the tall nosepad towers.")
        form.addRow("", self.use_pad_block)

        self.pad_length = _slider(45.0, 10.0, 120.0, step=1.0, decimals=1)
        self.pad_width = _slider(45.0, 10.0, 120.0, step=1.0, decimals=1)
        self.pad_thickness = _slider(4.0, 0.5, 10.0, step=0.5, decimals=1)
        form.addRow("Pad block length:", self.pad_length)
        form.addRow("Pad block width:", self.pad_width)
        form.addRow("Pad block thickness:", self.pad_thickness)

        for sb in (self.blank_length, self.blank_width, self.blank_thickness,
                   self.pad_length, self.pad_width, self.pad_thickness):
            sb.valueChanged.connect(self.stock_changed)
            sb.sliding.connect(self.stock_sliding)
        self.use_pad_block.toggled.connect(self._on_pad_block_toggled)
        self.use_pad_block.toggled.connect(self.stock_changed)


    def _on_preformed_toggled(self, on: bool) -> None:
        """A pressed sheet carries no pad block; the hybrid is its option."""
        self.apertures_first.setEnabled(bool(on))
        if on and self.use_pad_block.isChecked():
            self.use_pad_block.setChecked(False)
        self.use_pad_block.setEnabled(not on)

    def _on_pad_block_toggled(self, on: bool) -> None:
        """Gray out the pad-block dimensions when the pad block is off."""
        for sb in (self.pad_length, self.pad_width, self.pad_thickness):
            sb.setEnabled(on)

    def _on_temple_snap_toggled(self, on: bool) -> None:
        """Stock side and the across-blank placement only matter when snapping to
        the blank; invalidate the path."""
        self.temple_stock_side.setEnabled(on)
        self.temple_origin_from_drawing.setEnabled(on)
        self.cam_changed.emit()

    # ------------------------------------------------------------------ Temple tab

    def _build_temple_tab(self, lay: QVBoxLayout) -> None:
        d = TempleParams()
        grp = self._fold("Temple", lay)
        grp.setToolTip("A flat temple: ENGRAVING grooves on top + an OUTLINE through-cut.")
        form = QFormLayout(grp)
        form.setLabelAlignment(Qt.AlignmentFlag.AlignRight)
        self.temple_blank_length = _spinbox(d.blank_length_mm, 50.0, 300.0, step=1.0, decimals=1)
        self.temple_blank_width = _spinbox(d.blank_width_mm, 8.0, 80.0, step=1.0, decimals=1)
        self.temple_blank_thickness = _spinbox(d.blank_thickness_mm, 1.0, 12.0, step=0.5, decimals=1)
        form.addRow("Blank length:", self.temple_blank_length)
        form.addRow("Blank width:", self.temple_blank_width)
        form.addRow("Blank thickness:", self.temple_blank_thickness)
        self.temple_snap_blank = QCheckBox("Snap to blank end")
        self.temple_snap_blank.setChecked(d.snap_to_blank_end)
        self.temple_snap_blank.setToolTip(
            "Butt the hinge end against one end of the blank for cutting, so the "
            "injected core runs the temple's length and the profile never crosses it.")
        self.temple_snap_blank.toggled.connect(self._on_temple_snap_toggled)
        form.addRow("", self.temple_snap_blank)
        self.temple_stock_side = QComboBox()
        self.temple_stock_side.addItems(["right", "left"])
        self.temple_stock_side.setCurrentText(d.stock_side)
        self.temple_stock_side.setToolTip(
            "Which blank end the hinge registers to (when 'Snap to blank end' is on).")
        self.temple_stock_side.currentIndexChanged.connect(self.cam_changed)
        self.temple_stock_side.setEnabled(d.snap_to_blank_end)
        form.addRow("Stock side:", self.temple_stock_side)
        # Across the blank (2026-10-14): the drawing's zero line is the core line.
        self.temple_origin_from_drawing = QCheckBox("Origin from drawing")
        self.temple_origin_from_drawing.setChecked(d.origin_from_drawing)
        self.temple_origin_from_drawing.setToolTip(
            "Keep the drawing's zero line on the blank's center line, where the core "
            "runs: the temple sits across the blank exactly as drawn, and the core "
            "guide shows how it sits against the core.\nOff centers the temple's "
            "width on the blank, as every earlier project did (when 'Snap to blank "
            "end' is on).")
        self.temple_origin_from_drawing.toggled.connect(self.cam_changed)
        self.temple_origin_from_drawing.setEnabled(d.snap_to_blank_end)
        form.addRow("", self.temple_origin_from_drawing)
        self.temple_core_width = _spinbox(d.core_guide_width_mm, 0.5, 10.0, step=0.1, decimals=1)
        self.temple_core_width.setToolTip(
            "Width of the core guide: the bar the 3D view draws down the blank's "
            "center line where the injected core runs. A reference only; nothing is cut.")
        form.addRow("Core guide width:", self.temple_core_width)
        self.temple_core_length = _spinbox(d.core_guide_length_mm, 10.0, 300.0, step=1.0, decimals=1)
        self.temple_core_length.setToolTip(
            "Length of the core guide, in from the hinge end. A reference only; nothing is cut.")
        form.addRow("Core guide length:", self.temple_core_length)

        self.temple_engrave_depth = _spinbox(d.engrave_depth_mm, 0.0, 3.0, step=0.05, decimals=2)
        self.temple_engrave_depth.setToolTip("Groove depth below the top face.")
        form.addRow("Engrave depth:", self.temple_engrave_depth)
        self.temple_engrave_stepdown = _spinbox(
            d.engrave_stepdown_mm, 0.05, 3.0, step=0.05, decimals=2)
        self.temple_engrave_stepdown.setToolTip(
            "Depth per engraving pass. A groove deeper than this is cut in several "
            "passes\ninstead of one plunge to full depth — engraving bits are the "
            "most slender in the program.")
        form.addRow("Engrave depth/pass:", self.temple_engrave_stepdown)
        self.temple_engrave_tool = QComboBox()
        self.temple_engrave_tool.addItems(_tool_names())
        self.temple_engrave_tool.setCurrentText(d.engrave_tool)
        self.temple_engrave_tool.setToolTip("Bit for the ENGRAVING grooves.")
        form.addRow("Engrave tool:", self.temple_engrave_tool)
        self.temple_engrave_centerline = QCheckBox("Engrave text as stroke centerlines")
        self.temple_engrave_centerline.setChecked(d.engrave_centerline)
        self.temple_engrave_centerline.setToolTip(
            "Engrave text as one center line down each stroke instead of tracing "
            "the glyph outlines. A curve drawn on the ENGRAVING layer is not "
            "text: a closed curve is cut out as a filled shape to the engraving "
            "depth, a closed curve inside it is left standing, and an open curve "
            "is traced as a stroke. Over a DXF, which cannot tell text from "
            "drawing, this option applies to every closed curve.")
        self.temple_engrave_centerline.toggled.connect(self.cam_changed)
        form.addRow("", self.temple_engrave_centerline)
        self.temple_hinge_depth = _slider(d.hinge_pocket_depth_mm, 0.0, 3.0,
                                          decimals=1)
        self.temple_hinge_depth.setToolTip(
            "Pocket floor sits this far below the top face at the anterior edge.")
        form.addRow("Component pocket depth:", self.temple_hinge_depth)
        self.temple_hinge_angle = _slider(d.hinge_pocket_angle_deg, -15.0, 15.0,
                                          step=0.5, decimals=1, suffix="°")
        self.temple_hinge_angle.setToolTip(
            "Tilts the pocket floor to offset splay built into the hinge.\n"
            "The anterior (hinge-end) edge stays at the pocket depth; a positive\n"
            "angle makes the posterior edge deeper, and a negative angle makes it\n"
            "shallower.")
        form.addRow("Component pocket angle:", self.temple_hinge_angle)
        for w in (self.temple_hinge_depth, self.temple_hinge_angle):
            w.valueChanged.connect(self._refresh_temple_limits)
        self.temple_inlay_depth = _spinbox(d.inlay_depth_mm, 0.0, 6.0, step=0.05, decimals=2)
        self.temple_inlay_depth.setToolTip(
            "The depth a seat starts at when its INLAY curve first arrives from the "
            "drawing. Each seat then keeps its own depth in the Inlays list below. "
            "The shop default is in Preferences ▸ Parts.")
        form.addRow("Inlay depth:", self.temple_inlay_depth)
        self.temple_hinge_tool = QComboBox()
        self.temple_hinge_tool.addItems(_tool_names())
        self.temple_hinge_tool.setCurrentText(d.hinge_tool)
        self.temple_hinge_tool.setToolTip("End mill for the COMPONENT pockets.")
        form.addRow("Component tool:", self.temple_hinge_tool)
        self.temple_profile_tool = QComboBox()
        self.temple_profile_tool.addItems(_tool_names())
        self.temple_profile_tool.setCurrentText(d.profile_tool)
        form.addRow("Profile tool:", self.temple_profile_tool)
        self.temple_emboss_tool = QComboBox()
        self.temple_emboss_tool.addItems(_tool_names())
        self.temple_emboss_tool.setCurrentText(d.emboss_tool)
        self.temple_emboss_tool.setToolTip(
            "The ball nose that cuts a debossed mesh: it rides the mesh's surface "
            "over its footprint, on this temple's hinge face in the temple program "
            "and on its outer face in a two-sided job's anterior setup.")
        form.addRow("Emboss tool:", self.temple_emboss_tool)

        for w in (self.temple_blank_length, self.temple_blank_width,
                  self.temple_blank_thickness, self.temple_engrave_depth,
                  self.temple_engrave_stepdown, self.temple_hinge_depth,
                  self.temple_hinge_angle, self.temple_inlay_depth,
                  self.temple_core_width, self.temple_core_length):
            w.valueChanged.connect(self.cam_changed)
        self.temple_blank_thickness.valueChanged.connect(self._refresh_temple_limits)
        self.temple_engrave_tool.currentIndexChanged.connect(self.cam_changed)
        self.temple_hinge_tool.currentIndexChanged.connect(self.cam_changed)
        self.temple_profile_tool.currentIndexChanged.connect(self.cam_changed)
        self.temple_emboss_tool.currentIndexChanged.connect(self.cam_changed)

        # The tip bend (2.3): the temple's `TipBendParams`, read from the
        # drawing's `tip_bend` block and drawn by the draft view. Titled
        # Forming, as GuildDraw titles the temple's section, with the same
        # three names. Never machined.
        bend = self._fold("Forming", lay,
                          tip="The tip bend the draft view and the blueprint draw: the "
                              "temple is cut flat and bent at the bench. Nothing here "
                              "reaches the program.", key=TIP_BEND_FOLD)
        bend_form = QFormLayout(bend)
        bend_form.setLabelAlignment(Qt.AlignmentFlag.AlignRight)
        tb = d.tip_bend
        self.temple_bend_length = _spinbox(tb.length_to_bend_mm, 0.0, 300.0, step=1.0, decimals=1)
        self.temple_bend_length.setSpecialValueText("Auto")
        self.temple_bend_length.setToolTip(
            "From the hinge end of the outline to the ear point, the middle of the "
            "bend. Auto is the drawn length less 37 mm, the drop the trade bends.")
        bend_form.addRow("Length to bend:", self.temple_bend_length)
        self.temple_bend_angle = _spinbox(tb.drop_angle_deg, 0.0, 90.0, step=1.0, decimals=1,
                                          suffix="°")
        self.temple_bend_angle.setSpecialValueText("Straight")
        self.temple_bend_angle.setToolTip(
            "The downward angle of the drop. 0 leaves the temple straight, as the "
            "library draws it; the trade bends 45 to 55°.")
        bend_form.addRow("Downward angle:", self.temple_bend_angle)
        self.temple_bend_radius = _spinbox(tb.bend_radius_mm, 0.5, 100.0, step=1.0, decimals=1)
        self.temple_bend_radius.setToolTip(
            "The bend's radius at the core, which keeps its length. Nothing in the "
            "trade publishes one; 15 mm is the research's default.")
        bend_form.addRow("Bend radius:", self.temple_bend_radius)
        self.temple_bend_inward = _spinbox(tb.inward_angle_deg, 0.0, 45.0, step=1.0, decimals=1,
                                           suffix="°")
        self.temple_bend_inward.setSpecialValueText("None")
        self.temple_bend_inward.setToolTip(
            "How far the temple turns toward the head, seen from above, from the "
            "inward bend's start to the ear point; the drop keeps that heading. "
            "The trade bends 10 to 20°; nothing in the drawing says it.")
        bend_form.addRow("Inward angle:", self.temple_bend_inward)
        self.temple_bend_inward_start = _spinbox(tb.inward_start_mm, 0.0, 300.0, step=1.0,
                                                 decimals=1)
        self.temple_bend_inward_start.setSpecialValueText("Auto")
        self.temple_bend_inward_start.setToolTip(
            "Where the inward bend begins, from the hinge end. Auto is 40 % of the "
            "length to bend.")
        bend_form.addRow("Inward bend from:", self.temple_bend_inward_start)
        self.temple_bend_readout = QLabel("")
        self.temple_bend_readout.setObjectName("mutedSmallLabel")
        self.temple_bend_readout.setWordWrap(True)
        bend_form.addRow("", self.temple_bend_readout)
        for w in (self.temple_bend_length, self.temple_bend_angle, self.temple_bend_radius,
                  self.temple_bend_inward, self.temple_bend_inward_start):
            w.valueChanged.connect(self.cam_changed)
            w.valueChanged.connect(self.tip_bend_changed)

        # This temple's seats (§8a): the drawing's INLAY curves, one row each.
        self.inlays_temple = InlaysGroup("temple", _tool_names())
        self.inlays_temple.changed.connect(self.cam_changed)
        self._fold_inlays("Inlays", lay, self.inlays_temple, key=INLAYS_TEMPLE_FOLD)
        # This temple's meshes (2026-11-02): a deboss on either face is cut.
        # Their edits fire sculpts_changed, which rebuilds the part on the 3D
        # page and drops its cached model otherwise (cam_changed did the first
        # alone, and a deboss removed on the 2D page stayed in the model).
        self.embossing_temple = EmbossingGroup("temple")
        self._fold_embossing(EMBOSSING_TEMPLE_FOLD, lay, self.embossing_temple,
                             self.sculpts_changed)

    # ------------------------------------------------------------------ Base Curve tab

    def _build_block_tab(self, lay: QVBoxLayout) -> None:
        d = BaseCurveBlockParams()
        grp = self._fold("Base-Curve Holding Block", lay)
        grp.setToolTip("Acetal block: the lens shape cut free, with M4 mounting holes.")
        form = QFormLayout(grp)
        form.setLabelAlignment(Qt.AlignmentFlag.AlignRight)
        self.block_blank_length = _spinbox(d.blank_length_mm, 30.0, 150.0, step=1.0, decimals=1)
        self.block_blank_width = _spinbox(d.blank_width_mm, 30.0, 150.0, step=1.0, decimals=1)
        # 4 decimals so imperial gauges round-trip exactly (3/16" = 4.7625 mm).
        self.block_blank_thickness = _spinbox(d.blank_thickness_mm, 3.0, 20.0, step=0.0125, decimals=4)
        form.addRow("Blank length:", self.block_blank_length)
        form.addRow("Blank width:", self.block_blank_width)
        form.addRow("Blank thickness:", self.block_blank_thickness)

        self.block_profile_tool = QComboBox()
        self.block_profile_tool.addItems(_tool_names())
        self.block_profile_tool.setCurrentText(d.profile_tool)
        form.addRow("Profile tool:", self.block_profile_tool)

        hg = self._fold("Mounting Holes", lay,
                        "The M4 clearance holes that bolt the block to the press.")
        hf = QFormLayout(hg)
        hf.setLabelAlignment(Qt.AlignmentFlag.AlignRight)
        self.block_hole_count = QSpinBox()
        self.block_hole_count.setKeyboardTracking(False)   # settles on Enter or a click away
        self.block_hole_count.setRange(0, 6)
        self.block_hole_count.setValue(d.hole_count)
        hf.addRow("Hole count:", self.block_hole_count)
        self.block_hole_spacing = _spinbox(d.hole_spacing_mm, 4.0, 40.0, step=1.0, decimals=1)
        hf.addRow("Hole spacing:", self.block_hole_spacing)
        self.block_hole_diameter = _spinbox(d.hole_diameter_mm, 1.0, 10.0, step=0.1, decimals=2)
        hf.addRow("Hole Ø:", self.block_hole_diameter)
        self.block_hole_arrangement = QComboBox()
        self.block_hole_arrangement.addItems(["inline", "triangle"])
        self.block_hole_arrangement.setCurrentText(d.hole_arrangement)
        hf.addRow("Arrangement:", self.block_hole_arrangement)
        self.block_drill_tool = QComboBox()
        self.block_drill_tool.addItems(_tool_names())
        self.block_drill_tool.setCurrentText(d.drill_tool)
        hf.addRow("Drill tool:", self.block_drill_tool)
        self.block_peck_depth = _spinbox(d.peck_depth_mm, 0.2, 5.0, step=0.1, decimals=2)
        hf.addRow("Peck depth:", self.block_peck_depth)
        self.block_breakthrough = _spinbox(d.drill_breakthrough_mm, 0.0, 5.0, step=0.1, decimals=2)
        hf.addRow("Breakthrough:", self.block_breakthrough)

        for w in (self.block_blank_length, self.block_blank_width,
                  self.block_blank_thickness,
                  self.block_hole_spacing,
                  self.block_hole_diameter, self.block_peck_depth, self.block_breakthrough):
            w.valueChanged.connect(self.cam_changed)
        self.block_hole_count.valueChanged.connect(self.cam_changed)
        for cb in (self.block_profile_tool,
                   self.block_hole_arrangement, self.block_drill_tool):
            cb.currentIndexChanged.connect(self.cam_changed)

    # ------------------------------------------------------------------ zones

    def _build_zones_group(self, lay: QVBoxLayout) -> None:
        grp = self._fold("Zones", lay)
        glay = QVBoxLayout(grp)

        self.zones_status = QLabel("No SCULPT zones — load a frame DXF.")
        self.zones_status.setWordWrap(True)
        self.zones_status.setObjectName("hintLabel")
        glay.addWidget(self.zones_status)

        self.zone_list = _ZoneList()
        self.zone_list.setMouseTracking(True)
        self.zone_list.setFixedHeight(140)
        self.zone_list.itemEntered.connect(
            lambda item: self.zone_hovered.emit(item.data(Qt.ItemDataRole.UserRole))
        )
        self.zone_list.pointer_left.connect(lambda: self.zone_hovered.emit(""))
        self.zone_list.setToolTip(
            "Double-click a zone to override its height for this drawing only.\n"
            "Overridden zones are marked ✎; clear the box to go back to the "
            "per-kind default above."
        )
        self.zone_list.itemDoubleClicked.connect(self._on_zone_double_clicked)
        glay.addWidget(self.zone_list)

        self.zone_reset_btn = QPushButton("Clear zone overrides")
        self.zone_reset_btn.setEnabled(False)
        self.zone_reset_btn.clicked.connect(self._clear_zone_overrides)
        glay.addWidget(self.zone_reset_btn)


    def _on_zone_double_clicked(self, item) -> None:
        """Edit one zone's height, overriding the per-kind default. Keyed by zone
        *name*, so a drawing with two bridge bars (an opening splitting the
        bridge) can give each its own height."""
        name = item.data(Qt.ItemDataRole.UserRole)
        zone = next((z for z in self._partition.zones if z.name == name), None)
        if zone is None:
            return
        current = self._zone_overrides.get(
            name, self._castle_zone_thicknesses().for_kind(zone.kind)
            if zone.kind != "generic" else 4.0)
        # An override answers to this zone's own footprint, which is the whole
        # point of having one: a nosepad that runs off the pad block does not
        # get the block's height just because its twin does.
        from guildmodel.core.project.limits import stock_ceiling

        ceiling = stock_ceiling(self.stock_definition(), zone.polygon)
        value, ok = QInputDialog.getDouble(
            self, "Zone height",
            f"{name} height (mm) — {ceiling:g} mm of stock over it:",
            current, 0.0, ceiling, 2)
        if not ok:
            return
        self._zone_overrides[name] = value
        self._refresh_zone_list()
        self.castle_changed.emit()

    def _clear_zone_overrides(self) -> None:
        if not self._zone_overrides:
            return
        self._zone_overrides.clear()
        self._refresh_zone_list()
        self.castle_changed.emit()

    def set_hinges(self, hinge_polys, outline=None) -> None:
        """The active component's HINGE polygons (and outline, which tells a
        temple's hinge end). The pocket angle's range is measured on them."""
        self._hinge_polys = list(hinge_polys or [])
        self._hinge_outline = outline
        self._refresh_limits()
        self._refresh_temple_limits()

    def set_inlay_geometry(self, polys, hinges) -> None:
        """The active component's INLAY seats (§8a), in containment order, with
        the HINGE polygons they may sit in: the Inlays group of the active kind
        reconciles its rows to them, so the list is always the drawing's."""
        kind = getattr(self, "_component_kind", ComponentKind.FRAME_FRONT)
        if kind in (ComponentKind.TEMPLE_RIGHT, ComponentKind.TEMPLE_LEFT):
            self.inlays_temple.set_geometry(
                polys, hinges, default_depth_mm=self.temple_inlay_depth.value())
        elif kind == ComponentKind.FRAME_FRONT:
            self.inlays_front.set_geometry(
                polys, hinges, default_depth_mm=self.inlay_depth.value())

    def set_zones(self, partition) -> None:
        """Populate the zone inspector from a CastlePartition (or None)."""
        self._partition = partition
        # Both are measured against the drawing: the stock ceilings from where
        # each zone's footprint stands, the groove ceiling from how far the
        # apertures can shrink. The groove's is kept per partition
        # (`_groove_depth_ceiling`), so a new drawing's is probed afresh and
        # a tab switch back to the same front is not.
        # The edge-feature span picker lists this drawing's zones (M17), so it has
        # to be rebuilt whenever the drawing changes.
        if hasattr(self, "ef_zones"):
            self._refresh_edge_zone_choices()
            row = self.edge_list.currentRow()
            if 0 <= row < len(self._edge_features):
                self._on_edge_selected(row)
        if partition is None:
            self.zones_status.setText(
                "No SCULPT zones — draw 5 section cuts per side in GuildDraw."
            )
        elif partition.matched:
            rims = (", a standard half per rim"
                    if getattr(partition, "halves", False) else "")
            self.zones_status.setText(
                f"{len(partition.zones)} zones — standard castle layout{rims}."
            )
        elif partition.classified:
            # Not the reference 5-cuts-per-side castle, but every zone is named,
            # so the castle builds — an aviator's brow bar, an extra section cut.
            kinds = ", ".join(sorted({z.kind for z in partition.zones}))
            self.zones_status.setText(
                f"{len(partition.zones)} zones — non-standard layout ({kinds}). "
                "Double-click a zone to set its height."
            )
        else:
            self.zones_status.setText(
                "⚠ Generic zones — the castle needs the 5-cuts-per-side layout."
            )
        self._refresh_zone_list()

    def _refresh_zone_list(self) -> None:
        self.zone_list.clear()
        if self._partition is None:
            self.zone_reset_btn.setEnabled(False)
            return
        # Drop overrides for zones this drawing no longer has, so a stale entry
        # can't silently apply to a same-named zone in a different frame.
        live = {z.name for z in self._partition.zones}
        self._zone_overrides = {k: v for k, v in self._zone_overrides.items()
                                if k in live}
        zones = self._castle_zone_thicknesses()
        for z in self._partition.zones:
            if z.kind == "generic":
                item = QListWidgetItem(f"⚠ {z.name} — unmatched")
                item.setForeground(Qt.GlobalColor.darkRed)
            elif z.name in self._zone_overrides:
                item = QListWidgetItem(
                    f"✎ {z.name} — {self._zone_overrides[z.name]:.1f} mm")
            else:
                item = QListWidgetItem(f"{z.name} — {zones.for_kind(z.kind):.1f} mm")
            item.setData(Qt.ItemDataRole.UserRole, z.name)
            self.zone_list.addItem(item)
        self.zone_reset_btn.setEnabled(bool(self._zone_overrides))

    # ---------------------------------------------------------------- Cut tab

    def _build_cut_tab(self, lay: QVBoxLayout) -> None:
        """Everyday cut controls — what the material dictates and the chip-load check.
        Universal (every component kind); the old 'CAM' tab split into Cut + Machine
        so the maker's routine choices aren't buried under machine setup (UX pass)."""
        self._build_material_group(lay)      # material (leads) + allowances
        self._build_feeds_group(lay)         # feeds & speeds: material row + per tool
        self._build_depth_group(lay)         # depth per pass + the pass read-out
        self._build_holding_group(lay)       # onion skin | hold-down tabs (M16)
        self._build_operations_group(lay)    # per-op enable/skip (M16)
        self._build_two_sided_group(lay)     # the flip (M24; frame-only)
        self._build_overrides_group(lay)     # per-component CAM overrides (M16)

    # ------------------------------------------------------------ Machine tab

    def _build_machine_tab(self, lay: QVBoxLayout) -> None:
        """Machine setup + the frame's toolpath detail (set once / expert). Machine
        target, clearances, Program Zero and the through-cut lead-in are universal;
        the default tool, per-op tools and relief strategy are frame-posterior-only
        and hide for temple/base-curve. The no-SCULPT profile fallback had a group
        of its own here until 2026-11-02 (a hard-coded tool list, its own tabs,
        nothing saved); it now cuts with the default tool, the Cut tab's depth per
        pass and the Holding group."""
        self._build_machine_tool_group(lay)  # controller + default tool
        self._build_program_zero_group(lay)  # G54 work datum
        self._build_leadin_group(lay)        # ramp angle + arc output (universal)
        self._build_op_tools_group(lay)      # per-op tools (frame-only)
        self._build_strategy_group(lay)      # relief strategy (frame-only)

    # ------------------------------------------------------------ per-tool feeds

    def tools_for_active_component(self) -> list[tuple[str, list[str]]]:
        """The tools the active component's program will use, in program order,
        each with the operations it cuts — what the Feeds & Speeds rows show.
        Mirrors the generators' tool choices (2026-09-27)."""
        kind = getattr(self, "_component_kind", ComponentKind.FRAME_FRONT)
        pairs: list[tuple[str, str]] = []
        if kind in (ComponentKind.TEMPLE_RIGHT, ComponentKind.TEMPLE_LEFT):
            pairs = [(self.temple_engrave_tool.currentText(), "Engraving"),
                     (self.temple_hinge_tool.currentText(), "Component Pockets")]
            # The seats on the hinge side post as Inlays, on the hinge tool
            # unless a seat names its own (§8a).
            for f in self.inlays_temple.features():
                if f.enabled and f.face == "posterior":
                    pairs.append((f.tool or self.temple_hinge_tool.currentText(), "Inlays"))
            pairs.append((self.temple_profile_tool.currentText(), "Temple Profile"))
        elif kind in (ComponentKind.BASE_CURVE_RIGHT, ComponentKind.BASE_CURVE_LEFT):
            pairs = [(self.block_drill_tool.currentText(), "Drill Holes"),
                     (self.block_profile_tool.currentText(), "Block Profile")]
        else:
            cam = self.cam_params()
            for op in POSTERIOR_OPS:
                pairs.append((cam.tool_for_op(op), op))
            # Features default to the fine tool, not the global one (castle_ops).
            pairs.append((cam.op_tools.get("Features") or cam.tool_for_op("Fine Relief"),
                          "Features"))
            for f in self.inlays_front.features():
                if f.enabled and f.face == "posterior":
                    pairs.append((f.tool or cam.tool_for_op("Inlays"), "Inlays"))
            if "Holes" in cam.op_tools:
                pairs.append((cam.op_tools["Holes"], "Holes"))
            if getattr(self, "groove_enable", None) is not None and self.groove_enable.isChecked():
                pairs.append((cam.op_tools.get("Lens Groove") or self.groove_tool.currentText(),
                              "Lens Groove"))
        out: dict[str, list[str]] = {}
        for name, op in pairs:
            if name:
                out.setdefault(name, []).append(op)
        return [(name, ops) for name, ops in out.items()]

    def tool_feed_rows(self) -> dict:
        """The live Feeds & Speeds rows, by tool name."""
        return dict(self._tool_rows)

    def _refresh_tool_feed_rows(self, *_args) -> None:
        """Rebuild the per-tool rows when the tool set changes; refresh their
        values and chip loads otherwise."""
        box = getattr(self, "_tool_rows_box", None)
        if box is None:
            return
        wanted = self.tools_for_active_component()
        key = [(name, tuple(ops)) for name, ops in wanted]
        if key != self._tool_rows_key:
            for row in self._tool_rows.values():
                box.removeWidget(row)
                row.setParent(None)
                row.deleteLater()
            self._tool_rows = {}
            for name, ops in wanted:
                row = _ToolFeedRow(name, ops)
                row.edited.connect(self._on_tool_feed_edited)
                row.reset.connect(self._on_tool_feed_reset)
                box.addWidget(row)
                self._tool_rows[name] = row
            self._tool_rows_key = key
        from guildmodel.gui import tool_store
        mat_name = self.posting_material_name()
        mat = material_store.material(mat_name)
        if hasattr(self, "_material_caption"):
            self._material_caption.setText(f"Material \u2014 {mat_name}")
        # The program's own feeds: this component's override, else the Cut tab's
        # material row when the component is cut from the project material, else
        # the preset — the same chain the post walks (`cam_params_for`).
        same = material_key(mat_name) == material_key(self.material_name())
        ov_feed = float(getattr(self, "ov_feed", None).value()) if hasattr(self, "ov_feed") else 0.0
        ov_spindle = float(self.ov_spindle.value()) if hasattr(self, "ov_spindle") else 0.0
        row_feed = float(self.feed_override.value()) if same else 0.0
        row_plunge = float(self.plunge_override.value()) if same else 0.0
        row_spindle = float(self.spindle_override.value()) if same else 0.0
        feed = ov_feed or row_feed or float(mat.get("feed_rate_mmpm", 0) or 0)
        plunge = row_plunge or float(mat.get("plunge_rate_mmpm", 0) or 0)
        spindle = ov_spindle or row_spindle or float(mat.get("spindle_rpm", 0) or 0)
        window = (mat.get("chip_load_min_mm"), mat.get("chip_load_max_mm"))
        for name, row in self._tool_rows.items():
            try:
                tool = tool_store.tool(name)
            except Exception:
                tool = {}
            try:
                spec = tool_store.spec(name)
                flutes, diameter = int(spec.flutes or 0), float(spec.diameter_mm or 0.0)
            except Exception:
                flutes, diameter = int(tool.get("flutes", 0) or 0), float(tool.get("diameter_mm", 0) or 0)
            resolved = resolve_tool_feeds(
                tool, default_feed=feed, default_plunge=plunge, default_spindle=spindle,
                override=self._tool_feeds.get(name))
            row.show_values(resolved, flutes, diameter, window)

    def _on_tool_feed_edited(self, name: str, field: str, value: float) -> None:
        cur = self._tool_feeds.get(name) or ToolFeeds()
        if value > 0:
            new = cur.model_copy(update={field: int(value) if field == "spindle_rpm" else float(value)})
        else:
            new = cur.model_copy(update={field: None})
        if new.is_empty():
            self._tool_feeds.pop(name, None)
        else:
            self._tool_feeds[name] = new
        self.cam_changed.emit()

    def _on_tool_feed_reset(self, name: str) -> None:
        if self._tool_feeds.pop(name, None) is not None:
            self.cam_changed.emit()
        else:
            self._refresh_tool_feed_rows()

    # mapping between schema literals and the combo display order
    _PZ_X = [("left", "Left edge"), ("center", "Center"), ("right", "Right edge")]
    _PZ_Y = [("bottom", "Bottom edge (near)"), ("center", "Center"), ("top", "Top edge (far)")]
    _PZ_Z = [("top", "Top of the blank"), ("bottom", "Bottom of the blank (the bed)")]
    _PZ_TIPS = {
        "x": "Where X0 is on the blank as it lies on the bed: its left edge, its\n"
             "center or its right edge.",
        "y": "Where Y0 is on the blank: the edge nearest you (bottom), its center\n"
             "or the far edge (top).",
        "z": "Where Z0 is. Top: the blank's top face as it lies. Bottom: the face\n"
             "the blank lies on — the spoilboard, or the top of the spacer or\n"
             "sub-table under it.",
        "shift": "Move the zero this far from the datum, in mm along the blank's own\n"
                 "axes (+X right, +Y away, +Z up), for a touch-off on a stop, a pin or\n"
                 "an edge that is not the blank's corner, or on a blank larger than\n"
                 "the stock box. 0 keeps the datum.",
        "shift_z": "Move the zero this far from the Z datum, up positive. Z0 on the\n"
                   "spoilboard under a 6 mm spacer, with the datum on the blank's\n"
                   "bottom: −6. 0 keeps the datum.",
    }

    def _build_program_zero_group(self, lay: QVBoxLayout) -> None:
        """Where the program's G54 work zero lands (BUILDPLAN M6.2, §11c): a datum
        on the stock box, and the shift from it. The *Fixture* mode went on
        2026-11-02; it posted the default datum's program with the lists grayed."""
        d = ProgramZero()
        grp = self._fold("Program Zero", lay,
                         "The G54 work datum: where the program's X0 Y0 Z0 sits "
                         "on the stock blank.")
        grp.setToolTip(
            "Where you touch off work zero: a corner, edge or center of the stock\n"
            "blank, shifted when you touch off somewhere else. In a two-sided job\n"
            "both setups read it on the blank as it lies for that setup.")
        form = QFormLayout(grp)
        form.setLabelAlignment(Qt.AlignmentFlag.AlignRight)

        def _combo(pairs, current, tip):
            cb = QComboBox()
            for _key, label in pairs:
                cb.addItem(label)
            cb.setCurrentIndex([k for k, _ in pairs].index(current))
            cb.setToolTip(tip)
            cb.currentIndexChanged.connect(self.cam_changed)
            return cb

        self.pz_x = _combo(self._PZ_X, d.x_ref, self._PZ_TIPS["x"])
        self.pz_y = _combo(self._PZ_Y, d.y_ref, self._PZ_TIPS["y"])
        self.pz_z = _combo(self._PZ_Z, d.z_ref, self._PZ_TIPS["z"])
        form.addRow("X datum:", self.pz_x)
        form.addRow("Y datum:", self.pz_y)
        form.addRow("Z datum:", self.pz_z)
        self.pz_shift_x = _spinbox(d.shift_x_mm, -1000.0, 1000.0, step=0.5, decimals=2)
        self.pz_shift_y = _spinbox(d.shift_y_mm, -1000.0, 1000.0, step=0.5, decimals=2)
        self.pz_shift_z = _spinbox(d.shift_z_mm, -1000.0, 1000.0, step=0.5, decimals=2)
        for w in (self.pz_shift_x, self.pz_shift_y):
            w.setToolTip(self._PZ_TIPS["shift"])
        self.pz_shift_z.setToolTip(self._PZ_TIPS["shift_z"])
        for w in (self.pz_shift_x, self.pz_shift_y, self.pz_shift_z):
            w.valueChanged.connect(self.cam_changed)
        form.addRow("Shift X:", self.pz_shift_x)
        form.addRow("Shift Y:", self.pz_shift_y)
        form.addRow("Shift Z:", self.pz_shift_z)

    def _program_zero(self) -> ProgramZero:
        return ProgramZero(
            mode="stock_box",
            x_ref=self._PZ_X[self.pz_x.currentIndex()][0],
            y_ref=self._PZ_Y[self.pz_y.currentIndex()][0],
            z_ref=self._PZ_Z[self.pz_z.currentIndex()][0],
            shift_x_mm=self.pz_shift_x.value(),
            shift_y_mm=self.pz_shift_y.value(),
            shift_z_mm=self.pz_shift_z.value(),
        )

    def _set_program_zero(self, pz: ProgramZero) -> None:
        pz = ProgramZero(**part_program_zero(pz))     # a part's `fixture` = the default datum
        for cb, pairs, val in (
            (self.pz_x, self._PZ_X, pz.x_ref),
            (self.pz_y, self._PZ_Y, pz.y_ref),
            (self.pz_z, self._PZ_Z, pz.z_ref),
        ):
            keys = [k for k, _ in pairs]
            if val in keys:
                cb.blockSignals(True)
                cb.setCurrentIndex(keys.index(val))
                cb.blockSignals(False)
        for sb, val in ((self.pz_shift_x, pz.shift_x_mm), (self.pz_shift_y, pz.shift_y_mm),
                        (self.pz_shift_z, pz.shift_z_mm)):
            sb.blockSignals(True); sb.setValue(val); sb.blockSignals(False)

    def _build_machine_tool_group(self, lay: QVBoxLayout) -> None:
        grp = self._fold("Machine", lay)
        form = QFormLayout(grp)
        form.setLabelAlignment(Qt.AlignmentFlag.AlignRight)

        self.machine = QComboBox()
        self._machine_names: list[str] = []
        for name, display in available_machines():
            self._machine_names.append(name)
            self.machine.addItem(display)
        self.machine.setToolTip(
            "Target controller — the program is written in its G-code (UCCNC's for a "
            "STEPCRAFT, GRBL's for the others), and feeds, spindle and depth-of-cut "
            "are clamped to it.")
        form.addRow("Machine:", self.machine)

        self.cam_tool = QComboBox()
        self.cam_tool.addItems(_tool_names())
        self.cam_tool.setCurrentText("flat_3175")
        self.cam_tool.setToolTip(
            "Default tool for the front's program; per-op tools below override it.")
        form.addRow("Tool:", self.cam_tool)
        self._cam_tool_label = form.labelForField(self.cam_tool)

        # The rapid clearances (M8), here since 2026-11-02: they were the last
        # rows of Feeds & Speeds, under a name the Worktable's bed does not use.
        self.safe_z_clearance = _spinbox(
            CastleCamParams().safe_z_clearance_mm, 1.0, 30.0, step=0.5)
        self.safe_z_clearance.setToolTip(
            "Rapid clearance height above the tallest obstacle (the stock or the hold-downs).")
        self.hold_down_height = _spinbox(
            CastleCamParams().hold_down_height_mm, 0.0, 60.0, step=0.5)
        self.hold_down_height.setToolTip(
            "Height of the hold-downs (screw heads or clamps) above the bed; rapids\n"
            "clear it. A part's own program; the Worktable's bed has its own.")
        form.addRow("Safe-Z clearance:", self.safe_z_clearance)
        form.addRow("Hold-down height:", self.hold_down_height)
        # Cross-group wiring lives with the widgets themselves so the Cut / Machine
        # tabs can be built in either order (BUILDPLAN UX pass — split CAM tab).
        self.machine.currentIndexChanged.connect(self.cam_changed)
        self.cam_tool.currentIndexChanged.connect(self.cam_changed)
        for w in (self.safe_z_clearance, self.hold_down_height):
            w.valueChanged.connect(self.cam_changed)

    def _build_op_tools_group(self, lay: QVBoxLayout) -> None:
        """Per-operation tool selectors (BUILDPLAN M6.1 multi-tool jobs).

        Each op may keep the global tool or pick its own; a tool change is posted
        at op boundaries where the tool differs (a small tool for the hinge
        pockets, the bulk tool for relief / eyewires / perimeter is the everyday
        case)."""
        grp = self._fold("Tool per Operation", lay,
                         "A multi-tool job: an operation on a tool of its own, "
                         "with a tool change posted between.")
        # frame-only — hidden on temple / base curve: the whole fold, header and all
        self._op_tools_group = self._folds["Tool per Operation"]
        grp.setToolTip(
            "Assign a tool per operation ('(same as Tool)' uses the default above).")
        form = QFormLayout(grp)
        form.setLabelAlignment(Qt.AlignmentFlag.AlignRight)
        names = _tool_names()
        self.op_tool_combos: dict[str, QComboBox] = {}
        self._op_tool_rows: dict[str, tuple] = {}
        # "Features" is not in POSTERIOR_OPS (it only exists when a posterior
        # feature is on, and listing it there would make every job read as
        # multi-tool — the same reasoning that keeps "Lens Groove" out). It gets
        # a selector regardless, because picking a ball for the features and an
        # end mill for everything else is the everyday multi-tool job.
        for op in (*POSTERIOR_OPS, "Features", "Emboss Finish", "Inlays"):
            cb = QComboBox()
            cb.addItem(_SAME_AS_GLOBAL)
            cb.addItems(names)
            default = DEFAULT_OP_TOOLS.get(op)        # fine-tool default (M11)
            if default and cb.findText(default) >= 0:
                cb.setCurrentText(default)
            cb.currentIndexChanged.connect(self.cam_changed)
            self.op_tool_combos[op] = cb
            form.addRow(f"{op}:", cb)
            self._op_tool_rows[op] = (form.labelForField(cb), cb)
        self.op_tool_combos["Features"].setToolTip(
            "Tool for the posterior features (pad splay, eyewire bezel, bridge "
            "relief, edge features): the 2 mm ball by default, which finishes a "
            "chamfer toe or a scoop trough. Pick a tool by name to cut them with "
            "it; '(same as Tool)' keeps the default, as for the Component Pockets.")
        self.op_tool_combos["Emboss Finish"].setToolTip(
            "The fine pass over an embossed or debossed mesh's footprint, off "
            "unless ticked under Operations: a ball nose at a stepover from the "
            "cusp target. The Features pass already finishes the band under it.")
        self.op_tool_combos["Inlays"].setToolTip(
            "The end mill that pockets the inlay seats (the plaque and plate seats "
            "drawn on the INLAY layer). A seat may name its own tool in the Inlays "
            "list on the Model tab and then posts as its own Inlays operation.")

    def refresh_tool_lists(self, renamed: dict | None = None) -> None:
        """Repopulate every tool combo from the (possibly edited) library, keeping
        the current selection where it still exists (BUILDPLAN M7.8 — called after
        the Preferences ▸ Tools editor closes). `renamed` is old id -> new id
        for the tools whose id was changed there (2.3.2): a selection, a
        seat's own tool and the per-tool feeds follow the tool to its new id."""
        names = _tool_names()
        renamed = dict(renamed or {})
        # lifted out first, then put back: two Ids trading places keep both
        moved = [(renamed[k], self._tool_feeds.pop(k))
                 for k in [k for k in self._tool_feeds if k in renamed]]
        for new, feeds in moved:
            self._tool_feeds.setdefault(new, feeds)

        def _repop(cb, *, sentinel: bool = False) -> None:
            cur = cb.currentText()
            cur = renamed.get(cur, cur)
            cb.blockSignals(True)
            cb.clear()
            if sentinel:
                cb.addItem(_SAME_AS_GLOBAL)
            cb.addItems(names)
            idx = cb.findText(cur)
            cb.setCurrentIndex(idx if idx >= 0 else 0)
            cb.blockSignals(False)

        if hasattr(self, "cam_tool"):
            _repop(self.cam_tool)
        for cb in getattr(self, "op_tool_combos", {}).values():
            _repop(cb, sentinel=True)
        for attr in ("temple_engrave_tool", "temple_hinge_tool", "temple_profile_tool",
                     "temple_emboss_tool", "block_profile_tool", "block_drill_tool",
                     "groove_tool"):
            cb = getattr(self, attr, None)
            if cb is not None:
                _repop(cb)
        for grp in (getattr(self, "inlays_front", None), getattr(self, "inlays_temple", None)):
            if grp is not None:
                grp.set_tool_names(names, renamed)
        self._refresh_tool_feed_rows()      # a tool's flutes/Ø/feeds may have changed

    def _build_material_group(self, lay: QVBoxLayout) -> None:
        """The everyday cut choices: the material (which drives the feeds & speeds)
        and the hand-finishing allowance. Leads the Cut tab (BUILDPLAN UX pass —
        the maker picks a material first).

        The allowance is the active part's own (`CastleParams`, `TempleParams`
        and `BaseCurveBlockParams` each carry one), on one widget, as the Holding
        group's are: until 2026-11-02 this row was the front's while the Temple
        and Base Curve tabs carried their own, so a temple showed two."""
        grp = self._fold("Material && Allowance", lay)
        form = QFormLayout(grp)
        form.setLabelAlignment(Qt.AlignmentFlag.AlignRight)

        self.material = QComboBox()
        self.material.addItems(material_store.names() or ["acetate"])
        self.material.setToolTip(
            "Load this material's feeds, speeds and stepovers into the Cut tab.")
        form.addRow("Material:", self.material)

        self.hand_allowance = _spinbox(0.1, 0.0, 1.0, step=0.05, decimals=2)
        self.hand_allowance.setToolTip(
            "Radial stock left on this part's contour cuts, for hand finishing.")
        form.addRow("Hand finishing allowance:", self.hand_allowance)

        self.hand_allowance.valueChanged.connect(self.cam_changed)
        # Selecting a material repopulates feeds/speeds/stepover/stepdown.
        self.material.currentIndexChanged.connect(self._on_material_changed)

    def _build_feeds_group(self, lay: QVBoxLayout) -> None:
        """Feeds & speeds (2026-09-27): the material row — the program's own
        feeds, seeded from the material and editable — then one row per tool
        the active component uses, showing what that tool will actually cut at
        (the project's per-tool setting, else the tool's library feeds, else
        the material row) with its chip load. Tools with their own library
        feeds — an engraving bit — used to win silently over this tab; now the
        tab shows it and lets the project have the last word. The rapid
        clearances followed here until 2026-11-02; they are on Machine & Tool."""
        og = self._fold("Feeds && Speeds", lay)
        og.setToolTip(
            "Feeds in mm/min, spindle in RPM. The material row is the program's own "
            "feeds; each tool below shows what it will cut at \u2014 this project's "
            "setting for it, else the tool's library feeds, else the material row "
            "\u2014 and the chip load that makes.")
        col = QVBoxLayout(og)
        col.setSpacing(6)
        self._material_caption = QLabel("Material")
        self._material_caption.setObjectName("hintLabel")
        col.addWidget(self._material_caption)
        of = QFormLayout()
        of.setLabelAlignment(Qt.AlignmentFlag.AlignRight)
        self.feed_override = _spinbox(0.0, 0.0, 10000.0, step=50.0, decimals=0, suffix=" mm/min")
        self.plunge_override = _spinbox(0.0, 0.0, 5000.0, step=25.0, decimals=0, suffix=" mm/min")
        self.spindle_override = QSpinBox()
        self.spindle_override.setKeyboardTracking(False)   # settles on Enter or a click away
        self.spindle_override.setRange(0, 60000)
        self.spindle_override.setSingleStep(500)
        self.spindle_override.setSuffix(" RPM")
        for w in (self.feed_override, self.plunge_override, self.spindle_override):
            w.setToolTip("The material's value as this project has it; every tool "
                         "without its own feeds cuts at this. 0 = the preset's value.")
            w.setSpecialValueText("(preset)")     # 0 has always meant the preset's
        of.addRow("Feed:", self.feed_override)
        of.addRow("Plunge:", self.plunge_override)
        of.addRow("Spindle:", self.spindle_override)
        col.addLayout(of)

        per_tool = QLabel("Per tool")
        per_tool.setObjectName("hintLabel")
        per_tool.setToolTip(
            "The tools this part's program uses, in order. Type a value to set "
            "it for this project \u2014 every part that cuts with the tool takes it; "
            "Reset gives the tool back to its library feeds or the material's.")
        col.addWidget(per_tool)
        self._tool_rows_box = QVBoxLayout()
        self._tool_rows_box.setSpacing(6)
        col.addLayout(self._tool_rows_box)

        for w in (self.feed_override, self.plunge_override):
            w.valueChanged.connect(self.cam_changed)
        self.spindle_override.valueChanged.connect(self.cam_changed)

    def _build_depth_group(self, lay: QVBoxLayout) -> None:
        """How deep each pass bites — the everyday depth choice, on the Cut tab.

        **Universal.** These drive the through-cut and pocket passes of every
        component kind, not just the frame. They used to live in the frame-only Cut
        Strategy group, which `set_component_kind` hid for temples and base-curve
        blocks — so a temple was cut at whatever depth the frame's strategy happened
        to hold, with no way to see or change it. A 4 mm temple blank at the old
        4.0 mm default was one full-depth pass.
        """
        d = CastleCamParams()
        grp = self._fold("Depth per Pass", lay)
        form = QFormLayout(grp)
        form.setLabelAlignment(Qt.AlignmentFlag.AlignRight)

        self.contour_stepdown = _spinbox(d.contour_stepdown_mm, 0.1, 6.0, step=0.1)
        self.contour_stepdown.setToolTip(
            "Axial depth per through-cut pass — how much the cutter takes each time "
            "round the outline.\nCapped at post time by the material's and the "
            "machine's maximum depth of cut.")
        form.addRow("Through-cut:", self.contour_stepdown)

        self.pocket_stepdown = _spinbox(d.pocket_stepdown_mm, 0.1, 6.0, step=0.1)
        self.pocket_stepdown.setToolTip(
            "Axial depth per pocket level (component pockets and seats). The pocket is cleared "
            "level by level\ninstead of ramping in and taking the whole remaining "
            "depth in one cascade.")
        form.addRow("Pocket:", self.pocket_stepdown)

        # The read-out is the point of this group: the pass count is what the maker
        # is actually deciding, and a silent "1 pass" is the failure we are fixing.
        self._passes_lbl = QLabel("—")
        self._passes_lbl.setWordWrap(True)
        self._passes_lbl.setObjectName("mutedSmallLabel")
        form.addRow("", self._passes_lbl)

        for w in (self.contour_stepdown, self.pocket_stepdown):
            w.valueChanged.connect(self.cam_changed)
        self.cam_changed.connect(self._update_passes_readout)

    def _update_passes_readout(self) -> None:
        """Show the pass count the active component's blank works out to, so a
        full-depth single pass is visible before Generate rather than after."""
        if not hasattr(self, "_passes_lbl"):
            return
        from guildmodel.core.cam.castle_ops import contour_passes, tab_height_warning
        top_z, skin_z, what = self._active_blank_depth()
        if top_z is None:
            self._passes_lbl.setText("")
            return
        # Tabs cut to the bottom face instead of stopping at the skin, so the stack
        # is deeper — report what the chosen strategy actually cuts (M16).
        if self.hold_strategy.currentIndex() == 1:
            skin_z = 0.0
        # Report the depth that will actually be CUT, not the one requested: the
        # post clamps to the material's and the machine's depth-of-cut ceiling, and
        # a read-out that ignored that would mis-state an over-set project by a
        # whole pass. `capped` marks the difference so the number is explainable.
        step = float(self.contour_stepdown.value())
        ceiling = self._doc_ceiling_mm()
        capped = ceiling is not None and step > ceiling + 1e-9
        if capped:
            step = ceiling
        n = len(contour_passes(top_z, skin_z, step))
        deepest = max(top_z - skin_z if n == 1 else step, 0.0)
        text = (f"{what}: {n} pass{'' if n == 1 else 'es'} "
                f"through {top_z - skin_z:.2f} mm (deepest {deepest:.2f} mm)")
        if capped:
            text += f" — capped at the {ceiling:.2f} mm material/machine limit"
        if n == 1:
            text += " — the whole depth in one bite."
            self._passes_lbl.setStyleSheet("color: #c08a00; font-size: 11px;")
        else:
            self._passes_lbl.setStyleSheet("font-size: 11px;")
        self._passes_lbl.setText(text)

        # A tab can be no taller than the final pass is deep — the pass above has
        # already removed everything higher. Say so rather than silently shortening.
        if hasattr(self, "_tab_hint"):
            if self.hold_strategy.currentIndex() != 1:
                self._tab_hint.setText("")
            else:
                warn = tab_height_warning(contour_passes(top_z, skin_z, step), top_z,
                                          float(self.hold_tab_height.value()))
                self._tab_hint.setText(f"⚠ {warn}" if warn else "")
                self._tab_hint.setStyleSheet(
                    "color: #c08a00; font-size: 11px;" if warn else "font-size: 11px;")

    def _doc_ceiling_mm(self):
        """The lower of the active material's and machine's max depth of cut, or
        None when neither can be resolved (the read-out then shows the request)."""
        caps = []
        try:
            from guildmodel.gui import material_store
            doc = material_store.material(self.material.currentText()).get("max_doc_mm")
            if doc:
                caps.append(float(doc))
        except Exception:
            pass
        try:
            from guildmodel.core.post.machine import load_machine_profile
            idx = self.machine.currentIndex()
            if 0 <= idx < len(self._machine_names):
                caps.append(float(load_machine_profile(
                    self._machine_names[idx], _CONFIG_DIR).max_doc_mm))
        except Exception:
            pass
        return min(caps) if caps else None

    def _active_blank_depth(self):
        """``(top_z, skin_z, label)`` for the through-cut of the active component
        kind, or ``(None, None, "")`` when the kind has no simple blank."""
        kind = getattr(self, "_component_kind", None)
        if kind in (ComponentKind.TEMPLE_RIGHT, ComponentKind.TEMPLE_LEFT):
            return (self.temple_blank_thickness.value(), self.onion_skin.value(),
                    "Temple profile")
        if kind in (ComponentKind.BASE_CURVE_RIGHT, ComponentKind.BASE_CURVE_LEFT):
            return (self.block_blank_thickness.value(), self.onion_skin.value(),
                    "Block profile")
        if kind == ComponentKind.FRAME_FRONT:
            # The perimeter's depth passes start at the stock's HIGHEST level, so the
            # pad block counts when it is on (castle_ops: top_z = total_pad_height_mm).
            top = self.blank_thickness.value()
            if self.use_pad_block.isChecked():
                top += self.pad_thickness.value()
            return (top, self.onion_skin.value(), "Frame perimeter")
        return (None, None, "")

    def _build_holding_group(self, lay: QVBoxLayout) -> None:
        """How the part is held until the cut finishes — onion skin or tabs (M16).

        **Universal**, and stored on the active component's own params (each of
        `CastleParams` / `TempleParams` / `BaseCurveBlockParams` carries a
        `HoldingParams`), because it is a property of the part and its blank, not
        of the machine. One set of widgets serves whichever component is active —
        the per-kind `*_params()` snapshot reads them, `set_*_params` restores them.
        """
        d = HoldingParams()
        grp = self._fold("Holding", lay,
                         "How the part stays put while it is cut: an onion skin "
                         "under the through-cuts, or hold-down tabs.")
        form = QFormLayout(grp)
        form.setLabelAlignment(Qt.AlignmentFlag.AlignRight)

        self.hold_strategy = QComboBox()
        self.hold_strategy.addItems(["Onion skin", "Hold-down tabs"])
        self.hold_strategy.setToolTip(
            "Onion skin: stop the through-cut above the bottom face and break the "
            "wafer by hand.\nHold-down tabs: cut through to the bottom face, leaving "
            "a few uncut bridges to cut off.\nThese are alternatives — a tabbed cut "
            "has no skin, and a skinned cut needs no tabs.")
        form.addRow("Strategy:", self.hold_strategy)

        self.onion_skin = _spinbox(0.4, 0.0, 2.0, step=0.1, decimals=2)
        self.onion_skin.setToolTip(
            "Axial stock left under the through-cut on the onion-skin strategy: the\n"
            "wafer you break by hand. This part's own setting.")
        form.addRow("Onion skin:", self.onion_skin)

        self.hold_tab_count = QSpinBox()
        self.hold_tab_count.setKeyboardTracking(False)   # settles on Enter or a click away
        self.hold_tab_count.setRange(0, 16)
        self.hold_tab_count.setValue(d.tab_count)
        self.hold_tab_count.setSuffix("  tabs")
        form.addRow("Tab count:", self.hold_tab_count)
        self.hold_tab_width = _spinbox(d.tab_width_mm, 0.5, 12.0, step=0.5, decimals=2)
        form.addRow("Tab width:", self.hold_tab_width)
        self.hold_tab_height = _spinbox(d.tab_height_mm, 0.2, 6.0, step=0.1, decimals=2)
        self.hold_tab_height.setToolTip(
            "Height of each uncut bridge, from the bottom face up.\nCannot exceed "
            "the depth of the final pass — everything above it is already cut away.")
        form.addRow("Tab height:", self.hold_tab_height)

        self._tab_hint = QLabel("")
        self._tab_hint.setWordWrap(True)
        self._tab_hint.setObjectName("mutedSmallLabel")
        form.addRow("", self._tab_hint)

        self._tab_rows = (self.hold_tab_count, self.hold_tab_width, self.hold_tab_height)
        self.hold_strategy.currentIndexChanged.connect(self._on_hold_strategy_changed)
        for w in self._tab_rows + (self.onion_skin,):
            w.valueChanged.connect(self.cam_changed)
        self._on_hold_strategy_changed()

    def _on_hold_strategy_changed(self, *_a) -> None:
        """Gray the tab fields out on the skin strategy, and the skin on the
        tabs — each cuts nothing under the other."""
        tabs = self.hold_strategy.currentIndex() == 1
        for w in getattr(self, "_tab_rows", ()):
            w.setEnabled(tabs)
        self.onion_skin.setEnabled(not tabs)
        self.cam_changed.emit()

    def holding_params(self) -> HoldingParams:
        return HoldingParams(
            strategy="tabs" if self.hold_strategy.currentIndex() == 1 else "skin",
            tab_count=self.hold_tab_count.value(),
            tab_width_mm=self.hold_tab_width.value(),
            tab_height_mm=self.hold_tab_height.value(),
        )

    def set_holding_params(self, h: HoldingParams) -> None:
        self.hold_strategy.blockSignals(True)
        self.hold_strategy.setCurrentIndex(1 if h.strategy == "tabs" else 0)
        self.hold_strategy.blockSignals(False)
        for w, v in ((self.hold_tab_count, h.tab_count), (self.hold_tab_width, h.tab_width_mm),
                     (self.hold_tab_height, h.tab_height_mm)):
            w.blockSignals(True); w.setValue(v); w.blockSignals(False)
        for w in self._tab_rows:
            w.setEnabled(h.strategy == "tabs")
        self.onion_skin.setEnabled(h.strategy != "tabs")

    # The operations each component kind can emit, in machining order. Superset:
    # an op whose geometry is absent (no HINGE layer, no decorative holes) simply
    # never appears in the program, and its checkbox is harmless.
    _KIND_OPS: dict = {
        "frame_front": ("Component Pockets", "Rough Relief", "Fine Relief",
                        "Features", "Emboss Finish", "Inlays", "Eyewires", "Holes",
                        "Lens Groove", "Perimeter"),
        "temple": ("Component Pockets", "Engraving", "Embossing", "Inlays", "Holes",
                   "Temple Profile"),
        "block": ("Drill Holes", "Block Profile"),
    }
    # Ops that release the part from the blank — switching one off is a deliberate
    # "leave it in the stock", worth saying out loud rather than discovering later.
    _RELEASING_OPS = {"Perimeter", "Temple Profile", "Block Profile"}

    def _build_operations_group(self, lay: QVBoxLayout) -> None:
        """Per-operation enable/skip (M16) — **universal**, kind-aware.

        The program was all-or-nothing: `op_tools` chose a tool per operation but
        nothing could leave one out. Cutting a job in stages (pocket and engrave
        now, release the part after the inserts go in) or re-running a single
        operation after a tool change both needed this.
        """
        grp = self._fold("Operations", lay)
        self._operations_group = self._folds["Operations"]
        v = QVBoxLayout(grp)
        caption = QLabel("Uncheck to skip an operation.")
        caption.setObjectName("mutedSmallLabel")
        v.addWidget(caption)
        self._ops_layout = v
        self.op_checks: dict[str, QCheckBox] = {}
        for name in dict.fromkeys(
                n for names in self._KIND_OPS.values() for n in names):
            cb = QCheckBox(name)
            cb.setChecked(name not in OFF_BY_DEFAULT_OPS)
            cb.toggled.connect(self._on_op_toggled)
            v.addWidget(cb)
            self.op_checks[name] = cb
        self._ops_hint = QLabel("")
        self._ops_hint.setWordWrap(True)
        self._ops_hint.setObjectName("mutedSmallLabel")
        v.addWidget(self._ops_hint)

    def _on_probe_block_toggled(self, on: bool) -> None:
        self.probe_plate.setEnabled(bool(on) and self.probe_block.isEnabled())

    def _build_two_sided_group(self, lay: QVBoxLayout) -> None:
        """Two-sided machining of the front (M24): the second setup, the flip.
        Frame-only; a fold of its own since 2026-11-02 (it sat at the foot of
        Operations, on every part)."""
        title = "Two-sided"
        grp = self._fold(title, lay,
                         "The anterior setup of a two-sided job: cut first, front "
                         "face up, then the flip, then the posterior.")
        self._two_sided_group = self._folds[title]
        two = QFormLayout(grp)
        two.setLabelAlignment(Qt.AlignmentFlag.AlignRight)
        self.two_sided = QComboBox()
        self.two_sided.addItems(["Auto (when the front face is cut)", "Off", "On"])
        self.two_sided.setToolTip(
            "The anterior is cut first, front face up while the blank is still a\n"
            "flat slab, and only what its features need: the seats, the brow\n"
            "chamfers and round-overs, the anterior bezel, meshes on the front.\n"
            "On a temple the anterior is the outer face: its seats and its\n"
            "debosses. Then the blank is flipped on the fixture's dowel pins and\n"
            "the posterior is cut as a one-sided job cuts it, onion skin and all.\n"
            "Auto cuts the anterior when the part takes material off it; Off cuts\n"
            "the posterior alone; On always sets the anterior up first. The choice\n"
            "is this part's: the front's and each temple's are their own.")
        self.two_sided.currentIndexChanged.connect(self._on_two_sided_changed)
        two.addRow("Two-sided:", self.two_sided)
        self.two_sided_output = QComboBox()
        self.two_sided_output.addItems(["Two files", "One file, pausing for the flip"])
        self.two_sided_output.setToolTip(
            "Two files: anterior_cut.nc, run first with the front face up, and\n"
            "posterior_cut.nc, the one-sided program, run after the flip. One file:\n"
            "two_sided_cut.nc cuts the anterior, stops for the flip (M0), then cuts\n"
            "the posterior. A temple's are temple_anterior_cut.nc and temple_cut.nc,\n"
            "or temple_two_sided_cut.nc.")
        self.two_sided_output.currentIndexChanged.connect(self.cam_changed)
        two.addRow("Output:", self.two_sided_output)
        self.probe_block = QCheckBox("Probe Z after the flip (G38.2 block)")
        self.probe_block.setToolTip(
            "The posterior begins with a touch-off on the blank's back that sets\n"
            "G54's Z; needs a probe plate on the machine. Off, the posterior says\n"
            "where its Z0 is: the bed, or the blank's back with a top-face zero.")
        self.probe_block.toggled.connect(self.cam_changed)
        self.probe_block.toggled.connect(self._on_probe_block_toggled)
        two.addRow("", self.probe_block)
        self.probe_plate = _spinbox(0.0, 0.0, 50.0, step=0.1, decimals=2)
        self.probe_plate.setToolTip(
            "The touch plate's thickness: the probe stops on the plate's top, and\n"
            "G54's Z is set this much above the blank's back. 0 for a probe that\n"
            "touches the stock itself.")
        self.probe_plate.setEnabled(False)
        self.probe_plate.valueChanged.connect(self.cam_changed)
        two.addRow("Plate:", self.probe_plate)

    def _on_op_toggled(self, *_a) -> None:
        self._refresh_operations_hint()
        self.cam_changed.emit()

    def set_model_kernel(self, kernel: str) -> None:
        """Say which kernel builds the model, and show only what it builds.

        A control a kernel ignores is not shown (the maker's call,
        2026-10-17). Embossing (M22) is the mesh kernel's alone on a front:
        the B-Rep and raster kernels build and cut the front without the
        meshes, so their section and the Emboss Finish op are hidden there,
        and the meshes themselves are kept for the mesh kernel. Everything
        else on the dock is cut by all three."""
        self._model_kernel_name = kernel
        mesh = kernel == "mesh"
        box = self._folds.get(SCULPTS_FOLD)
        if box is not None:
            box.setVisible(mesh)
        for w in getattr(self, "_op_tool_rows", {}).get("Emboss Finish", ()):
            if w is not None:
                w.setVisible(mesh)
        self._refresh_operations_hint()

    def _show_two_sided(self, mode: str, output: str) -> None:
        """The fold's combos set to `mode` and `output`, signals held, and
        the probe rows enabled as the mode allows."""
        for w in (self.two_sided, self.two_sided_output):
            w.blockSignals(True)
        self.two_sided.setCurrentIndex(("auto", "off", "on").index(
            mode if mode in ("auto", "off", "on") else "auto"))
        self.two_sided_output.setCurrentIndex(1 if output == "one_file" else 0)
        for w in (self.two_sided, self.two_sided_output):
            w.blockSignals(False)
        self.two_sided_output.setEnabled(self.two_sided.currentIndex() != 1)
        self.probe_block.setEnabled(self.two_sided.currentIndex() != 1)
        self.probe_plate.setEnabled(self.probe_block.isEnabled() and self.probe_block.isChecked())

    def _on_two_sided_changed(self, *_a) -> None:
        off = self.two_sided.currentIndex() == 1
        self.two_sided_output.setEnabled(not off)
        self.probe_block.setEnabled(not off)
        self.probe_plate.setEnabled(not off and self.probe_block.isChecked())
        self.cam_changed.emit()

    def _visible_op_names(self) -> tuple:
        kind = getattr(self, "_component_kind", None)
        if kind in (ComponentKind.TEMPLE_RIGHT, ComponentKind.TEMPLE_LEFT):
            return self._KIND_OPS["temple"]
        if kind in (ComponentKind.BASE_CURVE_RIGHT, ComponentKind.BASE_CURVE_LEFT):
            return self._KIND_OPS["block"]
        ops = self._KIND_OPS["frame_front"]
        if getattr(self, "_model_kernel_name", "mesh") != "mesh":
            # no sculpts off the mesh kernel, so nothing for their pass
            ops = tuple(n for n in ops if n != "Emboss Finish")
        return ops

    def _refresh_operations_hint(self) -> None:
        """Show only this kind's operations, and warn when the part is left in the
        blank or nothing is cut at all."""
        if not hasattr(self, "_ops_hint"):
            return
        shown = self._visible_op_names()
        for name, cb in self.op_checks.items():
            cb.setVisible(name in shown)
        # in the open kind's machining order (2026-11-02): the boxes were
        # built in the front's order, with the temple's own after them
        lay = getattr(self, "_ops_layout", None)
        if lay is not None:
            for i, name in enumerate(shown):
                cb = self.op_checks[name]
                lay.removeWidget(cb)
                lay.insertWidget(1 + i, cb)          # after the caption
        off = [n for n in shown if not self.op_checks[n].isChecked()]
        held = [n for n in off if n in self._RELEASING_OPS]
        # a pass that is off unless ticked is not "skipped"; its tooltip says so
        skipped = [n for n in off if n not in OFF_BY_DEFAULT_OPS]
        if len(off) == len(shown):
            self._ops_hint.setText("Nothing is enabled — the program would be empty.")
            self._ops_hint.setStyleSheet("color: #b34; font-size: 11px;")
        elif held:
            self._ops_hint.setText(
                f"{held[0]} is off — the part stays attached to the blank.")
            self._ops_hint.setStyleSheet("color: #c08a00; font-size: 11px;")
        elif skipped:
            self._ops_hint.setText(f"Skipping: {', '.join(skipped)}.")
            self._ops_hint.setStyleSheet("font-size: 11px;")
        else:
            self._ops_hint.setText("")

    def _build_overrides_group(self, lay: QVBoxLayout) -> None:
        """Per-component departures from the project-global CAM params (M16).

        The everyday case this exists for: the base-curve forming blocks are
        **acetal** while the frame and temples are acetate, and acetal's
        depth-of-cut ceiling is half. Before this the block inherited the frame's
        depth per pass and only its feeds re-read its own material.
        """
        grp = self._fold("Part Overrides", lay,
                         "This part's departures from the project's material, "
                         "depth per pass, feed and spindle; (project) inherits.")
        form = QFormLayout(grp)
        form.setLabelAlignment(Qt.AlignmentFlag.AlignRight)

        self.ov_material = QComboBox()
        self.ov_material.addItem("(project material)")
        self.ov_material.addItems(self._material_names())
        self.ov_material.setToolTip(
            "Cut this part from a different material than the rest of the "
            "project.\nIts depth per pass is re-clamped through that material's own "
            "maximum depth of cut.")
        form.addRow("Material:", self.ov_material)

        # 0 = inherit, matching the feed/spindle override convention already on the
        # Cut tab — one idiom for "leave it alone" across the whole panel.
        self.ov_stepdown = _spinbox(0.0, 0.0, 6.0, step=0.1)
        self.ov_stepdown.setSpecialValueText("(project)")
        form.addRow("Depth per pass:", self.ov_stepdown)
        self.ov_feed = _spinbox(0.0, 0.0, 5000.0, step=50.0, decimals=0, suffix=" mm/min")
        self.ov_feed.setSpecialValueText("(project)")
        form.addRow("Feed:", self.ov_feed)
        self.ov_spindle = QSpinBox()
        self.ov_spindle.setKeyboardTracking(False)   # settles on Enter or a click away
        self.ov_spindle.setRange(0, 60000)
        self.ov_spindle.setSingleStep(500)
        self.ov_spindle.setSuffix(" RPM")
        self.ov_spindle.setSpecialValueText("(project)")
        form.addRow("Spindle:", self.ov_spindle)

        self.ov_material.currentIndexChanged.connect(self.cam_changed)
        for w in (self.ov_stepdown, self.ov_feed, self.ov_spindle):
            w.valueChanged.connect(self.cam_changed)

    def _material_names(self) -> list:
        try:
            from guildmodel.gui import material_store
            return list(material_store.names())
        except Exception:
            return ["acetate", "acetal", "horn"]

    def cam_overrides(self) -> ComponentCamOverrides:
        """The active component's overrides (0 / "(project material)" = inherit).

        The overrides with no widget (`pocket_stepdown_mm`, `cut_direction`) are
        the ones `set_cam_overrides` restored: built fresh, a tab switch or a
        save dropped them (the 2.0 bug hunt)."""
        def _opt(v):
            return v or None
        base = getattr(self, "_overrides_base", None) or ComponentCamOverrides()
        # The Two-sided fold is the open part's (2.1): its choice and its
        # output are the part's override, always set, so a front switched Off
        # never takes a temple's outer face with it.
        return base.model_copy(update=dict(
            material=(self.ov_material.currentText()
                      if self.ov_material.currentIndex() > 0 else None),
            contour_stepdown_mm=_opt(self.ov_stepdown.value()),
            feed_rate_mmpm=_opt(self.ov_feed.value()),
            spindle_rpm=_opt(int(self.ov_spindle.value())),
            two_sided=("auto", "off", "on")[self.two_sided.currentIndex()],
            two_sided_output=("one_file" if self.two_sided_output.currentIndex() == 1
                              else "two_files"),
        ))

    def set_cam_overrides(self, ov: ComponentCamOverrides | None) -> None:
        ov = ov or ComponentCamOverrides()
        self._overrides_base = ov
        self.ov_material.blockSignals(True)
        idx = self.ov_material.findText(ov.material) if ov.material else 0
        self.ov_material.setCurrentIndex(idx if idx >= 0 else 0)
        self.ov_material.blockSignals(False)
        for w, v in ((self.ov_stepdown, ov.contour_stepdown_mm or 0.0),
                     (self.ov_feed, ov.feed_rate_mmpm or 0.0),
                     (self.ov_spindle, ov.spindle_rpm or 0)):
            w.blockSignals(True); w.setValue(v); w.blockSignals(False)
        # the part's two-sided choice, or the project's where it has none
        self._show_two_sided(ov.two_sided or getattr(self, "_global_two_sided", "auto"),
                             ov.two_sided_output
                             or getattr(self, "_global_two_sided_output", "two_files"))
        # The Feeds & Speeds rows read these overrides; set under blockSignals,
        # nothing else refreshes them, and the rows kept showing the previous
        # component's feeds against this one's material row.
        self._refresh_tool_feed_rows()

    def _build_strategy_group(self, lay: QVBoxLayout) -> None:
        """Frame-posterior *relief* strategy — the surfacing passes that only a
        castle has. Frame-only (set_component_kind). The depth-per-pass and lead-in
        controls that apply to every kind live in `_build_depth_group` (Cut tab) and
        `_build_leadin_group` below."""
        d = CastleCamParams()
        grp = self._fold("Relief Strategy", lay,
                         "Time against finish: the stepover of the posterior "
                         "relief passes, and what the rough pass leaves.")
        self._strategy_group = self._folds["Relief Strategy"]
        form = QFormLayout(grp)
        form.setLabelAlignment(Qt.AlignmentFlag.AlignRight)

        self.relief_stepover = _spinbox(d.relief_stepover_mm, 0.2, 3.0, step=0.05)
        self.relief_stepover.setToolTip(
            "Spacing between relief passes (lower = finer surface, longer cut).")
        form.addRow("Relief stepover:", self.relief_stepover)

        self.rough_axial_stock = _spinbox(d.rough_axial_stock_mm, 0.0, 5.0, step=0.1)
        self.rough_axial_stock.setToolTip("Axial stock the rough pass leaves for the fine pass.")
        form.addRow("Rough axial stock:", self.rough_axial_stock)

        for w in (self.relief_stepover, self.rough_axial_stock):
            w.valueChanged.connect(self.cam_changed)

    def _build_leadin_group(self, lay: QVBoxLayout) -> None:
        """Through-cut lead-in + arc output. **Universal**: both already applied to
        every component kind at post time — they were simply invisible on a temple
        or base-curve block, so those parts inherited whatever the frame was set to."""
        d = CastleCamParams()
        grp = self._fold("Lead-in && Output", lay,
                         "How a through-cut enters the material, and how arcs "
                         "are written.")
        form = QFormLayout(grp)
        form.setLabelAlignment(Qt.AlignmentFlag.AlignRight)

        self.cut_direction = QComboBox()
        self.cut_direction.addItems(["Climb", "Conventional"])
        self.cut_direction.setToolTip(
            "Climb (default): the chip thins to zero — the cleaner wall on acetate, "
            "and what the\nreference program cuts. Conventional reverses every "
            "contour: the choice on a machine\nwith backlash it cannot take out, "
            "where climb milling pulls the cutter into the work.")
        form.addRow("Cut direction:", self.cut_direction)

        self.contour_lead_in = QComboBox()
        self.contour_lead_in.addItems(["Ramp", "Plunge"])
        self.contour_lead_in.setToolTip(
            "How each through-cut pass enters the material.\nRamp: descend over a "
            "short lead-in along the contour — no slot-plunge.\nPlunge: drop "
            "straight to depth and cut one clean lap — shorter, and fine for a "
            "small tool in acetate.")
        form.addRow("Lead-in:", self.contour_lead_in)

        self.contour_ramp_angle = _spinbox(
            d.contour_ramp_angle_deg, 0.0, 90.0, step=1.0, decimals=1, suffix="°")
        self.contour_ramp_angle.setToolTip(
            "Lead-in ramp angle for through-cuts (steeper = shorter lead-in, faster).\n"
            "0 ramps the whole lap — to skip the ramp entirely, set Lead-in to Plunge.")
        form.addRow("Contour ramp angle:", self.contour_ramp_angle)

        self.arc_tolerance = _spinbox(
            d.arc_tolerance_mm, 0.0, 0.2, step=0.005, decimals=3)
        self.arc_tolerance.setToolTip(
            "Arc-fit tolerance for G2/G3 output (0 = linearized G1).")
        form.addRow("Arc tolerance:", self.arc_tolerance)

        self.contour_lead_in.currentIndexChanged.connect(self._on_lead_in_changed)
        self.cut_direction.currentIndexChanged.connect(self.cam_changed)
        for w in (self.contour_ramp_angle, self.arc_tolerance):
            w.valueChanged.connect(self.cam_changed)

    def _on_lead_in_changed(self, *_a) -> None:
        """The ramp angle means nothing on a plunge entry — gray it out."""
        self.contour_ramp_angle.setEnabled(self.contour_lead_in.currentIndex() == 0)
        self.cam_changed.emit()

    # ------------------------------------------------------------------ schema

    def _castle_zone_thicknesses(self) -> ZoneThicknesses:
        return ZoneThicknesses(
            endpiece_mm=self.zone_endpiece.value(),
            bridge_mm=self.zone_bridge.value(),
            nosepad_mm=self.zone_nosepad.value(),
            eyewire_superior_mm=self.zone_eyewire_superior.value(),
            eyewire_inferior_mm=self.zone_eyewire_inferior.value(),
        )

    def stock_definition(self) -> StockDefinition:
        """Just the Stock tab. Split out of `castle_params` because the zone
        limits need the stock without the cost — and without the recursion — of
        snapshotting the whole castle."""
        base = getattr(self, "_castle_base", None)
        return StockDefinition(
            blank_length_mm=self.blank_length.value(),
            blank_width_mm=self.blank_width.value(),
            blank_thickness_mm=self.blank_thickness.value(),
            pad_block_length_mm=self.pad_length.value(),
            pad_block_width_mm=self.pad_width.value(),
            pad_block_thickness_mm=self.pad_thickness.value(),
            # no widget: the pad block's offset is the restored model's
            pad_block_dx_mm=base.stock.pad_block_dx_mm if base is not None else 0.0,
            pad_block_dy_mm=base.stock.pad_block_dy_mm if base is not None else 0.0,
            use_pad_block=self.use_pad_block.isChecked(),
            preformed=self.preformed.isChecked(),
            apertures_first=self.apertures_first.isChecked(),
        )

    def castle_params(self) -> CastleParams:
        """Snapshot the panel into the CastleParams schema (API vocabulary).

        The fields the panel has no widget for are the model's `set_castle_params`
        restored, as `cam_params` keeps its own: built fresh, the pad block's
        offset, the footings' `first` and the bezel's minimum thickness went back
        to the defaults on every tab switch and save (the 2.0 bug hunt)."""
        base = getattr(self, "_castle_base", None)
        defaults = base.footing if base is not None else FootingSchedule()
        footing = FootingSchedule(**{
            canonical: FootingFillet(
                exterior_mm=ext_sb.value(),
                interior_mm=int_sb.value(),
                first=defaults.for_edge(canonical).first,
            )
            for canonical, (ext_sb, int_sb) in self.footing_spins.items()
        })
        return CastleParams(
            zones=self._castle_zone_thicknesses(),
            zone_height_overrides=dict(self._zone_overrides),
            footing=footing,
            hinge_pocket_depth_mm=self.hinge_pocket_depth.value(),
            hinge_pocket_angle_deg=self.hinge_pocket_angle.value(),
            inlay_depth_mm=self.inlay_depth.value(),
            inlays=self.inlays_front.features(),
            stock=self.stock_definition(),
            origin_from_drawing=self.front_origin_from_drawing.isChecked(),
            onion_skin_mm=self.onion_skin.value(),
            hand_finishing_allowance_mm=self.hand_allowance.value(),
            holding=self.holding_params(),
            pad_splay=PadSplayParams(
                enabled=self.splay_enable.isChecked(),
                run_mm=self.splay_run.value(),
                crest_deviation_center_mm=self.splay_dev_center.value(),
                crest_deviation_end_mm=self.splay_dev_end.value(),
                toric=self.splay_toric.isChecked(),
                angle_center_deg=self.splay_angle_center.value(),
                angle_middle_deg=self.splay_angle_middle.value(),
                angle_end_deg=self.splay_angle_end.value(),
                anterior_clamp_mm=self.splay_clamp.value(),
                feather_mm=self.splay_feather.value(),
                seam_blend_mm=self.splay_seam.value(),
                non_contiguous=self.splay_noncontig.isChecked(),
                gap_mm=self.splay_gap.value(),
            ),
            eyewire_bezel=EyewireBezelParams(
                enabled=self.bezel_enable.isChecked(),
                width_mm=self.bezel_width.value(),
                angle_deg=self.bezel_angle.value(),
                anterior_clamp_mm=self.bezel_clamp.value(),
                face=("posterior", "anterior", "both")[self.bezel_face.currentIndex()],
                anterior_width_mm=self.bezel_ant_width.value(),
                anterior_angle_deg=self.bezel_ant_angle.value(),
                min_thickness_mm=(base.eyewire_bezel.min_thickness_mm if base is not None
                                  else EyewireBezelParams().min_thickness_mm),
            ),
            edge_features=self.edge_features(),
            sculpts=self.embossing_front.sculpts(),
            bridge_relief=BridgeReliefParams(
                enabled=self.bridge_relief_enable.isChecked(),
                width_mm=self.bridge_relief_width.value(),
                depth_mm=self.bridge_relief_depth.value(),
                taper_angle_deg=self.bridge_relief_taper.value(),
                exterior_radius_mm=self.bridge_relief_rext.value(),
                interior_radius_mm=self.bridge_relief_rint.value(),
                anterior_clamp_mm=self.bridge_relief_clamp.value(),
            ),
            lens_groove=LensGrooveParams(
                enabled=self.groove_enable.isChecked(),
                anterior_offset_mm=self.groove_offset.value(),
                depth_mm=self.groove_depth.value(),
                width_mm=self.groove_width.value(),
                tool=self.groove_tool.currentText() or "groove_drageoir",
            ),
        )

    def set_castle_params(self, c: CastleParams) -> None:
        """Restore the Castle / Stock tabs from a CastleParams (opening a .gmodel)."""
        self._castle_base = c
        z = c.zones
        self._zone_overrides = dict(c.zone_height_overrides)
        pairs = [
            (self.zone_endpiece, z.endpiece_mm), (self.zone_bridge, z.bridge_mm),
            (self.zone_nosepad, z.nosepad_mm),
            (self.zone_eyewire_superior, z.eyewire_superior_mm),
            (self.zone_eyewire_inferior, z.eyewire_inferior_mm),
            (self.hinge_pocket_depth, c.hinge_pocket_depth_mm),
            (self.hinge_pocket_angle, c.hinge_pocket_angle_deg),
            (self.inlay_depth, c.inlay_depth_mm),
            (self.onion_skin, c.onion_skin_mm),
            (self.hand_allowance, c.hand_finishing_allowance_mm),
            (self.blank_length, c.stock.blank_length_mm),
            (self.blank_width, c.stock.blank_width_mm),
            (self.blank_thickness, c.stock.blank_thickness_mm),
            (self.pad_length, c.stock.pad_block_length_mm),
            (self.pad_width, c.stock.pad_block_width_mm),
            (self.pad_thickness, c.stock.pad_block_thickness_mm),
        ]
        for w, v in ((self.preformed, getattr(c.stock, "preformed", False)),
                     (self.apertures_first, getattr(c.stock, "apertures_first", False))):
            w.blockSignals(True)
            w.setChecked(bool(v))
            w.blockSignals(False)
        self.apertures_first.setEnabled(self.preformed.isChecked())
        self.use_pad_block.setEnabled(not self.preformed.isChecked())
        pairs += [
        ]
        for canonical, (ext_sb, int_sb) in self.footing_spins.items():
            f = c.footing.for_edge(canonical)
            pairs += [(ext_sb, f.exterior_mm), (int_sb, f.interior_mm)]
        pairs += [
            (self.splay_run, c.pad_splay.run_mm),
            (self.splay_dev_center, c.pad_splay.crest_deviation_center_mm),
            (self.splay_dev_end, c.pad_splay.crest_deviation_end_mm),
            (self.splay_angle_center, c.pad_splay.angle_center_deg),
            (self.splay_angle_middle, c.pad_splay.angle_middle_deg),
            (self.splay_angle_end, c.pad_splay.angle_end_deg),
            (self.splay_clamp, c.pad_splay.anterior_clamp_mm),
            (self.splay_feather, c.pad_splay.feather_mm),
            (self.splay_seam, c.pad_splay.seam_blend_mm),
            (self.splay_gap, c.pad_splay.gap_mm),
            (self.bezel_width, c.eyewire_bezel.width_mm),
            (self.bezel_angle, c.eyewire_bezel.angle_deg),
            (self.bezel_clamp, c.eyewire_bezel.anterior_clamp_mm),
            (self.bezel_ant_width, c.eyewire_bezel.anterior_width_mm),
            (self.bezel_ant_angle, c.eyewire_bezel.anterior_angle_deg),
            (self.bridge_relief_width, c.bridge_relief.width_mm),
            (self.bridge_relief_depth, c.bridge_relief.depth_mm),
            (self.bridge_relief_taper, c.bridge_relief.taper_angle_deg),
            (self.bridge_relief_rext, c.bridge_relief.exterior_radius_mm),
            (self.bridge_relief_rint, c.bridge_relief.interior_radius_mm),
            (self.bridge_relief_clamp, c.bridge_relief.anterior_clamp_mm),
            (self.groove_offset, c.lens_groove.anterior_offset_mm),
            (self.groove_depth, c.lens_groove.depth_mm),
            (self.groove_width, c.lens_groove.width_mm),
        ]
        for sb, val in pairs:
            sb.blockSignals(True)
            sb.setValue(val)
            sb.blockSignals(False)
        for cb, val in ((self.use_pad_block, c.stock.use_pad_block),
                        (self.front_origin_from_drawing, c.origin_from_drawing),
                        (self.splay_enable, c.pad_splay.enabled),
                        (self.splay_toric, c.pad_splay.toric),
                        (self.splay_noncontig, c.pad_splay.non_contiguous),
                        (self.bezel_enable, c.eyewire_bezel.enabled),
                        (self.bridge_relief_enable, c.bridge_relief.enabled),
                        (self.groove_enable, c.lens_groove.enabled)):
            cb.blockSignals(True)
            cb.setChecked(val)
            cb.blockSignals(False)
        self.groove_tool.blockSignals(True)
        gi = self.groove_tool.findText(c.lens_groove.tool)
        if gi >= 0:
            self.groove_tool.setCurrentIndex(gi)
        self.groove_tool.blockSignals(False)
        self._on_pad_block_toggled(c.stock.use_pad_block)
        self._on_splay_toggled(c.pad_splay.enabled)
        self._on_bezel_toggled(c.eyewire_bezel.enabled)
        self._on_bridge_relief_toggled(c.bridge_relief.enabled)
        self._refresh_bridge_relief_shape()
        self._on_groove_toggled(c.lens_groove.enabled)
        # The groove's enable and tool were restored under blockSignals; the
        # Feeds & Speeds rows list the groove tool only from them.
        self._refresh_tool_feed_rows()
        self._refresh_zone_list()      # show the restored per-zone overrides
        self._update_groove_angle()
        self.bezel_face.blockSignals(True)
        self.bezel_face.setCurrentIndex(
            ("posterior", "anterior", "both").index(c.eyewire_bezel.face))
        self.bezel_face.blockSignals(False)
        self._on_bezel_toggled()
        self.set_edge_features(c.edge_features)          # M17 chamfers / fillets
        self.embossing_front.set_sculpts(c.sculpts)      # M22 meshes
        self.inlays_front.set_features(c.inlays)         # §8a seats
        self.set_holding_params(c.holding)
        self._update_passes_readout()  # the restored stock drives the pass count
        # The pocket depth and angle bound each other, so a reopened tilted
        # pocket needs its ranges computed for *its* values, not the defaults'
        # (`set_temple_params` already does; this one did not).
        self._refresh_limits()
        self.castle_changed.emit()
        self.stock_changed.emit()

    def cam_params(self) -> CastleCamParams:
        """Snapshot the CAM tab into the persisted CastleCamParams schema.

        Updates the params last loaded via `set_cam_params` rather than building a
        fresh model. `CastleCamParams` carries a dozen fields with no widget —
        `pocket_stepover_mm`, `ramp_step_mm`, `relief_link_gap_mm`, the link-retract
        and screw-keepout settings — and constructing a new model reset every one of
        them to the schema default. Since `_build_project_schema` saves this snapshot
        back into the project, opening a `.gmodel` with any of those tuned and
        pressing Save silently discarded the tuning. Anything the panel does not own,
        the panel does not touch.
        """
        idx = self.machine.currentIndex()
        machine_name = self._machine_names[idx] if 0 <= idx < len(self._machine_names) else "guild_cnc"

        def _opt(v: float) -> Optional[float]:
            return v if v > 0 else None

        op_tools = {}
        for op, cb in getattr(self, "op_tool_combos", {}).items():
            txt = cb.currentText()
            if txt and txt != _SAME_AS_GLOBAL:
                op_tools[op] = txt

        base = getattr(self, "_cam_base", None) or CastleCamParams()
        return base.model_copy(update=dict(
            tool_name=self.cam_tool.currentText(),
            machine_name=machine_name,
            op_tools=op_tools,
            program_zero=self._program_zero(),
            relief_stepover_mm=self.relief_stepover.value(),
            contour_stepdown_mm=self.contour_stepdown.value(),
            pocket_stepdown_mm=self.pocket_stepdown.value(),
            rough_axial_stock_mm=self.rough_axial_stock.value(),
            contour_ramp_angle_deg=self.contour_ramp_angle.value(),
            contour_lead_in="plunge" if self.contour_lead_in.currentIndex() else "ramp",
            cut_direction="conventional" if self.cut_direction.currentIndex() else "climb",
            op_enabled={n: cb.isChecked() for n, cb in self.op_checks.items()
                        if cb.isChecked() != (n not in OFF_BY_DEFAULT_OPS)},
            # the project's two-sided default, kept as it was read: the fold's
            # combos are the open part's override (`cam_overrides`, 2.1)
            two_sided=getattr(self, "_global_two_sided", "auto"),
            two_sided_output=getattr(self, "_global_two_sided_output", "two_files"),
            probe_block=self.probe_block.isChecked(),
            probe_plate_mm=self.probe_plate.value(),
            arc_tolerance_mm=self.arc_tolerance.value(),
            feed_rate_mmpm=_opt(self.feed_override.value()),
            plunge_rate_mmpm=_opt(self.plunge_override.value()),
            spindle_rpm=int(self.spindle_override.value()) or None,
            tool_feeds={k: v for k, v in self._tool_feeds.items() if not v.is_empty()},
            safe_z_clearance_mm=self.safe_z_clearance.value(),
            hold_down_height_mm=self.hold_down_height.value(),
        ))

    def missing_from_library(self, cp: CastleCamParams, material: str) -> list[str]:
        """What a project names that this machine's libraries lack, each with
        what the tab takes instead: a project opened on another machine was
        posted with another tool or material, and nothing said so (the 2.0
        bug hunt). Read before `set_cam_params`, which settles on the
        replacements."""
        out = []
        if material and self.material.findText(material) < 0:
            out.append(f"material {material!r}; the tab takes "
                       f"{self.material.currentText()!r}")
        if cp.tool_name and self.cam_tool.findText(cp.tool_name) < 0:
            out.append(f"tool {cp.tool_name!r}; the tab takes {self.cam_tool.currentText()!r}")
        for op, name in (cp.op_tools or {}).items():
            cb = getattr(self, "op_tool_combos", {}).get(op)
            if name and cb is not None and cb.findText(name) < 0:
                out.append(f"{op}'s tool {name!r}; the op takes the global tool")
        if cp.machine_name and cp.machine_name not in self._machine_names:
            out.append(f"machine {cp.machine_name!r}; the tab takes "
                       f"{self.machine.currentText()!r}")
        return out

    def set_cam_params(self, cp: CastleCamParams) -> None:
        """Restore the CAM tab from a persisted CastleCamParams (prefs/project)."""
        # Keep the whole model as the base `cam_params` updates, so the fields with
        # no widget survive the round-trip instead of reverting to schema defaults.
        self._cam_base = cp
        self._tool_feeds = {k: v.model_copy() for k, v in (cp.tool_feeds or {}).items()
                            if not v.is_empty()}
        if cp.tool_name:
            self.cam_tool.setCurrentText(cp.tool_name)
        for op, cb in getattr(self, "op_tool_combos", {}).items():
            name = cp.op_tools.get(op) or DEFAULT_OP_TOOLS.get(op)   # M11 fine-tool default
            cb.blockSignals(True)
            cb.setCurrentText(name if name and cb.findText(name) >= 0 else _SAME_AS_GLOBAL)
            cb.blockSignals(False)
        if cp.machine_name in self._machine_names:
            self.machine.setCurrentIndex(self._machine_names.index(cp.machine_name))
        self._set_program_zero(cp.program_zero)
        self.relief_stepover.setValue(cp.relief_stepover_mm)
        self.contour_stepdown.setValue(cp.contour_stepdown_mm)
        self.pocket_stepdown.setValue(cp.pocket_stepdown_mm)
        self.rough_axial_stock.setValue(cp.rough_axial_stock_mm)
        self.contour_ramp_angle.setValue(cp.contour_ramp_angle_deg)
        self.contour_lead_in.blockSignals(True)
        self.contour_lead_in.setCurrentIndex(1 if cp.contour_lead_in == "plunge" else 0)
        self.contour_lead_in.blockSignals(False)
        self.contour_ramp_angle.setEnabled(cp.contour_lead_in != "plunge")
        self.cut_direction.blockSignals(True)
        self.cut_direction.setCurrentIndex(1 if cp.cut_direction == "conventional" else 0)
        self.cut_direction.blockSignals(False)
        for name, cb in self.op_checks.items():
            cb.blockSignals(True)
            cb.setChecked(cp.is_op_enabled(name))
            cb.blockSignals(False)
        self._refresh_operations_hint()
        # the project's two-sided default; the open part's override, set
        # after this on a switch (`set_cam_overrides`), shows in its place
        self._global_two_sided = getattr(cp, "two_sided", "auto")
        self._global_two_sided_output = getattr(cp, "two_sided_output", "two_files")
        for w in (self.probe_block, self.probe_plate):
            w.blockSignals(True)
        self.probe_block.setChecked(bool(getattr(cp, "probe_block", False)))
        self.probe_plate.setValue(float(getattr(cp, "probe_plate_mm", 0.0)))
        for w in (self.probe_block, self.probe_plate):
            w.blockSignals(False)
        self._show_two_sided(self._global_two_sided, self._global_two_sided_output)
        self.arc_tolerance.setValue(cp.arc_tolerance_mm)
        self.feed_override.setValue(cp.feed_rate_mmpm or 0.0)
        self.plunge_override.setValue(cp.plunge_rate_mmpm or 0.0)
        self.spindle_override.setValue(cp.spindle_rpm or 0)
        self.safe_z_clearance.setValue(cp.safe_z_clearance_mm)
        self.hold_down_height.setValue(cp.hold_down_height_mm)

        self._refresh_tool_feed_rows()       # the rows show the restored feeds

    def temple_params(self) -> TempleParams:
        """Temple component params from the Temple tab (BUILDPLAN M7.3)."""
        return TempleParams(
            blank_length_mm=self.temple_blank_length.value(),
            blank_width_mm=self.temple_blank_width.value(),
            blank_thickness_mm=self.temple_blank_thickness.value(),
            hinge_pocket_depth_mm=self.temple_hinge_depth.value(),
            hinge_pocket_angle_deg=self.temple_hinge_angle.value(),
            inlay_depth_mm=self.temple_inlay_depth.value(),
            inlays=self.inlays_temple.features(),
            engrave_depth_mm=self.temple_engrave_depth.value(),
            engrave_stepdown_mm=self.temple_engrave_stepdown.value(),
            engrave_tool=self.temple_engrave_tool.currentText(),
            engrave_centerline=self.temple_engrave_centerline.isChecked(),
            hinge_tool=self.temple_hinge_tool.currentText(),
            profile_tool=self.temple_profile_tool.currentText(),
            emboss_tool=self.temple_emboss_tool.currentText(),
            sculpts=self.embossing_temple.sculpts(),
            snap_to_blank_end=self.temple_snap_blank.isChecked(),
            stock_side=self.temple_stock_side.currentText(),
            origin_from_drawing=self.temple_origin_from_drawing.isChecked(),
            core_guide_width_mm=self.temple_core_width.value(),
            core_guide_length_mm=self.temple_core_length.value(),
            tip_bend=self.tip_bend_params(),
            onion_skin_mm=self.onion_skin.value(),
            hand_finishing_allowance_mm=self.hand_allowance.value(),
            holding=self.holding_params(),
            fixture_zone=self._temple_fixture_zone,
        )

    def set_hinge_pocket_angle(self, angle_deg: float) -> None:
        """The front's component pocket angle, as the draft view's *Match
        pocket angle* sets it (2.3); the change signal fires as a typed
        value would."""
        self.hinge_pocket_angle.setValue(float(angle_deg))

    def tip_bend_params(self):
        """The Temple tab's Forming section (2.3)."""
        from guildmodel.core.project.schema import TipBendParams
        return TipBendParams(length_to_bend_mm=self.temple_bend_length.value(),
                             drop_angle_deg=self.temple_bend_angle.value(),
                             bend_radius_mm=self.temple_bend_radius.value(),
                             inward_angle_deg=self.temple_bend_inward.value(),
                             inward_start_mm=self.temple_bend_inward_start.value())

    def set_tip_bend_params(self, tb) -> None:
        for sb, val in ((self.temple_bend_length, tb.length_to_bend_mm),
                        (self.temple_bend_angle, tb.drop_angle_deg),
                        (self.temple_bend_radius, tb.bend_radius_mm),
                        (self.temple_bend_inward, tb.inward_angle_deg),
                        (self.temple_bend_inward_start, tb.inward_start_mm)):
            sb.blockSignals(True); sb.setValue(val); sb.blockSignals(False)

    def set_tip_bend_readout(self, text: str) -> None:
        self.temple_bend_readout.setText(text)

    # ------------------------------------------------------- the temples' link

    def _build_temple_link(self) -> None:
        """The temples' link (2026-11-02): one switch on the tab strip's corner,
        so it is on every tab while a temple is open and on none of a front's.
        Linked, the open temple's Temple, Cut and Machine settings are the
        other temple's too; unlinked, each temple keeps its own. The window
        owns the workspaces, so a click only asks it (`temples_link_requested`)
        and the button shows its answer (`set_temples_linked`)."""
        self.temple_link_btn = QToolButton()
        self.temple_link_btn.setObjectName("templeLinkButton")
        self.temple_link_btn.setCheckable(True)
        self.temple_link_btn.setChecked(True)
        self.temple_link_btn.setAutoRaise(True)
        self.temple_link_btn.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.temple_link_btn.clicked.connect(
            lambda on: self.temples_link_requested.emit(bool(on)))
        self.setCornerWidget(self.temple_link_btn, Qt.Corner.TopRightCorner)
        self.temple_link_btn.setVisible(False)
        self._refresh_temple_link()

    def set_temples_linked(self, on: bool) -> None:
        """Show the temples linked or not; says nothing back to the window."""
        self.temple_link_btn.blockSignals(True)
        self.temple_link_btn.setChecked(bool(on))
        self.temple_link_btn.blockSignals(False)
        self._refresh_temple_link()

    def temples_linked(self) -> bool:
        return self.temple_link_btn.isChecked()

    def set_temple_link_visible(self, on: bool) -> None:
        """Shown while a temple is open and the project has another temple."""
        self.temple_link_btn.setVisible(bool(on))

    def _refresh_temple_link(self) -> None:
        from guildmodel.gui import icons
        on = self.temple_link_btn.isChecked()
        self.temple_link_btn.setText("Linked" if on else "Unlinked")
        icon = icons.themed_icon("temples-linked" if on else "temples-unlinked",
                                 getattr(self, "_dark", False))
        if icon is not None:
            self.temple_link_btn.setIcon(icon)
        self.temple_link_btn.setToolTip(
            "Temples linked: this temple's Temple, Cut and Machine settings are "
            "the other temple's too (each keeps its own seats and fixture zone).\n"
            "Click to unlink and set each temple on its own."
            if on else
            "Temples unlinked: each temple keeps its own settings.\n"
            "Click to link them again; the other temple then takes this one's "
            "settings, after asking.")

    def set_temple_params(self, t: TempleParams) -> None:
        """Restore the Temple tab from a TempleParams (component activation)."""
        self._temple_fixture_zone = t.fixture_zone
        for sb, val in (
            (self.temple_blank_length, t.blank_length_mm),
            (self.temple_blank_width, t.blank_width_mm),
            (self.temple_blank_thickness, t.blank_thickness_mm),
            (self.temple_engrave_depth, t.engrave_depth_mm),
            (self.temple_engrave_stepdown, t.engrave_stepdown_mm),
            (self.temple_hinge_depth, t.hinge_pocket_depth_mm),
            (self.temple_hinge_angle, t.hinge_pocket_angle_deg),
            (self.temple_inlay_depth, t.inlay_depth_mm),
            (self.onion_skin, t.onion_skin_mm),
            (self.hand_allowance, t.hand_finishing_allowance_mm),
            (self.temple_core_width, t.core_guide_width_mm),
            (self.temple_core_length, t.core_guide_length_mm),
        ):
            sb.blockSignals(True); sb.setValue(val); sb.blockSignals(False)
        self.set_holding_params(t.holding)
        self.set_tip_bend_params(t.tip_bend)             # the tip bend (2.3)
        self.inlays_temple.set_features(t.inlays)        # §8a seats
        self.embossing_temple.set_sculpts(t.sculpts)     # the meshes (2026-11-02)
        self._update_passes_readout()        # the temple blank drives the pass count
        for cb, val in ((self.temple_engrave_tool, t.engrave_tool),
                        (self.temple_hinge_tool, t.hinge_tool),
                        (self.temple_profile_tool, t.profile_tool),
                        (self.temple_emboss_tool, t.emboss_tool),
                        (self.temple_stock_side, t.stock_side)):
            if cb.findText(val) >= 0:
                cb.blockSignals(True); cb.setCurrentText(val); cb.blockSignals(False)
        self.temple_engrave_centerline.blockSignals(True)
        self.temple_engrave_centerline.setChecked(t.engrave_centerline)
        self.temple_engrave_centerline.blockSignals(False)
        self.temple_snap_blank.blockSignals(True)
        self.temple_snap_blank.setChecked(t.snap_to_blank_end)
        self.temple_snap_blank.blockSignals(False)
        self.temple_origin_from_drawing.blockSignals(True)
        self.temple_origin_from_drawing.setChecked(t.origin_from_drawing)
        self.temple_origin_from_drawing.blockSignals(False)
        self.temple_stock_side.setEnabled(t.snap_to_blank_end)
        self.temple_origin_from_drawing.setEnabled(t.snap_to_blank_end)
        self._refresh_temple_limits()
        self._refresh_tool_feed_rows()

    def block_params(self) -> BaseCurveBlockParams:
        """Base-curve forming-block params from the Base Curve tab (BUILDPLAN M7.3)."""
        return BaseCurveBlockParams(
            blank_length_mm=self.block_blank_length.value(),
            blank_width_mm=self.block_blank_width.value(),
            blank_thickness_mm=self.block_blank_thickness.value(),
            material=self._block_material,
            profile_tool=self.block_profile_tool.currentText(),
            onion_skin_mm=self.onion_skin.value(),
            hand_finishing_allowance_mm=self.hand_allowance.value(),
            holding=self.holding_params(),
            hole_count=self.block_hole_count.value(),
            hole_spacing_mm=self.block_hole_spacing.value(),
            hole_diameter_mm=self.block_hole_diameter.value(),
            hole_arrangement=self.block_hole_arrangement.currentText(),
            drill_tool=self.block_drill_tool.currentText(),
            peck_depth_mm=self.block_peck_depth.value(),
            drill_breakthrough_mm=self.block_breakthrough.value(),
            fixture_zone=self._block_fixture_zone,
        )

    def set_block_params(self, b: BaseCurveBlockParams) -> None:
        """Restore the Base Curve tab from a BaseCurveBlockParams (activation)."""
        self._block_fixture_zone = b.fixture_zone
        self._block_material = b.material
        for sb, val in (
            (self.block_blank_length, b.blank_length_mm),
            (self.block_blank_width, b.blank_width_mm),
            (self.block_blank_thickness, b.blank_thickness_mm),
            (self.onion_skin, b.onion_skin_mm),
            (self.hand_allowance, b.hand_finishing_allowance_mm),
            (self.block_hole_spacing, b.hole_spacing_mm),
            (self.block_hole_diameter, b.hole_diameter_mm),
            (self.block_peck_depth, b.peck_depth_mm),
            (self.block_breakthrough, b.drill_breakthrough_mm),
        ):
            sb.blockSignals(True); sb.setValue(val); sb.blockSignals(False)
        self.block_hole_count.blockSignals(True)
        self.block_hole_count.setValue(b.hole_count)
        self.block_hole_count.blockSignals(False)
        self.set_holding_params(b.holding)
        self._update_passes_readout()        # the block blank drives the pass count
        for cb, val in ((self.block_profile_tool, b.profile_tool),
                        (self.block_hole_arrangement, b.hole_arrangement),
                        (self.block_drill_tool, b.drill_tool)):
            if cb.findText(val) >= 0:
                cb.blockSignals(True); cb.setCurrentText(val); cb.blockSignals(False)
        self._refresh_tool_feed_rows()

    # ------------------------------------------------------------------ material

    def material_name(self) -> str:
        """The project's selected material (the Cut tab's combo)."""
        return self.material.currentText()

    def effective_cam_params(self) -> CastleCamParams:
        """`cam_params()` with the ACTIVE component's overrides applied (M16).

        Every single-component posting path should call this rather than
        `cam_params()`, so a base-curve block in acetal is not cut at the acetate
        frame's depth per pass. The material itself is not a CAM field — it selects
        the preset the post clamps against; see `effective_material_name`.
        """
        return self.cam_params_for(self.effective_material_name(), self.cam_overrides())

    def cam_params_for(self, material: str,
                       overrides: ComponentCamOverrides | None = None) -> CastleCamParams:
        """`cam_params()` for a component cut from `material`, its `overrides` on top:
        the Cut tab's row only when that is the project material (`for_material`).
        Until the per-tool feeds (2026-09-27) the temple and block paths never
        read the row; when they began to, a lone block was cut at the acetate
        front's feeds (found posting against v1.7.0, 2026-09-29)."""
        cam = for_material(self.cam_params(), material, self.material_name())
        return (overrides or ComponentCamOverrides()).apply(cam)

    def effective_material_name(self) -> str:
        """The material this component is actually cut from — its own override if
        it has one, else the project's."""
        return self.cam_overrides().material or self.material_name()

    def posting_material_name(self) -> str:
        """The material the active component's program is clamped against: a
        base-curve block's own (`BaseCurveBlockParams.material`, which the block
        path reads; acetal as shipped), else `effective_material_name()`."""
        if getattr(self, "_component_kind", None) in (
                ComponentKind.BASE_CURVE_RIGHT, ComponentKind.BASE_CURVE_LEFT):
            return self._block_material
        return self.effective_material_name()

    def set_material(self, name: str) -> None:
        """Select a material without repopulating the feeds (used on restore,
        where the persisted CAM values are applied separately)."""
        i = self.material.findText(name)
        if i >= 0:
            self.material.blockSignals(True)
            self.material.setCurrentIndex(i)
            self.material.blockSignals(False)

    def _on_material_changed(self) -> None:
        self.apply_material_values(material_store.cam_values(self.material.currentText()))

    def apply_material_values(self, vals: dict) -> None:
        """Load a material's feeds/speeds/stepover/stepdown into the CAM tab."""
        spins = {
            "feed_rate_mmpm": self.feed_override,
            "plunge_rate_mmpm": self.plunge_override,
            "relief_stepover_mm": self.relief_stepover,
            "contour_stepdown_mm": self.contour_stepdown,
            "rough_axial_stock_mm": self.rough_axial_stock,
        }
        for key, sb in spins.items():
            if key in vals:
                sb.blockSignals(True); sb.setValue(float(vals[key])); sb.blockSignals(False)
        if "spindle_rpm" in vals:
            self.spindle_override.blockSignals(True)
            self.spindle_override.setValue(int(vals["spindle_rpm"]))
            self.spindle_override.blockSignals(False)
        self.cam_changed.emit()

    def current_material_values(self) -> dict:
        """The feeds/speeds/stepover/stepdown currently in the CAM tab — for
        comparing against the material's stored defaults (write-back prompt)."""
        return {
            "spindle_rpm": int(self.spindle_override.value()),
            "feed_rate_mmpm": float(self.feed_override.value()),
            "plunge_rate_mmpm": float(self.plunge_override.value()),
            "relief_stepover_mm": float(self.relief_stepover.value()),
            "contour_stepdown_mm": float(self.contour_stepdown.value()),
            "rough_axial_stock_mm": float(self.rough_axial_stock.value()),
        }

    # ------------------------------------------------------------------ helpers

    @property
    def layer_checks(self) -> dict[str, QCheckBox]:
        return self._layer_checks
