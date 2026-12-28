"""最終確認で残った指摘の回帰テスト（型名・接続の別名・付け替え時のアンカー・文字）。"""

from __future__ import annotations

import json
from typing import Any

import pytest

from app.agent.api import AgentAPI
from app.agent.validate import AgentError
from app.graphics.routing import connector_endpoints_from_model, line_endpoints_from_model
from app.model.geometry import bounding_box
from app.ui.main_window import MainWindow


@pytest.fixture
def window(qapp: Any) -> Any:
    import shiboken6

    w = MainWindow()
    w.show()
    yield w
    if shiboken6.isValid(w):
        w.close()


@pytest.fixture
def api(window: Any) -> AgentAPI:
    return AgentAPI(window)


def _mk(api: AgentAPI, *items: dict[str, Any]) -> list[int]:
    return [c["id"] for c in api.create_objects(list(items))["created"]]


def _box(x: float, y: float = 180) -> dict[str, Any]:
    return {"type": "rect", "x": x, "y": y, "width": 100, "height": 40}


def _first_error(info: pytest.ExceptionInfo[AgentError]) -> dict[str, Any]:
    return info.value.extra["errors"][0]


@pytest.mark.parametrize("type_name", [["rect"], {}, {"a": 1}])
def test_unhashable_type_is_reported_as_unknown_type(api: AgentAPI, type_name: Any) -> None:
    with pytest.raises(AgentError) as info:
        api.create_objects([{"type": type_name, "x": 1}])
    error = _first_error(info)
    assert error["code"] == "unknown_type"
    assert "rect" in error["allowed"]


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("circle", "ellipse"),
        ("oval", "ellipse"),
        ("square", "rect"),
        ("box", "rect"),
        ("rectangle", "rect"),
        ("path", "curve"),
    ],
)
def test_type_aliases(api: AgentAPI, name: str, expected: str) -> None:
    with pytest.raises(AgentError) as info:
        api.create_objects([{"type": name}])
    assert _first_error(info)["suggestion"] == expected
    with pytest.raises(AgentError) as info:
        api.describe_schema(type=name)
    assert info.value.extra["suggestion"] == expected


def test_start_end_on_connections_are_renamed(api: AgentAPI) -> None:
    items = [{"ref": "A", **_box(0)}, {"ref": "B", **_box(400)}]
    with pytest.raises(AgentError) as info:
        api.create_objects(items, connections=[{"start": "A", "end": "B"}])
    assert [e["suggestion"] for e in info.value.extra["errors"]] == ["source_ref", "target_ref"]
    call = _first_error(info)["corrected_call"]
    assert api.create_objects(**call["arguments"])["ok"]
    a, b = _mk(api, _box(0, 500), _box(400, 500))
    with pytest.raises(AgentError) as info:
        api.connect_objects([{"start": a, "end": b}])
    assert [e["suggestion"] for e in info.value.extra["errors"]] == ["source_id", "target_id"]


def test_arrowhead_like_start_is_not_taken_as_a_ref(api: AgentAPI) -> None:
    a, b = _mk(api, _box(0), _box(400))
    with pytest.raises(AgentError) as info:
        api.create_objects(
            connections=[{"source_id": a, "target_id": b, "start": "triangle"}], items=[]
        )
    assert _first_error(info)["suggestion"] != "source_ref"
    with pytest.raises(AgentError) as info:
        api.create_objects([_box(0, 600)], connections=[{"source_id": a, "end": "Z"}])
    assert _first_error(info)["suggestion"] == "target_ref"


def test_line_items_keep_start_end_as_points(api: AgentAPI) -> None:
    with pytest.raises(AgentError) as info:
        api.create_objects([{"type": "line", "start": [0, 0], "end": [10, 10]}])
    call = str(info.value.to_dict())
    assert "p1" in call and "source_point" not in call and "source_ref" not in call


def _connector(api: AgentAPI, cid: int) -> Any:
    return api._document.object_by_id(cid)


@pytest.mark.parametrize(
    ("first", "anchor", "second"),
    [("line", "start", "rect"), ("rect", "left", "line")],
)
def test_retarget_resets_stale_anchor(
    api: AgentAPI, window: Any, first: str, anchor: str, second: str
) -> None:
    shapes = {
        "line": {"type": "line", "p1": [800, 200], "p2": [900, 200]},
        "rect": _box(800),
    }
    src, old, new = _mk(api, _box(300), shapes[first], {**shapes[second]})
    cid = api.connect_objects(
        [{"source_id": src, "target_id": old, "target_anchor": anchor, "routing": "straight"}]
    )["created"][0]["id"]
    result = api.update_objects([{"id": cid, "target_id": new}])
    assert result["updated"][0]["changed"] == ["target_anchor", "target_id"]
    assert _connector(api, cid).target_anchor == "nearest"
    document = api._document
    _start, end = connector_endpoints_from_model(document, _connector(api, cid))
    box = bounding_box(document.object_by_id(new))
    if second == "rect":
        assert end[0] == pytest.approx(box[0])  # 中心（850）ではなく手前の辺
    else:
        assert tuple(end) == pytest.approx((800, 200))
    window.undo_stack.undo()
    assert (_connector(api, cid).target_id, _connector(api, cid).target_anchor) == (old, anchor)


def test_retarget_line_binding_resets_stale_anchor(api: AgentAPI) -> None:
    other, box = _mk(api, {"type": "line", "p1": [0, 0], "p2": [100, 0]}, _box(800))
    (line,) = _mk(
        api,
        {"type": "line", "p1": [0, 100], "p2": [50, 100], "p1_id": other, "p1_anchor": "end"},
    )
    result = api.update_objects([{"id": line, "p1_id": box}])
    assert "p1_anchor" in result["updated"][0]["changed"]
    assert _connector(api, line).p1_anchor == "nearest"
    start, _end = line_endpoints_from_model(api._document, _connector(api, line))
    assert start[0] == pytest.approx(800)


def test_retarget_keeps_valid_anchor_and_written_anchor(api: AgentAPI) -> None:
    src, old, new = _mk(api, _box(0), _box(300), _box(600))
    cid = api.connect_objects([{"source_id": src, "target_id": old, "target_anchor": "left"}])[
        "created"
    ][0]["id"]
    result = api.update_objects([{"id": cid, "target_id": new}])
    assert result["updated"][0]["changed"] == ["target_id"]
    assert _connector(api, cid).target_anchor == "left"


def test_connect_refs_give_a_note_only(api: AgentAPI) -> None:
    (b,) = _mk(api, _box(0))
    with pytest.raises(AgentError) as info:
        api.connect_objects([{"source_ref": "A", "target_id": b, "label": "q"}])
    call = _first_error(info)["corrected_call"]
    assert "arguments" not in call and call["note"]


BAD = "a\ud800b"


@pytest.mark.parametrize(
    "item",
    [
        {"type": "text", "text": BAD},
        {"type": "rect", "name": BAD},
        {"type": "math", "latex": BAD},
        {"type": "line", "label": BAD},
        {"type": "grid", "cells": [[BAD]]},
    ],
)
def test_lone_surrogate_is_rejected_on_create(api: AgentAPI, item: dict[str, Any]) -> None:
    with pytest.raises(AgentError) as info:
        api.create_objects([item])
    code = "invalid_color" if "cells" in item else "invalid_value"
    assert _first_error(info)["code"] == code
    json.dumps(info.value.to_dict(), ensure_ascii=False).encode("utf-8", errors="replace")
    assert not api._document.objects


def test_lone_surrogate_is_rejected_on_update_and_style(api: AgentAPI) -> None:
    (t,) = _mk(api, {"type": "text", "text": "ok"})
    with pytest.raises(AgentError) as info:
        api.update_objects([{"id": t, "text": BAD}])
    assert _first_error(info)["code"] == "invalid_value"
    assert "保存できない文字" in _first_error(info)["message"]
    for call in (
        {"ids": [t], "style": {"color": "#000000"}, "save_as": BAD},
        {"ids": [], "style": {"font_family": BAD}, "save_as": "x"},
    ):
        with pytest.raises(AgentError):
            api.apply_style(**call)
    assert not api._document.styles


@pytest.mark.parametrize("value", [["rect"], {}])
def test_describe_schema_rejects_non_string_names(api: AgentAPI, value: Any) -> None:
    for key, code in (("type", "unknown_type"), ("method", "type_mismatch")):
        with pytest.raises(AgentError) as info:
            api.describe_schema(**{key: value})
        assert info.value.code == code
