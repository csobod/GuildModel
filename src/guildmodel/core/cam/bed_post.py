"""The bed program posted from the placed parts' ops (BUILDPLAN M20), apart
from the window.

`MainWindow._finish_bed_generate` did all of this on the window's thread:
370 ms for a 295 KB program (C10 of the 2026-12-05 efficiency hunt), the
window dead meanwhile. `post_bed` is the same work with no widget in it, so
the window runs it on a worker and reads the result back: the nest, the
program, the checks and the cut time, and the lines for the log in order.
"""
from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class BedPost:
    """What `post_bed` made. `bed.ops` empty: the placed parts gave nothing
    to cut, and nothing was posted."""
    nest: object
    bed: object
    text: str = ""
    tool_settings: dict = field(default_factory=dict)
    violations: list = field(default_factory=list)
    machine_warnings: list = field(default_factory=list)
    zprofile: list = field(default_factory=list)
    report: object = None
    rows: list = field(default_factory=list)
    bed_offset: tuple = (0.0, 0.0, 0.0)
    #: The log's lines, in the order they were made.
    log: list = field(default_factory=list)


def post_bed(parts, wt_nest, worktable, *, cam, clamp, machine, tools_cfg,
             material_name: str, safe_z_mm: float, progress=None) -> BedPost:
    """Nest `parts` (`layout.BedPart`) by the saved placements `wt_nest` on
    `worktable`, then schedule, post, lint, check against the keep-outs op
    by op and cut-time one program. `cam` and `clamp` are the clamp the
    parts were generated under (`clamp_cam_to_machine`). `progress(label,
    fraction)` is called between stages and may raise to stop. Raises
    `PostError` with the post's own sentence."""
    from guildmodel.core.cam.castle_ops import build_tool_settings, op_summaries, write_castle_program
    from guildmodel.core.cam.cuttime import MachineDynamics, estimate_program, format_report
    from guildmodel.core.cam.layout import build_nest_program, worktable_clearance_violations
    from guildmodel.core.cam.placement import nest_from_placements
    from guildmodel.core.cam.zprofile import annotate, measure_program, warnings as z_warnings
    from guildmodel.core.post import make_post
    from guildmodel.core.post.machine import lint_program

    say = progress or (lambda label, frac: None)
    log: list[str] = []
    say("Placing the parts", 0.05)
    nest = nest_from_placements(parts, wt_nest, worktable)
    bed = build_nest_program(nest)
    out = BedPost(nest=nest, bed=bed, log=log)
    if not bed.ops:
        return out
    log.append(f"[gcode] Worktable: {len(bed.placements)} part(s), {len(bed.ops)} ops, "
               f"{bed.n_tool_changes} tool change(s) (grouped by tool).")

    tool_settings, ts_warns = build_tool_settings(
        bed.ops, tools_cfg, default_feed=clamp.feed_rate_mmpm,
        default_plunge=clamp.plunge_rate_mmpm, default_spindle=clamp.spindle_rpm,
        machine=machine, tool_feeds=cam.tool_feeds)
    log.extend(f"[gcode] tool: {w}" for w in ts_warns)

    # The exact check, op by op, now that the ops exist (M20 §5.2.2):
    # warnings in the setup sheet and the Inspector.
    say("Checking the keep-outs", 0.2)
    violations = worktable_clearance_violations(
        bed.ops, worktable, skip_op_names=bed.drill_op_names)
    log.extend(f"[gcode] WARNING: {v}" for v in violations)

    first_ts = tool_settings[bed.ops[0].tool_name]
    bed_offset = worktable.bed_work_offset()
    log.append(f"[gcode] Bed zero: {worktable.zero_label()} · "
               f"offset ({bed_offset[0]:+.2f}, {bed_offset[1]:+.2f}) mm")
    say("Posting the program", 0.35)
    post = make_post(machine,
                     job_name="worktable", material=material_name,
                     tool_diameter_mm=first_ts.diameter_mm, spindle_rpm=first_ts.spindle_rpm,
                     feed_rate_mmpm=first_ts.feed_rate_mmpm,
                     plunge_rate_mmpm=first_ts.plunge_rate_mmpm,
                     safe_z_mm=safe_z_mm, work_offset=bed_offset,
                     spindle_spinup_s=machine.spindle_spinup_s)
    write_castle_program(
        bed.ops, post, side="Worktable", arc_tol_mm=clamp.arc_tol_mm,
        contour_stepdown_mm=cam.contour_stepdown_mm,
        contour_ramp_angle_deg=cam.contour_ramp_angle_deg,
        contour_lead_in=cam.contour_lead_in,
        tool_settings=tool_settings, tool_change_mode=machine.tool_change_mode,
        contour_op_names=bed.contour_op_names, drill_op_names=bed.drill_op_names)
    text = post.to_string()

    # M-Z1 Z-profile guard. INCIDENT-2026-07-29 was a BED program: relief
    # built at preview resolution, Z reversing about 50 times per 100 mm
    # under full acceleration, E-stopped on real hardware. This is the path
    # that would have caught it.
    say("Checking the program", 0.7)
    zprof = measure_program(text)
    log.extend(f"[gcode] ⚠ Z profile: {w}" for w in z_warnings(zprof))
    text = annotate(text, zprof)
    machine_warnings = lint_program(text, machine)
    log.extend(f"[gcode] ⚠ machine: {w}" for w in machine_warnings)
    say("Timing the cut", 0.85)
    report = estimate_program(text, MachineDynamics.from_profile(machine),
                              tool_change_seconds=machine.tool_change_seconds)
    log.append("[gcode] Estimated cut time —\n" + format_report(report))
    rows = op_summaries(bed.ops, feed_rate_mmpm=first_ts.feed_rate_mmpm,
                        tool_settings=tool_settings)
    out.text = text
    out.tool_settings = tool_settings
    out.violations = list(violations)
    out.machine_warnings = list(machine_warnings)
    out.zprofile = list(zprof.values())
    out.report = report
    out.rows = rows
    out.bed_offset = bed_offset
    return out
