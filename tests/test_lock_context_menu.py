"""ロック/ロック解除の導線（キャンバス右クリックメニュー・レイヤーパネルの行ハイライト）。

仕様「ロック中は選択できない」は変えず、解除の手段と表示の整合だけを固定する。
メニューは `exec` せずに組み立てて検査する。
"""

from __future__ import annotations

from typing import Any

import pytest
import shiboken6
from PySide6.QtCore import QEvent, QPoint, QPointF, Qt
from PySide6.QtGui import QAction, QMouseEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QMenu

from app.commands.commands import AddObjectCommand
from app.model.objects import RectObject
from app.ui.main_window import MainWindow


@pytest.fixture
def window(qapp: Any) -> Any:
    w = MainWindow()
    w.resize(900, 700)
    w.show()
    qapp.processEvents()
    yield w
    if shiboken6.isValid(w):
        w.close()


def _add_rect(window: Any, x: float, **kwargs: Any) -> RectObject:
    doc = window.scene.document
    rect = RectObject(id=doc.new_id(), x=x, y=0.0, width=50.0, height=50.0, **kwargs)
    window.undo_stack.push(AddObjectCommand(doc, rect))
    return rect


def _selected_ids(window: Any) -> set[int]:
    return {o.id for o in window.scene.selected_objects()}


def _action(menu: QMenu, text: str) -> QAction:
    for action in menu.actions():
        if action.text() == text:
            return action
    raise AssertionError(f"action not found: {text!r} (has: {[a.text() for a in menu.actions()]})")


def _right_click_menu(window: Any, monkeypatch: pytest.MonkeyPatch, pos: QPointF) -> QMenu:
    """実際の `_show_canvas_context_menu` を通し、`exec` だけ止めてメニューを返す。"""
    captured: list[QMenu] = []
    original = window._build_canvas_context_menu

    def spy(**kwargs: Any) -> QMenu:
        menu = original(**kwargs)
        monkeypatch.setattr(menu, "exec", lambda *a, **k: None)
        captured.append(menu)
        return menu

    monkeypatch.setattr(window, "_build_canvas_context_menu", spy)
    window._show_canvas_context_menu(pos, QPoint(0, 0))
    monkeypatch.setattr(window, "_build_canvas_context_menu", original)
    assert len(captured) == 1
    return captured[0]


# --------------------------------------------------------------------------
# ロック解除
# --------------------------------------------------------------------------


def test_right_click_on_locked_object_unlocks_and_selects_it(
    window: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    rect = _add_rect(window, 0.0, locked=True)
    other = _add_rect(window, 200.0)
    window.scene.item_for(other).setSelected(True)
    before = window.undo_stack.index()

    menu = _right_click_menu(window, monkeypatch, QPointF(25.0, 25.0))
    assert "ロック" not in [a.text() for a in menu.actions()]
    _action(menu, "ロック解除").trigger()
    QApplication.processEvents()

    assert rect.locked is False
    assert window.undo_stack.index() == before + 1
    assert _selected_ids(window) == {rect.id}

    window.undo_stack.undo()
    QApplication.processEvents()
    assert rect.locked is True
    assert _selected_ids(window) == set()


def test_unlocking_a_group_member_unlocks_and_selects_only_that_one(
    window: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    r0 = _add_rect(window, 0.0, group_id=7, locked=True)
    r1 = _add_rect(window, 100.0, group_id=7, locked=True)
    r2 = _add_rect(window, 200.0, group_id=7)

    menu = _right_click_menu(window, monkeypatch, QPointF(25.0, 25.0))
    _action(menu, "ロック解除").trigger()
    QApplication.processEvents()  # 合流されたグループ再展開を走らせる

    assert (r0.locked, r1.locked, r2.locked) == (False, True, False)
    assert _selected_ids(window) == {r0.id}


# --------------------------------------------------------------------------
# ロック
# --------------------------------------------------------------------------


@pytest.mark.parametrize("count", [1, 3])
def test_lock_selected_is_one_undo_step(
    window: Any, monkeypatch: pytest.MonkeyPatch, count: int
) -> None:
    rects = [_add_rect(window, 100.0 * i) for i in range(count)]
    window.scene.select_exactly(rects)
    before = window.undo_stack.index()

    menu = _right_click_menu(window, monkeypatch, QPointF(25.0, 25.0))
    action = _action(menu, "ロック")
    assert action.isEnabled()
    action.trigger()

    assert [r.locked for r in rects] == [True] * count
    assert window.undo_stack.index() == before + 1
    assert _selected_ids(window) == set()

    window.undo_stack.undo()
    assert [r.locked for r in rects] == [False] * count


def test_lock_is_disabled_without_selection_or_locked_hit(
    window: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    _add_rect(window, 0.0)
    menu = _right_click_menu(window, monkeypatch, QPointF(600.0, 600.0))
    assert not _action(menu, "ロック").isEnabled()


def test_build_menu_without_arguments_follows_selection(window: Any) -> None:
    rect = _add_rect(window, 0.0)
    window.scene.clearSelection()
    assert not _action(window._build_canvas_context_menu(), "ロック").isEnabled()
    window.scene.item_for(rect).setSelected(True)
    assert _action(window._build_canvas_context_menu(), "ロック").isEnabled()
    # 当たったオブジェクトが未ロックなら「ロック」のまま。
    assert _action(window._build_canvas_context_menu(hit_obj=rect), "ロック").isEnabled()


# --------------------------------------------------------------------------
# レイヤーパネルの行ハイライト
# --------------------------------------------------------------------------


def _click_row(
    window: Any, obj_id: int, modifier: Qt.KeyboardModifier = Qt.KeyboardModifier.NoModifier
) -> None:
    """行の実クリック（右側の表示/ロックボタンを避けて左端寄りを押す）。"""
    lst = window.layer_panel._list
    for i in range(lst.count()):
        item = lst.item(i)
        if item.data(Qt.ItemDataRole.UserRole) == obj_id:
            rect = lst.visualItemRect(item)
            pos = QPoint(rect.left() + 8, rect.center().y())
            QTest.mouseClick(lst.viewport(), Qt.MouseButton.LeftButton, modifier, pos)
            QApplication.processEvents()
            return
    raise AssertionError(f"row not found: {obj_id}")


def _highlighted_ids(window: Any) -> set[int]:
    return {i.data(Qt.ItemDataRole.UserRole) for i in window.layer_panel._list.selectedItems()}


@pytest.mark.parametrize("flag", [{"locked": True}, {"visible": False}])
def test_clicking_unselectable_row_does_not_keep_highlight(
    window: Any, flag: dict[str, bool]
) -> None:
    blocked = _add_rect(window, 0.0, **flag)
    free = _add_rect(window, 100.0)
    _click_row(window, free.id)
    assert _highlighted_ids(window) == _selected_ids(window) == {free.id}

    _click_row(window, blocked.id)
    assert _highlighted_ids(window) == _selected_ids(window) == set()


def test_ctrl_and_shift_multi_row_selection_matches_scene(window: Any) -> None:
    r0, r1, r2, r3 = (_add_rect(window, 100.0 * i) for i in range(4))
    ctrl = Qt.KeyboardModifier.ControlModifier
    shift = Qt.KeyboardModifier.ShiftModifier

    _click_row(window, r0.id)
    _click_row(window, r2.id, ctrl)
    assert _highlighted_ids(window) == _selected_ids(window) == {r0.id, r2.id}

    _click_row(window, r0.id)
    _click_row(window, r3.id, shift)
    assert _highlighted_ids(window) == _selected_ids(window) == {r0.id, r1.id, r2.id, r3.id}


def test_shift_range_across_locked_row_keeps_anchor(window: Any) -> None:
    r0 = _add_rect(window, 0.0)
    r1 = _add_rect(window, 100.0, locked=True)
    r2 = _add_rect(window, 200.0)
    r3 = _add_rect(window, 300.0)
    shift = Qt.KeyboardModifier.ShiftModifier

    _click_row(window, r0.id)
    _click_row(window, r1.id, shift)
    assert _highlighted_ids(window) == _selected_ids(window) == {r0.id}
    _click_row(window, r3.id, shift)
    assert _highlighted_ids(window) == _selected_ids(window) == {r0.id, r2.id, r3.id}
    assert r1.id not in _selected_ids(window)


_SHIFT = Qt.KeyboardModifier.ShiftModifier
_CTRL = Qt.KeyboardModifier.ControlModifier


def _five_rows(window: Any, locked_row: int | None) -> list[int]:
    """5 個の矩形を作り、行番号順（z 降順）の id を返す。"""
    rects = [_add_rect(window, 100.0 * i, locked=(locked_row == 4 - i)) for i in range(5)]
    QApplication.processEvents()
    return [r.id for r in reversed(rects)]


def _assert_rows(window: Any, ids: list[int], rows: set[int], locked_row: int | None) -> None:
    expected = {ids[r] for r in rows if r != locked_row}
    assert _highlighted_ids(window) == _selected_ids(window) == expected


@pytest.mark.parametrize("locked_row", [None, 2])
@pytest.mark.parametrize(
    ("first", "far", "back", "rows"),
    [(0, 3, 1, {0, 1}), (2, 4, 0, {0, 1, 2})],
    ids=["shrink", "flip"],
)
def test_shift_click_range_can_be_shrunk(
    window: Any, locked_row: int | None, first: int, far: int, back: int, rows: set[int]
) -> None:
    ids = _five_rows(window, locked_row)
    _click_row(window, ids[first])
    _click_row(window, ids[far], _SHIFT)
    _assert_rows(window, ids, set(range(first, far + 1)), locked_row)
    _click_row(window, ids[back], _SHIFT)
    _assert_rows(window, ids, rows, locked_row)


@pytest.mark.parametrize("locked_row", [None, 2])
def test_shift_arrow_range_can_be_shrunk(window: Any, locked_row: int | None) -> None:
    ids = _five_rows(window, locked_row)
    lst = window.layer_panel._list
    lst.setFocus()
    _click_row(window, ids[0])
    # ロック行は矢印キーの移動先として飛ばされないので、行 3 まで 3 回で届く。
    for _ in range(3):
        QTest.keyClick(lst, Qt.Key.Key_Down, _SHIFT)
        QApplication.processEvents()
    _assert_rows(window, ids, {0, 1, 2, 3}, locked_row)
    for _ in range(2):
        QTest.keyClick(lst, Qt.Key.Key_Up, _SHIFT)
        QApplication.processEvents()
    _assert_rows(window, ids, {0, 1}, locked_row)


@pytest.mark.parametrize("locked_row", [None, 2])
def test_ctrl_drag_selection_can_be_dragged_back(window: Any, locked_row: int | None) -> None:
    ids = _five_rows(window, locked_row)
    viewport = window.layer_panel._list.viewport()

    def send(kind: QEvent.Type, row: int, button: Qt.MouseButton, held: Qt.MouseButton) -> None:
        lst = window.layer_panel._list
        rect = lst.visualItemRect(lst.item(row))
        pos = QPointF(rect.left() + 8, rect.center().y())
        global_pos = QPointF(viewport.mapToGlobal(pos.toPoint()))
        QApplication.sendEvent(viewport, QMouseEvent(kind, pos, global_pos, button, held, _CTRL))
        QApplication.processEvents()

    left = Qt.MouseButton.LeftButton
    none = Qt.MouseButton.NoButton
    _click_row(window, ids[4])
    send(QEvent.Type.MouseButtonPress, 0, left, left)
    for row in (1, 2, 3):
        send(QEvent.Type.MouseMove, row, none, left)
    _assert_rows(window, ids, {0, 1, 2, 3, 4}, locked_row)
    for row in (2, 1):
        send(QEvent.Type.MouseMove, row, none, left)
    send(QEvent.Type.MouseButtonRelease, 1, left, none)
    _assert_rows(window, ids, {0, 1, 4}, locked_row)


def test_row_locked_while_selected_drops_highlight_and_stays_dropped_on_unlock(
    window: Any,
) -> None:
    rect = _add_rect(window, 0.0)
    _click_row(window, rect.id)
    lst = window.layer_panel._list
    button = lst.itemWidget(lst.item(0))._locked_cb

    button.click()
    QApplication.processEvents()
    assert rect.locked is True
    assert _highlighted_ids(window) == _selected_ids(window) == set()

    button.click()
    QApplication.processEvents()
    assert rect.locked is False
    assert _highlighted_ids(window) == _selected_ids(window) == set()
    # 解除した行は再びクリックで選択できる。
    _click_row(window, rect.id)
    assert _highlighted_ids(window) == _selected_ids(window) == {rect.id}


def test_group_member_row_click_selects_only_that_member(window: Any) -> None:
    r0 = _add_rect(window, 0.0, group_id=7)
    _add_rect(window, 100.0, group_id=7)

    _click_row(window, r0.id)

    assert _highlighted_ids(window) == _selected_ids(window) == {r0.id}
    assert window.scene.entered_group_id() == 7


def test_partial_rows_of_two_groups_highlight_what_the_scene_selected(window: Any) -> None:
    """複数グループの一部を行で選ぶと scene はグループ全体へ展開する。行ハイライトも追従する。

    追従しないと、パネルで光っていないメンバーにも削除や移動が効く（再レビュー B-R1）。
    """
    rects = [
        _add_rect(window, 0.0, group_id=7),
        _add_rect(window, 100.0, group_id=7),
        _add_rect(window, 200.0, group_id=8),
        _add_rect(window, 300.0, group_id=8),
        _add_rect(window, 400.0),
    ]
    QApplication.processEvents()
    grouped = {r.id for r in rects[:4]}

    _click_row(window, rects[0].id)
    _click_row(window, rects[2].id, Qt.KeyboardModifier.ControlModifier)
    assert _selected_ids(window) == grouped
    assert _highlighted_ids(window) == grouped

    # 展開後も、単独の行クリックで 1 個（グループに入る）へ戻れる。
    _click_row(window, rects[4].id)
    assert _selected_ids(window) == {rects[4].id}
    assert _highlighted_ids(window) == {rects[4].id}
