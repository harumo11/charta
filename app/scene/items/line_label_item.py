"""line / arrow / connector の「線に付いて動くラベル」の画面側の共通実装。

位置と寸法は `app.export.line_label.label_text_object`（SVG と共有する唯一の真実源）の
結果だけを使う。`LineItem` / `ConnectorItem` は `BaseItem` より前にこの mixin を継承し、
`_label_points()` を実装する。`label` が空の間は矩形・当たり判定・描画に何も足さない。
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QBrush, QColor, QPainterPath, QPen

from app.export.line_label import has_label, label_font, label_text_object
from app.export.text_outline import draw_text_block, text_to_path
from app.graphics.polyline import Point
from app.model.objects import TextObject


class LineLabelMixin:
    #: ドラッグ中の一時値（`set_live_label`）。None の側はモデルの値を使う。
    _live_label_position: float | None = None
    _live_label_offset: tuple[float, float] | None = None
    #: (キー, レイアウト結果)。`boundingRect` は頻繁に呼ばれ、フォントの解決が重い。
    _label_cache: tuple[tuple[Any, ...], TextObject | None] | None = None
    _export_outline: bool = False

    def _label_points(self) -> list[Point]:  # pragma: no cover - abstract
        """矢じりの短縮や角丸を掛ける前の経路。"""
        raise NotImplementedError

    def _label_object(self) -> TextObject | None:
        obj = self.obj
        if not has_label(obj):
            return None
        points = self._label_points()
        key = (
            obj.label,
            obj.label_font_family,
            obj.label_font_size,
            obj.label_bold,
            obj.label_italic,
            obj.label_color,
            obj.label_background,
            obj.label_position,
            tuple(obj.label_offset),
            self._live_label_position,
            self._live_label_offset,
            tuple((p[0], p[1]) for p in points),
        )
        cached = self._label_cache
        if cached is None or cached[0] != key:
            tobj = label_text_object(
                obj,
                points,
                position=self._live_label_position,
                offset=self._live_label_offset,
            )
            cached = self._label_cache = (key, tobj)
        return cached[1]

    def label_group_open(self) -> bool:
        """ラベルを単独で掴めるか: グループに属さないか、そのグループに入っている。"""
        group_id = self.obj.group_id
        if group_id is None:
            return True
        entered = getattr(self.scene(), "entered_group_id", None)
        return callable(entered) and group_id == entered()

    def label_rect(self) -> QRectF | None:
        """ラベルの箱（item 座標）。ラベルが無ければ None。"""
        tobj = self._label_object()
        if tobj is None:
            return None
        return QRectF(tobj.x, tobj.y, tobj.width, tobj.height)

    def set_live_label(self, position: float | None, offset: Sequence[float] | None) -> None:
        """ハンドルドラッグ中の一時値。`None, None` で解除。モデルは変えない。"""
        self.prepareGeometryChange()
        self._live_label_position = position
        self._live_label_offset = None if offset is None else (offset[0], offset[1])
        self.update()
        if self._handles is not None:
            self._handles.update_positions()

    def live_label(self) -> tuple[float | None, tuple[float, float] | None]:
        """ドラッグ中の一時値 (position, offset)。解除中は (None, None)。"""
        return self._live_label_position, self._live_label_offset

    def _clear_live_label(self) -> None:
        """モデル同期用: 呼び出し側が `prepareGeometryChange()` 済みであること。"""
        self._live_label_position = None
        self._live_label_offset = None

    def _with_label_rect(self, rect: QRectF) -> QRectF:
        label = self.label_rect()
        return rect if label is None else rect.united(label)

    def _with_label_shape(self, path: QPainterPath) -> QPainterPath:
        label = self.label_rect()
        if label is None:
            return path
        box = QPainterPath()
        box.addRect(label)
        # 単に addRect すると WindingFill の帯と逆向きに重なった所が穴になり得る。
        return path.united(box)

    def set_export_outline(self, enabled: bool) -> None:
        """`TextItem.set_export_outline` と同じ（書き出し時に文字をアウトライン化する）。"""
        self._export_outline = enabled

    def _paint_label(self, painter: Any) -> None:
        tobj = self._label_object()
        if tobj is None:
            return
        rect = QRectF(tobj.x, tobj.y, tobj.width, tobj.height)
        if tobj.background:
            painter.fillRect(rect, QColor(tobj.background))
        font = label_font(self.obj)
        color = QColor(tobj.color) if tobj.color else QColor(0, 0, 0)
        if self._export_outline:
            path = text_to_path(tobj.text, font, rect, tobj.align, valign=tobj.valign)
            painter.fillPath(path, QBrush(color))
            return
        painter.setPen(QPen(color, 0.0, Qt.PenStyle.SolidLine))
        draw_text_block(painter, tobj.text, font, rect, tobj.align, tobj.valign)

    def mouseDoubleClickEvent(self, event: Any) -> None:
        """ダブルクリックでプロパティパネルの「ラベル」行へ（`MathItem` と同じ条件）。

        `CanvasView` は左以外と Ctrl 付きのダブルクリックを item に配らず普通の press に
        するので、下の左以外/Ctrl の分岐はビュー経由では通らない。
        """
        if (
            event.button() != Qt.MouseButton.LeftButton
            or event.modifiers() & Qt.KeyboardModifier.ControlModifier
        ):
            super().mouseDoubleClickEvent(event)
            return
        if self.obj.locked:
            event.ignore()
            return
        signal = getattr(self.scene(), "label_edit_requested", None)
        if signal is None:
            super().mouseDoubleClickEvent(event)
            return
        event.accept()
        signal.emit(self.obj)
