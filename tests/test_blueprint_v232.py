"""The blueprint's layout and lettering (2.3.2): the views centered on the
page and 1:1 on legal with the notes off; the titles' names, size and
alignment; the frame before forming, dotted on sheet 2; the lettering's own
colors; the transparent paper; the pantoscopic angle's name.

The synthetic frame of `test_draft_v230` stands in for a drawing, with a
base-4 front so that forming has something to take back.
"""
from __future__ import annotations

import math

import numpy as np
import pytest

from guildmodel.core.project.schema import (BLUEPRINT_COLOR_PRESETS, BlueprintSettings,
                                            DraftParams, FormingMetadata,
                                            lettering_colors)

NO_COLUMN = {"view_hinge": False, "view_notes": False}


@pytest.fixture(scope="module")
def formed():
    from guildmodel.core.draft import build_assembly, measure
    from tests.test_draft_v230 import _inputs
    forming = FormingMetadata(pantoscopic_tilt_deg=8.0).with_base_curve(4.0, 163.97, radius_mm=144.0)
    fi, temples = _inputs(forming=forming)
    asm = build_assembly(fi, temples, DraftParams(splay_deg=2.0))
    return asm, measure(asm)


def _compose(formed, **kw):
    from guildmodel.core.draft import compose_sheets
    asm, m = formed
    return compose_sheets(asm, m, BlueprintSettings(**kw), job_name="synthetic",
                          issue_date="2026-11-09")


def _placed(sheet, key):
    return next(p for p in sheet.placed if p.view.key == key)


def _title(sheet, text):
    return next(t for t in sheet.texts if t.text == text)


TITLES = ("TOP", "FRONT", "SIDE (left temple)")


def test_the_views_are_named_top_front_and_side(formed):
    from guildmodel.core.draft.sheet import SMALL_TEXT, VIEW_TITLE_TEXT
    s1, s2 = _compose(formed)
    words = [t.text for t in s1.texts]
    for title in TITLES:
        assert title in words
    assert not any("PLAN" in t or "VIEW" in t for t in words)
    assert VIEW_TITLE_TEXT > SMALL_TEXT
    assert {_title(s1, t).size for t in TITLES} == {VIEW_TITLE_TEXT}
    # sheet 2 names them the same way, a caption on the line below
    assert _title(s2, "TOP").size == VIEW_TITLE_TEXT
    assert any(t.text.startswith("1:1 · tips") for t in s2.texts)


def test_legal_with_the_notes_off_is_one_to_one_centered_and_even(formed):
    from guildmodel.core.draft.sheet import _drawing_box
    s1 = _compose(formed, paper="legal", **NO_COLUMN)[0]
    assert s1.scale == 1.0 and not s1.clipped
    assert {p.view.key for p in s1.placed} == {"plan", "front", "side"}
    # what the top and the front draw is centered on the page, the frame's
    # center line with it (a symmetric frame's own center is the line)
    cx = 0.5 * s1.width
    plan_d, front_d = _drawing_box(_placed(s1, "plan").view), _drawing_box(_placed(s1, "front").view)
    middle = 0.5 * (min(plan_d[0], front_d[0]) + max(plan_d[2], front_d[2]))
    assert _placed(s1, "plan").to_page(middle, 0.0)[0] == pytest.approx(cx)
    for key in ("plan", "front"):
        assert _placed(s1, key).to_page(0.0, 0.0)[0] == pytest.approx(cx, abs=0.5)
    # the side view centered by what it draws
    side = _placed(s1, "side")
    d = _drawing_box(side.view)
    assert side.to_page(0.5 * (d[0] + d[2]), 0.0)[0] == pytest.approx(cx)
    # the titles share a left edge, each at or above its view's top
    lefts = {round(_title(s1, t).x, 6) for t in TITLES}
    assert len(lefts) == 1 and min(lefts) >= 10.0
    for key, title in zip(("plan", "front", "side"), TITLES):
        assert _title(s1, title).y <= _placed(s1, key).y + 1e-6
    # the room left over is shared evenly: the top slot and both gaps
    plan, front = _placed(s1, "plan"), _placed(s1, "front")
    side_top = min(side.y, _title(s1, TITLES[2]).y)
    gap1, gap2 = front.y - (plan.y + plan.height), side_top - (front.y + front.height)
    assert gap1 == pytest.approx(gap2, abs=1e-6) and gap1 > 0.0


def test_the_notes_keep_their_column_beside_centered_views(formed):
    s1 = _compose(formed, paper="a3")[0]
    assert s1.scale == 1.0
    keys = {p.view.key for p in s1.placed}
    assert keys >= {"plan", "front", "side", "hinge", "notes", "tables"}
    views_right = max(_placed(s1, k).x + _placed(s1, k).width for k in ("plan", "front", "side"))
    notes = _placed(s1, "notes")
    assert views_right <= notes.x
    # a wide page: the column stops at its most and the views share the rest
    assert notes.x + notes.width <= s1.width - 10.0 + 1e-6
    assert notes.x >= s1.width - 10.0 - 2.0 - 100.0 - 1e-6


def test_first_angle_stacks_the_side_first_and_its_titles_still_align(formed):
    s1 = _compose(formed, paper="legal", projection="first", **NO_COLUMN)[0]
    assert [p.view.key for p in sorted(s1.placed, key=lambda p: p.y)] == ["side", "front", "plan"]
    assert len({round(_title(s1, t).x, 6) for t in TITLES}) == 1


def test_a_long_title_block_entry_breaks_once():
    from guildmodel.core.draft.sheet import _cell_lines
    assert _cell_lines("Assembly drawing, post-thermoforming", 44.0, 2.6) == \
        ["Assembly drawing,", "post-thermoforming"]
    assert _cell_lines("Short", 44.0, 2.6) == ["Short"]
    assert _cell_lines("Averyveryveryverylongwordwithoutaspace", 10.0, 2.6) == \
        ["Averyveryveryverylongwordwithoutaspace"]


# ------------------------------------------------------------------ sheet 2

def _ghosts(sheet):
    return [st for st in sheet.strokes if st.style == "ghost"]


def test_the_frame_before_forming_is_dotted_under_sheet_2s_top_view(formed):
    asm, m = formed
    s2 = _compose(formed, paper="a3")[1]
    assert _ghosts(s2)
    # the temples open by what forming takes back: the target plus the turn
    assert asm.right.splay_cut_deg == pytest.approx(2.0 + asm.right.surface_turn_deg)
    caption = next(t.text for t in s2.texts if t.text.startswith("1:1 · tips"))
    assert f"{asm.right.splay_cut_deg:.1f}° per side" in caption
    assert "dotted: the frame before forming" in caption and "run off" not in caption
    assert s2.height > s2.width, "portrait when it holds the pieces"
    # on the sheet itself, painted under the views
    for p in s2.placed:
        assert all(st.style != "ghost" for st in p.view.strokes)


def test_the_flat_frames_temples_open_at_the_splay_forming_takes_back(formed):
    from guildmodel.core.draft.sheet import _preform_ghost
    asm, m = formed
    settings = BlueprintSettings()
    rings, splays = _preform_ghost(asm, settings)
    assert set(splays) == {"R", "L"}
    assert splays["R"] == pytest.approx(asm.right.splay_cut_deg)
    # the temples' bars are the last two rings; in the top view the long
    # edge leans from the page's vertical by that splay
    for ring in rings[-2:]:
        d = np.diff(np.vstack([ring, ring[:1]]), axis=0)
        long_edge = d[int(np.argmax(np.hypot(d[:, 0], d[:, 1])))]
        lean = math.degrees(math.atan2(abs(long_edge[0]), abs(long_edge[1])))
        assert lean == pytest.approx(asm.right.splay_cut_deg, abs=0.05)


def test_the_dotted_frame_is_cut_at_the_border_and_the_sheet_says_so(formed):
    s2 = _compose(formed, paper="letter")[1]
    ghosts = _ghosts(s2)
    assert ghosts
    for st in ghosts:
        for x, y in st.pts:
            assert 10.0 - 1e-6 <= x <= s2.width - 10.0 + 1e-6
            assert 10.0 - 1e-6 <= y <= s2.height - 10.0 + 1e-6
    caption = next(t.text for t in s2.texts if t.text.startswith("1:1 · tips"))
    assert "run off" in caption and s2.preform_cut
    assert not s2.clipped, "the formed pieces fit; only the dotted frame is cut"


def test_no_dotted_frame_for_a_flat_frame_or_when_it_is_off(formed):
    from guildmodel.core.draft import build_assembly, measure
    from tests.test_draft_v230 import _inputs
    assert not _ghosts(_compose(formed, paper="a3", template_preform=False)[1])
    fi, temples = _inputs(forming=FormingMetadata(pantoscopic_tilt_deg=8.0))
    flat = build_assembly(fi, temples, DraftParams())
    s2 = _compose((flat, measure(flat)), paper="a3")[1]
    assert not _ghosts(s2)
    assert not any("dotted" in t.text for t in s2.texts)


def test_the_dxf_carries_the_dotted_frame_on_its_own_layer(formed, tmp_path):
    import ezdxf
    from guildmodel.core.draft.dxf_out import write_dxf
    path = tmp_path / "b.dxf"
    write_dxf(path, _compose(formed, paper="a3"))
    doc = ezdxf.readfile(str(path))
    assert any(e.dxf.layer == "PREFORM" for e in doc.modelspace())
    assert doc.layers.get("PREFORM").dxf.linetype == "DOTTED"


# ------------------------------------------------------------------ colors

def test_the_lettering_has_its_own_colors():
    s = BlueprintSettings()
    assert (s.text_color, s.label_color, s.warning_color) == ("#000000", "#666666", "#a03020")
    assert s.paper_transparent is False and s.color_preset == "black"
    # a project from before: the lettering fills in as it used to draw
    old = BlueprintSettings.model_validate({"line_color": "#ffffff", "paper_color": "#163a7a"})
    assert (old.text_color, old.label_color, old.warning_color) == ("#ffffff", "#a1b0c9", "#ffb74d")
    assert old.color_preset == "blueprint"
    for key, (_label, line, paper) in BLUEPRINT_COLOR_PRESETS.items():
        text, label, warning = lettering_colors(line, paper)
        s = BlueprintSettings(line_color=line, paper_color=paper, text_color=text,
                              label_color=label, warning_color=warning)
        assert s.color_preset == key
    # one color for everything is allowed, and no preset claims it
    white = BlueprintSettings(line_color="#ffffff", paper_color="#163a7a", text_color="#ffffff",
                              label_color="#ffffff", warning_color="#ffffff")
    assert white.color_preset == "custom"
    assert BlueprintSettings(text_color="not a color").text_color == "#000000"
    # a model dumped and read back keeps them
    assert BlueprintSettings.model_validate(white.model_dump()) == white


def test_the_render_style_uses_the_lettering_colors():
    pytest.importorskip("PySide6.QtGui")
    from guildmodel.gui.draft_render import RenderStyle
    white = RenderStyle.from_settings(BlueprintSettings(
        line_color="#ffffff", paper_color="#163a7a", text_color="#ffffff", label_color="#ffffff",
        warning_color="#ffffff"))
    assert {white.text_color(k).name() for k in ("normal", "muted", "warning")} == {"#ffffff"}
    mixed = RenderStyle.from_settings(BlueprintSettings(
        text_color="#112233", label_color="#445566", warning_color="#778899"))
    assert (mixed.text_color("normal").name(), mixed.text_color("bold").name(),
            mixed.text_color("muted").name(), mixed.text_color("warning").name()) == \
        ("#112233", "#112233", "#445566", "#778899")
    # the older calling form falls back as it used to draw
    plain = RenderStyle(line_weight_mm=0.3)
    assert plain.text_color("muted").name() == "#666666"


def test_a_transparent_paper_paints_no_background(tmp_path):
    pytest.importorskip("PySide6.QtWidgets")
    from PySide6.QtGui import QColor
    from PySide6.QtWidgets import QApplication
    QApplication.instance() or QApplication([])
    from guildmodel.core.draft.sheet import Sheet
    from guildmodel.gui.draft_render import RenderStyle, export_svg, render_png
    sheet = Sheet(100.0, 60.0)
    sheet.rect(10, 10, 90, 50, "border")
    sheet.text(20, 20, "GuildModel", 6.0)
    base = BlueprintSettings(line_color="#ffffff", paper_color="#163a7a")
    opaque, clear = RenderStyle.from_settings(base), RenderStyle.from_settings(
        base.model_copy(update={"paper_transparent": True}))
    assert QColor(render_png(sheet, dpi=50, style=opaque).pixel(2, 2)).name() == "#163a7a"
    img = render_png(sheet, dpi=50, style=clear)
    assert img.pixelColor(2, 2).alpha() == 0, "no paper painted"
    y = int(round(10 * 50 / 25.4))
    assert img.pixelColor(int(round(50 * 50 / 25.4)), y).alpha() > 0, "the ink still is"
    a, b = tmp_path / "a.svg", tmp_path / "b.svg"
    export_svg(a, sheet, style=opaque)
    export_svg(b, sheet, style=clear)
    assert "#163a7a" in a.read_text(encoding="utf-8")
    assert "#163a7a" not in b.read_text(encoding="utf-8")


def test_the_dialog_carries_the_colors_the_transparency_and_the_dotted_frame(monkeypatch, tmp_path):
    pytest.importorskip("PySide6.QtWidgets")
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    monkeypatch.setenv("HOME", str(tmp_path))
    from PySide6.QtWidgets import QApplication
    QApplication.instance() or QApplication([])
    from guildmodel.gui.blueprint_dialog import BlueprintDialog
    s = BlueprintSettings(line_color="#ffffff", paper_color="#163a7a", text_color="#ffffff",
                          label_color="#ffffff", warning_color="#ffffff", paper_transparent=True,
                          template_preform=False)
    dlg = BlueprintDialog(s, None)
    ed = dlg.editor
    assert ed.color_preset.currentData() == "custom"
    assert ed.paper_transparent.isChecked() and not ed.paper_color.isEnabled()
    out = dlg.settings()
    assert (out.text_color, out.label_color, out.warning_color, out.paper_transparent,
            out.template_preform) == ("#ffffff", "#ffffff", "#ffffff", True, False)
    # the template's own switch waits on the template
    ed.sheet_template.setChecked(False)
    assert not ed.template_preform.isEnabled()
    ed.sheet_template.setChecked(True)
    assert ed.template_preform.isEnabled()
    ed.paper_transparent.setChecked(False)
    assert ed.paper_color.isEnabled()
    # a preset sets all five
    ed.color_preset.setCurrentIndex(ed.color_preset.findData("blueprint"))
    assert (ed.text_color.color, ed.label_color.color, ed.warning_color.color) == \
        lettering_colors("#ffffff", "#163a7a")
    # one lettering color changed by hand reads as Custom
    ed.label_color.set_color("#ffffff")
    ed._on_swatch()
    assert ed.color_preset.currentData() == "custom"
    assert dlg.settings().label_color == "#ffffff"


# ------------------------------------------------------------------ the term

def test_the_sheet_and_the_checks_say_pantoscopic_angle(formed):
    asm, m = formed
    s1 = _compose(formed, paper="a3")[0]
    words = " ".join(t.text for p in s1.placed for t in p.view.texts).lower()
    assert "pantoscopic angle" in words and "angle of side" not in words
    assert "pantoscopic angle, l against r" in {c.name.lower() for c in asm.checks}
    assert m.get("as_worn") is None, "the frame cannot know how it is worn"
    assert m.get("side_R").label == "Pantoscopic angle R"


def test_the_scale_ladder_offers_one_to_one_and_a_quarter():
    from guildmodel.core.project.schema import STANDARD_SCALES
    assert 0.8 in STANDARD_SCALES
    assert list(STANDARD_SCALES) == sorted(STANDARD_SCALES, reverse=True)
