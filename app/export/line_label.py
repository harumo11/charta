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
from app.graphics.polyline import Point, label_anchor
from app.graphics.routing import (
    connector_endpoints_from_model,
    connector_route_bounding_box,
    line_endpoints_from_model,
    model_connector_route,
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


#: 1 回の呼び出し（get_scene / critique など）の中だけで使う「コネクタ id -> 解いた経路」。
#: モデルが変わると古くなるので、呼び出しをまたいで持ち回らない。
RouteMemo = dict[int, list[Point]]


def memo_route(document: Any, conn: Any, routes: RouteMemo | None) -> list[Point]:
    """`model_connector_route` の結果。`routes` を渡すと 1 本につき 1 回だけ解く。"""
    if routes is None:
        return model_connector_route(document, conn)
    points = routes.get(conn.id)
    if points is None:
        points = routes[conn.id] = model_connector_route(document, conn)
    return points


def memo_connector_endpoints(
    document: Any, conn: Any, routes: RouteMemo | None
) -> tuple[Point, Point]:
    """コネクタの実効端点（経路の両端）。"""
    if routes is None:
        return connector_endpoints_from_model(document, conn)
    points = memo_route(document, conn, routes)
    return (points[0], points[-1])


def memo_bounding_box(document: Any, obj: Any, routes: RouteMemo | None) -> Box:
    """`resolved_bounding_box` と同じ値（コネクタは `routes` の経路の両端から作る）。"""
    if routes is None or getattr(obj, "GEOMETRY", "box") != "connector":
        return resolved_bounding_box(document, obj)
    return _points_box(memo_connector_endpoints(document, obj, routes))


def memo_route_bounding_box(document: Any, conn: Any, routes: RouteMemo | None) -> Box:
    """`connector_route_bounding_box` と同じ値（経路の全点の外接矩形）。"""
    if routes is None:
        return connector_route_bounding_box(document, conn)
    return _points_box(memo_route(document, conn, routes))


def _points_box(points: Sequence[Point]) -> Box:
    xs = [p[0] for p in points]
    ys = [p[1] for p in points]
    return (min(xs), min(ys), max(xs) - min(xs), max(ys) - min(ys))


def label_path(document: Any, obj: Any, routes: RouteMemo | None = None) -> list[Point]:
    """line / arrow / connector の、モデルから解いたラベル用の経路（短縮・角丸の前）。"""
    if obj.type == "connector":
        return memo_route(document, obj, routes)
    p1, p2 = line_endpoints_from_model(document, obj)
    return [p1, p2]


def model_label_box(document: Any, obj: Any, routes: RouteMemo | None = None) -> Box | None:
    """モデルから求めたラベルの箱 `(x, y, w, h)`。ラベルが無ければ None。"""
    if not has_label(obj):
        return None
    tobj = label_text_object(obj, label_path(document, obj, routes))
    return None if tobj is None else (tobj.x, tobj.y, tobj.width, tobj.height)


def visual_bounding_box(document: Any, obj: Any) -> Box:
    """見た目の外接矩形 = 線・図形の矩形とラベルの箱の和。

    コネクタは端点の矩形（`resolved_bounding_box`）ではなく経路全体の矩形を使う
    （回り込む経路は端点の矩形の外へ出る）。切り出し・ハイライトなど「写っているものを漏らさない」用途向け。整列・配置には
    幾何だけの `resolved_bounding_box` を使うこと。
    """
    routes: RouteMemo = {}
    if getattr(obj, "GEOMETRY", "box") == "connector":
        x, y, w, h = memo_route_bounding_box(document, obj, routes)
    else:
        x, y, w, h = resolved_bounding_box(document, obj)
    label = model_label_box(document, obj, routes)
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
