"""折れ線の端の短縮と角丸（Qt 非依存）。

画面（`connector_item` / `line_hit`）と SVG（`svg_exporter`）が同じ関数を通ることで、
矢じりの下で縮める軸と角丸の形を一致させる。経路の計算自体は `routing.py` の責務。
"""

from __future__ import annotations

import math
from collections.abc import Callable, Sequence
from typing import Any

from app.graphics.arrows import unit_vector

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
    量がセグメント長を超えても切り詰めない。向きは両端とも**元の**点列から取る。
    """
    result = list(points)
    if len(points) < 2:
        return result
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


def rounded_path(points: Sequence[Point], radius: float) -> list[Segment]:
    """折れ線の内側の頂点を円弧（3 次ベジエ近似）に置き換えたパス。

    各角が使うのは隣接セグメントの半分までなので、隣り合う角は重ならない。
    直進と折り返し、長さ 0 のセグメントに接する頂点は丸めない。
    """
    if not points:
        return []
    segments: list[Segment] = [("M", points[0])]
    if radius <= 0.0 or len(points) < 3:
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
