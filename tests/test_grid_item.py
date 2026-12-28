"""grid の item（当たり判定・インク矩形・キャッシュ・描画呼び出し）。"""

from __future__ import annotations

from typing import Any

from PySide6.QtCore import QPointF, QRectF
from PySide6.QtGui import QImage, QPainter, QUndoStack

from app.commands.commands import SetPropertyCommand
from app.model.document import Document
from app.model.objects import BaseObject, new_object
from app.scene.canvas_scene import CanvasScene
from app.scene.items.grid_item import GridItem

A, B = "#112233", "#AABBCC"


def _make(**kw: Any) -> tuple[CanvasScene, BaseObject, GridItem]:
    scene = CanvasScene(Document())
    scene.undo_stack = QUndoStack()
    fields = {"x": 10.0, "y": 10.0, "width": 100.0, "height": 60.0, **kw}
    obj = new_object("grid", scene.document.new_id(), **fields)
    scene.document.add_object(obj)
    return scene, obj, scene.item_for(obj)


class _Painter:
    """描画呼び出しを数える代用ペインタ。"""

    def __init__(self) -> None:
        self.calls: dict[str, int] = {}
        self.aa = True

    def testRenderHint(self, hint: Any) -> bool:  # noqa: N802
        return self.aa

    def setRenderHint(self, hint: Any, on: bool) -> None:  # noqa: N802
        self.aa = on

    def __getattr__(self, name: str) -> Any:
        def call(*args: Any) -> None:
            self.calls[name] = self.calls.get(name, 0) + 1

        return call


def test_hit_test_inside_and_in_a_gap(qapp: Any) -> None:
    _, _, item = _make(cells=[[A, None]], cell_gap=20.0)
    assert item.shape().contains(QPointF(20, 30))
    assert item.shape().contains(QPointF(50, 30))  # すき間・null セルも箱全体で掴める


def test_frame_only_grid_passes_clicks_through(qapp: Any) -> None:
    _, _, item = _make(cells=[[None, None]], stroke="#000000")
    assert not item.shape().contains(QPointF(50, 30))
    assert item.shape().contains(QPointF(1, 30))
    _, _, lined = _make(cells=[[None]], cell_stroke="#000000")
    assert lined.shape().contains(QPointF(50, 30))


def test_zero_size_still_has_a_shape(qapp: Any) -> None:
    _, _, item = _make(width=0.0, height=0.0)
    assert not item.shape().isEmpty()
    assert not item.boundingRect().isEmpty()


def test_ink_rect_follows_the_thicker_line(qapp: Any) -> None:
    _, _, item = _make(stroke="#000000", stroke_width=4.0, cell_stroke="#000000")
    assert item.ink_rect() == QRectF(-2, -2, 104, 64)
    _, _, plain = _make()
    assert plain.ink_rect() == QRectF(0, 0, 100, 60)


def test_cache_is_rebuilt_after_changes_and_undo(qapp: Any) -> None:
    scene, obj, item = _make(cells=[[A]])
    image = QImage(200, 100, QImage.Format.Format_ARGB32)

    def colour_at(x: int, y: int) -> str:
        image.fill(0)
        painter = QPainter(image)
        scene.render(painter, QRectF(0, 0, 200, 100), QRectF(0, 0, 200, 100))
        painter.end()
        return image.pixelColor(x, y).name().upper()

    assert colour_at(60, 40) == A
    scene.undo_stack.push(SetPropertyCommand(scene.document, obj, "cells", [[B]], obj.cells))
    assert colour_at(60, 40) == B
    scene.undo_stack.undo()
    assert colour_at(60, 40) == A
    scene.document.set_values(obj, {"width": 180.0})
    assert colour_at(170, 40) == A
    item.set_live_rect(10, 10, 40.0, 60.0)
    assert colour_at(100, 40) != A
    scene.document.set_values(obj, {"cells": [[A, A]], "cell_gap": 0.0, "opacity": 0.5})
    assert item._steps is None


def test_paint_restores_antialiasing(qapp: Any) -> None:
    _, _, item = _make(cells=[[A]], cell_gap=0.0, stroke="#000000")
    painter = _Painter()
    item.paint(painter, None)
    assert painter.aa is True


def test_large_grid_is_drawn_in_batches(qapp: Any) -> None:
    cells = [[A if (r + c) % 2 else B for c in range(100)] for r in range(100)]
    _, _, item = _make(cells=cells, width=500.0, height=500.0)
    painter = _Painter()
    item.paint(painter, None)
    assert painter.calls.get("drawRects", 0) <= 2
    assert painter.calls.get("drawRect", 0) == 0 and painter.calls.get("drawPath", 0) == 0
