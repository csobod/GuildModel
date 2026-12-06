# GuildModel

Free, open-source CAM tool for spectacle frame cutting on GRBL CNC machines.

GuildModel takes a GuildDraw drawing (a `.gdraw`, or a frame-front DXF) and
builds the posterior relief the way a maker models it, the **castle**: tower
zones (endpieces, bridge, nosepads), eyewire walls, and rolling-ball footing
fillets. Then it generates the GRBL programs for the Guild CNC fixture
(component pockets, rough and fine relief, the features, the eyewires and the
perimeter, released by a hand-finished onion skin), and for a front that
carries anything on its face, the anterior first in a two-sided job.

![The GuildModel window: a frame front shaded with its feature edges in the 3D view, the pad-splay parameters on the Model tab, and the cut-simulation and build log below](docs/GuildModel150Screenshot.png)

## Status

**v2.3.2.** GuildModel builds the castle relief and the GRBL or UCCNC
programs for a frame front, its temples and per-lens base-curve forming blocks; cuts a front
or a temple on both faces when it needs it; nests the parts on the worktable;
and simulates every cut on a solid model of the stock. With it come a maker's
guide (`docs/USER-GUIDE.md`), inlay seats, embossed meshes on the front and
the temples, an optional lens bevel groove (drageoir V-groove in each eyewire
wall, off by default), a Forming view that shows and exports the front as it
will be after the press and the bench, the press dies that form it, and a
Draft view that assembles the formed frame with its temples and writes the
dimensioned blueprint.

> **New in v2.3.2 — marriage, and the blueprint laid out.** **Marriage** on the
> Draft panel shows the frame as it is finished by hand: each endpiece
> trimmed to its temple's outer face, top and bottom and faired back into the
> outline, in the assembled 3D model and in the blueprint's dimensioned
> views; no program cuts it. **A tool you add can be given its Id,** the name
> every tool list shows, and the open project and older projects follow a
> rename. **Embossing answers:** a change to a mesh no longer rebuilds the
> frame under it, a dense mesh is simplified at the size it is placed at, a
> large file is read under a progress dialog, and the part stays on screen
> while it rebuilds. **Generate, Simulate and the worktable share one relief
> of the front,** so a Simulate after Generate takes a third of the time, and
> a blueprint is made five times faster. The views are centered on the
> page and spaced evenly, and with the hinge detail and the notes off, legal
> paper holds them at 1:1. The titles are larger, flush left and read TOP,
> FRONT and SIDE. Sheet 2 adds a light dotted outline of the frame before
> forming, the guide for temple marriage. The text, the labels and the
> warnings each have their own color, and the paper can be transparent for
> colored stock or white toner. **The same on Windows, macOS and Linux:**
> 2.3.0 and 2.3.1 were built with a Qt that crowded a number against its
> arrows on Windows and macOS; 2.3.2 is built with Qt 6.11.2 again, pinned;
> the arrows are GuildModel's own now, the same as GuildDraw's,
> and all three platforms share one style, one palette, one text size and
> one typeface, Noto Sans, which ships with the program.
> **The mouse wheel scrolls and changes no value it passes over;** click a
> field and a blue outline shows the wheel is its own, and Preferences can
> put a delay between the two. **Help ▸ Check for a Newer Version…** opens
> guild.vision/software, and a copy 45 days old says so; GuildModel asks no
> server. The full notes are in `CHANGELOG.md`.

> **New in v2.3.1 — STEPCRAFT on UCCNC, and the worktable sorted.** Pick
> **STEPCRAFT (UCCNC, tool changer)** in the Machine list and every program
> is written in UCCNC's G-code: `T… M6` for the changer, `G43 H…` for the
> tool's length, retracts to the top of Z. Each tool needs its pocket as its
> Tool number in Preferences ▸ Tools; home the machine and air-cut the first
> program. A bed zeroed anywhere but its lower-left now simulates where it
> cuts, the Bed group says the point it touches off, and a bed drawn in
> Fusion 360 keeps every zone. Editing the lens groove cutter in the tool
> library no longer flattens it; if you edited it before, *Reset to shipped*.
> The full notes are in `CHANGELOG.md`.

> **New in v2.3.0 — the draft view and the blueprint.** **View ▸ Draft (D)**
> shows the frame after forming with its temples bent and opened at the
> angle of side and the splay you set, the hinge filled in from the drawn
> pocket (rivet, heat-set cleat or spring), the butt cut that makes up what
> the hinge alone does not give, and seven bench checks. **Export
> Blueprint…** writes the dimensioned drawing: the front, top and side views
> in first- or third-angle projection, the hinge detail, the tolerances, the
> ISO 7200 title block, and a 1:1 alignment template on sheet 2; PDF, SVG,
> DXF or a printer, with the paper, the views, the font, the colors and the
> shop's title-block cells as defaults in Preferences. GuildDraw 2.3's forming and tip bend are read from
> the drawing, and the Forming panel speaks per side, as GuildDraw's group
> does. From the held 2.1 round: a temple's second side, cut first in G55 and
> flipped over its length; the temples' link; Embossing on a temple; meshes
> placed by hand; Program Zero's Shift X, Y and Z. Re-post temple programs;
> the full notes are in `CHANGELOG.md`.

> **New in v2.0.0 — both faces of the frame.** A front that carries anything
> on its anterior (a brow chamfer, a bezel, a round-over, an inlay seat) is
> cut in two setups: the anterior first, front face up, only what its
> features need; then the flip, and the posterior as a one-sided job cuts it,
> onion skin and all. The program is two files, or one that pauses for the
> flip; the simulation plays the whole job, the flip included; and the log
> says where the anterior takes the onion skin's hold away. 2.0 also brings
> the INLAY layer's seats for plaques, laminates and plates; sculpts, your own
> meshes on the frame; press dies for the formed front; a stock engine that
> simulates a true solid, with a stricter verdict; the Worktable redone;
> separated rims and the monocle; and the COMPONENT layer, HINGE renamed, for
> hinges, bridges, endpieces and bridge bars alike. GuildModel reads only the
> curves you drew, never GuildDraw's Ghost: bake a front drawn as a half
> before you open it. Re-post every program; the full notes are in
> `CHANGELOG.md`.

> **New in v1.8.1 — a drawn logo is engraved as a filled shape.** A closed
> curve drawn on a temple's ENGRAVING layer, a logo or a mark, was treated as
> text and reduced to the center line of its strokes, which turned a six-armed
> logo into a forked stick figure in the model, the simulation and the
> program. Text is still engraved as stroke centerlines (the Temple tab's
> option now says so: *Engrave text as stroke centerlines*). A closed curve
> the maker drew is cut out as a filled shape to the engraving depth; a closed
> curve inside it is left standing, so an O is two circles and a disc is one;
> an open curve is traced as a stroke. All with the same bit at the same
> depth. Over a DXF, which cannot tell text from drawing, the option applies
> to every closed curve as before. Every program for a temple without a drawn
> closed curve on ENGRAVING is byte-identical to 1.8.0.

> **New in v1.8.0 — the front as it will be worn.** **View ▸ Forming (F)**
> bends the frame front the way the press and the bench will: the base curve
> molded into each rim, in diopters as the forms are tagged; the face form at
> the bridge center line; and the bridge set forward between the two creases
> the V plate leaves, at a chosen gap, angle and offset, by a die of a chosen
> radius, with the crease left sharp or blended — all driven live from a
> panel under the 3D view, with each crease a clean edge in the mesh. The maker's SBT press rows ship as presets; your
> own presses go in `~/.guildmodel/presses.yaml`. **Export Formed STL** writes that front, with
> the lens bevel groove in the rims, as one closed solid for SLA printing, and
> **Export All STL** adds it whenever a project's forming is not flat. Nothing
> a machine cuts changes: the CAM cannot import the forming code, the posted
> program is byte-identical with forming on and off, and the readiness dot
> never reads a forming value. **Preferences ▸ Parts** holds the defaults every
> new drawing starts from — each kind of part's program zero, the temples'
> blank-end snap and stock side, blank sizes, the block's hole pattern and the
> tools — and saving a project that zeroes, aligns or stocks differently
> offers, once, to adopt it; every such offer has a *Don't ask again*. The Cut tab's
> **Feeds & Speeds** group shows one row per tool the open component's program
> uses, what that tool will cut at and where the number comes from, and a
> temple's program now runs its briefest tool first, so the engraving bit goes
> in before the end mill and the operator swaps once; temple programs change
> order, so re-post them. The pre-release bug hunt also fixed a reopened
> project losing its stored program, saved every component's program rather
> than the active tab's, and made the Cancel button stop a build; the rest of
> the notes are in `CHANGELOG.md`.

> **New in v1.7.0 — every component you can build, you can export.** Export STL
> was wired to the frame front alone; a temple and a base-curve forming template
> had no path out to a file at all, and a maker who asked for one was told to
> draw five SCULPT section cuts, which is advice that component can never take.
> Now anything that builds, exports. **Export All STL** (Ctrl+Shift+E) takes one
> folder and writes every buildable component into it, numbering the templates
> when a drawing carries more than two lens curves. Exports are also **the
> model's own triangles** now rather than a raster remesh of them; on a frame
> front that is 34,000 triangles and 1.71 MB in place of 262,000 and 13.10 MB.
>
> *The base-curve template had been unexportable for two separate reasons.* The
> rim conform projects grid vertices onto a polyline, which produces triangles
> of exactly zero area; the validity check dropped those before counting open
> edges, and dropping a face out of a valid tiling unpairs three edges that were
> never open. 86 such faces were reported as **258 gaps** in a solid that
> trimesh, an STL round-trip and the Euler characteristic all called closed. The
> check now counts gaps and self-contacts on the surfaces that can answer each
> question, and the mesher no longer emits the faces in the first place.
>
> *Three faults that passed every gate are also fixed.* An OpenCASCADE boolean
> switch was rejecting face pairs that do intersect; one frame came out
> **29.1 mm3 light with every check green**, contradicted by two independent
> kernels. A footing blend that will not close now falls back to flat terraces
> at a cost of 0.017% of the part. And the fixed three-hole M4 mounting pattern
> is finally measured against the lens being cut: **10 of 96** templates in a
> real corpus have a hole that breaks the rim, which leaves a watertight mesh
> and a template that cannot be bolted down.
>
> **No program changes.** The toolpath generator reads the relief heightfield
> and never touches the mesher this release rewrote, so programs posted with
> v1.6.0 remain valid and nothing needs re-posting.

> **New in v1.6.0 — the CAM measures its own output.** A maker read a Z-axis
> sawtooth off a toolpath display, wrote his own analyzer, and refused to run
> the program. He was right, and nothing here would have caught it, because
> nothing in the pipeline ever measured how the programs it writes actually
> **move**. Now something does: every posted operation is measured for Z
> reversals, worst amplitude and near-plunge moves; the numbers reach the
> Inspector, ride in the program's own header so you can quote them, and a
> flagged program asks before it leaves the app. It asks — it does not refuse.
> You may need that program for a test cut, and the value was never the veto,
> it is that nobody posts one of these without having been shown the number.
>
> *Three separate faults produced his sawtooth, and all three are fixed.* The
> posterior feature stepover had a floor **below the grid the program is
> rasterized on**, so the finishing rings traced quantization instead of the
> chamfer. Ring linking bridged a masked gap by asking only how **wide** it
> was, never how **tall** — dragging the cutter up onto uncut stock at the rim
> and back down, at cutting feed. Path stitching had the identical hole. On his
> frame: **966 → 16** significant Z reversals, worst move **3.88 → 0.35 mm**,
> and no move over 71° anywhere in the program.
>
> **Re-post any program you still have.** The relief stepover moved from 0.9 to
> 1.0 mm — a shorter cycle at identical cut coverage — so a program posted
> before this release is not the program this release writes.

> **Also in v1.6.0.** A **ball nose assigned to Rough or Fine Relief** is now
> called out in the Inspector as you assign it: a ball rolls down every terrace
> wall a flat glides over, and posts a Z-heavy program for no gain. Its home is
> the **Features** operation, where it measures *better* than a flat. Two fixes
> in the posted G-code itself: retract cycles that rapided nowhere and plunged
> back to the point they left are gone, and the header is pure ASCII — it
> carried one em dash, and not every field controller is unicode-tolerant.
> Finally, when a job runs **different tools on different operations**, each
> operation now measures the stock with its own tool instead of borrowing the
> roughing tool's.

> **New in v1.5.0 — the posterior features answer to the maker.** The bridge relief's
> cross-section is now a **U with both corners named** — an exterior radius where
> it leaves the bridge face, an interior radius at the trough — in the same
> language the footing already uses; it had neither before, so there was nothing
> to turn. The pad splay can be cut **non-contiguous**, starting each half clear
> of a settable center gap, so a **keyhole bridge** keeps its shape instead of
> being planed off. And the features are cut by their own **Features** operation
> with its own tool: a ball nose for the chamfers and scoops, an end mill for the
> hinges, footing and sculpting. *Fixed with them: the two solid kernels had been
> cutting a half-ellipse where the heightfield the CAM posts from carved a cosine
> bell — 57% more material removed than the program believed. All three kernels
> now build the same section.*

> **Fixed — the spike of material at the nosepad.** A footing blend is swept
> along its seam, so it stops flat at its last station and leaves standing
> whatever the frame's outline flares back underneath it: a fin of raw blank
> where the nosepad meets the bridge, **2.4 mm** proud on a maker's frame. Since
> v1.4.0 the model kernel is also what the CAM posts from, so it was going to be
> cut, not just seen. How far that end has to travel to clear the zone is a
> property of the drawing rather than a constant, and it is now measured per seam
> end — **every frame we have was short, this repo's own three fixtures
> included.** Nothing to set; reopen a drawing and rebuild.

> **Also fixed — the pad splay's run-out, and a turntable to see it with.** The
> end feather scaled the cut's *depth* but not its *width*, so a run ended as a
> flat shelf at full width and then stopped dead — invisible on a normal splay,
> because the crest is already tapering there, and 7.5 mm of sharp shelf on the
> inner ends of a **non-contiguous** one. It now lifts the chamfer out of the
> surface at full width and angle, so the cut narrows away to nothing at every
> end. Same slider, no new control. And the 3D viewer has a **turntable** —
> the LP button beside the camera presets, or `Alt+T`, with a speed slider; it
> spins about the view you set up, so tip the part first and it turns on that
> axis.

> **Fixed — Trim start / Trim end, and the turntable's hotkey.** The trim
> sliders on an edge feature did nothing at all on any feature without a zone
> filter, which is most of them: the span was handed back before the trims were
> applied. They work now, whole-ring runs included — trimming is how you turn a
> round-over that goes all the way round into one with two real ends. Making
> them live also turned up a cutter that stopped flush *in* the face it was
> leaving rather than crossing it, which could leave a run's end unexportable;
> that is fixed for every edge feature, trimmed or not. And `Alt+T` never
> reached the turntable — the binding was correct, but the action sat in no menu
> and on no toolbar, so nothing could fire it; rebinding it in Preferences
> didn't help for the same reason. Every rebindable action is now reachable by
> its key.

> **New in v1.4.0 — the frame has a front (first V2 installment).** The model now
> carries an **anterior surface** as well as the posterior castle, and a new
> **Edge Features** list on the Model tab cuts partial-span chamfers and fillets
> into either face — the anterior brow chamfer over each eyewire, stopping short
> of the bridge, that thick modern frames want. A run's span is chosen by castle
> zone, tapers to nothing at each end, can vary in width along its length, and
> mirrors to the other side as one feature. The eyewire bezel can now be cut into
> the front face instead of, or as well as, the back. **This is modeling and 3D
> preview only** — machining the front needs the flip setup, which is the next
> milestone. Posterior programs are unchanged.

> **New in v1.3.0 — toolpath control.** The Cut tab now decides how the part is
> held (onion skin or hold-down tabs), which operations run at all (uncheck one to
> cut a job in stages), and what any single component overrides from the project's
> CAM settings — most usefully its material, so acetal forming blocks stop
> inheriting the acetate frame's depth per pass. The Machine tab adds climb /
> conventional milling and a ramp-or-plunge lead-in. Defaults are unchanged, so an
> existing project posts exactly as it did in v1.2.0. **Hold-down tabs are new and
> have not been cut on real stock** — air-cut the first one.

> **Upgrading from v1.1.0 — this changes how deep your programs cut.** Depth per
> pass was set on a frame-only panel that was hidden whenever a temple or
> base-curve block was the active component, and the shipped default asked for a
> 4 mm bite: a stock 4 mm temple blank came out as **one full-depth pass**, with no
> control to change it. Depth per pass now lives on the **Cut** tab for every
> component kind, with a read-out of the resulting pass count, and the shipped
> acetate default drops from 4.0 mm to 1.5 mm. Blind pockets and deep engraving
> step down too, and temple/base-curve programs finally honor the machine's and
> material's depth-of-cut ceiling. **Re-post any program you still have**, and
> treat the new pass structure as you would any new program — air-cut, then a test
> piece.

> **Upgrading from v1.0.0:** worktable programs built their relief on the
> 3D-preview grid rather than the cutting grid, which put a lot of unnecessary Z
> motion into the toolpath. Re-nest and re-post any `worktable.nc` you still have
> before running it — the fix is in the generator, not the file. Single-component
> programs were unaffected.

The **whole-bed workflow is now hardware-proven**: a complete nested worktable —
frame front, both temples, and both base-curve forming blocks — has been cut on
real stock in one program on the Guild CNC (LUNYEE 3020 Nova), on top of the
existing end-to-end frame-front proof (GuildDraw DXF → castle relief → five-op
GRBL program → cut on a Carbide 3D Nomad).

Still **beta**: the **lens bevel groove** (built and verified in cut simulation,
off by default, not yet cut on real stock), the **two-sided job** on a front or
a temple, and the **embossed meshes**; treat their first real cuts as you would
any new program (air-cut, then a test piece).

**Known issue — an edge feature can fold where an outline turns very sharply.**
Where a run passes a near-cusp — a corner turning tighter than the feature is
deep, such as the aviator fixture's endpiece at 58° in a quarter-millimeter —
the swept cut can cross itself and leave a model that will not export. The app
says so plainly in the log and the Inspector ("the model overlaps itself along
N edges") and does not count the model as built; a program you have already
stored drops the readiness dot to yellow, *Program stored · model has
problems*. Nudging the run's
**Trim start** / **Trim end** past the corner, or
easing the corner in the drawing, clears it. Measured at **7 of 288** builds
across the three fixtures, both faces, both profiles and trims from 0.5 to
12 mm.

The milestone history and the reasoning behind each decision live in the commit
messages, which are written to be read.

## Requirements

Python 3.12 or newer (the packaged Windows installer bundles its own runtime —
no Python needed to run it).

## Install (Windows)

Download `GuildModel-<version>-setup.exe` from the release and run it. It is a
per-user install (no admin prompt) and registers the `.gmodel` project type. It
is not code-signed, so SmartScreen warns on first run — **More info ▸ Run
anyway**.

To build it yourself on Windows: `scripts\build_release.ps1` (needs
[Inno Setup](https://jrsoftware.org/isdl.php) for the installer; it produces the
portable `.zip` without it).

## Install (macOS)

Download `GuildModel-<version>-macos-arm64.dmg` (Apple Silicon) or
`-macos-x86_64.dmg` (Intel) and drag the app to Applications. The builds are
unsigned, so the first launch needs **right-click the app ▸ Open ▸ Open**.

## Install (Linux, or from source on any platform)

There is no packaged Linux build. Download `GuildModel-<version>-source.zip`
from the release (or clone this repo) and install it into a virtualenv:

```
python -m venv .venv
source .venv/bin/activate
pip install .
guildmodel
```

**Install `.` and not `.[dev]`.** The `dev` extra exists for the parity gates
and pulls OpenCASCADE (`cadquery-ocp`, **264 MB**) that the app itself never
loads: the B-Rep kernel is not the default, does not post G-code, and no
posterior feature reaches it on the shipped path. A plain `pip install .` gets
you the whole application.

If you do want the third kernel, `pip install ".[brep]"` installs it and
`GUILDMODEL_BREP=1 guildmodel` puts it in Preferences ▸ General. Without both,
`core.kernels` resolves a saved `"brep"` preference to the mesh kernel, so
nothing breaks by leaving it out.

Wayland needs nothing from you; see
[Linux / Wayland](#linux--wayland--handled-automatically) below.

## Building releases without that platform

Neither release build needs a machine of its own. Both workflows are manual —
**Actions ▸ (workflow) ▸ Run workflow** — and upload their artifacts for you to
attach to a GitHub release:

| Workflow | Runner | Artifacts |
|---|---|---|
| `.github/workflows/windows-build.yml` | `windows-latest` | portable `.zip` + `setup.exe` |
| `.github/workflows/macos-build.yml` | `macos-15` (arm64), `macos-15-intel` (x86_64) | `.zip` + `.dmg` per architecture |

Each runs the same release script a maker would run locally
(`scripts\build_release.ps1` / `scripts/build_release_macos.sh`), so a CI build
and a hand build cannot drift apart. Both gate on the full test suite first.
PyInstaller does not cross-compile, which is why this is a matter of borrowing a
runner rather than building everything in one place.

## Installation (development)

For working on GuildModel, not for running it — this is the one that pulls
OpenCASCADE, because the kernel parity gates measure the mesh against it:

```
pip install -e ".[dev]"
```

## Running the app

The install registers a `guildmodel` entry point:

```
guildmodel
```

or, without activating the venv:

```
.venv\Scripts\guildmodel.exe          # Windows
.venv\Scripts\python -m guildmodel.gui.app
```

The app opens with an empty workspace; use **File ▸ Open Drawing** (a GuildDraw
`.gdraw`) or **File ▸ Open DXF** to load a design. A reference frame front that
exercises the full castle pipeline (9 zones, component pockets, five-op G-code) is
vendored under `tests/fixtures/demo/`.

### Linux / Wayland — handled automatically

**You should not have to do anything here.** Both of the workarounds this
section used to ask for are now applied by the app at startup; the detail below
is for anyone who wants to override them or is debugging.

PyVista/VTK's Linux renderer (`vtkXOpenGLRenderWindow`) is X11-only. Under Qt's
native `wayland` plugin it cannot embed its render window — `BadWindow` on
`X_ConfigureWindow`, then a segfault the moment you build a 3D model. So on a
Wayland session GuildModel selects the `xcb` plugin (XWayland) for itself before
Qt starts. Re-tested 2026-08-07 on VTK 9.6.2 / PySide6 6.11.1 / KDE Plasma:
still required, not a stale workaround.

Running under XWayland means Qt is told the screen is 96 DPI whatever the panel
actually is, and there is no compositor scale to fall back on, so the UI comes
out small — about 68% of intended size on a 141 DPI laptop panel. GuildModel
measures the panel's true DPI and scales both the application font *and* the
stylesheet to match. (Scaling the stylesheet is the part `QT_FONT_DPI` cannot
do: Qt stylesheet `px` is a device-independent unit that ignores font DPI, and
this app pins every font size in `px`. That is why the old `QT_FONT_DPI` advice
only half-worked.)

To override, set any of these and the app will leave the scale alone:

```
QT_SCALE_FACTOR=1.25 guildmodel      # or QT_FONT_DPI, QT_SCREEN_SCALE_FACTORS
QT_QPA_PLATFORM=wayland guildmodel   # force the native plugin (3D will crash)
```

Or pin it in **Preferences** — the `ui_scale` setting takes `"auto"` (the
default), or a number; `1.0` turns scaling off entirely.

## Running tests

```
pytest
```

## License

GPLv3 or later. See `LICENSE`.
