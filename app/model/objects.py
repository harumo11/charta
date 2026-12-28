"""charta のオブジェクトデータモデル（Qt 非依存・純 Python）。

`Document` 内のオブジェクトリストを構成する dataclass 群を定義する。
全オブジェクトは `BaseObject` を継承し、種別ごとのフィールドを追加する。
`OBJECT_REGISTRY` により type 文字列から具象クラスへディスパッチする。
"""

from __future__ import annotations

import copy
import math
import numbers
import re
import warnings
from dataclasses import dataclass, field, fields
from typing import Any, ClassVar

# --------------------------------------------------------------------------
# 基底クラス・レジストリ
# --------------------------------------------------------------------------

OBJECT_REGISTRY: dict[str, type[BaseObject]] = {}


def register_object(*type_names: str):
    """具象オブジェクトクラスを `OBJECT_REGISTRY` に登録するデコレータ。

    複数の type 名（例: "line" と "arrow"）を同じクラスに紐付けられる。
    """

    def _decorator(cls: type[BaseObject]) -> type[BaseObject]:
        for name in type_names:
            OBJECT_REGISTRY[name] = cls
        return cls

    return _decorator


@dataclass(kw_only=True)
class BaseObject:
    """全オブジェクトの共通基底フィールド（§7.1）。"""

    id: int
    type: str = ""
    name: str = ""
    x: float = 0.0
    y: float = 0.0
    width: float = 0.0
    height: float = 0.0
    rotation: float = 0.0
    opacity: float = 1.0
    z: int = 0
    locked: bool = False
    visible: bool = True
    group_id: int | None = None

    TYPE: ClassVar[str] = ""
    GEOMETRY: ClassVar[str] = "box"
    #: 接続バインディング（(id_key, anchor_key, point_key) のタプル）。空 = 接続機能を
    #: 持たない型。line/arrow・connector が上書きする（§9.3・項目8）。
    BINDINGS: ClassVar[tuple[tuple[str, str, str], ...]] = ()

    def to_dict(self) -> dict[str, Any]:
        """`_` で始まるフィールドを除外して辞書化する。`type` を必ず含む。"""
        result: dict[str, Any] = {}
        for f in fields(self):
            if f.name.startswith("_"):
                continue
            result[f.name] = copy.deepcopy(getattr(self, f.name))
        result["type"] = self.type
        return result

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> BaseObject:
        """`OBJECT_REGISTRY[d["type"]]` の具象クラスにディスパッチして生成する。"""
        obj_type = d.get("type")
        if obj_type not in OBJECT_REGISTRY:
            raise ValueError(f"unknown object type: {obj_type!r}")
        concrete_cls = OBJECT_REGISTRY[obj_type]
        return concrete_cls._from_dict_own(d)

    @classmethod
    def _from_dict_own(cls, d: dict[str, Any]) -> BaseObject:
        """自分のフィールドのみ受理して生成する（未知キー無視・欠落は既定値）。"""
        valid_keys = {f.name for f in fields(cls)}
        kwargs = {k: v for k, v in d.items() if k in valid_keys}
        # 手編集の project.json の null・文字列・NaN は、描画と SVG が例外になる。
        bad = [
            f
            for f in fields(cls)
            if f.type == "float" and f.name in kwargs and not _is_finite_number(kwargs[f.name])
        ]
        for f in bad:
            kwargs[f.name] = f.default
        if bad:
            keys = ", ".join(f.name for f in bad)
            warnings.warn(
                f"object id={d.get('id')}: 数値でない値を既定値にしました ({keys})",
                stacklevel=2,
            )
        return cls(**kwargs)


# --------------------------------------------------------------------------
# 具象クラス（§7.2）
# --------------------------------------------------------------------------


#: 矩形・楕円の既定の塗り（2026-09-25 ユーザー決定: 既定は「線なし＋薄いグレー塗り」）。
#: 線なし（stroke=None）と塗りなし（fill=None）を両立させると新規図形が完全に
#: 不可視になるため、塗りを既定で持たせる。人間のツールとエージェントの
#: create_objects が同じ既定を使うよう、dataclass 側に置く（§9.3 の routing と
#: 同じ理由で tool_manager だけを変えない）。curve は開いた線として描くことが
#: 多く、線なし＋塗りにすると開曲線が塗りの塊になるため対象外（従来どおり黒線）。
DEFAULT_SHAPE_FILL = "#D9D9D9"


@dataclass(kw_only=True)
class RectObject(BaseObject):
    type: str = "rect"
    fill: str | None = DEFAULT_SHAPE_FILL
    # None = 線なし（fill=None の「塗りなし」と対称。P2 契約 §担当C・項目12）。
    # 既定は線なし（2026-09-25 ユーザー決定）。
    stroke: str | None = None
    stroke_width: float = 2.0
    dash: str = "solid"
    corner_radius: float = 0.0

    TYPE: ClassVar[str] = "rect"


@dataclass(kw_only=True)
class EllipseObject(BaseObject):
    type: str = "ellipse"
    fill: str | None = DEFAULT_SHAPE_FILL
    # None = 線なし（fill=None の「塗りなし」と対称。P2 契約 §担当C・項目12）。
    # 既定は線なし（矩形と同じ。2026-09-25 ユーザー決定）。
    stroke: str | None = None
    stroke_width: float = 2.0
    dash: str = "solid"

    TYPE: ClassVar[str] = "ellipse"


def _is_finite_number(value: Any) -> bool:
    if isinstance(value, bool) or not isinstance(value, numbers.Real):
        return False
    try:
        return math.isfinite(value)
    except OverflowError:  # float に収まらない巨大な int（手編集の JSON）。
        return False


def _normalize_label_fields(d: dict[str, Any]) -> dict[str, Any]:
    """読み込む辞書のラベルの値をそろえた写しを返す（手編集の project.json 対策）。

    `label` が str でなければ `""`、`label_offset` が有限の数 2 個の列でなければ
    `[0.0, 0.0]`。キーが無ければ足さない（dataclass の既定値になる）。
    """
    d = dict(d)
    if "label" in d and not isinstance(d["label"], str):
        d["label"] = ""
    if "label_offset" in d:
        offset = d["label_offset"]
        valid = (
            isinstance(offset, list | tuple)
            and len(offset) == 2
            and all(_is_finite_number(v) for v in offset)
        )
        d["label_offset"] = [float(v) for v in offset] if valid else [0.0, 0.0]
    return d


#: コネクタの経由点の上限。画面とエージェントの検証が使う（読み込みでは切らない）。
MAX_WAYPOINTS = 32


def normalize_waypoints(value: Any) -> list[list[float]]:
    """経由点の値を新しい `[[float, float], ...]` にする。

    list / tuple でなければ `[]`。有限の数 2 個でない点は、その点だけ捨てる。
    """
    if not isinstance(value, list | tuple):
        return []
    return [
        [float(point[0]), float(point[1])]
        for point in value
        if isinstance(point, list | tuple)
        and len(point) == 2
        and all(_is_finite_number(v) for v in point)
    ]


@dataclass(kw_only=True)
class LineObject(BaseObject):
    """直線/矢印。type="line" と "arrow" の両方に使う。

    p1/p2 が幾何の真実源。x/y/width/height/rotation は使わない（0のまま可）。
    """

    type: str = "line"
    p1: list[float] = field(default_factory=lambda: [0.0, 0.0])
    p2: list[float] = field(default_factory=lambda: [0.0, 0.0])
    stroke: str = "#000000"
    stroke_width: float = 2.0
    dash: str = "solid"
    arrow_start: str = "none"
    arrow_end: str = "none"
    arrow_size: float = 12.0
    # --- 接着（項目8）。コネクタの source_id/source_anchor/source_point と同型。
    # `pN_id` が not None の間、`pN` は「最後に画面に出ていた座標」のキャッシュに過ぎず、
    # 実効座標は `routing.line_endpoints_from_model` が毎回解き直す（§9.3 の *_point 規約）。
    p1_id: int | None = None
    p1_anchor: str = "center"
    p2_id: int | None = None
    p2_anchor: str = "center"
    # --- 線に付いて動くラベル（1 本につき 1 個。空白だけの `label` = なし）。
    # キー名の `label_` は、text の font_size/color/background と同名にすると
    # 複数選択の共通行・apply_style・箱の追従・文字の診断に巻き込まれるため。
    label: str = ""
    label_position: float = 0.5  # 経路の全長に対する割合。0 = 始端、1 = 終端
    # 経路上の点からラベル中心までのずれ [dx, dy]（アートボード px。+x 右、+y 下）。
    # 相対ベクトルなので、移動・複製で線と一緒に平行移動してはいけない。
    label_offset: list[float] = field(default_factory=lambda: [0.0, 0.0])
    label_font_family: str = "Noto Sans CJK JP"
    label_font_size: float = 18.0
    label_bold: bool = False
    label_italic: bool = False
    label_color: str = "#000000"
    label_background: str | None = "#FFFFFF"  # None = 背景なし

    TYPE: ClassVar[str] = "line"
    GEOMETRY: ClassVar[str] = "endpoints"
    BINDINGS: ClassVar[tuple[tuple[str, str, str], ...]] = (
        ("p1_id", "p1_anchor", "p1"),
        ("p2_id", "p2_anchor", "p2"),
    )

    @classmethod
    def _from_dict_own(cls, d: dict[str, Any]) -> BaseObject:
        return super()._from_dict_own(_normalize_label_fields(d))


@dataclass(kw_only=True)
class ImageObject(BaseObject):
    type: str = "image"
    src: str = ""
    crop: list[float] | None = None
    brightness: float = 0.0
    contrast: float = 0.0
    has_alpha: bool = False
    # --- SAM3 選択的マスキング（§9.5）。マスクは crop 前の元画像座標・"L" PNG、
    # 255=対象物（見せる）/0=対象外（覆う）。mask_color None = 透明 = 切り取り。 ---
    mask_src: str | None = None
    mask_color: str | None = "#FFFFFF"
    mask_opacity: float = 0.8
    mask_enabled: bool = True
    # 最後に使ったテキストプロンプト（再編集時の初期値）。
    mask_prompt: str = ""

    TYPE: ClassVar[str] = "image"


@dataclass(kw_only=True)
class FreehandObject(BaseObject):
    type: str = "freehand"
    points: list[list[float]] = field(default_factory=list)
    smoothing: float = 0.0
    stroke: str = "#000000"
    stroke_width: float = 2.0

    TYPE: ClassVar[str] = "freehand"


@dataclass(kw_only=True)
class TextObject(BaseObject):
    type: str = "text"
    text: str = ""
    font_family: str = "Noto Sans CJK JP"
    font_size: float = 18.0
    bold: bool = False
    italic: bool = False
    underline: bool = False
    color: str = "#000000"
    # 背景色（None = 背景なし）。箱全体（0,0,width,height）を塗る（2026-09-25 追加）。
    # 名前を `fill` にしないのは、styles.py の「text/math と図形の見た目キーを暗黙に
    # 読み替えない」方針と、複数選択パネルがキー名で共通行を作る（rect の「塗り」と
    # 1 行に統合されてしまう）ため。
    background: str | None = None
    align: str = "left"
    # 既定は "middle"（2026-09-25 ユーザー決定。それまでは "top"）。
    valign: str = "middle"

    TYPE: ClassVar[str] = "text"

    @classmethod
    def _from_dict_own(cls, d: dict[str, Any]) -> BaseObject:
        """`valign` キーを持たない旧ファイル（2026-08-07 の valign 導入前）は "top" で読む。

        既定を "middle" に変えたため、キーが無いファイルを dataclass 既定で埋めると
        保存当時（常に上揃え）と見た目が変わる。`to_dict` は全フィールドを書き出す
        ので、valign 導入後に保存されたファイル・貼り付け・複製には影響しない。
        """
        if "valign" not in d:
            d = {**d, "valign": "top"}
        return super()._from_dict_own(d)


@dataclass(kw_only=True)
class MathObject(BaseObject):
    type: str = "math"
    latex: str = ""
    font_size: float = 18.0
    color: str = "#000000"

    TYPE: ClassVar[str] = "math"


@dataclass(kw_only=True)
class ConnectorObject(BaseObject):
    type: str = "connector"
    source_id: int | None = None
    target_id: int | None = None
    source_anchor: str = "center"
    target_anchor: str = "center"
    source_point: list[float] = field(default_factory=lambda: [0.0, 0.0])
    target_point: list[float] = field(default_factory=lambda: [0.0, 0.0])
    # 既定は "orthogonal"（2026-08-07 にユーザー判断で "straight" から変更）。
    # "straight" は設計上どの図形も避けないので、既定のままだと線が図形を貫通し、
    # しかもコネクタは重なり判定の対象外（bbox が斜めの包絡なので意図的に除外）
    # なので診断も何も言わない。「既定で正しい図になる」を優先した。
    # 既存の project.json は routing を明示的に保存しているので影響を受けない。
    routing: str = "orthogonal"
    stroke: str = "#000000"
    stroke_width: float = 2.0
    dash: str = "solid"
    arrow_end: str = "triangle"
    # 既定値は旧固定値（connector_item._ARROW_SIZE / svg_exporter._CONNECTOR_ARROW_SIZE）
    # と同一。よって arrow_size を持たない既存 project.json は見た目が変わらない。
    arrow_size: float = 12.0
    arrow_start: str = "none"
    # orthogonal の折れ角を丸める半径。経路計算は変えず描画の段階で効く（0 = 直角）。
    corner_radius: float = 0.0
    # --- 線に付いて動くラベル（1 本につき 1 個。空白だけの `label` = なし）。
    # キー名の `label_` は、text の font_size/color/background と同名にすると
    # 複数選択の共通行・apply_style・箱の追従・文字の診断に巻き込まれるため。
    label: str = ""
    label_position: float = 0.5  # 経路の全長に対する割合。0 = 始端、1 = 終端
    # 経路上の点からラベル中心までのずれ [dx, dy]（アートボード px。+x 右、+y 下）。
    # 相対ベクトルなので、移動・複製で線と一緒に平行移動してはいけない。
    label_offset: list[float] = field(default_factory=lambda: [0.0, 0.0])
    label_font_family: str = "Noto Sans CJK JP"
    label_font_size: float = 18.0
    label_bold: bool = False
    label_italic: bool = False
    label_color: str = "#000000"
    label_background: str | None = "#FFFFFF"  # None = 背景なし
    # 経由点（アートボード px の絶対座標、始点側から順）。空 = 自動の経路。
    # 値は常に新しいリストで差し替える（その場で書き換えると undo が壊れる）。
    waypoints: list[list[float]] = field(default_factory=list)

    TYPE: ClassVar[str] = "connector"
    GEOMETRY: ClassVar[str] = "connector"
    BINDINGS: ClassVar[tuple[tuple[str, str, str], ...]] = (
        ("source_id", "source_anchor", "source_point"),
        ("target_id", "target_anchor", "target_point"),
    )

    def to_dict(self) -> dict[str, Any]:
        """経由点が空ならキーを出さない（経由点の無いコネクタの保存形式を変えない）。"""
        result = super().to_dict()
        if not result.get("waypoints"):
            result.pop("waypoints", None)
        return result

    @classmethod
    def _from_dict_own(cls, d: dict[str, Any]) -> BaseObject:
        d = _normalize_label_fields(d)
        if "waypoints" in d:
            d["waypoints"] = normalize_waypoints(d["waypoints"])
        return super()._from_dict_own(d)


@dataclass(kw_only=True)
class CurveObject(BaseObject):
    """通過点を Catmull-Rom で滑らかに結ぶ曲線（塗り可）。

    points は bbox に対する [0,1] 正規化座標（freehand と同一規約）。
    接線ハンドルは持たず、描画時に app.graphics.curves で毎回計算する。
    """

    type: str = "curve"
    points: list[list[float]] = field(default_factory=list)
    closed: bool = False
    tension: float = 0.5
    fill: str | None = None
    # None = 線なし（fill=None の「塗りなし」と対称。P2 契約 §担当C・項目12）。
    stroke: str | None = "#000000"
    stroke_width: float = 2.0
    dash: str = "solid"

    TYPE: ClassVar[str] = "curve"
    # GEOMETRY はオーバーライドしない（既定 "box"）


#: grid のセル数の上限。エージェントの検証だけが見る（読み込みでは切らない）。
MAX_GRID_CELLS = 10_000

#: セルの色。必ず `fullmatch` で使う（`$` は末尾の改行を許す）。
_CELL_COLOR_RE = re.compile(r"#[0-9A-Fa-f]{6}")


def default_grid_cells() -> list[list[str | None]]:
    """grid の既定のセル（3 x 3 の薄いグレー。省略しても不可視にならない）。"""
    return [[DEFAULT_SHAPE_FILL] * 3 for _ in range(3)]


def normalize_grid_cells(value: Any) -> list[list[str | None]]:
    """手で書いた project.json の `cells` を矩形の行列にそろえた新しいリストで返す。

    例外は投げない。行列にならなければ `[[None]]`。色でないセルは None、短い行は
    None で埋める。セル数は切らない。
    """
    if not isinstance(value, list | tuple):
        return [[None]]
    rows = [list(row) if isinstance(row, list | tuple) else [] for row in value]
    width = max((len(row) for row in rows), default=0)
    if width == 0:
        return [[None]]
    return [
        [c if isinstance(c, str) and _CELL_COLOR_RE.fullmatch(c) else None for c in row]
        + [None] * (width - len(row))
        for row in rows
    ]


@dataclass(kw_only=True)
class GridObject(BaseObject):
    """色のついたセルを rows x cols に並べる行列（1 オブジェクト）。

    `cells[row][col]` の形が行数・列数を決める（None は塗りなし）。`cells` は
    破壊的に書き換えず、必ず新しいリストで差し替える（undo が参照を持つ）。
    `cell_*` はセル、`stroke` / `stroke_width` は rect の輪郭と同じ外枠。
    """

    type: str = "grid"
    cells: list[list[str | None]] = field(default_factory=default_grid_cells)
    cell_gap: float = 2.0
    cell_radius: float = 0.0
    cell_stroke: str | None = None
    cell_stroke_width: float = 1.0
    stroke: str | None = None
    stroke_width: float = 2.0

    TYPE: ClassVar[str] = "grid"

    @classmethod
    def _from_dict_own(cls, d: dict[str, Any]) -> BaseObject:
        if "cells" in d:
            d = {**d, "cells": normalize_grid_cells(d["cells"])}
        return super()._from_dict_own(d)


# --------------------------------------------------------------------------
# レジストリ登録
# --------------------------------------------------------------------------

register_object("rect")(RectObject)
register_object("ellipse")(EllipseObject)
register_object("line", "arrow")(LineObject)
register_object("image")(ImageObject)
register_object("freehand")(FreehandObject)
register_object("text")(TextObject)
register_object("math")(MathObject)
register_object("connector")(ConnectorObject)
register_object("curve")(CurveObject)
register_object("grid")(GridObject)


def new_object(type: str, id: int, **kwargs: Any) -> BaseObject:  # noqa: A002
    """レジストリ経由で `type` に対応するオブジェクトを生成する。

    型名 "arrow" から作るときは、`arrow_end` の指定が無ければ "triangle"
    （"line" と同じクラスなので、dataclass の既定 "none" のままだと矢じりが付かない）。
    保存済みの辞書の読み込み（`from_dict`）と複製には効かない。
    """
    if type not in OBJECT_REGISTRY:
        raise ValueError(f"unknown object type: {type!r}")
    concrete_cls = OBJECT_REGISTRY[type]
    if type == "arrow":
        kwargs.setdefault("arrow_end", "triangle")
    return concrete_cls(id=id, type=type, **kwargs)


def geometry_kind(type_name: str) -> str:
    """`type_name` に対応するクラスの `GEOMETRY` を `OBJECT_REGISTRY` 経由で返す。

    未知の型名は `KeyError` を送出する（`OBJECT_REGISTRY[type_name]` の素の挙動に従う）。
    """
    return OBJECT_REGISTRY[type_name].GEOMETRY


def binding_slots(type_name: str) -> tuple[tuple[str, str, str], ...]:
    """`type_name` の接続バインディング（`(id_key, anchor_key, point_key)` のタプル）。

    line/arrow は `p1_id`/`p1_anchor`/`p1` と `p2_id`/`p2_anchor`/`p2`、connector は
    `source_id`/`source_anchor`/`source_point` と `target_id`/`target_anchor`/
    `target_point` を返す。接続機能を持たない型は空タプル。削除時の端点固定化
    （§9.3）を型を問わず同一実装で扱うための索引で、`OBJECT_REGISTRY[type_name].
    BINDINGS` の薄い委譲（未知の型名は `KeyError`、`geometry_kind` と同じ挙動）。
    """
    return OBJECT_REGISTRY[type_name].BINDINGS
