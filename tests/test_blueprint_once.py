"""The blueprint draws the solid once per view (2026-12-06, the report's C15).

`_fit_stack` tries the standard scales from the largest down and draws the
dimensioned views at each one until they fit; orientation "auto" composes
sheet 1 both ways, and sheet 2 draws the plan and the side again: 86 % of
a blueprint. The hidden-line work in it (`_draw_solid`: every edge tested
against the scene's depth) gives the same strokes at every scale, because
the strokes are in view millimeters and only the dimensions and the center
marks are sized for the paper. So one store per blueprint (`drawn`) keeps
each view's strokes, and the plan's silhouette its dimensions read, the
first time they are asked for.

What holds it: the sheets composed with the store are the sheets composed
without it, for two projects (a synthetic slab, married, and the gabriel
front as built) on two papers, every stroke and fill within a nanometer and
every word the same; and with the store the work is done once per view.
"""
from __future__ import annotations

import os
import zipfile
from pathlib import Path

import numpy as np
import pytest
from shapely.geometry import Polygon
from shapely.ops import unary_union

from guildmodel.core.project.schema import (BlueprintSettings, CastleParams, ComponentKind,
                                            DraftParams, FormingMetadata, TempleParams)

FIXTURES = Path(__file__).parent / "fixtures"
PAPERS = ("letter", "a3")
ISSUED = dict(job_name="once", material="acetate", issue_date="2026-12-06")


def _slab():
    """A flat slab front with a lug at each end, temples as bars, base 4,
    married: the solid comes from the drawing, extruded 6 mm."""
    import trimesh

    from guildmodel.core.draft import FrontInput, TempleInput, build_assembly
    body = Polygon([(-62, -22), (62, -22), (62, 22), (-62, 22)])
    lugs = [Polygon([(sx * 61, -5.0), (sx * 70.0, -5.0), (sx * 70.0, 5.5), (sx * 61, 5.5)])
            for sx in (1, -1)]
    outline = unary_union([body, *lugs])
    lens_od = Polygon([(20, -15), (56, -15), (56, 15), (20, 15)])
    lens_os = Polygon([(-56, -15), (-20, -15), (-20, 15), (-56, 15)])
    pockets = [Polygon([(63, -3), (66, -3), (66, 3), (63, 3)]),
               Polygon([(-66, -3), (-63, -3), (-63, 3), (-66, 3)])]
    forming = FormingMetadata(pantoscopic_tilt_deg=0.0).with_base_curve(4.0, 169.0)
    fi = FrontInput(outline=outline, lens_od=lens_od, lens_os=lens_os, hinge_polys=pockets,
                    component_kinds=["Hinges", "Hinges"], castle=CastleParams(),
                    forming=forming, job_name="synthetic")
    fi.mesh = trimesh.creation.extrude_polygon(outline.difference(unary_union([lens_od, lens_os])),
                                               6.0)
    temples = [TempleInput(kind=kind, outline=Polygon([(-80, -4), (60, -4), (60, 4), (-80, 4)]),
                           hinge_polys=[Polygon([(-76, -2), (-68, -2), (-68, 2), (-76, 2)])],
                           params=TempleParams())
               for kind in (ComponentKind.TEMPLE_RIGHT, ComponentKind.TEMPLE_LEFT)]
    return build_assembly(fi, temples, DraftParams(marriage=True, marriage_limit_mm=3.0))


def _gabriel(tmp_path):
    """The gabriel front built by the mesh kernel, its temples, base 4 at
    8 degrees of pantoscopic tilt and 2 degrees of splay."""
    pytest.importorskip("PySide6.QtWidgets")
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    if not (FIXTURES / "gabriel").is_dir():
        pytest.skip("no gabriel fixture")
    from guildmodel.core.draft import FrontInput, TempleInput, build_assembly
    from guildmodel.gui.component_workspace import build_workspaces_from_gdraw
    from guildmodel.gui.mesh_build import build_component_mesh
    path = tmp_path / "gabriel.gdraw"
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        for f in sorted((FIXTURES / "gabriel").iterdir()):
            zf.write(f, f.name)
    wss, _ = build_workspaces_from_gdraw(path)
    front = wss[0]
    spec = {"mode": "castle", "kind": "frame_front", "label": "Frame Front",
            "partition": front.partition, "castle": front.castle_params,
            "hinge": list(front.hinge_polys), "stage": "pockets"}
    mesh, _edges, _core = build_component_mesh(spec, resolution=0.3, kernel="mesh")
    forming = front.forming.with_base_curve(4.0, 163.97, radius_mm=144.0, pantoscopic_tilt_deg=8.0)
    fi = FrontInput(outline=front.outline_poly, lens_od=front.lens_od, lens_os=front.lens_os,
                    hinge_polys=front.hinge_polys, component_kinds=front.component_kinds,
                    partition=front.partition, castle=front.castle_params, forming=forming,
                    boxing=front.boxing, guides=front.guides, mesh=mesh)
    temples = [TempleInput(kind=ws.kind, outline=ws.outline_poly, hinge_polys=ws.hinge_polys,
                           params=ws.temple_params)
               for ws in wss if ws.kind in (ComponentKind.TEMPLE_RIGHT, ComponentKind.TEMPLE_LEFT)]
    return build_assembly(fi, temples, DraftParams(splay_deg=2.0))


@pytest.fixture(scope="module", params=["slab", "gabriel"])
def project(request, tmp_path_factory):
    from guildmodel.core.draft import measure
    asm = _slab() if request.param == "slab" else _gabriel(tmp_path_factory.mktemp("gabriel"))
    assert asm.has_solid
    return request.param, asm, measure(asm)


def _without_the_store(monkeypatch):
    """Every view draws its solid and its silhouette afresh, as before."""
    from guildmodel.core.draft import sheet
    draw, silhouette = sheet._draw_solid, sheet._silhouette
    monkeypatch.setattr(sheet, "_draw_solid",
                        lambda *a, drawn=None, **k: draw(*a, **k))
    monkeypatch.setattr(sheet, "_silhouette",
                        lambda asm, proj, axis, which, drawn=None: silhouette(asm, proj, axis, which))


def _said(sheets):
    """Every word on the sheets, where it stands and how it is set, and
    the figures: the drawing, apart from its geometry."""
    def texts(ts):
        return [(t.text, t.size, t.align, t.valign, t.angle, t.style) for t in ts]

    def lines(items):
        return [(type(s).__name__, getattr(s, "style", None), getattr(s, "closed", None), len(s.pts))
                for s in items]

    return [(s.width, s.height, s.number, s.count, s.title, s.clipped, s.preform_cut, s.scale,
             texts(s.texts), lines(s.strokes), lines(s.fills),
             [(p.view.key, p.view.title, p.view.scale_note, p.scale, texts(p.view.texts),
               lines(p.view.strokes), lines(p.view.fills)) for p in s.placed])
            for s in sheets]


def _where(sheets) -> np.ndarray:
    """Every number that places something on the sheets, in one row."""
    out = []
    for s in sheets:
        for t in s.texts:
            out += [t.x, t.y]
        for item in [*s.strokes, *s.fills]:
            out += [c for p in item.pts for c in p]
        for p in s.placed:
            out += [p.x, p.y, *p.bbox]
            for t in p.view.texts:
                out += [t.x, t.y]
            for item in [*p.view.strokes, *p.view.fills]:
                out += [c for q in item.pts for c in q]
    return np.asarray(out, dtype=float)


@pytest.mark.parametrize("paper", PAPERS)
def test_the_sheets_are_the_sheets_drawn_without_the_store(project, paper, monkeypatch):
    from guildmodel.core.draft import compose_sheets
    _name, asm, m = project
    settings = BlueprintSettings(paper=paper, orientation="auto")
    kept = compose_sheets(asm, m, settings, **ISSUED)
    with monkeypatch.context() as patch:
        _without_the_store(patch)
        fresh = compose_sheets(asm, m, settings, **ISSUED)
    assert len(kept) == len(fresh) == 2                   # the template is on by default
    assert _said(kept) == _said(fresh)
    a, b = _where(kept), _where(fresh)
    assert a.shape == b.shape
    assert np.allclose(a, b, rtol=0.0, atol=1e-9)


def test_each_view_is_worked_out_once(project, monkeypatch):
    """With the store, the hidden-line work runs once for each view and
    the plan's silhouette once; without it, once for each scale tried."""
    from guildmodel.core.draft import compose_sheets, sheet
    _name, asm, m = project
    settings = BlueprintSettings(paper="letter", orientation="auto")
    worked, outlined = [], []
    solid, silhouette = sheet._solid_strokes, sheet.front_silhouette

    def counted(asm_, key, proj3, pockets_dashed, temples):
        worked.append((key, pockets_dashed, temples))
        return solid(asm_, key, proj3, pockets_dashed, temples)

    def counted_silhouette(*a, **k):
        if "form" not in k:                 # the pre-forming ghost's flat outline is another
            outlined.append(a[2] if len(a) > 2 else k.get("axis"))
        return silhouette(*a, **k)

    monkeypatch.setattr(sheet, "_solid_strokes", counted)
    monkeypatch.setattr(sheet, "front_silhouette", counted_silhouette)
    compose_sheets(asm, m, settings, **ISSUED)
    assert worked and len(worked) == len(set(worked))
    assert len(outlined) == len(set(outlined)) <= 1
    once = len(worked)
    worked.clear()
    outlined.clear()
    with monkeypatch.context() as patch:
        _without_the_store(patch)
        compose_sheets(asm, m, settings, **ISSUED)
    assert len(worked) > once                       # more than one scale was tried


def test_a_new_blueprint_starts_with_an_empty_store(monkeypatch):
    """The store lives for one `compose_sheets`: a second blueprint of a
    changed assembly is drawn from the changed one."""
    from guildmodel.core.draft import compose_sheets, measure
    first = _slab()
    sheets = compose_sheets(first, measure(first), BlueprintSettings(paper="a3"), **ISSUED)
    second = _slab()
    second.front_edges = list(second.front_edges)[: max(1, len(second.front_edges) // 2)]
    again = compose_sheets(second, measure(second), BlueprintSettings(paper="a3"), **ISSUED)
    with monkeypatch.context() as patch:
        _without_the_store(patch)
        fresh = compose_sheets(second, measure(second), BlueprintSettings(paper="a3"), **ISSUED)
    assert _said(again) == _said(fresh)
    assert _said(again) != _said(sheets)


def test_a_view_given_the_strokes_owns_them():
    """Each view takes copies of what the store keeps: a view that moves its
    strokes leaves the store as it was."""
    from guildmodel.core.draft import sheet
    asm = _slab()
    drawn: dict = {}
    proj3 = sheet._plan_proj3("third")
    one, two = sheet.View("plan", ""), sheet.View("plan", "")
    assert sheet._draw_solid(one, asm, "plan:third", proj3, drawn=drawn)
    before = [list(s.pts) for s in one.strokes]
    one.strokes[0].pts[0] = (1e6, 1e6)
    one.strokes[0].pts.append((2e6, 2e6))
    assert sheet._draw_solid(two, asm, "plan:third", proj3, drawn=drawn)
    assert [list(s.pts) for s in two.strokes] == before
    assert all(a is not b for a, b in zip(one.strokes, two.strokes))
