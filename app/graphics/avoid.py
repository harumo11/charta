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

import math
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

import numpy as np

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
#: 向きのある経路で、障害物の辺から作る候補座標の上限（x・y それぞれ）。
MAX_DIRECTED_COORDS = 24
#: 向きのある経路で、狭いすき間の中央線の候補の上限（x・y それぞれ）。
MAX_GAP_COORDS = 24
#: 短い終端 1 つにつき総長へ足す長さ(px)。
SHORT_END_PENALTY = 2.0 * ROUTE_STUB_MIN
#: 本体の判定を太らせる幅(px)。辺の真上・この幅の内側を通る線は「本体を通る」と数える。
BODY_GRAZE = 2.0
#: 選んだ経路が採点外の障害物を通るときに、対象へ加えて選び直す回数の上限。
MAX_RESELECT = 2
#: 近道で一度にまとめて採点する候補の数。
_CHUNK = 32

#: `directed_route` の採点: (向きの違反数, 本体の交差数, 本体の貫通長, 折れ数,
#: 矢じりが収まらない終端の数, 総長 + 短い終端の加点 + 余白の貫通長)。小さいほど良い。
RouteScore = tuple[int, int, float, int, int, float]


@dataclass(frozen=True)
class RouteEnd:
    """経路の端の条件。`direction` は図形から外へ出る向き（軸に平行な単位ベクトル）、
    `box` はその端の接続先の外接矩形。向きを持たない端は両方 None。
    `outline` は接続先の実形状の 4 隅（回転後の tl, tr, br, bl）。無ければ `box` で代える。"""

    direction: Point | None
    box: Box | None
    outline: tuple[Point, ...] | None = None


class Obstacles(list[Box]):
    """障害物（余白つきの箱）の並びと、接続先に接した text（`attached`）。

    `attached`（余白つきの箱）は並び本体に入らない。向きのある経路だけが、最初と
    最後の区間を除いて本体として数える（`directed_route`）。
    """

    def __init__(self, boxes: Iterable[Box] = (), attached: Iterable[Box] = ()) -> None:
        super().__init__(boxes)
        self.attached: list[Box] = list(attached)


def collect_obstacles(
    document: Any,
    conn: Any,
    *,
    live_boxes: dict[int, tuple[Box, float]] | None = None,
    padding: float = DEFAULT_PADDING,
) -> Obstacles:
    """`conn` が避けるべきパディング済み軸並行 box を document 順で返す。

    除外するもの（それぞれ理由がある）:

    - コネクタ自身と、その接続先（`source_id` / `target_id`）
      — 端点はそこに触れる必要がある。
    - 箱型でない型（line / arrow / 他のコネクタ）
      — 斜めの線の外接矩形は広大で、2px の線が画面の 1/4 を塞いでしまう。
    - 不可視・面積 0。

    **接した text**（箱に重ねたラベルと、すぐ上・下のキャプション）は並びに入れず、
    戻り値の `attached` に入れる。条件は、背景が無く、余白つきの箱がちょうど片方の
    接続先の箱（箱型）に重なり、`_is_caption` を満たすこと。辺の中点の真ん前をよけると
    線が縁を這って矢じりが収まらないので、その箱から出る・入る区間だけは横切ってよい。
    見出し・箱の横の text・背景つき・2 つの接続先に挟まれた text は普通の障害物。
    **経路が text の `background` に依存する**ので、背景色の変更でも経路を引き直す
    （`canvas_scene._REROUTE_TRIGGER_KEYS`）。

    `live_boxes` は「id -> (box, rotation)」。キャンバス側はドラッグ中の
    ライブ位置を渡し、エクスポータは渡さない（モデル値が使われる）。
    **回転の適用をこの関数の中に閉じ込めてある**のが要点で、片方だけ回転を
    掛けるとキャンバスと SVG で経路が食い違う。
    """
    from app.model.geometry import bounding_box

    def aabb_of(obj: Any) -> Box | None:
        live = (live_boxes or {}).get(obj.id)
        box, rotation = live if live is not None else (bounding_box(obj), float(obj.rotation))
        if box[2] <= 0.0 or box[3] <= 0.0:
            return None
        return bx.rotated_aabb(box, rotation)

    skip = {conn.id, conn.source_id, conn.target_id}
    # 接続先の箱（箱型のものだけ）。接している text を障害物から外すのに使う。
    own: list[Box] = []
    for end_id in dict.fromkeys((conn.source_id, conn.target_id)):
        end_obj = document.object_by_id(end_id) if end_id is not None else None
        if end_obj is None or geometry_kind(end_obj.type) != "box":
            continue
        end_box = aabb_of(end_obj)
        if end_box is not None:
            own.append(end_box)

    obstacles = Obstacles()
    for obj in document.objects:
        if obj.id in skip or not obj.visible:
            continue
        if geometry_kind(obj.type) != "box":
            continue
        box = aabb_of(obj)
        if box is None:
            continue
        padded = bx.inflate(box, padding)
        if obj.type == "text" and obj.background is None:
            touching = [end_box for end_box in own if bx.boxes_overlap(padded, end_box)]
            if len(touching) == 1 and _is_caption(box, touching[0], padding):
                obstacles.attached.append(padded)
                continue
        obstacles.append(padded)
    return obstacles


#: キャプションとして扱う text の高さの下限（箱が低くても 2 行までは見逃す）。
CAPTION_MIN_HEIGHT = 60.0


def _is_caption(text: Box, own: Box, padding: float) -> bool:
    """接続先の箱 `own` に接した text が、箱に付いたラベルかキャプションか。

    - 箱に重なる text（箱の上に置いたラベル）: 幅と高さが箱 + `2 * padding` 以下。
    - 箱のすぐ上・下の text（キャプション）: 中心の x が箱の幅の範囲にあり、高さが
      `max(箱の高さ, CAPTION_MIN_HEIGHT) + 2 * padding` 以下。幅は問わない（既定の 18pt では
      「n = 20, p < 0.05」が 163px あり、幅 120px の箱より広い。幅で切ると、線が箱と
      キャプションの 2〜4px のすき間を這った）。箱 3 個にまたがる見出しは、中心が端の箱の
      範囲に無いので当てはまらない。
    - 箱の横の text は当てはまらない（横に出る線が文字を端から端まで貫くため）。
    """
    tx, ty, tw, th = text
    ox, oy, ow, oh = own
    if bx.boxes_overlap(text, own):
        return tw <= ow + 2.0 * padding + bx.EPS and th <= oh + 2.0 * padding + bx.EPS
    beside = ty < oy + oh and ty + th > oy  # 縦の範囲が重なる = 箱の横にある
    if beside:
        return False
    center = tx + tw / 2.0
    if not (ox - bx.EPS <= center <= ox + ow + bx.EPS):
        return False
    return th <= max(oh, CAPTION_MIN_HEIGHT) + 2.0 * padding + bx.EPS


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
    # 1 点も消えていなければ、もう一度掛けても変わらない（候補ごとに呼ぶので省く）。
    while 2 < len(result) < len(points):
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


def _shrunk(box: Box, pad: float) -> Box:
    """box を四方に `pad` だけ縮める（寸法が足りなければ中心の大きさ 0 の箱）。"""
    x, y, w, h = bx.normalized(box)
    width, height = max(w - 2.0 * pad, 0.0), max(h - 2.0 * pad, 0.0)
    return (x + (w - width) / 2.0, y + (h - height) / 2.0, width, height)


def _bounds(boxes: list[Box]) -> np.ndarray:
    """(x, y, w, h) の並びを (left, top, right, bottom) の配列にする。"""
    array = np.array(boxes, dtype=float).reshape(-1, 4)
    array[:, 2:] += array[:, :2]
    return array


def _surviving(p1: Point, p2: Point, bodies: list[Box], own: list[Box]) -> list[int]:
    """採点の対象にできる障害物の番号（入力順）。

    本体が端点を含むもの、本体がどちらかの自分の箱に完全に含まれるもの、本体が
    別の残っている本体に完全に含まれるもの（同じ大きさなら後の方）を外す。
    """
    keep = [
        i
        for i, box in enumerate(bodies)
        if not bx.point_in_box(p1, box) and not bx.point_in_box(p2, box)
    ]
    if not keep:
        return []
    inner = _bounds([bodies[i] for i in keep])

    def within(outer: np.ndarray) -> np.ndarray:
        """[i, j] = inner[i] が outer[j] に完全に含まれる。

        3 次元配列の `all` より、辺ごとの比較の論理積のほうがずっと速い
        （辺の組の選び直しで 1 本につき何度も呼ばれる）。
        """
        result = inner[:, 0, None] >= outer[None, :, 0] - bx.EPS
        result &= inner[:, 1, None] >= outer[None, :, 1] - bx.EPS
        result &= inner[:, 2, None] <= outer[None, :, 2] + bx.EPS
        result &= inner[:, 3, None] <= outer[None, :, 3] + bx.EPS
        return result

    dropped = np.zeros(len(keep), dtype=bool)
    if own:
        dropped |= within(_bounds([bx.normalized(box) for box in own])).any(axis=1)
    contains = within(inner)
    np.fill_diagonal(contains, False)
    # 含まれる組はまれなので、ある組だけを調べる。互いに含む（同じ矩形）組は後の方だけを落とす。
    rows, columns = np.nonzero(contains)
    dropped[rows[~contains[columns, rows] | (rows > columns)]] = True
    return [i for i, out in zip(keep, dropped.tolist(), strict=True) if not out]


def _effective_stub(point: Point, direction: Point | None, walls: list[Box], stub: float) -> float:
    """`point` から `direction` へ出る長さ。長さ 2 * stub の線分が `walls` に当たるなら、
    最初に当たるまでの距離の半分に縮める。"""
    if direction is None:
        return stub
    reach = 2.0 * stub
    tip = (point[0] + direction[0] * reach, point[1] + direction[1] * reach)
    axis = 0 if direction[0] != 0.0 else 1
    other = 1 - axis
    level = point[other]
    ahead: float | None = None
    for box in walls:
        # 線分の高さが箱の内側でなければ、詳しく調べるまでもない。
        if not box[other] < level < box[other] + box[other + 2]:
            continue
        if not bx.segment_intersects_box(point, tip, box):
            continue
        face = box[axis] if direction[axis] > 0.0 else box[axis] + box[axis + 2]
        distance = (face - point[axis]) * direction[axis]
        if distance < -bx.EPS:
            continue  # 端点がすでに中にある（重なった箱）
        ahead = distance if ahead is None else min(ahead, distance)
    if ahead is None:
        return stub
    return min(stub, max(ahead, 0.0) / 2.0)


def _own_polygon(end: RouteEnd) -> list[Point] | None:
    """自分の接続先の実形状（各頂点を重心へ 1px 寄せた四角形）。"""
    if end.direction is None or end.box is None:
        return None
    points = list(end.outline) if end.outline is not None else bx.corners(end.box)
    cx = sum(p[0] for p in points) / len(points)
    cy = sum(p[1] for p in points) / len(points)
    shrunk: list[Point] = []
    for x, y in points:
        distance = math.hypot(cx - x, cy - y)
        if distance <= 2.0:
            return None  # 小さすぎる図形は数えない
        shrunk.append((x + (cx - x) / distance, y + (cy - y) / distance))
    return shrunk


def _inward_edges(polygon: list[Point]) -> np.ndarray:
    """凸多角形の各辺の (内向き法線 x, y, 定数項)。`n・p - c > 0` が内側。"""
    edges = []
    signed = sum(
        a[0] * b[1] - b[0] * a[1] for a, b in zip(polygon, polygon[1:] + polygon[:1], strict=True)
    )
    sign = 1.0 if signed >= 0.0 else -1.0
    for a, b in zip(polygon, polygon[1:] + polygon[:1], strict=True):
        dx, dy = b[0] - a[0], b[1] - a[1]
        length = math.hypot(dx, dy)
        if length <= bx.EPS:
            continue
        nx, ny = -dy / length * sign, dx / length * sign
        edges.append((nx, ny, nx * a[0] + ny * a[1]))
    return np.array(edges, dtype=float).reshape(-1, 3)


def _box_depths(p: np.ndarray, q: np.ndarray, boxes: np.ndarray) -> np.ndarray:
    """軸平行の線分 p[k]→q[k] が箱（left, top, right, bottom）の内部を通る長さ [k, box]。"""
    low = np.minimum(p, q)[:, None, :]
    high = np.maximum(p, q)[:, None, :]
    overlap = np.minimum(high, boxes[None, :, 2:]) - np.maximum(low, boxes[None, :, :2])
    inside = (low > boxes[None, :, :2] + bx.EPS) & (low < boxes[None, :, 2:] - bx.EPS)
    flat = (high - low) <= bx.EPS
    # 水平の線分は y が内側で x が重なる分、垂直の線分はその逆。
    along_x = np.where(flat[..., 1] & inside[..., 1], overlap[..., 0], 0.0)
    along_y = np.where(flat[..., 0] & inside[..., 0], overlap[..., 1], 0.0)
    depth = np.maximum(along_x, along_y)
    return np.where(depth > bx.EPS, depth, 0.0)


def _polygon_depths(p: np.ndarray, q: np.ndarray, edges: np.ndarray) -> np.ndarray:
    """線分 p[k]→q[k] が凸多角形の内部を通る長さ [k]（辺をなぞるだけは 0）。"""
    start = p @ edges[:, :2].T - edges[:, 2]
    stop = q @ edges[:, :2].T - edges[:, 2]
    outside = ((start <= bx.EPS) & (stop <= bx.EPS)).any(axis=1)
    change = stop - start
    moving = np.abs(change) > bx.EPS
    t = np.divide(-start, change, out=np.zeros_like(start), where=moving)
    enter = np.where(moving & (change > 0.0), t, 0.0).max(axis=1).clip(min=0.0)
    leave = np.where(moving & (change < 0.0), t, 1.0).min(axis=1).clip(max=1.0)
    depth = np.hypot(*(q - p).T) * (leave - enter)
    return np.where(~outside & (depth > bx.EPS), depth, 0.0)


def _attached_bodies(obstacles: list[Box], own: list[Box], padding: float) -> list[Box]:
    """接した text の本体（本体と同じ太らせ方）。自分の箱に完全に含まれるものは除く。"""
    bodies: list[Box] = []
    for box in getattr(obstacles, "attached", []):
        body = _shrunk(box, padding - BODY_GRAZE)
        if not any(
            body[0] >= o[0] - bx.EPS
            and body[1] >= o[1] - bx.EPS
            and body[0] + body[2] <= o[0] + o[2] + bx.EPS
            and body[1] + body[3] <= o[1] + o[3] + bx.EPS
            for o in own
        ):
            bodies.append(body)
    return bodies


def _beside(point: np.ndarray, boxes: np.ndarray, reach: float) -> np.ndarray:
    """箱（left, top, right, bottom）ごとに、`point` から `reach` 以内にあるか。"""
    gap = np.maximum(np.maximum(boxes[:, :2] - point, point - boxes[:, 2:]), 0.0)
    return gap.max(axis=1) <= reach + bx.EPS


def _forgive_ends(
    crossing: np.ndarray,
    firsts: np.ndarray,
    lasts: np.ndarray,
    start: np.ndarray,
    finish: np.ndarray,
    attached: np.ndarray,
) -> None:
    """接した text を通る長さ `crossing[区間, text]` のうち、見逃す分を 0 にする。

    見逃すのは「その端に接した text を、その端から出入りする区間が横切る」分だけ。
    始点側のキャプションを最後の区間が、終点側のキャプションを最初の区間が通るのは
    見逃さない（L 字の横の区間が、相手の箱のキャプションの中を文字に沿って走っていた）。
    """
    near_start = np.flatnonzero(_beside(start, attached, DEFAULT_PADDING))
    near_finish = np.flatnonzero(_beside(finish, attached, DEFAULT_PADDING))
    if len(near_start):
        crossing[np.ix_(firsts, near_start)] = 0.0
    if len(near_finish):
        crossing[np.ix_(lasts, near_finish)] = 0.0


def _path_hits(
    paths: list[list[Point]],
    bodies: np.ndarray,
    padded: np.ndarray,
    polygons: list[np.ndarray],
    attached: np.ndarray,
) -> list[tuple[int, float, float]]:
    """経路ごとの (本体の交差数, 本体の貫通長, 余白の貫通長)。

    `attached`（接した text の本体）は、始点のそばのものを各経路の最初の区間で、終点の
    そばのものを最後の区間で数えない（`_forgive_ends`）。経路はどれも同じ始点・終点。
    """
    p = np.array([point for path in paths for point in path[:-1]], dtype=float)
    q = np.array([point for path in paths for point in path[1:]], dtype=float)
    firsts = np.cumsum([0] + [len(path) - 1 for path in paths[:-1]])
    depths = _box_depths(p, q, bodies)
    count = (depths > 0.0).sum(axis=1)
    total = depths.sum(axis=1)
    if len(attached):
        crossing = _box_depths(p, q, attached)
        _forgive_ends(crossing, firsts, np.append(firsts[1:], len(p)) - 1, p[0], q[-1], attached)
        count = count + (crossing > 0.0).sum(axis=1)
        total = total + crossing.sum(axis=1)
    for edges in polygons:
        own = _polygon_depths(p, q, edges)
        count = count + (own > 0.0)
        total = total + own
    margin = _box_depths(p, q, padded).sum(axis=1)
    return [
        (int(c), round(float(t), 3), round(float(m), 3))
        for c, t, m in zip(
            np.add.reduceat(count, firsts),
            np.add.reduceat(total, firsts),
            np.add.reduceat(margin, firsts),
            strict=True,
        )
    ]


def _narrow_gaps(
    bodies: list[Box], own: list[Box], axis: int, limit: float
) -> set[tuple[float, float]]:
    """本体どうし・本体と自分の箱の、狭い向かい合う辺の間 (下の辺, 上の辺)。"""
    if not bodies:
        return set()
    every = _bounds(bodies + [bx.normalized(box) for box in own])
    body = every[: len(bodies)]
    other = 1 - axis
    spans: set[tuple[float, float]] = set()
    for first, second in ((body, every), (every, body)):
        gap = second[None, :, axis] - first[:, None, axis + 2]
        side = np.minimum(first[:, None, other + 2], second[None, :, other + 2]) - np.maximum(
            first[:, None, other], second[None, :, other]
        )
        i, j = np.nonzero((gap > bx.EPS) & (gap < limit) & (side > bx.EPS))
        spans.update(zip(first[i, axis + 2].tolist(), second[j, axis].tolist(), strict=True))
    return spans


def _directed_coords(
    values: tuple[float, float],
    bodies: list[Box],
    own: list[Box],
    gaps: set[tuple[float, float]],
    axis: int,
    padding: float,
    attached: list[Box],
) -> list[float]:
    """向きのある経路の折れ点の候補座標。

    端点と中点・自分の箱と接した text の外側の線は常に残し、障害物の外側の線と狭いすき間の
    中央線は、それぞれ中点に近い順に上限で打ち切る。中央線を入れるすき間の中に
    落ちる外側の線は使わない（片側の図形へ寄った線は、余白の貫通長では中央の線より
    良く採点されてしまうため）。
    """
    a, b = values
    mid = (a + b) / 2.0
    clear = padding + 1.0

    def nearness(value: float) -> tuple[float, float]:
        return (abs(value - mid), value)

    centres = {(low + high) / 2.0: (low, high) for low, high in sorted(gaps)}
    kept = sorted(centres, key=nearness)[:MAX_GAP_COORDS]
    hugging = [
        line
        for low, high in (centres[c] for c in kept)
        for line in (low + clear, high - clear)
        if low - bx.EPS <= line <= high + bx.EPS
    ]

    def usable(value: float) -> bool:
        return all(abs(value - line) > bx.EPS for line in hugging)

    outer: set[float] = set()
    for box in bodies:
        outer.add(box[axis] - clear)
        outer.add(box[axis] + box[axis + 2] + clear)
    near = sorted(filter(usable, outer), key=nearness)[:MAX_DIRECTED_COORDS]
    coords = {a, b, mid, *near, *kept}
    for box in [*own, *attached]:  # 自分の箱と接した text の外側は打ち切らない
        coords.update(filter(usable, (box[axis] - clear, box[axis] + box[axis + 2] + clear)))
    return sorted(coords, key=nearness)


def _shapes(
    a: Point,
    b: Point,
    bodies: list[Box],
    own: list[Box],
    gaps: tuple[set[tuple[float, float]], set[tuple[float, float]]],
    padding: float,
    attached: list[Box],
) -> list[list[Point]]:
    """a→b の候補（素の肘 2 → L 字 2 → HVH → VHV）。"""
    ax, ay = a
    bx_, by = b
    shapes: list[list[Point]] = [*_plain_elbows(a, b), [a, (bx_, ay), b], [a, (ax, by), b]]
    for x in _directed_coords((ax, bx_), bodies, own, gaps[0], 0, padding, attached):
        shapes.append([a, (x, ay), (x, by), b])
    for y in _directed_coords((ay, by), bodies, own, gaps[1], 1, padding, attached):
        shapes.append([a, (ax, y), (bx_, y), b])
    return shapes


def _corner_shapes(
    a: Point, b: Point, bodies: list[Box], own: list[Box], padding: float
) -> list[list[Point]]:
    """a→b を、自分の箱の外側の縦と横の線を 1 本ずつ通って結ぶ候補。

    回転した図形では、stub の高さのままでは自分の角を横切るので、2 本の線を両方選ぶ。
    他の本体の辺まで `padding` に満たない線は使わない（狭いすき間で片側の図形へ
    寄った線は、余白の貫通長では中央の線より良く採点されてしまうため）。
    """
    clear = padding + 1.0

    def lanes(axis: int) -> list[float]:
        faces = [face for box in bodies for face in (box[axis], box[axis] + box[axis + 2])]
        values = {v for box in own for v in (box[axis] - clear, box[axis] + box[axis + 2] + clear)}
        return [v for v in sorted(values) if all(abs(v - f) >= padding for f in faces)]

    ys = lanes(1)
    shapes: list[list[Point]] = []
    for x in lanes(0):
        for y in ys:
            shapes.append([a, (x, a[1]), (x, y), (b[0], y), b])
            shapes.append([a, (a[0], y), (x, y), (x, b[1]), b])
    return shapes


def plain_shape(p1: Point, d1: Point, p2: Point, d2: Point, stub: float) -> list[Point] | None:
    """向きのある 2 端を結ぶ「障害物なしの素直な形」。作れなければ None。

    - 直角の組: 1 回折れる L 字（両端の区間が stub 以上）。
    - 同じ側の組: 両方の辺から stub だけ外へ出た高さでつなぐコの字。
    - 向かい合う組: 1 本の直線、または中点で折れる形。
    """
    (x1, y1), (x2, y2) = p1, p2
    dot = d1[0] * d2[0] + d1[1] * d2[1]
    horizontal = d1[0] != 0.0
    if dot == 0.0:
        corner = (x2, y1) if horizontal else (x1, y2)
        first = (corner[0] - x1) * d1[0] + (corner[1] - y1) * d1[1]
        last = (corner[0] - x2) * d2[0] + (corner[1] - y2) * d2[1]
        if first < stub or last < stub:
            return None
        return [p1, corner, p2]
    if dot > 0.0:
        if horizontal:
            x = (max(x1, x2) + stub) if d1[0] > 0.0 else (min(x1, x2) - stub)
            return [p1, (x, y1), (x, y2), p2]
        y = (max(y1, y2) + stub) if d1[1] > 0.0 else (min(y1, y2) - stub)
        return [p1, (x1, y), (x2, y), p2]
    if (x2 - x1) * d1[0] + (y2 - y1) * d1[1] <= 0.0:
        return None
    if horizontal:
        if abs(y1 - y2) < bx.EPS:
            return [p1, p2]
        mid = (x1 + x2) / 2.0
        return [p1, (mid, y1), (mid, y2), p2]
    if abs(x1 - x2) < bx.EPS:
        return [p1, p2]
    mid = (y1 + y2) / 2.0
    return [p1, (x1, mid), (x2, mid), p2]


def _unrotated(end: RouteEnd) -> bool:
    """自分の形を持ち、それが回転していない（`outline` が無いか AABB の 4 隅）か。"""
    if end.box is None:
        return False
    if end.outline is None:
        return True
    corners = bx.corners(end.box)
    return all(
        any(abs(px - cx) < 1e-9 and abs(py - cy) < 1e-9 for cx, cy in corners)
        for px, py in end.outline
    )


def _plain_shortcut(
    p1: Point,
    p2: Point,
    start: RouteEnd,
    end: RouteEnd,
    padded: list[Box],
    attached: list[Box],
    stub: float,
    heads: tuple[float, float],
    padding: float,
) -> tuple[list[Point], RouteScore] | None:
    """素直な形が何にも当たらないときの経路と採点。候補を列挙しても同じになる場合だけ返す。

    どの図形（余白つき）にも当たらず stub も縮まないので、素直な形の採点は下限
    (違反 0, 交差 0, 必要な折れ数, 収まらない終端 0, 最短の総長) になる。
    """
    d1, d2 = start.direction, end.direction
    if d1 is None or d2 is None or not (_unrotated(start) and _unrotated(end)):
        return None
    # コの字は、stub が長いと内側を通る線（短い終端の加点より節約が大きい）が勝ちうる。
    # 両端の矢じりがその線を「収まらない終端」にする場合だけは素直な形でよい。
    spare = stub - SHORT_END_PENALTY / 2.0
    if d1 == d2 and spare > 0.0 and min(heads) <= spare:
        return None
    shape = plain_shape(p1, d1, p2, d2, stub)
    if shape is None:
        return None
    path = _tidy(shape)
    first = abs(path[1][0] - path[0][0]) + abs(path[1][1] - path[0][1])
    last = abs(path[-2][0] - path[-1][0]) + abs(path[-2][1] - path[-1][1])
    if min(first, last) < stub - bx.EPS or _violations(path, d1, d2):
        return None
    points = np.array(path, dtype=float)
    p, q = points[:-1], points[1:]
    assert start.box is not None and end.box is not None
    own = [bx.normalized(start.box), bx.normalized(end.box)]
    around = _bounds(padded)
    if _box_depths(p, q, around).any() or _box_depths(p, q, _bounds(own)).any():
        return None
    if attached:
        captions = _bounds(attached)
        crossing = _box_depths(p, q, captions)
        last = np.array([len(p) - 1])
        _forgive_ends(crossing, np.array([0]), last, p[0], q[-1], captions)
        if crossing.any():
            return None
    # stub が縮まない: 各端から 2 * stub の線分が、どの本体・相手の箱にも当たらない。
    real = around + np.array([padding, padding, -padding, -padding])
    origins = np.array([p1, p2], dtype=float)
    tips = origins + 2.0 * stub * np.array([d1, d2], dtype=float)
    if _box_depths(origins, tips, real).any():
        return None
    if (
        _box_depths(origins[:1], tips[:1], _bounds(own[1:])).any()
        or _box_depths(origins[1:], tips[1:], _bounds(own[:1])).any()
    ):
        return None
    return path, (0, 0, 0.0, len(path) - 2, 0, round(_length(path), 3))


def directed_route(
    p1: Point,
    p2: Point,
    obstacles: list[Box],
    start: RouteEnd,
    end: RouteEnd,
    stub: float = ROUTE_STUB_MIN,
    *,
    padding: float = DEFAULT_PADDING,
    heads: tuple[float, float] = (0.0, 0.0),
    shortcut: bool = True,
) -> tuple[list[Point], RouteScore]:
    """端の向きを守る直角折れ線と、その採点を返す（例外を投げない）。

    `obstacles` は `padding` だけ膨らませた箱（`collect_obstacles` の戻り値）。
    縮めた「本体」（余白を `padding - BODY_GRAZE` だけ引いた箱）を貫かないことを優先し、
    余白を通る長さは総長への加点にする。
    `heads` は始端・終端の矢じりの長さ（矢じりが無ければ 0）。
    `shortcut=False` は全候補を省略せず採点する（近道の検証用）。
    """
    d1, d2 = start.direction, end.direction
    own = [bx.normalized(e.box) for e in (start, end) if e.direction and e.box is not None]
    polygons = [
        _inward_edges(polygon)
        for polygon in (_own_polygon(start), _own_polygon(end))
        if polygon is not None
    ]
    padded = [bx.normalized(box) for box in obstacles]
    attached = _attached_bodies(obstacles, own, padding)
    if shortcut:
        quick = _plain_shortcut(p1, p2, start, end, padded, attached, stub, heads, padding)
        if quick is not None:
            return quick
    bodies = [_shrunk(box, padding) for box in padded]
    # 当たり判定だけは本体を太らせる（候補の線・stub・対象の選び方は実際の本体で決める）。
    thick = [_shrunk(box, padding - BODY_GRAZE) for box in padded]
    survivors = _surviving(p1, p2, bodies, own)

    # 図形や相手の箱が近いときは、そこまでの半分に stub を縮める。
    walls = [bodies[i] for i in survivors]
    other1 = [bx.normalized(end.box)] if d2 and end.box is not None else []
    other2 = [bx.normalized(start.box)] if d1 and start.box is not None else []
    need1 = _effective_stub(p1, d1, walls + other1, stub)
    need2 = _effective_stub(p2, d2, walls + other2, stub)
    # 向かい合う端は、横にずれていて線分が相手の箱に当たらなくても、間隔の半分まで。
    if d1 is not None and d2 is not None and d1[0] == -d2[0] and d1[1] == -d2[1]:
        gap = (p2[0] - p1[0]) * d1[0] + (p2[1] - p1[1]) * d1[1]
        if gap > bx.EPS:
            need1, need2 = min(need1, gap / 2.0), min(need2, gap / 2.0)
    s = p1 if d1 is None else (p1[0] + d1[0] * need1, p1[1] + d1[1] * need1)
    e = p2 if d2 is None else (p2[0] + d2[0] * need2, p2[1] + d2[1] * need2)

    # 見込み範囲は p1・p2・stub の先・自分の箱の外接矩形を膨らませたもの。
    span: list[Point] = [p1, p2, s, e]
    for x, y, w, h in own:
        span += [(x, y), (x + w, y + h)]
    xs = [point[0] for point in span]
    ys = [point[1] for point in span]
    corridor = bx.inflate(
        (min(xs), min(ys), max(xs) - min(xs), max(ys) - min(ys)), 2.0 * DEFAULT_PADDING
    )
    relevant = [i for i in survivors if bx.boxes_overlap(padded[i], corridor)]
    if len(relevant) > MAX_OBSTACLES:
        mid = ((p1[0] + p2[0]) / 2.0, (p1[1] + p2[1]) / 2.0)

        def distance(i: int) -> float:
            cx, cy = bx.box_center(padded[i])
            return (cx - mid[0]) ** 2 + (cy - mid[1]) ** 2

        relevant = sorted(relevant, key=distance)[:MAX_OBSTACLES]

    needs = (need1, need2)
    head_needs = (min(heads[0], need1), min(heads[1], need2))

    def solve(thick: list[Box], relevant: list[int]) -> tuple[list[Point], RouteScore]:
        """`thick`（当たり判定用の本体）で最良の経路を選ぶ。範囲の外の本体に当たれば足して選び直す。"""
        tried: list[list[Point]] = []
        for attempt in range(MAX_RESELECT + 1):
            route, score = _best_route(
                (p1, p2, s, e),
                (d1, d2),
                needs,
                head_needs,
                [bodies[i] for i in relevant],
                [thick[i] for i in relevant],
                [padded[i] for i in relevant],
                own,
                polygons,
                attached,
                padding,
                shortcut,
            )
            tried.append(route)
            chosen = set(relevant)
            unseen = [i for i in survivors if i not in chosen]
            if not unseen:
                break
            points = np.array(route, dtype=float)
            depths = _box_depths(points[:-1], points[1:], _bounds([thick[i] for i in unseen]))
            missed = [i for i, hit in zip(unseen, depths.any(axis=0), strict=True) if hit]
            if not missed:
                break
            if attempt < MAX_RESELECT:
                relevant = relevant + missed
                continue
            # 上限に達しても本体を通る: それまでの経路を全障害物で採点し直して最良を返す。
            free = [_free_score(path, (d1, d2), needs, head_needs) for path in tried]
            hits = _path_hits(
                tried,
                _bounds([thick[i] for i in survivors if thick[i][2] > 0.0 and thick[i][3] > 0.0]),
                _bounds([padded[i] for i in survivors]),
                polygons,
                _bounds(attached),
            )
            scores = [_with_hits(f, *hit) for f, hit in zip(free, hits, strict=True)]
            best = min(range(len(tried)), key=lambda i: scores[i])  # 同点は先の試行
            return tried[best], scores[best]
        return route, score

    route, score = solve(thick, relevant)
    if score[1] > 0 and BODY_GRAZE > 0.0:
        # 太らせた本体ではどの候補も当たる（箱を 1〜3px のすき間で敷き詰めた図では、
        # すき間の中央線も両側の「太らせた分」に当たる）。そのまま交差数で選ぶと、すき間を
        # 通る線より箱の真ん中を 1 個だけ貫く線が勝つ。実際の本体に当たらない経路が
        # あるなら、そちらを採る。
        exact_route, exact_score = solve(bodies, relevant)
        if exact_score[1] == 0:
            return exact_route, exact_score
    return route, score


def _free_score(
    path: list[Point],
    directions: tuple[Point | None, Point | None],
    needs: tuple[float, float],
    head_needs: tuple[float, float],
) -> RouteScore:
    """障害物を見ずに決まる分の採点（どの図形にも当たらないときの値）。"""
    d1, d2 = directions
    first = abs(path[1][0] - path[0][0]) + abs(path[1][1] - path[0][1])
    last = abs(path[-2][0] - path[-1][0]) + abs(path[-2][1] - path[-1][1])
    cramped = (first < head_needs[0] - bx.EPS) + (last < head_needs[1] - bx.EPS)
    short = (d1 is not None and first < needs[0] - bx.EPS) + (
        d2 is not None and last < needs[1] - bx.EPS
    )
    return (
        _violations(path, d1, d2),
        0,
        0.0,
        len(path) - 2,
        cramped,
        round(_length(path) + SHORT_END_PENALTY * short, 3),
    )


def _with_hits(free: RouteScore, count: int, depth: float, margin: float) -> RouteScore:
    """本体の交差と貫通、余白の貫通長（総長への加点）を足した採点。"""
    return (free[0], count, depth, free[3], free[4], round(free[5] + margin, 3))


def _best_route(
    ends: tuple[Point, Point, Point, Point],
    directions: tuple[Point | None, Point | None],
    needs: tuple[float, float],
    head_needs: tuple[float, float],
    bodies: list[Box],
    thick: list[Box],
    padded: list[Box],
    own: list[Box],
    polygons: list[np.ndarray],
    attached: list[Box],
    padding: float,
    shortcut: bool,
) -> tuple[list[Point], RouteScore]:
    """候補を列挙して辞書式最小の経路を選ぶ（同点は列挙順が先のもの）。"""
    p1, p2, s, e = ends
    d1, d2 = directions
    solid = [box for box in bodies if box[2] > 0.0 and box[3] > 0.0]
    limit = 2.0 * (padding + 1.0)
    gaps = (_narrow_gaps(solid, own, 0, limit), _narrow_gaps(solid, own, 1, limit))
    candidates = _shapes(p1, p2, bodies, own, gaps, padding, attached)
    candidates += [
        [p1, *shape, p2] for shape in _shapes(s, e, bodies, own, gaps, padding, attached)
    ]
    candidates += [[p1, *shape, p2] for shape in _corner_shapes(s, e, solid, own, padding)]

    # 障害物を見ずに決まる項目。(下限の採点, 列挙順, 経路)
    ranked: list[tuple[RouteScore, int, list[Point]]] = []
    seen: set[tuple[Point, ...]] = set()
    for index, candidate in enumerate(candidates):
        path = _tidy(candidate)
        key = tuple(path)
        if key in seen:
            continue
        seen.add(key)
        ranked.append((_free_score(path, directions, needs, head_needs), index, path))

    body_array = _bounds([box for box in thick if box[2] > 0.0 and box[3] > 0.0])
    padded_array = _bounds(padded)
    attached_array = _bounds(attached)
    if shortcut:
        ranked.sort(key=lambda item: item[:2])
    size = _CHUNK if shortcut else len(ranked)
    best: tuple[RouteScore, int, list[Point]] | None = None
    for begin in range(0, len(ranked), size):
        chunk = ranked[begin : begin + size]
        # 下限が暫定の最良以上なら、以降の候補はどれも勝てない。
        if shortcut and best is not None and chunk[0][:2] >= best[:2]:
            break
        hits = _path_hits(
            [path for _, _, path in chunk], body_array, padded_array, polygons, attached_array
        )
        for (lower, index, path), (count, depth, margin) in zip(chunk, hits, strict=True):
            score = _with_hits(lower, count, depth, margin)
            if best is None or (score, index) < best[:2]:
                best = (score, index, path)
    assert best is not None  # 候補は空にならない
    return best[2], best[0]


def build_orthogonal_route(
    p1: Point,
    p2: Point,
    obstacles: list[Box],
    *,
    start: RouteEnd | None = None,
    end: RouteEnd | None = None,
    stub: float = ROUTE_STUB_MIN,
    padding: float = DEFAULT_PADDING,
    heads: tuple[float, float] = (0.0, 0.0),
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
            padding=padding,
            heads=heads,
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
