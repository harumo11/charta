"""release 取りこぼし自己修復の取りこぼし（R5-1 / R5-2）。

R5-1: ドラッグ中に破棄されたハンドルセットが `active_handle_owner` に残ると、後の
      取りこぼし自己修復が死んだセットの `cancel_drag` → `place()` で孤児ハンドルを蘇らせる。
R5-2: 作図ツールの下書きが取りこぼし後も残り、busy ゲートが閉じたままになる。
"""

from __future__ import annotations

import pytest
import shiboken6
from PySide6.QtCore import QEvent, QPoint, QPointF, Qt
from PySide6.QtGui import QMouseEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from app.commands.commands import AddObjectCommand, SetPropertyCommand
from app.model.document import Document
from app.model.objects import ConnectorObject, LineObject, RectObject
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


# ----------------------------------------------------------------------
# ドラッグ中の destroy()（複製・選択が外れる undo）の後始末
# ----------------------------------------------------------------------
def _handle_pos(handle):
    p = handle.scenePos()
    return (p.x(), p.y())


def _setup_drag_target(w, kind, undo_prop="locked"):
    """(obj, item, 掴むハンドル, 移動量) を作る。undo 経路用に「ロック解除」
    （`undo_prop="visible"` なら「表示」）を積んでおく。"""
    d = w.scene.document
    if kind in ("resize", "rotate"):
        obj = RectObject(id=d.new_id(), x=300, y=300, width=200, height=100)
    elif kind == "line":
        obj = LineObject(id=d.new_id(), type="arrow", p1=[300, 500], p2=[500, 550])
    else:
        obj = ConnectorObject(id=d.new_id(), source_point=[300, 500], target_point=[500, 550])
    before = undo_prop == "locked"  # locked=True -> False / visible=False -> True
    setattr(obj, undo_prop, before)
    w.undo_stack.push(AddObjectCommand(d, obj))
    w.undo_stack.push(SetPropertyCommand(d, obj, undo_prop, not before, before))
    item = w.scene.item_for(obj)
    item.setSelected(True)
    QTest.qWait(1)
    hs = item._handles
    if kind == "resize":
        handle, delta = hs._handles["br"], (50, 40)
    elif kind == "rotate":
        handle, delta = hs._rotate_handle, (80, 40)
    elif kind == "line":
        handle, delta = hs._handles["p2"], (60, 40)
    else:
        handle, delta = hs._endpoint_handles["target"], (60, 40)
    return obj, item, handle, delta


def _assert_view_matches_model(obj, item, kind):
    if kind in ("resize", "rotate"):
        assert item._resizing is False
        assert item.live_geometry() == item.model_geometry()
    elif kind == "line":
        assert item._live_p1 is None and item._live_p2 is None
        assert item._snap_target is None
        assert item.live_geometry() == item.model_geometry()
    else:
        assert item._live_source is None and item._live_target is None
        assert item._snap_target is None
        p1, p2 = item.endpoint_scene_points()
        assert list(p1) == obj.source_point and list(p2) == obj.target_point


@pytest.mark.parametrize("path", ["duplicate", "undo", "undo_hide", "delete"])
@pytest.mark.parametrize("kind", ["resize", "rotate", "line", "connector"])
def test_destroy_mid_drag_restores_live_state(win, monkeypatch, kind, path):
    w = win
    undo_prop = "visible" if path == "undo_hide" else "locked"
    obj, item, handle, (dx, dy) = _setup_drag_target(w, kind, undo_prop)
    stale = item._handles
    x, y = _handle_pos(handle)
    _send(w, QEvent.Type.MouseButtonPress, (x, y), LEFT, LEFT)
    _send(w, QEvent.Type.MouseMove, (x + dx, y + dy), NOB, LEFT)
    assert w.scene.active_handle_owner is stale
    # 前提: 実際にライブ値がモデルから離れている
    if kind in ("resize", "rotate"):
        assert item.live_geometry() != item.model_geometry()
    elif kind == "line":
        assert item._live_p2 is not None
    else:
        assert item._live_target is not None
    # 吸着中の状態を仕込む（自由端では自然には立たない）
    if kind in ("line", "connector"):
        item._snap_target = (obj.id, "center")
        stale.set_endpoint_snapped("p2" if kind == "line" else "target", True)
        assert handle._pen_color != "#2979FF"
    w.scene.set_snap_guides([("v", 1.0)])
    # 「ロック解除」の undo は sync_from_model の途中で destroy() に入る。再入させない
    reentered = []
    real_sync = item.sync_from_model

    def spy_sync():
        if item._syncing:
            reentered.append(True)
        real_sync()

    monkeypatch.setattr(item, "sync_from_model", spy_sync)

    if path == "duplicate":
        w.duplicate_selection()
    elif path == "delete":
        w.delete_selected()
    else:
        w.undo_stack.undo()  # ロック/非表示に戻る → 選択が外れる
    QTest.qWait(1)

    assert stale._destroyed
    assert reentered == []
    assert item._syncing is False
    assert path == "delete" or not item.isSelected()
    _assert_view_matches_model(obj, item, kind)
    # セット側のドラッグ状態と吸着表示も戻っている
    if kind in ("resize", "rotate"):
        assert stale._old_geom is None and stale._eff_role is None
    else:
        assert handle._pen_color == "#2979FF"
        assert stale._drag_moved is False
    if kind == "line":
        assert stale._old_geom is None and stale._anchor_geom is None
    if kind == "connector":
        assert stale._dragging is False
    assert not w.scene.snap_guides
    assert [h for h in _handles(w) if h.owner is stale] == []
    index, count = w.undo_stack.index(), w.undo_stack.count()

    _send(w, QEvent.Type.MouseMove, (x + dx + 5, y + dy + 5), NOB, LEFT)
    _send(w, QEvent.Type.MouseButtonRelease, (x + dx + 5, y + dy + 5), LEFT, NOB)
    QTest.qWait(1)
    assert (w.undo_stack.index(), w.undo_stack.count()) == (index, count)
    _assert_view_matches_model(obj, item, kind)
    # 古いセットを直接つついても孤児は出ない
    stale.update_positions()
    stale.cancel_drag()
    assert [h for h in _handles(w) if h.owner is stale] == []


@pytest.mark.parametrize("path", ["duplicate", "undo"])
def test_body_drag_snaps_after_destroy_mid_resize(win, path):
    w = win
    d = w.scene.document
    target = RectObject(id=d.new_id(), x=700, y=600, width=100, height=80)
    w.undo_stack.push(AddObjectCommand(d, target))
    obj, item, handle, (dx, dy) = _setup_drag_target(w, "resize")
    x, y = _handle_pos(handle)
    _send(w, QEvent.Type.MouseButtonPress, (x, y), LEFT, LEFT)
    _send(w, QEvent.Type.MouseMove, (x + dx, y + dy), NOB, LEFT)
    if path == "duplicate":
        w.duplicate_selection()
        QTest.qWait(1)
        _send(w, QEvent.Type.MouseButtonRelease, (x + dx, y + dy), LEFT, NOB)
        w.undo_stack.undo()  # 複製を消して掴み直せるようにする
    else:
        w.undo_stack.undo()
        QTest.qWait(1)
        _send(w, QEvent.Type.MouseButtonRelease, (x + dx, y + dy), LEFT, NOB)
        w.undo_stack.redo()  # ロック解除し直す
    w.scene.clearSelection()
    w.scene.set_snap_enabled(True)
    w.scene.set_grid(False, 20)
    QTest.qWait(1)

    # 左辺を target の左辺 (700) の 4px 手前まで運ぶ。プレビューが吸着するはず
    start = (obj.x + 60, obj.y + 50)
    end = (start[0] + (704 - obj.x), start[1])
    _send(w, QEvent.Type.MouseButtonPress, start, LEFT, LEFT)
    _send(w, QEvent.Type.MouseMove, ((start[0] + end[0]) / 2, start[1]), NOB, LEFT)
    _send(w, QEvent.Type.MouseMove, end, NOB, LEFT)
    assert item.pos().x() == pytest.approx(700.0)
    _send(w, QEvent.Type.MouseButtonRelease, end, LEFT, NOB)


@pytest.mark.parametrize("how", ["deselect", "delete"])
@pytest.mark.parametrize("kind", ["resize", "line", "connector"])
def test_destroy_without_drag_does_not_restore(win, monkeypatch, kind, how):
    w = win
    obj, item, handle, _delta = _setup_drag_target(w, kind)
    stale = item._handles
    calls = []
    monkeypatch.setattr(stale, "_discard_drag", lambda: calls.append(1))
    if kind == "connector":
        # 通常のクリック（press→release）の後もドラッグ中扱いが残らない
        x, y = _handle_pos(handle)
        _send(w, QEvent.Type.MouseButtonPress, (x, y), LEFT, LEFT)
        _send(w, QEvent.Type.MouseButtonRelease, (x, y), LEFT, NOB)
        assert stale._dragging is False
    if how == "deselect":
        w.scene.clearSelection()
    else:
        w.delete_selected()
    QTest.qWait(1)
    assert stale._destroyed
    assert calls == []
    assert [h for h in _handles(w) if h.owner is stale] == []


def test_destroyed_anchor_dots_are_not_rebuilt(win):
    w = win
    d = w.scene.document
    r = RectObject(id=d.new_id(), x=300, y=300, width=200, height=100)
    w.undo_stack.push(AddObjectCommand(d, r))
    ln = LineObject(id=d.new_id(), type="arrow", p1=[500, 350], p2=[700, 500])
    ln.p1_id, ln.p1_anchor = r.id, "right"
    w.undo_stack.push(AddObjectCommand(d, ln))
    item = w.scene.item_for(ln)
    item.setSelected(True)
    QTest.qWait(1)
    stale = item._handles
    assert stale._anchor_dots
    w.scene.clearSelection()
    stale._dot_set.sync()
    assert [h for h in _handles(w) if h.owner is stale] == []


def test_anchor_dot_press_is_not_an_endpoint_drag(win):
    w = win
    d = w.scene.document
    r = RectObject(id=d.new_id(), x=300, y=300, width=200, height=100)
    w.undo_stack.push(AddObjectCommand(d, r))
    con = ConnectorObject(id=d.new_id(), source_id=r.id, target_point=[700, 500])
    w.undo_stack.push(AddObjectCommand(d, con))
    item = w.scene.item_for(con)
    item.setSelected(True)
    QTest.qWait(1)
    hs = item._handles
    pos = _handle_pos(hs._anchor_dots["anchor:source:top"])
    _send(w, QEvent.Type.MouseButtonPress, pos, LEFT, LEFT)
    assert con.source_anchor == "top"  # ドットに当たっている
    assert hs._dragging is False
    _send(w, QEvent.Type.MouseButtonRelease, pos, LEFT, NOB)


@pytest.mark.parametrize("path", ["invalid_item", "remove_item", "replace_document"])
@pytest.mark.parametrize("kind", ["resize", "rotate", "line", "connector"])
def test_destroy_mid_drag_when_item_is_gone(win, kind, path):
    """所有者 item が破棄済み・シーン離脱済みでも、ドラッグ中の破棄は例外を出さない。"""
    w = win
    obj, item, handle, (dx, dy) = _setup_drag_target(w, kind)
    stale = item._handles
    x, y = _handle_pos(handle)
    _send(w, QEvent.Type.MouseButtonPress, (x, y), LEFT, LEFT)
    _send(w, QEvent.Type.MouseMove, (x + dx, y + dy), NOB, LEFT)
    assert w.scene.active_handle_owner is stale

    if path == "invalid_item":
        w.scene._items.pop(obj.id)
        shiboken6.delete(item)
        stale.destroy()
        stale.cancel_drag()
    elif path == "remove_item":
        w.scene.removeItem(item)
    else:
        w._replace_document(Document())
    QTest.qWait(1)

    assert stale._destroyed
    assert [h for h in _handles(w) if h.owner is stale] == []
    if path != "invalid_item":
        # item が生きていればライブ値も戻っている
        assert shiboken6.isValid(item)
        _assert_view_matches_model(obj, item, kind)
        assert not w.scene.snap_guides
    index, count = w.undo_stack.index(), w.undo_stack.count()
    _send(w, QEvent.Type.MouseButtonRelease, (x + dx, y + dy), LEFT, NOB)
    QTest.qWait(1)
    assert (w.undo_stack.index(), w.undo_stack.count()) == (index, count)


@pytest.mark.parametrize("kind", ["line", "connector"])
def test_lost_release_after_anchor_dots_rebuild_mid_drag(win, kind):
    """ドラッグ中にアンカードットが作り直されても、release 取りこぼしの自己修復が届く。"""
    w = win
    d = w.scene.document
    r = RectObject(id=d.new_id(), x=300, y=300, width=100, height=80)
    w.undo_stack.push(AddObjectCommand(d, r))
    if kind == "line":
        obj = LineObject(id=d.new_id(), type="arrow", p1=[300, 600], p2=[500, 650])
        bind_attr = "p1_id"
    else:
        obj = ConnectorObject(
            id=d.new_id(), source_point=[300, 600], target_point=[500, 650], routing="straight"
        )
        bind_attr = "source_id"
    w.undo_stack.push(AddObjectCommand(d, obj))
    w.undo_stack.push(SetPropertyCommand(d, obj, bind_attr, r.id, None))
    item = w.scene.item_for(obj)
    item.setSelected(True)
    QTest.qWait(1)
    stale = item._handles
    assert stale._anchor_dots
    handle = stale._handles["p2"] if kind == "line" else stale._endpoint_handles["target"]

    def shown_end():
        if kind == "line":
            return tuple(item.live_geometry()["p2"])
        return tuple(item.endpoint_scene_points()[1])

    x, y = _handle_pos(handle)
    _send(w, QEvent.Type.MouseButtonPress, (x, y), LEFT, LEFT)
    _send(w, QEvent.Type.MouseMove, (x + 60, y + 40), NOB, LEFT)
    w.undo_stack.undo()  # 接着が外れてドットの構成が変わる
    assert not stale._anchor_dots  # 作り直された
    assert w.scene.active_handle_owner is stale
    _send(w, QEvent.Type.MouseMove, (x + 80, y + 50), NOB, LEFT)
    assert shown_end() != (500, 650)
    index, count = w.undo_stack.index(), w.undo_stack.count()
    _send(w, QEvent.Type.MouseMove, (x + 120, y + 70), NOB, NOB)  # release 取りこぼし
    QTest.qWait(1)
    assert not stale._destroyed
    assert shown_end() == (500, 650)
    assert _handle_pos(handle) == (500, 650)
    assert w.scene.active_handle_owner is None
    assert (w.undo_stack.index(), w.undo_stack.count()) == (index, count)
