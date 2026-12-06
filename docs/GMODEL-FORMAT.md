# `.gmodel`: the GuildModel project container

A `.gmodel` file is a ZIP archive, the same container idea as GuildDraw's
`.gdraw`. It holds everything needed to reopen a whole project in GuildModel
with no other file, and to hand the job to GuildSend, which streams it to the
machine.

Reader and writer: `guildmodel.core.project.gmodel` (`save_gmodel`,
`load_gmodel`, `extract_handoff`). Format version: **2**. Version 2 (M22,
2.0) added the `features/` folder; a reader tolerates its absence, so a
version-1 file loads with no embossed meshes.

This page replaces `GCAM-FORMAT.md`, which described the container under its
first name (`.gcam`, GuildCAM) and a back-side program (`back_cut.nc`) that
two-sided machining replaced in 2.0.

## Layout

```
job.gmodel  (zip)
├── manifest.json        # format, app, version, timestamps, run mode, SHA-256 inventory
├── project.json         # the whole ProjectSchema: every component's settings, the draft, the worktable
├── source.gdraw         # the GuildDraw drawing, for a whole-model project
├── source.dxf           # OR the DXF, for a single front opened from a DXF
├── program/             # the job GuildSend streams (see below)
│   └── *.nc
├── machine.yaml         # the active MachineProfile, as it was when the program was made
├── setup.json           # the setup sheet: tools, feeds, operation order, setups, est. time
├── cut_report.json      # the cut simulation's verdict and the cut time
├── components/<id>/     # each component's own program set
│   ├── program/*.nc
│   ├── machine.yaml
│   ├── setup.json
│   └── cut_report.json
├── features/<id>.stl    # each embossed or debossed mesh's source bytes (format 2)
├── model.stl            # (optional) the cut piece, for inspection
└── preview.png          # (optional) a thumbnail
```

Only `manifest.json` and `project.json` are always present. Everything else
is written when it exists, so a project can be saved at any stage: right
after the drawing is opened (the project and its source), or after a Generate
(the programs, the machine, the setup sheet, the report).

`<id>` is a component's id written as one path segment (`component_key`); the
bed's program has the id `worktable`.

**The top-level `program/` is the job GuildSend streams:** the bed program
(`worktable.nc`) when the project has one, else the active component's set.
Every component's own set is kept under `components/<id>/` as well, so a
project keeps the temples' programs beside the front's.

**The programs live in the project by default.** A Generate stores the program
in the project, written on the next save; it does not write a loose `.nc`.
**File ▸ Export G-code** writes one when you want it.

### Program names

| Part | One side | Two-sided, two files | Two-sided, one file |
|---|---|---|---|
| Frame front | `posterior_cut.nc` | `anterior_cut.nc`, then `posterior_cut.nc` | `two_sided_cut.nc` |
| Temple | `temple_cut.nc` | `temple_anterior_cut.nc`, then `temple_cut.nc` | `temple_two_sided_cut.nc` |
| Base-curve block | `base_curve_block.nc` | | |
| The bed (all parts placed) | `worktable.nc` | | |

A two-sided job cuts the anterior first: its program runs in the G55 work
offset, the part is flipped, and the posterior program runs in G54 (M24). A
front read from a DXF with no SCULPT zones is cut as its profile alone, in
`front_profile.nc`.

## `manifest.json`

```jsonc
{
  "format": "gmodel",
  "format_version": 2,
  "app": "GuildModel",
  "app_version": "2.3.2",
  "created":  "2026-12-06T18:00:00+00:00",
  "modified": "2026-12-06T18:05:00+00:00",
  "run_mode": "two_file",          // "two_file" | "single_file" | "rotary_indexed"
  "contents": {                     // every member except manifest.json itself
    "project.json":             { "sha256": "…", "bytes": 1234 },
    "source.gdraw":             { "sha256": "…", "bytes": 56789 },
    "program/posterior_cut.nc": { "sha256": "…", "bytes": 9012 }
    // …
  }
}
```

`run_mode` says how a two-sided job is run: `two_file`, the anterior program
and then the posterior one, with the flip between them; `single_file`, one
program that pauses with `M0` at the flip; `rotary_indexed`, one program that
turns the part on the fourth axis (M26). A one-sided job is written as
`two_file`.

`load_gmodel` checks every `contents` entry's SHA-256 by default
(`verify=False` to skip). Any failure, a missing member, a checksum that does
not match, a project that does not read, is raised as `GModelError`.

## What GuildSend reads

GuildSend reads a frozen subset and does not need to parse `project.json`,
the drawing or the STL:

| File | What it is for |
|---|---|
| `program/*.nc` | the G-code to stream |
| `machine.yaml` | the envelope, feed and spindle limits, arc support: checked before streaming |
| `setup.json` | the operator's setup sheet: tools, feeds, operation order, setups, est. cycle time, the stock and the zone, the flip line of a two-sided job |
| `manifest.json` | the run mode, the version, the inventory |

`extract_handoff(path, dest)` writes exactly that subset to a folder, and
writes nothing that would land outside it. `cut_report.json`, the sources,
`components/`, `features/`, `model.stl` and `preview.png` are GuildModel's own
and never needed to run the job.

## Stability

`format_version` goes up on any change that breaks the layout or what
GuildSend reads. A reader tolerates members it does not know and checks
`format_version` before trusting the layout. A key `project.json` does not
know is dropped as the file is read, except in the worktable, whose unknown
keys ride through (GuildSend's `machine_origin_mm`, since 2.3.2).
