"""経由点（コネクタの waypoints）のエージェント API・検証・診断・説明文。"""

from __future__ import annotations

import random
import re
from pathlib import Path

import pytest

pytest.importorskip("PySide6.QtWidgets")

from PySide6.QtWidgets import QApplication

from app.agent import diagnose, methods, schema
from app.agent.api import AgentAPI
from app.agent.validate import AgentError, validate_values
from app.graphics import boxes as bx
from app.graphics.routing import model_connector_route
from app.model.objects import MAX_WAYPOINTS
from app.ui.main_window import MainWindow

W = [[755.0, 896.0]]


@pytest.fixture
def window(qapp):
    win = MainWindow()
    yield win
    win.close()
    win.deleteLater()


@pytest.fixture
def api(window):
    return AgentAPI(window)


def _rect(ref, x, y, w=100, h=60):
    return {"type": "rect", "ref": ref, "x": x, "y": y, "width": w, "height": h}


def _linked(api, waypoints=None, **conn):
    """A(100,100) と B(500,400) と、経由点つきのコネクタ。(a, b, c) の id。"""
    spec = {"source_ref": "A", "target_ref": "B", **conn}
    spec["waypoints"] = [[320.0, 300.0]] if waypoints is None else waypoints
    result = api.create_objects([_rect("A", 100, 100), _rect("B", 500, 400)], connections=[spec])
    return result["refs"]["A"], result["refs"]["B"], result["connectors"][0]["id"]


def _obj(api, oid):
    return api._document.object_by_id(oid)


def _send(api, call):
    return getattr(api, call["tool"])(**call["arguments"])


def _errors(excinfo):
    return excinfo.value.to_dict()["errors"]


# ---------------------------------------------------------------- 検証


@pytest.mark.parametrize(
    ("value", "fixed"),
    [
        ([755, 600], [[755.0, 600.0]]),
        ({"x": 755, "y": 600}, [[755.0, 600.0]]),
        ([{"x": 755, "y": 600}], [[755.0, 600.0]]),
        (None, []),
    ],
)
def test_malformed_value_gets_a_working_corrected_call(api, value, fixed):
    _a, _b, cid = _linked(api)
    with pytest.raises(AgentError) as excinfo:
        api.update_objects([{"id": cid, "waypoints": value}])
    (error,) = _errors(excinfo)
    assert error["code"] == "type_mismatch"
    assert error["suggestion"] == fixed
    assert _send(api, error["corrected_call"])["ok"]
    assert _obj(api, cid).waypoints == fixed


@pytest.mark.parametrize(
    "value",
    [
        5,
        "755,600",
        [[float("nan"), 0]],
        [[1, 2, 3]],
        [["1", "2"]],
        [[10**400, 0]],
        [10**400, 0],
        [[True, 1]],
    ],
)
def test_unrepairable_value_has_no_suggestion(api, value):
    _a, _b, cid = _linked(api)
    with pytest.raises(AgentError) as excinfo:
        api.update_objects([{"id": cid, "waypoints": value}])
    (error,) = _errors(excinfo)
    assert error["code"] == "type_mismatch"
    assert "suggestion" not in error and "corrected_call" not in error


@pytest.mark.parametrize(
    ("type_name", "key", "value"),
    [
        ("rect", "x", 10**400),
        ("rect", "corner_radius", 10**400),
        ("connector", "source_id", 10**400),
        ("line", "p1", [10**400, 0]),
        ("image", "crop", [10**400, 0, 1, 1]),
        ("connector", "label_offset", 10**400),
    ],
)
def test_huge_numbers_are_errors_not_exceptions(type_name, key, value):
    _values, errors = validate_values(type_name, {key: value})
    assert errors


def test_too_many_points(api):
    _a, _b, cid = _linked(api)
    with pytest.raises(AgentError) as excinfo:
        api.update_objects([{"id": cid, "waypoints": [[i, i] for i in range(33)]}])
    (error,) = _errors(excinfo)
    assert (error["code"], error["maximum"]) == ("too_many_items", MAX_WAYPOINTS)
    api.update_objects([{"id": cid, "waypoints": [[i, i] for i in range(32)]}])
    assert len(_obj(api, cid).waypoints) == 32


@pytest.mark.parametrize(
    ("alias", "code"),
    [
        ("points", "key_not_on_type"),
        ("via", "unknown_key"),
        ("path", "unknown_key"),
        ("vertices", "unknown_key"),
        ("bends", "unknown_key"),
        ("bend_points", "unknown_key"),
        ("control_points", "unknown_key"),
        ("waypoint", "unknown_key"),
    ],
)
def test_alias_points_to_waypoints(api, alias, code):
    _a, _b, cid = _linked(api)
    with pytest.raises(AgentError) as excinfo:
        api.update_objects([{"id": cid, alias: [[10, 20]]}])
    (error,) = _errors(excinfo)
    assert (error["code"], error["suggestion"]) == (code, "waypoints")
    assert _send(api, error["corrected_call"])["ok"]
    assert _obj(api, cid).waypoints == [[10.0, 20.0]]


def test_alias_without_id_only_suggests(api):
    with pytest.raises(AgentError) as excinfo:
        api.create_objects([], connections=[{"source_point": [0, 0], "via": [[1, 1]]}])
    (error,) = _errors(excinfo)
    assert error["suggestion"] == "waypoints" and "corrected_call" not in error


@pytest.mark.parametrize(("type_name", "head"), [("line", "none"), ("arrow", "triangle")])
def test_line_with_waypoints_is_redirected_to_connector(api, type_name, head):
    with pytest.raises(AgentError) as excinfo:
        api.create_objects(
            [
                {
                    "type": type_name,
                    "p1": [0, 0],
                    "p2": [200, 200],
                    "waypoints": [[200, 0]],
                    "stroke": "#ff0000",
                }
            ]
        )
    (error,) = _errors(excinfo)
    assert error["code"] == "key_not_on_type"
    result = _send(api, error["corrected_call"])
    conn = _obj(api, result["connectors"][0]["id"])
    assert (conn.arrow_end, conn.stroke, conn.waypoints) == (head, "#ff0000", [[200.0, 0.0]])
    assert result["connectors"][0]["route"] == [[0.0, 0.0], [200.0, 0.0], [200.0, 200.0]]


def test_existing_line_with_waypoints_gets_no_corrected_call(api):
    oid = api.create_objects([{"type": "line", "p1": [0, 0], "p2": [9, 9]}])["created"][0]["id"]
    with pytest.raises(AgentError) as excinfo:
        api.update_objects([{"id": oid, "p1": [0, 0], "p2": [9, 9], "waypoints": [[1, 1]]}])
    (error,) = _errors(excinfo)
    assert "corrected_call" not in error


# ---------------------------------------------------------------- 読み取り


def test_readbacks(api):
    _a, _b, cid = _linked(api)
    plain = api.connect_objects([{"source_point": [0, 0], "target_point": [50, 50]}])
    other = plain["created"][0]["id"]
    assert plain["created"][0]["route"][0] == [0.0, 0.0]

    def entry(result, oid):
        return next(o for o in result["objects"] if o["id"] == oid)

    summary = api.get_scene()
    assert entry(summary, cid)["waypoints"] == [[320.0, 300.0]]
    assert "waypoints" not in entry(summary, other)

    full = api.get_scene(detail="full")
    assert entry(full, cid)["properties"]["waypoints"] == [[320.0, 300.0]]
    assert entry(full, other)["properties"]["waypoints"] == []
    route = [list(p) for p in model_connector_route(api._document, _obj(api, cid))]
    assert entry(full, cid)["route"] == route

    api.update_objects([{"id": cid, "waypoints": [[i * 10, 300] for i in range(6)]}])
    lines = api.get_scene(format="outline")["outline"].splitlines()
    assert any("via=[(0,300), (10,300), (20,300), (30,300), …]" in line for line in lines)
    assert sum("via=" in line for line in lines) == 1
    assert api.describe_state()["limits"]["connector_waypoints_max"] == MAX_WAYPOINTS


def test_each_route_is_solved_once_per_call(api, monkeypatch):
    from app.graphics import routing

    _linked(api)
    calls = []
    original = routing.connector_route
    monkeypatch.setattr(
        routing, "connector_route", lambda *a, **k: calls.append(1) or original(*a, **k)
    )
    api.get_scene(detail="full")
    assert len(calls) == 1


def test_rebinding_keeps_waypoints_and_says_so(api):
    a, _b, cid = _linked(api)
    other = api.create_objects([_rect("C", 900, 100)])["refs"]["C"]
    for change in (
        {"target_id": other},
        {"source_anchor": "top"},
        {"routing": "straight"},
    ):
        result = api.update_objects([{"id": cid, **change}])
        assert result["updated"][0]["waypoints"] == [[320.0, 300.0]]
    api.delete_objects([a])
    assert [320.0, 300.0] in _obj(api, cid).waypoints


def test_empty_list_restores_the_automatic_route(api):
    _a, _b, cid = _linked(api, waypoints=[])
    auto = model_connector_route(api._document, _obj(api, cid))
    api.update_objects([{"id": cid, "waypoints": [[50, 700]]}])
    assert model_connector_route(api._document, _obj(api, cid)) != auto
    api.update_objects([{"id": cid, "waypoints": []}])
    assert model_connector_route(api._document, _obj(api, cid)) == auto


def test_created_arrow_has_a_head(api):
    oid = api.create_objects([{"type": "arrow", "p1": [0, 0], "p2": [9, 9]}])["created"][0]["id"]
    assert _obj(api, oid).arrow_end == "triangle"
    for type_name, head in (("arrow", "triangle"), ("line", "none")):
        props = api.describe_schema(type_name)["object_types"][type_name]["properties"]
        assert next(p for p in props if p["key"] == "arrow_end")["default"] == head


# ---------------------------------------------------------------- 平行移動


def _window_route(window, cid):
    """画面の item が自分で引き直した経路（強制の bind はしない）。"""
    QApplication.processEvents()
    item = window.scene.item_for(_obj(AgentAPI(window), cid))
    return [(p.x(), p.y()) if hasattr(p, "x") else tuple(p) for p in item._points]


def test_moving_both_ends_carries_waypoints(api, window):
    a, b, cid = _linked(api)
    before = model_connector_route(api._document, _obj(api, cid))
    count = window.undo_stack.index()
    result = api.move_objects([{"id": a, "dx": 40, "dy": 30}, {"id": b, "dx": 40, "dy": 30}])
    assert result["carried"] == [cid] and "waypoints_left" not in result
    assert _obj(api, cid).waypoints == [[360.0, 330.0]]
    after = model_connector_route(api._document, _obj(api, cid))
    assert after == [(x + 40, y + 30) for x, y in before]
    assert window.undo_stack.index() == count + 1
    window.undo_stack.undo()
    assert _obj(api, cid).waypoints == [[320.0, 300.0]]
    window.undo_stack.redo()
    assert _obj(api, cid).waypoints == [[360.0, 330.0]]


@pytest.mark.parametrize("second", [None, (10, 0)])
def test_moving_unequally_leaves_waypoints(api, second):
    a, b, cid = _linked(api)
    items = [{"id": a, "dx": 40, "dy": 0}]
    if second:
        items.append({"id": b, "dx": second[0], "dy": second[1]})
    result = api.move_objects(items)
    assert result["waypoints_left"] == [cid] and "carried" not in result
    assert _obj(api, cid).waypoints == [[320.0, 300.0]]


def test_locked_connector_is_reported_as_left(api):
    a, b, cid = _linked(api)
    api.update_objects([{"id": cid, "locked": True}])
    result = api.move_objects([{"id": a, "dx": 5, "dy": 0}, {"id": b, "dx": 5, "dy": 0}])
    assert result["waypoints_left"] == [cid]
    assert _obj(api, cid).waypoints == [[320.0, 300.0]]


def test_connector_listed_in_items_moves_once(api):
    a, b, cid = _linked(api)
    result = api.move_objects([{"id": i, "dx": 10, "dy": 0} for i in (a, b, cid)])
    assert _obj(api, cid).waypoints == [[330.0, 300.0]]
    assert "carried" not in result and "waypoints_left" not in result
    # 差分 0 で挙げたコネクタは運ばない（対象に入っている）。
    api.move_objects([{"id": cid, "dx": 0, "dy": 0}, {"id": a, "dx": 5, "dy": 0}])
    assert _obj(api, cid).waypoints == [[330.0, 300.0]]


def test_dx_on_connected_connector_moves_only_waypoints(api):
    _a, _b, cid = _linked(api)
    api.move_objects([{"id": cid, "dx": 0, "dy": 25}])
    assert _obj(api, cid).waypoints == [[320.0, 325.0]]


@pytest.mark.parametrize("placement", [{"to": [0, 0]}, {"relative": {"to": None, "side": "below"}}])
def test_placing_a_bound_waypoint_connector_is_refused(api, window, placement):
    a, _b, cid = _linked(api)
    if "relative" in placement:
        placement = {"relative": {"to": a, "side": "below"}}
    count = window.undo_stack.index()
    with pytest.raises(AgentError) as excinfo:
        api.move_objects([{"id": a, "dx": 9, "dy": 0}, {"id": cid, **placement}])
    assert excinfo.value.code == "invalid_value"
    assert window.undo_stack.index() == count
    assert _send(api, excinfo.value.to_dict()["corrected_call"])["ok"]
    api.update_objects([{"id": cid, "locked": True}])
    with pytest.raises(AgentError) as excinfo:
        api.move_objects([{"id": cid, **placement}])
    assert "corrected_call" not in excinfo.value.to_dict()


def test_placing_fixed_and_plain_connectors_still_works(api):
    _a, _b, plain = _linked(api, waypoints=[])
    assert api.move_objects([{"id": plain, "to": [0, 0]}])["ok"]
    made = api.connect_objects(
        [{"source_point": [10, 10], "target_point": [50, 50], "waypoints": [[50, 10]]}]
    )
    cid = made["created"][0]["id"]
    api.move_objects([{"id": cid, "to": [110, 10]}])
    assert _obj(api, cid).waypoints == [[150.0, 10.0]]


@pytest.mark.parametrize("call", ["update", "arrange", "layout"])
def test_other_moves_report_left_waypoints(api, call):
    a, b, cid = _linked(api)
    free = api.create_objects([_rect("F", 900, 700)])["refs"]["F"]
    if call == "update":
        assert "waypoints_left" not in api.update_objects([{"id": free, "x": 1}])
        assert "waypoints_left" not in api.update_objects([{"id": a, "fill": "#000000"}])
        result = api.update_objects([{"id": a, "x": 140}, {"id": b, "x": 540}])
    elif call == "arrange":
        result = api.arrange_objects([a, b], "left")
    else:
        result = api.layout_objects([a, b], gap=300)
    assert result["waypoints_left"] == [cid]
    assert _obj(api, cid).waypoints == [[320.0, 300.0]]


def test_arrange_that_carries_does_not_report(api):
    a, b, cid = _linked(api)
    ref = api.create_objects([_rect("R", 900, 700)])["refs"]["R"]
    api.update_objects([{"id": b, "x": 100}])
    result = api.arrange_objects([a, b], "left", relative_to=ref)
    assert "waypoints_left" not in result
    assert _obj(api, cid).waypoints == [[1120.0, 300.0]]


def test_duplicate_shifts_waypoints(api):
    a, b, cid = _linked(api)
    made = api.duplicate_objects([a, b, cid])["created"]
    assert _obj(api, made[2]["id"]).waypoints == [[340.0, 320.0]]


def test_screen_matches_model_after_moves(api, window):
    rng = random.Random(5)
    a, b, cid = _linked(api)
    for _ in range(20):
        dx, dy = rng.randrange(-60, 60), rng.randrange(-60, 60)
        targets = rng.choice([[a], [b], [a, b], [cid], [a, b, cid]])
        api.move_objects([{"id": i, "dx": dx, "dy": dy} for i in targets])
        if rng.random() < 0.5:
            api.update_objects([{"id": cid, "waypoints": [[300 + dx, 250 + dy]]}])
            assert _window_route(window, cid) == model_connector_route(
                api._document, _obj(api, cid)
            )
            window.undo_stack.undo()
        for _step in range(2):
            expected = model_connector_route(api._document, _obj(api, cid))
            assert _window_route(window, cid) == expected
            window.undo_stack.undo()
        window.undo_stack.redo()


# ---------------------------------------------------------------- 説明文


def test_note_is_identical_in_all_three_places(api):
    note = schema._WAYPOINTS_NOTE
    assert "経由点を指定した線は間の図形を避けない（critique も言わない）" in note

    def norm(text):
        return re.sub(r"[\s`]", "", text)

    source = Path(__file__).resolve().parents[1] / "tools" / "charta_mcp.py"
    assert norm(note) in norm(source.read_text(encoding="utf-8"))
    connect = methods.METHOD_SPECS["connect_objects"]
    assert note in connect.notes and note != connect.notes[0]
    props = api.describe_schema("connector")["object_types"]["connector"]["properties"]
    waypoints = next(p for p in props if p["key"] == "waypoints")
    assert (waypoints["note"], waypoints["max_items"]) == (note, MAX_WAYPOINTS)


def test_note_example_is_true(api):
    """説明文の例: 上へ出て y=896 で右へ、x=755 で下へ。"""
    result = api.create_objects(
        [_rect("S", 435, 966, 200, 120), _rect("T", 830, 1016, 200, 80)],
        connections=[
            {
                "source_ref": "S",
                "target_ref": "T",
                "source_anchor": "top",
                "target_anchor": "left",
                "waypoints": [[755, 896]],
            }
        ],
    )
    assert result["connectors"][0]["route"] == [
        [535.0, 966.0],
        [535.0, 896.0],
        [755.0, 896.0],
        [755.0, 1056.0],
        [830.0, 1056.0],
    ]


# ---------------------------------------------------------------- 診断


def _random_figure(api, rng):
    """経由点を紙の外 150px まで散らしたコネクタ 1 本と、図形数個。"""
    width, height = api._document.artboard.width_px, api._document.artboard.height_px

    def box(ref):
        w, h = rng.randrange(60, 260), rng.randrange(40, 180)
        x = rng.randrange(20, width - w - 20)
        return _rect(ref, x, rng.randrange(20, height - h - 20), w, h)

    def point():
        return [rng.randrange(-150, width + 150), rng.randrange(-150, height + 150)]

    conn = {
        "routing": rng.choice(["orthogonal", "straight"]),
        "waypoints": [point() for _ in range(rng.randrange(1, 4))],
    }
    if rng.random() < 0.3:
        conn["label"] = "yes"
    refs = [box(f"R{i}") for i in range(rng.randrange(2, 7))]
    for side, ref in (("source", "R0"), ("target", "R1")):
        if rng.random() < 0.75:
            conn[f"{side}_ref"] = ref
        else:
            conn[f"{side}_point"] = point()
    return api.create_objects(refs, connections=[conn])["connectors"][0]["id"]


def _crossed(document, conn, points):
    """経路が内部を通る図形の id（自分の接続先も数える）。"""
    ids = set()
    for obj in document.objects:
        if obj.GEOMETRY != "box":
            continue
        body = bx.inflate((obj.x, obj.y, obj.width, obj.height), -1.0)
        if any(
            bx.segment_intersects_box(p, q, body) for p, q in zip(points, points[1:], strict=False)
        ):
            ids.add(obj.id)
    return ids


def _bounds(findings, cid):
    return [
        f
        for f in findings
        if f["id"] == cid and f.get("part") != "label" and f["code"] in ("clipped", "offscreen")
    ]


def test_bounds_suggestions_on_random_figures(window):
    rng = random.Random(20261228)
    api = AgentAPI(window)
    findings_seen = suggested = clamped = 0
    for _ in range(260):
        _reset(api)
        cid = _random_figure(api, rng)
        document = api._document
        before = api.critique()["findings"]
        target = _bounds(before, cid)
        if not target:
            continue
        findings_seen += 1
        call = target[0].get("corrected_call")
        if call is None:
            continue
        suggested += 1
        conn = document.object_by_id(cid)
        old = model_connector_route(document, conn)
        assert _send(api, call)["ok"]
        after = api.critique()["findings"]
        assert not _bounds(after, cid)
        clamped += call["tool"] == "update_objects"
        new = model_connector_route(document, conn)
        assert not _crossed(document, conn, new) - _crossed(document, conn, old)
        keys = {(f["id"], f["code"], f.get("part")) for f in before}
        fresh = [f for f in after if (f["id"], f["code"], f.get("part")) not in keys]
        assert all(f.get("part") == "label" for f in fresh), fresh
    assert findings_seen >= 100 and clamped >= 50, (findings_seen, suggested, clamped)


def _reset(api):
    api.manage_project("new")


def test_locked_connector_gets_no_waypoint_suggestion(api):
    _a, _b, cid = _linked(api, waypoints=[[-50, 300]])
    assert "corrected_call" in _bounds(api.critique()["findings"], cid)[0]
    api.update_objects([{"id": cid, "locked": True}])
    assert "corrected_call" not in _bounds(api.critique()["findings"], cid)[0]


def test_over_limit_waypoints_get_no_corrected_call(api):
    """接続先の削除の焼き込みで 32 点を超えたコネクタには、拒まれる案を付けない。"""
    _a, _b, cid = _linked(api)
    _obj(api, cid).waypoints = [[-50.0, 300.0 + i] for i in range(MAX_WAYPOINTS + 1)]
    assert "corrected_call" not in _bounds(api.critique()["findings"], cid)[0]
    with pytest.raises(AgentError) as excinfo:
        api.move_objects([{"id": cid, "to": [0, 0]}])
    assert "corrected_call" not in excinfo.value.to_dict()


def test_waypoint_route_is_only_built_for_bounds_checks(api):
    _linked(api)
    for checks, expected in ((["overlap"], False), (["clipped"], True)):
        _findings, snapshot = diagnose.collect_detailed(api._document, checks)
        conn = next(o for o in snapshot.objects if o.type == "connector")
        assert (conn.waypoint_route is not None) is expected
        assert conn.waypoints == ((320.0, 300.0),)


def test_async_critique_matches_sync_without_the_document(api):
    """スナップショットを作った後に Document を壊しても、案は同じ。"""
    rng = random.Random(7)
    for _ in range(60):
        _reset(api)
        cid = _random_figure(api, rng)
        sync = api.critique()["findings"]
        findings, snapshot = diagnose.collect_detailed(api._document)
        conn = api._document.object_by_id(cid)
        conn.waypoints = []
        conn.source_point = [0.0, 0.0]
        api._document.objects.clear()
        worker = diagnose.with_suggestions(findings, snapshot)
        assert [f for f in worker if f.get("part") != "label"] == [
            f for f in sync if f.get("part") != "label"
        ]
