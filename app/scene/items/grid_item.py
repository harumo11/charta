"""grid を描画する item。描く内容は `app.graphics.grid.grid_ops` だけが決める。"""

from __future__ import annotations

from typing import Any, NamedTuple

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import (
    QBrush,
    QColor,
    QPainter,
    QPainterPath,
    QPainterPathStroker,
    QPen,
)

from app.graphics.grid import crisp_fills, grid_ops, has_cell_ink, ink_margin
from app.scene.items.box_item import BoxItem
from app.scene.items.registry import register_item

#: 掴める帯の最小幅（シーン px。rect と同じ値）。
_MIN_HIT_WIDTH = 8.0


class _Step(NamedTuple):
    #: 矩形の列。格子線のときは 1 本の `QPainterPath`（半透明なら線の輪郭）。
    shape: list[QRectF] | QPainterPath
    radius: float
    pen: QPen
    brush: QBrush
    is_fill: bool
    ordered: bool


@register_item("grid")
class GridItem(BoxItem):
    """セルの行列を描くアイテム。box handles を持つ。"""

    #: 描画手順のキャッシュ。モデルの変更と live リサイズで捨てる。
    _steps: list[_Step] | None = None

    def _on_sync_geometry(self) -> None:
        self._steps = None

    def set_live_rect(self, x: float, y: float, w: float, h: float) -> None:
        self._steps = None
        super().set_live_rect(x, y, w, h)

    def _build_steps(self) -> list[_Step]:
        steps: list[_Step] = []
        # Qt は不透明度を描画命令（パスの区間）ごとに合成するので、SVG / PDF と
        # 濃さがそろうように描き分ける。不透明なら速い経路のまま。
        translucent = self.obj.opacity < 1
        for op in grid_ops(self.obj, self._w, self._h):
            if op.lines:
                shape: list[QRectF] | QPainterPath = QPainterPath()
                for x0, y0, x1, y1 in op.lines:
                    shape.moveTo(x0, y0)
                    shape.lineTo(x1, y1)
            else:
                shape = [QRectF(x0, y0, x1 - x0, y1 - y0) for x0, y0, x1, y1 in op.rects]
            if op.fill is not None:
                pen, brush = QPen(Qt.PenStyle.NoPen), QBrush(QColor(op.fill))
            else:
                # pen_for は使わない（Qt の既定の角は Bevel、SVG の既定は miter）。
                pen = QPen(QColor(op.stroke))
                pen.setWidthF(op.stroke_width)
                pen.setCapStyle(Qt.PenCapStyle.SquareCap)
                pen.setJoinStyle(Qt.PenJoinStyle.MiterJoin)
                brush = QBrush(Qt.BrushStyle.NoBrush)
            if translucent and isinstance(shape, QPainterPath):
                # 線の交点が濃くならないように、輪郭にして 1 回で塗る。
                shape = QPainterPathStroker(pen).createStroke(shape)
                shape.setFillRule(Qt.FillRule.WindingFill)
                pen, brush = QPen(Qt.PenStyle.NoPen), QBrush(pen.color())
            ordered = op.ordered or (translucent and op.overlapping)
            steps.append(_Step(shape, op.radius, pen, brush, op.fill is not None, ordered))
        return steps

    def paint(self, painter: Any, option: Any, widget: Any = None) -> None:
        if self._steps is None:
            self._steps = self._build_steps()
        antialias = painter.testRenderHint(QPainter.RenderHint.Antialiasing)
        crisp = crisp_fills(self.obj, self.rotation())
        # セルを 1 つの QPainterPath にまとめない（数千セルで秒単位になる）。
        for step in self._steps:
            painter.setRenderHint(
                QPainter.RenderHint.Antialiasing, antialias and not (crisp and step.is_fill)
            )
            painter.setPen(step.pen)
            painter.setBrush(step.brush)
            if isinstance(step.shape, QPainterPath):
                painter.drawPath(step.shape)
            elif step.radius > 0:
                for rect in step.shape:
                    painter.drawRoundedRect(rect, step.radius, step.radius)
            elif step.ordered:
                # Qt の PDF は drawRects を 1 本のパスにするので、重なる矩形は分けて描く。
                for rect in step.shape:
                    painter.drawRect(rect)
            else:
                painter.drawRects(step.shape)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, antialias)

    def _hit_margin(self) -> float:
        return max(ink_margin(self.obj) * 2.0, _MIN_HIT_WIDTH) / 2.0

    def _box(self, margin: float) -> QRectF:
        return QRectF(0.0, 0.0, self._w, self._h).adjusted(-margin, -margin, margin, margin)

    def _current_bounds(self) -> QRectF:
        return self._box(self._hit_margin())

    def ink_rect(self) -> QRectF:
        return self._box(ink_margin(self.obj))

    def shape(self) -> QPainterPath:
        """塗りかセルの線があれば箱全体、無ければ外周の帯だけ（塗りなし矩形と同じ）。"""
        margin = self._hit_margin()
        path = QPainterPath()
        path.addRect(self._box(margin))
        if not has_cell_ink(self.obj):
            inner = self._box(-margin)
            if inner.width() > 0 and inner.height() > 0:
                path.addRect(inner)  # OddEvenFill なので内側が抜けて帯だけになる
        return path
