"""grid（色のついたセルの行列）の描画手順（Qt 非依存）。

画面・PNG・PDF（`GridItem`）と SVG（`svg_exporter`）は `grid_ops` の結果だけを描く。
セルの位置を別の式で計算しないこと。
"""

from __future__ import annotations

from typing import NamedTuple

from app.graphics.strokes import is_stroked, stroke_margin
from app.model.objects import BaseObject

Span = tuple[float, float]
#: 箱の左上を原点とする (x0, y0, x1, y1)。
Rect = tuple[float, float, float, float]
Cells = list[list[str | None]]

#: 大きさを省いて作るときのセルの一辺(px)。
DEFAULT_CELL_PX = 24.0
#: すき間が大きすぎるときも、セルに残す幅の割合（`length / n` に対する）。
_MIN_CELL_RATIO = 0.1
#: すき間 0 の塗りを隣の下へ伸ばす量の上限(px)。縮小表示で継ぎ目を隠せる最小限。
_BLEED_PX = 2.0


class GridOp(NamedTuple):
    """描画の 1 手順。`fill` と `stroke` はちょうど一方だけが値を持つ。"""

    rects: tuple[Rect, ...]  # `lines` を使うときは空
    radius: float  # 頭打ち済み
    fill: str | None
    stroke: str | None
    stroke_width: float
    lines: tuple[Rect, ...] = ()  # 線分 (x0, y0, x1, y1)。線端は四角
    overlapping: bool = False  # 隣り合う矩形の線が重なる
    ordered: bool = False  # はみ出し塗り: 矩形が重なるので順に 1 つずつ描く


def is_cell_color(cell: object) -> bool:
    """塗るセルか。型の壊れた値（`charta_exec` で書いた数値など）は塗らない。"""
    return isinstance(cell, str) and bool(cell)


def rows_of(cells: object) -> Cells:
    """`cells` を矩形の行列として読む唯一の入口。行列にならなければ `[]`。

    描画と SVG にはエラー経路が無いので、検証を通らない値（`Document.set_values`）も
    受ける。行でないものは空の行、短い行は None で埋める。矩形ならそのまま返す。
    """
    if not isinstance(cells, list | tuple) or not cells:
        return []
    lengths = [len(row) if isinstance(row, list | tuple) else None for row in cells]
    width = max((n for n in lengths if n is not None), default=0)
    if width == 0:
        return []
    if all(n == width for n in lengths):
        return cells  # type: ignore[return-value]
    rows = [list(row) if isinstance(row, list | tuple) else [] for row in cells]
    return [row + [None] * (width - len(row)) for row in rows]


def spans(length: float, count: int, gap: float) -> list[Span]:
    """長さ `length` を `count` 個に分けた各セルの (始点, 終点)。

    すき間が 0 なら隣のセルと同じ float を共有する（継ぎ目が出ない）。大きすぎる
    すき間は、セルに `length / count` の 1 割が残るところで頭打ちにする。
    """
    if count < 1 or length <= 0:
        return []
    g = 0.0
    if count > 1:
        g = min(max(gap, 0.0), (1.0 - _MIN_CELL_RATIO) * length / (count - 1))
    if g == 0:
        return [(i * length / count, (i + 1) * length / count) for i in range(count)]
    pitch = (length + g) / count
    return [(i * pitch, i * pitch + pitch - g) for i in range(count)]


def has_filled_cell(cells: object) -> bool:
    """塗ったセルが 1 つでもあるか。"""
    return any(is_cell_color(c) for row in rows_of(cells) for c in row)


def is_cell_stroked(obj: BaseObject) -> bool:
    """セルの線を描くか。"""
    stroke = getattr(obj, "cell_stroke", None)
    return bool(stroke) and float(getattr(obj, "cell_stroke_width", 0.0)) > 0.0


def has_cell_ink(obj: BaseObject) -> bool:
    """塗ったセルかセルの線があるか（無ければ当たり判定は外周だけ）。"""
    return is_cell_stroked(obj) or has_filled_cell(getattr(obj, "cells", None))


def ink_margin(obj: BaseObject) -> float:
    """線が箱の外へはみ出す量（外枠かセルの線の、太い方の半分）。"""
    cell = float(obj.cell_stroke_width) / 2.0 if is_cell_stroked(obj) else 0.0
    return max(stroke_margin(obj), cell)


def crisp_fills(obj: BaseObject, rotation: float) -> bool:
    """セルの塗りをアンチエイリアス無しで描くか（すき間 0 の継ぎ目を消す）。"""
    return obj.cell_gap <= 0 and obj.cell_radius <= 0 and rotation % 90 == 0


def hides_box(cells: object, gap: float, radius: float) -> bool:
    """箱の全面をセルが塗りきるか。壊れた行列・不揃いの行列は False。"""
    rows = rows_of(cells)
    if not rows or rows is not cells or gap > 0 or radius > 0:
        return False
    return all(is_cell_color(c) for row in rows for c in row)


def cell_color_at(
    cells: object, gap: float, width: float, height: float, px: float, py: float
) -> str | None:
    """箱の中の点 (px, py) を塗っているセルの色。null セル・すき間・外は None。"""
    rows = rows_of(cells)
    if not rows:
        return None
    for (y0, y1), row in zip(spans(height, len(rows), gap), rows, strict=False):
        if not y0 <= py <= y1:
            continue
        for (x0, x1), cell in zip(spans(width, len(rows[0]), gap), row, strict=False):
            if x0 <= px <= x1:
                return cell if is_cell_color(cell) else None
    return None


def natural_size(
    rows: int, cols: int, gap: float, width: float | None = None, height: float | None = None
) -> tuple[float, float]:
    """省かれた幅・高さ（None か 0）を、セルが正方形になるように決める。"""
    g = max(float(gap), 0.0)
    cell = DEFAULT_CELL_PX
    if width and not height:
        cell = max((width - (cols - 1) * g) / cols, 1.0)
    elif height and not width:
        cell = max((height - (rows - 1) * g) / rows, 1.0)
    return (
        width or cols * cell + (cols - 1) * g,
        height or rows * cell + (rows - 1) * g,
    )


def _plain_fills(rows: Cells, xs: list[Span], ys: list[Span], radius: float) -> list[GridOp]:
    """色ごとに 1 手順（出現順）。"""
    by_color: dict[str, list[Rect]] = {}
    for (y0, y1), row in zip(ys, rows, strict=True):
        for (x0, x1), cell in zip(xs, row, strict=True):
            if is_cell_color(cell):
                by_color.setdefault(cell, []).append((x0, y0, x1, y1))
    return [GridOp(tuple(r), radius, color, None, 0.0) for color, r in by_color.items()]


def _bleed_fills(rows: Cells, xs: list[Span], ys: list[Span]) -> list[GridOp]:
    """行優先に描き、右・下の隣の下へ少し伸ばす（隣が上から覆うので継ぎ目が出ない）。

    伸ばす量は半セルと `_BLEED_PX` の小さい方。長く伸ばすと、アンチエイリアスで
    隣どうしの境界に下の色の細い線が透ける（角のそばの約 2px には残る）。
    null セルの上と箱の外へは伸ばさない。色が変わるごとに手順を区切る。
    """

    def filled(i: int, j: int) -> bool:
        return i < len(ys) and j < len(xs) and is_cell_color(rows[i][j])

    runs: list[tuple[str, list[Rect]]] = []
    for i, (y0, y1) in enumerate(ys):
        for j, (x0, x1) in enumerate(xs):
            cell = rows[i][j]
            if not is_cell_color(cell):
                continue
            ex = min((x1 - x0) / 2.0, _BLEED_PX) if filled(i, j + 1) else 0.0
            ey = min((y1 - y0) / 2.0, _BLEED_PX) if filled(i + 1, j) else 0.0
            rects = [(x0, y0, x1 + ex, y1 + ey)]
            if ex and ey and not filled(i + 1, j + 1):
                # 1 枚だと角が斜めの null セルへはみ出すので、右と下に分ける。
                rects = [(x0, y0, x1 + ex, y1), (x0, y0, x1, y1 + ey)]
            if not runs or runs[-1][0] != cell:
                runs.append((cell, []))
            runs[-1][1].extend(rects)
    return [GridOp(tuple(r), 0.0, color, None, 0.0, ordered=True) for color, r in runs]


def grid_ops(obj: BaseObject, width: float, height: float) -> list[GridOp]:
    """描画手順（塗り → セルの線 → 外枠の順）。大きさが 0 以下なら空。"""
    if width <= 0 or height <= 0:
        return []
    ops: list[GridOp] = []
    rows = rows_of(obj.cells)
    if rows:
        xs = spans(width, len(rows[0]), obj.cell_gap)
        ys = spans(height, len(rows), obj.cell_gap)
        cell_w, cell_h = xs[0][1] - xs[0][0], ys[0][1] - ys[0][0]
        radius = max(min(obj.cell_radius, cell_w / 2.0, cell_h / 2.0), 0.0)
        seamless = obj.cell_gap <= 0 and radius <= 0
        if seamless and obj.opacity >= 1:
            ops = _bleed_fills(rows, xs, ys)
        else:
            ops = _plain_fills(rows, xs, ys, radius)
        if is_cell_stroked(obj):
            line_w = float(obj.cell_stroke_width)
            if seamless:
                lines = [(x, 0.0, x, height) for x in (0.0, *(x1 for _, x1 in xs))]
                lines += [(0.0, y, width, y) for y in (0.0, *(y1 for _, y1 in ys))]
                ops.append(GridOp((), 0.0, None, obj.cell_stroke, line_w, lines=tuple(lines)))
            else:
                rects = tuple((x0, y0, x1, y1) for y0, y1 in ys for x0, x1 in xs)
                gaps = [s[1][0] - s[0][1] for s in (xs, ys) if len(s) > 1]
                ops.append(
                    GridOp(
                        rects,
                        radius,
                        None,
                        obj.cell_stroke,
                        line_w,
                        overlapping=bool(gaps) and min(gaps) < line_w,
                    )
                )
    if is_stroked(obj):
        frame = ((0.0, 0.0, width, height),)
        ops.append(GridOp(frame, 0.0, None, obj.stroke, float(obj.stroke_width)))
    return ops
