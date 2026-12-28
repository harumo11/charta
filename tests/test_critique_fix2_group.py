"""グループ移動の案と、グループ化の hint。"""

from __future__ import annotations

from typing import Any

import pytest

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


def _overlaps(api) -> list[dict[str, Any]]:
    return [f for f in api.critique()["findings"] if f["code"] == "overlap"]


def _pairs(api) -> set[tuple[int, int]]:
    return {tuple(sorted((f["id"], f["other_id"]))) for f in _overlaps(api)}


@pytest.mark.parametrize("hidden", [False, True])
def test_group_with_a_locked_member_gets_no_move(api, hidden) -> None:
    api.create_objects(
        [
            _rect(550, 200, 200, 100),
            _rect(200, 100, 400, 300, fill="#ffffff", stroke="#000000", group="plot"),
            _rect(520, 250, 60, 150, group="plot"),
        ]
    )
    axes = api._document.objects[1]
    axes.locked = True
    axes.visible = not hidden
    api._document.revision += 1
    found = _overlaps(api)
    assert found
    assert [f for f in found if "corrected_call" in f] == []
    assert all("ロック済み" in f["hint"] for f in found)


def _two_groups(api, shift: float) -> None:
    """2 つのグループがそれぞれ別の相手に掛かる。`shift` が 0 なら移し先がぶつかる。"""
    api.create_objects(
        [
            _rect(300, 200, 200, 100),
            _rect(600 + shift, 200, 200, 100),
            _rect(150, 260, 250, 60, group="x"),
            _rect(480, 260, 100, 60, group="x"),
            _rect(700 + shift, 260, 250, 60, group="y"),
            _rect(1010 + shift, 260, 100, 60, group="y"),
        ]
    )


@pytest.mark.parametrize("shift,expected", [(0, 1), (700, 2)])
def test_two_group_moves_do_not_land_on_each_other(api, shift, expected) -> None:
    _two_groups(api, shift)
    before = _pairs(api)
    calls = [f["corrected_call"] for f in _overlaps(api) if "corrected_call" in f]
    assert len(calls) == expected
    for call in calls:
        api.move_objects(**call["arguments"])
    assert _pairs(api) <= before


def test_group_move_that_deepens_a_graze_is_not_offered(api) -> None:
    api.create_objects(
        [
            _rect(400, 200, 200, 100),
            _rect(650, 315, 55, 200),
            _rect(400, 260, 200, 60, group="g"),
            _rect(700, 260, 100, 60, group="g"),
        ]
    )
    (finding,) = _overlaps(api)
    assert "corrected_call" not in finding


def test_no_hint_that_merges_two_groups(api) -> None:
    api.create_objects(
        [
            _rect(100, 100, 300, 200, group="a"),
            _rect(100, 500, 100, 40, group="a"),
            _rect(240, 240, 300, 200, group="b"),
            _rect(600, 500, 100, 40, group="b"),
        ]
    )
    (finding,) = _overlaps(api)
    assert "order_objects" not in finding.get("hint", "")


def test_no_hint_when_a_group_caption_is_under_the_loose_shape(api) -> None:
    api.create_objects(
        [
            _rect(100, 100, 300, 200, group="a"),
            {"type": "text", "x": 250, "y": 310, "text": "n = 20", "group": "a"},
            _rect(240, 240, 300, 200),
        ]
    )
    (finding,) = _overlaps(api)
    assert "order_objects" not in finding.get("hint", "")
