"""overlap の移動案は、移し先を見て側を選ぶ（枠線の上へ黙って置かない）。"""

from __future__ import annotations

import time
from typing import Any

import pytest
from PySide6.QtWidgets import QApplication

from app.agent import diagnose
from app.agent.api import AgentAPI
from app.ui.main_window import MainWindow


@pytest.fixture
def api(qapp):
    win = MainWindow()
    yield AgentAPI(win)
    win.close()
    win.deleteLater()


def _rect(x: float, y: float, w: float, h: float, **kw: Any) -> dict[str, Any]:
    return {"type": "rect", "x": x, "y": y, "width": w, "height": h, **kw}


def _frame(x: float, y: float, w: float, h: float) -> dict[str, Any]:
    return _rect(x, y, w, h, fill=None, stroke="#555555", stroke_width=2, dash="dash")


def _overlaps(api) -> list[dict[str, Any]]:
    return [f for f in api.critique()["findings"] if f["code"] == "overlap"]


#: 相手 (900,500,200,100) に対する各側の移し先を横切る枠。
_BLOCKERS = {
    "below": _frame(850, 690, 300, 100),
    "above": _frame(850, 310, 300, 100),
    "right_of": _frame(1290, 450, 100, 200),
    "left_of": _frame(610, 450, 100, 200),
}


@pytest.mark.parametrize(
    "blocked,side,position",
    [
        ((), "below", (900.0, 640.0)),
        (("below",), "above", (900.0, 360.0)),
        (("below", "above"), "right_of", (1140.0, 500.0)),
        (("below", "above", "right_of"), "left_of", (660.0, 500.0)),
    ],
)
def test_first_clean_side_is_chosen_and_converges(api, blocked, side, position) -> None:
    api.create_objects(
        [_rect(900, 500, 200, 100), _rect(1000, 550, 200, 100)] + [_BLOCKERS[k] for k in blocked]
    )
    (finding,) = _overlaps(api)
    call = finding["corrected_call"]
    assert call["arguments"]["items"][0]["relative"]["side"] == side
    assert {"below": "下", "above": "上", "right_of": "右", "left_of": "左"}[side] in call["note"]
    api.move_objects(**call["arguments"])
    moved = api._document.objects[1]
    assert (moved.x, moved.y) == position
    assert _overlaps(api) == []


def test_no_call_when_every_side_crosses_an_outline(api) -> None:
    api.create_objects(
        [_rect(900, 500, 200, 100), _rect(1000, 550, 200, 100)] + list(_BLOCKERS.values())
    )
    (finding,) = _overlaps(api)
    assert "corrected_call" not in finding
    assert "枠線" in finding["hint"]


def test_side_that_touches_a_filled_shape_is_skipped(api) -> None:
    api.create_objects(
        [_rect(900, 500, 200, 100), _rect(1000, 550, 200, 100), _rect(900, 700, 200, 100)]
    )
    (finding,) = _overlaps(api)
    assert finding["corrected_call"]["arguments"]["items"][0]["relative"]["side"] == "above"


def test_inside_a_frame_is_fine(api) -> None:
    api.create_objects(
        [_rect(900, 500, 200, 100), _rect(1000, 550, 200, 100), _frame(800, 300, 500, 600)]
    )
    (finding,) = _overlaps(api)
    assert finding["corrected_call"]["arguments"]["items"][0]["relative"]["side"] == "below"


def test_async_picks_the_same_side(api) -> None:
    api.create_objects([_rect(900, 500, 200, 100), _rect(1000, 550, 200, 100), _BLOCKERS["below"]])
    sync = api.critique()["findings"]
    diagnose.invalidate_cache()
    job = api.critique(async_=True)["job"]
    for _ in range(2000):
        QApplication.processEvents()
        job = api.get_job(job["job_id"])
        if job["state"] != "running":
            break
        time.sleep(0.005)
    assert job["result"]["findings"] == sync


def test_locked_mover_gets_no_outline_hint(api) -> None:
    api.create_objects(
        [_rect(900, 500, 200, 100), _rect(1000, 550, 200, 100)] + list(_BLOCKERS.values())
    )
    api._document.objects[1].locked = True
    api._document.revision += 1
    (finding,) = _overlaps(api)
    assert "corrected_call" not in finding
    assert "枠線" not in finding.get("hint", "")
