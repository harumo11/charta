"""エージェントが読む文面が、MCP ツールに無いメソッドを裸の名前で呼ばないこと。

`get_svg` などの一部のメソッドには MCP ツールが無く、`charta_exec` の中の
`api.<名前>` としてだけ呼べる（`methods.API_ONLY_METHODS`）。文面に裸の名前が
残ると、エージェントは存在しないツールを呼びにいく。裸の名前は「呼べる MCP
ツール」という意味に限る。

`mcp` パッケージ無しでも動くよう、ブリッジは AST で読む。
"""

from __future__ import annotations

import ast
import json
import re
from pathlib import Path

import pytest

from app.agent import api as agent_api
from app.agent import methods as agent_methods
from app.agent import schema
from app.model.document import Document

_ROOT = Path(__file__).resolve().parents[1]
_BRIDGE = _ROOT / "tools" / "charta_mcp.py"
_AGENT_SOURCES = sorted((_ROOT / "app" / "agent").glob("*.py"))
_API_ONLY = frozenset(agent_methods.API_ONLY_METHODS)
# re.ASCII: 既定の \w は仮名・漢字も含むので、日本語に隣接する名前を見逃す。
_BARE = re.compile(r"(?<![\w.])(" + "|".join(agent_methods.API_ONLY_METHODS) + r")(?!\w)", re.ASCII)


def _is_tool(node: ast.AST) -> bool:
    return isinstance(node, ast.FunctionDef) and any(
        isinstance(d, ast.Call) and getattr(d.func, "attr", "") == "tool"
        for d in node.decorator_list
    )


@pytest.fixture(scope="module")
def bridge() -> ast.Module:
    return ast.parse(_BRIDGE.read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def tool_names(bridge: ast.Module) -> frozenset[str]:
    return frozenset(node.name for node in ast.walk(bridge) if _is_tool(node))


def _bare(texts: dict[str, str]) -> dict[str, list[str]]:
    found = {where: _BARE.findall(text) for where, text in texts.items()}
    return {where: names for where, names in found.items() if names}


def test_bridge_texts_name_only_exposed_tools(bridge: ast.Module) -> None:
    tools = [node for node in ast.walk(bridge) if _is_tool(node)]
    texts = {node.name: ast.get_docstring(node) or "" for node in tools}
    for node in bridge.body:
        if isinstance(node, ast.Assign) and getattr(node.targets[0], "id", "") == "INSTRUCTIONS":
            texts["INSTRUCTIONS"] = ast.literal_eval(node.value)
    assert "INSTRUCTIONS" in texts
    assert not _bare(texts)


def test_schema_and_method_texts_name_only_exposed_tools() -> None:
    texts = {f"TRAPS[{i}]": trap for i, trap in enumerate(schema.TRAPS)}
    texts["describe_schema"] = json.dumps(schema.describe_schema(Document()), ensure_ascii=False)
    for name, spec in agent_methods.METHOD_SPECS.items():
        texts[f"{name}.summary"] = spec.summary
        texts[f"{name}.alternative"] = spec.alternative
        texts[f"{name}.notes"] = "\n".join(spec.notes)
        if spec.batch is not None:
            notes = [spec.batch.note, *(f.note for f in spec.batch.element)]
            texts[f"{name}.batch"] = "\n".join(notes)
    assert not _bare(texts)


def _docstrings(tree: ast.Module) -> set[int]:
    """docstring（と属性の説明文）の定数ノードの id。"""
    return {
        id(node.value)
        for node in ast.walk(tree)
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant)
    }


def test_runtime_strings_name_only_exposed_tools() -> None:
    """hint / note / suggestion などの実行時の文字列。裸の名前だけの定数（辞書キー等）は除く。"""
    texts: dict[str, str] = {}
    for path in _AGENT_SOURCES:
        tree = ast.parse(path.read_text(encoding="utf-8"))
        skip = _docstrings(tree)
        for node in ast.walk(tree):
            if not isinstance(node, ast.Constant) or not isinstance(node.value, str):
                continue
            if id(node) in skip or node.value in _API_ONLY:
                continue
            texts[f"{path.name}:{node.lineno}:{node.col_offset}"] = node.value
    assert not _bare(texts)


def test_every_literal_corrected_call_names_a_reachable_tool(
    tool_names: frozenset[str],
) -> None:
    unreachable: list[str] = []
    seen_via = 0
    for path in _AGENT_SOURCES:
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not isinstance(node, ast.Dict):
                continue
            entries = {
                key.value: value.value
                for key, value in zip(node.keys, node.values, strict=True)
                if isinstance(key, ast.Constant) and isinstance(value, ast.Constant)
            }
            tool = entries.get("tool")
            if tool is None:
                continue
            if entries.get("via") == "charta_exec":
                seen_via += 1
                assert tool in _API_ONLY, f"{path.name}:{node.lineno}: {tool} に via は要らない"
            elif tool not in tool_names:
                unreachable.append(f"{path.name}:{node.lineno}: {tool}")
    assert not unreachable
    assert seen_via, "via 付きの corrected_call が 1 つも見つからない"


def test_tool_name_tables_point_at_exposed_tools(tool_names: frozenset[str]) -> None:
    for table in (schema.TOOL_ONLY_KEYS, schema._CREATE_TOOLS, agent_api._TOOL_CREATED_TYPES):
        assert set(table.values()) <= tool_names
    for name, spec in agent_methods.METHOD_SPECS.items():
        if spec.deprecated_aliases:
            assert spec.mcp_tool is not None, name


def test_api_only_specs_have_an_alternative_that_names_an_exposed_tool(
    tool_names: frozenset[str],
) -> None:
    assert _API_ONLY
    for name, spec in agent_methods.METHOD_SPECS.items():
        assert bool(spec.alternative) == (spec.mcp_tool is None), name
        if spec.mcp_tool is None:
            words = set(re.findall(r"(?<![\w.])[a-z_]+", spec.alternative))
            assert words & tool_names, f"{name}: alternative に呼べるツール名が無い"
            assert name not in tool_names, f"{name}: MCP ツールがあるのに mcp_tool=None"
        elif spec.mcp_tool:
            assert spec.mcp_tool in tool_names, name
