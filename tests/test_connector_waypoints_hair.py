"""端のすぐそばの経由点と、表示桁へ丸めた移動量（経路・複数選択パネル）。"""

from __future__ import annotations

from typing import Any

import pytest

from app.commands.commands import AddObjectCommand
from app.graphics import routing as rt
from app.model.objects import ConnectorObject, RectObject
from app.ui.main_window import MainWindow

Point = tuple[float, float]

SOURCE = RectObject(id=1, x=100, y=100, width=120, height=60)  # 中心 (160, 130)
TARGET = RectObject(id=2, x=500, y=300, width=121, height=71)  # 中心 (560.5, 335.5)
NEAR_START = (160.0, 130.4)
NEAR_END = (560.0, 335.0)


def _path(waypoints: list[Point], **kwargs: Any) -> rt.ConnectorPath:
    conn = ConnectorObject(id=9, waypoints=[[x, y] for x, y in waypoints], **kwargs)
    sets = rt.anchor_set_for_object(SOURCE), rt.anchor_set_for_object(TARGET)
    return rt.connector_path(conn, *sets, [])


@pytest.mark.parametrize(
    "waypoints",
    [
        [NEAR_END],
        [(160.0, 250.0), NEAR_END],
        [NEAR_START],
        [NEAR_START, NEAR_END],
        [NEAR_START, (300.0, 250.0)],
    ],
)
def test_waypoint_next_to_an_undirected_end_is_skipped(waypoints: list[Point]) -> None:
    ends = {"source_anchor": "center", "target_anchor": "center"}
    real = [w for w in waypoints if w not in (NEAR_START, NEAR_END)]
    path = _path(waypoints, **ends)
    assert path.points == _path(real, **ends).points
    assert len(path.legs) == len(waypoints) + 1
    for index, waypoint in enumerate(waypoints):
        if waypoint in (NEAR_START, NEAR_END) and len(set(path.legs[index])) == 1:
            # 始端のそばで飛ばした点の区間は、経路の上（始端）に置く。画面のハンドルは区間の端を
            # 経路の頂点として読むので、[w, w] だと最初の直線が 1px 未満だけ斜めになる。
            assert waypoint == NEAR_START
            assert path.legs[index] == [path.points[0], path.points[0]]
    # 区間 i の折れ点は、経由点の i 番目に挿入すれば同じ線になる（中点ドラッグ・焼き込み）。
    baked = list(waypoints)
    for index in range(len(path.legs) - 1, -1, -1):
        leg = path.legs[index]
        if any(p != leg[0] for p in leg):
            baked[index:index] = leg[1:-1]
    assert _path(baked, **ends).points == path.points


def test_fixed_point_end_keeps_the_arrow_direction() -> None:
    conn = ConnectorObject(id=9, target_point=[400.5, 300], waypoints=[[400.0, 300.0]])
    points = rt.connector_path(conn, None, None, []).points
    conn.waypoints = []
    assert points == rt.connector_path(conn, None, None, []).points


def test_waypoint_farther_than_one_pixel_from_the_end_is_used() -> None:
    ends = {"source_anchor": "center", "target_anchor": "center"}
    waypoint = (559.0, 334.5)
    leg = _path([waypoint], **ends).legs[0]
    assert leg[0] != waypoint and leg[-1] == waypoint


@pytest.fixture
def window(qapp: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Any) -> Any:
    monkeypatch.setenv("CHARTA_CONFIG_DIR", str(tmp_path))
    win = MainWindow()
    yield win
    win.undo_stack.setClean()
    win.close()


def _push(window: Any, obj: Any) -> Any:
    window.undo_stack.push(AddObjectCommand(window.scene.document, obj))
    return obj


@pytest.mark.parametrize("key", ["x", "y"])
def test_multi_step_carries_waypoints_by_the_amount_the_figures_moved(
    window: Any, key: str
) -> None:
    doc = window.scene.document
    a = _push(window, RectObject(id=doc.new_id(), x=0, y=0, width=100, height=60))
    b = _push(window, RectObject(id=doc.new_id(), x=500, y=500, width=100, height=60))
    # 端数が同じなので、▲ 1 回で両方とも 1px 未満の同じ量だけ動く。
    setattr(a, key, 100.3456)
    setattr(b, key, 600.3456)
    conn = _push(
        window,
        ConnectorObject(
            id=doc.new_id(), source_id=a.id, target_id=b.id, waypoints=[[300.0, 300.0]]
        ),
    )
    window.scene.rebuild()
    window.scene.select_exactly([a, b])
    axis = 0 if key == "x" else 1
    start, index = getattr(a, key), window.undo_stack.index()
    spin = window.property_panel.field_widget_for(key)

    spin.stepUp()
    moved = getattr(a, key) - start
    assert moved != pytest.approx(1.0, abs=1e-3)
    assert conn.waypoints[0][axis] - 300.0 == pytest.approx(moved, abs=1e-9)

    spin.stepUp()
    assert conn.waypoints[0][axis] - 300.0 == pytest.approx(getattr(a, key) - start, abs=1e-9)
    assert window.undo_stack.index() == index + 1
    window.undo_stack.undo()
    assert conn.waypoints == [[300.0, 300.0]] and getattr(a, key) == start


@pytest.mark.parametrize("waypoints", [[NEAR_START], [NEAR_START, (300.0, 250.0)], [NEAR_END]])
def test_handle_vertices_stay_on_the_route_when_a_waypoint_is_skipped(
    waypoints: list[Point],
) -> None:
    """画面のハンドルが読む頂点（`route_vertices`）は、飛ばした点があっても経路の上にある。

    飛ばした点の区間を `[w, w]` にすると、最初の頂点が経路から 1px 未満ずれ、最初の直線と
    その中点のハンドルが斜めにずれた。
    """
    from app.graphics.waypoint_edit import route_vertices

    path = _path(waypoints, source_anchor="center", target_anchor="center")
    vertices = [p for p, _ in route_vertices(path.legs)]
    assert vertices[0] == path.points[0]
    assert vertices[-1] == path.points[-1]
    for p in vertices:
        assert any(
            min(a[0], b[0]) - 1e-9 <= p[0] <= max(a[0], b[0]) + 1e-9
            and min(a[1], b[1]) - 1e-9 <= p[1] <= max(a[1], b[1]) + 1e-9
            for a, b in zip(path.points, path.points[1:], strict=False)
        )
