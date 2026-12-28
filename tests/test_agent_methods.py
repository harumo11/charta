"""`app/agent/methods.py`（RPC メソッドの引数形状スキーマ）のテスト。

このテストが今回の改修の寿命を決める。特に
`test_corrected_calls_bind_to_the_real_signature` は「エラーが提示する修正案が
古い」という実地の失敗そのものの再発防止が目的なので、恒久的に守ること。
"""

from __future__ import annotations

import inspect
from pathlib import Path
from typing import Any

import pytest

from app.agent import methods as agent_methods
from app.agent import schema, validate
from app.agent.api import AgentAPI, method_signatures
from app.agent.exec_env import NAMESPACE_NAMES, build_namespace
from app.agent.host import available_methods
from app.agent.validate import AgentError
from app.model.objects import OBJECT_REGISTRY
from app.ui.main_window import MainWindow

# --------------------------------------------------------------------------
# フィクスチャ（test_agent_api.py と同じ形）
# --------------------------------------------------------------------------


@pytest.fixture
def window(qapp: Any) -> Any:
    import shiboken6

    w = MainWindow()
    w.resize(900, 700)
    w.show()
    yield w
    if shiboken6.isValid(w):
        w.close()


@pytest.fixture
def api(window: Any) -> AgentAPI:
    return AgentAPI(window)


# --------------------------------------------------------------------------
# 層の分離
# --------------------------------------------------------------------------


def test_methods_layer_does_not_import_qt() -> None:
    """`app.agent.methods` は PySide6 も `app.agent.api` も import しない。

    後者を import すると `app.agent.schema` -> `app.agent.api` の逆流と同じ理由で
    循環になる（`api.py` が `methods.py` を import する向きだけが許される）。
    """
    import ast

    source = Path("app/agent/methods.py").read_text(encoding="utf-8")
    tree = ast.parse(source)
    imported_modules: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported_modules.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported_modules.add(node.module)
            imported_modules.update(f"{node.module}.{alias.name}" for alias in node.names)
    assert not any(mod.startswith("PySide6") for mod in imported_modules)
    assert "app.agent.api" not in imported_modules


# --------------------------------------------------------------------------
# METHOD_SPECS の網羅性・整合性
# --------------------------------------------------------------------------


def test_every_rpc_method_has_a_spec() -> None:
    """新しい RPC メソッドを足すとこのテストが落ちる（ドキュメント忘れ検出）。"""
    assert available_methods() - {"ping"} == set(agent_methods.METHOD_SPECS)


def test_critique_spec_lists_every_diagnostic_code() -> None:
    """レビュー所見#4: `invisible` 追加後、`describe_schema(method="critique")`
    が返す説明文（summary + notes）の列挙が古いままだと、エージェントは新しい
    診断コードの存在も `checks` への渡し方も発見できない。
    """
    from app.graphics import diagnostics

    spec = agent_methods.METHOD_SPECS["critique"]
    text = spec.summary + " ".join(spec.notes)
    for code in diagnostics.CHECK_NAMES:
        assert code in text, f"critique の説明文に診断コード {code!r} が無い"


def test_declared_params_match_signatures() -> None:
    """`deprecated_aliases` の旧引数名は、実際の `AgentAPI` シグネチャに実在すること。

    トラップ引数を消したのに宣言が残る／その逆、のどちらも検出する。
    """
    signatures = method_signatures()
    for name, spec in agent_methods.METHOD_SPECS.items():
        if spec.host_only:
            assert name not in signatures
            continue
        assert name in signatures
        param_names = {p["name"] for p in signatures[name]}
        for old in spec.deprecated_aliases:
            assert old in param_names, f"{name}: {old!r} が実シグネチャに無い"


def test_batch_param_is_always_named_items() -> None:
    """バッチメソッドの配列引数は必ず `items`（統一を機械保証する）。"""
    signatures = method_signatures()
    for name, spec in agent_methods.METHOD_SPECS.items():
        if spec.batch is None:
            continue
        assert spec.batch.param == "items"
        assert signatures[name][0]["name"] == "items"


def test_batch_element_fields_are_real_keys_or_reserved() -> None:
    """バッチ要素の各フィールドは、予約キーか、いずれかの型の実プロパティであること。"""
    reserved_union: set[str] = set()
    for keys in schema.RESERVED_KEYS.values():
        reserved_union |= set(keys)

    for name, spec in agent_methods.METHOD_SPECS.items():
        if spec.batch is None:
            continue
        for f in spec.batch.element:
            assert f.key in reserved_union or schema.types_with_key(
                f.key
            ), f"{name}: フィールド {f.key!r} は予約キーでも実プロパティでもない"


def test_examples_bind_to_the_real_signature() -> None:
    """`example` はそのまま送れる実例であること（陳腐化検出の主力）。"""
    for name, spec in agent_methods.METHOD_SPECS.items():
        if spec.host_only or not spec.example:
            continue
        sig = inspect.signature(getattr(AgentAPI, name))
        sig.bind(None, **spec.example)  # 例外を投げないことを確認する


def test_deprecated_aliases_actually_raise(api: AgentAPI) -> None:
    """**旧引数名だけ**を送るのが、古い API を覚えたエージェントの唯一の呼び方。

    items も一緒に渡すと現実には起きない形しか検証できず、実運用では素の
    TypeError（type_mismatch）に潰れて corrected_call が届かなくなる。
    """
    for name, spec in agent_methods.METHOD_SPECS.items():
        for old in spec.deprecated_aliases:
            call = getattr(api, name)
            with pytest.raises(AgentError) as excinfo:
                call(**{old: []})
            assert (
                excinfo.value.code == "renamed_argument"
            ), f"{name}({old}=...) が renamed_argument にならない"
            assert excinfo.value.extra["corrected_call"]["tool"] == name


def test_deprecated_params_are_marked_in_the_method_schema(api: AgentAPI) -> None:
    """廃止引数は params に残るが、印が無いと「使ってよい引数」に見えて誤誘導する。"""
    for name, spec in agent_methods.METHOD_SPECS.items():
        if spec.host_only or not spec.deprecated_aliases:
            continue
        params = api.describe_schema(method=name)["methods"][name]["params"]
        by_name = {p["name"]: p for p in params}
        for old, new in spec.deprecated_aliases.items():
            assert by_name[old]["deprecated"] is True, f"{name}.{old} に廃止の印が無い"
            assert by_name[new]["deprecated"] is False, f"{name}.{new}（改名先）に廃止の印"


# --------------------------------------------------------------------------
# corrected_call の恒久的な陳腐化検出（本丸）
# --------------------------------------------------------------------------


def _assert_corrected_call_is_valid(corrected: dict[str, Any]) -> None:
    tool = corrected["tool"]
    assert tool in agent_methods.METHOD_SPECS, f"未知のツールを指す corrected_call: {tool!r}"
    # MCP ツールの無いメソッドは charta_exec から呼ぶと分かる印が要る。
    if agent_methods.METHOD_SPECS[tool].mcp_tool is None:
        assert corrected.get("via") == "charta_exec", f"{tool}: via が無い"
    else:
        assert "via" not in corrected, f"{tool}: MCP ツールがあるのに via がある"
    arguments = corrected.get("arguments")
    if arguments is None:
        return
    spec = agent_methods.METHOD_SPECS[tool]
    if spec.host_only:
        return
    sig = inspect.signature(getattr(AgentAPI, tool))
    # 値の型までは要求しない（プレースホルダ文字列のこともある）。
    # キー名が実引数であることだけを bind_partial で検証する。
    sig.bind_partial(None, **arguments)


def test_corrected_calls_bind_to_the_real_signature(api: AgentAPI) -> None:
    """validate.py / api.py が生成しうる全 corrected_call を集めて検証する。

    「エラーが提示する修正案が古い」のが今回潰した実地の失敗そのものなので、
    ここが恒久的な再発防止線になる。
    """
    corrected_calls: list[dict[str, Any]] = []

    # 1) _wrong_geometry_error: endpoints 分岐（move_objects へ誘導）
    _, errors = validate.validate_values("arrow", {"x": 1}, obj_id=23)
    assert errors[0].code == "wrong_geometry_key"
    corrected_calls.append(errors[0].extra["corrected_call"])

    # 2) _wrong_geometry_error: connector 分岐（connect_objects へ誘導、arguments 無し）
    _, errors = validate.validate_values("connector", {"x": 1})
    assert errors[0].code == "wrong_geometry_key"
    corrected_calls.append(errors[0].extra["corrected_call"])

    # 3) renamed_argument: 全バッチメソッド分
    for method, old, new in (
        ("create_objects", "objects", "items"),
        ("update_objects", "updates", "items"),
        ("move_objects", "moves", "items"),
        ("connect_objects", "connections", "items"),
    ):
        err = validate.renamed_argument(method, old, new)
        corrected_calls.append(err.extra["corrected_call"])

    # 4) update_objects の legacy {id, set} 形
    oid = api.create_objects([{"type": "rect", "x": 0, "y": 0, "width": 10, "height": 10}])[
        "created"
    ][0]["id"]
    with pytest.raises(AgentError) as excinfo:
        api.update_objects([{"id": oid, "set": {"fill": "#00ff00"}}])
    corrected_calls.append(excinfo.value.to_dict()["errors"][0]["corrected_call"])

    # 5) create_objects の items で connector を作ろうとした拒否
    with pytest.raises(AgentError) as excinfo:
        api.create_objects([{"type": "connector"}])
    corrected_calls.append(excinfo.value.to_dict()["errors"][0]["corrected_call"])

    # 6) layout_objects の grid で columns を忘れた場合
    with pytest.raises(AgentError) as excinfo:
        api.layout_objects(ids=[oid], mode="grid")
    corrected_calls.append(excinfo.value.to_dict()["corrected_call"])

    # 7) apply_style: 束の指定が無い／両方ある
    with pytest.raises(AgentError) as excinfo:
        api.apply_style(ids=[oid])
    corrected_calls.append(excinfo.value.to_dict()["corrected_call"])

    # 8) apply_style: 見た目でないキーを渡した
    with pytest.raises(AgentError) as excinfo:
        api.apply_style(ids=[oid], style={"x": 10})
    corrected_calls.append(excinfo.value.to_dict()["errors"][0]["corrected_call"])

    # 9) apply_style: ids が空なのに save_as が無い
    with pytest.raises(AgentError) as excinfo:
        api.apply_style(ids=[], style={"fill": "#ffffff"})
    corrected_calls.append(excinfo.value.to_dict()["corrected_call"])

    # 10) critique が返す修正案（診断コードごとに 1 種類）
    corrected_calls.extend(_critique_corrected_calls())

    # 11) 経由点: 値の形の誤り・別名のキー・line に書いた・to で置こうとした・紙の外
    made = api.connect_objects(
        [{"source_id": oid, "target_point": [300, 300], "waypoints": [[-40, 100]]}]
    )
    cid = made["created"][0]["id"]
    for items in ([{"id": cid, "waypoints": [5, 6]}], [{"id": cid, "via": [[5, 6]]}]):
        with pytest.raises(AgentError) as excinfo:
            api.update_objects(items)
        corrected_calls.append(excinfo.value.to_dict()["errors"][0]["corrected_call"])
    with pytest.raises(AgentError) as excinfo:
        api.create_objects([{"type": "line", "p1": [0, 0], "p2": [9, 9], "waypoints": [[9, 0]]}])
    corrected_calls.append(excinfo.value.to_dict()["errors"][0]["corrected_call"])
    with pytest.raises(AgentError) as excinfo:
        api.move_objects([{"id": cid, "to": [0, 0]}])
    corrected_calls.append(excinfo.value.to_dict()["corrected_call"])
    findings = api.critique(checks=["clipped"], ids=[cid])["findings"]
    corrected_calls.append(findings[0]["corrected_call"])

    # 2026-09-25: `invisible` 診断コードの追加で 1 件、レビュー所見#2 で curve 用の
    # `invisible` サンプルをもう 1 件増やしたので、21 + 2 = 23 件。ラベルに他の線が
    # 掛かる所見の 1 件を足して 24 件。経由点の 5 件を足して 29 件。
    # line に waypoints（connector で書けないキーは引き継がない）・route 別名・
    # ロック済みへの force=true の案。
    with pytest.raises(AgentError) as excinfo:
        api.create_objects(
            [{"type": "line", "p1": [0, 0], "p2": [9, 9], "waypoints": [[5, 0]], "rotation": 3}]
        )
    corrected_calls.append(excinfo.value.to_dict()["errors"][0]["corrected_call"])
    for force, values in (
        (False, {"route": [[0, 0], [5, 5], [9, 9]]}),
        (True, {"via": [[5, 5]]}),
    ):
        cid = api.create_objects(
            [], connections=[{"source_point": [0, 0], "target_point": [9, 9], "locked": force}]
        )["connectors"][0]["id"]
        with pytest.raises(AgentError) as excinfo:
            api.update_objects([{"id": cid, **values}], force=force)
        corrected_calls.append(excinfo.value.to_dict()["errors"][0]["corrected_call"])

    # 配置指定（points_px / center / group）の 13 件を足して 45 件。
    corrected_calls.extend(_placement_corrected_calls(api, oid))

    assert len(corrected_calls) == 45
    for corrected in corrected_calls:
        _assert_corrected_call_is_valid(corrected)


def _placement_corrected_calls(api: AgentAPI, rect_id: int) -> list[dict[str, Any]]:
    """points_px / center / group のエラーが返す `corrected_call` を全種類集める。"""
    made = api.create_objects(
        [
            {"type": "curve", "points_px": [[0, 0], [9, 9]]},
            {"type": "line", "p1": [0, 0], "p2": [9, 0]},
        ]
    )["created"]
    curve, line = made[0]["id"], made[1]["id"]
    pts = [[0, 0], [9, 9]]
    calls: list[dict[str, Any]] = []

    def collect(send: Any) -> None:
        with pytest.raises(AgentError) as excinfo:
            send()
        calls.append(excinfo.value.to_dict()["errors"][0]["corrected_call"])

    for item in (
        {"type": "curve", "points_px": pts, "x": 1},
        {"type": "rect", "center": [1, 1], "x": 1},
        {"type": "curve", "points": [[10, 10], [90, 10]]},
        {"type": "curve", "points_px": [{"x": 0, "y": 0}, {"x": 9, "y": 9}]},
        {"type": "polygon", "points_px": pts},
        {"type": "polygon"},
    ):
        collect(lambda item=item: api.create_objects([item]))
    for oid, values in (
        (curve, {"points_px": pts, "x": 1}),
        (curve, {"points": [[10, 10], [90, 10]]}),
        (line, {"center": [1, 1]}),
        (line, {"points_px": pts}),
        (rect_id, {"group": "g"}),
        (rect_id, {"group_id": 1}),
    ):
        collect(lambda oid=oid, values=values: api.update_objects([{"id": oid, **values}]))
    collect(
        lambda: api.connect_objects([{"source_id": rect_id, "target_point": [1, 1], "group": "g"}])
    )
    return calls


def _critique_corrected_calls() -> list[dict[str, Any]]:
    """`diagnose.suggest_fix` が生成しうる全 corrected_call を、診断コードごとに集める。

    `critique` の価値は「そのまま送り返せば直る呼び出し」を返すことなので、
    ここが古くなると機能そのものが嘘になる。全コードを網羅していることも
    同時に確かめる。
    """
    from app.agent import diagnose
    from app.graphics import diagnostics

    artboard = diagnostics.ArtboardSnapshot(
        width_px=1920.0, height_px=1080.0, width_mm=170.0, target_dpi=300, background="#ffffff"
    )
    obj = diagnostics.ObjectSnapshot(
        id=1,
        type="text",
        name="t",
        box=(0.0, 0.0, 100.0, 50.0),
        rotation=0.0,
        opacity=1.0,
        visible=True,
        z_index=0,
        color="#777777",
        font_size=4.0,
        text="x",
        text_natural_size=(200.0, 80.0),
    )
    # 2026-09-25 追加（契約 §担当C・項目3）: `invisible` は rect/ellipse/curve が
    # 塗りも線も持たない場合の診断。text 用の obj とは別の id を使う。
    invisible_obj = diagnostics.ObjectSnapshot(
        id=3,
        type="rect",
        name="r",
        box=(0.0, 0.0, 100.0, 50.0),
        rotation=0.0,
        opacity=1.0,
        visible=True,
        z_index=1,
        fill=None,
        stroke=None,
        stroke_width=0.0,
    )
    # 2026-09-25 追加（レビュー所見#2）: curve は `invisible` の修正案が rect と
    # 違う分岐（fill を一切提案しない）を通るので、専用のサンプルで
    # `test_corrected_calls_bind_to_the_real_signature` にも通す。
    invisible_curve = diagnostics.ObjectSnapshot(
        id=4,
        type="curve",
        name="c",
        box=(0.0, 0.0, 100.0, 50.0),
        rotation=0.0,
        opacity=1.0,
        visible=True,
        z_index=2,
        fill=None,
        stroke=None,
        stroke_width=0.0,
    )
    # 線のラベルに他の線・他のラベルが掛かる所見（`part="label"`）。
    labeled_connector = diagnostics.ObjectSnapshot(
        id=5,
        type="connector",
        name="k",
        box=(200.0, 500.0, 700.0, 0.0),
        rotation=0.0,
        opacity=1.0,
        visible=True,
        z_index=3,
        label="a",
        label_font_size=30.0,
        label_background="#ffffff",
        label_box=(500.0, 480.0, 100.0, 40.0),
        label_points=((200.0, 500.0), (900.0, 500.0)),
        arrow_size=12.0,
        line_width=2.0,
    )
    snapshot = diagnostics.DocumentSnapshot(
        artboard=artboard, objects=(obj, invisible_obj, invisible_curve, labeled_connector)
    )
    samples = [
        {"code": "offscreen", "id": 1},
        # clipped は「収まる大きさか」で修正のしかたが変わるので両方見る。
        {"code": "clipped", "id": 1, "bbox": [1850.0, 10.0, 100.0, 50.0], "fits": True},
        {"code": "degenerate", "id": 1},
        {"code": "overlap", "id": 1, "other_id": 2},
        {"code": "occluded", "id": 1, "by": 2},
        {"code": "text_overflow", "id": 1},
        {"code": "low_contrast", "id": 1, "background": "#ffffff"},
        {"code": "small_text", "id": 1},
        {"code": "invisible", "id": 3},
        {"code": "invisible", "id": 4},
        {"code": "overlap", "id": 5, "part": "label", "other_id": 2, "other_part": "line"},
    ]
    assert {s["code"] for s in samples} == set(
        diagnostics.CHECK_NAMES
    ), "診断コードを増やしたら修正案もここも増やすこと"
    calls = [diagnose.suggest_fix(sample, snapshot) for sample in samples]
    assert all(call is not None for call in calls), "全コードに修正案があること"
    # curve の invisible 修正案は fill を一切提案しない（開曲線が塗りの塊になるため。
    # レビュー所見#2）。
    curve_call = calls[samples.index({"code": "invisible", "id": 4})]
    assert "fill" not in curve_call["arguments"]["items"][0]
    # アートボードより大きくて動かしても直らない clipped は、縮める案を返す。
    oversized = diagnose.suggest_fix(
        {"code": "clipped", "id": 1, "bbox": [-100.0, -100.0, 4000.0, 2000.0], "fits": False},
        snapshot,
    )
    assert oversized is not None and oversized["tool"] == "update_objects"
    calls.append(oversized)
    return calls


# --------------------------------------------------------------------------
# describe_schema(method=...) の絞り込み
# --------------------------------------------------------------------------


def test_describe_schema_can_be_narrowed_by_method(api: AgentAPI) -> None:
    result = api.describe_schema(method="connect_objects")
    assert set(result["methods"]) == {"connect_objects"}
    assert "object_types" not in result
    assert "traps" not in result and "units" in result and "artboard" in result

    with pytest.raises(AgentError) as excinfo:
        api.describe_schema(method="no_such_method")
    assert excinfo.value.code == "unknown_method"
    assert "no_such_method" not in excinfo.value.extra["available"]
    assert set(excinfo.value.extra["available"]) == set(agent_methods.METHOD_SPECS)


def test_describe_schema_unnarrowed_includes_full_methods_and_object_types(
    api: AgentAPI,
) -> None:
    result = api.describe_schema()
    assert set(result["methods"]) == set(agent_methods.METHOD_SPECS)
    assert set(result["object_types"]) == set(OBJECT_REGISTRY)
    assert "charta_exec" in result["methods"]


def test_describe_schema_type_only_omits_methods(api: AgentAPI) -> None:
    result = api.describe_schema(type="rect")
    assert "methods" not in result
    assert set(result["object_types"]) == {"rect"}


# --------------------------------------------------------------------------
# charta_exec の名前空間ドキュメントの陳腐化検出
# --------------------------------------------------------------------------


def test_exec_namespace_doc_matches_build_namespace(api: AgentAPI, window: Any) -> None:
    namespace = build_namespace(api, window)
    assert set(namespace) - {"__name__", "__builtins__"} == set(NAMESPACE_NAMES)

    described = agent_methods.describe_methods(method_signatures(), only="charta_exec")
    notes_text = " ".join(described["methods"]["charta_exec"]["notes"])
    for name in NAMESPACE_NAMES:
        assert name in notes_text


def test_api_only_method_says_how_to_call_it(api: AgentAPI, window: Any) -> None:
    window._agent_exec_enabled = True
    entry = api.describe_schema(method="layout_objects")["methods"]["layout_objects"]
    assert entry["mcp_tool"] is None
    assert entry["via"] == "charta_exec"
    assert entry["call"] == "api.layout_objects(...)"
    assert entry["alternative"]
    assert entry["params"]
    hint = api.describe_state()["capabilities"]["exec"]["hint"]
    assert "api_only_methods" in hint and "api.<名前>" in hint


def test_api_only_method_without_exec_points_at_the_alternative(api: AgentAPI, window: Any) -> None:
    window._agent_exec_enabled = False
    entry = api.describe_schema(method="layout_objects")["methods"]["layout_objects"]
    assert entry["via"] is None
    assert entry["alternative"]
    everything = api.describe_schema()["methods"]
    assert everything["apply_style"]["via"] is None
    assert "alternative" in api.describe_state()["capabilities"]["exec"]["hint"]


def test_tool_names_are_reported_only_where_they_differ(api: AgentAPI) -> None:
    methods = api.describe_schema()["methods"]
    assert methods["render"]["mcp_tool"] == "render_canvas"
    assert methods["history"]["mcp_tool"] == "undo_redo"
    assert "mcp_tool" not in methods["create_objects"]
    assert methods["charta_exec"]["api_only_methods"] == list(agent_methods.API_ONLY_METHODS)
    exec_info = api.describe_state()["capabilities"]["exec"]
    assert exec_info["api_only_methods"] == list(agent_methods.API_ONLY_METHODS)
