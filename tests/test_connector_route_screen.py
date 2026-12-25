"""画面（`ConnectorItem`）の経路が `connector_route` と一致することを固定する。

期待値はモデルから `connector_route` を直接呼んで作る（書き出し側の実装には依存しない）。
"""

from __future__ import annotations

from typing import Any

import pytest
from PySide6.QtCore import QRectF

from app.commands.commands import AddObjectCommand, SetGeometryCommand
from app.graphics.avoid import collect_obstacles
from app.graphics.routing import anchor_set_for_object, connector_route
from app.model.objects import ConnectorObject, RectObject
from app.ui.main_window import MainWindow


@pytest.fixture
def window(qapp: Any) -> Any:
    import shiboken6

    w = MainWindow()
    yield w
    if shiboken6.isValid(w):
        w.close()


def _add_rect(
    window: Any, x: float, y: float, w: float = 100.0, h: float = 60.0, **kwargs: Any
) -> RectObject:
    document = window.scene.document
    rect = RectObject(id=document.new_id(), x=x, y=y, width=w, height=h, **kwargs)
    window.undo_stack.push(AddObjectCommand(document, rect))
    return rect


def _add_connector(window: Any, **kwargs: Any) -> ConnectorObject:
    document = window.scene.document
    conn = ConnectorObject(id=document.new_id(), **kwargs)
    window.undo_stack.push(AddObjectCommand(document, conn))
    return conn


def _expected(window: Any, conn: ConnectorObject) -> list[tuple[float, float]]:
    document = window.scene.document
    sets = [
        anchor_set_for_object(
            None if oid is None else document.object_by_id(oid),
            document,
        )
        for oid in (conn.source_id, conn.target_id)
    ]
    return connector_route(conn, sets[0], sets[1], collect_obstacles(document, conn))


def _rounded(points: list[tuple[float, float]]) -> list[tuple[float, float]]:
    return [(round(x, 3), round(y, 3)) for x, y in points]


def _pair(window: Any, **kwargs: Any) -> tuple[RectObject, RectObject, ConnectorObject, Any]:
    a = _add_rect(window, 40.0, 60.0)
    b = _add_rect(window, 180.0, 170.0)
    conn = _add_connector(window, source_id=a.id, target_id=b.id, **kwargs)
    return a, b, conn, window.scene.item_for(conn)


@pytest.mark.parametrize(
    ("source_anchor", "target_anchor"),
    [
        ("right", "left"),
        ("bottom", "top"),
        ("right", "right"),
        ("left", "right"),
        ("top", "bottom"),
        ("br", "tl"),
        ("nearest", "nearest"),
        ("nearest", "right"),
        ("center", "nearest"),
    ],
)
def test_points_match_connector_route(window: Any, source_anchor: str, target_anchor: str) -> None:
    _a, _b, conn, item = _pair(window, source_anchor=source_anchor, target_anchor=target_anchor)
    assert item._points == _expected(window, conn)


def test_points_match_with_rotation_and_obstacle(window: Any, qapp: Any) -> None:
    a = _add_rect(window, 40.0, 60.0, rotation=25.0)
    b = _add_rect(window, 400.0, 70.0)
    conn = _add_connector(window, source_id=a.id, target_id=b.id, source_anchor="nearest")
    _add_rect(window, 220.0, 40.0, 60.0, 140.0)  # 間の障害物
    qapp.processEvents()  # 経路の引き直しは次のイベントループ
    assert window.scene.item_for(conn)._points == _expected(window, conn)


def test_endpoint_handles_sit_on_resolved_ends(window: Any) -> None:
    _a, _b, _conn, item = _pair(window, source_anchor="nearest", target_anchor="nearest")
    item.setSelected(True)
    handles = item._handles
    for which, point in (("source", item._points[0]), ("target", item._points[-1])):
        pos = handles._endpoint_handles[which].pos()
        assert (pos.x(), pos.y()) == pytest.approx(point)


def test_anchor_dots_follow_resolved_nearest_end(window: Any) -> None:
    _a, _b, _conn, item = _pair(window, source_anchor="nearest", target_anchor="nearest")
    item.setSelected(True)
    dots = item._handles._anchor_dots
    # この配置は縦のすき間が広いので、始点は下辺の中点に解決される。
    pos = dots["anchor:source:bottom"].pos()
    assert (pos.x(), pos.y()) == pytest.approx(item._points[0])
    highlighted = [role for role, dot in dots.items() if dot._brush_color == dot._pen_color]
    assert sorted(highlighted) == ["anchor:source:nearest", "anchor:target:nearest"]


@pytest.mark.parametrize("source_anchor", ["nearest", "right"])
@pytest.mark.parametrize("anchor", ["top", "left", "center"])
def test_snap_preview_equals_release(
    window: Any, qapp: Any, source_anchor: str, anchor: str
) -> None:
    """吸着中のプレビューは release 後と同じ（外れる旧接続先は障害物になる）。"""
    a = _add_rect(window, 40.0, 60.0)
    old = _add_rect(window, 220.0, 40.0, 60.0, 140.0)  # 旧接続先（新しい経路の途中にある）
    new = _add_rect(window, 400.0, 70.0)
    conn = _add_connector(window, source_id=a.id, target_id=old.id, source_anchor=source_anchor)
    item = window.scene.item_for(conn)
    item.setSelected(True)
    point = anchor_set_for_object(new, window.scene.document)[anchor]

    item.drag_endpoint("target", (point[0] + 1.0, point[1] + 1.0))
    preview = list(item._points)
    assert conn.target_id == old.id  # プレビュー中はモデルを書かない
    item.commit_endpoint_drop("target", preview[-1])
    qapp.processEvents()

    assert (conn.target_id, conn.target_anchor) == (new.id, anchor)
    assert item._points == preview
    assert preview == _expected(window, conn)


@pytest.mark.parametrize("source_anchor", ["nearest", "right"])
@pytest.mark.parametrize("anchor", ["top", "left"])
def test_snap_preview_equals_release_on_rotated_box(
    window: Any, qapp: Any, source_anchor: str, anchor: str
) -> None:
    """回転した箱へ吸着しているときも、プレビューは release 後と同じ。"""
    a = _add_rect(window, 40.0, 60.0)
    new = _add_rect(window, 400.0, 200.0, rotation=30.0)
    conn = _add_connector(
        window, source_id=a.id, target_point=[300.0, 40.0], source_anchor=source_anchor
    )
    item = window.scene.item_for(conn)
    item.setSelected(True)
    point = anchor_set_for_object(new, window.scene.document)[anchor]

    item.drag_endpoint("target", (point[0] + 1.0, point[1] + 1.0))
    preview = list(item._points)
    item.commit_endpoint_drop("target", preview[-1])
    qapp.processEvents()

    assert (conn.target_id, conn.target_anchor) == (new.id, anchor)
    assert item._points == preview == _expected(window, conn)


def test_free_drag_preview_equals_release(window: Any, qapp: Any) -> None:
    _a, b, conn, item = _pair(window, source_anchor="nearest", target_anchor="left")
    item.setSelected(True)
    item.drag_endpoint("target", (500.0, 300.0))
    preview = list(item._points)
    item.commit_endpoint_drop("target", preview[-1])
    qapp.processEvents()
    assert conn.target_id is None
    assert item._points == preview == _expected(window, conn)


@pytest.mark.parametrize("anchor", ["nearest", "left"])
def test_target_drag_equals_drop(window: Any, qapp: Any, anchor: str) -> None:
    _a, b, conn, item = _pair(window, source_anchor="nearest", target_anchor=anchor)
    box_item = window.scene.item_for(b)
    before = list(item._points)

    box_item.setPos(box_item.pos().x() + 150.0, box_item.pos().y() - 100.0)
    live = list(item._points)
    assert live != before
    assert conn.target_id == b.id and b.x == 180.0  # モデルは未確定

    old = {"x": b.x, "y": b.y}
    window.undo_stack.push(
        SetGeometryCommand(window.scene.document, b, {"x": 330.0, "y": 70.0}, old)
    )
    qapp.processEvents()
    assert item._points == live == _expected(window, conn)


@pytest.mark.parametrize("source_anchor", ["nearest", "right"])
@pytest.mark.parametrize("anchor", ["nearest", "left"])
def test_delete_target_keeps_frozen_end_and_undo_restores(
    window: Any, qapp: Any, source_anchor: str, anchor: str
) -> None:
    _a, b, conn, item = _pair(window, source_anchor=source_anchor, target_anchor=anchor)
    before = list(item._points)

    window._edit.delete_objects([b])
    qapp.processEvents()
    assert conn.target_id is None
    assert tuple(conn.target_point) == before[-1]
    assert item._points[-1] == before[-1]
    assert item._points == _expected(window, conn)
    after = list(item._points)

    window.undo_stack.undo()
    qapp.processEvents()
    assert window.scene.item_for(conn)._points == before
    window.undo_stack.redo()
    qapp.processEvents()
    assert window.scene.item_for(conn)._points == after


def test_route_change_keeps_scene_index_valid(window: Any, qapp: Any) -> None:
    """経路（＝矩形）が大きく変わった後で削除しても、BSP に古い参照が残らない。"""
    _a, b, conn, item = _pair(window, source_anchor="nearest", target_anchor="nearest")
    item.setSelected(True)
    everywhere = QRectF(-2000.0, -2000.0, 6000.0, 6000.0)
    window.scene.items(everywhere)  # 現在の矩形で索引に登録させる
    for x, y in ((900.0, 700.0), (-500.0, -300.0), (40.0, 200.0)):
        window.undo_stack.push(
            SetGeometryCommand(window.scene.document, b, {"x": x, "y": y}, {"x": b.x, "y": b.y})
        )
        qapp.processEvents()
        window.scene.items(everywhere)
    window._edit.delete_objects([conn])
    qapp.processEvents()
    for dx in range(-600, 1100, 100):
        window.scene.items(QRectF(float(dx), -400.0, 120.0, 1200.0))


def _blocked_pipeline(window: Any) -> tuple[list[RectObject], ConnectorObject, Any]:
    """横一列 6 個で、戻り線 5→1 の既定の組がふさがれて選び直される配置。"""
    rects = [_add_rect(window, 30.0 + i * 200.0, 120.0, 130.0) for i in range(6)]
    conn = _add_connector(
        window,
        source_id=rects[5].id,
        target_id=rects[1].id,
        source_anchor="nearest",
        target_anchor="nearest",
    )
    return rects, conn, window.scene.item_for(conn)


def test_box_drag_equals_drop_when_the_sides_are_reselected(window: Any, qapp: Any) -> None:
    rects, conn, item = _blocked_pipeline(window)
    qapp.processEvents()
    moved = rects[5]
    before = list(item._points)
    assert before[0] == (moved.x + 65.0, moved.y)  # 上辺（選び直した組）

    box_item = window.scene.item_for(moved)
    box_item.setPos(box_item.pos().x() + 20.0, box_item.pos().y() + 10.0)
    live = list(item._points)
    assert live != before and moved.x == 1030.0  # モデルは未確定

    window.undo_stack.push(
        SetGeometryCommand(
            window.scene.document, moved, {"x": 1050.0, "y": 130.0}, {"x": 1030.0, "y": 120.0}
        )
    )
    qapp.processEvents()
    assert item._points == live == _expected(window, conn)


def test_endpoint_drag_from_reselected_sides_equals_release(window: Any, qapp: Any) -> None:
    rects, conn, item = _blocked_pipeline(window)
    qapp.processEvents()
    item.setSelected(True)
    item.drag_endpoint("target", (500.0, 320.0))
    preview = list(item._points)
    item.commit_endpoint_drop("target", preview[-1])
    qapp.processEvents()
    assert conn.target_id is None
    assert item._points == preview == _expected(window, conn)
