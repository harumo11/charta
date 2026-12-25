"""T 字の矢じり "bar"・コネクタの始端矢じり・角丸の画面描画と当たり判定。"""

from __future__ import annotations

import math
from typing import Any

import pytest
import shiboken6
from PySide6.QtCore import QPointF, QRectF
from PySide6.QtGui import QColor, QImage, QPainter, QUndoStack
from PySide6.QtWidgets import QGraphicsView

from app.commands.commands import SetPropertyCommand
from app.graphics.arrows import (
    bar_segment_ends,
    circle_center_radius,
    open_segment_ends,
    triangle_points,
)
from app.model.document import Document
from app.model.objects import BaseObject, new_object
from app.model.properties import _ARROW_OPTIONS
from app.scene.canvas_scene import CanvasScene

SIZE = 30.0
HEADS = [s for s in _ARROW_OPTIONS if s != "none"]


def _scene() -> CanvasScene:
    scene = CanvasScene(Document())
    scene.undo_stack = QUndoStack()
    return scene


def _add(scene: CanvasScene, type_name: str, **kw: Any) -> BaseObject:
    doc = scene.document
    obj = new_object(type_name, doc.new_id(), **kw)
    doc.add_object(obj)
    return obj


def _line(scene: CanvasScene, **kw: Any) -> BaseObject:
    kw.setdefault("p1", [100.0, 200.0])
    kw.setdefault("p2", [300.0, 200.0])
    kw.setdefault("arrow_start", "none")
    kw.setdefault("arrow_end", "none")
    kw.setdefault("stroke", "#000000")
    kw.setdefault("arrow_size", SIZE)
    return _add(scene, "arrow", **kw)


def _connector(scene: CanvasScene, **kw: Any) -> BaseObject:
    kw.setdefault("source_point", [100.0, 200.0])
    kw.setdefault("target_point", [300.0, 200.0])
    kw.setdefault("routing", "straight")
    kw.setdefault("arrow_end", "none")
    kw.setdefault("stroke", "#000000")
    kw.setdefault("arrow_size", SIZE)
    return _add(scene, "connector", **kw)


def _render(scene: CanvasScene) -> QImage:
    image = QImage(420, 420, QImage.Format.Format_ARGB32)
    image.fill(QColor("#ffffff"))
    painter = QPainter(image)
    rect = QRectF(0, 0, 420, 420)
    scene.render(painter, rect, rect)
    painter.end()
    return image


def _dark(image: QImage, x: float, y: float) -> bool:
    return image.pixelColor(int(x), int(y)).lightness() < 128


def _near_tip(shape: str, tip: tuple[float, float], direction: tuple[float, float]) -> QPointF:
    """矢じりの上にあって、軸の当たり判定の帯からは外れる点。"""
    if shape == "triangle":
        _, base1, base2 = triangle_points(tip, direction, SIZE)
        p = [tip[i] * 0.2 + base1[i] * 0.7 + base2[i] * 0.1 for i in range(2)]
    elif shape == "circle":
        (cx, cy), radius = circle_center_radius(tip, SIZE)
        p = [cx, cy + radius * 0.8]
    elif shape == "open":
        end, _ = open_segment_ends(tip, direction, SIZE)
        p = [(tip[i] + 3.0 * end[i]) / 4.0 for i in range(2)]
    else:
        end, _ = bar_segment_ends(tip, direction, SIZE, 2.0)  # 線幅は既定の 2
        p = [tip[i] * 0.1 + end[i] * 0.9 for i in range(2)]
    return QPointF(*p)


@pytest.mark.parametrize("shape", HEADS)
@pytest.mark.parametrize(
    ("type_name", "key", "tip", "direction"),
    [
        ("line", "arrow_start", (100.0, 200.0), (-1.0, 0.0)),
        ("line", "arrow_end", (300.0, 200.0), (1.0, 0.0)),
        ("connector", "arrow_start", (100.0, 200.0), (-1.0, 0.0)),
        ("connector", "arrow_end", (300.0, 200.0), (1.0, 0.0)),
    ],
)
def test_every_head_is_drawn_and_hittable(
    qapp: Any,
    shape: str,
    type_name: str,
    key: str,
    tip: tuple[float, float],
    direction: tuple[float, float],
) -> None:
    make = _line if type_name == "line" else _connector
    plain_scene = _scene()
    make(plain_scene)
    scene = _scene()
    obj = make(scene, **{key: shape})

    assert _render(scene) != _render(plain_scene)
    item = scene.item_for(obj)
    point = _near_tip(shape, tip, direction)
    assert item.shape().contains(point)
    assert not plain_scene.items()[0].shape().contains(point)
    assert item.boundingRect().contains(item.shape().boundingRect())


@pytest.mark.parametrize("make", [_line, _connector])
def test_bar_stays_solid_on_dashed_axis(qapp: Any, make: Any) -> None:
    scene = _scene()
    make(scene, arrow_start="bar", arrow_end="bar", dash="dot", stroke_width=4.0, arrow_size=60.0)
    image = _render(scene)
    for x in (128.0, 272.0):  # 棒の中心は tip から 0.4 * size + 線幅だけ手前
        assert all(_dark(image, x, y) for y in range(172, 229)), x


def _elbow(scene: CanvasScene, **kw: Any) -> BaseObject:
    kw.setdefault("source_point", [100.0, 100.0])
    kw.setdefault("target_point", [380.0, 300.0])
    return _connector(scene, routing="orthogonal", stroke_width=2.0, **kw)


def _corner_and_arc_middle(
    points: list[tuple[float, float]], radius: float
) -> tuple[tuple[float, float], tuple[float, float]]:
    """最初の直角の角と、そこを丸めた円弧の中点。"""
    for a, p, b in zip(points, points[1:], points[2:], strict=False):
        len_in, len_out = math.dist(a, p), math.dist(p, b)
        if len_in == 0.0 or len_out == 0.0:
            continue
        u = ((p[0] - a[0]) / len_in, (p[1] - a[1]) / len_in)
        v = ((b[0] - p[0]) / len_out, (b[1] - p[1]) / len_out)
        if abs(u[0] * v[0] + u[1] * v[1]) > 0.5:
            continue
        assert min(len_in, len_out) >= 2 * radius
        # 円の中心は角から (-u + v) * radius。弧の中点はそこから角の向きへ radius。
        center = (p[0] + (v[0] - u[0]) * radius, p[1] + (v[1] - u[1]) * radius)
        k = radius / math.sqrt(2.0)
        return p, (center[0] + (u[0] - v[0]) * k, center[1] + (u[1] - v[1]) * k)
    raise AssertionError(f"no corner in {points}")


def test_corner_radius_rounds_the_elbow(qapp: Any) -> None:
    radius = 40.0
    sharp_scene = _scene()
    sharp = _elbow(sharp_scene)
    round_scene = _scene()
    rounded = _elbow(round_scene, corner_radius=radius)

    corner, middle = _corner_and_arc_middle(sharp_scene.item_for(sharp)._points, radius)
    sharp_image, round_image = _render(sharp_scene), _render(round_scene)

    assert _dark(sharp_image, *corner)
    assert not _dark(round_image, *corner)
    assert any(
        _dark(round_image, middle[0] + dx, middle[1] + dy) for dx in (-1, 0, 1) for dy in (-1, 0, 1)
    )
    assert not _dark(sharp_image, *middle)

    round_item = round_scene.item_for(rounded)
    assert round_item.shape().contains(QPointF(*middle))
    assert not round_item.shape().contains(QPointF(*corner))
    assert sharp_scene.item_for(sharp).shape().contains(QPointF(*corner))
    assert round_item.boundingRect().contains(round_item.shape().boundingRect())


@pytest.mark.parametrize(("key", "value"), [("arrow_start", "bar"), ("corner_radius", 40.0)])
def test_property_command_repaints_and_undo_restores(qapp: Any, key: str, value: Any) -> None:
    scene = _scene()
    obj = _elbow(scene)
    item = scene.item_for(obj)
    before_image, before_shape = _render(scene), item.shape()

    scene.undo_stack.push(
        SetPropertyCommand(scene.document, obj, key, value, getattr(obj, key), mergeable=False)
    )
    assert _render(scene) != before_image
    assert item.shape() != before_shape

    scene.undo_stack.undo()
    assert _render(scene) == before_image
    assert item.shape() == before_shape


@pytest.mark.parametrize("routing", ["straight", "orthogonal"])
@pytest.mark.parametrize("target", [[100.0, 100.0], [106.0, 103.0], [100.0, 108.0]])
def test_short_and_zero_length_paths_do_not_raise(
    qapp: Any, routing: str, target: list[float]
) -> None:
    for shape in HEADS:
        scene = _scene()
        kw: dict[str, Any] = {"arrow_start": shape, "arrow_end": shape}
        conn = _connector(
            scene,
            source_point=[100.0, 100.0],
            target_point=target,
            routing=routing,
            corner_radius=20.0,
            **kw,
        )
        line = _line(scene, p1=[100.0, 100.0], p2=target, **kw)
        _render(scene)
        for obj in (conn, line):
            item = scene.item_for(obj)
            assert item.boundingRect().contains(item.shape().boundingRect())


@pytest.mark.parametrize("make", [_line, _connector])
def test_delete_after_style_shrinks_the_bounds(qapp: Any, make: Any) -> None:
    """矢じりを消して矩形が縮んだ item を削除しても、BSP に古い参照が残らない。"""
    scene = _scene()
    objs = []
    for i in range(400):
        x, y = float(i % 20) * 90.0, float(i // 20) * 50.0
        ends = [x, y], [x + 30.0, y + 20.0]
        keys = ("p1", "p2") if make is _line else ("source_point", "target_point")
        objs.append(
            make(
                scene,
                arrow_start="triangle",
                arrow_size=300.0,
                **dict(zip(keys, ends, strict=True)),
            )
        )
    scene.items(QPointF(5, 5))  # BSP インデックスを作らせる
    qapp.processEvents()
    scene.items(QPointF(5, 5))

    for obj in objs:
        item = scene.item_for(obj)
        scene.document.set_values(obj, {"arrow_start": "none"})
        item.refresh_hit_shape()
    for obj in objs[::2]:
        item = scene.item_for(obj)
        scene.document.remove_object(obj)
        shiboken6.delete(item)
    qapp.processEvents()

    for x in range(-300, 2200, 40):
        for y in range(-300, 1400, 40):
            for found in scene.items(QRectF(x, y, 30, 30)):
                found.boundingRect()


def test_delete_after_zoom_shrinks_the_tolerance(qapp: Any) -> None:
    """ズームで当たり判定の許容幅が縮んだ item を削除しても落ちない。"""
    scene = _scene()
    view = QGraphicsView(scene)
    view.scale(0.05, 0.05)
    objs = []
    for i in range(400):
        x, y = float(i % 20) * 90.0, float(i // 20) * 50.0
        kw: dict[str, Any] = {"arrow_start": "bar", "arrow_end": "bar"}
        if i % 2:
            objs.append(_line(scene, p1=[x, y], p2=[x + 30.0, y + 20.0], **kw))
        else:
            points = {"source_point": [x, y], "target_point": [x + 30.0, y + 20.0]}
            objs.append(_connector(scene, routing="orthogonal", corner_radius=8.0, **points, **kw))
    for obj in objs:
        scene.item_for(obj).refresh_hit_shape()
    wide = scene.item_for(objs[0]).boundingRect()
    scene.items(QPointF(5, 5))  # BSP インデックスを作らせる
    qapp.processEvents()
    scene.items(QPointF(5, 5))

    view.scale(200.0, 200.0)
    for obj in objs:
        scene.item_for(obj).refresh_hit_shape()
    assert scene.item_for(objs[0]).boundingRect().width() < wide.width()
    for obj in objs[::3]:
        item = scene.item_for(obj)
        scene.document.remove_object(obj)
        shiboken6.delete(item)
    qapp.processEvents()

    for x in range(-300, 2200, 40):
        for y in range(-300, 1400, 40):
            for found in scene.items(QRectF(x, y, 30, 30)):
                found.boundingRect()
