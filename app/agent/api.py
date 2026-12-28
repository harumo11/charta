"""AgentAPI: エージェント制御の公開ファサード（GUI スレッド上でのみ呼ぶ）。

すべてのメソッドが JSON にできる `dict` を返し、失敗は `AgentError` を送出する。
`host.py`（ソケット）と `exec_env.py`（charta_exec）はこの上に乗るだけなので、
テストはここに集中させられる。

不変条件:

* 座標は常にアートボード px。画像 px を扱うのは `render` の戻り値だけで、
  そこには `region` / `scale_x` / `scale_y` / 変換式が必ず同梱される。
* **1 呼び出し = 1 undo マクロ**（ラベルは `AI: …`）。コマンドが 1 個なら
  マクロを開かない（空マクロは履歴に幽霊エントリを残す）。
* **検証が全件通るまで 1 つも適用しない。** 検証は純粋関数なので中断コストが
  ゼロで、エージェントのリトライが冪等になる。
* 既存経路（`EditController` / `commands` / `serialize` / `export`）を呼ぶだけで、
  ロジックを再実装しない。特にコネクタ端点の固定化は絶対に書き直さない。
"""

from __future__ import annotations

import base64
import difflib
import inspect
import json
import math
from collections.abc import Iterator
from contextlib import contextmanager
from typing import TYPE_CHECKING, Any

from PySide6.QtCore import QBuffer, QByteArray, QRectF, QTimer
from PySide6.QtGui import QFont, QUndoCommand

from app.agent import diagnose, exec_env, paths, render, schema
from app.agent import methods as agent_methods
from app.agent.validate import (
    ANCHOR_VALUES,
    COORDINATE_LIMIT,
    UNSAVABLE_TEXT_MESSAGE,
    AgentError,
    FieldError,
    Placement,
    add_connection_enum_call,
    anchor_alias,
    batch_error,
    check_coordinate,
    check_groups,
    check_locked,
    check_number,
    check_type_name,
    has_lone_surrogate,
    plain,
    renamed_argument,
    shape_name_error,
    validate_item,
)
from app.agent.validate import validate_values as _validate_values
from app.commands.commands import (
    AddObjectCommand,
    ReorderCommand,
    SetArtboardCommand,
    SetGeometryCommand,
    SetPropertyCommand,
    SetStylesCommand,
)
from app.export.line_label import (
    RouteMemo,
    has_label,
    memo_bounding_box,
    memo_connector_endpoints,
    memo_route,
    memo_route_bounding_box,
    model_label_box,
    visual_bounding_box,
)
from app.export.pdf_exporter import export_pdf
from app.export.png_exporter import export_png
from app.export.svg_exporter import document_to_svg, export_svg
from app.graphics import curves, diagnostics
from app.graphics.grid import natural_size, rows_of
from app.graphics.routing import (
    connector_endpoints_from_model,
    line_endpoints_from_model,
    resolved_bounding_box,
)
from app.model import styles
from app.model.document import Artboard, Document, Physical
from app.model.geometry import bounding_box, carried_waypoints, translate_geom
from app.model.objects import (
    MAX_GRID_CELLS,
    MAX_WAYPOINTS,
    OBJECT_REGISTRY,
    BaseObject,
    GridObject,
    binding_slots,
    default_grid_cells,
    new_object,
)
from app.model.properties import PROPERTIES
from app.model.serialize import PROJECT_JSON_NAME, load_document, resolve_asset_path
from app.prefs import (
    ARTBOARD_DPI_MAX,
    ARTBOARD_DPI_MIN,
    ARTBOARD_PX_MAX,
    ARTBOARD_PX_MIN,
)
from app.scene import arrange
from app.scene.items.box_follow import box_follow_geometry

if TYPE_CHECKING:
    from app.ui.main_window import MainWindow

#: set_artboard の width_mm の上限。px の最大値を dpi の最小値で割った約 7056mm を含む。
_ARTBOARD_MM_LIMIT = 10000.0

#: 1 回のバッチで扱える上限（レイテンシではなく暴走の歯止め）。
CREATE_BATCH_MAX = 200
UPDATE_BATCH_MAX = 500
#: get_scene(detail="full") が cells をそのまま返すセル数の上限。
GRID_CELLS_INLINE_MAX = 400

#: `get_svg` の返却バイト数上限（画像は Base64 で丸ごと入るため）。
SVG_MAX_BYTES = 100_000

#: undo ラベルの接頭辞。人間が履歴でエージェントの仕業を識別できるようにする。
UNDO_PREFIX = "AI: "

_ALIGN_MODES = ("left", "right", "top", "bottom", "center_h", "center_v")
_ARRANGE_ACTIONS = (*_ALIGN_MODES, "distribute_h", "distribute_v")
_ORDER_ACTIONS = ("front", "back", "forward", "backward", "group", "ungroup")
_EXPORT_KINDS = ("png", "pdf", "svg")
#: `render(include=...)` の語彙。既定に objects を入れないのは、件数に比例して
#: 肥大するのにほとんどの呼び出しでは path しか使われないため。
_RENDER_INCLUDE = ("objects", "warnings", "all")
_RENDER_INCLUDE_DEFAULT = ("warnings",)
_PROJECT_ACTIONS = ("new", "open", "save", "save_as")

#: `place_image` / `export_file` などがファイルを触るときの拡張子。
_IMAGE_SUFFIXES = (".png", ".jpg", ".jpeg", ".bmp", ".webp")

#: `create_objects` では作れず専用ツールが要る型 -> ツール名。
_TOOL_CREATED_TYPES: dict[str, str] = {"image": "place_image", "connector": "connect_objects"}

#: `move_objects` の `relative` の語彙。
_RELATIVE_SIDES = ("above", "below", "left_of", "right_of", "inside")
_RELATIVE_ALIGNS = ("start", "center", "end")
_RELATIVE_DEFAULT_GAP = 24.0

#: `update_objects` の前の要素が書いた値を、後の要素の検証が参照するキー。
_PENDING_KEYS = frozenset(
    {"rotation", "closed", "source_id", "target_id", "p1_id", "p2_id"}
    | {"source_anchor", "target_anchor", "p1_anchor", "p2_anchor"}
)


def _require_savable(**values: Any) -> None:
    """`coerce` を通らずに文書へ入る文字列の、保存できない文字を弾く。"""
    for key, value in values.items():
        if has_lone_surrogate(value):
            raise AgentError("invalid_value", f"{key} に{UNSAVABLE_TEXT_MESSAGE}", key=key)


def _suggest(value: Any, candidates: tuple[str, ...]) -> str | None:
    """入力に近い候補名（enum の打ち間違いを 1 往復で直せるようにする）。"""
    if not isinstance(value, str):
        return None
    matches = difflib.get_close_matches(value, list(candidates), n=1, cutoff=0.5)
    return matches[0] if matches else None


def _aligned(extent: float, cell: float, align: str) -> float:
    """`cell` の中で `extent` を `align` に従って置いたときのオフセット。"""
    if align == "start":
        return 0.0
    if align == "end":
        return cell - extent
    return (cell - extent) / 2.0


_TRAPS_ELSEWHERE = "落とし穴の全一覧は、引数なしの describe_schema() が返す"


class _LazyMacro:
    """最初の push があったときだけ `beginMacro` する undo マクロ。"""

    def __init__(self, undo_stack: Any, label: str) -> None:
        self._undo = undo_stack
        # 作った時点の beginMacro を持つ。charta_exec が後から差し替えるため。
        self._begin = undo_stack.beginMacro
        self._label = label
        self._open = False
        self.count = 0

    def open(self) -> None:
        """マクロを先に開く。

        自分で push しないコード（`ImageImportController.import_image_file` は
        undo スタックへ直接 push する）を取り込みたいときだけ使う。呼んだ以上、
        1 つも push されなければ空エントリが残るので、必ず「押されることが
        確定してから」呼ぶこと。
        """
        if not self._open:
            # 先に立てる。開いた直後に例外が入っても close が閉じる（余分な end は無害）。
            self._open = True
            self._begin(self._label)

    def push(self, command: QUndoCommand) -> None:
        self.open()
        self._undo.push(command)
        self.count += 1

    def close(self) -> None:
        if self._open:
            self._undo.endMacro()
            self._open = False


class AgentAPI:
    """`MainWindow` を包むエージェント向けファサード。"""

    def __init__(self, window: MainWindow) -> None:
        self._window = window
        self._highlight_timer: QTimer | None = None
        self._highlight_items: list[Any] = []
        self._jobs: Any = None

    # ------------------------------------------------------------------
    # 内部ヘルパ
    # ------------------------------------------------------------------

    @property
    def _scene(self) -> Any:
        return self._window.scene

    @property
    def _document(self) -> Document:
        return self._window.scene.document

    @property
    def _undo(self) -> Any:
        return self._window.undo_stack

    @property
    def _edit(self) -> Any:
        return self._window._edit

    def _ok(self, **payload: Any) -> dict[str, Any]:
        doc = self._document
        return {"ok": True, "doc_uid": doc.uid, "revision": doc.revision, **payload}

    def _require_revision(self, expect_revision: int | None) -> None:
        if expect_revision is None:
            return
        current = self._document.revision
        if current != expect_revision:
            raise AgentError(
                "revision_conflict",
                f"ドキュメントが変更されています（期待 {expect_revision} / 現在 {current}）。"
                "get_scene で読み直してください",
                expected=expect_revision,
                current=current,
            )

    def _resolve(self, oid: Any, *, index: int | None = None) -> BaseObject:
        oid = plain(oid)
        if not isinstance(oid, int) or isinstance(oid, bool):
            raise AgentError("type_mismatch", f"id は整数である必要があります（{oid!r}）")
        obj = self._document.object_by_id(oid)
        if obj is None:
            raise AgentError(
                "unknown_id",
                f"id={oid} のオブジェクトはありません",
                id=oid,
                index=index,
                available=[o.id for o in self._document.objects],
            )
        return obj

    def _resolve_many(self, ids: Any) -> list[BaseObject]:
        ids = plain(ids)
        if not isinstance(ids, list):
            raise AgentError("type_mismatch", "ids は整数の配列である必要があります")
        return [self._resolve(oid) for oid in ids]

    @contextmanager
    def _macro(self, label: str) -> Iterator[_LazyMacro]:
        """1 呼び出しを 1 undo エントリにまとめる。

        **遅延オープン**: 最初の push が来るまで `beginMacro` を呼ばない。
        1 つも push されなければマクロを開かないので、履歴に空の幽霊エントリが
        残らない（既存コードの `_reorder_selected` と同じ作法）。
        push は即座に実行される（`QUndoStack.push` は `redo()` を即時実行する）ので、
        push 後に `document.index_of()` などで最新状態を読める。
        """
        macro = _LazyMacro(self._undo, UNDO_PREFIX + label)
        try:
            yield macro
        finally:
            macro.close()

    def _label(self, custom: str | None, default: str) -> str:
        return custom if custom else default

    def _allowed_roots(self) -> list[Any]:
        return paths.default_allowed_roots(self._window._project_dir)

    def _export_dir(self) -> Any:
        return paths.default_export_dir(self._window._project_dir)

    def _check_path(self, path: str, *, must_exist: bool = False) -> str:
        import os

        roots = self._allowed_roots()
        if not paths.is_within(path, roots):
            # 環境変数の案内だけでは、エージェントは自力で解決できない
            # （動作中プロセスの env は変えられない）。**実際に書ける場所**を返す。
            export_dir = self._export_dir()
            raise AgentError(
                "path_denied",
                f"{path} は許可されたディレクトリの外です。"
                f"下記 allowed_roots のいずれかの配下を指定してください"
                f"（書き出しなら相対パスにすると {export_dir} に置かれます）",
                allowed_roots=[str(r) for r in roots],
                default_export_dir=str(export_dir),
                corrected_call={
                    "tool": "export_file",
                    "arguments": {"kind": "svg", "path": os.path.basename(path) or "figure.svg"},
                    "note": "相対パスは既定の書き出し先に解決される",
                },
                hint=f"人間が別の場所を許可したいときは環境変数 {paths.ALLOWED_PATHS_ENV}",
            )
        resolved = str(os.path.abspath(os.path.expanduser(path)))
        if must_exist and not os.path.exists(resolved):
            raise AgentError("file_not_found", f"ファイルがありません: {resolved}")
        return resolved

    # ------------------------------------------------------------------
    # 観測
    # ------------------------------------------------------------------

    def describe_state(self) -> dict[str, Any]:
        """アプリの現在状態。busy の理由・選択・undo 履歴・機能可用性を開示する。

        `busy` が返ってきた理由をエージェントが推測しなくて済むようにするのが目的。
        """
        from app.agent.host import busy_state  # 循環 import 回避のため関数内

        window = self._window
        doc = self._document
        try:
            from app.ai import sam3

            sam3_available = sam3.is_available()
        except Exception:  # noqa: BLE001 - 可用性判定は失敗しても致命的でない
            sam3_available = False

        crop_item = self._scene.active_crop_item()
        crop_id = getattr(getattr(crop_item, "obj", None), "id", None)
        undo = self._undo
        return self._ok(
            project_dir=window._project_dir,
            saved=window._project_dir is not None,
            artboard=schema.artboard_info(doc),
            object_count=len(doc.objects),
            styles={"names": sorted(doc.styles), "count": len(doc.styles)},
            tool=window.tool_manager.current_tool(),
            selection=[o.id for o in self._scene.selected_objects()],
            busy=busy_state(window),
            crop_mode={"active": crop_item is not None, "object_id": crop_id},
            mask_mode={"active": self._scene.active_mask_session() is not None},
            undo={
                "index": undo.index(),
                "count": undo.count(),
                "can_undo": undo.canUndo(),
                "can_redo": undo.canRedo(),
                "undo_text": undo.undoText(),
                "redo_text": undo.redoText(),
            },
            capabilities={
                "sam3_available": sam3_available,
                "exec_enabled": getattr(window, "_agent_exec_enabled", False),
                "exec": {
                    "enabled": getattr(window, "_agent_exec_enabled", False),
                    "default_timeout_s": exec_env.DEFAULT_TIMEOUT_S,
                    "max_timeout_s": exec_env.MAX_TIMEOUT_S,
                    "namespace": list(exec_env.NAMESPACE_NAMES),
                    "api_only_methods": list(agent_methods.API_ONLY_METHODS),
                    "hint": (
                        "複合操作は charta_exec が 1 往復で済む。詳細は "
                        "describe_schema(method='charta_exec') にある。"
                        "api_only_methods は MCP ツールが無く、charta_exec の中で "
                        "api.<名前>(...) と呼ぶ"
                        if getattr(window, "_agent_exec_enabled", False)
                        else "charta_exec は無効（--no-agent-exec）。api_only_methods の代わりは "
                        "describe_schema(method=<名前>) の alternative にある"
                    ),
                },
            },
            limits={
                "create_batch_max": CREATE_BATCH_MAX,
                "update_batch_max": UPDATE_BATCH_MAX,
                "connector_waypoints_max": MAX_WAYPOINTS,
                "grid_cells_max": MAX_GRID_CELLS,
                "coordinate_abs_max": COORDINATE_LIMIT,
                "render_max_edge": render.MAX_MAX_EDGE,
                "svg_max_bytes": SVG_MAX_BYTES,
            },
            paths={
                # 最初の失敗の前に「どこへ書けるか」を引けるようにする
                # （書き出せずに往復する、というのが実地の不満だった）。
                "default_export_dir": str(self._export_dir()),
                "allowed_roots": [str(r) for r in self._allowed_roots()],
                "hint": "export_file の path は相対にすると default_export_dir に置かれる",
            },
        )

    def describe_schema(
        self, type: str | None = None, method: str | None = None  # noqa: A002
    ) -> dict[str, Any]:
        """全オブジェクト型の編集可能キー・範囲・enum・幾何契約と、RPC メソッドの引数形。

        `type` と `method` はどちらも省略でき、独立に絞り込める:

        - どちらも未指定: `object_types` 全件 + `methods` 全件（`charta_exec` を含む）
          + `traps` / `coverage`。
        - `type` のみ: 当該型の `object_types` に絞る。`methods` は省き、`traps` は
          引数なしの呼び出しを案内する 1 行にする。
        - `method` のみ: `methods` を 1 件に絞る。`object_types` / `coverage` /
          `geometry_kinds` / `anchors` / `traps` は省く。

        メソッドの引数形が分からなくなったら
        `describe_schema(method='create_objects')` のように呼ぶこと。
        """
        methods_only: dict[str, Any] | None = None
        exec_enabled = getattr(self._window, "_agent_exec_enabled", False)
        # 文字列でない値は、この先の辞書引きで素の TypeError になる。
        if type is not None and not isinstance(type, str):
            error = check_type_name(type)
            assert error is not None
            raise AgentError(error.code, error.message, **error.extra)
        if method is not None and not isinstance(method, str):
            raise AgentError("type_mismatch", "method はメソッド名の文字列です")
        if method is not None:
            # MCP のツール名（render_canvas / undo_redo）でも引ける。
            tool_names = {
                spec.mcp_tool: name
                for name, spec in agent_methods.METHOD_SPECS.items()
                if spec.mcp_tool
            }
            method = tool_names.get(method, method)
            try:
                methods_only = agent_methods.describe_methods(
                    method_signatures(), only=method, exec_enabled=exec_enabled
                )
            except KeyError:
                available = sorted(agent_methods.METHOD_SPECS)
                matches = difflib.get_close_matches(
                    method, [*available, *tool_names], n=1, cutoff=0.5
                )
                raise AgentError(
                    "unknown_method",
                    f"未知のメソッド {method!r}。有効なのは {available} です",
                    available=available,
                    suggestion=matches[0] if matches else None,
                ) from None

        if type is not None or method is None:
            try:
                result = dict(schema.describe_schema(self._document, type))
            except KeyError:
                error = check_type_name(type)
                assert error is not None
                raise AgentError(error.code, error.message, **error.extra) from None
        else:
            # method のみ: object_types / coverage は省くが、それ以外は常に返す。
            full = schema.describe_schema(self._document, None)
            omitted = ("object_types", "coverage", "geometry_kinds", "anchors", "traps")
            result = {k: v for k, v in full.items() if k not in omitted}
        if type is not None:
            result["traps"] = [_TRAPS_ELSEWHERE]

        if method is not None:
            assert methods_only is not None
            result["methods"] = methods_only["methods"]
        elif type is None:
            result["methods"] = agent_methods.describe_methods(
                method_signatures(), exec_enabled=exec_enabled
            )["methods"]
        return {"ok": True, **result}

    def _object_summary(self, obj: BaseObject, detail: str, routes: RouteMemo) -> dict[str, Any]:
        document = self._document
        # コネクタは source_point/target_point が遅れうるのでアンカーから解き直す。
        box = memo_bounding_box(document, obj, routes)
        entry: dict[str, Any] = {
            "id": obj.id,
            "type": obj.type,
            "name": obj.name,
            "z_index": document.index_of(obj),
            "bbox": list(box),
            "visible": obj.visible,
            "locked": obj.locked,
            "opacity": obj.opacity,
        }
        if obj.group_id is not None:
            entry["group_id"] = obj.group_id
        if obj.type == "grid":
            entry["grid"] = list(_grid_shape(obj))
        if detail == "full":
            full = obj.to_dict()
            if obj.type == "grid":
                rows, cols = _grid_shape(obj)
                if rows * cols > GRID_CELLS_INLINE_MAX:
                    full["cells"] = (
                        f"<{rows} x {cols} セルを省略。"
                        'charta_exec か export_file(kind="svg") で読む>'
                    )
            # 巨大配列はそのまま返さない（freehand は数百点になりうる）。
            points = full.get("points")
            if isinstance(points, list) and len(points) > 32:
                full["points"] = f"<{len(points)} 点を省略>"
            # 接着中/接続中の p1/p2・source_point/target_point は「最後に画面に
            # 出ていた座標」の陳腐化しうるキャッシュ（§9.3）。`to_dict()` の生値を
            # そのまま返すと、同じレスポンス内の "bbox"（`resolved_bounding_box`）
            # や detail="summary" の p1/p2 と食い違う（レビュー minor所見:
            # エージェントが detail を切り替えると同じ line の座標が別の値に見え、
            # detail="full" の値を基準に計算すると画面にも SVG にも存在しない
            # 座標を使うことになる）。実効座標で上書きする。
            if obj.GEOMETRY == "endpoints" and (obj.p1_id is not None or obj.p2_id is not None):
                p1, p2 = line_endpoints_from_model(document, obj)
                full["p1"] = list(p1)
                full["p2"] = list(p2)
            elif obj.GEOMETRY == "connector" and (
                obj.source_id is not None or obj.target_id is not None
            ):
                sp, tp = memo_connector_endpoints(document, obj, routes)
                full["source_point"] = list(sp)
                full["target_point"] = list(tp)
            # 頂点の絶対座標（箱と回転を反映）。properties.points と同じく 32 点で省略する。
            if isinstance(points, list) and obj.GEOMETRY == "box":
                entry["points_px"] = (
                    [
                        [round(c, 6) for c in p]
                        for p in curves.absolute_points(
                            points, obj.x, obj.y, obj.width, obj.height, obj.rotation
                        )
                    ]
                    if len(points) <= 32
                    else full["points"]
                )
            if obj.GEOMETRY == "connector":
                full.setdefault("waypoints", [])
                entry["route"] = [list(p) for p in memo_route(document, obj, routes)]
            entry["properties"] = full
        else:
            for key in ("text", "latex", "src", "fill", "stroke", "stroke_width", "font_size"):
                if hasattr(obj, key):
                    entry[key] = getattr(obj, key)
            if has_label(obj):
                entry["label"] = obj.label
            if obj.GEOMETRY == "endpoints":
                p1, p2 = line_endpoints_from_model(document, obj)
                entry["p1"] = list(p1)
                entry["p2"] = list(p2)
                entry["p1_id"] = obj.p1_id
                entry["p2_id"] = obj.p2_id
                entry["p1_anchor"] = obj.p1_anchor
                entry["p2_anchor"] = obj.p2_anchor
            elif obj.GEOMETRY == "connector":
                entry["source_id"] = obj.source_id
                entry["target_id"] = obj.target_id
                entry["source_anchor"] = obj.source_anchor
                entry["target_anchor"] = obj.target_anchor
                entry["routing"] = obj.routing
                if obj.waypoints:
                    entry["waypoints"] = [list(p) for p in obj.waypoints]
        return entry

    def get_scene(
        self,
        ids: list[int] | None = None,
        types: list[str] | None = None,
        intersecting: list[float] | None = None,
        detail: str = "summary",
        format: str = "json",  # noqa: A002
    ) -> dict[str, Any]:
        """存在するオブジェクトの一覧（id / 型 / 名前 / bbox / z順 / 選択状態）。

        `format="outline"` は `objects` の代わりにテキスト表 `outline` を返す。
        """
        if detail not in ("summary", "full"):
            raise AgentError(
                "invalid_enum", "detail は 'summary' か 'full' です", allowed=["summary", "full"]
            )
        if format not in ("json", "outline"):
            raise AgentError(
                "invalid_enum", "format は 'json' か 'outline' です", allowed=["json", "outline"]
            )

        # 表は summary の要素から作る（full には線の p1 や接続先の id が無い）。
        if format == "outline":
            detail = "summary"
        document = self._document
        objects = list(document.objects)
        # この呼び出しの中だけで使う。コネクタ 1 本の経路は 1 回だけ解く。
        routes: RouteMemo = {}
        if ids is not None:
            wanted = set(ids)
            objects = [o for o in objects if o.id in wanted]
        if types is not None:
            wanted_types = set(types)
            objects = [o for o in objects if o.type in wanted_types]
        if intersecting is not None:
            if len(intersecting) != 4:
                raise AgentError("type_mismatch", "intersecting は [x, y, w, h] です")
            rx, ry, rw, rh = (float(v) for v in intersecting)
            region = QRectF(rx, ry, rw, rh)
            objects = [
                o
                for o in objects
                if region.intersects(
                    # コネクタは端点の矩形の外へ回り込むので、経路全体で判定する。
                    QRectF(
                        *(
                            memo_route_bounding_box(document, o, routes)
                            if o.GEOMETRY == "connector"
                            else resolved_bounding_box(document, o)
                        )
                    )
                )
                or (
                    (box := model_label_box(document, o, routes))
                    and region.intersects(QRectF(*box))
                )
            ]

        # 診断を先に走らせる（解いた経路を下の一覧がそのまま使う）。
        warnings = diagnose.collect(document, routes=routes)
        entries = [self._object_summary(o, detail, routes) for o in objects]
        payload: dict[str, Any] = {
            "artboard": schema.artboard_info(document),
            "selection": [o.id for o in self._scene.selected_objects()],
            "warnings": warnings,
        }
        if format == "outline":
            payload["outline"] = _format_outline(document, entries)
        else:
            payload["objects"] = entries
        return self._ok(**payload)

    def get_svg(self, outline_text: bool = False, max_bytes: int = SVG_MAX_BYTES) -> dict[str, Any]:
        """SVG テキストとしての「読める」ビュー。画像を含む図では非常に大きくなる。"""
        svg = document_to_svg(self._document, outline_text=outline_text)
        data = svg.encode("utf-8")
        if len(data) > max_bytes:
            raise AgentError(
                "too_large",
                f"SVG が {len(data)} バイトあり上限 {max_bytes} を超えます。"
                "render_canvas（PNG）を使うか max_bytes を上げてください",
                bytes=len(data),
                max_bytes=max_bytes,
            )
        return self._ok(svg=svg, bytes=len(data))

    def render(
        self,
        source: str = "artboard",
        region: list[float] | None = None,
        object_ids: list[int] | None = None,
        padding: float = 24.0,
        max_edge: int = render.DEFAULT_MAX_EDGE,
        overlay: str = "none",
        transparent: bool = False,
        inline: bool = False,
        include: list[str] | None = None,
    ) -> dict[str, Any]:
        """キャンバスを PNG にして **ファイルパスを返す**。

        インライン base64 を既定にしないのは、MCP クライアント側で画像が
        テキストとして数万トークン消費し、出力上限にも掛かるため。
        エージェントは返ってきたパスを組込みの読み取りツールで開くこと。

        `include` は追加で返すセクション（置換セマンティクス）。既定は
        `["warnings"]` で、**可視オブジェクト全件の bbox（`objects`）は返さない** —
        これは件数に比例して肥大するのに、たいていの呼び出しでは path しか
        使われないため。id とピクセルの対応が要るときだけ `include=["objects"]`
        （`"all"` で全部、`[]` で最小）。
        """
        object_ids, region, include = plain(object_ids), plain(region), plain(include)
        if include is not None and not isinstance(include, list | tuple):
            # 文字列を渡すと set() が 1 文字ずつに割れ、意味不明な invalid_enum になる。
            raise AgentError(
                "type_mismatch",
                'include は文字列の配列です（例 ["objects"]）',
                allowed=list(_RENDER_INCLUDE),
            )
        include_set = set(_RENDER_INCLUDE_DEFAULT if include is None else include)
        unknown = sorted(include_set - set(_RENDER_INCLUDE))
        if unknown:
            raise AgentError(
                "invalid_enum",
                f"include に未知の値 {unknown} があります",
                allowed=list(_RENDER_INCLUDE),
            )
        if "all" in include_set:
            include_set = {"objects", "warnings"}
        if source not in ("artboard", "window"):
            raise AgentError(
                "invalid_enum",
                "source は 'artboard'（書き出しと同じクリーンな図）か"
                " 'window'（人間が見ている画面）です",
                allowed=["artboard", "window"],
            )
        document = self._document

        if source == "window":
            image, view = render.render_window(self._window.view, max_edge=max_edge)
        else:
            target_region: tuple[float, float, float, float] | None = None
            if object_ids:
                target_region = render.union_region(document, object_ids, padding=padding)
                if target_region is None:
                    raise AgentError(
                        "unknown_id", f"object_ids {object_ids} に該当するオブジェクトがありません"
                    )
            elif region is not None:
                if len(region) != 4:
                    raise AgentError("type_mismatch", "region は [x, y, w, h] です")
                target_region = (
                    float(region[0]),
                    float(region[1]),
                    float(region[2]),
                    float(region[3]),
                )
            image, view = render.render_document(
                document, region=target_region, max_edge=max_edge, transparent=transparent
            )

        if overlay != "none":
            selected = {o.id for o in self._scene.selected_objects()}
            render.draw_overlay(image, document, view, mode=overlay, selected_ids=selected)

        payload: dict[str, Any] = {
            "view": {
                **view.to_dict(),
                "overlay": overlay,
                "artboard": schema.artboard_info(document),
            },
        }
        if "objects" in include_set:
            # 要求されたときだけ呼ぶ（全オブジェクトの resolved_bounding_box 計算も省ける）。
            payload["objects"] = render.object_boxes(document, view)
        if "warnings" in include_set:
            payload["warnings"] = render.offscreen_warnings(document)
        if inline:
            payload["image_base64"] = _png_base64(image)
            payload["mime_type"] = "image/png"
        else:
            payload["path"] = render.save_render(image, document, tag=f"{source}:{overlay}")
            payload["read_hint"] = "この path を読み取りツールで開いてください（base64 より安い）"
        return self._ok(**payload)

    def critique(
        self,
        checks: list[str] | None = None,
        ids: list[int] | None = None,
        include_suggestions: bool = True,
        async_: bool = False,
    ) -> dict[str, Any]:
        """図の破綻を**機械可読に**点検する（読み取り専用・PNG を書き出さない）。

        画面外・一部がはみ出して書き出すと切れる・退化寸法・重なり・遮蔽・
        文字あふれ・低コントラスト・出力実寸で小さすぎる文字・塗りも線も無く
        不可視な図形を 1 往復でまとめて返す。重なりには、線のラベルが図形・
        他の線・他のラベルに掛かるものも含む。所見には `corrected_call`
        （`move_objects` / `update_objects` / `order_objects` のいずれか、
        そのまま送れる形）が付く（収束する直し方が無い所見には付かない）。

        塗りなし（fill=null）の rect / ellipse と、塗ったセルの無い grid は、線だけとして扱う。
        強調の枠を他の図形・画像の上に重ねても overlap は出ない。出るのは、線が文字の上を通るとき、
        塗りのある図形や画像が手前から線を隠すとき、
        太い線（8px 以上で、奥のものの短辺の半分以上。半透明の線は除く）が
        奥の塗りの半分以上を覆うとき。
        太い線の外側の半分の下にだけ隠れた小さい図形や文字は、overlap に出ないことがある。
        枠どうしの衝突も出ないので、塗りなしの箱を並べた図は render_canvas でも確かめる。
        curve / freehand（多角形を含む）は、図形どうしの重なりと、中に置いた文字のはみ出しを
        調べないので、
        これも render_canvas で確かめる。
        意図して重ねたものは order_objects(action='group') で 1 つのグループにすると
        overlap も occluded も出ない（線のラベルの重なり part='label' は同じグループでも報告する）。
        グループの外との重なりと、はみ出し（clipped / offscreen）では、
        グループの一員だけの位置を変える案は出さない。案があれば、グループの全員を
        同じ量だけ動かす move_objects で、1 回の critique で
        同じグループには 1 件だけ付く
        （ロック済みを含むグループには案を付けない）。
        同じグループの 2 件目以降と、全員を安全に動かせない所見は、
        corrected_call が無く hint が付く。
        ラベル以外の overlap の移動案は、相手の下・上・右・左の順に、紙に収まり、
        塗りのあるものに新しく掛からず、枠線が入らない側を選ぶ
        （note に側を書く。グループは下だけ）。
        そういう側が無く下が枠線に掛かるときは corrected_call を付けない。
        送ったらもう一度 critique を呼ぶ。図形どうしの overlap の hint には、
        意図した重なりをグループにする order_objects の呼び出しが入る
        （別々の 2 グループの間、ロック済みを含むとき、グループ内の文字が相手に重なるときは
        入らない）。
        checks=['overlap'] だけで呼ぶと、完全に覆われた text / math も overlap として出る
        （全件の検査では occluded）。

        ラベルの重なり（`code='overlap'`, `part='label'`）は、相手が図形なら
        `other_part` が無い。`other_part='line'` は他の線で、`relation='struck'` は
        文字の上を線が通る、`'covers'` はラベルが線を隠す。`other_part='label'` は
        他のラベル（1 組 1 件、`id` は奥の方。案は手前の `other_id` を動かすことがある）。
        ラベルの所見は、自分の線の近く（64px か箱の高さ以内）に、その所見を消せる位置が
        無いとき（線・ラベルとの重なりと small_text は、何にも掛からない位置が無いとき）は
        `corrected_call` が付かない。
        手前に塗りのある図形や画像が重なっている範囲へは移さない
        （そこにあるラベルにも案が付かないことがある）。相手の線のアンカーや
        waypoints を変える・相手のラベルを動かす・`label` を短くする・図形の間隔を広げる、の
        どれかで直す。密な図では `ids` / `checks` で絞る。

        ラベル先（楕円・矩形・画像）に収まらない文字は、縮めると出力で 6pt を下回るとき、または
        中央に置くとアートボードからはみ出すときは `corrected_call` が付かない
        （ラベル先を広げる・アートボード内へ移す・箱の幅を狭めて折り返すか、文字を短くする）。

        `checks` に渡せる名前は offscreen / clipped /
        degenerate / overlap / occluded / text_overflow / low_contrast /
        small_text / invisible（`app.graphics.diagnostics.CHECK_NAMES` と同じ）。

        描いた直後に 1 回呼ぶのが想定用途。`render_canvas` で PNG を目視するより安く、
        判定もぶれない。

        `async_=True` にするとワーカースレッドで解析して即座に `job_id` を返す
        （オブジェクトが数百ある図で GUI を固めないため）。結果は `get_job` で拾う。
        解析は `Document` に触らない純関数なので、スレッドに出しても競合しない。
        """
        checks, ids = plain(checks), plain(ids)
        checks_tuple = self._validate_checks(checks)
        ids_tuple = tuple(int(i) for i in ids) if ids else None
        document = self._document

        if async_:
            job = self.jobs.start_critique(document, checks_tuple, ids_tuple, include_suggestions)
            return self._ok(job=job.to_dict(), poll_hint="get_job(job_id) で結果を取得します")

        findings, snapshot = diagnose.collect_detailed(document, checks_tuple, ids_tuple)
        if include_suggestions:
            findings = diagnose.with_suggestions(findings, snapshot)
        return self._ok(
            findings=findings,
            summary=diagnostics.summarize(findings),
            checks=sorted(checks_tuple or diagnose.CHECK_NAMES),
            artboard=schema.artboard_info(document),
        )

    def _validate_checks(self, checks: list[str] | None) -> tuple[str, ...] | None:
        """`checks` の語彙を検証する（`render(include=...)` と同じ流儀）。"""
        if checks is None:
            return None
        if not isinstance(checks, list | tuple):
            # 文字列を渡すと set() が 1 文字ずつに割れ、意味不明な invalid_enum になる。
            raise AgentError(
                "type_mismatch",
                'checks は文字列の配列です（例 ["overlap"]）',
                allowed=list(diagnose.CHECK_NAMES),
            )
        unknown = sorted(set(checks) - set(diagnose.CHECK_NAMES))
        if unknown:
            raise AgentError(
                "invalid_enum",
                f"checks に未知の値 {unknown} があります",
                allowed=list(diagnose.CHECK_NAMES),
                suggestion=_suggest(unknown[0], diagnose.CHECK_NAMES),
            )
        return tuple(checks)

    # ------------------------------------------------------------------
    # 生成
    # ------------------------------------------------------------------

    def _auto_size(self, type_name: str, values: dict[str, Any]) -> dict[str, Any]:
        """text / math / grid で width / height が省かれたら内容に合わせて決める。"""
        if values.get("width") and values.get("height"):
            return values
        if type_name == "text":
            width, height = _natural_text_size(values)
        elif type_name == "math":
            from app.scene.items.math_item import natural_math_size

            width, height = natural_math_size(
                values.get("latex", ""),
                float(values.get("font_size", 18.0)),
                values.get("color", "#000000"),
            )
        elif type_name == "grid":
            cells = values.get("cells") or default_grid_cells()
            gap = values.get("cell_gap", GridObject.cell_gap)
            width, height = natural_size(
                len(cells), len(cells[0]), gap, values.get("width"), values.get("height")
            )
        else:
            return values
        return {
            **values,
            "width": values.get("width") or width,
            "height": values.get("height") or height,
        }

    def create_objects(
        self,
        items: list[dict[str, Any]] | None = None,
        connections: list[dict[str, Any]] | None = None,
        insert_at: str = "front",
        select: bool = False,
        undo_label: str | None = None,
        expect_revision: int | None = None,
        *,
        objects: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        """複数のオブジェクトを 1 undo ステップで作成する。

        `items` の各要素はフラット（`{"type": "rect", "x": 0, ...}`）。任意で
        `"ref": "A"` を付けると、同じ呼び出しの `connections` から
        `{"source_ref": "A", ...}` で参照できる（作成 → id を見る → 接続、の
        2 往復が 1 往復になる）。`connections` の端点は `*_id`（既存オブジェクト）
        と `*_ref`（この呼び出しで作るもの）のどちらでも指定できる。

        items も connections も**全件検証が通るまで 1 つも適用しない**。
        全体が 1 undo マクロなので、人間は Ctrl+Z 一発で戻せる。
        """
        if objects is not None:
            raise renamed_argument("create_objects", "objects", "items")
        self._require_revision(expect_revision)
        items, connections = plain(items), plain(connections)
        if not isinstance(items, list):
            raise AgentError("type_mismatch", "items は配列である必要があります")
        conn_specs = connections if connections is not None else []
        if not isinstance(conn_specs, list):
            raise AgentError("type_mismatch", "connections は配列である必要があります")
        if not items and not conn_specs:
            raise AgentError("type_mismatch", "items か connections に 1 件以上必要です")
        if len(items) > CREATE_BATCH_MAX:
            raise AgentError(
                "too_large",
                f"1 回に作成できるのは {CREATE_BATCH_MAX} 件までです（{len(items)} 件）",
            )
        if len(conn_specs) > CREATE_BATCH_MAX:
            raise AgentError(
                "too_large",
                f"1 回に作成できるコネクタは {CREATE_BATCH_MAX} 本までです"
                f"（{len(conn_specs)} 本）",
            )
        if insert_at not in ("front", "back"):
            raise AgentError(
                "invalid_enum", "insert_at は 'front' か 'back' です", allowed=["front", "back"]
            )

        document = self._document
        errors: list[FieldError] = []
        planned: list[tuple[str, dict[str, Any], str | None, str | int | None]] = []
        declared_refs: dict[str, int] = {}  # ref -> planned 内の位置

        # ---- フェーズ A: 検証のみ（非破壊）------------------------------
        for index, spec in enumerate(items):
            if not isinstance(spec, dict):
                errors.append(FieldError("type_mismatch", "各要素はオブジェクトです", index=index))
                continue
            values = dict(spec)
            ref = values.pop("ref", None)
            group = values.pop("group", None)  # 検証は check_groups がまとめて行う
            if ref is not None:
                if not isinstance(ref, str) or not ref:
                    errors.append(
                        FieldError("type_mismatch", "ref は空でない文字列です", index=index)
                    )
                    continue
                if ref in declared_refs:
                    errors.append(
                        FieldError(
                            "duplicate_ref",
                            f"ref {ref!r} が重複しています（呼び出し内で一意にしてください）",
                            index=index,
                        )
                    )
                    continue
            type_name = values.pop("type", None)
            type_error = shape_name_error(type_name, values) or check_type_name(type_name)
            if type_error is not None:
                type_error.index = index
                errors.append(type_error)
                continue
            if type_name in _TOOL_CREATED_TYPES:
                element = {k: v for k, v in spec.items() if k != "type"}
                errors.append(self._tool_created_error(type_name, index, element))
                continue
            coerced, placement, value_errors = validate_item(type_name, values, index=index)
            geometries = self._anchor_geometries(type_name, values, None)
            _check_anchor_targets(value_errors, geometries, values, index=index)
            if value_errors:
                errors.extend(value_errors)
                continue
            math_error = _check_math_renderable(type_name, coerced, index=index)
            if math_error is not None:
                errors.append(math_error)
                continue
            binding_errors = self._binding_errors(None, coerced, index=index, type_name=type_name)
            if binding_errors:
                errors.extend(binding_errors)
                continue
            if ref is not None:
                declared_refs[ref] = len(planned)
            # 採寸は検証後に行う（不正な値で採寸してもエラーが分かりにくくなるだけ）。
            sized = _place_at(type_name, self._auto_size(type_name, coerced), placement)
            planned.append((type_name, sized, ref, group))

        fixed_specs, renames = _rename_connection_ends(
            conn_specs, frozenset(declared_refs), allow_refs=True
        )
        planned_conns, conn_errors = self._plan_connections(
            fixed_specs, known_refs={ref: planned[i][0] for ref, i in declared_refs.items()}
        )
        errors.extend(renames + conn_errors)
        existing_groups = frozenset(o.group_id for o in document.objects if o.group_id is not None)
        errors.extend(check_groups(items, conn_specs, existing_groups))
        if renames and len(errors) == len(renames):
            # 直すのがキー名だけなら、呼び出し全体をそのまま送れる形で付ける。
            arguments: dict[str, Any] = {"items": items, "connections": fixed_specs}
            optional = {"insert_at": (insert_at, "front"), "select": (select, False)}
            optional["undo_label"] = (undo_label, None)
            arguments.update({k: v for k, (v, default) in optional.items() if v != default})
            for error in renames:
                error.extra["corrected_call"] = {"tool": "create_objects", "arguments": arguments}

        if errors:
            raise batch_error(errors)

        # ---- フェーズ B: 適用（1 マクロ）--------------------------------
        created: list[BaseObject] = []
        connectors: list[BaseObject] = []
        ref_to_id: dict[str, int] = {}
        if planned and planned_conns:
            label = f"{len(planned)} 個作成 + コネクタ {len(planned_conns)} 本"
        elif planned_conns:
            label = f"コネクタ {len(planned_conns)} 本"
        else:
            label = f"{len(planned)} 個作成"
        # 新しい group_id は、名前が現れた順（items、次に connections）に払い出す。
        groups: dict[str, int] = {}
        for name in [p[3] for p in planned] + [c["group"] for c in planned_conns]:
            if isinstance(name, str) and name not in groups:
                groups[name] = document.new_id()
        with self._macro(self._label(undo_label, label)) as macro:
            for type_name, values, ref, group in planned:
                if group is not None:
                    values = {**values, "group_id": groups.get(group, group)}
                obj = new_object(type_name, document.new_id(), **values)
                macro.push(
                    AddObjectCommand(document, obj, text=UNDO_PREFIX + f"{type_name} を作成")
                )
                created.append(obj)
                if ref is not None:
                    ref_to_id[ref] = obj.id
            if insert_at == "back":
                # push 済みなので index_of は最新。同じマクロ内で背面へ送る。
                for obj in reversed(created):
                    old_index = document.index_of(obj)
                    if old_index != 0:
                        macro.push(ReorderCommand(document, obj, 0, old_index))
            # _macro の push は redo を即時実行するので、ここでは上の作成が
            # 既に document に反映済み ＝ ref の id で端点を解ける。
            connectors = self._apply_connections(macro, planned_conns, ref_to_id, groups)
        if connectors:
            self._scene.rebind_connectors()

        if select:
            self.set_selection([o.id for o in created])

        result = self._ok(
            created=[
                {
                    "id": o.id,
                    "type": o.type,
                    "z_index": document.index_of(o),
                    "bbox": list(resolved_bounding_box(document, o)),
                }
                for o in created
            ]
        )
        if planned_conns:
            routes: RouteMemo = {}
            result["connectors"] = [self._connector_entry(o, routes) for o in connectors]
        if ref_to_id:
            result["refs"] = ref_to_id
        if groups:
            result["groups"] = groups
        return result

    def _tool_created_error(
        self, type_name: str, index: int, element: dict[str, Any]
    ) -> FieldError:
        """create_objects の items で作れない型のエラー（往復の少ない代替へ誘導する）。"""
        if type_name == "connector":
            ends = (element.get("source_id"), element.get("target_id"))
            sendable = all(isinstance(e, int) for e in ends) and not (
                self._plan_connections([element], known_refs={}, allow_refs=False)[1]
            )
            if sendable:
                call: dict[str, Any] = {
                    "tool": "connect_objects",
                    "arguments": {"items": [element]},
                    "note": "この要素だけの形です。何も適用していないので、"
                    "元の呼び出しはこの要素を除いて送り直してください",
                }
            else:
                call = {
                    "tool": "create_objects",
                    "note": "この要素を type を外して connections に移してください",
                }
            return FieldError(
                "not_editable",
                "connector は items では作れません。"
                "同じ呼び出しの connections に書いてください（1 往復で済みます）",
                index=index,
                extra={"tool": call["tool"], "corrected_call": call},
            )
        tool = _TOOL_CREATED_TYPES[type_name]
        return FieldError(
            "not_editable",
            f"{type_name} は create_objects では作れません。{tool} を使ってください",
            index=index,
            extra={"tool": tool},
        )

    def place_image(
        self,
        path: str,
        x: float | None = None,
        y: float | None = None,
        width: float | None = None,
        select: bool = False,
        undo_label: str | None = None,
    ) -> dict[str, Any]:
        """画像ファイルを `assets/` に複製して配置する。"""
        resolved = self._check_path(path, must_exist=True)
        if not resolved.lower().endswith(_IMAGE_SUFFIXES):
            raise AgentError(
                "type_mismatch",
                f"対応していない画像形式です（{_IMAGE_SUFFIXES} のいずれか）",
                allowed=list(_IMAGE_SUFFIXES),
            )
        # 空マクロ（無操作の undo エントリ）を残さないため、マクロを開く前に
        # 読めることを確かめる。`import_image_file` も同じ検証を最初に行う。
        try:
            from PIL import Image

            with Image.open(resolved) as probe:
                probe.verify()
        except Exception as exc:  # noqa: BLE001 - 読めない理由をそのまま返す
            raise AgentError(
                "file_not_found", f"画像を読み込めません: {resolved}（{exc}）"
            ) from exc

        for key, value in (("x", x), ("y", y), ("width", width)):
            if value is not None:
                _coordinate(key, value)
        if width is not None and not width > 0:
            raise AgentError(
                "out_of_range",
                f"width は正の値である必要があります（{width} が指定されました）",
                key="width",
            )
        importer = self._window._image_import
        importer._ensure_base_dir_for_import()
        center = None
        if x is not None and y is not None:
            center = (float(x), float(y))
        errors: list[str] = []
        # 幾何調整があるときだけマクロで包む（取り込み自体は 1 コマンドなので
        # 調整不要なら包む必要が無く、空マクロのリスクもゼロになる）。
        # `import_image_file` は undo スタックへ直接 push するので、マクロは
        # 呼び出しより前に開いておく必要がある。
        needs_adjust = width is not None or center is not None
        with self._macro(self._label(undo_label, "画像を配置")) as macro:
            if needs_adjust:
                macro.open()
            obj = importer.import_image_file(resolved, center=center, errors=errors, select=False)
            if obj is None:
                raise AgentError("file_not_found", "画像の取り込みに失敗しました", details=errors)
            updates: dict[str, Any] = {}
            if width is not None and obj.width > 0:
                scale = float(width) / obj.width
                updates = {"width": float(width), "height": obj.height * scale}
            if center is not None:
                final_w = updates.get("width", obj.width)
                final_h = updates.get("height", obj.height)
                updates["x"] = center[0] - final_w / 2.0
                updates["y"] = center[1] - final_h / 2.0
            if updates:
                old = {k: getattr(obj, k) for k in updates}
                macro.push(
                    SetGeometryCommand(
                        self._document, obj, updates, old, text=UNDO_PREFIX + "画像サイズを調整"
                    )
                )
        if select:
            self.set_selection([obj.id])
        return self._ok(
            created=[
                {
                    "id": obj.id,
                    "type": "image",
                    "src": obj.src,
                    "bbox": list(resolved_bounding_box(self._document, obj)),
                }
            ]
        )

    def _plan_connections(
        self, specs: list[dict[str, Any]], *, known_refs: dict[str, str], allow_refs: bool = True
    ) -> tuple[list[dict[str, Any]], list[FieldError]]:
        """コネクタ仕様を検証する純粋フェーズ（何も適用しない）。

        `known_refs` は同じ呼び出しでこれから作られるオブジェクトの ref 名 -> 型名。
        `*_ref` はここでは解決せず planned に持ち越し、id 割り当ては
        `_apply_connections` が行う（id は適用時にしか払い出せないため）。
        """
        document = self._document
        errors: list[FieldError] = []
        planned: list[dict[str, Any]] = []
        reserved = schema.RESERVED_KEYS["connection_item"]

        for index, spec in enumerate(specs):
            if not isinstance(spec, dict):
                errors.append(FieldError("type_mismatch", "各要素はオブジェクトです", index=index))
                continue
            values = dict(spec)
            refs: dict[str, str | None] = {}
            bad = False
            group = values.pop("group", None)  # 値の検証は check_groups（create_objects）
            if group is not None and not allow_refs:
                errors.append(
                    FieldError(
                        "group_not_supported",
                        "connect_objects では group を使えません。作った後で order_objects の "
                        "group を使うか、create_objects の connections に書いてください",
                        key="group",
                        index=index,
                        extra={
                            "corrected_call": {
                                "tool": "connect_objects",
                                "arguments": {"items": [dict(values)]},
                                "note": "続けて order_objects(ids=[...], "
                                "action='group') を呼びます",
                            }
                        },
                    )
                )
                bad = True
            for side in ("source", "target"):
                ref_key = f"{side}_ref"
                ref = values.pop(ref_key, None)
                if ref is None:
                    refs[side] = None
                    continue
                if not allow_refs:
                    # connect_objects には ref を宣言する場所が無い。「items に宣言しろ」と
                    # 言うと存在しない道を指すことになり、リトライループを生む。
                    errors.append(
                        FieldError(
                            "ref_not_supported",
                            f"connect_objects は既存オブジェクト専用で {ref_key} は使えません。"
                            "これから作るオブジェクトと結ぶなら create_objects の "
                            "items（ref 付き）+ connections を使ってください",
                            index=index,
                            extra={
                                # 引数の案は付けない（相手の端や label を落とし、
                                # 大きさ 0 の図形を作る案になる）。
                                "corrected_call": {
                                    "tool": "create_objects",
                                    "note": f"結ぶ相手を items に ref={ref!r} で作り、この接続を "
                                    "connections に移してください（1 往復で済みます）",
                                }
                            },
                        )
                    )
                    bad = True
                    continue
                if values.get(f"{side}_id") is not None:
                    errors.append(
                        FieldError(
                            "ambiguous_endpoint",
                            f"{side}_id と {ref_key} は同時に指定できません",
                            index=index,
                        )
                    )
                    bad = True
                    continue
                if not isinstance(ref, str) or ref not in known_refs:
                    errors.append(
                        FieldError(
                            "unknown_ref",
                            f"{ref_key}={ref!r} は同じ呼び出しの items に宣言されていません",
                            index=index,
                            extra={"allowed": sorted(known_refs)},
                        )
                    )
                    bad = True
                    continue
                refs[side] = ref
            if bad:
                continue
            if refs["source"] is not None and refs["source"] == refs["target"]:
                errors.append(
                    FieldError(
                        "self_reference",
                        "source_ref と target_ref は別である必要があります",
                        index=index,
                    )
                )
                continue
            source_id = values.get("source_id")
            target_id = values.get("target_id")
            if source_id is not None and source_id == target_id:
                errors.append(
                    FieldError(
                        "self_reference",
                        "source_id と target_id は別である必要があります",
                        index=index,
                    )
                )
                continue
            for key in ("source_id", "target_id"):
                oid = values.get(key)
                if oid is None:
                    continue
                obj = document.object_by_id(oid) if isinstance(oid, int) else None
                if obj is None:
                    errors.append(
                        FieldError("unknown_id", f"{key}={oid} が見つかりません", index=index)
                    )
                    bad = True
                elif obj.type == "connector":
                    errors.append(
                        FieldError("type_mismatch", "コネクタ同士は接続できません", index=index)
                    )
                    bad = True
            if bad:
                continue
            # ref が指すのは items の要素で、items は connector を受け付けないので
            # 「コネクタ同士の接続」は ref 経路では構造的に起こらない。
            values.setdefault("source_anchor", "nearest")
            values.setdefault("target_anchor", "nearest")
            values.setdefault("arrow_end", "triangle")
            leftover = set(values) & reserved
            if leftover:
                errors.append(
                    FieldError("type_mismatch", f"未知の予約キー {sorted(leftover)}", index=index)
                )
                continue
            coerced, value_errors = _validate_values("connector", values, index=index)
            geometries = self._anchor_geometries("connector", values, None)
            for side, ref in refs.items():
                if ref is not None:
                    geometries[f"{side}_anchor"] = OBJECT_REGISTRY[known_refs[ref]].GEOMETRY
            if value_errors:
                add_connection_enum_call(spec, value_errors, known_refs_allowed=allow_refs)
            _check_anchor_targets(value_errors, geometries, spec, index=index)
            if allow_refs:
                for error in value_errors:
                    if "allowed" in error.extra and error.code in (
                        "unknown_key",
                        "key_not_on_type",
                    ):
                        error.extra["allowed"] = sorted(
                            {*error.extra["allowed"], *schema.RESERVED_KEYS["connection_item"]}
                        )
            if value_errors:
                errors.extend(value_errors)
                continue
            planned.append({"values": coerced, "refs": refs, "group": group})
        return planned, errors

    def _apply_connections(
        self,
        macro: Any,
        planned: list[dict[str, Any]],
        ref_to_id: dict[str, int],
        groups: dict[str, int],
    ) -> list[BaseObject]:
        """検証済みコネクタを既に開いているマクロへ適用する（新規マクロは開かない）。"""
        document = self._document
        created: list[BaseObject] = []
        for entry in planned:
            values = dict(entry["values"])
            for side in ("source", "target"):
                ref = entry["refs"].get(side)
                if ref is not None:
                    values[f"{side}_id"] = ref_to_id[ref]
            group = entry["group"]
            if group is not None:
                values["group_id"] = groups.get(group, group)
            obj = new_object("connector", document.new_id(), **values)
            # 端点座標を先に解いておく（rebind 前でも幾何が正しくなるように）。
            # 画面と同じ解き方（接着済みの line/arrow への連鎖と、障害物による辺の
            # 選び直しを含む）を使う。
            source_point, target_point = connector_endpoints_from_model(document, obj)
            obj.source_point = list(source_point)
            obj.target_point = list(target_point)
            macro.push(AddObjectCommand(document, obj, text=UNDO_PREFIX + "コネクタを作成"))
            created.append(obj)
        return created

    def _connector_entry(self, obj: BaseObject, routes: RouteMemo) -> dict[str, Any]:
        document = self._document
        return {
            "id": obj.id,
            "type": "connector",
            "source_id": obj.source_id,
            "target_id": obj.target_id,
            "bbox": list(memo_bounding_box(document, obj, routes)),
            # 解いた経路の点列。どこを通るかを描画せずに確かめ、経由点を決めるため。
            "route": [list(p) for p in memo_route(document, obj, routes)],
        }

    def connect_objects(
        self,
        items: list[dict[str, Any]] | None = None,
        undo_label: str | None = None,
        expect_revision: int | None = None,
        *,
        connections: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        """既存の図形どうしを追従するコネクタで結ぶ。

        これから作るオブジェクトも一緒に結ぶなら `create_objects` の
        `items`（`ref` 付き）+ `connections` のほうが 1 往復で済む。
        """
        if connections is not None:
            raise renamed_argument("connect_objects", "connections", "items")
        self._require_revision(expect_revision)
        items = plain(items)
        if not isinstance(items, list) or not items:
            raise AgentError("type_mismatch", "items は 1 件以上の配列です")

        fixed, renames = _rename_connection_ends(items, frozenset(), allow_refs=False)
        planned, errors = self._plan_connections(fixed, known_refs={}, allow_refs=False)
        if renames and not errors:
            for error in renames:
                error.extra["corrected_call"] = {
                    "tool": "connect_objects",
                    "arguments": {"items": fixed},
                }
        errors = renames + errors
        if errors:
            raise batch_error(errors)

        with self._macro(self._label(undo_label, f"コネクタ {len(planned)} 本")) as macro:
            created = self._apply_connections(macro, planned, {}, {})
        self._scene.rebind_connectors()
        routes: RouteMemo = {}
        return self._ok(created=[self._connector_entry(o, routes) for o in created])

    # ------------------------------------------------------------------
    # 編集
    # ------------------------------------------------------------------

    def _binding_errors(
        self,
        obj: BaseObject | None,
        values: dict[str, Any],
        *,
        index: int,
        type_name: str | None = None,
    ) -> list[FieldError]:
        """接続先の id（`source_id` / `target_id` / `p1_id` / `p2_id`）を書く値の検証。

        `connect_objects` と同じく、存在しない id とコネクタは接続先にできない。
        いまの値をそのまま書き戻すのは通す。line / arrow が自分自身を指すのは
        未接着として扱う既存の規則なので通す。
        """
        errors: list[FieldError] = []
        oid_of_self = None if obj is None else obj.id
        for key, _anchor_key, _point_key in binding_slots(type_name or obj.type):
            oid = values.get(key)
            if oid is None or (obj is not None and getattr(obj, key) == oid):
                continue
            target = self._document.object_by_id(oid)
            if target is None:
                code, message = "unknown_id", f"{key}={oid} が見つかりません"
            elif target.type == "connector":
                code, message = "type_mismatch", "コネクタは接続先にできません"
            else:
                continue
            errors.append(FieldError(code, message, key=key, index=index, id=oid_of_self))
        return errors

    def _anchor_geometries(
        self,
        type_name: str,
        values: dict[str, Any],
        obj: BaseObject | None,
        pending: dict[str, Any] | None = None,
    ) -> dict[str, str]:
        """接続している端のアンカーのキー -> 接続先の幾何種別。

        接続先もアンカーもいまのままの端は含めない（古い値が残る図を編集できるように）。
        """
        found: dict[str, str] = {}
        if type_name not in OBJECT_REGISTRY:
            return found
        for id_key, anchor_key, _point_key in binding_slots(type_name):
            current = getattr(obj, id_key, None)
            oid = values.get(id_key, (pending or {}).get(id_key, current))
            if not isinstance(oid, int) or (obj is not None and oid == obj.id):
                continue
            name = values.get(anchor_key)
            if obj is not None and oid == current and name in ANCHOR_VALUES:
                if name == getattr(obj, anchor_key):
                    continue
            target = self._document.object_by_id(oid)
            if target is not None and target.GEOMETRY != "connector":
                found[anchor_key] = target.GEOMETRY
        return found

    def _reset_stale_anchors(
        self, obj: BaseObject, coerced: dict[str, Any], pending: dict[str, Any]
    ) -> None:
        """接続先だけを替えて、残るアンカー名が新しい接続先に無い端は 'nearest' にする。"""
        for id_key, anchor_key, _point_key in binding_slots(obj.type):
            oid = coerced.get(id_key)
            if anchor_key in coerced or oid is None:
                continue
            if oid == pending.get(id_key, getattr(obj, id_key)):
                continue
            target = self._document.object_by_id(oid)
            if target is None or target.GEOMETRY == "connector":
                continue
            name = pending.get(anchor_key, getattr(obj, anchor_key))
            if name not in (*schema.ANCHOR_NAMES[target.GEOMETRY], *schema.SPECIAL_ANCHORS):
                coerced[anchor_key] = "nearest"

    def update_objects(
        self,
        items: list[dict[str, Any]] | None = None,
        force: bool = False,
        undo_label: str | None = None,
        expect_revision: int | None = None,
        *,
        updates: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        """複数オブジェクトのプロパティを 1 undo ステップで変更する。

        各要素はフラット: `{"id": 5, "stroke_width": 3.5}`。同じ変更を複数へ
        まとめてかけるなら `{"ids": [5, 6], "opacity": 0.5}`。
        """
        if updates is not None:
            # 引数名だけでなく**要素の形も**変わった。note でそれを言わないと、
            # 「配列をそのまま items へ」に従った 2 往復目が legacy_shape で必ず失敗する。
            raise renamed_argument(
                "update_objects",
                "updates",
                "items",
                note="要素の形も変わりました。{id, set: {...}} ではなく "
                "{id, ...プロパティ} とフラットに並べてください",
            )
        self._require_revision(expect_revision)
        items = plain(items)
        if not isinstance(items, list) or not items:
            raise AgentError("type_mismatch", "items は 1 件以上の配列です")
        if len(items) > UPDATE_BATCH_MAX:
            raise AgentError("too_large", f"1 回の更新は {UPDATE_BATCH_MAX} 件までです")

        errors: list[FieldError] = []
        planned: list[tuple[BaseObject, dict[str, Any]]] = []
        placements: list[Placement | None] = []  # planned と同じ並び
        # 前の要素が同じオブジェクトに書く rotation / closed（points_px の解き方が依る）。
        pending: dict[int, dict[str, Any]] = {}

        for index, spec in enumerate(items):
            if not isinstance(spec, dict):
                errors.append(FieldError("type_mismatch", "各要素はオブジェクトです", index=index))
                continue
            if "set" in spec:
                nested = spec["set"]
                corrected: dict[str, Any] = {k: spec[k] for k in ("id", "ids") if k in spec}
                if isinstance(nested, dict):
                    corrected.update(nested)
                errors.append(
                    FieldError(
                        "legacy_shape",
                        "{id, set} 形は廃止されました。プロパティを直接並べてください",
                        index=index,
                        extra={
                            "corrected_call": {
                                "tool": "update_objects",
                                "arguments": {"items": [corrected]},
                            }
                        },
                    )
                )
                continue
            target_ids = spec.get("ids") or ([spec["id"]] if "id" in spec else [])
            if not target_ids:
                errors.append(FieldError("type_mismatch", "id か ids が必要です", index=index))
                continue
            # 使えない型の points_px / center / group も検証へ渡して報告する。
            values = {k: v for k, v in spec.items() if k not in ("id", "ids")}
            if not values:
                errors.append(
                    FieldError(
                        "type_mismatch",
                        "変更するプロパティが 1 つもありません（id / ids 以外のキーが要ります）",
                        index=index,
                    )
                )
                continue
            for oid in target_ids:
                obj = self._document.object_by_id(oid) if isinstance(oid, int) else None
                if obj is None:
                    errors.append(
                        FieldError(
                            "unknown_id",
                            f"id={oid} のオブジェクトはありません",
                            index=index,
                            id=oid,
                        )
                    )
                    continue
                locked_error = check_locked(obj, force, index=index)
                if locked_error is not None:
                    errors.append(locked_error)
                    continue
                coerced, placement, value_errors = validate_item(
                    obj.type, values, obj=obj, index=index, pending=pending.get(obj.id)
                )
                geometries = self._anchor_geometries(obj.type, values, obj, pending.get(obj.id))
                _check_anchor_targets(value_errors, geometries, values, index=index, obj_id=obj.id)
                if value_errors:
                    if obj.locked:
                        _add_force(value_errors)
                    errors.extend(value_errors)
                    continue
                binding_errors = self._binding_errors(obj, coerced, index=index)
                if binding_errors:
                    errors.extend(binding_errors)
                    continue
                # 数式は「適用してから描画に失敗」だとサイレント no-op になるので先に検証する。
                merged = {
                    "latex": obj.latex if obj.type == "math" else "",
                    "font_size": getattr(obj, "font_size", 18.0),
                    "color": getattr(obj, "color", "#000000"),
                    **coerced,
                }
                math_error = _check_math_renderable(obj.type, merged, index=index, obj_id=obj.id)
                if math_error is not None:
                    errors.append(math_error)
                    continue
                self._reset_stale_anchors(obj, coerced, pending.get(obj.id, {}))
                planned.append((obj, coerced))
                placements.append(placement)
                pending.setdefault(obj.id, {}).update(
                    {k: v for k, v in coerced.items() if k in _PENDING_KEYS}
                )

        errors.extend(_self_loop_errors(planned))
        if errors:
            raise batch_error(errors)

        document = self._document
        geometry_keys = set(schema.GEOMETRY_TRUTH_KEYS["box"]) | {"p1", "p2"}
        applied: list[dict[str, Any]] = []
        before = _positions([obj for obj, _ in planned])
        connector_ids = {obj.id for obj, _ in planned if obj.GEOMETRY == "connector"}
        with self._macro(self._label(undo_label, f"プロパティ変更 ({len(planned)} 件)")) as macro:
            for (obj, values), placement in zip(planned, placements, strict=True):
                geom = {k: v for k, v in values.items() if k in geometry_keys}
                scalars = {k: v for k, v in values.items() if k not in geometry_keys}
                # width/height/x/y を明示指定されたときはそちらを尊重する規則
                # （width/height 明示なら追従自体を止め、x/y 明示ならその軸だけ
                # 追従結果から落とす）は `box_follow_geometry` の `explicit_keys`
                # に一本化されている（`app/scene/items/box_follow.py` docstring
                # 参照。center/right 寄せの箱幅追従で `x` も返るようになったのに
                # `y` しか落としていなかった review finding の再発防止）。
                follow = _remeasured_label(obj, scalars, frozenset(geom))
                if follow is None:
                    follow = box_follow_geometry(obj, scalars, explicit_keys=frozenset(geom.keys()))
                followed: list[str] = []  # 追従で実際に変わったキー
                if follow is not None:
                    followed = [k for k, v in follow.items() if getattr(obj, k) != v]
                    geom.update(follow)
                # at / center は、箱の追従で大きさが決まった後に x / y にする
                # （explicit_keys に入れないので、大きさは内容に追従する）。
                if placement is not None:
                    geom["x"] = placement.x - placement.fx * geom.get("width", obj.width)
                    geom["y"] = placement.y - placement.fy * geom.get("height", obj.height)
                if geom:
                    old = {k: _copy_value(getattr(obj, k)) for k in geom}
                    macro.push(
                        SetGeometryCommand(document, obj, geom, old, text=UNDO_PREFIX + "幾何変更")
                    )
                for key, value in scalars.items():
                    macro.push(
                        SetPropertyCommand(
                            document, obj, key, value, _copy_value(getattr(obj, key))
                        )
                    )
                changed = set(values) | ({"x", "y"} if placement is not None else set())
                entry: dict[str, Any] = {"id": obj.id, "changed": sorted(changed | set(followed))}
                if followed:
                    entry["bbox"] = list(resolved_bounding_box(document, obj))
                # 接続先や経路の形式を変えても経由点は残す。残っていることを知らせる。
                if (
                    obj.type == "connector"
                    and "waypoints" not in values
                    and _ROUTE_SHAPING_KEYS & set(values)
                    and obj.waypoints
                ):
                    entry["waypoints"] = [list(p) for p in obj.waypoints]
                applied.append(entry)
        # x/y（線は p1/p2）を書き換えた場合は経由点を運ばない。取り残しを報告する。
        shifted = _position_deltas(
            [
                (obj, before[obj.id])
                for (obj, values), placement in zip(planned, placements, strict=True)
                if placement is not None or _POSITION_KEYS & set(values)
            ]
        )
        members = self._group_members_left(set(shifted), {obj.id for obj, _ in planned})
        deltas = {i: d for i, d in shifted.items() if i not in connector_ids}
        # この呼び出しで経由点を書いたコネクタは、取り残しではない。
        deltas.update({obj.id: (0.0, 0.0) for obj, values in planned if "waypoints" in values})
        return self._ok(
            updated=applied, **self._waypoints_left(deltas, carried_too=True), **members
        )

    def _waypoints_left(
        self, deltas: dict[int, tuple[float, float]], *, carried_too: bool = False
    ) -> dict[str, list[int]]:
        """`deltas` の移動で経由点が取り残されたコネクタ（`waypoints_left`。無ければ空）。

        `carried_too` は、呼び出し側が経由点を運んでいないとき。
        """
        if not deltas:
            return {}
        carried, left = carried_waypoints(self._document, deltas)
        if carried_too:
            left = left + [conn.id for conn, _, _ in carried]
        return {"waypoints_left": sorted(left)} if left else {}

    def _group_members_left(self, moved: set[int], listed: set[int]) -> dict[str, list[int]]:
        """動かしたものと同じグループで、置いていかれた id（`group_members_left`。無ければ空）。

        呼び出しで指定されて動く必要が無かったもの（ロック済みは除く）と、
        つながった両端と一緒に形が追従する線は数えない。
        """
        objects = self._document.objects
        groups = {o.group_id for o in objects if o.id in moved and o.group_id is not None}

        # 指定されて動く必要が無かった図形につながる線も、追従して正しい形になる。
        settled = moved | {o.id for o in objects if o.id in listed and not o.locked}

        def follows(o: BaseObject) -> bool:
            if o.GEOMETRY == "connector":
                return not o.waypoints and {o.source_id, o.target_id} <= settled
            return o.GEOMETRY == "endpoints" and {o.p1_id, o.p2_id} <= settled

        left = [
            o.id
            for o in objects
            if o.group_id in groups
            and o.id not in moved
            and not (o.id in listed and not o.locked)
            and not follows(o)
        ]
        return {"group_members_left": sorted(left)} if left else {}

    def _relative_delta(
        self,
        spec: Any,
        obj: BaseObject,
        box: tuple[float, float, float, float],
        planned_boxes: dict[int, tuple[float, float, float, float]],
        index: int,
    ) -> tuple[float, float]:
        """`{"to": 3, "side": "below", "gap": 40, "align": "center"}` を移動量に変換する。

        基準側は `resolved_bounding_box`（コネクタも基準にできる）を使い、
        同じ呼び出しで既に動かした相手は `planned_boxes` の予定位置を優先する。
        動かされる側は生の bbox のまま（`move_objects` の他の分岐と揃える）。
        """
        if not isinstance(spec, dict) or "to" not in spec:
            raise AgentError(
                "type_mismatch",
                "relative は {to: 基準の id, side, gap, align} です",
                index=index,
                allowed=list(_RELATIVE_SIDES),
            )
        ref = self._resolve(spec["to"], index=index)
        if ref.id == obj.id:
            raise AgentError(
                "self_reference", "自分自身を基準にはできません", index=index, id=obj.id
            )
        side = spec.get("side", "below")
        if side not in _RELATIVE_SIDES:
            raise AgentError(
                "invalid_enum",
                f"side は {list(_RELATIVE_SIDES)} のいずれかです",
                allowed=list(_RELATIVE_SIDES),
                index=index,
                suggestion=_suggest(side, _RELATIVE_SIDES),
            )
        align = spec.get("align", "center")
        if align not in _RELATIVE_ALIGNS:
            raise AgentError(
                "invalid_enum",
                f"align は {list(_RELATIVE_ALIGNS)} のいずれかです",
                allowed=list(_RELATIVE_ALIGNS),
                index=index,
                suggestion=_suggest(align, _RELATIVE_ALIGNS),
            )
        gap = _coordinate("gap", spec.get("gap", _RELATIVE_DEFAULT_GAP), index)

        rx, ry, rw, rh = planned_boxes.get(ref.id) or resolved_bounding_box(self._document, ref)
        _x, _y, w, h = box

        if side == "inside":
            target_x = rx + _aligned(w, rw, align)
            target_y = ry + _aligned(h, rh, align)
        elif side in ("above", "below"):
            target_x = rx + _aligned(w, rw, align)
            target_y = ry - gap - h if side == "above" else ry + rh + gap
        else:  # left_of / right_of
            target_x = rx - gap - w if side == "left_of" else rx + rw + gap
            target_y = ry + _aligned(h, rh, align)
        return (target_x - box[0], target_y - box[1])

    def move_objects(
        self,
        items: list[dict[str, Any]] | None = None,
        undo_label: str | None = None,
        expect_revision: int | None = None,
        force: bool = False,
        *,
        moves: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        """オブジェクトを移動する。**幾何種別を問わず動く**唯一の移動手段。

        box 型は x/y、line/arrow は p1 と p2 を一緒に、コネクタは固定端点と経由点を動かす
        （図形につながった端は動かない）。両端の図形を同じ量だけ動かすと経由点も一緒に動き
        （`carried`）、取り残されたコネクタは `waypoints_left` に出る。
        各要素はフラットで、3 つの形のいずれか:

        - `{"id": 5, "dx": 10, "dy": 0}` — 相対移動量
        - `{"id": 5, "to": [x, y]}` — 絶対座標（`anchor` は to に置く箱の点。"top_left"（既定）か
          tl top tr left center right bl bottom br）
        - `{"id": 5, "relative": {"to": 3, "side": "below", "gap": 40, "align": "center"}}`
          — **他オブジェクト基準の配置**

        `relative` を使うと、呼び出し側が bbox を取って算術する往復が要らなくなる。
        要素は**配列順に解決する**ので、同じ呼び出しの中で先に動かしたオブジェクトを
        後の要素の基準にできる（鎖状のレイアウトが 1 往復で書ける）。

        ロック済みオブジェクトは `force=true` が無ければ拒否し、何も動かさない。
        座標と移動量は有限の数（絶対値 1e7 まで）。
        """
        if moves is not None:
            raise renamed_argument("move_objects", "moves", "items")
        self._require_revision(expect_revision)
        items = plain(items)
        if not isinstance(items, list) or not items:
            raise AgentError("type_mismatch", "items は 1 件以上の配列です")

        document = self._document
        planned: list[tuple[BaseObject, dict[str, Any], dict[str, Any]]] = []
        # 同じ呼び出しの中で先に動かした結果を、後の要素が基準にできるようにする。
        # 「A の下に B、B の下に C」を 1 往復で書けるかどうかがここで決まる。
        planned_boxes: dict[int, tuple[float, float, float, float]] = {}
        # id -> 移動量。経由点を運ぶかは、全部の移動量をそろえて 1 回で決める。
        deltas: dict[int, tuple[float, float]] = {}
        errors: list[FieldError] = []
        for index, spec in enumerate(items):
            if not isinstance(spec, dict) or "id" not in spec:
                raise AgentError(
                    "type_mismatch",
                    "各要素は {id, dx, dy} / {id, to} / {id, relative} のいずれかです",
                    index=index,
                )
            obj = self._resolve(spec["id"], index=index)
            found = _move_item_errors(obj, spec, index, force)
            locked_error = check_locked(obj, force, index=index)
            if locked_error is not None:
                found.append(locked_error)
            if found:
                errors.extend(found)
                continue
            # ここは意図的に生の bbox を使う（`translate_geom` が動かすのと同じ
            # フィールドを基準にしないと `to` の計算がずれるため）。
            box = bounding_box(obj)
            if spec.get("to") is not None or spec.get("relative") is not None:
                _reject_placing_waypoint_connector(document, obj, index)
            if spec.get("relative") is not None:
                if spec.get("to") is not None or _has_shift(spec):
                    raise AgentError(
                        "invalid_value",
                        "relative は to / dx / dy と併用できません。"
                        "1 要素につき {dx, dy} / {to} / {relative} のどれか 1 つです",
                        index=index,
                        id=obj.id,
                    )
                dx, dy = self._relative_delta(spec["relative"], obj, box, planned_boxes, index)
            elif "to" in spec and spec["to"] is not None:
                to = spec["to"]
                if not isinstance(to, list | tuple) or len(to) != 2:
                    raise AgentError("type_mismatch", "to は [x, y] です", index=index)
                anchor = spec.get("anchor", "top_left")
                name = "tl" if anchor == "top_left" else anchor
                if not isinstance(name, str) or name not in schema.BOX_ANCHOR_FRACTIONS:
                    allowed = ["top_left", *schema.BOX_ANCHOR_FRACTIONS]
                    raise AgentError(
                        "invalid_enum",
                        f"anchor は {allowed} のいずれかです",
                        allowed=allowed,
                        index=index,
                        id=obj.id,
                        suggestion=anchor_alias(anchor),
                    )
                x = _coordinate("to", to[0], index)
                y = _coordinate("to", to[1], index)
                fx, fy = schema.BOX_ANCHOR_FRACTIONS[name]
                dx = x - (box[0] + fx * box[2])
                dy = y - (box[1] + fy * box[3])
            else:
                dx = _coordinate("dx", spec.get("dx", 0.0), index)
                dy = _coordinate("dy", spec.get("dy", 0.0), index)
            planned_boxes[obj.id] = (box[0] + dx, box[1] + dy, box[2], box[3])
            if abs(dx) < 1e-9 and abs(dy) < 1e-9:
                deltas.setdefault(obj.id, (0.0, 0.0))
                continue
            deltas[obj.id] = (dx, dy)
            old_geom, new_geom = translate_geom(obj, dx, dy)
            planned.append((obj, new_geom, old_geom))

        if errors:
            raise batch_error(errors)

        # 両端の図形が同じ量だけ動くコネクタは、経由点も同じマクロで運ぶ。
        carried, left = carried_waypoints(document, deltas)
        with self._macro(self._label(undo_label, f"{len(planned)} 個を移動")) as macro:
            for obj, new_geom, old_geom in planned:
                macro.push(
                    SetGeometryCommand(document, obj, new_geom, old_geom, text=UNDO_PREFIX + "移動")
                )
            for conn, old, new in carried:
                macro.push(
                    SetGeometryCommand(document, conn, new, old, text=UNDO_PREFIX + "経由点を移動")
                )
        extra: dict[str, list[int]] = {}
        if carried:
            extra["carried"] = sorted(conn.id for conn, _, _ in carried)
        if left:
            extra["waypoints_left"] = sorted(left)
        moved_ids = {o.id for o, _, _ in planned} | {conn.id for conn, _, _ in carried}
        extra.update(self._group_members_left(moved_ids, {spec["id"] for spec in items}))
        return self._ok(
            moved=[
                {"id": o.id, "bbox": list(resolved_bounding_box(document, o))}
                for o, _, _ in planned
            ],
            **extra,
        )

    def delete_objects(
        self,
        ids: list[int],
        undo_label: str | None = None,
        expect_revision: int | None = None,
    ) -> dict[str, Any]:
        """オブジェクトを削除する（接続していたコネクタの端点は自動で固定化される）。"""
        self._require_revision(expect_revision)
        objs = self._resolve_many(ids)
        deleted = self._edit.delete_objects(
            objs, text=UNDO_PREFIX + self._label(undo_label, "削除")
        )
        return self._ok(deleted=deleted)

    def duplicate_objects(
        self, ids: list[int], select: bool = False, undo_label: str | None = None
    ) -> dict[str, Any]:
        objs = self._resolve_many(ids)
        created = self._edit.duplicate_objects(
            objs, text=UNDO_PREFIX + self._label(undo_label, "複製"), select=select
        )
        # 複製は z 順に積む（元の重なり順を保つため。EditController.duplicate_objects）
        # ので、戻り値もその順で返ってくる。`created[i]` が `ids[i]` の複製である
        # という従来の対応（create_objects の `created` と同じ規約）を保つため、
        # 入力順へ並べ直す（レビュー4巡目 minor）。
        if len(created) == len(objs):
            from app.ui.controllers.edit_controller import _in_z_order

            clone_of = {
                src.id: clone
                for src, clone in zip(_in_z_order(self._document, objs), created, strict=True)
            }
            created = [clone_of[o.id] for o in objs]
        return self._ok(
            created=[
                {
                    "id": o.id,
                    "type": o.type,
                    "bbox": list(resolved_bounding_box(self._document, o)),
                }
                for o in created
            ]
        )

    # ------------------------------------------------------------------
    # 配置
    # ------------------------------------------------------------------

    def arrange_objects(
        self,
        ids: list[int],
        action: str,
        force: bool = False,
        relative_to: int | None = None,
    ) -> dict[str, Any]:
        """整列（左/右/上/下/水平中央/垂直中央）または等間隔分布。

        `relative_to` に id を渡すと、そのオブジェクトの辺・中心を基準に `ids` を
        揃える。基準自身は動かず `moved` にも出ない（`ids` に含めても同じ）。
        基準ありなら対象 1 個でも成立するので、「ラベルを矩形の中心に合わせる」が
        1 呼び出しで書ける。
        """
        if action not in _ARRANGE_ACTIONS:
            raise AgentError(
                "invalid_enum",
                f"action は {list(_ARRANGE_ACTIONS)} のいずれかです",
                allowed=list(_ARRANGE_ACTIONS),
            )
        objs = self._resolve_many(ids)
        reference = None
        if relative_to is not None:
            if action.startswith("distribute_"):
                # 黙って無視すると「効いたつもりで効かない」最悪の失敗モードになる。
                raise AgentError(
                    "invalid_value",
                    "relative_to は整列 (left/right/top/bottom/center_h/center_v) "
                    "でのみ使えます。分布は両端固定なので基準の概念がありません",
                    allowed=list(_ALIGN_MODES),
                )
            reference = self._resolve(relative_to)
            if reference.type == "connector":
                # bounding_box(connector) は接続中に古い値になりうる（routing の
                # resolved_bounding_box を参照）。_arrangeable が対象から除くのと同じ理由。
                raise AgentError(
                    "invalid_value",
                    "connector は独立した位置の真実源を持たないため relative_to に指定できません",
                    id=relative_to,
                )
        listed = {o.id for o in objs} | ({reference.id} if reference is not None else set())
        before = _positions(objs)
        if action.startswith("distribute_"):
            axis = action.split("_", 1)[1]
            moved = self._edit.distribute_objects(
                objs, axis, text=UNDO_PREFIX + f"分布 ({axis})", force=force
            )
            required = 3
        else:
            moved = self._edit.align_objects(
                objs,
                action,
                text=UNDO_PREFIX + f"整列 ({action})",
                force=force,
                reference=reference,
            )
            required = 1 if reference is not None else 2
        return self._ok(
            moved=[
                {"id": o.id, "bbox": list(resolved_bounding_box(self._document, o))} for o in moved
            ],
            note=(
                None
                if moved
                else f"対象が {required} 個未満か、既に整列済みのため何も動きませんでした"
            ),
            **self._group_members_left({o.id for o in moved}, listed),
            **self._waypoints_left(_position_deltas([(o, before[o.id]) for o in moved])),
        )

    def _resolve_style_bundle(
        self, ids: list[int], style: Any, from_id: int | None, keys: list[str] | None
    ) -> dict[str, Any]:
        """`style`（dict か登録名）か `from_id` から見た目キーの束を作る。"""
        document = self._document
        sources = [s for s in (style, from_id) if s is not None]
        if len(sources) != 1:
            forms = (
                "指定は 3 形のいずれか 1 つです: "
                'style={"stroke": "#333333"} / style="登録名" / from_id=7'
            )
            raise AgentError(
                "ambiguous_argument" if len(sources) > 1 else "missing_argument",
                ("style と from_id は同時に指定できません。" if len(sources) > 1 else "") + forms,
                # そのまま送れば**通る**形にする。呼び出し側が渡した ids をそのまま
                # 使い、空なら「定義だけ」の形として save_as を補う。
                # 修正案を送り返したらまた別のエラーになる、が潰したかった失敗そのもの。
                corrected_call={
                    "tool": "apply_style",
                    "via": "charta_exec",
                    "arguments": (
                        {"ids": list(ids), "style": {"stroke": "#333333"}}
                        if ids
                        else {"ids": [], "style": {"stroke": "#333333"}, "save_as": "my-style"}
                    ),
                    "note": "その場限りの束を配る形。登録名なら style='名前'、"
                    "既存オブジェクトからのコピーなら from_id=対象の id",
                },
            )
        if from_id is not None:
            bundle = styles.extract_style(self._resolve(from_id))
        elif isinstance(style, str):
            if style not in document.styles:
                raise AgentError(
                    "unknown_style",
                    f"スタイル {style!r} は登録されていません",
                    available=sorted(document.styles),
                    suggestion=_suggest(style, tuple(sorted(document.styles))),
                )
            bundle = dict(document.styles[style])
        elif isinstance(style, dict):
            bundle = dict(style)
        else:
            raise AgentError(
                "type_mismatch", "style は辞書（その場限りの束）か文字列（登録名）です"
            )

        if keys is not None:
            unknown = [k for k in keys if k not in bundle]
            if unknown:
                raise AgentError(
                    "unknown_key",
                    f"keys の {unknown} は束に含まれていません",
                    allowed=sorted(bundle),
                )
            bundle = {k: v for k, v in bundle.items() if k in keys}
        if not bundle:
            raise AgentError("type_mismatch", "スタイルが空です（見た目キーが 1 つも要りません）")
        return bundle

    def _check_style_vocabulary(self, ids: list[int], bundle: dict[str, Any]) -> None:
        """束のキーが「見た目キー」であることを確かめる（3 段の判定）。

        どの型のスタイルキーでもないものは、単なる打ち間違いか、そもそも
        `update_objects` の仕事。ここで通すと `apply_style` が検証の緩い
        `update_objects` になってしまう。
        """
        errors: list[FieldError] = []
        for key in bundle:
            if styles.is_style_key(key):
                continue
            if schema.types_with_key(key):
                errors.append(
                    FieldError(
                        "not_a_style_key",
                        f"{key!r} は見た目のキーではありません（幾何・内容・識別のキー）。"
                        "update_objects で変更してください",
                        key=key,
                        extra={
                            # 呼び出し側が渡した ids をそのまま使うので、
                            # そのまま送り返せば通る（プレースホルダの id を返さない）。
                            "corrected_call": {
                                "tool": "update_objects",
                                "arguments": {
                                    "items": [{"id": oid, key: bundle[key]} for oid in ids]
                                    or [{"id": 0, key: bundle[key]}]
                                },
                                "note": "見た目でないキーは update_objects で変更します"
                                + ("" if ids else "（id を対象のものに差し替えてください）"),
                            }
                        },
                    )
                )
            else:
                errors.append(
                    FieldError(
                        "unknown_key",
                        f"{key!r} というスタイルキーはありません",
                        key=key,
                        extra={
                            "allowed": list(styles.STYLE_KEYS),
                            "suggestion": _suggest(key, styles.STYLE_KEYS),
                        },
                    )
                )
        if errors:
            raise batch_error(errors)

    def apply_style(
        self,
        ids: list[int],
        style: dict[str, Any] | str | None = None,
        from_id: int | None = None,
        keys: list[str] | None = None,
        save_as: str | None = None,
        force: bool = False,
        undo_label: str | None = None,
        expect_revision: int | None = None,
    ) -> dict[str, Any]:
        """見た目キーの束を複数オブジェクトへ 1 undo ステップで配る。

        束の指定は 3 形のいずれか 1 つ:

        - `style={"stroke": "#333333", "stroke_width": 2}` — その場限りの束
        - `style="node"` — `save_as` で登録済みの名前（project.json に保存される）
        - `from_id=7` — 既存オブジェクトの見た目をコピーする

        `save_as="node"` を付けると、その束を名前付きで登録する。`ids=[]` と
        併せれば「配らずに定義だけ」もできる。

        **混在した型に配ったときの挙動**: text/math は `fill`/`stroke` ではなく
        `color` を使うなど、型によって持つキーが違う。持たないキーは黙って
        捨てず `skipped` として報告する（`update_objects` は同じ状況を
        `key_not_on_type` でエラーにするので、混在配布にはこちらを使う）。
        `from_id` のコピー（`keys` 未指定）では、コピー元と先の片方だけが connector なら
        `corner_radius` を配らず `skipped` に載せる（同名だが別の意味）。
        1 件も適用先が無い束はエラーにする（バッチ丸ごとの no-op を作らない）。
        """
        self._require_revision(expect_revision)
        ids, style = plain(ids), plain(style)
        if not isinstance(ids, list):
            raise AgentError("type_mismatch", "ids は配列です（定義だけなら ids=[]）")
        # 束の解決を先にやる。「束の指定が無い」ほうが「ids が空」より根本的な
        # 誤りなので、そちらを先に報告しないと修正案が 2 段階になる。
        bundle = self._resolve_style_bundle(list(ids), style, from_id, keys)
        self._check_style_vocabulary(list(ids), bundle)
        # 登録名と定義だけの束は値の検証を通らずに project.json へ入る。
        _require_savable(save_as=save_as, **bundle)
        if not ids and save_as is None:
            raise AgentError(
                "type_mismatch",
                "ids が空です。配らずに登録だけしたい場合は save_as を指定してください",
                corrected_call={
                    "tool": "apply_style",
                    "via": "charta_exec",
                    "arguments": {"ids": [], "style": bundle, "save_as": "my-style"},
                    "note": "この束を名前付きで登録します（配る場合は ids に対象を入れてください）",
                },
            )

        document = self._document
        from_type = self._resolve(from_id).type if from_id is not None and keys is None else None
        errors: list[FieldError] = []
        planned: list[tuple[BaseObject, dict[str, Any], list[str]]] = []
        for index, oid in enumerate(ids):
            obj = self._resolve(oid, index=index)
            locked_error = check_locked(obj, force, index=index)
            if locked_error is not None:
                errors.append(locked_error)
                continue
            own = set(styles.style_keys_for(obj.type))
            # `corner_radius` は rect と connector で同名だが別の意味（connector の既定 0 が
            # rect の角丸を黙って消す）。コピー元と先の片方だけが connector なら配らない。
            # `keys` で名指しされた場合と、明示の style={...}/登録名はそのまま配る。
            if from_type is not None and (from_type == "connector") != (obj.type == "connector"):
                own.discard("corner_radius")
            applicable = {k: v for k, v in bundle.items() if k in own}
            skipped = sorted(k for k in bundle if k not in own)
            if applicable:
                coerced, value_errors = _validate_values(
                    obj.type, applicable, obj_id=obj.id, index=index
                )
                if value_errors:
                    errors.extend(value_errors)
                    continue
                planned.append((obj, coerced, skipped))
            else:
                planned.append((obj, {}, skipped))
        if errors:
            raise batch_error(errors)
        if ids and not any(values for _obj, values, _skipped in planned):
            raise AgentError(
                "style_not_applicable",
                "そのスタイルのキーを持つオブジェクトが 1 つもありません",
                style_keys_by_type={
                    key: styles.types_with_style_key(key) for key in sorted(bundle)
                },
            )

        with self._macro(self._label(undo_label, f"スタイル適用 ({len(planned)} 件)")) as macro:
            if save_as is not None:
                old_styles = {n: dict(v) for n, v in document.styles.items()}
                macro.push(
                    SetStylesCommand(
                        document,
                        {**old_styles, str(save_as): dict(bundle)},
                        old_styles,
                        text=UNDO_PREFIX + f"スタイル登録 ({save_as})",
                    )
                )
            for obj, values, _skipped in planned:
                # font_size が寸法に効く math/text は、push 前（旧値のうち）に追従寸法を計算する。
                follow = box_follow_geometry(obj, values)
                for key, value in values.items():
                    macro.push(
                        SetPropertyCommand(
                            document,
                            obj,
                            key,
                            value,
                            _copy_value(getattr(obj, key)),
                            text=UNDO_PREFIX + f"スタイル {key}",
                        )
                    )
                if follow is not None:
                    old_geom = {k: _copy_value(getattr(obj, k)) for k in follow}
                    macro.push(
                        SetGeometryCommand(
                            document, obj, follow, old_geom, text=UNDO_PREFIX + "サイズ追従"
                        )
                    )
        return self._ok(
            styled=[
                {"id": obj.id, "applied": sorted(values), "skipped": skipped}
                for obj, values, skipped in planned
            ],
            style=bundle,
            saved_as=save_as,
            styles=sorted(document.styles),
        )

    def layout_objects(
        self,
        ids: list[int],
        mode: str = "row",
        gap: float = 40.0,
        gap_y: float | None = None,
        columns: int | None = None,
        align: str = "start",
        origin: list[float] | None = None,
        force: bool = False,
        undo_label: str | None = None,
        expect_revision: int | None = None,
    ) -> dict[str, Any]:
        """行/列/グリッドに**座標を計算して**並べる。

        `arrange_objects` は既に置かれている箱を揃えるだけで座標を作らない。
        「3 つのブロックを等間隔で横並び」はこちらを使うと 1 往復で済む。

        - 並ぶ順は `ids` に渡した順（空間順ではない）。
        - `mode="grid"` には `columns` が必須。列幅は各列の最大幅、行高は各行の最大高。
        - `origin` 省略時は対象全体の現在の外接矩形の左上から並べ直す。
        - **サイズは変えない**（位置だけ）。コネクタは対象外（独立した位置を持たない）。
        """
        self._require_revision(expect_revision)
        if mode not in arrange.LAYOUT_MODES:
            raise AgentError(
                "invalid_enum",
                f"mode は {list(arrange.LAYOUT_MODES)} のいずれかです",
                allowed=list(arrange.LAYOUT_MODES),
                suggestion=_suggest(mode, arrange.LAYOUT_MODES),
            )
        if align not in arrange.LAYOUT_ALIGNS:
            raise AgentError(
                "invalid_enum",
                f"align は {list(arrange.LAYOUT_ALIGNS)} のいずれかです",
                allowed=list(arrange.LAYOUT_ALIGNS),
                suggestion=_suggest(align, arrange.LAYOUT_ALIGNS),
            )
        if columns is not None:
            column_error = check_number("columns", columns)
            if column_error is None and columns != int(columns):
                column_error = FieldError("type_mismatch", "columns は整数です", key="columns")
            if column_error is not None:
                raise AgentError(column_error.code, column_error.message, key="columns")
        if mode == "grid" and (columns is None or columns < 1):
            raise AgentError(
                "invalid_value",
                "mode='grid' には 1 以上の columns が必要です",
                corrected_call={
                    "tool": "layout_objects",
                    "via": "charta_exec",
                    "arguments": {"ids": list(ids), "mode": "grid", "columns": 3},
                    "note": "3 列で並べます（列数は図に合わせて変えてください）",
                },
            )
        ids, origin = plain(ids), plain(origin)
        if origin is not None and (not isinstance(origin, list) or len(origin) != 2):
            raise AgentError("type_mismatch", "origin は [x, y] です")
        gap = _coordinate("gap", gap)
        if gap_y is not None:
            gap_y = _coordinate("gap_y", gap_y)
        if origin is not None:
            origin = [_coordinate("origin", v) for v in origin]

        objs = self._resolve_many(ids)
        before = _positions(objs)
        moved = self._edit.layout_objects(
            objs,
            mode,
            gap=float(gap),
            gap_y=None if gap_y is None else float(gap_y),
            columns=None if columns is None else int(columns),
            align=align,
            origin=(float(origin[0]), float(origin[1])) if origin is not None else None,
            text=UNDO_PREFIX + self._label(undo_label, f"レイアウト ({mode})"),
            force=force,
        )
        return self._ok(
            moved=[
                {"id": o.id, "bbox": list(resolved_bounding_box(self._document, o))} for o in moved
            ],
            note=(
                None
                if moved
                else "対象が無いか（コネクタ・ロック済みは除外）、既にその配置になっています"
            ),
            **self._group_members_left({o.id for o in moved}, {o.id for o in objs}),
            **self._waypoints_left(_position_deltas([(o, before[o.id]) for o in moved])),
        )

    def order_objects(
        self,
        ids: list[int],
        action: str,
        force: bool = False,
        expect_revision: int | None = None,
    ) -> dict[str, Any]:
        """z順の変更（front/back/forward/backward）とグループ化/解除。"""
        self._require_revision(expect_revision)
        if action not in _ORDER_ACTIONS:
            raise AgentError(
                "invalid_enum",
                f"action は {list(_ORDER_ACTIONS)} のいずれかです",
                allowed=list(_ORDER_ACTIONS),
            )
        objs = self._resolve_many(ids)
        if action == "group":
            group_id = self._edit.group_objects(objs, force=force)
            return self._ok(group_id=group_id, note=None if group_id else "対象が 2 個未満です")
        if action == "ungroup":
            released = self._edit.ungroup_objects(objs)
            return self._ok(ungrouped=[o.id for o in released])
        moved = self._edit.reorder_objects(
            objs, action, text=UNDO_PREFIX + f"z順 ({action})", force=force
        )
        document = self._document
        return self._ok(reordered=[{"id": o.id, "z_index": document.index_of(o)} for o in moved])

    # ------------------------------------------------------------------
    # アートボード・入出力・履歴
    # ------------------------------------------------------------------

    def set_artboard(
        self,
        width_px: int | None = None,
        height_px: int | None = None,
        width_mm: float | None = None,
        target_dpi: int | None = None,
        background: str | None = None,
    ) -> dict[str, Any]:
        current = self._document.artboard
        # 適用の前に、渡された引数を全部検証する（合成後の値は見ない。範囲外の値を持つ
        # 古い図でも、他の項目は変えられる）。
        for key, value, low, high in (
            ("width_px", width_px, ARTBOARD_PX_MIN, ARTBOARD_PX_MAX),
            ("height_px", height_px, ARTBOARD_PX_MIN, ARTBOARD_PX_MAX),
            ("width_mm", width_mm, 0.0, _ARTBOARD_MM_LIMIT),
            ("target_dpi", target_dpi, ARTBOARD_DPI_MIN, ARTBOARD_DPI_MAX),
        ):
            if value is None:
                continue
            number_error = check_number(key, value, low, high, exclusive_minimum=key == "width_mm")
            if number_error is not None:
                raise AgentError(
                    number_error.code, number_error.message, key=key, **number_error.extra
                )
        if background is not None:
            from app.agent.validate import coerce

            _value, error = coerce("background", background, {"kind": "color"})
            if error is not None:
                raise AgentError(error.code, error.message, **error.extra)
        new = Artboard(
            width_px=int(width_px) if width_px is not None else current.width_px,
            height_px=int(height_px) if height_px is not None else current.height_px,
            physical=Physical(
                width_mm=float(width_mm) if width_mm is not None else current.physical.width_mm,
                target_dpi=(
                    int(target_dpi) if target_dpi is not None else current.physical.target_dpi
                ),
            ),
            background=background if background is not None else current.background,
        )
        self._undo.push(
            SetArtboardCommand(self._document, new, current, text=UNDO_PREFIX + "アートボード設定")
        )
        return self._ok(artboard=schema.artboard_info(self._document))

    def export_file(
        self,
        kind: str | None = None,
        path: str | None = None,
        transparent: bool = False,
        outline_text: bool = False,
        *,
        format: str | None = None,  # noqa: A002 - 廃止エイリアス。renamed_argument で誘導する
        fmt: str | None = None,
    ) -> dict[str, Any]:
        """出版品質で書き出す。`path` は相対にすると既定の書き出し先に置かれる。

        `outline_text` の既定は **False**（CLAUDE.md §8。Nature 等の投稿規定が
        編集可能なテキストを要求するため 2026-08-02 に ON→OFF へ反転済み。UI の
        `_ask_outline_text` も既定 No）。フォント埋め込みを受け付けない入稿先の
        ときだけ True にする。**意図的な仕様**: この既定は `Preferences.
        export_outline_text`/`export_transparent_png` を参照しない（引数明示のみ）。
        エージェント経由の呼び出しは明示引数で完結させ、UI 側の環境設定と結合
        しない方針のため（環境設定レビュー所見。UI で「常にアウトライン化」を
        設定していても、エージェントに書き出させるときは明示的に指定する必要が
        ある）。

        `format` / `fmt` は誰もが推測しがちな誤引数名なので、素の TypeError に
        潰さず `renamed_argument` で `kind` へ誘導する（バッチメソッドの
        `items=None` と同じ理由で `kind`/`path` の既定を None にしてある —
        必須のままだと「format だけを送る」呼び方が束縛エラーに潰れて誘導が
        届かない）。
        """
        if format is not None or fmt is not None:
            old = "format" if format is not None else "fmt"
            raise renamed_argument(
                "export_file",
                old,
                "kind",
                note=f"{old} に渡していた値をそのまま kind に渡してください",
                hint=f"kind は {list(_EXPORT_KINDS)} のいずれかです。",
            )
        if kind is None:
            raise AgentError(
                "type_mismatch",
                f"kind は必須です（{list(_EXPORT_KINDS)} のいずれか）",
                allowed=list(_EXPORT_KINDS),
            )
        if path is None:
            raise AgentError(
                "type_mismatch",
                "path は必須です（相対パスにすると既定の書き出し先に置かれます）",
            )
        if kind not in _EXPORT_KINDS:
            raise AgentError(
                "invalid_enum", f"kind は {list(_EXPORT_KINDS)} です", allowed=list(_EXPORT_KINDS)
            )
        import os as _os

        if not _os.path.isabs(_os.path.expanduser(path)):
            # 相対パスは既定の書き出し先（<project>/exports、未保存ならランタイム配下）
            # に置く。これがあるので「パスを組み立てて許可リストに弾かれる」往復が消える。
            path = str(self._export_dir() / path)
        resolved = self._check_path(path)
        document = self._document
        if kind == "png":
            export_png(document, resolved, transparent=transparent)
        elif kind == "pdf":
            export_pdf(document, resolved, outline_text=outline_text)
        else:
            export_svg(document, resolved, outline_text=outline_text)
        import os

        return self._ok(path=resolved, kind=kind, bytes=os.path.getsize(resolved))

    def manage_project(self, action: str, path: str | None = None) -> dict[str, Any]:
        if action not in _PROJECT_ACTIONS:
            raise AgentError(
                "invalid_enum",
                f"action は {list(_PROJECT_ACTIONS)} です",
                allowed=list(_PROJECT_ACTIONS),
            )
        window = self._window
        if action == "new":
            window._replace_document(_new_document())
            window._project_dir = None
            return self._ok(project_dir=None)
        if action == "open":
            if not path:
                raise AgentError(
                    "type_mismatch", "open には path（プロジェクトディレクトリ）が必要です"
                )
            resolved = self._check_path(path, must_exist=True)
            import os

            if not os.path.exists(os.path.join(resolved, PROJECT_JSON_NAME)):
                raise AgentError(
                    "file_not_found", f"{resolved} に {PROJECT_JSON_NAME} がありません"
                )
            window._replace_document(load_document(resolved))
            window._project_dir = resolved
            return self._ok(project_dir=resolved)
        # save / save_as
        target = path or window._project_dir
        if not target:
            raise AgentError("type_mismatch", "保存先が未設定です。path を指定してください")
        resolved = self._check_path(target)
        try:
            window._project_io.save_to(resolved)
        except Exception as exc:  # noqa: BLE001 - 構造化エラーとして返すため捕捉
            raise AgentError(
                "save_failed", f"{resolved} への保存に失敗しました: {exc}", path=resolved
            ) from exc
        missing = self._missing_assets()
        if missing:
            return self._ok(project_dir=resolved, missing_assets=missing)
        return self._ok(project_dir=resolved)

    def _missing_assets(self) -> list[dict[str, Any]]:
        """画像が参照するのに実ファイルが無い `src` / `mask_src` を返す。"""
        import os

        document = self._window.scene.document
        return [
            {"id": obj.id, "src": src}
            for obj in document.objects
            if obj.type == "image"
            for src in (obj.src, obj.mask_src)
            if src and not os.path.isfile(resolve_asset_path(document, src))
        ]

    # ------------------------------------------------------------------
    # SAM3 選択的マスキング（非同期ジョブ）
    # ------------------------------------------------------------------

    @property
    def jobs(self) -> Any:
        """`JobManager`（初回アクセス時に生成する）。"""
        if self._jobs is None:
            from app.agent.jobs import JobManager

            self._jobs = JobManager(self, self._window)
        return self._jobs

    def mask_image(
        self,
        object_id: int,
        prompt: str = "",
        boxes: list[list[float]] | None = None,
        color: str | None = "#FFFFFF",
        opacity: float = 0.8,
        threshold: float = 0.5,
    ) -> dict[str, Any]:
        """SAM3 で対象物をセグメンテーションし、対象外を覆う／切り抜く（**非同期**）。

        推論は数秒〜数分（初回はモデルのダウンロード）かかるため、即座に `job_id` を
        返して裏で走らせる。進捗と結果は `get_job` で取る。
        """
        from app.ai import sam3

        if not sam3.is_available():
            raise AgentError(
                "missing_dependency",
                "SAM3 が利用できません（torch / transformers 未導入）。"
                "`uv sync --group dev --group sam --group agent` で導入してください",
                install="uv sync --group dev --group sam --group agent",
            )
        _require_savable(prompt=prompt)
        obj = self._resolve(object_id)
        if obj.type != "image":
            raise AgentError(
                "type_mismatch",
                f"mask_image は image 型にだけ使えます（id={object_id} は {obj.type}）",
                id=object_id,
            )
        if not prompt and not boxes:
            raise AgentError(
                "type_mismatch",
                "prompt（テキスト）か boxes（[[x1,y1,x2,y2], ...] 元画像座標）の"
                "少なくとも一方が必要です",
            )
        if color is not None:
            from app.agent.validate import coerce

            _value, error = coerce("mask_color", color, {"kind": "color_opt", "nullable": True})
            if error is not None:
                raise AgentError(error.code, error.message, **error.extra)
        if not 0.0 <= opacity <= 1.0:
            raise AgentError("out_of_range", "opacity は 0.0-1.0 です", minimum=0.0, maximum=1.0)

        try:
            job = self.jobs.start_mask_image(object_id, prompt, boxes, color, opacity, threshold)
        except ValueError as exc:
            raise AgentError("file_not_found", str(exc), id=object_id) from exc
        return self._ok(
            **job.to_dict(),
            note="get_job で進捗と結果を確認してください（完了時に自動でマスクが適用されます）",
        )

    def get_job(self, job_id: str | None = None) -> dict[str, Any]:
        """非同期ジョブの状態。`job_id` 省略で全件返す。"""
        if job_id is None:
            return self._ok(jobs=self.jobs.snapshot())
        job = self.jobs.get(job_id)
        if job is None:
            raise AgentError(
                "unknown_id",
                f"ジョブ {job_id} はありません",
                available=[j["job_id"] for j in self.jobs.snapshot()],
            )
        return self._ok(**job.to_dict())

    # ------------------------------------------------------------------
    # 履歴
    # ------------------------------------------------------------------

    def history(self, direction: str = "undo", steps: int = 1) -> dict[str, Any]:
        if direction not in ("undo", "redo"):
            raise AgentError(
                "invalid_enum", "direction は 'undo' か 'redo' です", allowed=["undo", "redo"]
            )
        undo = self._undo
        applied: list[str] = []
        for _ in range(max(1, int(steps))):
            if direction == "undo":
                if not undo.canUndo():
                    break
                applied.append(undo.undoText())
                undo.undo()
            else:
                if not undo.canRedo():
                    break
                applied.append(undo.redoText())
                undo.redo()
        return self._ok(
            direction=direction,
            applied=applied,
            can_undo=undo.canUndo(),
            can_redo=undo.canRedo(),
        )

    # ------------------------------------------------------------------
    # 人間との協調
    # ------------------------------------------------------------------

    def set_selection(self, ids: list[int]) -> dict[str, Any]:
        """人間の選択状態を明示的に変更する（生成系は既定でこれを呼ばない）。

        `ids` がちょうど 1 つのグループの一部だけなら、そのグループへ「入って」
        から選択する（`CanvasScene.select_exactly`。グループ内個別編集契約
        §F-6）。人間が画面上で 2 回クリックしてメンバーへ絞り込んだのと同じ
        状態になり、グループ全体へ再展開されない。

        ロック済み・非表示のオブジェクトは選択できない。`ok` は True のまま、
        該当分を `skipped`（`{"id", "reason"}`）と次の一手の `hint` で返す。
        """
        objs = self._resolve_many(ids)
        self._scene.select_exactly(objs)
        selection = [o.id for o in self._scene.selected_objects()]
        selected = set(selection)
        # 予測ではなく実際の選択結果との差分を取る（黙って落とす経路を作らない）。
        missed = [o for o in {o.id: o for o in objs}.values() if o.id not in selected]
        skipped = [{"id": o.id, "reason": _unselectable_reason(o)} for o in missed]
        result = self._ok(selection=selection, skipped=skipped)
        hint = _unselectable_hint(missed)
        if hint:
            result["hint"] = hint
        return result

    def highlight_objects(
        self, ids: list[int], label: str = "", duration_ms: int = 4000
    ) -> dict[str, Any]:
        """一時的なマーカーで対象を指し示す（ドキュメントには何も足さない）。

        マーカーは `CanvasScene._items` にも `Document.objects` にも入らないので、
        保存・スナップ・レイヤーパネル・3 系統の書き出しのいずれにも漏れない。
        """
        from app.agent.highlight import HighlightItem

        objs = self._resolve_many(ids)
        self._clear_highlights()
        for obj in objs:
            item = HighlightItem(visual_bounding_box(self._document, obj), label or str(obj.id))
            self._scene.addItem(item)
            self._highlight_items.append(item)
        duration = max(500, min(30_000, int(duration_ms)))
        timer = QTimer(self._window)
        timer.setSingleShot(True)
        timer.timeout.connect(self._clear_highlights)
        timer.start(duration)
        self._highlight_timer = timer
        return self._ok(highlighted=[o.id for o in objs], duration_ms=duration)

    def _clear_highlights(self) -> None:
        for item in self._highlight_items:
            item_scene = item.scene()
            if item_scene is not None:
                item_scene.removeItem(item)
        self._highlight_items = []
        if self._highlight_timer is not None:
            self._highlight_timer.stop()
            self._highlight_timer = None


# --------------------------------------------------------------------------
# モジュール関数
# --------------------------------------------------------------------------


#: 経由点つきのコネクタで書き換えても経由点が残る、経路の形を決めるキー。
_ROUTE_SHAPING_KEYS = frozenset(
    {
        "source_id",
        "target_id",
        "source_anchor",
        "target_anchor",
        "source_point",
        "target_point",
        "routing",
    }
)
#: `update_objects` でオブジェクトの位置を動かすキー。
_POSITION_KEYS = frozenset({"x", "y", "p1", "p2"})


def _positions(objs: list[BaseObject]) -> dict[int, list[tuple[float, float]]]:
    """移動量を後で求めるための位置の控え（箱は左上、線は両端）。コネクタは空。"""
    result: dict[int, list[tuple[float, float]]] = {}
    for obj in objs:
        if obj.GEOMETRY == "connector":
            points: list[Any] = []
        elif obj.GEOMETRY == "endpoints":
            points = [obj.p1, obj.p2]
        else:
            points = [(obj.x, obj.y)]
        result[obj.id] = [(float(p[0]), float(p[1])) for p in points]
    return result


def _position_deltas(
    moved: list[tuple[BaseObject, list[tuple[float, float]]]],
) -> dict[int, tuple[float, float]]:
    """`(obj, 移動前の控え)` から id -> 移動量を作る（線は動いた方の端の量）。"""
    deltas: dict[int, tuple[float, float]] = {}
    for obj, old in moved:
        for (ox, oy), (nx, ny) in zip(old, _positions([obj])[obj.id], strict=True):
            if (nx, ny) != (ox, oy):
                deltas[obj.id] = (nx - ox, ny - oy)
                break
    return deltas


def _coordinate(key: str, value: Any, index: int | None = None) -> float:
    """移動量・座標の引数 1 個を検証する（有限の数で、範囲内）。"""
    error = check_coordinate(key, value)
    if error is not None:
        extra = dict(error.extra)
        extra["key"] = error.key
        if index is not None:
            extra["index"] = index
        raise AgentError(error.code, error.message, **extra)
    return float(value)


def _add_force(errors: list[FieldError]) -> None:
    """ロック済みへ `force=true` で書いたときの案内は、案にも force が要る。"""
    for error in errors:
        call = error.extra.get("corrected_call")
        if call and call.get("tool") in ("move_objects", "update_objects") and "arguments" in call:
            call["arguments"]["force"] = True


def _self_loop_errors(planned: list[tuple[BaseObject, dict[str, Any]]]) -> list[FieldError]:
    """書き込みでコネクタの両端が同じ図形になるなら拒否する（元から同じものは通す）。"""
    merged: dict[int, tuple[BaseObject, dict[str, Any]]] = {}
    for obj, values in planned:
        if obj.type == "connector":
            merged.setdefault(obj.id, (obj, {}))[1].update(values)
    errors: list[FieldError] = []
    for obj, values in merged.values():
        source = values.get("source_id", obj.source_id)
        target = values.get("target_id", obj.target_id)
        if source is None or source != target:
            continue
        if (source, target) != (obj.source_id, obj.target_id):
            errors.append(
                FieldError(
                    "self_reference", "source_id と target_id は別である必要があります", id=obj.id
                )
            )
    return errors


def _reject_placing_waypoint_connector(document: Document, obj: BaseObject, index: int) -> None:
    """経由点と接続端の両方があるコネクタは `to` / `relative` で置けない。

    基準になる矩形が接続端の古いキャッシュなので、経由点が意味の無い量だけ動く。
    """
    if obj.type != "connector" or not obj.waypoints:
        return
    # 存在しない id の端は固定端として扱う（`carried_waypoints` と同じ判定）。
    if all(
        oid is None or document.object_by_id(oid) is None for oid in (obj.source_id, obj.target_id)
    ):
        return
    arguments: dict[str, Any] = {
        "items": [{"id": obj.id, "waypoints": [list(p) for p in obj.waypoints]}]
    }
    if obj.locked:  # ここへ来るのは force=true のときだけ
        arguments["force"] = True
    extra: dict[str, Any] = {
        "corrected_call": {
            "tool": "update_objects",
            "arguments": arguments,
            "note": "座標を通したい点に書き換えて送ってください（いまの値が入っています）",
        }
    }
    raise AgentError(
        "invalid_value",
        f"コネクタ {obj.id} は図形につながっているので to / relative では動かせません。"
        "経由点と固定端をずらすなら dx / dy、通る点を決め直すなら update_objects の waypoints です",
        index=index,
        id=obj.id,
        **extra,
    )


def _unselectable_reason(obj: BaseObject) -> str:
    if obj.locked:
        return "locked"
    if not obj.visible:
        return "hidden"
    return "not_selectable"


def _unselectable_hint(objs: list[BaseObject]) -> str:
    """選択できなかったものを選べるようにする `update_objects` 呼び出しを組み立てる。"""
    items: list[dict[str, Any]] = []
    for obj in objs:
        changes: dict[str, Any] = {}
        if obj.locked:
            changes["locked"] = False
        if not obj.visible:
            changes["visible"] = True
        if changes:
            items.append({"id": obj.id, **changes})
    if not items:
        return "get_scene で対象の状態を確認してください" if objs else ""
    # ロック済みの更新は force=true が無いと弾かれる。
    force = ", force=true" if any(o.locked for o in objs) else ""
    return (
        "選択するには先に "
        f"update_objects(items={json.dumps(items)}{force}) を実行してから、"
        "もう一度 set_selection を呼んでください"
    )


def _natural_text_size(values: dict[str, Any]) -> tuple[float, float]:
    """text の内容にちょうど合う箱の (width, height)。作成時の採寸と同じ。"""
    from app.scene.items.text_item import default_text_size

    font = QFont(values.get("font_family", "Noto Sans CJK JP"))
    font.setPointSizeF(max(float(values.get("font_size", 18.0)), 1.0))
    font.setBold(bool(values.get("bold", False)))
    font.setItalic(bool(values.get("italic", False)))
    return default_text_size(values.get("text", ""), font)


def _remeasured_label(
    obj: BaseObject, values: dict[str, Any], given: frozenset[str]
) -> dict[str, float] | None:
    """内容ちょうどの箱の本文を書き換えたときの箱（幅も測り直す）。該当しなければ None。

    手で大きさを変えた箱（広げた・折り返すまで狭めた）は、幅を保つ今までの追従に任せる。
    """
    if obj.type != "text" or "text" not in values or "width" in given:
        return None
    old = {k: getattr(obj, k) for k in ("text", "font_family", "font_size", "bold", "italic")}
    natural = _natural_text_size(old)
    # 高さは `refit_text_height` の「内容ちょうど」と同じ 1px まで許す（様式の変更では
    # 1px 以内の高さは書き換わらない）。
    if abs(obj.width - natural[0]) > 0.5 or abs(obj.height - natural[1]) > 1.0:
        return None
    width, height = _natural_text_size({**old, **values})
    shift = {"left": 0.0, "center": 0.5, "right": 1.0, "top": 0.0, "middle": 0.5, "bottom": 1.0}
    geometry = {"width": width}
    if "x" not in given:
        geometry["x"] = obj.x + (obj.width - width) * shift[values.get("align", obj.align)]
    if "height" not in given:
        geometry["height"] = height
        if "y" not in given:
            geometry["y"] = obj.y + (obj.height - height) * shift[values.get("valign", obj.valign)]
    turn = obj.rotation
    if turn % 360 and values.get("rotation", turn) == turn and not {"x", "y", "height"} & given:
        # 回転は箱の中心まわりなので、描かれる基準点が動かないように中心をずらす。
        du = (shift[values.get("align", obj.align)] - 0.5) * (obj.width - width)
        dv = (shift[values.get("valign", obj.valign)] - 0.5) * (obj.height - height)
        cos, sin = math.cos(math.radians(turn)), math.sin(math.radians(turn))
        geometry["x"] = obj.x + obj.width / 2 + du * cos - dv * sin - width / 2
        geometry["y"] = obj.y + obj.height / 2 + du * sin + dv * cos - height / 2
    return geometry


#: 矢じり形状の名前。
_ARROW_HEADS = tuple(next(s for s in PROPERTIES["connector"] if s.key == "arrow_end").options)


def _rename_connection_ends(
    specs: list[Any], known_refs: frozenset[str], *, allow_refs: bool
) -> tuple[list[Any], list[FieldError]]:
    """コネクタの端の書き間違い（from / to / source / target、id の欄の ref 名）を直す。

    返すのは (直した要素の列, 直した箇所ごとのエラー)。座標を書いた from / to は
    端点の別名として `validate_values` が扱う。
    """
    fixed_specs: list[Any] = []
    errors: list[FieldError] = []
    sides = {"from": "source", "source": "source", "to": "target", "target": "target"}
    sides.update(source_id="source", target_id="target", start="source", end="target")
    for index, spec in enumerate(specs):
        if not isinstance(spec, dict):
            fixed_specs.append(spec)
            continue
        fixed: dict[str, Any] = {}
        for key, value in spec.items():
            side = sides.get(key)
            new = None
            is_id = isinstance(value, int) and not isinstance(value, bool)
            if side and key.endswith("_id"):
                if allow_refs and isinstance(value, str) and value in known_refs:
                    new = f"{side}_ref"
            elif side and is_id:
                new = f"{side}_id"
            elif key in ("start", "end") and value not in known_refs and value in _ARROW_HEADS:
                pass  # "triangle" などは矢じり（arrow_start / arrow_end）の指定
            elif side and allow_refs and isinstance(value, str):
                new = f"{side}_ref"
            if new is None or new in spec or new in fixed:
                fixed[key] = value
                continue
            fixed[new] = value
            errors.append(
                FieldError(
                    "unknown_id" if key.endswith("_id") else "unknown_key",
                    f"{key}={value!r} は {new} に書きます",
                    key=key,
                    index=index,
                    extra={"suggestion": new},
                )
            )
        fixed_specs.append(fixed)
    return fixed_specs, errors


def _check_anchor_targets(
    errors: list[FieldError],
    geometries: dict[str, str],
    written: dict[str, Any],
    *,
    index: int,
    obj_id: int | None = None,
) -> None:
    """書かれたアンカー名を接続先の種類と突き合わせ、`errors` を直す・足す。"""
    sendable = True
    for key, geometry in geometries.items():
        name = written.get(key)
        if not isinstance(name, str):
            continue
        allowed = [*schema.ANCHOR_NAMES[geometry], *schema.SPECIAL_ANCHORS]
        if name in allowed:
            continue
        alias = anchor_alias(name)
        suggestion = alias if alias in allowed else None
        sendable = sendable and suggestion is not None
        extra = {"allowed": allowed, "suggestion": suggestion}
        found = [e for e in errors if e.key == key and e.code == "invalid_enum"]
        for error in found:
            error.extra.update(extra)
        if not found:
            errors.append(
                FieldError(
                    "invalid_enum",
                    f"この接続先の {key} は {allowed} のいずれかです（{name!r}）",
                    key=key,
                    index=index,
                    id=obj_id,
                    extra=extra,
                )
            )
    if not sendable:
        for error in errors:
            error.extra.pop("corrected_call", None)


def _has_shift(spec: dict[str, Any]) -> bool:
    """0 でも null でもない dx / dy があるか（0 / null は to・relative と併記してよい）。"""
    return any(spec.get(k) not in (None, 0) for k in ("dx", "dy"))


def _move_item_errors(
    obj: BaseObject, spec: dict[str, Any], index: int, force: bool
) -> list[FieldError]:
    """`move_objects` の要素で、黙って無視されることになる書き方を拒否する。"""
    reserved = schema.RESERVED_KEYS["move_item"]
    has_to = spec.get("to") is not None
    has_relative = spec.get("relative") is not None
    has_delta = "dx" in spec or "dy" in spec

    def error(code: str, key: str | None, message: str, **extra: Any) -> FieldError:
        return FieldError(code, message, key=key, index=index, id=obj.id, extra=extra)

    unknown = [k for k in spec if k not in reserved]
    if unknown:
        allowed = sorted(reserved)
        found = error(
            "unknown_key",
            unknown[0],
            f"move_objects の要素に {unknown} はありません。"
            "{dx, dy} / {to, anchor} / {relative} のどれかで書きます",
            keys=unknown,
            allowed=allowed,
        )
        if set(unknown) <= {"center", "at", "x", "y"}:
            found.extra["suggestion"] = "to"
        if has_to or has_relative or has_delta:
            return [found]
        point: Any = None
        anchor: str | None = None
        if set(unknown) == {"center"} and "anchor" not in spec:
            point, anchor = spec["center"], "center"
        elif set(unknown) == {"x", "y"} and "anchor" not in spec:
            point = [spec["x"], spec["y"]]
        elif set(unknown) == {"at"}:
            names = ["top_left", *schema.BOX_ANCHOR_FRACTIONS]
            given = spec.get("anchor")
            if given is not None and given not in names:
                given = anchor_alias(given) or given
            if given is None:
                return [
                    error(
                        "missing_anchor",
                        "anchor",
                        "at は move_objects では to と書き、anchor（箱のどの点を置くか）が要ります",
                        allowed=names,
                    )
                ]
            if given in names:
                point, anchor = spec["at"], given
            else:
                found.extra["allowed_anchors"] = names
        if point is None:
            return [found]
        if not (
            isinstance(point, list)
            and len(point) == 2
            and all(check_coordinate("to", c) is None for c in point)
        ):
            return [found]
        # 経由点のある接続済みコネクタは to で置けない。ロック済みは force が無ければ通らない。
        if (obj.type == "connector" and obj.waypoints) or (obj.locked and not force):
            return [found]
        item: dict[str, Any] = {"id": obj.id, "to": point}
        if anchor is not None:
            item["anchor"] = anchor
        arguments: dict[str, Any] = {"items": [item]}
        if force:
            arguments["force"] = True
        found.extra["corrected_call"] = {
            "tool": "move_objects",
            "arguments": arguments,
            "note": "直した要素だけの形です。元のバッチの要素と差し替えて送ってください",
        }
        return [found]

    errors: list[FieldError] = []
    if not (has_to or has_relative or has_delta):
        errors.append(
            error(
                "invalid_value",
                None,
                "動かす指定がありません。{dx, dy} / {to} / {relative} のどれか 1 つを書きます",
            )
        )
    elif spec.get("anchor") is not None and not has_to:
        errors.append(error("invalid_value", "anchor", "anchor は to と組で書きます"))
    elif has_to and _has_shift(spec) and not has_relative:
        errors.append(error("invalid_value", "to", "to は dx / dy と併用できません"))
    relative = spec.get("relative")
    if isinstance(relative, dict):
        keys = ("to", "side", "gap", "align")
        for key in relative:
            if key not in keys:
                errors.append(
                    error(
                        "unknown_key",
                        key,
                        f"relative に {key!r} はありません",
                        allowed=list(keys),
                        suggestion=_suggest(key, keys),
                    )
                )
    return errors


def _check_math_renderable(
    type_name: str,
    values: dict[str, Any],
    *,
    index: int | None = None,
    obj_id: int | None = None,
) -> FieldError | None:
    """math の latex を**適用前に**実レンダリングして検証する。

    適用してから失敗すると「モデルには入ったが絵は変わらない」というサイレント
    no-op になり、エージェントは成功したと誤認する。matplotlib のパーサ出力
    （"Unknown symbol: \\foo ..."）はそのまま actionable なので透過して返す。
    """
    if type_name != "math" or "latex" not in values:
        return None
    from app.math.mathtext_render import MathRenderError, get_math_svg

    try:
        get_math_svg(
            values["latex"], float(values.get("font_size", 18.0)), values.get("color", "#000000")
        )
    except MathRenderError as exc:
        return FieldError(
            code="math_render_failed",
            message=f"latex を描画できません: {exc}"
            "（mathtext は LaTeX のサブセット。\\usepackage 不可・日本語不可）",
            key="latex",
            index=index,
            id=obj_id,
        )
    return None


def _place_at(
    type_name: str, values: dict[str, Any], placement: Placement | None
) -> dict[str, Any]:
    """`at` / `center` を、大きさ（省略時はモデルの既定値）から x / y にする。"""
    if placement is None:
        return values
    probe = new_object(type_name, 0, **values)
    return {
        **values,
        "x": placement.x - placement.fx * probe.width,
        "y": placement.y - placement.fy * probe.height,
    }


def _copy_value(value: Any) -> Any:
    """undo 用の旧値を撮る。リストは参照を共有しないようコピーする。"""
    if isinstance(value, list):
        return [_copy_value(v) for v in value]
    return value


def _png_base64(image: Any) -> str:
    buffer = QBuffer()
    buffer.open(QBuffer.OpenModeFlag.WriteOnly)
    if not image.save(buffer, "PNG"):
        raise AgentError("internal_error", "PNG のエンコードに失敗しました")
    data = QByteArray(buffer.data())
    buffer.close()
    return base64.b64encode(bytes(data)).decode("ascii")


def _new_document() -> Document:
    from app.ui.main_window import _default_document

    return _default_document()


#: outline の 1 行に出す経由点の数。
_OUTLINE_WAYPOINTS = 4


def _grid_shape(obj: BaseObject) -> tuple[int, int]:
    """grid の (行数, 列数)。"""
    rows = rows_of(obj.cells)
    return len(rows), len(rows[0]) if rows else 0


def _cut(text: str, limit: int) -> str:
    """`limit` 文字に収める（切ったら末尾を「…」にする）。"""
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _format_outline(document: Document, entries: list[dict[str, Any]]) -> str:
    """大きなドキュメントを 1 オブジェクト 1 行で読ませるためのテキスト表。"""
    info = schema.artboard_info(document)
    lines = [
        f"artboard {info['width_px']}x{info['height_px']} px | "
        f"{info['physical']['width_mm']}mm @{info['physical']['target_dpi']}dpi "
        f"-> export {info['export_px'][0]}x{info['export_px'][1]} | "
        f"bg {info['background']} | revision {document.revision}",
        f"{'z':<3} {'id':<5} {'type':<10} {'group':<5} {'name':<14} geometry",
    ]
    for entry in sorted(entries, key=lambda e: e["z_index"]):
        bbox = entry["bbox"]
        geom = f"x={bbox[0]:.0f} y={bbox[1]:.0f} w={bbox[2]:.0f} h={bbox[3]:.0f}"
        if "p1" in entry:
            geom = f"p1={tuple(entry['p1'])} p2={tuple(entry['p2'])}"
        elif "source_id" in entry:
            geom = f"{entry['source_id']} -> {entry['target_id']} ({entry['routing']})"
        obj = document.object_by_id(entry["id"])
        if obj.GEOMETRY == "connector" and obj.waypoints:
            points = [f"({x:g},{y:g})" for x, y in obj.waypoints[:_OUTLINE_WAYPOINTS]]
            if len(obj.waypoints) > _OUTLINE_WAYPOINTS:
                points.append("…")
            geom += f" via=[{', '.join(points)}]"
        if obj.type == "grid":
            rows, cols = _grid_shape(obj)
            geom += f" cells={rows}x{cols}"
        if obj.type == "text":
            geom += f" text={_cut(obj.text, 24)!r}"
        elif obj.type == "math":
            geom += f" latex={_cut(obj.latex, 24)!r}"
        if has_label(obj):
            geom += f" label={_cut(obj.label, 24)!r}"
        if not entry["visible"]:
            geom += " hidden"
        if entry["locked"]:
            geom += " locked"
        lines.append(
            f"{entry['z_index']:<3} {entry['id']:<5} {entry['type']:<10} "
            f"{entry.get('group_id', '-'):<5} {_cut(entry['name'] or '-', 14):<14} {geom}"
        )
    return "\n".join(lines)


def known_types() -> list[str]:
    return sorted(OBJECT_REGISTRY)


def method_signatures() -> dict[str, list[dict[str, Any]]]:
    """公開 `AgentAPI` メソッドの引数を機械可読にした索引（`app.agent.methods` が使う）。

    `from __future__ import annotations` があるので `inspect.signature` の
    `annotation` は文字列で来る（`app.agent.schema._ANNOTATION_KINDS` と同じ前提）。
    `self` と `*args` / `**kwargs` は含めない。`host.py` は import しない
    （`app.agent.host` は `app.agent.api` を import するので、逆向きにすると循環する）。
    """
    result: dict[str, list[dict[str, Any]]] = {}
    for name in sorted(dir(AgentAPI)):
        if name.startswith("_"):
            continue
        attr = getattr(AgentAPI, name, None)
        if not callable(attr) or isinstance(attr, property):
            continue
        params: list[dict[str, Any]] = []
        for pname, param in inspect.signature(attr).parameters.items():
            if pname == "self":
                continue
            if param.kind in (
                inspect.Parameter.VAR_POSITIONAL,
                inspect.Parameter.VAR_KEYWORD,
            ):
                continue
            has_default = param.default is not inspect.Parameter.empty
            params.append(
                {
                    "name": pname,
                    "type": (
                        param.annotation
                        if param.annotation is not inspect.Parameter.empty
                        else None
                    ),
                    "required": not has_default,
                    "default": param.default if has_default else None,
                    # 廃止された引数名（renamed_argument のトラップ）は残っているが、
                    # 印を付けないと「使ってよい引数」に見えて誤誘導する。
                    "deprecated": pname in agent_methods.deprecated_params(name),
                }
            )
        result[name] = params
    return result
