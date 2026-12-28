#!/usr/bin/env python3
"""charta の MCP ブリッジ（stdio）。

動作中の charta プロセスへ Unix ドメインソケット経由で JSON-RPC を中継するだけの、
薄い別プロセス。**charta 本体は MCP SDK に一切依存しない**（Blender / Krita /
Unity / Godot MCP と同じ構成）。仕様や SDK が変わってもこの 1 ファイルの差し替えで済む。

登録（``<REPO>`` はリポジトリの絶対パス）::

    claude mcp add charta -- uv run --directory <REPO> --no-sync python tools/charta_mcp.py

接続先の選び方:
1. 環境変数 ``CHARTA_SOCKET``
2. ``$XDG_RUNTIME_DIR/charta/instances.json`` の中で最も新しい生存インスタンス
3. ``$XDG_RUNTIME_DIR/charta/*.sock`` の中で最も新しいもの

charta が起動していない場合もブリッジは死なず、起動方法を添えたエラーを返す。
"""

from __future__ import annotations

import difflib
import json
import os
import socket
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.agent import paths  # noqa: E402  (sys.path 調整の後に import する必要がある)

try:
    from mcp.server.fastmcp import FastMCP
    from mcp.types import CallToolResult, TextContent
except ModuleNotFoundError:  # pragma: no cover - 依存グループ未導入時の案内
    print(
        "charta MCP ブリッジには mcp パッケージが必要です。\n"
        "  uv sync --group dev --group sam --group agent\n"
        "で導入してください（SAM3 を使わないなら --group sam は省略可。グループを並べ忘れた\n"
        "sync は他グループを venv から削除します。本体 charta 側に mcp は不要です）。",
        file=sys.stderr,
    )
    raise

CONNECT_TIMEOUT_S = 3.0
CALL_TIMEOUT_S = 120.0

#: 送信後に失敗しても再送してよいメソッド（状態を変えない）。
#: `app/agent/host.py` は PySide6 を import するため複製している（一致はテストで固定）。
READ_ONLY_METHODS: frozenset[str] = frozenset(
    {
        "describe_state",
        "describe_schema",
        "get_scene",
        "get_svg",
        "render",
        "critique",
        "export_file",
        "get_job",
    }
)

INSTRUCTIONS = """\
charta は研究図用の単ページ・ベクター作図アプリ（ローカル版「1 ページだけの PowerPoint」）。
あなたが編集しているのは、人間が今まさに開いているドキュメントである。変更は即座に画面へ反映され、
人間はあなたの 1 回の呼び出しを Ctrl+Z 一発で取り消せる。

## 進め方
1. 使う型は `describe_schema(type="rect")`、引数形は `describe_schema(method="create_objects")` の
   ように要る分を引く（引数なしの全件は大きい）。**キー名を推測しないこと。**
2. `get_scene` で現状を把握（id / 型 / 名前 / bbox / z順 / 選択）。
3. `create_objects` / `update_objects` / `move_objects` / `connect_objects` で変更する。
   1 呼び出し = 1 undo エントリなので、ひとまとまりの作業は 1 呼び出しにする。
   **配列引数は `items`、要素はフラット**（`{"id": 5, "fill": "#ff0000"}`。
   `{"id":.., "set": {...}}` 形は廃止）。作ってつなぐのは `create_objects` の
   `ref` + `connections` で 1 往復。
4. `critique` で機械可読に点検し、必要なら `render_canvas` で目視する。
   **思った通りに描けたと仮定しないこと。**

## 複合操作は charta_exec
3 手以上の複合操作（グリッド配置・一括リスタイル等）は `charta_exec` で Python を 1 回書く
（`describe_schema(method="charta_exec")`）。次の操作には MCP ツールが無く、その中で
`api.<名前>(...)` として呼ぶ（引数は `describe_schema(method=<名前>)`。結果は `print`）:
- `api.layout_objects`: 行 / 列 / グリッドに座標を計算して並べる
- `api.arrange_objects`: 整列と等間隔分布
- `api.duplicate_objects`: 複製（画像・マスクごと）
- `api.apply_style`: 見た目の束を配る・名前を付けて登録する
- `api.get_svg`: SVG テキスト

## 作法
- **人間の選択状態を奪わないこと。** 生成系の `select` は既定 false。
  指し示したいときは `highlight_objects`（一時マーカー）。
- 作ったオブジェクトには `name` を付ける（人間はレイヤーパネルで見る）。
- `busy` が返ったら人間が操作中（ダイアログ・メニュー・ドラッグ・曲線の作図 / crop /
  SAM3 マスク / 曲線ノード / テキストの編集）。`retry_after_ms` 待って再試行する。force しない。
- `result_unknown` が返ったら、その変更は**適用済みかもしれない**。送り直す前に
  `get_scene` で状態を確かめる。
- 応答の `revision` が呼び出しの間で飛んでいたら人間が編集したので、`get_scene` で読み直す。
  前提が崩れると困る変更には `expect_revision` を渡す（create_objects / update_objects /
  move_objects / connect_objects / delete_objects / order_objects）。

## 画像と座標
- `render_canvas` は PNG の**ファイルパス**を返す。組込みのファイル読み取りツールで開く
  （インライン base64 はトークンを 10 倍以上使う）。
- 単位はアートボード px。原点は左上、+x は右、+y は下。画像 px は `render_canvas` の
  戻り値だけで、`artboard_x = region.x + image_x / scale_x`。
- **text の `font_size` と `label_font_size` はポイントで px ではない**（math はほぼ px）。
- mm は `px = mm * artboard.px_per_mm`。`export_px` は書き出しのラスター寸法で、座標ではない。

## 落とし穴
- line / arrow に x / y / width / height は無い（`p1` / `p2`）。connector の端は接続先とアンカー。
- z 順は `get_scene` の配列順（後ろほど前面）。変えるのは `order_objects`。
- 色は `#rrggbb`。null を書けるキーと型ごとのキーは `describe_schema` で確認する。
- 行列・表は `grid`、多角形は `curve` の `points_px`、中心で置くのは `center` / `at`、
  重ねる要素は `group`、線の説明は `label`（どれも `create_objects` の説明にある）。
"""


# --------------------------------------------------------------------------
# 接続
# --------------------------------------------------------------------------


class ChartaError(Exception):
    """charta 側から返ったエラー、または接続不良。メッセージは JSON。"""


def _lost(message: str, code: str = "connection_lost") -> str:
    return json.dumps(
        {"ok": False, "code": code, "message": message},
        ensure_ascii=False,
    )


def _pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def _discover_socket() -> str | None:
    explicit = os.environ.get("CHARTA_SOCKET")
    if explicit:
        return explicit

    instances_file = paths.instances_path()
    if instances_file.exists():
        try:
            entries = json.loads(instances_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            entries = []
        live = [
            e
            for e in entries
            if isinstance(e, dict)
            and _pid_alive(int(e.get("pid", -1)))
            and Path(str(e.get("socket", ""))).exists()
        ]
        if live:
            live.sort(key=lambda e: e.get("started_at", 0.0), reverse=True)
            return str(live[0]["socket"])

    candidates = [
        p
        for p in paths.runtime_dir().glob("*.sock")
        if p.stem.isdigit() and _pid_alive(int(p.stem))
    ]
    if candidates:
        candidates.sort(key=lambda p: p.stat().st_mtime, reverse=True)
        return str(candidates[0])
    return None


class ChartaConnection:
    """charta へのソケット接続（切れたら次回呼び出しで貼り直す）。"""

    def __init__(self) -> None:
        self._sock: socket.socket | None = None
        self._file: Any = None
        self._path: str | None = None
        self._next_id = 0

    def close(self) -> None:
        if self._file is not None:
            try:
                self._file.close()
            except OSError:
                pass
        if self._sock is not None:
            try:
                self._sock.close()
            except OSError:
                pass
        self._sock = None
        self._file = None
        self._path = None

    def _connect(self) -> None:
        path = _discover_socket()
        if path is None:
            raise ChartaError(
                json.dumps(
                    {
                        "ok": False,
                        "code": "charta_not_running",
                        "message": "動作中の charta が見つかりません。",
                        "hint": "charta を起動してください: uv run --no-sync python main.py"
                        "（別インスタンスに繋ぎたい場合は CHARTA_SOCKET を設定）",
                        "searched": str(paths.runtime_dir()),
                    },
                    ensure_ascii=False,
                )
            )
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.settimeout(CONNECT_TIMEOUT_S)
        try:
            sock.connect(path)
        except OSError as exc:
            sock.close()
            raise ChartaError(
                json.dumps(
                    {
                        "ok": False,
                        "code": "charta_not_running",
                        "message": f"{path} に接続できません（{exc}）。",
                        "hint": "charta が終了した可能性があります。起動し直してください。",
                    },
                    ensure_ascii=False,
                )
            ) from exc
        sock.settimeout(CALL_TIMEOUT_S)
        self._sock = sock
        self._file = sock.makefile("rb")  # 読み取り専用。送信は生ソケット
        self._path = path

    def call(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        """失敗したら 1 回だけ再接続して再送する（charta の再起動をまたいでも復帰する）。

        ただし変更系は、要求が charta に届いた可能性があれば再送しない（二重適用になる）。
        """
        for attempt in (0, 1):
            if self._sock is None:
                self._connect()
            assert self._sock is not None and self._file is not None
            self._next_id += 1
            request = {
                "jsonrpc": "2.0",
                "id": self._next_id,
                "method": method,
                "params": {k: v for k, v in params.items() if v is not None},
            }
            payload = memoryview(json.dumps(request, ensure_ascii=False).encode("utf-8") + b"\n")
            sent = 0
            try:
                # 判定基準: カーネルが 1 バイトでも受理したら「届いた可能性あり」。
                # バッファ付き write/flush では受理量が分からないので send() で数える。
                while sent < len(payload):
                    sent += self._sock.send(payload[sent:])
                line = self._file.readline()
                # 改行で終わらない行は、応答の途中で切れたもの。
                failure = None if line.endswith(b"\n") else "charta が応答しません"
            except TimeoutError:
                # 接続は生きている。charta が固まっているか、長い処理の途中。
                failure = (
                    f"{CALL_TIMEOUT_S:g} 秒以内に応答がありません"
                    "（charta がまだ処理中の可能性があります）"
                )
            except OSError as exc:
                failure = f"charta との接続が切れました（{exc}）"
            if failure is None:
                break
            self.close()
            if sent and method not in READ_ONLY_METHODS:
                raise ChartaError(
                    _lost(
                        f"{failure}。{method} の要求は届いた可能性があり、結果は不明です。"
                        "再送する前に get_scene / describe_state の revision で"
                        "状態を確かめること。",
                        code="result_unknown",
                    )
                )
            if attempt:
                raise ChartaError(_lost(failure))
        response = json.loads(line)
        if "error" in response:
            data = response["error"].get("data") or {
                "ok": False,
                "code": "rpc_error",
                "message": response["error"].get("message", ""),
            }
            raise ChartaError(json.dumps(data, ensure_ascii=False))
        return response["result"]


_conn = ChartaConnection()


def _call(_rpc_method: str, /, **params: Any) -> dict[str, Any]:
    """RPC を 1 本呼ぶ。

    第 1 引数は**位置専用**（`/`）にしてある。普通の引数名にすると、`method` や
    `params` という名前の RPC 引数を持つツール（`describe_schema(method=...)`）で
    「got multiple values for argument」になる。位置専用なら **kwargs と
    構造的に衝突しない。
    """
    return _conn.call(_rpc_method, params)


# --------------------------------------------------------------------------
# ツール定義
# --------------------------------------------------------------------------


#: ツールの引数名の取り違え（本体のメソッドの引数名・廃止された名前など）-> ブリッジの引数名。
#: 行き先の引数を持つツールでだけ効く。
_ARGUMENT_ALIASES = {
    "async_": "run_async",
    "async": "run_async",
    "objects": "items",
    "updates": "items",
    "moves": "items",
    "connections": "items",
    "format": "kind",
    "fmt": "kind",
    "id": "object_id",
}

#: difflib が別の意味の引数を返すので、候補を出さない名前（inline -> include）。
_NO_SUGGESTION = frozenset({"inline"})

#: ツールの引数ではなく items の要素に書くキー（ツールごと）。
_ITEM_KEYS = {
    "create_objects": {"group", "ref", "type", "center", "at", "points_px", "anchor"},
    "update_objects": {"center", "at", "points_px", "anchor"},
    "move_objects": {"anchor"},
}

#: MCP ツールを無くしたメソッド（`methods.API_ONLY_METHODS` と同じ。一致はテストで固定）。
_MOVED_TOOLS = frozenset(
    {"apply_style", "arrange_objects", "duplicate_objects", "get_svg", "layout_objects"}
)


def _compact(structured: dict[str, Any], *, error: bool = False) -> CallToolResult:
    text = json.dumps(structured, ensure_ascii=False, separators=(",", ":"))
    return CallToolResult(
        content=[TextContent(type="text", text=text)],
        structuredContent=structured,
        isError=error,
    )


def _tool_moved(name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    # JSON ではなく repr にする（true / null を Python の True / None にする）。
    return {
        "ok": False,
        "code": "tool_moved",
        "message": f"MCP ツール {name} はありません。charta_exec の中で api.{name}(...) "
        "として呼びます。何も実行していません",
        "corrected_call": {
            "tool": "charta_exec",
            "arguments": {"source": f"print(api.{name}(**{arguments!r}))"},
        },
    }


class _CompactMCP(FastMCP):
    """ツールの戻り値を改行・字下げなしの JSON にする（FastMCP の既定は indent=2）。

    ツールに無い引数は拒否する。FastMCP は知らない引数を黙って捨てるので、そのままだと
    `critique(async_=true)` が同期で走り、`dry_run=true` を付けた変更が実際に適用される。
    """

    def _unknown_arguments(self, name: str, arguments: dict[str, Any]) -> dict[str, Any] | None:
        tool = self._tool_manager.get_tool(name)
        if tool is None:
            return None
        allowed = sorted(tool.parameters.get("properties", {}))
        unknown = sorted(set(arguments or {}) - set(allowed))
        if not unknown:
            return None
        hints = {}
        item_keys = [k for k in unknown if k in _ITEM_KEYS.get(name, ())]
        for key in unknown:
            if key in item_keys or key in _NO_SUGGESTION:
                continue
            alias = _ARGUMENT_ALIASES.get(key)
            near = [alias] if alias in allowed else difflib.get_close_matches(key, allowed, n=1)
            if near:
                hints[key] = near[0]
        message = f"{name} に {unknown} という引数はありません。何も実行していません"
        if item_keys:
            message += f"。{item_keys} は items の各要素の中に書きます"
        error: dict[str, Any] = {
            "ok": False,
            "code": "unknown_argument",
            "message": message,
            "unknown": unknown,
            "allowed": allowed,
        }
        if hints:
            error["suggestion"] = hints
        return error

    async def call_tool(self, name: str, arguments: dict[str, Any]) -> Any:
        if name in _MOVED_TOOLS:
            return _compact(_tool_moved(name, arguments or {}), error=True)
        error = self._unknown_arguments(name, arguments)
        if error is not None:
            return _compact(error, error=True)
        result = await super().call_tool(name, arguments)
        if not (isinstance(result, tuple) and isinstance(result[1], dict)):
            return result
        return _compact(result[1])


mcp = _CompactMCP("charta", instructions=INSTRUCTIONS)


@mcp.tool()
def describe_state() -> dict[str, Any]:
    """charta の現在状態: 選択・現在ツール・undo 履歴・プロジェクト・アートボード・
    そして `busy`（人間がダイアログを開いている／ドラッグ中／crop・マスク編集中か）。
    変更が `busy` で拒否されたときは必ずこれで理由を確認すること。"""
    return _call("describe_state")


@mcp.tool()
def describe_schema(
    type: str | None = None, method: str | None = None
) -> dict[str, Any]:  # noqa: A002
    """全オブジェクト型の**書き込めるキー・型・値域・enum の選択肢・既定値**と、
    幾何種別の契約（どのキーが真実源か）、そして**メソッドの引数形**を返す。
    全部を返すと大きい（6 万文字超）ので、要る型・メソッドに絞って呼ぶ。

    `type` を指定すると 1 オブジェクト型に絞れる（`methods` は省かれる）。
    `method` を指定すると 1 メソッドの引数形（バッチ要素の形・実例・廃止された
    引数名）に絞れる（`object_types` は省かれる。MCP ツール名でも引ける）。
    **メソッドの引数形が分からなくなったら**
    `describe_schema(method="create_objects")` のように呼ぶこと
    （`charta_exec` を含む全 RPC メソッドがここで引ける）。両方省略すると
    全型 + 全メソッド + 落とし穴一覧が返る
    （`type` / `method` を指定した応答に落とし穴の全一覧は入らない）。"""
    return _call("describe_schema", type=type, method=method)


@mcp.tool()
def get_scene(
    ids: list[int] | None = None,
    types: list[str] | None = None,
    intersecting: list[float] | None = None,
    detail: str = "summary",
    format: str = "json",  # noqa: A002
) -> dict[str, Any]:
    """存在するオブジェクトの一覧（id / 型 / 名前 / bbox / z順 / 可視 / ロック / グループ / 選択）。

    `ids`・`types`・`intersecting`（[x,y,w,h] のアートボード px）で絞り込める。
    `detail="full"` で全プロパティ（コネクタは解いた経路の点列 `route`、curve / freehand は
    頂点の絶対座標 `points_px` も返る。32 点を超えると省略）、
    `format="outline"` は `objects` の代わりに 1 行 1 オブジェクトのテキスト表を返す
    （group 列つき。非表示は hidden、ロックは locked。`detail` は効かない。
    オブジェクトが多いときはこちらが安い）。"""
    return _call(
        "get_scene",
        ids=ids,
        types=types,
        intersecting=intersecting,
        detail=detail,
        format=format,
    )


@mcp.tool()
def render_canvas(
    source: str = "artboard",
    region: list[float] | None = None,
    object_ids: list[int] | None = None,
    padding: float = 24.0,
    max_edge: int = 1024,
    overlay: str = "none",
    transparent: bool = False,
    include: list[str] | None = None,
) -> dict[str, Any]:
    """キャンバスを PNG にして **ファイルパスを返す**（返り値の `path` を読み取りツールで開く）。

    - `source="artboard"`: 書き出しと同じクリーンな図（ハンドル・グリッドを含まない）
    - `source="window"`: 人間が今見ている画面そのもの（選択ハンドル・開いているダイアログが写る）
    - `object_ids` を渡すとその和集合にズームする（細部の確認に有効）
    - `region` は [x, y, w, h]（アートボード px）
    - `overlay`: none | labels | boxes | full。どの形が どの id か分からないときは "full"
    - `max_edge` は長辺の画素数（256〜2048、既定 1024）

    戻り値には既定で `path` / `view` / `warnings` しか入らない（レスポンスを小さく保つため）。
    可視オブジェクト全件の **画像 px の bbox** が要るときだけ `include=["objects"]` を渡すと、
    `view` の変換式と合わせてオーバーレイ無しでもピクセルと id を対応付けられる。
    `include=["all"]` で全部、`include=[]` で最小。

    `warnings` は全診断コードを返す: offscreen（完全に画面外）/ clipped（一部が
    はみ出して書き出すと切れる）/ degenerate（退化寸法）/ overlap（重なり）/
    occluded（遮蔽）/ text_overflow（文字あふれ）/ low_contrast（低コントラスト）/
    small_text（出力実寸で小さすぎる文字）/ invisible（塗りも線も無く不可視な
    rect/ellipse/curve/grid）。
    **診断だけが目的なら `critique` のほうが安い**（PNG を書き出さず、直し方がある
    所見には `corrected_call` が付く）。ここの `warnings` には `corrected_call` は
    付かない（PNG を見るついでに拾う位置づけ）。"""
    return _call(
        "render",
        source=source,
        region=region,
        object_ids=object_ids,
        padding=padding,
        max_edge=max_edge,
        overlay=overlay,
        transparent=transparent,
        include=include,
    )


@mcp.tool()
def critique(
    checks: list[str] | None = None,
    ids: list[int] | None = None,
    include_suggestions: bool = True,
    run_async: bool = False,
) -> dict[str, Any]:
    """図の破綻を**機械可読に**点検する（読み取り専用・PNG を書き出さない）。

    完全に画面外・**一部がはみ出して書き出すと切れる**・退化寸法・重なり・遮蔽・
    文字あふれ・低コントラスト・出力実寸で小さすぎる文字・**塗りも線も無く
    不可視な図形**を 1 往復でまとめて返す。重なりには、線のラベルが図形・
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
    grid の上に置いた文字のあふれにも付かない。

    **描いた直後にこれを 1 回呼ぶ方が `render_canvas` で目視するより安く、
    判定もぶれない。**

    `checks` に渡せる名前: offscreen / clipped / degenerate / overlap /
    occluded / text_overflow / low_contrast / small_text / invisible。
    絞ると該当検査だけ（既定は全件）。`ids` を渡すと、その id を参照する
    所見だけに絞れる。

    `run_async=True`（RPC 側の引数名は `async_`）にするとワーカースレッドで
    解析して即座に `job_id` を返す（オブジェクトが数百ある図で画面を固めない
    ため）。結果は `get_job` で拾う。解析は `Document` に触らない純関数なので
    スレッドに出しても競合しない。"""
    return _call(
        "critique",
        checks=checks,
        ids=ids,
        include_suggestions=include_suggestions,
        async_=run_async,
    )


@mcp.tool()
def create_objects(
    items: list[dict[str, Any]],
    connections: list[dict[str, Any]] | None = None,
    insert_at: str = "front",
    select: bool = False,
    undo_label: str | None = None,
    expect_revision: int | None = None,
) -> dict[str, Any]:
    """オブジェクトをまとめて作成する（全体で 1 undo エントリ）。

    各要素は `{"type": ..., ...プロパティ}` とフラット。型は rect / ellipse / line /
    arrow / freehand / curve / text / math / grid（image は `place_image`）。

    幾何は型によって違う:
    - box 型（rect/ellipse/text/math/freehand/curve/grid）: x / y / width / height / rotation
    - line / arrow: **p1 と p2**（絶対アートボード px）。x / y は無い
    text と math は width / height を省くと内容に合わせて採寸される。grid は省くと
    セルが 24px 角（片方だけ省くと正方形のセルになるように決める）。

    - cells は [[行], ...]（行 → 列の順。各要素は '#rrggbb' か null = 塗りなし。
      全行同じ長さ、合計 10000 セルまで）。行列・ヒートマップ・表の下地は
      rect を並べず grid 1 個で作る。cell_stroke は全セルの線、stroke は外枠。
      数値は grid より手前に text を重ねる。行 r・列 c（0 始まり）のセルの箱は、
      px = (width + cell_gap) / cols、py = (height + cell_gap) / rows として
      [x + c*px, y + r*py, px - cell_gap, py - cell_gap]（rotation 0。
      cell_gap がセルに対して極端に大きいときだけ縮む）。
      text をこの箱に置き align='center', valign='middle' にする

    - points_px は curve / freehand の頂点 `[[x, y], ...]`（絶対アートボード px）。
      x / y / width / height / points / rotation / at / anchor / center とは一緒に書かない
      （位置・大きさ・向きは点から決まる）。
      多角形・台形は type=curve に closed=true・tension=0（角ばった直線。0.5 は滑らかな曲線）で
      作る。塗りだけなら角は尖り、線の角は線幅の半分だけ丸い。最初の点を最後に繰り返さなくてよい。
      すでに回転している図形に update_objects で書いても、点は指定した位置に描かれる。
      描いた形を回すなら、後の要素か次の呼び出しで rotation を書く。
      freehand は smoothing=0（既定）のとき点を通り、0 より大きいと途中の点は通らない
    - center は箱型（rect / ellipse / text / math / curve / freehand / grid。image は
      update_objects で）の中心 `[cx, cy]`。大きさを省いた text / math も、
      採寸した後で中心を合わせるので、作ってから動かす必要がない。x / y とは一緒に書けない。
      update_objects では latex や font_size の変更で箱の大きさが変わっても中心がそこに来る。
      text は後で伸びたときも中心を保つなら align='center' にする。
      中心以外の点で合わせるなら at: [x, y] と anchor（tl top tr left center right bl bottom br。
      回転前の箱の点）を書く。center は anchor='center' の短い形
    - group は、同じ名前（文字列）を付けた items / connections を 1 つの新しいグループにする
      （2 つ以上。戻り値の `groups` に 名前 -> group_id）。
      整数を渡すと既存の group_id に加わる（200 件を超えて呼び出しを分けるとき）。
      同じグループの中の重なりと遮蔽は critique が報告しないので、
      わざと重ねた要素だけに付ける（パネル全体に付けると本当の重なりも報告されなくなる）。
      線のラベルの重なり（part='label'）は同じグループでも報告する。
      グループは移動や整列では一緒に動かない（指定しなかったメンバーは置いていかれ、
      戻り値の group_members_left に出る）

    **作る → つなぐを 1 往復で**: 要素に `"ref": "A"` を付け、`connections` から
    `{"source_ref": "A", "target_ref": "B"}` で参照する。端点は `*_id`（既存）と
    `*_ref`（この呼び出しで作るもの）を混ぜてよい。戻り値の `refs` に ref -> id が入る。

        create_objects(
          items=[{"ref": "A", "type": "rect", "x": 300, "y": 420, "width": 320, "height": 220},
                 {"ref": "B", "type": "rect", "x": 1300, "y": 420, "width": 320, "height": 220},
                 {"type": "text", "x": 300, "y": 420, "width": 320, "height": 220,
                  "text": "A", "align": "center", "valign": "middle"}],
          connections=[{"source_ref": "A", "target_ref": "B",
                        "source_anchor": "right", "target_anchor": "left"}])

    矩形内の文字は（楕円でも同じ）、text を矩形と同じ box に置き `align`/`valign` で寄せると
    y の手計算が要らない。
    line / arrow と `connections` の説明文は `label` に書く（線に付いて動く。空白だけは
    ラベルなし）。`label_position` は 0〜1、`label_offset` は `[dx, dy]`(px)・+y が下
    （線の上側は dy が負）、`label_bold` / `label_italic` は bool、`label_background` の
    null は背景なし。
    `connections` の線が通る点は `waypoints`（`[[x, y], ...]`）で指定できる
    （指定した線は間の図形を避けない。詳しくは `connect_objects`）。
    戻り値の `connectors` には解いた経路の点列 `route` が入る。
    有効なキーは `describe_schema` で確認すること。items も connections も
    1 件でも不正なら**何も適用されない**。"""
    return _call(
        "create_objects",
        items=items,
        connections=connections,
        insert_at=insert_at,
        select=select,
        undo_label=undo_label,
        expect_revision=expect_revision,
    )


@mcp.tool()
def update_objects(
    items: list[dict[str, Any]],
    force: bool = False,
    undo_label: str | None = None,
    expect_revision: int | None = None,
) -> dict[str, Any]:
    """プロパティをまとめて変更する（全体で 1 undo エントリ）。

    各要素はフラット: `{"id": 7, "fill": "#ff0000"}`。同じ変更を複数へまとめてかける
    なら `{"ids": [7, 8], "opacity": 0.5}`。
    値は型・値域・enum に照らして検証され、1 件でも不正なら**何も適用されない**
    （エラーには許容値と修正候補が入る）。ロック済みオブジェクトは `force=true` が要る。
    位置を変えたいときは `move_objects` のほうが確実（line/arrow でも正しく動く）。

    `points_px` / `center` / `at` + `anchor` もここで書ける（書き方は `create_objects` の
    説明と同じ。image の center / at はここでだけ使える）。
    text の本文を変えると、width を指定せず箱が内容ちょうど（改行を含む複数行も）なら
    幅も測り直す（align の辺を保ち、高さは valign を保つ。同じ undo）。手で広げた箱と、
    狭めて折り返した箱は幅を保つ。回転した text は align / valign の基準点を保つ
    （同じ要素で x / y / height を指定するか、回転を変える場合を除く）。
    math は左上を保つ。中心を保つなら center も一緒に書く。
    箱が追従した要素は、戻り値の `changed` に追従したキーが入り、`bbox` が付く。

    経由点が取り残されたコネクタは戻り値の `waypoints_left` に、置いていかれたグループの
    メンバーは `group_members_left` に出る。"""
    return _call(
        "update_objects",
        items=items,
        force=force,
        undo_label=undo_label,
        expect_revision=expect_revision,
    )


@mcp.tool()
def move_objects(
    items: list[dict[str, Any]],
    undo_label: str | None = None,
    expect_revision: int | None = None,
    force: bool = False,
) -> dict[str, Any]:
    """オブジェクトを移動する。**幾何種別を問わず正しく動く唯一の移動手段。**

    各要素はフラットで、3 つの形のいずれか 1 つ:
    - `{"id": 7, "dx": 40, "dy": 0}` — 相対移動量
    - `{"id": 7, "to": [x, y], "anchor": "top_left"}` — 絶対座標（`anchor` は to に置く箱の点。
      `top_left`（既定）か tl top tr left center right bl bottom br）
    - `{"id": 7, "relative": {"to": 3, "side": "below", "gap": 40, "align": "center"}}`
      — 他オブジェクト基準の配置（`side`: above/below/left_of/right_of/inside、
      `align`: start/center/end、`gap` 既定 24）。呼び出し側で bbox を取って
      算術する往復が要らなくなる。

    box 型は x/y、line/arrow は p1 と p2 を一緒に、connector は固定端点と経由点を動かす
    （図形につながった端は動かない）。両端の図形を同じ量だけ動かすと経由点も一緒に動き
    （戻り値の `carried`）、取り残されたコネクタは `waypoints_left` に出る。
    ロック済みオブジェクトは `force=true` が無ければ拒否される（何も動かさない）。
    座標と移動量は有限の数（絶対値 1e7 まで）。
    図形につながっていて経由点があるコネクタは `to` / `relative` で動かせない。
    要素のキーは id / dx / dy / to / anchor / relative だけ。他のキー、移動指定なし、
    `to` の無い `anchor`、`to` / `relative` と 0 でも null でもない dx / dy の併用、
    `relative` の中の未知キーはエラー。
    グループは一緒に動かない。指定しなかったメンバーは戻り値の `group_members_left` に出る
    （両端の接続先がどちらも動くか、ロックされずに指定されている、線と経由点の無いコネクタは数えない）。
    要素は**配列順に解決する**ので、同じ呼び出しの中で先に動かした相手を後の
    要素の `relative.to` に指定できる（「A の下に B、B の下に C」が 1 往復）:

        move_objects(items=[
            {"id": B, "relative": {"to": A, "side": "below", "gap": 40}},
            {"id": C, "relative": {"to": B, "side": "below", "gap": 40}},
        ])"""
    return _call(
        "move_objects",
        items=items,
        undo_label=undo_label,
        expect_revision=expect_revision,
        # 指定が無ければ送らない（`force` を知らない起動中の古い charta でも動くように）。
        force=force or None,
    )


@mcp.tool()
def delete_objects(
    ids: list[int], undo_label: str | None = None, expect_revision: int | None = None
) -> dict[str, Any]:
    """オブジェクトを削除する（1 undo エントリ）。
    削除対象に繋がっていたコネクタは孤立せず、その端点が最後の座標で固定化される。
    **ロック済みも削除する**（`force` は無い）。消す前に `locked` を確かめること。"""
    return _call("delete_objects", ids=ids, undo_label=undo_label, expect_revision=expect_revision)


@mcp.tool()
def order_objects(
    ids: list[int], action: str, force: bool = False, expect_revision: int | None = None
) -> dict[str, Any]:
    """重なり順の変更とグループ化。

    `action`: front | back | forward | backward | group | ungroup。
    z 順は `get_scene` の配列順が真実源で、`z` フィールドを直接書いてはいけない。
    ロック済みは、z 順と group では `force=true` が無ければ除いて続行する（除いた id は
    返らない）。ungroup はロックを見ずに解除する。
    これから作る図形は `create_objects` の `group` で作成時にグループ化できる。"""
    return _call(
        "order_objects", ids=ids, action=action, force=force, expect_revision=expect_revision
    )


@mcp.tool()
def connect_objects(
    items: list[dict[str, Any]],
    undo_label: str | None = None,
    expect_revision: int | None = None,
) -> dict[str, Any]:
    """**既存の**図形どうしを追従するコネクタで結ぶ（接続先を動かすと線も追従する）。

    各要素は `{"source_id": 3, "target_id": 5, "source_anchor": "right",
    "target_anchor": "left", "routing": "straight"|"orthogonal", "arrow_end": "triangle",
    "arrow_size": 12, "arrow_start": "none", "corner_radius": 0}`。
    矢じり（`arrow_start` / `arrow_end`）は none / triangle / open / circle / bar（`bar` は抑制を
    表す T 字）。`corner_radius` は折れ角を丸める半径（0 = 直角。折れ角のある経路、
    つまり orthogonal と経由点つきの straight で効く）。
    アンカーは box 型が tl/top/tr/left/center/right/bl/bottom/br、line が start/center/end、
    共通で "nearest"（既定）。ほかの名前と、接続先の型に無い名前は invalid_enum。
    orthogonal は辺のアンカー（top / bottom / left / right）から垂直に出入りする。
    nearest は、箱型の図形では相手に向いた辺の中点を選ぶ
    （斜めに並んだ 2 つの箱は L 字。間の図形にふさがれていれば、同じ側の辺どうしなど別の辺に替える。
    line / arrow では最寄りの端点か中点）。
    箱型の center は向きを持たない（図形の中心から引くので線が図形に重なる）。
    line / arrow の center には線に直角に入る（斜めの線を除く）。
    コネクタ同士は避け合わない: 横一列・縦一列の行きと帰り、
    1 つの図形から複数へ分かれる線は重なって読みにくくなるので、
    source_anchor / target_anchor を明示して分ける
    （例: 戻りは top → top、分岐は right → left）。
    接続先の箱のすぐ上・下（12px 以内）に置いた背景なしの text（キャプション）は、
    その箱から出入りする線がまっすぐ横切る（背景を付けた text・見出しは避ける）。
    `label` で線に付いて動くラベルを付ける（例: `{"source_id": 3, "target_id": 5,
    "label": "yes"}`。空白だけはラベルなし。`label_position` は 0〜1、`label_offset` は
    `[dx, dy]`(px)・+y が下（線の上側は dy が負）、`label_bold` / `label_italic` は bool、
    `label_background` の null は背景なし）。

    `waypoints` は線が通る点 `[[x, y], ...]`（絶対アートボード px、始点側から順、最大 32 点）。
    自動の経路が意図と違うとき・線どうしが重なるときに使う。曲がり角にしたい座標を渡すと確実
    （例: 上へ出て y=896 で右へ、x=755 で下へ → `[[755, 896]]`）。
    orthogonal は点と点の間を直角に折れ、straight は直線で結ぶ。
    経由点を指定した線は間の図形を避けない（critique も言わない）。
    接続先の片方だけを動かしても経由点は動かない
    （move_objects などで両端の図形を同じ量だけ動かすと一緒に動く。
    ロック済みのコネクタは動かない）。
    `get_scene` などが返す `route` を書き戻すときは、両端の点を除く。
    `[]` で解除して自動の経路に戻す。

    これから作る図形も一緒に結ぶなら `create_objects` の `items`（`ref` 付き）+
    `connections` のほうが 1 往復で済む。
    戻り値の `created` には解いた経路の点列 `route` が入る。"""
    return _call(
        "connect_objects",
        items=items,
        undo_label=undo_label,
        expect_revision=expect_revision,
    )


@mcp.tool()
def place_image(
    path: str,
    x: float | None = None,
    y: float | None = None,
    width: float | None = None,
    select: bool = False,
    undo_label: str | None = None,
) -> dict[str, Any]:
    """画像ファイルをプロジェクトの `assets/` に複製して配置する。

    `x` / `y` は配置中心（省略でアートボード中央）。`width` を指定すると
    アスペクト比を保ってその幅にする。読み書きできるディレクトリは制限されている
    （プロジェクト・カレント・~/Pictures など。環境変数 CHARTA_AGENT_PATHS で追加可）。"""
    return _call(
        "place_image", path=path, x=x, y=y, width=width, select=select, undo_label=undo_label
    )


@mcp.tool()
def export_file(
    kind: str, path: str, transparent: bool = False, outline_text: bool = False
) -> dict[str, Any]:
    """出版品質で書き出す。`kind`: png（高DPIラスター）| pdf（ベクター）| svg（ベクター）。

    **`path` は相対にするのが確実**（`"figure.svg"` など）。保存済みなら
    `<project>/exports/`、未保存ならランタイム配下に置かれる。絶対パスは許可ルートの
    配下のみで、現在の値は `describe_state` の `paths.allowed_roots` /
    `paths.default_export_dir` で事前に引ける。

    `transparent` は png のみ。`outline_text` は pdf / svg で、**既定 False**
    （Nature 等の投稿規定が編集可能なテキストを要求するため）。フォント埋め込みを
    受け付けない入稿先のときだけ True にする（再現性は上がるが編集不能になる）。"""
    return _call(
        "export_file", kind=kind, path=path, transparent=transparent, outline_text=outline_text
    )


@mcp.tool()
def manage_project(action: str, path: str | None = None) -> dict[str, Any]:
    """プロジェクト（`project.json` + `assets/` を含む 1 ディレクトリ）の操作。

    `action`: new | open | save | save_as。open と save_as には `path`（ディレクトリ）が要る。
    **open / new は現在のドキュメントと undo 履歴を捨てる。** 人間の作業を消さないよう注意。

    save / save_as は取り込み済みの画像（`assets/`）ごと保存先へ引き継ぐ。参照先の画像が
    見つからなかったときだけ、戻り値に `missing_assets`（id と src）が付く。"""
    return _call("manage_project", action=action, path=path)


@mcp.tool()
def set_artboard(
    width_px: int | None = None,
    height_px: int | None = None,
    width_mm: float | None = None,
    target_dpi: int | None = None,
    background: str | None = None,
) -> dict[str, Any]:
    """アートボード（キャンバス）の設定を変える。指定した項目だけ更新される。

    `width_mm` / `target_dpi` は入稿寸法（論文の 1 カラム幅は多くが 80〜90mm）。
    `background` は `#rrggbb`。"""
    return _call(
        "set_artboard",
        width_px=width_px,
        height_px=height_px,
        width_mm=width_mm,
        target_dpi=target_dpi,
        background=background,
    )


@mcp.tool()
def undo_redo(direction: str = "undo", steps: int = 1) -> dict[str, Any]:
    """元に戻す / やり直す。`direction`: undo | redo。
    人間の操作も同じ履歴に入っているので、自分の変更だけを狙って戻すつもりで
    無闇に多段 undo しないこと。"""
    return _call("history", direction=direction, steps=steps)


@mcp.tool()
def set_selection(ids: list[int]) -> dict[str, Any]:
    """人間の選択状態を変更する。**頼まれていないなら呼ばないこと。**
    「選択中のものを赤くして」のような指示は `get_scene` の `selection` を読めば足りる。

    ロック済み・非表示の id は選択できず、`skipped`（id と reason）で返る。その場合は
    `hint` に、選択できるようにする呼び出しが書かれる。"""
    return _call("set_selection", ids=ids)


@mcp.tool()
def highlight_objects(ids: list[int], label: str = "", duration_ms: int = 4000) -> dict[str, Any]:
    """対象を一時的なマーカーで指し示す（数秒で消える）。

    ドキュメントには何も追加されず、選択状態も変えず、保存にも書き出しにも現れない。
    人間に「これのことです」と伝えたいときに使う。"""
    return _call("highlight_objects", ids=ids, label=label, duration_ms=duration_ms)


@mcp.tool()
def mask_image(
    object_id: int,
    prompt: str = "",
    boxes: list[list[float]] | None = None,
    color: str | None = "#FFFFFF",
    opacity: float = 0.8,
    threshold: float = 0.5,
) -> dict[str, Any]:
    """SAM3 で画像の対象物を切り出し、対象外を覆う／切り抜く（**非同期**）。

    `prompt` はテキスト（例 "the microscope"）、`boxes` は元画像座標の
    `[[x1, y1, x2, y2], ...]`。少なくとも一方が要る（併用可）。
    `color=null` にすると覆うのではなく**切り抜く**（対象外を透明にする）。

    推論は数秒〜数分（初回はモデルのダウンロード）かかるので `job_id` が即座に返る。
    `get_job` で進捗を見ること。完了すると自動でマスクが適用される（1 undo エントリ）。
    `sam` 依存グループ未導入なら missing_dependency が返る。"""
    return _call(
        "mask_image",
        object_id=object_id,
        prompt=prompt,
        boxes=boxes,
        color=color,
        opacity=opacity,
        threshold=threshold,
    )


@mcp.tool()
def get_job(job_id: str | None = None) -> dict[str, Any]:
    """非同期ジョブ（`mask_image` など）の状態。`job_id` 省略で全件。

    `state`: running | done | error。running のうちは数秒おきに見ること。"""
    return _call("get_job", job_id=job_id)


@mcp.tool()
def charta_exec(source: str, timeout_s: float = 10.0) -> dict[str, Any]:
    """charta のプロセス内で Python を実行する（込み入った作業はこれが最短）。

    名前空間: `api`（MCP ツールの元になっている検証付き API。MCP ツールに無い
    `api.layout_objects` / `api.arrange_objects` / `api.duplicate_objects` /
    `api.apply_style` / `api.get_svg` もここから呼べる）/ `doc`（Document）/ `scene` /
    `window` / `undo`（QUndoStack）/ `edit`（EditController）/ `cmds`（QUndoCommand 群）/
    `objects` / `geometry` / `serialize` / `arrange` / `bounding_box` / `translate_geom`。

    MCP ツール名と違うもの: render_canvas は `api.render`、undo_redo は `api.history`
    （exec の中の変更は戻せないので、終わってから undo_redo）、critique の run_async は `async_`。
    `api.duplicate_objects` は dx / dy を取らず、元から x / y とも 20 px ずれた位置に作る。
    例（元の 200 px 右に置く）:
    `r = api.duplicate_objects([4])` の後
    `api.move_objects([{"id": c["id"], "dx": 180, "dy": -20} for c in r["created"]])`
    座標や点の配列は tuple / NumPy でもよい。

    実行全体が 1 undo エントリ（`AI: exec`）になる。stdout / stderr が返る。
    例外はトレースバックごと返る。途中で例外が出ても、そこまでの変更は戻らず 1 件の undo
    として残る（`error.partial_changes` が true。undo_redo で戻してから直して再実行する）。
    api の検証エラーは error.detail に errors / suggestion / corrected_call ごと返る。
    GUI スレッドで走るため実行中は画面が固まる。既定 10 秒で打ち切られる
    （打ち切りはスクリプトの行で起きる。api の呼び出しの途中では切らず、
    その呼び出しが終わってから切る）。

    例:
        for i, oid in enumerate(panel_ids):
            api.move_objects([{"id": oid, "to": [60 + (i%4)*440, 60 + (i//4)*320]}])
    """
    return _call("charta_exec", source=source, timeout_s=timeout_s)


def main() -> None:
    try:
        mcp.run(transport="stdio")
    finally:
        _conn.close()


if __name__ == "__main__":
    main()
