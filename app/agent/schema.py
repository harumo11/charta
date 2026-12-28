"""エージェント向けスキーマの自動生成（Qt 非依存）。

`OBJECT_REGISTRY`（型レジストリ）・`PROPERTIES`（プロパティパネル駆動データ）・
dataclass のフィールド定義という 3 つの既存の情報源から、エージェントが読む
機械可読スキーマを組み立てる。

**拒否リスト方式が要点**: 書込不可キーを列挙し、それ以外はすべて編集可とする。
許可リストにすると新しいオブジェクト型を足すたびにここを直す必要が出るが、
拒否リストなら `.claude/skills/add-object-type` の手順（レジストリへの追記のみ）
だけでエージェントが新型を操作できるようになる。

`PROPERTIES` が意図的に持たないキー（`connector` の `source_id`/`target_id`/
アンカー、`image` の `src`/`crop`）は dataclass 側から補完するので取りこぼさない。
"""

from __future__ import annotations

from dataclasses import MISSING, fields
from typing import Any

from app.model import styles
from app.model.document import Document, px_from_mm
from app.model.objects import (
    MAX_GRID_CELLS,
    MAX_WAYPOINTS,
    OBJECT_REGISTRY,
    BaseObject,
    new_object,
)
from app.model.properties import PROPERTIES, PropSpec

#: このスキーマ自体の版。互換性のない変更を入れたら上げる。
SCHEMA_VERSION = 1

#: 読み取り専用（エージェントが書いてはいけない）キー。
READ_ONLY_KEYS: frozenset[str] = frozenset({"id", "type", "z"})

#: 直接書かずに専用ツールを使うキー -> ツール名。
TOOL_ONLY_KEYS: dict[str, str] = {
    "src": "place_image",
    "mask_src": "mask_image",
    "group_id": "order_objects",
}

#: バッチ要素で「プロパティではなく構造」を表す予約キー。
#:
#: 全バッチメソッドの要素はフラット（`{"id": 5, "fill": "#ff0000"}`）なので、
#: 予約キーを抜いた残りがプロパティになる。この方式が成り立つ前提は
#: 「予約キー ∩ 全型の editable_keys = ∅」で、これは
#: tests/test_agent_schema.py::test_reserved_keys_never_collide_with_editable_properties
#: が恒久的に守る（将来 add-object-type で型を足して衝突したら落ちる）。
#: `id` / `type` は実フィールドだが READ_ONLY_KEYS なので editable には現れない。
RESERVED_KEYS: dict[str, frozenset[str]] = {
    # points_px / at / anchor / center / group はプロパティではなく配置・所属の指定
    # （検証で x/y/width/height/points・group_id に変わる）。
    "create_item": frozenset({"type", "ref", "points_px", "at", "anchor", "center", "group"}),
    "update_item": frozenset({"id", "ids", "points_px", "at", "anchor", "center"}),
    # source_id / target_id は connector の実プロパティなので予約しない
    # （そのまま validate_values に流れるべき）。予約するのは *_ref だけ。
    "connection_item": frozenset({"source_ref", "target_ref", "group"}),
    "move_item": frozenset({"id", "dx", "dy", "to", "anchor", "relative"}),
}

#: 幾何種別 -> 幾何の真実源となるキー。
GEOMETRY_TRUTH_KEYS: dict[str, tuple[str, ...]] = {
    "box": ("x", "y", "width", "height", "rotation"),
    # p1/p2 は「未接続端の固定座標」または「接続端の最後の実効座標キャッシュ」の
    # 二役（項目8。connector の source_id/source_anchor/source_point と同型）。
    "endpoints": ("p1_id", "p1_anchor", "p1", "p2_id", "p2_anchor", "p2"),
    "connector": (
        "source_id",
        "source_anchor",
        "source_point",
        "target_id",
        "target_anchor",
        "target_point",
        "waypoints",
    ),
}

#: 幾何種別 -> `anchors_for` が返すアンカー名（`app/graphics/routing.py` と対応）。
ANCHOR_NAMES: dict[str, tuple[str, ...]] = {
    "box": ("tl", "top", "tr", "left", "center", "right", "bl", "bottom", "br"),
    "endpoints": ("start", "center", "end"),
}
#: 箱のアンカー名 -> 箱に対する割合 (fx, fy)。並びは左上から行ごと。
BOX_ANCHOR_FRACTIONS: dict[str, tuple[float, float]] = {
    name: (i % 3 / 2, i // 3 / 2) for i, name in enumerate(ANCHOR_NAMES["box"])
}
#: 幾何種別を問わず使える特殊アンカー。
SPECIAL_ANCHORS: tuple[str, ...] = ("nearest",)

#: 型注釈文字列 -> kind。`from __future__ import annotations` により
#: `dataclasses.fields()` の `.type` は文字列で来る。
_ANNOTATION_KINDS: dict[str, str] = {
    "int": "int",
    "float": "number",
    "bool": "bool",
    "str": "text",
    "str | None": "text_opt",
    "int | None": "int_opt",
    "list[float]": "point",
    "list[float] | None": "rect4",
    "list[list[float]]": "points",
    "list[list[str | None]]": "cell_grid",
}

#: 別オブジェクトの id を指すキー（kind を object_ref に上書きする）。
_OBJECT_REF_KEYS: frozenset[str] = frozenset(
    {"group_id", "source_id", "target_id", "p1_id", "p2_id"}
)

_ANCHOR_NOTE = (
    "box 型: tl|top|tr|left|center|right|bl|bottom|br /"
    " line・arrow: start|center|end / 共通: nearest"
    "（ほかの名前と、接続先の型に無い名前は invalid_enum）"
)

#: orthogonal の経路とアンカーの関係（コネクタの 3 キーで共有。line / arrow には付けない）。
_ORTHOGONAL_ANCHOR_NOTE = (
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
    "その箱から出入りする線がまっすぐ横切る（背景を付けた text・見出しは避ける）"
)

#: 経由点の説明（methods.py はこれを参照し、tools/charta_mcp.py は同じ文面を持つ）。
_WAYPOINTS_NOTE = (
    "waypoints は線が通る点 [[x, y], ...]（絶対アートボード px、始点側から順、最大 32 点）。"
    "自動の経路が意図と違うとき・線どうしが重なるときに使う。"
    "曲がり角にしたい座標を渡すと確実"
    "（例: 上へ出て y=896 で右へ、x=755 で下へ → [[755, 896]]）。"
    "orthogonal は点と点の間を直角に折れ、straight は直線で結ぶ。"
    "経由点を指定した線は間の図形を避けない（critique も言わない）。"
    "接続先の片方だけを動かしても経由点は動かない"
    "（move_objects などで両端の図形を同じ量だけ動かすと一緒に動く。"
    "ロック済みのコネクタは動かない）。"
    "get_scene などが返す route を書き戻すときは、両端の点を除く。"
    "[] で解除して自動の経路に戻す"
)

#: 絶対座標の頂点・中心指定・作成時のグループの説明（methods.py はこれを参照し、
#: tools/charta_mcp.py は同じ文面を持つ）。
_POINTS_PX_NOTE = (
    "points_px は curve / freehand の頂点 [[x, y], ...]（絶対アートボード px）。"
    "x / y / width / height / points / rotation / at / anchor / center とは一緒に書かない"
    "（位置・大きさ・向きは点から決まる）。"
    "多角形・台形は type=curve に closed=true・tension=0"
    "（角ばった直線。0.5 は滑らかな曲線）で作る。"
    "塗りだけなら角は尖り、線の角は線幅の半分だけ丸い。最初の点を最後に繰り返さなくてよい。"
    "すでに回転している図形に update_objects で書いても、点は指定した位置に描かれる。"
    "描いた形を回すなら、後の要素か次の呼び出しで rotation を書く。"
    "freehand は smoothing=0（既定）のとき点を通り、0 より大きいと途中の点は通らない"
)
_CENTER_NOTE = (
    "center は箱型（rect / ellipse / text / math / curve / freehand / grid。"
    "image は update_objects で）"
    "の中心 [cx, cy]。大きさを省いた text / math も、採寸した後で中心を合わせるので、"
    "作ってから動かす必要がない。x / y とは一緒に書けない。"
    "update_objects では latex や font_size の変更で箱の大きさが変わっても中心がそこに来る。"
    "text は後で伸びたときも中心を保つなら align='center' にする。"
    "中心以外の点で合わせるなら at: [x, y] と anchor"
    "（tl top tr left center right bl bottom br。回転前の箱の点）を書く。"
    "center は anchor='center' の短い形"
)
_GROUP_NOTE = (
    "group は、同じ名前（文字列）を付けた items / connections を 1 つの新しいグループにする"
    "（2 つ以上。戻り値の groups に 名前 -> group_id）。"
    "整数を渡すと既存の group_id に加わる（200 件を超えて呼び出しを分けるとき）。"
    "同じグループの中の重なりと遮蔽は critique が報告しないので、"
    "わざと重ねた要素だけに付ける（パネル全体に付けると本当の重なりも報告されなくなる）。"
    "線のラベルの重なり（part='label'）は同じグループでも報告する。"
    "グループは移動や整列では一緒に動かない（指定しなかったメンバーは置いていかれ、"
    "戻り値の group_members_left に出る）"
)

#: critique の overlap とグループの説明（methods.py はこれを参照し、api.py の docstring と
#: tools/charta_mcp.py は同じ文面を持つ）。
_CRITIQUE_NOTE = (
    "塗りなし（fill=null）の rect / ellipse と、塗ったセルの無い grid は、線だけとして扱う。"
    "強調の枠を他の図形・画像の上に重ねても overlap は出ない。出るのは、線が文字の上を通るとき、"
    "塗りのある図形や画像が手前から線を隠すとき、"
    "太い線（8px 以上で、奥のものの短辺の半分以上。半透明の線は除く）が"
    "奥の塗りの半分以上を覆うとき。"
    "太い線の外側の半分の下にだけ隠れた小さい図形や文字は、overlap に出ないことがある。"
    "枠どうしの衝突も出ないので、塗りなしの箱を並べた図は render_canvas でも確かめる。"
    "curve / freehand（多角形を含む）は、図形どうしの重なりと、中に置いた文字のはみ出しを"
    "調べないので、"
    "これも render_canvas で確かめる。"
    "意図して重ねたものは order_objects(action='group') で 1 つのグループにすると "
    "overlap も occluded も出ない（線のラベルの重なり part='label' は同じグループでも報告する）。"
    "グループの外との重なりと、はみ出し（clipped / offscreen）では、"
    "グループの一員だけの位置を変える案は出さない。案があれば、グループの全員を"
    "同じ量だけ動かす move_objects で、1 回の critique で"
    "同じグループには 1 件だけ付く"
    "（ロック済みを含むグループには案を付けない）。"
    "同じグループの 2 件目以降と、全員を安全に動かせない所見は、"
    "corrected_call が無く hint が付く。"
    "ラベル以外の overlap の移動案は、相手の下・上・右・左の順に、紙に収まり、"
    "塗りのあるものに新しく掛からず、枠線が入らない側を選ぶ"
    "（note に側を書く。グループは下だけ）。"
    "そういう側が無く下が枠線に掛かるときは corrected_call を付けない。"
    "送ったらもう一度 critique を呼ぶ。図形どうしの overlap の hint には、"
    "意図した重なりをグループにする order_objects の呼び出しが入る"
    "（別々の 2 グループの間、ロック済みを含むとき、グループ内の文字が相手に重なるときは"
    "入らない）。"
    "checks=['overlap'] だけで呼ぶと、完全に覆われた text / math も overlap として出る"
    "（全件の検査では occluded）"
)

#: grid のセルの説明（methods.py はこれを参照し、tools/charta_mcp.py は同じ文面を持つ）。
_GRID_NOTE = (
    "cells は [[行], ...]（行 → 列の順。各要素は '#rrggbb' か null = 塗りなし。"
    "全行同じ長さ、合計 10000 セルまで）。"
    "行列・ヒートマップ・表の下地は rect を並べず grid 1 個で作る。"
    "cell_stroke は全セルの線、stroke は外枠。数値は grid より手前に text を重ねる。"
    "行 r・列 c（0 始まり）のセルの箱は、px = (width + cell_gap) / cols、"
    "py = (height + cell_gap) / rows として "
    "[x + c*px, y + r*py, px - cell_gap, py - cell_gap]"
    "（rotation 0。cell_gap がセルに対して極端に大きいときだけ縮む）。"
    "text をこの箱に置き align='center', valign='middle' にする"
)

#: 個別に補うキー注記（エージェントが最も間違えやすい箇所）。
_KEY_NOTES: dict[str, str] = {
    "fill": "null = 塗りなし",
    "stroke": "null = 線なし（rect/ellipse/curve/grid のみ）。grid では外枠",
    "group_id": "作成時は create_objects の group（文字列の名前か既存の group_id）で指定",
    "cells": _GRID_NOTE,
    "cell_gap": "セルの間のすき間(px)。大きさを変えても伸縮しない",
    "cell_radius": "セルの角丸(px)。セルの半分で頭打ち",
    "cell_stroke": "セルの線の色。null = なし。null のセルにも線を引く",
    "stroke_width": "0 = 線なし（画面・SVG ともに描かない）",
    "mask_color": "null = 透明 = 対象外領域を切り抜く",
    "crop": "[x, y, w, h]（元画像座標）または null",
    "points": "[[x, y], ...] 箱（x / y / width / height）に対する 0〜1 の正規化座標"
    "（[0, 0] = 左上、[1, 1] = 右下）。アートボード px ではない。"
    "アートボード px で書くなら points_px",
    "waypoints": _WAYPOINTS_NOTE,
    "z": "配列順から導出される派生キャッシュ。書いてはいけない（order_objects を使う）",
    "source_anchor": f"{_ANCHOR_NOTE}。orthogonal の経路との関係は routing の note",
    "target_anchor": f"{_ANCHOR_NOTE}。orthogonal の経路との関係は routing の note",
    "p1_anchor": _ANCHOR_NOTE,
    "p2_anchor": _ANCHOR_NOTE,
    # pN_id/source_id・target_id が非 None の間、pN/source_point・target_point は
    # 「最後に画面に出ていた座標」の陳腐化しうるキャッシュ（レビュー minor所見）。
    # get_scene の既定 detail="summary"（および detail="full" もこの反映対象）が
    # 実効座標（アンカー解決後）を返す。
    "p1": "p1_id が非 None の間はキャッシュ。実効座標は get_scene が返す",
    "p2": "p2_id が非 None の間はキャッシュ。実効座標は get_scene が返す",
    "source_point": "source_id が非 None の間はキャッシュ。実効座標は get_scene が返す",
    "target_point": "target_id が非 None の間はキャッシュ。実効座標は get_scene が返す",
    "label": "線に付いて動くラベル（空や空白だけ = なし・\\n で改行）。"
    "別の text を重ねる代わりに使う",
    "label_position": "経路の全長に対する割合（0 = 始端、1 = 終端）",
    "label_offset": "経路上の点からラベル中心までのずれ [dx, dy](px)。+x 右・+y 下"
    "（線の上側に離すなら dy を負に）。[0, 0] = 線の上",
    "label_background": "null = 背景なし（線が文字の下を通る）",
    "font_size": "text ではポイント（96dpi）。アートボード px ではない。"
    "文字は font_size × 4/3 を整数に丸めた px で描かれる（18 → 24px、20 → 27px）ので、"
    "px で決めた大きさは 0.75 倍して書く。"
    "math では font_size がほぼそのまま px（箱に合わせて拡縮する）なので、"
    "text と大きさをそろえるなら 4/3 倍にする",
    "label_font_size": "ポイント（96dpi）。アートボード px ではない。"
    "文字は label_font_size × 4/3 を整数に丸めた px で描かれる（18 → 24px、20 → 27px）ので、"
    "px で決めた大きさは 0.75 倍して書く",
    "latex": "matplotlib mathtext（LaTeX のサブセット）。\\usepackage 不可・日本語不可。"
    "不正な式は適用前に弾かれ、matplotlib のエラーメッセージがそのまま返る",
    "routing": "straight = 直線（何も避けない）/ orthogonal = 直角折れ線で"
    "間にある図形を避ける（近似。避けきれない配置では交差の少ない経路になる）。"
    + _ORTHOGONAL_ANCHOR_NOTE,
}

#: 幾何が endpoints/connector の型で、box 系キーを書こうとしたときの誘導先。
_UNUSED_GEOMETRY_NOTE = {
    "endpoints": "この型では未使用。幾何の真実源は p1/p2（move_objects を使う）",
    "connector": "この型では未使用。幾何は source_id/target_id + アンカーから導出される。"
    "通る点は waypoints",
}

#: 各型で「作成ツールが別にある」もの。
_CREATE_TOOLS: dict[str, str] = {
    "image": "place_image",
    "connector": "connect_objects",
}


def _default_of(f: Any) -> Any:
    """dataclass フィールドの既定値（`default_factory` も解決する）。"""
    if f.default is not MISSING:
        return f.default
    if f.default_factory is not MISSING:  # type: ignore[misc]
        return f.default_factory()  # type: ignore[misc]
    return None


def _kind_for(key: str, annotation: str) -> str:
    if key in _OBJECT_REF_KEYS:
        return "object_ref"
    return _ANNOTATION_KINDS.get(annotation.strip(), "unknown")


def _access_for(key: str) -> tuple[str, str | None]:
    """(access, 責任を持つツール名) を返す。"""
    if key in READ_ONLY_KEYS:
        return ("read_only", None)
    tool = TOOL_ONLY_KEYS.get(key)
    if tool is not None:
        return ("tool_only", tool)
    return ("edit", None)


def _spec_to_property(spec: PropSpec, default: Any, geometry: str) -> dict[str, Any]:
    """`PropSpec`（パネル由来のリッチ情報）を 1 プロパティ記述に変換する。"""
    access, tool = _access_for(spec.key)
    prop: dict[str, Any] = {
        "key": spec.key,
        "kind": spec.kind,
        "label": spec.label,
        "default": default,
        "access": access,
        "source": "panel",
    }
    if tool is not None:
        prop["tool"] = tool
    if spec.minimum is not None:
        prop["minimum"] = spec.minimum
    if spec.maximum is not None:
        prop["maximum"] = spec.maximum
    if spec.step is not None:
        prop["step"] = spec.step
    if spec.options:
        prop["options"] = list(spec.options)
    if spec.requires is not None:
        prop["requires"] = spec.requires
    if spec.kind.endswith("_opt"):
        prop["nullable"] = True
    note = _note_for(spec.key, geometry)
    if note:
        prop["note"] = note
    return prop


def _field_to_property(key: str, annotation: str, default: Any, geometry: str) -> dict[str, Any]:
    """dataclass フィールド（パネルに出ないキー）を 1 プロパティ記述に変換する。"""
    access, tool = _access_for(key)
    kind = _kind_for(key, annotation)
    prop: dict[str, Any] = {
        "key": key,
        "kind": kind,
        "default": default,
        "access": access,
        "source": "derived",
    }
    if tool is not None:
        prop["tool"] = tool
    if kind.endswith("_opt") or kind in ("object_ref", "rect4"):
        prop["nullable"] = True
    if key == "waypoints":
        prop["max_items"] = MAX_WAYPOINTS
    elif key == "cells":
        prop["max_items"] = MAX_GRID_CELLS
    note = _note_for(key, geometry)
    if note:
        prop["note"] = note
    return prop


def _note_for(key: str, geometry: str) -> str | None:
    if geometry != "box" and key in GEOMETRY_TRUTH_KEYS["box"]:
        return _UNUSED_GEOMETRY_NOTE[geometry]
    return _KEY_NOTES.get(key)


def properties_for(type_name: str) -> list[dict[str, Any]]:
    """`type_name` の全プロパティ記述を返す（パネル由来 → dataclass 由来の順）。"""
    cls = OBJECT_REGISTRY[type_name]
    geometry = cls.GEOMETRY
    field_map = {f.name: f for f in fields(cls) if not f.name.startswith("_")}
    # 型名から作るときの既定は dataclass の既定と違うことがある（同じクラスを使う
    # "arrow" の arrow_end）。実際に作って読む。
    try:
        created = new_object(type_name, 0)
    except TypeError:  # 既定の無いフィールドを持つ型
        created = None

    def default_of(f: Any) -> Any:
        if created is None or f.name == "id":
            return _default_of(f)
        return getattr(created, f.name)

    props: list[dict[str, Any]] = []
    covered: set[str] = set()
    for spec in PROPERTIES.get(type_name, []):
        f = field_map.get(spec.key)
        if f is None:
            # PROPERTIES にあるが dataclass に無いキー（型追加時の記述ミス）。無視せず出す。
            props.append(_spec_to_property(spec, None, geometry))
            covered.add(spec.key)
            continue
        props.append(_spec_to_property(spec, default_of(f), geometry))
        covered.add(spec.key)

    for name, f in field_map.items():
        if name in covered:
            continue
        props.append(_field_to_property(name, str(f.type), default_of(f), geometry))
    return props


def editable_keys(type_name: str) -> dict[str, dict[str, Any]]:
    """`type_name` の「書き込み可能なキー -> プロパティ記述」の索引。検証が使う。"""
    return {p["key"]: p for p in properties_for(type_name) if p["access"] == "edit"}


def all_keys(type_name: str) -> dict[str, dict[str, Any]]:
    """`type_name` の全キー -> プロパティ記述（access を問わない）。"""
    return {p["key"]: p for p in properties_for(type_name)}


def types_with_key(key: str) -> list[str]:
    """`key` を編集可能プロパティとして持つ型名（無ければ空）。

    「この型には無いが別の型にはある」キー（例: connector に arrow_size）を
    検出するために使う。difflib の曖昧候補を出す代わりに、実在する型名という
    確実な情報を返すのが目的。
    """
    return sorted(name for name in OBJECT_REGISTRY if key in editable_keys(name))


def placement_keys(type_name: str) -> dict[str, str]:
    """その型を `create_objects` で作るときに使える配置指定キー -> 説明。

    image は作成が `place_image`（x / y が中心）なので、`update_objects` でだけ使える
    `center` / `at` として載せる。
    """
    keys: dict[str, str] = {}
    # 型ごとに繰り返すので 1 行にする（全文はメソッドの notes にある）。
    if type_name in types_with_key("points"):
        keys["points_px"] = (
            "頂点 [[x, y], ...]（絶対アートボード px）。位置・大きさ・向きは点から決まる"
        )
    if OBJECT_REGISTRY[type_name].GEOMETRY == "box":
        only = "（update_objects でだけ）" if type_name in _CREATE_TOOLS else ""
        keys["center"] = f"箱の中心 [cx, cy]（x / y の代わり。採寸の後で合わせる）{only}"
        keys["at"] = (
            "anchor で選ぶ箱の点を置く [x, y]（anchor が必須: "
            f"{' '.join(BOX_ANCHOR_FRACTIONS)}）{only}"
        )
    return keys


def _coverage() -> dict[str, dict[str, list[str]]]:
    """`PROPERTIES` が覆っていないキーの一覧（型追加時の記述漏れを可視化する診断）。"""
    result: dict[str, dict[str, list[str]]] = {}
    for type_name in OBJECT_REGISTRY:
        derived_only = [
            p["key"]
            for p in properties_for(type_name)
            if p["source"] == "derived" and p["access"] == "edit"
        ]
        if derived_only:
            result[type_name] = {"derived_only": sorted(derived_only)}
    return result


def artboard_info(document: Document) -> dict[str, Any]:
    """アートボードの寸法情報（px / mm / 書き出し px）。"""
    artboard = document.artboard
    physical = artboard.physical
    export_w = px_from_mm(physical.width_mm, physical.target_dpi)
    export_h = round(export_w * artboard.height_px / artboard.width_px)
    return {
        "width_px": artboard.width_px,
        "height_px": artboard.height_px,
        "physical": {"width_mm": physical.width_mm, "target_dpi": physical.target_dpi},
        "px_per_mm": artboard.width_px / physical.width_mm if physical.width_mm else 0.0,
        "export_px": [export_w, export_h],
        "background": artboard.background,
    }


TRAPS: list[str] = [
    "line / arrow の幾何は p1 / p2。x / y / width / height は存在しない（move_objects を使う）",
    "connector の端は座標ではなく source_id / target_id + アンカーで決まる"
    "（connect_objects で作る）。途中で通る点だけは waypoints（絶対座標）で指定できる",
    "z 順は get_scene の配列順。z フィールドは派生キャッシュで書いてはいけない",
    "多角形・台形という型は無い。curve に points_px（絶対座標の頂点）・closed=true・"
    "tension=0 を指定して作る",
    "箱型を中心で置くなら x / y の代わりに center=[cx, cy]（大きさを省いた text / math も"
    "採寸後に中心が合う）。中心以外の点は at=[x, y] と anchor（left / right など）",
    "色は厳密に '#rrggbb'（7文字）。rect/ellipse/curve の fill・stroke、grid の stroke・"
    "cell_stroke と cells の各要素、text の "
    "background、image の mask_color は null 可（null の mask_color は対象外を切り抜く。"
    "fill/stroke の null は塗り/線なし、background の null は背景なし）。"
    "line/arrow/freehand/connector の stroke は null 不可（消すには stroke_width を 0 にする）",
    "opacity は 0.0-1.0（パーセントではない）",
    "math は matplotlib mathtext（LaTeX のサブセット）。\\usepackage 不可・日本語不可",
    "text は width / height を省略するとサーバが内容に合わせて採寸する。grid は省くと"
    "セルが 24px 角（片方だけ省くと正方形のセルになるように決める）",
    "行列・ヒートマップ・表の下地は rect を並べず grid 1 個で作る"
    "（cells = 行の配列、色か null）。数値は text を重ねる",
    "rect / ellipse の既定は塗りあり（薄いグレー）・線なし。fill を明示的に null にし、"
    "かつ線も無い（stroke が null または stroke_width<=0）状態にすると完全に不可視になる"
    "（エラーにはならないが critique の invisible が検出する）。"
    "width > 0 かつ height > 0 でないと不可視になるのも同様（エラーにはならない）。"
    "画像や図形の上に枠だけを重ねるときは fill を null、stroke を色にする"
    "（線が文字の上を通らず、太い線でもなければ critique の overlap は出ない）",
    "locked=true は人間がロックしたもの。force=true が無いときの扱いはメソッドで違う: "
    "update_objects・move_objects・api.apply_style は拒否して何も適用しない。"
    "order_objects（z 順と group）・api.arrange_objects・api.layout_objects はロック済みを除いて"
    "続行する（ok が返る。グループに属さないロック済みの id は返らない。"
    "api.arrange_objects / api.layout_objects で動かしたものと同じグループのロック済みは "
    "group_members_left に出る）。delete_objects と order_objects の "
    "ungroup はロックを見ずに実行する（delete_objects に force は無い）",
    "キーは型ごとに違う。例えば arrow_size は line / arrow / connector にあるが "
    "rect には無い。この型に無いキーを送ると key_not_on_type で「持っている型」が返る",
    "矩形の中にラベルを置くときは、text を矩形と同じ box（x/y/width/height）に置いて "
    "align='center' + valign='middle' にする（楕円でも同じ）。y を手計算する必要はない",
    "既存オブジェクトを別のオブジェクトの中央に置くなら move_objects の "
    "relative={'to': <基準id>, 'side': 'inside', 'align': 'center'}（縦横とも中央）。"
    "片方の軸だけそろえるなら get_scene の bbox から差を計算して move_objects の dx / dy"
    "（charta_exec が使えるなら api.arrange_objects([...], 'center_v', relative_to=<基準id>)。"
    "基準は動かない）",
    "全バッチメソッドの配列引数は items で、要素はフラット。引数形を忘れたら "
    "describe_schema(method='create_objects') で引ける",
    "「作る → つなぐ」は create_objects の items に ref を付け、"
    "同じ呼び出しの connections から source_ref / target_ref で参照すると 1 往復で済む",
    "export_file の path は**相対にする**のが確実（既定の書き出し先に置かれる）。"
    "絶対パスは許可ルートの配下のみで、現在の値は describe_state の paths で引ける",
]

UNITS: dict[str, str] = {
    "space": "artboard_px",
    "origin": "top-left",
    "x": "right",
    "y": "down",
    "rotation": "度・時計回り・box の bbox 中心まわり",
    "color": "#rrggbb（7文字・厳密）",
    "opacity": "0.0-1.0",
    "font_size": "text と線のラベルはポイント（96dpi。描かれる px = font_size × 4/3）、math は px",
}


def describe_schema(document: Document, type_name: str | None = None) -> dict[str, Any]:
    """エージェントに返す完全なスキーマ。

    `type_name` を指定すると当該型だけに絞る（未知の型名は `KeyError`）。
    """
    type_names = [type_name] if type_name is not None else sorted(OBJECT_REGISTRY)
    if type_name is not None and type_name not in OBJECT_REGISTRY:
        raise KeyError(type_name)

    object_types: dict[str, Any] = {}
    for name in type_names:
        cls: type[BaseObject] = OBJECT_REGISTRY[name]
        geometry = cls.GEOMETRY
        entry: dict[str, Any] = {
            "geometry": geometry,
            "geometry_keys": list(GEOMETRY_TRUTH_KEYS.get(geometry, ())),
            "creatable": name not in _CREATE_TOOLS,
            # `apply_style` で配れるキー。型ごとに違う（text/math は color、
            # rect/ellipse は fill/stroke）ので、混在配布の前にここを見ると
            # skipped になるキーが事前に判る。
            "style_keys": list(styles.style_keys_for(name)),
            "placement_keys": placement_keys(name),
            "properties": properties_for(name),
        }
        if name in _CREATE_TOOLS:
            entry["create_tool"] = _CREATE_TOOLS[name]
        object_types[name] = entry

    return {
        "charta_schema_version": SCHEMA_VERSION,
        "doc_uid": document.uid,
        "revision": document.revision,
        "styles": {name: dict(values) for name, values in document.styles.items()},
        "units": UNITS,
        "artboard": artboard_info(document),
        "geometry_kinds": {
            kind: {"truth_keys": list(keys)} for kind, keys in GEOMETRY_TRUTH_KEYS.items()
        },
        "anchors": {
            **{kind: list(names) for kind, names in ANCHOR_NAMES.items()},
            "special": list(SPECIAL_ANCHORS),
        },
        "object_types": object_types,
        "coverage": _coverage(),
        "traps": TRAPS,
    }
