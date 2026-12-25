"""line / arrow / connector の「線に付いて動くラベル」のレイアウト（唯一の真実源）。

画面（scene/items）と SVG（svg_exporter）は、どちらも `label_text_object` が返す
「その場限りの TextObject」だけを使ってラベルを描く。位置や寸法の式を別に書かないこと。

`app.scene` はモジュール冒頭で import しない。`app.scene.items` を読み込むと全 item が
import され、item 側がこのモジュールを読むため循環する（`diagnose.py` と同じく関数内 import）。
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from PySide6.QtGui import QFont

from app.graphics.polyline import Point, label_anchor
from app.model.objects import TextObject

LABEL_PAD_X = 4.0  # 背景の左右の余白(px)
LABEL_PAD_Y = 2.0  # 背景の上下の余白(px)


def has_label(obj: Any) -> bool:
    """`label` フィールドを持ち、空でない。"""
    return bool(getattr(obj, "label", ""))


def label_font(obj: Any) -> QFont:
    """ラベルの `QFont`。太字・斜体・下線なし。

    `text_item.font_for`（ピクセル実寸へ固定）にそのまま委譲する。SVG は
    `label_text_object` の結果から同じ関数でフォントを作るので、画面と食い違わない。
    """
    from app.scene.items.text_item import font_for

    return font_for(
        TextObject(id=0, font_family=obj.label_font_family, font_size=obj.label_font_size)
    )


def label_text_object(
    obj: Any,
    points: Sequence[Point],
    *,
    position: float | None = None,
    offset: float | None = None,
) -> TextObject | None:
    """ラベルを「その場限りの TextObject」に変換する。ラベルが空・点が 2 未満なら None。

    `points` は矢じりの短縮や角丸を掛ける前の経路。`position` / `offset` は
    ドラッグ中の一時値で、None のときだけモデルの値を使う。x / y は丸めない。
    """
    if not has_label(obj) or len(points) < 2:
        return None
    from app.scene.items.text_item import default_text_size

    text_width, text_height = default_text_size(obj.label, label_font(obj))
    width = text_width + 2 * LABEL_PAD_X
    height = text_height + 2 * LABEL_PAD_Y
    center_x, center_y = label_anchor(
        points,
        obj.label_position if position is None else position,
        obj.label_offset if offset is None else offset,
    )
    return TextObject(
        id=obj.id,
        x=center_x - width / 2.0,
        y=center_y - height / 2.0,
        width=width,
        height=height,
        text=obj.label,
        font_family=obj.label_font_family,
        font_size=obj.label_font_size,
        color=obj.label_color,
        background=obj.label_background,
        align="center",
        valign="middle",
    )
