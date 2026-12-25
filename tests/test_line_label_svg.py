"""line / arrow / connector のラベルの SVG 出力（契約 §2.6）。

構造（`<g translate>` の中身・不透明度の規則）と、画面（PNG と同じ経路）との画素比較。
"""

from __future__ import annotations

import re
from typing import Any

import numpy as np
import pytest
from PySide6.QtCore import QByteArray, QRectF
from PySide6.QtGui import QColor, QImage, QPainter
from PySide6.QtSvg import QSvgRenderer

from app.export.line_label import label_text_object
from app.export.pdf_exporter import export_pdf
from app.export.png_exporter import render_artboard_image
from app.export.svg_exporter import document_to_svg
from app.graphics.routing import (
    build_routing,
    connector_endpoints_from_model,
    line_endpoints_from_model,
)
from app.model.document import Artboard, Document, Physical
from app.model.objects import BaseObject, new_object
from app.scene.canvas_scene import CanvasScene

_LABELLED_KINDS = ["line", "arrow", "connector"]


def _doc() -> Document:
    physical = Physical(width_mm=25.4, target_dpi=300)  # 書き出し 300px
    return Document(artboard=Artboard(width_px=300, height_px=200, physical=physical))


def _add(doc: Document, kind: str, **kwargs: Any) -> BaseObject:
    if kind == "connector":
        kwargs.setdefault("source_point", [40.0, 40.0])
        kwargs.setdefault("target_point", [260.0, 160.0])
    else:
        kwargs.setdefault("p1", [40.0, 100.0])
        kwargs.setdefault("p2", [260.0, 100.0])
    obj = new_object(kind, doc.new_id(), **kwargs)
    doc.objects.append(obj)
    return obj


def _points(doc: Document, obj: Any) -> list[tuple[float, float]]:
    if obj.type == "connector":
        source, target = connector_endpoints_from_model(doc, obj)
        return build_routing(source, target, obj.routing, [])
    return list(line_endpoints_from_model(doc, obj))


def _label_group(svg: str) -> tuple[float, float, str]:
    """ラベルの `<g transform="translate(x,y)">` の (x, y, 中身)。"""
    match = re.search(r'<g transform="translate\(([-\d.]+),([-\d.]+)\)">(.*?)</g>', svg, re.DOTALL)
    assert match is not None, svg
    return float(match.group(1)), float(match.group(2)), match.group(3)


# -- 構造 ---------------------------------------------------------------------


@pytest.mark.parametrize("outline", [False, True])
@pytest.mark.parametrize("kind", _LABELLED_KINDS)
def test_label_is_emitted_after_the_line(qapp: Any, kind: str, outline: bool) -> None:
    doc = _doc()
    obj = _add(doc, kind, label="yes", label_position=0.3, label_offset=[0.0, -12.0])
    svg = document_to_svg(doc, outline_text=outline)
    x, y, inner = _label_group(svg)

    expected = label_text_object(obj, _points(doc, obj))
    assert expected is not None
    assert x == pytest.approx(expected.x, abs=5e-4)
    assert y == pytest.approx(expected.y, abs=5e-4)

    rect = f'<rect x="0" y="0" width="{expected.width:.3f}" height="{expected.height:.3f}"'
    assert inner.startswith(rect + ' fill="#FFFFFF"/>')
    if outline:
        assert "<text" not in svg
        assert '<path d="M' in inner and 'fill="#000000"' in inner
    else:
        assert "<text " in inner and ">yes</tspan>" in inner
    # 線はラベルより前（下）にある。
    assert svg.index("<path ") < svg.index('<g transform="translate(')
    assert "opacity" not in svg


def test_label_without_background_has_no_rect(qapp: Any) -> None:
    doc = _doc()
    _add(doc, "line", label="yes", label_background=None)
    assert "<rect" not in _label_group(document_to_svg(doc))[2]


def test_label_is_escaped_and_multiline(qapp: Any) -> None:
    doc = _doc()
    _add(doc, "arrow", label="a<b & c\n2nd")
    inner = _label_group(document_to_svg(doc))[2]
    assert ">a&lt;b &amp; c</tspan>" in inner
    assert ">2nd</tspan>" in inner


@pytest.mark.parametrize("outline", [False, True])
@pytest.mark.parametrize("background", ["#FFFFFF", None])
@pytest.mark.parametrize("kind", _LABELLED_KINDS)
def test_translucent_label_gets_opacity_per_element(
    qapp: Any, kind: str, background: str | None, outline: bool
) -> None:
    doc = _doc()
    _add(doc, kind, label="yes", label_background=background, opacity=0.5)
    svg = document_to_svg(doc, outline_text=outline)
    inner = _label_group(svg)[2]

    # 軸と矢じりだけが 1 つの <g opacity> に入り、ラベルはその外にある。
    group = re.search(r'<g opacity="0\.500">(.*?)</g>', svg, re.DOTALL)
    assert group is not None
    assert "<path " in group.group(1)
    assert "<g" not in group.group(1) and "<rect" not in group.group(1)
    assert group.end() == svg.index('<g transform="translate(')

    glyph = "<path " if outline else "<text "
    elements = [glyph] + (["<rect "] if background else [])
    for tag in elements:
        start = inner.index(tag)
        assert 'opacity="0.500"' in inner[start : inner.index(">", start) + 1]
    assert inner.count('opacity="0.500"') == len(elements)


@pytest.mark.parametrize("opacity", [1.0, 0.5])
@pytest.mark.parametrize("kind", _LABELLED_KINDS)
def test_empty_label_leaves_the_svg_unchanged(qapp: Any, kind: str, opacity: float) -> None:
    plain = _doc()
    _add(plain, kind, opacity=opacity)
    styled = _doc()
    _add(
        styled,
        kind,
        opacity=opacity,
        label="",
        label_position=0.1,
        label_offset=[0.0, -40.0],
        label_bold=True,
        label_italic=True,
        label_font_size=60.0,
        label_color="#FF0000",
        label_background="#00FF00",
    )
    svg = document_to_svg(plain)
    assert document_to_svg(styled) == svg
    assert "translate(" not in svg and "<text" not in svg
    assert svg.count("<g") == (0 if opacity == 1.0 else 1)


def test_hidden_line_has_no_label(qapp: Any) -> None:
    doc = _doc()
    _add(doc, "line", label="yes", visible=False)
    assert "yes" not in document_to_svg(doc)


# -- 画面と SVG の画素比較 ----------------------------------------------------


def _pixels(image: QImage) -> np.ndarray:
    converted = image.convertToFormat(QImage.Format.Format_RGB32)
    data = np.frombuffer(converted.constBits(), dtype=np.uint8)
    return data.reshape(converted.height(), converted.width(), 4)[..., :3].astype(int)


def _flatten_tspans(svg: str) -> str:
    """`<tspan x y>` を 1 行 1 個の `<text x y>` に書き換える（意味は同じ）。

    QSvgRenderer は tspan の x / y を無視して原点に描くので、そのままでは比べられない。
    """

    def split(match: re.Match[str]) -> str:
        attrs = match.group(1)
        lines = re.findall(r"<tspan ([^>]*)>(.*?)</tspan>", match.group(2), re.DOTALL)
        return "".join(f"<text{attrs} {position}>{line}</text>" for position, line in lines)

    return re.sub(r"<text([^>]*)>(.*?)</text>", split, svg, flags=re.DOTALL)


def _renders(doc: Document, outline: bool) -> tuple[np.ndarray, np.ndarray]:
    """(画面（PNG と同じ経路）, SVG) のラスタ。"""
    svg = _flatten_tspans(document_to_svg(doc, outline_text=outline))
    renderer = QSvgRenderer(QByteArray(svg.encode()))
    image = QImage(300, 200, QImage.Format.Format_ARGB32)
    image.fill(QColor("#FFFFFF"))
    painter = QPainter(image)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    renderer.render(painter, QRectF(0.0, 0.0, 300.0, 200.0))
    painter.end()
    return _pixels(render_artboard_image(doc, transparent=False)), _pixels(image)


def _differs(a: np.ndarray, b: np.ndarray, channel_diff: int = 32) -> np.ndarray:
    """チャンネル差が `channel_diff` を超える画素のマスク。"""
    return np.abs(a - b).max(axis=-1) > channel_diff


def _label_area(doc: Document) -> tuple[slice, slice]:
    obj = doc.objects[0]
    label = label_text_object(obj, _points(doc, obj))
    assert label is not None
    return (
        slice(int(label.y) - 1, int(label.y + label.height) + 2),
        slice(int(label.x) - 1, int(label.x + label.width) + 2),
    )


_CASES = [
    ("line", "#FFFFFF", 1.0),
    ("line", None, 1.0),
    ("line", "#FFE08A", 0.5),
    ("line", None, 0.5),
    ("arrow", "#FFFFFF", 0.5),
    ("connector", "#FFFFFF", 1.0),
    ("connector", None, 1.0),
    ("connector", "#FFE08A", 0.5),
    ("connector", None, 0.5),
]


#: 空白扱いではない（ラベルありになる）が、何も描かれない字（ハングル・フィラー）。
_BLANK_GLYPHS = "\u3164\u3164\u3164"


def _parity_doc(
    kind: str, background: str | None, opacity: float, label: str, **values: Any
) -> Document:
    doc = _doc()
    _add(
        doc,
        kind,
        label=label,
        label_font_size=28.0,
        label_background=background,
        opacity=opacity,
        stroke_width=6.0,
        **values,
    )
    return doc


@pytest.mark.parametrize("outline", [False, True])
@pytest.mark.parametrize(("kind", "background", "opacity"), _CASES)
def test_line_and_label_background_match_screen(
    qapp: Any, kind: str, background: str | None, opacity: float, outline: bool
) -> None:
    """字形の無いラベルで、線・矢じり・背景・不透明度を厳しく比べる。"""
    doc = _parity_doc(kind, background, opacity, _BLANK_GLYPHS)
    screen, svg = _renders(doc, outline)
    bare = _renders(_parity_doc(kind, background, opacity, ""), outline)[0]
    if background:
        assert int(_differs(screen, bare).sum()) > 200  # 背景が画面にも出ている
    assert int(_differs(screen, svg).sum()) <= 2


# 文字の画素は、画面（ヒンティング付きのグリフ描画）と SVG（パス塗り / QSvgRenderer の
# `<text>`）でアンチエイリアスと太りが違う。outline の差は素の text オブジェクトでも同じ
# （同寸の "Label 12" で 630〜687 画素）。
# 28px の実測最大: "Label 12" は outline 631、`<text>` 354。2 行目に日本語があると
# outline 1251、`<text>` 931。
_GLYPH_TOLERANCE = {
    ("Label 12", True): 800,
    ("Label 12", False): 500,
    ("Label 12\n日本語", True): 1500,
    ("Label 12\n日本語", False): 1200,
}


@pytest.mark.parametrize(("label", "outline"), list(_GLYPH_TOLERANCE))
@pytest.mark.parametrize(("kind", "background", "opacity"), _CASES)
def test_label_text_matches_screen(
    qapp: Any, kind: str, background: str | None, opacity: float, label: str, outline: bool
) -> None:
    doc = _parity_doc(kind, background, opacity, label)
    screen, svg = _renders(doc, outline)
    bare = _renders(_parity_doc(kind, background, opacity, ""), outline)[0]
    assert int(_differs(screen, bare).sum()) > 200  # 画面にも出ている

    area = _label_area(doc)
    mismatch = _differs(screen, svg)
    assert int(mismatch[area].sum()) <= _GLYPH_TOLERANCE[(label, outline)]
    mismatch[area] = False
    assert int(mismatch.sum()) <= 2  # 箱の外（線と矢じり）は厳しく一致
    # 文字の一番濃い所の色が同じ（半透明の合成の仕方が揃っている）。
    assert np.abs(screen[area].min(axis=(0, 1)) - svg[area].min(axis=(0, 1))).max() <= 8


_INK_VARIANTS: list[tuple[str, dict[str, Any]]] = [
    ("Label 12", {}),
    (
        "Label 12\u3000\u3000",
        {"label_bold": True, "label_italic": True, "label_offset": [13.0, -31.0]},
    ),
]


@pytest.mark.parametrize(("label_text", "values"), _INK_VARIANTS, ids=["plain", "styled"])
@pytest.mark.parametrize("outline", [False, True])
@pytest.mark.parametrize("kind", _LABELLED_KINDS)
def test_label_ink_is_where_the_screen_draws_it(
    qapp: Any, kind: str, outline: bool, label_text: str, values: dict[str, Any]
) -> None:
    """不透明な背景の上の文字のインクの外接矩形が、画面と SVG で 1px 以内で一致する。"""
    doc = _parity_doc(kind, "#FFFFFF", 1.0, label_text, **values)
    screen, svg = _renders(doc, outline)
    obj = doc.objects[0]
    label = label_text_object(obj, _points(doc, obj))
    assert label is not None
    inside = (
        slice(int(label.y) + 1, int(label.y + label.height)),
        slice(int(label.x) + 1, int(label.x + label.width)),
    )

    def ink_box(pixels: np.ndarray) -> np.ndarray:
        ys, xs = np.nonzero(pixels[inside].max(axis=-1) < 128)
        return np.array([xs.min(), ys.min(), xs.max(), ys.max()])

    assert np.abs(ink_box(screen) - ink_box(svg)).max() <= 1


@pytest.mark.parametrize("label", ["Label 12", "Label 12\n日本語"])
@pytest.mark.parametrize(("kind", "background", "opacity"), _CASES)
def test_outlined_svg_matches_the_outlined_screen(
    qapp: Any, kind: str, background: str | None, opacity: float, label: str
) -> None:
    """画面側も文字をパス塗り（`set_export_outline`）にすれば、全面が厳しく一致する。"""
    doc = _parity_doc(kind, background, opacity, label)
    screen = QImage(300, 200, QImage.Format.Format_ARGB32)
    screen.fill(QColor(doc.artboard.background))
    with CanvasScene(doc) as scene:
        scene.item_for(doc.objects[0]).set_export_outline(True)
        painter = QPainter(screen)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        area = QRectF(0.0, 0.0, 300.0, 200.0)
        scene.render(painter, area, area)
        painter.end()
    svg = _renders(doc, outline=True)[1]
    assert int(_differs(_pixels(screen), svg).sum()) <= 2


def test_the_blank_glyphs_draw_no_ink(qapp: Any) -> None:
    doc = _parity_doc("line", None, 1.0, _BLANK_GLYPHS)
    bare = _parity_doc("line", None, 1.0, "")
    assert np.array_equal(_renders(doc, True)[0], _renders(bare, True)[0])
    label = label_text_object(doc.objects[0], _points(doc, doc.objects[0]))
    assert label is not None and label.width > 60


_STYLED = {"label_bold": True, "label_italic": True, "label_offset": [13.0, -31.0]}


@pytest.mark.parametrize("label", ["Label 12\u3000\u3000", "Label 12\u3000\n日本語\u3000"])
@pytest.mark.parametrize(("kind", "background", "opacity"), _CASES)
def test_styled_outlined_svg_matches_the_outlined_screen(
    qapp: Any, kind: str, background: str | None, opacity: float, label: str
) -> None:
    """太字・斜体・ずれ・行末の全角空白でも、パス塗り同士は全面が厳しく一致する。"""
    doc = _parity_doc(kind, background, opacity, label, **_STYLED)
    screen = QImage(300, 200, QImage.Format.Format_ARGB32)
    screen.fill(QColor(doc.artboard.background))
    with CanvasScene(doc) as scene:
        scene.item_for(doc.objects[0]).set_export_outline(True)
        painter = QPainter(screen)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        area = QRectF(0.0, 0.0, 300.0, 200.0)
        scene.render(painter, area, area)
        painter.end()
    svg = _renders(doc, outline=True)[1]
    assert int(_differs(_pixels(screen), svg).sum()) <= 2


@pytest.mark.parametrize("outline", [False, True])
def test_styled_label_attributes_reach_the_svg(qapp: Any, outline: bool) -> None:
    doc = _parity_doc("line", "#FFFFFF", 1.0, "Label 12\u3000", **_STYLED)
    plain = _parity_doc("line", "#FFFFFF", 1.0, "Label 12")
    inner = _label_group(document_to_svg(doc, outline_text=outline))[2]
    assert inner != _label_group(document_to_svg(plain, outline_text=outline))[2]
    if not outline:
        assert 'font-weight="bold"' in inner and 'font-style="italic"' in inner
        assert ">Label 12</tspan>" in inner


# -- PDF ----------------------------------------------------------------------


@pytest.mark.parametrize("kind", _LABELLED_KINDS)
def test_pdf_outline_text_also_outlines_line_labels(qapp: Any, tmp_path: Any, kind: str) -> None:
    """`outline_text=True` の PDF は、線のラベルもアウトライン化する（フォントを埋め込まない）。"""
    doc = _doc()
    _add(doc, kind, label="Label 12")
    fonts = {}
    for outline in (False, True):
        path = tmp_path / f"{outline}.pdf"
        export_pdf(doc, str(path), outline_text=outline)
        fonts[outline] = b"/Font" in path.read_bytes().replace(b"/Font <<\n>>", b"")
    assert fonts == {False: True, True: False}
