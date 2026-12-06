"""Toolpath overlay & per-op inspector (BUILDPLAN M7.11).

After a per-component Generate, the program's cutting paths draw over the 2D design
(color-coded, per-op visibility + highlight) and a dockable inspector lists each op
(tool / Z-floor / length / time) with visibility checkboxes that drive the overlay.
Offscreen Qt throughout.
"""
import pytest

pytest.importorskip("PySide6.QtWidgets")


@pytest.fixture(scope="module")
def qapp():
    import os
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


def test_dxf_canvas_toolpath_overlay(qapp):
    from guildmodel.gui.widgets.dxf_canvas import DxfCanvas
    c = DxfCanvas()
    c.resize(320, 220)
    c.set_layers({"OUTLINE": [[(0, 0), (50, 0), (50, 30), (0, 30), (0, 0)]]})
    c.set_toolpaths([
        {"name": "Perimeter", "color": "#e0563b",
         "paths": [[(0, 0), (50, 0), (50, 30), (0, 30), (0, 0)]]},
        {"name": "Eyewires", "color": "#3b86e0", "paths": [[(10, 10), (20, 10)]]},
    ])
    assert not c.grab().isNull()
    c.set_toolpath_visible("Eyewires", False)
    c.set_toolpath_highlight("Perimeter")
    assert c._tp_visible["Eyewires"] is False
    assert not c.grab().isNull()                    # still renders with one hidden
    c.clear_toolpaths()
    assert c._toolpaths == [] and c._tp_highlight is None


def _canvas_with_a_program(n_paths=40, per_path=400):
    """A canvas with a design and a program of many points, a front's worth."""
    import math

    from guildmodel.gui.widgets.dxf_canvas import DxfCanvas
    c = DxfCanvas()
    c.resize(640, 400)
    c.set_layers({"OUTLINE": [[(0, 0), (120, 0), (120, 50), (0, 50), (0, 0)]]})
    paths = [[(60 + (10 + i) * math.cos(t * 2 * math.pi / per_path),
               25 + (5 + i * 0.4) * math.sin(t * 2 * math.pi / per_path))
              for t in range(per_path + 1)] for i in range(n_paths)]
    c.set_toolpaths([{"name": "Rough", "color": "#e0563b", "paths": paths},
                     {"name": "Perimeter", "color": "#3b86e0",
                      "paths": [[(0, 0), (120, 0), (120, 50), (0, 50), (0, 0)]]}])
    return c


def test_the_toolpaths_are_drawn_where_their_points_are(qapp):
    """C11 of the 2026-12-05 hunt: the overlay is drawn through the
    painter's transform from polylines made once; the strokes land on the
    screen where the points are, and a hidden op is not drawn."""
    c = _canvas_with_a_program(n_paths=1, per_path=8)
    shown = c.grab().toImage()
    c.set_toolpath_visible("Perimeter", False)
    hidden = c.grab().toImage()

    def differs(x, y):
        q = c._world_to_screen(x, y)
        return any(shown.pixelColor(int(q.x()) + dx, int(q.y()) + dy)
                   != hidden.pixelColor(int(q.x()) + dx, int(q.y()) + dy)
                   for dx in (-1, 0, 1) for dy in (-1, 0, 1))
    for x, y in ((60.0, 0.0), (120.0, 25.0), (30.0, 50.0), (0.0, 10.0)):   # on the perimeter
        assert differs(x, y), (x, y)
    for x, y in ((30.0, 25.0), (100.0, 40.0)):                           # inside it, clear
        assert not differs(x, y), (x, y)
    # the polylines are made once a zoom, not once a paint, and stray from
    # the points by no more than a quarter of a pixel
    import numpy as np
    import shapely
    c.set_toolpath_visible("Perimeter", True)
    made = {k: v[5] for k, v in c._tp_shapes.items()}
    c._offset = c._offset + type(c._offset)(7.0, 3.0)        # a pan
    c.grab()
    assert all(c._tp_shapes[k][5] is v for k, v in made.items())
    c._scale *= 3.0                                           # a zoom past the half-octave
    c.grab()
    assert all(c._tp_shapes[k][5] is not v for k, v in made.items())
    dense = _canvas_with_a_program(n_paths=3, per_path=2000)
    dense.grab()
    for op in dense._toolpaths:
        polylines, _rapids = dense._toolpath_shapes(op)
        for path, poly in zip(op["paths"], polylines):
            drawn = shapely.LineString([(poly[i].x(), poly[i].y()) for i in range(len(poly))])
            pts = shapely.points(np.asarray(path))
            assert float(shapely.distance(pts, drawn).max()) * dense._scale <= 0.25 + 1e-9
            assert len(poly) <= len(path)
    rough = dense._toolpath_shapes(dense._toolpaths[0])[0]
    assert sum(len(p) for p in rough) < 0.5 * sum(len(p) for p in dense._toolpaths[0]["paths"])


def test_a_measure_hover_draws_the_scene_as_it_was_and_the_measure_over_it(qapp, monkeypatch):
    """C11: a hover in the measure tool repainted every toolpath point. The
    scene is kept as a picture while measuring; a hover draws the picture
    and the measure, and the picture is what a full paint draws."""
    from PySide6.QtCore import QEvent, QPointF, Qt
    from PySide6.QtGui import QMouseEvent
    c = _canvas_with_a_program()
    c.grab()                                  # the first paint takes the resize it was owed
    c.set_measure_mode(True)
    full = c.grab().toImage()
    scene_paints = []
    real = type(c)._draw_scene
    monkeypatch.setattr(type(c), "_draw_scene",
                        lambda self, p: (scene_paints.append(1), real(self, p))[1])
    for x in (100.0, 140.0, 180.0):
        ev = QMouseEvent(QEvent.Type.MouseMove, QPointF(x, 120.0), QPointF(x, 120.0),
                         Qt.MouseButton.NoButton, Qt.MouseButton.NoButton,
                         Qt.KeyboardModifier.NoModifier)
        c.mouseMoveEvent(ev)
        c.grab()
    assert scene_paints == [], "a hover drew the scene again"
    assert c._measure_hover is not None
    # anything else that changes the scene draws it afresh
    c.set_toolpath_highlight("Rough")
    c.grab()
    assert scene_paints == [1]
    c.set_toolpath_highlight(None)
    c._measure_hover = None
    assert c.grab().toImage() == full


def test_op_overlay_from_ops_drops_z(qapp):
    from guildmodel.gui.app import _op_overlay
    from guildmodel.core.cam.castle_ops import CamOp
    ops = [
        CamOp("Perimeter", paths=[[(0.0, 0.0, 1.0), (5.0, 0.0, 1.0)]],
              tool={"name": "flat_3175"}),
        CamOp("Component Pockets", paths=[[(1.0, 1.0, 0.5)]], tool={"name": "flat_2mm"}),
    ]
    ov = _op_overlay(ops)
    assert [o["name"] for o in ov] == ["Perimeter", "Component Pockets"]
    assert ov[0]["tool"] == "flat_3175"
    assert ov[0]["paths"] == [[(0.0, 0.0), (5.0, 0.0)]]   # (x, y) only, z dropped


@pytest.mark.gui
def test_inspector_populates_toggles_and_highlights(qapp, tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    from PySide6.QtCore import Qt
    from guildmodel.gui.app import MainWindow
    try:
        win = MainWindow()
    except Exception as exc:                                   # pragma: no cover
        pytest.skip(f"no usable Qt/VTK platform: {exc}")

    overlay = [
        {"name": "Perimeter", "tool": "flat_3175", "paths": [[(0, 0), (5, 0)]]},
        {"name": "Eyewires", "tool": "flat_3175", "paths": [[(1, 1), (2, 1)]]},
    ]
    rows = [
        {"name": "Perimeter", "strategy": "Contour", "floor_z_mm": 0.4,
         "cut_length_mm": 1000.0, "est_minutes": 1.2},
        {"name": "Eyewires", "strategy": "Contour", "floor_z_mm": 0.4,
         "cut_length_mm": 500.0, "est_minutes": 0.6},
    ]
    win._show_toolpath_overlay(overlay, rows)
    assert win._toolpath_table.rowCount() == 2
    assert len(win.canvas._toolpaths) == 2
    # offscreen: a child is not isVisible() until the top-level is shown — use isHidden
    assert not win._toolpath_dock.isHidden()
    # the dock title carries the totals (1.5 m, 1.8 min)
    assert "1.50 m" in win._toolpath_dock.windowTitle()
    assert "1.8 min" in win._toolpath_dock.windowTitle()

    # unchecking an op hides its overlay
    item = win._toolpath_table.item(0, 0)
    item.setCheckState(Qt.CheckState.Unchecked)
    assert win.canvas._tp_visible["Perimeter"] is False
    # selecting a row highlights that op
    win._toolpath_table.selectRow(1)
    assert win.canvas._tp_highlight == "Eyewires"

    win.close()
