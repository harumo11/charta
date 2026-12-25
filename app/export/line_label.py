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

from app.export.text_outline import normalize_text
from app.graphics.avoid import collect_obstacles
from app.graphics.polyline import Point, label_anchor
from app.graphics.routing import (
    anchor_set_for_object,
    connector_route,
    line_endpoints_from_model,
    resolved_bounding_box,
)
from app.model.objects import TextObject

Box = tuple[float, float, float, float]

LABEL_PAD_X = 4.0  # 背景の左右の余白(px)
LABEL_PAD_Y = 2.0  # 背景の上下の余白(px)


def has_label(obj: Any) -> bool:
    """`label` が str で、空白・改行以外の文字を含む（空白だけのラベルはラベルなし）。"""
    label = getattr(obj, "label", None)
    return isinstance(label, str) and bool(label.strip())


def label_font(obj: Any) -> QFont:
    """ラベルの `QFont`（`label_bold` / `label_italic` を反映。下線なし）。

    `text_item.font_for`（ピクセル実寸へ固定）にそのまま委譲する。SVG は
    `label_text_object` の結果から同じ関数でフォントを作るので、画面と食い違わない。
    """
    from app.scene.items.text_item import font_for

    return font_for(
        TextObject(
            id=0,
            font_family=obj.label_font_family,
            font_size=obj.label_font_size,
            bold=obj.label_bold,
            italic=obj.label_italic,
        )
    )


def label_path(document: Any, obj: Any) -> list[Point]:
    """line / arrow / connector の、モデルから解いたラベル用の経路（短縮・角丸の前）。"""
    if obj.type == "connector":
        source, target = (
            document.object_by_id(end_id) if end_id is not None else None
            for end_id in (obj.source_id, obj.target_id)
        )
        obstacles = collect_obstacles(document, obj) if obj.routing == "orthogonal" else []
        return connector_route(
            obj,
            anchor_set_for_object(source, document),
            anchor_set_for_object(target, document),
            obstacles,
        )
    p1, p2 = line_endpoints_from_model(document, obj)
    return [p1, p2]


def model_label_box(document: Any, obj: Any) -> Box | None:
    """モデルから求めたラベルの箱 `(x, y, w, h)`。ラベルが無ければ None。"""
    if not has_label(obj):
        return None
    tobj = label_text_object(obj, label_path(document, obj))
    return None if tobj is None else (tobj.x, tobj.y, tobj.width, tobj.height)


def visual_bounding_box(document: Any, obj: Any) -> Box:
    """見た目の外接矩形 = `resolved_bounding_box` とラベルの箱の和。

    切り出し・ハイライトなど「写っているものを漏らさない」用途向け。整列・配置には
    幾何だけの `resolved_bounding_box` を使うこと。
    """
    x, y, w, h = resolved_bounding_box(document, obj)
    label = model_label_box(document, obj)
    if label is None:
        return (x, y, w, h)
    lx, ly, lw, lh = label
    x0, y0 = min(x, lx), min(y, ly)
    return (x0, y0, max(x + w, lx + lw) - x0, max(y + h, ly + lh) - y0)


def label_text_object(
    obj: Any,
    points: Sequence[Point],
    *,
    position: float | None = None,
    offset: Sequence[float] | None = None,
) -> TextObject | None:
    """ラベルを「その場限りの TextObject」に変換する。ラベルなし・点が 2 未満なら None。

    `points` は矢じりの短縮や角丸を掛ける前の経路。`position` / `offset` は
    ドラッグ中の一時値で、None のときだけモデルの値を使う。x / y は丸めない。
    """
    if not has_label(obj) or len(points) < 2:
        return None
    from app.scene.items.text_item import default_text_size

    # 行末の空白（全角空白・NBSP を含む）は中央揃えを空白の分だけずらし、SVG `<text>`
    # （rstrip する）とも食い違うので、ここで除いて画面と SVG に同じ文字列を渡す。
    text = "\n".join(line.rstrip() for line in normalize_text(obj.label).split("\n"))
    text_width, text_height = default_text_size(text, label_font(obj))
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
        text=text,
        font_family=obj.label_font_family,
        font_size=obj.label_font_size,
        bold=obj.label_bold,
        italic=obj.label_italic,
        color=obj.label_color or "#000000",
        background=obj.label_background,
        align="center",
        valign="middle",
    )
