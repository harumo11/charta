"""GEOMETRY 種別（"box"/"endpoints"/"connector"）に基づく共通の幾何計算（Qt 非依存）。

`app/ui/main_window.py` の `_align_box`/`_geom_for_delta`（従来は
`obj.type in ("line", "arrow")` の個別分岐だった）を、`BaseObject.GEOMETRY` に
基づく一般化した形にしたもの。Stage 2 で `main_window.py` 側をここへの呼び出しに
置換する（本モジュール自体はそのための下地であり、まだどこからも呼ばれない）。
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from app.model.objects import BaseObject, binding_slots, normalize_waypoints

Box = tuple[float, float, float, float]  # (x, y, w, h) 軸並行bbox


def bounding_box(obj: BaseObject) -> Box:
    """オブジェクトの軸並行 bbox を `obj.GEOMETRY` に応じて返す。

    - "endpoints"（line/arrow）: `p1`/`p2` の外接矩形。
    - "connector": `source_point`/`target_point` の外接矩形
      （connector の実際の幾何の真実源。`connector_item.py` 参照）。
    - それ以外（既定 "box"）: `x`/`y`/`width`/`height`。
    """
    kind = obj.GEOMETRY
    if kind == "endpoints":
        p1, p2 = obj.p1, obj.p2  # type: ignore[attr-defined]
        x, y = min(p1[0], p2[0]), min(p1[1], p2[1])
        w, h = abs(p2[0] - p1[0]), abs(p2[1] - p1[1])
        return (x, y, w, h)
    if kind == "connector":
        p1, p2 = obj.source_point, obj.target_point  # type: ignore[attr-defined]
        x, y = min(p1[0], p2[0]), min(p1[1], p2[1])
        w, h = abs(p2[0] - p1[0]), abs(p2[1] - p1[1])
        return (x, y, w, h)
    return (float(obj.x), float(obj.y), float(obj.width), float(obj.height))


def translate_geom(obj: BaseObject, dx: float, dy: float) -> tuple[dict[str, Any], dict[str, Any]]:
    """平行移動量 (dx, dy) を `SetGeometryCommand` 用の (old_geom, new_geom) へ変換する。

    キーは `obj.GEOMETRY` に応じて選ばれる:
    - "endpoints": `p1`/`p2`。
    - "connector": `source_point`/`target_point`（経由点があれば `waypoints` も）。
    - それ以外（既定 "box"）: `x`/`y`。
    """
    kind = obj.GEOMETRY
    if kind == "endpoints":
        p1, p2 = obj.p1, obj.p2  # type: ignore[attr-defined]
        old_geom = {"p1": list(p1), "p2": list(p2)}
        new_geom = {
            "p1": [p1[0] + dx, p1[1] + dy],
            "p2": [p2[0] + dx, p2[1] + dy],
        }
        return old_geom, new_geom
    if kind == "connector":
        sp, tp = obj.source_point, obj.target_point  # type: ignore[attr-defined]
        old_geom = {"source_point": list(sp), "target_point": list(tp)}
        new_geom = {
            "source_point": [sp[0] + dx, sp[1] + dy],
            "target_point": [tp[0] + dx, tp[1] + dy],
        }
        waypoints = normalize_waypoints(getattr(obj, "waypoints", ()))
        if waypoints:  # 空のときはキーを足さない
            old_geom["waypoints"] = waypoints
            new_geom["waypoints"] = [[x + dx, y + dy] for x, y in waypoints]
        return old_geom, new_geom
    old_geom = {"x": obj.x, "y": obj.y}
    new_geom = {"x": obj.x + dx, "y": obj.y + dy}
    return old_geom, new_geom


_SAME_DELTA = 1e-6

Delta = tuple[float, float]


def carried_waypoints(
    document: Any, deltas: Mapping[int, Delta]
) -> tuple[list[tuple[BaseObject, dict[str, Any], dict[str, Any]]], list[int]]:
    """`deltas`（id -> 平行移動量）で接続先が動くとき、経由点を運ぶコネクタを返す。

    戻り値は `(運ぶコネクタの (obj, 旧幾何, 新幾何) の列, 取り残されるコネクタの id の列)`。
    幾何の辞書は `{"waypoints": [...]}` だけ。`document` は変更しない。

    運ぶのは、経由点があり・ロックされておらず・自身が `deltas` に無く・両端の接続先が
    同じ 0 でない量だけ剛体として動くコネクタ。箱型の接続先の動きは `deltas` の値。
    line / arrow は端ごとに、接着端は接着先の動き、自由端は自分の `deltas` の値とし、
    両端が同じときだけ剛体とみなす。経由点があり、接続先のどこかが動くのに運ばれない
    コネクタは取り残しに入る（`deltas` にあるコネクタはどちらにも入らない）。
    """
    by_id = {obj.id: obj for obj in document.objects}

    def own(oid: int) -> Delta:
        dx, dy = deltas.get(oid, (0.0, 0.0))
        return (float(dx), float(dy))

    def moving(d: Delta) -> bool:
        return abs(d[0]) > _SAME_DELTA or abs(d[1]) > _SAME_DELTA

    def same(a: Delta, b: Delta) -> bool:
        return abs(a[0] - b[0]) <= _SAME_DELTA and abs(a[1] - b[1]) <= _SAME_DELTA

    def motions(obj: BaseObject, visiting: frozenset[int]) -> list[Delta]:
        """接続先 `obj` の各部の動き（箱型は 1 個、line / arrow は両端の分）。"""
        if obj.GEOMETRY == "connector":
            return [(0.0, 0.0)]
        if obj.GEOMETRY != "endpoints":
            return [own(obj.id)]
        visiting = visiting | {obj.id}
        result: list[Delta] = []
        for id_key, _anchor_key, _point_key in binding_slots(obj.type):
            bound_id = getattr(obj, id_key)
            # `line_endpoints_from_model` と同じ: 自己参照・存在しない id は自分の生の点、
            # 循環して戻った先は、その線の生の点（= その線の動き）。
            bound = None if bound_id == obj.id else by_id.get(bound_id)
            if bound is None:
                result.append(own(obj.id))
            elif bound_id in visiting:
                result.append(own(bound_id))
            else:
                result.extend(motions(bound, visiting))
        return result

    carried: list[tuple[BaseObject, dict[str, Any], dict[str, Any]]] = []
    left: list[int] = []
    for conn in document.objects:
        if conn.GEOMETRY != "connector" or conn.id in deltas:
            continue
        waypoints = normalize_waypoints(getattr(conn, "waypoints", ()))
        if not waypoints:
            continue
        ends: list[list[Delta]] = []
        for id_key, _anchor_key, _point_key in binding_slots(conn.type):
            target = by_id.get(getattr(conn, id_key))
            # 固定端は、コネクタ自身を動かさない限り動かない。
            ends.append([(0.0, 0.0)] if target is None else motions(target, frozenset()))
        every = [d for end in ends for d in end]
        if not any(moving(d) for d in every):
            continue
        first = every[0]
        if conn.locked or not all(same(d, first) for d in every):
            left.append(conn.id)
            continue
        dx, dy = first
        new_points = [[x + dx, y + dy] for x, y in waypoints]
        carried.append((conn, {"waypoints": waypoints}, {"waypoints": new_points}))
    return carried, left
