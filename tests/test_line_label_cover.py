"""選択中の線のラベルの上に重なる手前のオブジェクト。掴み用 item は線の z 順に従う。"""

from __future__ import annotations

import math
import random
import time
from typing import Any

import pytest
from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from app.commands.commands import AddObjectCommand, ReorderCommand
from app.model.objects import (
    CurveObject,
    FreehandObject,
    RectObject,
    TextObject,
    new_object,
)
from tests import test_line_label_handle as handle_tests
from tests.test_line_label_drag import (
    CTRL,
    SHIFT,
    _double_click,
    _drag,
    _event,
    _press,
    _release,
    _selected,
)
from tests.test_line_label_handle import LEFT, LINE_TYPES, MOVE, NOB, _add, _label_handles, _vp

win = handle_tests.win  # fixture
# ラベルの中心は (400, 260)。


def _front(w: Any, cls: Any = RectObject, **kw: Any) -> tuple[Any, Any]:
    d = w.scene.document
    geom = {"x": 390.0, "y": 250.0, "width": 40.0, "height": 40.0, **kw}
    obj = cls(id=d.new_id(), **geom)
    w.undo_stack.push(AddObjectCommand(d, obj))
    QTest.qWait(1)
    return obj, w.scene.item_for(obj)


def _setup(w: Any, type_name: str = "arrow", cls: Any = RectObject, **kw: Any):
    line, line_item = _add(w, type_name, label="activates", label_offset=[0.0, -40.0])
    front, front_item = _front(w, cls, **kw)
    w.scene.select_exactly([line])
    QTest.qWait(1)
    return line, line_item, front, front_item


def _shown(item: Any) -> tuple[float, float]:
    return item.pos().x(), item.pos().y()


@pytest.mark.parametrize("type_name", LINE_TYPES)
def test_click_and_drag_go_to_the_front_object(win: Any, type_name: str) -> None:
    w = win
    line, line_item, rect, rect_item = _setup(w, type_name)
    p = _vp(w, 410, 265)
    assert w._topmost_object_at(w.view.mapToScene(p)) is rect
    _drag(w, p, 40, 60)
    assert _selected(w) == [rect.id]
    assert (rect.x, rect.y) != (390.0, 250.0) and _shown(rect_item) == (rect.x, rect.y)
    assert line.label_position == 0.5 and line.label_offset == [0.0, -40.0]


@pytest.mark.parametrize("how", ["shift", "ctrl", "space"])
def test_modified_drag_keeps_screen_and_model_together(win: Any, how: str) -> None:
    w = win
    line, line_item, rect, rect_item = _setup(w)
    p = _vp(w, 410, 265)
    mods = {"shift": SHIFT, "ctrl": CTRL}.get(how, Qt.KeyboardModifier.NoModifier)
    if how == "space":
        QTest.keyPress(w.view, Qt.Key.Key_Space)
    _drag(w, p, 60, 80, mods)
    if how == "space":
        QTest.keyRelease(w.view, Qt.Key.Key_Space)
    assert _shown(rect_item) == (rect.x, rect.y)
    assert line.label_offset == [0.0, -40.0]


@pytest.mark.parametrize("mods", [SHIFT, CTRL])
def test_modified_drag_around_the_edge_of_a_front_object(win: Any, mods: Any) -> None:
    """1px の矩形ピックが掴み用 item と手前の図形の両方に当たる境界を通す。"""
    w = win
    line, line_item, rect, rect_item = _setup(w)
    for d in range(-4, 5):
        w.scene.select_exactly([line])
        QTest.qWait(1)
        _drag(w, _vp(w, 390, 265) + QPoint(d, 0), 30, 50, mods)
        assert _shown(rect_item) == (rect.x, rect.y), d


def test_double_click_on_a_front_text_edits_the_text(win: Any) -> None:
    w = win
    line, line_item, text, text_item = _setup(
        w, cls=TextObject, text="front", font_size=24.0, width=80.0, height=40.0
    )
    w.activateWindow()
    asked: list[Any] = []
    w.scene.label_edit_requested.connect(asked.append)
    _double_click(w, _vp(w, 410, 265))
    assert asked == [] and w.scene.active_text_edit_item() is text_item
    QTest.keyClick(w.view, Qt.Key.Key_Escape)


def test_the_uncovered_part_of_the_label_is_still_grabbable(win: Any) -> None:
    w = win
    line, line_item, rect, rect_item = _setup(w)
    rect_box = line_item.label_rect()
    p = _vp(w, rect_box.left() + 3, rect_box.center().y())
    _drag(w, p, 0, -50)
    assert line.label_offset[1] < -80.0 and (rect.x, rect.y) == (390.0, 250.0)


def test_unfilled_front_rect_does_not_cover_the_label(win: Any) -> None:
    w = win
    line, line_item, rect, rect_item = _setup(
        w, x=300.0, y=200.0, width=200.0, height=200.0, fill=None, stroke="#000000"
    )
    _drag(w, _vp(w, 400, 260), 0, -30)
    assert line.label_offset[1] == pytest.approx(-70.0, abs=1.0)
    assert (rect.x, rect.y) == (300.0, 200.0)


def test_fully_covered_label_is_not_on_top_and_its_frame_is_not_drawn(win: Any) -> None:
    w = win
    line, line_item, rect, rect_item = _setup(w, x=300.0, y=220.0, width=200.0, height=60.0)
    (handle,) = _label_handles(w, line_item)
    box = line_item.label_rect()
    for x, y in ((box.center().x(), box.center().y()), (box.left(), box.top())):
        assert w.view.items(_vp(w, x, y))[0] is rect_item
    image = w.view.viewport().grab().toImage()
    edge = _vp(w, box.left(), box.center().y())
    fill = image.pixelColor(_vp(w, 320, 240))
    assert all(image.pixelColor(edge + QPoint(d, 0)) == fill for d in (-1, 0, 1))


def test_lost_release_after_a_press_beside_a_front_object(win: Any) -> None:
    w = win
    line, line_item, rect, rect_item = _setup(w)
    box = line_item.label_rect()
    p = _vp(w, box.left() + 3, box.center().y())
    _press(w, p)
    _event(w, MOVE, p + QPoint(0, -50), NOB, LEFT)
    _event(w, MOVE, p, NOB, NOB)
    QApplication.processEvents()
    assert line_item.live_label() == (None, None) and w.scene.active_handle_owner is None
    _release(w, p)
    assert not w.tool_manager.is_interacting()


@pytest.mark.parametrize("how", ["exactly", "one_item"])
def test_selecting_a_group_emits_selection_changed_once(win: Any, how: str) -> None:
    from app.commands.commands import GroupCommand

    w = win
    d = w.scene.document
    objs = [_add(w, "line", ends=([200.0, y], [600.0, y]))[0] for y in (200.0, 250.0, 300.0)]
    w.undo_stack.push(GroupCommand(d, objs, d.new_id()))
    w.scene.clearSelection()
    QTest.qWait(1)
    count: list[int] = []

    def record() -> None:
        count.append(len(w.scene.selectedItems()))

    w.scene.selectionChanged.connect(record)
    if how == "exactly":
        w.scene.select_exactly(objs)
    else:
        w.scene.item_for(objs[0]).setSelected(True)
    w.scene.selectionChanged.disconnect(record)  # 後始末の選択解除で呼ばせない
    assert count == [3]
    assert _selected(w) == sorted(o.id for o in objs)


def _hover(w: Any, p: QPoint) -> Qt.CursorShape:
    _event(w, MOVE, p, NOB, NOB)
    return w.view.viewport().cursor().shape()


def test_move_cursor_only_where_the_label_can_be_grabbed(win: Any) -> None:
    w = win
    line, line_item, rect, rect_item = _setup(w)
    box = line_item.label_rect()
    free = _vp(w, box.left() + 3, box.center().y())
    covered = _vp(w, 410, 265)
    size_all = Qt.CursorShape.SizeAllCursor
    assert _hover(w, covered) != size_all
    assert _hover(w, free) == size_all
    assert _hover(w, covered) != size_all
    assert _hover(w, free) == size_all


def test_grab_item_follows_the_line_in_the_z_order(win: Any) -> None:
    w = win
    line, line_item, rect, rect_item = _setup(w)
    p = _vp(w, 410, 265)
    (handle,) = _label_handles(w, line_item)
    assert w.view.items(p)[0] is rect_item
    w.bring_to_front()
    QTest.qWait(1)
    assert line_item.zValue() > rect_item.zValue()
    assert w.view.items(p)[0] is handle
    w.send_to_back()
    QTest.qWait(1)
    assert w.view.items(p)[0] is rect_item


@pytest.mark.parametrize("type_name", LINE_TYPES)
def test_grab_item_follows_when_another_object_shifts_the_line(win: Any, type_name: str) -> None:
    """線の添字が別のオブジェクトの並べ替えで変わっても、掴み用 item は線のすぐ上に残る。"""
    w = win
    d = w.scene.document
    below, _ = _front(w, x=600.0, y=500.0)
    line, line_item = _add(w, type_name, label="activates", label_offset=[0.0, -40.0])
    (handle,) = _label_handles(w, line_item)
    # 下のオブジェクトを最前面へ送ると、線の z は 1 → 0 に下がる（逆で 1 に戻る）。
    for new, old in ((1, 0), (0, 1)):
        w.undo_stack.push(ReorderCommand(d, below, new, old))
        QTest.qWait(1)
        assert line_item.zValue() == d.index_of(line)
        assert line_item.zValue() < handle.zValue() < line_item.zValue() + 1
        offset = line.label_offset[1]
        box = line_item.label_rect()
        _drag(w, _vp(w, box.center().x(), box.center().y()), 0, -30)
        assert line.label_offset[1] == pytest.approx(offset - 30.0, abs=1.0)


def _slanted(w: Any, kind: str, a: tuple[float, float], b: tuple[float, float]) -> tuple[Any, Any]:
    d = w.scene.document
    if kind == "curve":
        x0, y0 = min(a[0], b[0]), min(a[1], b[1])
        width, height = abs(b[0] - a[0]), abs(b[1] - a[1])
        points = [[(a[0] - x0) / width, (a[1] - y0) / height], [0.5, 0.45]]
        points.append([(b[0] - x0) / width, (b[1] - y0) / height])
        obj: Any = CurveObject(id=d.new_id(), x=x0, y=y0, width=width, height=height, points=points)
    else:
        obj = new_object(kind, d.new_id(), p1=list(a), p2=list(b))
    w.undo_stack.push(AddObjectCommand(d, obj))
    QTest.qWait(1)
    return obj, w.scene.item_for(obj)


@pytest.mark.parametrize(
    ("kind", "a", "b"),
    [
        ("line", (455, 210), (385, 305)),
        ("line", (475, 310), (420, 210)),
        ("arrow", (445, 240), (395, 280)),
        ("curve", (455, 210), (385, 305)),
    ],
)
def test_slanted_front_line_is_never_overridden(win: Any, kind: str, a: Any, b: Any) -> None:
    w = win
    line, line_item = _add(w, "arrow", label="activates", label_offset=[0.0, -40.0])
    front, front_item = _slanted(w, kind, a, b)
    w.scene.select_exactly([line])
    QTest.qWait(1)
    (handle,) = _label_handles(w, line_item)
    box = line_item.label_rect()
    first, last = _vp(w, box.left(), box.top()), _vp(w, box.right(), box.bottom())
    on_front = []
    for y in range(first.y(), last.y() + 1):
        for x in range(first.x(), last.x() + 1):
            items = w.view.items(QPoint(x, y))
            if front_item in items:
                on_front.append(QPoint(x, y))
                assert items[0] is not handle, (x, y)
    assert len(on_front) > 10
    _drag(w, on_front[len(on_front) // 2], 0, 30)
    assert _selected(w) == [front.id]
    assert line.label_position == 0.5 and line.label_offset == [0.0, -40.0]


def test_scribble_over_the_label_does_not_freeze_selection_or_hover(win: Any) -> None:
    """600 点の自己交差する筆跡。当たり判定に手前の形の演算を使うと 10 秒以上かかる。"""
    w = win
    line, _ = _add(w, "arrow", label="activates", label_offset=[0.0, -40.0])
    d = w.scene.document
    rng = random.Random(1)
    points = []
    for i in range(600):
        t, leg = math.modf(i * 50 / 600)
        x = 340 + 120 * (t if int(leg) % 2 == 0 else 1 - t)
        points.append((x + rng.uniform(-1.5, 1.5), 245 + 30 * i / 600 + rng.uniform(-1.5, 1.5)))
    x0, y0 = min(p[0] for p in points), min(p[1] for p in points)
    width, height = max(p[0] for p in points) - x0, max(p[1] for p in points) - y0
    scribble = FreehandObject(
        id=d.new_id(),
        x=x0,
        y=y0,
        width=width,
        height=height,
        points=[[(x - x0) / width, (y - y0) / height] for x, y in points],
    )
    w.undo_stack.push(AddObjectCommand(d, scribble))
    w.scene.clearSelection()
    QTest.qWait(1)
    start = time.perf_counter()
    w.scene.select_exactly([line])
    w.view.viewport().grab()
    for dx in range(5):
        _hover(w, _vp(w, 390 + 5 * dx, 260))
    assert time.perf_counter() - start < 2.0


# -- 最終レビュー（G-1〜G-5）: z の連番・作図ツール中のカーソル・ロック済みの手前 ----------


def _delete(w: Any, obj: Any) -> None:
    from app.commands.commands import RemoveObjectCommand

    w.undo_stack.push(RemoveObjectCommand(w.scene.document, obj))
    QTest.qWait(1)


def _z_is_the_document_order(w: Any) -> bool:
    items = [w.scene.item_for(o) for o in w.scene.document.objects]
    return [i.zValue() for i in items] == [float(n) for n in range(len(items))]


@pytest.mark.parametrize("deleted", [1, 2])
@pytest.mark.parametrize("mods", [None, SHIFT, CTRL])
def test_front_object_added_after_a_deletion_still_wins(win: Any, deleted: int, mods: Any) -> None:
    """下のオブジェクトを消すと、残った item の z が古いままになり、次に足した図形と
    線の z が重なった（掴み用 item が手前の図形より上に出て、操作を取っていた）。"""
    w = win
    below = [_front(w, x=600.0 + 60 * n, y=500.0)[0] for n in range(2)]
    line, line_item = _add(w, "arrow", label="activates", label_offset=[0.0, -40.0])
    for obj in below[:deleted]:
        _delete(w, obj)
    assert _z_is_the_document_order(w)
    rect, rect_item = _front(w)
    assert _z_is_the_document_order(w) and rect_item.zValue() > line_item.zValue()
    w.scene.select_exactly([line])
    QTest.qWait(1)
    p = _vp(w, 410, 265)
    assert w._topmost_object_at(w.view.mapToScene(p)) is rect
    if mods is None:
        _drag(w, p, 40, 60)
        assert _selected(w) == [rect.id] and (rect.x, rect.y) != (390.0, 250.0)
    else:
        _drag(w, p, 60, 80, mods)
    assert _shown(rect_item) == (rect.x, rect.y)
    assert line.label_offset == [0.0, -40.0]


def test_z_stays_the_document_order_through_delete_and_undo(win: Any) -> None:
    """画面の重なり（z）と書き出しの重なり（並び順）が食い違わない。"""
    w = win
    objs = [_front(w, x=100.0 + 50 * n, y=100.0)[0] for n in range(4)]
    _delete(w, objs[0])
    _delete(w, objs[1])
    _front(w, x=400.0, y=400.0)
    assert _z_is_the_document_order(w)
    w.undo_stack.undo()
    w.undo_stack.undo()
    QTest.qWait(1)
    assert _z_is_the_document_order(w)


@pytest.mark.parametrize("tool", ["rect", "arrow", "text", "curve"])
def test_drawing_tools_never_show_the_move_cursor_on_a_label(win: Any, tool: str) -> None:
    """作図ツールは move を消費するので、付けた移動カーソルを Qt が戻さず全体に残っていた。"""
    w = win
    line, line_item = _add(w, "arrow", label="activates", label_offset=[0.0, -40.0])
    (handle,) = _label_handles(w, line_item)
    box = line_item.label_rect()
    on_label = _vp(w, box.center().x(), box.center().y())
    w.tool_manager.set_tool(tool)
    QTest.qWait(1)
    for p in (on_label, on_label + QPoint(2, 1), _vp(w, 100, 600)):
        _event(w, MOVE, p, NOB, NOB)
        assert not handle.hasCursor()
    w.tool_manager.set_tool("select")
    _event(w, MOVE, on_label, NOB, NOB)
    assert handle.hasCursor()
    assert w.view.viewport().cursor().shape() == Qt.CursorShape.SizeAllCursor
    w.tool_manager.set_tool(tool)  # 付いたままツールを替えたら、その場で外れる
    assert not handle.hasCursor()
    assert w.view.viewport().cursor().shape() != Qt.CursorShape.SizeAllCursor
    _event(w, MOVE, on_label + QPoint(1, 0), NOB, NOB)
    assert not handle.hasCursor()
    assert w.view.viewport().cursor().shape() != Qt.CursorShape.SizeAllCursor


def test_press_on_an_unselected_label_registers_the_hover(win: Any) -> None:
    """press で付けた移動カーソルが、手前の図形に覆われた所へ移っても残っていた。"""
    w = win
    line, line_item, rect, rect_item = _setup(w)
    w.scene.clearSelection()
    QTest.qWait(1)
    box = line_item.label_rect()
    free = _vp(w, box.left() + 3, box.center().y())
    _press(w, free)
    _release(w, free)
    (handle,) = _label_handles(w, line_item)
    assert handle.hasCursor() and w.view._hovered_label is handle
    _event(w, MOVE, _vp(w, 410, 265), NOB, NOB)  # 手前の矩形の上
    assert not handle.hasCursor()


def test_a_locked_front_object_does_not_hide_the_label_from_hover_and_double_click(
    win: Any,
) -> None:
    """ロック済みの図形は press を下へ流す。カーソルとダブルクリックも同じ相手に届ける。"""
    from app.commands.commands import SetPropertyCommand

    w = win
    line, line_item, rect, rect_item = _setup(w)
    w.undo_stack.push(SetPropertyCommand(w.scene.document, rect, "locked", True, False))
    w.scene.select_exactly([line])
    QTest.qWait(1)
    p = _vp(w, 410, 265)
    (handle,) = _label_handles(w, line_item)
    _event(w, MOVE, p, NOB, NOB)
    assert handle.hasCursor()
    asked: list[Any] = []
    w.scene.label_edit_requested.connect(asked.append)
    _double_click(w, p)
    assert asked == [line]
    _drag(w, p, 0, 30)
    assert line.label_offset != [0.0, -40.0]
