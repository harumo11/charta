"""CanvasView の入口でのマウスジェスチャの振り分け（パン・別ボタン・ダブルクリック）。

入力は `QTest` の QWindow 版（`QApplication.mouseButtons()`・暗黙のグラブ・
ショートカット表・ダブルクリック判定が実機と同じ経路を通る）。
"""

from __future__ import annotations

import math
from typing import Any

import pytest
import shiboken6
from PySide6.QtCore import QEvent, QObject, QPoint, QPointF, Qt
from PySide6.QtGui import QCursor, QFocusEvent, QMouseEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import (
    QApplication,
    QGraphicsSceneMouseEvent,
    QGraphicsView,
    QWidget,
)

from app.commands.commands import AddObjectCommand, SetGeometryCommand
from app.graphics.routing import line_endpoints_from_model, model_connector_route
from app.model.document import Document
from app.model.objects import (
    ConnectorObject,
    CurveObject,
    ImageObject,
    LineObject,
    MathObject,
    RectObject,
    TextObject,
)
from app.scene.items.math_item import MathItem
from app.ui.main_window import MainWindow

L = Qt.MouseButton.LeftButton
R = Qt.MouseButton.RightButton
M = Qt.MouseButton.MiddleButton
NO = Qt.KeyboardModifier.NoModifier
K = Qt.Key
DRAG = QPoint(60, 40)


class Env:
    def __init__(self, w: MainWindow, tmp_path: Any) -> None:
        self.w, self.tmp = w, tmp_path
        self.d = Document()
        self.d.base_dir = str(tmp_path)
        w._replace_document(self.d)
        self.view, self.tm = w.view, w.tool_manager
        self.scene, self.stack = w.scene, w.undo_stack
        self.scene.set_snap_enabled(False)
        self.view._apply_zoom_factor(1.0 / self.view.transform().m11())
        self.view.centerOn(QPointF(450.0, 450.0))
        self.view.setFocus()
        self.rect = self.add(RectObject, x=300, y=300, width=200, height=100)
        self.other = self.add(RectObject, x=620, y=300, width=100, height=80)
        self.spare = self.add(RectObject, x=300, y=600, width=100, height=80)
        self.add(ConnectorObject, source_id=self.rect.id, target_id=self.spare.id)
        QTest.qWait(1)

    # -- 組み立て
    def add(self, cls: type, **kwargs: Any) -> Any:
        obj = cls(id=self.d.new_id(), **kwargs)
        self.stack.push(AddObjectCommand(self.d, obj))
        return obj

    def image(self, **kwargs: Any) -> Any:
        from PIL import Image

        (self.tmp / "assets").mkdir(exist_ok=True)
        Image.new("RGB", (200, 100), "red").save(self.tmp / "assets" / "a.png")
        return self.add(ImageObject, src="assets/a.png", **kwargs)

    def item(self, obj: Any) -> Any:
        return self.scene.item_for(obj)

    def select(self, *objs: Any) -> None:
        self.scene.select_exactly(list(objs))
        QTest.qWait(1)

    def selected(self) -> set[int]:
        return {o.id for o in self.scene.selected_objects()}

    # -- 入力
    def at(self, x: float, y: float) -> QPoint:
        return self.view.mapFromScene(QPointF(x, y))

    def of(self, handle: Any) -> QPoint:
        return self.view.mapFromScene(handle.scenePos())

    def win(self, p: QPoint) -> QPoint:
        return self.view.viewport().mapTo(self.w, p)

    def press(self, p: QPoint, button: Qt.MouseButton = L) -> None:
        QTest.mousePress(self.w.windowHandle(), button, NO, self.win(p))
        QApplication.processEvents()

    def move(self, p: QPoint) -> None:
        QTest.mouseMove(self.w.windowHandle(), self.win(p))
        QApplication.processEvents()

    def release(self, p: QPoint, button: Qt.MouseButton = L) -> None:
        QTest.mouseRelease(self.w.windowHandle(), button, NO, self.win(p))
        QApplication.processEvents()

    def drag(self, p: QPoint, button: Qt.MouseButton = L, delta: QPoint = DRAG) -> None:
        self.press(p, button)
        self.move(p + delta / 2)
        self.move(p + delta)
        self.release(p + delta, button)

    def double_press(self, p: QPoint, button: Qt.MouseButton = L) -> list[str]:
        """クリック → 間隔内の 2 回目の press（Qt 自身に DblClick を作らせる）。"""
        log = _EventLog(self.view.viewport())
        previous = QApplication.doubleClickInterval()
        QApplication.setDoubleClickInterval(100000)
        try:
            self.press(p, button)
            self.release(p, button)
            self.press(p, button)
        finally:
            QApplication.setDoubleClickInterval(previous)
            self.view.viewport().removeEventFilter(log)
        return log.types

    def key(self, key: Qt.Key) -> None:
        QTest.keyClick(self.w.windowHandle(), key)
        QApplication.processEvents()

    def key_down(self, key: Qt.Key) -> None:
        QTest.keyPress(self.w.windowHandle(), key)
        QApplication.processEvents()

    def key_up(self, key: Qt.Key) -> None:
        QTest.keyRelease(self.w.windowHandle(), key)
        QApplication.processEvents()

    def move_without_buttons(self, p: QPoint) -> None:
        """release を取りこぼした後の、ボタンが離れている move。"""
        vp = self.view.viewport()
        QApplication.sendEvent(
            vp,
            QMouseEvent(
                QEvent.Type.MouseMove,
                QPointF(p),
                QPointF(vp.mapToGlobal(p)),
                Qt.MouseButton.NoButton,
                Qt.MouseButton.NoButton,
                NO,
            ),
        )
        QApplication.processEvents()

    # -- 判定
    def scroll(self) -> tuple[int, int]:
        return (
            self.view.horizontalScrollBar().value(),
            self.view.verticalScrollBar().value(),
        )

    def model(self) -> list[dict[str, Any]]:
        return [o.to_dict() for o in self.d.objects]

    def mismatches(self) -> list[str]:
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
        return out

    def assert_idle(self) -> None:
        assert not self.tm.is_interacting()
        assert not self.view._left_down
        assert not self.view.is_panning
        assert self.view._pan_button is None
        assert self.scene.mouseGrabberItem() is None
        assert self.scene.active_handle_owner is None
        assert self.scene._move_session_starts is None

    def assert_next_drag_ok(self) -> None:
        if self.tm.current_tool() != "select":
            self.tm.set_tool("select")
        obj = self.spare
        before, index = (obj.x, obj.y), self.stack.index()
        p = self.at(obj.x + 30, obj.y + 30)
        delta = QPoint(33, 27)
        zoom = self.view.transform().m11()
        self.press(p)
        self.move(p + delta / 2)
        self.move(p + delta)
        live = self.item(obj).pos()
        self.release(p + delta)
        assert (live.x(), live.y()) == pytest.approx((obj.x, obj.y))
        assert (obj.x - before[0]) * zoom == pytest.approx(delta.x(), abs=1.01)
        assert (obj.y - before[1]) * zoom == pytest.approx(delta.y(), abs=1.01)
        assert self.stack.index() == index + 1
        assert self.mismatches() == []


class _EventLog(QObject):
    def __init__(self, target: QObject) -> None:
        super().__init__()
        self.types: list[str] = []
        target.installEventFilter(self)

    def eventFilter(self, obj: QObject, event: QEvent) -> bool:
        if event.type() in (
            QEvent.Type.MouseButtonPress,
            QEvent.Type.MouseButtonDblClick,
            QEvent.Type.MouseButtonRelease,
        ):
            self.types.append(event.type().name)
        return False


@pytest.fixture
def env(qapp: Any, tmp_path: Any) -> Any:
    interval = QApplication.doubleClickInterval()
    w = MainWindow()
    w.resize(1400, 900)
    w.show()
    w.activateWindow()
    QTest.qWait(20)
    e = Env(w, tmp_path)
    yield e
    QApplication.setDoubleClickInterval(interval)
    if shiboken6.isValid(w):
        for button in (L, M, R):
            if QApplication.mouseButtons() & button:
                e.release(QPoint(5, 5), button)
        w.undo_stack.setClean()
        w.close()


# -- パン ---------------------------------------------------------------------


def _zoom_for_pan(e: Env) -> None:
    """スクロールの余地を作る。"""
    e.view._apply_zoom_factor(2.0)
    e.view.centerOn(QPointF(420, 380))
    QApplication.processEvents()


def _pan_start(e: Env, target: str) -> tuple[QPoint, str]:
    """パンを始める位置と、そのとき入っている編集モードの getter 名。"""
    if target == "empty":
        return e.at(420, 450), ""
    if target == "body":
        return e.at(350, 330), ""
    if target == "resize_handle":
        e.select(e.rect)
        return e.of(e.item(e.rect)._handles._handles["br"]), ""
    if target == "endpoint_handle":
        line = e.add(LineObject, p1=[300, 450], p2=[500, 450])
        e.select(line)
        return e.of(e.item(line)._handles._handles["p2"]), ""
    if target == "line_body":
        e.add(LineObject, p1=[300, 450], p2=[500, 450])
        return e.at(350, 450), ""
    if target in ("crop_outside", "crop_handle"):
        image = e.image(x=300, y=450, width=200, height=100)
        e.select(image)
        e.item(image).begin_crop()
        if target == "crop_outside":
            return e.at(350, 330), "active_crop_item"
        return e.of(e.item(image)._crop_overlay._handles._handles["br"]), "active_crop_item"
    if target.startswith("tool_"):
        e.tm.set_tool(target.removeprefix("tool_"))
        return e.at(350, 330), ""
    raise AssertionError(target)


PAN_TARGETS = [
    "empty",
    "body",
    "resize_handle",
    "endpoint_handle",
    "line_body",
    "crop_outside",
    "crop_handle",
    "tool_rect",
    "tool_line",
    "tool_freehand",
    "tool_text",
    "tool_curve",
]


def _assert_drag_mode_matches_tool(e: Env) -> None:
    want = "RubberBandDrag" if e.tm.current_tool() == "select" else "NoDrag"
    assert e.view.dragMode().name == want


def _assert_hover_does_not_scroll(e: Env, p: QPoint) -> None:
    scroll = e.scroll()
    e.move(p + QPoint(5, 5))
    e.move(p + QPoint(90, 80))
    assert e.scroll() == scroll


@pytest.mark.parametrize("kind", ["middle", "space"])
@pytest.mark.parametrize("target", PAN_TARGETS)
def test_pan_scrolls_and_touches_nothing(env: Env, kind: str, target: str) -> None:
    _zoom_for_pan(env)
    p, mode = _pan_start(env, target)
    button = M if kind == "middle" else L
    model, index, scroll = env.model(), env.stack.index(), env.scroll()
    count = len(env.scene.items())

    if kind == "space":
        env.key_down(K.Key_Space)
    env.press(p, button)
    env.move(p + DRAG / 2)
    env.move(p + DRAG)
    assert env.mismatches() == []
    env.release(p + DRAG, button)
    if kind == "space":
        env.key_up(K.Key_Space)

    assert env.scroll() == (scroll[0] - DRAG.x(), scroll[1] - DRAG.y())
    assert env.model() == model
    assert env.stack.index() == index
    assert env.mismatches() == []
    assert len(env.scene.items()) == count
    if mode:
        assert getattr(env.scene, mode)() is not None
    env.assert_idle()
    _assert_drag_mode_matches_tool(env)
    _assert_hover_does_not_scroll(env, p)


@pytest.mark.parametrize("start", ["empty", "body", "resize_handle"])
def test_space_released_before_the_button_keeps_panning(env: Env, start: str) -> None:
    _zoom_for_pan(env)
    p, _ = _pan_start(env, start)
    model, scroll = env.model(), env.scroll()
    env.key_down(K.Key_Space)
    env.press(p)
    env.move(p + DRAG / 2)
    env.key_up(K.Key_Space)
    env.move(p + DRAG)
    assert env.scroll() == (scroll[0] - DRAG.x(), scroll[1] - DRAG.y())
    env.release(p + DRAG)

    assert env.model() == model
    env.assert_idle()
    _assert_drag_mode_matches_tool(env)
    _assert_hover_does_not_scroll(env, p)
    env.view._apply_zoom_factor(0.5)
    env.view.centerOn(QPointF(450, 450))
    env.assert_next_drag_ok()


@pytest.mark.parametrize("kind", ["middle", "space"])
@pytest.mark.parametrize(
    "first, key, then", [("select", K.Key_R, "rect"), ("rect", K.Key_V, "select")]
)
def test_tool_switch_during_pan(env: Env, kind: str, first: str, key: Qt.Key, then: str) -> None:
    _zoom_for_pan(env)
    env.tm.set_tool(first)
    p = env.at(420, 450)
    button = M if kind == "middle" else L
    model = env.model()
    if kind == "space":
        env.key_down(K.Key_Space)
    env.press(p, button)
    env.move(p + DRAG / 2)
    env.key(key)
    env.move(p + DRAG)
    env.release(p + DRAG, button)
    if kind == "space":
        env.key_up(K.Key_Space)

    assert env.tm.current_tool() == then
    assert env.model() == model
    env.assert_idle()
    _assert_drag_mode_matches_tool(env)
    _assert_hover_does_not_scroll(env, p)


def test_space_during_left_drag_does_not_start_panning(env: Env) -> None:
    p = env.at(440, 330)
    env.press(p)
    env.move(p + DRAG / 2)
    env.key_down(K.Key_Space)
    env.move(p + DRAG)
    assert not env.view.is_panning
    assert env.mismatches() != []  # ドラッグが続いている（画面だけ先に動く）
    env.release(p + DRAG)
    env.key_up(K.Key_Space)
    assert (env.rect.x, env.rect.y) == pytest.approx((360, 340))
    assert env.mismatches() == []
    env.assert_idle()
    env.assert_next_drag_ok()


def test_alt_during_middle_pan_does_not_end_it(env: Env) -> None:
    _zoom_for_pan(env)
    p = env.at(420, 450)
    scroll = env.scroll()
    env.press(p, M)
    env.move(p + DRAG / 2)
    env.key_down(K.Key_Alt)
    env.key_up(K.Key_Alt)
    env.move(p + DRAG)
    assert env.view.is_panning
    assert env.scroll() == (scroll[0] - DRAG.x(), scroll[1] - DRAG.y())
    env.release(p + DRAG, M)
    env.assert_idle()


def test_focus_out_drops_space_pan(env: Env) -> None:
    """Space の keyRelease が別ウィンドウへ行っても、パン状態が残らない。"""
    env.key_down(K.Key_Space)
    other = QWidget()
    other.show()
    other.activateWindow()
    QTest.qWait(20)
    QTest.keyRelease(other.windowHandle(), K.Key_Space)
    other.close()
    env.w.activateWindow()
    env.view.setFocus()
    QApplication.sendEvent(env.view, QFocusEvent(QEvent.Type.FocusOut))
    env.view.setFocus()
    QTest.qWait(20)

    assert not env.view.is_panning
    _assert_drag_mode_matches_tool(env)
    env.assert_next_drag_ok()


def test_lost_middle_release_is_finished_by_a_move_without_buttons(env: Env) -> None:
    _zoom_for_pan(env)
    p = env.at(420, 450)
    env.press(p, M)
    env.move(p + DRAG)
    env.move_without_buttons(p + DRAG)
    scroll = env.scroll()
    env.move_without_buttons(p + DRAG * 2)
    assert env.scroll() == scroll
    assert not env.view.is_panning
    _assert_drag_mode_matches_tool(env)
    env.release(p, M)


def test_stale_pan_is_finished_by_the_next_press(env: Env) -> None:
    """release を取りこぼし、move も無いまま次の press が来ても固まらない。"""
    p = env.at(420, 450)
    env.press(p, M)
    vp = env.view.viewport()
    QApplication.sendEvent(
        vp,
        QMouseEvent(QEvent.Type.MouseButtonPress, QPointF(p), QPointF(vp.mapToGlobal(p)), L, L, NO),
    )
    assert not env.view.is_panning
    assert env.view._left_down
    QApplication.sendEvent(
        vp,
        QMouseEvent(
            QEvent.Type.MouseButtonRelease,
            QPointF(p),
            QPointF(vp.mapToGlobal(p)),
            L,
            Qt.MouseButton.NoButton,
            NO,
        ),
    )
    env.release(p, M)
    env.assert_idle()


@pytest.mark.parametrize("tool", ["select", "curve"])
def test_middle_double_press_pans(env: Env, tool: str) -> None:
    env.tm.set_tool(tool)
    _zoom_for_pan(env)
    env.add(TextObject, x=300, y=420, width=200, height=40, text="hello")
    p = env.at(330, 440)
    scroll = env.scroll()
    types = env.double_press(p, M)
    assert "MouseButtonDblClick" in types
    env.move(p + DRAG)
    env.release(p + DRAG, M)
    assert env.scroll() == (scroll[0] - DRAG.x(), scroll[1] - DRAG.y())
    assert env.scene.active_text_edit_item() is None
    env.assert_idle()


def test_space_double_press_pans_instead_of_opening_editor(env: Env) -> None:
    _zoom_for_pan(env)
    env.add(TextObject, x=300, y=420, width=200, height=40, text="hello")
    p = env.at(330, 440)
    scroll = env.scroll()
    env.key_down(K.Key_Space)
    env.double_press(p)
    env.move(p + DRAG)
    env.release(p + DRAG)
    env.key_up(K.Key_Space)
    assert env.scroll() == (scroll[0] - DRAG.x(), scroll[1] - DRAG.y())
    assert env.scene.active_text_edit_item() is None
    env.assert_idle()


# -- 別ボタンの割り込み ---------------------------------------------------------


def _drag_target(e: Env, target: str) -> tuple[QPoint, Any]:
    """ドラッグを始める位置と、(確定後に) 変化を読む関数。"""
    if target == "body":
        return e.at(440, 330), lambda: (e.rect.x, e.rect.y)
    if target == "resize_handle":
        e.select(e.rect)
        return (
            e.of(e.item(e.rect)._handles._handles["br"]),
            lambda: (e.rect.width, e.rect.height),
        )
    if target == "endpoint_handle":
        line = e.add(LineObject, p1=[300, 500], p2=[500, 500])
        e.select(line)
        return e.of(e.item(line)._handles._handles["p2"]), lambda: tuple(line.p2)
    conn = e.add(
        ConnectorObject, source_point=[300, 500], target_point=[500, 500], routing="straight"
    )
    e.select(conn)
    handle = e.item(conn)._handles._endpoint_handles["target"]
    return e.of(handle), lambda: tuple(conn.target_point)


@pytest.mark.parametrize("button", [R, M], ids=["right", "middle"])
@pytest.mark.parametrize("target", ["body", "resize_handle", "endpoint_handle", "connector_handle"])
def test_second_button_during_left_drag_is_ignored(
    env: Env, target: str, button: Qt.MouseButton
) -> None:
    menus: list[Any] = []
    env.view.context_menu_requested.disconnect()
    env.view.context_menu_requested.connect(lambda *a: menus.append(a))
    p, value = _drag_target(env, target)
    before, index, scroll = value(), env.stack.index(), env.scroll()
    env.press(p)
    env.move(p + DRAG / 2)
    env.press(p + DRAG / 2, button)
    env.release(p + DRAG / 2, button)
    env.move(p + DRAG)
    env.release(p + DRAG)

    zoom = env.view.transform().m11()
    assert value() == pytest.approx(
        (before[0] + DRAG.x() / zoom, before[1] + DRAG.y() / zoom), abs=1.5
    )
    assert env.stack.index() == index + 1
    assert env.mismatches() == []
    assert env.scroll() == scroll
    assert menus == []
    env.assert_idle()
    _assert_drag_mode_matches_tool(env)
    env.assert_next_drag_ok()


@pytest.mark.parametrize("first_released", ["left", "right"])
def test_left_drag_while_right_is_held_does_nothing(env: Env, first_released: str) -> None:
    env.view.context_menu_requested.disconnect()
    model, index = env.model(), env.stack.index()
    p = env.at(440, 330)
    env.press(p, R)
    env.press(p, L)
    env.move(p + DRAG / 2)
    env.move(p + DRAG)
    if first_released == "left":
        env.release(p + DRAG, L)
        env.release(p + DRAG, R)
    else:
        env.release(p + DRAG, R)
        env.move(p + DRAG * 1.2)
        env.release(p + DRAG * 1.2, L)

    assert env.model() == model
    assert env.stack.index() == index
    assert env.mismatches() == []
    env.assert_idle()
    env.assert_next_drag_ok()


def test_lost_release_of_ignored_button_does_not_wedge(env: Env) -> None:
    """捨てたボタンの release が届かなくても、次の操作は普通に通る。"""
    p = env.at(440, 330)
    env.press(p)
    vp = env.view.viewport()
    env.view._swallowed = R
    env.release(p)
    QApplication.sendEvent(
        vp,
        QMouseEvent(QEvent.Type.MouseButtonPress, QPointF(p), QPointF(vp.mapToGlobal(p)), L, L, NO),
    )
    assert env.view._swallowed == Qt.MouseButton.NoButton
    env.release(p)
    env.assert_next_drag_ok()


# -- ダブルクリック起点のドラッグ -------------------------------------------------


def _dbl_setup(e: Env, target: str) -> tuple[QPoint, QPoint]:
    if target == "rect":
        return e.at(440, 330), DRAG
    if target == "multi":
        e.select(e.rect, e.other)
        return e.at(440, 330), DRAG
    if target == "group":
        e.rect.group_id = e.other.group_id = 1
        return e.at(440, 330), DRAG
    if target == "resize_handle":
        e.select(e.rect)
        return e.of(e.item(e.rect)._handles._handles["br"]), DRAG
    if target == "empty":
        return e.at(240, 240), QPoint(200, 90)
    e.view.fit_to_artboard()
    QTest.qWait(1)
    return e.view._grip_rect_viewport().center(), QPoint(-60, -40)


@pytest.mark.parametrize("target", ["rect", "multi", "group", "resize_handle", "empty", "grip"])
def test_drag_starting_with_a_double_click(env: Env, target: str) -> None:
    p, delta = _dbl_setup(env, target)
    index, size = env.stack.index(), env.d.artboard.width_px
    types = env.double_press(p)
    assert "MouseButtonDblClick" in types
    env.move(p + delta / 2)
    env.move(p + delta)
    if target == "empty":
        assert not env.view.rubberBandRect().isNull()
    else:
        assert env.view._left_down
    env.release(p + delta)

    assert env.mismatches() == []
    env.assert_idle()
    if target == "empty":
        assert env.stack.index() == index
        assert env.rect.id in env.selected()
    else:
        assert env.stack.index() == index + 1
    if target == "grip":
        assert env.d.artboard.width_px < size
    else:
        env.assert_next_drag_ok()


def test_jitter_during_double_click_keeps_screen_and_model(env: Env) -> None:
    p = env.at(440, 330)
    model = env.model()
    types = env.double_press(p)
    assert "MouseButtonDblClick" in types
    env.move(p + QPoint(1, 0))
    env.release(p + QPoint(1, 0))
    assert env.model() == model
    assert env.mismatches() == []
    env.assert_idle()


def _editor_setup(e: Env, kind: str) -> tuple[Any, QPoint]:
    if kind == "text":
        return e.add(TextObject, x=300, y=130, width=200, height=40, text="hello"), e.at(330, 150)
    if kind == "image":
        return e.image(x=300, y=130, width=200, height=100), e.at(340, 160)
    if kind == "curve":
        obj = e.add(
            CurveObject, x=300, y=130, width=200, height=100, points=[[0, 0], [0.5, 1], [1, 0]]
        )
        # 選択で出るハンドルを避けて、曲線の途中の点を使う。
        path = e.item(obj)._build_local_path()
        point = e.item(obj).mapToScene(path.pointAtPercent(0.2))
        return obj, e.view.mapFromScene(point)
    if kind == "math":
        return e.add(MathObject, x=300, y=130, width=80, height=50, latex="x^2"), e.at(330, 150)
    obj = e.add(LineObject, p1=[300, 500], p2=[500, 500])
    return obj, e.at(350, 500)


@pytest.mark.parametrize("tool", ["select", "rect"])
@pytest.mark.parametrize("kind", ["text", "image", "curve", "math", "line"])
def test_double_click_still_opens_the_editor(
    env: Env, monkeypatch: pytest.MonkeyPatch, kind: str, tool: str
) -> None:
    if tool != "select" and kind not in ("text", "line"):
        pytest.skip("作図ツール中の確認は text と線")
    math_opened: list[Any] = []
    monkeypatch.setattr(MathItem, "edit_latex", lambda self: math_opened.append(self.obj))
    obj, p = _editor_setup(env, kind)
    label_requests: list[Any] = []
    env.scene.label_edit_requested.connect(label_requests.append)
    env.tm.set_tool(tool)

    env.double_press(p)
    env.release(p)

    if kind == "text":
        assert env.scene.active_text_edit_item() is env.item(obj)
    elif kind == "image":
        assert env.scene.active_crop_item() is env.item(obj)
    elif kind == "curve":
        assert env.scene.active_node_edit_item() is env.item(obj)
    elif kind == "math":
        assert math_opened == [obj]
    else:
        assert label_requests == [obj]


def test_double_click_in_the_text_editor_selects_a_word(env: Env) -> None:
    text = env.add(TextObject, x=300, y=130, width=300, height=40, text="hello world")
    item = env.item(text)
    env.select(text)
    item.begin_text_edit()
    QApplication.processEvents()
    env.double_press(env.at(315, 130 + text.height / 2))
    env.release(env.at(315, 130 + text.height / 2))
    assert env.scene.active_text_edit_item() is item
    assert item._editor.textCursor().selectedText() == "hello"


@pytest.mark.parametrize("target", ["rect", "text", "empty"])
def test_double_press_drag_with_a_drawing_tool_draws(env: Env, target: str) -> None:
    env.add(TextObject, x=600, y=130, width=200, height=40, text="hello")
    env.tm.set_tool("rect")
    p = env.at(440, 330) if target == "rect" else env.at(150, 200)
    if target == "text":
        p = env.at(150, 450)
    count, index = len(env.d.objects), env.stack.index()
    env.double_press(p)
    env.move(p + DRAG / 2)
    env.move(p + DRAG)
    env.release(p + DRAG)
    assert len(env.d.objects) == count + 1
    assert env.stack.index() == index + 1
    assert env.mismatches() == []
    env.assert_idle()


# -- 選択ツールでクリックした後の、作図ツールのダブルクリック --------------------


def _click_alone(e: Env, p: QPoint) -> None:
    """次の press と合体しない単独のクリック。"""
    QApplication.setDoubleClickInterval(0)
    e.press(p)
    e.release(p)
    e.view.setFocus()


def _open_editor(e: Env, obj: Any, math_opened: list[Any], labels: list[Any]) -> list[str]:
    modes = [
        name
        for name, active in (
            ("image", e.scene.active_crop_item()),
            ("curve", e.scene.active_node_edit_item()),
            ("text", e.scene.active_text_edit_item()),
        )
        if active is e.item(obj)
    ]
    if math_opened == [obj]:
        modes.append("math")
    if labels == [obj]:
        modes.append("line")
    return modes


def _leave_editor(e: Env, obj: Any) -> None:
    for name in ("cancel_crop", "cancel_node_edit", "cancel_text_edit"):
        cancel = getattr(e.item(obj), name, None)
        if cancel is not None:
            cancel()


@pytest.mark.parametrize("modifier", ["none", "ctrl"])
@pytest.mark.parametrize("before", ["other", "self"])
@pytest.mark.parametrize("kind", ["text", "image", "curve", "math", "line"])
def test_drawing_tool_double_click_after_a_select_tool_click(
    env: Env, monkeypatch: pytest.MonkeyPatch, kind: str, before: str, modifier: str
) -> None:
    if kind == "line" and modifier == "ctrl":
        pytest.skip("線の Ctrl 付きはラベル欄を開かない")
    math_opened: list[Any] = []
    monkeypatch.setattr(MathItem, "edit_latex", lambda self: math_opened.append(self.obj))
    obj, p = _editor_setup(env, kind)
    labels: list[Any] = []
    env.scene.label_edit_requested.connect(labels.append)
    _click_alone(env, env.at(330, 330) if before == "other" else p)
    selected = env.selected()
    assert selected == {env.rect.id if before == "other" else obj.id}
    env.tm.set_tool("rect")
    index, count = env.stack.index(), len(env.d.objects)

    mods = Qt.KeyboardModifier.ControlModifier if modifier == "ctrl" else NO
    handle, at = env.w.windowHandle(), env.win(p)
    log = _EventLog(env.view.viewport())
    # 同じ位置を事前に押した場合に、1 回目の press がそれと合体しないようにする。
    QApplication.setDoubleClickInterval(1)
    QTest.qWait(20)
    for index_, send in enumerate((QTest.mousePress, QTest.mouseRelease) * 2):
        if index_ == 2:
            QApplication.setDoubleClickInterval(100000)
        send(handle, L, mods, at)
        QApplication.processEvents()
    env.view.viewport().removeEventFilter(log)

    assert log.types == [
        "MouseButtonPress",
        "MouseButtonRelease",
        "MouseButtonDblClick",
        "MouseButtonRelease",
    ]
    assert _open_editor(env, obj, math_opened, labels) == [kind]
    # 選択は、直前に何も押していないとき（プログラムで選択）と同じ結果になる。
    if kind == "math" and modifier == "ctrl":
        expected = selected  # release はダイアログが受け取るので、Ctrl の反転は起きない
    elif modifier == "none":
        expected = {obj.id}
    elif before == "other":
        expected = {env.rect.id, obj.id}
    else:
        expected = set()  # Ctrl の反転
    assert env.selected() == expected
    assert env.stack.index() == index
    assert len(env.d.objects) == count
    assert env.mismatches() == []
    env.assert_idle()
    _leave_editor(env, obj)
    env.assert_next_drag_ok()


@pytest.mark.parametrize("entered", [False, True], ids=["group", "entered"])
def test_drawing_tool_double_click_selects_a_grouped_equation_like_a_click(
    env: Env, monkeypatch: pytest.MonkeyPatch, entered: bool
) -> None:
    """数式のダイアログは release を受け取るので、開く前にクリックと同じ選択にする。

    選択が別の図形に残ると、ダイアログを閉じた後の Delete がそちらを消す。
    """
    math_opened: list[Any] = []
    monkeypatch.setattr(MathItem, "edit_latex", lambda self: math_opened.append(self.obj))
    obj, p = _editor_setup(env, "math")
    obj.group_id = env.other.group_id = 7
    if entered:
        env.scene.select_exactly([env.other])
        assert env.scene.entered_group_id() == 7
    else:
        _click_alone(env, env.at(330, 330))
        assert env.selected() == {env.rect.id}
    env.tm.set_tool("rect")
    index = env.stack.index()

    handle, at = env.w.windowHandle(), env.win(p)
    QApplication.setDoubleClickInterval(1)
    QTest.qWait(20)
    for index_, send in enumerate((QTest.mousePress, QTest.mouseRelease) * 2):
        if index_ == 2:
            QApplication.setDoubleClickInterval(100000)
        send(handle, L, NO, at)
        QApplication.processEvents()

    assert math_opened == [obj]
    assert env.selected() == ({obj.id} if entered else {obj.id, env.other.id})
    assert env.scene.entered_group_id() == (7 if entered else None)
    assert env.stack.index() == index
    env.assert_idle()


@pytest.mark.parametrize("x", [450, 375], ids=["midpoint", "beside"])
@pytest.mark.parametrize("target", ["label", "text"])
def test_drawing_tool_double_click_on_a_clicked_connector(env: Env, target: str, x: int) -> None:
    conn = env.add(
        ConnectorObject,
        source_point=[300.0, 480.0],
        target_point=[600.0, 480.0],
        routing="straight",
    )
    text = None
    if target == "text":
        text = env.add(TextObject, x=350, y=460, width=140, height=40, text="abc")
    labels: list[Any] = []
    env.scene.label_edit_requested.connect(labels.append)
    _click_alone(env, env.at(320, 480))
    assert env.selected() == {conn.id}
    env.tm.set_tool("rect")
    index, count = env.stack.index(), len(env.d.objects)

    types = env.double_press(env.at(x, 480))
    env.release(env.at(x, 480))

    assert types == ["MouseButtonPress", "MouseButtonRelease", "MouseButtonDblClick"]
    if text is None:
        assert labels == [conn]
    else:
        assert labels == []
        assert env.scene.active_text_edit_item() is env.item(text)
    assert env.stack.index() == index
    assert len(env.d.objects) == count
    assert env.mismatches() == []
    env.assert_idle()
    if text is not None:
        _leave_editor(env, text)
    env.assert_next_drag_ok()


@pytest.mark.parametrize("before", ["none", "other"])
def test_drawing_tool_double_click_in_the_text_editor_selects_a_word(env: Env, before: str) -> None:
    text = env.add(TextObject, x=300, y=130, width=300, height=40, text="hello world")
    item = env.item(text)
    if before == "other":
        _click_alone(env, env.at(330, 330))
    env.tm.set_tool("rect")
    item.begin_text_edit()
    QApplication.processEvents()
    count = len(env.d.objects)
    p = env.at(315, 130 + text.height / 2)

    env.double_press(p)
    env.release(p)

    assert env.scene.active_text_edit_item() is item
    assert item._editor.textCursor().selectedText() == "hello"
    assert len(env.d.objects) == count
    assert env.scene.mouseGrabberItem() is None


# -- その他 --------------------------------------------------------------------


def _auto_repeat(e: Env, key: Qt.Key, text: str) -> None:
    """押しっぱなしの自動リピートの KeyPress を 1 個（ショートカット表を通す）。"""
    QTest.simulateEvent(e.view, True, key, NO, text, True, -1)
    QApplication.processEvents()


def test_held_tool_key_does_not_discard_a_draft(env: Env) -> None:
    env.tm.set_tool("rect")
    count, index = len(env.d.objects), env.stack.index()
    p = env.at(150, 200)
    env.press(p)
    env.move(p + DRAG / 2)
    for _ in range(3):
        _auto_repeat(env, K.Key_R, "r")
    env.move(p + DRAG)
    env.release(p + DRAG)
    assert len(env.d.objects) == count + 1
    assert env.stack.index() == index + 1


def test_held_tool_key_does_not_discard_a_drag(env: Env) -> None:
    index = env.stack.index()
    p = env.at(440, 330)
    env.press(p)
    env.move(p + DRAG / 2)
    for key, text in ((K.Key_V, "v"), (K.Key_R, "r"), (K.Key_R, "r")):
        _auto_repeat(env, key, text)
    env.move(p + DRAG)
    env.release(p + DRAG)
    assert (env.rect.x, env.rect.y) == pytest.approx((360, 340))
    assert env.stack.index() == index + 1
    assert env.tm.current_tool() == "select"
    assert env.mismatches() == []


@pytest.mark.parametrize("kind", ["middle", "space"])
def test_right_click_during_pan_opens_no_menu(env: Env, kind: str) -> None:
    menus: list[Any] = []
    env.view.context_menu_requested.disconnect()
    env.view.context_menu_requested.connect(lambda *a: menus.append(a))
    p = env.at(440, 330)
    button = M if kind == "middle" else L
    if kind == "space":
        env.key_down(K.Key_Space)
    env.press(p, button)
    env.move(p + DRAG / 2)
    env.press(p + DRAG / 2, R)
    env.release(p + DRAG / 2, R)
    env.release(p + DRAG / 2, button)
    if kind == "space":
        env.key_up(K.Key_Space)
    assert menus == []
    env.assert_idle()


def test_cancelled_grip_drag_restores_the_cursor(env: Env) -> None:
    env.view.fit_to_artboard()
    QTest.qWait(1)
    p = env.view._grip_rect_viewport().center()
    env.move(p)
    env.press(p)
    env.move(p - DRAG)
    assert env.view.cursor().shape() == Qt.CursorShape.SizeFDiagCursor
    env.tm.set_tool("rect")
    assert env.view.cursor().shape() == Qt.CursorShape.ArrowCursor
    env.release(p - DRAG)
    assert env.view.cursor().shape() == Qt.CursorShape.ArrowCursor
    assert env.view.dragMode() == QGraphicsView.DragMode.NoDrag


# -- ロック済みの下（K） -------------------------------------------------------


def _ctrl(e: Env, key: Qt.Key) -> None:
    QTest.keyClick(e.w.windowHandle(), key, Qt.KeyboardModifier.ControlModifier)
    QApplication.processEvents()


@pytest.mark.parametrize("selected", [False, True])
@pytest.mark.parametrize("kind", ["rect", "text", "line"])
def test_drag_under_a_locked_object_moves_the_lower_one(
    env: Env, kind: str, selected: bool
) -> None:
    if kind == "rect":
        target, p = env.rect, env.at(400, 330)
    elif kind == "text":
        target = env.add(TextObject, x=300, y=130, width=200, height=40, text="hello")
        p = env.at(330, 150)
    else:
        target = env.add(LineObject, p1=[300, 150], p2=[500, 150])
        p = env.at(330, 150)
    if selected:
        env.select(target)
    env.add(RectObject, x=280, y=110, width=300, height=300, locked=True)
    before, index = target.to_dict(), env.stack.index()
    env.drag(p)
    assert target.to_dict() != before
    assert env.stack.index() == index + 1
    assert env.selected() == {target.id}
    assert env.mismatches() == []
    env.assert_idle()


def test_double_click_under_a_locked_object_opens_the_lower_editor(env: Env) -> None:
    obj = env.add(TextObject, x=300, y=130, width=200, height=40, text="hello")
    env.add(RectObject, x=280, y=110, width=300, height=100, locked=True)
    env.double_press(env.at(330, 150))
    env.release(env.at(330, 150))
    assert env.scene.active_text_edit_item() is env.item(obj)


# -- ドラッグ中の Ctrl+D / Ctrl+V（Q） -----------------------------------------


@pytest.mark.parametrize("snap", [False, True])
@pytest.mark.parametrize("keys", [(K.Key_D,), (K.Key_C, K.Key_V)])
@pytest.mark.parametrize("target", ["rect", "multi"])
def test_copies_made_during_a_drag_stay_where_the_model_puts_them(
    env: Env, target: str, keys: tuple[Qt.Key, ...], snap: bool
) -> None:
    env.scene.set_snap_enabled(snap)
    if target == "multi":
        env.select(env.rect, env.other)
    p = env.at(440, 330)
    count = len(env.d.objects)
    env.press(p)
    env.move(p + DRAG / 2)
    for key in keys:
        _ctrl(env, key)
    assert len(env.d.objects) > count
    env.move(p + DRAG)
    env.release(p + DRAG)
    assert env.mismatches() == []
    env.assert_idle()


# -- ドラッグ中の Ctrl+Z（U） ---------------------------------------------------


def _undo_case(e: Env, kind: str) -> tuple[Any, QPoint]:
    """直前に 1 回動かした対象と、それを掴む位置を返す。"""
    if kind in ("rect", "resize", "multi"):
        obj = e.rect
        new = {"x": 320.0, "y": 310.0}
    elif kind.startswith("line"):
        obj = e.add(LineObject, p1=[300, 500], p2=[500, 500])
        new = {"p1": [310.0, 520.0], "p2": [510.0, 520.0]}
    else:
        obj = e.add(
            ConnectorObject, source_point=[300, 500], target_point=[500, 500], routing="straight"
        )
        new = {"target_point": [520.0, 520.0]}
    old = {key: getattr(obj, key) for key in new}
    e.stack.push(SetGeometryCommand(e.d, obj, new, old))
    if kind == "multi":
        e.select(obj, e.other)
    else:
        e.select(obj)
    item = e.item(obj)
    if kind == "resize":
        return obj, e.of(item._handles._handles["br"])
    if kind == "line_end":
        return obj, e.of(item._handles._handles["p2"])
    if kind == "multi":
        # 戻らない側（other）を掴む。
        return obj, e.at(660, 340)
    if kind == "rect":
        return obj, e.at(440, 330)
    if kind == "line":
        return obj, e.at(350, 520)
    return obj, e.at(345, 505)


@pytest.mark.parametrize("kind", ["rect", "resize", "multi", "line", "line_end", "connector"])
def test_undo_of_the_dragged_geometry_discards_the_drag(env: Env, kind: str) -> None:
    obj, p = _undo_case(env, kind)
    index = env.stack.index()
    before = env.model()
    env.press(p)
    env.move(p + DRAG / 2)
    env.move(p + DRAG)
    assert env.mismatches() != [] or env.scene.active_handle_owner is not None
    _ctrl(env, K.Key_Z)
    assert env.stack.index() == index - 1
    undone = env.model()
    assert undone != before
    env.move(p + DRAG * 2)
    assert env.tm.is_interacting()  # ボタンはまだ押されている
    assert env.mismatches() == []
    env.release(p + DRAG * 2)

    assert env.model() == undone
    assert (env.stack.index(), env.stack.canRedo()) == (index - 1, True)
    assert env.mismatches() == []
    env.assert_idle()
    env.stack.redo()
    assert env.model() == before
    env.assert_next_drag_ok()


# -- ハンドルと左以外のボタン（H） ----------------------------------------------


def _handle_case(e: Env, kind: str) -> tuple[Any, Any, QPoint]:
    """(対象, ハンドル, 確定すべき掴み点)。"""
    if kind == "resize":
        obj = e.rect
        e.select(obj)
        handle = e.item(obj)._handles._handles["br"]
    elif kind == "line_end":
        obj = e.add(LineObject, p1=[300, 500], p2=[500, 500])
        e.select(obj)
        handle = e.item(obj)._handles._handles["p2"]
    else:
        obj = e.add(
            ConnectorObject, source_point=[300, 500], target_point=[500, 500], routing="straight"
        )
        e.select(obj)
        handle = e.item(obj)._handles._endpoint_handles["target"]
    return obj, handle, e.of(handle)


def _scene_button(e: Env, handle: Any, type_: QEvent.Type, button: Qt.MouseButton) -> None:
    """ビューの振り分けを通さず、ハンドルへ直接ボタンのイベントを配る。"""
    event = QGraphicsSceneMouseEvent(type_)
    event.setButton(button)
    event.setScenePos(handle.scenePos())
    e.scene.sendEvent(handle, event)


@pytest.mark.parametrize("move_after", [True, False])
@pytest.mark.parametrize("button", [R, M])
@pytest.mark.parametrize("kind", ["resize", "line_end", "connector_end"])
def test_handle_ignores_other_buttons(
    env: Env, kind: str, button: Qt.MouseButton, move_after: bool
) -> None:
    obj, handle, p = _handle_case(env, kind)
    before, index = obj.to_dict(), env.stack.index()
    env.press(p)
    env.move(p + DRAG / 2)
    _scene_button(env, handle, QEvent.Type.GraphicsSceneMousePress, button)
    _scene_button(env, handle, QEvent.Type.GraphicsSceneMouseRelease, button)
    assert env.stack.index() == index
    end_point = p + DRAG if move_after else p + DRAG / 2
    if move_after:
        env.move(end_point)
    env.release(end_point)
    assert env.stack.index() == index + 1
    assert obj.to_dict() != before
    assert env.mismatches() == []
    env.assert_idle()
    scene_end = env.view.mapToScene(end_point)
    if kind == "resize":
        assert (obj.x + obj.width, obj.y + obj.height) == pytest.approx(
            (scene_end.x(), scene_end.y()), abs=1.5
        )
    else:
        end = obj.p2 if kind == "line_end" else obj.target_point
        assert end == pytest.approx([scene_end.x(), scene_end.y()], abs=1.5)


@pytest.mark.parametrize("button", [R, M])
@pytest.mark.parametrize("kind", ["resize", "line_end", "connector_end"])
def test_real_second_button_during_handle_drag(env: Env, kind: str, button: Qt.MouseButton) -> None:
    obj, _handle, p = _handle_case(env, kind)
    index = env.stack.index()
    env.press(p)
    env.move(p + DRAG / 2)
    env.press(p + DRAG / 2, button)
    env.release(p + DRAG / 2, button)
    env.move(p + DRAG)
    env.release(p + DRAG)
    assert env.stack.index() == index + 1
    assert env.mismatches() == []
    env.assert_idle()


# -- 切替と取りこぼし（B1-3）・ダブルクリック起点の切替（B2-7） -------------------


class _EatRelease(QObject):
    def eventFilter(self, obj: QObject, event: QEvent) -> bool:
        return event.type() == QEvent.Type.MouseButtonRelease


def _lost_release(e: Env, p: QPoint) -> None:
    """左 release がビューに届かず、ボタンだけが離れた状態にする。"""
    eater = _EatRelease()
    e.view.viewport().installEventFilter(eater)
    e.release(p)
    e.view.viewport().removeEventFilter(eater)
    assert not QApplication.mouseButtons() & L


def test_switch_after_a_lost_release_is_not_busy(env: Env) -> None:
    p = env.at(440, 330)
    env.press(p)
    env.move(p + DRAG)
    _lost_release(env, p + DRAG)
    env.tm.set_tool("line")
    assert not env.tm._left_press_active
    assert not env.tm._select_discarded
    assert not env.tm.is_interacting()


def test_lost_release_after_a_switch_is_not_busy(env: Env) -> None:
    p = env.at(440, 330)
    env.press(p)
    env.move(p + DRAG)
    env.tm.set_tool("line")
    assert env.tm.is_interacting()
    _lost_release(env, p + DRAG)
    assert not env.tm.is_interacting()


@pytest.mark.parametrize("target", ["rect", "resize_handle"])
def test_tool_switch_discards_a_drag_started_by_a_double_click(env: Env, target: str) -> None:
    p, _delta = _dbl_setup(env, target)
    model, index = env.model(), env.stack.index()
    assert "MouseButtonDblClick" in env.double_press(p)
    env.move(p + DRAG)
    env.tm.set_tool("rect")
    assert env.mismatches() == []
    assert env.tm.is_interacting()
    env.release(p + DRAG)
    assert env.model() == model
    assert env.stack.index() == index
    assert env.mismatches() == []
    env.assert_idle()


# -- 編集を開いた後のグラブ（B2-13） --------------------------------------------


@pytest.mark.parametrize("tool", ["rect", "line", "freehand", "connector"])
@pytest.mark.parametrize("kind", ["text", "image"])
def test_no_grab_left_after_editing_from_a_drawing_tool(env: Env, kind: str, tool: str) -> None:
    _obj, p = _editor_setup(env, kind)
    env.tm.set_tool(tool)
    env.double_press(p)
    env.release(p)
    assert env.scene.mouseGrabberItem() is None


def test_math_dialog_leaves_no_grab(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    opened: list[Any] = []
    # 実機ではダイアログが release を受け取る。
    monkeypatch.setattr(MathItem, "edit_latex", lambda self: opened.append(self.obj))
    obj, p = _editor_setup(env, "math")
    env.double_press(p)
    assert opened == [obj]
    assert env.scene.mouseGrabberItem() is None


# -- Space を先に離したパン中のツール切替 ------------------------------------------


@pytest.mark.parametrize("first, key", [("rect", K.Key_V), ("select", K.Key_R)])
def test_tool_switch_after_space_released_keeps_handles_alive(
    env: Env, first: str, key: Qt.Key
) -> None:
    _zoom_for_pan(env)
    env.tm.set_tool(first)
    p = env.at(420, 450)
    model, scroll = env.model(), env.scroll()
    env.key_down(K.Key_Space)
    env.press(p)
    env.move(p + DRAG / 2)
    env.key_up(K.Key_Space)
    env.key(key)
    env.move(p + DRAG)
    assert env.scroll() == (scroll[0] - DRAG.x(), scroll[1] - DRAG.y())
    env.release(p + DRAG)

    assert env.model() == model
    env.assert_idle()
    _assert_drag_mode_matches_tool(env)
    _assert_hover_does_not_scroll(env, p)
    # 本体ドラッグは Qt のハンドスクロール中フラグが残っていても効くので、ハンドルで見る。
    env.tm.set_tool("select")
    env.view._apply_zoom_factor(0.5)
    env.view.centerOn(QPointF(450, 450))
    env.select(env.rect)
    index, size = env.stack.index(), (env.rect.width, env.rect.height)
    br = env.of(env.item(env.rect)._handles._handles["br"])
    env.drag(br)
    assert env.stack.index() == index + 1
    assert env.rect.width > size[0] and env.rect.height > size[1]
    assert env.mismatches() == []


# -- 取りこぼした左 release の直後の press（move なし） -----------------------------


def _lost_drag_setup(e: Env, target: str) -> QPoint:
    """ドラッグして release を失う。押した先の現在位置を返す。"""
    if target == "body":
        p = e.at(440, 330)
    elif target == "label":
        line = e.add(LineObject, p1=[300, 500], p2=[500, 500], label="n = 20")
        e.select(line)
        p = e.view.mapFromScene(
            e.item(line).mapToScene(e.item(line).label_rect().center()),
        )
    elif target == "line_end":
        line = e.add(LineObject, p1=[300, 500], p2=[500, 500])
        e.select(line)
        p = e.of(e.item(line)._handles._handles["p2"])
    elif target == "resize":
        e.select(e.rect)
        p = e.of(e.item(e.rect)._handles._handles["br"])
    else:
        e.view.fit_to_artboard()
        QTest.qWait(1)
        p = e.view._grip_rect_viewport().center()
    delta = QPoint(-60, -40) if target == "grip" else DRAG
    e.press(p)
    e.move(p + delta)
    _lost_release(e, p + delta)
    return p + delta


@pytest.mark.parametrize("button", [L, R], ids=["left", "right"])
@pytest.mark.parametrize("target", ["body", "line_end", "resize", "label", "grip"])
def test_press_without_move_after_a_lost_release(
    env: Env, target: str, button: Qt.MouseButton
) -> None:
    env.view.context_menu_requested.disconnect()
    q = _lost_drag_setup(env, target)
    index, model = env.stack.index(), env.model()
    size = env.d.artboard.width_px

    env.press(q, button)
    env.release(q, button)

    assert env.mismatches() == []
    assert env.stack.index() == index
    assert env.model() == model
    assert env.d.artboard.width_px == size
    env.assert_idle()


def test_click_elsewhere_after_a_lost_grip_release(env: Env) -> None:
    """グリップの上以外を押しても、失ったドラッグの寸法が確定しない。"""
    _lost_drag_setup(env, "grip")
    index, size = env.stack.index(), env.d.artboard.width_px
    # QTest は押す位置が変わると先に move を送るので、press を直接送る。
    vp, p = env.view.viewport(), env.at(150, 200)
    for type_, buttons in (
        (QEvent.Type.MouseButtonPress, L),
        (QEvent.Type.MouseButtonRelease, Qt.MouseButton.NoButton),
    ):
        event = QMouseEvent(type_, QPointF(p), QPointF(vp.mapToGlobal(p)), L, buttons, NO)
        QApplication.sendEvent(vp, event)
    assert env.d.artboard.width_px == size
    assert env.stack.index() == index
    env.assert_idle()


@pytest.mark.parametrize("target", ["body", "resize"])
def test_editor_double_click_after_a_lost_release(env: Env, target: str) -> None:
    """編集を開く分岐は `mousePressEvent` を通らないので、そこでも自己修復する。"""
    text = env.add(TextObject, x=300, y=130, width=200, height=40, text="hello")
    _lost_drag_setup(env, target)
    index, model = env.stack.index(), env.model()
    p = env.at(330, 150)
    vp = env.view.viewport()
    QApplication.sendEvent(
        vp,
        QMouseEvent(
            QEvent.Type.MouseButtonDblClick, QPointF(p), QPointF(vp.mapToGlobal(p)), L, L, NO
        ),
    )
    env.release(p)

    assert env.scene.active_text_edit_item() is env.item(text)
    assert env.stack.index() == index
    assert env.model() == model
    assert env.mismatches() == []


# -- 編集中の箱の余白・塗り ----------------------------------------------------------


def _padded_text_edit(e: Env) -> tuple[Any, QPoint]:
    text = e.add(TextObject, x=300, y=130, width=300, height=150, text="hello")
    e.select(text)
    e.item(text).begin_text_edit()
    QApplication.processEvents()
    return text, e.at(550, 250)


def test_double_press_on_the_text_padding_keeps_typing(env: Env) -> None:
    text, p = _padded_text_edit(env)
    env.double_press(p)
    env.release(p)
    assert env.scene.focusItem() is env.item(text)._editor
    env.key(K.Key_X)
    assert env.item(text)._editor.toPlainText().count("x") == 1


@pytest.mark.parametrize("kind", ["text", "curve"])
def test_drag_on_the_edited_item_itself_moves_nothing(env: Env, kind: str) -> None:
    if kind == "text":
        obj, p = _padded_text_edit(env)
    else:
        obj = env.add(
            CurveObject,
            x=300,
            y=130,
            width=200,
            height=100,
            points=[[0, 0], [0.5, 1], [1, 0]],
            closed=True,
            fill="#cccccc",
        )
        env.select(obj)
        env.item(obj).begin_node_edit()
        QApplication.processEvents()
        p = env.at(400, 170)
    index, model = env.stack.index(), env.model()
    env.drag(p)
    assert env.stack.index() == index
    assert env.model() == model
    assert env.mismatches() == []
    env.assert_idle()


# -- 右クリックメニューと Qt のグラブ -----------------------------------------------


class _InstantMenu:
    """すぐ閉じるメニュー。実機ではポップアップが開くと viewport に Leave が来る。"""

    def __init__(self, view: Any) -> None:
        self.view = view

    def exec(self, *_args: Any) -> None:
        self.view.leaveEvent(QEvent(QEvent.Type.Leave))


def test_context_menu_leaves_no_grab(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    shown: list[bool] = []
    monkeypatch.setattr(
        env.w,
        "_build_canvas_context_menu",
        lambda **_: shown.append(True) or _InstantMenu(env.view),
    )
    env.press(env.at(440, 330), R)
    assert shown
    assert env.scene.mouseGrabberItem() is None


@pytest.mark.parametrize("tool", ["rect", "freehand", "connector"])
def test_grab_left_by_a_right_press_is_dropped_by_a_move(env: Env, tool: str) -> None:
    """作図ツールは move を消費するので、Qt は自分でグラブを外せない。"""
    env.view.context_menu_requested.disconnect()
    env.tm.set_tool(tool)
    p = env.at(440, 330)
    env.press(p, R)
    eater = _EatRelease()
    env.view.viewport().installEventFilter(eater)
    env.release(p, R)
    env.view.viewport().removeEventFilter(eater)
    assert env.scene.mouseGrabberItem() is not None
    env.move_without_buttons(p + QPoint(20, 0))
    assert env.scene.mouseGrabberItem() is None


# -- item のカーソルを残さない -------------------------------------------------------


def _hover_br_handle(e: Env, tool: str) -> QPoint:
    """矩形を選択して `tool` にし、右下ハンドルの上へポインタを置く。"""
    e.select(e.rect)
    p = e.of(e.item(e.rect)._handles._handles["br"])
    e.tm.set_tool(tool)
    e.move(p)
    QCursor.setPos(e.view.viewport().mapToGlobal(p))
    return p


def _cursor(e: Env) -> Qt.CursorShape:
    return e.view.viewport().cursor().shape()


def test_context_menu_on_a_handle_leaves_no_resize_cursor(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    shown: list[bool] = []
    monkeypatch.setattr(
        env.w,
        "_build_canvas_context_menu",
        lambda **_: shown.append(True) or _InstantMenu(env.view),
    )
    p = _hover_br_handle(env, "rect")
    env.press(p, R)
    eater = _EatRelease()  # 実機では release はポップアップが受ける
    env.view.viewport().installEventFilter(eater)
    env.release(p, R)
    env.view.viewport().removeEventFilter(eater)
    assert shown
    assert _cursor(env) == Qt.CursorShape.ArrowCursor
    # ズームで Qt が最後の move を再生しても付かない。
    env.view._apply_zoom_factor(1.25)
    QApplication.processEvents()
    assert _cursor(env) == Qt.CursorShape.ArrowCursor


def test_end_qt_press_keeps_the_pan_cursor(env: Env) -> None:
    env.tm.set_tool("rect")
    env.move(env.at(700, 600))
    env.key_down(K.Key_Space)
    assert env.view.is_panning
    before = _cursor(env)
    assert before == Qt.CursorShape.OpenHandCursor
    env.view.end_qt_press()
    assert _cursor(env) == before
    env.key_up(K.Key_Space)


def test_end_qt_press_keeps_the_handle_cursor_with_the_select_tool(env: Env) -> None:
    _hover_br_handle(env, "select")
    assert _cursor(env) == Qt.CursorShape.SizeFDiagCursor
    env.view.end_qt_press()
    assert _cursor(env) == Qt.CursorShape.SizeFDiagCursor


# -- 同じツールのキー ---------------------------------------------------------------


@pytest.mark.parametrize("tool, key", [("rect", K.Key_R), ("line", K.Key_L)])
def test_same_tool_key_keeps_the_draft(env: Env, tool: str, key: Qt.Key) -> None:
    env.tm.set_tool(tool)
    count, index = len(env.d.objects), env.stack.index()
    p = env.at(150, 200)
    env.press(p)
    env.move(p + DRAG / 2)
    env.key(key)
    env.move(p + DRAG)
    env.release(p + DRAG)
    assert len(env.d.objects) == count + 1
    assert env.stack.index() == index + 1
    env.assert_idle()


def test_same_tool_key_keeps_the_select_drag(env: Env) -> None:
    index = env.stack.index()
    p = env.at(440, 330)
    env.press(p)
    env.move(p + DRAG / 2)
    env.key(K.Key_V)
    env.move(p + DRAG)
    env.release(p + DRAG)
    assert env.stack.index() == index + 1
    assert (env.rect.x, env.rect.y) == pytest.approx((360, 340))
    assert env.mismatches() == []
    env.assert_idle()


def test_same_tool_key_keeps_the_grip_drag(env: Env) -> None:
    p, delta = _dbl_setup(env, "grip")
    size = env.d.artboard.width_px
    env.press(p)
    env.move(p + delta / 2)
    env.key(K.Key_V)
    env.move(p + delta)
    env.release(p + delta)
    assert env.d.artboard.width_px < size
    env.assert_idle()


def test_other_tool_key_still_discards_the_draft(env: Env) -> None:
    env.tm.set_tool("rect")
    count, index = len(env.d.objects), env.stack.index()
    p = env.at(150, 200)
    env.press(p)
    env.move(p + DRAG / 2)
    env.key(K.Key_L)
    env.move(p + DRAG)
    env.release(p + DRAG)
    assert env.tm.current_tool() == "line"
    assert len(env.d.objects) == count
    assert env.stack.index() == index


# -- ノード編集中の素早い 2 度押し ---------------------------------------------------


@pytest.mark.parametrize("quick", [True, False], ids=["quick", "slow"])
def test_two_presses_off_the_curve_add_one_node(env: Env, quick: bool) -> None:
    """2 度目が新しいハンドルを外す位置（線から画面 7px）でも、ノードは重ならない。"""
    obj = env.add(
        CurveObject, x=300, y=130, width=200, height=100, points=[[0, 0], [0.5, 1], [1, 0]]
    )
    env.select(obj)
    item = env.item(obj)
    item.begin_node_edit()
    env.view._apply_zoom_factor(3.0)
    env.view.centerOn(QPointF(400, 180))
    QApplication.processEvents()
    path = item._build_local_path()
    q = item.mapToScene(path.pointAtPercent(0.25))
    a = math.radians(path.angleAtPercent(0.25))
    off = 7 / 3.0
    p = env.at(q.x() + math.sin(a) * off, q.y() + math.cos(a) * off)
    if quick:
        env.double_press(p)
        env.release(p)
    else:
        for _ in range(2):
            env.press(p)
            env.release(p)
    item.commit_node_edit()
    assert len(obj.points) == 4


# -- 別ボタン ------------------------------------------------------------------------


@pytest.mark.parametrize("target", ["body", "resize_handle", "endpoint_handle", "connector_handle"])
def test_releasing_left_before_right_leaves_no_grab(env: Env, target: str) -> None:
    env.view.context_menu_requested.disconnect()
    p, _ = _drag_target(env, target)
    index = env.stack.index()
    env.press(p)
    env.move(p + DRAG / 2)
    env.press(p + DRAG / 2, R)
    env.move(p + DRAG)
    env.release(p + DRAG)
    assert env.scene.mouseGrabberItem() is None
    env.release(p + DRAG, R)
    assert env.stack.index() == index + 1
    assert env.mismatches() == []
    env.assert_idle()


def test_double_click_while_right_is_held_opens_no_editor(env: Env) -> None:
    env.view.context_menu_requested.disconnect()
    _obj, p = _editor_setup(env, "text")
    env.press(p, R)
    assert "MouseButtonDblClick" in env.double_press(p)
    assert env.scene.active_text_edit_item() is None
    env.release(p)
    env.release(p, R)
    env.assert_idle()


def test_ignored_button_record_is_dropped_by_the_next_press(env: Env) -> None:
    env.view._pan_ignored = M
    env.drag(env.at(440, 330))
    assert env.view._pan_ignored == Qt.MouseButton.NoButton
