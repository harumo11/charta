"""経由点の画面操作の幾何（Qt 非依存）。

「経路の直線 1 本をつまんで法線方向へずらす」操作を、経由点の列の書き換えに直す。
経路は解かない（`routing.connector_path` の区間の点列を受け取る）。
"""

from __future__ import annotations

import math
from collections.abc import Callable, Sequence
from dataclasses import dataclass

from app.graphics.polyline import simplify_polyline

Point = tuple[float, float]
#: 経路の頂点と、その点にある経由点の添字（折れ点は空。重なる経由点は複数）。
Vertex = tuple[Point, tuple[int, ...]]

_EPS = 1e-6


@dataclass(frozen=True)
class Run:
    """まっすぐ続く 1 本。`first`..`last` は `route_vertices` の添字。"""

    first: int
    last: int
    horizontal: bool


def route_vertices(legs: Sequence[Sequence[Point]]) -> list[Vertex]:
    """区間の点列（`ConnectorPath.legs`）の折れ点と経由点を、経路の順に並べる。両端を含む。

    区間 k の終点が経由点 k（飛ばした点の区間は `[w, w]`）。直進するだけの点は、
    経由点でなければ落とす。
    """
    count = len(legs) - 1
    out: list[Vertex] = [(legs[0][0], ())]
    for k, leg in enumerate(legs):
        for p in leg[1:]:
            if math.dist(p, out[-1][0]) >= _EPS:
                out.append((p, ()))
        if k < count:
            out[-1] = (out[-1][0], (*out[-1][1], k))
    i = 1
    while i < len(out) - 1:
        (a, _), (p, indices), (b, _) = out[i - 1 : i + 2]
        u, v = (p[0] - a[0], p[1] - a[1]), (b[0] - p[0], b[1] - p[1])
        if not indices and abs(u[0] * v[1] - u[1] * v[0]) < _EPS and u[0] * v[0] + u[1] * v[1] > 0:
            del out[i]
        else:
            i += 1
    return out


def straight_runs(vertices: Sequence[Vertex]) -> list[Run]:
    """頂点列を、同じ向きに続く直線ごとに分ける（折り返しは別の 1 本）。"""
    runs: list[Run] = []
    previous: tuple[bool, bool] | None = None
    for i in range(len(vertices) - 1):
        a, b = vertices[i][0], vertices[i + 1][0]
        horizontal = abs(b[0] - a[0]) >= abs(b[1] - a[1])
        direction = (horizontal, b[0] > a[0] if horizontal else b[1] > a[1])
        if direction == previous:
            runs[-1] = Run(runs[-1].first, i + 1, horizontal)
        else:
            runs.append(Run(i, i + 1, horizontal))
        previous = direction
    return runs


def shift_run(
    vertices: Sequence[Vertex], run: Run, delta: float, inset: float
) -> tuple[list[Point], list[bool], tuple[Point, Point]]:
    """`run` を法線方向へ `delta` ずらした形を作る経由点の列。

    戻り値は `(経由点の列, 前からあった経由点か, ずらした直線の両端)`。前からあった経由点は
    数も順も保つ（直線の上のものは一緒に動く）。端につながる直線は、端点を動かさず
    `min(inset, 長さ/4)` だけ内側の点からずらす。
    """

    def move(p: Point) -> Point:
        return (p[0], p[1] + delta) if run.horizontal else (p[0] + delta, p[1])

    end = len(vertices) - 1
    a, b = vertices[run.first][0], vertices[run.last][0]
    length = math.dist(a, b)
    step = min(inset, length / 4.0)
    ux, uy = (b[0] - a[0]) / length, (b[1] - a[1]) / length

    points: list[Point] = []
    old: list[bool] = []

    def emit(p: Point, indices: tuple[int, ...]) -> None:
        for _ in range(max(1, len(indices))):
            points.append(p)
            old.append(bool(indices))

    def emit_old(p: Point, indices: tuple[int, ...]) -> None:
        if indices:
            emit(p, indices)

    emit_old(*vertices[0])
    for vertex in vertices[1 : run.first]:
        emit(*vertex)
    if run.first == 0:
        head = move((a[0] + ux * step, a[1] + uy * step))
        emit(head, ())
    else:
        head = move(a)
        emit(head, vertices[run.first][1])
    for p, indices in vertices[run.first + 1 : run.last]:
        emit(move(p), indices)
    if run.last == end:
        tail = move((b[0] - ux * step, b[1] - uy * step))
        emit(tail, ())
    else:
        tail = move(b)
        emit(tail, vertices[run.last][1])
    for vertex in vertices[run.last + 1 : end]:
        emit(*vertex)
    emit_old(*vertices[end])
    return points, old, (head, tail)


def same_route(a: Sequence[Point], b: Sequence[Point]) -> bool:
    return len(a) == len(b) and all(math.dist(p, q) < _EPS for p, q in zip(a, b, strict=True))


def prune(
    solve: Callable[[list[Point]], Sequence[Point]],
    points: Sequence[Point],
    old: Sequence[bool],
    grabbed: Sequence[Point],
) -> list[Point]:
    """外しても経路が変わらない点を落とす。前からあった経由点（`old`）は落とさない。

    掴んだ直線（`grabbed`）から遠い点を先に試す。1 点は必ず残す。
    """
    route = solve(list(points))
    kept = list(range(len(points)))
    candidates = [i for i in kept if not old[i]]
    for i in sorted(candidates, key=lambda i: -min(math.dist(points[i], g) for g in grabbed)):
        rest = [points[j] for j in kept if j != i]
        if rest and same_route(solve(rest), route):
            kept.remove(i)
    return [points[j] for j in kept]


def longest_clear_run(
    points: Sequence[Point], *boxes: tuple[float, float, float, float] | None
) -> tuple[Point, Point] | None:
    """`points` の直線区間から `boxes`（x, y, w, h）の内側を除いた、いちばん長い 1 本。

    同じ長さなら始端に近い方。長さのある部分が無ければ None。
    """
    line = simplify_polyline(points)
    best: tuple[Point, Point] | None = None
    best_length = _EPS
    for a, b in zip(line, line[1:], strict=False):
        length = math.dist(a, b)
        cuts = [(0.0, 1.0)]
        for box in boxes:
            if box is None:
                continue
            t0, t1 = 0.0, 1.0
            for axis in (0, 1):
                lo, hi = box[axis], box[axis] + box[axis + 2]
                d = b[axis] - a[axis]
                if abs(d) < _EPS:
                    if not lo < a[axis] < hi:
                        t0, t1 = 1.0, 0.0
                    continue
                enter, leave = sorted(((lo - a[axis]) / d, (hi - a[axis]) / d))
                t0, t1 = max(t0, enter), min(t1, leave)
            if t0 < t1:
                cuts = [
                    piece
                    for s0, s1 in cuts
                    for piece in ((s0, min(s1, t0)), (max(s0, t1), s1))
                    if piece[0] < piece[1]
                ]
        for t0, t1 in cuts:
            visible = (t1 - t0) * length
            if visible > best_length + (_EPS if best is not None else 0.0):
                best_length = visible
                best = (
                    (a[0] + (b[0] - a[0]) * t0, a[1] + (b[1] - a[1]) * t0),
                    (a[0] + (b[0] - a[0]) * t1, a[1] + (b[1] - a[1]) * t1),
                )
    return best
