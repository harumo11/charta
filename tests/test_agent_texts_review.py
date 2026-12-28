"""エージェントが読む文面（ブリッジ・スキーマ・メソッド仕様）のレビュー指摘の回帰テスト。"""

from __future__ import annotations

import ast
import asyncio
import importlib.util
import json
import re
from pathlib import Path

import pytest

from app.agent import methods, schema
from app.agent.api import AgentAPI
from app.agent.exec_env import run_exec

_BRIDGE = Path(__file__).resolve().parents[1] / "tools" / "charta_mcp.py"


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


def _norm(text: str) -> str:
    return re.sub(r"[\s`]", "", text)


def _bridge_tree() -> ast.Module:
    return ast.parse(_BRIDGE.read_text(encoding="utf-8"))


def _instructions() -> str:
    for node in _bridge_tree().body:
        if isinstance(node, ast.Assign) and getattr(node.targets[0], "id", "") == "INSTRUCTIONS":
            return ast.literal_eval(node.value)
    raise AssertionError("INSTRUCTIONS が無い")


def _docs() -> dict[str, str]:
    return {
        n.name: ast.get_docstring(n) or ""
        for n in ast.walk(_bridge_tree())
        if isinstance(n, ast.FunctionDef)
    }


def test_instructions_fit_in_the_client_limit():
    text = _instructions()
    # クライアントは 4,096 文字で切る。
    assert len(text) <= 3900
    assert text.index("## 作法") < text.index("## 落とし穴")
    words = ("result_unknown", "busy", "highlight_objects", "expect_revision", "describe_schema(")
    for word in words:
        assert word in text


def test_critique_paragraph_is_identical_and_states_the_exceptions():
    note = schema._CRITIQUE_NOTE
    for fact in ("塗ったセルの無い grid", "part='label'", "半分以上", "hint", "checks=['overlap']"):
        assert fact in note
    assert note in methods.METHOD_SPECS["critique"].notes
    assert _norm(note) in _norm(_docs()["critique"])
    assert _norm(note) in _norm(AgentAPI.critique.__doc__)


def test_group_and_points_notes_state_the_exceptions():
    assert "part='label'" in schema._GROUP_NOTE
    assert "group_members_left" in schema._GROUP_NOTE
    for word in ("rotation", "at / anchor / center", "smoothing=0", "すでに回転している図形"):
        assert word in schema._POINTS_PX_NOTE
    for tool in ("move_objects", "arrange_objects", "layout_objects"):
        assert any("group_members_left" in n for n in methods.METHOD_SPECS[tool].notes), tool
    assert "group_members_left" in _docs()["move_objects"]


def test_update_objects_docstring_refers_instead_of_repeating():
    head = _norm("points_px は curve / freehand の頂点")
    assert _norm(_BRIDGE.read_text("utf-8")).count(head) == 1
    assert "create_objects" in _docs()["update_objects"]
    assert "幅も測り直す" in _docs()["update_objects"]


def test_batch_note_lists_every_reserved_key():
    note = methods.METHOD_SPECS["create_objects"].batch.note
    for key in schema.RESERVED_KEYS["create_item"]:
        assert key in note


def test_traps_and_alternatives():
    (frame,) = [t for t in schema.TRAPS if t.startswith("rect / ellipse の既定")]
    assert "太い線" in frame
    (align,) = [t for t in schema.TRAPS if t.startswith("既存オブジェクトを別の")]
    assert align.index("dx / dy") < align.index("api.arrange_objects")
    alternative = methods.METHOD_SPECS["duplicate_objects"].alternative
    for word in ("id / z / group_id", "p1 / p2", "connect_objects", "32 点", "400 セル"):
        assert word in alternative


def test_full_schema_states_each_long_note_once(api):
    full = json.dumps(api.describe_schema(), ensure_ascii=False)
    for note in (
        schema._ORTHOGONAL_ANCHOR_NOTE,
        schema._WAYPOINTS_NOTE,
        schema._GRID_NOTE,
        schema._POINTS_PX_NOTE,
        schema._CENTER_NOTE,
    ):
        assert full.count(json.dumps(note, ensure_ascii=False)[1:-1]) == 1, note[:30]
    # 1 メソッドに絞ったときは全文が返る。
    one = api.describe_schema(method="update_objects")["methods"]["update_objects"]
    assert schema._POINTS_PX_NOTE in one["notes"]


def test_outline_replaces_the_objects_array(api):
    ids = [
        o["id"]
        for o in api.create_objects(
            [
                {"type": "rect", "x": 0, "y": 0, "width": 50, "height": 50, "group": "g"},
                {"type": "rect", "x": 60, "y": 0, "width": 50, "height": 50, "group": "g"},
            ]
        )["created"]
    ]
    api.update_objects([{"id": ids[0], "locked": True}])
    api.update_objects([{"id": ids[1], "visible": False}])
    result = api.get_scene(format="outline")
    assert "objects" not in result
    lines = result["outline"].splitlines()
    assert "group" in lines[1]
    group = api._document.object_by_id(ids[0]).group_id
    assert lines[2].split()[3] == str(group)
    assert "locked" in lines[2] and "hidden" in lines[3]


def test_charta_exec_example_runs_with_waypoints_and_locks(api, window):
    created = api.create_objects(
        [
            {"ref": "A", "type": "rect", "x": 100, "y": 100, "width": 100, "height": 80},
            {"ref": "B", "type": "rect", "x": 600, "y": 500, "width": 100, "height": 80},
            {"type": "rect", "x": 900, "y": 100, "width": 100, "height": 80},
        ],
        connections=[{"source_ref": "A", "target_ref": "B", "waypoints": [[400, 140]]}],
    )
    api.update_objects([{"id": created["created"][2]["id"], "locked": True}])
    source = methods.METHOD_SPECS["charta_exec"].example["source"]
    assert run_exec(api, window, source)["ok"]


def test_charta_exec_description_states_the_differences():
    text = _docs()["charta_exec"]
    for word in ("api.render", "api.history", "async_", "20 px", "partial_changes", "tuple"):
        assert word in text


def test_bridge_returns_compact_json(monkeypatch):
    pytest.importorskip("mcp")
    spec = importlib.util.spec_from_file_location("charta_bridge_compact", _BRIDGE)
    bridge = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(bridge)
    payload = {"ok": True, "objects": [{"id": 1, "name": "箱"}]}
    monkeypatch.setattr(bridge._conn, "call", lambda method, params: payload)
    result = asyncio.run(bridge.mcp.call_tool("get_scene", {}))
    assert result.content[0].text == '{"ok":true,"objects":[{"id":1,"name":"箱"}]}'
    assert result.structuredContent == payload


def test_outline_does_not_depend_on_detail(api):
    api.create_objects(
        [
            {"ref": "A", "type": "rect", "x": 0, "y": 0, "width": 50, "height": 50},
            {"ref": "B", "type": "rect", "x": 300, "y": 0, "width": 50, "height": 50},
            {"type": "line", "p1": [0, 200], "p2": [100, 300]},
        ],
        connections=[{"source_ref": "A", "target_ref": "B"}],
    )
    summary = api.get_scene(format="outline")["outline"]
    assert "p1=" in summary and " -> " in summary
    assert api.get_scene(format="outline", detail="full")["outline"] == summary
