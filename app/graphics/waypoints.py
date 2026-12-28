"""経由点つきの orthogonal コネクタの経路（Qt 非依存の純関数）。

経由点で区切った区間ごとに直角折れ線の候補を列挙し、全区間をまとめて動的計画法で
選ぶ（区間ごとに貪欲に決めると、最後の区間の入り方で詰む）。**障害物は見ない**
（置いた線が、無関係な図形を動かしても変わらないように）。避けるのは自分の接続先
の中を通ることだけ。

端の解決と入口は `app.graphics.routing.connector_path`。
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from typing import TYPE_CHECKING, Any

import numpy as np

from app.graphics import avoid as av
from app.graphics import boxes as bx
from app.graphics.boxes import EPS, Box, Point

if TYPE_CHECKING:  # routing がこのモジュールを import するので、型だけ参照する
    from app.graphics.routing import ConnectorEnd

__all__ = ["solve_waypoint_legs"]

#: 経由点での折り返しは、手前か先の直線がこの長さ未満なら向きの違反に数えない（見えない
#: 大きさ。数えると、接続先が 1px 未満ずれただけで線が離れた所を回る経路へ跳ぶ）。
HAIR_LENGTH = 1.0

#: 経由点に着いた所の状態: (向き, いまの直線の長さ（HAIR_LENGTH で頭打ち）,
#: 短いので数えていない折り返しがあるか)。直線が区間をまたいで HAIR_LENGTH 以上に
#: 伸びたら、その折り返しを数える。
_Tail = tuple[Point | None, float, bool]

#: 状態ごとの (採点, ここまでの区間, 各区間が使った端の番号)。
_States = dict[_Tail, tuple[tuple[Any, ...], tuple[list[Point], ...], tuple[int, ...]]]


def solve_waypoint_legs(
    starts: Sequence[ConnectorEnd],
    waypoints: Sequence[Point],
    stops: Sequence[ConnectorEnd],
    stub: float,
    heads: tuple[float, float],
) -> tuple[ConnectorEnd, ConnectorEnd, list[list[Point]]]:
    """(選んだ始端, 選んだ終端, 区間の点列)。区間は必ず `len(waypoints) + 1` 個。

    `starts` / `stops` は端の候補で先頭が既定（2 個以上は nearest の辺を選ぶとき）。
    直前の点と同じ経由点と、終点と同じ末尾の経由点は飛ばし、その区間は `[w, w]`。
    向きの無い端（center・固定点など）では、端から `HAIR_LENGTH` 未満の経由点も
    同じ点とみなして飛ばす（その区間は端の点 `[p, p]`）。例外を投げない。
    """
    source, target = starts[0], stops[0]
    used, final = _used(waypoints, source, target)
    if used:
        source, target, solved = _solve(starts, [waypoints[i] for i in used], stops, stub, heads)
    else:
        solved = [
            av.build_orthogonal_route(
                source.point,
                target.point,
                [],
                start=source.route_end,
                end=target.route_end,
                stub=stub,
                heads=heads,
            )
        ]

    legs = [[w, w] for w in waypoints]
    legs.append([target.point, target.point])
    # 始端のそばで飛ばした点の区間は、始端そのものに置く（経路の上。画面のハンドルは区間の
    # 端を経路の頂点として読むので、1px 未満ずれた点を置くと最初の直線が斜めに見える）。
    for index in range(min(used[0] if used else final, final)):
        legs[index] = [source.point, source.point]
    for index, leg in zip(used, solved, strict=False):
        legs[index] = leg
    legs[final] = solved[-1]
    for index in range(final + 1, len(legs)):
        legs[index] = [target.point, target.point]
    return (source, target, legs)


def _used(
    waypoints: Sequence[Point], source: ConnectorEnd, target: ConnectorEnd
) -> tuple[list[int], int]:
    """(経路が通る経由点の番号, 終点への区間を置く番号)。"""
    # 向きの無い端のすぐそばの点を通ると、1px 未満の区間が矢じりの向きを決めてしまう。
    near_source = HAIR_LENGTH if source.direction is None else EPS
    near_target = HAIR_LENGTH if target.direction is None else EPS
    used: list[int] = []
    last, near = source.point, near_source
    for index, point in enumerate(waypoints):
        if math.dist(point, last) >= near:
            used.append(index)
            last, near = point, EPS
    final = len(waypoints)
    while used and math.dist(waypoints[used[-1]], target.point) < near_target:
        final = used.pop()
    # 終点への区間は、最後に使った点と重ならない次の点の所に置く（無ければ末尾の区間）。
    return (used, final)


def _solve(
    starts: Sequence[ConnectorEnd],
    mids: Sequence[Point],
    stops: Sequence[ConnectorEnd],
    stub: float,
    heads: tuple[float, float],
) -> tuple[ConnectorEnd, ConnectorEnd, list[list[Point]]]:
    """`mids`（1 点以上。隣どうし・端と重ならない）を順に通る区間を選ぶ。

    採点は区間の加算の辞書式で、小さいほど良い:
    (向きの違反 + 経由点での折り返し（手前か先が HAIR_LENGTH 未満なら数えない）,
    自分の接続先を通る回数, その貫通長,
    矢じりが収まらない端の数, 折れ数, 総長 + 短い端の加点, 新しく作った座標の数,
    経由点で曲がる数, nearest で既定でない辺の数, 自分の箱の余白を通る長さ)
    """
    ends = (starts[0], stops[0])
    own = [bx.normalized(e.box) for e in ends if e.direction and e.box is not None]
    polygons: list[np.ndarray] = []
    for end in ends:
        polygon = av._own_polygon(end.route_end)
        if polygon is None:
            continue
        edges = av._inward_edges(polygon)
        # 経由点を中に含む接続先は「通る」と数えない（通るのが指定どおり）。
        if any((edges[:, :2] @ np.array(w) - edges[:, 2] > EPS).all() for w in mids):
            continue
        polygons.append(edges)

    # 区間の行: (経路, 端の番号, 向きの違反, 矢じりが収まらない数, 総長 + 短い端の加点)
    def row(
        a: Point,
        b: Point,
        d1: Point | None,
        d2: Point | None,
        head1: float,
        head2: float,
        choice: int,
    ) -> list[tuple[list[Point], int, int, int, float]]:
        need1, need2 = _need(a, d1, b, stub), _need(b, d2, a, stub)
        entries = []
        for path in _candidates(a, b, d1, d2, need1, need2, own):
            first, last = math.dist(path[0], path[1]), math.dist(path[-2], path[-1])
            # 向きの無い端は、区間の両端の離れより長くは要らない（行き過ぎて戻らない）。
            reach = max(abs(a[0] - b[0]), abs(a[1] - b[1]))
            cramped = (first < min(head1, need1 if d1 else reach) - EPS) + (
                last < min(head2, need2 if d2 else reach) - EPS
            )
            short = (d1 is not None and first < need1 - EPS) + (
                d2 is not None and last < need2 - EPS
            )
            length = av._length(path) + av.SHORT_END_PENALTY * short
            entries.append((path, choice, av._violations(path, d1, d2), cramped, length))
        return entries

    rows = [
        [
            entry
            for k, end in enumerate(starts)
            for entry in row(end.point, mids[0], end.direction, None, heads[0], 0.0, k)
        ]
    ]
    rows += [row(a, b, None, None, 0.0, 0.0, 0) for a, b in zip(mids, mids[1:], strict=False)]
    rows.append(
        [
            entry
            for k, end in enumerate(stops)
            for entry in row(mids[-1], end.point, None, end.direction, 0.0, heads[1], k)
        ]
    )

    paths = [entry[0] for entries in rows for entry in entries]
    if polygons or own:
        margins = av._bounds([bx.inflate(box, av.DEFAULT_PADDING) for box in own])
        hits = av._path_hits(paths, av._bounds([]), margins, polygons, av._bounds([]))
    else:
        hits = [(0, 0.0, 0.0)] * len(paths)

    remaining = iter(hits)
    states: _States = {(None, 0.0, False): ((0,) * 10, (), ())}
    for entries in rows:
        reached: _States = {}
        for path, choice, violations, cramped, length in entries:
            count, depth, margin = next(remaining)
            leaving = _direction(path[0], path[1])
            arriving = _direction(path[-2], path[-1])
            first, last = math.dist(path[0], path[1]), math.dist(path[-2], path[-1])
            invented = _invented(path)
            for tail, (total, chosen, choices) in states.items():
                heading = tail[0]
                dot = 1.0 if heading is None else heading[0] * leaving[0] + heading[1] * leaving[1]
                turn = int(dot == 0.0)
                reversal, run, hidden = _join(tail, dot, first)
                if len(path) > 2:  # 区間の中で曲がったので、直線は最後の区間だけ
                    run, hidden = min(last, HAIR_LENGTH), False
                step = (
                    violations + reversal,
                    count,
                    depth,
                    cramped,
                    len(path) - 2 + turn,
                    length,
                    invented,
                    turn,
                    int(choice > 0),
                    margin,
                )
                score = tuple(round(x + y, 3) for x, y in zip(total, step, strict=True))
                key = (arriving, run, hidden)
                if key not in reached or score < reached[key][0]:
                    reached[key] = (score, (*chosen, path), (*choices, choice))
        states = reached
    _score, legs, choices = min(states.values(), key=lambda state: state[0])  # 同点は先のもの
    return (starts[choices[0]], stops[choices[-1]], list(legs))


def _join(tail: _Tail, dot: float, first: float) -> tuple[int, float, bool]:
    """`tail` の先に長さ `first` の区間をつなぐ: (数える折り返し, 直線の長さ, 数え残し)。

    `dot` は `tail` の向きと区間の向きの内積。
    """
    heading, run, hidden = tail
    if heading is None or dot == 0.0:
        return (0, min(first, HAIR_LENGTH), False)
    if dot < 0.0:  # 折り返し
        counted = run >= HAIR_LENGTH and first >= HAIR_LENGTH
        return (int(counted), min(first, HAIR_LENGTH), run >= HAIR_LENGTH > first)
    run = min(run + first, HAIR_LENGTH)
    counted = hidden and run >= HAIR_LENGTH
    return (int(counted), run, hidden and not counted)


def _direction(a: Point, b: Point) -> Point:
    """軸平行の線分 a→b の向き。"""
    dx, dy = b[0] - a[0], b[1] - a[1]
    if abs(dx) >= abs(dy):
        return (1.0 if dx > 0 else -1.0, 0.0)
    return (0.0, 1.0 if dy > 0 else -1.0)


def _need(point: Point, direction: Point | None, toward: Point, stub: float) -> float:
    """向きのある端から最初に伸ばす長さ。隣の点が手前にあればそこまで。"""
    if direction is None:
        return 0.0
    ahead = (toward[0] - point[0]) * direction[0] + (toward[1] - point[1]) * direction[1]
    return min(stub, ahead) if ahead > EPS else stub


def _shapes(a: Point, b: Point, own: list[Box]) -> list[list[Point]]:
    """a→b の候補: 直線、L 字 2 種、中点・両端の外側・自分の箱の外側を通る HVH / VHV。"""
    (ax, ay), (bx_, by) = a, b
    shapes: list[list[Point]] = [[a, b]] if abs(ax - bx_) < EPS or abs(ay - by) < EPS else []
    horizontal_first, vertical_first = [a, (bx_, ay), b], [a, (ax, by), b]
    if abs(bx_ - ax) > abs(by - ay):
        shapes += [horizontal_first, vertical_first]
    else:
        shapes += [vertical_first, horizontal_first]
    detour, clear = av.ROUTE_STUB_MIN, av.DEFAULT_PADDING + 1.0
    xs = [(ax + bx_) / 2, min(ax, bx_) - detour, max(ax, bx_) + detour]
    ys = [(ay + by) / 2, min(ay, by) - detour, max(ay, by) + detour]
    for x, y, w, h in own:
        xs += [x - clear, x + w + clear]
        ys += [y - clear, y + h + clear]
    shapes += [[a, (x, ay), (x, by), b] for x in xs]
    shapes += [[a, (ax, y), (bx_, y), b] for y in ys]
    return shapes


def _candidates(
    a: Point,
    b: Point,
    d1: Point | None,
    d2: Point | None,
    need1: float,
    need2: float,
    own: list[Box],
) -> list[list[Point]]:
    """区間 a→b の候補（重複を除き、列挙順）。向きのある端は stub の先からの形も足す。"""
    s = a if d1 is None else (a[0] + d1[0] * need1, a[1] + d1[1] * need1)
    e = b if d2 is None else (b[0] + d2[0] * need2, b[1] + d2[1] * need2)
    raw = _shapes(a, b, own)
    if d1 or d2:
        raw += [[a, *shape, b] for shape in _shapes(s, e, own)]
        raw += [[a, *shape, b] for shape in av._corner_shapes(s, e, [], own, av.DEFAULT_PADDING)]
    unique: dict[tuple[Point, ...], list[Point]] = {}
    for candidate in raw:
        # 区間の中の折り返し（stub の先が通る線を越える形）は畳む。両端は経由点か端点
        # なので、畳んでも通る点は失わない（区間をつなぐ所では `_tidy` を使わない）。
        path = av._tidy(candidate)
        unique.setdefault(tuple(path), path)
    return list(unique.values())


def _invented(path: list[Point]) -> int:
    """途中の区間のうち、両端のどちらの座標でもない位置を通る本数（置いた点を角にする）。"""
    a, b = path[0], path[-1]
    count = 0
    for p, q in zip(path[1:-2], path[2:-1], strict=False):
        axis = 0 if abs(p[0] - q[0]) < EPS else 1
        count += abs(p[axis] - a[axis]) >= EPS and abs(p[axis] - b[axis]) >= EPS
    return count
