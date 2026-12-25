"""矢じり**描画**の一本化（Phase 5 契約 §Stage B）。

`shape_item.LineItem._paint_arrowhead` と `connector_item.ConnectorItem._paint_arrowhead`
は幾何計算こそ Phase 1 で `app.graphics.arrows` に一本化済みだが、実際に
`QPainter`/`QPainterPath` へ描く手続き自体は 2 箇所に別々にコピペされたまま
残っていた（1 実装は `size` を引数で受け取り、もう 1 実装は固定値
`_ARROW_SIZE` を使う点だけが違う。他は完全に同一）。本モジュールはその描画
手続きを 1 箇所へ統合し、`app.graphics.arrows` の幾何関数のみを使う
（幾何の再実装はしない）。
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import (
    QBrush,
    QColor,
    QPainterPath,
    QPainterPathStroker,
    QPen,
    QTransform,
)

from app.graphics.arrows import (
    STROKED_HEADS,
    bar_segment_ends,
    circle_center_radius,
    open_segment_ends,
    triangle_points,
)
from app.graphics.polyline import Head, rounded_path
from app.scene.items.line_hit import add_head, segments_path

Point = tuple[float, float]


def paint_line(
    painter: Any,
    pen: QPen,
    color: QColor,
    axis: Sequence[Point],
    heads: Sequence[tuple[str, Head | None]],
    size: float,
    *,
    corner_radius: float = 0.0,
    miter: bool = False,
) -> None:
    """line / arrow / connector の軸と矢じりを描く（`polyline.arrow_axis` の結果を渡す）。

    - `axis`: 縮めた軸の点列。空なら軸を描かない。2 点なら `drawLine`（長さ 0 でも
      SquareCap の点になる。SVG の `M p L p` と同じ）、3 点以上は 1 本のパス。
    - `heads`: `(形, arrow_axis が返した矢じり)` の列。None の端は描かない。
    - `miter`: 折れ角を `SvgMiterJoin` にする（connector。理由は `ConnectorItem.paint`）。

    **半透明のときは軸と矢じりを 1 つの塗りにまとめる。** Qt はアイテムの不透明度を描画
    命令ごとに合成するので、別々に描くと軸と矢じりの重なり（T 字の交点・三角の底辺）だけ
    濃くなる。SVG は `<g opacity>` でまとめて 1 回合成するので、画面・PNG・PDF もそれに
    合わせる。不透明なら結果は同じなので、従来どおりペンで描く。
    """
    body_pen = QPen(pen)
    if miter:
        body_pen.setJoinStyle(Qt.PenJoinStyle.SvgMiterJoin)
    stroked = body_pen.style() != Qt.PenStyle.NoPen
    shown = [(shape, head) for shape, head in heads if head is not None]
    body = segments_path(rounded_path(axis, corner_radius)) if axis else None

    if shown and painter.opacity() < 1.0:
        width = body_pen.widthF() if stroked else 0.0
        ink = QPainterPath()
        ink.setFillRule(Qt.FillRule.WindingFill)
        if body is not None and stroked:
            ink.addPath(_stroke_outline(body_pen, body))
        for shape, (tip, direction) in shown:
            add_head(ink, shape, tip, direction, size, width, width)
        painter.setPen(QPen(Qt.PenStyle.NoPen))
        painter.setBrush(QBrush(color))
        painter.drawPath(ink)
        return

    painter.setPen(body_pen)
    painter.setBrush(QBrush(Qt.BrushStyle.NoBrush))
    if len(axis) == 2:
        painter.drawLine(QPointF(*axis[0]), QPointF(*axis[1]))
    elif body is not None:
        painter.drawPath(body)
    for shape, (tip, direction) in shown:
        paint_arrowhead(painter, QPointF(*tip), direction, shape, size, pen, color)


#: 破線の輪郭を作るときの拡大率（`_stroke_outline`）。
_DASH_STROKE_SCALE = 32.0


def _stroke_outline(pen: QPen, path: QPainterPath) -> QPainterPath:
    """`pen` で `path` を描いた輪郭。

    `QPainterPathStroker` の破線化は曲線をシーン座標の固定しきい値で折れ線にするので、
    角丸が拡大表示・PDF で多角形になる。破線のときだけ拡大してから輪郭を作って戻す
    （実線に同じことをすると逆に画面との差が出るので、そのままにする）。
    """
    if pen.style() == Qt.PenStyle.SolidLine:
        return QPainterPathStroker(pen).createStroke(path)
    scale = _DASH_STROKE_SCALE
    big_pen = QPen(pen)
    big_pen.setWidthF(pen.widthF() * scale)  # 破線の模様は線幅を単位にするので一緒に拡大される
    big = QPainterPathStroker(big_pen).createStroke(QTransform.fromScale(scale, scale).map(path))
    return QTransform.fromScale(1.0 / scale, 1.0 / scale).map(big)


def paint_arrowhead(
    painter: Any,
    tip: QPointF,
    direction: Point,
    shape: str,
    size: float,
    pen: QPen,
    color: QColor,
) -> None:
    """`tip` に、線が `direction` 向きに向かう前提での矢じりを描く。

    - `shape`: "triangle" / "circle" / "open" / "bar"（それ以外は何も描かない）。
    - `size`: 矢じりサイズ（呼び出し元が固定値/`obj.arrow_size` いずれを渡してもよい）。
    - `pen`: 線で描く形（"open" の V 字・"bar" の T 字）の描画用ペン
      （呼び出し元の `pen_for(obj)`）。
    - `color`: "triangle"/"circle" 分岐の塗り色（呼び出し元の `obj.stroke` 由来）。

    幾何計算（線端短縮・各形状の頂点/中心/半径・開き角）は一切ここに持たず、
    すべて `app.graphics.arrows` の関数に委譲する。
    """
    tip_pt: Point = (tip.x(), tip.y())
    if shape == "triangle":
        _tip, base1, base2 = triangle_points(tip_pt, direction, size)
        path = QPainterPath()
        path.moveTo(tip)
        path.lineTo(QPointF(*base1))
        path.lineTo(QPointF(*base2))
        path.closeSubpath()
        painter.setPen(QPen(Qt.PenStyle.NoPen))
        painter.setBrush(QBrush(color))
        painter.drawPath(path)
    elif shape == "circle":
        _center, radius = circle_center_radius(tip_pt, size)
        painter.setPen(QPen(Qt.PenStyle.NoPen))
        painter.setBrush(QBrush(color))
        painter.drawEllipse(tip, radius, radius)
    elif shape in STROKED_HEADS:
        # 線で描く矢じりは常に実線（R3-SVG-3）。破線の軸にも付く矢じりを途切れさせると
        # 読みにくく、SVG 側も dasharray を出さない（実線）ので画面を揃える。
        # NoPen（線なし）を SolidLine にすると幅 0 のヘアラインが復活するので除く。
        head_pen = QPen(pen)
        if head_pen.style() != Qt.PenStyle.NoPen:
            head_pen.setStyle(Qt.PenStyle.SolidLine)
        painter.setPen(head_pen)
        painter.setBrush(QBrush(Qt.BrushStyle.NoBrush))
        if shape == "open":
            end_plus, end_minus = open_segment_ends(tip_pt, direction, size)
            painter.drawLine(tip, QPointF(*end_plus))
            painter.drawLine(tip, QPointF(*end_minus))
        else:
            end_plus, end_minus = bar_segment_ends(tip_pt, direction, size, head_pen.widthF())
            painter.drawLine(QPointF(*end_plus), QPointF(*end_minus))
