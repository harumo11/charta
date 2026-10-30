"""要望レビュー 4 巡目の所見（R4-ABORT-1/2, R4-CONN-1/2）の回帰テスト。"""

from __future__ import annotations

from typing import Any

import pytest
import shiboken6
from PySide6.QtCore import QEvent, QPoint, QPointF, Qt
from PySide6.QtGui import QColor, QImage, QMouseEvent, QPainter, QUndoStack
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from app.commands.commands import AddObjectCommand
from app.model.document import Document
from app.model.objects import ConnectorObject, LineObject, RectObject
from app.scene.canvas_scene import CanvasScene
from app.ui.main_window import MainWindow

LEFT = Qt.MouseButton.LeftButton
NOB = Qt.MouseButton.NoButton
NOMOD = Qt.KeyboardModifier.NoModifier


@pytest.fixture
def window(qapp: Any) -> Any:
    w = MainWindow()
    w.resize(1400, 900)
    w.show()
    QTest.qWait(30)
    w._replace_document(Document())
    w.scene.set_snap_enabled(False)
    w.view._apply_zoom_factor(1.0 / w.view.transform().m11())
    w.view.centerOn(QPointF(400.0, 450.0))
    QTest.qWait(0)
    yield w
    if shiboken6.isValid(w):
        w.close()


def _send(w: Any, typ: QEvent.Type, sp: tuple[float, float], button: Any, buttons: Any) -> None:
    vp = w.view.viewport()
    p = QPoint(w.view.mapFromScene(QPointF(*sp)))
    QApplication.sendEvent(
        vp, QMouseEvent(typ, QPointF(p), QPointF(vp.mapToGlobal(p)), button, buttons, NOMOD)
    )


def _lost_release(w: Any, press: tuple[float, float]) -> None:
    """press → 左押下中の move 数回 → 左 release を取りこぼして NoButton の hover move。"""
    _send(w, QEvent.Type.MouseButtonPress, press, LEFT, LEFT)
    for i in range(1, 4):
        _send(w, QEvent.Type.MouseMove, (press[0] + 10 * i, press[1] + 10 * i), NOB, LEFT)
    _send(w, QEvent.Type.MouseMove, (press[0] + 300, press[1] + 200), NOB, NOB)
    _send(w, QEvent.Type.MouseMove, (press[0] + 310, press[1] + 210), NOB, NOB)


def test_lost_release_on_empty_space_frees_busy_gate(window: Any) -> None:
    """R4-ABORT-1: 空所（ラバーバンド）で release を取りこぼしても busy ゲートが開く。"""
    w = window
    _send(w, QEvent.Type.MouseButtonPress, (700, 700), LEFT, LEFT)
    _send(w, QEvent.Type.MouseMove, (710, 710), NOB, LEFT)
    assert w.tool_manager.is_interacting()
    _send(w, QEvent.Type.MouseMove, (900, 800), NOB, NOB)
    assert not w.tool_manager.is_interacting()


def test_lost_release_on_handle_frees_busy_gate_and_restores_rect(window: Any) -> None:
    """R4-ABORT-1/2: ハンドルドラッグ中の release 取りこぼし。busy が開き、
    ライブのサイズがモデルへ戻り、undo は積まれない。"""
    w = window
    d = w.scene.document
    r = RectObject(id=d.new_id(), x=300, y=300, width=100, height=80)
    w.undo_stack.push(AddObjectCommand(d, r))
    item = w.scene.item_for(r)
    item.setSelected(True)
    QTest.qWait(1)
    n0 = w.undo_stack.count()
    _lost_release(w, (400, 380))
    assert (r.width, r.height) == (100, 80)
    live = item.live_geometry()
    assert (live["width"], live["height"]) == (100, 80)
    assert w.undo_stack.count() == n0
    assert not w.tool_manager.is_interacting()
    assert w.scene.active_handle_owner is None
    # ハンドルもモデルの角（400,380）へ戻っている
    br = item._handles._handles["br"]
    assert (round(br.pos().x()), round(br.pos().y())) == (400, 380)


def test_lost_release_on_line_endpoint_restores_live_points(window: Any) -> None:
    """R4-ABORT-2: 端点ハンドルのライブ座標も破棄される。"""
    w = window
    d = w.scene.document
    ln = LineObject(id=d.new_id(), p1=[100, 600], p2=[300, 650])
    w.undo_stack.push(AddObjectCommand(d, ln))
    item = w.scene.item_for(ln)
    item.setSelected(True)
    QTest.qWait(1)
    n0 = w.undo_stack.count()
    _lost_release(w, (300, 650))
    assert item._live_p2 is None
    assert ln.p2 == [300, 650]
    assert w.undo_stack.count() == n0
    assert not w.tool_manager.is_interacting()


def test_normal_handle_drag_still_commits(window: Any) -> None:
    """自己修復は正常な release を妨げない。"""
    w = window
    d = w.scene.document
    r = RectObject(id=d.new_id(), x=300, y=300, width=100, height=80)
    w.undo_stack.push(AddObjectCommand(d, r))
    w.scene.item_for(r).setSelected(True)
    QTest.qWait(1)
    _send(w, QEvent.Type.MouseButtonPress, (400, 380), LEFT, LEFT)
    _send(w, QEvent.Type.MouseMove, (430, 410), NOB, LEFT)
    _send(w, QEvent.Type.MouseButtonRelease, (430, 410), LEFT, NOB)
    assert (r.width, r.height) == (130, 110)
    assert w.scene.active_handle_owner is None


def _fold_scene(sw: float, size: float, gap: float) -> tuple[Any, Any]:
    doc = Document()
    a = RectObject(id=doc.new_id(), x=100, y=50, width=40, height=40, fill=None, stroke=None)
    b = RectObject(id=doc.new_id(), x=100, y=90 + gap, width=40, height=40, fill=None, stroke=None)
    doc.add_object(a)
    doc.add_object(b)
    c = ConnectorObject(
        id=doc.new_id(),
        source_id=a.id,
        target_id=b.id,
        stroke_width=sw,
        arrow_size=size,
        source_anchor="bottom",
        target_anchor="top",
    )
    doc.add_object(c)
    scene = CanvasScene(doc)
    scene.set_undo_stack(QUndoStack())
    return scene, scene.item_for(c)


def test_connector_fold_does_not_spike_past_tip(qapp: Any) -> None:
    """R4-CONN-1: 縦一直線・間隔 20・sw14・size20 の 180° 折り返しで、塗られた
    インクが boundingRect に収まり、矢じりの先端（tip_y=110）を越えない。"""
    _scene, item = _fold_scene(14.0, 20.0, 20.0)
    img = QImage(300, 300, QImage.Format.Format_ARGB32)
    img.fill(QColor("white"))
    p = QPainter(img)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    item.paint(p, None)
    p.end()
    ys = [y for y in range(300) for x in range(300) if img.pixelColor(x, y).red() < 128]
    tip_y = 110
    assert max(ys) <= tip_y + 1
    br = item.boundingRect()
    assert min(ys) >= br.top() - 1 and max(ys) <= br.bottom() + 1


def test_connector_hit_shape_includes_right_angle_outer_corner(qapp: Any) -> None:
    """R4-CONN-2: 太線の直角の外側の角の先端も shape に入る（描画の join と同じ）。"""
    doc = Document()
    a = RectObject(id=doc.new_id(), x=0, y=0, width=20, height=20, fill=None, stroke=None)
    b = RectObject(id=doc.new_id(), x=200, y=160, width=20, height=20, fill=None, stroke=None)
    doc.add_object(a)
    doc.add_object(b)
    c = ConnectorObject(
        id=doc.new_id(), source_id=a.id, target_id=b.id, arrow_end="none", stroke_width=30.0
    )
    doc.add_object(c)
    scene = CanvasScene(doc)
    scene.set_undo_stack(QUndoStack())
    item = scene.item_for(c)
    (_x0, _y0), (x1, y1), (x2, y2) = item._points[:3]
    sx = 1 if x1 >= _x0 else -1
    sy = 1 if y2 >= y1 else -1
    # 外側の角: 折れ点から軸方向の反対へ半幅・折れ後の反対へ半幅
    corner = QPointF(x1 + sx * 14.0, y1 - sy * 14.0)
    assert item.shape().contains(corner)
