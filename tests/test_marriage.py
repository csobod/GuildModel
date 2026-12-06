"""Marriage (2.3.2): the endpieces shown trimmed to the temples as hung.

The hand step after forming and assembly, in the draft view and on the
blueprint, never in a program. A synthetic front stands in for a drawing: a
body with an endpiece (a lug) at each end, 8 mm long and 10.5 mm tall, the
hinge pocket on it; the temples are bars 8 mm tall and 4 mm thick. Flat and
square, the lug stands 1.5 mm proud of the temple at the top and 1.0 mm at
the bottom, and its end is flush with the temple's outer face; formed, the
endpiece turns and its end stands proud at the anterior face.
"""
import numpy as np
import pytest
from shapely.geometry import Polygon
from shapely.ops import unary_union

from guildmodel.core.project.schema import (BlueprintSettings, CastleParams, ComponentKind,
                                            DraftParams, FormingMetadata, TempleParams)
from tests.test_draft_gui_v230 import gabriel_built  # noqa: F401  (the built front, a fixture)

LUG_TOP, LUG_BOTTOM, END = 5.5, -5.0, 70.0
TEMPLE_HALF_HEIGHT = 4.0


def _front(lug_top=LUG_TOP, lug_bottom=LUG_BOTTOM):
    body = Polygon([(-62, -22), (62, -22), (62, 22), (-62, 22)])
    lugs = [Polygon([(sx * 61, lug_bottom), (sx * END, lug_bottom),
                     (sx * END, lug_top), (sx * 61, lug_top)]) for sx in (1, -1)]
    outline = unary_union([body, *lugs])
    lens_od = Polygon([(20, -15), (56, -15), (56, 15), (20, 15)])
    lens_os = Polygon([(-56, -15), (-20, -15), (-20, 15), (-56, 15)])
    pockets = [Polygon([(63, -3), (66, -3), (66, 3), (63, 3)]),
               Polygon([(-66, -3), (-63, -3), (-63, 3), (-66, 3)])]
    return outline, lens_od, lens_os, pockets


def _inputs(forming=None, temple_half=TEMPLE_HALF_HEIGHT, with_temples=True, mesh=False, **front):
    from guildmodel.core.draft import FrontInput, TempleInput
    outline, lens_od, lens_os, pockets = _front(**front)
    fi = FrontInput(outline=outline, lens_od=lens_od, lens_os=lens_os, hinge_polys=pockets,
                    component_kinds=["Hinges", "Hinges"], castle=CastleParams(),
                    forming=forming or FormingMetadata(), job_name="synthetic")
    if mesh:
        import trimesh
        solid = outline.difference(unary_union([lens_od, lens_os]))
        fi.mesh = trimesh.creation.extrude_polygon(solid, 6.0)
    temples = []
    if with_temples:
        h = temple_half
        for kind in (ComponentKind.TEMPLE_RIGHT, ComponentKind.TEMPLE_LEFT):
            temples.append(TempleInput(
                kind=kind, outline=Polygon([(-80, -h), (60, -h), (60, h), (-80, h)]),
                hinge_polys=[Polygon([(-76, -2), (-68, -2), (-68, 2), (-76, 2)])],
                params=TempleParams()))
    return fi, temples


def _assembly(marriage=True, limit=3.0, splay=0.0, **kw):
    from guildmodel.core.draft import build_assembly
    fi, temples = _inputs(**kw)
    return build_assembly(fi, temples, DraftParams(marriage=marriage, marriage_limit_mm=limit,
                                                   splay_deg=splay))


def _lug(ring, x0=62.5, x1=69.5, side=1.0):
    """The ring's points over the right (or left) lug's length."""
    x = side * ring[:, 0]
    return ring[(x > x0) & (x < x1) & (np.abs(ring[:, 1]) < 12.0)]


BASE4 = dict(forming=FormingMetadata(pantoscopic_tilt_deg=0.0).with_base_curve(4.0, 169.0))


# ------------------------------------------------------------------ flat, by hand

def test_off_by_default_and_the_front_is_as_drawn():
    assert DraftParams().marriage is False and DraftParams().marriage_limit_mm == 3.0
    asm = _assembly(marriage=False)
    assert asm.marriage is None
    ring = asm.outline_rings[0]                     # the drawing's own corners
    assert float(_lug(ring, 61.5, 70.5)[:, 1].max()) == pytest.approx(LUG_TOP)
    assert float(_lug(ring, 61.5, 70.5)[:, 1].min()) == pytest.approx(LUG_BOTTOM)


def test_a_flat_square_frame_is_married_top_and_bottom_and_its_end_is_already_flush():
    asm = _assembly()
    m = asm.marriage
    assert m is not None and [s.label for s in m.sides] == ["R", "L"]
    for side in m.sides:
        assert side.step["top"] == pytest.approx(LUG_TOP - TEMPLE_HALF_HEIGHT, abs=0.02)
        assert side.step["bottom"] == pytest.approx(-TEMPLE_HALF_HEIGHT - LUG_BOTTOM, abs=0.02)
        assert side.step["outer"] == pytest.approx(0.0, abs=0.02)
        assert side.married("top") and side.married("bottom") and not side.married("outer")
        assert side.taken["top"] == pytest.approx(1.5, abs=0.05)
        assert side.taken["bottom"] == pytest.approx(1.0, abs=0.05)
        assert side.taken["outer"] == 0.0
    assert m.lines()[0] == "R: outer flush, top 1.5, bottom 1.0 mm"
    # the lug's edges lie on the temple's lines, at both faces and both ends
    for rings in (asm.outline_rings, asm.posterior_rings):
        for side in (1.0, -1.0):
            lug = _lug(rings[0], side=side)
            assert float(lug[:, 1].max()) == pytest.approx(TEMPLE_HALF_HEIGHT, abs=0.01)
            assert float(lug[:, 1].min()) == pytest.approx(-TEMPLE_HALF_HEIGHT, abs=0.01)
    # nothing else moved: the width, the body's corners, the lenses
    ring = asm.outline_rings[0]
    assert float(ring[:, 0].max() - ring[:, 0].min()) == pytest.approx(2 * END)
    assert float(ring[:, 1].max()) == pytest.approx(22.0) and float(ring[:, 1].min()) == pytest.approx(-22.0)
    plain = _assembly(marriage=False)
    for a, b in zip(asm.lens_rings, plain.lens_rings):
        assert np.allclose(a, b)
    # the temples hang where they hung: marriage reads them, it does not move them
    for s, p in zip(asm.ordered_sides(), plain.ordered_sides()):
        assert np.allclose(s.axis_point, p.axis_point)
        assert np.allclose(s.temple.outer_ring, p.temple.outer_ring)
    assert [c.text for c in asm.checks] == [c.text for c in plain.checks]


def test_a_step_over_the_limit_is_the_designs_and_is_left():
    asm = _assembly(limit=1.2)
    side = asm.marriage.sides[0]
    assert not side.married("top") and side.married("bottom")
    assert side.word("top") == "top left, 1.5 proud"
    lug = _lug(asm.outline_rings[0])
    assert float(lug[:, 1].max()) == pytest.approx(LUG_TOP)              # as drawn
    assert float(lug[:, 1].min()) == pytest.approx(-TEMPLE_HALF_HEIGHT, abs=0.01)
    # the limit is held to a file's worth by the schema
    assert DraftParams(marriage_limit_mm=0.0).marriage_limit_mm == 0.5
    assert DraftParams(marriage_limit_mm=50.0).marriage_limit_mm == 8.0


def test_where_the_temple_is_the_proud_one_nothing_of_the_front_is_taken():
    asm = _assembly(temple_half=6.0)
    side = asm.marriage.sides[0]
    assert side.step["top"] == pytest.approx(-0.5, abs=0.02)
    assert side.step["bottom"] == pytest.approx(-1.0, abs=0.02)
    assert not side.takes_anything
    assert side.text() == "R: outer flush, top, temple proud 0.5, bottom, temple proud 1.0 mm"
    lug = _lug(asm.outline_rings[0])
    assert float(lug[:, 1].max()) == pytest.approx(LUG_TOP)
    assert float(lug[:, 1].min()) == pytest.approx(LUG_BOTTOM)


def test_the_trim_fairs_back_where_the_outline_leaves_the_temples_line():
    """A lug whose top edge climbs toward the body: flush at the joint, then
    moved by less and less, and not at all where it stands the limit prouder
    than the joint's step."""
    from guildmodel.core.draft import FrontInput, TempleInput, build_assembly
    body = Polygon([(-62, -22), (62, -22), (62, 22), (-62, 22)])
    # the top climbs from 5.0 at the end to 11.0 at the body, 0.75 mm per mm
    lugs = [Polygon([(sx * 61, -4.0), (sx * 70, -4.0), (sx * 70, 5.0), (sx * 62, 11.0),
                     (sx * 61, 11.0)]) for sx in (1, -1)]
    outline = unary_union([body, *lugs])
    _o, lens_od, lens_os, pockets = _front()
    fi = FrontInput(outline=outline, lens_od=lens_od, lens_os=lens_os, hinge_polys=pockets,
                    component_kinds=["Hinges", "Hinges"], castle=CastleParams(),
                    forming=FormingMetadata(), job_name="climbing")
    temples = [TempleInput(kind=k, outline=Polygon([(-80, -4), (60, -4), (60, 4), (-80, 4)]),
                           hinge_polys=[Polygon([(-76, -2), (-68, -2), (-68, 2), (-76, 2)])],
                           params=TempleParams())
               for k in (ComponentKind.TEMPLE_RIGHT, ComponentKind.TEMPLE_LEFT)]
    asm = build_assembly(fi, temples, DraftParams(marriage=True))
    side = asm.marriage.sides[0]
    # over the butt's footprint (the last 4 mm) the top stands 1.0 to 4.0
    # proud; the step is the most of it
    assert side.step["top"] == pytest.approx(4.0, abs=0.1)
    assert not side.married("top")                      # over the 3 mm limit: left

    asm = build_assembly(fi, temples, DraftParams(marriage=True, marriage_limit_mm=4.5))
    side = asm.marriage.sides[0]
    assert side.married("top")
    ring = asm.outline_rings[0]
    top = ring[(ring[:, 0] > 62.2) & (ring[:, 0] < END - 1e-6) & (ring[:, 1] > 3.0)]
    drawn = 5.0 + 0.75 * (70.0 - top[:, 0])             # the edge as drawn, at each x
    took = drawn - top[:, 1]
    at_joint = top[:, 0] > 66.2
    assert np.allclose(top[at_joint, 1], 4.0, atol=0.02)          # flush across the butt
    assert took.min() >= -1e-6                                    # nothing is ever raised
    inboard = top[:, 0] < 65.5
    assert took[inboard].max() < 4.0                              # prouder columns move by less
    order = np.argsort(-top[:, 0])
    assert np.all(np.diff(top[order, 1]) >= -1e-6)                # and the edge still climbs


def test_without_a_temple_there_is_nothing_to_marry_to():
    asm = _assembly(with_temples=False)
    assert asm.marriage is None
    assert any("no temple is hung" in n for n in asm.notes)


def test_a_marriage_that_fails_leaves_the_frame_as_formed(monkeypatch):
    """Marriage is a way of drawing the frame: a fault in it is said in the
    notes, and the assembly stands as it was formed."""
    from guildmodel.core.draft import marriage
    plain = _assembly(marriage=False, mesh=True, **BASE4)

    def broken(self, *a, **k):
        raise RuntimeError("the trim fell over")

    monkeypatch.setattr(marriage.Marriage, "married_mesh", broken)
    asm = _assembly(mesh=True, **BASE4)
    assert asm.marriage is None and asm.married_vertices is None
    assert any("Marriage could not be drawn (the trim fell over)" in n for n in asm.notes)
    assert asm.has_solid
    assert np.allclose(asm.front_mesh.vertices, plain.front_mesh.vertices)
    for a, b in zip(asm.outline_rings, plain.outline_rings):
        assert np.allclose(a, b)                    # the drawing's own corners again


# ------------------------------------------------------------------ formed

def test_a_formed_endpieces_end_is_filed_to_the_temples_outer_face():
    plain = _assembly(marriage=False, **BASE4)
    asm = _assembly(**BASE4)
    side, result = asm.marriage.sides[0], asm.right
    assert result.surface_turn_deg > 10.0
    # the endpiece turned toward the wearer: its anterior corner stands out
    # past the temple's outer face by about its thickness times the turn
    assert 1.0 < side.step["outer"] < 3.0 and side.married("outer")
    assert side.taken["outer"] == pytest.approx(side.step["outer"], abs=0.1)
    # nothing of the married front lies outside the temple's outer plane
    # over the temple's height
    for ring in (asm.outline_rings[0], asm.posterior_rings[0]):
        Q = side.local(ring[ring[:, 0] > 55.0])
        top, bot = side._lines(Q[:, 0])
        over = (Q[:, 1] < top + 0.01) & (Q[:, 1] > bot - 0.01)
        assert float(Q[over, 2].min()) >= -side.half_t - 0.02
    # and the front is narrower by what both ends lost, at the anterior face
    def width(a):
        xs = a.outline_rings[0][:, 0]
        return float(xs.max() - xs.min())
    # (the plain ring is the drawing's own corners, formed: dense enough at
    # the lug's end, which is where the width is)
    assert width(plain) - width(asm) > 0.5
    # the measures read the married front
    from guildmodel.core.draft import measure
    assert measure(asm).get("front_width").value == pytest.approx(width(asm), abs=1e-6)


def test_form_gives_married_points_and_formed_gives_the_press():
    asm = _assembly(**BASE4)
    plain = _assembly(marriage=False, **BASE4)
    pts = np.array([[END, 0.0, 0.0], [END, 5.4, 0.0], [0.0, 0.0, 0.0]])
    assert np.allclose(asm.formed(pts), plain.form(pts))
    moved = np.linalg.norm(asm.form(pts) - asm.formed(pts), axis=1)
    assert moved[0] > 0.5 and moved[1] > 0.5 and moved[2] == 0.0


# ------------------------------------------------------------------ the solid

def test_the_built_front_is_trimmed_as_one_closed_mesh():
    plain = _assembly(marriage=False, mesh=True, **BASE4)
    asm = _assembly(mesh=True, **BASE4)
    assert asm.has_solid and asm.front_mesh is not None
    mesh = asm.front_mesh
    assert mesh.is_watertight                           # the index is the mesh's own
    assert len(mesh.faces) > len(plain.front_mesh.faces)        # refined where it moves
    assert len(asm.married_vertices) == len(mesh.vertices) and asm.married_vertices.any()
    side = asm.marriage.sides[0]
    V = np.asarray(mesh.vertices)
    Q = side.local(V[V[:, 0] > 55.0])
    top, bot = side._lines(Q[:, 0])
    across = (Q[:, 2] > -side.half_t - 0.5) & (Q[:, 2] < side.half_t)
    # over the butt's footprint nothing stands above the top line, below the
    # bottom line or outside the outer face
    assert float((Q[across, 1] - top[across]).max()) <= 0.02
    assert float((bot[across] - Q[across, 1]).max()) <= 0.02
    tall = (Q[:, 1] < top + 0.01) & (Q[:, 1] > bot - 0.01)
    assert float(Q[tall, 2].min()) >= -side.half_t - 0.02
    # what it took is what the joint's step said
    assert side.taken["top"] == pytest.approx(side.step["top"], abs=0.1)
    # the edges the views draw are the married front's
    assert asm.front_edges
    pts = np.vstack(asm.front_edges)
    Q = side.local(pts[pts[:, 0] > 55.0])
    top, bot = side._lines(Q[:, 0])
    across = (Q[:, 2] > -side.half_t - 0.5) & (Q[:, 2] < side.half_t)
    assert float((Q[across, 1] - top[across]).max()) <= 0.02
    # a silhouette never runs through a joint: its edges are the outline's own
    for run in asm.silhouette_edges(np.array([0.0, 0.0, -1.0])):
        mid = 0.5 * (np.asarray(run)[:-1] + np.asarray(run)[1:])
        Qm = side.local(mid)
        t, b = side._lines(Qm[:, 0])
        in_joint = ((Qm[:, 2] > -side.half_t - 1.0) & (Qm[:, 2] < side.half_t + 1.0)
                    & (Qm[:, 1] < t + 1.0) & (Qm[:, 1] > b - 1.0)
                    & (Qm[:, 0] > -8.0) & (Qm[:, 0] < 2.0))
        assert not in_joint.any()


def test_the_viewers_split_mesh_is_married_by_its_own_map():
    """The 3D view forms a mesh whose vertices are doubled along its creases;
    marriage takes it as it is and gives it back with the same faces' worth
    of corners, formed by the viewer's map."""
    from guildmodel.core.forming import FormingMesh
    from guildmodel.core.forming.thermoform import neutral_map
    fi, _t = _inputs(mesh=True, **BASE4)
    asm = _assembly(**BASE4)                            # as the window builds it: no mesh
    assert not asm.has_solid and asm.marriage is not None
    fmap = neutral_map(asm.fmap, asm.forming, asm.thickness_mm)
    fm = FormingMesh(fi.mesh)
    prep = fm.prepared(fmap)
    shown = fm.formed(fmap, display=True)
    married = asm.marriage.married_mesh(prep.V[prep.origin], prep.F2, form=fmap)
    assert len(married.vertices) > len(shown.vertices)
    # far from the joints it is the viewer's own mesh, vertex for vertex
    n = len(shown.vertices)
    far = np.abs(np.asarray(shown.vertices)[:, 0]) < 40.0
    assert np.allclose(np.asarray(married.vertices)[:n][far], np.asarray(shown.vertices)[far])
    side = asm.marriage.sides[0]
    V = np.asarray(married.vertices)
    Q = side.local(V[V[:, 0] > 55.0])
    top, _bot = side._lines(Q[:, 0])
    across = (Q[:, 2] > -side.half_t - 0.5) & (Q[:, 2] < side.half_t)
    assert float((Q[across, 1] - top[across]).max()) <= 0.02


# ------------------------------------------------------------------ the sheet

def test_the_blueprint_says_marriage_and_draws_the_married_front():
    from guildmodel.core.draft import compose_sheets, measure
    asm = _assembly(mesh=True, **BASE4)
    plain = _assembly(marriage=False, mesh=True, **BASE4)
    settings = BlueprintSettings(paper="a3")
    s1, _s2 = compose_sheets(asm, measure(asm), settings, job_name="synthetic",
                             issue_date="2026-12-04")
    p1, _p2 = compose_sheets(plain, measure(plain), settings, job_name="synthetic",
                             issue_date="2026-12-04")
    def said(sheet):
        """The sheet's lettering and its views' (the notes are a view's)."""
        return " ".join([t.text for t in sheet.texts]
                        + [t.text.strip() for p in sheet.placed for t in p.view.texts])

    words = said(s1)
    assert "Assembly drawing, after forming and marriage" in words
    assert "Marriage, by hand after assembly" in words
    assert "R: outer" in words and "L: outer" in words
    plain_words = said(p1)
    assert "marriage" not in plain_words.lower()
    assert "Assembly drawing, after forming" in plain_words
    # wording the maker typed is the maker's
    typed = BlueprintSettings(paper="a3", document_type="General arrangement")
    t1, _t2 = compose_sheets(asm, measure(asm), typed, job_name="synthetic",
                             issue_date="2026-12-04")
    assert "General arrangement" in said(t1) and "and marriage" not in said(t1)
    # the front width on the sheet is the married front's
    assert measure(asm).get("front_width").value < measure(plain).get("front_width").value - 0.5


# ------------------------------------------------------------------ the sweep of 2026-12-04

def _stroke(asm, direction) -> float:
    return sum(float(np.linalg.norm(np.diff(np.asarray(r), axis=0), axis=1).sum())
               for r in asm.silhouette_edges(np.asarray(direction, dtype=float)))


VIEWS = ([0.0, 0.0, -1.0], [0.0, 1.0, 0.0], [1.0, 0.0, 0.0])


def test_a_joint_that_marries_no_plane_keeps_every_silhouette_stroke():
    """Marriage on and nothing to take (the temple the proud one): the mesh
    is the formed mesh, and its views are drawn as they are with Marriage
    off. The joints whole, with 4 mm about them, were kept out of the
    silhouettes, and on a rounded endpiece the silhouette is the only
    stroke there is."""
    plain = _assembly(marriage=False, mesh=True, temple_half=6.0)
    asm = _assembly(mesh=True, temple_half=6.0)
    assert asm.marriage is not None and not asm.marriage.takes_anything
    assert asm.has_solid
    assert np.allclose(asm.front_mesh.vertices, plain.front_mesh.vertices)
    assert asm.married_vertices is None or not np.asarray(asm.married_vertices).any()
    for d in VIEWS:
        assert _stroke(plain, d) > 100.0
        assert _stroke(asm, d) == pytest.approx(_stroke(plain, d), abs=1e-6)


def test_only_what_the_trim_moves_is_kept_out_of_the_silhouettes():
    """A married joint: the vertices the trim moves, and the ring of
    vertices about them, are kept out; the rest of the joint draws. And a
    vertex the trim does not move is the formed mesh's own, to the bit:
    carried through the temple's frame and back it differed in its last
    place, which tips a flat face's facets to and from a viewer who sees
    the face edge-on, and each such facet edge was drawn."""
    from guildmodel.core.forming import FormingMesh
    from guildmodel.core.forming.thermoform import neutral_map
    fi, _t = _inputs(mesh=True, **BASE4)
    asm = _assembly(mesh=True, **BASE4)
    m = asm.marriage
    assert m.takes_anything
    prep = FormingMesh(fi.mesh).prepared(neutral_map(asm.fmap, asm.forming, asm.thickness_mm))
    V, F = m.refined(prep.V, prep.F)
    formed = asm.formed(V)
    P = np.asarray(asm.front_mesh.vertices)
    moved = (P != formed).any(axis=1)
    assert moved.any() and m.moves(V).sum() <= moved.sum()
    ring = moved.copy()
    ring[F[moved[F].any(axis=1)].ravel()] = True
    tagged = np.asarray(asm.married_vertices, dtype=bool)
    assert np.array_equal(tagged, ring)
    # the whole zone, with its margin, was more: a joint's unmoved faces draw
    assert tagged.sum() < m.zone(V, 4.0).sum()
    assert np.array_equal(P[~moved], formed[~moved])


def _stroke_inboard(asm, direction, limit=58.0) -> float:
    total = 0.0
    for r in asm.silhouette_edges(np.asarray(direction, dtype=float)):
        r = np.asarray(r)
        mid = 0.5 * (r[1:] + r[:-1])
        seg = np.linalg.norm(np.diff(r, axis=0), axis=1)
        total += float(seg[np.abs(mid[:, 0]) < limit].sum())
    return total


@pytest.mark.parametrize("forming", [{}, BASE4], ids=["flat", "base 4"])
def test_a_married_frames_views_are_the_formed_frames_away_from_the_trim(forming):
    """Inboard of the lugs, inside what was read of the outline and outside
    what the trim moves, every view's silhouette is the one drawn with
    Marriage off."""
    plain = _assembly(marriage=False, mesh=True, **forming)
    asm = _assembly(mesh=True, **forming)
    assert asm.marriage.takes_anything
    for d in VIEWS:
        assert _stroke_inboard(asm, d) == pytest.approx(_stroke_inboard(plain, d), abs=1e-6)


def test_the_front_width_of_a_married_frame_is_the_solids():
    """With splay the temple's outer face leans out toward the back, so the
    filed end is widest at the posterior face: the anterior ring alone read
    0.6 mm short at 6 degrees."""
    from guildmodel.core.draft import measure
    asm = _assembly(mesh=True, splay=6.0, **BASE4)
    assert asm.marriage.takes_anything
    xs = np.asarray(asm.front_mesh.vertices)[:, 0]
    solid = float(xs.max() - xs.min())
    front = asm.outline_rings[0][:, 0]
    assert solid - float(front.max() - front.min()) > 0.2           # the fault's size
    assert measure(asm).get("front_width").value == pytest.approx(solid, abs=1e-6)
    # without the built solid: the married outline through the front's depth
    # (the end is widest within the thickness, so neither face's ring says it)
    bare = _assembly(splay=6.0, **BASE4)
    assert not bare.has_solid
    back = bare.posterior_rings[0][:, 0]
    assert solid - float(back.max() - back.min()) > 0.2
    assert measure(bare).get("front_width").value == pytest.approx(solid, abs=0.1)
    # an unmarried frame's is what it was
    plain = _assembly(marriage=False, mesh=True, splay=6.0, **BASE4)
    ring = plain.outline_rings[0][:, 0]
    assert measure(plain).get("front_width").value == pytest.approx(
        float(ring.max() - ring.min()), abs=1e-6)


@pytest.mark.parametrize("folded", [False, True])
def test_the_front_views_width_dimension_stands_where_the_width_was_read(monkeypatch, folded):
    """With the top view off, the front view carries the front's width. Its
    feet stood on the view's bounds, which are the drawn silhouette at the
    hidden-line pitch and whatever else the view holds (the folded temples
    on request), while its number is the solid's: 135.37 drawn against
    135.41 stated at 6 degrees of splay. They stand on the points the width
    was read across, as the plan view's do."""
    from guildmodel.core.draft import sheet
    from guildmodel.core.draft.measure import front_width_points, measure
    from guildmodel.core.project.schema import BlueprintSettings
    asm = _assembly(mesh=True, splay=6.0, **BASE4)
    m = measure(asm)
    width = m.get("front_width")
    calls = []
    real = sheet.linear_dim
    monkeypatch.setattr(sheet, "linear_dim", lambda v, p1, p2, off, label, **kw: (
        calls.append((p1, p2, label)), real(v, p1, p2, off, label, **kw)))
    sheet._front_view(asm, m, BlueprintSettings(view_top=False, view_folded=folded))
    feet = [(p1, p2) for p1, p2, label in calls if label == sheet.tagged(width)]
    assert len(feet) == 1
    (xa, _), (xb, _) = feet[0]
    pts = sheet._front_proj()(front_width_points(asm))
    assert xa == pytest.approx(pts[:, 0].min(), abs=1e-9)
    assert xb == pytest.approx(pts[:, 0].max(), abs=1e-9)
    assert xb - xa == pytest.approx(width.value, abs=1e-6)


def test_marriage_is_said_only_where_something_is_married():
    """Marriage ticked and no plane a file's worth proud: the title block,
    the notes and the badge do not say the frame is married; the note says
    what was read. A frame married on some planes names those."""
    from guildmodel.core.draft import compose_sheets, measure
    settings = BlueprintSettings(paper="a3")

    def said(asm):
        s1, _s2 = compose_sheets(asm, measure(asm), settings, job_name="synthetic",
                                 issue_date="2026-12-04")
        return " ".join([t.text for t in s1.texts]
                        + [t.text.strip() for p in s1.placed for t in p.view.texts])

    none = _assembly(mesh=True, temple_half=6.0)
    assert not none.marriage.takes_anything and none.marriage.planes() == []
    words = " ".join(said(none).split())
    assert "after forming and marriage" not in words
    assert "filed flush" not in words
    assert "Marriage: nothing to file" in words and "temple proud 0.5" in words

    flat = _assembly(mesh=True)                     # top and bottom; the end is flush
    assert flat.marriage.planes() == ["top", "bottom"]
    words = " ".join(said(flat).split())
    assert "after forming and marriage" in words
    assert "flush with the temples' tops and bottoms and faired" in words
    assert "outer faces" not in words

    formed = _assembly(mesh=True, **BASE4)
    assert formed.marriage.planes() == ["outer", "top", "bottom"]
    assert ("flush with the temples' outer faces, tops and bottoms and faired"
            in " ".join(said(formed).split()))

    from guildmodel.gui.app import MainWindow
    assert "married" not in MainWindow._draft_badge(none, none.forming)
    assert "married" in MainWindow._draft_badge(flat, flat.forming)


# ------------------------------------------------------------------ the panel and the window

def test_the_panel_carries_marriage_and_its_limit(monkeypatch):
    pytest.importorskip("PySide6.QtWidgets")
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication
    QApplication.instance() or QApplication([])
    from guildmodel.gui.widgets.draft_panel import DraftPanel
    panel = DraftPanel()
    fired = []
    panel.changed.connect(lambda: fired.append(1))
    assert not panel.marriage.isChecked() and not panel.marriage_limit.isEnabled()
    assert panel.draft(DraftParams()).marriage is False

    panel.set_draft(DraftParams(marriage=True, marriage_limit_mm=2.0), 8.0)
    assert fired == []                                   # pushed, not edited
    assert panel.marriage.isChecked() and panel.marriage_limit.isEnabled()
    assert panel.marriage_limit.value() == pytest.approx(2.0)
    d = panel.draft(DraftParams(splay_deg=1.0))
    assert d.marriage is True and d.marriage_limit_mm == pytest.approx(2.0)

    panel.marriage_limit.setValue(4.0)
    panel.marriage.setChecked(False)
    assert len(fired) == 2 and not panel.marriage_limit.isEnabled()
    assert panel.draft(DraftParams()).marriage is False

    panel.set_readouts(_assembly())
    assert panel.marriage_readout.text() == ("R: outer flush, top 1.5, bottom 1.0 mm · "
                                             "L: outer flush, top 1.5, bottom 1.0 mm")
    panel.set_readouts(_assembly(marriage=False))
    assert panel.marriage_readout.text() == ""
    panel.set_readouts(_assembly(with_temples=False))
    assert panel.marriage_readout.text() == "no temple hung"


# ------------------------------------------------- the sweep's smaller findings

def _arm_front(lens_top=15.0):
    """A front whose ends run inboard as long low arms, 10.5 mm tall, the
    top 1.5 mm proud of the temple's: the top trim acts over all of its
    reach. `lens_top` is the lens aperture's top edge."""
    from guildmodel.core.draft import FrontInput
    body = Polygon([(-30, -22), (30, -22), (30, 22), (-30, 22)])
    arms = [Polygon([(sx * 29, -5.0), (sx * 70, -5.0), (sx * 70, 5.5), (sx * 29, 5.5)])
            for sx in (1, -1)]
    outline = unary_union([body, *arms])
    lens_od = Polygon([(5, -15), (28, -15), (28, lens_top), (5, lens_top)])
    lens_os = Polygon([(-28, -15), (-5, -15), (-5, lens_top), (-28, lens_top)])
    _o, _a, _b, pockets = _front()
    return FrontInput(outline=outline, lens_od=lens_od, lens_os=lens_os, hinge_polys=pockets,
                      component_kinds=["Hinges", "Hinges"], castle=CastleParams(),
                      forming=FormingMetadata(), job_name="arms")


def _temples(half=TEMPLE_HALF_HEIGHT):
    from guildmodel.core.draft import TempleInput
    return [TempleInput(kind=k, outline=Polygon([(-80, -half), (60, -half), (60, half), (-80, half)]),
                        hinge_polys=[Polygon([(-76, -2), (-68, -2), (-68, 2), (-76, 2)])],
                        params=TempleParams())
            for k in (ComponentKind.TEMPLE_RIGHT, ComponentKind.TEMPLE_LEFT)]


@pytest.mark.parametrize("splay", [0.0, 20.0, 30.0])
def test_the_top_trim_fades_out_whatever_the_splay(splay):
    """The sweep of 2026-12-04, GuildModel 7: at a splay of 20 degrees and
    more on a formed front, the top and bottom trims still acted where the
    outline was no longer read, and the filed edge ended in a step of 0.8
    to 1.5 mm. The trim now fades out inside what was read."""
    from guildmodel.core.draft import build_assembly
    fi = _arm_front()
    fi.forming = BASE4["forming"]
    asm = build_assembly(fi, _temples(), DraftParams(marriage=True, splay_deg=splay))
    m = asm.marriage
    assert m.sides[0].married("top")
    xs = np.linspace(30.0, 69.9, 800)
    flat = np.column_stack([xs, np.full_like(xs, 5.5), np.zeros_like(xs)])
    took = np.linalg.norm(m.apply(flat) - m.form(flat), axis=1)
    assert took[-1] > 1.0                                    # filed at the joint
    assert float(np.abs(np.diff(took)).max()) < 0.06         # and no step anywhere
    assert took[0] == 0.0                                    # ...fading to nothing inboard


def test_a_trim_that_would_reach_a_lens_is_left_as_drawn():
    """The sweep of 2026-12-04, GuildModel 9: at a limit of 8 mm a corpus
    front's top trim reached its lens and pushed the aperture's edge down by
    a millimeter; filed flush, the edge breaks into the lens. A top or
    bottom trim that would move a lens aperture, or leave less than 1 mm of
    rim over it, is left as drawn, and the readout says why."""
    from guildmodel.core.draft import build_assembly
    fi = _arm_front()
    # a lens in the arm, its top 0.8 mm above the temple's top line
    fi.lens_od = Polygon([(40, -2.5), (60, -2.5), (60, 4.8), (40, 4.8)])
    fi.lens_os = Polygon([(-60, -2.5), (-40, -2.5), (-40, 4.8), (-60, 4.8)])
    asm = build_assembly(fi, _temples(), DraftParams(marriage=True, marriage_limit_mm=3.0))
    m = asm.marriage
    side = m.sides[0]
    assert not side.married("top") and side.married("bottom")
    assert side.word("top") == "top left, reaches the lens"
    assert side.left("top")
    for lens in (fi.lens_od, fi.lens_os):
        ring = np.asarray(lens.exterior.coords)
        for z in (0.0, float(asm.thickness_mm)):
            flat = m._dense(np.column_stack([ring, np.full(len(ring), z)]), True)
            assert float(np.linalg.norm(m.apply(flat) - m.form(flat), axis=1).max()) < 1e-9
    # a lens well clear of the trim changes nothing
    far = _arm_front()
    asm = build_assembly(far, _temples(), DraftParams(marriage=True, marriage_limit_mm=3.0))
    assert asm.marriage.sides[0].married("top") and not asm.marriage.sides[0].blocked


@pytest.mark.parametrize("lens_top, kept", [(2.5, True), (3.5, False)])
def test_a_lens_below_the_line_keeps_the_marriage_while_a_rim_is_left(lens_top, kept):
    """A lens in the arm whose top stays under the temple's line does not
    move; the trim is kept while a millimeter of rim is left above it (the
    arm's top is filed from 5.5 to 4.0 mm: 1.5 mm over a lens at 2.5, half
    a millimeter over one at 3.5)."""
    from guildmodel.core.draft import build_assembly
    fi = _arm_front()
    fi.lens_od = Polygon([(40, -2.5), (60, -2.5), (60, lens_top), (40, lens_top)])
    fi.lens_os = Polygon([(-60, -2.5), (-40, -2.5), (-40, lens_top), (-60, lens_top)])
    asm = build_assembly(fi, _temples(), DraftParams(marriage=True, marriage_limit_mm=3.0))
    m = asm.marriage
    side = m.sides[0]
    assert side.married("top") is kept
    if not kept:
        assert side.word("top") == "top left, reaches the lens"
    ring = np.asarray(fi.lens_od.exterior.coords)
    flat = m._dense(np.column_stack([ring, np.zeros(len(ring))]), True)
    assert float(np.linalg.norm(m.apply(flat) - m.form(flat), axis=1).max()) < 0.01


def test_a_horn_above_a_top_left_as_drawn_is_not_filed_off_the_end():
    """The sweep of 2026-12-04, GuildModel 5: the outer plane filed the
    whole end, so a cat-eye's horn standing above the temple, its top left
    as the design's, lost its outer corner. Where the top or the bottom is
    left as drawn, the end is filed over the temple's height and fades out
    beyond its line; the horn keeps its corner."""
    asm = _assembly(lug_top=11.0, **BASE4)
    m = asm.marriage
    side = m.sides[0]
    assert side.married("outer") and not side.married("top")
    assert side.word("top").startswith("top left")
    end = np.column_stack([np.full(161, END), np.linspace(-5.0, 11.0, 161), np.zeros(161)])
    formed, married = m.form(end), m.apply(end)
    Q = side.local(formed)
    top, bot = side._lines(Q[:, 0])
    horn = Q[:, 1] > top + side.limit_mm
    assert horn.any() and float((-side.half_t - Q[horn, 2]).max()) > 0.5    # it stands proud
    assert np.array_equal(married[horn], formed[horn])                     # and is kept
    over = (Q[:, 1] < top) & (Q[:, 1] > bot)
    assert float(side.local(married[over])[:, 2].min()) >= -side.half_t - 0.02
    # where the top is married too, the whole end is filed, as the rule says
    both = _assembly(lug_top=11.0, limit=8.0, **BASE4)
    s2 = both.marriage.sides[0]
    assert s2.married("top") and s2.married("outer")
    Q2 = s2.local(both.marriage.apply(end))
    assert float(Q2[:, 2].min()) >= -s2.half_t - 0.02


def test_the_readout_says_a_marriage_that_failed_and_not_a_missing_temple(monkeypatch):
    pytest.importorskip("PySide6.QtWidgets")
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication
    QApplication.instance() or QApplication([])
    from guildmodel.core.draft import marriage
    from guildmodel.gui.widgets.draft_panel import DraftPanel

    def broken(*a, **k):
        raise RuntimeError("the trim fell over")
    monkeypatch.setattr(marriage.Marriage, "married_line", broken)
    panel = DraftPanel()
    panel.set_readouts(_assembly())
    assert panel.marriage_readout.text() == "could not be drawn; see the notes"


def _window(monkeypatch, tmp_path):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    from PySide6.QtWidgets import QApplication, QMessageBox
    QApplication.instance() or QApplication([])
    monkeypatch.setattr(QMessageBox, "warning", lambda *a, **k: None)
    monkeypatch.setattr(QMessageBox, "critical", lambda *a, **k: None)
    monkeypatch.setattr(QMessageBox, "information", lambda *a, **k: None)
    try:
        from guildmodel.gui.app import MainWindow
        win = MainWindow()
    except Exception as exc:                                  # pragma: no cover
        pytest.skip(f"no usable Qt/VTK platform: {exc}")
    win.view3d.show_mesh = lambda *a, **k: None
    win.view3d.show_flat = lambda *a, **k: None
    return win


@pytest.mark.gui
def test_the_draft_view_shows_the_married_front_and_the_project_keeps_it(
        tmp_path, monkeypatch, gabriel_built):
    from PySide6.QtWidgets import QApplication

    from guildmodel.core.project.gmodel import load_gmodel
    from tests.test_draft_gui_v230 import _gabriel, _record_viewer
    win = _window(monkeypatch, tmp_path)
    app = QApplication.instance()
    win._load_model(_gabriel(tmp_path))
    rec = _record_viewer(monkeypatch, win)
    mesh, edges = gabriel_built
    win._switch_view(1)
    win._on_mesh_finished(mesh, "pockets", edges)
    win._clear_dirty()

    win._act_draft.setChecked(True)
    assert "married" not in rec.badges[-1]
    as_cut = [c[1] for c in rec.calls if c[0] == "formed"][-1]
    assert win._draft_panel.marriage_readout.text() == ""

    panel = win._draft_panel
    panel.marriage_limit.setValue(6.0)                   # a setting while it is off: no redraw owed
    panel.marriage.setChecked(True)
    app.processEvents()
    assert win._draft.marriage is True and win._draft.marriage_limit_mm == pytest.approx(6.0)
    assert win._dirty is True
    assert " · married" in rec.badges[-1]
    married = [c[1] for c in rec.calls if c[0] == "formed"][-1]
    assert panel.marriage_readout.text().startswith("R: outer")
    assert "L: outer" in panel.marriage_readout.text()
    # the scene is the same frame; where the trim takes anything the front
    # was refined for it
    takes = any(s.takes_anything for s in win._build_draft_assembly(with_mesh=False).marriage.sides)
    assert (len(married.vertices) > len(as_cut.vertices)) == takes

    out = tmp_path / "married.gmodel"
    assert win._save_gmodel_to(out, announce=False)
    saved = load_gmodel(out).project.draft
    assert saved.marriage is True and saved.marriage_limit_mm == pytest.approx(6.0)

    panel.marriage.setChecked(False)
    app.processEvents()
    assert win._draft.marriage is False and "married" not in rec.badges[-1]
    assert panel.marriage_readout.text() == ""
