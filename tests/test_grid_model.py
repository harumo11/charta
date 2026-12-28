"""grid オブジェクトのモデル（既定値・往復・手書きファイルの正規化・複製の独立）。"""

from __future__ import annotations

from app.agent.api import AgentAPI
from app.model.objects import (
    DEFAULT_SHAPE_FILL,
    BaseObject,
    default_grid_cells,
    new_object,
    normalize_grid_cells,
)
from app.ui.main_window import MainWindow


def test_defaults() -> None:
    obj = new_object("grid", 1)
    assert obj.cells == [[DEFAULT_SHAPE_FILL] * 3 for _ in range(3)]
    assert (obj.cell_gap, obj.cell_radius, obj.cell_stroke, obj.cell_stroke_width) == (
        2.0,
        0.0,
        None,
        1.0,
    )
    assert (obj.stroke, obj.stroke_width, obj.GEOMETRY) == (None, 2.0, "box")


def test_round_trip_is_equal() -> None:
    obj = new_object(
        "grid",
        1,
        width=80.0,
        height=40.0,
        cells=[["#112233", None], [None, "#445566"]],
        cell_stroke="#000000",
    )
    assert BaseObject.from_dict(obj.to_dict()) == obj


def test_normalize_grid_cells() -> None:
    assert normalize_grid_cells([["#ffffff"], ["#000000", "#FF0000"]]) == [
        ["#ffffff", None],
        ["#000000", "#FF0000"],
    ]
    assert normalize_grid_cells([["red", 5, "#ffffff\n", "#12345", {}]]) == [[None] * 5]
    assert normalize_grid_cells(["#ffffff", ["#000000"]]) == [[None], ["#000000"]]
    for junk in (None, "abc", 3, [], [[]], [1, 2]):
        assert normalize_grid_cells(junk) == [[None]]


def test_normalize_is_applied_on_load() -> None:
    d = {"type": "grid", "id": 1, "cells": [["#ffffff"], []]}
    assert BaseObject.from_dict(d).cells == [["#ffffff"], [None]]


def test_default_objects_do_not_share_lists() -> None:
    a, b = new_object("grid", 1), new_object("grid", 2)
    assert a.cells is not b.cells and a.cells[0] is not b.cells[0]
    assert default_grid_cells()[0] is not default_grid_cells()[0]


def test_editing_a_duplicate_leaves_the_original_unchanged(qapp) -> None:
    win = MainWindow()
    try:
        api = AgentAPI(win)
        (created,) = api.create_objects([{"type": "grid"}])["created"]
        (copy,) = api.duplicate_objects([created["id"]])["created"]
        cells = [["#000000"]]
        api.update_objects([{"id": copy["id"], "cells": cells}])
        original = api._document.object_by_id(created["id"])
        assert original.cells == [[DEFAULT_SHAPE_FILL] * 3 for _ in range(3)]
        assert api._document.object_by_id(copy["id"]).cells == cells
    finally:
        win.close()
        win.deleteLater()
