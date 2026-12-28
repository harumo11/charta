"""charta_exec のウォッチドッグと undo マクロの回帰テスト。"""

from __future__ import annotations

import sys
import time
from typing import Any

import pytest

from app.agent.api import AgentAPI
from app.agent.exec_env import run_exec
from app.agent.validate import AgentError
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


finished: list[bool] = []


def app_side_busy(seconds: float = 0.3) -> None:
    """スクリプトの外のコード（Qt から呼ばれる app のコードに相当）。"""
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        pass
    finished.append(True)


def _timeout_error(api: AgentAPI, window: Any, source: str) -> dict[str, Any]:
    with pytest.raises(AgentError) as info:
        run_exec(api, window, source, timeout_s=0.1)
    return info.value.to_dict()["error"]


@pytest.mark.parametrize("tail", ["\nwhile True:\n    pass", ""], ids=["loop", "last-statement"])
def test_watchdog_does_not_raise_outside_the_script(api: AgentAPI, window: Any, tail: str) -> None:
    finished.clear()
    source = f"import sys\nsys.modules[{__name__!r}].app_side_busy()" + tail
    assert __name__ in sys.modules
    assert _timeout_error(api, window, source)["type"] == "ExecTimeout"
    assert finished == [True]


@pytest.mark.parametrize(
    "source",
    [
        "while True:\n    pass",
        "def f():\n    while True:\n        pass\nf()",
        "exec('while True:\\n    pass')",
    ],
    ids=["loop", "function", "nested-exec"],
)
def test_script_loops_still_time_out(api: AgentAPI, window: Any, source: str) -> None:
    started = time.monotonic()
    assert _timeout_error(api, window, source)["type"] == "ExecTimeout"
    assert time.monotonic() - started < 2.0


@pytest.mark.parametrize("fail_at", [1, 2], ids=["lazy-macro", "guarded-begin"])
def test_exception_right_after_begin_macro_leaves_no_open_macro(
    api: AgentAPI, window: Any, monkeypatch: pytest.MonkeyPatch, fail_at: int
) -> None:
    api.create_objects([{"type": "rect"}])
    undo = window.undo_stack
    real = undo.beginMacro
    calls = 0

    def begin(text: str) -> None:
        nonlocal calls
        real(text)
        calls += 1
        if calls == fail_at:
            raise RuntimeError("interrupted")

    monkeypatch.setattr(undo, "beginMacro", begin)
    with pytest.raises(AgentError):
        run_exec(api, window, "undo.beginMacro('m')\nundo.endMacro()")
    assert undo.canUndo()
    while undo.canUndo():
        undo.undo()
    assert not window.scene.document.objects
