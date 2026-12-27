"""型名 "arrow" から新しく作るときの既定の矢じり。"""

from __future__ import annotations

from typing import Any

import pytest

from app.agent.api import AgentAPI
from app.model.objects import BaseObject, LineObject, new_object


def test_new_object_arrow_has_head_and_line_does_not() -> None:
    assert new_object("arrow", 1).arrow_end == "triangle"
    assert new_object("arrow", 1).arrow_start == "none"
    assert new_object("line", 2).arrow_end == "none"
    assert new_object("arrow", 3, arrow_end="none").arrow_end == "none"
    assert new_object("arrow", 4, arrow_end="bar").arrow_end == "bar"


def test_loading_saved_objects_is_unchanged() -> None:
    assert BaseObject.from_dict({"id": 1, "type": "arrow"}).arrow_end == "none"
    saved = LineObject(id=2, type="arrow").to_dict()
    assert BaseObject.from_dict(saved).arrow_end == "none"


@pytest.fixture
def api(qapp: Any, tmp_path: Any, monkeypatch: pytest.MonkeyPatch) -> Any:
    monkeypatch.setenv("CHARTA_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path / "run"))
    from app.ui.main_window import MainWindow

    window = MainWindow()
    yield AgentAPI(window)
    window.close()


def test_agent_create_objects_uses_the_default(api: Any) -> None:
    result = api.create_objects(
        items=[
            {"type": "arrow", "p1": [0, 0], "p2": [100, 0]},
            {"type": "arrow", "p1": [0, 20], "p2": [100, 20], "arrow_end": "none"},
            {"type": "line", "p1": [0, 40], "p2": [100, 40]},
        ]
    )
    assert result["ok"]
    heads = [obj.arrow_end for obj in api._window.scene.document.objects]
    assert heads == ["triangle", "none", "none"]
