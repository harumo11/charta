"""release 取りこぼし自己修復の取りこぼし（R5-1 / R5-2）。

R5-1: ドラッグ中に破棄されたハンドルセットが `active_handle_owner` に残ると、後の
      取りこぼし自己修復が死んだセットの `cancel_drag` → `place()` で孤児ハンドルを蘇らせる。
R5-2: 作図ツールの下書きが取りこぼし後も残り、busy ゲートが閉じたままになる。
"""

from __future__ import annotations

import pytest
from PySide6.QtCore import QEvent, QPoint, QPointF, Qt
from PySide6.QtGui import QMouseEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from app.commands.commands import AddObjectCommand, SetPropertyCommand
from app.model.document import Document
from app.model.objects import RectObject
from app.scene.handles import _HandleItem
from app.ui.main_window import MainWindow

LEFT = Qt.MouseButton.LeftButton
NOB = Qt.MouseButton.NoButton
NOMOD = Qt.KeyboardModifier.NoModifier


def _send(w, typ, sp, button, buttons):
    vp = w.view.viewport()
    p = QPoint(w.view.mapFromScene(QPointF(*sp)))
    QApplication.sendEvent(
        vp, QMouseEvent(typ, QPointF(p), QPointF(vp.mapToGlobal(p)), button, buttons, NOMOD)
    )


def _handles(w):
    return [i for i in w.scene.items() if isinstance(i, _HandleItem)]


@pytest.fixture
def win(qapp, tmp_path, monkeypatch):
    monkeypatch.setenv("CHARTA_CONFIG_DIR", str(tmp_path))
    w = MainWindow()
    w.resize(1400, 900)
    w.show()
    QTest.qWait(30)
    w._replace_document(Document())
    w.scene.set_snap_enabled(False)
    w.view._apply_zoom_factor(1.0 / w.view.transform().m11())
    w.view.centerOn(QPointF(400.0, 450.0))
    w.view.setFocus()
    QTest.qWait(1)
    yield w
    w.close()


def _lost_release_elsewhere(w):
    _send(w, QEvent.Type.MouseButtonPress, (900, 800), LEFT, LEFT)
    _send(w, QEvent.Type.MouseMove, (910, 810), NOB, LEFT)
    _send(w, QEvent.Type.MouseMove, (1000, 850), NOB, NOB)
    QTest.qWait(1)


def test_ctrl_z_relock_mid_drag_leaves_no_orphan_handles(win):
    w = win
    d = w.scene.document
    r = RectObject(id=d.new_id(), x=300, y=300, width=100, height=80, locked=True)
    w.undo_stack.push(AddObjectCommand(d, r))
    w.undo_stack.push(SetPropertyCommand(d, r, "locked", False, True))
    item = w.scene.item_for(r)
    item.setSelected(True)
    QTest.qWait(1)
    stale = item._handles
    _send(w, QEvent.Type.MouseButtonPress, (400, 380), LEFT, LEFT)
    _send(w, QEvent.Type.MouseMove, (420, 400), NOB, LEFT)
    QTest.keyClick(w.view, Qt.Key.Key_Z, Qt.KeyboardModifier.ControlModifier)
    QTest.qWait(1)
    _send(w, QEvent.Type.MouseButtonRelease, (430, 410), LEFT, NOB)
    QTest.qWait(1)
    assert w.scene.active_handle_owner is not stale
    _lost_release_elsewhere(w)
    assert _handles(w) == []
    # 破棄済みセットを直接 cancel しても何も戻さない（防御）
    stale.cancel_drag()
    assert _handles(w) == []


def test_detach_clears_active_owner(win):
    w = win
    d = w.scene.document
    r = RectObject(id=d.new_id(), x=300, y=300, width=100, height=80)
    w.undo_stack.push(AddObjectCommand(d, r))
    item = w.scene.item_for(r)
    item.setSelected(True)
    QTest.qWait(1)
    hs = item._handles
    w.scene.active_handle_owner = hs
    hs.destroy()
    assert w.scene.active_handle_owner is None


@pytest.mark.parametrize("tool", ["rect", "line", "arrow", "freehand", "connector", "text"])
def test_lost_release_discards_drawing_draft(win, tool):
    w = win
    tm = w.tool_manager
    tm.set_tool(tool)
    n0 = len(w.scene.document.objects)
    _send(w, QEvent.Type.MouseButtonPress, (300, 300), LEFT, LEFT)
    _send(w, QEvent.Type.MouseMove, (350, 350), NOB, LEFT)
    _send(w, QEvent.Type.MouseMove, (450, 420), NOB, LEFT)
    assert tm.is_interacting()
    _send(w, QEvent.Type.MouseMove, (700, 600), NOB, NOB)
    _send(w, QEvent.Type.MouseMove, (710, 610), NOB, NOB)
    QTest.qWait(1)
    assert not tm.is_interacting()
    assert tm._preview_item is None
    assert tm._freehand_preview is None
    assert len(w.scene.document.objects) == n0


@pytest.mark.parametrize("key", [Qt.Key.Key_Escape, Qt.Key.Key_Return])
def test_crop_key_mid_handle_drag_leaves_no_orphan_handles(win, tmp_path, key):
    from app.model.objects import ImageObject
    from app.model.serialize import import_image, save_document
    from tests.test_image import _make_source_image

    w = win
    doc = Document()
    save_document(doc, tmp_path / "proj")
    src = tmp_path / "src.png"
    _make_source_image(src, w=400, h=300)
    rel = import_image(doc, str(src))
    w._replace_document(doc)
    d = w.scene.document
    obj = ImageObject(id=d.new_id(), src=rel, x=200, y=200, width=400, height=300)
    w.undo_stack.push(AddObjectCommand(d, obj))
    w.scene.set_snap_enabled(False)
    w.view._apply_zoom_factor(1.0 / w.view.transform().m11())
    w.view.centerOn(QPointF(400.0, 450.0))
    w.view.setFocus()
    QTest.qWait(1)
    item = w.scene.item_for(obj)
    item.setSelected(True)
    item.begin_crop()
    QTest.qWait(1)
    stale = item._crop_overlay._handles
    br = stale._handles["br"]
    bp = (br.scenePos().x(), br.scenePos().y())
    _send(w, QEvent.Type.MouseButtonPress, bp, LEFT, LEFT)
    _send(w, QEvent.Type.MouseMove, (bp[0] - 50, bp[1] - 50), NOB, LEFT)
    QTest.keyClick(w.view, key)
    QTest.qWait(1)
    _send(w, QEvent.Type.MouseButtonRelease, (bp[0] - 60, bp[1] - 60), LEFT, NOB)
    QTest.qWait(1)
    assert w.scene.active_handle_owner is not stale
    item.begin_crop()
    QTest.qWait(1)
    _lost_release_elsewhere(w)
    item.commit_crop()
    w.scene.clearSelection()
    QTest.qWait(1)
    assert _handles(w) == []
