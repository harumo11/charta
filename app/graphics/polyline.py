"""折れ線の端の短縮と角丸（Qt 非依存）。

画面（`connector_item` / `line_hit`）と SVG（`svg_exporter`）が同じ関数を通ることで、
矢じりの下で縮める軸と角丸の形を一致させる。経路の計算自体は `routing.py` の責務。
"""

from __future__ import annotations

import math
from collections.abc import Callable, Sequence
from typing import Any

from app.graphics.arrows import arrow_visible, shorten_amount, unit_vector

Point = tuple[float, float]
#: ("M", p) / ("L", p) / ("C", c1, c2, p)
Segment = tuple[Any, ...]

# 角丸をやめて角のまま残す、直進と折り返しの角度しきい値（ラジアン）。
_STRAIGHT_EPS = 1e-6
_REVERSAL_EPS = 1e-3


def shorten_polyline(
    points: Sequence[Point], start_amount: float, end_amount: float
) -> list[Point]:
    """両端を内側へ縮めた点列を返す（矢じりの下に軸を潜らせない）。

    量が 0 以下、点が 2 未満、その端のセグメント長が 0 のときは、その端を動かさない。
    量はその端のセグメント長で頭打ちにする（超えると軸が角や反対の端を越えて折り返す）。
    2 点の折れ線で両端の合計が全長を超えるときは、比を保って全長に収める。
    向きは両端とも**元の**点列から取る。
    """
    result = list(points)
    if len(points) < 2:
        return result
    start_amount = max(min(start_amount, math.dist(points[0], points[1])), 0.0)
    end_amount = max(min(end_amount, math.dist(points[-2], points[-1])), 0.0)
    if len(points) == 2:
        total = start_amount + end_amount
        length = math.dist(points[0], points[1])
        if total > length > 0.0:
            start_amount *= length / total
            end_amount *= length / total
    if start_amount > 0.0:
        direction = unit_vector(points[0], points[1])
        if direction is not None:
            x, y = points[0]
            result[0] = (x + direction[0] * start_amount, y + direction[1] * start_amount)
    if end_amount > 0.0:
        direction = unit_vector(points[-2], points[-1])
        if direction is not None:
            x, y = points[-1]
            result[-1] = (x - direction[0] * end_amount, y - direction[1] * end_amount)
    return result


#: 矢じりの先端と向き `(tip, direction)`。
Head = tuple[Point, Point]

# これ未満の距離の 2 点は同じ点として扱う。
_COINCIDENT_EPS = 1e-9


def _coincident(points: Sequence[Point]) -> bool:
    return all(math.dist(points[0], q) < _COINCIDENT_EPS for q in points)


def simplify_polyline(points: Sequence[Point]) -> list[Point]:
    """連続する重複点と、同じ向きに直進するだけの中間点を取り除く。

    整列した orthogonal 経路は `[p1, 中点, 中点, p2]` になる。そのままだと端のセグメントが
    全長の半分しかなく、端の向きと短縮量が straight と食い違う。折り返しの頂点は残す。
    """
    distinct: list[Point] = []
    for point in points:
        if distinct and math.dist(distinct[-1], point) < _COINCIDENT_EPS:
            continue
        distinct.append(point)
    if len(distinct) < 3:
        return distinct
    result = [distinct[0]]
    for cur, nxt in zip(distinct[1:], distinct[2:], strict=False):
        u = unit_vector(result[-1], cur)
        v = unit_vector(cur, nxt)
        if u is not None and v is not None:
            straight = abs(u[0] * v[1] - u[1] * v[0]) < _STRAIGHT_EPS
            if straight and u[0] * v[0] + u[1] * v[1] > 0.0:
                continue
        result.append(cur)
    result.append(distinct[-1])
    return result


def arrow_axis(
    points: Sequence[Point], start_shape: str, end_shape: str, size: float, stroke_width: float
) -> tuple[list[Point], Head | None, Head | None]:
    """`(矢じりの下で縮めた軸の点列, 始端の矢じり, 終端の矢じり)`。

    line / arrow / connector の画面・当たり判定・SVG が共有する唯一の規則。
    矢じりを描かない端（"none"・サイズ 0）は None で、縮めない。軸の点列は次のどれか:

    - 通常: `simplify_polyline` した点列の両端を矢じりの分だけ縮めたもの。
    - **空**: 矢じりの分を縮めたら軸が残らなかった（矢じりだけを描く。軸を点として
      描くと、矢じりの後ろに線幅四方の切れ端が出る）。
    - 同じ点 2 個: 元の点列が全部同じ点（長さ 0）。矢じりは無い。
    """
    pts = [(float(x), float(y)) for x, y in points]
    if len(pts) < 2:
        return pts, None, None
    pts = simplify_polyline(pts)
    if len(pts) < 2:
        return [pts[0], pts[0]], None, None

    def head(shape: str, p_from: Point, tip: Point) -> Head | None:
        direction = unit_vector(p_from, tip)
        if direction is None or not arrow_visible(shape, size):
            return None
        return (tip, direction)

    start = head(start_shape, pts[1], pts[0])
    end = head(end_shape, pts[-2], pts[-1])
    axis = shorten_polyline(
        pts,
        shorten_amount(start_shape, size, stroke_width) if start else 0.0,
        shorten_amount(end_shape, size, stroke_width) if end else 0.0,
    )
    if _coincident(axis):
        axis = []
    return axis, start, end


def rounded_path(points: Sequence[Point], radius: float) -> list[Segment]:
    """折れ線の内側の頂点を円弧（3 次ベジエ近似）に置き換えたパス。

    各角が使うのは隣接セグメントの半分までなので、隣り合う角は重ならない。
    直進と折り返し、長さ 0 のセグメントに接する頂点は丸めない。
    """
    if not points:
        return []
    segments: list[Segment] = [("M", points[0])]
    # `not radius > 0.0` は NaN も角丸なしに落とす（手編集の project.json から届きうる）。
    if not radius > 0.0 or len(points) < 3:
        segments.extend(("L", p) for p in points[1:])
        return segments

    for a, p, b in zip(points, points[1:], points[2:], strict=False):
        u = unit_vector(a, p)
        v = unit_vector(p, b)
        if u is None or v is None:
            segments.append(("L", p))
            continue
        # acos(dot) は丸め誤差で定義域を外れうるので atan2 を使う。
        phi = math.atan2(abs(u[0] * v[1] - u[1] * v[0]), u[0] * v[0] + u[1] * v[1])
        if phi < _STRAIGHT_EPS or phi > math.pi - _REVERSAL_EPS:
            segments.append(("L", p))
            continue
        len_in = math.hypot(p[0] - a[0], p[1] - a[1])
        len_out = math.hypot(b[0] - p[0], b[1] - p[1])
        half_tan = math.tan(phi / 2.0)
        d = min(radius * half_tan, len_in / 2.0, len_out / 2.0)
        r = d / half_tan
        s = (p[0] - u[0] * d, p[1] - u[1] * d)
        e = (p[0] + v[0] * d, p[1] + v[1] * d)
        h = (4.0 / 3.0) * math.tan(phi / 4.0) * r
        c1 = (s[0] + u[0] * h, s[1] + u[1] * h)
        c2 = (e[0] - v[0] * h, e[1] - v[1] * h)
        segments.append(("L", s))
        segments.append(("C", c1, c2, e))
    segments.append(("L", points[-1]))
    return segments


def segments_to_svg_d(segments: Sequence[Segment], fmt: Callable[[float], str]) -> str:
    """セグメント列を SVG の `d` 属性値にする（各トークンを空白 1 個で連結）。"""
    tokens: list[str] = []
    for command, *points in segments:
        tokens.append(command)
        for x, y in points:
            tokens.append(fmt(x))
            tokens.append(fmt(y))
    return " ".join(tokens)


# --------------------------------------------------------------------------
# 経路上の位置（線のラベル。画面・SVG・ドラッグハンドルが共有する）
# --------------------------------------------------------------------------

# 頂点の判定と「より近い」の判定に使う許容幅(px)。割合 -> 距離の往復で生じる丸め誤差より
# 十分大きく、見た目には現れない大きさ。
_POSITION_EPS = 1e-7


def _segments(points: Sequence[Point]) -> list[tuple[Point, Point, Point, float]]:
    """長さ 0 を除いたセグメント列 `(始点, 終点, 単位方向, 長さ)`。"""
    result: list[tuple[Point, Point, Point, float]] = []
    for a, b in zip(points, points[1:], strict=False):
        length = math.dist(a, b)
        if length >= _COINCIDENT_EPS:
            result.append((a, b, ((b[0] - a[0]) / length, (b[1] - a[1]) / length), length))
    return result


def polyline_length(points: Sequence[Point]) -> float:
    """折れ線の全長。"""
    return sum(length for *_, length in _segments(points))


def length_outside_box(points: Sequence[Point], box: tuple[float, float, float, float]) -> float:
    """折れ線のうち、軸平行の矩形 `(x, y, w, h)` の外にある部分の長さ。"""
    x, y, w, h = box
    outside = 0.0
    for a, b, _direction, length in _segments(points):
        t0, t1 = 0.0, 1.0  # 矩形の内側にある媒介変数の区間（Liang-Barsky）
        for start, delta, low, high in (
            (a[0], b[0] - a[0], x, x + w),
            (a[1], b[1] - a[1], y, y + h),
        ):
            if delta == 0.0:
                if not low <= start <= high:
                    t1 = -1.0
                continue
            enter, leave = sorted(((low - start) / delta, (high - start) / delta))
            t0, t1 = max(t0, enter), min(t1, leave)
        outside += length * (1.0 - max(t1 - t0, 0.0))
    return outside


#: これより短いセグメントは、ラベルのずれ（法線）の向きに使わない（px）。既定サイズのラベル
#: （高さ約 32px）より短い段は、隣の長いセグメントの向きを借りる。わずかに段差のある
#: orthogonal コネクタで、段の法線（水平）に従ってラベルが線の上へ飛ぶのを防ぐ。
#: 長いセグメントが 1 本も無い短い経路では、最長のセグメントの向きを使う。
LABEL_NORMAL_MIN_SEGMENT = 32.0

_Segment = tuple[Point, Point, Point, float]


def _normal_direction(segments: Sequence[_Segment], index: int) -> Point:
    """`segments[index]` 上のラベルの法線を決める向き（`label_anchor` と射影が共有する）。

    十分長いセグメントは自分の向き。短いものは経路に沿って最も近い長いセグメントの向きを
    借りる（同距離なら手前）。長いセグメントが 1 本も無ければ、経路で最長のセグメントの
    向き（同じ長さなら手前）。
    """
    if segments[index][3] >= LABEL_NORMAL_MIN_SEGMENT:
        return segments[index][2]
    best: Point | None = None
    best_gap = math.inf
    for step in (-1, 1):  # 手前を先に見るので、同距離は手前が勝つ。
        gap = 0.0
        i = index + step
        while 0 <= i < len(segments) and gap < best_gap:
            if segments[i][3] >= LABEL_NORMAL_MIN_SEGMENT:
                best, best_gap = segments[i][2], gap
                break
            gap += segments[i][3]
            i += step
    if best is not None:
        return best
    longest = segments[0]
    for segment in segments[1:]:
        # 丸め誤差の差では入れ替えない（中点で 2 分割した同じ長さの足が 1ulp ずれうる）。
        if segment[3] > longest[3] + _POSITION_EPS:
            longest = segment
    return longest[2]


def _locate(segments: Sequence[_Segment], t: float) -> tuple[int, float]:
    """割合 t の位置がある `(セグメント番号, 始点からの距離)`。NaN の t は 0。"""
    t = min(t, 1.0) if t > 0.0 else 0.0
    remaining = t * sum(length for *_, length in segments)
    index = 0
    for index in range(len(segments)):
        if remaining <= segments[index][3] + _POSITION_EPS:
            break
        remaining -= segments[index][3]
    else:  # 丸め誤差で抜け切った場合は最後のセグメントの終点に寄せる。
        remaining = segments[index][3]
    return index, min(max(remaining, 0.0), segments[index][3])


def point_at_fraction(points: Sequence[Point], t: float) -> tuple[Point, Point]:
    """全長に対する割合 t（[0,1] にクランプ）の位置と、その位置のセグメントの単位方向ベクトル。

    - 長さ 0 のセグメントは飛ばす。頂点ちょうどのときは、そこで**終わる**セグメントの向き。
    - 全長が 0（点が 1 個・全点が同じ）なら (points[0], (1.0, 0.0))。点が無ければ
      ((0.0, 0.0), (1.0, 0.0))。
    - NaN の t は 0 として扱う（手編集の project.json から届きうる）。
    """
    if not points:
        return (0.0, 0.0), (1.0, 0.0)
    segments = _segments(points)
    if not segments:
        return (float(points[0][0]), float(points[0][1])), (1.0, 0.0)
    index, along = _locate(segments, t)
    a, _b, direction, _length = segments[index]
    return (a[0] + direction[0] * along, a[1] + direction[1] * along), direction


def left_normal(direction: Point) -> Point:
    """進行方向の左側を向く単位法線。(dx, dy) -> (dy, -dx)（画面座標は y が下向き）。"""
    return (direction[1], -direction[0])


def label_anchor(points: Sequence[Point], position: float, offset: float) -> Point:
    """ラベルの中心。`point_at_fraction` の位置から左法線の向きへ `offset` だけ離した点。

    法線の向きは `_normal_direction`（短いセグメントは隣の長いセグメントに倣う）。
    有限でない offset は 0 として扱う。
    """
    point, direction = point_at_fraction(points, position)
    if not math.isfinite(offset):
        offset = 0.0
    segments = _segments(points)
    if segments:
        direction = _normal_direction(segments, _locate(segments, position)[0])
    normal = left_normal(direction)
    return (point[0] + normal[0] * offset, point[1] + normal[1] * offset)


def project_onto_polyline(points: Sequence[Point], p: Point) -> tuple[float, float]:
    """p に最も近い経路上の点の割合 t と、その点の法線（`label_anchor` と同じ）の符号付き距離。

    `label_anchor(points, t, offset)` は、p の真横に足が下りる場合は p 自身を返す
    （端や角の外側では最も近い位置へ寄る）。同じ距離のセグメントが複数あるとき（頂点）は
    先の（そこで終わる）セグメントを採る。`point_at_fraction` が頂点で使う向きと同じで、
    符号付き距離が `label_anchor` の使う法線で測られる。全長 0 なら (0.5, 0.0)。
    """
    segments = _segments(points)
    total = sum(length for *_, length in segments)
    if not segments:
        return 0.5, 0.0
    best_distance = math.inf
    best = (0.5, 0.0)
    travelled = 0.0
    for index, (a, b, direction, length) in enumerate(segments):
        along = (p[0] - a[0]) * direction[0] + (p[1] - a[1]) * direction[1]
        along = min(max(along, 0.0), length)
        foot = b if along >= length else (a[0] + direction[0] * along, a[1] + direction[1] * along)
        distance = math.dist(p, foot)
        normal = left_normal(_normal_direction(segments, index))
        offset = (p[0] - foot[0]) * normal[0] + (p[1] - foot[1]) * normal[1]
        if distance < best_distance - _POSITION_EPS:
            best_distance = distance
            best = ((travelled + along) / total, offset)
        travelled += length
    return min(best[0], 1.0), best[1]
