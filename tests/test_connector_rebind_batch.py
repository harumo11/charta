"""接続の張り直しの一括化（第 3 弾 Y-1）と、変化なしで終わるドラッグ後の引き直し（Y-2）。

経路の点列そのものは固定せず、「画面の経路 == モデルだけから解いた経路」と
「引き直しの回数の上限」で確かめる。
"""

from __future__ import annotations

import random

import pytest
from PySide6.QtCore import QEvent, QPoint, QPointF, Qt
from PySide6.QtGui import QMouseEvent, QUndoStack
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from app.commands.commands import AddObjectCommand
from app.graphics.routing import line_endpoints_from_model, model_connector_route
from app.model.document import Document
from app.model.objects import binding_slots, new_object
from app.scene.canvas_scene import CanvasScene
from app.scene.items.connector_item import ConnectorItem
from app.ui.controllers.edit_controller import EditController
from app.ui.main_window import MainWindow

LEFT = Qt.MouseButton.LeftButton
NOB = Qt.MouseButton.NoButton
ANCHORS = ["nearest", "nearest", "top", "bottom", "left", "right", "center"]
LINE_ANCHORS = ["start", "center", "end", "nearest"]


def _random_document(seed: int) -> tuple[Document, random.Random]:
    """図形・接着した line（依存先が文書順で後ろになる連鎖を含む）・コネクタを混ぜた文書。

    循環する接着は作らない（UI が作らせず、結果が解く順に依存する）。
    """
    rng = random.Random(seed)
    doc = Document()
    shapes, lines, objs = [], [], []

    def point() -> list[float]:
        return [rng.uniform(0, 1800), rng.uniform(0, 1000)]

    for _ in range(rng.randint(5, 30)):
        obj = new_object(
            rng.choice(["rect", "rect", "ellipse", "text"]),
            doc.new_id(),
            x=rng.uniform(0, 1700),
            y=rng.uniform(0, 950),
            width=rng.uniform(30, 180),
            height=rng.uniform(25, 120),
        )
        if rng.random() < 0.15:
            obj.rotation = rng.uniform(-60, 60)
        shapes.append(obj)
    for _ in range(rng.randint(0, 8)):
        obj = new_object(rng.choice(["line", "arrow"]), doc.new_id(), p1=point(), p2=point())
        for slot in ("p1", "p2"):
            u = rng.random()
            if lines and u < 0.4:
                setattr(obj, f"{slot}_id", rng.choice(lines[-3:]).id)
                setattr(obj, f"{slot}_anchor", rng.choice(LINE_ANCHORS))
            elif u < 0.75:
                setattr(obj, f"{slot}_id", rng.choice(shapes).id)
                setattr(obj, f"{slot}_anchor", rng.choice(ANCHORS))
        lines.append(obj)
    objs = shapes + lines
    for _ in range(rng.randint(1, 15)):
        kwargs: dict = {"routing": rng.choice(["orthogonal", "orthogonal", "straight"])}
        for end in ("source", "target"):
            u = rng.random()
            if lines and u < 0.25:
                kwargs[f"{end}_id"] = rng.choice(lines).id
                kwargs[f"{end}_anchor"] = rng.choice(LINE_ANCHORS)
            elif u < 0.9:
                kwargs[f"{end}_id"] = rng.choice(shapes).id
                kwargs[f"{end}_anchor"] = rng.choice(ANCHORS)
            else:
                kwargs[f"{end}_point"] = point()
        objs.append(new_object("connector", doc.new_id(), **kwargs))
    rng.shuffle(objs)
    for obj in objs:
        u = rng.random()
        if u < 0.07:
            obj.visible = False
        elif u < 0.14:
            obj.locked = True
        if rng.random() < 0.1:
            obj.group_id = 1000 + rng.randint(0, 2)
    doc.objects.extend(objs)
    return doc, rng


def _assert_screen_matches_model(scene: CanvasScene, doc: Document) -> None:
    for obj in doc.objects:
        item = scene.item_for(obj)
        if obj.type == "connector":
            assert item._points == model_connector_route(doc, obj), obj
        elif obj.type in ("line", "arrow"):
            p1, p2 = line_endpoints_from_model(doc, obj)
            assert (tuple(item._p1), tuple(item._p2)) == (tuple(p1), tuple(p2)), obj


@pytest.mark.parametrize("seed", range(25))
def test_screen_matches_model_after_build_add_delete_undo_redo(qapp, seed):
    doc, rng = _random_document(seed)
    scene = CanvasScene(doc)
    stack = QUndoStack()
    scene.set_undo_stack(stack)
    edit = EditController(scene, stack)

    def check() -> None:
        qapp.processEvents()
        _assert_screen_matches_model(scene, doc)

    check()
    stack.push(
        AddObjectCommand(doc, new_object("rect", doc.new_id(), x=700, y=400, width=300, height=200))
    )
    check()
    bound = {getattr(o, key) for o in doc.objects for key, _, _ in binding_slots(o.type)}
    for _ in range(4):
        targets = [o for o in doc.objects if o.id in bound] or list(doc.objects)
        edit.delete_objects([rng.choice(targets)])
        check()
    while stack.canUndo():
        stack.undo()
        check()
    while stack.canRedo():
        stack.redo()
        check()
    scene.set_document(doc)
    check()
    scene.rebuild()
    check()
    scene.close()


@pytest.fixture
def recompute_calls(monkeypatch) -> list[int]:
    calls: list[int] = []
    original = ConnectorItem._recompute_points

    def counted(self) -> None:
        calls.append(self.obj.id)
        original(self)

    monkeypatch.setattr(ConnectorItem, "_recompute_points", counted)
    return calls


def _grid_document(shape_count: int, connector_count: int) -> Document:
    doc = Document()
    shapes = [
        new_object(
            "rect",
            doc.new_id(),
            x=(i % 10) * 180.0,
            y=(i // 10) * 120.0,
            width=100,
            height=60,
        )
        for i in range(shape_count)
    ]
    doc.objects.extend(shapes)
    for i in range(connector_count):
        doc.objects.append(
            new_object(
                "connector",
                doc.new_id(),
                source_id=shapes[i].id,
                target_id=shapes[i + 1].id,
                source_anchor="nearest",
                target_anchor="nearest",
            )
        )
    return doc


@pytest.mark.parametrize("shape_count", [20, 60])
def test_building_recomputes_each_connector_a_constant_number_of_times(
    qapp, recompute_calls, shape_count
):
    doc = _grid_document(shape_count, 15)
    scene = CanvasScene(doc)
    # 生成時・同期時（2 回）・最後の張り直しの 4 回まで。
    assert len(recompute_calls) <= 4 * 15
    recompute_calls.clear()
    scene.set_document(doc)
    assert len(recompute_calls) <= 4 * 15
    recompute_calls.clear()
    scene.rebuild()
    assert len(recompute_calls) <= 4 * 15
    scene.close()


def test_adding_an_unrelated_shape_does_not_rebind_connectors_synchronously(qapp, recompute_calls):
    doc = _grid_document(20, 10)
    scene = CanvasScene(doc)
    recompute_calls.clear()
    rect = new_object("rect", doc.new_id(), x=50, y=900, width=40, height=40)
    doc.add_object(rect)
    assert recompute_calls == []
    qapp.processEvents()
    assert len(recompute_calls) == 10  # 障害物が増えたので orthogonal は 1 回ずつ引き直す
    _assert_screen_matches_model(scene, doc)
    scene.close()


def test_items_added_before_their_target_follow_it(qapp):
    """接続先より先に足された item は id を覚えていても購読していない。"""
    doc = Document()
    rect = new_object("rect", doc.new_id(), x=400, y=200, width=100, height=60)
    conn = new_object(
        "connector", doc.new_id(), source_point=[50, 50], target_id=rect.id, routing="straight"
    )
    line = new_object("line", doc.new_id(), p1=[50, 300], p2=[60, 60], p2_id=rect.id)
    scene = CanvasScene(doc)
    for obj in (conn, line, rect):
        doc.add_object(obj)
    scene.item_for(rect).setPos(600, 500)  # ライブ移動（モデルは変えない）
    assert scene.item_for(conn)._points[-1][0] >= 600
    assert scene.item_for(line)._p2[0] >= 600
    scene.close()


# ----------------------------------------------------------------------
# Y-2: モデルを変えずに終わるドラッグ
# ----------------------------------------------------------------------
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
    w.view.centerOn(QPointF(400.0, 300.0))
    w.view.setFocus()
    QTest.qWait(1)
    yield w
    w.close()


def _send(w, typ, pos: QPoint, button, buttons) -> None:
    vp = w.view.viewport()
    event = QMouseEvent(
        typ,
        QPointF(pos),
        QPointF(vp.mapToGlobal(pos)),
        button,
        buttons,
        Qt.KeyboardModifier.NoModifier,
    )
    QApplication.sendEvent(vp, event)


@pytest.mark.parametrize("ending", ["back", "lost"])
@pytest.mark.parametrize("order", ["obstacle_first", "target_first"])
@pytest.mark.parametrize("dy", [170, -150])
def test_route_is_refreshed_after_a_drag_that_changes_nothing(win, ending, order, dy):
    """接続先と障害物を一緒にドラッグして元へ戻す／release を取りこぼしても、古い経路を残さない。"""
    doc = win.scene.document

    def rect(x: float, y: float, width: float = 100, height: float = 60):
        obj = new_object("rect", doc.new_id(), x=x, y=y, width=width, height=height)
        win.undo_stack.push(AddObjectCommand(doc, obj))
        return obj

    a = rect(60, 200)
    if order == "obstacle_first":
        b, c = rect(240, 180, 100, 100), rect(430, 200)
    else:
        c, b = rect(430, 200), rect(240, 180, 100, 100)
    conn = new_object(
        "connector",
        doc.new_id(),
        source_id=a.id,
        target_id=c.id,
        source_anchor="nearest",
        target_anchor="nearest",
    )
    win.undo_stack.push(AddObjectCommand(doc, conn))
    QTest.qWait(2)
    for obj in (b, c):
        win.scene.item_for(obj).setSelected(True)
    index = win.undo_stack.index()

    start = win.view.mapFromScene(QPointF(b.x + b.width / 2, b.y + b.height / 2))
    _send(win, QEvent.Type.MouseButtonPress, start, LEFT, LEFT)
    for i in range(1, 6):
        _send(win, QEvent.Type.MouseMove, start + QPoint(10 * i, dy * i // 5), NOB, LEFT)
    if ending == "back":
        for i in range(4, -1, -1):
            _send(win, QEvent.Type.MouseMove, start + QPoint(10 * i, dy * i // 5), NOB, LEFT)
        _send(win, QEvent.Type.MouseButtonRelease, start, LEFT, NOB)
    else:
        _send(win, QEvent.Type.MouseMove, start + QPoint(60, dy), NOB, NOB)
    QTest.qWait(5)

    assert win.undo_stack.index() == index
    _assert_screen_matches_model(win.scene, doc)


def test_click_without_drag_does_not_reroute(win, monkeypatch):
    doc = win.scene.document
    a = new_object("rect", doc.new_id(), x=60, y=200, width=100, height=60)
    c = new_object("rect", doc.new_id(), x=430, y=200, width=100, height=60)
    conn = new_object("connector", doc.new_id(), source_id=a.id, target_id=c.id)
    for obj in (a, c, conn):
        win.undo_stack.push(AddObjectCommand(doc, obj))
    QTest.qWait(2)
    reroutes: list[int] = []
    monkeypatch.setattr(ConnectorItem, "refresh_route", lambda self: reroutes.append(self.obj.id))
    pos = win.view.mapFromScene(QPointF(110, 230))
    _send(win, QEvent.Type.MouseButtonPress, pos, LEFT, LEFT)
    _send(win, QEvent.Type.MouseButtonRelease, pos, LEFT, NOB)
    QTest.qWait(5)
    assert reroutes == []


def test_caption_background_change_reroutes_the_screen(qapp):
    """接続先に接した text は、背景が無ければキャプション（線がまっすぐ横切る）、あれば
    障害物（線がよける）。背景色の変更・undo・redo のたびに、画面の経路がモデルの経路に
    追従すること（引き直しのきっかけに `background` が無いと、画面だけ古い経路が残る）。"""
    from app.commands.commands import SetPropertyCommand

    doc = Document()
    doc.add_object(new_object("rect", doc.new_id(), x=100, y=100, width=120, height=60))
    doc.add_object(new_object("rect", doc.new_id(), x=100, y=320, width=120, height=60))
    caption = new_object("text", doc.new_id(), x=110, y=166, width=100, height=24, text="n = 20")
    doc.add_object(caption)
    conn = new_object(
        "connector",
        doc.new_id(),
        source_id=1,
        target_id=2,
        source_anchor="nearest",
        target_anchor="nearest",
    )
    doc.add_object(conn)
    scene = CanvasScene(doc)
    stack = QUndoStack()
    qapp.processEvents()
    _assert_screen_matches_model(scene, doc)
    straight = model_connector_route(doc, conn)
    assert len(straight) == 2

    stack.push(SetPropertyCommand(doc, caption, "background", "#FFFFFF", None))
    qapp.processEvents()
    assert model_connector_route(doc, conn) != straight  # 障害物になり、よける
    _assert_screen_matches_model(scene, doc)
    stack.undo()
    qapp.processEvents()
    assert model_connector_route(doc, conn) == straight
    _assert_screen_matches_model(scene, doc)
    stack.redo()
    qapp.processEvents()
    _assert_screen_matches_model(scene, doc)
