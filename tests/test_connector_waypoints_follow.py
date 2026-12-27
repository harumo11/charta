"""経由点つきコネクタの平行移動・追従・焼き込み。"""

from __future__ import annotations

import copy
import random
from typing import Any

import pytest
import shiboken6

from app.commands.commands import AddObjectCommand, GroupCommand
from app.export.svg_exporter import document_to_svg
from app.graphics.routing import model_connector_route
from app.model.document import Document
from app.model.geometry import carried_waypoints, translate_geom
from app.model.objects import ConnectorObject, FreehandObject, LineObject, RectObject
from app.ui.main_window import MainWindow

WAYPOINTS = [[300.0, 40.0]]


def _rect(doc: Document, x: float, y: float, **kw: Any) -> RectObject:
    rect = RectObject(id=doc.new_id(), x=x, y=y, width=100.0, height=60.0, **kw)
    doc.add_object(rect)
    return rect


def _conn(doc: Document, source: Any, target: Any, **kw: Any) -> ConnectorObject:
    kw.setdefault("waypoints", [list(p) for p in WAYPOINTS])
    kw.setdefault("source_anchor", "nearest")
    kw.setdefault("target_anchor", "nearest")
    conn = ConnectorObject(
        id=doc.new_id(),
        source_id=None if source is None else source.id,
        target_id=None if target is None else target.id,
        **kw,
    )
    doc.add_object(conn)
    return conn


def _shifted(points: list[list[float]], dx: float, dy: float) -> list[list[float]]:
    return [[x + dx, y + dy] for x, y in points]


def _same_route(a: list[Any], b: list[Any]) -> bool:
    return len(a) == len(b) and all(
        abs(p[0] - q[0]) < 1e-6 and abs(p[1] - q[1]) < 1e-6 for p, q in zip(a, b, strict=True)
    )


# --------------------------------------------------------------------------
# carried_waypoints / translate_geom
# --------------------------------------------------------------------------


@pytest.fixture
def pair() -> tuple[Document, RectObject, RectObject, ConnectorObject]:
    doc = Document()
    a, b = _rect(doc, 0, 100), _rect(doc, 500, 100)
    return doc, a, b, _conn(doc, a, b)


def test_carried_when_both_ends_move_equally(pair: Any) -> None:
    doc, a, b, conn = pair
    carried, left = carried_waypoints(doc, {a.id: (10, 20), b.id: (10, 20 + 1e-9)})
    assert left == []
    [(obj, old, new)] = carried
    assert obj is conn
    assert old == {"waypoints": WAYPOINTS}
    assert new == {"waypoints": _shifted(WAYPOINTS, 10, 20)}
    assert conn.waypoints == WAYPOINTS  # document は変えない
    assert new["waypoints"][0] is not conn.waypoints[0]


@pytest.mark.parametrize("second", [(10, 25), None, (0, 0)])
def test_left_behind_when_ends_move_differently(pair: Any, second: Any) -> None:
    doc, a, b, conn = pair
    deltas = {a.id: (10, 20)}
    if second is not None:
        deltas[b.id] = second
    assert carried_waypoints(doc, deltas) == ([], [conn.id])


def test_nothing_for_zero_delta_self_target_or_empty_waypoints(pair: Any) -> None:
    doc, a, b, conn = pair
    assert carried_waypoints(doc, {a.id: (0, 0), b.id: (0, 0)}) == ([], [])
    both = {a.id: (5, 5), b.id: (5, 5)}
    assert carried_waypoints(doc, {**both, conn.id: (5, 5)}) == ([], [])
    conn.waypoints = []
    assert carried_waypoints(doc, both) == ([], [])
    assert carried_waypoints(doc, {a.id: (5, 5)}) == ([], [])


def test_hidden_is_carried_and_locked_is_left(pair: Any) -> None:
    doc, a, b, conn = pair
    both = {a.id: (5, 5), b.id: (5, 5)}
    conn.visible = False
    assert [c[0] for c in carried_waypoints(doc, both)[0]] == [conn]
    conn.locked = True
    assert carried_waypoints(doc, both) == ([], [conn.id])


def test_fixed_end_does_not_move(pair: Any) -> None:
    doc, a, _b, conn = pair
    conn.target_id = None
    assert carried_waypoints(doc, {a.id: (5, 5)}) == ([], [conn.id])


def test_line_target_is_rigid_only_when_every_end_moves_equally() -> None:
    doc = Document()
    a, b, c = _rect(doc, 0, 0), _rect(doc, 400, 0), _rect(doc, 400, 300)
    line = LineObject(id=doc.new_id(), p1=[0.0, 200.0], p2=[100.0, 200.0])
    doc.add_object(line)
    _conn(doc, line, c, source_anchor="center")
    d = (7.0, 3.0)

    def result(deltas: dict[int, Any]) -> tuple[bool, bool]:
        carried, left = carried_waypoints(doc, deltas)
        return bool(carried), bool(left)

    assert result({line.id: d, c.id: d}) == (True, False)  # 接着なし
    assert result({c.id: d}) == (False, True)
    line.p1_id = a.id  # 片端だけ接着: 線自身と接着先の両方が要る
    assert result({line.id: d, c.id: d}) == (False, True)
    assert result({line.id: d, a.id: d, c.id: d}) == (True, False)
    assert result({a.id: d, c.id: d}) == (False, True)
    line.p2_id = b.id  # 両端接着: 接着先だけで決まる
    assert result({a.id: d, b.id: d, c.id: d}) == (True, False)
    assert result({line.id: d, c.id: d}) == (False, True)
    line.p1_id = line.id  # 自己参照は自由端
    assert result({line.id: d, b.id: d, c.id: d}) == (True, False)


def test_translate_geom_adds_waypoints_only_when_present(pair: Any) -> None:
    _doc, _a, _b, conn = pair
    old, new = translate_geom(conn, 3, 4)
    assert old["waypoints"] == WAYPOINTS
    assert new["waypoints"] == _shifted(WAYPOINTS, 3, 4)
    conn.waypoints = []
    assert set(translate_geom(conn, 3, 4)[1]) == {"source_point", "target_point"}


# --------------------------------------------------------------------------
# GUI の操作（整列・分布・複製・貼付・削除・パネル）
# --------------------------------------------------------------------------


@pytest.fixture
def window(qapp: Any) -> Any:
    w = MainWindow()
    w.show()
    yield w
    if shiboken6.isValid(w):
        w.close()


def _push(window: Any, obj: Any) -> Any:
    window.undo_stack.push(AddObjectCommand(window.scene.document, obj))
    return obj


def _setup(window: Any, ax: float = 0, bx: float = 500, **kw: Any) -> tuple[Any, Any, Any]:
    doc = window.scene.document
    a = _push(window, RectObject(id=doc.new_id(), x=ax, y=100, width=100, height=60))
    b = _push(window, RectObject(id=doc.new_id(), x=bx, y=100, width=100, height=60))
    kw.setdefault("waypoints", [list(p) for p in WAYPOINTS])
    conn = ConnectorObject(
        id=doc.new_id(),
        source_id=a.id,
        target_id=b.id,
        source_anchor="nearest",
        target_anchor="nearest",
        **kw,
    )
    _push(window, conn)
    return a, b, conn


def test_align_carries_waypoints_in_one_undo(qapp: Any, window: Any) -> None:
    a, b, conn = _setup(window)
    doc, stack = window.scene.document, window.undo_stack
    ref = _push(window, RectObject(id=doc.new_id(), x=0, y=400, width=100, height=60))
    before = model_connector_route(doc, conn)
    index = stack.index()
    window._edit.align_objects([a, b], "top", reference=ref)
    assert stack.index() == index + 1
    assert conn.waypoints == _shifted(WAYPOINTS, 0, 300)
    qapp.processEvents()
    assert _same_route(window.scene.item_for(conn)._points, model_connector_route(doc, conn))
    stack.undo()
    assert conn.waypoints == WAYPOINTS and (a.y, b.y) == (100, 100)
    assert model_connector_route(doc, conn) == before


@pytest.mark.parametrize("move_b", [True, False])
def test_align_leaves_waypoints_when_deltas_differ(window: Any, move_b: bool) -> None:
    a, b, conn = _setup(window)
    b.y = 150 if move_b else 0
    window._edit.align_objects([a, b], "top")
    assert conn.waypoints == WAYPOINTS


def test_align_both_moving_by_different_amounts_leaves_waypoints(window: Any) -> None:
    a, b, conn = _setup(window)
    doc = window.scene.document
    b.y = 150
    ref = _push(window, RectObject(id=doc.new_id(), x=0, y=400, width=100, height=60))
    window._edit.align_objects([a, b], "top", reference=ref)
    assert (a.y, b.y) == (400, 400)
    assert conn.waypoints == WAYPOINTS


@pytest.mark.parametrize("mid_is_end", [True, False])
def test_distribute_carries_only_equal_moves(window: Any, mid_is_end: bool) -> None:
    """分布で動くのは中央の箱だけ。両端がそれなら運び、片端だけなら運ばない。"""
    doc = window.scene.document
    left, mid, right = (
        _push(window, RectObject(id=doc.new_id(), x=x, y=0, width=100, height=60))
        for x in (0, 150, 600)
    )
    conn = _push(
        window,
        ConnectorObject(
            id=doc.new_id(),
            source_id=mid.id,
            target_id=mid.id if mid_is_end else right.id,
            source_anchor="top",
            target_anchor="bottom",
            waypoints=[list(p) for p in WAYPOINTS],
        ),
    )
    window._edit.distribute_objects([left, mid, right], "h")
    assert mid.x == 300
    expected = _shifted(WAYPOINTS, 150, 0) if mid_is_end else WAYPOINTS
    assert conn.waypoints == expected


def test_panel_group_with_one_end_inside_leaves_waypoints(window: Any) -> None:
    a, _b, conn = _setup(window)
    doc = window.scene.document
    other = _push(window, RectObject(id=doc.new_id(), x=0, y=400, width=50, height=50))
    _group(window, a, other)
    index = window.undo_stack.index()
    _type_and_check(window, "x", 25.0)
    assert window.undo_stack.index() == index + 1
    assert a.x == 25 and conn.waypoints == WAYPOINTS


def test_layout_carries_waypoints(window: Any) -> None:
    a, b, conn = _setup(window)
    window._edit.layout_objects([a, b], mode="row", gap=400, origin=(20, 130))
    assert (a.x, a.y, b.x, b.y) == (20, 130, 520, 130)
    assert conn.waypoints == _shifted(WAYPOINTS, 20, 30)


def test_align_without_movement_pushes_nothing(window: Any) -> None:
    a, b, _conn_ = _setup(window)
    index = window.undo_stack.index()
    assert window._edit.align_objects([a, b], "top") == []
    assert window.undo_stack.index() == index


def _clone_of(window: Any, objs: list[Any], how: str) -> list[Any]:
    if how == "duplicate":
        return window._edit.duplicate_objects(objs)
    window.scene.select_exactly(objs)
    window._edit.copy_selection()
    before = {o.id for o in window.scene.document.objects}
    window._edit.paste_clipboard()
    return [o for o in window.scene.document.objects if o.id not in before]


@pytest.mark.parametrize("how", ["duplicate", "paste"])
@pytest.mark.parametrize("keep", [(True, True), (True, False), (False, True), (False, False)])
def test_clone_keeps_route_shape(window: Any, how: str, keep: tuple[bool, bool]) -> None:
    a, b, conn = _setup(window)
    doc = window.scene.document
    before = model_connector_route(doc, conn)
    objs = [o for o, wanted in ((a, keep[0]), (b, keep[1])) if wanted] + [conn]
    clone = next(o for o in _clone_of(window, objs, how) if o.type == "connector")
    assert _same_route(model_connector_route(doc, clone), _shifted(before, 20, 20))
    assert conn.waypoints == WAYPOINTS
    if all(keep):
        assert clone.waypoints == _shifted(WAYPOINTS, 20, 20)
    else:
        assert len(clone.waypoints) > len(WAYPOINTS)


def test_clone_without_waypoints_stays_empty(window: Any) -> None:
    _a, _b, conn = _setup(window, waypoints=[])
    [clone] = window._edit.duplicate_objects([conn])
    assert clone.waypoints == []
    assert "waypoints" not in clone.to_dict()


@pytest.mark.parametrize("victims", [("a",), ("b",), ("a", "b")])
def test_delete_keeps_route_and_undoes_at_once(window: Any, victims: tuple[str, ...]) -> None:
    a, b, conn = _setup(window)
    doc, stack = window.scene.document, window.undo_stack
    before = model_connector_route(doc, conn)
    index = stack.index()
    window._edit.delete_objects([{"a": a, "b": b}[v] for v in victims])
    assert stack.index() == index + 1
    assert _same_route(model_connector_route(doc, conn), before)
    assert len(conn.waypoints) > len(WAYPOINTS)
    stack.undo()
    assert conn.waypoints == WAYPOINTS
    assert (conn.source_id, conn.target_id) == (a.id, b.id)
    assert model_connector_route(doc, conn) == before


def test_delete_without_waypoints_adds_none(window: Any) -> None:
    a, _b, conn = _setup(window, waypoints=[])
    window._edit.delete_objects([a])
    assert conn.waypoints == []


def _group(window: Any, *objs: Any) -> None:
    doc = window.scene.document
    window.undo_stack.push(GroupCommand(doc, list(objs), doc.new_id()))
    window.scene.select_exactly(list(objs))


def _type_and_check(window: Any, key: str, value: float) -> None:
    """X/Y を打つと表示がその値になり、打ち直しても何も起きない。"""
    window.property_panel.field_widget_for(key).setValue(value)
    spin = window.property_panel.field_widget_for(key)
    assert spin.value() == pytest.approx(value)
    index = window.undo_stack.index()
    spin.setValue(value)
    assert window.undo_stack.index() == index


def test_panel_group_xy_carries_waypoints_and_merges(window: Any) -> None:
    a, b, conn = _setup(window)
    _group(window, a, b)
    index = window.undo_stack.index()
    _type_and_check(window, "x", 10.0)
    _type_and_check(window, "x", 15.0)
    assert window.undo_stack.index() == index + 1
    assert conn.waypoints == _shifted(WAYPOINTS, 15, 0)
    window.undo_stack.undo()
    assert conn.waypoints == WAYPOINTS and (a.x, b.x) == (0, 500)


@pytest.mark.parametrize("key", ["x", "y"])
def test_panel_group_origin_counts_waypoints_of_outside_bound_member(window: Any, key: str) -> None:
    """両端がグループ外につながるメンバーは、経由点が原点の候補になる。"""
    _a, _b, conn = _setup(window)
    doc = window.scene.document
    other = _push(window, RectObject(id=doc.new_id(), x=600, y=400, width=50, height=50))
    _group(window, conn, other)
    _type_and_check(window, key, 20.0)
    axis = 0 if key == "x" else 1
    assert conn.waypoints[0][axis] == pytest.approx(20.0)  # 経由点が原点だった


def test_panel_hidden_group_sibling_path_carries(window: Any) -> None:
    """非表示の兄弟を持つ唯一の選択メンバーの X（剛体移動の経路）。"""
    a, b, conn = _setup(window)
    b.visible = False
    _group(window, a, b)
    window.scene.select_exactly([a])
    window.property_panel.field_widget_for("x").setValue(30.0)
    assert (a.x, b.x) == (30, 530)
    assert conn.waypoints == _shifted(WAYPOINTS, 30, 0)


# --------------------------------------------------------------------------
# 削除の前後で経路が同じになる割合（乱数）
# --------------------------------------------------------------------------


def test_delete_preserves_route_in_most_random_layouts(window: Any) -> None:
    """左右に並ぶ 2 箱＋間の経由点。端の区間で足りなければ全部焼き込むので、形が保たれる。"""
    rng = random.Random(7)
    same = total = 0
    for _ in range(60):
        window.undo_stack.clear()
        window.scene.document.objects.clear()
        window.scene.rebuild()
        points = [[rng.randint(150, 450), rng.randint(0, 300)] for _ in range(rng.randint(1, 3))]
        a, b, conn = _setup(window, waypoints=points)
        before = model_connector_route(window.scene.document, conn)
        window._edit.delete_objects([rng.choice([a, b])])
        same += _same_route(model_connector_route(window.scene.document, conn), before)
        total += 1
    assert same == total, (same, total)


# --------------------------------------------------------------------------
# 複数選択・単一選択のパネル X/Y
# --------------------------------------------------------------------------


def _vertical(window: Any) -> tuple[Any, Any, Any]:
    a, b, conn = _setup(window, waypoints=[[300.0, 300.0]])
    b.x, b.y = 0.0, 500.0
    window.scene.rebuild()
    window.scene.select_exactly([a, b])
    return a, b, conn


def test_multi_selection_typed_x_carries_waypoints(window: Any) -> None:
    a, b, conn = _vertical(window)
    index = window.undo_stack.index()
    window.property_panel.field_widget_for("x").setValue(80.0)
    assert (a.x, b.x) == (80, 80)
    assert conn.waypoints == [[380.0, 300.0]]
    assert window.undo_stack.index() == index + 1
    window.undo_stack.undo()
    assert conn.waypoints == [[300.0, 300.0]] and (a.x, b.x) == (0, 0)


@pytest.mark.parametrize("start", [100.0, 100.123])
def test_multi_selection_steps_carry_waypoints_in_one_undo(window: Any, start: float) -> None:
    """Y が混在した状態の ▲ 連打（端数のある座標でも運ぶ）。"""
    a, b, conn = _vertical(window)
    a.y = start
    window.scene.select_exactly([])
    window.scene.rebuild()
    window.scene.select_exactly([a, b])
    index = window.undo_stack.index()
    for _ in range(5):
        window.property_panel.field_widget_for("y").stepUp()
    assert window.undo_stack.index() == index + 1
    assert conn.waypoints == [[300.0, 305.0]]
    window.undo_stack.undo()
    assert conn.waypoints == [[300.0, 300.0]] and (a.y, b.y) == (start, 500)


def test_multi_selection_with_different_deltas_leaves_waypoints(window: Any) -> None:
    a, b, conn = _setup(window)
    window.scene.select_exactly([a, b])
    window.property_panel.field_widget_for("x").setValue(80.0)
    assert (a.x, b.x) == (80, 80)
    assert conn.waypoints == WAYPOINTS


@pytest.mark.parametrize("key", ["x", "y"])
def test_single_panel_xy_carries_self_loop_waypoints(window: Any, key: str) -> None:
    doc = window.scene.document
    a = _push(window, RectObject(id=doc.new_id(), x=0, y=100, width=100, height=60))
    conn = ConnectorObject(
        id=doc.new_id(),
        source_id=a.id,
        target_id=a.id,
        source_anchor="left",
        target_anchor="bottom",
        waypoints=[[-100.0, 130.0], [50.0, 300.0]],
    )
    _push(window, conn)
    old, index = [list(p) for p in conn.waypoints], window.undo_stack.index()
    window.scene.select_exactly([a])
    start = getattr(a, key)
    for step in (50, 70):
        window.property_panel.field_widget_for(key).setValue(start + step)
    delta = (70, 0) if key == "x" else (0, 70)
    assert conn.waypoints == _shifted(old, *delta)
    assert window.undo_stack.index() == index + 1
    window.undo_stack.undo()
    assert conn.waypoints == old and getattr(a, key) == start


# --------------------------------------------------------------------------
# ドラッグ中の削除・壊れた値・接着の循環・freehand の複製
# --------------------------------------------------------------------------


@pytest.mark.parametrize("victims", [("a",), ("b",), ("a", "b")])
def test_delete_mid_drag_bakes_the_live_waypoints(window: Any, victims: tuple[str, ...]) -> None:
    a, b, conn = _setup(window)
    doc = window.scene.document
    item = window.scene.item_for(conn)
    item.set_live_waypoints([(300.0, 20.0)])
    item.refresh_route()
    shown = list(item._points)
    window._edit.delete_objects([{"a": a, "b": b}[v] for v in victims])
    assert _same_route(model_connector_route(doc, conn), shown)
    assert [300.0, 20.0] in conn.waypoints
    window.undo_stack.undo()
    assert conn.waypoints == WAYPOINTS


@pytest.mark.parametrize("broken", [[5], "ab", [["a", "b"]], None])
def test_broken_waypoints_do_not_raise_on_clone_and_group_panel(window: Any, broken: Any) -> None:
    a, b, conn = _setup(window)
    other = _push(
        window, RectObject(id=window.scene.document.new_id(), x=600, y=400, width=50, height=50)
    )
    conn.waypoints = broken
    [clone] = window._edit.duplicate_objects([conn])
    assert clone.waypoints == []
    _group(window, conn, other)
    assert window.property_panel.field_widget_for("x") is not None


def test_bonding_cycle_carries_like_the_routing_does() -> None:
    """循環して戻った線は、その線の生の点の動きとして数える（`line_endpoints_from_model`）。"""
    doc = Document()
    rect = _rect(doc, 0, 0)
    first = LineObject(id=doc.new_id(), p1=[0.0, 0.0], p2=[10.0, 10.0])
    second = LineObject(id=doc.new_id(), p1=[20.0, 20.0], p2=[30.0, 30.0])
    for line in (first, second):
        doc.add_object(line)
    first.p1_id, first.p1_anchor = second.id, "center"
    second.p1_id, second.p1_anchor = first.id, "center"
    second.p2_id, second.p2_anchor = rect.id, "center"
    conn = _conn(doc, first, rect)
    # second.p1 は first の生の点（first の移動量で動く）。second 自身の移動量ではない。
    carried, left = carried_waypoints(doc, {rect.id: (5, 5), first.id: (5, 5)})
    assert left == [] and [c[0] for c in carried] == [conn]


@pytest.mark.parametrize("how", ["duplicate", "paste"])
def test_cloned_freehand_keeps_normalized_points_and_is_drawn(window: Any, how: str) -> None:
    doc = window.scene.document
    points = [[0.0, 0.0], [0.3, 1.0], [1.0, 1.0]]
    line = FreehandObject(
        id=doc.new_id(), x=100, y=100, width=200, height=100, points=copy.deepcopy(points)
    )
    _push(window, line)
    [clone] = _clone_of(window, [line], how)
    assert clone.points == points == line.points
    assert (clone.x, clone.y, clone.width, clone.height) == (120, 120, 200, 100)
    # 原線と複製の 2 本が、同じ局所座標の d で出る（複製が箱の外へ飛んでいない）。
    svg = document_to_svg(doc)
    assert svg.count('d="M 0.000 0.000 L 60.000 100.000 L 200.000 100.000"') == 2
