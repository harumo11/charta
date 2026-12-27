"""コネクタのアンカー計算・経路生成（アンカー再設計契約 §1、CLAUDE.md §9.3）。

Qt 非依存の純 Python 関数群。表示（`connector_item.py`）と SVG エクスポート
（`export/svg_exporter.py`）の双方から共有される「唯一の真実源」となる。

アンカーは接続先オブジェクトの**種類別集合**として表現する:
- 箱型(rect/ellipse/image/text/math/freehand): 9点
  (`tl`/`top`/`tr`/`left`/`center`/`right`/`bl`/`bottom`/`br`)。
- 直線/矢印(line/arrow): 3点 (`start`=p1 / `center`=中点 / `end`=p2)。

コネクタの端点と経路は `connector_ends` / `connector_route` が唯一の入口
（画面・SVG・ラベル・診断・端点の固定化が共有する）。両端 nearest の端点は、
既定の辺の組の経路がふさがれているときだけ障害物に依存して選び直されるので、
端点を使う側は画面と同じ障害物（`collect_obstacles`）を渡すこと。
"""

from __future__ import annotations

import math
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any

from app.graphics import boxes as bx
from app.graphics.avoid import (
    BODY_GRAZE,
    DEFAULT_PADDING,
    ROUTE_STUB_MIN,
    RouteEnd,
    RouteScore,
    build_orthogonal_route,
    collect_obstacles,
    directed_route,
    plain_shape,
)
from app.graphics.boxes import EPS, Box, Point
from app.graphics.boxes import box_center as _box_center
from app.graphics.boxes import rotate_point as _rotate_point
from app.graphics.polyline import simplify_polyline
from app.graphics.waypoints import solve_waypoint_legs
from app.model.objects import binding_slots, geometry_kind, normalize_waypoints

__all__ = [
    "Box",
    "ConnectorEnd",
    "ConnectorPath",
    "LiveEnd",
    "NEAREST_PAIR_MODE",
    "Point",
    "anchor_set_for_object",
    "anchors_for",
    "binding_reaches",
    "build_routing",
    "compute_endpoints",
    "connector_endpoints_from_model",
    "connector_ends",
    "connector_path",
    "connector_route",
    "connector_route_bounding_box",
    "detached_waypoints",
    "endpoint_direction",
    "line_endpoints_from_model",
    "model_connector_path",
    "model_connector_route",
    "nearest_anchor_name",
    "resolve_anchor",
    "resolve_connector_ends",
    "resolved_bounding_box",
    "set_reference",
]


def anchors_for(
    obj_type: str,
    box: Box | None,
    p1: Point | None,
    p2: Point | None,
    rotation: float = 0.0,
) -> dict[str, Point]:
    """`obj_type` に応じた種類別アンカー集合を返す。

    - 直線/矢印(`geometry_kind(obj_type) == "endpoints"` かつ `p1`/`p2` が両方 not None):
      `{"start": p1, "center": 中点, "end": p2}` の3点。`rotation` は無関係
      （p1/p2 は絶対座標で回転を既に反映済みのため）。
    - それ以外で `box` が not None: 箱型の9点
      (`tl`/`top`/`tr`/`left`/`center`/`right`/`bl`/`bottom`/`br`)。
      `rotation` が非0の場合、各点を box 中心まわりに `rotation` 度回転する
      （Qt の回転規約に一致: 正=時計回り、y下向き）。
    - どちらの条件も満たさない場合は空 dict。
    """
    is_endpoints = geometry_kind(obj_type) == "endpoints"
    if is_endpoints and p1 is not None and p2 is not None:
        mid: Point = ((p1[0] + p2[0]) / 2.0, (p1[1] + p2[1]) / 2.0)
        return {"start": p1, "center": mid, "end": p2}
    if box is not None and not is_endpoints:
        x, y, w, h = box
        cx, cy = _box_center(box)
        points: dict[str, Point] = {
            "tl": (x, y),
            "top": (cx, y),
            "tr": (x + w, y),
            "left": (x, cy),
            "center": (cx, cy),
            "right": (x + w, cy),
            "bl": (x, y + h),
            "bottom": (cx, y + h),
            "br": (x + w, y + h),
        }
        if rotation != 0.0:
            center: Point = (cx, cy)
            points = {name: _rotate_point(pt, center, rotation) for name, pt in points.items()}
        return points
    return {}


def anchor_set_for_object(
    obj: Any | None,
    document: Any | None = None,
    *,
    _visiting: frozenset[int] = frozenset(),
) -> dict[str, Point] | None:
    """モデルの生の値だけから種類別アンカー集合を作る（シーン不要・Qt 非依存）。

    `obj` が None なら None（未接続）。箱型は `x`/`y`/`width`/`height` と
    `rotation`、直線/矢印は `p1`/`p2` を使う。

    `document` を渡すと、直線/矢印が自分自身の端点を他オブジェクトへ接着している
    場合（項目8）、その実効端点（`line_endpoints_from_model`）からアンカー集合を
    作る。渡さない場合は従来どおりモデルの生の `p1`/`p2` をそのまま使う（後方互換）。
    `_visiting` は接着の自己参照・相互参照を検出したときの打ち切り用の内部引数
    （呼び出し側は指定しない）。打ち切った場合は生の `p1`/`p2` にフォールバックする。

    ライブのドラッグ中座標は反映しない。画面上の「今まさに動いている位置」が要る
    場面（削除直前の端点固定化）では `EditController` 側の item 参照版を使うこと。
    """
    if obj is None:
        return None
    kind = geometry_kind(obj.type)
    if kind == "connector":
        # connector は接続先になれない（`app.scene.anchor_snap.connectable_items`/
        # `ConnectorItem._hit_connectable_at` が UI 経路で既に除外している）。
        # `ConnectorObject` は x/y/width/height を持たない（既定値 0 のまま）ため、
        # ここで素通しすると「箱 (0,0,0,0)」という無意味なアンカー集合が返り、
        # 画面側 `anchor_set_for_item`（`sceneBoundingRect()` フォールバック）とは
        # 別の値になってしまう（レビュー major所見）。UI では作れない状態だが、
        # エージェント API が `p1_id`/`source_id` に connector の id を直接書ける
        # ため、モデル層でも明示的に「接続不可」を返して食い違いを構造的に防ぐ。
        return None
    if kind == "endpoints":
        if document is not None and obj.id not in _visiting:
            p1, p2 = line_endpoints_from_model(document, obj, _visiting=_visiting)
        else:
            p1 = (float(obj.p1[0]), float(obj.p1[1]))
            p2 = (float(obj.p2[0]), float(obj.p2[1]))
        return anchors_for(obj.type, None, p1, p2)
    box: Box = (float(obj.x), float(obj.y), float(obj.width), float(obj.height))
    return anchors_for(obj.type, box, None, None, float(obj.rotation))


def line_endpoints_from_model(
    document: Any, obj: Any, *, _visiting: frozenset[int] = frozenset()
) -> tuple[Point, Point]:
    """直線/矢印の実際の始点・終点をモデルだけから解く（シーン不要・Qt 非依存）。

    `obj.p1`/`p2` は接着中は更新が遅れることがあるため（表示側でしか更新されない
    キャッシュ、§9.3 の `*_point` 規約と同型）、接着先が生きている側はアンカーから
    解き直す。`connector_endpoints_from_model` と完全同型。

    `_visiting` は自己参照（弦: 両端を自分自身に接着）・相互参照（line 同士の
    接着ループ）を検出したときの打ち切り用。訪問済みの id に達したら、それ以上
    辿らずその時点のオブジェクトの生の `p1`/`p2` を使う（`anchor_set_for_object`
    のフォールバック経由）。これを怠ると再帰が無限に続き `RecursionError` になる。
    """
    visiting = _visiting | {obj.id}
    # 自己参照（p1_id/p2_id が自分自身の id）は「未接着」として扱う。`LineItem.
    # _item_for_id` は画面側で `item is self` を弾いてこれを既にやっているが、
    # ここ（モデルのみで解く経路）で同じ扱いをしないと、`_visiting` の打ち切り
    # フォールバック（自分の生の p1/p2 からアンカー集合を作る）経由で「center」
    # 等のアンカーが自分の中点を返してしまい、画面（生の p1 のまま）と食い違う
    # （レビュー minor所見）。UI からは `find_anchor_snap` が自分自身を除外する
    # ため到達しないが、エージェント API の `update_objects(p1_id=<自分の id>)`
    # は素通ししてしまうため、リゾルバ側でも明示的に無視する。
    p1_target = (
        document.object_by_id(obj.p1_id)
        if (obj.p1_id is not None and obj.p1_id != obj.id)
        else None
    )
    p2_target = (
        document.object_by_id(obj.p2_id)
        if (obj.p2_id is not None and obj.p2_id != obj.id)
        else None
    )
    src_set = anchor_set_for_object(p1_target, document, _visiting=visiting)
    tgt_set = anchor_set_for_object(p2_target, document, _visiting=visiting)
    p1_point: Point = (float(obj.p1[0]), float(obj.p1[1]))
    p2_point: Point = (float(obj.p2[0]), float(obj.p2[1]))
    return compute_endpoints(src_set, p1_point, obj.p1_anchor, tgt_set, p2_point, obj.p2_anchor)


def connector_endpoints_from_model(document: Any, conn: Any) -> tuple[Point, Point]:
    """コネクタの実際の始点・終点をモデルだけから解く（シーン不要・Qt 非依存）。

    両端 nearest の辺は画面と同じ障害物で選び直す（`model_connector_route` の両端と一致）。

    `conn.source_point`/`target_point` は接続中は更新が遅れることがあるため、
    接続先が生きている側はアンカーから解き直す（routing に応じて
    `connector_ends` が解く＝画面と同じ端点）。接続先が接着済みの line/arrow の
    場合は `document` を渡すことで、その line 自身の実効端点まで連鎖して解決する
    （項目8）。
    """
    source, target = connector_ends(
        conn, *_model_anchor_sets(document, conn), _model_obstacles(document, conn)
    )
    return (source.point, target.point)


def _model_anchor_sets(
    document: Any, conn: Any
) -> tuple[dict[str, Point] | None, dict[str, Point] | None]:
    """コネクタの両端の接続先のアンカー集合（モデルから）。"""
    src_set, tgt_set = (
        anchor_set_for_object(
            document.object_by_id(end_id) if end_id is not None else None, document
        )
        for end_id in (conn.source_id, conn.target_id)
    )
    return src_set, tgt_set


def _model_obstacles(document: Any, conn: Any) -> list[Box]:
    # 経由点つきのコネクタは障害物を見ないので、集めない。
    if conn.routing != "orthogonal" or normalize_waypoints(getattr(conn, "waypoints", ())):
        return []
    return collect_obstacles(document, conn)


def model_connector_route(document: Any, conn: Any) -> list[Point]:
    """モデルだけから解いたコネクタの経路（画面と同じ。ラベル・SVG・外接矩形が共有する）。"""
    return connector_route(
        conn, *_model_anchor_sets(document, conn), _model_obstacles(document, conn)
    )


def model_connector_path(document: Any, conn: Any) -> ConnectorPath:
    """`model_connector_route` と同じ経路を、経由点で区切った区間つきで返す。"""
    return connector_path(
        conn, *_model_anchor_sets(document, conn), _model_obstacles(document, conn)
    )


def resolved_bounding_box(document: Any, obj: Any) -> Box:
    """`bounding_box` と同じだが、接着済み line/arrow とコネクタはアンカーから端点を
    解き直し、端点 2 点の矩形を返す。

    `conn.source_point`/`target_point` や接着済み line/arrow の `p1`/`p2` は
    接続中は表示側でしか更新されないため、モデルの生の値で bbox を作ると接続先を
    動かしても変わらないように見える。外部（エージェント）へ返す bbox は
    こちらを使うこと。コネクタの経路全体が要る場合は `connector_route_bounding_box`。
    """
    from app.model.geometry import bounding_box

    geometry = getattr(obj, "GEOMETRY", "box")
    if geometry == "connector":
        return _points_box(list(connector_endpoints_from_model(document, obj)))
    if geometry == "endpoints" and (obj.p1_id is not None or obj.p2_id is not None):
        return _points_box(list(line_endpoints_from_model(document, obj)))
    return bounding_box(obj)


def connector_route_bounding_box(document: Any, conn: Any) -> Box:
    """コネクタの経路の全点の外接矩形（回り込む経路は端点の矩形の外へ出る）。"""
    return _points_box(model_connector_route(document, conn))


def _points_box(points: list[Point]) -> Box:
    xs = [p[0] for p in points]
    ys = [p[1] for p in points]
    return (min(xs), min(ys), max(xs) - min(xs), max(ys) - min(ys))


def nearest_anchor_name(anchor_set: dict[str, Point], toward: Point) -> str | None:
    """`anchor_set` のうち `toward` に最も近いアンカー名を返す。空なら `None`。"""
    if not anchor_set:
        return None
    px, py = toward
    best_name: str | None = None
    best_dist_sq = math.inf
    for name, (ax, ay) in anchor_set.items():
        # `** 2` は巨大な座標で OverflowError になる（掛け算は inf になるだけ）。
        dist_sq = (ax - px) * (ax - px) + (ay - py) * (ay - py)
        if best_name is None or dist_sq < best_dist_sq:
            best_dist_sq = dist_sq
            best_name = name
    return best_name


def set_reference(anchor_set: dict[str, Point] | None, fixed_point: Point) -> Point:
    """相手端点の参照点。

    `anchor_set` があれば `center`（無ければ集合内の任意代表点）を返し、
    無ければ `fixed_point` を返す。
    """
    if anchor_set:
        if "center" in anchor_set:
            return anchor_set["center"]
        return next(iter(anchor_set.values()))
    return fixed_point


def resolve_anchor(
    anchor_set: dict[str, Point] | None,
    fixed_point: Point,
    anchor: str,
    toward: Point,
) -> Point:
    """`anchor_set` と `anchor` 名から実座標を解決する。

    - `anchor_set` が `None`（未接続）: `fixed_point`。
    - `anchor` == "nearest": `toward` に最も近いアンカー点（集合が空なら `fixed_point`）。
    - それ以外: `anchor_set[anchor]`。無ければ `center`、無ければ最寄り、
      それも無ければ `fixed_point` へフォールバック。
    """
    if anchor_set is None:
        return fixed_point
    if anchor == "nearest":
        name = nearest_anchor_name(anchor_set, toward)
        if name is None:
            return fixed_point
        return anchor_set[name]
    if anchor in anchor_set:
        return anchor_set[anchor]
    if "center" in anchor_set:
        return anchor_set["center"]
    name = nearest_anchor_name(anchor_set, toward)
    if name is not None:
        return anchor_set[name]
    return fixed_point


# --------------------------------------------------------------------------
# コネクタの端の解決（点・名前・向き・自分の箱）
# --------------------------------------------------------------------------

#: 両端 nearest の箱型で、両方の軸にすき間がある（斜めに並んだ）ときの辺の選び方。
#: "scored"（既定）は L 字 2 組と向かい合う 2 組を障害物なしで採点して選ぶ。実際には
#: 「すき間の大きい軸の辺から出て、もう一方の軸の辺に入る L 字」になることが多い。
#: "facing" は常に向かい合う辺の組（右 → 左、下 → 上）。こちらは同じ辺の中点に
#: 行きと帰りの線が集まり、戻りの線が行きの線に重なって双方向の矢印に見える図が
#: 多かった（フローチャートの差し戻し・フィードバック・層をまたぐ線。現実的な図
#: 15 枚で、逆向きに重なる長さが 1898px → 1231px、折れの合計が 219 → 189）。
#: 木（親 1・子が横に並ぶ）では、子によって上から入るものと横から入るものが混ざる。
#: そろえたいときはアンカーを明示する（bottom → top）。値を切り替える UI は無い。
NEAREST_PAIR_MODE: str = "scored"

#: 辺のアンカー。同点のときはこの順で選ぶ。
_SIDES = ("top", "right", "bottom", "left")
_CORNERS = ("tl", "tr", "bl", "br")


@dataclass(frozen=True)
class ConnectorEnd:
    """解決済みのコネクタの端。"""

    point: Point  # 端点の座標
    anchor: str | None  # 解決後のアンカー名。未接続・アンカー集合が空なら None
    direction: Point | None  # 図形から外へ出る向き (±1,0) / (0,±1)。無い端は None
    box: Box | None  # 自分の接続先の外接矩形（回転後の AABB）。direction が None なら None
    outline: tuple[Point, ...] | None = None  # 接続先の実形状の 4 隅（box があるとき）

    @property
    def route_end(self) -> RouteEnd:
        return RouteEnd(self.direction, self.box, self.outline)


@dataclass(frozen=True)
class ConnectorPath:
    """解いたコネクタの経路。

    `legs` は経由点で区切った区間で、常に `len(waypoints) + 1` 個（経由点が無ければ
    `[points]`）。`legs[i]` は i 番目の点（0 = 始点、i = `waypoints[i - 1]`）から次の点
    までなので、`legs[i]` の途中に足す点は `waypoints` の i 番目に挿入する。
    orthogonal で飛ばした点（直前の点と同じ・終点と同じ）の区間は `[w, w]`。
    """

    points: list[Point]
    legs: list[list[Point]]


@dataclass(frozen=True)
class LiveEnd:
    """ドラッグ中の端の上書き。`anchor_set` があれば「その図形の `anchor` に
    つないだ」ものとして、無ければ `point` の固定点として解く。"""

    point: Point
    anchor_set: dict[str, Point] | None = None
    anchor: str | None = None


def _resolve_named(
    anchor_set: dict[str, Point] | None, fixed_point: Point, anchor: str, toward: Point
) -> tuple[Point, str | None]:
    """`resolve_anchor` と同じ規則で、点と解決後の名前を 1 回の解決から返す。"""
    if not anchor_set:
        return fixed_point, None
    if anchor != "nearest":
        if anchor in anchor_set:
            return anchor_set[anchor], anchor
        if "center" in anchor_set:
            return anchor_set["center"], "center"
    name = nearest_anchor_name(anchor_set, toward)
    if name is None:
        return fixed_point, None
    return anchor_set[name], name


def _is_box_set(anchor_set: dict[str, Point] | None) -> bool:
    return anchor_set is not None and all(name in anchor_set for name in _SIDES)


def _set_box(anchor_set: dict[str, Point]) -> Box:
    """箱型のアンカー集合の外接矩形（回転後の AABB）。"""
    xs = [p[0] for name, p in anchor_set.items() if name != "center"]
    ys = [p[1] for name, p in anchor_set.items() if name != "center"]
    return (min(xs), min(ys), max(xs) - min(xs), max(ys) - min(ys))


def _set_outline(anchor_set: dict[str, Point]) -> tuple[Point, ...]:
    return tuple(anchor_set[name] for name in ("tl", "tr", "br", "bl"))


def _sign(value: float) -> float:
    return 1.0 if value > 0.0 else -1.0


def _direction(anchor_set: dict[str, Point] | None, name: str | None, other: Point) -> Point | None:
    """解決後のアンカー名から「外へ出る向き」を決める（`other` は相手の端の点）。"""
    if anchor_set is None or not _is_box_set(anchor_set):
        return None
    if name not in _SIDES and name not in _CORNERS:
        return None
    px, py = anchor_set[name]
    cx, cy = anchor_set.get("center", _box_center(_set_box(anchor_set)))
    vx, vy = px - cx, py - cy
    horizontal = (_sign(vx), 0.0) if abs(vx) > EPS else None
    vertical = (0.0, _sign(vy)) if abs(vy) > EPS else None
    if horizontal is None or vertical is None:
        return horizontal or vertical
    if name in _SIDES:
        # 45 度回した箱の丸め誤差で向きが揺れないよう、ほぼ等しければ水平。
        return horizontal if abs(vx) >= abs(vy) - EPS else vertical
    tx, ty = other[0] - px, other[1] - py
    along_x = horizontal[0] * tx
    along_y = vertical[1] * ty
    return vertical if along_y > along_x else horizontal


#: 線の法線を軸へ丸めるしきい値（軸から 22.5 度以内）。
_AXIS_SNAP_COS = math.cos(math.radians(22.5))


def _line_center_direction(
    anchor_set: dict[str, Point] | None, name: str | None, other: Point
) -> Point | None:
    """line / arrow の中点につないだ端の向き = `other` 側の法線を軸へ丸めたもの。

    斜めの線（軸から 22.5 度より離れた法線）と長さ 0 の線は None。線に沿って入る
    経路（矢じりが線に寝る）を避けるための向きで、箱は持たない。
    """
    if anchor_set is None or name != "center" or _is_box_set(anchor_set):
        return None
    if "start" not in anchor_set or "end" not in anchor_set:
        return None
    (sx, sy), (ex, ey) = anchor_set["start"], anchor_set["end"]
    length = math.hypot(ex - sx, ey - sy)
    if length <= EPS:
        return None
    nx, ny = -(ey - sy) / length, (ex - sx) / length
    cx, cy = anchor_set["center"]
    dot = nx * (other[0] - cx) + ny * (other[1] - cy)
    # 相手が線の延長上（内積 0）なら x が正の方、x も 0 なら y が正の方。
    flip = dot < -EPS if abs(dot) > EPS else (nx < -EPS if abs(nx) > EPS else ny < 0.0)
    if flip:
        nx, ny = -nx, -ny
    if max(abs(nx), abs(ny)) < _AXIS_SNAP_COS:
        return None
    return (_sign(nx), 0.0) if abs(nx) > abs(ny) else (0.0, _sign(ny))


def _facing(own: Box, other: Box) -> Point:
    """箱 `own` が箱 `other` へ向けたい外向き（軸に平行な単位ベクトル）。"""
    ax, ay, aw, ah = own
    bx, by, bw, bh = other
    gap_x = max(bx - (ax + aw), ax - (bx + bw))
    gap_y = max(by - (ay + ah), ay - (by + bh))
    dcx = (bx + bw / 2.0) - (ax + aw / 2.0)
    dcy = (by + bh / 2.0) - (ay + ah / 2.0)
    if gap_x > 0.0 or gap_y > 0.0:
        horizontal = gap_x >= gap_y
    else:
        horizontal = abs(dcx) >= abs(dcy)
    if horizontal:
        return (1.0 if dcx >= 0.0 else -1.0, 0.0)
    return (0.0, 1.0 if dcy >= 0.0 else -1.0)


def _side_toward(anchor_set: dict[str, Point], u: Point) -> str:
    """4 辺のうち外向きが `u` の辺。無い／複数（回転した箱）なら内積が最大の辺。"""
    matches = [name for name in _SIDES if _direction(anchor_set, name, (0.0, 0.0)) == u]
    if len(matches) == 1:
        return matches[0]
    cx, cy = anchor_set.get("center", _box_center(_set_box(anchor_set)))

    def dot(name: str) -> float:
        px, py = anchor_set[name]
        return round((px - cx) * u[0] + (py - cy) * u[1], 6)

    return max(_SIDES, key=dot)  # 同点は _SIDES の順で先のもの


def _side_end(anchor_set: dict[str, Point], name: str) -> ConnectorEnd:
    direction = _direction(anchor_set, name, (0.0, 0.0))
    if direction is None:
        return ConnectorEnd(anchor_set[name], name, None, None)
    return ConnectorEnd(
        anchor_set[name], name, direction, _set_box(anchor_set), _set_outline(anchor_set)
    )


def _side_rank(
    source: ConnectorEnd, target: ConnectorEnd, stub: float, heads: tuple[float, float]
) -> tuple[Any, ...]:
    """辺の選択の順位（障害物なし）。"""
    _route, score = directed_route(
        source.point,
        target.point,
        [],
        source.route_end,
        target.route_end,
        stub,
        heads=heads,
    )
    return _choice_rank(score)


def _choice_rank(score: RouteScore) -> tuple[Any, ...]:
    """経路の採点を、辺の組を比べる順
    (違反, 本体の交差, 本体の貫通長, 矢じりが収まらない終端, 折れ数, 総長) に並べ替える。"""
    violations, count, depth, bends, cramped, length = score
    return (violations, count, depth, cramped, bends, length)


def _side_against(
    anchor_set: dict[str, Point],
    other: ConnectorEnd,
    *,
    nearest_is_source: bool,
    stub: float,
    heads: tuple[float, float],
) -> ConnectorEnd:
    """相手が向きを持つ明示アンカーのとき、経路の採点が最小になる辺を選ぶ。

    障害物は見ない（無関係な図形を動かしただけで接続する辺が変わらないように）。
    """
    assert other.direction is not None
    qx, qy = other.point
    reach = (qx + other.direction[0] * stub, qy + other.direction[1] * stub)
    preferred = _side_toward(anchor_set, _facing(_set_box(anchor_set), (*reach, 0.0, 0.0)))

    def rank(name: str) -> tuple[Any, ...]:
        end = _side_end(anchor_set, name)
        pair = (end, other) if nearest_is_source else (other, end)
        return (_side_rank(*pair, stub, heads), name != preferred)

    return _side_end(anchor_set, min(_SIDES, key=rank))  # 残る同点は _SIDES の順


def _nearest_pair(
    src_set: dict[str, Point],
    tgt_set: dict[str, Point],
    stub: float,
    heads: tuple[float, float],
) -> tuple[ConnectorEnd, ConnectorEnd]:
    """両端 nearest の箱型（重なっていない）の辺の組。"""
    a, b = _set_box(src_set), _set_box(tgt_set)
    facing = (
        _side_end(src_set, _side_toward(src_set, _facing(a, b))),
        _side_end(tgt_set, _side_toward(tgt_set, _facing(b, a))),
    )
    gap_x = max(b[0] - (a[0] + a[2]), a[0] - (b[0] + b[2]))
    gap_y = max(b[1] - (a[1] + a[3]), a[1] - (b[1] + b[3]))
    if NEAREST_PAIR_MODE != "scored" or gap_x <= 0.0 or gap_y <= 0.0:
        return facing
    dcx = (b[0] + b[2] / 2.0) - (a[0] + a[2] / 2.0)
    dcy = (b[1] + b[3] / 2.0) - (a[1] + a[3] / 2.0)
    major: Point = (_sign(dcx), 0.0)
    minor: Point = (0.0, _sign(dcy))
    if gap_y > gap_x:
        major, minor = minor, major

    def pair(out: Point, into: Point) -> tuple[ConnectorEnd, ConnectorEnd]:
        """始点は `out` の向きの辺、終点は進行方向 `into` を受ける辺。"""
        return (
            _side_end(src_set, _side_toward(src_set, out)),
            _side_end(tgt_set, _side_toward(tgt_set, (-into[0], -into[1]))),
        )

    elbows = [pair(major, minor), pair(minor, major)]
    # すき間の大きい軸から出る L 字が素直に引けるなら、それに決める（もう一方の L 字と
    # 総長を比べない）。総長で選ぶと、同じ 2 つの箱を結ぶ行きと帰りが同じ折れ線を選んで
    # 完全に重なり、1 本の双方向の矢印に見える。出る軸で決めれば、行きと帰りは別の L 字に
    # なり、長方形の 2 辺ずつに分かれる。
    if _NEAREST_PAIR_SHORTCUT and _plain_elbow_length(*elbows[0], stub) is not None:
        # 近道: 回転していない箱で両端の区間が stub 以上なら、採点するまでもなく
        # (違反 0, 交差 0, 収まらない終端 0, 折れ 1)。経路を解かない
        # （全コネクタの引き直しが 1.7 倍遅くなっていた）。採点と同じ結果になることは
        # `tests/test_routing_anchor_sides.py` が乱数で固定する。
        return elbows[0]
    first = _side_rank(*elbows[0], stub, heads)
    if first[:5] == (0, 0, 0.0, 0, 1):
        return elbows[0]
    pairs = [*elbows, pair(major, major), pair(minor, minor)]
    ranks = [first, *(_side_rank(*ends, stub, heads) for ends in pairs[1:])]
    return pairs[min(range(len(pairs)), key=lambda i: ranks[i])]  # 同点は先のもの


#: `_nearest_pair` の近道を使うか（テストが全採点と比べるために切り替える）。
_NEAREST_PAIR_SHORTCUT: bool = True


def _axis_aligned(end: ConnectorEnd) -> bool:
    """端の自分の形が、回転していない（AABB と同じ）四角形か。"""
    if end.box is None or end.outline is None or end.direction is None:
        return False
    x, y, w, h = end.box
    corners = {(x, y), (x + w, y), (x + w, y + h), (x, y + h)}
    return all(
        any(abs(px - cx) < 1e-9 and abs(py - cy) < 1e-9 for cx, cy in corners)
        for px, py in end.outline
    )


def _plain_elbow_length(source: ConnectorEnd, target: ConnectorEnd, stub: float) -> float | None:
    """`source` から出て 1 回だけ折れ、`target` に入る L 字の総長。

    両端の区間が向きどおりで stub 以上あり、箱が回転していないときだけ値を返す
    （それ以外は None = 採点に任せる）。斜めに離れた 2 つの箱の辺の中点どうしなので、
    この L 字は自分の箱を通らない。
    """
    if not (_axis_aligned(source) and _axis_aligned(target)):
        return None
    d1, d2 = source.direction, target.direction
    assert d1 is not None and d2 is not None
    if d1[0] * d2[0] + d1[1] * d2[1] != 0.0:
        return None
    (x1, y1), (x2, y2) = source.point, target.point
    corner = (x2, y1) if d1[0] != 0.0 else (x1, y2)
    first = (corner[0] - x1) * d1[0] + (corner[1] - y1) * d1[1]
    last = (corner[0] - x2) * d2[0] + (corner[1] - y2) * d2[1]
    if first < stub or last < stub:
        return None
    return round(first + last, 3)


def _boxes_touch(a: Box, b: Box) -> bool:
    """2 つの箱が両方の軸で離れていない（重なる・接する）。"""
    return (
        max(b[0] - (a[0] + a[2]), a[0] - (b[0] + b[2])) <= 0.0
        and max(b[1] - (a[1] + a[3]), a[1] - (b[1] + b[3])) <= 0.0
    )


def resolve_connector_ends(
    src_set: dict[str, Point] | None,
    src_point: Point,
    src_anchor: str,
    tgt_set: dict[str, Point] | None,
    tgt_point: Point,
    tgt_anchor: str,
    routing: str,
    *,
    stub: float = ROUTE_STUB_MIN,
    heads: tuple[float, float] = (0.0, 0.0),
) -> tuple[ConnectorEnd, ConnectorEnd]:
    """コネクタの両端の点・解決後の名前・向き・自分の箱を決める。

    `orthogonal` 以外は点が `compute_endpoints` と同じで、向きと箱は持たない。
    `orthogonal` で箱型につないだ `nearest` の端は、9 点ではなく相手に向いた
    辺の中点を選ぶ。ただし両端 nearest で箱が重なるときは 9 点のまま向きを持たない。
    `stub` と `heads`（始端・終端の矢じりの長さ）は辺の選択で経路を比べるときに使う。
    """
    sets = (src_set, tgt_set)
    points = (src_point, tgt_point)
    anchors = (src_anchor, tgt_anchor)
    orthogonal = routing == "orthogonal"
    picks_side = [orthogonal and anchors[i] == "nearest" and _is_box_set(sets[i]) for i in (0, 1)]
    if picks_side[0] and picks_side[1]:
        assert src_set is not None and tgt_set is not None
        if _boxes_touch(_set_box(src_set), _set_box(tgt_set)):
            source, target = (
                ConnectorEnd(*_resolve_named(sets[i], points[i], anchors[i], toward), None, None)
                for i, toward in (
                    (0, set_reference(tgt_set, tgt_point)),
                    (1, set_reference(src_set, src_point)),
                )
            )
            return (source, target)
        return _nearest_pair(src_set, tgt_set, stub, heads)

    # 明示アンカー・line/arrow・固定点の端を先に解く（辺を選ぶ端に依存しない）。
    resolved: list[tuple[Point, str | None]] = [(points[0], None), (points[1], None)]
    for i in (0, 1):
        if not picks_side[i]:
            toward = set_reference(sets[1 - i], points[1 - i])
            resolved[i] = _resolve_named(sets[i], points[i], anchors[i], toward)

    ends: list[ConnectorEnd | None] = [None, None]
    for i in (0, 1):
        if picks_side[i]:
            continue
        point, name = resolved[i]
        direction: Point | None = None
        box: Box | None = None
        outline: tuple[Point, ...] | None = None
        if orthogonal:
            other_set = sets[1 - i]
            if picks_side[1 - i]:
                assert other_set is not None
                other = set_reference(other_set, points[1 - i])
            else:
                other = resolved[1 - i][0]
            anchor_set = sets[i]
            direction = _direction(anchor_set, name, other)
            if direction is None:
                direction = _line_center_direction(anchor_set, name, other)
            elif anchor_set is not None:
                box, outline = _set_box(anchor_set), _set_outline(anchor_set)
        ends[i] = ConnectorEnd(point, name, direction, box, outline)

    for i in (0, 1):
        if not picks_side[i]:
            continue
        anchor_set = sets[i]
        fixed = ends[1 - i]
        assert anchor_set is not None and fixed is not None
        if fixed.direction is None:
            u = _facing(_set_box(anchor_set), (*fixed.point, 0.0, 0.0))
            ends[i] = _side_end(anchor_set, _side_toward(anchor_set, u))
        else:
            ends[i] = _side_against(
                anchor_set, fixed, nearest_is_source=i == 0, stub=stub, heads=heads
            )

    source, target = ends
    assert source is not None and target is not None
    return (source, target)


def _other_pairs(
    src_set: dict[str, Point], tgt_set: dict[str, Point]
) -> list[tuple[ConnectorEnd, ConnectorEnd]]:
    """既定の組がふさがれたときの選び直しの候補（既定の組と重複してよい）。

    片方の軸にしかすき間が無ければ同じ側の組 2 つ、両方の軸にすき間があれば
    L 字 2 組と向かい合う 2 組（すき間の大きい軸が先）。
    """
    a, b = _set_box(src_set), _set_box(tgt_set)
    gap_x = max(b[0] - (a[0] + a[2]), a[0] - (b[0] + b[2]))
    gap_y = max(b[1] - (a[1] + a[3]), a[1] - (b[1] + b[3]))

    def pair(out: Point, into: Point) -> tuple[ConnectorEnd, ConnectorEnd]:
        return (
            _side_end(src_set, _side_toward(src_set, out)),
            _side_end(tgt_set, _side_toward(tgt_set, into)),
        )

    if gap_x <= 0.0 or gap_y <= 0.0:
        sides = ((0.0, -1.0), (0.0, 1.0)) if gap_x > 0.0 else ((-1.0, 0.0), (1.0, 0.0))
        return [pair(u, u) for u in sides]
    major: Point = (_sign((b[0] + b[2] / 2.0) - (a[0] + a[2] / 2.0)), 0.0)
    minor: Point = (0.0, _sign((b[1] + b[3] / 2.0) - (a[1] + a[3] / 2.0)))
    if gap_y > gap_x:
        major, minor = minor, major

    def back(u: Point) -> Point:
        return (-u[0], -u[1])

    return [
        pair(major, back(minor)),
        pair(minor, back(major)),
        pair(major, back(major)),
        pair(minor, back(minor)),
    ]


def _min_bends(source: ConnectorEnd, target: ConnectorEnd) -> int:
    """この組の経路が必ず持つ折れ数の下限（解かずに分かる分。分からなければ 0）。"""
    if not (_axis_aligned(source) and _axis_aligned(target)):
        return 0
    d1, d2 = source.direction, target.direction
    assert d1 is not None and d2 is not None
    dot = d1[0] * d2[0] + d1[1] * d2[1]
    if dot == 0.0:
        return 1
    if dot > 0.0:
        return 2
    across = 1 if d1[0] != 0.0 else 0
    return 0 if abs(source.point[across] - target.point[across]) < EPS else 2


def _reselect_pair(
    default: tuple[ConnectorEnd, ConnectorEnd],
    src_set: dict[str, Point],
    tgt_set: dict[str, Point],
    obstacles: list[Box],
    stub: float,
    heads: tuple[float, float],
) -> tuple[ConnectorEnd, ConnectorEnd, list[Point] | None]:
    """両端 nearest の組を、既定の組の経路がふさがれているときだけ障害物つきで選び直す。

    「ふさがれている」= 本体を通る、または障害物なしで同じ組を解くより折れが多い。
    解いた経路も返す（呼び出し側が解き直さないため。解いていなければ None）。
    """
    source, target = default
    if source.direction is None or target.direction is None:
        return (source, target, None)
    # 障害物が無ければ、回転していない箱の既定の組はふさがれようがない。
    attached = getattr(obstacles, "attached", [])
    if not obstacles and not attached and _axis_aligned(source) and _axis_aligned(target):
        return (source, target, None)

    def solve(
        pair: tuple[ConnectorEnd, ConnectorEnd], boxes: list[Box]
    ) -> tuple[list[Point], RouteScore]:
        return directed_route(
            pair[0].point,
            pair[1].point,
            boxes,
            pair[0].route_end,
            pair[1].route_end,
            stub,
            heads=heads,
        )

    route, score = solve(default, obstacles)
    crossed, bends = score[1], score[3]
    blocked = crossed > 0 or (
        bends > _min_bends(source, target) and bends > solve(default, [])[1][3]
    )
    if not blocked:
        return (source, target, route)
    # 別の組に替えるのは、その組の「障害物なしの素直な形」（L 字・コの字・中点で折れる形）が
    # どの図形の本体にも当たらないときだけ。候補を障害物つきで解いて採点で比べると、
    # (1) 層の枠のようにどの経路でも横切るしかない図形があるとき、交差 0 の大回り
    #     （図の外周を回る 1400px の線）が勝ってしまう、(2) ふさがれたコネクタごとに
    #     経路を 4 回解くので全体の引き直しが 2.8 倍遅くなる、の 2 つが起きた。
    bodies = _bodies(obstacles, source.point, target.point)
    captions = [bx.inflate(box, BODY_GRAZE - DEFAULT_PADDING) for box in attached]
    best: tuple[tuple[int, float], tuple[ConnectorEnd, ConnectorEnd]] | None = None
    seen = {(source.anchor, target.anchor)}
    for pair in _other_pairs(src_set, tgt_set):
        names = (pair[0].anchor, pair[1].anchor)
        if names in seen:
            continue
        seen.add(names)
        plain = _plain_route(pair[0], pair[1], stub)
        if plain is None or not _clear(plain, bodies, captions):
            continue
        length = sum(
            abs(q[0] - p[0]) + abs(q[1] - p[1]) for p, q in zip(plain, plain[1:], strict=False)
        )
        key = (len(plain) - 2, round(length, 3))  # 折れの少ない形、次に短い形
        if best is None or key < best[0]:  # 同点は先の候補
            best = (key, pair)
    if best is None:
        # 素直な形がどれも当たる（キャプション付きの行など）: 同じ側の組は、stub の
        # 高さより外を回れば通れることがあるので、障害物つきで解く。
        found: tuple[float, tuple[ConnectorEnd, ConnectorEnd], list[Point]] | None = None
        for pair in _other_pairs(src_set, tgt_set):
            if pair[0].direction != pair[1].direction:
                continue  # 同じ側の組だけ（最大 2 組）
            pair_route, pair_score = solve(pair, obstacles)
            if pair_score[1] == 0 and pair_score[3] == 2:
                if found is None or pair_score[5] < found[0]:  # 同点は先の候補
                    found = (pair_score[5], pair, pair_route)
        if found is None:
            return (source, target, route)
        return (*found[1], found[2])
    other_route, other_score = solve(best[1], obstacles)
    if other_score[1] > 0 or _choice_rank(other_score) >= _choice_rank(score):
        return (source, target, route)
    return (*best[1], other_route)


def _bodies(obstacles: list[Box], p1: Point, p2: Point) -> list[Box]:
    """経路の採点と同じ太らせ方の障害物の本体（端点を含むもの＝枠は除く）。"""
    bodies: list[Box] = []
    for box in obstacles:
        body = bx.inflate(box, -DEFAULT_PADDING)
        if body[2] <= 0.0 or body[3] <= 0.0:
            continue
        if bx.point_in_box(p1, body) or bx.point_in_box(p2, body):
            continue
        bodies.append(bx.inflate(body, BODY_GRAZE))
    return bodies


def _clear(points: list[Point], bodies: list[Box], captions: list[Box]) -> bool:
    """軸平行の経路 `points` が、どの本体の内側も通らないか。

    `captions`（接した text の本体）は、始点のそばのものを最初の区間で、終点のそばの
    ものを最後の区間で見逃す（`avoid._forgive_ends` と同じ規則）。
    """
    xs = [p[0] for p in points]
    ys = [p[1] for p in points]
    left, right, top, bottom = min(xs), max(xs), min(ys), max(ys)
    last = len(points) - 2
    for i, body in enumerate([*bodies, *captions]):
        if body[0] >= right or body[0] + body[2] <= left:
            continue
        if body[1] >= bottom or body[1] + body[3] <= top:
            continue
        caption = i >= len(bodies)
        skip_first = caption and _point_beside(points[0], body)
        skip_last = caption and _point_beside(points[-1], body)
        for k, (p, q) in enumerate(zip(points, points[1:], strict=False)):
            if (k == 0 and skip_first) or (k == last and skip_last):
                continue
            if bx.segment_intersects_box(p, q, body):
                return False
    return True


def _point_beside(point: Point, box: Box) -> bool:
    """`point` が箱から `DEFAULT_PADDING` 以内にあるか（その端に接したキャプション）。"""
    gap_x = max(box[0] - point[0], point[0] - (box[0] + box[2]), 0.0)
    gap_y = max(box[1] - point[1], point[1] - (box[1] + box[3]), 0.0)
    return max(gap_x, gap_y) <= DEFAULT_PADDING + EPS


def _plain_route(source: ConnectorEnd, target: ConnectorEnd, stub: float) -> list[Point] | None:
    """この組の「障害物なしの素直な形」（`plain_shape`）。回転していない箱の辺どうしだけ。"""
    if not (_axis_aligned(source) and _axis_aligned(target)):
        return None
    d1, d2 = source.direction, target.direction
    assert d1 is not None and d2 is not None
    return plain_shape(source.point, d1, target.point, d2, stub)


def _connector_stub(conn: Any) -> float:
    """矢じりが最後の直線区間に収まる長さ。"""
    return max(ROUTE_STUB_MIN, float(conn.arrow_size) + float(conn.stroke_width))


def _connector_heads(conn: Any) -> tuple[float, float]:
    """始端・終端の矢じりの長さ（矢じりが無ければ 0）。"""
    length = float(conn.arrow_size) + float(conn.stroke_width)
    return (
        length if getattr(conn, "arrow_start", "none") != "none" else 0.0,
        length if getattr(conn, "arrow_end", "triangle") != "none" else 0.0,
    )


def connector_ends(
    conn: Any,
    src_set: dict[str, Point] | None,
    tgt_set: dict[str, Point] | None,
    obstacles: list[Box] | None = None,
    *,
    live_source: LiveEnd | None = None,
    live_target: LiveEnd | None = None,
    live_waypoints: Sequence[Point] | None = None,
) -> tuple[ConnectorEnd, ConnectorEnd]:
    """`conn` の両端を解く。`live_*` を渡した端はモデルの接続の代わりにそれを使う。

    `obstacles`（`collect_obstacles` の戻り値）を渡すと、両端 nearest の辺の組が
    ふさがれているときに選び直す（画面と同じ端点になる）。None なら選び直さない。
    `live_waypoints` は `connector_path` と同じ。
    """
    source, target, _path = _solve_ends(
        conn, src_set, tgt_set, obstacles, live_source, live_target, live_waypoints
    )
    return (source, target)


def _solve_ends(
    conn: Any,
    src_set: dict[str, Point] | None,
    tgt_set: dict[str, Point] | None,
    obstacles: list[Box] | None,
    live_source: LiveEnd | None,
    live_target: LiveEnd | None,
    live_waypoints: Sequence[Point] | None,
) -> tuple[ConnectorEnd, ConnectorEnd, ConnectorPath | None]:
    """両端と、端を決める過程で解けた経路（解いていなければ None）。"""

    def side(
        anchor_set: dict[str, Point] | None,
        point: Point,
        anchor: str,
        live: LiveEnd | None,
    ) -> tuple[dict[str, Point] | None, Point, str]:
        if live is None:
            return anchor_set, (float(point[0]), float(point[1])), anchor
        return live.anchor_set, live.point, live.anchor or "center"

    src = side(src_set, conn.source_point, conn.source_anchor, live_source)
    tgt = side(tgt_set, conn.target_point, conn.target_anchor, live_target)
    stub, heads = _connector_stub(conn), _connector_heads(conn)
    raw = getattr(conn, "waypoints", ()) if live_waypoints is None else live_waypoints
    waypoints = [(x, y) for x, y in normalize_waypoints(raw)]
    if waypoints:
        # 経由点つきは端を 1 つずつ解く（両端 nearest の組の選択・選び直しは通さない）。
        return _solve_through(src, tgt, waypoints, conn.routing, stub, heads)
    source, target = resolve_connector_ends(*src, *tgt, conn.routing, stub=stub, heads=heads)
    if (
        obstacles is None
        or conn.routing != "orthogonal"
        or not all(end[2] == "nearest" and _is_box_set(end[0]) for end in (src, tgt))
    ):
        return (source, target, None)
    src_box_set, tgt_box_set = src[0], tgt[0]
    assert src_box_set is not None and tgt_box_set is not None
    if _boxes_touch(_set_box(src_box_set), _set_box(tgt_box_set)):
        return (source, target, None)
    source, target, route = _reselect_pair(
        (source, target), src_box_set, tgt_box_set, obstacles, stub, heads
    )
    return (source, target, None if route is None else ConnectorPath(route, [list(route)]))


def _solve_through(
    src: tuple[dict[str, Point] | None, Point, str],
    tgt: tuple[dict[str, Point] | None, Point, str],
    waypoints: list[Point],
    routing: str,
    stub: float,
    heads: tuple[float, float],
) -> tuple[ConnectorEnd, ConnectorEnd, ConnectorPath]:
    """経由点つきの両端と経路。各端の「相手」は隣の経由点。"""
    first, last = waypoints[0], waypoints[-1]
    source = resolve_connector_ends(*src, None, first, "center", routing, stub=stub, heads=heads)[0]
    target = resolve_connector_ends(None, last, "center", *tgt, routing, stub=stub, heads=heads)[1]
    if routing == "straight":
        points = [source.point, *waypoints, target.point]
        legs = [[p, q] for p, q in zip(points, points[1:], strict=False)]
        return (source, target, ConnectorPath(points, legs))
    if routing != "orthogonal":
        raise ValueError(f"unknown routing: {routing!r}")
    source, target, legs = solve_waypoint_legs(
        _end_choices(source, src[0], src[2], first),
        waypoints,
        _end_choices(target, tgt[0], tgt[2], last),
        stub,
        heads,
    )
    # 区間の継ぎ目の重複と直進の中間点を除く（折り返しの頂点は残る）。
    # 飛ばした経由点の区間 [w, w] は連結に入れない（端点のすぐそばの w が重複点になる）。
    points = simplify_polyline([p for leg in legs if any(q != leg[0] for q in leg) for p in leg])
    if len(points) < 2:
        points = [source.point, target.point]
    points[0], points[-1] = source.point, target.point
    return (source, target, ConnectorPath(points, legs))


def _end_choices(
    default: ConnectorEnd, anchor_set: dict[str, Point] | None, anchor: str, toward: Point
) -> list[ConnectorEnd]:
    """経由点つきの端の候補（先頭が既定）。

    箱型の nearest は、隣の経由点 `toward` が箱の外にある側の辺（最大 2 つ）も候補に
    して、経路の採点で選ぶ。`toward` と同じ座標の辺は入れない。
    """
    if anchor != "nearest" or anchor_set is None or not _is_box_set(anchor_set):
        return [default]
    x, y, w, h = _set_box(anchor_set)
    outward: list[Point] = []
    if toward[0] > x + w:
        outward.append((1.0, 0.0))
    if toward[0] < x:
        outward.append((-1.0, 0.0))
    if toward[1] > y + h:
        outward.append((0.0, 1.0))
    if toward[1] < y:
        outward.append((0.0, -1.0))
    names = dict.fromkeys(_side_toward(anchor_set, u) for u in outward)
    others = [_side_end(anchor_set, name) for name in names if name != default.anchor]
    return [default, *(end for end in others if math.dist(end.point, toward) >= EPS)]


def connector_path(
    conn: Any,
    src_set: dict[str, Point] | None,
    tgt_set: dict[str, Point] | None,
    obstacles: list[Box],
    *,
    live_source: LiveEnd | None = None,
    live_target: LiveEnd | None = None,
    live_waypoints: Sequence[Point] | None = None,
) -> ConnectorPath:
    """端の解決 → stub の決定 → 経路、を 1 か所で行う。

    `live_waypoints`: None ならモデルの `conn.waypoints`、`[]` なら経由点なしで解く。
    経由点があるときは `obstacles` を見ない。必ず 2 点以上を返す。
    """
    source, target, path = _solve_ends(
        conn, src_set, tgt_set, obstacles, live_source, live_target, live_waypoints
    )
    if path is not None:
        return path
    if conn.routing == "straight":
        points = [source.point, target.point]
    elif conn.routing == "orthogonal":
        points = build_orthogonal_route(
            source.point,
            target.point,
            obstacles,
            start=source.route_end,
            end=target.route_end,
            stub=_connector_stub(conn),
            heads=_connector_heads(conn),
        )
    else:
        raise ValueError(f"unknown routing: {conn.routing!r}")
    return ConnectorPath(points, [list(points)])


def connector_route(
    conn: Any,
    src_set: dict[str, Point] | None,
    tgt_set: dict[str, Point] | None,
    obstacles: list[Box],
    *,
    live_source: LiveEnd | None = None,
    live_target: LiveEnd | None = None,
    live_waypoints: Sequence[Point] | None = None,
) -> list[Point]:
    """`connector_path(...).points`。"""
    return connector_path(
        conn,
        src_set,
        tgt_set,
        obstacles,
        live_source=live_source,
        live_target=live_target,
        live_waypoints=live_waypoints,
    ).points


def detached_waypoints(
    path: ConnectorPath,
    waypoints: Sequence[Point],
    *,
    source: bool,
    target: bool,
    solve: Callable[[list[Point]], list[Point]] | None = None,
) -> list[list[float]]:
    """端が固定点に変わる（接続先の削除・片側だけの複製）ときの新しい経由点。

    固定点は向きを持たないので、`source` / `target` で指定した端の区間の折れ点を経由点
    として焼き込んで形を保つ。`path` は変わる前の経路。経由点が無いコネクタは `[]`
    （焼き込まない）。戻り値は常に新しいリスト。

    `solve` は「端を固定した後の状態を、渡した経由点で解いた経路」を返す関数。渡すと、
    端の区間の分だけでは経路の点列が `path.points` から変わる場合に、全区間の折れ点を
    焼き込む（`MAX_WAYPOINTS` を超えても切らない）。
    """
    points = normalize_waypoints(waypoints)
    if not points:
        return []
    # 端の区間 = 退化していない最初 / 最後の区間。
    real = [i for i, leg in enumerate(path.legs) if any(p != leg[0] for p in leg)]
    if not real:
        return points
    chosen = {index for index, wanted in ((real[0], source), (real[-1], target)) if wanted}

    def bake(legs: set[int]) -> list[list[float]]:
        baked = list(points)
        for index in sorted(legs, reverse=True):  # 後ろから挿入すれば前の番号はずれない
            baked[index:index] = [[float(x), float(y)] for x, y in path.legs[index][1:-1]]
        return baked

    result = bake(chosen)
    if solve is None or not chosen or _same_points(solve([(x, y) for x, y in result]), path.points):
        return result
    return bake(set(range(len(path.legs))))


def _same_points(a: list[Point], b: list[Point]) -> bool:
    return len(a) == len(b) and all(math.dist(p, q) < 1e-6 for p, q in zip(a, b, strict=True))


def build_routing(
    p1: Point, p2: Point, routing: str, obstacles: list[Box] | None = None
) -> list[Point]:
    """`p1`->`p2` の経路点列を返す。

    - straight: [p1, p2]。`obstacles` は無視する（直線は直線であるべきなので）。
    - orthogonal: 直角折れ線。`obstacles` を渡すと**間にある図形を避ける**
      （`app/graphics/avoid.py`）。障害物が素の肘曲がりを塞いでいなければ
      従来と同一の点列を返すので、単純な図の見た目は変わらない。
      渡さなければ従来どおり中点で 1 回折れるだけ。

    `obstacles` は省略可なので、既存の呼び出しはそのまま動く。
    """
    if routing == "straight":
        return [p1, p2]
    if routing == "orthogonal":
        return build_orthogonal_route(p1, p2, obstacles or [])
    raise ValueError(f"unknown routing: {routing!r}")


def endpoint_direction(points: list[Point]) -> Point:
    """末端セグメント `points[-2] -> points[-1]` の単位ベクトル。長さ0は (1,0)。"""
    if len(points) < 2:
        return (1.0, 0.0)
    p_from = points[-2]
    p_to = points[-1]
    dx = p_to[0] - p_from[0]
    dy = p_to[1] - p_from[1]
    length = math.hypot(dx, dy)
    if length == 0.0:
        return (1.0, 0.0)
    return (dx / length, dy / length)


def compute_endpoints(
    src_set: dict[str, Point] | None,
    src_point: Point,
    src_anchor: str,
    tgt_set: dict[str, Point] | None,
    tgt_point: Point,
    tgt_anchor: str,
) -> tuple[Point, Point]:
    """接続先のアンカー集合（無ければ固定点）から始点・終点を解く。

    `src_set`/`tgt_set` が `None` の場合はそのまま `src_point`/`tgt_point` を使う側の
    フォールバックを含め、`resolve_anchor` に委譲する。「相手の参照点」（相手の
    `center`、無ければ相手の固定点）を `toward` として渡す。
    """
    src_ref: Point = set_reference(tgt_set, tgt_point)
    tgt_ref: Point = set_reference(src_set, src_point)

    p1 = resolve_anchor(src_set, src_point, src_anchor, src_ref)
    p2 = resolve_anchor(tgt_set, tgt_point, tgt_anchor, tgt_ref)
    return (p1, p2)


def binding_reaches(document: Any, start_id: int, target_id: int) -> bool:
    """`target_id` から接着チェーンを辿って `start_id` に到達できるか（循環検出）。

    line は connector と違い自分自身も接着先になり得るため（弦・line 同士の
    接着）、`start_id` を `target_id` へ新たに接着する**前**にこれを呼んで
    True が返ったら接着を諦めること（B-2/B-3 レビュー major所見）。到達すると
    循環になり、画面側の信号カスケードは不動点に収束するが、モデルのみで解く
    リゾルバ（`line_endpoints_from_model`・SVG・エージェント API）は `_visiting`
    打ち切りで生キャッシュにフォールバックするため、両者が構造的に食い違い続ける
    （§8 の画面/出力パリティが恒久的に崩れる）。

    `target_id == start_id`（直接の自己参照）も True を返す。`visited` で
    無限ループを防ぐため、既に訪れた id は再訪しない。
    """
    visited: set[int] = set()
    stack = [target_id]
    while stack:
        current = stack.pop()
        if current == start_id:
            return True
        if current in visited:
            continue
        visited.add(current)
        obj = document.object_by_id(current)
        if obj is None:
            continue
        for id_key, _anchor_key, _point_key in binding_slots(obj.type):
            next_id = getattr(obj, id_key)
            if next_id is not None:
                stack.append(next_id)
    return False
