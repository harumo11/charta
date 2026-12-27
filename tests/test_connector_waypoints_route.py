"""経由点つきコネクタの経路（`routing.connector_path` / `graphics/waypoints.py`）。"""

from __future__ import annotations

import math
import random
from typing import Any

import pytest

from app.graphics import routing as rt
from app.graphics.polyline import simplify_polyline
from app.model.document import Document
from app.model.objects import ConnectorObject, LineObject, RectObject

Point = tuple[float, float]


def _rect(x: float, y: float, w: float, h: float, rotation: float = 0.0) -> RectObject:
    return RectObject(id=1, x=x, y=y, width=w, height=h, rotation=rotation)


S = _rect(390, 966, 290, 44)
T = _rect(830, 1016, 290, 80)
A = _rect(0, 0, 100, 60)
B = _rect(400, 0, 100, 60)


def _solve(
    source: Any,
    source_anchor: str,
    target: Any,
    target_anchor: str,
    waypoints: list[Point],
    points: tuple[Point, Point] = ((0.0, 0.0), (0.0, 0.0)),
    **kwargs: Any,
) -> tuple[ConnectorObject, rt.ConnectorPath, tuple[Any, Any]]:
    conn = ConnectorObject(
        id=9,
        source_anchor=source_anchor,
        target_anchor=target_anchor,
        source_point=list(points[0]),
        target_point=list(points[1]),
        waypoints=[[float(x), float(y)] for x, y in waypoints],
        **kwargs,
    )
    sets = rt.anchor_set_for_object(source), rt.anchor_set_for_object(target)
    return conn, rt.connector_path(conn, *sets, []), sets


# --------------------------------------------------------------------------
# 設計の表（core.md 1.5）。S.top -> T.left
# --------------------------------------------------------------------------

_TABLE = {
    "transformer": (
        [(755, 896)],
        [(535, 966), (535, 896), (755, 896), (755, 1056), (830, 1056)],
    ),
    "same_x_as_start": (
        [(535, 896)],
        [(535, 966), (535, 896), (693, 896), (693, 1056), (830, 1056)],
    ),
    "two": (
        [(600, 896), (755, 950)],
        [(535, 966), (535, 896), (755, 896), (755, 1056), (830, 1056)],
    ),
    "three": (
        [(600, 896), (755, 950), (700, 1056)],
        [(535, 966), (535, 896), (755, 896), (755, 950), (700, 950), (700, 1056), (830, 1056)],
    ),
    "inside_source": (
        [(535, 990)],
        [(535, 966), (535, 942), (511, 942), (511, 990), (535, 990), (535, 1056), (830, 1056)],
    ),
    "inside_target": (
        [(975, 1056)],
        [(535, 966), (535, 942), (975, 942), (975, 1080), (806, 1080), (806, 1056), (830, 1056)],
    ),
    "opposite": (
        [(600, 1100)],
        [(535, 966), (535, 942), (693, 942), (693, 1100), (600, 1100), (600, 1056), (830, 1056)],
    ),
    "level_with_edge": (
        [(755, 966)],
        [(535, 966), (535, 942), (755, 942), (755, 1056), (830, 1056)],
    ),
    "same_as_start": (
        [(535, 966), (755, 896)],
        [(535, 966), (535, 896), (755, 896), (755, 1056), (830, 1056)],
    ),
    "duplicated": (
        [(755, 896), (755, 896)],
        [(535, 966), (535, 896), (755, 896), (755, 1056), (830, 1056)],
    ),
    "same_as_end": (
        [(755, 896), (830, 1056)],
        [(535, 966), (535, 896), (755, 896), (755, 1056), (830, 1056)],
    ),
}


@pytest.mark.parametrize("name", list(_TABLE))
def test_design_table(name: str) -> None:
    waypoints, expected = _TABLE[name]
    _conn, path, _sets = _solve(S, "top", T, "left", waypoints)
    assert path.points == expected
    assert len(path.legs) == len(waypoints) + 1


def test_nearest_chooses_side_together_with_route() -> None:
    conn, path, sets = _solve(S, "nearest", T, "nearest", [(755, 896)])
    assert path.points == [(535, 966), (535, 896), (975, 896), (975, 1016)]
    source, target = rt.connector_ends(conn, *sets)
    assert (source.anchor, target.anchor) == ("top", "top")


def test_fixed_points() -> None:
    _conn, path, _sets = _solve(
        None, "center", None, "center", [(100, 100)], points=((0, 0), (200, 200))
    )
    assert path.points == [(0, 0), (100, 0), (100, 200), (200, 200)]


def test_skipped_waypoints_have_degenerate_legs() -> None:
    # 始点と同じ / 直前と同じ / 終点と同じ
    _conn, path, _sets = _solve(
        S, "top", T, "left", [(535, 966), (755, 896), (755, 896), (830, 1056)]
    )
    assert path.legs[0] == [(535, 966), (535, 966)]
    assert path.legs[2] == [(755, 896), (755, 896)]
    assert path.legs[3][0] == (755, 896) and path.legs[3][-1] == (830, 1056)
    assert path.legs[4] == [(830, 1056), (830, 1056)]


@pytest.mark.parametrize("waypoints", [[(100, 30)], [(400, 30)], [(100, 30), (400, 30)]])
def test_all_waypoints_skipped_gives_the_plain_route(waypoints: list[Point]) -> None:
    _conn, path, _sets = _solve(A, "right", B, "left", waypoints)
    assert path.points == [(100, 30), (400, 30)]
    assert len(path.legs) == len(waypoints) + 1
    assert [leg for leg in path.legs if leg[0] != leg[-1]] == [path.points]


def test_straight_passes_points_in_order_and_nearest_faces_neighbour() -> None:
    _conn, path, _sets = _solve(
        A, "nearest", B, "nearest", [(50, 200), (450, 200)], routing="straight"
    )
    assert path.points == [(50, 60), (50, 200), (450, 200), (450, 60)]
    assert path.legs == [[p, q] for p, q in zip(path.points, path.points[1:], strict=False)]


def test_live_waypoints_overrides_the_model() -> None:
    conn, path, sets = _solve(S, "top", T, "left", [(755, 896)])
    assert rt.connector_route(conn, *sets, [], live_waypoints=None) == path.points
    conn.waypoints = []
    plain = rt.connector_route(conn, *sets, [])
    assert rt.connector_route(conn, *sets, [], live_waypoints=[(755, 896)]) == path.points
    conn.waypoints = [[755.0, 896.0]]
    assert rt.connector_route(conn, *sets, [], live_waypoints=[]) == plain
    ends = rt.connector_ends(conn, *sets, live_waypoints=[])
    assert [e.point for e in ends] == [plain[0], plain[-1]]


def test_invalid_values_written_directly_do_not_raise() -> None:
    conn, path, sets = _solve(S, "top", T, "left", [])
    for value in ("abc", None, 5, [[1]], [[float("nan"), 0.0]], [["1", "2"]]):
        conn.waypoints = value  # type: ignore[assignment]
        assert rt.connector_route(conn, *sets, []) == path.points


# --------------------------------------------------------------------------
# モデルから解く経路・障害物
# --------------------------------------------------------------------------


def _document(waypoints: list[list[float]], **kwargs: Any) -> tuple[Document, ConnectorObject]:
    doc = Document()
    a = RectObject(id=doc.new_id(), x=0, y=0, width=100, height=60)
    b = RectObject(id=doc.new_id(), x=400, y=200, width=100, height=60)
    other = RectObject(id=doc.new_id(), x=200, y=300, width=80, height=80)
    conn = ConnectorObject(
        id=doc.new_id(),
        source_id=a.id,
        target_id=b.id,
        source_anchor="right",
        target_anchor="left",
        waypoints=waypoints,
        **kwargs,
    )
    for obj in (a, b, other, conn):
        doc.add_object(obj)
    return doc, conn


@pytest.mark.parametrize("routing", ["orthogonal", "straight"])
def test_unrelated_shapes_do_not_change_the_route(routing: str) -> None:
    doc, conn = _document([[250.0, 30.0], [250.0, 230.0]], routing=routing)
    before = rt.model_connector_route(doc, conn)
    other = doc.objects[2]
    other.x, other.y, other.width, other.height = 220.0, 0.0, 60.0, 260.0
    assert rt.model_connector_route(doc, conn) == before


def test_model_path_and_endpoints_use_waypoints() -> None:
    doc, conn = _document([[50.0, 200.0]])
    conn.source_anchor = "nearest"
    path = rt.model_connector_path(doc, conn)
    assert rt.model_connector_route(doc, conn) == path.points
    assert rt.connector_endpoints_from_model(doc, conn) == (path.points[0], path.points[-1])
    assert path.points[0] == (50, 60)  # 経由点に向いた下辺
    assert len(path.legs) == 2


# --------------------------------------------------------------------------
# 乱数の性質
# --------------------------------------------------------------------------

_ANCHORS = ["tl", "top", "tr", "left", "center", "right", "bl", "bottom", "br"] + ["nearest"] * 4


def _random_end(rnd: random.Random) -> tuple[Any, str, Point]:
    point = (rnd.randrange(0, 900, 10), rnd.randrange(0, 600, 10))
    kind = rnd.random()
    if kind < 0.1:
        return None, "center", point
    if kind < 0.2:
        line = LineObject(
            id=2,
            p1=[rnd.randrange(0, 900, 10), rnd.randrange(0, 600, 10)],
            p2=[rnd.randrange(0, 900, 10), rnd.randrange(0, 600, 10)],
        )
        return line, rnd.choice(["start", "center", "end", "nearest"]), point
    box = _rect(
        rnd.randrange(0, 900, 10),
        rnd.randrange(0, 600, 10),
        rnd.choice([0, 1, 60, 200]),
        rnd.choice([0, 40, 120]),
        rnd.choice([0, 0, 0, 30, 45, 90]),
    )
    return box, rnd.choice(_ANCHORS), point


def _random_waypoints(
    rnd: random.Random, ends: list[tuple[Any, str, Point]]
) -> list[tuple[float, float]]:
    result: list[tuple[float, float]] = []
    for _ in range(rnd.choice([1, 1, 2, 3, 5])):
        shape = rnd.choice(ends)[0]
        anchors = rt.anchor_set_for_object(shape)
        if anchors and rnd.random() < 0.25:  # 自分の箱の中・アンカーの真上
            result.append(anchors[rnd.choice(list(anchors))])
        elif result and rnd.random() < 0.1:
            result.append(result[-1])
        else:
            result.append((rnd.randrange(-50, 1000, 5), rnd.randrange(-50, 700, 5)))
    return result


def _distance_to_route(point: Point, route: list[Point]) -> float:
    best = math.inf
    for (x1, y1), (x2, y2) in zip(route, route[1:], strict=False):
        dx, dy = x2 - x1, y2 - y1
        length = dx * dx + dy * dy
        t = 0.0 if length == 0 else ((point[0] - x1) * dx + (point[1] - y1) * dy) / length
        t = min(max(t, 0.0), 1.0)
        best = min(best, math.dist(point, (x1 + t * dx, y1 + t * dy)))
    return best


@pytest.mark.parametrize("routing", ["orthogonal", "straight"])
def test_random_properties(routing: str) -> None:
    rnd = random.Random(11)
    for trial in range(600):
        ends = [_random_end(rnd), _random_end(rnd)]
        waypoints = _random_waypoints(rnd, ends)
        conn, path, sets = _solve(
            ends[0][0],
            ends[0][1],
            ends[1][0],
            ends[1][1],
            waypoints,
            points=(ends[0][2], ends[1][2]),
            routing=routing,
            arrow_size=rnd.choice([8.0, 12.0, 40.0]),
            stroke_width=rnd.choice([0.0, 2.0, 10.0]),
        )
        route = path.points
        context = (trial, ends, waypoints, route)
        assert len(route) >= 2, context
        source, target = rt.connector_ends(conn, *sets)
        assert (route[0], route[-1]) == (source.point, target.point), context
        for waypoint in waypoints:
            assert _distance_to_route(waypoint, route) < 1e-3, context
        if routing == "orthogonal":
            for p, q in zip(route, route[1:], strict=False):
                assert abs(p[0] - q[0]) < 1e-6 or abs(p[1] - q[1]) < 1e-6, context

        # 区間は len + 1 個で、i 番目は i 番目の点から次の点まで
        points = [route[0], *(tuple(map(float, w)) for w in waypoints), route[-1]]
        assert len(path.legs) == len(waypoints) + 1, context
        for i, leg in enumerate(path.legs):
            assert len(leg) >= 2, context
            assert math.dist(leg[0], points[i]) < 1e-3, context
            assert math.dist(leg[-1], points[i + 1]) < 1e-3, context
        if routing == "orthogonal":
            joined = simplify_polyline([p for leg in path.legs for p in leg])
            assert joined == route or len(joined) < 2, context


def test_all_corners_as_waypoints_keep_the_route() -> None:
    """自動経路の折れ点を全部経由点にしても形が変わらない（最初の 1 点で跳ばない土台）。"""
    rnd = random.Random(3)
    checked = 0
    sides = ["top", "left", "right", "bottom"]
    while checked < 300:
        a = _rect(rnd.randrange(0, 900, 10), rnd.randrange(0, 600, 10), 120, 80)
        b = _rect(rnd.randrange(0, 900, 10), rnd.randrange(0, 600, 10), 120, 80)
        if abs(a.x - b.x) < 180 and abs(a.y - b.y) < 140:
            continue
        anchors = rnd.choice(sides), rnd.choice(sides)
        _conn, auto, _sets = _solve(a, anchors[0], b, anchors[1], [])
        if len(auto.points) < 3:
            continue
        _conn, path, _sets = _solve(a, anchors[0], b, anchors[1], auto.points[1:-1])
        assert path.points == auto.points, (a, b, anchors)
        checked += 1


# --------------------------------------------------------------------------
# detached_waypoints
# --------------------------------------------------------------------------


@pytest.mark.parametrize("source,target", [(True, False), (False, True), (True, True)])
def test_detached_waypoints_keep_the_shape(source: bool, target: bool) -> None:
    waypoints = [(755.0, 896.0)]
    _conn, before, _sets = _solve(S, "top", T, "left", waypoints)
    kept = rt.detached_waypoints(before, waypoints, source=source, target=target)
    _conn, after, _sets = _solve(
        None if source else S,
        "top",
        None if target else T,
        "left",
        kept,
        points=(before.points[0], before.points[-1]),
    )
    assert after.points == before.points


def test_detached_waypoints_values() -> None:
    waypoints = [[755.0, 896.0]]
    _conn, path, _sets = _solve(S, "top", T, "left", waypoints)
    assert rt.detached_waypoints(path, waypoints, source=True, target=False) == [
        [535.0, 896.0],
        [755.0, 896.0],
    ]
    assert rt.detached_waypoints(path, waypoints, source=False, target=True) == [
        [755.0, 896.0],
        [755.0, 1056.0],
    ]
    unchanged = rt.detached_waypoints(path, waypoints, source=False, target=False)
    assert unchanged == waypoints and unchanged is not waypoints
    assert rt.detached_waypoints(path, [], source=True, target=True) == []


def test_detached_waypoints_skips_degenerate_end_legs() -> None:
    waypoints = [[535.0, 966.0], [755.0, 896.0], [830.0, 1056.0]]
    _conn, path, _sets = _solve(S, "top", T, "left", waypoints)
    assert rt.detached_waypoints(path, waypoints, source=True, target=True) == [
        [535.0, 966.0],
        [535.0, 896.0],
        [755.0, 896.0],
        [755.0, 1056.0],
        [830.0, 1056.0],
    ]


def test_backtrack_inside_a_leg_is_folded() -> None:
    """stub の先が通る線を越える候補は畳んで残す（残さないと、回転した自分の図形を貫く）。"""
    a = _rect(790, 340, 120, 80, 30)
    b = _rect(820, 460, 120, 80)
    _conn, path, _sets = _solve(a, "left", b, "top", [(855, 230)])
    x = 934.9615242270663
    expected = [(x, 230.0), (x, 457.6410161513775), (880.0, 457.6410161513775), (880.0, 460.0)]
    for drawn, point in zip(path.points[-4:], expected, strict=True):
        assert drawn == pytest.approx(point)
