"""エージェントからの入力検証とエラー整形（Qt 非依存）。

設計方針:

* **サイレント no-op を作らない。** `Document.set_values` は生の `setattr` なので、
  `dash="dotted"` のような値も通ってしまい、エージェントは「成功した」と誤認する。
  書き込み前にここで弾く。
* **エラーは自己修正可能な形で返す。** どのキーが、なぜ駄目で、代わりに何を
  すればよいか（`allowed` / `suggestion` / `corrected_call`）まで含める。
* **検証は純粋関数。** だから「全件パスするまで 1 つも適用しない」（abort 既定）が
  ノーコストで成立し、リトライが冪等になる。
"""

from __future__ import annotations

import difflib
import math
import numbers
import re
from dataclasses import dataclass, field
from typing import Any, NamedTuple

from app.agent import schema
from app.graphics import curves
from app.model.objects import MAX_WAYPOINTS, OBJECT_REGISTRY, BaseObject

_HEX_COLOR_RE = re.compile(r"^#[0-9A-Fa-f]{6}$")

#: 座標・移動量の絶対値の上限(px)。これを超える値は経路の計算や保存を壊すだけ。
COORDINATE_LIMIT = 1e7
#: 数値プロパティのうち座標・寸法のキー（上限を掛ける）。
_COORDINATE_KEYS = frozenset({"x", "y", "width", "height"})

#: `app/graphics/image_pipeline.parse_hex_color` は 7 文字以外で例外を投げる。
#: ここを緩めるとレンダリング経路が落ちるので、厳密判定を崩さないこと。
COLOR_FORMAT_HINT = "色は '#rrggbb' の 7 文字（例 '#1a2b3c'）"


class AgentError(Exception):
    """エージェントに返す構造化エラー。

    `to_dict()` がそのまま JSON-RPC の `error.data` になる。
    """

    def __init__(self, code: str, message: str, **extra: Any) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.extra = extra

    def to_dict(self) -> dict[str, Any]:
        return {"ok": False, "code": self.code, "message": self.message, **self.extra}


@dataclass
class FieldError:
    """1 件の検証エラー。バッチ内の位置情報を持てる。"""

    code: str
    message: str
    key: str | None = None
    index: int | None = None
    id: int | None = None
    extra: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {"code": self.code, "message": self.message}
        if self.index is not None:
            d["index"] = self.index
        if self.id is not None:
            d["id"] = self.id
        if self.key is not None:
            d["key"] = self.key
        d.update(self.extra)
        return d


def batch_error(errors: list[FieldError], applied: int = 0) -> AgentError:
    """複数の `FieldError` を 1 つの `AgentError` にまとめる。"""
    return AgentError(
        "validation_failed",
        f"{len(errors)} 件の入力が不正です。何も適用していません。",
        errors=[e.to_dict() for e in errors],
        applied=applied,
        hint="errors の指摘を直して、バッチ全体を送り直してください。",
    )


def renamed_argument(
    method: str, old: str, new: str, note: str = "", hint: str | None = None
) -> AgentError:
    """廃止された引数名で呼ばれたときのエラー（正しい呼び方を添える）。

    `hint` を省略すると既定文はバッチメソッド（配列引数 = items）向けの文言になる。
    バッチ以外のメソッド（例: `export_file` の format→kind）は自分の文脈に合う
    hint を渡すこと。
    """
    return AgentError(
        "renamed_argument",
        f"{method} の引数 {old!r} は {new!r} に改名されました",
        corrected_call={
            "tool": method,
            "arguments": {new: f"<旧 {old} の中身をそのまま>"},
            "note": note or f"{old} に渡していた配列をそのまま {new} に渡してください",
        },
        hint=hint
        or (
            "全バッチメソッドの配列引数は 'items' に統一されています。"
            "要素の形は describe_schema(method=...) で確認できます。"
        ),
    )


def _suggest(value: str, candidates: list[str]) -> str | None:
    matches = difflib.get_close_matches(value, candidates, n=1, cutoff=0.5)
    return matches[0] if matches else None


def plain(value: Any) -> Any:
    """タプルと NumPy の配列・スカラーを素の list / int / float にする。

    NumPy は import しない。
    """
    if hasattr(value, "tolist"):
        value = value.tolist()
    if isinstance(value, dict):
        return {k: plain(v) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [plain(v) for v in value]
    return value


def _is_number(value: Any) -> bool:
    """実数か（NumPy の整数・浮動小数も含む）。通した値は呼び出し側が float() にして使う。"""
    return isinstance(value, numbers.Real) and not isinstance(value, bool)


def _finite(value: float) -> bool:
    try:
        return math.isfinite(value)
    except OverflowError:  # float に収まらない巨大な int
        return False


# --------------------------------------------------------------------------
# 単一値の検証（kind ごと）
# --------------------------------------------------------------------------


def _err(code: str, key: str, message: str, **extra: Any) -> FieldError:
    return FieldError(code=code, message=message, key=key, extra=extra)


def _check_range(key: str, value: float, prop: dict[str, Any]) -> FieldError | None:
    minimum = prop.get("minimum")
    maximum = prop.get("maximum")
    if minimum is not None and value < minimum:
        return _err(
            "out_of_range",
            key,
            f"{key} は {minimum} 以上である必要があります（{value} が指定されました）",
            minimum=minimum,
            maximum=maximum,
            suggestion=minimum,
        )
    if maximum is not None and value > maximum:
        extra_hint = ""
        if key == "opacity" and value > 1.0:
            extra_hint = "。opacity は 0.0-1.0 の割合であってパーセントではありません"
        return _err(
            "out_of_range",
            key,
            f"{key} は {maximum} 以下である必要があります（{value} が指定されました）{extra_hint}",
            minimum=minimum,
            maximum=maximum,
            suggestion=maximum,
        )
    return None


#: 接続先のアンカー名を書くキーと、書ける名前の全部（接続先の種類との対応は api が見る）。
ANCHOR_KEYS = frozenset({"source_anchor", "target_anchor", "p1_anchor", "p2_anchor"})
ANCHOR_VALUES = (*schema.ANCHOR_NAMES["box"], "start", "end", *schema.SPECIAL_ANCHORS)

#: 箱のアンカー名として書かれがちな名前 -> 正しい名前。
_ANCHOR_ALIASES = {
    alias: name
    for name, aliases in {
        "tl": "top_left left_top upper_left nw north_west northwest",
        "tr": "top_right right_top upper_right ne north_east northeast",
        "bl": "bottom_left left_bottom lower_left sw south_west southwest",
        "br": "bottom_right right_bottom lower_right se south_east southeast",
        "top": "top_center center_top top_middle middle_top upper_center upper n north",
        "bottom": "bottom_center center_bottom bottom_middle middle_bottom lower_center"
        " lower s south",
        "left": "center_left left_center middle_left left_middle w west",
        "right": "center_right right_center middle_right right_middle e east",
        "center": "middle centre center_center middle_middle middle_center center_middle",
    }.items()
    for alias in aliases.split()
}


def anchor_alias(value: Any) -> str | None:
    """書き間違いのアンカー名を箱のアンカー名にする。分からなければ None（曖昧一致はしない）。"""
    if not isinstance(value, str):
        return None
    name = value.strip().lower().replace("-", "_").replace(" ", "_")
    return name if name in schema.BOX_ANCHOR_FRACTIONS else _ANCHOR_ALIASES.get(name)


def check_coordinate(key: str, value: Any) -> FieldError | None:
    """座標・移動量 1 個が有限の数で、絶対値が `COORDINATE_LIMIT` 以内かを確かめる。"""
    limits = {"minimum": -COORDINATE_LIMIT, "maximum": COORDINATE_LIMIT}
    span = f"{-COORDINATE_LIMIT:g}〜{COORDINATE_LIMIT:g}"
    if not _is_number(value) or not _finite(value):
        return _err("type_mismatch", key, f"{key} は有限の数値（{span}）です", **limits)
    if abs(value) > COORDINATE_LIMIT:
        return _err("out_of_range", key, f"{key} は {span} の範囲で指定してください", **limits)
    return None


def check_number(
    key: str,
    value: Any,
    minimum: float | None = None,
    maximum: float | None = None,
    *,
    exclusive_minimum: bool = False,
) -> FieldError | None:
    """引数 1 個が有限の数で、指定があれば `minimum`〜`maximum` の範囲内かを確かめる。"""
    if not _is_number(value) or not _finite(value):
        return _err("type_mismatch", key, f"{key} は有限の数値である必要があります")
    below = minimum is not None and (value < minimum or (exclusive_minimum and value == minimum))
    if below or (maximum is not None and value > maximum):
        limits = []
        if minimum is not None:
            limits.append(f"{minimum:g} {'より大きく' if exclusive_minimum else '以上'}")
        if maximum is not None:
            limits.append(f"{maximum:g} 以下")
        return _err(
            "out_of_range",
            key,
            f"{key} は {' '.join(limits)}で指定してください（{value} が指定されました）",
            minimum=minimum,
            maximum=maximum,
        )
    return None


def _coerce_point(key: str, value: Any) -> tuple[Any, FieldError | None]:
    if not isinstance(value, list | tuple) or len(value) != 2:
        return None, _err(
            "type_mismatch", key, f"{key} は [x, y] の 2 要素配列である必要があります"
        )
    out: list[float] = []
    for component in value:
        error = check_coordinate(key, component)
        if error is not None:
            return None, error
        out.append(float(component))
    return out, None


def _coerce_cells(key: str, value: Any, prop: dict[str, Any]) -> tuple[Any, FieldError | None]:
    """grid の `cells`（行の配列。要素は色か null）を検証して新しいリストで返す。"""
    if not isinstance(value, list | tuple) or not all(isinstance(r, list | tuple) for r in value):
        flat = isinstance(value, list | tuple) and all(
            v is None or isinstance(v, str) for v in value
        )
        hint = "。1 行だけでも [[...]] と書きます" if flat else ""
        return None, _err("type_mismatch", key, f"{key} は [[色か null, ...], ...] です{hint}")
    if not value or not any(len(row) for row in value):
        return None, _err("out_of_range", key, f"{key} には 1 行 1 列以上が要ります")
    total = sum(len(row) for row in value)
    limit = prop.get("max_items")
    if limit is not None and total > limit:
        return None, _err(
            "too_many_items",
            key,
            f"{key} は {limit} セルまでです（{total} セル）",
            maximum=limit,
        )
    cols = len(value[0])
    for r, row in enumerate(value):
        if len(row) != cols:
            return None, _err(
                "type_mismatch",
                key,
                f"{key} の行の長さは全て同じにします（行 {r} は {len(row)}、行 0 は {cols}）",
                row=r,
                expected=cols,
                actual=len(row),
            )
    seen: set[str] = set()
    for r, row in enumerate(value):
        for c, cell in enumerate(row):
            if cell is None or (isinstance(cell, str) and cell in seen):
                continue
            # `$` 付きの match は末尾の改行を許すので fullmatch。
            if not isinstance(cell, str) or not _HEX_COLOR_RE.fullmatch(cell):
                return None, _err(
                    "invalid_color",
                    key,
                    f"{key}[{r}][{c}] が不正です（{cell!r}）。{COLOR_FORMAT_HINT}"
                    "。null（塗りなし）も指定できます",
                    row=r,
                    col=c,
                    format="#rrggbb",
                )
            seen.add(cell)
    return [list(row) for row in value], None


def coerce(key: str, value: Any, prop: dict[str, Any]) -> tuple[Any, FieldError | None]:
    """1 プロパティの値を検証し、モデルに書ける形へ正規化する。"""
    kind = prop.get("kind", "unknown")
    nullable = bool(prop.get("nullable"))

    if value is None:
        if nullable:
            return None, None
        return None, _err("type_mismatch", key, f"{key} に null は指定できません")

    if key in ANCHOR_KEYS and isinstance(value, str) and value not in ANCHOR_VALUES:
        return None, _err(
            "invalid_enum",
            key,
            f"{key} は {list(ANCHOR_VALUES)} のいずれかです（{value!r} が指定されました）",
            allowed=list(ANCHOR_VALUES),
            suggestion=anchor_alias(value),
        )

    if kind in ("number",):
        if key in _COORDINATE_KEYS:
            error = check_coordinate(key, value)
            if error is not None:
                return None, error
        if not _is_number(value):
            return None, _err("type_mismatch", key, f"{key} は数値である必要があります")
        if not _finite(value):
            return None, _err("type_mismatch", key, f"{key} は有限の数値である必要があります")
        num = float(value)
        range_error = _check_range(key, num, prop)
        return (None, range_error) if range_error else (num, None)

    if kind in ("int", "int_opt", "object_ref"):
        if isinstance(value, bool) or not isinstance(value, int):
            return None, _err("type_mismatch", key, f"{key} は整数である必要があります")
        if not _finite(value):
            return None, _err("type_mismatch", key, f"{key} が大きすぎます")
        range_error = _check_range(key, float(value), prop)
        return (None, range_error) if range_error else (int(value), None)

    if kind == "bool":
        if not isinstance(value, bool):
            return None, _err("type_mismatch", key, f"{key} は true / false である必要があります")
        return value, None

    if kind in ("text", "text_opt"):
        if not isinstance(value, str):
            return None, _err("type_mismatch", key, f"{key} は文字列である必要があります")
        if has_lone_surrogate(value):
            return None, _err("invalid_value", key, f"{key} に{UNSAVABLE_TEXT_MESSAGE}")
        return value, None

    if kind in ("color", "color_opt"):
        if not isinstance(value, str) or not _HEX_COLOR_RE.match(value):
            return None, _err(
                "invalid_color",
                key,
                f"{key} が不正です（{value!r}）。{COLOR_FORMAT_HINT}"
                + ("。null（なし）も指定できます" if nullable else ""),
                format="#rrggbb",
            )
        return value, None

    if kind == "enum":
        options = list(prop.get("options", []))
        if value not in options:
            return None, _err(
                "invalid_enum",
                key,
                f"{key} は {options} のいずれかである必要があります（{value!r} が指定されました）",
                allowed=options,
                suggestion=_enum_alias(key, value) or _suggest(str(value), options),
            )
        return value, None

    if kind == "point":
        return _coerce_point(key, value)

    if kind == "points":
        if not isinstance(value, list):
            return None, _err("type_mismatch", key, f"{key} は [[x, y], ...] である必要があります")
        limit = prop.get("max_items")
        if limit is not None and len(value) > limit:
            return None, _err(
                "too_many_items",
                key,
                f"{key} は {limit} 点までです（{len(value)} 点）",
                maximum=limit,
            )
        out: list[list[float]] = []
        for point in value:
            coerced, error = _coerce_point(key, point)
            if error is not None:
                return None, error
            out.append(coerced)
        return out, None

    if kind == "rect4":
        if not isinstance(value, list | tuple) or len(value) != 4:
            return None, _err(
                "type_mismatch", key, f"{key} は [x, y, w, h] の 4 要素配列（または null）です"
            )
        if not all(_is_number(v) and _finite(v) for v in value):
            return None, _err(
                "type_mismatch", key, f"{key} の各要素は有限の数値である必要があります"
            )
        return [float(v) for v in value], None

    if kind == "cell_grid":
        return _coerce_cells(key, value, prop)

    # 未知 kind は素通し（新しい型が独自のフィールドを持つ場合の安全弁）。
    return value, None


# --------------------------------------------------------------------------
# キー単位・オブジェクト単位の検証
# --------------------------------------------------------------------------


#: 型名の別の呼び方。difflib は circle に curve を返すなど誤るので先に引く。
_TYPE_ALIASES = {
    "circle": "ellipse",
    "oval": "ellipse",
    "square": "rect",
    "box": "rect",
    "rectangle": "rect",
    "path": "curve",
}


def has_lone_surrogate(value: Any) -> bool:
    """UTF-8 にできない（project.json に保存できない）文字を含む文字列か。"""
    if not isinstance(value, str):
        return False
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        return True
    return False


#: 値そのものは返さない（応答にも載せられない文字なので）。
UNSAVABLE_TEXT_MESSAGE = "保存できない文字（対にならないサロゲート）が含まれています"


def check_type_name(type_name: Any) -> FieldError | None:
    if not isinstance(type_name, str) or type_name not in OBJECT_REGISTRY:
        valid = sorted(OBJECT_REGISTRY)
        # 型としては無い図形の名前（polygon / heatmap など）は、作り方の決まった型を返す。
        named = None
        if isinstance(type_name, str):
            named = _TYPE_ALIASES.get(type_name)
            if type_name in _CLOSED_SHAPES | _OPEN_SHAPES:
                named = "curve"
            if type_name in _GRID_SHAPES:
                named = "grid"
        return FieldError(
            code="unknown_type",
            message=f"未知のオブジェクト型 {type_name!r}。有効なのは {valid} です",
            extra={"allowed": valid, "suggestion": named or _suggest(str(type_name), valid)},
        )
    return None


def _wrong_geometry_error(type_name: str, key: str, obj_id: int | None) -> FieldError:
    geometry = OBJECT_REGISTRY[type_name].GEOMETRY
    truth = list(schema.GEOMETRY_TRUTH_KEYS.get(geometry, ()))
    error = _err(
        "wrong_geometry_key",
        key,
        f"{type_name}（幾何種別 '{geometry}'）に {key} はありません。"
        f"幾何の真実源は {truth} です",
        geometry=geometry,
        truth_keys=truth,
    )
    if geometry == "endpoints" and obj_id is not None:
        error.extra["corrected_call"] = {
            "tool": "move_objects",
            "arguments": {"items": [{"id": obj_id, "dx": 0, "dy": 0}]},
            "note": "dx / dy に動かしたい量を入れてください（p1 と p2 が一緒に動きます）",
        }
    elif geometry == "connector":
        error.extra["corrected_call"] = {
            "tool": "connect_objects",
            "note": "コネクタの位置は接続先とアンカーで決まります。通る点は waypoints",
        }
    return error


#: 線の 3 型に書こうとした text オブジェクト用のキーに対応する、ラベル側のキー。
_LINE_LABEL_KEYS = {
    "text": "label",
    "font_size": "label_font_size",
    "font_family": "label_font_family",
    "color": "label_color",
    "background": "label_background",
}


def _scalar_label_offset_error(type_name: str, value: float, obj_id: int | None) -> FieldError:
    """`label_offset` に数 1 個を渡した（法線方向の距離だった旧い形）ときの案内。"""
    error = _err(
        "type_mismatch",
        "label_offset",
        "label_offset は [dx, dy] で渡します（+x 右・+y 下）。例: 線の 20px 上は [0, -20]",
    )
    note = "[dx, dy] の 2 要素にしてください（線の上側は dy が負）"
    if obj_id is None:
        tool = "connect_objects" if type_name == "connector" else "create_objects"
        error.extra["corrected_call"] = {"tool": tool, "note": note}
    elif abs(value) <= COORDINATE_LIMIT:
        # 正の値は、左から右へ引いた線では上側だった。
        item = {"id": obj_id, "label_offset": [0.0, 0.0 - value]}
        error.extra["corrected_call"] = {
            "tool": "update_objects",
            "arguments": {"items": [item]},
            "note": note,
        }
    return error


#: connector に書かれがちな、経由点の別名。
_WAYPOINT_ALIASES = frozenset(
    {
        "points",
        "points_px",
        "via",
        "path",
        "vertices",
        "bends",
        "bend_points",
        "control_points",
        "waypoint",
        "route",
        "corners",
        "intermediate_points",
    }
)


def _repair_points(value: Any) -> list[list[float]] | None:
    """意図が 1 通りに決まる誤形だけ `[[x, y], ...]` に直す。決まらなければ None。"""

    def pair(v: Any) -> list[float] | None:
        if isinstance(v, dict) and set(v) == {"x", "y"}:
            v = [v["x"], v["y"]]
        if (
            isinstance(v, list | tuple)
            and len(v) == 2
            and all(check_coordinate("waypoints", c) is None for c in v)
        ):
            return [float(c) for c in v]
        return None

    if value is None:
        return []
    single = pair(value)
    if single is not None:
        return [single]
    if not isinstance(value, list | tuple):
        return None
    out = [p for p in (pair(v) for v in value) if p is not None]
    return out if len(out) == len(value) else None


def _waypoints_error(
    value: Any, error: FieldError, obj_id: int | None, limit: int = MAX_WAYPOINTS
) -> FieldError:
    """経由点の誤り（値の形・別名のキー）に、直した値を添える。"""
    fixed = _repair_points(value)
    is_route = error.key == "route"
    if is_route:  # get_scene などが返す route は両端を含む。
        error.message += "。route の最初と最後は線の両端なので除いて渡します"
    renamed = error.key != "waypoints"
    if renamed:
        error.extra["suggestion"] = "waypoints"
        if value is None:  # null の意図は分からない（案を送ると既存の経由点が消える）
            return error
    if is_route and fixed is not None:
        # 両端を除いて残りが無ければ案にしない。
        fixed = fixed[1:-1] or None
    if fixed is None or len(fixed) > limit:
        return error
    if not renamed:
        error.extra["suggestion"] = fixed
    if is_route and fixed:  # 作成中の線には corrected_call が無いので、値をここで返す。
        error.extra["waypoints"] = fixed
    if obj_id is not None:
        error.extra["corrected_call"] = {
            "tool": "update_objects",
            "arguments": {"items": [{"id": obj_id, "waypoints": fixed}]},
            "note": (
                (
                    "route の両端の点を除いて waypoints に渡します"
                    if is_route
                    else "waypoints に [[x, y], ...] の形で渡します"
                )
                if fixed
                else "[] は解除（自動の経路に戻る）"
            ),
        }
    return error


def _line_waypoints_error(
    type_name: str,
    values: dict[str, Any],
    owners: list[str],
    allowed: list[str],
    obj_id: int | None,
) -> FieldError:
    """line / arrow に `waypoints` を書いた。作成中で両端が分かればコネクタの形を示す。"""
    error = _err(
        "key_not_on_type",
        "waypoints",
        f"{type_name} に 'waypoints' はありません。折れ線は connector で作ります"
        "（接続先が無くても source_point / target_point の固定点で引けます）",
        available_on=owners,
        allowed=allowed,
    )
    points = _repair_points(values.get("waypoints"))
    ends = _repair_points([values.get("p1"), values.get("p2")])
    bound = values.get("p1_id") is not None or values.get("p2_id") is not None
    # 既存の線には案を出さない（コネクタを作ると元の線と二重になる）。
    if obj_id is not None or bound or not points or not ends or len(points) > MAX_WAYPOINTS:
        return error
    conn: dict[str, Any] = {
        "source_point": ends[0],
        "target_point": ends[1],
        "waypoints": points,
        "routing": "straight",
        "arrow_end": "triangle" if type_name == "arrow" else "none",
    }
    # 線の見た目・ラベルのキーは connector にもある。正しい値だけ引き継ぐ。
    # 端は p1 / p2 で決まるので接続のキーは引き継がない（接続先の有無もここでは分からない）。
    skip = {"p1", "p2", "waypoints", "routing"}
    skip |= {f"{s}_{part}" for s in ("source", "target") for part in ("id", "anchor", "point")}
    for key, value in values.items():
        if key in skip:
            continue
        coerced, value_errors = validate_values("connector", {key: value})
        if not value_errors:
            conn.update(coerced)
    error.extra["corrected_call"] = {
        "tool": "create_objects",
        "arguments": {"items": [], "connections": [conn]},
        "note": "折れ線は connector の固定点と waypoints で作ります",
    }
    return error


#: grid に書かれがちな別名 -> 正しいキー。
_GRID_KEY_ALIASES = {
    **dict.fromkeys(
        ("fill", "fills", "colors", "data", "matrix", "values", "rows", "cols", "columns"), "cells"
    ),
    "gap": "cell_gap",
    "corner_radius": "cell_radius",
    "radius": "cell_radius",
}


#: 取り違えやすいキー (型, キー) -> (正しいキー。2 通りなら None, 説明)。
_TYPE_KEY_ALIASES: dict[tuple[str, str], tuple[str | None, str]] = {
    ("text", "fill"): (None, "文字の色は color、箱の背景は background です"),
    ("math", "fill"): ("color", "式の色は color です"),
    ("math", "text"): ("latex", "式は latex に書きます"),
    ("grid", "border"): ("stroke", "外枠は stroke（太さは stroke_width）です"),
    ("grid", "outline"): ("stroke", "外枠は stroke（太さは stroke_width）です"),
    ("grid", "cell_size"): (
        None,
        "セルの大きさは全体の width / height と cells の行数・列数で決まります",
    ),
}

#: 取り違えやすい enum の値 (キー, 値) -> 正しい値。
_ENUM_ALIASES = {
    ("align", "middle"): "center",
    ("valign", "center"): "middle",
    ("dash", "dashed"): "dash",
    ("dash", "dotted"): "dot",
}


def _enum_alias(key: str, value: Any) -> str | None:
    if key in ANCHOR_KEYS:
        return anchor_alias(value)
    return _ENUM_ALIASES.get((key, value)) if isinstance(value, str) else None


#: 端点の別名 -> 端（0 = 始点、1 = 終点）。
_END_POINT_ALIASES = {"start": 0, "from": 0, "end": 1, "to": 1}
_END_COORD_ALIASES = ("x1", "y1", "x2", "y2")


def _endpoint_alias_error(
    type_name: str,
    values: dict[str, Any],
    allowed: list[str],
    obj: Any,
    obj_id: int | None,
) -> tuple[set[str], FieldError | None]:
    """線とコネクタに書かれた x1 / y1 / x2 / y2・start / end・from / to をまとめて 1 件にする。

    返すのは (この関数が引き受けたキー, エラー)。
    """
    geometry = OBJECT_REGISTRY[type_name].GEOMETRY
    if geometry not in ("endpoints", "connector"):
        return set(), None
    connector = geometry == "connector"
    targets = ("source_point", "target_point") if connector else ("p1", "p2")
    ids = ("source_id", "target_id") if connector else ("p1_id", "p2_id")
    coords = [k for k in _END_COORD_ALIASES if k in values]
    named = [
        k for k in _END_POINT_ALIASES if k in values and _coerce_point(k, values[k])[1] is None
    ]
    keys = coords + named
    if not keys:
        return set(), None

    points: list[list[float] | None] = [None, None]
    certain = True
    for side in (0, 1):
        xy = [k for k in (f"x{side + 1}", f"y{side + 1}") if k in values]
        given = [values[k] for k in named if _END_POINT_ALIASES[k] == side]
        if xy:
            if len(xy) == 2 and all(check_coordinate(k, values[k]) is None for k in xy):
                given.append([values[k] for k in xy])
            else:
                certain = False
        if len(given) > 1 or (given and targets[side] in values):
            certain = False
        elif given:
            points[side] = [float(c) for c in given[0]]

    sides = [i for i in (0, 1) if points[i] is not None or targets[i] in values]
    used = [targets[i] for i in (0, 1) if any(_alias_side(k) == i for k in keys)]
    error = _err(
        "unknown_key",
        keys[0],
        f"{type_name} に {keys} はありません。端点は "
        f"{targets[0]} = [x, y]・{targets[1]} = [x, y] で指定します",
        keys=keys,
        allowed=allowed,
        suggestion=used[0] if len(used) == 1 else list(used),
    )
    # 接続済みの端に座標を書いても描画は変わらないので、案にしない。
    bound = any(
        values.get(ids[i], getattr(obj, ids[i], None)) is not None
        for i in (0, 1)
        if points[i] is not None
    )
    if not certain or bound or (obj_id is None and len(sides) < 2):
        return set(keys), error
    item: dict[str, Any] = {}
    for key, value in values.items():
        if key not in keys and not validate_values(type_name, {key: value})[1]:
            item[key] = value
    item.update({targets[i]: points[i] for i in (0, 1) if points[i] is not None})
    if connector and obj_id is None:
        error.extra["corrected_call"] = {
            "tool": "create_objects",
            "arguments": {"items": [], "connections": [item]},
            "note": "直したコネクタだけの形です。元のバッチの要素と差し替えて送ってください",
        }
    else:
        error.extra["corrected_call"] = _item_call(type_name, item, obj_id)
    dropped = sorted(k for k in values if k not in keys and k not in item)
    if dropped:
        call = error.extra["corrected_call"]
        note = f"{dropped} は値かキーが不正なので、この案に含まれません"
        call["note"] = f"{call['note']}。{note}" if "note" in call else note
    return set(keys), error


def _alias_side(key: str) -> int:
    return _END_POINT_ALIASES[key] if key in _END_POINT_ALIASES else int(key[1]) - 1


def _center_companions(type_name: str, values: dict[str, Any]) -> tuple[set[str], dict[str, float]]:
    """cx / cy と組で書かれる w / h・rx / ry・r を width / height にする。"""
    used: set[str] = set()
    mapped: dict[str, float] = {}
    rules: list[tuple[str, tuple[str, ...], int]] = [
        ("w", ("width",), 1),
        ("h", ("height",), 1),
        ("rx", ("width",), 2),
        ("ry", ("height",), 2),
    ]
    if type_name == "ellipse":  # rect の r は角丸の半径かもしれない
        rules.append(("r", ("width", "height"), 2))
    for short, targets, factor in rules:
        value = values.get(short)
        if not (_is_number(value) and _finite(value) and value > 0):
            continue
        if any(t in values or t in mapped for t in targets):
            continue
        used.add(short)
        mapped.update(dict.fromkeys(targets, float(value) * factor))
    return used, mapped


def _center_alias_error(
    type_name: str, values: dict[str, Any], allowed: list[str], obj: Any, obj_id: int | None
) -> tuple[set[str], FieldError | None]:
    """箱型の `cx` / `cy` は中心。`x` / `y` を勧めると黙ってずれるので `center` を示す。"""
    keys = [k for k in ("cx", "cy") if k in values]
    if not keys or OBJECT_REGISTRY[type_name].GEOMETRY != "box":
        return set(), None
    error = _err(
        "unknown_key",
        keys[0],
        f"{type_name} に {keys} はありません。中心で置くなら center: [cx, cy] です",
        keys=keys,
        allowed=allowed,
        suggestion="center",
    )
    point = [values.get("cx"), values.get("cy")]
    used, mapped = _center_companions(type_name, values)
    if used:
        error.message += f"。{sorted(used)} は {sorted(mapped)} にします"
    others = {k: v for k, v in values.items() if k not in keys and k not in used}
    if not set(others) & {"x", "y", "at", "anchor", "center", "points_px"} and all(
        check_coordinate("center", c) is None for c in point
    ):
        fixed = {**others, **mapped, "center": point}
        # 送って通らない案は付けない。
        if not validate_item(type_name, fixed, obj=obj)[2]:
            error.extra["corrected_call"] = _item_call(type_name, fixed, obj_id)
    return set(keys) | used, error


def validate_values(
    type_name: str,
    values: dict[str, Any],
    *,
    obj_id: int | None = None,
    index: int | None = None,
    current_waypoints: int = 0,
    obj: Any = None,
    source: dict[str, Any] | None = None,
) -> tuple[dict[str, Any], list[FieldError]]:
    """`type_name` のオブジェクトに `values` を書けるか検証し、(正規化済み, エラー) を返す。

    経由点の数は 32 点まで。いまの点数（`current_waypoints`）がそれを超える線
    （接続先の削除の焼き込みで起きる）は、その点数までは書き戻せる。
    """
    values = plain(values)
    #: 配置指定キーを抜く前の要素。修正案が指定された位置を落とさないために使う。
    full = values if source is None else source
    waypoint_limit = max(MAX_WAYPOINTS, current_waypoints)
    keys = schema.all_keys(type_name)
    editable = {k for k, p in keys.items() if p["access"] == "edit"}
    geometry = OBJECT_REGISTRY[type_name].GEOMETRY
    # 線・コネクタの x / y / width / height / rotation は書けないので、候補にも出さない。
    allowed = sorted(
        editable if geometry == "box" else editable - set(schema.GEOMETRY_TRUTH_KEYS["box"])
    )

    # エラーに載せる一覧には、プロパティではない配置・所属の指定も含める。
    extra_keys = set(schema.placement_keys(type_name))
    if "at" in extra_keys:
        extra_keys.add("anchor")
    if obj_id is None and geometry != "connector":
        extra_keys |= {"group", "ref"}
    reported = sorted(set(allowed) | extra_keys)

    coerced: dict[str, Any] = {}
    errors: list[FieldError] = []

    handled, alias_error = _endpoint_alias_error(type_name, full, reported, obj, obj_id)
    if alias_error is None:
        handled, alias_error = _center_alias_error(type_name, full, reported, obj, obj_id)
    if alias_error is not None:
        errors.append(alias_error)

    for key, value in values.items():
        if key in handled:
            continue
        prop = keys.get(key)
        if prop is None:
            placement = _placement_key_error(type_name, key, value, obj_id, source=full)
            if placement is not None:
                errors.append(placement)
                continue
            if key in _POINTS_PX_ALIASES and type_name in schema.types_with_key("points"):
                errors.append(_points_alias_error(type_name, key, full, reported, obj, obj_id))
                continue
            owners = schema.types_with_key(key)
            label_key = _LINE_LABEL_KEYS.get(key)
            fixed = _TYPE_KEY_ALIASES.get((type_name, key))
            if fixed is not None:
                error = _err(
                    "key_not_on_type" if owners else "unknown_key",
                    key,
                    f"{type_name} に {key!r} はありません。{fixed[1]}",
                    allowed=reported,
                )
                if owners:
                    error.extra["available_on"] = owners
                if fixed[0] is not None:
                    error.extra["suggestion"] = fixed[0]
                errors.append(error)
                continue
            if "cells" in keys and key in _GRID_KEY_ALIASES:
                target = _GRID_KEY_ALIASES[key]
                hint = f"{target} に書きます"
                if key in ("rows", "cols", "columns"):
                    hint = "行数・列数は cells の形（行の配列）で決まります"
                errors.append(
                    _err(
                        "key_not_on_type" if owners else "unknown_key",
                        key,
                        f"{type_name} に {key!r} はありません。{hint}",
                        allowed=reported,
                        suggestion=target,
                    )
                )
                continue
            if "waypoints" in keys and key in _WAYPOINT_ALIASES:
                error = _err(
                    "key_not_on_type" if owners else "unknown_key",
                    key,
                    f"{type_name} に {key!r} はありません。線が通る点は waypoints に書きます",
                    allowed=reported,
                )
                errors.append(_waypoints_error(value, error, obj_id, waypoint_limit))
            elif key == "waypoints" and type_name in ("line", "arrow"):
                errors.append(_line_waypoints_error(type_name, values, owners, reported, obj_id))
            elif owners and label_key in keys:
                # 曖昧一致ではなく確定した対応。text を重ねる方向へ誘導しない。
                hint = "（線の色は stroke）" if key == "color" else ""
                errors.append(
                    _err(
                        "key_not_on_type",
                        key,
                        f"{type_name} に {key!r} はありません。線の説明文は別の text ではなく "
                        f"label に書きます（{key!r} に対応するのは {label_key!r}{hint}）",
                        available_on=owners,
                        allowed=reported,
                        suggestion=label_key,
                    )
                )
            elif owners:
                # 別の型には実在するキー（例: connector に arrow_size）。
                # ここで difflib の曖昧候補を出すと「近い名前」を正解だと信じて
                # 再送 → また失敗、の往復を生む。型名という確実な情報だけ返す。
                errors.append(
                    _err(
                        "key_not_on_type",
                        key,
                        f"{type_name} に {key!r} はありません。{key!r} を持つのは {owners} です",
                        available_on=owners,
                        allowed=reported,
                    )
                )
            else:
                errors.append(
                    _err(
                        "unknown_key",
                        key,
                        f"{type_name} に {key!r} というプロパティはありません",
                        allowed=reported,
                        suggestion=(
                            {"w": "width", "h": "height"}.get(key)
                            if key in ("w", "h") and geometry == "box"
                            else (
                                None
                                if key == "right" or (geometry == "box" and key in _NO_SUGGEST)
                                else _suggest(key, allowed)
                            )
                        ),
                    )
                )
            continue
        if geometry != "box" and key in schema.GEOMETRY_TRUTH_KEYS["box"]:
            errors.append(_wrong_geometry_error(type_name, key, obj_id))
            continue
        if prop["access"] == "read_only":
            errors.append(
                _err(
                    "read_only",
                    key,
                    f"{key} は読み取り専用です（{prop.get('note', '')}）".strip(),
                )
            )
            continue
        if prop["access"] == "tool_only":
            if key == "group_id":
                errors.append(_group_key_error(key, obj_id))
                continue
            errors.append(
                _err(
                    "not_editable",
                    key,
                    f"{key} は直接書けません。{prop.get('tool')} ツールを使ってください",
                    tool=prop.get("tool"),
                )
            )
            continue
        if key == "label_offset" and _is_number(value) and _finite(value):
            errors.append(_scalar_label_offset_error(type_name, float(value), obj_id))
            continue
        if key == "waypoints":
            prop = {**prop, "max_items": waypoint_limit}
        value_out, error = coerce(key, value, prop)
        if error is not None:
            if key == "waypoints" and error.code == "type_mismatch":
                error = _waypoints_error(value, error, obj_id, waypoint_limit)
            errors.append(error)
            continue
        # 箱から大きく外れた points は、アートボード px の座標を書いた誤り。
        # 少しはみ出す値（[1, 2] など）は許すので、帯は広い。
        if key == "points" and any(
            not _POINTS_MIN <= c <= _POINTS_MAX for p in value_out for c in p
        ):
            errors.append(_absolute_points_error(type_name, full, value_out, obj_id, obj))
            continue
        coerced[key] = value_out

    for error in errors:
        error.index = index
        error.id = obj_id
    return coerced, errors


# --------------------------------------------------------------------------
# 配置指定（points_px / center）とグループ
# --------------------------------------------------------------------------

#: 正規化座標 points として受け付ける範囲。
_POINTS_MIN, _POINTS_MAX = -1.0, 2.0

#: points_px と一緒に書けないキー（位置・大きさは点から決まる）。
_POINTS_PX_CONFLICTS = frozenset(
    {"x", "y", "width", "height", "points", "rotation", "at", "anchor", "center"}
)

#: curve / freehand の `points_px` の別名。
_POINTS_PX_ALIASES = frozenset({"vertices", "polygon", "path", "coordinates", "pts"})

#: 箱型で、曖昧一致の候補（x / y になる）を出さないキー。
_NO_SUGGEST = frozenset({"rx", "ry", "r", *_END_COORD_ALIASES})

#: 箱型の配置指定キー。
_PLACEMENT_KEYS = ("at", "anchor", "center")


class Placement(NamedTuple):
    """箱の (fx, fy) の割合の点を (x, y) に置く指定。大きさが決まってから使う。"""

    x: float
    y: float
    fx: float
    fy: float


def _is_box_anchor(name: Any) -> bool:
    return isinstance(name, str) and name in schema.BOX_ANCHOR_FRACTIONS


#: 型としては無いが、curve（tension=0）で作れる図形の名前。
_CLOSED_SHAPES = frozenset(
    {"polygon", "triangle", "trapezoid", "parallelogram", "diamond", "hexagon"}
)
_OPEN_SHAPES = frozenset({"polyline"})


def _group_key_error(key: str, obj_id: int | None) -> FieldError:
    """`group_id` / `group` を書けない所に書いた。"""
    if obj_id is None:
        return _err(
            "not_editable",
            key,
            f"{key} はここに書けません。create_objects の items / connections に "
            "group（同じ名前の要素が 1 つのグループになる）を書きます",
            tool="create_objects",
            suggestion="group",
        )
    # 1 個の id ではグループを作れないので、引数の案は付けない。
    return _err(
        "not_editable",
        key,
        f"既存オブジェクトの {key} は書けません。order_objects でグループ化します",
        tool="order_objects",
        corrected_call={
            "tool": "order_objects",
            "note": "order_objects(ids=[...], action='group') に、同じグループにする id を"
            " 2 個以上並べてください",
        },
    )


def _placement_key_error(
    type_name: str,
    key: str,
    value: Any,
    obj_id: int | None,
    anchor: Any = "center",
    source: dict[str, Any] | None = None,
) -> FieldError | None:
    """`points_px` / `at` / `center` / `group` を、使えない型・使えない場所に書いた。

    `anchor` は `at` と組で書かれた値（線の `move_objects` の案に引き継ぐ）。
    """
    if key == "group":
        return _group_key_error(key, obj_id)
    geometry = OBJECT_REGISTRY[type_name].GEOMETRY
    if key in ("at", "center") and geometry != "box":
        error = _wrong_geometry_error(type_name, key, obj_id)
        call = error.extra.get("corrected_call")
        if geometry == "endpoints" and call:
            point, point_error = _coerce_point(key, value)
            if point_error is None:
                name = anchor if _is_box_anchor(anchor) else anchor_alias(anchor) or "center"
                item = {"id": obj_id, "to": point, "anchor": name}
                call["arguments"] = {"items": [item]}
                call["note"] = "p1 と p2 が一緒に動きます"
                dropped = sorted(set(source or {}) - {"at", "anchor", "center", "x", "y"})
                if dropped:
                    call[
                        "note"
                    ] += f"。{dropped} はこの案に含まれないので update_objects で送ってください"
        return error
    if key == "points_px" and geometry != "connector":
        owners = schema.types_with_key("points")
        error = _err(
            "key_not_on_type",
            key,
            f"{type_name} に points_px はありません。持つのは {owners} です",
            available_on=owners,
        )
        points = _repair_points(value)
        if geometry == "endpoints" and points and len(points) == 2:
            ends = {"p1": points[0], "p2": points[1]}
            error.extra["suggestion"] = ends
            if obj_id is not None:
                others = {
                    k: v
                    for k, v in (source or {}).items()
                    if k not in _POINTS_PX_CONFLICTS
                    and k not in ("points_px", "p1", "p2")
                    and not validate_values(type_name, {k: v})[1]
                }
                error.extra["corrected_call"] = _item_call(type_name, {**others, **ends}, obj_id)
        return error
    return None


def _points_alias_error(
    type_name: str,
    key: str,
    values: dict[str, Any],
    allowed: list[str],
    obj: Any,
    obj_id: int | None,
) -> FieldError:
    error = _err(
        "unknown_key",
        key,
        f"{type_name} に {key!r} はありません。頂点（アートボード px）は points_px に書きます",
        allowed=allowed,
        suggestion="points_px",
    )
    if "points_px" not in values:
        fixed = {k: v for k, v in values.items() if k != key}
        fixed["points_px"] = values[key]
        if not validate_item(type_name, fixed, obj=obj)[2]:
            error.extra["corrected_call"] = _item_call(type_name, fixed, obj_id)
    return error


def _item_call(type_name: str, item: dict[str, Any], obj_id: int | None) -> dict[str, Any]:
    """直した要素 1 個を送る `corrected_call`（`obj_id` があれば更新、無ければ作成）。"""
    if obj_id is None:
        return {
            "tool": "create_objects",
            "arguments": {"items": [{"type": type_name, **item}]},
            "note": "直した要素だけの形です。元のバッチのこの要素と差し替えて、"
            "全体を送り直してください（ref / group は元のまま付けます）",
        }
    return {"tool": "update_objects", "arguments": {"items": [{"id": obj_id, **item}]}}


def _distinct(points: list[list[float]]) -> bool:
    """異なる点が 2 つ以上あるか。"""
    return any(p != points[0] for p in points[1:])


def _tiny(points: list[list[float]]) -> bool:
    """点の広がりが 1x1 px 以内（0〜1 の正規化座標を大きさ無しで渡した形）。"""
    return all(max(axis) - min(axis) <= 1 for axis in zip(*points, strict=True))


def _px_points_item(
    points: list[list[float]], values: dict[str, Any], *, absolute: bool, obj: Any = None
) -> dict[str, Any] | None:
    """px の点列を、頼まれた位置を落とさない幾何にする。2 通りに読めるなら None。

    `absolute` は点が `points_px`（名前の上で絶対座標）で書かれたこと。
    """
    if _tiny(points):
        return None
    x0, y0 = (min(axis) for axis in zip(*points, strict=True))
    turn = values.get("rotation")
    if not (_is_number(turn) and _finite(turn)):
        turn = 0
    _x, _y, w, h, normalized = curves.fit_points(points, 0.0)
    box = {"width": w, "height": h, "points": normalized}
    turned = {"rotation": turn} if turn else {}
    if "at" in values or "center" in values:
        keep = {k: values[k] for k in _PLACEMENT_KEYS if k in values}
        if _box_placement("curve", keep, None)[1]:
            return None
        return {**box, **keep, **turned}
    sx = sy = 0.0
    if "x" in values or "y" in values:
        # 更新で片方の軸だけなら、もう片方はいまの位置のまま。
        ox = values.get("x", getattr(obj, "x", 0.0))
        oy = values.get("y", getattr(obj, "y", 0.0))
        if check_coordinate("x", ox) or check_coordinate("y", oy):
            return None
        if not (abs(x0 - ox) <= 1 and abs(y0 - oy) <= 1):
            if abs(x0) <= 1 and abs(y0) <= 1:
                sx, sy = float(ox), float(oy)  # 箱の左上からの距離で書かれた
            elif not absolute:
                return None
    elif obj is not None and not absolute and abs(x0) <= 1 and abs(y0) <= 1:
        x1, y1 = (max(axis) for axis in zip(*points, strict=True))
        if x1 < obj.x or y1 < obj.y or x0 > obj.x + obj.width or y0 > obj.y + obj.height:
            return None
    if turned:
        return {"x": x0 + sx, "y": y0 + sy, **box, **turned}
    return {"points_px": [[px + sx, py + sy] for px, py in points]}


def _ambiguity(points: list[list[float]]) -> str:
    if _tiny(points):
        return (
            "。点が 1x1 px に収まります。0〜1 の値なら width / height を付けた points に、"
            "px の座標なら points_px に広がりのある頂点を書いてください"
        )
    return (
        "。点がアートボードの絶対座標か、x / y の位置からの距離か決まりません。"
        "絶対座標なら x / y を外し、距離なら足し合わせてから points_px に書いてください"
    )


def _is_normalised(points: list[list[float]], values: dict[str, Any]) -> bool:
    """大きさの指定がある 0〜1 の点列（`points` の書き方）。"""
    return (
        bool(values.get("width"))
        and bool(values.get("height"))
        and all(0 <= c <= 1 for p in points for c in p)
    )


def _absolute_points_error(
    type_name: str,
    values: dict[str, Any],
    points: list[list[float]],
    obj_id: int | None,
    obj: Any = None,
) -> FieldError:
    """正規化座標の `points` にアートボード px を書いた。"""
    error = _err(
        "out_of_range",
        "points",
        "points は箱に対する 0〜1 の正規化座標です。"
        "アートボード px の座標は points_px に書きます（x / y / width / height は不要）",
        suggestion="points_px",
    )
    if _distinct(points):
        geometry = _px_points_item(points, values, absolute=False, obj=obj)
        if geometry is None:
            error.message += _ambiguity(points)
        else:
            keep = {k: v for k, v in values.items() if k not in _POINTS_PX_CONFLICTS}
            error.extra["corrected_call"] = _item_call(type_name, {**keep, **geometry}, obj_id)
    return error


#: grid の別の呼び名。
_GRID_SHAPES = frozenset({"heatmap", "matrix", "table"})


def _grid_name_error(type_name: str, values: dict[str, Any]) -> FieldError:
    call: dict[str, Any] = {"tool": "create_objects"}
    if validate_item("grid", values)[2]:
        call["note"] = "grid の cells に色の行の配列 [[色か null, ...], ...] を渡してください"
    else:
        call.update(_item_call("grid", values, None))
    return FieldError(
        "unknown_type",
        f"{type_name} という型はありません。grid（cells に色の行の配列）で作ります",
        extra={"allowed": sorted(OBJECT_REGISTRY), "suggestion": "grid", "corrected_call": call},
    )


def shape_name_error(type_name: Any, values: dict[str, Any]) -> FieldError | None:
    """polygon / heatmap などの型名に、curve / grid で作る形を示す（別名にはしない）。"""
    if isinstance(type_name, str) and type_name in _GRID_SHAPES:
        return _grid_name_error(type_name, plain(values))
    if not isinstance(type_name, str) or type_name not in _CLOSED_SHAPES | _OPEN_SHAPES:
        return None
    values = plain(values)
    closed = type_name in _CLOSED_SHAPES
    call: dict[str, Any] = {"tool": "create_objects"}
    points = _repair_points(values.get("points_px", values.get("points")))
    error = FieldError(
        "unknown_type",
        f"{type_name} という型はありません。curve を tension=0（角ばった折れ線）・"
        f"closed={'true' if closed else 'false'} で作ります",
        extra={"allowed": sorted(OBJECT_REGISTRY), "suggestion": "curve", "corrected_call": call},
    )
    if not points or not _distinct(points):
        call["note"] = "points_px に頂点 [[x, y], ...]（アートボード px）を渡してください"
        return error
    shape: dict[str, Any] = {"closed": closed, "tension": 0}
    skip = {"points_px", "points", *shape}
    if _is_normalised(points, values):
        geometry: dict[str, Any] | None = {"points": points}
    else:
        geometry = _px_points_item(points, values, absolute="points_px" in values)
        skip |= _POINTS_PX_CONFLICTS
    if geometry is None:
        error.message += _ambiguity(points)
        call["note"] = "座標の読み方が決まらないので、引数の案は付けていません"
        return error
    item: dict[str, Any] = {**geometry, **shape}
    dropped: list[str] = []
    # curve に書けて値も正しいキーだけを引き継ぐ。
    for key, value in values.items():
        if key in skip:
            continue
        # 配置指定は curve のプロパティではないので、組で別に確かめる。
        if key in _PLACEMENT_KEYS:
            valid = not _box_placement("curve", values, None)[1]
        else:
            valid = not validate_values("curve", {key: value})[1]
        if valid:
            item[key] = value
        else:
            dropped.append(key)
    call.update(_item_call("curve", item, None))
    if dropped:
        call["note"] += f"。{sorted(dropped)} は curve に書けないので除いています"
    return error


def _box_placement(
    type_name: str, values: dict[str, Any], obj_id: int | None
) -> tuple[Placement | None, list[FieldError]]:
    """箱型の `at` + `anchor`（または `center`）を `Placement` にする。

    返すエラーは 1 件まで。書き方が正しい場合にだけ衝突を報告するので、
    `corrected_call` はそのまま送れる。
    """
    names = list(schema.BOX_ANCHOR_FRACTIONS)
    has_at = "at" in values
    main_key = "at" if has_at else "center"
    if not has_at and "center" not in values:
        return None, [
            _err(
                "missing_at",
                "at",
                "anchor は at: [x, y]（その点に合わせる座標）と組で書きます",
            )
        ]
    if has_at and "anchor" not in values:
        message = "at には anchor（箱のどの点を at に置くか）が要ります。"
        message += "中心なら center: [x, y] が短い形です"
        return None, [_err("missing_anchor", "anchor", message, allowed=names)]

    point, error = _coerce_point(main_key, values[main_key])
    if error is not None:
        return None, [error]

    clash = {"x", "y", "center"} if has_at else {"x", "y", "anchor"}
    clash = sorted(clash & set(values))
    kept = {k: v for k, v in values.items() if k not in clash}

    anchor = values.get("anchor", "center")
    if not _is_box_anchor(anchor):
        alias = anchor_alias(anchor)
        error = _err(
            "invalid_enum",
            "anchor",
            f"anchor は {names} のいずれかです（{anchor!r} が指定されました）",
            allowed=names,
            suggestion=alias,
        )
        if alias and has_at and not clash:
            error.extra["corrected_call"] = _item_call(
                type_name, {**values, "anchor": alias}, obj_id
            )
        return None, [error]

    if clash:
        if "anchor" in clash:
            kept = {k: v for k, v in kept.items() if k != "center"}
            kept.update(at=values["center"], anchor=anchor)
        return None, [
            _err(
                "conflicting_keys",
                main_key,
                f"{main_key} は {clash} と一緒に指定できません",
                conflicts=clash,
                corrected_call=_item_call(type_name, kept, obj_id),
            )
        ]
    return Placement(point[0], point[1], *schema.BOX_ANCHOR_FRACTIONS[anchor]), []


def validate_item(
    type_name: str,
    values: dict[str, Any],
    *,
    obj: BaseObject | None = None,
    index: int | None = None,
    pending: dict[str, Any] | None = None,
) -> tuple[dict[str, Any], Placement | None, list[FieldError]]:
    """作成・更新の要素 1 個を検証し、(正規化済み, 配置指定, エラー) を返す。

    `points_px` はここで x / y / width / height / points に変える。`at` / `center` は大きさが
    決まってから（採寸・箱の追従の後）呼び出し側が x / y にするので、`Placement` で返す。
    `obj` は更新対象（作成では None）。`pending` は、同じ呼び出しの前の要素が同じ
    オブジェクトに書く rotation / closed。
    """
    obj_id = None if obj is None else obj.id
    values = plain(values)
    now = {"rotation": getattr(obj, "rotation", 0.0), "closed": getattr(obj, "closed", False)}
    now.update(pending or {})
    rest = dict(values)
    # 使えない型のキーは残して、`validate_values` に報告させる。
    has_points = "points_px" in rest and type_name in schema.types_with_key("points")
    is_box = OBJECT_REGISTRY[type_name].GEOMETRY == "box"
    raw_points = rest.pop("points_px") if has_points else None
    own_errors: list[FieldError] = []
    placed: dict[str, Any] = {}
    placement: Placement | None = None

    points: list[list[float]] = []
    point_error: FieldError | None = None
    if has_points:
        points, point_error = coerce("points_px", raw_points, {"kind": "points"})
        usable = points if point_error is None else _repair_points(raw_points)
        # rotation: 0 は衝突にしない。
        clash = sorted(
            k for k in _POINTS_PX_CONFLICTS & set(values) if k != "rotation" or values[k]
        )
        if clash:
            rest = {k: v for k, v in rest.items() if k not in clash}
            error = _err(
                "conflicting_keys",
                "points_px",
                f"points_px は {clash} と一緒に指定できません"
                "（位置・大きさ・向きは点から決まります）",
                conflicts=clash,
            )
            if usable and _distinct(usable):
                if _is_normalised(usable, values):
                    keep = {k: v for k, v in values.items() if k not in ("points_px", "points")}
                    geometry: dict[str, Any] | None = {"points": usable}
                else:
                    keep = {
                        k: v
                        for k, v in values.items()
                        if k != "points_px"
                        and (k not in _POINTS_PX_CONFLICTS or (k == "rotation" and not v))
                    }
                    geometry = _px_points_item(usable, values, absolute=True, obj=obj)
                if geometry is None:
                    error.message += _ambiguity(usable)
                else:
                    error.extra["corrected_call"] = _item_call(
                        type_name, {**keep, **geometry}, obj_id
                    )
            own_errors.append(error)
    elif is_box and any(k in rest for k in _PLACEMENT_KEYS):
        placement, own_errors = _box_placement(type_name, values, obj_id)
        rest = {k: v for k, v in rest.items() if k not in _PLACEMENT_KEYS}
        if "at" in values or "center" in values:
            # 衝突した x / y は適用しない（エラーは上の 1 件だけにする）。
            rest = {k: v for k, v in rest.items() if k not in ("x", "y")}
    elif not is_box and "at" in rest:
        # 組の anchor は別のエラーにしない。
        own_errors.append(
            _placement_key_error(
                type_name, "at", rest.pop("at"), obj_id, rest.pop("anchor", None), source=values
            )
        )

    coerced, errors = validate_values(
        type_name,
        rest,
        obj_id=obj_id,
        index=index,
        current_waypoints=len(getattr(obj, "waypoints", ())),
        obj=obj,
        source=values,
    )

    if has_points:
        error = point_error
        if error is not None:
            fixed = _repair_points(raw_points)
            conflicted = any(e.code == "conflicting_keys" for e in own_errors)
            if error.code == "type_mismatch" and fixed and _distinct(fixed) and not conflicted:
                error.extra["suggestion"] = fixed
                error.extra["corrected_call"] = _item_call(
                    type_name, {**rest, "points_px": fixed}, obj_id
                )
            own_errors.append(error)
        elif len(points) < 2 or not _distinct(points):
            own_errors.append(
                _err(
                    "degenerate_points",
                    "points_px",
                    "points_px には異なる点が 2 つ以上要ります",
                    minimum=2,
                )
            )
        else:
            closed = coerced.get("closed", now["closed"])
            # 閉じた曲線で始点を繰り返すと、tension > 0 では小さな輪ができる。
            if closed and len(points) > 2 and points[-1] == points[0]:
                points = points[:-1]
            rotation = coerced.get("rotation", now["rotation"])
            x, y, w, h, normalized = curves.fit_points(points, rotation)
            placed = {"x": x, "y": y, "width": w, "height": h, "points": normalized}
    else:
        # 大きさの無い正規化 points は、0x0 の見えない図形になる。
        if obj is None and "points" in coerced and not (rest.get("width") and rest.get("height")):
            own_errors.append(
                _err(
                    "missing_size",
                    "points",
                    "points（0〜1 の正規化座標）には width と height が要ります。"
                    "アートボード px で書くなら points_px",
                    suggestion="points_px",
                )
            )

    for error in own_errors:
        error.index = index
        error.id = obj_id
    _add_enum_calls(type_name, values, errors, obj, obj_id)
    return {**coerced, **placed}, placement, errors + own_errors


def _add_enum_calls(
    type_name: str,
    values: dict[str, Any],
    errors: list[FieldError],
    obj: BaseObject | None,
    obj_id: int | None,
) -> None:
    """取り違えた enum の値を直すだけで通るなら、直した要素を案にする。"""
    aliased = {
        e.key: _enum_alias(e.key, values.get(e.key))
        for e in errors
        if e.code == "invalid_enum" and e.key is not None
    }
    aliased = {k: v for k, v in aliased.items() if v is not None}
    if not aliased:
        return
    fixed = {**values, **aliased}
    if validate_item(type_name, fixed, obj=obj)[2]:
        return
    for error in errors:
        if error.key in aliased:
            error.extra["corrected_call"] = _item_call(type_name, fixed, obj_id)


def add_connection_enum_call(
    spec: dict[str, Any], errors: list[FieldError], *, known_refs_allowed: bool
) -> None:
    """コネクタの enum の取り違え（`dash: "dashed"`）を直せば通るなら、案を付ける。

    ref を使う要素は、この 1 本だけでは送れないので付けない。
    """
    if set(spec) & {"source_ref", "target_ref"}:
        return
    aliased = {
        e.key: _enum_alias(e.key, spec.get(e.key))
        for e in errors
        if e.code == "invalid_enum" and e.key is not None
    }
    aliased = {k: v for k, v in aliased.items() if v is not None}
    fixed = {**spec, **aliased}
    fields = {k: v for k, v in fixed.items() if k != "group"}
    if not aliased or validate_values("connector", fields)[1]:
        return
    arguments: dict[str, Any] = (
        {"items": [], "connections": [fixed]} if known_refs_allowed else {"items": [fixed]}
    )
    call = {
        "tool": "create_objects" if known_refs_allowed else "connect_objects",
        "arguments": arguments,
        "note": "直したコネクタだけの形です。元のバッチの要素と差し替えて送ってください",
    }
    for error in errors:
        if error.key in aliased:
            error.extra["corrected_call"] = call


def check_groups(
    items: list[Any], connections: list[Any], existing: frozenset[int]
) -> list[FieldError]:
    """`group` の検証。文字列 = この呼び出しで作る新しいグループ、整数 = 既存の group_id。

    ほかの理由で失敗する要素があっても「要素が 1 つ」と誤って言わないように、
    検証前の生の指定を数える。
    """
    rows = [
        (param, index, spec["group"])
        for param, specs in (("items", items), ("connections", connections))
        for index, spec in enumerate(specs)
        if isinstance(spec, dict) and spec.get("group") is not None
    ]
    names = [group for _, _, group in rows if isinstance(group, str)]
    errors: list[FieldError] = []
    for param, index, group in rows:
        if isinstance(group, str) and group:
            if names.count(group) >= 2:
                continue
            error = _err(
                "single_member_group",
                "group",
                f"group {group!r} の要素が 1 つしかありません（グループは 2 つ以上）。"
                "group を外すか、一緒にする要素にも同じ名前を付けてください。"
                "既存のグループに足すなら group に group_id（整数）を渡します",
                allowed=sorted(existing),
                suggestion=_suggest(group, sorted(set(names) - {group})),
            )
        elif isinstance(group, int) and not isinstance(group, bool):
            if group in existing:
                continue
            error = _err(
                "unknown_group",
                "group",
                f"group_id={group} のグループはありません。新しく作るなら文字列の名前を渡します",
                allowed=sorted(existing),
            )
        else:
            error = _err(
                "type_mismatch",
                "group",
                "group は空でない文字列（新しいグループの名前）か、既存の group_id（整数）です",
                allowed=sorted(existing),
            )
        error.index = index
        error.extra["param"] = param
        errors.append(error)
    return errors


def check_locked(obj: Any, force: bool, *, index: int | None = None) -> FieldError | None:
    """ロック済みオブジェクトへの書き込みを弾く（`force=True` なら許す）。"""
    if force or not getattr(obj, "locked", False):
        return None
    return FieldError(
        code="locked",
        message=f"オブジェクト {obj.id} は人間がロックしています。"
        "意図的に変更するなら force=true を指定してください",
        id=obj.id,
        index=index,
    )
