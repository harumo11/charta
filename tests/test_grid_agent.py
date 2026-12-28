"""grid のエージェント API（検証・別名・自動寸法・読み取り）。"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

pytest.importorskip("PySide6.QtWidgets")

from app.agent import methods, schema
from app.agent.api import AgentAPI
from app.agent.validate import AgentError
from app.ui.main_window import MainWindow

A, B = "#1F3A5F", "#FFFFFF"


@pytest.fixture
def api(qapp):
    win = MainWindow()
    yield AgentAPI(win)
    win.close()
    win.deleteLater()


def _make(api, **kw):
    result = api.create_objects([{"type": "grid", "x": 10, "y": 20, **kw}])
    return api._document.object_by_id(result["created"][0]["id"])


def _error(api, **kw):
    with pytest.raises(AgentError) as excinfo:
        api.create_objects([{"type": "grid", **kw}])
    (error,) = excinfo.value.to_dict()["errors"]
    return error


@pytest.mark.parametrize(
    ("cells", "code", "extra"),
    [
        ("x", "type_mismatch", {}),
        ([A, B], "type_mismatch", {}),
        ([], "out_of_range", {}),
        ([[], []], "out_of_range", {}),
        ([[A] * 101 for _ in range(100)], "too_many_items", {"maximum": 10000}),
        ([[A, B], [A]], "type_mismatch", {"row": 1, "expected": 2, "actual": 1}),
        ([[A, "red"]], "invalid_color", {"row": 0, "col": 1}),
        ([[A], [A + "\n"]], "invalid_color", {"row": 1, "col": 0}),
        ([[{}]], "invalid_color", {"row": 0, "col": 0}),
        (None, "type_mismatch", {}),
    ],
)
def test_validation_errors(api, cells, code, extra) -> None:
    error = _error(api, cells=cells)
    assert error["code"] == code
    for key, value in extra.items():
        assert error[key] == value


def test_flat_list_message_shows_the_nesting(api) -> None:
    assert "[[...]]" in _error(api, cells=[A, B])["message"]


def test_cell_limit_boundary(api) -> None:
    assert len(_make(api, cells=[[A] * 100 for _ in range(100)]).cells) == 100
    error = _error(api, cells=[[A] * 10001])
    assert error["code"] == "too_many_items"


def test_nothing_is_applied_when_one_item_is_bad(api) -> None:
    before = (api._document.revision, len(api._document.objects))
    with pytest.raises(AgentError):
        api.create_objects([{"type": "grid"}, {"type": "grid", "cells": [["x"]]}])
    assert (api._document.revision, len(api._document.objects)) == before


@pytest.mark.parametrize(
    ("key", "target"),
    [
        ("fill", "cells"),
        ("colors", "cells"),
        ("rows", "cells"),
        ("data", "cells"),
        ("gap", "cell_gap"),
        ("corner_radius", "cell_radius"),
        ("radius", "cell_radius"),
    ],
)
def test_aliases(api, key, target) -> None:
    error = _error(api, **{key: 1})
    assert error["suggestion"] == target
    assert error["code"] in ("key_not_on_type", "unknown_key")


def test_auto_size(api) -> None:
    cells = [[A, B, A], [B, A, B]]
    none = _make(api, cells=cells)
    assert (none.width, none.height) == (3 * 24 + 4, 2 * 24 + 2)
    wide = _make(api, cells=cells, width=304)
    assert (wide.width, wide.height) == (304, 202)
    both = _make(api, cells=cells, width=10, height=20)
    assert (both.width, both.height) == (10, 20)
    default = _make(api)
    assert (default.width, default.height) == (76, 76)


def test_center_and_group(api) -> None:
    result = api.create_objects(
        [
            {"type": "grid", "center": [500, 300], "group": "g"},
            {"type": "text", "text": "1", "center": [500, 300], "group": "g"},
        ]
    )
    obj = api._document.object_by_id(result["created"][0]["id"])
    assert (obj.x + obj.width / 2, obj.y + obj.height / 2) == (500, 300)
    assert obj.group_id == result["groups"]["g"]
    api.update_objects([{"id": obj.id, "center": [100, 100]}])
    assert (obj.x + obj.width / 2, obj.y + obj.height / 2) == (100, 100)


def test_updating_cells_is_one_undo_step(api) -> None:
    obj = _make(api, cells=[[A]])
    index = api._window.undo_stack.index()
    api.update_objects([{"id": obj.id, "cells": [[B, B]]}])
    assert api._window.undo_stack.index() == index + 1 and obj.cells == [[B, B]]
    api.history("undo")
    assert obj.cells == [[A]]


def test_reads(api) -> None:
    small = _make(api, cells=[[A] * 20 for _ in range(20)])
    big = _make(api, cells=[[A] * 21 for _ in range(20)])
    summary = api.get_scene(ids=[small.id])["objects"][0]
    assert summary["grid"] == [20, 20]
    full = {o["id"]: o for o in api.get_scene(detail="full")["objects"]}
    assert full[small.id]["properties"]["cells"] == small.cells
    assert "20 x 21" in full[big.id]["properties"]["cells"]
    assert "cells=20x21" in api.get_scene(format="outline")["outline"]
    assert api.describe_state()["limits"]["grid_cells_max"] == 10_000


def test_schema_and_notes(api) -> None:
    assert schema.all_keys("grid")["cells"]["kind"] == "cell_grid"
    assert schema.all_keys("grid")["cells"]["max_items"] == 10_000
    assert schema._GRID_NOTE in methods.METHOD_SPECS["create_objects"].notes
    bridge = Path(__file__).resolve().parents[1] / "tools" / "charta_mcp.py"

    def norm(text: str) -> str:
        return re.sub(r"[\s`]", "", text)

    assert norm(schema._GRID_NOTE) in norm(bridge.read_text(encoding="utf-8"))
