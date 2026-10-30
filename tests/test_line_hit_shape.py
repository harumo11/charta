"""line / arrow / connector の当たり判定（要望3・修正B、2026-10-30）。

当たり判定 = 実際に描かれるインク ± 画面 4px。旧実装は幅 `max(stroke_width, 8) +
arrow_size`（既定 20px）の帯を全長に掛け、SquareCap で両端の先へ約 10px はみ出していた。
"""

from __future__ import annotations

from typing import Any

import pytest
import shiboken6
from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import QPainterPath
from PySide6.QtTest import QTest

from app.commands.commands import AddObjectCommand
from app.model.document import Document
from app.model.objects import ConnectorObject, LineObject, RectObject
from app.scene.hit import topmost_item_at
from app.scene.items.connector_item import ConnectorItem
from app.scene.items.line_hit import LINE_HIT_TOLERANCE_SCREEN_PX
from app.scene.items.shape_item import LineItem
from app.ui.main_window import MainWindow

LEFT = Qt.MouseButton.LeftButton


@pytest.fixture
def window(qapp: Any) -> Any:
    w = MainWindow()
    w.resize(1400, 900)
    w.show()
    QTest.qWait(30)
    w._replace_document(Document())
    yield w
    if shiboken6.isValid(w):
        w.close()


def _zoom(w: Any, z: float, center: tuple[float, float] = (500.0, 500.0)) -> None:
    w.view._apply_zoom_factor(z / w.view.transform().m11())
    w.view.centerOn(QPointF(*center))
    QTest.qWait(0)


def _arrow(w: Any, name: str, p1: list[float], p2: list[float], **kw: Any) -> LineObject:
    d = w.scene.document
    kw.setdefault("arrow_end", "triangle")
    o = LineObject(id=d.new_id(), type="arrow", name=name, p1=p1, p2=p2, **kw)
    w.undo_stack.push(AddObjectCommand(d, o))
    return o


def test_default_arrow_shape_hugs_ink_at_zoom_1(window: Any) -> None:
    """既定矢印（stroke 2, triangle, size 12）・ズーム 1.0。"""
    w = window
    a = _arrow(w, "A", [400.0, 500.0], [600.0, 500.0])
    _zoom(w, 1.0)
    shape = w.scene.item_for(a).shape()
    # 軸から垂直に: 3px はヒット、5px（tol 4 + 半幅 1 の外）はヒットしない。
    assert shape.contains(QPointF(480, 503))
    assert shape.contains(QPointF(480, 497))
    assert not shape.contains(QPointF(480, 506))
    assert not shape.contains(QPointF(480, 494))
    # 矢じりの先端から先 5px はヒットしない（旧実装は SquareCap で 10px 先までヒット）。
    assert not shape.contains(QPointF(605, 500))
    assert shape.contains(QPointF(603, 500)), "先端の近傍 3px は掴める"
    # 尾（矢じり無しの端）は tol だけ先まで掴めてよいが、それ以上は掴めない。
    assert shape.contains(QPointF(397, 500))
    assert not shape.contains(QPointF(394, 500))
    # 矢じりの上（軸より太い部分）はヒットする。
    assert shape.contains(QPointF(592, 500 + 3))


def test_tolerance_is_screen_px(window: Any) -> None:
    """ズーム 0.5 では許容がシーン 8px（画面 4px）、ズーム 2.0 では 2px になる。"""
    w = window
    a = _arrow(w, "A", [400.0, 500.0], [600.0, 500.0])
    _zoom(w, 0.5)
    shape = w.scene.item_for(a).shape()
    assert LINE_HIT_TOLERANCE_SCREEN_PX == 4.0
    assert shape.contains(QPointF(480, 500 + 8))  # 半幅 1 + tol 8 = 9 の内側
    assert shape.contains(QPointF(480, 500 + 7))
    assert not shape.contains(QPointF(480, 500 + 11))
    _zoom(w, 2.0)
    shape = w.scene.item_for(a).shape()
    assert shape.contains(QPointF(480, 500 + 2.5))
    assert not shape.contains(QPointF(480, 500 + 4))


def test_chain_junction_belongs_to_a_8px_inside(window: Any) -> None:
    """A.p2 == B.p1 の水平チェーン（何も選択していない）。A 側へ 8 シーン px 入った点は
    A が取れる（修正前は B の全長 20px 帯に覆われて B だった）。"""
    w = window
    a = _arrow(w, "A", [400.0, 500.0], [600.0, 500.0])
    b = _arrow(w, "B", [600.0, 500.0], [800.0, 500.0])  # 上
    _zoom(w, 1.0)
    w.scene.clearSelection()
    assert topmost_item_at(w.scene, QPointF(592, 500), button=LEFT) is w.scene.item_for(a)
    assert topmost_item_at(w.scene, QPointF(608, 500), button=LEFT) is w.scene.item_for(b)


def test_chain_junction_reverse_order(window: Any) -> None:
    w = window
    b = _arrow(w, "B", [600.0, 500.0], [800.0, 500.0])  # 下
    a = _arrow(w, "A", [400.0, 500.0], [600.0, 500.0])  # 上
    _zoom(w, 1.0)
    w.scene.clearSelection()
    assert topmost_item_at(w.scene, QPointF(608, 500), button=LEFT) is w.scene.item_for(b)
    assert topmost_item_at(w.scene, QPointF(592, 500), button=LEFT) is w.scene.item_for(a)


def test_connector_shape_hugs_ink(window: Any) -> None:
    w = window
    d = w.scene.document
    r1 = RectObject(id=d.new_id(), name="R1", x=0, y=0, width=100, height=100)
    r2 = RectObject(id=d.new_id(), name="R2", x=400, y=0, width=100, height=100)
    w.undo_stack.push(AddObjectCommand(d, r1))
    w.undo_stack.push(AddObjectCommand(d, r2))
    c = ConnectorObject(
        id=d.new_id(),
        name="C",
        source_id=r1.id,
        target_id=r2.id,
        source_anchor="right",
        target_anchor="left",
        routing="straight",
        arrow_end="triangle",
    )
    w.undo_stack.push(AddObjectCommand(d, c))
    _zoom(w, 1.0, center=(250.0, 50.0))
    item = w.scene.item_for(c)
    assert isinstance(item, ConnectorItem)
    shape = item.shape()
    # 水平のコネクタ (100,50)->(400,50)
    assert shape.contains(QPointF(250, 50 + 3))
    assert not shape.contains(QPointF(250, 50 + 8))
    assert not shape.contains(QPointF(406, 50)), "矢じりの先端から先 5px 超はヒットしない"
    assert shape.contains(QPointF(250, 50))
    # ズーム 0.5 では許容 8px
    _zoom(w, 0.5, center=(250.0, 50.0))
    shape = item.shape()
    assert shape.contains(QPointF(250, 50 + 7))
    assert not shape.contains(QPointF(250, 50 + 12))


@pytest.mark.parametrize("zoom", [0.1, 0.548, 1.0, 8.0])
def test_bounding_rect_contains_shape(window: Any, zoom: float) -> None:
    w = window
    d = w.scene.document
    kinds = [
        _arrow(w, "A", [400.0, 500.0], [600.0, 500.0]),
        _arrow(w, "B", [100.0, 100.0], [300.0, 260.0], arrow_start="circle", arrow_end="open"),
        _arrow(w, "C", [700.0, 100.0], [700.0, 400.0], arrow_end="triangle", arrow_size=40.0),
        _arrow(w, "D", [50.0, 700.0], [80.0, 650.0], arrow_end="none", stroke_width=8.0),
    ]
    r1 = RectObject(id=d.new_id(), x=0, y=0, width=50, height=50)
    r2 = RectObject(id=d.new_id(), x=300, y=0, width=50, height=50)
    w.undo_stack.push(AddObjectCommand(d, r1))
    w.undo_stack.push(AddObjectCommand(d, r2))
    conn = ConnectorObject(
        id=d.new_id(), source_id=r1.id, target_id=r2.id, routing="orthogonal", arrow_end="triangle"
    )
    w.undo_stack.push(AddObjectCommand(d, conn))
    _zoom(w, zoom)
    for obj in [*kinds, conn]:
        item = w.scene.item_for(obj)
        bound = item.boundingRect()
        sb = item.shape().boundingRect()
        assert bound.contains(sb.adjusted(0.01, 0.01, -0.01, -0.01)), (obj.name, zoom, bound, sb)


def test_zoom_change_refreshes_shape_for_hit_testing(window: Any) -> None:
    """ズームを変えると shape が変わるので、view 経由のヒットも新しい許容幅に従う。"""
    w = window
    a = _arrow(w, "A", [400.0, 500.0], [600.0, 500.0])
    _zoom(w, 1.0)
    w.scene.clearSelection()
    p = QPointF(480, 500 + 7)  # ズーム 1.0 では範囲外、ズーム 0.5（許容 8px）では範囲内
    assert topmost_item_at(w.scene, p, button=LEFT) is None
    _zoom(w, 0.5)
    assert topmost_item_at(w.scene, p, button=LEFT) is w.scene.item_for(a)
    _zoom(w, 1.0)
    assert topmost_item_at(w.scene, p, button=LEFT) is None


def test_rubber_band_still_selects_by_enclosing(window: Any) -> None:
    """ラバーバンド選択（IntersectsItemShape）は囲めば従来どおり選べる。"""
    w = window
    a = _arrow(w, "A", [400.0, 500.0], [600.0, 500.0])
    _zoom(w, 1.0)
    w.scene.clearSelection()
    area = QPainterPath()
    area.addRect(350, 450, 300, 100)
    w.scene.setSelectionArea(
        area, Qt.ItemSelectionOperation.ReplaceSelection, Qt.ItemSelectionMode.IntersectsItemShape
    )
    assert [o.id for o in w.scene.selected_objects()] == [a.id]
    # 交差するだけでも選べる
    w.scene.clearSelection()
    area = QPainterPath()
    area.addRect(480, 480, 20, 40)
    w.scene.setSelectionArea(
        area, Qt.ItemSelectionOperation.ReplaceSelection, Qt.ItemSelectionMode.IntersectsItemShape
    )
    assert [o.id for o in w.scene.selected_objects()] == [a.id]


def test_zero_length_and_zero_width_remain_selectable(qapp: Any) -> None:
    o = LineObject(id=1, type="line", p1=[10.0, 10.0], p2=[10.0, 10.0], arrow_end="none")
    assert LineItem(o).shape().contains(QPointF(10, 10))
    o2 = LineObject(
        id=2, type="line", p1=[0.0, 0.0], p2=[100.0, 0.0], stroke_width=0.0, arrow_end="none"
    )
    assert LineItem(o2).shape().contains(QPointF(50, 2))


def test_item_without_view_uses_tolerance_4(qapp: Any) -> None:
    """シーン/ビューが無いときの許容は画面 px をそのままシーン距離にした 4.0。"""
    o = LineObject(id=1, type="arrow", p1=[400.0, 500.0], p2=[600.0, 500.0], arrow_end="triangle")
    shape = LineItem(o).shape()
    assert shape.contains(QPointF(480, 503))
    assert not shape.contains(QPointF(480, 506))


# ---------------------------------------------------------------------------
# レビュー所見 S3-1 / S3-2（2026-10-30）
# ---------------------------------------------------------------------------
def test_selected_region_of_line_and_connector_is_zoom_independent(window: Any) -> None:
    """S3-1: 当たり判定の許容幅（画面 px）を `ink_rect()` に混ぜない。

    混ぜると「選択範囲を画像としてコピー」の切り出しが表示ズームで変わる。
    """
    w = window
    a = _arrow(w, "A", [400.0, 400.0], [600.0, 400.0])
    d = w.scene.document
    r1 = RectObject(
        id=d.new_id(), type="rect", name="R1", x=100.0, y=700.0, width=40.0, height=40.0
    )
    r2 = RectObject(
        id=d.new_id(), type="rect", name="R2", x=400.0, y=700.0, width=40.0, height=40.0
    )
    w.undo_stack.push(AddObjectCommand(d, r1))
    w.undo_stack.push(AddObjectCommand(d, r2))
    c = ConnectorObject(
        id=d.new_id(), type="connector", name="C", source_id=r1.id, target_id=r2.id,
        source_anchor="right", target_anchor="left", routing="straight",
    )  # fmt: skip
    w.undo_stack.push(AddObjectCommand(d, c))
    for obj in (a, c):
        w.scene.clearSelection()
        w.scene.item_for(obj).setSelected(True)
        regions = []
        for z in (2.0, 1.0, 0.25, 0.1):
            _zoom(w, z)
            reg = w._export.selected_region()
            regions.append((reg.x(), reg.y(), reg.width(), reg.height()))
        assert len(set(regions)) == 1, regions


def _inked_pixels_outside_shape(item: Any) -> int:
    from PySide6.QtGui import QColor, QImage, QPainter

    w, h = 400, 300
    img = QImage(w, h, QImage.Format.Format_ARGB32)
    img.fill(QColor(0, 0, 0, 0))
    p = QPainter(img)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, False)
    item.paint(p, None, None)
    p.end()
    shape = item.shape()
    return sum(
        1
        for y in range(h)
        for x in range(w)
        if img.pixelColor(x, y).alpha() > 0 and not shape.contains(QPointF(x + 0.5, y + 0.5))
    )


@pytest.mark.parametrize(
    "kw",
    [
        ("line", "none", 20.0, [50.0, 150.0], [300.0, 150.0]),
        ("arrow", "triangle", 20.0, [50.0, 150.0], [300.0, 150.0]),
        ("arrow", "triangle", 16.0, [50.0, 50.0], [300.0, 250.0]),
        ("arrow", "open", 8.0, [50.0, 150.0], [300.0, 150.0]),
    ],
)  # fmt: skip
def test_line_shape_covers_every_inked_pixel(window: Any, kw: tuple) -> None:
    """S3-2: 描画は Qt 既定の SquareCap。FlatCap で shape を作ると太い線の端が掴めない。"""
    w = window
    d = w.scene.document
    typ, head, sw, p1, p2 = kw
    o = LineObject(id=d.new_id(), type=typ, name="L", arrow_end=head, stroke_width=sw, p1=p1, p2=p2)
    w.undo_stack.push(AddObjectCommand(d, o))
    _zoom(w, 1.0)
    assert _inked_pixels_outside_shape(w.scene.item_for(o)) == 0


def test_connector_shape_covers_every_inked_pixel(window: Any) -> None:
    w = window
    d = w.scene.document
    c = ConnectorObject(
        id=d.new_id(), type="connector", name="C", source_point=[50.0, 150.0],
        target_point=[300.0, 150.0], routing="straight", stroke_width=12.0,
    )  # fmt: skip
    w.undo_stack.push(AddObjectCommand(d, c))
    _zoom(w, 1.0)
    assert _inked_pixels_outside_shape(w.scene.item_for(c)) == 0
