"""T 字の矢じり `bar`・connector の始端矢じり/角丸のエージェント API（offscreen）。"""

from __future__ import annotations

from typing import Any

import pytest

from app.agent.api import AgentAPI
from app.agent.validate import AgentError
from app.ui.main_window import MainWindow

_HEADS = ["none", "triangle", "open", "circle", "bar"]


@pytest.fixture
def window(qapp: Any) -> Any:
    import shiboken6

    w = MainWindow()
    w.resize(900, 700)
    w.show()
    yield w
    if shiboken6.isValid(w):
        w.close()


@pytest.fixture
def api(window: Any) -> AgentAPI:
    return AgentAPI(window)


def _two_rects(api: AgentAPI) -> list[int]:
    result = api.create_objects(
        [
            {"type": "rect", "x": 100.0, "y": 100.0, "width": 80.0, "height": 40.0},
            {"type": "rect", "x": 500.0, "y": 300.0, "width": 80.0, "height": 40.0},
        ]
    )
    return [entry["id"] for entry in result["created"]]


@pytest.mark.parametrize("type_name", ["line", "arrow", "connector"])
def test_schema_offers_bar(api: AgentAPI, type_name: str) -> None:
    described = api.describe_schema(type=type_name)
    props = {p["key"]: p for p in described["object_types"][type_name]["properties"]}
    for key in ("arrow_start", "arrow_end"):
        assert props[key]["access"] == "edit"
        assert list(props[key]["options"]) == _HEADS


def test_schema_has_connector_corner_radius(api: AgentAPI) -> None:
    described = api.describe_schema(type="connector")
    props = {p["key"]: p for p in described["object_types"]["connector"]["properties"]}
    assert props["corner_radius"]["access"] == "edit"
    assert props["corner_radius"]["minimum"] == 0.0


def test_connect_objects_accepts_start_head_and_radius(api: AgentAPI, window: Any) -> None:
    a, b = _two_rects(api)
    result = api.connect_objects(
        [{"source_id": a, "target_id": b, "arrow_start": "bar", "corner_radius": 12}]
    )
    obj = window.scene.document.object_by_id(result["created"][0]["id"])
    assert (obj.arrow_start, obj.arrow_end, obj.corner_radius) == ("bar", "triangle", 12.0)


def test_create_objects_connections_accept_start_head_and_radius(
    api: AgentAPI, window: Any
) -> None:
    result = api.create_objects(
        [
            {"ref": "A", "type": "rect", "x": 0, "y": 0, "width": 80, "height": 40},
            {"ref": "B", "type": "rect", "x": 300, "y": 200, "width": 80, "height": 40},
        ],
        connections=[
            {
                "source_ref": "A",
                "target_ref": "B",
                "arrow_start": "circle",
                "arrow_end": "bar",
                "corner_radius": 8.0,
            }
        ],
    )
    obj = window.scene.document.object_by_id(result["connectors"][0]["id"])
    assert (obj.arrow_start, obj.arrow_end, obj.corner_radius) == ("circle", "bar", 8.0)


def test_update_objects_and_apply_style_change_them(api: AgentAPI, window: Any) -> None:
    a, b = _two_rects(api)
    cid = api.connect_objects([{"source_id": a, "target_id": b}])["created"][0]["id"]
    obj = window.scene.document.object_by_id(cid)

    api.update_objects([{"id": cid, "arrow_start": "open", "corner_radius": 6}])
    assert (obj.arrow_start, obj.corner_radius) == ("open", 6.0)

    before = window.undo_stack.index()
    result = api.apply_style(ids=[cid], style={"arrow_start": "bar", "corner_radius": 20.0})
    assert result["styled"][0]["applied"] == ["arrow_start", "corner_radius"]
    assert result["styled"][0]["skipped"] == []
    assert window.undo_stack.index() == before + 1
    assert (obj.arrow_start, obj.corner_radius) == ("bar", 20.0)
    window.undo_stack.undo()
    assert (obj.arrow_start, obj.corner_radius) == ("open", 6.0)


@pytest.mark.parametrize(
    ("key", "value"), [("arrow_start", "tee"), ("corner_radius", -1.0), ("arrow_end", "Bar")]
)
def test_invalid_values_are_rejected_without_applying(
    api: AgentAPI, window: Any, key: str, value: Any
) -> None:
    a, b = _two_rects(api)
    before = window.undo_stack.index()
    with pytest.raises(AgentError):
        api.connect_objects([{"source_id": a, "target_id": b, key: value}])
    assert window.undo_stack.index() == before
