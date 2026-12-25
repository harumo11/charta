"""線のラベル用ハンドル（生成・追従・ドラッグ・取り消し）。実イベントでドラッグする。"""

from __future__ import annotations

from typing import Any

import pytest
import shiboken6
from PySide6.QtCore import QEvent, QPoint, QPointF, Qt
from PySide6.QtGui import QMouseEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from app.agent.host import busy_state
from app.commands.commands import AddObjectCommand, RemoveObjectCommand, SetPropertyCommand
from app.model.document import Document
from app.model.objects import RectObject, new_object
from app.scene.handles import HANDLE_LAYER_Z, _HandleItem
from app.ui.main_window import MainWindow

LINE_TYPES = ["line", "arrow", "connector"]
LEFT = Qt.MouseButton.LeftButton
NOB = Qt.MouseButton.NoButton
NOMOD = Qt.KeyboardModifier.NoModifier
PRESS = QEvent.Type.MouseButtonPress
MOVE = QEvent.Type.MouseMove
RELEASE = QEvent.Type.MouseButtonRelease


@pytest.fixture
def win(qapp: Any, tmp_path: Any, monkeypatch: Any) -> Any:
    monkeypatch.setenv("CHARTA_CONFIG_DIR", str(tmp_path))
    w = MainWindow()
    w.resize(1400, 900)
    w.show()
    QTest.qWait(30)
    w._replace_document(Document())
    w.scene.set_snap_enabled(False)
    _zoom(w, 1.0)
    w.view.setFocus()
    yield w
    w.close()


def _zoom(w: Any, z: float, center: tuple[float, float] = (400.0, 400.0)) -> None:
    w.view._apply_zoom_factor(z / w.view.transform().m11())
    w.view.centerOn(QPointF(*center))
    QTest.qWait(1)


def _send(w: Any, typ: Any, p: QPoint, button: Any, buttons: Any) -> None:
    vp = w.view.viewport()
    assert vp.rect().contains(p), p
    QApplication.sendEvent(
        vp, QMouseEvent(typ, QPointF(p), QPointF(vp.mapToGlobal(p)), button, buttons, NOMOD)
    )


def _vp(w: Any, x: float, y: float) -> QPoint:
    return w.view.mapFromScene(QPointF(x, y))


def _add(w: Any, type_name: str, *, label: str = "ABC", **kw: Any) -> tuple[Any, Any]:
    """(200,300) から (600,300) の水平な線を足して選択する。"""
    d = w.scene.document
    p1, p2 = kw.pop("ends", ([200.0, 300.0], [600.0, 300.0]))
    if type_name == "connector":
        ends = {"source_point": p1, "target_point": p2}
    else:
        ends = {"p1": p1, "p2": p2}
    obj = new_object(type_name, d.new_id(), label=label, **ends, **kw)
    w.undo_stack.push(AddObjectCommand(d, obj))
    item = w.scene.item_for(obj)
    item.setSelected(True)
    QTest.qWait(1)
    return obj, item


def _handles(w: Any, item: Any) -> list[_HandleItem]:
    return [i for i in w.scene.items() if isinstance(i, _HandleItem) and i.owner_item is item]


def _label_handles(w: Any, item: Any) -> list[_HandleItem]:
    return [h for h in _handles(w, item) if h.role == "label"]


def _assert_on_label(w: Any, item: Any) -> None:
    (handle,) = _label_handles(w, item)
    rect = item.label_rect()
    box = handle.sceneBoundingRect()
    assert box.center().x() == pytest.approx(rect.center().x())
    assert box.center().y() == pytest.approx(rect.center().y())
    assert box.width() == pytest.approx(rect.width())
    assert box.height() == pytest.approx(rect.height())


def _grab(w: Any, item: Any) -> QPoint:
    """ラベルのハンドルを押して、押したビューポート座標を返す。"""
    (handle,) = _label_handles(w, item)
    p = w.view.mapFromScene(handle.pos())
    _send(w, PRESS, p, LEFT, LEFT)
    return p


def _drag(w: Any, item: Any, dx: float, dy: float) -> None:
    """ラベルのハンドルをシーン距離 (dx, dy) だけドラッグする（release まで）。"""
    start = _grab(w, item)
    zoom = w.view.transform().m11()
    end = start + QPoint(round(dx * zoom), round(dy * zoom))
    _send(w, MOVE, (start + end) / 2, NOB, LEFT)
    _send(w, MOVE, end, NOB, LEFT)
    _send(w, RELEASE, end, LEFT, NOB)
    QTest.qWait(1)


def _undo(w: Any) -> None:
    QTest.keyClick(w.view, Qt.Key.Key_Z, Qt.KeyboardModifier.ControlModifier)
    QTest.qWait(1)


def _set(w: Any, obj: Any, key: str, value: Any) -> None:
    d = w.scene.document
    w.undo_stack.push(SetPropertyCommand(d, obj, key, value, getattr(obj, key), mergeable=False))
    QTest.qWait(1)


# -- 生成と追従 -----------------------------------------------------------


@pytest.mark.parametrize("type_name", LINE_TYPES)
def test_handle_exists_only_while_there_is_a_label(win: Any, type_name: str) -> None:
    w = win
    obj, item = _add(w, type_name, label="")
    count = len(_handles(w, item))
    assert _label_handles(w, item) == []
    _set(w, obj, "label", "ABC")
    _assert_on_label(w, item)
    assert len(_handles(w, item)) == count + 1
    (handle,) = _label_handles(w, item)
    # 線のすぐ上（手前のオブジェクトより下）。
    assert item.zValue() < handle.zValue() < item.zValue() + 1 < HANDLE_LAYER_Z
    _set(w, obj, "label", "")
    assert _label_handles(w, item) == [] and len(_handles(w, item)) == count
    _undo(w)
    _assert_on_label(w, item)
    w.undo_stack.redo()
    QTest.qWait(1)
    assert _label_handles(w, item) == []
    _undo(w)
    w.scene.clearSelection()
    assert _handles(w, item) == []


@pytest.mark.parametrize("type_name", LINE_TYPES)
def test_handle_is_gone_after_the_object_is_removed(win: Any, type_name: str) -> None:
    w = win
    obj, item = _add(w, type_name)
    w.undo_stack.push(RemoveObjectCommand(w.scene.document, obj))
    QTest.qWait(1)
    assert [i for i in w.scene.items() if isinstance(i, _HandleItem)] == []


@pytest.mark.parametrize("type_name", LINE_TYPES)
def test_handle_follows_property_changes_and_zoom(win: Any, type_name: str) -> None:
    w = win
    obj, item = _add(w, type_name)
    for key, value in [
        ("label_position", 0.2),
        ("label_offset", [30.0, -40.0]),
        ("label", "two\nlines"),
        ("label_font_size", 40.0),
        ("label_font_family", "DejaVu Serif"),
        ("label_bold", True),
        ("label_italic", True),
    ]:
        _set(w, obj, key, value)
        _assert_on_label(w, item)
    _undo(w)
    _assert_on_label(w, item)
    _zoom(w, 0.5)
    _assert_on_label(w, item)


@pytest.mark.parametrize("type_name", ["line", "arrow"])
def test_handle_follows_live_endpoint_drag(win: Any, type_name: str) -> None:
    w = win
    obj, item = _add(w, type_name)
    _send(w, PRESS, _vp(w, 600, 300), LEFT, LEFT)
    _send(w, MOVE, _vp(w, 600, 500), NOB, LEFT)
    _assert_on_label(w, item)
    assert item.label_rect().center().y() == pytest.approx(400.0, abs=2.0)
    _send(w, RELEASE, _vp(w, 600, 500), LEFT, NOB)
    QTest.qWait(1)
    _assert_on_label(w, item)


def test_handle_follows_live_connector_endpoint_drag(win: Any) -> None:
    w = win
    obj, item = _add(w, "connector")
    _send(w, PRESS, _vp(w, 600, 300), LEFT, LEFT)
    _send(w, MOVE, _vp(w, 600, 500), NOB, LEFT)
    assert item.label_rect().center().y() > 320
    _assert_on_label(w, item)
    _send(w, RELEASE, _vp(w, 600, 500), LEFT, NOB)
    QTest.qWait(1)
    _assert_on_label(w, item)


@pytest.mark.parametrize("type_name", LINE_TYPES)
def test_undo_removes_the_whole_object_during_the_drag(win: Any, type_name: str) -> None:
    w = win
    obj, item = _add(w, type_name)
    p = _start_live_drag(w, item)
    _undo(w)
    assert obj not in w.scene.document.objects
    assert [i for i in w.scene.items() if isinstance(i, _HandleItem)] == []
    assert w.scene.active_handle_owner is None
    index = w.undo_stack.index()
    _send(w, MOVE, p + QPoint(10, 0), NOB, LEFT)
    _send(w, RELEASE, p, LEFT, NOB)
    assert w.undo_stack.index() == index and w.undo_stack.canRedo()


@pytest.mark.parametrize("type_name", LINE_TYPES)
def test_handle_follows_a_moving_target(win: Any, type_name: str) -> None:
    w = win
    d = w.scene.document
    rect = RectObject(id=d.new_id(), x=600, y=260, width=80, height=80)
    w.undo_stack.push(AddObjectCommand(d, rect))
    key = "target_id" if type_name == "connector" else "p2_id"
    anchor = "target_anchor" if type_name == "connector" else "p2_anchor"
    obj, item = _add(w, type_name, **{key: rect.id, anchor: "left"})
    before = item.label_rect().center()
    _set(w, rect, "y", 460.0)
    assert item.label_rect().center().y() > before.y() + 50
    _assert_on_label(w, item)
    _undo(w)
    _assert_on_label(w, item)


def test_handle_follows_a_reroute_around_an_obstacle(win: Any) -> None:
    w = win
    obj, item = _add(w, "connector", ends=([200.0, 200.0], [600.0, 500.0]), routing="orthogonal")
    before = item.label_rect().center()
    d = w.scene.document
    w.undo_stack.push(
        AddObjectCommand(d, RectObject(id=d.new_id(), x=360, y=300, width=80, height=100))
    )
    QTest.qWait(10)  # 経路の再計算は次のイベントループ
    assert item.label_rect().center() != before
    _assert_on_label(w, item)


# -- ドラッグ -------------------------------------------------------------


@pytest.mark.parametrize("type_name", LINE_TYPES)
def test_drag_along_and_off_the_line_is_one_undo_each(win: Any, type_name: str) -> None:
    w = win
    obj, item = _add(w, type_name)
    index = w.undo_stack.index()
    _drag(w, item, -100, 0)
    assert obj.label_position == pytest.approx(0.25, abs=0.01)
    assert obj.label_offset == [0.0, 0.0]
    assert w.undo_stack.index() == index + 1
    _assert_on_label(w, item)
    _drag(w, item, 0, -40)
    assert obj.label_offset == pytest.approx([0.0, -40.0], abs=1.5)
    assert w.undo_stack.index() == index + 2
    _assert_on_label(w, item)
    assert item.live_label() == (None, None)
    _undo(w)
    assert obj.label_offset == [0.0, 0.0]
    assert obj.label_position == pytest.approx(0.25, abs=0.01)
    _undo(w)
    assert obj.label_position == 0.5
    _assert_on_label(w, item)


def test_drag_follows_an_orthogonal_route(win: Any) -> None:
    w = win
    obj, item = _add(w, "connector", ends=([200.0, 200.0], [600.0, 500.0]), routing="orthogonal")
    points = item._label_points()
    assert len(points) > 2
    start = item.label_rect().center()
    assert start.x() == pytest.approx(400.0, abs=1.0)  # 中央は縦の区間の上
    _drag(w, item, 0, 100)
    assert obj.label_position > 0.55 and obj.label_offset == [0.0, 0.0]
    assert item.label_rect().center().x() == pytest.approx(400.0, abs=1.0)
    assert item.label_rect().center().y() == pytest.approx(start.y() + 100, abs=2.0)
    _assert_on_label(w, item)


@pytest.mark.parametrize("zoom", [0.5, 1.0, 2.0])
def test_snap_to_the_line_uses_screen_pixels(win: Any, zoom: float) -> None:
    w = win
    obj, item = _add(w, "line", label_offset=[0.0, -40.0])
    _zoom(w, zoom)
    _drag(w, item, 0, 40 - 4 / zoom)  # 線から画面 4px
    assert obj.label_offset == [0.0, 0.0]
    _drag(w, item, 0, -10 / zoom)  # 画面 10px
    assert obj.label_offset == pytest.approx([0.0, -10 / zoom], abs=1.5 / zoom)


def test_alt_move_event_does_not_snap(win: Any) -> None:
    w = win
    obj, item = _add(w, "arrow", label_offset=[0.0, -40.0])
    start = _grab(w, item)
    end = start + QPoint(0, 36)
    vp = w.view.viewport()
    QApplication.sendEvent(
        vp,
        QMouseEvent(
            MOVE,
            QPointF(end),
            QPointF(vp.mapToGlobal(end)),
            NOB,
            LEFT,
            Qt.KeyboardModifier.AltModifier,
        ),
    )
    _send(w, RELEASE, end, LEFT, NOB)
    assert obj.label_offset == pytest.approx([0.0, -4.0], abs=1.0)


@pytest.mark.parametrize("type_name", LINE_TYPES)
def test_click_or_jitter_does_not_push(win: Any, type_name: str) -> None:
    w = win
    obj, item = _add(w, type_name, label_offset=[0.0, -3.0])  # 吸着圏内でも動かない
    index = w.undo_stack.index()
    p = _grab(w, item)
    _send(w, RELEASE, p, LEFT, NOB)
    p = _grab(w, item)
    _send(w, MOVE, p + QPoint(1, 1), NOB, LEFT)
    _send(w, RELEASE, p + QPoint(1, 1), LEFT, NOB)
    assert w.undo_stack.index() == index
    assert obj.label_offset == [0.0, -3.0] and obj.label_position == 0.5


@pytest.mark.parametrize("type_name", LINE_TYPES)
def test_busy_gate_during_the_drag(win: Any, type_name: str) -> None:
    w = win
    obj, item = _add(w, type_name)
    handles = item._handles
    vp = w.view.viewport()
    (handle,) = _label_handles(w, item)
    p = w.view.mapFromScene(handle.pos())
    QTest.mousePress(vp, LEFT, NOMOD, p)  # QApplication.mouseButtons() も立つ
    assert w.scene.active_handle_owner is handles
    assert busy_state(w)["busy"]
    QTest.mouseRelease(vp, LEFT, NOMOD, p)
    assert w.scene.active_handle_owner is None
    assert not busy_state(w)["busy"]


# -- 途中で打ち切る -------------------------------------------------------


def _start_live_drag(w: Any, item: Any) -> QPoint:
    p = _grab(w, item)
    _send(w, MOVE, p + QPoint(-60, -30), NOB, LEFT)
    assert item.live_label() != (None, None)
    _assert_on_label(w, item)
    return p + QPoint(-60, -30)


@pytest.mark.parametrize("type_name", LINE_TYPES)
def test_cancel_and_lost_release_restore_the_model(win: Any, type_name: str) -> None:
    w = win
    obj, item = _add(w, type_name)
    index = w.undo_stack.index()
    p = _start_live_drag(w, item)
    w.scene.cancel_handle_drag()
    assert item.live_label() == (None, None)
    _assert_on_label(w, item)
    _send(w, RELEASE, p, LEFT, NOB)

    p = _start_live_drag(w, item)
    _send(w, MOVE, p, NOB, NOB)  # release の取りこぼし
    assert item.live_label() == (None, None)
    assert w.scene.active_handle_owner is None
    _assert_on_label(w, item)
    assert w.undo_stack.index() == index


@pytest.mark.parametrize("type_name", LINE_TYPES)
def test_deselect_during_the_drag(win: Any, type_name: str) -> None:
    w = win
    obj, item = _add(w, type_name)
    index = w.undo_stack.index()
    handles = item._handles
    p = _start_live_drag(w, item)
    w.scene.clearSelection()
    assert item.live_label() == (None, None)
    assert _handles(w, item) == [] and w.scene.active_handle_owner is None
    _send(w, MOVE, p + QPoint(10, 0), NOB, LEFT)
    _send(w, RELEASE, p, LEFT, NOB)
    handles.cancel_drag()  # 破棄済みのセットは何も戻さない
    assert _handles(w, item) == []
    assert w.undo_stack.index() == index


@pytest.mark.parametrize("type_name", LINE_TYPES)
def test_undo_removes_the_label_during_the_drag(win: Any, type_name: str) -> None:
    w = win
    obj, item = _add(w, type_name, label="")
    _set(w, obj, "label", "ABC")
    index = w.undo_stack.index()
    p = _start_live_drag(w, item)
    _undo(w)
    assert obj.label == ""
    assert _label_handles(w, item) == [] and w.scene.active_handle_owner is None
    assert item.live_label() == (None, None)
    _send(w, MOVE, p + QPoint(10, 0), NOB, LEFT)
    _send(w, RELEASE, p, LEFT, NOB)
    assert w.undo_stack.index() == index - 1 and w.undo_stack.canRedo()
    w.undo_stack.redo()
    QTest.qWait(1)
    _assert_on_label(w, item)
    assert obj.label_position == 0.5 and obj.label_offset == [0.0, 0.0]


@pytest.mark.parametrize("key,value", [("locked", True), ("visible", False)])
@pytest.mark.parametrize("type_name", LINE_TYPES)
def test_target_becomes_locked_or_hidden_during_the_drag(
    win: Any, type_name: str, key: str, value: bool
) -> None:
    w = win
    obj, item = _add(w, type_name, **{key: value})
    _set(w, obj, key, not value)
    item.setSelected(True)
    QTest.qWait(1)
    index = w.undo_stack.index()
    p = _start_live_drag(w, item)
    _undo(w)
    _send(w, RELEASE, p, LEFT, NOB)
    assert item.live_label() == (None, None)
    assert _handles(w, item) == []
    assert w.undo_stack.index() == index - 1 and w.undo_stack.canRedo()
    assert obj.label_position == 0.5 and obj.label_offset == [0.0, 0.0]


@pytest.mark.parametrize("type_name", ["line", "arrow"])
def test_label_vanishing_keeps_an_endpoint_drag_registered(win: Any, type_name: str) -> None:
    w = win
    obj, item = _add(w, type_name, label="")
    _set(w, obj, "label", "ABC")
    handles = item._handles
    _send(w, PRESS, _vp(w, 600, 300), LEFT, LEFT)
    _send(w, MOVE, _vp(w, 600, 400), NOB, LEFT)
    _undo(w)
    assert _label_handles(w, item) == []
    assert w.scene.active_handle_owner is handles
    _send(w, RELEASE, _vp(w, 600, 400), LEFT, NOB)
    assert shiboken6.isValid(item)
