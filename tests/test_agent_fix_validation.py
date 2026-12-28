"""レビュー指摘（入力の検証・修正案・エージェントの操作）の回帰テスト。"""

from __future__ import annotations

from typing import Any

import numpy as np
import pytest
from PySide6.QtCore import QPointF

from app.agent import exec_env
from app.agent.api import AgentAPI
from app.agent.exec_env import run_exec
from app.agent.host import AgentHost
from app.agent.validate import AgentError
from app.graphics import curves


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


def _drawn(window, obj) -> list[list[float]]:
    item = window.scene.item_for(obj)
    local = curves.local_points(obj.points, obj.width, obj.height)
    return [[p.x(), p.y()] for p in (item.mapToScene(QPointF(x, y)) for x, y in local)]


def _near(actual, expected, tol=1e-6):
    assert len(actual) == len(expected)
    for a, e in zip(actual, expected, strict=True):
        assert a == pytest.approx(e, abs=tol)


def _errors(call) -> list[dict[str, Any]]:
    with pytest.raises(AgentError) as excinfo:
        call()
    data = excinfo.value.to_dict()
    return data.get("errors") or [data]


def _send(api, call):
    return getattr(api, call["tool"])(**call["arguments"])


# ---------------------------------------------------------------- INPUT-1

LOCAL = [[0, 0], [100, 0], [50, 80]]
ABS = [[600, 400], [700, 400], [650, 480]]
CENTRED = [[-50, -40], [50, -40], [0, 40]]


@pytest.mark.parametrize(
    "item",
    [
        {"type": "polygon", "x": 600, "y": 400, "points": LOCAL},
        {"type": "polygon", "x": 600, "y": 400, "points": ABS},
        {"type": "polygon", "x": 600, "y": 400, "points_px": LOCAL},
        {"type": "curve", "x": 600, "y": 400, "width": 100, "height": 80, "points": LOCAL},
        {"type": "curve", "x": 600, "y": 400, "points": ABS},
        {"type": "curve", "x": 600, "y": 400, "points_px": LOCAL},
        {"type": "polygon", "center": [650, 440], "points": CENTRED},
        {"type": "curve", "center": [650, 440], "points": CENTRED},
        {"type": "curve", "center": [650, 440], "points_px": CENTRED},
        {"type": "curve", "at": [600, 400], "anchor": "tl", "points": LOCAL},
    ],
)
def test_corrected_call_draws_where_the_caller_asked(api, window, item):
    (error,) = _errors(lambda: api.create_objects([item]))
    (oid,) = [c["id"] for c in _send(api, error["corrected_call"])["created"]]
    obj = _obj(api, oid)
    assert [obj.x, obj.y, obj.width, obj.height] == pytest.approx([600, 400, 100, 80], abs=1e-6)


def test_corrected_call_keeps_rotation(api, window):
    item = {"type": "polygon", "x": 600, "y": 400, "points": LOCAL, "rotation": 30}
    (error,) = _errors(lambda: api.create_objects([item]))
    (oid,) = [c["id"] for c in _send(api, error["corrected_call"])["created"]]
    obj = _obj(api, oid)
    assert (obj.x, obj.y, obj.rotation) == pytest.approx((600, 400, 30))


@pytest.mark.parametrize(
    "item",
    [
        {"type": "polygon", "x": 600, "y": 400, "points": [[20, 20], [90, 20], [50, 80]]},
        {"type": "polygon", "x": 600, "y": 400, "points": [[0, 0], [1, 0], [0.5, 1]]},
        {"type": "polygon", "points": [[0, 0], [1, 0], [0.5, 1]]},
        {"type": "curve", "x": 600, "y": 400, "points": CENTRED},
    ],
)
def test_ambiguous_points_get_no_arguments(api, item):
    (error,) = _errors(lambda: api.create_objects([item]))
    assert "arguments" not in error.get("corrected_call", {})


def test_normalised_points_px_with_a_box_become_points(api, window):
    item = {"type": "curve", "x": 600, "y": 400, "width": 100, "height": 80}
    item["points_px"] = [[0, 0], [1, 0], [0.5, 1]]
    (error,) = _errors(lambda: api.create_objects([item]))
    (oid,) = [c["id"] for c in _send(api, error["corrected_call"])["created"]]
    assert _box(api, oid) == pytest.approx([600, 400, 100, 80])


def test_local_points_on_update_are_not_moved_to_the_origin(api, window):
    (oid,) = _make(api, {"type": "curve", "points_px": ABS})
    (error,) = _errors(lambda: api.update_objects([{"id": oid, "points": LOCAL}]))
    assert "arguments" not in error.get("corrected_call", {})
    (error,) = _errors(
        lambda: api.update_objects([{"id": oid, "x": 600, "y": 400, "points": LOCAL}])
    )
    assert _send(api, error["corrected_call"])["ok"]
    _near(_drawn(window, _obj(api, oid)), ABS)


@pytest.mark.parametrize(
    "item",
    [
        {"type": "line", "points_px": [[0, 0], [9, 9]], "stroke_width": 7},
        {"type": "line", "p1": [0, 0], "p2": [9, 9], "stroke_width": 7},
    ],
)
def test_line_corrections_keep_or_name_the_other_keys(api, item):
    (oid,) = _make(api, {"type": "line", "p1": [0, 0], "p2": [90, 0]})
    values = {"stroke_width": 7}
    if "points_px" in item:
        (error,) = _errors(
            lambda: api.update_objects([{"id": oid, "points_px": [[0, 0], [9, 9]], **values}])
        )
        _send(api, error["corrected_call"])
        assert _obj(api, oid).stroke_width == 7
    else:
        (error,) = _errors(lambda: api.update_objects([{"id": oid, "center": [50, 50], **values}]))
        assert "stroke_width" in error["corrected_call"]["note"]


# ---------------------------------------------------------------- INPUT-2

TRI = [[100, 100], [500, 100], [500, 200]]


@pytest.mark.parametrize(("start", "earlier"), [(0, 90), (45, 0)])
def test_points_px_sees_rotation_written_earlier_in_the_call(api, window, start, earlier):
    (oid,) = _make(api, {"type": "curve", "points_px": ABS})
    api.update_objects([{"id": oid, "rotation": start}])
    api.update_objects([{"id": oid, "rotation": earlier}, {"id": oid, "points_px": TRI}])
    _near(_drawn(window, _obj(api, oid)), TRI)


def test_points_px_sees_closed_written_earlier_in_the_call(api):
    (oid,) = _make(api, {"type": "curve", "points_px": ABS})
    api.update_objects([{"id": oid, "closed": True}, {"id": oid, "points_px": [*TRI, TRI[0]]}])
    assert len(_obj(api, oid).points) == 3


# ---------------------------------------------------------------- move_objects


def _rect(api, **extra) -> int:
    (oid,) = _make(api, {"type": "rect", "x": 100, "y": 100, "width": 40, "height": 20, **extra})
    return oid


@pytest.mark.parametrize(
    ("values", "expected"),
    [
        ({"center": [400, 300]}, [380, 290]),
        ({"at": [400, 300], "anchor": "br"}, [360, 280]),
        ({"x": 400, "y": 300}, [400, 300]),
    ],
)
def test_move_objects_rejects_foreign_keys_with_a_call(api, values, expected):
    oid = _rect(api)
    before = api._document.revision
    errors = _errors(lambda: api.move_objects([{"id": oid, **values}]))
    assert api._document.revision == before
    assert {e["code"] for e in errors} == {"unknown_key"}
    assert (errors[0]["index"], errors[0]["id"]) == (0, oid)
    _send(api, errors[0]["corrected_call"])
    assert _box(api, oid)[:2] == pytest.approx(expected)


@pytest.mark.parametrize(
    "values",
    [
        {},
        {"foo": 1},
        {"x": 5},
        {"at": [1, 2]},
        {"dx": 1, "center": [5, 5]},
        {"dx": 5, "anchor": "br"},
        {"to": [1, 1], "dx": 500},
        {"to": None},
        {"relative": {"to": 1, "sides": "above"}},
    ],
)
def test_move_objects_rejects_elements_that_would_be_ignored(api, values):
    ref = _rect(api)
    oid = _rect(api, x=300)
    before = (api._document.revision, _box(api, oid))
    errors = _errors(lambda: api.move_objects([{"id": ref, "dx": 3}, {"id": oid, **values}]))
    assert (api._document.revision, _box(api, oid)) == before
    assert all("arguments" not in e.get("corrected_call", {}) for e in errors)


def test_move_objects_at_without_anchor_lists_anchors(api):
    oid = _rect(api)
    errors = _errors(lambda: api.move_objects([{"id": oid, "at": [1, 2]}]))
    assert "br" in errors[0]["allowed"]


def test_move_objects_reports_lock_and_key_errors_together(api):
    oid = _rect(api, locked=True)
    other = _rect(api, x=300)
    errors = _errors(lambda: api.move_objects([{"id": oid, "dx": 1}, {"id": other, "foo": 1}]))
    assert sorted(e["code"] for e in errors) == ["locked", "unknown_key"]


def test_move_objects_forced_corrected_call_carries_force(api):
    oid = _rect(api, locked=True)
    errors = _errors(lambda: api.move_objects([{"id": oid, "center": [9, 9]}], force=True))
    assert _send(api, errors[0]["corrected_call"])["ok"]


def test_move_objects_zero_move_and_null_keys_stay_valid(api):
    oid = _rect(api)
    assert api.move_objects([{"id": oid, "dx": 0, "dy": 0}])["moved"] == []
    assert api.move_objects([{"id": oid, "to": None, "relative": None, "dx": 2}])["moved"]


def test_move_objects_anchor_error_has_position_and_suggestion(api):
    oid = _rect(api)
    (error,) = _errors(lambda: api.move_objects([{"id": oid, "to": [1, 1], "anchor": "middle"}]))
    assert (error["index"], error["id"], error["suggestion"]) == (0, oid, "center")


# ---------------------------------------------------------------- tuples / NumPy


def test_tuples_and_numpy_are_accepted(api):
    a = _make(api, {"type": "curve", "points_px": ((1, 1), (50, 60))})
    b = _make(api, {"type": "curve", "points_px": np.array([[1, 2], [30, 40]])})
    c = _make(api, {"type": "curve", "points_px": [np.array([1, 2]), np.array([30, 40])]})
    d = _make(api, {"type": "rect", "center": np.array([50.0, 60.0])})
    e = _make(api, {"type": "grid", "cells": np.array([["#112233", "#445566"]])})
    ids = a + b + c + d + e
    api.update_objects([{"ids": np.array(a + b), "opacity": np.float32(0.5)}])
    api.move_objects([{"id": np.int64(d[0]), "to": np.array([5, 5])}])
    gid = _make(api, _sized(group="g"), _sized(group="g"))
    group = _obj(api, gid[0]).group_id
    (member,) = _make(api, _sized(group=np.int64(group)))
    assert type(_obj(api, member).group_id) is int
    api.set_selection(np.array(ids))
    api.apply_style(np.array(d), style={"opacity": 0.5})
    api.layout_objects(np.array(a + b), origin=np.array([0, 0]))


def _sized(**extra):
    return {"type": "rect", "x": 0, "y": 0, "width": 10, "height": 10, **extra}


def test_numpy_bool_is_still_rejected_for_numbers(api):
    oid = _rect(api)
    _errors(lambda: api.move_objects([{"id": oid, "dx": np.bool_(True)}]))
    _errors(lambda: api.update_objects([{"id": oid, "x": np.bool_(True)}]))


def test_conflict_call_carries_plain_floats(api):
    item = {"type": "curve", "x": 1, "points_px": np.array([[10, 20], [300, 400]])}
    (error,) = _errors(lambda: api.create_objects([item]))
    assert error["corrected_call"]["arguments"]["items"][0]["points_px"] == [
        [10.0, 20.0],
        [300.0, 400.0],
    ]
    for bad in ([], "x", [[float("nan"), 1], [2, 2]]):
        errors = _errors(lambda bad=bad: api.create_objects([{**item, "points_px": bad}]))
        assert all("arguments" not in e.get("corrected_call", {}) for e in errors)


def test_exec_error_detail_is_json_not_repr(api, window):
    source = (
        "import numpy as np\n"
        "api.create_objects([{'type':'rect','closed':np.bool_(True),'zz':np.array([1,2])}])"
    )
    assert exec_env._plain(np.array([[1, 2]])) == [[1, 2]]
    assert exec_env._plain(np.bool_(True)) is True
    with pytest.raises(AgentError):
        run_exec(api, window, source)


# ---------------------------------------------------------------- describe_schema / exec


@pytest.mark.parametrize(("tool", "rpc"), [("render_canvas", "render"), ("undo_redo", "history")])
def test_describe_schema_accepts_mcp_tool_names(api, tool, rpc):
    assert list(api.describe_schema(method=tool)["methods"]) == [rpc]


def test_exec_timeout_message_names_the_limit(api, window):
    with pytest.raises(AgentError) as excinfo:
        run_exec(api, window, "while True:\n    pass", timeout_s=0.3)
    message = excinfo.value.extra["error"]["message"]
    assert "0.3 秒" in message and "120" in message


@pytest.mark.parametrize(
    "source",
    [
        "api.arrange_objects(IDS, 'left')",
        "api.layout_objects(IDS, mode='row')",
        "api.arrange_objects(IDS, 'top'); api.move_objects([{'id': IDS[0], 'dx': 5}])",
        "api.move_objects([{'id': IDS[0], 'dx': 5}], undo_label='mine')",
        "api.order_objects(IDS, 'group')",
    ],
)
def test_exec_undo_entry_is_labelled_exec(api, window, source):
    ids = [_rect(api), _rect(api, x=300, y=200)]
    run_exec(api, window, source.replace("IDS", str(ids)))
    assert window.undo_stack.undoText() == "AI: exec"


def test_exec_noop_adds_no_undo_entry(api, window):
    ids = [_rect(api), _rect(api, x=300)]
    index = window.undo_stack.index()
    result = run_exec(api, window, f"api.arrange_objects({ids}, 'top')")
    assert result["undo_entries_added"] == 0 and window.undo_stack.index() == index


def test_disabled_exec_error_and_entry(api, window):
    window._agent_exec_enabled = False
    assert api.describe_schema(method="charta_exec")["methods"]["charta_exec"]["enabled"] is False
    with pytest.raises(AgentError) as excinfo:
        AgentHost(window, exec_enabled=False)._run_exec({"source": "pass"})
    assert "alternative" in excinfo.value.message


def test_large_grid_placeholder_names_a_route_without_exec(api):
    cells = [["#000000"] * 21 for _ in range(21)]
    (oid,) = _make(api, {"type": "grid", "cells": cells})
    text = api.get_scene(ids=[oid], detail="full")["objects"][0]["properties"]["cells"]
    assert "export_file" in text


# ---------------------------------------------------------------- MCP-6


def test_image_placement_keys_and_group_id_note(api):
    types = api.describe_schema()["object_types"]
    assert set(types["image"]["placement_keys"]) == {"center", "at"}
    assert all("update_objects" in v for v in types["image"]["placement_keys"].values())
    assert "br" in types["rect"]["placement_keys"]["at"]
    (group_id,) = [p for p in types["rect"]["properties"] if p["key"] == "group_id"]
    assert "create_objects" in group_id["note"]


# ---------------------------------------------------------------- BLIND-4 / BLIND-9


@pytest.mark.parametrize(
    "extra",
    [
        {"x1": 10, "y1": 20, "x2": 200, "y2": 30},
        {"start": [10, 20], "end": [200, 30]},
        {"from": [10, 20], "to": [200, 30]},
    ],
)
@pytest.mark.parametrize("type_name", ["line", "arrow"])
def test_line_endpoint_aliases_map_to_p1_p2(api, type_name, extra):
    (error,) = _errors(lambda: api.create_objects([{"type": type_name, **extra}]))
    assert not {"x", "y", "width", "height", "rotation"} & set(error["allowed"])
    (oid,) = [c["id"] for c in _send(api, error["corrected_call"])["created"]]
    assert (_obj(api, oid).p1, _obj(api, oid).p2) == ([10, 20], [200, 30])


def test_line_endpoint_aliases_on_update_and_connector(api):
    (oid,) = _make(api, {"type": "line", "p1": [0, 0], "p2": [9, 9]})
    (error,) = _errors(
        lambda: api.update_objects([{"id": oid, "x1": 10, "y1": 20, "x2": 200, "y2": 30}])
    )
    _send(api, error["corrected_call"])
    assert _obj(api, oid).p2 == [200, 30]
    conn = {"x1": 10, "y1": 20, "x2": 200, "y2": 30}
    (error,) = _errors(lambda: api.create_objects([], connections=[conn]))
    assert _send(api, error["corrected_call"])["connectors"][0]["route"][0] == [10, 20]


@pytest.mark.parametrize(
    "item",
    [
        {"type": "line", "x": 1},
        {"type": "line", "x1": 1, "y1": 2},
        {"type": "arrow", "width": 3},
    ],
)
def test_line_suggestions_never_name_box_keys(api, item):
    for error in _errors(lambda: api.create_objects([item])):
        assert error.get("suggestion") not in ("x", "y", "width", "height", "rotation")
        assert not {"x", "y", "width", "height"} & set(error.get("allowed", []))


def test_cx_cy_point_at_center(api):
    errors = _errors(
        lambda: api.create_objects([{"type": "rect", "cx": 50, "cy": 60, "width": 10}])
    )
    assert [e["suggestion"] for e in errors] == ["center"]
    (oid,) = [c["id"] for c in _send(api, errors[0]["corrected_call"])["created"]]
    assert _box(api, oid)[0] == 45


@pytest.mark.parametrize(
    ("type_name", "key", "suggestion", "words"),
    [
        ("text", "fill", None, ("color", "background")),
        ("math", "text", "latex", ()),
        ("math", "fill", "color", ()),
        ("grid", "border", "stroke", ()),
        ("grid", "outline", "stroke", ()),
        ("grid", "cell_size", None, ("width", "height")),
    ],
)
def test_wrong_keys_name_the_right_one(api, type_name, key, suggestion, words):
    (error,) = _errors(lambda: api.create_objects([{"type": type_name, key: "#ff0000"}]))
    assert error.get("suggestion") == suggestion
    assert all(w in error["message"] for w in words)


@pytest.mark.parametrize("name", ["heatmap", "matrix", "table"])
def test_grid_type_aliases(api, name):
    item = {"type": name, "x": 0, "y": 0, "cells": [["#000000"]]}
    (error,) = _errors(lambda: api.create_objects([item]))
    assert (error["code"], error["suggestion"]) == ("unknown_type", "grid")
    assert _send(api, error["corrected_call"])["ok"]
    (error,) = _errors(lambda: api.create_objects([{"type": name, "rows": 3}]))
    assert "arguments" not in error.get("corrected_call", {})


@pytest.mark.parametrize(
    ("item", "key", "fixed"),
    [
        ({"type": "text", "text": "a", "align": "middle"}, "align", "center"),
        ({"type": "text", "text": "a", "valign": "center"}, "valign", "middle"),
        ({"type": "line", "dash": "dashed"}, "dash", "dash"),
        ({"type": "rect", "dash": "dotted", "center": [50, 50]}, "dash", "dot"),
    ],
)
def test_enum_aliases(api, item, key, fixed):
    (error,) = _errors(lambda: api.create_objects([item]))
    assert error["suggestion"] == fixed
    call = error["corrected_call"]
    sent = call["arguments"]["items"][0]
    assert sent[key] == fixed and sent.get("center") == item.get("center")
    assert _send(api, call)["ok"]


# ---------------------------------------------------------------- BLIND-5


def _text(api, **extra):
    (oid,) = _make(api, {"type": "text", "text": "Q", "x": 300, "y": 300, **extra})
    return oid


def test_auto_sized_label_is_measured_again(api):
    oid = _text(api)
    height = _obj(api, oid).height
    api.update_objects([{"id": oid, "text": "Attention"}])
    obj = _obj(api, oid)
    assert obj.height == pytest.approx(height) and obj.width > 60
    fresh = _text(api, text="Attention")
    assert obj.width == pytest.approx(_obj(api, fresh).width)


@pytest.mark.parametrize(("align", "factor"), [("left", 0.0), ("center", 0.5), ("right", 1.0)])
def test_remeasured_label_keeps_its_align_anchor(api, align, factor):
    oid = _text(api, align=align)
    obj = _obj(api, oid)
    anchor = obj.x + factor * obj.width
    width = obj.width
    api.update_objects([{"id": oid, "text": "Attention"}])
    assert obj.width > width
    assert obj.x + factor * obj.width == pytest.approx(anchor)


def test_remeasured_label_with_center_and_one_undo(api, window):
    oid = _text(api)
    index = window.undo_stack.index()
    api.update_objects([{"id": oid, "text": "Attention", "center": [500, 500]}])
    obj = _obj(api, oid)
    assert (obj.x + obj.width / 2, obj.y + obj.height / 2) == pytest.approx((500, 500))
    assert window.undo_stack.index() == index + 1


def test_hand_sized_boxes_keep_their_width_and_auto_multi_line_is_remeasured(api):
    wide = _text(api, width=200)
    api.update_objects([{"id": wide, "text": "Attention"}])
    assert _obj(api, wide).width == 200
    multi = _text(api, text="ab\ncd")
    width = _obj(api, multi).width
    api.update_objects([{"id": multi, "text": "Attention"}])
    assert _obj(api, multi).width > width


# ---------------------------------------------------------------- BLIND-2


def _group(api) -> list[int]:
    return _make(
        api,
        _sized(group="g"),
        _sized(x=50, y=40, group="g"),
        _sized(x=90, y=80, group="g"),
    )


def test_move_arrange_layout_name_the_group_members_left(api):
    a, b, c = _group(api)
    other = _rect(api, x=-200)
    assert api.move_objects([{"id": a, "dx": 5}])["group_members_left"] == [b, c]
    assert "group_members_left" not in api.move_objects([{"id": i, "dx": 5} for i in (a, b, c)])
    assert api.arrange_objects([a, other], "left")["group_members_left"] == [b, c]
    assert api.layout_objects([b, other], mode="row")["group_members_left"] == [a, c]
    assert "group_members_left" not in api.move_objects([{"id": other, "dx": 5}])


@pytest.mark.parametrize("size", [20, 36])
def test_label_resized_by_a_style_change_is_still_measured(api, size):
    oid = _text(api, text="日本語のラベル", font_size=size)
    api.update_objects([{"id": oid, "font_family": "DejaVu Serif"}])
    height = _obj(api, oid).height
    api.update_objects([{"id": oid, "text": "softmax output layer"}])
    assert _obj(api, oid).height < height * 1.5


@pytest.mark.parametrize("tool", ["create_objects", "connect_objects"])
def test_connector_dash_alias_has_a_call(api, tool):
    spec = {"source_point": [0, 0], "target_point": [90, 0], "dash": "dashed"}
    kwargs = (
        {"items": [spec]} if tool == "connect_objects" else {"items": [], "connections": [spec]}
    )
    (error,) = _errors(lambda: getattr(api, tool)(**kwargs))
    assert _send(api, error["corrected_call"])["ok"]


def test_saved_style_has_plain_numbers(api):
    api.apply_style([], style={"stroke_width": np.float32(2)}, save_as="s")
    assert type(api._document.styles["s"]["stroke_width"]) is float
