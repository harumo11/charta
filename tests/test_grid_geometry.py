"""`app/graphics/grid.py`（セルの位置・描画手順・自然寸法）。"""

from __future__ import annotations

import re
import subprocess
import sys
from typing import Any

import pytest

from app.agent import schema
from app.graphics.grid import (
    cell_color_at,
    grid_ops,
    hides_box,
    natural_size,
    rows_of,
    spans,
)
from app.model.objects import BaseObject, new_object

A, B = "#112233", "#AABBCC"


def _grid(cells: Any, **kw: Any) -> BaseObject:
    obj = new_object("grid", 1, **kw)
    obj.cells = cells
    return obj


def test_neighbours_share_the_same_float_without_a_gap() -> None:
    for length, count in ((100.0, 3), (317.3, 24), (1.0, 7)):
        s = spans(length, count, 0.0)
        assert all(s[i][1] == s[i + 1][0] for i in range(count - 1))
        assert s[0][0] == 0.0 and s[-1][1] == length


def test_gap_and_clamp() -> None:
    s = spans(100.0, 4, 4.0)
    assert s[1][0] - s[0][1] == pytest.approx(4.0)
    assert s[-1][1] == pytest.approx(100.0)
    huge = spans(100.0, 4, 1e6)
    assert all(x1 - x0 >= 0.1 * 100.0 / 4 - 1e-9 for x0, x1 in huge)
    assert spans(10.0, 1, 50.0) == [(0.0, 10.0)]
    assert spans(0.0, 3, 1.0) == [] and spans(10.0, 0, 1.0) == []


def test_op_order_and_one_fill_per_colour() -> None:
    obj = _grid([[A, B], [B, A]], cell_stroke="#000000", stroke="#FF0000")
    ops = grid_ops(obj, 100.0, 100.0)
    assert [(op.fill, op.stroke) for op in ops] == [
        (A, None),
        (B, None),
        (None, "#000000"),
        (None, "#FF0000"),
    ]
    assert len(ops[0].rects) == 2 and ops[-1].rects == ((0.0, 0.0, 100.0, 100.0),)


@pytest.mark.parametrize(
    "cells",
    [
        [[A] * 4 for _ in range(3)],
        [[A, B, A], [B, None, A], [A, A, A]],
        [[A, A], [A, None]],
        [[None, A], [A, A]],
        [[A, None, A], [None, A, None], [A, None, A]],
    ],
)
def test_bleed_never_covers_null_cells_and_is_covered_later(cells: list) -> None:
    obj = _grid(cells, cell_gap=0.0)
    w, h = 120.0, 90.0
    xs, ys = spans(w, len(cells[0]), 0.0), spans(h, len(cells), 0.0)
    rects = [(r, op.fill) for op in grid_ops(obj, w, h) for r in op.rects if op.ordered]
    base = [
        (x0, y0, x1, y1, c)
        for (y0, y1), row in zip(ys, cells, strict=True)
        for (x0, x1), c in zip(xs, row, strict=True)
    ]

    def overlap(a: tuple, b: tuple) -> bool:
        return min(a[2], b[2]) - max(a[0], b[0]) > 1e-9 and min(a[3], b[3]) - max(a[1], b[1]) > 1e-9

    order = [b for b in base if b[4] is not None]  # 行優先
    # 1 セルは 1 枚か 2 枚の矩形。持ち主は左上の点で決まる。
    owners = {b[:2]: b for b in order}
    assert {r[:2] for r, _ in rects} == set(owners)
    col = {x0: j for j, (x0, _) in enumerate(xs)}
    row = {y0: i for i, (y0, _) in enumerate(ys)}

    def filled(i: int, j: int) -> bool:
        return i < len(ys) and j < len(xs) and cells[i][j] is not None

    for key, b in owners.items():
        i, j = row[b[1]], col[b[0]]
        split = filled(i, j + 1) and filled(i + 1, j) and not filled(i + 1, j + 1)
        assert sum(r[:2] == key for r, _ in rects) == (2 if split else 1)
    for rect, _ in rects:
        own = owners[rect[:2]]
        i = order.index(own)
        assert rect[0] >= 0 and rect[1] >= 0 and rect[2] <= w and rect[3] <= h
        for other in base:
            if other[:4] == own[:4] or not overlap(rect, other):
                continue
            assert other[4] is not None, "null セルへ伸びている"
            assert order.index(other) > i, "後で覆われないはみ出し"


def test_no_bleed_when_translucent() -> None:
    ops = grid_ops(_grid([[A, A]], cell_gap=0.0, opacity=0.5), 10.0, 5.0)
    assert not ops[0].ordered and ops[0].rects == ((0.0, 0.0, 5.0, 5.0), (5.0, 0.0, 10.0, 5.0))


@pytest.mark.parametrize(
    "cells",
    [None, 5, "x", [], [[]], [1, [A]], [[A], [A, B]], [[], [A]], [[], [A], [B]], [[5, {}, A]]],
)
def test_malformed_cells_raise_nothing(cells: Any) -> None:
    obj = _grid(cells, stroke="#000000", cell_stroke="#000000", cell_gap=0.0)
    ops = grid_ops(obj, 50.0, 50.0)
    assert ops[-1].stroke == "#000000"  # 外枠は常に描く
    cell_color_at(cells, 0.0, 50.0, 50.0, 1.0, 1.0)
    assert hides_box(cells, 0.0, 0.0) is False


def test_rows_of_pads_and_keeps_regular_input() -> None:
    cells = [[A, B], [B, A]]
    assert rows_of(cells) is cells
    assert rows_of([[A], 3, [A, B]]) == [[A, None], [None, None], [A, B]]
    assert rows_of([[], []]) == []
    assert hides_box(cells, 0.0, 0.0) and not hides_box(cells, 1.0, 0.0)
    assert not hides_box(cells, 0.0, 2.0) and not hides_box([[A, None]], 0.0, 0.0)


def test_schema_note_box_formula_matches_spans() -> None:
    assert "px = (width + cell_gap) / cols" in schema._GRID_NOTE
    assert "[x + c*px, y + r*py, px - cell_gap, py - cell_gap]" in schema._GRID_NOTE
    for width, cols, gap in ((300.0, 7, 0.0), (300.0, 7, 3.5), (101.0, 24, 1.0)):
        px = (width + gap) / cols
        for c, (x0, x1) in enumerate(spans(width, cols, gap)):
            assert x0 == pytest.approx(c * px)
            assert x1 - x0 == pytest.approx(px - gap)


def test_grid_lines_without_a_gap_and_overlapping_flag() -> None:
    obj = _grid([[A] * 4 for _ in range(3)], cell_gap=0.0, cell_stroke="#000000")
    lines = grid_ops(obj, 40.0, 30.0)[-1]
    assert not lines.rects and len(lines.lines) == 4 + 3 + 2

    def overlapping(cells: list, gap: float, width: float) -> bool:
        obj = _grid(cells, cell_gap=gap, cell_stroke="#000000", cell_stroke_width=width)
        return grid_ops(obj, 100.0, 100.0)[-1].overlapping

    assert overlapping([[A, A]], 1.0, 2.0)
    assert not overlapping([[A, A]], 3.0, 2.0)
    assert not overlapping([[A]], 0.5, 2.0)


def test_cell_color_at() -> None:
    cells = [[A, None], [B, A]]
    args = (cells, 10.0, 110.0, 110.0)
    assert cell_color_at(*args, 5.0, 5.0) == A
    assert cell_color_at(*args, 80.0, 5.0) is None  # null
    assert cell_color_at(*args, 55.0, 5.0) is None  # すき間
    assert cell_color_at(*args, 200.0, 5.0) is None  # 外
    assert cell_color_at(*args, 5.0, 80.0) == B


def test_natural_size() -> None:
    assert natural_size(2, 3, 2.0) == (3 * 24 + 4, 2 * 24 + 2)
    assert natural_size(2, 3, 2.0, width=304.0) == (304.0, 2 * 100 + 2)
    assert natural_size(2, 3, 2.0, height=102.0) == (3 * 50 + 4, 102.0)
    assert natural_size(2, 3, 2.0, width=10.0, height=20.0) == (10.0, 20.0)
    assert natural_size(2, 3, 2.0, width=0, height=None) == natural_size(2, 3, 2.0)


def test_no_fill_or_cell_stroke_without_size() -> None:
    obj = _grid([[A]], stroke="#000000")
    assert grid_ops(obj, 0.0, 10.0) == [] and grid_ops(obj, 10.0, -1.0) == []


def test_module_does_not_import_qt() -> None:
    code = "import sys, app.graphics.grid; print(any(m.startswith('PySide6') for m in sys.modules))"
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    assert re.fullmatch(r"False\s*", out.stdout)
