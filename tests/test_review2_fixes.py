"""2 巡目レビューの修正（要望2・要望3）の回帰テスト。

- R3-BSP-STALE-ZOOM: line/connector の boundingRect はビューの拡大率を直接読まない
  （prepareGeometryChange より先に矩形が縮み、BSP に古いエントリが残って UAF する）。
- R3-ANCHORDOT-ROTATE-PREEXISTING: center 接着先の回転でアンカードットが追従する。
- REQ2-R2-1: ドラッグ中の focusOut でプレビューを再評価する。
- REQ2-R2-2: leave 後は古いマウス位置で Alt のホバー再評価をしない。
"""

from __future__ import annotations

from typing import Any

import pytest
import shiboken6
from PySide6.QtCore import QEvent, QPoint, QPointF, QRectF, Qt
from PySide6.QtGui import QFocusEvent, QMouseEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from app.agent.api import AgentAPI
from app.commands.commands import AddObjectCommand
from app.model.document import Document
from app.model.objects import ConnectorObject, LineObject, RectObject
from app.ui.main_window import MainWindow

ALT = Qt.KeyboardModifier.AltModifier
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
    w.view.setFocus()
    yield w
    if shiboken6.isValid(w):
        w.close()


def _zoom(w: Any, z: float) -> None:
    w.view._apply_zoom_factor(z / w.view.transform().m11())
    QTest.qWait(0)


def _send(w: Any, typ: QEvent.Type, pos: QPoint, button: Any, buttons: Any, mods: Any) -> None:
    vp = w.view.viewport()
    ev = QMouseEvent(typ, QPointF(pos), QPointF(vp.mapToGlobal(pos)), button, buttons, mods)
    QApplication.sendEvent(vp, ev)


# ---------------------------------------------------------------------------
# R3-BSP-STALE-ZOOM
# ---------------------------------------------------------------------------


def test_bounding_rect_ignores_live_view_scale(window: Any) -> None:
    """scale() だけでは boundingRect が変わらず、refresh_hit_shape の後で変わる。"""
    w = window
    d = w.scene.document
    line = LineObject(id=d.new_id(), type="arrow", name="L", p1=[50, 50], p2=[200, 80])
    conn_a = RectObject(id=d.new_id(), name="A", x=300, y=300, width=40, height=40)
    conn_b = RectObject(id=d.new_id(), name="B", x=500, y=300, width=40, height=40)
    for o in (line, conn_a, conn_b):
        w.undo_stack.push(AddObjectCommand(d, o))
    con = ConnectorObject(
        id=d.new_id(), type="connector", name="C", source_id=conn_a.id, target_id=conn_b.id
    )
    w.undo_stack.push(AddObjectCommand(d, con))
    QTest.qWait(0)
    _zoom(w, 0.25)
    for o in (line, con):
        item = w.scene.item_for(o)
        before = item.boundingRect()
        # CanvasView の通知（refresh_hit_shape）を経由せず倍率だけ変える
        w.view.scale(16.0, 16.0)
        assert item.boundingRect() == before
        item.refresh_hit_shape()
        assert item.boundingRect() != before
        w.view.scale(1 / 16.0, 1 / 16.0)
        item.refresh_hit_shape()


def test_deleted_lines_leave_no_stale_bsp_entries(window: Any) -> None:
    w = window
    d = w.scene.document
    w.undo_stack.beginMacro("m")
    for k in range(140):
        i, j = k % 20, k // 20
        w.undo_stack.push(
            AddObjectCommand(
                d,
                RectObject(
                    id=d.new_id(), name=f"R{k}", x=20 + i * 95, y=20 + j * 80, width=30, height=20
                ),
            )
        )
    lines = []
    for k in range(10):
        o = LineObject(
            id=d.new_id(),
            type="arrow",
            name=f"L{k}",
            p1=[60 + k * 180, 70],
            p2=[150 + k * 180, 110],
            arrow_end="triangle",
        )
        w.undo_stack.push(AddObjectCommand(d, o))
        lines.append(o)
    w.undo_stack.endMacro()
    QTest.qWait(0)
    _zoom(w, 0.25)
    w.scene.items(QRectF(0, 0, 1, 1))
    old = {o.id: w.scene.item_for(o).sceneBoundingRect() for o in lines}
    _zoom(w, 4.0)
    w.scene.items(QRectF(0, 0, 1, 1))
    QTest.qWait(0)
    kept = [(o, w.scene.item_for(o)) for o in lines]
    w.scene.clearSelection()
    for _, it in kept:
        it.setSelected(True)
    w.delete_selected()
    QTest.qWait(0)
    for o, it in kept:
        hits = w.scene.items(old[o.id], Qt.ItemSelectionMode.IntersectsItemBoundingRect)
        assert not any(h is it for h in hits)


# ---------------------------------------------------------------------------
# R3-ANCHORDOT-ROTATE-PREEXISTING
# ---------------------------------------------------------------------------


def test_anchor_dots_follow_rotation_of_center_bound_target(window: Any) -> None:
    w = window
    api = AgentAPI(w)
    r = api.create_objects(
        items=[
            {"ref": "B", "type": "rect", "x": 600, "y": 300, "width": 120, "height": 80},
            {"ref": "R", "type": "arrow", "p1": [500, 600], "p2": [600, 650]},
        ]
    )
    ids = r["refs"]
    api.update_objects(items=[{"id": ids["R"], "p1_id": ids["B"], "p1_anchor": "center"}])
    api.set_selection([ids["R"]])
    QTest.qWait(0)
    item = w.scene.item_for(next(o for o in w.scene.document.objects if o.id == ids["R"]))
    dot = item._handles._dot_set.dots["anchor:p1:tl"]
    api.update_objects(items=[{"id": ids["B"], "rotation": 30}])
    QTest.qWait(0)
    ex, ey = item.anchor_positions("p1")["tl"]
    assert dot.scenePos().x() == pytest.approx(ex, abs=1e-3)
    assert dot.scenePos().y() == pytest.approx(ey, abs=1e-3)


# ---------------------------------------------------------------------------
# REQ2-R2-1 / REQ2-R2-2
# ---------------------------------------------------------------------------


def _line_drag_setup(w: Any) -> tuple[Any, Any, QPoint, QPoint]:
    d = w.scene.document
    b = RectObject(id=d.new_id(), name="B", x=400, y=300, width=100, height=100)
    w.undo_stack.push(AddObjectCommand(d, b))
    QTest.qWait(0)
    w.tool_manager.set_tool("line")
    start = w.view.mapFromScene(QPointF(100, 351))
    end = w.view.mapFromScene(QPointF(403, 352))
    return b, d, start, end


def test_focus_out_during_drag_reevaluates_preview(window: Any) -> None:
    w = window
    _b, d, start, end = _line_drag_setup(w)
    left = Qt.MouseButton.LeftButton
    _send(w, QEvent.Type.MouseButtonPress, start, left, left, NONE)
    _send(w, QEvent.Type.MouseMove, end, Qt.MouseButton.NoButton, left, ALT)
    assert w.scene.snap_bypassed
    prev = w.tool_manager._preview_item.line().p2()
    assert (prev.x(), prev.y()) == pytest.approx((403.0, 352.0), abs=0.5)  # 生の位置
    QApplication.sendEvent(w.view, QFocusEvent(QEvent.Type.FocusOut))
    assert not w.scene.snap_bypassed
    prev = w.tool_manager._preview_item.line().p2()
    assert (prev.x(), prev.y()) == pytest.approx((400.0, 350.0), abs=0.5)  # 吸着後
    # プレビューが吸着状態へ戻っている = 確定結果（接着）と一致する
    _send(w, QEvent.Type.MouseButtonRelease, end, left, Qt.MouseButton.NoButton, NONE)
    QTest.qWait(0)
    lines = [o for o in d.objects if o.type in ("line", "arrow")]
    assert lines and lines[-1].p2_id is not None
    # 同じ操作を focusOut 無しの Alt のまま確定すると接着しない（プレビューと一致する側）
    w.undo_stack.undo()
    w.tool_manager.set_tool("line")
    _send(w, QEvent.Type.MouseButtonPress, start, left, left, NONE)
    _send(w, QEvent.Type.MouseMove, end, Qt.MouseButton.NoButton, left, ALT)
    _send(w, QEvent.Type.MouseButtonRelease, end, left, Qt.MouseButton.NoButton, ALT)
    QTest.qWait(0)
    lines = [o for o in d.objects if o.type in ("line", "arrow")]
    assert lines and lines[-1].p2_id is None


def test_leave_clears_last_mouse_pos_so_alt_does_not_replay(window: Any) -> None:
    w = window
    _send(
        w,
        QEvent.Type.MouseMove,
        QPoint(300, 300),
        Qt.MouseButton.NoButton,
        Qt.MouseButton.NoButton,
        NONE,
    )
    assert w.view._last_mouse_pos is not None
    QApplication.sendEvent(w.view, QEvent(QEvent.Type.Leave))
    assert w.view._last_mouse_pos is None
    calls: list[Any] = []
    orig = w.view.mouseMoveEvent
    w.view.mouseMoveEvent = lambda ev: (calls.append(ev), orig(ev))  # type: ignore[method-assign]
    QTest.keyPress(w.view, Qt.Key.Key_Alt)
    QTest.keyRelease(w.view, Qt.Key.Key_Alt)
    assert calls == []
