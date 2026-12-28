"""grid の診断（文字の重なり・コントラスト・不可視・遮蔽・経路の障害物）。"""

from __future__ import annotations

from typing import Any

import pytest

pytest.importorskip("PySide6.QtWidgets")

from app.agent.api import AgentAPI
from app.graphics.routing import model_connector_route
from app.ui.main_window import MainWindow

DARK, LIGHT = "#000000", "#FFFFFF"


@pytest.fixture
def api(qapp):
    win = MainWindow()
    yield AgentAPI(win)
    win.close()
    win.deleteLater()


def _make(api, *items: dict[str, Any]) -> list[int]:
    return [c["id"] for c in api.create_objects(list(items))["created"]]


def _findings(api, code: str, **kw: Any) -> list[dict[str, Any]]:
    return [f for f in api.critique(checks=[code], **kw)["findings"] if f["code"] == code]


def _grid(**kw: Any) -> dict[str, Any]:
    base = {"type": "grid", "x": 200, "y": 200, "width": 400, "height": 200, "cell_gap": 0}
    return {**base, **kw}


def _text(cx: float, cy: float, **kw: Any) -> dict[str, Any]:
    return {"type": "text", "text": "42", "center": [cx, cy], **kw}


def test_text_and_math_on_cells_are_not_overlaps(api) -> None:
    _make(
        api,
        _grid(cells=[[LIGHT, DARK]]),
        _text(300, 300),
        {"type": "math", "latex": "x", "center": [500, 300], "color": LIGHT},
    )
    assert _findings(api, "overlap") == []


@pytest.mark.parametrize("rotation", [0, 90, 270])
def test_contrast_uses_the_cell_colour(api, rotation) -> None:
    # 中心 (400, 300)。90 度（時計回り）で左のセルは上へ、270 度では下へ回る。
    dark, light = {
        0: ((300, 300), (500, 300)),
        90: ((400, 200), (400, 400)),
        270: ((400, 400), (400, 200)),
    }[rotation]
    ids = _make(
        api,
        _grid(cells=[[DARK, LIGHT]], rotation=rotation),
        _text(*dark, color=DARK),
        _text(*light, color=DARK),
    )
    assert [f["id"] for f in _findings(api, "low_contrast")] == [ids[1]]


def test_null_cell_falls_through_to_what_is_below(api) -> None:
    ids = _make(
        api,
        {"type": "rect", "x": 200, "y": 200, "width": 400, "height": 200, "fill": DARK},
        _grid(cells=[[None, LIGHT]]),
        _text(300, 300, color=DARK),
    )
    assert [f["id"] for f in _findings(api, "low_contrast")] == [ids[2]]


def test_invisible_fix_converges(api) -> None:
    (gid,) = _make(api, _grid(cells=[[None, None]]))
    (finding,) = _findings(api, "invisible")
    call = finding["corrected_call"]
    assert getattr(api, call["tool"])(**call["arguments"])["ok"]
    assert _findings(api, "invisible") == []
    assert api._document.object_by_id(gid).stroke is not None


@pytest.mark.parametrize("kw", [{"cell_stroke": DARK}, {"stroke": DARK}, {"cells": [[LIGHT]]}])
def test_drawn_grid_is_not_invisible(api, kw) -> None:
    _make(api, _grid(**{"cells": [[None]], **kw}))
    assert _findings(api, "invisible") == []


@pytest.mark.parametrize(
    ("kw", "occludes"),
    [
        ({"cells": [[LIGHT, DARK]]}, True),
        ({"cells": [[LIGHT, None]]}, False),
        ({"cells": [[LIGHT, DARK]], "cell_gap": 4}, False),
        ({"cells": [[LIGHT, DARK]], "cell_radius": 8}, False),
    ],
)
def test_only_a_solid_grid_occludes(api, kw, occludes) -> None:
    _make(
        api,
        {"type": "rect", "x": 250, "y": 250, "width": 100, "height": 50},
        _grid(**kw),
    )
    assert bool(_findings(api, "occluded")) is occludes


def test_overflow_on_a_grid_has_no_corrected_call(api) -> None:
    _make(
        api,
        _grid(cells=[[LIGHT]], width=60, height=60),
        {"type": "text", "text": "42", "x": 190, "y": 205, "width": 100, "height": 45},
    )
    findings = _findings(api, "text_overflow")
    (on_grid,) = [f for f in findings if f.get("kind") == "host_shape"]
    assert on_grid["host_id"] == api._document.objects[0].id
    assert "corrected_call" not in on_grid


def test_connector_routes_around_a_grid_and_screen_matches_model(api) -> None:
    ids = _make(
        api,
        {"type": "rect", "x": 100, "y": 450, "width": 100, "height": 100},
        {"type": "rect", "x": 900, "y": 450, "width": 100, "height": 100},
        _grid(x=400, y=380, width=300, height=240, cells=[[None, None]], stroke=DARK),
    )
    api.connect_objects([{"source_id": ids[0], "target_id": ids[1]}])
    conn = api._document.objects[-1]
    item = api._window.scene.item_for(conn)
    api._window.scene._reroute_connectors()
    route = model_connector_route(api._document, conn)
    assert [tuple(p) for p in item._points] == pytest.approx([tuple(p) for p in route])
    assert any(not 380 <= y <= 620 for _, y in route)
