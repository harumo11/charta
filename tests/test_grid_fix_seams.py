"""gap 0 のはみ出し塗り（GRID-2）と半透明のセル線（GRID-3）の回帰テスト。"""

from __future__ import annotations

from typing import Any

import numpy as np
import pytest
from PySide6.QtGui import QImage

from app.export.png_exporter import render_artboard_image
from app.graphics.grid import grid_ops
from app.model.document import Artboard, Document, Physical
from app.model.objects import BaseObject, new_object

K, W, N = "#000000", "#FFFFFF", None
_DIAG = [[K if r == c else W for c in range(6)] for r in range(6)]
_NULLS = [[W, W, W, W], [W, N, W, N], [W, W, W, W], [W, N, W, N]]
_X, _Y, _W, _H = 100.3, 60.7, 400.0, 280.0


def _doc(dpi: float, background: str, **kw: Any) -> tuple[Document, BaseObject]:
    doc = Document(
        artboard=Artboard(
            width_px=600,
            height_px=400,
            physical=Physical(width_mm=600 / 300 * 25.4, target_dpi=dpi),
            background=background,
        )
    )
    fields = {"x": _X, "y": _Y, "width": _W, "height": _H, **kw}
    obj = new_object("grid", doc.new_id(), **fields)
    doc.add_object(obj)
    return doc, obj


def _red(image: QImage) -> np.ndarray:
    image = image.convertToFormat(QImage.Format.Format_RGB32)
    data = np.frombuffer(image.constBits(), np.uint8)
    return data.reshape(image.height(), image.width(), 4)[:, :, 2].astype(int)


@pytest.mark.parametrize("dpi", [300, 100])  # 出力の拡大率 1 と 1/3
@pytest.mark.parametrize(("cells", "background"), [(_DIAG, W), (_NULLS, K)])
def test_white_edges_stay_white_at_gap_0(
    qapp: Any, cells: list, background: str, dpi: float
) -> None:
    """白いセルどうしの境界（角の近くを除く）に、隣の色や背景がにじまない。"""
    rotation = 30.0
    doc, _ = _doc(dpi, background, cells=cells, cell_gap=0.0, rotation=rotation)
    zoom = dpi / 300
    rows, cols = len(cells), len(cells[0])
    cw, ch = _W / cols, _H / rows
    margin = max(3.0, 3.0 / zoom)
    offsets = (-0.5 / zoom, 0.0, 0.5 / zoom)

    def white(i: int, j: int) -> bool:
        return i < rows and j < cols and cells[i][j] == W

    points: list[tuple[float, float]] = []
    for i in range(rows):
        for j in range(cols):
            if not white(i, j):
                continue
            x0, y0 = _X + j * cw, _Y + i * ch
            if white(i + 1, j):
                points += [
                    (u, y0 + ch + o)
                    for u in np.arange(x0 + margin, x0 + cw - margin, 0.7)
                    for o in offsets
                ]
            if white(i, j + 1):
                points += [
                    (x0 + cw + o, v)
                    for v in np.arange(y0 + margin, y0 + ch - margin, 0.7)
                    for o in offsets
                ]
    u, v = np.array(points).T
    cx, cy = _X + _W / 2, _Y + _H / 2
    t = np.radians(rotation)
    x = cx + (u - cx) * np.cos(t) - (v - cy) * np.sin(t)
    y = cy + (u - cx) * np.sin(t) + (v - cy) * np.cos(t)
    red = _red(render_artboard_image(doc, transparent=False))
    assert red[(y * zoom).astype(int), (x * zoom).astype(int)].min() >= 245


def test_bleed_is_capped_and_split_next_to_a_null_diagonal(qapp: Any) -> None:
    _, obj = _doc(300, W, cells=[[W, W], [W, N]], cell_gap=0.0)
    ops = grid_ops(obj, 100.0, 80.0)
    first = [r for op in ops for r in op.rects if r[:2] == (0.0, 0.0)]
    assert first == [(0.0, 0.0, 52.0, 40.0), (0.0, 0.0, 50.0, 42.0)]


def _translucent(gap: float, **kw: Any) -> tuple[Document, BaseObject]:
    return _doc(
        300,
        W,
        cells=[[N] * 2 for _ in range(2)],
        cell_gap=gap,
        cell_stroke=K,
        opacity=0.5,
        **kw,
    )


def test_translucent_line_crossings_are_not_darker(qapp: Any) -> None:
    doc, _ = _translucent(0.0, cell_stroke_width=6.0)
    red = _red(render_artboard_image(doc, transparent=False))
    mid_x, mid_y = int(_X + _W / 2), int(_Y + _H / 2)
    line = red[int(_Y + _H / 4), mid_x]
    assert 100 < line < 160
    assert red[mid_y, mid_x] == line


@pytest.mark.parametrize(("opacity", "expected"), [(0.5, True), (1.0, False)])
def test_overlapping_rects_are_drawn_one_by_one_when_translucent(
    qapp: Any, opacity: float, expected: bool
) -> None:
    """Qt の PDF は drawRects を 1 本のパスにするので、PNG / SVG と濃さがずれる。"""
    from app.scene.canvas_scene import CanvasScene

    doc, obj = _translucent(2.0, cell_stroke_width=6.0)
    obj.opacity = opacity
    scene = CanvasScene(doc)
    stroke_step = scene.item_for(obj)._build_steps()[-1]
    assert stroke_step.ordered is expected
