"""コネクタの経路回避（Qt 非依存の純関数）。

`orthogonal` ルーティングは長らく「中点で 1 回折れる」だけで、間にある図形を
平気で貫通していた（CLAUDE.md §9.3 が「自動経路回避は将来拡張」としていた箇所）。
ここでその回避を実装する。

**後方互換の要件**: 素の肘曲がり経路がどの障害物とも交差しないなら、
**今日とまったく同じ点列を返す**（`build_orthogonal_route` の最初の早期リターン）。
これにより、障害物のない単純な図は 1px も変わらず、既存プロジェクトの見た目も
既存テストも動かない。回避が働くのは「実際に貫通していた」場合だけ。

**アルゴリズム**: A* も可視グラフも使わず、候補経路を列挙して採点する。
候補には素の肘が必ず含まれるので、候補集合が空になることはなく、
**例外を投げない**（SVG エクスポータにエラー経路が無いため、これは要件）。
避けきれない配置では「交差の少ない経路」に劣化する — 近似であることを
`_KEY_NOTES` とドキュメントに明記してある。

**端の向き**（`RouteEnd`）: 辺・角のアンカーにつないだ端は「外へ出る向き」を持つ。
どちらかの端に向きがあるときは `directed_route` が候補と採点を広げる
（外向きに出て、外向きの逆で入り、自分の接続先の中を通らない）。両端とも向きが
無いときは上の従来の経路計算そのもので、点列は変わらない。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from app.graphics import boxes as bx
from app.graphics.boxes import Box, Point
from app.model.objects import geometry_kind

#: 障害物を膨らませる余白（px）。線が図形の縁を舐めないようにする。
DEFAULT_PADDING = 12.0
#: 経路計算に使う障害物の上限。多いほど遅くなるので、近い順に打ち切る。
MAX_OBSTACLES = 40
#: 候補座標の上限（x 方向・y 方向それぞれ）。
MAX_COORDS = 12
#: 辺から垂直に出る標準の長さ(px)。DEFAULT_PADDING の 2 倍。
ROUTE_STUB_MIN = 24.0
#: 障害物の手前で stub を縮めるときの下限(px)。
ROUTE_STUB_FLOOR = 8.0

#: `directed_route` の採点: (向きの違反数, 交差数, 貫通長, 折れ数, 短い終端の数, 総長)。
#: 小さいほど良い。
RouteScore = tuple[int, int, float, int, int, float]


@dataclass(frozen=True)
class RouteEnd:
    """経路の端の条件。`direction` は図形から外へ出る向き（軸に平行な単位ベクトル）、
    `box` はその端の接続先の外接矩形。向きを持たない端は両方 None。"""

    direction: Point | None
    box: Box | None


def collect_obstacles(
    document: Any,
    conn: Any,
    *,
    live_boxes: dict[int, tuple[Box, float]] | None = None,
    padding: float = DEFAULT_PADDING,
) -> list[Box]:
    """`conn` が避けるべきパディング済み軸並行 box を document 順で返す。

    除外するもの（それぞれ理由がある）:

    - コネクタ自身と、その接続先（`source_id` / `target_id`）
      — 端点はそこに触れる必要がある。
    - 箱型でない型（line / arrow / 他のコネクタ）
      — 斜めの線の外接矩形は広大で、2px の線が画面の 1/4 を塞いでしまう。
    - 不可視・面積 0。

    `live_boxes` は「id -> (box, rotation)」。キャンバス側はドラッグ中の
    ライブ位置を渡し、エクスポータは渡さない（モデル値が使われる）。
    **回転の適用をこの関数の中に閉じ込めてある**のが要点で、片方だけ回転を
    掛けるとキャンバスと SVG で経路が食い違う。
    """
    from app.model.geometry import bounding_box

    skip = {conn.id, conn.source_id, conn.target_id}
    obstacles: list[Box] = []
    for obj in document.objects:
        if obj.id in skip or not obj.visible:
            continue
        if geometry_kind(obj.type) != "box":
            continue
        live = (live_boxes or {}).get(obj.id)
        box, rotation = live if live is not None else (bounding_box(obj), float(obj.rotation))
        if box[2] <= 0.0 or box[3] <= 0.0:
            continue
        obstacles.append(bx.inflate(bx.rotated_aabb(box, rotation), padding))
    return obstacles


def _plain_elbows(p1: Point, p2: Point) -> list[list[Point]]:
    """従来の `orthogonal` が返してきた 2 通りの肘曲がり（水平先行・垂直先行）。"""
    x1, y1 = p1
    x2, y2 = p2
    mid_x = (x1 + x2) / 2.0
    mid_y = (y1 + y2) / 2.0
    horizontal_first = [p1, (mid_x, y1), (mid_x, y2), p2]
    vertical_first = [p1, (x1, mid_y), (x2, mid_y), p2]
    # 従来の規則（dx > dy なら水平先行）を先頭に置く = 同点なら従来と同じ経路を選ぶ。
    if abs(x2 - x1) > abs(y2 - y1):
        return [horizontal_first, vertical_first]
    return [vertical_first, horizontal_first]


def crossings(points: list[Point], obstacles: list[Box]) -> int:
    """経路が障害物の内部を通る回数。"""
    count = 0
    for i in range(len(points) - 1):
        for box in obstacles:
            if bx.segment_intersects_box(points[i], points[i + 1], box):
                count += 1
    return count


def _penetration(points: list[Point], obstacles: list[Box]) -> float:
    total = 0.0
    for i in range(len(points) - 1):
        for box in obstacles:
            total += bx.segment_box_penetration(points[i], points[i + 1], box)
    return total


def _length(points: list[Point]) -> float:
    return sum(
        abs(points[i + 1][0] - points[i][0]) + abs(points[i + 1][1] - points[i][1])
        for i in range(len(points) - 1)
    )


def _simplify(points: list[Point]) -> list[Point]:
    """重複点と共線の中間点を潰す（`endpoint_direction` が実セグメントを見るため）。"""
    cleaned: list[Point] = []
    for point in points:
        if cleaned and abs(point[0] - cleaned[-1][0]) < bx.EPS:
            if abs(point[1] - cleaned[-1][1]) < bx.EPS:
                continue
        cleaned.append(point)
    if len(cleaned) < 3:
        return cleaned if len(cleaned) == 2 else [points[0], points[-1]]
    result = [cleaned[0]]
    for i in range(1, len(cleaned) - 1):
        prev, cur, nxt = result[-1], cleaned[i], cleaned[i + 1]
        same_x = abs(prev[0] - cur[0]) < bx.EPS and abs(cur[0] - nxt[0]) < bx.EPS
        same_y = abs(prev[1] - cur[1]) < bx.EPS and abs(cur[1] - nxt[1]) < bx.EPS
        if same_x or same_y:
            continue  # 共線 — 中間点は不要
        result.append(cur)
    result.append(cleaned[-1])
    return result


def _relevant_obstacles(p1: Point, p2: Point, obstacles: list[Box]) -> list[Box]:
    """端点を含むもの・経路の見込み範囲から遠いものを落とす。

    端点を含む障害物を残すと、どの候補も必ず交差してしまい採点が無意味になる。
    """
    survivors = [
        box for box in obstacles if not bx.point_in_box(p1, box) and not bx.point_in_box(p2, box)
    ]
    corridor = bx.inflate(
        (
            min(p1[0], p2[0]),
            min(p1[1], p2[1]),
            abs(p2[0] - p1[0]),
            abs(p2[1] - p1[1]),
        ),
        2.0 * DEFAULT_PADDING,
    )
    near = [box for box in survivors if bx.boxes_overlap(box, corridor)]
    if len(near) <= MAX_OBSTACLES:
        return near
    mid = ((p1[0] + p2[0]) / 2.0, (p1[1] + p2[1]) / 2.0)

    def distance(box: Box) -> float:
        cx, cy = bx.box_center(box)
        return (cx - mid[0]) ** 2 + (cy - mid[1]) ** 2

    # 安定ソートなので、同距離なら document 順が保たれる = 結果が決定的。
    return sorted(near, key=distance)[:MAX_OBSTACLES]


def _directed_obstacles(p1: Point, p2: Point, obstacles: list[Box], span: list[Point]) -> list[Box]:
    """向きのある経路の対象障害物（`_relevant_obstacles` と同じ考え方）。

    見込み範囲は `span`（p1・p2・stub の先・自分の箱の角）の外接矩形を膨らませたもの。
    """
    survivors = [
        box for box in obstacles if not bx.point_in_box(p1, box) and not bx.point_in_box(p2, box)
    ]
    xs = [point[0] for point in span]
    ys = [point[1] for point in span]
    corridor = bx.inflate(
        (min(xs), min(ys), max(xs) - min(xs), max(ys) - min(ys)),
        2.0 * DEFAULT_PADDING,
    )
    near = [box for box in survivors if bx.boxes_overlap(box, corridor)]
    if len(near) <= MAX_OBSTACLES:
        return near
    mid = ((p1[0] + p2[0]) / 2.0, (p1[1] + p2[1]) / 2.0)

    def distance(box: Box) -> float:
        cx, cy = bx.box_center(box)
        return (cx - mid[0]) ** 2 + (cy - mid[1]) ** 2

    # 安定ソートなので、同距離なら document 順が保たれる = 結果が決定的。
    return sorted(near, key=distance)[:MAX_OBSTACLES]


def _candidate_coords(values: tuple[float, float], obstacles: list[Box], axis: int) -> list[float]:
    """折れ点の候補座標（端点・中点・各障害物の外側の辺）。"""
    a, b = values
    coords = {a, b, (a + b) / 2.0}
    for box in obstacles:
        coords.add(box[axis] - 1.0)
        coords.add(box[axis] + box[axis + 2] + 1.0)
    mid = (a + b) / 2.0
    return sorted(coords, key=lambda v: abs(v - mid))[:MAX_COORDS]


def _tidy(points: list[Point]) -> list[Point]:
    """`_simplify` を変化しなくなるまで掛け、両端を必ず元の p1 / p2 にする。

    行って戻る点列は 1 回の単純化で重複点が残ることがあるため繰り返す。
    """
    result = _simplify(points)
    while len(result) > 2:
        again = _simplify(result)
        if again == result:
            break
        result = again
    if len(result) < 2:
        return [points[0], points[-1]]
    result[0] = points[0]
    result[-1] = points[-1]
    return result


def _heads(a: Point, b: Point, direction: Point) -> bool:
    """区間 a→b が `direction`（軸に平行な単位ベクトル）の向きに進むか。"""
    dx = b[0] - a[0]
    dy = b[1] - a[1]
    along = dx * direction[0] + dy * direction[1]
    across = dx * direction[1] - dy * direction[0]
    return along > bx.EPS and abs(across) < bx.EPS


def _violations(points: list[Point], d1: Point | None, d2: Point | None) -> int:
    """向きの違反数（出る向き・入る向き・途中の 180° の折り返し）。"""
    count = 0
    if d1 is not None and not _heads(points[0], points[1], d1):
        count += 1
    if d2 is not None and not _heads(points[-1], points[-2], d2):
        count += 1
    for i in range(1, len(points) - 1):
        ax = points[i][0] - points[i - 1][0]
        ay = points[i][1] - points[i - 1][1]
        cx = points[i + 1][0] - points[i][0]
        cy = points[i + 1][1] - points[i][1]
        if ax * cx + ay * cy < 0.0 and abs(ax * cy - ay * cx) < bx.EPS:
            count += 1
    return count


def _hits(points: list[Point], boxes: list[Box]) -> tuple[int, float]:
    """(交差数, 貫通長)。`crossings` / `_penetration` と同じ値を 1 回の走査で出す。"""
    count = 0
    total = 0.0
    for i in range(len(points) - 1):
        p, q = points[i], points[i + 1]
        low_x, high_x = (p[0], q[0]) if p[0] <= q[0] else (q[0], p[0])
        low_y, high_y = (p[1], q[1]) if p[1] <= q[1] else (q[1], p[1])
        for box in boxes:
            # 区間の外接矩形が箱の内部に掛からなければ、詳しく調べるまでもない。
            x, y, w, h = box
            if high_x <= x or low_x >= x + w or high_y <= y or low_y >= y + h:
                continue
            if bx.segment_intersects_box(p, q, box):
                count += 1
                total += bx.segment_box_penetration(p, q, box)
    return count, total


def _effective_stub(point: Point, direction: Point | None, walls: list[Box], stub: float) -> float:
    """`point` から `direction` へ出る長さ。stub の線分が障害物（余白つき）に入るなら
    入口の 1px 手前まで（下限 `ROUTE_STUB_FLOOR`）に縮める。"""
    if direction is None:
        return stub
    tip = (point[0] + direction[0] * stub, point[1] + direction[1] * stub)
    axis = 0 if direction[0] != 0.0 else 1
    entry: float | None = None
    for box in walls:
        if not bx.segment_intersects_box(point, tip, box):
            continue
        face = box[axis] if direction[axis] > 0.0 else box[axis] + box[axis + 2]
        distance = (face - point[axis]) * direction[axis]
        entry = distance if entry is None else min(entry, distance)
    if entry is None:
        return stub
    return min(stub, max(ROUTE_STUB_FLOOR, entry - 1.0))


def _facing_half_gap(p1: Point, p2: Point, d1: Point | None, d2: Point | None) -> float | None:
    """両端の向きが向かい合い、相手が前方にあるときの間隔の半分。それ以外は None。"""
    if d1 is None or d2 is None or d1[0] != -d2[0] or d1[1] != -d2[1]:
        return None
    gap = (p2[0] - p1[0]) * d1[0] + (p2[1] - p1[1]) * d1[1]
    return gap / 2.0 if gap > 0.0 else None


def _short_ends(
    points: list[Point],
    d1: Point | None,
    d2: Point | None,
    need1: float,
    need2: float,
    half_gap: float | None,
) -> int:
    """接する区間が必要な長さに足りない端の数（向きのある端 1 つにつき 1）。

    向かい合う端を直接つなぐ経路（区間 3 本以下）は、両端が同時に取れる長さが間隔の
    半分までなので、そこを上限にする（中点で折れる経路が偏った折れ位置に負けない）。
    """
    if half_gap is not None and len(points) <= 4:
        need1, need2 = min(need1, half_gap), min(need2, half_gap)
    count = 0
    for direction, need, a, b in (
        (d1, need1, points[0], points[1]),
        (d2, need2, points[-1], points[-2]),
    ):
        if direction is not None and abs(b[0] - a[0]) + abs(b[1] - a[1]) < need - 1e-6:
            count += 1
    return count


def _own_box(point: Point, end: RouteEnd) -> Box | None:
    """交差の判定に使う「自分の箱」（1px 縮めたもの）。判定から外すなら None。

    回転した箱の辺の中点は外接矩形の内側に入るので、アンカー点が縮めた箱の内側に
    ある端は、その箱を数えない（どの経路も必ず交差になり採点が無意味になる）。
    """
    if end.direction is None or end.box is None:
        return None
    x, y, w, h = bx.normalized(end.box)
    if w <= 2.0 or h <= 2.0:
        return None
    left, top, right, bottom = x + 1.0, y + 1.0, x + w - 1.0, y + h - 1.0
    if left < point[0] < right and top < point[1] < bottom:
        return None
    return (left, top, right - left, bottom - top)


def _directed_coords(
    values: tuple[float, float], obstacles: list[Box], own: list[Box], axis: int
) -> list[float]:
    """向きのある経路の折れ点の候補座標。

    端点と中点・自分の箱を膨らませた外側の辺は常に残し、障害物の辺だけを
    中点に近い順に `MAX_COORDS` で打ち切る。
    """
    a, b = values
    mid = (a + b) / 2.0

    def nearness(value: float) -> tuple[float, float]:
        return (abs(value - mid), value)

    outer: set[float] = set()
    for box in obstacles:
        outer.add(box[axis] - 1.0)
        outer.add(box[axis] + box[axis + 2] + 1.0)
    coords = {a, b, mid, *sorted(outer, key=nearness)[:MAX_COORDS]}
    for box in own:
        grown = bx.inflate(box, DEFAULT_PADDING)
        coords.add(grown[axis] - 1.0)
        coords.add(grown[axis] + grown[axis + 2] + 1.0)
    return sorted(coords, key=nearness)


def _shapes(a: Point, b: Point, obstacles: list[Box], own: list[Box]) -> list[list[Point]]:
    """a→b の候補（素の肘 2 → L 字 2 → HVH → VHV）。"""
    ax, ay = a
    bx_, by = b
    shapes: list[list[Point]] = [*_plain_elbows(a, b), [a, (bx_, ay), b], [a, (ax, by), b]]
    for x in _directed_coords((ax, bx_), obstacles, own, 0):
        shapes.append([a, (x, ay), (x, by), b])
    for y in _directed_coords((ay, by), obstacles, own, 1):
        shapes.append([a, (ax, y), (bx_, y), b])
    return shapes


def directed_route(
    p1: Point,
    p2: Point,
    obstacles: list[Box],
    start: RouteEnd,
    end: RouteEnd,
    stub: float = ROUTE_STUB_MIN,
    *,
    shortcut: bool = True,
) -> tuple[list[Point], RouteScore]:
    """端の向きを守る直角折れ線と、その採点を返す（例外を投げない）。

    `shortcut=False` は全候補を省略せず採点する（近道の検証用）。近道は
    「後の候補が best を厳密に下回れない」場合だけを飛ばすので結果は同じ。
    """
    d1, d2 = start.direction, end.direction
    s: Point = p1 if d1 is None else (p1[0] + d1[0] * stub, p1[1] + d1[1] * stub)
    e: Point = p2 if d2 is None else (p2[0] + d2[0] * stub, p2[1] + d2[1] * stub)

    own = [box for box in (start.box if d1 else None, end.box if d2 else None) if box is not None]
    walls = [box for box in (_own_box(p1, start), _own_box(p2, end)) if box is not None]
    span: list[Point] = [p1, p2, s, e]
    for box in own:
        x, y, w, h = bx.normalized(box)
        span += [(x, y), (x + w, y + h)]
    relevant = _directed_obstacles(p1, p2, obstacles, span)
    solid = [bx.normalized(box) for box in relevant]
    blockers = solid + walls

    # 図形のすぐ外に別の図形があるときは、stub をその手前までに縮める。
    need1 = _effective_stub(p1, d1, solid, stub)
    need2 = _effective_stub(p2, d2, solid, stub)
    s = p1 if d1 is None else (p1[0] + d1[0] * need1, p1[1] + d1[1] * need1)
    e = p2 if d2 is None else (p2[0] + d2[0] * need2, p2[1] + d2[1] * need2)
    half_gap = _facing_half_gap(p1, p2, d1, d2)

    candidates = _shapes(p1, p2, relevant, own)
    candidates += [[p1, *shape, p2] for shape in _shapes(s, e, relevant, own)]

    best: list[Point] = []
    best_score: RouteScore | None = None
    seen: set[tuple[Point, ...]] = set()
    for candidate in candidates:
        path = _tidy(candidate)
        if shortcut:
            key = tuple(path)
            if key in seen:
                continue
            seen.add(key)
        violations = _violations(path, d1, d2)
        if shortcut and best_score is not None and violations > best_score[0]:
            continue
        bends = len(path) - 2
        short = _short_ends(path, d1, d2, need1, need2, half_gap)
        length = round(_length(path), 3)
        if (
            shortcut
            and best_score is not None
            and violations == best_score[0]
            and best_score[1] == 0
            and (bends, short, length) >= best_score[3:]
        ):
            continue
        count, depth = _hits(path, blockers)
        score = (violations, count, round(depth, 3), bends, short, length)
        if best_score is None or score < best_score:
            best, best_score = path, score
    assert best_score is not None  # 候補は空にならない
    return best, best_score


def build_orthogonal_route(
    p1: Point,
    p2: Point,
    obstacles: list[Box],
    *,
    start: RouteEnd | None = None,
    end: RouteEnd | None = None,
    stub: float = ROUTE_STUB_MIN,
    shortcut: bool = True,
) -> list[Point]:
    """障害物を避ける直角折れ線。**必ず点列を返す（例外を投げない）。**

    両端とも向きなし（`start` / `end` の `direction` が None）なら、障害物が素の
    肘曲がりを塞いでいないかぎり中点で折れる従来の点列を返す。どちらかに向きが
    あれば、その端からは向きの方へ出る（入る）経路を選ぶ。
    """
    if (start is not None and start.direction is not None) or (
        end is not None and end.direction is not None
    ):
        unspecified = RouteEnd(None, None)
        route, _score = directed_route(
            p1,
            p2,
            obstacles,
            start or unspecified,
            end or unspecified,
            stub,
            shortcut=shortcut,
        )
        return route

    plain = _plain_elbows(p1, p2)
    relevant = _relevant_obstacles(p1, p2, obstacles)
    if not relevant or crossings(plain[0], relevant) == 0:
        # 後方互換の要となる早期リターン。障害物のない図は 1px も変わらない。
        return plain[0]

    x1, y1 = p1
    x2, y2 = p2
    candidates: list[list[Point]] = [
        [p1, (x2, y1), p2],  # L 字（水平 → 垂直）
        [p1, (x1, y2), p2],  # L 字（垂直 → 水平）
        *plain,  # 素の肘。候補が空にならないことの保証でもある
    ]
    for x in _candidate_coords((x1, x2), relevant, 0):
        candidates.append([p1, (x, y1), (x, y2), p2])
    for y in _candidate_coords((y1, y2), relevant, 1):
        candidates.append([p1, (x1, y), (x2, y), p2])

    def score(points: list[Point]) -> tuple[int, float, int, float]:
        simplified = _simplify(points)
        return (
            crossings(simplified, relevant),
            round(_penetration(simplified, relevant), 3),
            len(simplified),
            round(_length(simplified), 3),
        )

    # 辞書式最小。交差ゼロが無ければ「最も交差の少ない経路」に劣化する。
    best = min(candidates, key=score)
    return _simplify(best)
