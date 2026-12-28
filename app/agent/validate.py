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
from typing import Any

from app.agent import schema
from app.model.objects import MAX_WAYPOINTS, OBJECT_REGISTRY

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


def coerce(key: str, value: Any, prop: dict[str, Any]) -> tuple[Any, FieldError | None]:
    """1 プロパティの値を検証し、モデルに書ける形へ正規化する。"""
    kind = prop.get("kind", "unknown")
    nullable = bool(prop.get("nullable"))

    if value is None:
        if nullable:
            return None, None
        return None, _err("type_mismatch", key, f"{key} に null は指定できません")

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
                suggestion=_suggest(str(value), options),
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

    # 未知 kind は素通し（新しい型が独自のフィールドを持つ場合の安全弁）。
    return value, None


# --------------------------------------------------------------------------
# キー単位・オブジェクト単位の検証
# --------------------------------------------------------------------------


def check_type_name(type_name: Any) -> FieldError | None:
    if not isinstance(type_name, str) or type_name not in OBJECT_REGISTRY:
        valid = sorted(OBJECT_REGISTRY)
        return FieldError(
            code="unknown_type",
            message=f"未知のオブジェクト型 {type_name!r}。有効なのは {valid} です",
            extra={"allowed": valid, "suggestion": _suggest(str(type_name), valid)},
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


def validate_values(
    type_name: str,
    values: dict[str, Any],
    *,
    obj_id: int | None = None,
    index: int | None = None,
    current_waypoints: int = 0,
) -> tuple[dict[str, Any], list[FieldError]]:
    """`type_name` のオブジェクトに `values` を書けるか検証し、(正規化済み, エラー) を返す。

    経由点の数は 32 点まで。いまの点数（`current_waypoints`）がそれを超える線
    （接続先の削除の焼き込みで起きる）は、その点数までは書き戻せる。
    """
    waypoint_limit = max(MAX_WAYPOINTS, current_waypoints)
    keys = schema.all_keys(type_name)
    editable = {k for k, p in keys.items() if p["access"] == "edit"}
    geometry = OBJECT_REGISTRY[type_name].GEOMETRY

    coerced: dict[str, Any] = {}
    errors: list[FieldError] = []

    for key, value in values.items():
        prop = keys.get(key)
        if prop is None:
            owners = schema.types_with_key(key)
            label_key = _LINE_LABEL_KEYS.get(key)
            if "waypoints" in keys and key in _WAYPOINT_ALIASES:
                error = _err(
                    "key_not_on_type" if owners else "unknown_key",
                    key,
                    f"{type_name} に {key!r} はありません。線が通る点は waypoints に書きます",
                    allowed=sorted(editable),
                )
                errors.append(_waypoints_error(value, error, obj_id, waypoint_limit))
            elif key == "waypoints" and type_name in ("line", "arrow"):
                errors.append(
                    _line_waypoints_error(type_name, values, owners, sorted(editable), obj_id)
                )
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
                        allowed=sorted(editable),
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
                        allowed=sorted(editable),
                    )
                )
            else:
                errors.append(
                    _err(
                        "unknown_key",
                        key,
                        f"{type_name} に {key!r} というプロパティはありません",
                        allowed=sorted(editable),
                        suggestion=_suggest(key, sorted(editable)),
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
        coerced[key] = value_out

    for error in errors:
        error.index = index
        error.id = obj_id
    return coerced, errors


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
