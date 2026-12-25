"""T 字の矢じり `bar`・connector の始端矢じり/角丸の SVG 出力と、画面との一致。"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from typing import Any

import numpy as np
import pytest
from PySide6.QtCore import QByteArray, QRectF
from PySide6.QtGui import QColor, QImage, QPainter
from PySide6.QtSvg import QSvgRenderer

from app.export.png_exporter import render_artboard_image
from app.export.svg_exporter import document_to_svg
from app.graphics.arrows import bar_segment_ends
from app.model.document import Artboard, Document, Physical
from app.model.objects import ConnectorObject, LineObject, new_object
from app.model.properties import _ARROW_OPTIONS

_NS = "{http://www.w3.org/2000/svg}"
_PLACES = ["line_start", "line_end", "connector_start", "connector_end"]


def _doc() -> Document:
    # 76.2mm @ 100dpi = 300px。書き出し px とアートボード px が一致し、画素比較できる。
    return Document(
        artboard=Artboard(
            width_px=300,
            height_px=200,
            physical=Physical(width_mm=76.2, target_dpi=100),
            background="#FFFFFF",
        )
    )


def _place_doc(place: str, shape: str, *, cls: type = LineObject, dash: str = "solid") -> Document:
    """(60,100)-(240,100) の線を 1 本だけ持ち、`place` の端に `shape` を付けた文書。"""
    doc = _doc()
    heads = {"arrow_start": "none", "arrow_end": "none"}
    heads["arrow_start" if place.endswith("start") else "arrow_end"] = shape
    common: dict[str, Any] = {"stroke_width": 4.0, "arrow_size": 24.0, "dash": dash, **heads}
    if place.startswith("line"):
        obj: Any = cls(id=doc.new_id(), p1=[60.0, 100.0], p2=[240.0, 100.0], **common)
    else:
        obj = ConnectorObject(
            id=doc.new_id(),
            source_point=[60.0, 100.0],
            target_point=[240.0, 100.0],
            routing="straight",
            **common,
        )
    doc.add_object(obj)
    return doc


def _elements(svg: str) -> list[ET.Element]:
    return [e for e in ET.fromstring(svg).iter() if e.tag in (f"{_NS}path", f"{_NS}circle")]


@pytest.mark.parametrize("place", _PLACES)
@pytest.mark.parametrize("shape", [s for s in _ARROW_OPTIONS if s != "none"])
def test_every_head_adds_one_element(qapp: Any, place: str, shape: str) -> None:
    bare = _elements(document_to_svg(_place_doc(place, "none")))
    with_head = _elements(document_to_svg(_place_doc(place, shape)))
    assert len(with_head) == len(bare) + 1
    head = with_head[-1]
    assert head.tag == f"{_NS}{'circle' if shape == 'circle' else 'path'}"
    assert "stroke-dasharray" not in head.attrib


@pytest.mark.parametrize("place", _PLACES)
def test_bar_path_matches_shared_geometry(qapp: Any, place: str) -> None:
    head = _elements(document_to_svg(_place_doc(place, "bar", dash="dash")))[-1]
    at_start = place.endswith("start")
    tip = (60.0, 100.0) if at_start else (240.0, 100.0)
    direction = (-1.0, 0.0) if at_start else (1.0, 0.0)
    plus, minus = bar_segment_ends(tip, direction, 24.0, 4.0)
    assert head.get("d") == (f"M {plus[0]:.3f} {plus[1]:.3f} L {minus[0]:.3f} {minus[1]:.3f}")
    assert "stroke-dasharray" not in head.attrib
    assert head.get("fill") == "none"
    assert head.get("stroke") == "#000000"
    assert head.get("stroke-width") == "4.000"
    assert head.get("stroke-linecap") == "square"


def test_arrow_type_supports_bar_at_both_ends(qapp: Any) -> None:
    doc = _doc()
    doc.add_object(
        new_object(
            "arrow",
            doc.new_id(),
            p1=[60.0, 100.0],
            p2=[240.0, 100.0],
            arrow_start="bar",
            arrow_end="bar",
        )
    )
    body, end, start = _elements(document_to_svg(doc))
    # bar の中心は tip から 0.4 * size（既定 12）＋線幅（既定 2）だけ手前。軸もそこで止める。
    assert body.get("d") == "M 66.800 100.000 L 233.200 100.000"
    assert end.get("d", "").startswith("M 233.200")
    assert start.get("d", "").startswith("M 66.800")


def test_connector_start_head_follows_end_head_and_shortens_body(qapp: Any) -> None:
    doc = _doc()
    doc.add_object(
        ConnectorObject(
            id=doc.new_id(),
            source_point=[60.0, 100.0],
            target_point=[240.0, 100.0],
            routing="straight",
            arrow_start="triangle",
            arrow_end="circle",
            arrow_size=24.0,
        )
    )
    body, end, start = _elements(document_to_svg(doc))
    assert body.get("d") == "M 84.000 100.000 L 228.000 100.000"
    assert end.tag == f"{_NS}circle"
    assert start.get("d", "").startswith("M 60.000 100.000 L 84.000")


def _corner_doc(
    radius: float,
    *,
    dash: str = "solid",
    opacity: float = 1.0,
) -> Document:
    doc = _doc()
    doc.add_object(
        ConnectorObject(
            id=doc.new_id(),
            source_point=[30.0, 30.0],
            target_point=[270.0, 170.0],
            stroke_width=4.0,
            arrow_end="none",
            dash=dash,
            opacity=opacity,
            corner_radius=radius,
        )
    )
    return doc


def _body_d(svg: str) -> str:
    match = re.search(r'<path d="([^"]*)"', svg)
    assert match is not None
    return match.group(1)


def test_corner_radius_emits_curves_only_when_positive(qapp: Any) -> None:
    square = _body_d(document_to_svg(_corner_doc(0.0)))
    rounded = _body_d(document_to_svg(_corner_doc(30.0)))
    assert square.count(" L ") >= 2, "テスト前提: 経路に角がある"
    assert "C" not in square
    assert "C" in rounded


# --------------------------------------------------------------------------
# 画面（PNG と同じ経路）と SVG の画素一致
# --------------------------------------------------------------------------

#: 画面と SVG のラスタで「違う」と数えるチャンネル差と、許す画素数。
_CHANNEL_DIFF = 32
_MAX_MISMATCH = 2


def _rgb(image: QImage) -> np.ndarray:
    rgba = image.convertToFormat(QImage.Format.Format_RGBA8888)
    arr = np.frombuffer(bytes(rgba.constBits()), dtype=np.uint8)
    return arr.reshape(rgba.height(), rgba.bytesPerLine() // 4, 4)[:, : rgba.width(), :3].astype(
        int
    )


def _screen(doc: Document) -> np.ndarray:
    return _rgb(render_artboard_image(doc, transparent=False))


def _svg_raster(doc: Document) -> np.ndarray:
    renderer = QSvgRenderer(QByteArray(document_to_svg(doc).encode("utf-8")))
    assert renderer.isValid()
    image = QImage(300, 200, QImage.Format.Format_ARGB32)
    image.fill(QColor("#FFFFFF"))
    painter = QPainter(image)
    try:
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        renderer.render(painter, QRectF(0.0, 0.0, 300.0, 200.0))
    finally:
        painter.end()
    return _rgb(image)


def _mismatch(a: np.ndarray, b: np.ndarray) -> int:
    return int((np.abs(a - b).max(axis=-1) > _CHANNEL_DIFF).sum())


@pytest.mark.parametrize("dash", ["solid", "dash", "dot"])
@pytest.mark.parametrize("place", _PLACES)
def test_bar_screen_matches_svg(qapp: Any, place: str, dash: str) -> None:
    doc = _place_doc(place, "bar", dash=dash)
    screen = _screen(doc)
    assert _mismatch(screen, _svg_raster(doc)) <= _MAX_MISMATCH
    # 対照: この許容値は bar の有無を見分けられる。
    assert _mismatch(_svg_raster(doc), _svg_raster(_place_doc(place, "none", dash=dash))) > (
        3 * _MAX_MISMATCH
    )
    # 画面側も bar を実際に描いている（片方の経路が空でも通らないようにする）。
    bare = _screen(_place_doc(place, "none", dash=dash))
    assert _mismatch(screen, bare) > 3 * _MAX_MISMATCH


@pytest.mark.parametrize("place", ["line_start", "line_end", "connector_end"])
@pytest.mark.parametrize("shape", ["triangle", "open", "circle"])
def test_existing_heads_screen_matches_svg(qapp: Any, place: str, shape: str) -> None:
    """許容値の基準。第 1 弾より前からある形でも画面と SVG がこの範囲に収まる。"""
    doc = _place_doc(place, shape, dash="dash")
    assert _mismatch(_screen(doc), _svg_raster(doc)) <= _MAX_MISMATCH


@pytest.mark.parametrize("shape", ["triangle", "open", "circle"])
def test_connector_start_head_screen_matches_svg(qapp: Any, shape: str) -> None:
    doc = _place_doc("connector_start", shape, dash="dash")
    assert _mismatch(_screen(doc), _svg_raster(doc)) <= _MAX_MISMATCH


@pytest.mark.parametrize("opacity", [1.0, 0.5])
@pytest.mark.parametrize("dash", ["solid", "dash", "dot"])
def test_rounded_connector_screen_matches_svg(qapp: Any, dash: str, opacity: float) -> None:
    doc = _corner_doc(30.0, dash=dash, opacity=opacity)
    # 半透明は黒との差が半分になるので、しきい値 96 のままでも線の有無は数えられる。
    screen = _screen(doc)
    assert _mismatch(screen, _svg_raster(doc)) <= _MAX_MISMATCH
    # 画面側も実際に角を丸めている。
    square = _screen(_corner_doc(0.0, dash=dash, opacity=opacity))
    assert _mismatch(screen, square) > 3 * _MAX_MISMATCH


def test_rounding_control_is_distinguishable(qapp: Any) -> None:
    """対照: 上の許容値は角丸と直角を見分けられる（両方とも SVG 側のラスタ）。"""
    rounded = _svg_raster(_corner_doc(30.0))
    square = _svg_raster(_corner_doc(0.0))
    assert _mismatch(rounded, square) > 3 * _MAX_MISMATCH
