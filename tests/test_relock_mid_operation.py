"""操作の途中で対象がロック済み/非表示に戻ったら、その操作を破棄する（A-3 / A-4）。

undo スタックに「ロック解除」「表示に戻す」が積まれたオブジェクトを操作している最中に
undo すると、以前はロック済みのままモデルが書き換わり redo 履歴が消えていた。
"""

from __future__ import annotations

import numpy as np
import pytest
from PIL import Image
from PySide6.QtCore import QEvent, QPoint, QPointF, Qt
from PySide6.QtGui import QMouseEvent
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
def test_body_drag_is_discarded_on_undo(win, kind, blocker):
    w = win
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
