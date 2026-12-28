"""grid の診断: すき間の下の文字色（GRID-1）と、線だけの grid の overlap（GRID-4）。"""

from __future__ import annotations

from typing import Any

import pytest

from app.agent.api import AgentAPI
from app.ui.main_window import MainWindow

NAVY = "#1F3A5F"


@pytest.fixture
def api(qapp):
    win = MainWindow()
    yield AgentAPI(win)
    win.close()
    win.deleteLater()


def _findings(api, *items: dict[str, Any], checks: list[str] | None = None) -> list[dict]:
    api.create_objects(list(items))
    return api.critique(checks=checks)["findings"]


def _solid(rows: int = 4, cols: int = 4, **kw: Any) -> dict[str, Any]:
    cells = [[NAVY] * cols for _ in range(rows)]
    return {"type": "grid", "x": 300, "y": 300, "width": 400, "height": 300, "cells": cells, **kw}


def _title(color: str, kind: str = "text", **kw: Any) -> dict[str, Any]:
    key = "latex" if kind == "math" else "text"
    base = {"type": kind, key: "xy", "center": [500, 450], "color": color, "font_size": 30}
    return {**base, **kw}


@pytest.mark.parametrize("checks", [None, ["low_contrast"]])
@pytest.mark.parametrize("kind", ["text", "math"])
@pytest.mark.parametrize("shape", [(2, 2), (4, 4), (3, 4)])
def test_title_over_a_cell_gap_is_judged_against_the_cells(api, shape, kind, checks) -> None:
    found = _findings(api, _solid(*shape), _title("#FFFFFF", kind), checks=checks)
    assert [f for f in found if f["code"] == "low_contrast"] == []


def test_dark_title_over_a_cell_gap_is_reported(api) -> None:
    found = _findings(api, _solid(), _title("#000000"), checks=["low_contrast"])
    assert [f["background"] for f in found] == [NAVY]


@pytest.mark.parametrize("color,codes", [("#000000", []), ("#FFFFFF", ["low_contrast"])])
def test_label_in_a_wide_gutter_is_judged_against_the_page(api, color, codes) -> None:
    title = _title(color, text="a", font_size=18)
    found = _findings(api, _solid(2, 2, cell_gap=80), title, checks=["low_contrast"])
    assert [f["code"] for f in found] == codes


def test_rotated_grid_gap(api) -> None:
    found = _findings(api, _solid(rotation=30), _title("#FFFFFF"), checks=["low_contrast"])
    assert found == []


def _lines(**kw: Any) -> dict[str, Any]:
    base = {"type": "grid", "x": 340, "y": 260, "width": 360, "height": 240, "cell_gap": 0}
    return {**base, "cells": [[None] * 3] * 3, "cell_stroke": "#000000", **kw}


def _numbers() -> list[dict[str, Any]]:
    return [
        {"type": "text", "text": "0.30", "font_size": 24, "center": [400 + 120 * c, 300 + 80 * r]}
        for r in range(3)
        for c in range(3)
    ]


@pytest.mark.parametrize("checks", [None, ["overlap"]])
@pytest.mark.parametrize("gap", [0, 4])
def test_lines_only_grid_over_numbers_is_a_table(api, gap, checks) -> None:
    assert _findings(api, *_numbers(), _lines(cell_gap=gap), checks=checks) == []


@pytest.mark.parametrize("checks", [None, ["overlap"]])
@pytest.mark.parametrize(
    "grid,x",
    [(_lines(), 440), (_lines(cell_gap=4), 440), (_lines(cell_stroke=None, stroke=NAVY), 340)],
)
def test_grid_line_through_a_number_is_reported(api, grid, x, checks) -> None:
    text = {"type": "text", "text": "0.30", "font_size": 24, "center": [x, 300]}
    found = _findings(api, text, grid, checks=checks)
    assert "overlap" in [f["code"] for f in found]


@pytest.mark.parametrize("over", [_lines(), _lines(cell_stroke=None, stroke="#000000")])
def test_lines_only_grid_hides_no_filled_shape(api, over) -> None:
    back = {"type": "rect", "x": 300, "y": 300, "width": 400, "height": 120}
    assert _findings(api, back, over) == []


def test_invisible_grid_gives_only_invisible(api) -> None:
    back = {"type": "rect", "x": 300, "y": 300, "width": 400, "height": 120}
    line = {"type": "line", "p1": [340, 100], "p2": [340, 560], "label": "label"}
    found = _findings(api, back, _lines(cell_stroke=None), line)
    assert [f["code"] for f in found if f.get("part") != "label"] == ["invisible"]
    assert [f for f in found if f.get("part") == "label" and f.get("other_id") == 2] == []
