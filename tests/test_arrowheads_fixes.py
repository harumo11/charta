"""fa78e19 のレビュー所見の回帰テスト（矩形の縮み・BSP・T 字の隙間・短い端・当たり判定）。"""

from __future__ import annotations

import math
import xml.etree.ElementTree as ET
from typing import Any

import numpy as np
import pytest
from PySide6.QtCore import QByteArray, QPointF, QRectF
from PySide6.QtGui import QColor, QImage, QPainter, QUndoStack
from PySide6.QtSvg import QSvgRenderer

from app.export.png_exporter import render_artboard_image
from app.export.svg_exporter import document_to_svg
from app.graphics.polyline import arrow_axis
from app.graphics.routing import build_routing
from app.model.document import Artboard, Document, Physical
from app.model.objects import BaseObject, new_object
from app.scene.canvas_scene import CanvasScene


def _add(doc: Document, type_name: str, **kw: Any) -> BaseObject:
    obj = new_object(type_name, doc.new_id(), **kw)
    doc.add_object(obj)
    return obj


def _scene() -> CanvasScene:
    scene = CanvasScene(Document())
    scene.undo_stack = QUndoStack()
    return scene


def _pixels(image: QImage) -> np.ndarray:
    rgba = image.convertToFormat(QImage.Format.Format_RGBA8888)
    arr = np.frombuffer(bytes(rgba.constBits()), dtype=np.uint8)
    return arr.reshape(rgba.height(), rgba.bytesPerLine() // 4, 4)[:, : rgba.width(), :3].astype(
        int
    )


# -- T 字は線付きの図形に接続しても見える ------------------------------------


@pytest.mark.parametrize("width", [2.0, 4.0])
@pytest.mark.parametrize("target", ["rect", "ellipse"])
@pytest.mark.parametrize("key", ["arrow_start", "arrow_end"])
def test_bar_is_visible_against_a_stroked_shape(
    qapp: Any, key: str, target: str, width: float
) -> None:
    def draw(head: str) -> np.ndarray:
        doc = Document(artboard=Artboard(width_px=400, height_px=120))
        style: dict[str, Any] = {"fill": "#FFFFFF", "stroke": "#000000", "stroke_width": width}
        a = _add(doc, target, x=20, y=30, width=90, height=60, **style)
        b = _add(doc, target, x=290, y=30, width=90, height=60, **style)
        ends: dict[str, Any] = {"arrow_end": "none", key: head}
        _add(
            doc,
            "connector",
            source_id=a.id,
            target_id=b.id,
            source_anchor="right",
            target_anchor="left",
            stroke_width=width,
            arrow_size=16.0,
            **ends,
        )
        return _pixels(render_artboard_image(doc, transparent=False))

    changed = np.abs(draw("bar") - draw("none")).max(axis=-1) > 96
    assert changed.sum() >= 12 * width


# -- 通知前に boundingRect が縮まない ----------------------------------------

_BOX: dict[str, Any] = {"x": 100.0, "y": 100.0, "width": 120.0, "height": 40.0}
_ENDS = {"arrow_end": "triangle", "arrow_size": 40.0}
_SHRINKS: list[tuple[str, dict[str, Any], dict[str, Any]]] = [
    ("rect", {**_BOX, "stroke": "#000000", "stroke_width": 30.0}, {"stroke_width": 1.0}),
    ("ellipse", {**_BOX, "stroke": "#000000", "stroke_width": 30.0}, {"stroke_width": 1.0}),
    (
        "curve",
        {**_BOX, "points": [[0, 0], [0.5, 1], [1, 0.3]], "stroke_width": 30.0},
        {"stroke_width": 1.0},
    ),
    (
        "freehand",
        {**_BOX, "points": [[0, 0], [0.5, 1], [1, 0.3]], "stroke_width": 30.0},
        {"stroke_width": 1.0},
    ),
    ("grid", {**_BOX, "stroke": "#000000", "stroke_width": 30.0}, {"stroke_width": 1.0}),
    ("text", {**_BOX, "text": "long long text " * 20}, {"text": "a"}),
    ("arrow", {"p1": [100.0, 100.0], "p2": [200.0, 150.0], **_ENDS}, {"arrow_end": "none"}),
    (
        "connector",
        {"source_point": [100.0, 100.0], "target_point": [200.0, 150.0], **_ENDS},
        {"arrow_end": "none"},
    ),
]


@pytest.mark.parametrize(("type_name", "fields", "change"), _SHRINKS, ids=[s[0] for s in _SHRINKS])
def test_bounds_do_not_shrink_before_prepare_geometry_change(
    qapp: Any, type_name: str, fields: dict[str, Any], change: dict[str, Any]
) -> None:
    """モデルだけ先に書き換わった状態（BSP から外す直前）でも旧矩形を含む。"""
    scene = _scene()
    obj = _add(scene.document, type_name, **fields)
    item = scene.item_for(obj)
    before = item.boundingRect()

    for key, value in change.items():
        setattr(obj, key, value)  # 通知なし
    assert item.boundingRect().contains(before)

    item.sync_from_model()
    after = item.boundingRect()
    assert after.width() * after.height() < before.width() * before.height()


def test_curve_node_overlay_keeps_bounds_until_prepared(qapp: Any) -> None:
    scene = _scene()
    obj = _add(scene.document, "curve", **_SHRINKS[2][1])
    item = scene.item_for(obj)
    assert item.begin_node_edit()
    overlay = item._overlay
    before = overlay.boundingRect()
    obj.stroke_width = 1.0
    item.prepareGeometryChange()  # 曲線側だけが通知した状態（オーバーレイはまだ）
    assert item.boundingRect().width() < before.width()
    assert overlay.boundingRect().contains(before)  # 自分が通知するまで縮まない
    overlay.prepareGeometryChange()
    assert overlay.boundingRect().width() < before.width()


def test_every_registered_item_keeps_the_stable_bounds_guard(qapp: Any) -> None:
    """`boundingRect` を直接実装した型は、縮みの保護を黙って失う。"""
    from app.scene.items import registry
    from app.scene.items.base_item import StableBoundsMixin

    classes = set(registry.ITEM_FACTORIES.values())
    assert len(classes) >= 8
    for cls in classes:
        assert cls.boundingRect is StableBoundsMixin.boundingRect, cls.__name__
        assert cls.prepareGeometryChange is StableBoundsMixin.prepareGeometryChange, cls.__name__


@pytest.mark.parametrize(("type_name", "fields", "change"), _SHRINKS, ids=[s[0] for s in _SHRINKS])
def test_no_stale_items_in_the_index_after_shrink_and_delete(
    qapp: Any, type_name: str, fields: dict[str, Any], change: dict[str, Any]
) -> None:
    scene = _scene()
    # 寸法を変えて BSP の葉を複数にする（1 枚だと古い参照が出ない）。
    scene.document.set_artboard(Artboard(width_px=1600, height_px=900))
    objs = []
    for i in range(40):
        dx, dy = float(i % 8) * 190.0, float(i // 8) * 170.0
        moved = dict(fields)
        for key in ("p1", "p2", "source_point", "target_point"):
            if key in moved:
                moved[key] = [moved[key][0] + dx - 100.0, moved[key][1] + dy - 100.0]
        if "x" in moved:
            moved["x"], moved["y"] = dx, dy
        objs.append(_add(scene.document, type_name, **moved))
    held = [scene.item_for(o) for o in objs]  # 参照を保持してクラッシュではなく assert で検出
    everywhere = QRectF(-500, -500, 2800, 2000)
    scene.items(QPointF(5, 5))
    qapp.processEvents()
    scene.items(everywhere)

    for obj in objs:
        scene.document.set_values(obj, change)
    qapp.processEvents()
    scene.items(everywhere)
    for obj in objs:
        scene.document.remove_object(obj)

    for x in range(-400, 2000, 60):
        for y in range(-400, 1400, 60):
            assert all(f.scene() is not None for f in scene.items(QRectF(x, y, 60, 60)))
    assert all(i.scene() is None for i in held)


def test_bind_endpoints_notifies_before_the_route_changes(qapp: Any) -> None:
    scene = _scene()
    conn = _add(
        scene.document,
        "connector",
        source_point=[100.0, 100.0],
        target_point=[700.0, 100.0],
        routing="orthogonal",
    )
    wall = _add(scene.document, "rect", x=350, y=50, width=100, height=100)
    item = scene.item_for(conn)
    item.bind_endpoints()
    detour = item.boundingRect()

    routes_at_notify: list[list[tuple[float, float]]] = []
    original = item.prepareGeometryChange

    def spy() -> None:
        routes_at_notify.append(list(item._points))
        original()

    item.prepareGeometryChange = spy
    old_route = list(item._points)
    wall.y = 600.0
    scene.item_for(wall).sync_from_model()  # 経路は次の bind_endpoints で初めて縮む
    assert item._points == old_route
    item.bind_endpoints()

    assert item._points != old_route
    assert routes_at_notify == [old_route]
    assert item.boundingRect().height() < detour.height()


# -- 短い端・長さ 0 の端 ------------------------------------------------------


def test_zero_length_end_has_no_head_and_no_shortening() -> None:
    points = [(5.0, 5.0), (5.0, 5.0)]
    axis, start, end = arrow_axis(points, "triangle", "bar", 20.0, 2.0)
    assert (axis, start, end) == (points, None, None)


@pytest.mark.parametrize("target", [(100.0, 300.0), (300.0, 100.0), (100.0, 100.5)])
def test_aligned_orthogonal_routes_keep_both_heads(target: tuple[float, float]) -> None:
    """縦・横に並ぶ接続（経路に長さ 0 の区間がある）でも両端の矢じりが残る。"""
    route = build_routing((100.0, 100.0), target, "orthogonal", [])
    _axis, start, end = arrow_axis(route, "triangle", "triangle", 12.0, 2.0)
    assert start is not None and end is not None


@pytest.mark.parametrize("type_name", ["connector", "arrow"])
def test_zero_length_object_draws_no_head(qapp: Any, type_name: str) -> None:
    keys = ("source_point", "target_point") if type_name == "connector" else ("p1", "p2")

    def make(head: str) -> Document:
        doc = Document(artboard=Artboard(width_px=300, height_px=200))
        _add(
            doc,
            type_name,
            arrow_start=head,
            arrow_end=head,
            arrow_size=30.0,
            **{k: [150.0, 100.0] for k in keys},
        )
        return doc

    assert document_to_svg(make("triangle")) == document_to_svg(make("none"))
    a = render_artboard_image(make("triangle"), transparent=False)
    assert a == render_artboard_image(make("none"), transparent=False)


@pytest.mark.parametrize("radius", [0.0, 8.0])
@pytest.mark.parametrize("head", ["triangle", "bar", "circle"])
def test_short_elbow_screen_matches_svg(qapp: Any, head: str, radius: float) -> None:
    physical = Physical(width_mm=25.4, target_dpi=300)  # 書き出し 300px
    doc = Document(artboard=Artboard(width_px=300, height_px=200, physical=physical))
    _add(
        doc,
        "connector",
        source_point=[100.0, 80.0],
        target_point=[140.0, 120.0],
        arrow_start=head,
        arrow_end=head,
        arrow_size=48.0,
        stroke_width=6.0,
        corner_radius=radius,
    )
    svg = document_to_svg(doc)
    body = ET.fromstring(svg).find(".//{http://www.w3.org/2000/svg}path")
    assert body is not None
    numbers = [float(t) for t in body.get("d", "").split() if t not in ("M", "L", "C")]
    # 軸は端のセグメントを越えて折り返さない（経路の外接矩形の内側に収まる）。
    assert all(100.0 <= x <= 140.0 for x in numbers[0::2])
    assert all(80.0 <= y <= 120.0 for y in numbers[1::2])

    assert _screen_svg_mismatch(doc) <= 2


def _screen_svg_mismatch(doc: Document, channel_diff: int = 32) -> int:
    """画面（PNG と同じ経路）と SVG のラスタで、チャンネル差が `channel_diff` を超える画素数。"""
    renderer = QSvgRenderer(QByteArray(document_to_svg(doc).encode()))
    image = QImage(300, 200, QImage.Format.Format_ARGB32)
    image.fill(QColor("#FFFFFF"))
    painter = QPainter(image)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    renderer.render(painter, QRectF(0.0, 0.0, 300.0, 200.0))
    painter.end()
    screen = _pixels(render_artboard_image(doc, transparent=False))
    return int((np.abs(screen - _pixels(image)).max(axis=-1) > channel_diff).sum())


def _small_doc() -> Document:
    physical = Physical(width_mm=25.4, target_dpi=300)  # 書き出し 300px
    return Document(artboard=Artboard(width_px=300, height_px=200, physical=physical))


@pytest.mark.parametrize("width", [2.0, 8.0])
@pytest.mark.parametrize("length", [4.0, 10.0, 12.0, 16.0, 24.0])
@pytest.mark.parametrize("heads", [("none", "triangle"), ("bar", "bar"), ("circle", "open")])
@pytest.mark.parametrize("kind", ["straight", "orthogonal", "arrow"])
def test_short_line_screen_matches_svg(
    qapp: Any, kind: str, heads: tuple[str, str], length: float, width: float
) -> None:
    """矢じりより短い線（軸が残らない・整列した orthogonal を含む）でも画面と SVG が一致する。"""
    doc = _small_doc()
    style: dict[str, Any] = {
        "arrow_start": heads[0],
        "arrow_end": heads[1],
        "arrow_size": 24.0,
        "stroke_width": width,
    }
    p1, p2 = [150.0, 100.0], [150.0 + length, 100.0]
    if kind == "arrow":
        _add(doc, "arrow", p1=p1, p2=p2, **style)
    else:
        _add(doc, "connector", source_point=p1, target_point=p2, routing=kind, **style)
    assert _screen_svg_mismatch(doc) <= 2


@pytest.mark.parametrize("length", [10.0, 16.0, 40.0])
def test_aligned_orthogonal_draws_the_same_as_straight(qapp: Any, length: float) -> None:
    def draw(routing: str) -> QImage:
        doc = _small_doc()
        _add(
            doc,
            "connector",
            source_point=[150.0, 100.0],
            target_point=[150.0 + length, 100.0],
            routing=routing,
            arrow_end="bar",
            arrow_size=24.0,
            stroke_width=4.0,
        )
        return render_artboard_image(doc, transparent=False)

    assert draw("orthogonal") == draw("straight")


# -- 半透明でも軸と矢じりの重なりが濃くならない ------------------------------


@pytest.mark.parametrize("dash", ["solid", "dash"])
@pytest.mark.parametrize("heads", [("bar", "bar"), ("triangle", "circle"), ("open", "triangle")])
@pytest.mark.parametrize("kind", ["arrow", "connector"])
def test_translucent_line_is_uniform_and_matches_svg(
    qapp: Any, kind: str, heads: tuple[str, str], dash: str
) -> None:
    doc = _small_doc()
    style: dict[str, Any] = {
        "arrow_start": heads[0],
        "arrow_end": heads[1],
        "arrow_size": 28.0,
        "stroke_width": 8.0,
        "opacity": 0.5,
        "dash": dash,
    }
    if kind == "arrow":
        _add(doc, "arrow", p1=[60.0, 60.0], p2=[240.0, 140.0], **style)
    else:
        _add(doc, "connector", source_point=[60.0, 60.0], target_point=[240.0, 140.0], **style)
    assert _screen_svg_mismatch(doc) <= 2
    # 黒の 50% は 127〜128。重なりを 2 回塗ると 64 前後になる。
    screen = _pixels(render_artboard_image(doc, transparent=False))
    assert int((screen.max(axis=-1) < 100).sum()) == 0
    assert int((screen.max(axis=-1) < 160).sum()) > 200  # 実際に描いている


# -- T 字と接続先の輪郭の隙間は線が太くても残る ------------------------------


@pytest.mark.parametrize("width", [2.0, 4.0, 6.0])
def test_bar_keeps_a_gap_from_a_stroked_box_at_the_default_size(qapp: Any, width: float) -> None:
    doc = Document(artboard=Artboard(width_px=400, height_px=120))
    style: dict[str, Any] = {"fill": "#FFFFFF", "stroke": "#000000", "stroke_width": width}
    a = _add(doc, "rect", x=20, y=30, width=90, height=60, **style)
    b = _add(doc, "rect", x=290, y=30, width=90, height=60, **style)
    _add(
        doc,
        "connector",
        source_id=a.id,
        target_id=b.id,
        source_anchor="right",
        target_anchor="left",
        arrow_end="bar",
        stroke_width=width,
    )
    image = render_artboard_image(doc, transparent=False)
    scale = image.width() / 400.0
    # 棒の端の高さ（軸から 4px 上）を横になぞる: 棒（黒）→ 隙間（白）→ 箱の輪郭（黒）。
    y = int((60.0 - 4.0) * scale)
    xs = np.arange(266.0, 290.0, 0.25)  # 290 は箱の輪郭線の中心
    row = [image.pixelColor(int(x * scale), y).lightness() < 128 for x in xs]
    runs = [row[0]] + [b for a, b in zip(row, row[1:], strict=False) if a != b]
    assert runs[-3:] == [True, False, True], runs
    gap = sum(1 for dark in row[row.index(True) :] if not dark) * 0.25
    assert gap >= 4.0, gap  # 0.4 * 既定の size 12 = 4.8


# -- 描いたインクは全部掴める ------------------------------------------------

_PATHS: list[tuple[str, dict[str, Any]]] = [
    ("arrow", {"p1": [60.0, 100.0], "p2": [240.0, 130.0]}),
    ("connector", {"source_point": [60.0, 60.0], "target_point": [240.0, 160.0]}),
    ("connector", {"source_point": [100.0, 80.0], "target_point": [140.0, 110.0]}),
]


@pytest.mark.parametrize("width", [3.0, 12.0, 20.0])
@pytest.mark.parametrize("head", ["none", "triangle", "open", "circle", "bar"])
@pytest.mark.parametrize(("type_name", "ends"), _PATHS, ids=["line", "elbow", "short"])
def test_every_painted_pixel_is_inside_shape(
    qapp: Any, type_name: str, ends: dict[str, Any], head: str, width: float
) -> None:
    scene = _scene()
    obj = _add(
        scene.document,
        type_name,
        arrow_start=head,
        arrow_end=head,
        arrow_size=30.0,
        stroke="#000000",
        stroke_width=width,
        **ends,
    )
    item = scene.item_for(obj)
    image = QImage(300, 220, QImage.Format.Format_ARGB32)
    image.fill(QColor("#FFFFFF"))
    painter = QPainter(image)
    rect = QRectF(0, 0, 300, 220)
    scene.render(painter, rect, rect)
    painter.end()

    shape = item.shape()
    ys, xs = np.nonzero(_pixels(image)[..., 0] < 64)
    assert len(xs) > 0
    missed = [
        (int(x), int(y))
        for x, y in zip(xs, ys, strict=True)
        if not shape.contains(QPointF(x + 0.5, y + 0.5))
    ]
    assert missed == []
    assert math.isfinite(shape.boundingRect().width())


# -- apply_style の corner_radius -------------------------------------------


def test_apply_style_from_connector_keeps_rect_corner_radius(qapp: Any) -> None:
    from app.agent.api import AgentAPI
    from app.ui.main_window import MainWindow

    window = MainWindow()
    api = AgentAPI(window)
    created = api.create_objects(
        [
            {"type": "rect", "x": 0, "y": 0, "width": 50, "height": 40, "corner_radius": 12},
            {"type": "rect", "x": 100, "y": 0, "width": 50, "height": 40},
        ],
    )["created"]
    a, b = (c["id"] for c in created)
    cid = api.connect_objects([{"source_id": a, "target_id": b}])["created"][0]["id"]
    rect = api._document.object_by_id(a)

    result = api.apply_style(ids=[a], from_id=cid)
    assert rect.corner_radius == 12.0
    assert result["styled"][0]["skipped"] == [
        "arrow_end",
        "arrow_size",
        "arrow_start",
        "corner_radius",
        "label_background",
        "label_bold",
        "label_color",
        "label_font_family",
        "label_font_size",
        "label_italic",
    ]
    # 明示の束はそのまま配る。
    api.apply_style(ids=[a, cid], style={"corner_radius": 8.0})
    assert rect.corner_radius == 8.0
