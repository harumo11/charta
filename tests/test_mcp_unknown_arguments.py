"""ブリッジは、ツールに無い引数を黙って捨てずに拒否する。"""

from __future__ import annotations

import asyncio
import importlib.util
from pathlib import Path

import pytest

pytest.importorskip("mcp")

_BRIDGE = Path(__file__).resolve().parents[1] / "tools" / "charta_mcp.py"


@pytest.fixture
def bridge(monkeypatch):
    spec = importlib.util.spec_from_file_location("charta_bridge_unknown_args", _BRIDGE)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    calls = []

    def call(method, params):
        calls.append((method, params))
        return {"ok": True}

    monkeypatch.setattr(module._conn, "call", call)
    module.calls = calls
    return module


def _run(bridge, name, arguments):
    result = asyncio.run(bridge.mcp.call_tool(name, arguments))
    assert result.isError is (result.structuredContent.get("ok") is False)
    return result.structuredContent


def test_unknown_argument_is_rejected_before_the_rpc(bridge):
    result = _run(bridge, "create_objects", {"items": [], "dry_run": True})
    assert result["ok"] is False
    assert result["code"] == "unknown_argument"
    assert result["unknown"] == ["dry_run"]
    assert "items" in result["allowed"]
    assert bridge.calls == []


def test_api_argument_name_gets_the_bridge_name(bridge):
    result = _run(bridge, "critique", {"async_": True})
    assert result["code"] == "unknown_argument"
    assert result["suggestion"] == {"async_": "run_async"}
    assert bridge.calls == []


def test_near_miss_gets_a_suggestion(bridge):
    result = _run(bridge, "get_scene", {"detial": "full"})
    assert result["suggestion"] == {"detial": "detail"}


def test_known_arguments_pass_through(bridge):
    assert _run(bridge, "critique", {"run_async": False}) == {"ok": True}
    assert len(bridge.calls) == 1


def test_every_tool_accepts_its_own_arguments(bridge):
    for tool in bridge.mcp._tool_manager.list_tools():
        assert (
            bridge.mcp._unknown_arguments(tool.name, dict.fromkeys(tool.parameters["properties"]))
            is None
        )


def test_inline_gets_no_suggestion(bridge):
    result = _run(bridge, "render_canvas", {"inline": True})
    assert result["code"] == "unknown_argument"
    assert "suggestion" not in result
    assert bridge.calls == []
