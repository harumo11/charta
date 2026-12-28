"""数式を PDF に書き出したとき、黒い枠と文字の縁取りが付かないこと（2026-12-28）。

Qt の PDF 出力は、線を持たないパスも既定の太さ 1 で縁取る（画面・PNG では描かれない）。
matplotlib の数式 SVG は図全体の背景矩形（塗りなし）を必ず含むので、PDF では数式 1 個ごとに
黒い枠が付いていた。`MathItem` は `svg_for_qt` で直した SVG を `QSvgRenderer` に渡す。
"""

from __future__ import annotations

import re
import shutil
import subprocess
import zlib
from pathlib import Path
from typing import Any

import pytest
from PySide6.QtCore import QByteArray, QRectF, Qt
from PySide6.QtGui import QImage, QPainter
from PySide6.QtSvg import QSvgRenderer

from app.export.pdf_exporter import export_pdf
from app.math.mathtext_render import get_math_svg
from app.model.document import Artboard, Document, Physical
from app.model.objects import MathObject
from app.scene.items import math_item as math_item_mod
from app.scene.items.math_item import svg_for_qt

LATEX = r"\frac{a}{\sqrt{b}}"


def _document() -> Document:
    doc = Document(
        artboard=Artboard(
            width_px=400, height_px=200, physical=Physical(width_mm=100.0, target_dpi=300)
        )
    )
    obj = MathObject(
        id=doc.next_id,
        name="m",
        x=50,
        y=50,
        width=200,
        height=80,
        latex=LATEX,
        font_size=40,
        color="#B45309",
    )
    doc.next_id += 1
    doc.objects.append(obj)
    return doc


def _fill_count(path: Path) -> int:
    """PDF の内容ストリームにある塗りの命令（f / f*）の数。Qt は線も「縁の形の塗り」として出す。"""
    total = 0
    for raw in re.findall(rb"stream\r?\n(.*?)endstream", path.read_bytes(), re.DOTALL):
        try:
            stream = zlib.decompress(raw)
        except zlib.error:
            continue
        total += len(re.findall(rb"(?:(?<=\s)|^)f\*?(?=\s|$)", stream))
    return total


def _raster(svg: str) -> QImage:
    image = QImage(300, 200, QImage.Format.Format_ARGB32)
    image.fill(Qt.GlobalColor.white)
    painter = QPainter(image)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    QSvgRenderer(QByteArray(svg.encode("utf-8"))).render(painter, QRectF(20, 20, 260, 160))
    painter.end()
    return image


def test_svg_for_qt_drops_the_figure_patch_and_keeps_the_size(qapp: Any) -> None:
    svg = get_math_svg(LATEX, 40.0, "#111827")
    fixed = svg_for_qt(svg)
    assert 'id="patch_1"' in svg
    assert 'id="patch_1"' not in fixed
    assert 'stroke-width="0"' in fixed
    before = QSvgRenderer(QByteArray(svg.encode("utf-8")))
    after = QSvgRenderer(QByteArray(fixed.encode("utf-8")))
    assert after.isValid()
    assert after.defaultSize() == before.defaultSize()
    assert after.viewBoxF() == before.viewBoxF()


def test_svg_for_qt_does_not_change_the_screen_rendering(qapp: Any) -> None:
    """画面・PNG（ラスター）は 1 画素も変わらない。分数の横線と根号も残る。"""
    svg = get_math_svg(LATEX, 40.0, "#111827")
    assert _raster(svg) == _raster(svg_for_qt(svg))


def test_pdf_export_has_no_extra_outlines_around_math(
    qapp: Any, tmp_path: Path, monkeypatch: Any
) -> None:
    fixed = tmp_path / "fixed.pdf"
    export_pdf(_document(), str(fixed))
    monkeypatch.setattr(math_item_mod, "svg_for_qt", lambda svg: svg)
    raw = tmp_path / "raw.pdf"
    export_pdf(_document(), str(raw))
    # 直す前は、背景矩形と文字 1 個ごとに「縁の形の塗り」が 1 つずつ余分に出る
    assert _fill_count(fixed) < _fill_count(raw)
    assert _fill_count(raw) - _fill_count(fixed) >= 2


@pytest.mark.skipif(shutil.which("pdftoppm") is None, reason="pdftoppm（poppler）が無い")
def test_pdf_export_draws_no_box_around_math(qapp: Any, tmp_path: Path) -> None:
    """PDF を画像にして、数式の箱の縁（文字の無い左上の角の周り）に何も描かれていないこと。"""
    pdf = tmp_path / "math.pdf"
    export_pdf(_document(), str(pdf))
    subprocess.run(["pdftoppm", "-r", "150", "-png", str(pdf), str(tmp_path / "page")], check=True)
    image = QImage(str(next(tmp_path.glob("page*.png"))))
    scale = image.width() / 400.0
    # 数式は箱 (50, 50, 200, 80) の中央に収まる。箱の左端から 30px の帯には文字が無い
    dark = 0
    for y in range(int(52 * scale), int(128 * scale)):
        for x in range(int(52 * scale), int(80 * scale)):
            if image.pixelColor(x, y).lightness() < 200:
                dark += 1
    assert dark == 0
