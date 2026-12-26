"""操作の途中で対象がロック済み/非表示に戻ったら、その操作を破棄する（A-3 / A-4）。

undo スタックに「ロック解除」「表示に戻す」が積まれたオブジェクトを操作している最中に
undo すると、以前はロック済みのままモデルが書き換わり redo 履歴が消えていた。
"""

from __future__ import annotations

import numpy as np
import pytest
import shiboken6
from PIL import Image
from PySide6.QtCore import QEvent, QPoint, QPointF, Qt
from PySide6.QtGui import QMouseEvent, QWheelEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from app.ai.sam3 import MaskCandidate
from app.commands.commands import AddObjectCommand, SetPropertyCommand
from app.model.document import Document
from app.model.objects import (
    ConnectorObject,
    CurveObject,
    ImageObject,
    LineObject,
    RectObject,
    TextObject,
)
from app.scene.handles import _HandleItem
from app.ui.controllers import sam3_masking
from app.ui.main_window import MainWindow

LEFT = Qt.MouseButton.LeftButton
NOB = Qt.MouseButton.NoButton
CTRL = Qt.KeyboardModifier.ControlModifier
PRESS = QEvent.Type.MouseButtonPress
MOVE = QEvent.Type.MouseMove
RELEASE = QEvent.Type.MouseButtonRelease


def _send(w, typ, sp, button, buttons):
    vp = w.view.viewport()
    p = QPoint(w.view.mapFromScene(QPointF(*sp)))
    QApplication.sendEvent(
        vp,
        QMouseEvent(
            typ,
            QPointF(p),
            QPointF(vp.mapToGlobal(p)),
            button,
            buttons,
            Qt.KeyboardModifier.NoModifier,
        ),
    )


def _click(w, sp):
    _send(w, PRESS, sp, LEFT, LEFT)
    _send(w, RELEASE, sp, LEFT, NOB)


@pytest.fixture
def win(qapp, tmp_path, monkeypatch):
    monkeypatch.setenv("CHARTA_CONFIG_DIR", str(tmp_path))
    w = MainWindow()
    w.resize(1400, 900)
    w.show()
    QTest.qWait(30)
    document = Document()
    document.base_dir = str(tmp_path)
    w._replace_document(document)
    w.scene.set_snap_enabled(False)
    w.view._apply_zoom_factor(1.0 / w.view.transform().m11())
    w.view.centerOn(QPointF(400.0, 450.0))
    w.view.setFocus()
    QTest.qWait(1)
    yield w
    w.close()


#: ("locked", 戻したい値, 操作できる値) — undo すると前者に戻る。
BLOCKERS = {"lock": ("locked", True, False), "hide": ("visible", False, True)}


def _add(w, obj, blocker=None):
    """obj を追加する。blocker 指定時は「解除」コマンドを undo スタックへ積んだ状態にする。"""
    d = w.scene.document
    if blocker is not None:
        key, blocked, usable = BLOCKERS[blocker]
        setattr(obj, key, blocked)
    w.undo_stack.push(AddObjectCommand(d, obj))
    if blocker is not None:
        w.undo_stack.push(SetPropertyCommand(d, obj, key, usable, blocked))
    return obj


def _snapshot(w):
    return [o.to_dict() for o in w.scene.document.objects]


def _screen(w, obj):
    item = w.scene.item_for(obj)
    if isinstance(obj, LineObject):
        geom = item.live_geometry()
        return [*geom["p1"], *geom["p2"]]
    if isinstance(obj, ConnectorObject):
        return [c for p in item.endpoint_scene_points() for c in p]
    return [item.pos().x(), item.pos().y()]


def _make(w, kind, blocker):
    """(ロック/非表示にする対象, 全オブジェクト, 掴む点)。"""
    d = w.scene.document
    if kind == "rect":
        target = _add(w, RectObject(id=d.new_id(), x=300, y=300, width=200, height=100), blocker)
        return target, [target], (400, 350)
    if kind == "line":
        target = _add(w, LineObject(id=d.new_id(), p1=[300, 500], p2=[500, 500]), blocker)
        return target, [target], (400, 500)
    if kind == "connector":
        target = _add(
            w,
            ConnectorObject(
                id=d.new_id(),
                source_point=[300, 600],
                target_point=[500, 600],
                routing="straight",
            ),
            blocker,
        )
        return target, [target], (400, 600)
    if kind == "group":
        # グループの一員を掴み、掴んでいないメンバーがロック/非表示に戻る。
        other = _add(w, RectObject(id=d.new_id(), x=600, y=300, width=100, height=100, group_id=1))
        target = _add(
            w,
            RectObject(id=d.new_id(), x=300, y=300, width=200, height=100, group_id=1),
            blocker,
        )
        return target, [other, target], (650, 350)
    # 複数選択: ロックに戻らない側を掴んで両方を動かす。
    other = _add(w, RectObject(id=d.new_id(), x=600, y=300, width=100, height=100))
    target = _add(w, RectObject(id=d.new_id(), x=300, y=300, width=200, height=100), blocker)
    return target, [other, target], (650, 350)


def _drag(w, start, delta=(30, 30)):
    end = (start[0] + delta[0], start[1] + delta[1])
    _send(w, PRESS, start, LEFT, LEFT)
    _send(w, MOVE, end, NOB, LEFT)
    _send(w, RELEASE, end, LEFT, NOB)


@pytest.mark.parametrize("blocker", ["lock", "hide"])
@pytest.mark.parametrize("kind", ["rect", "line", "connector", "multi", "group"])
def test_body_drag_is_discarded_on_undo(win, kind, blocker, monkeypatch):
    w = win
    # `_send` の疑似押下は `QApplication.mouseButtons()` に現れないので、押下中と伝える。
    monkeypatch.setattr(w.tool_manager, "_left_button_down", lambda: True)
    target, objs, grab = _make(w, kind, blocker)
    for o in objs:
        w.scene.item_for(o).setSelected(True)
    QTest.qWait(1)
    stack = w.undo_stack
    selected = w.scene.selected_objects()
    assert all(o in selected for o in objs)

    _send(w, PRESS, grab, LEFT, LEFT)
    _send(w, MOVE, (grab[0] + 30, grab[1] + 30), NOB, LEFT)
    QTest.keyClick(w.view, Qt.Key.Key_Z, CTRL)
    assert target.locked or not target.visible
    index, model = stack.index(), _snapshot(w)
    _send(w, MOVE, (grab[0] + 60, grab[1] + 60), NOB, LEFT)
    assert w.tool_manager.is_interacting()  # ボタンはまだ押されている
    for o in objs:
        if o.visible:
            assert _screen(w, o) == pytest.approx(_model_geometry(o))
    _send(w, RELEASE, (grab[0] + 60, grab[1] + 60), LEFT, NOB)

    assert _snapshot(w) == model
    assert (stack.index(), stack.canRedo()) == (index, True)
    assert not w.tool_manager.is_interacting()
    for o in objs:
        assert _screen(w, o) == pytest.approx(_model_geometry(o))

    # その後の通常ドラッグが正常に確定する（別オブジェクトでも位置が飛ばない）。
    d = w.scene.document
    fresh = _add(w, RectObject(id=d.new_id(), x=300, y=700, width=100, height=60))
    w.scene.clearSelection()
    _send(w, PRESS, (350, 730), LEFT, LEFT)
    _send(w, MOVE, (380, 760), NOB, LEFT)
    assert _screen(w, fresh) == pytest.approx([330, 730])  # release 前のライブ位置
    _send(w, RELEASE, (380, 760), LEFT, NOB)
    assert (fresh.x, fresh.y) == pytest.approx((330, 730))
    assert _screen(w, fresh) == pytest.approx([330, 730])
    for o in objs:
        assert _screen(w, o) == pytest.approx(_model_geometry(o))


def _model_geometry(obj):
    if isinstance(obj, LineObject):
        return [*obj.p1, *obj.p2]
    if isinstance(obj, ConnectorObject):
        return [*obj.source_point, *obj.target_point]
    return [obj.x, obj.y]


def test_body_drag_without_interruption_commits(win):
    w = win
    d = w.scene.document
    r = _add(w, RectObject(id=d.new_id(), x=300, y=300, width=200, height=100))
    _drag(w, (400, 350))
    assert (r.x, r.y) == pytest.approx((330, 330))


@pytest.mark.parametrize("how", ["none", "lock", "hide", "delete"])
def test_drag_after_lost_release_starts_from_model(win, how):
    """release を取りこぼした後の次のドラッグが (0,0) 基準へ飛ばない（吸着 OFF）。"""
    w = win
    d = w.scene.document
    fresh = _add(w, RectObject(id=d.new_id(), x=300, y=600, width=100, height=60))
    r = _add(
        w,
        RectObject(id=d.new_id(), x=300, y=300, width=200, height=100),
        how if how in BLOCKERS else None,
    )
    w.scene.item_for(r).setSelected(True)
    _send(w, PRESS, (400, 350), LEFT, LEFT)
    _send(w, MOVE, (430, 380), NOB, LEFT)
    if how != "none":
        w.undo_stack.undo()
        _send(w, MOVE, (440, 390), NOB, LEFT)
    _send(w, MOVE, (450, 400), NOB, NOB)  # release は届かない
    assert not w.tool_manager.is_interacting()

    w.scene.clearSelection()
    _send(w, PRESS, (350, 630), LEFT, LEFT)
    _send(w, MOVE, (383, 663), NOB, LEFT)
    assert _screen(w, fresh) == pytest.approx([333, 633])
    _send(w, RELEASE, (383, 663), LEFT, NOB)
    assert (fresh.x, fresh.y) == pytest.approx((333, 633))


def test_body_drag_is_discarded_when_a_target_is_removed(win):
    w = win
    d = w.scene.document
    a = _add(w, RectObject(id=d.new_id(), x=600, y=300, width=100, height=100))
    b = _add(w, RectObject(id=d.new_id(), x=300, y=300, width=200, height=100))
    for o in (a, b):
        w.scene.item_for(o).setSelected(True)
    _send(w, PRESS, (650, 350), LEFT, LEFT)
    _send(w, MOVE, (680, 380), NOB, LEFT)
    w.undo_stack.undo()  # b の追加を取り消す
    index = w.undo_stack.index()
    _send(w, MOVE, (710, 410), NOB, LEFT)
    _send(w, RELEASE, (710, 410), LEFT, NOB)
    assert d.objects == [a]
    assert (a.x, a.y) == (600, 300)
    assert _screen(w, a) == pytest.approx([600, 300])
    assert (w.undo_stack.index(), w.undo_stack.canRedo()) == (index, True)


def test_group_with_hidden_member_still_drags(win):
    w = win
    d = w.scene.document
    a = _add(w, RectObject(id=d.new_id(), x=300, y=300, width=100, height=100, group_id=1))
    b = _add(w, RectObject(id=d.new_id(), x=600, y=300, width=100, height=100, group_id=1))
    c = _add(
        w,
        RectObject(id=d.new_id(), x=300, y=600, width=50, height=50, group_id=1, visible=False),
    )
    _send(w, PRESS, (350, 350), LEFT, LEFT)
    _send(w, MOVE, (380, 380), NOB, LEFT)
    # 対象に無関係な変化（非表示メンバーはそのまま）ではドラッグを続ける。
    w.undo_stack.push(SetPropertyCommand(d, c, "locked", False, False))
    _send(w, RELEASE, (380, 380), LEFT, NOB)
    assert [(o.x, o.y) for o in (a, b, c)] == [(330, 330), (630, 330), (330, 630)]


def test_ctrl_d_mid_drag_keeps_current_behaviour(win):
    w = win
    d = w.scene.document
    r = _add(w, RectObject(id=d.new_id(), x=300, y=300, width=200, height=100))
    _send(w, PRESS, (400, 350), LEFT, LEFT)
    _send(w, MOVE, (430, 380), NOB, LEFT)
    QTest.keyClick(w.view, Qt.Key.Key_D, CTRL)
    assert len(d.objects) == 2
    _send(w, RELEASE, (430, 380), LEFT, NOB)
    assert (r.x, r.y) == pytest.approx((330, 330))


# ----------------------------------------------------------------------
# 編集モード
# ----------------------------------------------------------------------
class _FakeWorker(sam3_masking.QObject):
    status_changed = sam3_masking.Signal(str)
    detected = sam3_masking.Signal(int, object)
    failed = sam3_masking.Signal(int, str)

    def submit(self, *args):
        pass

    def stop(self):
        pass


def _start_node(w, blocker):
    d = w.scene.document
    obj = CurveObject(
        id=d.new_id(), x=300, y=300, width=200, height=100, points=[[0, 0], [0.5, 1], [1, 0]]
    )
    _add(w, obj, blocker)
    item = w.scene.item_for(obj)
    item.setSelected(True)
    assert item.begin_node_edit()
    _drag(w, (400, 400), (30, -20))
    return lambda: item._node_edit_mode, item.commit_node_edit


def _image(w, tmp_path, blocker):
    d = w.scene.document
    (tmp_path / "assets").mkdir(exist_ok=True)
    Image.new("RGB", (200, 100), "red").save(tmp_path / "assets" / "a.png")
    obj = ImageObject(id=d.new_id(), x=300, y=300, width=200, height=100, src="assets/a.png")
    _add(w, obj, blocker)
    item = w.scene.item_for(obj)
    item.setSelected(True)
    return item


def _start_crop(w, blocker, tmp_path):
    item = _image(w, tmp_path, blocker)
    item.begin_crop()
    item.set_crop_rect(0, 0, 100, 50)
    return lambda: item._crop_mode, item.commit_crop


def _start_mask(w, blocker, tmp_path, monkeypatch):
    monkeypatch.setattr(sam3_masking, "Sam3Worker", _FakeWorker)
    _image(w, tmp_path, blocker)
    w._sam3_masking.start_mask_edit_action()
    session = w.scene.active_mask_session()
    mask = np.zeros((100, 200), dtype=bool)
    mask[:50] = True
    session._on_detected(
        session._generation, [MaskCandidate(mask=mask, box=(0.0, 0.0, 200.0, 50.0), score=1.0)]
    )
    return lambda: not session.closed, session.commit


def _start_text(w, blocker):
    d = w.scene.document
    obj = TextObject(id=d.new_id(), x=300, y=300, width=200, height=50, text="abc")
    _add(w, obj, blocker)
    item = w.scene.item_for(obj)
    item.setSelected(True)
    assert item.begin_text_edit()
    item._editor.setPlainText("changed")
    return lambda: item._text_edit_mode, item.commit_text_edit


def _start(w, mode, blocker, tmp_path, monkeypatch):
    if mode == "node":
        return _start_node(w, blocker)
    if mode == "crop":
        return _start_crop(w, blocker, tmp_path)
    if mode == "mask":
        return _start_mask(w, blocker, tmp_path, monkeypatch)
    return _start_text(w, blocker)


def _finish(w, how, commit):
    if how == "enter":
        QTest.keyClick(w.view, Qt.Key.Key_Return, CTRL)
        QTest.keyClick(w.view, Qt.Key.Key_Return)
    elif how == "outside":
        _click(w, (900, 800))
    elif how == "tool":
        w.tool_manager.set_tool("rect")
    else:
        commit()


MODES = ["node", "crop", "mask", "text"]


@pytest.mark.parametrize("how", ["enter", "outside", "tool", "commit"])
@pytest.mark.parametrize("blocker", ["lock", "hide"])
@pytest.mark.parametrize("mode", MODES)
def test_edit_mode_is_discarded_on_undo(win, tmp_path, monkeypatch, mode, blocker, how):
    w = win
    active, commit = _start(w, mode, blocker, tmp_path, monkeypatch)
    stack = w.undo_stack
    assert active()
    if mode == "text":
        stack.undo()  # 実キーの Ctrl+Z はエディタ自身の undo に行く
    else:
        QTest.keyClick(w.view, Qt.Key.Key_Z, CTRL)
    index, model = stack.index(), _snapshot(w)
    assert not active()
    assert not [
        h
        for h in w.scene.items()
        if isinstance(h, _HandleItem) and h.isVisible() and w.scene.document.objects[0].locked
    ]
    _finish(w, how, commit)
    assert _snapshot(w) == model
    assert (stack.index(), stack.canRedo()) == (index, True)


@pytest.mark.parametrize("blocker", ["lock", "hide"])
@pytest.mark.parametrize("mode", MODES)
def test_commit_entry_guard(win, tmp_path, monkeypatch, mode, blocker):
    """モデル通知を経ずに状態が変わっても、commit の入口で破棄する。"""
    w = win
    active, commit = _start(w, mode, None, tmp_path, monkeypatch)
    key, blocked, _ = BLOCKERS[blocker]
    setattr(w.scene.document.objects[0], key, blocked)
    index, model = w.undo_stack.index(), _snapshot(w)
    commit()
    assert not active()
    assert _snapshot(w) == model
    assert w.undo_stack.index() == index


@pytest.mark.parametrize("mode", MODES)
def test_edit_mode_without_interruption_commits(win, tmp_path, monkeypatch, mode):
    w = win
    active, commit = _start(w, mode, None, tmp_path, monkeypatch)
    model = _snapshot(w)
    commit()
    assert not active()
    assert _snapshot(w) != model


# ---------------------------------------------------------------------------
# 破棄から release までの間に Qt が item を動かし直す経路（押したままのホイールズーム）
# ---------------------------------------------------------------------------


def _wheel_zoom(w, sp):
    """ボタンを押したままのホイール。QGraphicsView は最後の MouseMove を再生する。"""
    vp = w.view.viewport()
    p = w.view.mapFromScene(QPointF(*sp))
    event = QWheelEvent(
        QPointF(p),
        QPointF(vp.mapToGlobal(p)),
        QPoint(0, 0),
        QPoint(0, 120),
        LEFT,
        CTRL,
        Qt.ScrollPhase.NoScrollPhase,
        False,
    )
    QApplication.sendEvent(vp, event)


@pytest.mark.parametrize("snap", [False, True])
@pytest.mark.parametrize("grabbed_goes_away", [False, True])
def test_wheel_zoom_after_discard_does_not_leave_screen_off_model(win, snap, grabbed_goes_away):
    """破棄後の再生 MouseMove で動いた item も、release でモデルの位置へ戻る。

    `grabbed_goes_away` は、掴んだ item がさらに undo で消える場合（release が item に
    届かず、Qt の移動開始位置表が残る。次のドラッグのライブ表示が (0,0) 基準へ飛ぶ）。
    """
    w = win
    d = w.scene.document
    w.scene.set_snap_enabled(snap)
    fresh = _add(w, RectObject(id=d.new_id(), x=300, y=600, width=100, height=60))
    grabbed = _add(w, RectObject(id=d.new_id(), x=600, y=300, width=100, height=100))
    relocked = _add(w, RectObject(id=d.new_id(), x=300, y=300, width=200, height=100), "lock")
    for o in (grabbed, relocked):
        w.scene.item_for(o).setSelected(True)
    QTest.qWait(1)

    _send(w, PRESS, (650, 350), LEFT, LEFT)
    _send(w, MOVE, (680, 380), NOB, LEFT)
    QTest.keyClick(w.view, Qt.Key.Key_Z, CTRL)
    assert relocked.locked
    _send(w, MOVE, (700, 400), NOB, LEFT)
    _wheel_zoom(w, (700, 400))
    if grabbed_goes_away:
        QTest.keyClick(w.view, Qt.Key.Key_Z, CTRL)
        QTest.keyClick(w.view, Qt.Key.Key_Z, CTRL)
        assert grabbed not in d.objects
    _send(w, RELEASE, (700, 400), LEFT, NOB)
    QTest.qWait(1)

    for o in (grabbed, relocked):
        if o in d.objects:
            assert _screen(w, o) == pytest.approx(_model_geometry(o))

    # 次のドラッグのライブ表示が飛ばない。
    w.scene.clearSelection()
    start = (350, 630)
    _send(w, PRESS, start, LEFT, LEFT)
    _send(w, MOVE, (start[0] + 33, start[1] + 33), NOB, LEFT)
    live = _screen(w, fresh)
    _send(w, RELEASE, (start[0] + 33, start[1] + 33), LEFT, NOB)
    assert live == pytest.approx([fresh.x, fresh.y], abs=1.5)
    assert fresh.x == pytest.approx(333, abs=10.0)  # 吸着 ON では数 px 寄ることがある


# ---------------------------------------------------------------------------
# 本人がパネルでロック/非表示にした場合は、破棄ではなく確定してから反映する
# ---------------------------------------------------------------------------


def _layer_button(w, obj, name):
    lst = w.layer_panel._list
    for i in range(lst.count()):
        item = lst.item(i)
        if item.data(Qt.ItemDataRole.UserRole) == obj.id:
            return getattr(lst.itemWidget(item), name)
    raise AssertionError(f"row not found: {obj.id}")


_EDITED_KEY = {"node": "points", "crop": "crop", "mask": "mask_src", "text": "text"}


@pytest.mark.parametrize("via", ["layer_lock", "layer_hide", "panel_lock", "panel_hide"])
@pytest.mark.parametrize("mode", MODES)
def test_explicit_lock_or_hide_commits_the_draft_first(win, tmp_path, monkeypatch, mode, via):
    """編集中にパネルの表示/ロックを押しても、入力中の下書きは黙って消えない。

    undo でロックに戻った場合（上のテスト群）は破棄が正しいが、本人のクリックは
    「外側クリック＝確定」と同じ扱いにする（確定 → ロック/非表示の順。undo 2 回で戻る）。
    """
    w = win
    active, _commit = _start(w, mode, None, tmp_path, monkeypatch)
    obj = w.scene.document.objects[0]
    key = _EDITED_KEY[mode]
    before = obj.to_dict()[key]
    assert active()

    if via == "layer_lock":
        _layer_button(w, obj, "_locked_cb").click()
    elif via == "layer_hide":
        _layer_button(w, obj, "_visible_cb").click()
    else:
        field = w.property_panel.field_widget_for("locked" if via == "panel_lock" else "visible")
        assert field is not None
        field.click()
        # クリックされたチェックボックスは、自分のシグナル処理が終わるまで破棄されない
        # （確定でフォームの構造が変わるマスクのケースで、同期的な作り直しが走っていた）。
        assert shiboken6.isValid(field)
    QApplication.processEvents()

    assert not active()
    assert obj.locked if via.endswith("lock") else not obj.visible
    assert obj.to_dict()[key] != before  # 下書きは確定されている

    # ロック/非表示だけを取り消すと、確定した内容は残る。
    w.undo_stack.undo()
    QApplication.processEvents()
    assert not obj.locked and obj.visible
    assert obj.to_dict()[key] != before
