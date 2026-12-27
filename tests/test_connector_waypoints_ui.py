"""コネクタの経由点の画面操作（中点・経由点ハンドル、一緒に動く経由点、破棄の経路）。

入力は `test_mouse_gesture_routing` の Env（QWindow 経由。実機と同じ順序のイベント列）。
"""

# ruff: noqa: F811  (pytest の fixture `env` を引数で受ける)
from __future__ import annotations

import math
import random

import pytest
from PySide6.QtCore import QEvent, QPoint, QPointF, QRectF, Qt
from PySide6.QtGui import QImage, QMouseEvent, QPainter
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QStyleOptionGraphicsItem

from app.commands.commands import RemoveObjectCommand, SetGeometryCommand, SetPropertyCommand
from app.graphics.polyline import simplify_polyline
from app.graphics.routing import model_connector_route
from app.model.objects import MAX_WAYPOINTS, ConnectorObject, LineObject
from app.scene.items.connector_item import ConnectorItem
from tests.test_mouse_gesture_routing import DRAG, NO, Env, K, L, M, R, _ctrl, env  # noqa: F401


def roles(e, prefix=""):
    return sorted(
        i.role
        for i in e.scene.items()
        if str(getattr(i, "role", "")).startswith(prefix) and i.isVisible()
    )


def handles(e, prefix):
    return [i for i in e.scene.items() if str(getattr(i, "role", "")).startswith(prefix)]


def h(e, role):
    return next(i for i in e.scene.items() if getattr(i, "role", None) == role)


def conn(e, wps=(), **kw):
    a = dict(source_point=[250.0, 480.0], target_point=[650.0, 560.0], routing="orthogonal")
    a.update(kw)
    c = e.add(ConnectorObject, waypoints=[list(p) for p in wps], **a)
    e.select(c)
    return c


def check(e, c):
    it = e.item(c)
    assert it.live_waypoints() is None
    assert [list(p) for p in it.route_legs()[0]] == [list(p) for p in c.waypoints]
    assert [list(p) for p in it._points] == [list(p) for p in model_connector_route(e.d, c)]
    assert e.scene.snap_guides == []
    e.assert_idle()


def ws(e, c):
    return e.item(c)._handles._waypoints


@pytest.mark.parametrize("routing", ["orthogonal", "straight"])
@pytest.mark.parametrize("bound", [False, True])
@pytest.mark.parametrize("k", [0, 1, 2])
def test_mid_creates(env, routing, bound, k):
    e = env
    kw = dict(routing=routing)
    if bound:
        kw |= dict(
            source_id=e.spare.id,
            target_id=e.other.id,
            source_anchor="nearest",
            target_anchor="nearest",
        )
    c = conn(e, **kw)
    vis = [m for m in ws(e, c).mids if m.isVisible()]
    if routing == "straight":
        assert len(vis) == 1
    if k >= len(vis):
        pytest.skip()
    mid = vis[k]
    p = e.of(mid)
    idx = e.stack.index()
    before = e.model()
    pts0 = list(e.item(c)._points)
    at0 = mid.scenePos()
    e.press(p)
    e.move(p + QPoint(1, 1))
    assert e.item(c).live_waypoints() is None
    e.move(p + QPoint(3, 3))
    if routing == "orthogonal":  # 掴んだ直後に形が跳ばない
        assert len(simplify_polyline(e.item(c)._points)) <= len(simplify_polyline(pts0)) + 2
    e.move(p + QPoint(30, 20))
    e.move(p + QPoint(60, 40))
    assert e.model() == before
    pts = list(e.item(c)._points)
    e.release(p + QPoint(60, 40))
    assert e.stack.index() == idx + 1 and len(c.waypoints) >= 1
    assert pts == e.item(c)._points
    if routing == "orthogonal":
        d = QPointF(e.view.mapToScene(p + QPoint(60, 40)) - e.view.mapToScene(p))
        y = at0.y() + d.y()
        x = at0.x() + d.x()
        q = e.item(c)._points

        def on(px, py, q=q):
            return any(
                min(a[0], b[0]) - 0.01 <= px <= max(a[0], b[0]) + 0.01
                and min(a[1], b[1]) - 0.01 <= py <= max(a[1], b[1]) + 0.01
                for a, b in zip(q, q[1:], strict=False)
            )

        assert on(at0.x(), y) or on(x, at0.y())
    assert e.scene.items() and mid.scene() is e.scene
    check(e, c)
    assert e.mismatches() == []
    e.stack.undo()
    assert e.model() == before
    e.stack.redo()
    check(e, c)
    p = e.of(ws(e, c).points[0])
    e.drag(p)
    assert e.stack.index() == idx + 2
    check(e, c)
    e.assert_next_drag_ok()


def test_existing_point_survives_and_moves_with_its_run(env):
    e = env
    c = conn(
        e,
        [[400.0, 400.0], [500.0, 400.0]],
        source_point=[300.0, 400.0],
        target_point=[650.0, 560.0],
    )
    run = next(m for m in ws(e, c).mids if m.isVisible() and abs(m.scenePos().y() - 400) < 1)
    e.drag(e.of(run), delta=QPoint(0, -40))
    assert [400.0, 360.0] in c.waypoints and [500.0, 360.0] in c.waypoints
    check(e, c)


@pytest.mark.parametrize(
    "role", ["midpoint:0", "midpoint:1", "midpoint:2", "waypoint:0", "waypoint:1"]
)
def test_click_does_nothing_and_drag_index(env, role):
    e = env
    w = [[350.0, 420.0], [550.0, 520.0]]
    c = conn(e, w, routing="straight")
    p = e.of(h(e, role))
    idx = e.stack.index()
    e.press(p)
    e.release(p)
    assert e.stack.index() == idx
    check(e, c)
    e.press(p)
    e.move(p + QPoint(1, 1))
    e.release(p + QPoint(1, 1))
    assert e.stack.index() == idx
    check(e, c)
    e.drag(p)
    assert e.stack.index() == idx + 1
    kind, k = role.split(":")
    k = int(k)
    assert len(c.waypoints) == (3 if kind == "midpoint" else 2)
    moved = c.waypoints[k]
    assert w[0] in c.waypoints if role != "waypoint:0" else w[0] not in c.waypoints
    want = e.view.mapToScene(p + DRAG)
    assert abs(moved[0] - want.x()) < 1.01 and abs(moved[1] - want.y()) < 1.01
    check(e, c)
    e.assert_next_drag_ok()


HOW = [
    "undo_self",
    "undo_lock",
    "undo_hide",
    "undo_object",
    "tool",
    "tool_key",
    "lost_move",
    "lost_press",
    "lost_dbl",
    "select_all",
    "deselect",
    "remove",
    "duplicate",
    "agent_wp",
    "agent_end",
]


@pytest.mark.parametrize("role", ["midpoint:0", "waypoint:0"])
@pytest.mark.parametrize("how", HOW)
def test_discard(env, role, how):
    e = env
    c = conn(e, [[420.0, 430.0]])
    if how == "undo_self":
        e.stack.push(
            SetGeometryCommand(
                e.d, c, {"waypoints": [[430.0, 440.0]]}, {"waypoints": [[420.0, 430.0]]}
            )
        )
    if how == "undo_lock":
        e.stack.push(SetPropertyCommand(e.d, c, "locked", True, False))
        e.stack.push(SetPropertyCommand(e.d, c, "locked", False, True))
        e.select(c)
    if how == "undo_hide":
        e.stack.push(SetPropertyCommand(e.d, c, "visible", False, True))
        e.stack.push(SetPropertyCommand(e.d, c, "visible", True, False))
        e.select(c)
    wps = [list(p) for p in c.waypoints]
    p = e.of(h(e, role))
    idx = e.stack.index()
    e.press(p)
    e.move(p + DRAG / 2)
    e.move(p + DRAG)
    assert e.item(c).live_waypoints() is not None
    released = False
    if how.startswith("undo"):
        _ctrl(e, K.Key_Z)
        idx -= 1
    elif how == "tool":
        e.tm.set_tool("rect")
    elif how == "tool_key":
        e.key(K.Key_R)
    elif how == "lost_move":
        e.move_without_buttons(p + DRAG)
        released = True
    elif how == "lost_press":
        pass  # release を捨てて、move なしで次の press を送る（下）
    elif how == "select_all":
        e.scene.select_exactly(e.d.objects)
    elif how == "deselect":
        e.scene.clearSelection()
    elif how == "remove":
        e.d.remove_object(c)
    elif how == "duplicate":
        _ctrl(e, K.Key_D)
        idx += 1
    elif how == "agent_wp":
        e.d.set_values(c, {"waypoints": [[300.0, 300.0]]})
        wps = [[300.0, 300.0]]
    elif how == "agent_end":
        e.d.set_values(c, {"source_point": [200.0, 480.0]})
    model = e.model()
    if how in ("lost_press", "lost_dbl"):
        vp = e.view.viewport()
        q = e.at(300, 700)
        t = QEvent.Type.MouseButtonPress if how == "lost_press" else QEvent.Type.MouseButtonDblClick
        for typ, bs in ((t, L), (QEvent.Type.MouseButtonRelease, Qt.MouseButton.NoButton)):
            QApplication.sendEvent(
                vp, QMouseEvent(typ, QPointF(q), QPointF(vp.mapToGlobal(q)), L, bs, NO)
            )
        released = True
    if not released:
        e.move(p + DRAG * 1.5)
        assert e.model() == model
    e.release(p + DRAG * 1.5)
    assert e.model() == model
    assert e.stack.index() == idx
    if c in e.d.objects:
        assert e.item(c).live_waypoints() is None
        if how != "undo_self":
            assert c.waypoints == wps
    assert e.mismatches() == []
    assert e.scene.snap_guides == []
    # 孤児ハンドル
    sel = e.scene.selected_objects()
    want = 1 if (len(sel) == 1 and sel[0].type == "connector") else 0
    w = e.item(sel[0])._handles._waypoints if want else None
    assert set(handles(e, "midpoint")) <= set(w.mids if w else []) and set(
        handles(e, "waypoint")
    ) == set(w.points if w else []), how
    e.assert_idle()
    e.assert_next_drag_ok()


@pytest.mark.parametrize("button", [R, M])
def test_second_button(env, button):
    e = env
    c = conn(e, [[420.0, 430.0]])
    p = e.of(h(e, "waypoint:0"))
    idx = e.stack.index()
    seen = []
    e.view.context_menu_requested.connect(lambda *a: seen.append(a))
    e.press(p)
    e.move(p + DRAG / 2)
    e.press(p + DRAG / 2, button)
    e.release(p + DRAG / 2, button)
    e.move(p + DRAG)
    e.release(p + DRAG)
    assert not seen and e.stack.index() == idx + 1
    check(e, c)
    e.assert_next_drag_ok()


def test_space(env):
    e = env
    c = conn(e, [[420.0, 430.0]])
    p = e.of(h(e, "waypoint:0"))
    idx = e.stack.index()
    before = e.model()
    e.key_down(K.Key_Space)
    e.drag(p)
    e.key_up(K.Key_Space)
    assert e.model() == before and e.stack.index() == idx
    check(e, c)


def _menu(e, monkeypatch, pos, pick=None):
    got = []
    orig = e.w._build_canvas_context_menu

    def spy(**kw):
        m = orig(**kw)

        def ex(*a):
            for act in m.actions():
                if act.text() == pick:
                    act.trigger()

        monkeypatch.setattr(m, "exec", ex)
        got.append([a.text() for a in m.actions() if a.text()])
        return m

    monkeypatch.setattr(e.w, "_build_canvas_context_menu", spy)
    e.w._show_canvas_context_menu(e.view.mapToScene(pos), e.view.mapToGlobal(pos))
    monkeypatch.setattr(e.w, "_build_canvas_context_menu", orig)
    return got[0]


def test_menu(env, monkeypatch):
    e = env
    c = conn(e, [[350.0, 420.0], [550.0, 520.0]], routing="straight")
    idx = e.stack.index()
    items = _menu(e, monkeypatch, e.of(h(e, "waypoint:1")), "この経由点を削除")
    assert items[:2] == ["この経由点を削除", "経由点をすべて削除"]
    assert c.waypoints == [[350.0, 420.0]] and e.stack.index() == idx + 1
    check(e, c)
    e.stack.undo()
    assert len(c.waypoints) == 2
    items = _menu(e, monkeypatch, e.of(h(e, "midpoint:0")), "経由点をすべて削除")
    assert items[0] == "経由点をすべて削除"
    assert c.waypoints == []
    check(e, c)
    items = _menu(e, monkeypatch, e.of(h(e, "midpoint:0")))
    assert items[0] == "コピー"


@pytest.mark.parametrize("selected", [True, False])
@pytest.mark.parametrize("role", ["midpoint:0", "waypoint:0"])
def test_double_click(env, selected, role):
    e = env
    c = conn(e, [[420.0, 430.0]])
    p = e.of(h(e, role))
    idx = e.stack.index()
    if not selected:
        e.scene.clearSelection()
    seen = []
    e.scene.label_edit_requested.connect(seen.append)
    e.double_press(p)
    if role == "midpoint:0":
        assert seen == [c]
        e.release(p)
    else:
        assert seen == []
        e.move(p + DRAG)
        e.release(p + DRAG)
        assert e.stack.index() == idx + 1
    check(e, c)


def test_label_in_the_middle(env):
    e = env
    c = conn(e, routing="straight", target_point=[650.0, 480.0], label="説明")
    it = e.item(c)
    m = h(e, "midpoint:0")
    assert m.isVisible() and not it.label_rect().contains(m.scenePos())
    assert e.tm._topmost_item_at(it.label_rect().center()).role == "label"
    e.scene.clearSelection()
    p = e.at(it.label_rect().center().x(), it.label_rect().center().y())
    idx = e.stack.index()
    e.drag(p)
    assert e.stack.index() == idx + 1 and c.waypoints == [] and c.label_offset != [0.0, 0.0]
    check(e, c)


def test_short(env):
    e = env
    conn(e, source_point=[300.0, 500.0], target_point=[325.0, 500.0], routing="straight")
    assert roles(e, "midpoint") == []
    e.view._apply_zoom_factor(2.0)
    assert roles(e, "midpoint") == ["midpoint:0"]


def test_multi(env):
    e = env
    a = conn(e, [[420.0, 430.0]])
    e.select(a, e.rect)
    assert roles(e, "waypoint") == roles(e, "midpoint") == []
    e.select(a)
    assert len(roles(e, "waypoint")) == 1


@pytest.mark.parametrize("alt", [False, True])
@pytest.mark.parametrize("zoom", [0.5, 1.0, 2.0])
def test_snap(env, zoom, alt):
    e = env
    e.scene.set_snap_enabled(True)
    e.view._apply_zoom_factor(zoom)
    e.view.centerOn(QPointF(450, 450))
    c = conn(e, [[350.0, 420.0], [550.0, 520.0]], routing="straight")
    p = e.of(h(e, "waypoint:1"))
    target = e.at(350.0, 600.0) + QPoint(5, 0)
    mods = Qt.KeyboardModifier.AltModifier if alt else NO
    e.press(p)
    vp = e.view.viewport()
    for q in (p + QPoint(10, 0), target):
        QApplication.sendEvent(
            vp,
            QMouseEvent(
                QEvent.Type.MouseMove,
                QPointF(q),
                QPointF(vp.mapToGlobal(q)),
                Qt.MouseButton.NoButton,
                L,
                mods,
            ),
        )
    x = e.item(c).live_waypoints()[1][0]
    assert (x == 350.0) is (not alt)
    assert bool(e.scene.snap_guides) is (not alt)
    QApplication.sendEvent(
        vp,
        QMouseEvent(
            QEvent.Type.MouseButtonRelease,
            QPointF(target),
            QPointF(vp.mapToGlobal(target)),
            L,
            Qt.MouseButton.NoButton,
            mods,
        ),
    )
    got = c.waypoints[1][0]
    QTest.mouseRelease(e.w.windowHandle(), L, NO, e.win(target))
    QApplication.processEvents()
    assert (got == 350.0) is (not alt)
    check(e, c)


def test_snap_nearest_is_pure(env):
    """nearest の端に対する吸着は、動かした経路によらずポインタの位置だけで決まる。"""
    e = env
    e.scene.set_snap_enabled(True)
    c = conn(
        e,
        [[420.0, 470.0]],
        source_id=e.rect.id,
        source_anchor="nearest",
        target_id=e.other.id,
        target_anchor="nearest",
    )
    hs = e.item(c)._handles
    res = {}
    path = [(x, y) for x in range(280, 760, 17) for y in range(260, 520, 23)]
    for order in (path, path[::-1]):
        hs.begin_drag("waypoint:0", h(e, "waypoint:0").scenePos())
        o = h(e, "waypoint:0").scenePos()
        hs.drag_to("waypoint:0", o + QPointF(50, 50))
        for q in order:
            hs.drag_to("waypoint:0", QPointF(*q))
            res.setdefault(q, []).append(e.item(c).live_waypoints()[0])
        hs.cancel_drag()
    assert all(a == b for a, b in res.values())


def test_follow_ends(env):
    e = env
    c = conn(
        e,
        [[550.0, 200.0]],
        source_id=e.rect.id,
        target_id=e.other.id,
        source_anchor="top",
        target_anchor="top",
    )
    pts = list(e.item(c)._points)
    e.select(e.rect, e.other)
    idx = e.stack.index()
    p = e.at(350, 350)
    e.press(p)
    e.move(p + DRAG / 2)
    e.move(p + DRAG)
    live = list(e.item(c)._points)
    e.release(p + DRAG)
    assert e.stack.index() == idx + 1
    d = (e.rect.x - 300, e.rect.y - 300)
    assert e.item(c)._points == pytest.approx([(x + d[0], y + d[1]) for x, y in pts])
    assert live == e.item(c)._points
    e.stack.undo()
    assert e.item(c)._points == pts
    # 片方だけ動かすと経由点は残る
    e.select(e.rect)
    e.drag(e.at(350, 350))
    assert c.waypoints == [[550.0, 200.0]]
    assert e.mismatches() == []


@pytest.mark.parametrize("bound", [0, 1, 2])
def test_body_drag(env, bound):
    e = env
    kw = {}
    if bound:
        kw |= dict(source_id=e.rect.id, source_anchor="bottom")
    if bound == 2:
        kw |= dict(target_id=e.other.id, target_anchor="bottom")
    c = conn(e, [[420.0, 520.0]], **kw)
    idx = e.stack.index()
    w = c.waypoints[0]
    pts = e.item(c)._points
    q = pts[-2]
    p = e.at(q[0], q[1]) + QPoint(0, 12 if pts[-1][1] > q[1] else -12)
    e.drag(p)
    assert e.stack.index() == idx + 1, e.item(c)._points
    assert abs(c.waypoints[0][0] - 480) < 1.1 and abs(c.waypoints[0][1] - 560) < 1.1
    check(e, c)
    e.stack.undo()
    check(e, c)
    assert c.waypoints == [w]


# -- 選択・グループ・乱数 --


def test_ctrl_click_on_mid_toggles(env):
    e = env
    conn(e, [[420.0, 430.0]])
    p = e.of(h(e, "midpoint:0"))
    QTest.mousePress(e.w.windowHandle(), L, Qt.KeyboardModifier.ControlModifier, e.win(p))
    QTest.mouseRelease(e.w.windowHandle(), L, Qt.KeyboardModifier.ControlModifier, e.win(p))
    QApplication.processEvents()
    assert e.selected() == set()
    e.assert_idle()


def test_group(env):
    e = env
    c = conn(
        e,
        [[550.0, 200.0]],
        source_id=e.rect.id,
        target_id=e.other.id,
        source_anchor="top",
        target_anchor="top",
    )
    e.select(e.rect, e.other, c)
    e.w._edit.group_selected()
    QTest.qWait(5)
    assert roles(e, "waypoint") == []
    p = e.at(350, 350)
    pts = list(e.item(c)._points)
    e.drag(p)
    assert c.waypoints != [[550.0, 200.0]]
    assert e.mismatches() == []
    d = (e.rect.x - 300, e.rect.y - 300)
    assert e.item(c)._points == pytest.approx([(x + d[0], y + d[1]) for x, y in pts])
    e.scene.select_exactly([c])
    QTest.qWait(5)
    assert roles(e, "waypoint") == ["waypoint:0"]
    e.drag(e.of(h(e, "waypoint:0")))
    assert e.rect.x == 300 + d[0]
    check(e, c)


def test_locked_follower_stays(env):
    e = env
    c = conn(e, [[550.0, 200.0]], source_id=e.rect.id, target_id=e.other.id)
    c.locked = True
    e.item(c).sync_from_model()
    e.select(e.rect, e.other)
    e.drag(e.at(350, 350))
    assert e.rect.x != 300
    assert c.waypoints == [[550.0, 200.0]]
    assert e.mismatches() == []


@pytest.mark.parametrize("seed", range(12))
def test_fuzz(env, seed):
    e = env
    rnd = random.Random(seed)
    e.scene.set_snap_enabled(bool(seed % 2))
    for k in range(3):
        kw = (
            {}
            if k == 0
            else dict(
                source_id=e.rect.id,
                target_id=(e.other if k == 1 else e.spare).id,
                source_anchor=rnd.choice(["nearest", "top"]),
                target_anchor=rnd.choice(["nearest", "left"]),
            )
        )
        conn(
            e, routing=rnd.choice(["straight", "orthogonal"]), label=rnd.choice(["", "説明"]), **kw
        )

    def rp():
        return QPoint(rnd.randint(-120, 120), rnd.randint(-120, 120))

    n = {}
    for step in range(120):
        cs = [o for o in e.d.objects if o.type == "connector"]
        op = rnd.choice(
            [
                "sel",
                "wp",
                "mid",
                "wp",
                "mid",
                "abort_undo",
                "abort_del",
                "abort_tool",
                "zoom",
                "undo",
                "redo",
                "box",
                "del",
                "all",
            ]
        )
        n[op] = n.get(op, 0) + 1
        if op == "sel" and cs:
            e.select(rnd.choice(cs))
        elif op == "all":
            e.scene.select_exactly(e.d.objects)
        elif op in ("wp", "mid", "abort_undo", "abort_del", "abort_tool"):
            if cs and not handles(e, "midpoint"):
                e.select(rnd.choice(cs))
            hs = [
                i
                for i in handles(e, "waypoint" if op == "wp" else "midpoint")
                + (handles(e, "waypoint") if op.startswith("abort") else [])
                if i.isVisible()
                and e.view.viewport().rect().adjusted(5, 5, -5, -5).contains(e.of(i))
            ]
            if not hs:
                continue
            p = e.of(rnd.choice(hs))
            a, b = rp(), rp()
            e.press(p)
            e.move(p + a)
            if op == "abort_undo":
                _ctrl(e, K.Key_Z)
            elif op == "abort_del":
                o = e.scene.selected_objects()
                o and len([x for x in cs]) > 1 and e.stack.push(RemoveObjectCommand(e.d, o[0]))
            elif op == "abort_tool":
                e.tm.set_tool("rect")
            m = e.model()
            e.move(p + b)
            assert e.model() == m
            e.release(p + b)
            if op.startswith("abort_t"):
                assert e.model() == m
                e.tm.set_tool("select")
        elif op == "zoom":
            e.view._apply_zoom_factor(rnd.choice([0.8, 1.25, 0.5, 2.0]))
        elif op == "undo" and e.stack.index() > 6:
            e.stack.undo()
        elif op == "redo":
            e.stack.redo()
        elif op == "box":
            o = rnd.choice([e.rect, e.other, e.spare])
            e.select(o)
            q = e.at(o.x + o.width * 0.3, o.y + o.height * 0.3)
            if e.view.viewport().rect().contains(q):
                e.drag(q, delta=rp())
        elif op == "del" and len(cs) > 2 and rnd.random() < 0.3:
            e.stack.push(RemoveObjectCommand(e.d, rnd.choice(cs)))
        QTest.qWait(1)
        assert e.mismatches() == [], (step, op)
        e.assert_idle()
        sel = e.scene.selected_objects()
        one = sel[0] if len(sel) == 1 and sel[0].type == "connector" else None
        ws = e.item(one)._handles._waypoints if one else None
        assert set(handles(e, "waypoint")) == set(ws.points if ws else [])
        assert set(handles(e, "midpoint")) <= set(ws.mids if ws else [])
        cnt = (len(ws.points), len(ws.mids)) if ws else (0, 0)
        assert cnt == ((len(one.waypoints), len(ws._runs())) if one else (0, 0)), (step, op, cnt)
        if one:
            for i, w in enumerate(one.waypoints):
                assert h(e, f"waypoint:{i}").scenePos().toTuple() == pytest.approx(tuple(w))
        e.scene.items(e.scene.itemsBoundingRect())
        assert e.scene.snap_guides == []


# -- 両端と一緒に運ぶ経由点 --


def _follower(e: Env, **kwargs):
    kw = dict(source_id=e.rect.id, target_id=e.other.id, source_anchor="top", target_anchor="top")
    kw.update(kwargs)
    c = e.add(ConnectorObject, waypoints=[[550.0, 200.0]], **kw)
    e.select(e.rect, e.other)
    return c


def _shifted(e: Env):
    return [[550.0 + e.rect.x - 300, 200.0 + e.rect.y - 300]]


def test_follower_moves_in_the_same_undo_and_preview_matches(env):
    e = env
    c = _follower(e)
    idx = e.stack.index()
    p = e.at(350, 350)
    e.press(p)
    e.move(p + DRAG / 2)
    e.move(p + DRAG)
    live = list(e.item(c)._points)
    assert c.waypoints == [[550.0, 200.0]]
    e.release(p + DRAG)
    assert e.stack.index() == idx + 1
    assert e.rect.x != 300 and c.waypoints == _shifted(e)
    assert e.item(c)._points == live
    check(e, c)
    e.stack.undo()
    assert c.waypoints == [[550.0, 200.0]] and e.rect.x == 300
    check(e, c)


def test_hidden_follower_is_carried(env):
    e = env
    c = _follower(e, visible=False)
    idx = e.stack.index()
    e.drag(e.at(350, 350))
    assert e.stack.index() == idx + 1 and e.rect.x != 300
    assert c.waypoints == _shifted(e)
    assert e.mismatches() == []


def test_follower_bound_through_a_line(env):
    e = env
    line = e.add(
        LineObject,
        p1=[300.0, 300.0],
        p2=[620.0, 300.0],
        p1_id=e.rect.id,
        p2_id=e.other.id,
        p1_anchor="tl",
        p2_anchor="tl",
    )
    c = e.add(
        ConnectorObject,
        source_id=line.id,
        source_anchor="center",
        target_id=line.id,
        target_anchor="end",
        waypoints=[[550.0, 200.0]],
    )
    e.select(e.rect, e.other)
    p = e.at(350, 350)
    e.press(p)
    e.move(p + DRAG / 2)
    e.move(p + DRAG)
    live = list(e.item(c)._points)
    e.release(p + DRAG)
    assert c.waypoints == _shifted(e)
    assert e.item(c)._points == live
    assert e.mismatches() == []


@pytest.mark.parametrize("how", ["undo", "agent_wp", "lock", "lost", "tool"])
def test_follower_drag_discard(env, how):
    e = env
    c = _follower(e)
    if how == "undo":
        new, old = {"waypoints": [[560.0, 210.0]]}, {"waypoints": [[550.0, 200.0]]}
        e.stack.push(SetGeometryCommand(e.d, c, new, old))
        e.select(e.rect, e.other)
    p = e.at(350, 350)
    idx = e.stack.index()
    e.press(p)
    e.move(p + DRAG / 2)
    e.move(p + DRAG)
    assert e.item(c).live_waypoints() is not None
    if how == "undo":
        _ctrl(e, K.Key_Z)
        idx -= 1
    elif how == "agent_wp":
        e.d.set_values(c, {"waypoints": [[500.0, 190.0]]})
    elif how == "lock":
        e.d.set_values(c, {"locked": True})
    elif how == "tool":
        e.tm.set_tool("rect")
    model = e.model()
    if how == "lost":
        e.move_without_buttons(p + DRAG)
    e.release(p + DRAG)
    assert e.model() == model and e.stack.index() == idx
    assert e.item(c).live_waypoints() is None
    assert e.mismatches() == []
    e.assert_idle()


def test_small_jitter_on_a_follower_selection_does_nothing(env):
    e = env
    c = _follower(e)
    idx = e.stack.index()
    p = e.at(350, 350)
    e.press(p)
    e.move(p + QPoint(1, 1))
    e.release(p + QPoint(1, 1))
    assert e.stack.index() == idx
    assert e.item(c).live_waypoints() is None
    assert e.item(c)._points == model_connector_route(e.d, c)


def test_follower_solve_count_per_move(env, monkeypatch):
    """運ぶコネクタを足しても、1 move あたりの解き直しは接続先の通知の分だけ。"""
    e = env
    c = _follower(e)
    calls = []
    original = ConnectorItem._recompute_points

    def counted(self):
        calls.append(self.obj.id)
        original(self)

    p = e.at(350, 350)
    e.press(p)
    e.move(p + DRAG / 2)
    monkeypatch.setattr(ConnectorItem, "_recompute_points", counted)
    e.move(p + DRAG)
    assert calls.count(c.id) == 2  # 両端の図形の通知 1 回ずつ
    e.release(p + DRAG)


# -- 上限・重なる点・矩形 --


def test_point_limit(env):
    e = env
    full = [[300.0 + 9 * i, 440.0 + 40 * (i % 2)] for i in range(MAX_WAYPOINTS)]
    c = conn(e, full, routing="straight")
    assert roles(e, "midpoint") == []
    e.drag(e.of(h(e, "waypoint:3")))
    assert len(c.waypoints) == MAX_WAYPOINTS and c.waypoints != full
    check(e, c)


def test_points_over_the_limit_can_still_be_moved(env):
    e = env
    many = [[300.0 + 9 * i, 440.0 + 40 * (i % 2)] for i in range(MAX_WAYPOINTS + 3)]
    c = conn(e, many, routing="straight")
    idx = e.stack.index()
    e.drag(e.of(h(e, "waypoint:3")))
    assert e.stack.index() == idx + 1 and len(c.waypoints) == len(many)
    check(e, c)


def test_coincident_points_keep_their_handles(env):
    """重なる経由点と終点に重なる経由点は、直線をずらしても消えない。"""
    e = env
    old = [[400.0, 400.0], [400.0, 400.0], [500.0, 400.0], [650.0, 560.0]]
    c = conn(e, old, source_point=[300.0, 400.0], target_point=[650.0, 560.0])
    assert roles(e, "waypoint") == [f"waypoint:{i}" for i in range(4)]
    run = next(m for m in ws(e, c).mids if m.isVisible() and abs(m.scenePos().y() - 400) < 1)
    e.drag(e.of(run), delta=QPoint(0, -40))
    assert c.waypoints.count([400.0, 360.0]) == 2 and [500.0, 360.0] in c.waypoints
    assert [650.0, 560.0] in c.waypoints
    check(e, c)


@pytest.mark.parametrize("width", [2.0, 12.0])
@pytest.mark.parametrize("angle", [30, 45, 59, 60, 61, 75, 120])
@pytest.mark.parametrize("zoom", [1.0, 4.0])
def test_sharp_corner_stays_inside_bounding_rect(env, angle, width, zoom):
    e = env
    e.view._apply_zoom_factor(zoom)
    half = math.radians(angle / 2)
    x, y = 600.0, 450.0
    c = conn(
        e,
        [[x, y]],
        routing="straight",
        stroke_width=width,
        arrow_end="none",
        source_point=[x - 150 * math.cos(half), y - 150 * math.sin(half)],
        target_point=[x - 150 * math.cos(half), y + 150 * math.sin(half)],
    )
    item = e.item(c)
    bounds = item.boundingRect()
    assert bounds.contains(item.shape().boundingRect())
    # 実際に塗られる画素が ink_rect（選択範囲の画像コピー）に収まる。
    area = bounds.adjusted(-30, -30, 30, 30)
    image = QImage(int(area.width()), int(area.height()), QImage.Format.Format_ARGB32)
    image.fill(0)
    painter = QPainter(image)
    painter.translate(-area.topLeft())
    item.paint(painter, QStyleOptionGraphicsItem(), None)
    painter.end()
    ink = item.ink_rect().adjusted(-1, -1, 1, 1).translated(-area.topLeft())
    xs, ys = [], []
    for py in range(image.height()):
        for px in range(image.width()):
            if image.pixelColor(px, py).alpha():
                xs.append(px)
                ys.append(py)
    assert ink.contains(QRectF(QPointF(min(xs), min(ys)), QPointF(max(xs), max(ys))))


def test_plain_connector_margin_is_unchanged(env):
    e = env
    c = conn(e, routing="straight", stroke_width=12.0, arrow_end="none")
    assert e.item(c)._style_margin() == 6.0 * math.sqrt(2.0) + 1.0


def test_snap_off_does_not_align(env):
    e = env
    c = conn(e, [[350.0, 420.0], [550.0, 520.0]], routing="straight")
    p = e.of(h(e, "waypoint:1"))
    target = e.at(350.0, 600.0) + QPoint(5, 0)
    e.press(p)
    e.move(p + QPoint(10, 0))
    e.move(target)
    assert e.item(c).live_waypoints()[1][0] != 350.0
    assert e.scene.snap_guides == []
    e.release(target)
    assert c.waypoints[1][0] != 350.0


def test_run_drag_leaves_the_far_segments_alone(env):
    """直線を 1 本ずらしても、隣り合わない直線の座標は変わらない。"""
    e = env
    old = [[350.0, 420.0], [450.0, 520.0], [550.0, 440.0]]
    c = conn(e, old)
    before = simplify_polyline(e.item(c)._points)
    run = next(m for m in ws(e, c).mids if m.isVisible() and abs(m.scenePos().x() - 350) < 1)
    e.drag(e.of(run), delta=QPoint(-30, 0))
    after = simplify_polyline(e.item(c)._points)
    assert [450.0, 520.0] in c.waypoints and [550.0, 440.0] in c.waypoints
    tail = [p for p in before if p[0] > 450.0]
    assert tail == [p for p in after if p[0] > 450.0]
    check(e, c)


def test_self_loop_follows_its_single_shape(env):
    e = env
    c = e.add(
        ConnectorObject,
        source_id=e.other.id,
        target_id=e.other.id,
        source_anchor="top",
        target_anchor="right",
        waypoints=[[760.0, 260.0]],
    )
    e.select(e.other)
    idx = e.stack.index()
    p = e.at(670, 350)
    e.press(p)
    e.move(p + DRAG / 2)
    e.move(p + DRAG)
    live = list(e.item(c)._points)
    e.release(p + DRAG)
    assert e.stack.index() == idx + 1 and e.other.x != 620
    assert c.waypoints == [[760.0 + e.other.x - 620, 260.0 + e.other.y - 300]]
    assert e.item(c)._points == live


@pytest.mark.parametrize("seed", range(6))
def test_fuzz_multi_shape_drag(env, seed):
    """図形を複数選んで動かす・取り消す・破棄するを混ぜる（経由点を運ぶ規則）。"""
    e = env
    rnd = random.Random(seed)
    e.scene.set_snap_enabled(bool(seed % 2))
    shapes = [e.rect, e.other, e.spare]
    for _ in range(3):
        a, b = rnd.choice(shapes), rnd.choice(shapes)
        e.add(
            ConnectorObject,
            source_id=a.id,
            target_id=b.id,
            routing=rnd.choice(["straight", "orthogonal"]),
            waypoints=[[rnd.uniform(250, 700), rnd.uniform(200, 700)]],
        )
    carried = 0
    for step in range(60):
        e.select(*rnd.sample(shapes, rnd.randint(2, 3)))
        chosen = e.scene.selected_objects()[0]
        p = e.at(chosen.x + chosen.width * 0.3, chosen.y + chosen.height * 0.3)
        if not e.view.viewport().rect().contains(p):
            e.stack.undo()
            continue
        delta = QPoint(rnd.randint(-60, 60), rnd.randint(-60, 60))
        op = rnd.choice(["drag", "drag", "undo", "tool", "lost"])
        points = [list(o.waypoints) for o in e.d.objects if o.type == "connector"]
        e.press(p)
        e.move(p + delta)
        if op == "undo":
            _ctrl(e, K.Key_Z)
        elif op == "tool":
            e.tm.set_tool("rect")
            e.tm.set_tool("select")
        elif op == "lost":
            e.move_without_buttons(p + delta)
        e.release(p + delta)
        now = [list(o.waypoints) for o in e.d.objects if o.type == "connector"]
        carried += op == "drag" and now != points
        if op in ("tool", "lost"):
            assert now == points
        assert e.mismatches() == [], (step, op)
        e.assert_idle()
    assert carried


def test_lost_release_after_midpoints_shrink_during_end_drag(env):
    """端点ドラッグで中点の数が減っても、登録は残り、取りこぼしが後始末される。"""
    e = env
    c = conn(e, source_point=[250.0, 480.0], target_point=[650.0, 560.0])
    before = len(ws(e, c).mids)
    end = e.item(c)._handles._endpoint_handles["target"]
    p = e.of(end)
    q = e.at(650.0, 480.0)  # 始点と同じ高さ = 直線 1 本
    idx = e.stack.index()
    e.press(p)
    e.move((p + q) / 2)
    e.move(q)
    assert before == 3 and len(ws(e, c).mids) == 1
    assert e.scene.active_handle_owner is e.item(c)._handles
    e.move_without_buttons(q)
    e.release(q)
    assert e.stack.index() == idx and len(ws(e, c).mids) == before
    check(e, c)
