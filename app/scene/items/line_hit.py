"""line / arrow / connector の当たり判定（要望3・2026-10-30）。

以前の `LineItem.shape()` / `ConnectorItem.shape()` は「幅 `max(stroke_width, 8) +
arrow_size`（既定 20px）の帯」を**全長**に掛け、`QPainterPathStroker` の既定
SquareCap で両端の先へ約 10px はみ出していた。軸のインクは既定で ±1px なので掴める
範囲は実インクの約 10 倍で、2 本の矢印の端点を寄せると結合部が一方に取られ、もう一方
が選べなくなった（「常に一方の矢印しか触れない」）。

新しい規則: 当たり判定 = **実際に描かれるインク** ± **画面 px の許容幅**。

- インク = 「矢じりの下で `shorten_amount` だけ縮めた軸（SquareCap・幅 stroke_width。
  `pen_for` の既定 cap と同じ）」
  ∪ 「矢じりの形」。矢じりの幾何は `paint_arrowhead` と同じ `app.graphics.arrows` の
  関数から作るので、見えている形と掴める形が構造的にずれない。
- 当たり判定 = インク ∪ インクの輪郭を `2 * tol` 幅でストロークした帯。細い軸も最低
  `2 * tol + stroke_width` の幅で掴める。矢じりの無い端（尾）は丸く tol だけ先まで掴める
  が、矢じりの先端から先へはみ出さない（RoundJoin/RoundCap なのでちょうど tol）。
- `tol` は**画面 px**（`LINE_HIT_TOLERANCE_SCREEN_PX`）をビューの拡大率でシーン距離へ
  換算する（`anchor_snap.scene_threshold`。view が無ければ 1.0 倍）。ズームで shape が
  変わるので、`CanvasView` のズーム変更時に `refresh_hit_shape()`（prepareGeometryChange）
  を呼ばせ、`boundingRect()` は常に shape を内包させる（`hit_margin` を足す）。

`CurveItem` / `FreehandItem` / `RectEllipseItem` の帯はこの規則の対象外（要望3 の
ユーザー決定の範囲は線・矢印・コネクタ）。
"""

from __future__ import annotations

import math
from collections.abc import Sequence

from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import QPainterPath, QPainterPathStroker, QPolygonF

from app.graphics.arrows import (
    arrow_visible,
    bar_segment_ends,
    circle_center_radius,
    open_segment_ends,
    shorten_amount,
    triangle_points,
    unit_vector,
)
from app.graphics.polyline import Segment, rounded_path, shorten_polyline
from app.scene.anchor_snap import scene_threshold

Point = tuple[float, float]

#: インクの外側へ片側これだけ（画面 px）まで掴める。ユーザー決定（要望3・2026-10-30）。
LINE_HIT_TOLERANCE_SCREEN_PX = 4.0


def hit_tolerance(scene: object) -> float:
    """画面 4px 相当のシーン距離（view の拡大率で換算。view が無ければ 4.0）。"""
    return scene_threshold(scene, LINE_HIT_TOLERANCE_SCREEN_PX)


def _stroke(path: QPainterPath, width: float, *, round_: bool, miter: bool = False) -> QPainterPath:
    stroker = QPainterPathStroker()
    stroker.setWidth(width)
    if round_:
        stroker.setCapStyle(Qt.PenCapStyle.RoundCap)
        stroker.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    else:
        # `pen_for` は cap/join を指定せず Qt 既定（SquareCap / BevelJoin）で描かれるので、
        # 見えているインクと shape を一致させるため同じ値にする（FlatCap だと太い線で
        # 端点の外へ stroke_width/2 はみ出して描かれる部分が掴めない）。
        # `miter=True`（connector の折れ線本体）だけは `connector_item.paint` と同じ
        # SvgMiterJoin（直角は角まで塗り、折り返しはマイター上限超過で bevel。R4-CONN-2）。
        stroker.setCapStyle(Qt.PenCapStyle.SquareCap)
        stroker.setJoinStyle(Qt.PenJoinStyle.SvgMiterJoin if miter else Qt.PenJoinStyle.BevelJoin)
    return stroker.createStroke(path)


def segments_path(segments: Sequence[Segment]) -> QPainterPath:
    """`app.graphics.polyline` のセグメント列を `QPainterPath` にする（描画と当たり判定で共用）。"""
    path = QPainterPath()
    for command, *points in segments:
        qpoints = [QPointF(*p) for p in points]
        if command == "M":
            path.moveTo(*qpoints)
        elif command == "L":
            path.lineTo(*qpoints)
        else:
            path.cubicTo(*qpoints)
    return path


def _add_head(
    ink: QPainterPath, shape: str, tip: Point, direction: Point, size: float, ink_width: float
) -> None:
    """`paint_arrowhead` が描くのと同じ幾何の矢じりを `ink` へ足す。"""
    if shape == "triangle":
        poly = QPolygonF([QPointF(*p) for p in triangle_points(tip, direction, size)])
        head = QPainterPath()
        head.addPolygon(poly)
        head.closeSubpath()
        ink.addPath(head)
    elif shape == "circle":
        center, radius = circle_center_radius(tip, size)
        head = QPainterPath()
        head.addEllipse(QPointF(*center), radius, radius)
        ink.addPath(head)
    elif shape == "open":
        # V 字は線（ペン幅 = stroke_width）で描かれるので、その線分をインクとして扱う。
        for end in open_segment_ends(tip, direction, size):
            seg = QPainterPath()
            seg.moveTo(QPointF(*tip))
            seg.lineTo(QPointF(*end))
            ink.addPath(_stroke(seg, ink_width, round_=False))
    elif shape == "bar":
        end_plus, end_minus = bar_segment_ends(tip, direction, size)
        seg = QPainterPath()
        seg.moveTo(QPointF(*end_plus))
        seg.lineTo(QPointF(*end_minus))
        ink.addPath(_stroke(seg, ink_width, round_=False))


def ink_path(
    points: list[Point],
    stroke_width: float,
    start_shape: str,
    end_shape: str,
    arrow_size: float,
    *,
    miter: bool = False,
    corner_radius: float = 0.0,
) -> QPainterPath:
    """描かれるインクの領域（軸＋矢じり）。`points` は折れ線（2 点以上）。

    `miter` は軸の折れ角の join（connector は True、line/arrow は区間 1 つなので無関係）。
    `corner_radius` は折れ角を丸める半径（connector の角丸。0 なら直角のまま）。
    """
    # 線を描かない（幅 0）オブジェクトも選べるよう、幅は 1px を下限にする
    # （旧実装も max(stroke_width, 8) で掴めた。不可視でも選択・削除できる）。
    ink_width = max(float(stroke_width), 1.0)
    pts = [(float(x), float(y)) for x, y in points]
    ink = QPainterPath()
    if len(pts) < 2:
        return ink
    start_dir = unit_vector(pts[0], pts[1])
    end_dir = unit_vector(pts[-2], pts[-1])
    show_end = end_dir is not None and arrow_visible(end_shape, arrow_size)
    show_start = start_dir is not None and arrow_visible(start_shape, arrow_size)
    draw = shorten_polyline(
        pts,
        shorten_amount(start_shape, arrow_size) if show_start else 0.0,
        shorten_amount(end_shape, arrow_size) if show_end else 0.0,
    )
    if all(math.hypot(q[0] - draw[0][0], q[1] - draw[0][1]) < 1e-9 for q in draw):
        # 長さ 0 の軸（全点が一致。FlatCap の太線は空になる）。点として掴めるよう小さな円にする。
        # 2 点に限らない: 既定 orthogonal の退化経路は同一点 4 個になる（R3-S4）。
        dot = QPainterPath()
        dot.addEllipse(QPointF(*draw[0]), ink_width / 2.0, ink_width / 2.0)
        ink.addPath(dot)
    else:
        axis = segments_path(rounded_path(draw, corner_radius))
        ink.addPath(_stroke(axis, ink_width, round_=False, miter=miter))

    if show_end:
        assert end_dir is not None
        _add_head(ink, end_shape, pts[-1], end_dir, arrow_size, ink_width)
    if show_start:
        assert start_dir is not None
        _add_head(ink, start_shape, pts[0], (-start_dir[0], -start_dir[1]), arrow_size, ink_width)
    return ink


def line_hit_shape(
    points: list[Point],
    stroke_width: float,
    start_shape: str,
    end_shape: str,
    arrow_size: float,
    tol: float,
    *,
    miter: bool = False,
    corner_radius: float = 0.0,
) -> QPainterPath:
    """インク ± `tol`（シーン距離）の当たり判定パス。"""
    ink = ink_path(
        points,
        stroke_width,
        start_shape,
        end_shape,
        arrow_size,
        miter=miter,
        corner_radius=corner_radius,
    )
    if ink.isEmpty():
        return ink
    band = _stroke(ink, 2.0 * max(tol, 0.0), round_=True)
    return ink.united(band)
