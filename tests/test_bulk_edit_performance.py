"""まとめ操作が件数に比例して重くならないこと。時間ではなく呼び出し回数で固定する。"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import shiboken6
from PIL import Image
from PySide6.QtCore import QCoreApplication, QEvent, QPoint, QPointF, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QAbstractSpinBox, QComboBox, QDoubleSpinBox

from app.commands.commands import AddObjectCommand
from app.graphics.routing import model_connector_route
from app.model.document import Document
from app.model.objects import ConnectorObject, LineObject, RectObject, TextObject
from app.panels.layer_panel import LayerPanel
from app.panels.property_panel import PropertyPanel
from app.scene.items import connector_item
from app.ui.main_window import MainWindow


@pytest.fixture
def window(qapp: Any) -> Any:
    w = MainWindow()
    w.resize(900, 700)
    w.show()
    yield w
    if shiboken6.isValid(w):
        w.undo_stack.setClean()
        w.close()


def _flush() -> None:
    QCoreApplication.processEvents()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    QCoreApplication.processEvents()


def _rect(document: Document, i: int, **kwargs: Any) -> RectObject:
    x = 20.0 + (i % 20) * 90
    y = 20.0 + (i // 20) * 60
    return RectObject(id=document.new_id(), x=x, y=y, width=60, height=36, **kwargs)


def _push(window: Any, obj: Any) -> Any:
    window.undo_stack.push(AddObjectCommand(window.scene.document, obj))
    return obj


def _fill(window: Any, count: int) -> list[Any]:
    window.undo_stack.beginMacro("fill")
    objs = [_push(window, _rect(window.scene.document, i)) for i in range(count)]
    window.undo_stack.endMacro()
    _flush()
    return objs


def _count(monkeypatch: pytest.MonkeyPatch, cls: type, name: str) -> Counter[str]:
    calls: Counter[str] = Counter()
    original = getattr(cls, name)

    def wrapper(self: Any, *args: Any, **kwargs: Any) -> Any:
        calls[name] += 1
        return original(self, *args, **kwargs)

    monkeypatch.setattr(cls, name, wrapper)
    return calls


def _row_ids(window: Any) -> list[int]:
    rows = window.layer_panel._list
    return [rows.itemWidget(rows.item(i))._obj.id for i in range(rows.count())]


def _model_ids(window: Any) -> list[int]:
    return [obj.id for obj in reversed(window.scene.document.objects)]


# ----------------------------------------------------------------------
# レイヤーパネル
# ----------------------------------------------------------------------


def test_layer_panel_builds_only_the_changed_rows(
    window: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    objs = _fill(window, 40)
    made = _count(monkeypatch, LayerPanel, "_make_row_widget")

    def run(operation: Callable[[], None]) -> int:
        made.clear()
        operation()
        _flush()
        assert _row_ids(window) == _model_ids(window)
        return made["_make_row_widget"]

    edit = window._edit
    assert run(lambda: _push(window, _rect(window.scene.document, 40))) == 1
    assert run(lambda: edit.reorder_objects([objs[10]], "front")) == 1
    assert run(window.undo_stack.undo) == 1
    assert run(lambda: edit.delete_objects([objs[20]])) == 0
    assert run(window.undo_stack.undo) == 1


def test_layer_panel_keeps_the_scroll_position(window: Any) -> None:
    _fill(window, 60)
    bar = window.layer_panel._list.verticalScrollBar()
    bar.setValue(bar.maximum())
    _flush()
    before = bar.value()
    assert before > 0

    _push(window, _rect(window.scene.document, 61))
    _flush()

    assert bar.value() == before


def test_layer_rows_follow_a_document_with_the_same_ids(window: Any) -> None:
    """別の文書が同じ id の並びでも、行の表示ボタンは新しい文書を書き換える。"""
    _fill(window, 2)
    old = window.scene.document
    new = Document.from_dict(old.to_dict())
    window._replace_document(new)
    _flush()

    rows = window.layer_panel._list
    rows.itemWidget(rows.item(0))._visible_cb.click()

    assert new.objects[-1].visible is False
    assert old.objects[-1].visible is True


# ----------------------------------------------------------------------
# まとめ選択・まとめ除去
# ----------------------------------------------------------------------


@pytest.mark.parametrize("count", [30, 300])
def test_bulk_operations_rebuild_the_form_a_constant_number_of_times(
    window: Any, monkeypatch: pytest.MonkeyPatch, count: int
) -> None:
    objs = _fill(window, count)
    scene = window.scene
    stack = window.undo_stack
    built = _count(monkeypatch, PropertyPanel, "_apply_selection_state")

    def run(operation: Callable[[], None]) -> int:
        built.clear()
        operation()
        _flush()
        return built["_apply_selection_state"]

    def select_all() -> None:
        scene.select_exactly(list(scene.document.objects))
        _flush()

    select_all()
    assert run(window.duplicate_selection) == 1
    assert len(scene.selected_objects()) == count
    assert run(stack.undo) == 1

    select_all()
    window.copy_selection()
    scene.clearSelection()
    _flush()
    assert run(window.paste_clipboard) == 1
    assert len(scene.selected_objects()) == count
    assert run(stack.undo) == 1

    select_all()
    assert run(window.delete_selected) == 1
    assert scene.document.objects == []
    assert run(stack.undo) == 0  # 復元した図形は選択されないので、アートボードのまま
    assert len(scene.document.objects) == len(objs)


def test_partial_delete_keeps_the_rest_selected_and_shows_its_label_grab(window: Any) -> None:
    """除去の通知は次のイベントループだが、残った選択への追従は抜けない。"""
    document = window.scene.document
    line = _push(window, LineObject(id=document.new_id(), p1=[10, 10], p2=[200, 80], label="L"))
    rect = _push(window, _rect(document, 45))
    window.scene.select_exactly([line, rect])
    _flush()

    window._edit.delete_objects([rect])
    _flush()

    assert window.scene.selected_objects() == [line]
    assert window.property_panel._current_obj_id == line.id
    assert window.scene.item_for(line)._handles._label.handle is not None


def test_deleting_the_entered_member_leaves_the_group_at_once(window: Any) -> None:
    """他の選択が残って通知が遅れる場合も、「入っているグループ」は同期で抜ける。"""
    objs = _fill(window, 4)
    group_id = window._edit.group_objects(objs[:3])
    window.scene.select_exactly([objs[0], objs[3]])
    assert window.scene.entered_group_id() == group_id

    window._edit.delete_objects([objs[0]])

    assert window.scene.entered_group_id() is None


@pytest.mark.parametrize("trigger", ["delete_selected", "undo_duplicate"])
@pytest.mark.parametrize(("count", "key"), [(1, "name"), (1, "x"), (2, "stroke_width"), (2, "x")])
def test_pending_panel_input_is_dropped_with_its_target(
    window: Any, trigger: str, count: int, key: str
) -> None:
    """未確定の入力がある欄の対象が消えても、どこにも書かず、パネルは対象を手放す。"""
    scene = window.scene
    stack = window.undo_stack
    panel = window.property_panel
    objs = _fill(window, 3)
    window.activateWindow()
    scene.select_exactly(objs[:count])
    if trigger == "undo_duplicate":
        window.duplicate_selection()
    _flush()

    widget = panel.field_widget_for(key)
    edit = widget.lineEdit() if isinstance(widget, QAbstractSpinBox) else widget
    edit.setFocus()
    edit.selectAll()
    QTest.keyClicks(edit, "77")
    _flush()
    assert edit.hasFocus() and "77" in edit.text()
    before = {obj.id: {**obj.to_dict(), "z": 0} for obj in objs}

    if trigger == "delete_selected":
        window.delete_selected()
    else:
        stack.undo()
    index = stack.index()

    assert panel._current_mode == "artboard"
    _flush()
    window.view.setFocus()
    _flush()
    assert stack.index() == index
    assert {obj.id: {**obj.to_dict(), "z": 0} for obj in objs} == before


@pytest.mark.parametrize(("count", "key"), [(1, "name"), (1, "x"), (2, "x")])
def test_removal_outside_the_undo_stack_drops_the_form_at_once(
    window: Any, count: int, key: str
) -> None:
    """`indexChanged` が来ない削除でも、直後のフォーカス移動で消えた対象へ書かない。"""
    objs = _fill(window, 3)
    document = window.scene.document
    window.activateWindow()
    window.scene.select_exactly(objs[:count])
    _flush()
    widget = window.property_panel.field_widget_for(key)
    edit = widget.lineEdit() if isinstance(widget, QAbstractSpinBox) else widget
    edit.setFocus()
    edit.selectAll()
    QTest.keyClicks(edit, "77")
    assert edit.hasFocus() and "77" in edit.text()
    index = window.undo_stack.index()
    before = [(obj.name, obj.x) for obj in objs[:count]]

    for obj in objs[:count]:
        document.remove_object(obj)
    window.view.setFocus()  # イベントを回さずに focus-out させる

    assert window.undo_stack.index() == index
    assert [(obj.name, obj.x) for obj in objs[:count]] == before
    assert window.property_panel._current_mode == "artboard"


def test_dropping_several_images_rebuilds_the_form_once(
    window: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    paths = []
    for i in range(3):
        path = tmp_path / f"img{i}.png"
        Image.new("RGB", (40, 30), (i * 80, 0, 0)).save(path)
        paths.append(str(path))
    built = _count(monkeypatch, PropertyPanel, "_apply_selection_state")

    window._image_import._import_dropped_images(paths, QPointF(10, 10))
    _flush()

    assert len(window.scene.selected_objects()) == 3
    assert built["_apply_selection_state"] == 1


# ----------------------------------------------------------------------
# コネクタの引き直し
# ----------------------------------------------------------------------


def test_one_reroute_collects_obstacle_boxes_once(
    window: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    document = window.scene.document
    rects = [_push(window, _rect(document, i)) for i in range(8)]
    for source, target in zip(rects[:5], rects[2:7], strict=True):
        _push(
            window,
            ConnectorObject(id=document.new_id(), source_id=source.id, target_id=target.id),
        )
    _flush()
    collected: list[Any] = []
    original = connector_item.logical_box_for_item

    def counting(item: Any) -> Any:
        collected.append(item)
        return original(item)

    monkeypatch.setattr(connector_item, "logical_box_for_item", counting)

    window.scene._reroute_connectors()

    assert len(collected) == len(document.objects)
    assert window.scene.shared_obstacle_boxes is None

    # 共有した箱は次の引き直しへ持ち越さない（図形が動いた後は新しい位置で解く）。
    document.set_values(rects[4], {"x": rects[4].x + 40, "y": rects[4].y + 70})
    collected.clear()
    window.scene._reroute_connectors()
    assert len(collected) == len(document.objects)
    for obj in document.objects:
        if obj.type == "connector":
            item = window.scene.item_for(obj)
            assert item._points == pytest.approx(model_connector_route(document, obj))


# ---------------------------------------------------------------------------
# レイヤーパネル: 並べ替えた後の範囲選択の起点とスクロール位置
# ---------------------------------------------------------------------------


def _click_row(window: Any, row: int, modifier: Qt.KeyboardModifier) -> None:
    rows = window.layer_panel._list
    rect = rows.visualItemRect(rows.item(row))
    point = QPoint(rect.left() + 60, rect.center().y())
    assert rows.viewport().rect().contains(point)
    QTest.mouseClick(rows.viewport(), Qt.MouseButton.LeftButton, modifier, point)
    _flush()


def _selected_rows(window: Any) -> list[int]:
    rows = window.layer_panel._list
    return [i for i in range(rows.count()) if rows.item(i).isSelected()]


def test_shift_click_after_bring_to_front_ranges_from_the_moved_row(window: Any) -> None:
    window.resize(1100, 900)
    _fill(window, 10)
    _click_row(window, 5, Qt.KeyboardModifier.NoModifier)
    window._edit.bring_to_front()
    _flush()
    assert _selected_rows(window) == [0]

    _click_row(window, 3, Qt.KeyboardModifier.ShiftModifier)
    assert _selected_rows(window) == [0, 1, 2, 3]


def test_reordering_does_not_scroll_the_layer_list(window: Any) -> None:
    _fill(window, 60)
    rows = window.layer_panel._list
    rows.scrollToItem(rows.item(30), rows.ScrollHint.PositionAtCenter)
    _flush()
    bar = rows.verticalScrollBar()
    before = bar.value()
    assert 0 < before < bar.maximum()
    _click_row(window, 30, Qt.KeyboardModifier.NoModifier)

    window._edit.bring_to_front()
    _flush()

    assert rows.currentRow() == 0
    assert bar.value() == before


# ---------------------------------------------------------------------------
# プロパティパネル: 対象の一部が undo を通さず消えた直後の確定は捨てる
# ---------------------------------------------------------------------------


def _type_without_commit(window: Any, spin: QAbstractSpinBox) -> None:
    edit = spin.lineEdit()
    edit.setFocus()
    edit.selectAll()
    QTest.keyClicks(edit, "77")
    assert edit.hasFocus()


def _field(window: Any, key: str) -> Any:
    return window.property_panel.field_widget_for(key)


def _other_index(combo: QComboBox) -> int:
    return (combo.currentIndex() + 1) % combo.count()


_STALE_COMMITS: dict[str, tuple[str, str]] = {
    # 名前: (対象の種類, 欄のキー)
    "number": ("rect", "stroke_width"),
    "number_x": ("rect", "x"),
    "group_xy": ("group", "x"),
    "point": ("label", "label_offset"),
    "color": ("rect", "stroke"),
    "enum": ("rect", "dash"),
    "bool": ("rect", "locked"),
    "toggle": ("text", "bold"),
    "font": ("text", "font_family"),
}


@pytest.mark.parametrize("case", list(_STALE_COMMITS))
def test_multi_commit_after_partial_removal_outside_undo_is_dropped(window: Any, case: str) -> None:
    kind, key = _STALE_COMMITS[case]
    document = window.scene.document
    if kind == "text":
        objs = [
            _push(window, TextObject(id=document.new_id(), x=40, y=40 + 80 * i, text=f"t{i}"))
            for i in range(3)
        ]
    elif kind == "label":
        objs = [
            _push(window, LineObject(id=document.new_id(), p1=[40, y], p2=[200, y], label="a"))
            for y in (40, 120, 200)
        ]
    else:
        group = {"group_id": 1} if kind == "group" else {}
        objs = [_push(window, _rect(document, i, stroke="#000000", **group)) for i in range(3)]
    window.activateWindow()
    _flush()
    window.scene.select_exactly(objs)
    _flush()
    field = _field(window, key)

    spin = None
    if case in ("number", "number_x", "group_xy"):
        spin = field
    elif case == "point":
        spin = field.findChildren(QDoubleSpinBox)[0]
    if spin is not None:
        _type_without_commit(window, spin)

    def state() -> list[dict[str, Any]]:  # z は除去で詰まるので比べない
        return [{**o.to_dict(), "z": 0} for o in objs[1:]]

    before = state()
    index = window.undo_stack.index()

    document.remove_object(objs[0])  # undo を通さない
    if spin is not None:
        window.view.setFocus()
    elif case == "color":
        field.color_chosen.emit("#FF0000")
    elif case == "enum":
        field.setCurrentIndex(_other_index(field))
    elif case == "font":
        field.family_chosen.emit("DejaVu Serif")
    else:
        field.click()

    assert state() == before
    assert window.undo_stack.index() == index
