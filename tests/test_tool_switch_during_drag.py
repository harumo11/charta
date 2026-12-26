"""ドラッグの途中でツールが切り替わったら、そのドラッグはモデルを変えずに破棄する。

以前は `ToolManager.set_tool` がドラッグの状態変数を消すだけで、図形が画面だけ
動いたまま残ったり、切替先のツールによってはハンドルのドラッグが続いて確定したり、
Qt のマウスグラブが残って次のドラッグのライブ表示が飛んだりした。

入力は `QTest` の QWindow 版（`QApplication.mouseButtons()`・暗黙のグラブ・
ショートカット表が実機と同じ経路を通る）。切替先は、release を消費するツール（rect）、
消費しないツール（下書きの無い curve）、同じツール（select）の 3 つで壊れ方が違う。
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest
import shiboken6
from PySide6.QtCore import QPoint, QPointF, Qt
from PySide6.QtGui import QWheelEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from app.agent.host import busy_state
from app.commands.commands import AddObjectCommand, SetPropertyCommand
from app.graphics.routing import line_endpoints_from_model, model_connector_route
from app.model.document import Document
from app.model.objects import ConnectorObject, CurveObject, ImageObject, LineObject, RectObject
from app.ui.main_window import MainWindow

LEFT = Qt.MouseButton.LeftButton
NONE = Qt.KeyboardModifier.NoModifier
DESTS = ["rect", "curve", "select"]


class Env:
    def __init__(self, w: Any, tmp_path: Any) -> None:
        self.w = w
        self.d = Document()
        self.d.base_dir = str(tmp_path)
        w._replace_document(self.d)
        self.view, self.tm = w.view, w.tool_manager
        self.scene, self.stack = w.scene, w.undo_stack
        self.scene.set_snap_enabled(False)
        self.view._apply_zoom_factor(1.0 / self.view.transform().m11())
        self.view.centerOn(QPointF(450.0, 450.0))
        self.view.setFocus()
        QTest.qWait(1)

    # -- 組み立て
    def add(self, cls: type, **kwargs: Any) -> Any:
        obj = cls(id=self.d.new_id(), **kwargs)
        self.stack.push(AddObjectCommand(self.d, obj))
        return obj

    def with_redo(self, obj: Any) -> None:
        """redo 履歴を 1 つ持たせる（破棄が redo を消さないことを見るため）。"""
        self.stack.push(SetPropertyCommand(self.d, obj, "stroke", "#ff0000", obj.stroke))
        self.stack.undo()

    def select(self, *objs: Any) -> None:
        self.scene.select_exactly(list(objs))
        QTest.qWait(1)

    def item(self, obj: Any) -> Any:
        return self.scene.item_for(obj)

    # -- 入力
    def at(self, x: float, y: float) -> QPoint:
        return self.view.mapFromScene(QPointF(x, y))

    def of(self, handle: Any) -> QPoint:
        return self.view.mapFromScene(handle.scenePos())

    def _win(self, p: QPoint) -> QPoint:
        return self.view.viewport().mapTo(self.w, p)

    def press(self, p: QPoint) -> None:
        QTest.mousePress(self.w.windowHandle(), LEFT, NONE, self._win(p))

    def move(self, p: QPoint) -> None:
        QTest.mouseMove(self.w.windowHandle(), self._win(p))
        QApplication.processEvents()

    def release(self, p: QPoint) -> None:
        QTest.mouseRelease(self.w.windowHandle(), LEFT, NONE, self._win(p))
        QApplication.processEvents()

    def key(self, key: Qt.Key) -> None:
        QTest.keyClick(self.w.windowHandle(), key)
        QApplication.processEvents()

    def wheel(self, p: QPoint) -> None:
        vp = self.view.viewport()
        ev = QWheelEvent(
            QPointF(p),
            QPointF(vp.mapToGlobal(p)),
            QPoint(0, 0),
            QPoint(0, 120),
            LEFT,
            NONE,
            Qt.ScrollPhase.NoScrollPhase,
            False,
        )
        QApplication.sendEvent(vp, ev)
        QApplication.processEvents()

    def switch(self, name: str) -> None:
        self.tm.set_tool(name)
        QApplication.processEvents()

    # -- 判定
    def model(self) -> list[dict[str, Any]]:
        return [o.to_dict() for o in self.d.objects]

    def history(self) -> tuple[int, int, bool]:
        return (self.stack.count(), self.stack.index(), self.stack.canRedo())

    def mismatches(self) -> list[str]:
        """画面とモデルの食い違い（空なら一致）。"""
        out: list[str] = []
        for o in self.d.objects:
            it = self.item(o)
            tag = f"{o.type}#{o.id}"
            if o.type == "connector":
                flat = [c for p in it._points for c in p]
                want = [c for p in model_connector_route(self.d, o) for c in p]
                if flat != pytest.approx(want):
                    out.append(f"{tag}:route")
            elif o.type in ("line", "arrow"):
                a, b = line_endpoints_from_model(self.d, o)
                if [*it._p1, *it._p2] != pytest.approx([*a, *b]):
                    out.append(f"{tag}:points")
            else:
                if (it.pos().x(), it.pos().y()) != pytest.approx((o.x, o.y)):
                    out.append(f"{tag}:pos")
                if hasattr(it, "_w") and (it._w, it._h) != pytest.approx((o.width, o.height)):
                    out.append(f"{tag}:size")
                if it.rotation() % 360 != pytest.approx(o.rotation % 360):
                    out.append(f"{tag}:rotation")
            live_label = getattr(it, "live_label", None)
            if live_label and live_label() != (None, None):
                out.append(f"{tag}:label")
        return out

    def assert_idle(self) -> None:
        assert not self.tm.is_interacting()
        assert not busy_state(self.w)["busy"]
        assert not self.tm._select_discarded
        assert self.scene.mouseGrabberItem() is None
        assert self.scene.active_handle_owner is None
        assert self.scene._move_session_starts is None
        assert not self.scene.snap_guides
        assert self.view._grip_drag_origin_px is None


@pytest.fixture
def env(qapp: Any, tmp_path: Any) -> Any:
    w = MainWindow()
    w.resize(1400, 900)
    w.show()
    w.activateWindow()
    QTest.qWait(20)
    e = Env(w, tmp_path)
    yield e
    if shiboken6.isValid(w):
        if QApplication.mouseButtons() & LEFT:
            e.release(QPoint(5, 5))
        w.undo_stack.setClean()
        w.close()


# -- ドラッグ種別 ---------------------------------------------------------------

Setup = Callable[[Env, dict[str, Any]], tuple[QPoint, QPoint]]


def _objects(e: Env) -> dict[str, Any]:
    fresh = e.add(RectObject, x=120, y=760, width=90, height=50)
    partner = e.add(RectObject, x=700, y=560, width=100, height=60)
    rect = e.add(RectObject, x=300, y=300, width=200, height=100)
    other = e.add(RectObject, x=620, y=300, width=100, height=80)
    e.add(
        ConnectorObject,
        source_id=rect.id,
        target_id=partner.id,
        source_anchor="nearest",
        target_anchor="nearest",
        label="flow",
    )
    line = e.add(LineObject, p1=[300, 500], p2=[500, 500], label="n = 20")
    conn = e.add(
        ConnectorObject,
        source_point=[300, 660],
        target_point=[500, 660],
        routing="straight",
        label="ab",
    )
    e.with_redo(conn)
    QApplication.processEvents()
    return dict(fresh=fresh, rect=rect, other=other, line=line, conn=conn)


BODY = (60, 40)


def _rect(e: Env, o: dict[str, Any]) -> tuple[QPoint, QPoint]:
    return e.at(400, 350), QPoint(*BODY)


def _multi(e: Env, o: dict[str, Any]) -> tuple[QPoint, QPoint]:
    e.select(o["rect"], o["other"])
    return e.at(400, 350), QPoint(*BODY)


def _group(e: Env, o: dict[str, Any]) -> tuple[QPoint, QPoint]:
    o["rect"].group_id = o["other"].group_id = 1
    return e.at(400, 350), QPoint(*BODY)


def _line(e: Env, o: dict[str, Any]) -> tuple[QPoint, QPoint]:
    return e.at(350, 500), QPoint(*BODY)


def _connector(e: Env, o: dict[str, Any]) -> tuple[QPoint, QPoint]:
    return e.at(360, 660), QPoint(*BODY)


def _resize(e: Env, o: dict[str, Any]) -> tuple[QPoint, QPoint]:
    e.select(o["rect"])
    return e.of(e.item(o["rect"])._handles._handles["tl"]), QPoint(-40, -30)


def _rotate(e: Env, o: dict[str, Any]) -> tuple[QPoint, QPoint]:
    e.select(o["rect"])
    return e.of(e.item(o["rect"])._handles._rotate_handle), QPoint(90, 60)


def _end_line(e: Env, o: dict[str, Any]) -> tuple[QPoint, QPoint]:
    e.select(o["line"])
    return e.of(e.item(o["line"])._handles._handles["p2"]), QPoint(*BODY)


def _end_conn(e: Env, o: dict[str, Any]) -> tuple[QPoint, QPoint]:
    e.select(o["conn"])
    return e.of(e.item(o["conn"])._handles._endpoint_handles["target"]), QPoint(*BODY)


def _label(e: Env, o: dict[str, Any]) -> tuple[QPoint, QPoint]:
    e.select(o["conn"])
    c = e.item(o["conn"]).label_rect().center()
    return e.at(c.x(), c.y()), QPoint(*BODY)


def _label_unselected(e: Env, o: dict[str, Any]) -> tuple[QPoint, QPoint]:
    c = e.item(o["line"]).label_rect().center()
    return e.at(c.x(), c.y()), QPoint(*BODY)


KINDS: dict[str, Setup] = {
    "rect": _rect,
    "multi": _multi,
    "group": _group,
    "line": _line,
    "connector": _connector,
    "resize": _resize,
    "rotate": _rotate,
    "end_line": _end_line,
    "end_conn": _end_conn,
    "label": _label,
    "label_unselected": _label_unselected,
}


def _start_drag(e: Env, setup: Setup) -> tuple[dict[str, Any], QPoint]:
    objs = _objects(e)
    p0, delta = setup(e, objs)
    e.press(p0)
    for k in (0.3, 0.6, 1.0):
        e.move(p0 + delta * k)
    assert e.mismatches(), "ドラッグが始まっていない（テストの前提が崩れている）"
    return objs, p0 + delta


def _assert_discarded(e: Env, base: list[dict[str, Any]], history: tuple[int, int, bool]) -> None:
    assert e.mismatches() == []
    assert e.model() == base
    assert e.history() == history


def _assert_next_drag_works(e: Env, fresh: Any) -> None:
    """次のドラッグは正しい位置から始まり、1 undo で確定する。"""
    e.switch("select")
    e.view._apply_zoom_factor(1.0 / e.view.transform().m11())  # ホイールのズームを戻す
    e.view.centerOn(QPointF(450.0, 450.0))
    QApplication.processEvents()
    index, x0, y0 = e.stack.index(), fresh.x, fresh.y
    # 中央はアンカードットと重なるので外して掴む。
    p = e.at(fresh.x + fresh.width * 0.3, fresh.y + fresh.height * 0.35)
    scale = e.view.transform().m11()
    e.press(p)
    e.move(p + QPoint(15, 12))
    e.move(p + QPoint(33, 27))
    live = e.item(fresh).pos()
    assert (live.x() - x0, live.y() - y0) == pytest.approx((33 / scale, 27 / scale), abs=1.5)
    e.release(p + QPoint(33, 27))
    assert (fresh.x - x0, fresh.y - y0) == pytest.approx((33 / scale, 27 / scale), abs=1.5)
    assert e.stack.index() == index + 1
    assert e.mismatches() == []


@pytest.mark.parametrize("dest", DESTS)
@pytest.mark.parametrize("kind", list(KINDS))
def test_tool_switch_discards_the_drag(env: Env, kind: str, dest: str) -> None:
    objs, last = _start_drag(env, KINDS[kind])
    base, history, n = env.model(), env.history(), len(env.d.objects)

    env.switch(dest)
    _assert_discarded(env, base, history)
    assert env.scene.mouseGrabberItem() is None  # 以後の入力が破棄した対象へ届かない
    assert busy_state(env.w)["busy"]
    assert env.tm.is_interacting()

    # ボタンを押したまま動かしても、ホイールでズームしても動き直さない。
    env.move(last + QPoint(25, 15))
    env.move(last + QPoint(50, 30))
    _assert_discarded(env, base, history)
    env.wheel(last + QPoint(50, 30))
    _assert_discarded(env, base, history)
    env.move(last + QPoint(56, 34))
    _assert_discarded(env, base, history)

    env.release(last + QPoint(56, 34))
    _assert_discarded(env, base, history)
    env.assert_idle()
    assert len(env.d.objects) == n  # 新しいツールは何も作らない

    _assert_next_drag_works(env, objs["fresh"])


@pytest.mark.parametrize("dest", ["rect", "curve"])
@pytest.mark.parametrize("kind", ["rect", "multi"])
def test_tool_switch_discards_a_snapping_drag(env: Env, kind: str, dest: str) -> None:
    """吸着 ON: ガイドと移動セッションも残さない。"""
    env.scene.set_snap_enabled(True)
    _, last = _start_drag(env, KINDS[kind])
    # 別の図形（fresh, x=120）の左端へ揃う位置まで動かして、ガイドが出ている状態で切り替える。
    last = last + QPoint(-240, 0)
    env.move(last)
    assert env.scene.snap_guides
    assert env.scene._move_session_starts is not None
    base, history = env.model(), env.history()

    env.switch(dest)
    assert not env.scene.snap_guides
    assert env.scene._move_session_starts is None
    env.move(last + QPoint(2, 2))
    env.release(last + QPoint(2, 2))

    _assert_discarded(env, base, history)
    env.assert_idle()


@pytest.mark.parametrize("kind", ["rect", "resize", "end_conn", "label"])
def test_shortcut_key_discards_the_drag(env: Env, kind: str) -> None:
    objs, last = _start_drag(env, KINDS[kind])
    base, history = env.model(), env.history()

    env.key(Qt.Key.Key_R)
    assert env.tm.current_tool() == "rect"
    _assert_discarded(env, base, history)
    env.move(last + QPoint(40, 30))
    env.release(last + QPoint(40, 30))

    _assert_discarded(env, base, history)
    env.assert_idle()


def test_switching_twice_keeps_the_drag_discarded(env: Env) -> None:
    objs, last = _start_drag(env, _rect)
    base, history = env.model(), env.history()

    env.switch("rect")
    env.switch("select")
    assert env.tm._select_discarded_ids == (objs["rect"].id,)
    env.move(last + QPoint(40, 30))
    env.wheel(last + QPoint(40, 30))
    env.release(last + QPoint(40, 30))

    _assert_discarded(env, base, history)
    env.assert_idle()


def test_release_after_switch_is_not_given_to_the_new_tool(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, last = _start_drag(env, _rect)
    calls: list[str] = []
    handlers = env.tm._handlers["rect"]
    monkeypatch.setitem(
        env.tm._handlers,
        "rect",
        handlers._replace(release=lambda *_: calls.append("release") or True),
    )

    env.switch("rect")
    env.release(last)

    assert calls == []


def test_cancelled_connector_endpoint_drag_ignores_later_drag_to(env: Env) -> None:
    """取り消し後に move が届いても端点が動き直さない（Box/Endpoint と同じ防御）。"""
    objs = _objects(env)
    env.select(objs["conn"])
    handles = env.item(objs["conn"])._handles
    handles.begin_drag("target", QPointF(500.0, 660.0))
    handles.drag_to("target", QPointF(560.0, 700.0))
    handles.cancel_drag()

    handles.drag_to("target", QPointF(580.0, 720.0))
    handles.end_drag("target")

    assert env.mismatches() == []
    assert objs["conn"].target_point == [500, 660]


@pytest.mark.parametrize("dest", DESTS)
def test_tool_switch_cancels_artboard_grip(env: Env, dest: str) -> None:
    env.view.fit_to_artboard()
    QTest.qWait(1)
    env.with_redo(env.add(RectObject, x=300, y=300, width=200, height=100))
    size = (env.d.artboard.width_px, env.d.artboard.height_px)
    history = env.history()
    p0 = env.view._grip_rect_viewport().center()
    env.press(p0)
    env.move(p0 + QPoint(-60, -40))
    assert env.view._grip_drag_origin_px is not None

    env.switch(dest)
    assert env.view._grip_drag_origin_px is None
    assert env.view._grip_preview_px is None
    assert busy_state(env.w)["busy"]  # ボタンはまだ押されている
    env.move(p0 + QPoint(-90, -60))
    env.release(p0 + QPoint(-90, -60))

    assert (env.d.artboard.width_px, env.d.artboard.height_px) == size
    assert env.history() == history
    env.assert_idle()


@pytest.mark.parametrize("dest", DESTS)
def test_tool_switch_during_rubber_band(env: Env, dest: str) -> None:
    objs = _objects(env)
    base, history = env.model(), env.history()
    p0 = env.at(240, 240)
    env.press(p0)
    env.move(p0 + QPoint(150, 50))
    env.move(p0 + QPoint(320, 90))
    assert not env.view.rubberBandRect().isNull()

    env.switch(dest)
    assert env.view.rubberBandRect().isNull()
    env.release(p0 + QPoint(320, 90))

    assert env.view.rubberBandRect().isNull()
    _assert_discarded(env, base, history)
    env.assert_idle()
    _assert_next_drag_works(env, objs["fresh"])


@pytest.mark.parametrize("tool", ["rect", "line", "connector", "freehand", "text", "math"])
@pytest.mark.parametrize("dest", ["select", "curve", "ellipse"])
def test_tool_switch_drops_the_draft(env: Env, tool: str, dest: str) -> None:
    env.switch(tool)
    p0 = env.at(120, 200)
    env.press(p0)
    env.move(p0 + QPoint(40, 30))
    env.move(p0 + QPoint(90, 60))
    history = env.history()

    env.switch(dest)
    env.move(p0 + QPoint(120, 80))
    env.release(p0 + QPoint(120, 80))

    assert env.d.objects == []
    assert env.history() == history
    assert env.tm._preview_item is None
    env.assert_idle()


def test_switch_during_crop_handle_drag_commits(env: Env, tmp_path: Any) -> None:
    from PIL import Image

    (tmp_path / "assets").mkdir()
    Image.new("RGB", (200, 100), "red").save(tmp_path / "assets" / "a.png")
    image = env.add(ImageObject, x=300, y=130, width=200, height=100, src="assets/a.png")
    env.select(image)
    item = env.item(image)
    item.begin_crop()
    p0 = env.of(item._crop_overlay._handles._handles["br"])
    scale = env.view.transform().m11()
    env.press(p0)
    env.move(p0 + QPoint(-30, -15))
    env.move(p0 + QPoint(-60, -30))

    env.switch("rect")
    env.move(p0 + QPoint(-90, -45))
    env.release(p0 + QPoint(-90, -45))

    assert env.scene.active_crop_item() is None
    assert (image.width, image.height) == pytest.approx(
        (200 - 60 / scale, 100 - 30 / scale), abs=1.5
    )
    assert env.mismatches() == []
    env.assert_idle()


def test_switch_during_node_drag_commits(env: Env) -> None:
    curve = env.add(
        CurveObject, x=300, y=130, width=200, height=100, points=[[0, 0], [0.5, 1], [1, 0]]
    )
    env.select(curve)
    assert env.item(curve).begin_node_edit()
    before = curve.to_dict()
    p0 = env.at(400, 230)
    env.press(p0)
    env.move(p0 + QPoint(40, -50))

    env.switch("rect")
    committed = curve.to_dict()
    env.move(p0 + QPoint(80, -90))
    env.release(p0 + QPoint(80, -90))

    assert env.scene.active_node_edit_item() is None
    assert committed != before
    assert curve.to_dict() == committed
    assert env.mismatches() == []
    env.assert_idle()


def test_same_tool_keeps_the_edit_mode_drag(env: Env) -> None:
    """編集モード中の同じツールの再選択は、モードもそのドラッグも続ける。"""
    curve = env.add(
        CurveObject, x=300, y=130, width=200, height=100, points=[[0, 0], [0.5, 1], [1, 0]]
    )
    env.select(curve)
    item = env.item(curve)
    assert item.begin_node_edit()
    scale = env.view.transform().m11()
    p0 = env.at(400, 230)
    env.press(p0)
    env.move(p0 + QPoint(20, -25))

    env.switch("select")
    assert env.scene.active_node_edit_item() is item
    env.move(p0 + QPoint(40, -50))
    env.release(p0 + QPoint(40, -50))
    item.commit_node_edit()

    u, v = curve.points[1]
    node = (curve.x + u * curve.width, curve.y + v * curve.height)
    assert node == pytest.approx((400 + 40 / scale, 230 - 50 / scale), abs=1.5)


def test_curve_closed_by_press_is_not_treated_as_a_discard(env: Env) -> None:
    """始点クリックで閉じる確定は press の処理中に select へ戻る。破棄扱いにしない。"""
    env.switch("curve")
    for point in [(300, 300), (400, 300), (350, 400)]:
        p = env.at(*point)
        env.press(p)
        env.release(p)
    start = env.at(300, 300)

    env.press(start)

    assert env.tm.current_tool() == "select"
    assert not env.tm._select_discarded
    assert len(env.d.objects) == 1
    assert env.scene.selected_objects() == env.d.objects
    env.release(start)
    env.assert_idle()
