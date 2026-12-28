"""critique の移動案はグループの一員だけを動かさない（BLIND-3）。"""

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
    return {"type": "rect", "x": x, "y": y, "width": w, "height": h, "stroke": "#000000", **kw}


def _bars(x: float, y: float, group: str) -> list[dict[str, Any]]:
    """帯とその上に立つ 3 本の棒（帯に半分だけ掛かる）。"""
    band = _rect(x, y + 150, 300, 40, group=group)
    bars = [_rect(x + 20 + 90 * i, y + 40 * i, 60, 170 - 40 * i, group=group) for i in range(3)]
    return [band, *bars]


def _overlaps(api) -> list[dict[str, Any]]:
    return [f for f in api.critique()["findings"] if f["code"] == "overlap" and "part" not in f]


def _send(api, findings: list[dict[str, Any]]) -> None:
    for finding in findings:
        call = finding.get("corrected_call")
        if call:
            getattr(api, call["tool"])(**call["arguments"])


def _positions(api) -> dict[int, tuple[float, float]]:
    return {o.id: (o.x, o.y) for o in api._document.objects}


def test_one_call_moves_the_whole_group_and_converges(api) -> None:
    api.create_objects(_bars(200, 100, "a") + _bars(230, 130, "b"))
    before = _positions(api)
    found = _overlaps(api)
    assert found
    calls = [f["corrected_call"] for f in found if "corrected_call" in f]
    assert len(calls) == 1
    moved = {item["id"] for item in calls[0]["arguments"]["items"]}
    groups = {o.id: o.group_id for o in api._document.objects}
    assert moved in [{i for i in groups if groups[i] == g} for g in set(groups.values())]
    assert all("hint" in f for f in found if "corrected_call" not in f)
    _send(api, found)
    assert _overlaps(api) == []
    assert not [f for f in api.critique()["findings"] if f["code"] in ("clipped", "occluded")]
    after = _positions(api)
    shifts = {(after[i][0] - before[i][0], after[i][1] - before[i][1]) for i in moved}
    assert len(shifts) == 1
    assert all(after[i] == before[i] for i in before.keys() - moved)


def test_no_call_when_the_group_does_not_fit_below(api) -> None:
    api.create_objects(_bars(200, 700, "a") + _bars(230, 730, "b"))
    found = _overlaps(api)
    assert found
    assert [f for f in found if "corrected_call" in f] == []
    assert all("グループ" in f["hint"] for f in found)


def test_clipped_group_is_moved_as_a_whole_once(api) -> None:
    api.create_objects(_bars(-30, 100, "a"))
    found = [f for f in api.critique()["findings"] if f["code"] == "clipped"]
    assert len(found) >= 2
    calls = [f["corrected_call"] for f in found if "corrected_call" in f]
    assert [len(c["arguments"]["items"]) for c in calls] == [4]
    _send(api, found)
    assert [f for f in api.critique()["findings"] if f["code"] == "clipped"] == []


def test_overlapping_shapes_get_a_group_hint(api) -> None:
    api.create_objects([_rect(200, 250, 300, 40), _rect(240, 140, 60, 170)])
    (finding,) = _overlaps(api)
    assert "order_objects(ids=[1, 2], action='group')" in finding["hint"]
    api.order_objects(ids=[1, 2], action="group")
    assert _overlaps(api) == []


def test_async_critique_matches_sync(api) -> None:
    api.create_objects(_bars(200, 100, "a") + _bars(230, 130, "b"))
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
