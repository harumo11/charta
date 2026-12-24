"""PNG 書き出しが物理解像度（pHYs）を持つことの回帰テスト（F07）。"""

from __future__ import annotations

import pytest
from PIL import Image
from PySide6.QtGui import QImage

from app.export.png_exporter import (
    _set_physical_resolution,
    export_png,
    render_artboard_image,
)
from app.model.document import Artboard, Document, Physical, mm_from_px
from app.model.objects import TextObject

#: (アートボード, 期待 dpi)
_ARTBOARDS = {
    # 既定: px(1920) と書き出し px(2008) が不整合
    "default": (Artboard(), 300),
    # px と mm が整合
    "consistent": (
        Artboard(
            width_px=1200,
            height_px=600,
            physical=Physical(width_mm=mm_from_px(1200, 300), target_dpi=300),
        ),
        300,
    ),
    "dpi600": (
        Artboard(width_px=1000, height_px=500, physical=Physical(width_mm=85.0, target_dpi=600)),
        600,
    ),
}


def _document(artboard: Artboard) -> Document:
    doc = Document(artboard=artboard)
    doc.add_object(
        TextObject(id=doc.new_id(), x=20, y=20, width=400, height=80, text="dpi 確認", font_size=40)
    )
    return doc


def _pixels(image: QImage) -> bytes:
    return bytes(image.convertToFormat(QImage.Format.Format_ARGB32).constBits())


@pytest.mark.parametrize("transparent", [False, True])
@pytest.mark.parametrize("name", list(_ARTBOARDS))
def test_exported_png_carries_the_artboard_dpi(qapp, tmp_path, name, transparent) -> None:
    artboard, expected_dpi = _ARTBOARDS[name]
    path = tmp_path / "out.png"

    export_png(_document(artboard), str(path), transparent=transparent)

    with Image.open(path) as png:
        dpi_x, dpi_y = png.info["dpi"]
    assert dpi_x == pytest.approx(expected_dpi, abs=1)
    assert dpi_y == pytest.approx(expected_dpi, abs=1)


@pytest.mark.parametrize("transparent", [False, True])
def test_setting_the_resolution_does_not_change_pixels(qapp, tmp_path, transparent) -> None:
    doc = _document(Artboard())
    image = render_artboard_image(doc, transparent=transparent)
    before = bytes(image.constBits())

    _set_physical_resolution(image, doc.artboard.physical.width_mm)

    assert bytes(image.constBits()) == before
    # 書き出したファイルも、解像度を設定しないレンダリングと同じ画素（描画前に
    # 解像度を設定する形へ書き換えると文字の描画が変わりうる）。
    path = tmp_path / "out.png"
    export_png(doc, str(path), transparent=transparent)
    assert _pixels(QImage(str(path))) == _pixels(render_artboard_image(doc, transparent))
