"""orthogonal の経路がアンカーの向きを守る／`nearest` は辺を選ぶ（純関数）。

`app/graphics/routing.py` の `resolve_connector_ends` / `connector_route` と
`app/graphics/avoid.py` の向きのある経路計算を固定する。
"""

from __future__ import annotations

import random
from types import SimpleNamespace

import pytest

from app.graphics import avoid, routing
from app.graphics import boxes as bx
from app.graphics.routing import (
    LiveEnd,
    anchor_set_for_object,
    anchors_for,
    build_routing,
    compute_endpoints,
    connector_endpoints_from_model,
    connector_ends,
    connector_route,
    connector_route_bounding_box,
    model_connector_route,
    resolve_connector_ends,
    resolved_bounding_box,
)
from app.model.document import Document
from app.model.objects import ConnectorObject, LineObject, RectObject, TextObject

SIDES = ("top", "right", "bottom", "left")
OUTWARD = {"top": (0.0, -1.0), "right": (1.0, 0.0), "bottom": (0.0, 1.0), "left": (-1.0, 0.0)}
BOX_A = (40.0, 60.0, 100.0, 60.0)
BOX_B = (180.0, 170.0, 100.0, 60.0)
#: 8 方向（B が A のどちら側か）。
AROUND = [(dx, dy) for dx in (-1, 0, 1) for dy in (-1, 0, 1) if (dx, dy) != (0, 0)]


def _set(box, rotation: float = 0.0):
    return anchors_for("rect", box, None, None, rotation)


def _conn(source: str, target: str, routing: str = "orthogonal", arrow_size: float = 12.0):
    return SimpleNamespace(
        source_point=[0.0, 0.0],
        target_point=[0.0, 0.0],
        source_anchor=source,
        target_anchor=target,
        routing=routing,
        arrow_size=arrow_size,
        stroke_width=2.0,
    )


def _unit(p, q):
    dx, dy = q[0] - p[0], q[1] - p[1]
    return ((dx > 1e-6) - (dx < -1e-6), (dy > 1e-6) - (dy < -1e-6))


def _assert_well_formed(route, p1, p2) -> None:
    assert len(route) >= 2
    assert route[0] == p1 and route[-1] == p2
    if p1 == p2 and len(route) == 2:
        return
    for a, b in zip(route, route[1:], strict=False):
        assert abs(a[0] - b[0]) < 1e-6 or abs(a[1] - b[1]) < 1e-6, route
        assert not (abs(a[0] - b[0]) < 1e-6 and abs(a[1] - b[1]) < 1e-6), route
    for a, b, c in zip(route, route[1:], route[2:], strict=False):
        assert not (abs(a[0] - b[0]) < 1e-6 and abs(b[0] - c[0]) < 1e-6), route
        assert not (abs(a[1] - b[1]) < 1e-6 and abs(b[1] - c[1]) < 1e-6), route


def _inside_own(route, box) -> bool:
    return avoid.crossings(route, [bx.inflate(box, -1.0)]) > 0


# --------------------------------------------------------------------------
# 契約の表: 箱 A が左上、箱 B が右下
# --------------------------------------------------------------------------


def _table_route(source: str, target: str):
    set_a, set_b = _set(BOX_A), _set(BOX_B)
    conn = _conn(source, target)
    route = connector_route(conn, set_a, set_b, [])
    ends = connector_ends(conn, set_a, set_b)
    _assert_well_formed(route, ends[0].point, ends[1].point)
    # 違反 0・どちらの箱の中も通らない。
    assert _unit(route[0], route[1]) == ends[0].direction
    assert _unit(route[-1], route[-2]) == ends[1].direction
    assert not _inside_own(route, BOX_A) and not _inside_own(route, BOX_B)
    return route


def _headings(route):
    return [_unit(a, b) for a, b in zip(route, route[1:], strict=False)]


R, L, D, U = (1, 0), (-1, 0), (0, 1), (0, -1)


@pytest.mark.parametrize(
    ("source", "target", "headings"),
    [
        ("right", "left", [R, D, R]),
        ("bottom", "top", [D, R, D]),
        ("right", "top", [R, D]),
        ("bottom", "left", [D, R]),
        ("right", "right", [R, D, L]),
        ("left", "left", [L, D, R]),
        ("top", "top", [U, R, D]),
        ("bottom", "bottom", [D, R, U]),
        ("left", "right", [L, D, R, D, L]),
        ("top", "bottom", [U, R, D, R, U]),
    ],
)
def test_table_row(source: str, target: str, headings) -> None:
    assert _headings(_table_route(source, target)) == headings


def test_table_right_left_turns_between_boxes() -> None:
    assert _table_route("right", "left")[1][0] == pytest.approx(160.0)


def test_table_bottom_top_turns_between_boxes() -> None:
    assert _table_route("bottom", "top")[1][1] == pytest.approx(145.0)


def test_table_right_right_goes_around_the_far_side() -> None:
    assert _table_route("right", "right")[1][0] > BOX_B[0] + BOX_B[2]


def test_table_nearest_is_an_l_shape_out_of_the_wider_gap(monkeypatch) -> None:
    """斜めに並んだ両端 nearest: すき間の大きい軸（ここでは縦 50 > 横 40）の辺から出て、
    もう一方の軸の辺に入る L 字。"facing" では従来の bottom → top。"""
    set_a, set_b = _set(BOX_A), _set(BOX_B)
    assert connector_route(_conn("nearest", "nearest"), set_a, set_b, []) == _table_route(
        "bottom", "left"
    )
    monkeypatch.setattr(routing, "NEAREST_PAIR_MODE", "facing")
    assert connector_route(_conn("nearest", "nearest"), set_a, set_b, []) == _table_route(
        "bottom", "top"
    )


def test_close_facing_sides_do_not_overshoot() -> None:
    near = (150.0, 80.0, 100.0, 60.0)  # すき間 10px < 2 * stub
    route = connector_route(_conn("right", "left"), _set(BOX_A), _set(near), [])
    assert route == [(140.0, 90.0), (145.0, 90.0), (145.0, 110.0), (150.0, 110.0)]


def test_aligned_facing_sides_give_one_straight_segment() -> None:
    aligned = (240.0, 60.0, 100.0, 60.0)
    route = connector_route(_conn("right", "left"), _set(BOX_A), _set(aligned), [])
    assert route == [(140.0, 90.0), (240.0, 90.0)]


def test_stub_grows_with_the_arrowhead() -> None:
    conn = _conn("left", "right", arrow_size=50.0)  # stub = 50 + 線幅 2
    conn.arrow_start = "triangle"
    route = connector_route(conn, _set(BOX_A), _set(BOX_B), [])
    assert _unit(route[0], route[1]) == (-1, 0) and _unit(route[-1], route[-2]) == (1, 0)
    assert route[0][0] - route[1][0] == pytest.approx(52.0)
    assert route[-2][0] - route[-1][0] == pytest.approx(52.0)


# --------------------------------------------------------------------------
# 総当たり
# --------------------------------------------------------------------------


def _placed(dx: int, dy: int, gap: float):
    a = (300.0, 300.0, 100.0, 60.0)
    w, h = 100.0, 60.0
    x = {1: a[0] + a[2] + gap, -1: a[0] - gap - w, 0: a[0]}[dx]
    y = {1: a[1] + a[3] + gap, -1: a[1] - gap - h, 0: a[1]}[dy]
    return a, (x, y, w, h)


@pytest.mark.parametrize("gap", [150.0, 10.0, -40.0])
@pytest.mark.parametrize(("dx", "dy"), AROUND)
def test_every_side_pair(dx: int, dy: int, gap: float) -> None:
    box_a, box_b = _placed(dx, dy, gap)
    set_a, set_b = _set(box_a), _set(box_b)
    for source in SIDES:
        for target in SIDES:
            route = connector_route(_conn(source, target), set_a, set_b, [])
            _assert_well_formed(route, set_a[source], set_b[target])
            if gap < 2 * avoid.ROUTE_STUB_MIN + 2 * avoid.DEFAULT_PADDING:
                continue
            assert _unit(route[0], route[1]) == OUTWARD[source], (source, target, route)
            assert _unit(route[-1], route[-2]) == OUTWARD[target], (source, target, route)
            assert not _inside_own(route, box_a), (source, target, route)
            assert not _inside_own(route, box_b), (source, target, route)
            # 途中の 180 度の折り返しも含めて違反 0。
            assert avoid._violations(route, OUTWARD[source], OUTWARD[target]) == 0, route


def test_directed_route_avoids_obstacles() -> None:
    wall = bx.inflate((155.0, 120.0, 10.0, 40.0), avoid.DEFAULT_PADDING)
    route = connector_route(_conn("right", "left"), _set(BOX_A), _set(BOX_B), [wall])
    assert avoid.crossings(route, [bx.inflate(wall, -avoid.DEFAULT_PADDING)]) == 0
    assert _unit(route[0], route[1]) == (1, 0) and _unit(route[-1], route[-2]) == (-1, 0)


# --------------------------------------------------------------------------
# nearest の辺の選択
# --------------------------------------------------------------------------


def _names(set_a, set_b, source="nearest", target="nearest", point=(0.0, 0.0)):
    ends = resolve_connector_ends(set_a, point, source, set_b, point, target, "orthogonal")
    return ends[0].anchor, ends[1].anchor


@pytest.mark.parametrize("gap", [150.0, 10.0])
@pytest.mark.parametrize(
    ("offset", "expected"),
    [
        ((1, 0), ("right", "left")),
        ((-1, 0), ("left", "right")),
        ((0, 1), ("bottom", "top")),
        ((0, -1), ("top", "bottom")),
    ],
)
def test_nearest_pair_aligned(offset, expected, gap) -> None:
    box_a, box_b = _placed(*offset, gap)
    assert _names(_set(box_a), _set(box_b)) == expected


@pytest.mark.parametrize(("dx", "dy"), [(1, 1), (1, -1), (-1, 1), (-1, -1)])
def test_nearest_pair_diagonal_leaves_through_the_wider_gap(dx: int, dy: int) -> None:
    """斜めの配置は L 字: すき間の大きい軸の辺から出て、もう一方の軸の辺に入る。"""
    a = (300.0, 300.0, 100.0, 60.0)
    x = a[0] + dx * (a[2] + 80.0)
    y = a[1] + dy * (a[3] + 40.0)  # 横のすき間 80 > 縦 40
    expected = ("right" if dx > 0 else "left", "top" if dy > 0 else "bottom")
    assert _names(_set(a), _set((x, y, 100.0, 60.0))) == expected
    y = a[1] + dy * (a[3] + 90.0)  # 縦のすき間 90 > 横 80
    expected = ("bottom" if dy > 0 else "top", "left" if dx > 0 else "right")
    assert _names(_set(a), _set((x, y, 100.0, 60.0))) == expected


@pytest.mark.parametrize(("dx", "dy"), [(1, 1), (1, -1), (-1, 1), (-1, -1)])
def test_nearest_pair_diagonal_in_facing_mode_uses_the_wider_gap(
    monkeypatch, dx: int, dy: int
) -> None:
    monkeypatch.setattr(routing, "NEAREST_PAIR_MODE", "facing")
    a = (300.0, 300.0, 100.0, 60.0)
    x = a[0] + dx * (a[2] + 80.0)
    y = a[1] + dy * (a[3] + 40.0)
    expected = ("right", "left") if dx > 0 else ("left", "right")
    assert _names(_set(a), _set((x, y, 100.0, 60.0))) == expected
    y = a[1] + dy * (a[3] + 90.0)
    expected = ("bottom", "top") if dy > 0 else ("top", "bottom")
    assert _names(_set(a), _set((x, y, 100.0, 60.0))) == expected


@pytest.mark.parametrize(
    ("other", "expected"),
    [
        ((360.0, 310.0, 100.0, 60.0), ("right", "left")),
        ((310.0, 270.0, 100.0, 60.0), ("top", "bottom")),
        ((390.0, 350.0, 100.0, 60.0), None),
        ((320.0, 310.0, 40.0, 30.0), None),
        ((400.0, 300.0, 100.0, 60.0), ("right", "left")),  # 接する
    ],
)
def test_overlapping_nearest_pair_uses_the_nine_points(other, expected) -> None:
    """箱が重なる両端 nearest は、9 点のうち相手の中心に最も近い点・向きなし。"""
    set_a, set_b = _set((300.0, 300.0, 100.0, 60.0)), _set(other)
    ends = resolve_connector_ends(
        set_a, (0.0, 0.0), "nearest", set_b, (0.0, 0.0), "nearest", "orthogonal"
    )
    assert (ends[0].point, ends[1].point) == compute_endpoints(
        set_a, (0.0, 0.0), "nearest", set_b, (0.0, 0.0), "nearest"
    )
    assert all(end.direction is None and end.box is None for end in ends)
    if expected is not None:
        assert (ends[0].anchor, ends[1].anchor) == expected


@pytest.mark.parametrize(
    ("point", "expected"),
    [
        ((900.0, 330.0), "right"),
        ((0.0, 330.0), "left"),
        ((350.0, 900.0), "bottom"),
        ((350.0, 0.0), "top"),
        ((600.0, 420.0), "right"),
        ((440.0, 700.0), "bottom"),
    ],
)
def test_nearest_against_fixed_point(point, expected) -> None:
    box = _set((300.0, 300.0, 100.0, 60.0))
    ends = resolve_connector_ends(box, (0.0, 0.0), "nearest", None, point, "center", "orthogonal")
    assert ends[0].anchor == expected
    assert ends[1].anchor is None and ends[1].direction is None and ends[1].box is None


def test_nearest_against_center_and_line_anchor() -> None:
    a = _set((300.0, 300.0, 100.0, 60.0))
    b = _set((600.0, 300.0, 100.0, 60.0))
    assert _names(a, b, "nearest", "center") == ("right", "center")
    line = anchors_for("line", None, (0.0, 330.0), (10.0, 330.0))
    assert _names(a, line, "nearest", "end") == ("left", "end")


@pytest.mark.parametrize(
    ("target", "expected"),
    [("left", "bottom"), ("top", "right"), ("right", "right"), ("bottom", "bottom")],
)
def test_nearest_against_explicit_side(target: str, expected: str) -> None:
    ends = resolve_connector_ends(
        _set(BOX_A), (0.0, 0.0), "nearest", _set(BOX_B), (0.0, 0.0), target, "orthogonal"
    )
    assert (ends[0].anchor, ends[1].anchor) == (expected, target)
    # 向きが逆（source が明示）でも同じ辺を選ぶ。
    swapped = resolve_connector_ends(
        _set(BOX_B), (0.0, 0.0), target, _set(BOX_A), (0.0, 0.0), "nearest", "orthogonal"
    )
    assert swapped[1].anchor == expected


@pytest.mark.parametrize("rotation", [25.0, 45.0, 90.0])
def test_nearest_on_rotated_boxes(rotation: float) -> None:
    box_a = (300.0, 300.0, 100.0, 60.0)
    box_b = (700.0, 300.0, 100.0, 60.0)
    set_a, set_b = _set(box_a, rotation), _set(box_b, rotation)
    ends = resolve_connector_ends(
        set_a, (0.0, 0.0), "nearest", set_b, (0.0, 0.0), "nearest", "orthogonal"
    )
    # 画面で相手側にある辺が選ばれ、向きは外向き。
    assert ends[0].direction == (1.0, 0.0) and ends[1].direction == (-1.0, 0.0)
    assert ends[0].point[0] > set_a["center"][0]
    assert ends[1].point[0] < set_b["center"][0]
    for end, box in ((ends[0], box_a), (ends[1], box_b)):
        assert end.box == pytest.approx(bx.rotated_aabb(box, rotation))
        assert end.point == set_a[end.anchor] or end.point == set_b[end.anchor]
    conn = _conn("nearest", "nearest")
    route = connector_route(conn, set_a, set_b, [])
    _assert_well_formed(route, ends[0].point, ends[1].point)
    assert _unit(route[0], route[1]) == (1, 0) and _unit(route[-1], route[-2]) == (-1, 0)


def test_nearest_choice_ignores_far_obstacles() -> None:
    set_a, set_b = _set(BOX_A), _set(BOX_B)
    conn = _conn("nearest", "nearest")
    free = connector_route(conn, set_a, set_b, [])
    for wall in [(60.0, 300.0, 60.0, 20.0), (500.0, 40.0, 40.0, 200.0), (0.0, 0.0, 30.0, 20.0)]:
        assert connector_route(conn, set_a, set_b, [bx.inflate(wall, 12.0)]) == free


def test_corner_direction_follows_the_other_end() -> None:
    set_a = _set(BOX_A)

    def direction(point):
        ends = resolve_connector_ends(set_a, (0.0, 0.0), "br", None, point, "center", "orthogonal")
        return ends[0].direction

    assert direction((500.0, 130.0)) == (1.0, 0.0)
    assert direction((150.0, 500.0)) == (0.0, 1.0)
    assert direction((240.0, 220.0)) == (1.0, 0.0)  # 同じなら水平


def test_explicit_anchor_fallback_keeps_point_and_name_together() -> None:
    line = anchors_for("line", None, (0.0, 0.0), (100.0, 0.0))
    ends = resolve_connector_ends(line, (0.0, 0.0), "top", None, (9.0, 9.0), "center", "orthogonal")
    assert (ends[0].anchor, ends[0].point) == ("center", line["center"])
    # フォールバック先が線の center なので、相手の側の法線を向きに持つ（箱は持たない）。
    assert (ends[0].direction, ends[0].box) == ((0.0, 1.0), None)


def test_live_end_matches_connected_end() -> None:
    set_a, set_b = _set(BOX_A), _set(BOX_B)
    conn = _conn("right", "left")
    live = LiveEnd((999.0, 999.0), set_b, "top")
    assert connector_route(conn, set_a, None, [], live_target=live) == connector_route(
        _conn("right", "top"), set_a, set_b, []
    )
    free = connector_route(conn, set_a, set_b, [], live_target=LiveEnd((400.0, 90.0)))
    assert free == [(140.0, 90.0), (400.0, 90.0)]


def test_connector_endpoints_from_model_follows_routing() -> None:
    document = Document()
    rects = [
        RectObject(id=i, type="rect", x=b[0], y=b[1], width=b[2], height=b[3])
        for i, b in ((1, BOX_A), (2, BOX_B))
    ]
    for rect in rects:
        document.add_object(rect)
    conn = ConnectorObject(
        id=3,
        type="connector",
        source_id=1,
        target_id=2,
        source_anchor="nearest",
        target_anchor="nearest",
    )
    document.add_object(conn)
    # orthogonal の nearest は辺の中点（斜めの配置は L 字: 下辺から出て左辺に入る）。
    assert connector_endpoints_from_model(document, conn) == ((90.0, 120.0), (180.0, 200.0))
    route = connector_route(
        conn, anchor_set_for_object(rects[0]), anchor_set_for_object(rects[1]), []
    )
    assert (route[0], route[-1]) == connector_endpoints_from_model(document, conn)
    conn.routing = "straight"
    assert connector_endpoints_from_model(document, conn) == ((140.0, 120.0), (180.0, 170.0))


# --------------------------------------------------------------------------
# 変えないもの
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("p1", "p2", "obstacles", "expected"),
    [
        ((0.0, 0.0), (200.0, 80.0), [], [(0, 0), (100, 0), (100, 80), (200, 80)]),
        ((0.0, 0.0), (80.0, 200.0), [], [(0, 0), (0, 100), (80, 100), (80, 200)]),
        (
            (0.0, 0.0),
            (400.0, 0.0),
            [(150.0, -100.0, 100.0, 200.0)],
            [(0, 0), (0, -101), (400, -101), (400, 0)],
        ),
        (
            (0.0, 0.0),
            (400.0, 200.0),
            [(150.0, -50.0, 100.0, 400.0)],
            [(0, 0), (0, -51), (400, -51), (400, 200)],
        ),
        (
            (10.0, 20.0),
            (300.0, 260.0),
            [(100.0, 0.0, 60.0, 180.0), (200.0, 120.0, 60.0, 200.0)],
            [(10, 20), (10, -1), (300, -1), (300, 260)],
        ),
    ],
)
def test_undirected_route_is_unchanged(p1, p2, obstacles, expected) -> None:
    """期待値は向きの対応を入れる前の実装の出力。"""
    none = avoid.RouteEnd(None, None)
    assert avoid.build_orthogonal_route(p1, p2, obstacles) == expected
    assert avoid.build_orthogonal_route(p1, p2, obstacles, start=none, end=none) == expected
    assert build_routing(p1, p2, "orthogonal", obstacles) == expected


def test_straight_and_line_endpoints_are_unchanged() -> None:
    set_a, set_b = _set(BOX_A), _set(BOX_B, 30.0)
    names = ["nearest", "center", "tl", "right", "start"]
    for source in names:
        for target in names:
            expected = compute_endpoints(set_a, (1.0, 2.0), source, set_b, (3.0, 4.0), target)
            ends = resolve_connector_ends(
                set_a, (1.0, 2.0), source, set_b, (3.0, 4.0), target, "straight"
            )
            assert (ends[0].point, ends[1].point) == expected
            assert all(end.direction is None and end.box is None for end in ends)
    # line / arrow の接着は従来の 9 点（角を含む）のまま。
    assert compute_endpoints(set_a, (0.0, 0.0), "nearest", None, (500.0, 500.0), "center")[0] == (
        140.0,
        120.0,
    )
    document = Document()
    document.add_object(RectObject(id=1, type="rect", x=40, y=60, width=100, height=60))
    line = LineObject(id=2, type="line", p1=[0, 0], p2=[500, 500], p1_id=1, p1_anchor="nearest")
    document.add_object(line)
    assert anchor_set_for_object(line, document)["start"] == (140.0, 120.0)


# --------------------------------------------------------------------------
# 近道・決定性・退化した入力
# --------------------------------------------------------------------------


def _random_case(rng: random.Random):
    def coord() -> float:
        return rng.choice([rng.uniform(0.0, 600.0), float(rng.randrange(0, 30) * 20)])

    def box():
        return (coord(), coord(), float(rng.randrange(0, 200)), float(rng.randrange(0, 200)))

    def end():
        if rng.random() < 0.2:
            return (coord(), coord()), avoid.RouteEnd(None, None)
        own = box()
        anchors = _set(own, rng.choice([0.0, 0.0, 30.0, 45.0]))
        name = rng.choice(SIDES)
        xs = [p[0] for p in anchors.values()]
        ys = [p[1] for p in anchors.values()]
        aabb = (min(xs), min(ys), max(xs) - min(xs), max(ys) - min(ys))
        return anchors[name], avoid.RouteEnd(OUTWARD[name], aabb)

    (p1, start), (p2, finish) = end(), end()
    obstacles = [box() for _ in range(rng.randrange(0, 9))]
    return p1, p2, obstacles, start, finish


def test_shortcut_matches_full_enumeration() -> None:
    rng = random.Random(20261225)
    for _ in range(2000):
        p1, p2, obstacles, start, end = _random_case(rng)
        heads = (rng.choice([0.0, 14.0]), rng.choice([0.0, 14.0, 52.0]))
        fast = avoid.directed_route(p1, p2, obstacles, start, end, heads=heads)
        full = avoid.directed_route(p1, p2, obstacles, start, end, heads=heads, shortcut=False)
        assert fast == full, (p1, p2, obstacles, start, end)
        _assert_well_formed(fast[0], p1, p2)
        assert avoid.directed_route(p1, p2, obstacles, start, end, heads=heads) == fast
        assert avoid.directed_route(p1, p2, obstacles[::-1], start, end, heads=heads) == fast


@pytest.mark.parametrize("rotation", [0.0, 45.0, 137.0])
def test_degenerate_inputs_do_not_raise(rotation: float) -> None:
    anchors = _set(BOX_A, rotation)
    inside = _set((80.0, 80.0, 10.0, 10.0))
    flat = _set((80.0, 80.0, 0.0, 0.0))
    names = ["tl", "tr", "bl", "br", "center", "nearest", "top", "left"]
    for other in (anchors, inside, flat, None):
        for source in names:
            for target in names:
                conn = _conn(source, target)
                conn.source_point = conn.target_point = [90.0, 90.0]
                route = connector_route(conn, anchors, other, [])
                ends = connector_ends(conn, anchors, other)
                if ends[0].direction is None and ends[1].direction is None:
                    # 向きなしは従来の経路計算そのもの（重複点の扱いも変えない）。
                    assert route[0] == ends[0].point and route[-1] == ends[1].point
                else:
                    _assert_well_formed(route, ends[0].point, ends[1].point)
    same = avoid.RouteEnd((1.0, 0.0), BOX_A)
    route = avoid.build_orthogonal_route((140.0, 90.0), (140.0, 90.0), [], start=same, end=same)
    assert len(route) >= 2 and route[0] == route[-1] == (140.0, 90.0)


def test_unknown_routing_raises() -> None:
    with pytest.raises(ValueError):
        connector_route(_conn("right", "left", routing="curvy"), _set(BOX_A), _set(BOX_B), [])


# --------------------------------------------------------------------------
# 短い終端・障害物の手前の stub・線の center の向き
# --------------------------------------------------------------------------


def _segment(a, b) -> float:
    return abs(b[0] - a[0]) + abs(b[1] - a[1])


@pytest.mark.parametrize("gap", [2.0, 10.0, 26.0, 37.0, 40.0, 47.0])
@pytest.mark.parametrize("vertical", [False, True])
def test_close_facing_sides_keep_the_midpoint_bend(gap: float, vertical: bool) -> None:
    """すき間が 2 * stub 未満でも、折れ位置は中点のまま（片側へ寄せない）。"""
    set_a = _set((40.0, 60.0, 100.0, 60.0))
    if vertical:
        set_b = _set((250.0, 120.0 + gap, 100.0, 60.0))
        conn = _conn("bottom", "top")
    else:
        set_b = _set((140.0 + gap, 170.0, 100.0, 60.0))
        conn = _conn("right", "left")
    p1 = set_a[conn.source_anchor]
    p2 = set_b[conn.target_anchor]
    mid_x, mid_y = (p1[0] + p2[0]) / 2.0, (p1[1] + p2[1]) / 2.0
    elbow = [(p1[0], mid_y), (p2[0], mid_y)] if vertical else [(mid_x, p1[1]), (mid_x, p2[1])]
    assert connector_route(conn, set_a, set_b, []) == [p1, *elbow, p2]


@pytest.mark.parametrize("arrow_size", [12.0, 20.0, 50.0])
@pytest.mark.parametrize(
    "anchor",
    [("right", "right"), ("left", "left"), ("top", "top"), ("bottom", "bottom")]
    + [("left", "right"), ("top", "bottom")],
)
def test_detour_ends_are_at_least_the_stub(anchor: tuple[str, str], arrow_size: float) -> None:
    set_a, set_b = _set(BOX_A), _set(BOX_B)
    route = connector_route(_conn(*anchor, arrow_size=arrow_size), set_a, set_b, [])
    stub = max(avoid.ROUTE_STUB_MIN, arrow_size + 2.0)
    # 矢じりのある終端は stub 以上。矢じりの無い始端は、短くしたほうが加点
    # （SHORT_END_PENALTY）より総長が短くなるときは余白の外の線で折れる。
    assert _segment(route[-2], route[-1]) >= stub - 1e-6
    assert _segment(route[0], route[1]) >= avoid.DEFAULT_PADDING + 1.0 - 1e-6


#: text(10, 8, 290, 20) を余白 12 で膨らませたもの（箱 A のすぐ上のキャプション）。
_CAPTION = (-2.0, -4.0, 314.0, 44.0)


@pytest.mark.parametrize("target", ["bottom", "left"])
def test_stub_stops_before_a_nearby_obstacle(target: str) -> None:
    set_a, set_b = _set(BOX_A), _set(BOX_B)
    route = connector_route(_conn("top", target), set_a, set_b, [_CAPTION])
    assert min(x for x, _y in route) >= 0.0
    # 本体（余白を引いたキャプション）の下端までの半分より短くならない。
    assert _segment(route[0], route[1]) >= (BOX_A[1] - 28.0) / 2.0 - 1e-6
    assert not bx.segment_intersects_box(route[0], route[1], _CAPTION)
    assert avoid.crossings(route, [_CAPTION]) == 0


def test_stub_is_half_the_distance_to_a_near_box() -> None:
    point, up = (90.0, 60.0), (0.0, -1.0)
    stub = avoid.ROUTE_STUB_MIN
    assert avoid._effective_stub(point, up, [(0.0, 8.0, 200.0, 20.0)], stub) == 16.0
    assert avoid._effective_stub(point, up, [(0.0, 0.0, 200.0, 57.0)], stub) == 1.5
    assert avoid._effective_stub(point, up, [(200.0, 0.0, 10.0, 57.0)], stub) == stub
    assert avoid._effective_stub(point, up, [(0.0, -100.0, 200.0, 20.0)], stub) == stub


_BOX_C = (160.0, 680.0, 90.0, 50.0)


def _line(p1, p2):
    return anchors_for("line", None, p1, p2)


@pytest.mark.parametrize(
    ("p1", "p2", "direction"),
    [
        ((320.0, 670.0), (320.0, 790.0), (-1.0, 0.0)),
        ((320.0, 790.0), (320.0, 670.0), (-1.0, 0.0)),
        ((260.0, 800.0), (380.0, 800.0), (0.0, -1.0)),
        ((270.0, 690.0), (370.0, 790.0), None),  # 斜め 45 度
        ((320.0, 730.0), (320.0, 730.0), None),  # 長さ 0
    ],
)
def test_line_center_direction_is_the_normal(p1, p2, direction) -> None:
    box, line = _set(_BOX_C), _line(p1, p2)
    conn = _conn("nearest", "center")
    ends = connector_ends(conn, box, line)
    assert (ends[1].direction, ends[1].box) == (direction, None)
    route = connector_route(conn, box, line, [])
    _assert_well_formed(route, ends[0].point, ends[1].point)
    if direction is not None:
        assert _unit(route[-1], route[-2]) == direction  # 線に直角に当たる


@pytest.mark.parametrize("anchor", ["start", "end"])
def test_line_ends_have_no_direction(anchor: str) -> None:
    line = _line((320.0, 670.0), (320.0, 790.0))
    assert connector_ends(_conn("nearest", anchor), _set(_BOX_C), line)[1].direction is None


def test_line_center_against_fixed_point() -> None:
    line = _line((320.0, 670.0), (320.0, 790.0))
    conn = _conn("center", "center")
    for x, direction in ((500.0, (1.0, 0.0)), (100.0, (-1.0, 0.0)), (320.0, (1.0, 0.0))):
        conn.target_point = [x, 900.0]
        ends = connector_ends(conn, line, None)
        assert ends[0].direction == direction
        _assert_well_formed(connector_route(conn, line, None, []), ends[0].point, ends[1].point)


def test_side_choice_uses_the_connector_stub() -> None:
    """辺の選択（相手が明示アンカー）に、矢じりの大きさから決まる stub を渡す。"""
    set_a, set_b = _set(BOX_A), _set(BOX_B)
    conn = _conn("nearest", "left", arrow_size=50.0)
    expected = resolve_connector_ends(
        set_a, (0.0, 0.0), "nearest", set_b, (0.0, 0.0), "left", "orthogonal", stub=52.0
    )
    assert connector_ends(conn, set_a, set_b) == expected


def test_connector_bounding_boxes_endpoints_and_route() -> None:
    document = Document()
    for oid, box in ((1, BOX_A), (2, BOX_B)):
        x, y, w, h = box
        document.add_object(RectObject(id=oid, x=x, y=y, width=w, height=h))
    conn = ConnectorObject(
        id=3, source_id=1, target_id=2, source_anchor="left", target_anchor="right"
    )
    document.add_object(conn)
    route = connector_route(conn, _set(BOX_A), _set(BOX_B), [])
    (x1, y1), (x2, y2) = connector_endpoints_from_model(document, conn)
    assert resolved_bounding_box(document, conn) == (
        min(x1, x2),
        min(y1, y2),
        abs(x2 - x1),
        abs(y2 - y1),
    )
    x, y, w, h = connector_route_bounding_box(document, conn)
    xs, ys = [p[0] for p in route], [p[1] for p in route]
    assert (x, y, x + w, y + h) == (min(xs), min(ys), max(xs), max(ys))
    assert x < BOX_A[0] and x + w > BOX_B[0] + BOX_B[2]


@pytest.mark.parametrize("target", ["bottom", "left", "right", "top"])
def test_far_obstacle_does_not_change_the_stub_route(target: str) -> None:
    """stub の線分に掛からない（遠い）障害物は、経路を変えない。"""
    set_a, set_b = _set(BOX_A), _set(BOX_B)
    conn = _conn("top", target)
    route = connector_route(conn, set_a, set_b, [])
    assert _segment(route[0], route[1]) >= avoid.ROUTE_STUB_MIN
    assert connector_route(conn, set_a, set_b, [(2000.0, 2000.0, 50.0, 50.0)]) == route


# --------------------------------------------------------------------------
# 本体と余白（密な図・回転・重ねた text）
# --------------------------------------------------------------------------


def _document(*boxes, texts: bool = False):
    """箱（と重ねた text）を置いた Document と rect の並び。"""
    document = Document()
    rects = []
    for x, y, w, h in boxes:
        rect = RectObject(id=document.new_id(), x=x, y=y, width=w, height=h)
        document.add_object(rect)
        rects.append(rect)
        if texts:
            document.add_object(
                TextObject(id=document.new_id(), x=x + 2, y=y + 8, width=w - 4, height=h - 16)
            )
    return document, rects


def _between(document, a, b, source: str = "nearest", target: str = "nearest"):
    conn = ConnectorObject(
        id=document.new_id(),
        source_id=a.id,
        target_id=b.id,
        source_anchor=source,
        target_anchor=target,
    )
    document.add_object(conn)
    route = model_connector_route(document, conn)
    document.objects.pop()
    return route


def _through(route, rects, *ends) -> list[int]:
    """経路が本体（1px 内側）を通る、端以外の rect の id。"""
    return [
        r.id for r in rects if r not in ends and _inside_own(route, (r.x, r.y, r.width, r.height))
    ]


@pytest.mark.parametrize("gap", [6, 8, 10, 12, 13, 14, 16, 18, 19, 20, 22, 24, 26, 30])
@pytest.mark.parametrize("vertical", [False, True])
def test_row_of_three_is_not_pierced(gap: int, vertical: bool) -> None:
    step = (0.0, 60.0 + gap) if vertical else (100.0 + gap, 0.0)
    boxes = [(60.0 + i * step[0], 60.0 + i * step[1], 100.0, 60.0) for i in range(3)]
    document, (a, c, b) = _document(*boxes)
    assert _through(_between(document, a, b), [a, c, b], a, b) == []


@pytest.mark.parametrize("gap", [8, 16])
@pytest.mark.parametrize("texts", [False, True])
def test_dense_grid_is_not_pierced(gap: int, texts: bool) -> None:
    boxes = [
        (60.0 + j * (100 + gap), 60.0 + i * (60 + gap), 100.0, 60.0)
        for i in range(3)
        for j in range(4)
    ]
    document, rects = _document(*boxes, texts=texts)
    for a in rects:
        for b in rects:
            if a is not b:
                route = _between(document, a, b)
                assert _through(route, rects, a, b) == [], (a.id, b.id, route)


def test_short_end_does_not_cause_a_large_detour() -> None:
    """隣の箱までが 24px に少し足りないだけなら、外側を回らず通路を通る。"""
    document, (a, b, _) = _document(
        (0.0, 90.0, 110.0, 60.0), (0.0, 0.0, 110.0, 60.0), (140.0, 0.0, 110.0, 60.0)
    )
    route = _between(document, a, b, "right", "top")
    assert avoid._length(route) < 300.0, route


def test_obstacle_outside_the_corridor_is_not_crossed(monkeypatch) -> None:
    """見込み範囲の外の障害物を通る経路が選ばれたら、対象に加えて選び直す。"""
    far, near = (290.0, 70.0, 100.0, 60.0), (180.0, 140.0, 100.0, 60.0)
    set_a, set_b = _set((60.0, 30.0, 110.0, 60.0)), _set((40.0, 260.0, 100.0, 60.0))
    walls = [bx.inflate(box, avoid.DEFAULT_PADDING) for box in (far, near)]
    conn = _conn("right", "right")
    thick = [bx.inflate(box, avoid.BODY_GRAZE) for box in (far, near)]
    route = connector_route(conn, set_a, set_b, walls)
    assert avoid.crossings(route, thick) == 0, route
    # 選び直さなければ、範囲の外の箱に当たる候補しか残らない配置であること。その場合は
    # 実際の本体に当たらない経路へ落ちるが、箱の辺から 2px 以内を走る（当たり判定の内側）。
    monkeypatch.setattr(avoid, "MAX_RESELECT", 0)
    limited = connector_route(conn, set_a, set_b, walls)
    assert avoid.crossings(limited, [far, near]) == 0, limited
    assert avoid.crossings(limited, thick) > 0, limited


def test_lines_keep_to_the_middle_of_a_narrow_gap() -> None:
    """すき間が 2 * (padding + 1) 未満の通路では、片側の図形へ寄らない。"""
    for gap in (13, 14, 16, 20, 24):
        boxes = [
            (60.0 + j * (100 + gap), 60.0 + i * (60 + gap), 100.0, 60.0)
            for i in range(3)
            for j in range(4)
        ]
        document, rects = _document(*boxes)
        for a in rects:
            for b in rects:
                if a is b:
                    continue
                route = _between(document, a, b)
                others = [
                    bx.inflate((r.x, r.y, r.width, r.height), gap / 2.0 - 0.5)
                    for r in rects
                    if r not in (a, b)
                ]
                assert avoid.crossings(route, others) == 0, (gap, a.id, b.id, route)


def test_near_target_box_is_not_crossed() -> None:
    document, (a, b) = _document((0.0, 0.0, 100.0, 60.0), (20.0, 80.0, 100.0, 60.0))
    route = _between(document, a, b, "bottom", "bottom")
    assert not _inside_own(route, (20.0, 80.0, 100.0, 60.0)), route


def test_side_choice_leaves_room_for_the_arrowhead() -> None:
    for k in range(1, 24):
        document, (a, b) = _document((0.0, 0.0, 100.0, 60.0), (50.0 + k, 160.0, 100.0, 60.0))
        route = _between(document, a, b, "bottom", "nearest")
        assert _segment(route[-2], route[-1]) >= 14.0, (k, route)


@pytest.mark.parametrize("rotation", [10.0, 25.0, 45.0, 60.0])
def test_rotated_explicit_sides_stay_outside_the_own_shape(rotation: float) -> None:
    box_a, box_b = (0.0, 0.0, 120.0, 60.0), (300.0, 0.0, 120.0, 60.0)
    set_a, set_b = _set(box_a, rotation), _set(box_b)
    for source in SIDES:
        for target in SIDES:
            route = connector_route(_conn(source, target), set_a, set_b, [])
            inner = (2.0, 2.0, 116.0, 56.0)
            samples = [
                (p[0] + (q[0] - p[0]) * i / 200, p[1] + (q[1] - p[1]) * i / 200)
                for p, q in zip(route, route[1:], strict=False)
                for i in range(201)
            ]
            assert not any(bx.point_in_obb(p, inner, rotation) for p in samples), (
                source,
                target,
                route,
            )


def test_text_on_boxes_does_not_hide_the_free_lane() -> None:
    """階段状の 5 箱に text を重ねても、空いた通り道を選んで工程の箱を貫かない。"""
    boxes = [(40.0 + i * 160, 40.0 + i * 90, 140.0, 50.0) for i in range(5)]
    document, rects = _document(*boxes, texts=True)
    route = _between(document, rects[4], rects[0])
    assert _through(route, rects, rects[4], rects[0]) == [], route


def test_contained_and_identical_obstacles_are_counted_once() -> None:
    body = (100.0, 100.0, 80.0, 40.0)
    inner = (110.0, 110.0, 20.0, 10.0)
    assert avoid._surviving((0.0, 0.0), (500.0, 0.0), [body, inner, body], []) == [0]
    # 端点を含むので外れた枠は、中の箱を巻き添えにしない。
    frame = (-10.0, -10.0, 400.0, 400.0)
    assert avoid._surviving((0.0, 0.0), (500.0, 0.0), [frame, body], []) == [1]
    assert avoid._surviving((0.0, 0.0), (500.0, 0.0), [inner], [body]) == []


@pytest.mark.parametrize(
    ("mode", "expected"), [("facing", ("right", "left")), ("scored", ("right", "top"))]
)
def test_nearest_pair_mode(monkeypatch, mode: str, expected) -> None:
    monkeypatch.setattr(routing, "NEAREST_PAIR_MODE", mode)
    set_a = _set((0.0, 0.0, 100.0, 60.0))
    set_b = _set((300.0, 160.0, 100.0, 60.0))
    assert _names(set_a, set_b) == expected
    # 片方の軸にしかすき間が無い配置はどちらのモードでも向かい合う辺。
    assert _names(set_a, _set((300.0, 20.0, 100.0, 60.0))) == ("right", "left")


# --------------------------------------------------------------------------
# 接続先の箱に接している text は障害物にしない
# --------------------------------------------------------------------------


def _captioned_document() -> tuple[Document, ConnectorObject]:
    document = Document()
    document.add_object(RectObject(id=1, type="rect", x=100, y=60, width=200, height=90))
    document.add_object(RectObject(id=2, type="rect", x=100, y=300, width=200, height=80))
    # 条件の箱のすぐ下と、結果の箱のすぐ上のキャプション（箱から 6px）。
    document.add_object(TextObject(id=3, type="text", x=130, y=156, width=140, height=18))
    document.add_object(TextObject(id=4, type="text", x=160, y=276, width=80, height=18))
    conn = ConnectorObject(
        id=5,
        type="connector",
        source_id=1,
        target_id=2,
        source_anchor="nearest",
        target_anchor="nearest",
    )
    document.add_object(conn)
    return document, conn


def test_captions_touching_the_connected_boxes_are_attached() -> None:
    """辺の中点の真ん前にあるキャプションをよけると、線が箱の縁を 2〜3px で這い、
    矢じりが収まらない。接続先に接した text は接続先の一部として扱い、まっすぐ引く。"""
    document, conn = _captioned_document()
    obstacles = avoid.collect_obstacles(document, conn)
    assert obstacles == []
    assert obstacles.attached == [
        bx.inflate(box, avoid.DEFAULT_PADDING)
        for box in ((130.0, 156.0, 140.0, 18.0), (160.0, 276.0, 80.0, 18.0))
    ]
    assert routing.model_connector_route(document, conn) == [(200.0, 150.0), (200.0, 300.0)]


def test_captions_of_other_boxes_stay_obstacles() -> None:
    document, conn = _captioned_document()
    other = RectObject(id=6, type="rect", x=600, y=60, width=100, height=60)
    document.add_object(other)
    conn.target_id = 6
    # id=4 は結果の箱（もう接続先ではない）のキャプション。id=3 は接続元に接している。
    boxes = avoid.collect_obstacles(document, conn)
    assert bx.inflate((160.0, 276.0, 80.0, 18.0), avoid.DEFAULT_PADDING) in boxes
    assert bx.inflate((130.0, 156.0, 140.0, 18.0), avoid.DEFAULT_PADDING) not in boxes


def test_a_shape_touching_the_connected_box_stays_an_obstacle() -> None:
    """外すのは text だけ。接続先に接した図形は障害物のまま（線が貫かない）。"""
    document, conn = _captioned_document()
    document.add_object(RectObject(id=7, type="rect", x=150, y=156, width=100, height=30))
    assert len(avoid.collect_obstacles(document, conn)) == 1


def test_nearest_pair_shortcut_matches_the_full_scoring(monkeypatch) -> None:
    """斜めの両端 nearest の近道（L 字の総長だけで決める）は、4 組を採点した結果と同じ。"""
    rng = random.Random(20261225)
    checked = 0
    for _ in range(1500):
        w1, h1 = rng.choice((20.0, 60.0, 100.0, 180.0)), rng.choice((20.0, 40.0, 60.0, 120.0))
        w2, h2 = rng.choice((20.0, 60.0, 100.0, 180.0)), rng.choice((20.0, 40.0, 60.0, 120.0))
        a = (300.0, 300.0, w1, h1)
        gx, gy = rng.choice((1.0, 6.0, 20.0, 30.0, 60.0, 200.0)), rng.choice((1.0, 6.0, 20.0, 60.0))
        sx, sy = rng.choice((-1, 1)), rng.choice((-1, 1))
        x = a[0] + a[2] + gx if sx > 0 else a[0] - gx - w2
        y = a[1] + a[3] + gy if sy > 0 else a[1] - gy - h2
        rot1, rot2 = rng.choice((0.0, 0.0, 0.0, 90.0, 20.0)), rng.choice((0.0, 0.0, 0.0, 45.0))
        set_a = anchors_for("rect", a, None, None, rot1)
        set_b = anchors_for("rect", (x, y, w2, h2), None, None, rot2)
        heads = rng.choice(((0.0, 14.0), (14.0, 14.0), (0.0, 0.0), (0.0, 42.0)))
        stub = max(24.0, heads[1])
        args = (set_a, (0.0, 0.0), "nearest", set_b, (0.0, 0.0), "nearest", "orthogonal")
        monkeypatch.setattr(routing, "_NEAREST_PAIR_SHORTCUT", True)
        fast = resolve_connector_ends(*args, stub=stub, heads=heads)
        monkeypatch.setattr(routing, "_NEAREST_PAIR_SHORTCUT", False)
        full = resolve_connector_ends(*args, stub=stub, heads=heads)
        assert fast == full, (a, (x, y, w2, h2), rot1, rot2, heads)
        checked += 1
    assert checked == 1500


# --------------------------------------------------------------------------
# ふさがれた両端 nearest の組の選び直し
# --------------------------------------------------------------------------


def _ends_in(document, a, b):
    conn = ConnectorObject(
        id=document.new_id(),
        source_id=a.id,
        target_id=b.id,
        source_anchor="nearest",
        target_anchor="nearest",
    )
    document.add_object(conn)
    ends = connector_ends(
        conn,
        anchor_set_for_object(a, document),
        anchor_set_for_object(b, document),
        avoid.collect_obstacles(document, conn),
    )
    route = model_connector_route(document, conn)
    assert connector_endpoints_from_model(document, conn) == (route[0], route[-1])
    assert model_connector_route(document, conn) == route  # 決定的
    document.objects.pop()
    return (ends[0].anchor, ends[1].anchor), route


@pytest.mark.parametrize("vertical", [False, True])
def test_blocked_pipeline_return_uses_the_same_side(vertical: bool) -> None:
    def place(i: int):
        if vertical:
            return (120.0, 30.0 + i * 100.0, 130.0, 60.0)
        return (30.0 + i * 200.0, 120.0, 130.0, 60.0)

    document, rects = _document(*[place(i) for i in range(6)])
    names, route = _ends_in(document, rects[5], rects[1])
    assert names == (("left", "left") if vertical else ("top", "top"))
    assert _through(route, rects, rects[5], rects[1]) == []
    toward_previous = (0, -1) if vertical else (-1, 0)
    assert _unit(route[0], route[1]) != toward_previous

    neighbours, route = _ends_in(document, rects[0], rects[1])
    assert neighbours == (("bottom", "top") if vertical else ("right", "left"))
    assert len(route) == 2

    for between in rects[2:5]:
        document.objects.remove(between)
    names, route = _ends_in(document, rects[5], rects[1])
    assert names == (("top", "bottom") if vertical else ("left", "right"))
    assert len(route) == 2


def test_blocked_diagonal_takes_the_other_l_shape() -> None:
    """既定の L 字（すき間の大きい縦の軸から出て、横から入る）の途中に箱があるときだけ、
    もう一方の L 字（横から出て、下から入る）に替える。"""
    document, (center, corner, above) = _document(
        (270.0, 265.0, 120.0, 70.0), (65.0, 95.0, 90.0, 50.0), (285.0, 150.0, 90.0, 50.0)
    )
    names, route = _ends_in(document, center, corner)
    assert names == ("left", "bottom")
    assert len(route) == 3
    assert _through(route, [center, corner, above], center, corner) == []

    document.objects.remove(above)
    names, _route = _ends_in(document, center, corner)
    assert names == ("top", "right")


def test_there_and_back_between_diagonal_boxes_do_not_overlap() -> None:
    """同じ 2 つの箱を結ぶ行きと帰りは別の L 字になる（1 本の双方向の矢印に見えない）。"""
    document, (first, second, _far) = _document(
        (100.0, 100.0, 120.0, 60.0), (400.0, 300.0, 120.0, 60.0), (900.0, 900.0, 50.0, 50.0)
    )
    _names, there = _ends_in(document, first, second)
    _names, back = _ends_in(document, second, first)
    assert len(there) == 3 and len(back) == 3
    assert there[1] != back[1]
    assert set(there).isdisjoint(back)


def test_unblocked_default_pair_is_kept() -> None:
    """既定の組の経路がふさがれていなければ、障害物があっても組は変わらない。"""
    rng = random.Random(20261226)
    conn = _conn("nearest", "nearest")
    stub, heads = routing._connector_stub(conn), routing._connector_heads(conn)
    kept = changed = 0
    for _ in range(500):

        def box():
            return (
                rng.uniform(0, 500),
                rng.uniform(0, 500),
                rng.uniform(30, 140),
                rng.uniform(20, 90),
            )

        set_a = _set(box(), rng.choice((0.0, 0.0, 0.0, 30.0)))
        set_b = _set(box())
        walls = [bx.inflate(box(), 12.0) for _ in range(rng.randrange(0, 4))]
        default = connector_ends(conn, set_a, set_b)
        chosen = connector_ends(conn, set_a, set_b, walls)
        assert connector_ends(conn, set_a, set_b, walls) == chosen
        route = connector_route(conn, set_a, set_b, walls)
        assert (route[0], route[-1]) == (chosen[0].point, chosen[1].point)
        source, target = default
        if source.direction is None:
            assert chosen == default
            continue

        def solve(obstacles, ends=(source, target)):
            return avoid.directed_route(
                ends[0].point,
                ends[1].point,
                obstacles,
                ends[0].route_end,
                ends[1].route_end,
                stub,
                heads=heads,
            )[1]

        blocked = solve(walls)[1] > 0 or solve(walls)[3] > solve([])[3]
        if blocked:
            changed += chosen != default
        else:
            kept += 1
            assert chosen == default, (set_a, set_b, walls)
    assert kept > 100 and changed > 10


def _shortcut_case(rng: random.Random):
    """近道が効く配置と効かない配置の両方が出る乱数の 1 例。"""

    def size() -> tuple[float, float]:
        return (rng.choice((10.0, 40.0, 100.0, 220.0)), rng.choice((10.0, 30.0, 60.0, 160.0)))

    w1, h1 = size()
    w2, h2 = size()
    a = (400.0, 400.0, w1, h1)
    gx = rng.choice((-30.0, 1.0, 4.0, 12.0, 23.0, 47.0, 48.0, 49.0, 80.0, 200.0, 200.0, 300.0))
    gy = rng.choice((-30.0, 1.0, 12.0, 24.0, 47.0, 48.0, 90.0, 200.0, 200.0, 300.0))
    x = a[0] + w1 + gx if rng.random() < 0.5 else a[0] - gx - w2
    y = rng.choice(
        (a[1], a[1] + (h1 - h2) / 2.0, a[1] + h1 + gy, a[1] - gy - h2, a[1] + rng.uniform(-90, 90))
    )
    b = (x, y, w2, h2)
    ends = []
    # 半分は相手に向いた辺（素直な形が作れる組）、半分は任意の辺。
    facing = rng.random() < 0.75
    for box, other in ((a, b), (b, a)):
        anchors = _set(box, rng.choice((0.0,) * 9 + (30.0,)))
        name = rng.choice(SIDES)
        if facing:
            dx = other[0] + other[2] / 2.0 - box[0] - box[2] / 2.0
            dy = other[1] + other[3] / 2.0 - box[1] - box[3] / 2.0
            across = "right" if dx > 0 else "left"
            along = "bottom" if dy > 0 else "top"
            name = rng.choice((across, along))
        xs = [p[0] for p in anchors.values()]
        ys = [p[1] for p in anchors.values()]
        aabb = (min(xs), min(ys), max(xs) - min(xs), max(ys) - min(ys))
        outline = tuple(anchors[n] for n in ("tl", "tr", "br", "bl"))
        ends.append((anchors[name], avoid.RouteEnd(OUTWARD[name], aabb, outline)))

    def obstacle():
        return bx.inflate(
            (rng.uniform(0, 900), rng.uniform(0, 900), rng.uniform(0, 160), rng.uniform(0, 100)),
            avoid.DEFAULT_PADDING,
        )

    walls = [obstacle() for _ in range(rng.choice((0, 0, 0, 0, 1, 2, 4, 8, 16, 40)))]
    captions = []
    if rng.random() < 0.3:
        for box in (a, b):
            if rng.random() < 0.5:
                dy = rng.choice((-30.0, -18.0, box[3] - 6.0, box[3] + 6.0))
                captions.append(bx.inflate((box[0] + 2.0, box[1] + dy, box[2], 18.0), 12.0))
    arrow = rng.choice((12.0, 12.0, 30.0, 60.0))
    stub = max(avoid.ROUTE_STUB_MIN, arrow + 2.0)
    heads = (rng.choice((0.0, arrow + 2.0)), rng.choice((0.0, arrow + 2.0)))
    return ends, avoid.Obstacles(walls, captions), stub, heads


def test_plain_shortcut_matches_full_enumeration(monkeypatch) -> None:
    """入口の近道は、全候補を列挙した結果と同じ経路・同じ採点になる。"""
    taken = []
    original = avoid._plain_shortcut

    def counting(*args):
        result = original(*args)
        taken.append(result is not None)
        return result

    monkeypatch.setattr(avoid, "_plain_shortcut", counting)
    rng = random.Random(20261226)
    for index in range(5000):
        ends, obstacles, stub, heads = _shortcut_case(rng)
        (p1, start), (p2, finish) = ends
        kwargs = {"heads": heads}
        fast = avoid.directed_route(p1, p2, obstacles, start, finish, stub, **kwargs)
        full = avoid.directed_route(
            p1, p2, obstacles, start, finish, stub, shortcut=False, **kwargs
        )
        assert fast == full, (index, p1, p2, list(obstacles), obstacles.attached, start, finish)
    assert sum(taken) > 1000, sum(taken)


# --------------------------------------------------------------------------
# 余白は総長への加点・辺に乗らない・接した text・同じ側の組の選び直し
# --------------------------------------------------------------------------


def _add(document: Document, kind: type, box, **extra):
    name = "text" if kind is TextObject else "rect"
    x, y, w, h = box
    obj = kind(id=document.new_id(), type=name, x=x, y=y, width=w, height=h, **extra)
    document.add_object(obj)
    return obj


def _length_of(route) -> float:
    return sum(_segment(p, q) for p, q in zip(route, route[1:], strict=False))


def _inside(route, box, segments=None) -> float:
    pairs = list(zip(route, route[1:], strict=False))
    return sum(bx.segment_box_penetration(p, q, box) for p, q in (segments or pairs))


@pytest.mark.parametrize("gap", [10, 16])
def test_skipping_a_row_uses_the_neighbouring_lane(gap: int) -> None:
    """列が詰まり行が空いた層の図で、1 行飛ばしの線が何列も先へ回らない。"""
    boxes = [
        (60.0 + c * (100 + gap), 60.0 + r * 120.0, 100.0, 60.0) for r in range(3) for c in range(8)
    ]
    document, rects = _document(*boxes)
    for column in range(8):
        a, b = rects[column], rects[16 + column]
        route = _between(document, a, b)
        assert _length_of(route) <= 320.0, (gap, column, route)
        assert _through(route, rects, a, b) == []


@pytest.mark.parametrize(
    ("boxes", "note"),
    [
        *[
            (((0.0, 0.0), (140.0, 0.0), (280.0, 0.0)), (0.0, -gap - height, 380.0, height))
            for gap, height in ((6.0, 24.0), (8.0, 30.0), (10.0, 40.0))
        ],
        (((0.0, 0.0), (0.0, 100.0), (0.0, 200.0)), (-90.0, 0.0, 82.0, 260.0)),
    ],
)
def test_large_notes_stay_obstacles(boxes, note) -> None:
    """接続先より大きい text（見出し・横の注記）は、接していても避ける。"""
    document = Document()
    a, _c, b = [_add(document, RectObject, (x, y, 100.0, 60.0)) for x, y in boxes]
    _add(document, TextObject, note)
    assert _inside(_between(document, a, b), note) == 0.0


@pytest.mark.parametrize("target", ["nearest", "top", "left"])
def test_paragraph_under_the_source_is_not_run_through(target: str) -> None:
    note = (0.0, 64.0, 280.0, 90.0)
    document = Document()
    a = _add(document, RectObject, (0.0, 0.0, 100.0, 60.0))
    b = _add(document, RectObject, (300.0, 200.0, 100.0, 60.0))
    _add(document, TextObject, note)
    source = "nearest" if target == "nearest" else "bottom"
    assert _inside(_between(document, a, b, source, target), note) == 0.0


def test_a_text_between_both_ends_stays_an_obstacle() -> None:
    document = Document()
    a = _add(document, RectObject, (0.0, 0.0, 100.0, 60.0))
    text = _add(document, TextObject, (108.0, 0.0, 100.0, 60.0))
    b = _add(document, RectObject, (216.0, 0.0, 100.0, 60.0))
    assert _inside(_between(document, a, b), (text.x, text.y, text.width, text.height)) == 0.0


def test_a_text_with_a_background_stays_an_obstacle() -> None:
    document, conn = _captioned_document()
    document.object_by_id(3).background = "#ffffff"
    obstacles = avoid.collect_obstacles(document, conn)
    assert len(obstacles) == 1 and len(obstacles.attached) == 1


def test_a_line_does_not_run_along_inside_a_caption() -> None:
    """両端の箱の真上にキャプションがあるとき、横の区間が文字の中を走らない。"""
    document = Document()
    a, _m, b = [_add(document, RectObject, (x, 200.0, 100.0, 60.0)) for x in (60.0, 240.0, 420.0)]
    captions = [(x + 20.0, 174.0, 60.0, 26.0) for x in (60.0, 420.0)]
    for caption in captions:
        _add(document, TextObject, caption)
    route = _between(document, a, b)
    horizontal = [s for s in zip(route, route[1:], strict=False) if s[0][1] == s[1][1]]
    for caption in captions:
        assert _inside(route, caption, horizontal) == 0.0, route


def test_return_line_of_a_captioned_row_uses_the_same_side() -> None:
    """上下にキャプションがある行の戻り線は、キャプションの外を通る同じ側の組になる。"""
    document = Document()
    rects = [_add(document, RectObject, (50.0 + i * 240.0, 130.0, 150.0, 60.0)) for i in range(4)]
    captions = [(r.x + 45.0, y, 60.0, 20.0) for r in rects for y in (r.y - 28.0, r.y + 68.0)]
    for caption in captions:
        _add(document, TextObject, caption)
    names, route = _ends_in(document, rects[3], rects[0])
    assert names in (("top", "top"), ("bottom", "bottom"))
    assert len(route) == 4
    assert _unit(route[0], route[1]) != (-1, 0)
    assert _through(route, rects, rects[3], rects[0]) == []
    horizontal = [s for s in zip(route, route[1:], strict=False) if s[0][1] == s[1][1]]
    assert all(_inside(route, c, horizontal) == 0.0 for c in captions)


def test_lines_do_not_ride_on_the_edges_of_other_boxes() -> None:
    """辺の高さをそろえて並べた図で、線が無関係な箱の辺の真上を走らない。"""
    boxes = [
        (60.0, 60.0, 160.0, 80.0),
        (60.0, 360.0, 160.0, 80.0),
        (420.0, 100.0, 180.0, 80.0),
        (760.0, 300.0, 180.0, 80.0),
        (420.0, 340.0, 180.0, 80.0),
    ]
    document, rects = _document(*boxes)
    a, b, c, d, e = rects
    for source, target in ((b, c), (a, c), (b, e), (e, d), (d, a)):
        route = _between(document, source, target)
        for r in rects:
            if r not in (source, target):
                edge = bx.inflate((r.x, r.y, r.width, r.height), avoid.BODY_GRAZE - 0.1)
                assert _inside(route, edge) == 0.0, (source.id, target.id, r.id, route)


def test_reselect_limit_returns_the_best_tried_route(monkeypatch) -> None:
    """選び直しの上限に達しても本体を通るときは、全障害物で採点して最良の経路を返す。"""
    obstacles = [(40.0, y, 20.0 + 2 * 12.0, 50.0) for y in (500.0, 600.0, 700.0)]

    def through(y: float):
        return [(0.0, 0.0), (0.0, y), (100.0, y), (100.0, 0.0)]

    two = [(0.0, 0.0), (60.0, 0.0), (60.0, 650.0), (100.0, 650.0), (100.0, 0.0)]
    routes = iter([through(525.0), two, through(725.0)])
    monkeypatch.setattr(avoid, "_best_route", lambda *a: (next(routes), (0, 0, 0.0, 2, 0, 0.0)))
    # 上限の扱いだけを見る（太らせた本体で当たったときの、実際の本体での選び直しは止める）。
    monkeypatch.setattr(avoid, "BODY_GRAZE", 0.0)
    end = avoid.RouteEnd(None, None)
    route, score = avoid.directed_route((0.0, 0.0), (100.0, 0.0), obstacles, end, end)
    assert route == through(525.0)
    assert score[1] == 1


# --------------------------------------------------------------------------
# 最終レビューの所見
# --------------------------------------------------------------------------


def _caption_document(
    caption: tuple[float, float, float, float], **text
) -> tuple[Document, ConnectorObject]:
    """上下に並べた 2 つの箱（120x60）と text。上の箱 → 下の箱を nearest でつなぐ。"""
    document = Document()
    document.add_object(RectObject(id=1, type="rect", x=200, y=100, width=120, height=60))
    document.add_object(RectObject(id=2, type="rect", x=200, y=320, width=120, height=60))
    x, y, w, h = caption
    document.add_object(TextObject(id=3, type="text", x=x, y=y, width=w, height=h, **text))
    conn = ConnectorObject(
        id=4, type="connector", source_id=1, target_id=2,
        source_anchor="nearest", target_anchor="nearest",
    )  # fmt: skip
    document.add_object(conn)
    return document, conn


def test_a_caption_wider_than_its_box_is_still_a_caption() -> None:
    """既定の 18pt のキャプションは箱より広いことが多い。幅で障害物に戻すと、線が箱と
    キャプションの 2〜4px のすき間を這う。中心が箱の幅の範囲にあればキャプション。"""
    document, conn = _caption_document((178.0, 166.0, 164.0, 28.0))  # 箱より 44px 広い
    obstacles = avoid.collect_obstacles(document, conn)
    assert list(obstacles) == [] and len(obstacles.attached) == 1
    assert model_connector_route(document, conn) == [(260.0, 160.0), (260.0, 320.0)]


def test_large_text_touching_the_box_is_an_ordinary_obstacle() -> None:
    # 箱の下の、3 行を超える高さの段落。
    document, conn = _caption_document((200.0, 166.0, 120.0, 100.0))
    assert len(avoid.collect_obstacles(document, conn)) == 1
    # 箱より広く、中心が箱の幅の範囲に無い（隣へずれた）text。
    document, conn = _caption_document((330.0, 166.0, 150.0, 28.0))
    assert len(avoid.collect_obstacles(document, conn)) == 1
    # 箱の横の、箱より背の高い注記。
    document, conn = _caption_document((326.0, 60.0, 70.0, 140.0))
    assert len(avoid.collect_obstacles(document, conn)) == 1
    # 箱の横の小さい text は接した text（箱 + 24px に収まる）。
    document, conn = _caption_document((326.0, 116.0, 70.0, 28.0))
    obstacles = avoid.collect_obstacles(document, conn)
    assert list(obstacles) == [] and len(obstacles.attached) == 1


def test_the_other_ends_caption_is_not_crossed_sideways() -> None:
    """キャプションを見逃すのは、その箱から出入りする区間だけ。L 字の横の区間が、相手の箱の
    キャプションの中を文字に沿って走らない。"""
    document = Document()
    document.add_object(RectObject(id=1, type="rect", x=100, y=200, width=100, height=60))
    document.add_object(RectObject(id=2, type="rect", x=350, y=130, width=100, height=60))
    document.add_object(TextObject(id=3, type="text", x=105, y=146, width=90, height=50))
    conn = ConnectorObject(
        id=4, type="connector", source_id=2, target_id=1,
        source_anchor="nearest", target_anchor="nearest",
    )  # fmt: skip
    document.add_object(conn)
    route = model_connector_route(document, conn)
    caption = (105.0, 146.0, 90.0, 50.0)
    sideways = sum(
        max(0.0, min(max(a[0], b[0]), caption[0] + caption[2]) - max(min(a[0], b[0]), caption[0]))
        for a, b in zip(route, route[1:], strict=False)
        if a[1] == b[1] and caption[1] < a[1] < caption[1] + caption[3]
    )
    assert sideways == 0.0, route


@pytest.mark.parametrize("gap", [1.0, 2.0, 3.0])
def test_tiled_boxes_with_a_hairline_gap_are_not_pierced(gap: float) -> None:
    """箱を 1〜3px のすき間で敷き詰めた図。2px 太らせた本体ではすき間の中央線も当たるので、
    実際の本体に当たらない経路があればそちらを採る（箱の真ん中を貫く線を選ばない）。"""
    boxes = [
        (60.0 + j * (100 + gap), 60.0 + i * (60 + gap), 100.0, 60.0)
        for i in range(3)
        for j in range(4)
    ]
    document, rects = _document(*boxes)
    pierced = 0
    for a in rects:
        for b in rects:
            if a is b:
                continue
            route = _between(document, a, b)
            others = [
                bx.inflate((r.x, r.y, r.width, r.height), -0.25) for r in rects if r not in (a, b)
            ]
            pierced += avoid.crossings(route, others) > 0
    assert pierced == 0
