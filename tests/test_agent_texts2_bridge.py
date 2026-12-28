"""ブリッジの引数名の案内・廃止ツールの案内・expect_revision と、直した文面の回帰テスト。"""

from __future__ import annotations

import ast
import asyncio
import importlib.util
from pathlib import Path

import pytest

from app.agent import methods, schema
from app.agent.api import AgentAPI
from app.agent.exec_env import run_exec
from app.agent.validate import AgentError

_BRIDGE = Path(__file__).resolve().parents[1] / "tools" / "charta_mcp.py"


@pytest.fixture
def bridge(monkeypatch):
    pytest.importorskip("mcp")
    spec = importlib.util.spec_from_file_location("charta_bridge_texts2", _BRIDGE)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    calls = []

    def call(method, params):
        calls.append((method, params))
        return {"ok": True}

    monkeypatch.setattr(module._conn, "call", call)
    module.calls = calls
    return module


@pytest.fixture
def window(qapp, tmp_path, monkeypatch):
    monkeypatch.setenv("CHARTA_CONFIG_DIR", str(tmp_path))
    from app.ui.main_window import MainWindow

    win = MainWindow()
    yield win
    win.close()
    win.deleteLater()


@pytest.fixture
def api(window):
    return AgentAPI(window)


def _docs() -> dict[str, str]:
    tree = ast.parse(_BRIDGE.read_text(encoding="utf-8"))
    return {
        n.name: ast.get_docstring(n) or "" for n in ast.walk(tree) if isinstance(n, ast.FunctionDef)
    }


def test_every_deprecated_alias_is_suggested_by_the_bridge(bridge):
    checked = 0
    for name, spec in methods.METHOD_SPECS.items():
        for old, new in spec.deprecated_aliases.items():
            tool = spec.mcp_tool or name
            error = bridge.mcp._unknown_arguments(tool, {old: 1})
            assert error["suggestion"] == {old: new}, (tool, old)
            checked += 1
    assert checked >= 6


def test_mask_image_id_alias_and_no_cross_tool_alias(bridge):
    assert bridge.mcp._unknown_arguments("mask_image", {"id": 1})["suggestion"] == {
        "id": "object_id"
    }
    assert bridge.mcp._unknown_arguments("get_scene", {"format": "outline"}) is None
    assert bridge.mcp._unknown_arguments("create_objects", {"connections": []}) is None
    assert bridge.mcp._unknown_arguments("delete_objects", {"id": 1})["suggestion"] == {"id": "ids"}


@pytest.mark.parametrize("key", ["group", "ref", "type", "center", "at", "points_px", "anchor"])
def test_item_key_at_top_level_is_sent_into_items(bridge, key):
    error = bridge.mcp._unknown_arguments("create_objects", {"items": [], key: 1})
    assert "items の各要素" in error["message"]
    assert "suggestion" not in error


def test_item_key_message_is_only_for_tools_that_take_it(bridge):
    error = bridge.mcp._unknown_arguments("update_objects", {"items": [], "group": "g"})
    assert "items の各要素" not in error["message"]


@pytest.mark.parametrize("name", methods.API_ONLY_METHODS)
def test_removed_tool_points_at_charta_exec(bridge, name):
    arguments = {"ids": [1], "force": True, "gap_y": None}
    result = asyncio.run(bridge.mcp.call_tool(name, arguments))
    assert result.isError
    body = result.structuredContent
    assert body["code"] == "tool_moved"
    call = body["corrected_call"]
    assert call["tool"] == "charta_exec"
    assert call["arguments"]["source"] == f"print(api.{name}(**{arguments!r}))"
    assert bridge.calls == []


def test_moved_tool_table_matches_the_api_only_methods(bridge):
    assert bridge._MOVED_TOOLS == set(methods.API_ONLY_METHODS)


def test_tool_moved_source_runs_as_python(bridge, api, window):
    api.create_objects([{"type": "rect", "x": 0, "y": 0, "width": 50, "height": 50}])
    oid = api.get_scene()["objects"][0]["id"]
    arguments = {"ids": [oid], "select": True, "undo_label": None}
    result = asyncio.run(bridge.mcp.call_tool("duplicate_objects", arguments))
    source = result.structuredContent["corrected_call"]["arguments"]["source"]
    assert run_exec(api, window, source)["ok"]
    assert len(api.get_scene()["objects"]) == 2


@pytest.mark.parametrize("method", ["delete_objects", "order_objects"])
def test_expect_revision_guards_delete_and_order(api, method):
    api.create_objects([{"type": "rect", "x": 0, "y": 0, "width": 50, "height": 50}])
    scene = api.get_scene()
    ids = [scene["objects"][0]["id"]]
    args = (ids,) if method == "delete_objects" else (ids, "back")
    with pytest.raises(AgentError) as caught:
        getattr(api, method)(*args, expect_revision=scene["revision"] - 1)
    assert caught.value.code == "revision_conflict"
    assert len(api.get_scene()["objects"]) == 1
    assert getattr(api, method)(*args, expect_revision=scene["revision"])["ok"]


def test_bridge_passes_expect_revision(bridge):
    asyncio.run(bridge.mcp.call_tool("delete_objects", {"ids": [1], "expect_revision": 3}))
    asyncio.run(
        bridge.mcp.call_tool("order_objects", {"ids": [1], "action": "back", "expect_revision": 4})
    )
    assert [p["expect_revision"] for _, p in bridge.calls] == [3, 4]
    for name in ("delete_objects", "order_objects", "create_objects", "connect_objects"):
        assert name in bridge.INSTRUCTIONS.split("expect_revision")[1].split("\n## ")[0], name


def test_critique_note_states_the_current_rules():
    note = schema._CRITIQUE_NOTE
    for fact in (
        "curve / freehand",
        "8px 以上",
        "半透明の線",
        "下・上・右・左",
        "ロック済みを含むグループには案を付けない",
        "別々の 2 グループ",
        "外側の半分",
    ):
        assert fact in note
    assert "動かせる全員" not in note


def test_texts_state_the_follow_rules():
    update = "\n".join(methods.METHOD_SPECS["update_objects"].notes)
    for text in (update, _docs()["update_objects"].replace("\n", "")):
        for fact in ("改行を含む複数行", "math は左上を保つ", "bbox", "group_members_left"):
            assert fact in text, fact
        assert "複数行の text は幅を保つ" not in text


def test_texts_state_members_left_and_locked_rules():
    for name in ("arrange_objects", "layout_objects"):
        assert "ロック済みで除いたもの" in "\n".join(methods.METHOD_SPECS[name].notes), name
    arrange = "\n".join(methods.METHOD_SPECS["arrange_objects"].notes)
    assert "グループに属さないロック済み" in arrange
    assert any("グループに属さないロック済み" in t for t in schema.TRAPS)
    assert "ロック済み" in "\n".join(methods.METHOD_SPECS["apply_style"].notes)


def test_small_text_requests():
    move = methods.METHOD_SPECS["move_objects"]
    assert "0 でも null でもない" in move.batch.note
    assert "0 でも null でもない" in _docs()["move_objects"]
    assert "invalid_enum" in schema._ANCHOR_NOTE
    assert "invalid_enum" in _docs()["connect_objects"]
    assert "renamed_argument" not in "\n".join(methods.METHOD_SPECS["export_file"].notes)
    assert "run_async=True" in "\n".join(methods.METHOD_SPECS["critique"].notes)
    assert "落とし穴" in "\n".join(methods.METHOD_SPECS["describe_schema"].notes)
