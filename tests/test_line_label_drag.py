"""線のラベルを直接ドラッグする操作（契約 §2.4 の要件 1〜5）。実イベントで確かめる。"""

from __future__ import annotations

from typing import Any

import pytest
from PySide6.QtCore import QPoint, QPointF, Qt
from PySide6.QtGui import QMouseEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from app.commands.commands import AddObjectCommand, GroupCommand
from app.model.objects import RectObject
from app.scene.handles import _HandleItem
from tests import test_line_label_handle as handle_tests
from tests.test_line_label_handle import (
    LEFT,
    LINE_TYPES,
    MOVE,
    NOB,
    NOMOD,
    PRESS,
    RELEASE,
    _add,
    _label_handles,
    _set,
    _undo,
    _vp,
    _zoom,
)

SHIFT = Qt.KeyboardModifier.ShiftModifier
CTRL = Qt.KeyboardModifier.ControlModifier
win = handle_tests.win  # fixture


def _event(w: Any, typ: Any, p: QPoint, button: Any, buttons: Any, mods: Any = NOMOD) -> None:
    vp = w.view.viewport()
    assert vp.rect().contains(p), p
    QApplication.sendEvent(
        vp, QMouseEvent(typ, QPointF(p), QPointF(vp.mapToGlobal(p)), button, buttons, mods)
    )


def _press(w: Any, p: QPoint, mods: Any = NOMOD) -> None:
    _event(w, PRESS, p, LEFT, LEFT, mods)


def _move(w: Any, p: QPoint, mods: Any = NOMOD) -> None:
    _event(w, MOVE, p, NOB, LEFT, mods)


def _release(w: Any, p: QPoint, mods: Any = NOMOD) -> None:
    _event(w, RELEASE, p, LEFT, NOB, mods)
    QTest.qWait(1)


def _drag(w: Any, p: QPoint, dx: int, dy: int, mods: Any = NOMOD) -> None:
    _press(w, p, mods)
    _move(w, p + QPoint(dx // 2, dy // 2), mods)
    _move(w, p + QPoint(dx, dy), mods)
    _release(w, p + QPoint(dx, dy), mods)


def _unselected(w: Any, type_name: str, **kw: Any) -> tuple[Any, Any]:
    obj, item = _add(w, type_name, **kw)
    w.scene.clearSelection()
    QTest.qWait(1)
    return obj, item


def _center(w: Any, item: Any) -> QPoint:
    c = item.label_rect().center()
    return _vp(w, c.x(), c.y())


def _ends(obj: Any) -> tuple[Any, ...]:
    keys = ("source_point", "target_point") if obj.type == "connector" else ("p1", "p2")
    return tuple(tuple(getattr(obj, k)) for k in keys)


def _assert_no_orphans(w: Any) -> None:
    for handle in (i for i in w.scene.items() if isinstance(i, _HandleItem)):
        assert handle.owner_item.scene() is w.scene and handle.owner_item.isSelected()


def _selected(w: Any) -> list[int]:
    return sorted(o.id for o in w.scene.selected_objects())


# -- 要件 1・2 ------------------------------------------------------------


@pytest.mark.parametrize("selected", [True, False])
@pytest.mark.parametrize("type_name", LINE_TYPES)
def test_dragging_the_label_moves_only_the_label(win: Any, type_name: str, selected: bool) -> None:
    w = win
    obj, item = (_add if selected else _unselected)(w, type_name)
    ends, index = _ends(obj), w.undo_stack.index()
    _drag(w, _center(w, item), -80, -60)
    assert _selected(w) == [obj.id]
    assert _ends(obj) == ends
    assert obj.label_offset == pytest.approx([0.0, -60.0], abs=1.0)
    assert obj.label_position == pytest.approx(0.3, abs=0.01)
    assert w.undo_stack.index() == index + 1
    assert w.scene.active_handle_owner is None and item.live_label() == (None, None)
    _undo(w)
    assert obj.label_offset == [0.0, 0.0] and obj.label_position == 0.5 and _ends(obj) == ends
    _assert_no_orphans(w)


def test_unselected_drag_replaces_another_selection(win: Any) -> None:
    w = win
    other, other_item = _add(w, "line", label="", ends=([200.0, 450.0], [600.0, 450.0]))
    obj, item = _add(w, "arrow")
    w.scene.select_exactly([other])
    QTest.qWait(1)
    ends = _ends(other)
    _drag(w, _center(w, item), 0, -60)
    assert _selected(w) == [obj.id] and _ends(other) == ends
    assert obj.label_offset == pytest.approx([0.0, -60.0], abs=1.0)


@pytest.mark.parametrize("zoom", [0.35, 1.0, 3.0])
def test_press_on_the_box_edge_never_moves_the_line(win: Any, zoom: float) -> None:
    w = win
    obj, item = _unselected(w, "line", label_offset=[0.0, -40.0], label="ABCDEFGH")
    _zoom(w, zoom, (400.0, 270.0))
    ends = _ends(obj)
    rect = item.label_rect()
    top_left = _vp(w, rect.left(), rect.top())
    for d in range(-2, 3):
        w.scene.clearSelection()
        p = QPoint(_center(w, item).x(), top_left.y() + d)
        _drag(w, p, 30, -30)
        assert _ends(obj) == ends, d


# -- 吸着していない間はポインタと同じだけ動く ------------------------------


# (60, -190) は角 (400, 200) の外側（右上）へ出る。
@pytest.mark.parametrize("target", [(140, -90), (330, 40), (-330, -40), (90, 200), (60, -190)])
def test_label_center_follows_the_pointer_exactly(win: Any, target: tuple[int, int]) -> None:
    w = win
    obj, item = _unselected(
        w, "connector", ends=([200.0, 200.0], [600.0, 500.0]), routing="orthogonal"
    )
    assert item._label_points() == [(200, 200), (400, 200), (400, 500), (600, 500)]
    start_center = item.label_rect().center()
    p = _center(w, item)
    start = w.view.mapToScene(p)
    _press(w, p)
    checked = 0
    for k in range(1, 9):
        q = p + QPoint(target[0] * k // 8, target[1] * k // 8)
        _move(w, q)
        offset = item.live_label()[1]
        if offset is None or offset == (0.0, 0.0):
            continue  # 開始しきい値の手前か、線の上へ吸着中
        checked += 1
        moved = item.label_rect().center() - start_center
        pointer = w.view.mapToScene(q) - start
        assert moved.x() == pytest.approx(pointer.x(), abs=1e-6), k
        assert moved.y() == pytest.approx(pointer.y(), abs=1e-6), k
    assert checked >= 5
    shown = item.label_rect().center()
    _release(w, p + QPoint(*target))
    assert item.label_rect().center().x() == pytest.approx(shown.x())
    assert item.label_rect().center().y() == pytest.approx(shown.y())


# -- 要件 3 ----------------------------------------------------------------


@pytest.mark.parametrize("type_name", LINE_TYPES)
def test_multi_selection_drag_on_the_label_moves_everything(win: Any, type_name: str) -> None:
    w = win
    d = w.scene.document
    obj, item = _add(w, type_name)
    rect = RectObject(id=d.new_id(), x=300, y=450, width=80, height=60)
    w.undo_stack.push(AddObjectCommand(d, rect))
    w.scene.select_exactly([obj, rect])
    QTest.qWait(1)
    assert _label_handles(w, item) == []
    ends = _ends(obj)
    _drag(w, _center(w, item), 40, 30)
    assert _selected(w) == sorted([obj.id, rect.id])
    assert obj.label_offset == [0.0, 0.0] and obj.label_position == 0.5
    assert (rect.x, rect.y) == pytest.approx((340, 480), abs=1.0)
    for (x0, y0), (x1, y1) in zip(ends, _ends(obj), strict=True):
        assert (x1 - x0, y1 - y0) == pytest.approx((40, 30), abs=1.0)


def test_grab_item_follows_the_selection_count(win: Any) -> None:
    w = win
    obj, item = _add(w, "line")
    other, other_item = _add(w, "arrow", ends=([200.0, 450.0], [600.0, 450.0]))
    w.scene.select_exactly([obj])
    QTest.qWait(1)
    assert len(_label_handles(w, item)) == 1
    other_item.setSelected(True)
    assert _label_handles(w, item) == [] and _label_handles(w, other_item) == []
    other_item.setSelected(False)
    assert len(_label_handles(w, item)) == 1
    _assert_no_orphans(w)


def test_selection_grows_during_the_label_drag(win: Any) -> None:
    w = win
    obj, item = _add(w, "line")
    _, other_item = _unselected(w, "line", ends=([200.0, 450.0], [600.0, 450.0]))
    item.setSelected(True)
    index = w.undo_stack.index()
    p = _center(w, item)
    _press(w, p)
    _move(w, p + QPoint(0, -60))
    other_item.setSelected(True)
    assert item.live_label() == (None, None) and w.scene.active_handle_owner is None
    _release(w, p + QPoint(0, -60))
    assert w.undo_stack.index() == index and obj.label_offset == [0.0, 0.0]
    _assert_no_orphans(w)


# -- 要件 4 ----------------------------------------------------------------


@pytest.mark.parametrize("type_name", LINE_TYPES)
def test_click_on_an_unselected_label_only_selects(win: Any, type_name: str) -> None:
    w = win
    obj, item = _unselected(w, type_name, label_offset=[0.0, -3.0])
    ends, index = _ends(obj), w.undo_stack.index()
    p = _center(w, item)
    _press(w, p)
    _move(w, p + QPoint(1, 1))
    _release(w, p + QPoint(1, 1))
    assert _selected(w) == [obj.id] and w.undo_stack.index() == index
    assert _ends(obj) == ends and obj.label_offset == [0.0, -3.0]


@pytest.mark.parametrize("mods", [SHIFT, CTRL])
@pytest.mark.parametrize("type_name", LINE_TYPES)
def test_modifier_click_keeps_the_usual_selection(win: Any, type_name: str, mods: Any) -> None:
    w = win
    obj, item = _unselected(w, type_name, label_offset=[0.0, -40.0])
    p = _center(w, item)
    _press(w, p, mods)
    _release(w, p, mods)
    assert _selected(w) == [obj.id]
    index = w.undo_stack.index()
    _press(w, p, mods)  # 掴み用 item の上
    assert w.scene.active_handle_owner is None
    _release(w, p, mods)
    assert _selected(w) == ([] if mods == CTRL else [obj.id])
    assert w.undo_stack.index() == index and obj.label_offset == [0.0, -40.0]
    _assert_no_orphans(w)


@pytest.mark.parametrize("selected", [True, False])
@pytest.mark.parametrize("mods", [SHIFT, CTRL])
@pytest.mark.parametrize("type_name", LINE_TYPES)
def test_modifier_drag_on_the_label_moves_nothing(
    win: Any, type_name: str, mods: Any, selected: bool
) -> None:
    w = win
    obj, item = (_add if selected else _unselected)(w, type_name)
    ends, index = _ends(obj), w.undo_stack.index()
    _drag(w, _center(w, item), 40, -60, mods)
    assert _ends(obj) == ends and w.undo_stack.index() == index
    assert obj.label_offset == [0.0, 0.0] and obj.label_position == 0.5


@pytest.mark.parametrize("how", ["middle", "space"])
def test_pan_starting_on_the_label_does_not_drag_it(win: Any, how: str) -> None:
    w = win
    obj, item = _add(w, "line", label_offset=[0.0, -40.0])
    index = w.undo_stack.index()
    p = _center(w, item)
    button = Qt.MouseButton.MiddleButton if how == "middle" else LEFT
    if how == "space":
        QTest.keyPress(w.view, Qt.Key.Key_Space)
    _event(w, PRESS, p, button, button)
    _event(w, MOVE, p + QPoint(50, 30), NOB, button)
    assert item.live_label() == (None, None) and w.scene.active_handle_owner is None
    _event(w, RELEASE, p + QPoint(50, 30), button, NOB)
    if how == "space":
        QTest.keyRelease(w.view, Qt.Key.Key_Space)
    assert w.undo_stack.index() == index and obj.label_offset == [0.0, -40.0]


@pytest.mark.parametrize("key,value", [("locked", True), ("visible", False)])
def test_group_with_one_selectable_member_is_still_a_group(win: Any, key: str, value: Any) -> None:
    w = win
    d = w.scene.document
    a, a_item = _add(w, "line")
    b, _ = _add(w, "line", ends=([200.0, 450.0], [600.0, 450.0]))
    group_id = d.new_id()
    w.undo_stack.push(GroupCommand(d, [a, b], group_id))
    _set(w, b, key, value)
    w.scene.clearSelection()
    w.scene.select_exactly([a])
    assert w.scene.entered_group_id() is None and _label_handles(w, a_item) == []
    w.scene.clearSelection()
    _drag(w, _center(w, a_item), 0, 40)
    assert a.label_offset == [0.0, 0.0] and a.p1[1] == pytest.approx(340, abs=1)
    w.scene.set_entered_group(group_id)
    assert len(_label_handles(w, a_item)) == 1


# -- 要件 5・グループ ------------------------------------------------------


@pytest.mark.parametrize("type_name", LINE_TYPES)
def test_locked_line_does_not_react(win: Any, type_name: str) -> None:
    w = win
    obj, item = _unselected(w, type_name)
    _set(w, obj, "locked", True)
    index = w.undo_stack.index()
    _drag(w, _center(w, item), 0, -60)
    assert _selected(w) == [] and w.undo_stack.index() == index


def test_group_member_moves_the_group_until_entered(win: Any) -> None:
    w = win
    d = w.scene.document
    a, a_item = _add(w, "line")
    b, b_item = _add(w, "line", ends=([200.0, 450.0], [600.0, 450.0]))
    group_id = d.new_id()
    w.undo_stack.push(GroupCommand(d, [a, b], group_id))
    w.scene.clearSelection()
    QTest.qWait(1)
    _drag(w, _center(w, a_item), 0, 40)  # 入っていない: グループが動く
    assert a.label_offset == [0.0, 0.0]
    assert a.p1[1] == pytest.approx(340, abs=1) and b.p1[1] == pytest.approx(490, abs=1)

    p = _center(w, b_item)  # もう一度クリックで b に入る
    _press(w, p)
    _release(w, p)
    assert w.scene.entered_group_id() == group_id and _selected(w) == [b.id]
    _drag(w, _center(w, b_item), 0, -60)  # 入って選んだメンバー
    assert b.label_offset == pytest.approx([0.0, -60.0], abs=1.0)
    ends = (_ends(a), _ends(b))
    _drag(w, _center(w, a_item), 0, -60)  # 入っているグループの未選択メンバー
    assert w.scene.entered_group_id() == group_id and _selected(w) == [a.id]
    assert a.label_offset == pytest.approx([0.0, -60.0], abs=1.0)
    assert (_ends(a), _ends(b)) == ends


def test_endpoint_handle_over_the_label_is_not_grabbed_by_the_first_press(win: Any) -> None:
    w = win
    obj, item = _unselected(w, "line", ends=([400.0, 300.0], [420.0, 300.0]), label="ABCD")
    ends, index = _ends(obj), w.undo_stack.index()
    _drag(w, _vp(w, 400, 300), 0, -60)
    assert _selected(w) == [obj.id]
    assert _ends(obj) == ends and w.undo_stack.index() == index


# -- 後始末（未選択から始めたドラッグ） ------------------------------------


@pytest.mark.parametrize("how", ["lost", "duplicate", "delete", "undo"])
@pytest.mark.parametrize("type_name", LINE_TYPES)
def test_cleanup_of_a_drag_started_unselected(win: Any, type_name: str, how: str) -> None:
    w = win
    obj, item = _unselected(w, type_name)
    p = _center(w, item)
    _press(w, p)
    _move(w, p + QPoint(0, -60))
    assert item.live_label()[1] == pytest.approx((0.0, -60.0), abs=1.0)
    if how == "lost":
        _event(w, MOVE, p, NOB, NOB)
    elif how == "duplicate":
        QTest.keyClick(w.view, Qt.Key.Key_D, CTRL)
    elif how == "delete":
        QTest.keyClick(w.view, Qt.Key.Key_Delete)
    else:
        _undo(w)  # 線の追加を取り消す
    QTest.qWait(1)
    assert w.scene.active_handle_owner is None
    index = w.undo_stack.index()
    _release(w, p + QPoint(0, -60))
    assert w.undo_stack.index() == index
    assert obj.label_offset == [0.0, 0.0]
    if how == "lost":
        assert item.live_label() == (None, None)
    assert not w.tool_manager.is_interacting()
    _assert_no_orphans(w)


# -- ダブルクリック --------------------------------------------------------


def _double_click(w: Any, p: QPoint, mods: Any = NOMOD) -> None:
    vp = w.view.viewport()
    assert vp.rect().contains(p), p
    QTest.mousePress(vp, LEFT, mods, p)
    QTest.mouseRelease(vp, LEFT, mods, p)
    QTest.mouseDClick(vp, LEFT, mods, p)
    QTest.mouseRelease(vp, LEFT, mods, p)
    QApplication.processEvents()


@pytest.mark.parametrize("where", ["center", "top"])
@pytest.mark.parametrize("selected", [True, False])
@pytest.mark.parametrize("type_name", LINE_TYPES)
def test_double_click_on_the_label(win: Any, type_name: str, selected: bool, where: str) -> None:
    w = win
    obj, item = (_add if selected else _unselected)(w, type_name, label_offset=[0.0, -40.0])
    w.activateWindow()
    rect = item.label_rect()
    p = _center(w, item) if where == "center" else _vp(w, rect.center().x(), rect.top() + 1)
    index = w.undo_stack.index()
    _double_click(w, p)
    assert _selected(w) == [obj.id] and w.undo_stack.index() == index
    assert QApplication.focusWidget() is w.property_panel.field_widget_for("label")


@pytest.mark.parametrize("selected", [True, False])
def test_ctrl_double_click_does_not_edit_the_label(win: Any, selected: bool) -> None:
    w = win
    obj, item = (_add if selected else _unselected)(w, "line", label_offset=[0.0, -40.0])
    w.activateWindow()
    got: list[Any] = []
    w.scene.label_edit_requested.connect(got.append)
    _double_click(w, _center(w, item), CTRL)
    assert got == []


def test_context_menu_and_cursor_on_the_grab_item(win: Any) -> None:
    w = win
    obj, item = _add(w, "line", label_offset=[0.0, -40.0])
    (handle,) = _label_handles(w, item)
    _event(w, MOVE, _center(w, item), NOB, NOB)
    assert w.view.viewport().cursor().shape() == Qt.CursorShape.SizeAllCursor
    assert w._topmost_object_at(item.label_rect().center()) is obj
