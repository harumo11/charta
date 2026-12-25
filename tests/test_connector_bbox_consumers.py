"""コネクタの外接矩形（端点の矩形／経路全体）を使い分ける消費者を固定する。

経路の形は固定せず、性質（全点を含む・再 critique で消える・2 回目に動かない）で書く。
前提（経路が端点の矩形の外へ出る・所見が出る）は明示的に assert する。
"""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

import pytest

from app.agent import diagnose
from app.export.line_label import label_path, model_label_box, visual_bounding_box
from app.graphics.routing import (
    connector_endpoints_from_model,
    connector_route_bounding_box,
)


@pytest.fixture
def window(qapp: Any) -> Any:
    import shiboken6

    from app.ui.main_window import MainWindow

    w = MainWindow()
    w.resize(900, 700)
    w.show()
    yield w
    if shiboken6.isValid(w):
        w.close()


@pytest.fixture
def api(window: Any) -> Any:
    from app.agent.api import AgentAPI

    return AgentAPI(window)


def _connector(api: Any) -> Any:
    return next(o for o in api._document.objects if o.type == "connector")


def _rect(api: Any, x: float, y: float, w: float, h: float, **extra: Any) -> int:
    created = api.create_objects(
        items=[{"type": "rect", "x": x, "y": y, "width": w, "height": h, **extra}]
    )
    return created["created"][0]["id"]


def _detour_above(api: Any) -> Any:
    """両端固定のコネクタが、上に突き出た障害物を回ってアートボードの外へ出る図。"""
    _rect(api, 300.0, 5.0, 200.0, 500.0)
    api.connect_objects(items=[{"source_point": [100.0, 50.0], "target_point": [700.0, 50.0]}])
    conn = _connector(api)
    route = label_path(api._document, conn)
    assert min(p[1] for p in route) < 0.0, route
    return conn


def _findings(api: Any, conn_id: int, **kwargs: Any) -> list[dict[str, Any]]:
    result = api.critique(checks=["clipped", "offscreen"], **kwargs)
    return [f for f in result["findings"] if f["id"] == conn_id]


def _apply(api: Any, call: dict[str, Any]) -> None:
    assert getattr(api, call["tool"])(**call["arguments"])["ok"] is True


def test_visual_box_contains_the_whole_route(api: Any) -> None:
    conn = _detour_above(api)
    x, y, w, h = visual_bounding_box(api._document, conn)
    for px, py in label_path(api._document, conn):
        assert x - 1e-6 <= px <= x + w + 1e-6
        assert y - 1e-6 <= py <= y + h + 1e-6

    # 端点の矩形（y=50 の水平線）から離れた、回り込みの区間だけに掛かる領域。
    top = min(p[1] for p in label_path(api._document, conn))
    scene = api.get_scene(intersecting=[0.0, top - 1.0, 800.0, 3.0])
    assert conn.id in [o["id"] for o in scene["objects"]]


@pytest.mark.parametrize("async_", [False, True])
def test_unfixable_clipped_route_has_no_suggestion(api: Any, qapp: Any, async_: bool) -> None:
    """経路が障害物で決まり、端点を動かしても外へ出たままなら案を付けない。"""
    conn = _detour_above(api)
    if not async_:
        found = _findings(api, conn.id)
    else:
        job_id = api.critique(checks=["clipped"], async_=True)["job"]["job_id"]
        for _ in range(500):
            qapp.processEvents()
            job = api.get_job(job_id)
            if job["state"] != "running":
                break
            time.sleep(0.01)
        found = [f for f in job["result"]["findings"] if f["id"] == conn.id]
    assert [f["code"] for f in found] == ["clipped"]
    assert "corrected_call" not in found[0]


def test_fixable_clipped_route_suggestion_converges(api: Any) -> None:
    """経路ごと平行移動できる（端点がはみ出している）場合は、適用すると消える。"""
    api.connect_objects(items=[{"source_point": [-40.0, 50.0], "target_point": [300.0, 200.0]}])
    conn = _connector(api)
    found = _findings(api, conn.id)
    assert [f["code"] for f in found] == ["clipped"]
    call = found[0]["corrected_call"]
    assert call["tool"] == "move_objects"
    _apply(api, call)
    assert _findings(api, conn.id) == []


def test_offscreen_route_suggestion_converges(api: Any) -> None:
    api.connect_objects(items=[{"source_point": [-500.0, 50.0], "target_point": [-200.0, 200.0]}])
    conn = _connector(api)
    found = _findings(api, conn.id)
    assert [f["code"] for f in found] == ["offscreen"]
    _apply(api, found[0]["corrected_call"])
    assert _findings(api, conn.id) == []


def test_label_suggestion_survives_for_a_connected_connector(api: Any) -> None:
    a = _rect(api, 100.0, 5.0, 100.0, 60.0)
    b = _rect(api, 400.0, 5.0, 100.0, 60.0)
    api.connect_objects(
        items=[
            {
                "source_id": a,
                "target_id": b,
                "source_anchor": "top",
                "target_anchor": "top",
                "label": "feedback",
            }
        ]
    )
    conn = _connector(api)
    # 線はアートボード内に置き、ラベルだけを上へはみ出させる。
    for rect_id in (a, b):
        api.update_objects(items=[{"id": rect_id, "y": 40.0}])
    api.update_objects(items=[{"id": conn.id, "label_offset": [0.0, -30.0]}])
    box = model_label_box(api._document, conn)
    assert box is not None and box[1] < 0.0, box
    assert connector_route_bounding_box(api._document, conn)[1] >= 0.0
    found = [f for f in _findings(api, conn.id) if f.get("part") == "label"]
    assert [f["code"] for f in found] == ["clipped"]
    call = found[0]["corrected_call"]
    assert call["tool"] == "update_objects"
    _apply(api, call)
    assert [f for f in _findings(api, conn.id) if f.get("part") == "label"] == []


def test_move_to_matches_the_returned_bbox(api: Any) -> None:
    conn = _detour_above(api)
    moved = api.move_objects(items=[{"id": conn.id, "to": [120.0, 400.0]}])["moved"]
    assert moved[0]["bbox"][:2] == pytest.approx([120.0, 400.0])
    assert api.get_scene(ids=[conn.id])["objects"][0]["bbox"] == pytest.approx(moved[0]["bbox"])
    assert api.move_objects(items=[{"id": conn.id, "to": [120.0, 400.0]}])["moved"] == []


def test_group_x_converges_in_one_write(api: Any, window: Any) -> None:
    """グループ外の障害物で経路が回り込んでも、X は 1 回で書いた値になる。"""
    a = _rect(api, 300.0, 100.0, 100.0, 60.0)
    b = _rect(api, 300.0, 300.0, 100.0, 60.0)
    api.connect_objects(
        items=[{"source_id": a, "target_id": b, "source_anchor": "left", "target_anchor": "left"}]
    )
    conn = _connector(api)
    api.order_objects(ids=[a, b, conn.id], action="group")
    _rect(api, 240.0, 190.0, 100.0, 60.0)

    ends = connector_endpoints_from_model(api._document, conn)
    assert min(p[0] for p in label_path(api._document, conn)) < min(p[0] for p in ends)

    api.set_selection([a, b, conn.id])
    panel = window.property_panel

    panel.field_widget_for("x").setValue(240.0)
    shown = panel.field_widget_for("x").value()
    position = (api._document.object_by_id(a).x, api._document.object_by_id(b).x)
    panel.field_widget_for("x").setValue(240.0)

    assert shown == pytest.approx(240.0)
    assert panel.field_widget_for("x").value() == pytest.approx(240.0)
    assert (api._document.object_by_id(a).x, api._document.object_by_id(b).x) == position


def test_route_box_is_only_solved_for_bounds_checks(api: Any) -> None:
    conn = _detour_above(api)
    snapshot = diagnose.build_snapshot(api._document, ("overlap",))
    assert next(o for o in snapshot.objects if o.id == conn.id).route_box is None


def test_anchor_note_is_identical_in_all_three_places() -> None:
    """スキーマ・メソッド仕様・MCP ブリッジの説明が同じ文面（折り返しの空白は無視）。"""
    from app.agent.methods import METHOD_SPECS
    from app.agent.schema import _ORTHOGONAL_ANCHOR_NOTE

    def squash(text: str) -> str:
        return "".join(text.split()).replace("`", "").rstrip("。")

    note = squash(_ORTHOGONAL_ANCHOR_NOTE)
    bridge = Path(__file__).parents[1] / "tools" / "charta_mcp.py"
    assert note in squash(bridge.read_text(encoding="utf-8"))
    assert note in [squash(n) for n in METHOD_SPECS["connect_objects"].notes]


def test_attached_suggestions_converge_beside_an_obstacle(api: Any) -> None:
    """障害物を避ける経路でも、案があれば適用して消える（高さを変えた掃引）。"""
    _rect(api, 300.0, 5.0, 200.0, 80.0)
    attached = 0
    for y in (20.0, 30.0, 40.0, 44.0, 46.0, 50.0):
        api.connect_objects(items=[{"source_point": [100.0, y], "target_point": [700.0, y]}])
        conn = api._document.objects[-1]
        for finding in _findings(api, conn.id):
            if "corrected_call" in finding:
                attached += 1
                _apply(api, finding["corrected_call"])
                assert _findings(api, conn.id) == [], y
        api.delete_objects(ids=[conn.id])
    assert attached > 0


# --------------------------------------------------------------------------
# 1 回の呼び出しでは、コネクタ 1 本の経路を 1 回だけ解く
# --------------------------------------------------------------------------


def _fan(api: Any) -> list[Any]:
    """接続先を持つラベル付きコネクタが、nearest と辺指定の両方を含む図。"""
    a = _rect(api, 100.0, 100.0, 120.0, 60.0)
    b = _rect(api, 500.0, 300.0, 120.0, 60.0)
    c = _rect(api, 100.0, 500.0, 120.0, 60.0)
    _rect(api, 300.0, 190.0, 80.0, 60.0)
    api.connect_objects(
        items=[
            {"source_id": a, "target_id": b, "label": "yes"},
            {"source_id": c, "target_id": b, "label": "no"},
            {"source_id": a, "target_id": c, "source_anchor": "left", "target_anchor": "left"},
        ]
    )
    return [o for o in api._document.objects if o.type == "connector"]


@pytest.mark.parametrize(
    "call",
    [
        lambda api: api.get_scene(),
        lambda api: api.get_scene(detail="full", intersecting=[0.0, 0.0, 900.0, 700.0]),
        lambda api: api.critique(),
    ],
    ids=["summary", "full_intersecting", "critique"],
)
def test_each_route_is_solved_once_per_call(
    api: Any, monkeypatch: pytest.MonkeyPatch, call: Any
) -> None:
    from app.graphics import routing

    connectors = _fan(api)
    diagnose.invalidate_cache()
    solved: list[int] = []

    def wrap(original: Any) -> Any:
        def counting(conn: Any, *args: Any, **kwargs: Any) -> Any:
            solved.append(conn.id)
            return original(conn, *args, **kwargs)

        return counting

    # モデルからの解決はこの 2 つを通る（画面側の item が持つ参照は数えない）。
    for name in ("connector_route", "connector_ends"):
        monkeypatch.setattr(routing, name, wrap(getattr(routing, name)))
    assert call(api)["ok"] is True
    assert sorted(solved) == sorted(c.id for c in connectors)


def test_shared_route_gives_the_same_geometry_as_the_model(api: Any) -> None:
    """持ち回る経路から作る矩形・端点・ラベルの箱は、個別に解いた値と同じ。"""
    from app.export.line_label import (
        RouteMemo,
        memo_bounding_box,
        memo_connector_endpoints,
        memo_route_bounding_box,
    )
    from app.graphics.routing import resolved_bounding_box

    document = api._document
    routes: RouteMemo = {}
    fan = _fan(api)
    a, b = fan[0].source_id, fan[0].target_id
    turned = _rect(api, 650.0, 100.0, 100.0, 50.0, rotation=30.0)
    line = api.create_objects(items=[{"type": "line", "p1": [300.0, 600.0], "p2": [700.0, 620.0]}])
    api.connect_objects(
        items=[
            {"source_id": a, "target_id": b, "routing": "straight"},
            {"source_id": turned, "target_point": [800.0, 500.0]},
            {"source_id": a, "target_id": line["created"][0]["id"]},
            {"source_point": [50.0, 650.0], "target_id": turned, "target_anchor": "left"},
        ]
    )
    connectors = [o for o in document.objects if o.type == "connector"]
    assert len(connectors) == len(fan) + 4
    for conn in connectors:
        assert memo_bounding_box(document, conn, routes) == resolved_bounding_box(document, conn)
        assert memo_connector_endpoints(document, conn, routes) == connector_endpoints_from_model(
            document, conn
        )
        assert memo_route_bounding_box(document, conn, routes) == connector_route_bounding_box(
            document, conn
        )
        assert model_label_box(document, conn, routes) == model_label_box(document, conn)
