"""2 回目のレビュー指摘（入力の検証と API）の回帰テスト。"""

from __future__ import annotations

import ast
import json
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from PySide6.QtCore import QPointF

from app.agent import methods as agent_methods
from app.agent.api import AgentAPI, method_signatures
from app.agent.exec_env import run_exec
from app.agent.host import AgentHost
from app.agent.validate import AgentError


@pytest.fixture
def window(qapp, tmp_path, monkeypatch):
    monkeypatch.setenv("CHARTA_CONFIG_DIR", str(tmp_path))
    from app.ui.main_window import MainWindow

    win = MainWindow()
    yield win
    win.close()
    win.deleteLater()


@pytest.fixture
def api(window):
    return AgentAPI(window)


def _make(api, *items, **kwargs) -> list[int]:
    return [c["id"] for c in api.create_objects(list(items), **kwargs)["created"]]


def _obj(api, oid):
    return api._document.object_by_id(oid)


def _box(api, oid):
    o = _obj(api, oid)
    return [o.x, o.y, o.width, o.height]


def _errors(call) -> list[dict[str, Any]]:
    with pytest.raises(AgentError) as excinfo:
        call()
    data = excinfo.value.to_dict()
    return data.get("errors") or [data]


def _send(api, call):
    return getattr(api, call["tool"])(**call["arguments"])


def _rect(x=100, y=100, **extra):
    return {"type": "rect", "x": x, "y": y, "width": 100, "height": 60, **extra}


# ---------------------------------------------------------------- API2-1


def test_auto_sized_multi_line_label_is_remeasured(api):
    oid = _make(api, {"type": "text", "text": "Conv\n3x3", "center": [500, 400]})[0]
    fresh = _make(api, {"type": "text", "text": "Attention\n8 heads", "center": [500, 400]})[0]
    api.update_objects([{"id": oid, "text": "Attention\n8 heads"}])
    assert _box(api, oid)[2:] == pytest.approx(_box(api, fresh)[2:])


def test_narrowed_multi_line_box_that_wraps_keeps_its_width(api):
    oid = _make(api, {"type": "text", "text": "Attention heads\nsecond line"})[0]
    api.update_objects([{"id": oid, "width": 80}])
    api.update_objects([{"id": oid, "height": _obj(api, oid).height * 2}])
    api.update_objects([{"id": oid, "text": "Attention\n8 heads"}])
    assert _obj(api, oid).width == 80


# ---------------------------------------------------------------- API2-5


@pytest.mark.parametrize("align", ["left", "right"])
@pytest.mark.parametrize("rotation", [-90, 30])
def test_rotated_label_keeps_its_align_anchor(api, window, align, rotation):
    oid = _make(
        api,
        {
            "type": "text",
            "text": "Loss",
            "x": 40,
            "y": 500,
            "rotation": rotation,
            "align": align,
        },
    )[0]

    def anchor():
        o = _obj(api, oid)
        fx = 0.0 if align == "left" else 1.0
        item = window.scene.item_for(o)
        p = item.mapToScene(QPointF(fx * o.width, o.height / 2))
        return [p.x(), p.y()]

    before = anchor()
    api.update_objects([{"id": oid, "text": "Validation loss"}])
    assert anchor() == pytest.approx(before, abs=0.1)


# ---------------------------------------------------------------- API2-2

LOCAL = [[0, 0], [100, 0], [50, 80]]


@pytest.mark.parametrize("key", ["points", "points_px"])
@pytest.mark.parametrize("given", [{"x": 600}, {"y": 400}])
def test_one_axis_update_keeps_the_other_axis(api, key, given):
    oid = _make(api, {"type": "curve", "points_px": [[600, 400], [700, 400], [650, 480]]})[0]
    before = _box(api, oid)
    error = _errors(lambda: api.update_objects([{"id": oid, **given, key: LOCAL}]))[0]
    _send(api, error["corrected_call"])
    assert _box(api, oid) == pytest.approx(before)


# ---------------------------------------------------------------- API2-3


@pytest.mark.parametrize(
    "item, expected",
    [
        ({"type": "ellipse", "cx": 300, "cy": 200, "rx": 50, "ry": 30}, [250, 170, 100, 60]),
        ({"type": "ellipse", "cx": 300, "cy": 200, "r": 40}, [260, 160, 80, 80]),
        ({"type": "rect", "cx": 300, "cy": 200, "w": 50, "h": 30}, [275, 185, 50, 30]),
    ],
)
def test_center_alias_call_maps_companions(api, item, expected):
    errors = _errors(lambda: api.create_objects([item]))
    assert len(errors) == 1, errors
    created = _send(api, errors[0]["corrected_call"])["created"]
    assert created[0]["bbox"] == pytest.approx(expected)


def test_center_alias_call_is_not_attached_when_it_would_fail(api):
    errors = _errors(
        lambda: api.create_objects([{"type": "rect", "cx": 3, "cy": 2, "color": "#000000"}])
    )
    center = next(e for e in errors if e.get("suggestion") == "center")
    assert "corrected_call" not in center
    errors = _errors(lambda: api.create_objects([{"type": "rect", "cx": 3, "cy": 2, "r": 4}]))
    assert not any("corrected_call" in e for e in errors)
    assert [e.get("suggestion") for e in errors if e.get("key") == "r"] == [None]


def test_no_misleading_suggestions_on_box_types(api):
    errors = _errors(
        lambda: api.create_objects([{"type": "rect", "x1": 1, "y1": 2, "x2": 3, "y2": 4, "rx": 1}])
    )
    assert [e.get("suggestion") for e in errors] == [None] * 5


def test_endpoint_alias_note_names_dropped_keys(api):
    errors = _errors(
        lambda: api.create_objects(
            [{"type": "line", "x1": 1, "y1": 2, "x2": 30, "y2": 40, "dash": "zigzag"}]
        )
    )
    call = next(e for e in errors if "corrected_call" in e)["corrected_call"]
    assert "dash" in call["note"]


# ---------------------------------------------------------------- API2-4


@pytest.mark.parametrize(
    "extra",
    [
        {"to": [1, 1], "dx": None},
        {"to": [1, 1], "dx": 0, "dy": 0},
        {"to": [1, 1], "dx": None, "dy": None, "relative": None},
        {"relative": {"to": "other"}, "dx": 0, "dy": None},
    ],
)
def test_move_accepts_empty_deltas_next_to_to_or_relative(api, extra):
    oid, other = _make(api, _rect(), _rect(500))
    extra = dict(extra)
    if "relative" in extra and extra["relative"]:
        extra["relative"] = {"to": other}
    assert api.move_objects([{"id": oid, **extra}])["ok"]


@pytest.mark.parametrize("extra", [{"to": [1, 1], "dx": 3}, {"relative": {}, "dy": 2}])
def test_move_still_rejects_real_conflicts(api, extra):
    oid, other = _make(api, _rect(), _rect(500))
    if "relative" in extra:
        extra = {**extra, "relative": {"to": other}}
    assert _errors(lambda: api.move_objects([{"id": oid, **extra}]))


# ---------------------------------------------------------------- API2-7


def _grouped(api):
    return _make(api, _rect(group="g"), _rect(300, group="g"), _rect(500, group="g"))


def test_update_objects_reports_group_members_left(api):
    a, b, c = _grouped(api)
    result = api.update_objects([{"id": a, "center": [500, 500]}])
    assert result["group_members_left"] == [b, c]
    assert "group_members_left" not in api.update_objects([{"id": a, "fill": "#112233"}])
    same = api.update_objects([{"id": a, "x": _obj(api, a).x}])
    assert "group_members_left" not in same


def test_connector_between_listed_shapes_is_not_left(api):
    a, b = _grouped(api)[:2]
    conn = api.connect_objects([{"source_id": a, "target_id": b}])["created"][0]["id"]
    _obj(api, conn).group_id = _obj(api, a).group_id
    result = api.layout_objects([a, b], mode="column", origin=[100, 100])
    assert conn not in result.get("group_members_left", [])


# ---------------------------------------------------------------- BLIND2-9


def test_update_reports_followed_box(api):
    text, math = _make(
        api,
        {"type": "text", "text": "ab", "center": [500, 400]},
        {"type": "math", "latex": r"\sum_{i=1}^{n} x_i", "center": [500, 600]},
    )
    for oid, change in ((text, {"text": "a much longer caption"}), (math, {"latex": "x"})):
        entry = api.update_objects([{"id": oid, **change}])["updated"][0]
        assert "width" in entry["changed"]
        assert entry["bbox"] == pytest.approx(_box(api, oid))
    entry = api.update_objects([{"id": text, "color": "#ff0000"}])["updated"][0]
    assert entry == {"id": text, "changed": ["color"]}


# ---------------------------------------------------------------- API2-8 / TEXTS2-8


def test_numpy_id_arrays_in_critique_and_render(api):
    ids = np.array(_make(api, _rect(), _rect(300)))
    assert api.critique(ids=ids, checks=np.array(["overlap", "clipped"]))["ok"]
    assert api.render(object_ids=ids, include=np.array(["objects", "warnings"]))["ok"]
    assert api.render(region=np.array([0, 0, 100, 100]))["ok"]


# ---------------------------------------------------------------- API2-9


def test_failing_script_with_open_macro_leaves_one_undo_entry(api, window):
    oid = _make(api, _rect())[0]
    stack = window.undo_stack
    index = stack.index()
    source = (
        "undo.beginMacro('a')\nundo.beginMacro('b')\n"
        f"api.move_objects([{{'id': {oid}, 'dx': 5}}])\nraise ValueError('x')"
    )
    with pytest.raises(AgentError):
        run_exec(api, window, source)
    assert stack.index() == index + 1 and stack.canUndo()
    api.move_objects([{"id": oid, "dx": 5}])
    assert stack.index() == index + 2 and stack.canUndo()


def test_extra_end_macro_cannot_close_the_outer_macro(api, window):
    oid = _make(api, _rect())[0]
    stack = window.undo_stack
    index = stack.index()
    move = f"api.move_objects([{{'id': {oid}, 'dx': 5}}])\n"
    result = run_exec(api, window, move + "undo.endMacro()\nundo.endMacro()\n" + move)
    assert result["undo_entries_added"] == 1 and stack.index() == index + 1
    assert stack.canUndo()


# ---------------------------------------------------------------- BLIND2-1


@pytest.mark.parametrize("key", ["source_anchor", "target_anchor"])
def test_junk_connector_anchor_is_rejected_with_a_sendable_call(api, key):
    a, b = _make(api, _rect(), _rect(500))
    spec = {"source_id": a, "target_id": b, key: "top_center"}
    error = _errors(lambda: api.connect_objects([spec]))[0]
    assert (error["code"], error["suggestion"]) == ("invalid_enum", "top")
    conn = _send(api, error["corrected_call"])["created"][0]["id"]
    assert getattr(_obj(api, conn), key) == "top"

    error = _errors(lambda: api.update_objects([{"id": conn, key: "east"}]))[0]
    assert error["suggestion"] == "right" and "nearest" in error["allowed"]
    assert _send(api, error["corrected_call"])["ok"]
    error = _errors(
        lambda: api.create_objects(
            [_rect(ref="A"), _rect(500, ref="B")],
            connections=[{"source_ref": "A", "target_ref": "B", key: "west"}],
        )
    )[0]
    assert error["suggestion"] == "left"


@pytest.mark.parametrize("key", ["p1_anchor", "p2_anchor"])
def test_junk_line_anchor_is_rejected(api, key):
    error = _errors(
        lambda: api.create_objects([{"type": "line", "p1": [0, 0], "p2": [9, 9], key: "nope"}])
    )[0]
    assert error["code"] == "invalid_enum"


def test_anchor_must_match_the_target(api):
    a, b = _make(api, _rect(), _rect(500))
    line = _make(api, {"type": "line", "p1": [0, 400], "p2": [300, 400]})[0]
    error = _errors(
        lambda: api.connect_objects([{"source_id": a, "target_id": b, "source_anchor": "start"}])
    )[0]
    assert error["code"] == "invalid_enum" and "start" not in error["allowed"]
    error = _errors(
        lambda: api.connect_objects([{"source_id": line, "target_id": b, "source_anchor": "left"}])
    )[0]
    assert error["allowed"] == ["start", "center", "end", "nearest"]
    # 直した名前が線の接続先には無いので、案は付けない。
    error = _errors(
        lambda: api.connect_objects(
            [{"source_id": line, "target_id": b, "source_anchor": "top_center"}]
        )
    )[0]
    assert "corrected_call" not in error and error["suggestion"] is None
    error = _errors(
        lambda: api.create_objects(
            [_rect(ref="A")],
            connections=[{"source_ref": "A", "target_id": b, "source_anchor": "end"}],
        )
    )[0]
    assert error["code"] == "invalid_enum"
    conn = api.connect_objects([{"source_id": a, "target_id": b}])["created"][0]["id"]
    error = _errors(lambda: api.update_objects([{"id": conn, "target_anchor": "end"}]))[0]
    assert error["code"] == "invalid_enum"
    glued = _make(api, {"type": "line", "p1": [0, 0], "p2": [9, 9], "p1_id": a})[0]
    error = _errors(lambda: api.update_objects([{"id": glued, "p1_anchor": "start"}]))[0]
    assert error["code"] == "invalid_enum"
    assert api.update_objects([{"id": conn, "source_id": line, "source_anchor": "end"}])["ok"]


def test_documents_with_junk_anchors_stay_editable(api):
    a, b = _make(api, _rect(), _rect(500))
    conn = api.connect_objects([{"source_id": a, "target_id": b}])["created"][0]["id"]
    _obj(api, conn).source_anchor = "east"
    _obj(api, conn).target_anchor = "start"
    assert api.update_objects([{"id": conn, "stroke_width": 3}])["ok"]


# ---------------------------------------------------------------- BLIND2-3


@pytest.mark.parametrize(
    "name, expected",
    [
        ("top_center", "top"),
        ("bottom_center", "bottom"),
        ("center_right", "right"),
        ("left_center", "left"),
        ("middle_top", "top"),
        ("top_right", "tr"),
        ("north", "top"),
        ("sw", "bl"),
        ("start", None),
    ],
)
def test_anchor_aliases(api, name, expected):
    item = {"type": "text", "text": "a", "at": [50, 50], "anchor": name}
    error = _errors(lambda: api.create_objects([item]))[0]
    assert error["suggestion"] == expected
    if expected:
        assert _send(api, error["corrected_call"])["ok"]
    oid = _make(api, _rect())[0]
    error = _errors(lambda: api.move_objects([{"id": oid, "to": [1, 1], "anchor": name}]))[0]
    assert error["suggestion"] == expected


def test_move_at_with_an_anchor_alias_gets_a_call(api):
    oid = _make(api, _rect())[0]
    error = _errors(
        lambda: api.move_objects([{"id": oid, "at": [500, 500], "anchor": "top_center"}])
    )[0]
    _send(api, error["corrected_call"])
    assert _box(api, oid)[:2] == pytest.approx([450, 500])


# ---------------------------------------------------------------- BLIND2-4


def test_connector_in_items_keeps_the_callers_ids(api):
    a, b = _make(api, _rect(), _rect(500))
    element = {"type": "connector", "source_id": a, "target_id": b, "label": "x"}
    error = _errors(lambda: api.create_objects([element]))[0]
    conn = _send(api, error["corrected_call"])["created"][0]["id"]
    assert (_obj(api, conn).source_id, _obj(api, conn).target_id) == (a, b)
    assert _obj(api, conn).label == "x"


@pytest.mark.parametrize(
    "element",
    [{"type": "connector"}, {"type": "connector", "source_ref": "A", "target_ref": "B"}],
)
def test_connector_in_items_without_ids_gets_no_arguments(api, element):
    error = _errors(lambda: api.create_objects([element]))[0]
    assert "arguments" not in error["corrected_call"]


# ---------------------------------------------------------------- BLIND2-7


def test_allowed_lists_placement_keys(api):
    curve = _errors(lambda: api.create_objects([{"type": "curve", "zzz": 1}]))[0]
    assert {"points_px", "center", "at", "anchor", "group", "ref"} <= set(curve["allowed"])
    oid = _make(api, _rect())[0]
    rect = _errors(lambda: api.update_objects([{"id": oid, "zzz": 1}]))[0]
    assert {"center", "at", "anchor"} <= set(rect["allowed"])
    assert not {"group", "ref", "points_px"} & set(rect["allowed"])


@pytest.mark.parametrize("key", ["vertices", "polygon", "path", "coordinates", "pts"])
def test_point_aliases_map_to_points_px(api, key):
    points = [[500, 500], [700, 500], [660, 600]]
    error = _errors(lambda: api.create_objects([{"type": "curve", key: points}]))[0]
    assert error["suggestion"] == "points_px"
    assert _send(api, error["corrected_call"])["ok"]


@pytest.mark.parametrize("keys", [("from", "to"), ("source", "target"), ("source_id", "target_id")])
def test_connection_ref_aliases_get_a_sendable_call(api, keys):
    items = [_rect(ref="A"), _rect(500, ref="B")]
    spec = {keys[0]: "A", keys[1]: "B"}
    errors = _errors(lambda: api.create_objects(items, connections=[spec]))
    assert [e["suggestion"] for e in errors] == ["source_ref", "target_ref"]
    result = _send(api, errors[0]["corrected_call"])
    assert len(result["created"]) == 2 and len(result["connectors"]) == 1


def test_connection_integer_aliases(api):
    a, b = _make(api, _rect(), _rect(500))
    errors = _errors(lambda: api.connect_objects([{"from": a, "to": b}]))
    assert [e["suggestion"] for e in errors] == ["source_id", "target_id"]
    assert _send(api, errors[0]["corrected_call"])["ok"]


def test_connection_allowed_lists_ref_keys_only_where_usable(api):
    a, b = _make(api, _rect(), _rect(500))
    spec = {"source_id": a, "target_id": b, "zzz": 1}
    error = _errors(lambda: api.create_objects([], connections=[spec]))[0]
    assert {"source_ref", "target_ref", "group"} <= set(error["allowed"])
    error = _errors(lambda: api.connect_objects([spec]))[0]
    assert not {"source_ref", "target_ref", "group"} & set(error["allowed"])


# ---------------------------------------------------------------- BLIND2-8


def test_filtered_describe_schema_drops_boilerplate(api):
    one = api.describe_schema(method="get_svg")
    assert not {"traps", "coverage", "geometry_kinds", "anchors"} & set(one)
    assert "units" in one
    typed = api.describe_schema(type="rect")
    assert "units" in typed and "anchors" in typed
    assert len(typed["traps"]) == 1
    both = api.describe_schema(type="rect", method="create_objects")
    assert len(both["traps"]) == 1 and "methods" in both
    assert len(api.describe_schema()["traps"]) > 1


# ---------------------------------------------------------------- TEXTS2-1


def test_outline_shows_text_and_latex(api):
    _make(
        api,
        {"type": "text", "text": "入力層\n二行目", "name": "とても長い名前のレイヤー、入力側"},
        {"type": "math", "latex": r"\alpha + \beta + \gamma + \delta + \epsilon"},
    )
    outline = api.get_scene(format="outline")["outline"]
    assert "text='入力層\\n二行目'" in outline
    assert "latex='" in outline and "…'" in outline
    assert "とても長い名前のレイヤー、…" in outline


# ---------------------------------------------------------------- TEXTS2-3 / 6 / 9


def _bridge_parameters() -> dict[str, set[str]]:
    source = Path(__file__).resolve().parents[1] / "tools" / "charta_mcp.py"
    tools: dict[str, set[str]] = {}
    for node in ast.parse(source.read_text(encoding="utf-8")).body:
        if not isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            continue
        for deco in node.decorator_list:
            if "tool" in ast.unparse(deco):
                args = node.args.args + node.args.kwonlyargs
                tools[node.name] = {a.arg for a in args if a.arg != "ctx"}
    return tools


def test_method_params_match_the_bridge():
    tools = _bridge_parameters()
    described = agent_methods.describe_methods(method_signatures())["methods"]
    checked = 0
    for name, spec in agent_methods.METHOD_SPECS.items():
        tool = None if spec.mcp_tool is None else (spec.mcp_tool or name)
        if tool is None or described[name]["params"] is None:
            continue
        checked += 1
        expected = {
            p.get("mcp_name", p["name"])
            for p in described[name]["params"]
            if not p.get("api_only") and p["name"] not in spec.deprecated_aliases
        }
        assert expected == tools[tool], name
    assert checked > 10


def test_exec_disabled_entry_points_to_the_alternative():
    entry = agent_methods.describe_methods(
        method_signatures(), only="charta_exec", exec_enabled=False
    )["methods"]["charta_exec"]
    assert "example" not in entry and entry["enabled"] is False
    assert entry["notes"] == [entry["summary"]] and "alternative" in entry["summary"]
    assert (
        "example" in agent_methods.describe_methods(method_signatures())["methods"]["charta_exec"]
    )


def test_exec_hint_is_two_sentences(api, window):
    window._agent_exec_enabled = True
    assert "にある。api_only_methods" in api.describe_state()["capabilities"]["exec"]["hint"]


# ---------------------------------------------------------------- TEXTS2-10


class _Socket:
    def __init__(self):
        self.written = b""

    def write(self, data):
        self.written += bytes(data)

    def flush(self):
        pass


@pytest.mark.parametrize("bad", ["a\ud800b", {("tuple", "key"): 1}])
def test_send_always_replies(api, window, bad):
    host = AgentHost(window)
    socket = _Socket()
    host._send(socket, {"jsonrpc": "2.0", "id": 7, "result": {"stdout": bad}})
    assert socket.written.endswith(b"\n")
    assert json.loads(socket.written)["id"] == 7


@pytest.mark.parametrize(("name", "expected"), [("polygon", "curve"), ("heatmap", "grid")])
def test_describe_schema_names_the_type_for_a_shape_name(api, name, expected):
    with pytest.raises(AgentError) as info:
        api.describe_schema(type=name)
    assert info.value.code == "unknown_type"
    assert info.value.extra["suggestion"] == expected
