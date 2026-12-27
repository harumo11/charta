"""`app/graphics/waypoint_edit.py`（経由点の画面操作の幾何）。"""

from __future__ import annotations

import math
import random

import pytest

from app.graphics import waypoint_edit as we
from app.graphics.routing import model_connector_path
from app.model.document import Document
from app.model.objects import new_object


def _on(route, a, b) -> bool:
    mx, my = (a[0] + b[0]) / 2, (a[1] + b[1]) / 2
    return any(
        min(p[0], q[0]) - 0.01 <= mx <= max(p[0], q[0]) + 0.01
        and min(p[1], q[1]) - 0.01 <= my <= max(p[1], q[1]) + 0.01
        for p, q in zip(route, route[1:], strict=False)
    )


def test_vertices_keep_every_waypoint_index() -> None:
    legs = [
        [(0.0, 0.0), (50.0, 0.0), (100.0, 0.0)],
        [(100.0, 0.0), (100.0, 0.0)],  # 直前と同じ点（飛ばした区間）
        [(100.0, 0.0), (100.0, 80.0)],
        [(100.0, 80.0), (100.0, 80.0)],
    ]
    vertices = we.route_vertices(legs)
    assert vertices == [((0.0, 0.0), ()), ((100.0, 0.0), (0, 1)), ((100.0, 80.0), (2,))]
    assert we.straight_runs(vertices) == [we.Run(0, 1, True), we.Run(1, 2, False)]


def test_runs_split_at_a_backtrack() -> None:
    vertices = [((0.0, 0.0), ()), ((100.0, 0.0), (0,)), ((40.0, 0.0), ())]
    assert [(r.first, r.last) for r in we.straight_runs(vertices)] == [(0, 1), (1, 2)]


def test_shift_of_a_single_segment_insets_both_ends() -> None:
    vertices = [((0.0, 0.0), ()), ((200.0, 0.0), ())]
    points, old, grabbed = we.shift_run(vertices, we.Run(0, 1, True), 30.0, 24.0)
    assert points == [(24.0, 30.0), (176.0, 30.0)]
    assert old == [False, False]
    assert grabbed == ((24.0, 30.0), (176.0, 30.0))
    short = [((0.0, 0.0), ()), ((40.0, 0.0), ())]
    assert we.shift_run(short, we.Run(0, 1, True), 5.0, 24.0)[0] == [(10.0, 5.0), (30.0, 5.0)]


def test_shift_keeps_duplicated_and_endpoint_waypoints() -> None:
    vertices = [((0.0, 0.0), (0,)), ((100.0, 0.0), (1, 2)), ((100.0, 90.0), (3,))]
    points, old, _ = we.shift_run(vertices, we.Run(0, 1, True), -10.0, 24.0)
    assert points == [(0.0, 0.0), (24.0, -10.0), (100.0, -10.0), (100.0, -10.0), (100.0, 90.0)]
    assert old == [True, False, True, True, True]


def test_prune_never_drops_old_points_and_keeps_one() -> None:
    def solve(points):
        return [(0.0, 0.0), (1.0, 1.0)]  # どの点を外しても同じ経路

    points = [(1.0, 0.0), (2.0, 0.0), (3.0, 0.0)]
    assert we.prune(solve, points, [False, True, False], [(0.0, 0.0)]) == [(2.0, 0.0)]
    assert len(we.prune(solve, points, [False] * 3, [(0.0, 0.0)])) == 1


@pytest.mark.parametrize(
    "points, box, expected",
    [
        ([(0, 0), (100, 0)], None, ((0, 0), (100, 0))),
        ([(0, 0), (100, 0)], (40, -5, 20, 10), ((0, 0), (40, 0))),
        ([(0, 0), (100, 0)], (10, -5, 20, 10), ((30, 0), (100, 0))),
        ([(0, 0), (100, 0)], (40, 5, 20, 10), ((0, 0), (100, 0))),
        ([(0, 0), (100, 0)], (-10, -5, 200, 10), None),
        ([(5, 5), (5, 5)], None, None),
    ],
)
def test_longest_clear_run(points, box, expected) -> None:
    got = we.longest_clear_run(points, box)
    if expected is None:
        assert got is None
    else:
        assert [v for p in got for v in p] == pytest.approx([v for p in expected for v in p])


def test_random_shift_and_prune_with_the_real_solver() -> None:
    """ずらす → 落とす。前からの経由点の数は保ち、落とす前後で経路は同じ。"""
    rng = random.Random(1)
    total = shaped = 0
    for _ in range(300):
        doc = Document()

        def box(doc=doc):
            obj = new_object(
                "rect",
                doc.new_id(),
                x=rng.uniform(0, 900),
                y=rng.uniform(0, 600),
                width=rng.uniform(40, 200),
                height=rng.uniform(30, 120),
            )
            doc.objects.append(obj)
            return obj

        a, b = box(), box()
        for _ in range(rng.randint(0, 5)):
            box()
        anchors = ["nearest", "top", "bottom", "left", "right", "center"]
        conn = new_object(
            "connector",
            doc.new_id(),
            source_id=a.id,
            target_id=b.id,
            source_anchor=rng.choice(anchors),
            target_anchor=rng.choice(anchors),
        )
        doc.objects.append(conn)
        if rng.random() < 0.4:
            conn.waypoints = [
                [rng.uniform(0, 900), rng.uniform(0, 600)] for _ in range(rng.randint(1, 3))
            ]

        def solve(points, conn=conn, doc=doc):
            saved = conn.waypoints
            conn.waypoints = [list(p) for p in points]
            try:
                return model_connector_path(doc, conn).points
            finally:
                conn.waypoints = saved

        vertices = we.route_vertices(model_connector_path(doc, conn).legs)
        indices = [i for _, ix in vertices for i in ix]
        assert indices == list(range(len(conn.waypoints)))
        runs = we.straight_runs(vertices)
        if not runs:
            continue
        delta = rng.choice([-1, 1]) * rng.uniform(3, 150)
        points, old, grabbed = we.shift_run(vertices, rng.choice(runs), delta, 24.0)
        assert sum(old) == len(conn.waypoints)
        route = solve(points)
        total += 1
        shaped += _on(route, *grabbed)
        kept = we.prune(solve, points, old, grabbed)
        assert we.same_route(solve(kept), route)
        assert len(kept) >= max(1, len(conn.waypoints))
        assert all(math.isfinite(v) for p in kept for v in p)
    # ずらした直線がそのまま経路になる割合（実測 0.97 前後）。
    assert total > 250 and shaped / total > 0.93
