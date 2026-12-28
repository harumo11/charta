"""grid の書き出し（PNG の継ぎ目・SVG の属性・PDF）。"""

from __future__ import annotations

import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from PySide6.QtCore import QByteArray
from PySide6.QtSvg import QSvgRenderer

from app.export.pdf_exporter import export_pdf
from app.export.png_exporter import render_artboard_image
from app.export.svg_exporter import document_to_svg
from app.model.document import Artboard, Document, Physical
from app.model.objects import BaseObject, new_object

A, B = "#FFFF00", "#FFFFFF"
_SVG = "{http://www.w3.org/2000/svg}"


def _doc(**kw: Any) -> tuple[Document, BaseObject]:
    doc = Document(
        artboard=Artboard(
            width_px=200,
            height_px=200,
            physical=Physical(width_mm=50.8, target_dpi=100),
            background="#000000",
        )
    )
    fields = {"x": 40.3, "y": 40.7, "width": 100.0, "height": 90.0, **kw}
    obj = new_object("grid", doc.new_id(), **fields)
    doc.add_object(obj)
    return doc, obj


def _checker(rows: int = 9, cols: int = 7) -> list[list[str]]:
    return [[A if (r + c) % 2 else B for c in range(cols)] for r in range(rows)]


@pytest.mark.parametrize("rotation", [0.0, 30.0])
def test_no_dark_seam_inside_the_grid(qapp: Any, rotation: float) -> None:
    doc, obj = _doc(cells=_checker(), cell_gap=0.0, rotation=rotation)
    image = render_artboard_image(doc, transparent=False)
    scale = image.width() / 200.0
    cx, cy = obj.x + obj.width / 2, obj.y + obj.height / 2
    t = np.radians(rotation)
    dark = 0
    for u in np.arange(-obj.width / 2 + 2, obj.width / 2 - 2, 0.5):
        for v in np.arange(-obj.height / 2 + 2, obj.height / 2 - 2, 0.5):
            x = cx + u * np.cos(t) - v * np.sin(t)
            y = cy + u * np.sin(t) + v * np.cos(t)
            colour = image.pixelColor(int(x * scale), int(y * scale))
            dark += colour.red() < 250 or colour.green() < 250
    assert dark == 0


def test_ragged_cells_export_without_errors(qapp: Any, tmp_path: Path) -> None:
    doc, obj = _doc(cell_stroke="#000000")
    for cells in ([[A], 5, [A, B, 7]], [[], [A], [B]]):
        obj.cells = cells
        ET.fromstring(document_to_svg(doc))
        assert not render_artboard_image(doc).isNull()


@pytest.mark.parametrize(
    ("kw", "expected"),
    [
        ({"cell_gap": 0.0}, True),
        ({"cell_gap": 0.0, "rotation": 90.0}, True),
        ({"cell_gap": 0.0, "rotation": 30.0}, False),
        ({"cell_gap": 2.0}, False),
        ({"cell_gap": 0.0, "cell_radius": 3.0}, False),
    ],
)
def test_crisp_edges(qapp: Any, kw: dict[str, Any], expected: bool) -> None:
    doc, _ = _doc(cells=_checker(), **kw)
    assert ("crispEdges" in document_to_svg(doc)) is expected


def test_opacity_is_on_the_primitives(qapp: Any) -> None:
    doc, _ = _doc(cells=_checker(2, 2), opacity=0.5, stroke="#FF0000", cell_stroke="#000000")
    root = ET.fromstring(document_to_svg(doc))
    outer = next(g for g in root.iter(f"{_SVG}g") if "transform" in g.attrib)
    assert "opacity" not in outer.attrib
    paths = list(outer.iter(f"{_SVG}path"))
    assert paths and all(p.get("opacity") == "0.500" for p in paths)


def test_overlapping_strokes_become_one_rect_per_cell(qapp: Any) -> None:
    kw: dict[str, Any] = {"cell_stroke": "#000000", "cell_stroke_width": 4.0, "cell_gap": 2.0}
    doc, _ = _doc(cells=_checker(2, 3), opacity=0.5, **kw)
    rects = [r for r in ET.fromstring(document_to_svg(doc)).iter(f"{_SVG}rect") if "x" in r.attrib]
    assert len([r for r in rects if r.get("opacity") == "0.500"]) == 6
    opaque, _ = _doc(cells=_checker(2, 3), **kw)
    assert 'fill="none"' in document_to_svg(opaque)
    assert "<g fill" not in document_to_svg(opaque)


def test_svg_is_renderable_and_pdf_exports(qapp: Any, tmp_path: Path) -> None:
    doc, _ = _doc(cells=_checker(), cell_radius=3.0, cell_stroke="#000000", stroke="#FF0000")
    assert QSvgRenderer(QByteArray(document_to_svg(doc).encode())).isValid()
    out = tmp_path / "grid.pdf"
    export_pdf(doc, str(out))
    assert out.stat().st_size > 0
