"""RPC メソッドの引数形状を機械可読で公開する層（Qt 非依存）。

**動機**: `describe_schema` はオブジェクトのプロパティしか返さず、メソッドの
引数形（バッチ要素はフラットか・配列引数の名前は何か・廃止された引数名は
何に改名されたか）が機械可読で引けないのが、実地で観測された往復の主因
だった（CLAUDE.md「## 15 エージェント制御サーバ」直前の節を参照）。さらに
`charta_exec` を使えば複合操作が 1 往復で済むのに、`describe_schema` がその
存在も使い方も説明しないためエージェントから発見できなかった。

**循環 import を避ける向き**: `app.agent.schema` が `app.agent.api` を
import すると循環（かつ Qt 混入）になるため、ここも `app.agent.api` を
import しない。逆向き（`api.py` がこのモジュールを import する）は
既存の `from app.agent import paths, render, schema` と同じ向きなので
循環しない。`app.agent.exec_env` は Qt 非依存（`AgentAPI` / `MainWindow` は
`TYPE_CHECKING` のみ）なので import してよい。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from app.agent import exec_env, schema
from app.graphics import diagnostics

_RESERVED = schema.RESERVED_KEYS


@dataclass(frozen=True)
class FieldSpec:
    """バッチ要素の 1 フィールド。"""

    key: str
    kind: str
    required: bool
    note: str = ""


@dataclass(frozen=True)
class BatchSpec:
    """配列引数（全バッチメソッドで名前は必ず `items`）の要素の形。"""

    param: str
    element: tuple[FieldSpec, ...]
    reserved: tuple[str, ...]
    note: str = ""


@dataclass(frozen=True)
class MethodSpec:
    """1 RPC メソッドのドキュメント（`describe_schema(method=...)` の中身）。"""

    #: MCP のツール名がこのメソッド名と違う場合は、ここに併記すること
    #: （例: RPC `render` は MCP ツール `render_canvas`）。
    summary: str
    batch: BatchSpec | None = None
    #: そのまま params として送れる形。1 メソッド 1 個に抑える（レスポンス肥大の抑制）。
    example: dict[str, Any] = field(default_factory=dict)
    #: {旧引数名: 新引数名}。旧名は実在するキーワード専用引数であること
    #: （`tests/test_agent_methods.py::test_declared_params_match_signatures` が守る）。
    deprecated_aliases: dict[str, str] = field(default_factory=dict)
    notes: tuple[str, ...] = ()
    #: `charta_exec` だけ True（`AgentAPI` のメソッドではなく `AgentHost` が提供する）。
    host_only: bool = False


def _reserved(name: str) -> tuple[str, ...]:
    return tuple(sorted(_RESERVED[name]))


_CREATE_ITEM_FIELDS = (
    FieldSpec(
        "type",
        "enum",
        True,
        "rect/ellipse/line/arrow/freehand/text/math のいずれか。"
        "image は place_image、connector は connections（このメソッドの connections 引数）で作る",
    ),
    FieldSpec(
        "ref",
        "text_opt",
        False,
        "同じ呼び出しの connections から source_ref/target_ref で参照するための任意の名前。"
        "呼び出し内で一意であること",
    ),
)

_UPDATE_ITEM_FIELDS = (
    FieldSpec("id", "int_opt", False, "対象 1 件（ids と排他ではないが片方で足りる）"),
    FieldSpec("ids", "unknown", False, "対象を複数まとめて同じ変更をかけたいとき（[id, ...]）"),
)

_CONNECTION_ITEM_FIELDS = (
    FieldSpec("source_id", "object_ref", False, "既存オブジェクトの id（source_ref と排他）"),
    FieldSpec("target_id", "object_ref", False, "既存オブジェクトの id（target_ref と排他）"),
    FieldSpec(
        "source_ref",
        "text_opt",
        False,
        "create_objects の items で宣言した ref。"
        "connect_objects では使えない（既存同士専用のため）",
    ),
    FieldSpec(
        "target_ref",
        "text_opt",
        False,
        "create_objects の items で宣言した ref。"
        "connect_objects では使えない（既存同士専用のため）",
    ),
)

_MOVE_ITEM_FIELDS = (
    FieldSpec("id", "int", True, "対象オブジェクト"),
    FieldSpec("dx", "number", False, "x 方向の移動量（to / relative と併用不可）"),
    FieldSpec("dy", "number", False, "y 方向の移動量（to / relative と併用不可）"),
    FieldSpec("to", "point", False, "絶対座標 [x, y]（dx/dy / relative と併用不可）"),
    FieldSpec("anchor", "enum", False, "'top_left'（既定）か 'center'。to の基準点"),
    FieldSpec(
        "relative",
        "unknown",
        False,
        "他オブジェクト基準の配置 {to: 基準の id, "
        "side: above/below/left_of/right_of/inside, gap: 数値(既定 24), "
        "align: start/center/end(既定 center)}。dx/dy/to と併用不可。"
        "bbox を取って自分で算術する往復が要らなくなる",
    ),
)

_EXEC_NOTES: tuple[str, ...] = (
    "名前空間: " + ", ".join(exec_env.NAMESPACE_NAMES),
    f"既定タイムアウト {exec_env.DEFAULT_TIMEOUT_S}s、上限 {exec_env.MAX_TIMEOUT_S}s"
    "（timeout_s で調整）",
    "実行全体が 1 undo マクロ（ラベル 'AI: exec'）にまとまるので、"
    "人間は Ctrl+Z 一発で結果をまるごと戻せる",
    "GUI スレッドで走るため実行中は画面が固まる。長い処理には向かない",
    "3 手以上の複合操作（グリッド配置・一括リスタイル等）は、宣言的ツールを"
    "何度も呼ぶよりこちらのほうが往復が減って速い",
)

METHOD_SPECS: dict[str, MethodSpec] = {
    "describe_state": MethodSpec(
        summary="アプリの現在状態（busy の理由・選択・undo 履歴・機能可用性）。",
        notes=("busy が返ったら人間が操作中。理由と retry_after_ms が入る",),
    ),
    "describe_schema": MethodSpec(
        summary="オブジェクト型のプロパティとメソッドの引数形。"
        "method を指定すると 1 メソッドに絞れる（このメソッド自身もそう）。",
        example={"method": "create_objects"},
        notes=(
            "type と method はどちらも省略可。両方省略すると object_types 全件 + "
            "methods 全件 + traps が返る",
            "未知の method 名は unknown_method + available + suggestion で返る",
        ),
    ),
    "get_scene": MethodSpec(
        summary="存在するオブジェクトの一覧（id / 型 / 名前 / bbox / z順 / 選択）。",
        example={"detail": "summary", "format": "outline"},
        notes=('detail="full" のコネクタは、解いた経路の点列 route も返す',),
    ),
    "get_svg": MethodSpec(
        summary="SVG テキストとしての「読める」ビュー（画像を含む図では巨大になりうる）。",
    ),
    "render": MethodSpec(
        summary="キャンバスを PNG にしてファイルパスを返す（MCP ツール名は render_canvas）。",
        example={"source": "artboard", "include": ["objects", "warnings"]},
        notes=(
            "既定の include は ['warnings'] のみ。id とピクセルの対応が要るときだけ "
            "include=['objects'] を足す（件数に比例して肥大するため既定では返さない）",
        ),
    ),
    "critique": MethodSpec(
        summary="図の破綻を機械可読に点検する（完全に画面外・一部がはみ出して"
        "書き出すと切れる・退化寸法・重なり・遮蔽・文字あふれ・低コントラスト・"
        "出力実寸で小さすぎる文字・塗りも線も無く不可視な図形）。読み取り専用。",
        example={"checks": ["overlap", "low_contrast"]},
        notes=(
            "PNG を書き出さないので render より安く、判定もぶれない。"
            "描いた直後に 1 回呼ぶと「見えているつもり」の失敗をまとめて潰せる",
            "所見の corrected_call はそのまま送れる"
            "（move_objects / update_objects / order_objects のいずれか）。"
            "収束する直し方が無い所見には付かない",
            "overlap は、線のラベルが図形・他の線・他のラベルに掛かるものも出す"
            "（part='label'）。相手が図形なら other_part は無い。other_part='line' は他の線で、"
            "relation='struck' は文字の上を線が通る、'covers' はラベルが線を隠す。"
            "other_part='label' は他のラベルで、1 組 1 件、id は奥の方",
            "ラベル同士の所見の案は、奥のラベルに置き場が無いと手前（other_id）のラベルを動かす",
            "ラベルの所見は、自分の線の近く（64px か箱の高さ以内）に、その所見を消せる位置が"
            "無いとき（線・ラベルとの重なりと small_text は、何にも掛からない位置が無いとき）は"
            "corrected_call が付かない。"
            "手前に塗りのある図形や画像が重なっている範囲へは移さない"
            "（そこにあるラベルにも案が付かないことがある）。相手の線のアンカーや"
            "waypoints を変える・相手のラベルを動かす・label を短くする・図形の間隔を広げる、の"
            "どれかで直す",
            "ラベル先（楕円・矩形・画像）に収まらない文字は、縮めると出力で 6pt を下回るとき、"
            "または中央に置くとアートボードからはみ出すときは corrected_call が付かない"
            "（ラベル先を広げる・アートボード内へ移す・箱の幅を狭めて折り返すか、"
            "文字を短くする）",
            "密な図では所見が多くなるので ids / checks で絞る",
            # 定数から組み立てる（2026-09-25 追加）: 診断コードが増えても
            # ここが手直し漏れで陳腐化しない（`app.graphics.diagnostics` は
            # Qt 非依存で `app.agent.api` を import しないので、この向きの
            # import は循環にならない）。
            "checks に渡せる名前: " + ", ".join(diagnostics.CHECK_NAMES),
            "checks 省略で全件。ids を渡すと、その id を参照する所見だけに絞る",
            "async_=True で即座に job_id を返しワーカースレッドで解析する"
            "（オブジェクトが数百ある図向け）。結果は get_job で拾う",
            "render(include=['warnings']) も同じ検査を返すが、suggestion は付かない",
        ),
    ),
    "create_objects": MethodSpec(
        summary="複数のオブジェクトを 1 undo ステップで作成する（image は place_image を使う）。",
        batch=BatchSpec(
            param="items",
            element=_CREATE_ITEM_FIELDS,
            reserved=_reserved("create_item"),
            note="type / ref 以外のキーはすべて type ごとのプロパティ"
            "（describe_schema(type=...) で確認）。全件検証が通るまで 1 つも適用しない",
        ),
        example={
            "items": [
                {
                    "ref": "A",
                    "type": "rect",
                    "x": 300,
                    "y": 420,
                    "width": 320,
                    "height": 220,
                },
                {
                    "ref": "B",
                    "type": "rect",
                    "x": 1300,
                    "y": 420,
                    "width": 320,
                    "height": 220,
                },
            ],
            "connections": [
                {
                    "source_ref": "A",
                    "target_ref": "B",
                    "source_anchor": "right",
                    "target_anchor": "left",
                }
            ],
        },
        deprecated_aliases={"objects": "items"},
        notes=(
            "作る → つなぐは items の ref + connections で 1 往復（作成後に id を "
            "見て connect_objects を呼ぶ 2 往復が不要になる）",
            "line / arrow の items と connections は label で線に付いて動くラベルを持てる"
            "（空白だけはラベルなし。label_position は 0〜1、label_offset は [dx, dy](px)・"
            "+y が下で、線の上側に離すなら dy を負に。label_bold / label_italic は bool、"
            "label_background の null は背景なし）",
            "戻り値の connectors には、解いた経路の点列 route が入る",
            "connections の線が通る点は waypoints（[[x, y], ...]）で指定できる。"
            + schema._WAYPOINTS_NOTE,
        ),
    ),
    "place_image": MethodSpec(
        summary="画像ファイルを assets/ に複製して配置する（create_objects では作れない）。",
    ),
    "connect_objects": MethodSpec(
        summary="既存の図形どうしを追従するコネクタで結ぶ。",
        batch=BatchSpec(
            param="items",
            element=_CONNECTION_ITEM_FIELDS,
            reserved=_reserved("connection_item"),
            note="source_id/target_id は connector の実プロパティ（source_ref/target_ref は "
            "create_objects と同じ呼び出し内でしか使えない）",
        ),
        example={
            "items": [
                {
                    "source_id": 3,
                    "target_id": 5,
                    "source_anchor": "right",
                    "target_anchor": "left",
                }
            ]
        },
        deprecated_aliases={"connections": "items"},
        notes=(
            "orthogonal は辺のアンカー（top / bottom / left / right）から垂直に出入りする。"
            "nearest は、箱型の図形では相手に向いた辺の中点を選ぶ"
            "（斜めに並んだ 2 つの箱は L 字。"
            "間の図形にふさがれていれば、同じ側の辺どうしなど別の辺に替える。"
            "line / arrow では最寄りの端点か中点）。"
            "箱型の center は向きを持たない（図形の中心から引くので線が図形に重なる）。"
            "line / arrow の center には線に直角に入る（斜めの線を除く）。"
            "コネクタ同士は避け合わない: 横一列・縦一列の行きと帰り、"
            "1 つの図形から複数へ分かれる線は重なって読みにくくなるので、"
            "source_anchor / target_anchor を明示して分ける"
            "（例: 戻りは top → top、分岐は right → left）。"
            "接続先の箱のすぐ上・下（12px 以内）に置いた背景なしの text（キャプション）は、"
            "その箱から出入りする線がまっすぐ横切る"
            "（背景を付けた text・見出しは避ける）",
            schema._WAYPOINTS_NOTE,
            "戻り値の created には、解いた経路の点列 route が入る",
            "矢じり arrow_start（既定 none）/ arrow_end（既定 triangle）は "
            "none / triangle / open / circle / bar（bar は抑制を表す T 字）",
            "corner_radius は折れ角を丸める半径（既定 0 = 直角。折れ角のある経路、"
            "つまり orthogonal と経由点つきの straight で効く）。"
            "arrow_start / arrow_end / corner_radius は "
            "create_objects の connections でも指定できる",
            "これから作る図形も一緒に結ぶなら create_objects の items（ref 付き）+ "
            "connections のほうが 1 往復で済む",
            'label で線に付いて動くラベルを付ける（例: {"source_id": 3, "target_id": 5, '
            '"label": "yes"}）。空白だけはラベルなし。label_position は 0〜1、label_offset は '
            "[dx, dy](px)・+y が下（線の上側は dy が負）。label_bold / label_italic は bool、"
            "label_background の null は背景なし",
        ),
    ),
    "update_objects": MethodSpec(
        summary="複数オブジェクトのプロパティを 1 undo ステップで変更する。",
        batch=BatchSpec(
            param="items",
            element=_UPDATE_ITEM_FIELDS,
            reserved=_reserved("update_item"),
            note="id/ids 以外のキーはフラットに並べる（{id, set: {...}} 形は廃止）",
        ),
        example={"items": [{"id": 7, "fill": "#ff0000"}]},
        deprecated_aliases={"updates": "items"},
        notes=(
            "位置を変えたいなら move_objects のほうが確実（line/arrow でも正しく動く）",
            "x / y（line は p1 / p2）を書き換えてもコネクタの経由点は運ばない。"
            "取り残されたコネクタは waypoints_left に出る",
        ),
    ),
    "move_objects": MethodSpec(
        summary="オブジェクトを移動する（幾何種別を問わず動く唯一の移動手段）。",
        batch=BatchSpec(
            param="items",
            element=_MOVE_ITEM_FIELDS,
            reserved=_reserved("move_item"),
            note="{id, dx, dy} / {id, to, anchor} / {id, relative} のいずれか 1 つ",
        ),
        example={
            "items": [
                {"id": 7, "relative": {"to": 6, "side": "below", "gap": 40, "align": "center"}}
            ]
        },
        deprecated_aliases={"moves": "items"},
        notes=(
            "relative を使えば bbox を取って自分で座標計算する往復が要らない",
            "要素は配列順に解決するので、同じ呼び出しの中で先に動かした相手も"
            "relative の基準にできる（A の下に B、B の下に C が 1 往復）",
            "基準側は解決済み bbox を見るのでコネクタも基準にできる",
            "connector は固定端点と経由点を動かす（図形につながった端は動かない）。"
            "両端の図形を同じ量だけ動かすと経由点も一緒に動き（carried）、"
            "取り残されたコネクタは waypoints_left に出る",
            "ロック済みオブジェクトは force=true が無ければ拒否される（何も動かさない）",
            "座標と移動量は有限の数（絶対値 1e7 まで）",
            "図形につながっていて経由点があるコネクタは to / relative で動かせない"
            "（dx / dy か update_objects の waypoints を使う）",
        ),
    ),
    "delete_objects": MethodSpec(
        summary="オブジェクトを削除する（接続していたコネクタの端点は自動で固定化される）。",
        notes=("ロック済みも削除する（force は無い）。消す前に locked を確かめる",),
    ),
    "duplicate_objects": MethodSpec(
        summary="オブジェクトを少しずらして複製する。",
    ),
    "arrange_objects": MethodSpec(
        summary="整列（左/右/上/下/水平中央/垂直中央）または等間隔分布。",
        example={"ids": [7], "action": "center_v", "relative_to": 6},
        notes=(
            "relative_to に id を渡すと、その辺・中心を基準に ids を揃える"
            "（基準自身は動かない）。distribute_* との併用はエラー",
            "経由点が取り残されたコネクタは戻り値の waypoints_left に出る",
            "ロック済みは force=true が無ければ除いて続行する（除いた id は返らない）",
        ),
    ),
    "apply_style": MethodSpec(
        summary="見た目キーの束を複数オブジェクトへ 1 undo ステップで配る"
        "（名前を付けて project.json に登録もできる）。",
        example={"ids": [7, 8], "style": {"stroke": "#1a2b3c", "stroke_width": 2.0}},
        notes=(
            "束の指定は 3 形のいずれか 1 つ: "
            'style={...}（その場限り）/ style="登録名" / from_id=7（コピー）',
            'save_as="node" で登録する。ids=[] と併せれば「配らずに定義だけ」もできる',
            "型によって持つキーが違う（text/math は fill/stroke ではなく color）。"
            "持たないキーは skipped として報告して捨てる — "
            "update_objects は同じ状況を key_not_on_type でエラーにするので、"
            "混在した型に同じ見た目を配るならこちらを使う",
            "幾何・内容・識別のキー（x / latex / src 等）は受け付けない"
            "（それらは update_objects の仕事）",
            "v1 ではスタイルの削除は提供しない（charta_exec が逃げ道）",
        ),
    ),
    "layout_objects": MethodSpec(
        summary="行/列/グリッドに**座標を計算して**並べる"
        "（arrange_objects は既にある箱を揃えるだけで座標を作らない）。",
        example={"ids": [3, 4, 5], "mode": "row", "gap": 60, "align": "center"},
        notes=(
            "並ぶ順は ids に渡した順（空間順ではない）",
            "mode='grid' には columns が必須。列幅は各列の最大幅、行高は各行の最大高",
            "origin 省略時は対象全体の現在の外接矩形の左上から並べ直す",
            "位置だけを変える（サイズは変えない）。コネクタとロック済みは対象外",
            "経由点が取り残されたコネクタは戻り値の waypoints_left に出る",
        ),
    ),
    "order_objects": MethodSpec(
        summary="z 順の変更（front/back/forward/backward）とグループ化/解除。",
        notes=(
            "z 順と group は、force=true が無ければロック済みを除いて続行する"
            "（除いた id は返らない）",
            "ungroup はロックを見ずに解除する",
        ),
    ),
    "set_artboard": MethodSpec(
        summary="アートボード（キャンバス）の設定を変える。指定した項目だけ更新される。",
    ),
    "export_file": MethodSpec(
        summary="出版品質で書き出す（png/pdf/svg）。",
        example={"kind": "svg", "path": "figure.svg"},
        notes=(
            "path を相対にすると既定の書き出し先（保存済みなら <project>/exports/、"
            "未保存ならランタイム配下）に置かれる。これが最も確実",
            "絶対パスは許可ルートの配下のみ。現在の値は describe_state の "
            "paths.allowed_roots / paths.default_export_dir で引ける",
            "形式の指定は kind（format / fmt ではない。間違えると renamed_argument が返る）",
        ),
        deprecated_aliases={"format": "kind", "fmt": "kind"},
    ),
    "manage_project": MethodSpec(
        summary="プロジェクト（project.json + assets/ を含む 1 ディレクトリ）の操作。",
        notes=(
            "open / new は現在のドキュメントと undo 履歴を捨てる",
            "save / save_as は画像ファイルが見つからなくても成功する。その場合だけ戻り値に "
            "missing_assets: [{id, src}] が付く",
        ),
    ),
    "mask_image": MethodSpec(
        summary="SAM3 で対象物をセグメンテーションし、対象外を覆う/切り抜く（**非同期**）。",
        notes=("即座に job_id が返る。進捗と結果は get_job で取る",),
    ),
    "get_job": MethodSpec(
        summary="非同期ジョブ（mask_image など）の状態。job_id 省略で全件。",
    ),
    "history": MethodSpec(
        summary="元に戻す/やり直す（MCP ツール名は undo_redo）。",
    ),
    "set_selection": MethodSpec(
        summary=(
            "人間の選択状態を明示的に変更する（生成系は既定でこれを呼ばない）。"
            "ids がグループの一部だけなら、そのグループへ入ってから選択する"
            "（グループ全体へは展開されない）。ロック済み・非表示は選択できず、"
            "skipped（id と reason）で返る。"
        ),
        example={"ids": [3, 4]},
        notes=(
            "戻り値は selection（実際に選択された id。グループ展開で ids に無いメンバーも"
            "入りうる）と skipped（[{id, reason: locked/hidden}]。全件選べたら空配列）。"
            "skipped があっても ok は true",
            "skipped があるときは hint が付く。ロック済みは update_objects で "
            "locked: false（force=true が必要）、非表示は visible: true",
        ),
    ),
    "highlight_objects": MethodSpec(
        summary="一時的なマーカーで対象を指し示す（ドキュメントには何も足さない）。",
    ),
    "charta_exec": MethodSpec(
        summary="charta のプロセス内で Python を直接実行する（込み入った複合操作はこれが最短）。",
        example={
            # 名前空間に無い変数を参照しないこと（そのまま送って NameError になる
            # 実例は、発見性を上げるどころか最初の 1 往復を無駄にする）。
            "source": (
                "ids = [o['id'] for o in api.get_scene()['objects']]\n"
                "for i, oid in enumerate(ids):\n"
                "    api.move_objects([{'id': oid, "
                "'to': [60 + (i % 4) * 440, 60 + (i // 4) * 320]}])"
            ),
            "timeout_s": 10.0,
        },
        notes=_EXEC_NOTES,
        host_only=True,
    ),
}


def deprecated_params(method: str) -> frozenset[str]:
    """`method` の廃止された引数名（`renamed_argument` のトラップとして残っている）。"""
    spec = METHOD_SPECS.get(method)
    return frozenset(spec.deprecated_aliases) if spec else frozenset()


def describe_methods(
    signatures: dict[str, list[dict[str, Any]]], only: str | None = None
) -> dict[str, Any]:
    """`METHOD_SPECS` を機械可読な dict にする。

    `signatures` は `AgentAPI.method_signatures()` の戻り値
    （`host_only` のメソッドにはキーが無い。`AgentAPI` のメソッドではないため）。
    `only` を指定すると 1 件に絞る。存在しない名前は `KeyError` を投げる
    （呼び出し側でエージェント向けのエラー `unknown_method` に変換すること）。
    """
    if only is not None and only not in METHOD_SPECS:
        raise KeyError(only)
    names = [only] if only is not None else sorted(METHOD_SPECS)

    methods: dict[str, Any] = {}
    for name in names:
        spec = METHOD_SPECS[name]
        entry: dict[str, Any] = {
            "summary": spec.summary,
            "host_only": spec.host_only,
            "params": signatures.get(name),
        }
        if spec.batch is not None:
            entry["batch"] = {
                "param": spec.batch.param,
                "element_fields": [
                    {"key": f.key, "kind": f.kind, "required": f.required, "note": f.note}
                    for f in spec.batch.element
                ],
                "reserved_keys": list(spec.batch.reserved),
                "note": spec.batch.note,
            }
        if spec.example:
            entry["example"] = dict(spec.example)
        if spec.deprecated_aliases:
            entry["deprecated_aliases"] = dict(spec.deprecated_aliases)
        if spec.notes:
            entry["notes"] = list(spec.notes)
        methods[name] = entry
    return {"methods": methods}
