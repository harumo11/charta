"""Alt を押しながらのドラッグですべての吸着を無視する（要望2、2026-10-30）の回帰テスト。

対象: スマートガイド/グリッド（移動・複数・グループ・line 本体・リサイズ・rect 作図）、
端点の磁石（line/connector のハンドル・作図の始点）、コネクタ端点の胴体ドロップ自動接続、
ドラッグ中の Alt 押下/解放によるプレビューの即時切替。

マウスは `QApplication.sendEvent` で修飾キー付きの実イベントを viewport へ送る
（`QTest.mouseMove` は修飾キーを渡せないため）。Alt のキーは `QTest.keyPress/keyRelease`
を view へ送る。
"""

from __future__ import annotations

from typing import Any

import pytest
import shiboken6
from PySide6.QtCore import QEvent, QPoint, QPointF, Qt
from PySide6.QtGui import QFocusEvent, QMouseEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from app.commands.commands import AddObjectCommand
from app.model.document import Document
from app.model.objects import ConnectorObject, LineObject, RectObject
from app.scene.snapping import guides_active, magnet_active
from app.ui.main_window import MainWindow

ALT = Qt.KeyboardModifier.AltModifier
SHIFT = Qt.KeyboardModifier.ShiftModifier
NONE = Qt.KeyboardModifier.NoModifier


@pytest.fixture
def window(qapp: Any) -> Any:
    w = MainWindow()
    w.resize(1400, 900)
    w.show()
    QTest.qWait(30)
    w._replace_document(Document())
    w.scene.set_snap_enabled(True)
    w.view._apply_zoom_factor(1.0 / w.view.transform().m11())
    w.view.centerOn(QPointF(400.0, 450.0))
    QTest.qWait(0)
    yield w
    if shiboken6.isValid(w):
        w.close()


def _vp(w: Any, x: float, y: float) -> QPoint:
    return w.view.mapFromScene(QPointF(x, y))


def _send(
    w: Any,
    typ: QEvent.Type,
    pos: QPoint,
    button: Qt.MouseButton,
    buttons: Qt.MouseButton,
    mods: Qt.KeyboardModifier,
) -> None:
    vp = w.view.viewport()
    ev = QMouseEvent(typ, QPointF(pos), QPointF(vp.mapToGlobal(pos)), button, buttons, mods)
    QApplication.sendEvent(vp, ev)


def _press(w: Any, pos: QPoint, mods: Qt.KeyboardModifier = NONE) -> None:
    left = Qt.MouseButton.LeftButton
    _send(w, QEvent.Type.MouseButtonPress, pos, left, left, mods)


def _move(w: Any, pos: QPoint, mods: Qt.KeyboardModifier = NONE) -> None:
    _send(w, QEvent.Type.MouseMove, pos, Qt.MouseButton.NoButton, Qt.MouseButton.LeftButton, mods)


def _release(w: Any, pos: QPoint, mods: Qt.KeyboardModifier = NONE) -> None:
    _send(
        w,
        QEvent.Type.MouseButtonRelease,
        pos,
        Qt.MouseButton.LeftButton,
        Qt.MouseButton.NoButton,
        mods,
    )


def _drag(w: Any, start: QPoint, end: QPoint, mods: Qt.KeyboardModifier = NONE) -> None:
    _press(w, start, mods)
    steps = 6
    for i in range(1, steps + 1):
        _move(
            w,
            QPoint(
                start.x() + (end.x() - start.x()) * i // steps,
                start.y() + (end.y() - start.y()) * i // steps,
            ),
            mods,
        )
    _release(w, end, mods)
    QTest.qWait(0)


def _rect(w: Any, name: str, x: float, y: float, ww: float, hh: float, **kw: Any) -> RectObject:
    d = w.scene.document
    o = RectObject(id=d.new_id(), name=name, x=x, y=y, width=ww, height=hh, **kw)
    w.undo_stack.push(AddObjectCommand(d, o))
    return o


def _line(w: Any, name: str, p1: list[float], p2: list[float], **kw: Any) -> LineObject:
    d = w.scene.document
    o = LineObject(id=d.new_id(), type="line", name=name, p1=p1, p2=p2, **kw)
    w.undo_stack.push(AddObjectCommand(d, o))
    return o


def _select_only(w: Any, *objs: Any) -> None:
    w.scene.clearSelection()
    for obj in objs:
        w.scene.item_for(obj).setSelected(True)
    QTest.qWait(0)


# ---------------------------------------------------------------------------
# 述語（疑似 scene でも落ちない）
# ---------------------------------------------------------------------------


class _Fake:
    def __init__(self, **kw: Any) -> None:
        self.__dict__.update(kw)


def test_predicates_tolerate_fake_scenes() -> None:
    assert guides_active(_Fake(snap_enabled=True)) is True
    assert guides_active(_Fake(snap_enabled=True, snap_bypassed=True)) is False
    assert guides_active(_Fake(snap_enabled=False)) is False
    assert guides_active(object()) is False
    assert magnet_active(_Fake()) is True
    assert magnet_active(_Fake(snap_bypassed=True)) is False
    assert magnet_active(None) is True
    # 吸着 OFF でも磁石は止まらない（従来どおり。Alt だけが止める）。
    assert magnet_active(_Fake(snap_enabled=False)) is True


def test_scene_state_and_guides_cleared(window: Any) -> None:
    s = window.scene
    assert s.guides_active() and s.magnet_active()
    s.set_snap_guides([("v", 1.0)])
    s.set_snap_bypassed(True)
    assert s.snap_guides == []
    assert not s.guides_active() and not s.magnet_active()
    s.set_snap_bypassed(False)
    s.set_snap_enabled(False)
    assert not s.guides_active() and s.magnet_active()


# ---------------------------------------------------------------------------
# 移動
# ---------------------------------------------------------------------------


def _move_rect_case(w: Any, mods: Qt.KeyboardModifier) -> float:
    _rect(w, "B", 400, 300, 200, 100)
    a = _rect(w, "A", 100, 300, 100, 100)
    _select_only(w)
    _drag(w, _vp(w, 150, 350), _vp(w, 150 + 197, 350), mods)
    return a.x


def test_move_snaps_without_alt_and_not_with_alt(window: Any) -> None:
    assert _move_rect_case(window, NONE) == pytest.approx(300.0)


def test_move_alt_ignores_snap(window: Any) -> None:
    assert _move_rect_case(window, ALT) == pytest.approx(297.0)
    assert window.scene.snap_guides == []


def test_multi_selection_move_alt(window: Any) -> None:
    w = window
    _rect(w, "B", 400, 300, 200, 100)
    a = _rect(w, "A", 100, 300, 100, 100)
    c = _rect(w, "C", 100, 500, 100, 100)
    _select_only(w, a, c)
    _drag(w, _vp(w, 150, 350), _vp(w, 150 + 197, 350), ALT)
    assert a.x == pytest.approx(297.0) and c.x == pytest.approx(297.0)
    assert a.y == pytest.approx(300.0) and c.y == pytest.approx(500.0)


def test_multi_selection_move_without_alt_snaps(window: Any) -> None:
    w = window
    _rect(w, "B", 400, 300, 200, 100)
    a = _rect(w, "A", 100, 300, 100, 100)
    c = _rect(w, "C", 100, 500, 100, 100)
    _select_only(w, a, c)
    _drag(w, _vp(w, 150, 350), _vp(w, 150 + 197, 350))
    assert a.x == pytest.approx(300.0) and c.x == pytest.approx(300.0)


def test_group_move_alt(window: Any) -> None:
    w = window
    _rect(w, "B", 400, 300, 200, 100)
    a = _rect(w, "A", 100, 300, 100, 100, group_id=77)
    c = _rect(w, "C", 100, 500, 100, 100, group_id=77)
    _select_only(w)
    _drag(w, _vp(w, 150, 350), _vp(w, 150 + 197, 350), ALT)
    assert a.x == pytest.approx(297.0) and c.x == pytest.approx(297.0)


def test_line_body_move_alt(window: Any) -> None:
    w = window
    _rect(w, "B", 400, 300, 200, 100)
    ln = _line(w, "L", [100.0, 600.0], [200.0, 650.0])
    _select_only(w)
    _drag(w, _vp(w, 150, 625), _vp(w, 150 + 197, 625), ALT)
    assert ln.p1[0] == pytest.approx(297.0)
    assert ln.p2[0] == pytest.approx(397.0)


def test_line_body_move_without_alt_snaps(window: Any) -> None:
    w = window
    _rect(w, "B", 400, 300, 200, 100)
    ln = _line(w, "L", [100.0, 600.0], [200.0, 650.0])
    _select_only(w)
    _drag(w, _vp(w, 150, 625), _vp(w, 150 + 197, 625))
    assert ln.p1[0] == pytest.approx(300.0)


# ---------------------------------------------------------------------------
# リサイズ・作図
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(("mods", "expect_w"), [(NONE, 300.0), (ALT, 297.0)])
def test_resize_edge_snap(window: Any, mods: Qt.KeyboardModifier, expect_w: float) -> None:
    w = window
    _rect(w, "B", 400, 300, 200, 100)
    r = _rect(w, "R", 100, 300, 100, 100)
    _select_only(w, r)
    _drag(w, _vp(w, 200, 400), _vp(w, 397, 400), mods)
    assert r.width == pytest.approx(expect_w)


@pytest.mark.parametrize(("mods", "expect_w"), [(NONE, 300.0), (ALT, 297.0)])
def test_rect_creation_corner_snap(window: Any, mods: Qt.KeyboardModifier, expect_w: float) -> None:
    w = window
    _rect(w, "B", 400, 300, 200, 100)
    w.tool_manager.set_tool("rect")
    before = {o.id for o in w.scene.document.objects}
    _drag(w, _vp(w, 100, 700), _vp(w, 397, 800), mods)
    new = [o for o in w.scene.document.objects if o.id not in before]
    assert len(new) == 1
    assert new[0].x + new[0].width == pytest.approx(100.0 + expect_w)


def test_resize_alt_released_mid_drag_snaps_again(window: Any) -> None:
    """押下時に Alt でも、離せば吸着へ戻れる（候補は Alt と無関係に集める）。"""
    w = window
    _rect(w, "B", 400, 300, 200, 100)
    r = _rect(w, "R", 100, 300, 100, 100)
    _select_only(w, r)
    _press(w, _vp(w, 200, 400), ALT)
    _move(w, _vp(w, 397, 400), ALT)
    _move(w, _vp(w, 397, 400), NONE)
    _release(w, _vp(w, 397, 400), NONE)
    assert r.width == pytest.approx(300.0)


# ---------------------------------------------------------------------------
# 端点の磁石
# ---------------------------------------------------------------------------


def test_line_endpoint_alt_does_not_bind(window: Any) -> None:
    w = window
    t = _rect(w, "T", 400, 300, 200, 100)
    ln = _line(w, "L", [100.0, 350.0], [300.0, 350.0])
    _select_only(w, ln)
    _drag(w, _vp(w, 300, 350), _vp(w, 404, 352), ALT)
    assert ln.p2_id is None
    assert list(ln.p2) == pytest.approx([404.0, 352.0], abs=1.0)
    assert t.id  # 接着先は無傷


def test_line_endpoint_without_alt_binds(window: Any) -> None:
    w = window
    t = _rect(w, "T", 400, 300, 200, 100)
    ln = _line(w, "L", [100.0, 350.0], [300.0, 350.0])
    _select_only(w, ln)
    _drag(w, _vp(w, 300, 350), _vp(w, 404, 352))
    assert ln.p2_id == t.id


def test_bound_endpoint_alt_drag_detaches(window: Any) -> None:
    w = window
    t = _rect(w, "T", 400, 300, 200, 100)
    ln = _line(w, "L", [100.0, 350.0], [400.0, 350.0], p2_id=t.id, p2_anchor="left")
    _select_only(w, ln)
    _drag(w, _vp(w, 400, 350), _vp(w, 404, 352), ALT)
    assert ln.p2_id is None


def test_shift_alt_keeps_45_constraint_without_magnet(window: Any) -> None:
    w = window
    _rect(w, "T", 400, 300, 200, 100)
    ln = _line(w, "L", [100.0, 350.0], [300.0, 350.0])
    _select_only(w, ln)
    _drag(w, _vp(w, 300, 350), _vp(w, 404, 380), SHIFT | ALT)
    assert ln.p2_id is None
    assert ln.p2[1] == pytest.approx(350.0)  # 水平へ制約済み


def test_draw_line_start_alt_does_not_bind(window: Any) -> None:
    w = window
    t = _rect(w, "T", 400, 300, 200, 100)
    # 対照: Alt なしなら始点が接着する。
    w.tool_manager.set_tool("line")
    before = {o.id for o in w.scene.document.objects}
    _drag(w, _vp(w, 404, 352), _vp(w, 700, 552))
    new = [o for o in w.scene.document.objects if o.id not in before]
    assert len(new) == 1 and new[0].p1_id == t.id
    # Alt あり: 始点は生の位置のまま（接着しない）。作図後は select へ戻るので再選択する。
    w.tool_manager.set_tool("line")
    before = {o.id for o in w.scene.document.objects}
    _drag(w, _vp(w, 404, 352), _vp(w, 700, 252), ALT)
    new = [o for o in w.scene.document.objects if o.id not in before]
    assert len(new) == 1 and new[0].p1_id is None
    assert list(new[0].p1) == pytest.approx([404.0, 352.0], abs=1.0)


def test_draw_line_end_alt_does_not_bind(window: Any) -> None:
    w = window
    _rect(w, "T", 400, 300, 200, 100)
    w.tool_manager.set_tool("line")
    before = {o.id for o in w.scene.document.objects}
    _drag(w, _vp(w, 100, 352), _vp(w, 404, 352), ALT)
    new = [o for o in w.scene.document.objects if o.id not in before]
    assert len(new) == 1 and new[0].p2_id is None
    assert list(new[0].p2) == pytest.approx([404.0, 352.0], abs=1.0)


def _connector(w: Any, **kw: Any) -> ConnectorObject:
    d = w.scene.document
    o = ConnectorObject(
        id=d.new_id(),
        source_point=[100.0, 600.0],
        target_point=[300.0, 600.0],
        routing="straight",
        **kw,
    )
    w.undo_stack.push(AddObjectCommand(d, o))
    return o


def test_connector_endpoint_body_drop(window: Any) -> None:
    """胴体の上へのドロップ: Alt なしは nearest で自動接続、Alt ありは接続しない。"""
    w = window
    t = _rect(w, "T", 400, 300, 200, 100)
    c = _connector(w)
    _select_only(w, c)
    _drag(w, _vp(w, 300, 600), _vp(w, 470, 330))
    assert c.target_id == t.id

    c2 = _connector(w)
    _select_only(w, c2)
    _drag(w, _vp(w, 300, 600), _vp(w, 470, 330), ALT)
    assert c2.target_id is None
    assert list(c2.target_point) == pytest.approx([470.0, 330.0], abs=1.0)


def test_connector_endpoint_alt_ignores_magnet(window: Any) -> None:
    w = window
    _rect(w, "T", 400, 300, 200, 100)
    c = _connector(w)
    _select_only(w, c)
    _drag(w, _vp(w, 300, 600), _vp(w, 404, 352), ALT)  # left アンカーの 4px 手前
    assert c.target_id is None


def test_connector_tool_alt_does_not_attach_by_body(window: Any) -> None:
    w = window
    t = _rect(w, "T", 400, 300, 200, 100)
    u = _rect(w, "U", 400, 600, 200, 100)
    w.tool_manager.set_tool("connector")
    before = {o.id for o in w.scene.document.objects}
    _drag(w, _vp(w, 450, 330), _vp(w, 450, 630))
    new = [o for o in w.scene.document.objects if o.id not in before]
    assert len(new) == 1 and (new[0].source_id, new[0].target_id) == (t.id, u.id)
    w.tool_manager.set_tool("connector")  # 作成後は select へ戻る
    before = {o.id for o in w.scene.document.objects}
    _drag(w, _vp(w, 450, 330), _vp(w, 450, 630), ALT)
    new = [o for o in w.scene.document.objects if o.id not in before]
    assert len(new) == 1 and (new[0].source_id, new[0].target_id) == (None, None)


# ---------------------------------------------------------------------------
# ドラッグ中の Alt 押下/解放（マウスを動かさない）
# ---------------------------------------------------------------------------


def test_alt_key_during_drag_reevaluates_preview(window: Any) -> None:
    w = window
    _rect(w, "B", 400, 300, 200, 100)
    a = _rect(w, "A", 100, 300, 100, 100)
    _select_only(w)
    item = w.scene.item_for(a)
    end = _vp(w, 150 + 197, 350)
    _press(w, _vp(w, 150, 350))
    _move(w, QPoint((_vp(w, 150, 350).x() + end.x()) // 2, end.y()))
    _move(w, end)
    assert item.pos().x() == pytest.approx(300.0)
    assert w.scene.snap_guides, "吸着中はガイドが出る"

    QTest.keyPress(w.view, Qt.Key.Key_Alt)  # マウスは動かさない
    assert item.pos().x() == pytest.approx(297.0)
    assert w.scene.snap_guides == []

    QTest.keyRelease(w.view, Qt.Key.Key_Alt)
    assert item.pos().x() == pytest.approx(300.0)
    assert w.scene.snap_guides

    QTest.keyPress(w.view, Qt.Key.Key_Alt)
    assert item.pos().x() == pytest.approx(297.0)
    # release イベント自身の修飾キー（なし）では結果を変えない: 見えていた 297 を確定。
    _release(w, end, NONE)
    QTest.qWait(0)
    assert a.x == pytest.approx(297.0)
    assert not w.scene.snap_bypassed, "release 後は現在の Alt 状態（なし）へ戻る"


def test_alt_release_during_drag_commits_snapped(window: Any) -> None:
    w = window
    _rect(w, "B", 400, 300, 200, 100)
    a = _rect(w, "A", 100, 300, 100, 100)
    _select_only(w)
    end = _vp(w, 150 + 197, 350)
    _press(w, _vp(w, 150, 350), ALT)
    _move(w, end, ALT)
    assert w.scene.item_for(a).pos().x() == pytest.approx(297.0)
    QTest.keyRelease(w.view, Qt.Key.Key_Alt)
    assert w.scene.item_for(a).pos().x() == pytest.approx(300.0)
    _release(w, end, NONE)
    QTest.qWait(0)
    assert a.x == pytest.approx(300.0)


def test_alt_key_during_endpoint_drag_reevaluates_magnet(window: Any) -> None:
    w = window
    t = _rect(w, "T", 400, 300, 200, 100)
    ln = _line(w, "L", [100.0, 350.0], [300.0, 350.0])
    _select_only(w, ln)
    item = w.scene.item_for(ln)
    handles = item._handles
    _press(w, _vp(w, 300, 350))
    _move(w, _vp(w, 350, 351))
    _move(w, _vp(w, 404, 352))
    assert item._snap_target == (t.id, "left")
    live = item.live_geometry()
    assert live["p2"] == pytest.approx([400.0, 350.0], abs=0.5)

    QTest.keyPress(w.view, Qt.Key.Key_Alt)
    assert item._snap_target is None
    assert item.live_geometry()["p2"] == pytest.approx([404.0, 352.0], abs=1.0)
    assert handles is not None

    QTest.keyRelease(w.view, Qt.Key.Key_Alt)
    assert item._snap_target == (t.id, "left")
    _release(w, _vp(w, 404, 352), NONE)
    QTest.qWait(0)
    assert ln.p2_id == t.id


def test_focus_out_clears_bypass(window: Any) -> None:
    w = window
    w.scene.set_snap_bypassed(True)
    w.view.focusOutEvent(QFocusEvent(QEvent.Type.FocusOut))
    assert not w.scene.snap_bypassed


# ---------------------------------------------------------------------------
# レビュー所見 REQ2-1 / REQ2-2 / REQ2-3（2026-10-30）
# ---------------------------------------------------------------------------
def _alt_tap(w: Any) -> None:
    QTest.keyPress(w.view, Qt.Key.Key_Alt)
    QTest.keyRelease(w.view, Qt.Key.Key_Alt)


@pytest.mark.parametrize("role", ["br", "rotate"])
def test_alt_tap_on_pressed_handle_without_moving_changes_nothing(window: Any, role: str) -> None:
    """REQ2-1: 押したまま動かさず Alt を叩いても偽の move でリサイズ/回転しない。"""
    w = window
    a = _rect(w, "A", 200.0, 300.0, 100.0, 100.0)
    _select_only(w, a)
    hs = w.scene.item_for(a)._handles
    h = hs._rotate_handle if role == "rotate" else hs._handles[role]
    p = w.view.mapFromScene(h.scenePos()) + QPoint(3, 3)
    n0 = w.undo_stack.count()
    _press(w, p)
    _alt_tap(w)
    _release(w, p)
    assert (a.x, a.y, a.width, a.height, a.rotation) == (200.0, 300.0, 100.0, 100.0, 0.0)
    assert w.undo_stack.count() == n0


def test_alt_tap_on_pressed_bound_endpoint_keeps_binding(window: Any) -> None:
    w = window
    t = _rect(w, "T", 400.0, 300.0, 200.0, 100.0)
    ln = _line(w, "L", [100.0, 350.0], [400.0, 350.0], p2_id=t.id, p2_anchor="left")
    _select_only(w, ln)
    p = _vp(w, 400.0, 350.0) + QPoint(2, 2)
    n0 = w.undo_stack.count()
    _press(w, p)
    QTest.keyPress(w.view, Qt.Key.Key_Alt)
    _release(w, p, ALT)
    QTest.keyRelease(w.view, Qt.Key.Key_Alt)
    assert ln.p2_id == t.id and ln.p2 == [400.0, 350.0]
    assert w.undo_stack.count() == n0


def test_alt_click_on_bound_connector_endpoint_keeps_target(window: Any) -> None:
    """REQ2-2: Alt+クリック（動かさない）で接着済みコネクタ端点が外れない。"""
    w = window
    s = _rect(w, "S", 100.0, 300.0, 100.0, 100.0)
    t = _rect(w, "T", 400.0, 300.0, 200.0, 100.0)
    d = w.scene.document
    c = ConnectorObject(
        id=d.new_id(), name="C", source_id=s.id, target_id=t.id,
        source_anchor="right", target_anchor="left", routing="straight",
    )  # fmt: skip
    w.undo_stack.push(AddObjectCommand(d, c))
    _select_only(w, c)
    _p1, p2 = w.scene.item_for(c).endpoint_scene_points()
    p = _vp(w, p2[0], p2[1]) + QPoint(2, 2)
    n0 = w.undo_stack.count()
    QTest.keyPress(w.view, Qt.Key.Key_Alt)
    _press(w, p, ALT)
    _release(w, p, ALT)
    QTest.keyRelease(w.view, Qt.Key.Key_Alt)
    assert c.target_id == t.id and c.target_anchor == "left"
    assert w.undo_stack.count() == n0


def test_alt_key_while_hovering_updates_line_tool_anchor_hint(window: Any) -> None:
    """REQ2-3: ホバー中（ボタン無し）の Alt 押下/解放でアンカーヒントが出入りする。"""
    w = window
    _rect(w, "B", 400.0, 300.0, 200.0, 100.0)
    tm = w.view.tool_manager
    tm.set_tool("line")
    hover = QEvent.Type.MouseMove
    nb = Qt.MouseButton.NoButton
    _send(w, hover, _vp(w, 380.0, 351.0), nb, nb, NONE)
    _send(w, hover, _vp(w, 402.0, 351.0), nb, nb, NONE)
    assert tm._draw_anchor_hint is not None
    QTest.keyPress(w.view, Qt.Key.Key_Alt)
    assert tm._draw_anchor_hint is None
    QTest.keyRelease(w.view, Qt.Key.Key_Alt)
    assert tm._draw_anchor_hint is not None
