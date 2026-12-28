"""選択ハンドル（契約 §6.3）。

`BoxHandleSet`（矩形/楕円: 8方向リサイズ+回転）、`EndpointHandleSet`（line: 2端点）、
`ConnectorHandleSet`（connector: 端点+アンカードット）。line / connector にラベルが
あるときは、両者が `_LabelHandle`（role "label"。ラベルの箱と同じ形の掴み用 item
`_LabelGrabItem`）も 1 個持つ。それ以外のハンドルは画面上で一定サイズ
（`ItemIgnoresTransformations`）とし、自身で mousePress/Move/Release を処理して
親アイテムの幾何を「ライブ更新」する（モデルは書かない）。ドラッグ終了時に
`parent_item.commit_geometry(old, new)`（`ConnectorHandleSet` は
`commit_endpoint_drop`）を呼ぶ。
"""

from __future__ import annotations

import math
from typing import TYPE_CHECKING, Any

import shiboken6
from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QBrush, QColor, QPen
from PySide6.QtWidgets import QGraphicsItem, QGraphicsSceneMouseEvent

from app.export.line_label import has_label
from app.graphics import waypoint_edit
from app.graphics.constraints import constrain_to_axis_or_diagonal
from app.graphics.polyline import label_anchor, project_onto_polyline, simplify_polyline
from app.graphics.routing import Point
from app.model.objects import MAX_WAYPOINTS
from app.scene.anchor_snap import scene_threshold
from app.scene.hit import _accepts_button, _items_at
from app.scene.snapping import ALIGN_SNAP_SCREEN_PX, guides_active, snap_edge

if TYPE_CHECKING:
    from app.scene.items.connector_item import ConnectorItem
    from app.scene.items.shape_item import LineItem, RectEllipseItem

#: ハンドル類（リサイズ/回転/端点/アンカードット/曲線ノード）を置く z の層。
#: ドキュメントのオブジェクト（z = 配列順の小さな整数）より常に手前になる値。
#: 以前はハンドルを所有アイテムの**子**にしていたが、子の z は親の兄弟の中でしか
#: 効かないため、所有アイテムより z の高い別オブジェクトがあるとハンドルがその下に
#: 積まれ、ハンドルを押したつもりが上のオブジェクトの胴体を掴んでいた
#: （結合部の 2 本の矢印で一方しか触れない症状の主因）。ハンドルをトップレベル
#: item にしてこの層へ置くことで、全オブジェクトの上に出す。
HANDLE_LAYER_Z = 1_000_000.0
_HANDLE_SIZE = 8.0
_ROTATE_OFFSET = 24.0
_MIN_SIZE = 1.0
#: finding #2: ロール文字列中の l/r・t/b だけを入れ替える変換表（'m' 等は素通り）。
#: ハンドルが反対側の辺を追い越したとき、以後「動いている辺」の解釈を
#: 実効ロール側で反転させるために使う。
_H_FLIP = str.maketrans("lr", "rl")
_V_FLIP = str.maketrans("tb", "bt")
_HANDLE_DEFAULT_PEN = "#2979FF"
_HANDLE_DEFAULT_BRUSH = "#FFFFFF"
_HANDLE_SNAP_COLOR = "#00C853"  # コネクタ端点のスナップ吸着色(自動アンカードットと同系統)。


def _clear_snap_guides(scene: Any) -> None:
    """スナップガイドを消す(M7契約 §8)。

    `set_snap_guides`/`snap_enabled`/`grid_size_or_none` は `CanvasScene`(M7)
    側の追加 API のため、未実装の scene でも壊れないようダックタイピングで呼ぶ。
    """
    if scene is None:
        return
    set_guides = getattr(scene, "set_snap_guides", None)
    if callable(set_guides):
        set_guides([])


def _grid_size_for_snap(scene: Any) -> float | None:
    """吸着が有効（`guides_active`: snap_enabled かつ Alt バイパス中でない）で
    グリッド可視のときのみグリッド間隔を返す。"""
    if scene is None or not guides_active(scene):
        return None
    grid_size_or_none = getattr(scene, "grid_size_or_none", None)
    if not callable(grid_size_or_none):
        return None
    size = grid_size_or_none()
    return float(size) if size else None


def _has_horizontal_component(role: str) -> bool:
    return "l" in role or "r" in role


def _has_vertical_component(role: str) -> bool:
    return "t" in role or "b" in role


def _aspect_free_dims(role: str, w0: float, h0: float, local_pos: QPointF) -> tuple[float, float]:
    """マウス位置から得られる「自由な」幅・高さ（アスペクト適用前）を返す。

    `_aspect_resize_edges` と `BoxHandleSet._snap_aspect_resize`（finding #4）が
    共有する。角ハンドルでどちらの軸が駆動軸か（`free_w >= free_h * aspect` か）
    の判定は、この関数の戻り値がアスペクト適用**前**の生の値であることに依存する
    ——アスペクト適用後の (w, h) は常に `w == h * aspect` を満たすため、適用後の
    値では駆動軸を判定できない。
    """
    if "l" in role:
        free_w = abs(w0 - local_pos.x())
    elif "r" in role:
        free_w = abs(local_pos.x())
    else:
        free_w = w0

    if "t" in role:
        free_h = abs(h0 - local_pos.y())
    elif "b" in role:
        free_h = abs(local_pos.y())
    else:
        free_h = h0

    return free_w, free_h


def _aspect_resize_edges(
    role: str, w0: float, h0: float, local_pos: QPointF, aspect: float
) -> tuple[float, float, float, float]:
    """アスペクト比 `aspect`（width/height）を保ったリサイズ後の
    (left, top, right, bottom) を、旧 box（0,0)-(w0,h0) のローカル座標系で返す。

    固定アンカー: role に "l" を含むなら右端固定、"r" を含むなら左端固定、
    水平成分（l/r いずれも）が無いなら水平中心を維持する（"t"/"b"/垂直成分も同様）。
    角ハンドル（水平・垂直成分の両方を持つ）はマウス位置から得た自由な幅・高さの
    大きい方（`aspect` 換算後）に他方を合わせる。エッジハンドル（ml/mr は幅駆動、
    tm/bm は高さ駆動）はマウスが動かした側の寸法から他方を `aspect` で算出する。
    """
    has_h = _has_horizontal_component(role)
    has_v = _has_vertical_component(role)

    free_w, free_h = _aspect_free_dims(role, w0, h0, local_pos)

    if has_h and has_v:
        target_w = max(free_w, free_h * aspect)
        target_h = target_w / aspect
    elif has_h:
        target_w = free_w
        target_h = target_w / aspect
    elif has_v:
        target_h = free_h
        target_w = target_h * aspect
    else:
        target_w, target_h = w0, h0

    target_w = max(target_w, _MIN_SIZE)
    target_h = max(target_h, _MIN_SIZE)

    if "l" in role:
        right = w0
        left = right - target_w
    elif "r" in role:
        left = 0.0
        right = left + target_w
    else:
        center_x = w0 / 2.0
        left = center_x - target_w / 2.0
        right = center_x + target_w / 2.0

    if "t" in role:
        bottom = h0
        top = bottom - target_h
    elif "b" in role:
        top = 0.0
        bottom = top + target_h
    else:
        center_y = h0 / 2.0
        top = center_y - target_h / 2.0
        bottom = center_y + target_h / 2.0

    return left, top, right, bottom


_RESIZE_ROLES: list[str] = ["tl", "tm", "tr", "ml", "mr", "bl", "bm", "br"]

_CURSOR_FOR_ROLE = {
    "tl": Qt.CursorShape.SizeFDiagCursor,
    "br": Qt.CursorShape.SizeFDiagCursor,
    "tr": Qt.CursorShape.SizeBDiagCursor,
    "bl": Qt.CursorShape.SizeBDiagCursor,
    "tm": Qt.CursorShape.SizeVerCursor,
    "bm": Qt.CursorShape.SizeVerCursor,
    "ml": Qt.CursorShape.SizeHorCursor,
    "mr": Qt.CursorShape.SizeHorCursor,
    "rotate": Qt.CursorShape.CrossCursor,
    "p1": Qt.CursorShape.CrossCursor,
    "p2": Qt.CursorShape.CrossCursor,
    "label": Qt.CursorShape.SizeAllCursor,
}


class _HandleItem(QGraphicsItem):
    """個々のハンドル。固定画面サイズ・非選択可・自前でドラッグを処理する。

    既定は従来どおり「四角・青枠白塗り」（`BoxHandleSet`/`EndpointHandleSet` の挙動を
    変えないため）。`shape`/`pen_color`/`brush_color`/`size` は connector 用の
    端点ハンドル/アンカードットを視覚的に区別するための最小拡張（コネクタ編集UX契約 §2.4）。
    """

    def __init__(
        self,
        owner: Any,
        role: str,
        parent_item: QGraphicsItem,
        *,
        shape: str = "square",
        pen_color: str = "#2979FF",
        brush_color: str = "#FFFFFF",
        size: float | None = None,
    ) -> None:
        # トップレベル item（親なし）。`parent_item` は「所有者 item」の意味で、位置は
        # `place()` が `owner_item.mapToScene(...)` で毎回解く（子だった頃は Qt が
        # 自動でやっていた追従を明示的に行う。追従のきっかけは `BaseItem.itemChange`）。
        super().__init__()
        self.owner = owner
        self.owner_item = parent_item
        self.role = role
        self._shape = shape
        self._pen_color = pen_color
        self._brush_color = brush_color
        self._size = size if size is not None else _HANDLE_SIZE
        self.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIgnoresTransformations, True)
        self.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIsSelectable, False)
        # コネクタ/lineの端点ハンドル(source/target/p1/p2)は、同座標に重なりうる
        # アンカードット(role="anchor:*")より手前でヒットする必要がある。さもないと
        # 後から生成されるアンカードットが topmost になり、端点ドラッグ（切り離し/
        # 付け替え）が実質掴めなくなる（M6レビュー major 所見。P4/P5契約(B) B-3で
        # line の p1/p2 にも同じ罠が当てはまるため拡張した）。他ロール(tl/tm/...)は
        # 非重複なので既定の1000のまま。
        # 層の基準は `HANDLE_LAYER_Z`（全ドキュメントオブジェクトの上）。端点ハンドルは
        # +1 して相対順（端点ハンドル > アンカードット）を従来どおり保つ。ラベルの
        # 掴み用 item だけはこの層に置かない（`_LabelGrabItem.set_box`）。
        above = 1.0 if role in ("source", "target", "p1", "p2") else 0.0
        self.setZValue(HANDLE_LAYER_Z + above)
        cursor = _CURSOR_FOR_ROLE.get(role)
        if cursor is None and role.startswith("anchor:"):
            cursor = Qt.CursorShape.PointingHandCursor
        self.setCursor(cursor if cursor is not None else Qt.CursorShape.ArrowCursor)
        self.setAcceptedMouseButtons(Qt.MouseButton.LeftButton)

    def place(self, local: QPointF) -> None:
        """所有者ローカル座標 `local` に置く（シーン座標へ写像して `setPos`）。

        所有者と同じシーンへ未登録なら登録する（所有者がまだシーンに無いときに
        作られたハンドルは、所有者がシーンへ入った後の `update_positions` で
        ここを通って初めてシーンに載る）。可視性は所有者に合わせる（子だった頃の
        「親が隠れれば隠れる」の再現）。
        """
        owner_item = self.owner_item
        scene = owner_item.scene()
        current = self.scene()
        if current is not scene:
            if current is not None:
                current.removeItem(self)
            if scene is not None:
                scene.addItem(self)
        self.setPos(owner_item.mapToScene(local))
        self.setVisible(owner_item.isVisible())

    def detach(self) -> None:
        """シーンから外す（孤児ハンドルを残さない）。冪等。破棄済みでも例外を出さない。"""
        if not shiboken6.isValid(self):
            return
        scene = self.scene()
        if scene is not None:
            # ドラッグ中に破棄されたハンドルが `active_handle_owner` を残すと、後の
            # release 取りこぼし自己修復が死んだセットの `cancel_drag` → `place()` を呼び、
            # 切り離したハンドルをシーンへ戻して「孤児ハンドル」にする（R5-1）。
            if getattr(scene, "active_handle_owner", None) is self.owner:
                scene.active_handle_owner = None
            scene.removeItem(self)

    def set_style(self, *, pen_color: str | None = None, brush_color: str | None = None) -> None:
        """描画色を差し替える（アンカードットの現在アンカーハイライト用）。"""
        if pen_color is not None:
            self._pen_color = pen_color
        if brush_color is not None:
            self._brush_color = brush_color
        self.update()

    def set_highlighted(self, highlighted: bool) -> None:
        """アンカードット向け: ハイライト時は塗りをアクセント色にする。"""
        self.set_style(brush_color=self._pen_color if highlighted else "#FFFFFF")

    def set_snapped(self, snapped: bool) -> None:
        """コネクタ端点ハンドル向け: 磁石スナップ吸着中は識別色（緑）、非吸着時は
        既定色（青枠白塗り）に切り替える（コネクタ端点スナップ契約 §5）。
        """
        if snapped:
            self.set_style(pen_color=_HANDLE_SNAP_COLOR, brush_color=_HANDLE_SNAP_COLOR)
        else:
            self.set_style(pen_color=_HANDLE_DEFAULT_PEN, brush_color=_HANDLE_DEFAULT_BRUSH)

    def boundingRect(self) -> QRectF:
        h = self._size
        return QRectF(-h / 2.0, -h / 2.0, h, h)

    def paint(self, painter: Any, option: Any, widget: Any = None) -> None:
        painter.setPen(QPen(QColor(self._pen_color)))
        painter.setBrush(QBrush(QColor(self._brush_color)))
        if self._shape == "circle":
            painter.drawEllipse(self.boundingRect())
        else:
            painter.drawRect(self.boundingRect())

    def mousePressEvent(self, event: QGraphicsSceneMouseEvent) -> None:
        # 左以外は受け流す（グラブ中のハンドルには右/中の press も届き、進行中の
        # ドラッグを確定・作り直してしまう）。
        if event.button() != Qt.MouseButton.LeftButton:
            event.accept()
            return
        # 進行中のハンドルドラッグを scene に登録する。左 release を取りこぼしたとき
        # （モーダルメニューがグラブを奪う等）に `CanvasView` の自己修復が
        # `CanvasScene.cancel_handle_drag` 経由でライブ表示をモデルへ戻すため（R4-ABORT-2）。
        scene = self.scene()
        if scene is not None:
            scene.active_handle_owner = self.owner
        self.owner.begin_drag(self.role, event.scenePos())
        event.accept()

    def mouseMoveEvent(self, event: QGraphicsSceneMouseEvent) -> None:
        self.owner.drag_to(self.role, event.scenePos(), event.modifiers())
        event.accept()

    def mouseReleaseEvent(self, event: QGraphicsSceneMouseEvent) -> None:
        if event.button() != Qt.MouseButton.LeftButton:
            event.accept()
            return
        scene = self.scene()
        if scene is not None and getattr(scene, "active_handle_owner", None) is self.owner:
            scene.active_handle_owner = None
        self.owner.end_drag(self.role)
        event.accept()


class _LabelGrabItem(_HandleItem):
    """線のラベルを掴む場所。ラベルの箱と同じ形・同じ位置の 1px の枠（role "label"）。

    他のハンドルと違いシーン寸法（ズームで拡大縮小する）。press/move/release の転送・
    `owner_item`・`active_handle_owner`・`detach` は `_HandleItem` のまま。

    これだけは最前面レイヤーではなく、持ち主の線のすぐ上（線の z + 0.5）に置く。手前の
    オブジェクトは Qt の重なり順のまま、枠を上から覆い、クリック・右クリック・
    ダブルクリックも先に受ける（手前の形とのパス演算はしない。手描きの筆跡では
    1 回に数十秒かかり、斜めの線では結果が欠けた）。

    カーソルは常設しない。Qt は「カーソル下でカーソルを持つ最初の item」を重なりに
    関係なく使うので、掴める所にある間だけ `CanvasView` が `set_hovered` で付ける。
    """

    #: 基底の `__init__` 中に `boundingRect` が呼ばれても動くようクラス既定値を持つ。
    _box = QRectF()

    def __init__(self, owner: Any, parent_item: QGraphicsItem) -> None:
        super().__init__(owner, "label", parent_item)
        self.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIgnoresTransformations, False)
        self.unsetCursor()

    def set_box(self, rect: QRectF) -> None:
        """所有者ローカル座標の矩形 `rect` に重ねる。"""
        box = QRectF(-rect.width() / 2.0, -rect.height() / 2.0, rect.width(), rect.height())
        if box != self._box:
            self.prepareGeometryChange()
            self._box = box
        self.place(rect.center())
        self.sync_z()

    def sync_z(self) -> None:
        """持ち主の線のすぐ上へ。z 順の変更は `BaseItem.itemChange` 経由でここへ来る。"""
        z = self.owner_item.zValue() + 0.5
        if self.zValue() != z:
            self.setZValue(z)

    def set_hovered(self, hovered: bool) -> None:
        """掴める所にポインタがある間だけ移動カーソルを持つ。"""
        if hovered:
            self.setCursor(_CURSOR_FOR_ROLE["label"])
        else:
            self.unsetCursor()

    def boundingRect(self) -> QRectF:
        return self._box

    def paint(self, painter: Any, option: Any, widget: Any = None) -> None:
        pen = QPen(QColor(_HANDLE_DEFAULT_PEN))
        pen.setCosmetic(True)
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRect(self._box)

    def mousePressEvent(self, event: QGraphicsSceneMouseEvent) -> None:
        # 修飾付きは従来の選択操作。`is_panning` は保険（パンの左押下はビューが先に取り、
        # ここへは届かない）。
        widget = event.widget()
        view = widget.parentWidget() if widget is not None else None
        if getattr(view, "is_panning", False) or event.modifiers() & (
            Qt.KeyboardModifier.ShiftModifier | Qt.KeyboardModifier.ControlModifier
        ):
            event.ignore()  # 下の線の item へ渡す
            return
        # 未選択の線を押した場合はホバーを経ずに現れるので、ここでも付ける。ビューに
        # 登録して、離れたときに外れるようにする（登録しないと、手前の図形に覆われた
        # 所でも移動カーソルが出続ける）。
        note = getattr(view, "note_label_hover", None)
        if note is not None:
            note(self)
        else:
            self.set_hovered(True)
        super().mousePressEvent(event)


class _WaypointHandleItem(_HandleItem):
    """経由点（role "waypoint:<i>"）と、経由点を作る中点（role "midpoint:<k>"）の丸。"""

    _PAINT_SIZE = 8.0
    kind = ""
    #: 修飾付きの押下を受けて何も始めなかった（release も何もしない）。
    _swallowed = False

    def __init__(self, owner: Any, parent_item: QGraphicsItem) -> None:
        super().__init__(owner, "midpoint:0", parent_item, shape="circle", size=10.0)

    def become(self, kind: str, index: int) -> None:
        self.role = f"{kind}:{index}"
        self.kind = kind
        solid = kind == "waypoint"
        self._brush_color = self._pen_color if solid else _HANDLE_DEFAULT_BRUSH
        self.setOpacity(1.0 if solid else 0.7)
        # 端点（+1）> 経由点 > アンカードット（+0）> 中点。
        self.setZValue(HANDLE_LAYER_Z + (0.5 if solid else -0.5))
        self.update()

    def set_cursor_shape(self, shape: Qt.CursorShape) -> None:
        if self.cursor().shape() != shape:
            self.setCursor(shape)

    def paint(self, painter: Any, option: Any, widget: Any = None) -> None:
        painter.setPen(QPen(QColor(self._pen_color)))
        painter.setBrush(QBrush(QColor(self._brush_color)))
        h = self._PAINT_SIZE
        painter.drawEllipse(QRectF(-h / 2.0, -h / 2.0, h, h))

    def mousePressEvent(self, event: QGraphicsSceneMouseEvent) -> None:
        self._swallowed = False
        if event.modifiers() & _SELECT_MODIFIERS and event.button() == Qt.MouseButton.LeftButton:
            # 選択操作は下の item へ渡す。下に何も無ければ受けて何もしない
            # （流すとラバーバンドが始まって選択が変わる）。
            below = press_target_skipping(
                self.scene(), event.scenePos(), None, "midpoint", "waypoint"
            )
            if below is None:
                self._swallowed = True
                event.accept()
            else:
                event.ignore()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QGraphicsSceneMouseEvent) -> None:
        if self._swallowed:
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QGraphicsSceneMouseEvent) -> None:
        if self._swallowed:
            self._swallowed = False
            event.accept()
            return
        super().mouseReleaseEvent(event)


def _restore_item_from_model(item: Any) -> None:
    """ドラッグ中のライブ表示（寸法・端点）を破棄してモデルの値へ戻す。undo は積まない。"""
    for name in ("clear_live_points", "clear_live", "sync_from_model"):
        fn = getattr(item, name, None)
        if callable(fn):
            fn()


def _release_item_to_model(item: Any) -> None:
    """`destroy()` 中のライブ表示の復元。`sync_from_model` の途中からでも呼べる。

    「ロック解除」の undo などでは `sync_from_model` の `setFlag`/`setVisible` が選択を
    外し、その中から `destroy()` に入る。そこで `sync_from_model` を再入させると内側の
    `finally` が `_syncing` を先に下ろしてしまうので、ライブ値のクリアだけを行う
    （寸法・位置・回転は選択が外れる前にモデル値が適用済み。残りは外側の sync が反映する）。
    """
    if not getattr(item, "_syncing", False):
        _restore_item_from_model(item)
        return
    for name in ("clear_live_points", "clear_live"):
        fn = getattr(item, name, None)
        if callable(fn):
            fn()


def make_handle(
    owner: Any,
    role: str,
    parent_item: QGraphicsItem,
    *,
    shape: str = "square",
    pen_color: str = _HANDLE_DEFAULT_PEN,
    brush_color: str = _HANDLE_DEFAULT_BRUSH,
    size: float | None = None,
) -> QGraphicsItem:
    """外部モジュール（`curve_node_overlay` 等）向けのハンドル生成口。

    `_HandleItem` は本モジュール内部の実装詳細のため直接 import させず、この
    ファクトリ越しに公開する。`owner` は `begin_drag`/`drag_to`/`end_drag` を
    持つダックタイピングの対象（`BoxHandleSet` 等と同じ契約）。`parent_item` は
    「所有者 item」（ハンドルは親子ではなくトップレベルで、位置は
    `handle.place(所有者ローカル座標)` で与える。生成時点ではシーンに載らない）。
    """
    return _HandleItem(
        owner,
        role,
        parent_item,
        shape=shape,
        pen_color=pen_color,
        brush_color=brush_color,
        size=size,
    )


class BoxHandleSet:
    """矩形/楕円用: 8方向リサイズハンドル + 1回転ハンドル。"""

    # destroy() 済み。破棄後の cancel_drag が place() で孤児ハンドルを再生成しないための印（R5-1）。
    _destroyed = False

    def __init__(self, parent_item: RectEllipseItem, rotatable: bool = True) -> None:
        self.parent_item = parent_item
        self._handles: dict[str, _HandleItem] = {
            role: _HandleItem(self, role, parent_item) for role in _RESIZE_ROLES
        }
        # 回転を持たない所有者（crop 矩形）には回転ハンドルを作らない（R3-S3）。出しても
        # 何もしない操作になり、最前面レイヤーで下のオブジェクトへのクリックも塞ぐ。
        self._rotate_handle: _HandleItem | None = (
            _HandleItem(self, "rotate", parent_item) if rotatable else None
        )
        self._old_geom: dict[str, float] | None = None
        # リサイズ中の吸着対象(吸着契約 §G-5)。`begin_drag` で 1 回だけ集めて
        # `drag_to` の毎イベントでは使い回す(性能。押下時に索引を1回だけ作る規約)。
        self._resize_snap_targets: dict[str, list[float]] = {"x": [], "y": []}
        # ドラッグ中の「実効ロール」（finding #2）。掴んだハンドルが反対側の辺を
        # 追い越すと、以後そのハンドルは追い越した側の辺を駆動することになる
        # （例: 'ml' で右端を追い越すと、以後は右端を駆動する）。`role` 自体は
        # 呼び出し元(`_HandleItem`)が常に元のハンドル名で渡してくるため、
        # `_drag_resize` が越えた辺を検出するたびにここへ書き戻し、以後の
        # イベント・吸着判定はこちらを使う。`begin_drag` で `role` にリセットし、
        # `end_drag` でクリアする。
        self._eff_role: str | None = None
        self.update_positions()

    def destroy(self) -> None:
        # ドラッグ中かは `detach()`（`active_handle_owner` を消す）より前に確定させる。
        dragging = self._old_geom is not None
        self._destroyed = True
        for h in list(self._handles.values()) + [self._rotate_handle]:
            if h is not None:
                h.detach()
        if dragging:
            self._discard_drag()

    def update_positions(self) -> None:
        if self._destroyed:
            return  # 切り離したハンドルを place() がシーンへ戻さないように（R5-1）
        w = self.parent_item.live_geometry()["width"]
        h = self.parent_item.live_geometry()["height"]
        positions = {
            "tl": QPointF(0.0, 0.0),
            "tm": QPointF(w / 2.0, 0.0),
            "tr": QPointF(w, 0.0),
            "ml": QPointF(0.0, h / 2.0),
            "mr": QPointF(w, h / 2.0),
            "bl": QPointF(0.0, h),
            "bm": QPointF(w / 2.0, h),
            "br": QPointF(w, h),
        }
        for role, pos in positions.items():
            self._handles[role].place(pos)
        if self._rotate_handle is not None:
            self._rotate_handle.place(QPointF(w / 2.0, -self._rotate_offset()))

    def cancel_drag(self) -> None:
        """左 release を取りこぼしたドラッグをモデル変更なしで破棄する（R4-ABORT-2）。"""
        if self._destroyed:
            return  # 破棄済み（後始末は `destroy()` が済ませている）
        self._discard_drag()

    def _discard_drag(self) -> None:
        """ドラッグのライブ状態をモデル変更なし・undo なしで捨てる。"""
        self._resize_snap_targets = {"x": [], "y": []}
        self._eff_role = None
        self._old_geom = None
        if not shiboken6.isValid(self.parent_item):
            return
        self.parent_item._resizing = False
        _release_item_to_model(self.parent_item)
        self.update_positions()
        _clear_snap_guides(self.parent_item.scene())

    def _rotate_offset(self) -> float:
        """回転ハンドルのオフセットを画面上で一定距離になるよう view の現在スケールで換算する。"""
        scene = self.parent_item.scene()
        if scene is not None:
            views = scene.views()
            if views:
                scale = views[0].transform().m11()
                if scale:
                    return _ROTATE_OFFSET / scale
        return _ROTATE_OFFSET

    def begin_drag(self, role: str, scene_pos: QPointF) -> None:
        self._old_geom = self.parent_item.model_geometry()
        # `set_live_rect` は原点を動かすリサイズ(tl/tm/ml/tr/bl)で `setPos` を
        # 呼ぶため、ドラッグ中は base_item の move スナップを抑止する
        # (M7レビュー所見: リサイズ中の move スナップ誤発火)。
        self.parent_item._resizing = True
        self._resize_snap_targets = self._collect_resize_snap_targets()
        self._eff_role = role

    def _collect_resize_snap_targets(self) -> dict[str, list[float]]:
        """吸着契約 §G-5: 動いている辺が吸着する他オブジェクトの候補値を集める。

        押下時(`begin_drag`)に 1 回だけ呼び、`drag_to` の毎イベントでは
        使い回す(性能。索引は押下時に1回だけ作る規約)。回転済みアイテムでは
        軸並行の辺吸着は意味を持たないため（`_snap_resize_edges` 側で
        `rotation != 0` を弾く）、ここでは常に候補を集めるだけに留める。
        """
        scene = self.parent_item.scene()
        # 候補は Alt（`snap_bypassed`）に関係なく `snap_enabled` だけで集める: 押下時に
        # Alt が押されていてもドラッグ中に離せば吸着へ戻れるように。実際に吸着するかは
        # `_snap_resize_edges`/`_snap_aspect_resize` が毎イベント `guides_active` で判定する。
        if scene is None or not getattr(scene, "snap_enabled", False):
            return {"x": [], "y": []}
        collect = getattr(scene, "collect_snap_targets", None)
        if not callable(collect):
            return {"x": [], "y": []}
        obj = getattr(self.parent_item, "obj", None)
        exclude = frozenset({obj.id}) if obj is not None else frozenset()
        boxes = collect(exclude_ids=exclude)
        x_targets: list[float] = []
        y_targets: list[float] = []
        for bx, by, bw, bh in boxes:
            x_targets.extend((bx, bx + bw / 2.0, bx + bw))
            y_targets.extend((by, by + bh / 2.0, by + bh))
        return {"x": x_targets, "y": y_targets}

    def drag_to(
        self,
        role: str,
        scene_pos: QPointF,
        modifiers: Qt.KeyboardModifier = Qt.KeyboardModifier.NoModifier,
    ) -> None:
        if self._old_geom is None:
            return
        if role == "rotate":
            self._drag_rotate(scene_pos)
        else:
            self._drag_resize(role, scene_pos, modifiers)

    def end_drag(self, role: str) -> None:
        self.parent_item._resizing = False
        self._resize_snap_targets = {"x": [], "y": []}
        self._eff_role = None
        if self._old_geom is None:
            return
        new_geom = self.parent_item.live_geometry()
        old_geom = self._old_geom
        self._old_geom = None
        if new_geom != old_geom:
            self.parent_item.commit_geometry(old_geom, new_geom)
        _clear_snap_guides(self.parent_item.scene())

    def _drag_resize(
        self,
        role: str,
        scene_pos: QPointF,
        modifiers: Qt.KeyboardModifier = Qt.KeyboardModifier.NoModifier,
    ) -> None:
        parent = self.parent_item
        cur = parent.live_geometry()
        w0, h0 = cur["width"], cur["height"]
        local_pos = parent.mapFromScene(scene_pos)

        # アスペクトロック対象（例: MathItem）は自由リサイズせず自然比を保つ
        # （バグ#2対応）。ロック無しのアイテム（Rect/Ellipse/Image 等）は従来どおり
        # 自由リサイズするが、Shift 押下中はドラッグ開始時点の縦横比を保つ。
        # 比の基準を live ではなく開始時ジオメトリに取るのは、ドラッグ途中で
        # Shift を押しても比がその瞬間の歪んだ値へ流れないようにするため。
        # rect/ellipse の角度制約（項目2）はスコープ外: Shift は既にここで
        # 「縦横比維持」（項目1）に割り当て済みで、同じ修飾キーに2つの意味を
        # 持たせるとユーザーの意図が曖昧になる。
        aspect: float | None = None
        if getattr(parent, "aspect_locked", False):
            aspect_ratio_fn = getattr(parent, "aspect_ratio", None)
            if callable(aspect_ratio_fn):
                aspect = aspect_ratio_fn()
        elif modifiers & Qt.KeyboardModifier.ShiftModifier and self._old_geom is not None:
            old_w = float(self._old_geom.get("width", 0.0))
            old_h = float(self._old_geom.get("height", 0.0))
            if old_w > 0.0 and old_h > 0.0:
                aspect = old_w / old_h

        # round2 finding #4: アスペクト分岐も自由リサイズ分岐と同じ実効ロール
        # （`self._eff_role or role`）を通して live box を解釈する。`cur`
        # （＝ live box）は毎イベント最新のものを取り直すため、free 分岐での
        # 反対側追い越し（finding #2）の後に Shift を押すと、アスペクト分岐が
        # 元の `role`（追い越し前のハンドル名）で live box を解釈してしまい、
        # 「マウス側の辺」を誤って固定辺と取り違えて箱を極小に潰す回帰があった
        # （round1 #32/#35 の半端な適用。free 分岐だけが `_eff_role` を読み書き
        # していた）。アスペクト分岐自体は辺を追い越して反転することが無いので
        # `_eff_role` を書き戻さない（読むだけ）。
        eff_role = self._eff_role or role
        if aspect is not None and aspect > 0.0:
            left, top, right, bottom = _aspect_resize_edges(eff_role, w0, h0, local_pos, aspect)
        else:
            # finding #2: 掴んだハンドルが反対側の辺を追い越すと、`role`
            # （元のハンドル名）をそのまま使い続けると「動いている辺」の解釈が
            # 次のイベントでズレる（`cur = parent.live_geometry()` は毎回
            # 最新のライブ box から取り直すため、追い越した後は origin が既に
            # 反対側へ移っている）。`self._eff_role` に前回までの実効ロールを
            # 持ち越し、今回さらに追い越したら l/r・t/b だけを個別に入れ替えて
            # 更新する（水平・垂直は独立: 角ハンドルで片方だけ追い越すことがある。
            # `eff_role` は上（アスペクト分岐と共通）で計算済み）。
            left, top, right, bottom = 0.0, 0.0, w0, h0
            if "l" in eff_role:
                left = local_pos.x()
            if "r" in eff_role:
                right = local_pos.x()
            if "t" in eff_role:
                top = local_pos.y()
            if "b" in eff_role:
                bottom = local_pos.y()
            if left > right:
                left, right = right, left
                eff_role = eff_role.translate(_H_FLIP)
            if top > bottom:
                top, bottom = bottom, top
                eff_role = eff_role.translate(_V_FLIP)
            # finding #2 パート2: _MIN_SIZE は「固定辺」を動かさず「動いている辺」
            # だけをそこへ寄せて満たす（中心座標の計算より前に行う）。これを
            # やらないと、マウスが固定辺のすぐ近くにある間、中心再計算のたびに
            # 固定辺自体がわずかにドリフトする（0.5px 程度の再センタリング）。
            if right - left < _MIN_SIZE:
                if "l" in eff_role:
                    left = right - _MIN_SIZE
                elif "r" in eff_role:
                    right = left + _MIN_SIZE
            if bottom - top < _MIN_SIZE:
                if "t" in eff_role:
                    top = bottom - _MIN_SIZE
                elif "b" in eff_role:
                    bottom = top + _MIN_SIZE
            self._eff_role = eff_role

        new_w = max(right - left, _MIN_SIZE)
        new_h = max(bottom - top, _MIN_SIZE)
        new_center_local = QPointF((left + right) / 2.0, (top + bottom) / 2.0)
        # `set_live_rect` が期待する座標系は「parent_item の親座標系」
        # （トップレベルアイテムなら scene 座標 = モデル x/y、crop オーバーレイの
        # ような子アイテムなら親アイテムのローカル座標）。mapToScene だと子アイテムで
        # 親の位置ぶんずれて crop 矩形が飛ぶ（バグ報告: ハンドルを掴むと四角が飛ぶ）。
        new_center_parent = parent.mapToParent(new_center_local)
        new_x = new_center_parent.x() - new_w / 2.0
        new_y = new_center_parent.y() - new_h / 2.0
        if aspect is not None and aspect > 0.0:
            # アスペクトロック時は主な辺を吸着し、もう一方を比から計算する
            # （finding #4、吸着契約 §G-5）。round2 finding #4: ここも `role`
            # ではなく `eff_role` を使う（追い越し後の実効ロール）。
            new_x, new_y, new_w, new_h = self._snap_aspect_resize(
                eff_role, local_pos, w0, h0, aspect, new_x, new_y, new_w, new_h
            )
        else:
            new_x, new_y, new_w, new_h = self._snap_resize_edges(
                eff_role, new_x, new_y, new_w, new_h
            )
        parent.set_live_rect(new_x, new_y, new_w, new_h)

    def _snap_resize_edges(
        self, role: str, x: float, y: float, w: float, h: float
    ) -> tuple[float, float, float, float]:
        """リサイズ後のエッジを他オブジェクトの辺・グリッドへ吸着する(吸着契約 §G-5)。

        動いている辺だけを対象にする（role に含まれる l/r/t/b のみ）。他オブジェクトの
        辺を優先し、見つからないときだけグリッドへ吸着する（`snap_edge` の段組み。
        `snapping.py` の move 系と同じ規則）。回転済みアイテム・子アイテム（crop
        オーバーレイ等、scene 座標系と一致しない）は対象外——`_drag_resize` 自体が
        中心を scene 座標へ写像する近似実装であり、回転ありでの軸並行エッジ吸着は
        見えている辺と食い違うため。

        **ガイドは実際に吸着した辺だけに出す**（`snap_edge` が返す bool を見る。
        旧実装は「吸着していないのに一番近いグリッド線へガイドを描く」バグを持って
        いた。§G-1 原因4）。

        **固定辺を追い越す吸着は却下する**（finding #2 パート3）。`role` は
        呼び出し元（`_drag_resize`）が追い越しを検出して更新した実効ロールで、
        動いている辺の反対側（固定辺）は `role` に含まれない文字が指す座標
        （`x`/`y`/`x+w`/`y+h` のうち動いていない方）である。吸着先が固定辺を
        追い越す、または `_MIN_SIZE`未満まで近づく候補は採用しない（採用すると
        「縮めようとしただけなのに動かないはずの固定辺が動く」事故になる）。
        """
        if self.parent_item.parentItem() is not None:
            return x, y, w, h
        if self.parent_item.obj.rotation % 360.0 != 0.0:
            return x, y, w, h
        scene = self.parent_item.scene()
        if not guides_active(scene):
            # Alt バイパス中: 候補は残っているのでここで明示的に止め、ガイドも消す。
            _clear_snap_guides(scene)
            return x, y, w, h
        grid_size = _grid_size_for_snap(scene)
        targets = self._resize_snap_targets
        if not grid_size and not targets["x"] and not targets["y"]:
            return x, y, w, h
        threshold = scene_threshold(scene, ALIGN_SNAP_SCREEN_PX)
        left, top, right, bottom = x, y, x + w, y + h
        guides: list[tuple[str, float]] = []
        if "l" in role:
            candidate, snapped = snap_edge(left, targets["x"], grid_size, threshold)
            if snapped and candidate <= right - _MIN_SIZE:
                left = candidate
                guides.append(("v", left))
        if "r" in role:
            candidate, snapped = snap_edge(right, targets["x"], grid_size, threshold)
            if snapped and candidate >= left + _MIN_SIZE:
                right = candidate
                guides.append(("v", right))
        if "t" in role:
            candidate, snapped = snap_edge(top, targets["y"], grid_size, threshold)
            if snapped and candidate <= bottom - _MIN_SIZE:
                top = candidate
                guides.append(("h", top))
        if "b" in role:
            candidate, snapped = snap_edge(bottom, targets["y"], grid_size, threshold)
            if snapped and candidate >= top + _MIN_SIZE:
                bottom = candidate
                guides.append(("h", bottom))
        # _MIN_SIZE は「固定辺」を動かさず「動いている辺」をそこへ寄せて満たす
        # （`_drag_resize` パート2 と同じ規則。ここでの再アンカーは主に
        # 角ハンドルで l/r 双方が role に含まれない場合の保険）。
        if right - left < _MIN_SIZE:
            if "l" in role:
                left = right - _MIN_SIZE
            elif "r" in role:
                right = left + _MIN_SIZE
            else:
                right = left + _MIN_SIZE
        if bottom - top < _MIN_SIZE:
            if "t" in role:
                top = bottom - _MIN_SIZE
            elif "b" in role:
                bottom = top + _MIN_SIZE
            else:
                bottom = top + _MIN_SIZE
        set_guides = getattr(scene, "set_snap_guides", None)
        if callable(set_guides):
            set_guides(guides)
        return left, top, right - left, bottom - top

    def _snap_aspect_resize(
        self,
        role: str,
        local_pos: QPointF,
        w0: float,
        h0: float,
        aspect: float,
        x: float,
        y: float,
        w: float,
        h: float,
    ) -> tuple[float, float, float, float]:
        """縦横比固定リサイズ(Shift・math)でも主な辺を吸着する(finding #4、
        吸着契約 §G-5「縦横比固定のときは主な辺を吸着し、もう一方を比から計算」)。

        `x, y, w, h` は `_aspect_resize_edges` が既に計算した、この回の
        （未吸着の）アスペクト保持後の box（scene 座標。`_snap_resize_edges` と
        同じガード――parentItem() が無く回転 0 のときだけ scene 座標と一致する
        ため呼び出し元で保証済み）。**駆動軸**（ml/mr は x、tm/bm は y、角は
        `_aspect_free_dims` の自由な幅/高さの大きい方——アスペクト適用「前」の
        生の値で判定する必要がある。適用後の w/h は常に `w == h*aspect` を
        満たすため、適用後の値では駆動軸を判定できない）の辺だけを吸着し、
        固定側の辺（反対側の辺、または非駆動軸は中心）はそのまま、もう一方の
        寸法を `aspect` から再計算する。非駆動軸は吸着しない(比が崩れるため)。
        """
        parent = self.parent_item
        scene = parent.scene()
        if parent.parentItem() is not None or parent.obj.rotation % 360.0 != 0.0:
            _clear_snap_guides(scene)
            return x, y, w, h
        grid_size = _grid_size_for_snap(scene)
        targets = self._resize_snap_targets
        if not guides_active(scene) or not grid_size and not targets["x"] and not targets["y"]:
            _clear_snap_guides(scene)
            return x, y, w, h

        has_h = _has_horizontal_component(role)
        has_v = _has_vertical_component(role)
        if has_h and has_v:
            free_w, free_h = _aspect_free_dims(role, w0, h0, local_pos)
            axis = "x" if free_w >= free_h * aspect else "y"
        elif has_h:
            axis = "x"
        elif has_v:
            axis = "y"
        else:
            _clear_snap_guides(scene)
            return x, y, w, h

        threshold = scene_threshold(scene, ALIGN_SNAP_SCREEN_PX)
        if axis == "x":
            if "l" in role:
                candidate, snapped = snap_edge(x, targets["x"], grid_size, threshold)
                fixed_right = x + w
                if not snapped or candidate > fixed_right - _MIN_SIZE:
                    _clear_snap_guides(scene)
                    return x, y, w, h
                new_w = fixed_right - candidate
                new_x = candidate
            else:
                candidate, snapped = snap_edge(x + w, targets["x"], grid_size, threshold)
                fixed_left = x
                if not snapped or candidate < fixed_left + _MIN_SIZE:
                    _clear_snap_guides(scene)
                    return x, y, w, h
                new_w = candidate - fixed_left
                new_x = fixed_left
            new_h = new_w / aspect
            if "t" in role:
                new_y = (y + h) - new_h
            elif "b" in role:
                new_y = y
            else:
                new_y = (y + h / 2.0) - new_h / 2.0
            guide: tuple[str, float] = ("v", candidate)
        else:
            if "t" in role:
                candidate, snapped = snap_edge(y, targets["y"], grid_size, threshold)
                fixed_bottom = y + h
                if not snapped or candidate > fixed_bottom - _MIN_SIZE:
                    _clear_snap_guides(scene)
                    return x, y, w, h
                new_h = fixed_bottom - candidate
                new_y = candidate
            else:
                candidate, snapped = snap_edge(y + h, targets["y"], grid_size, threshold)
                fixed_top = y
                if not snapped or candidate < fixed_top + _MIN_SIZE:
                    _clear_snap_guides(scene)
                    return x, y, w, h
                new_h = candidate - fixed_top
                new_y = fixed_top
            new_w = new_h * aspect
            if "l" in role:
                new_x = (x + w) - new_w
            elif "r" in role:
                new_x = x
            else:
                new_x = (x + w / 2.0) - new_w / 2.0
            guide = ("h", candidate)

        set_guides = getattr(scene, "set_snap_guides", None)
        if callable(set_guides):
            set_guides([guide])
        return new_x, new_y, new_w, new_h

    def _drag_rotate(self, scene_pos: QPointF) -> None:
        parent = self.parent_item
        cur = parent.live_geometry()
        center_scene = parent.mapToScene(QPointF(cur["width"] / 2.0, cur["height"] / 2.0))
        dx = scene_pos.x() - center_scene.x()
        dy = scene_pos.y() - center_scene.y()
        angle = math.degrees(math.atan2(dy, dx)) + 90.0
        parent.set_live_rotation(angle)


_ANCHOR_DOT_SIZE = 6.0
_ANCHOR_DOT_COLOR = "#FF6D00"  # 端点ハンドル(青四角)と区別するオレンジの円。
_AUTO_DOT_COLOR = "#00C853"  # 自動(nearest)ドットを識別する緑系の円。
_AUTO_DOT_OFFSET = 24.0  # 回転ハンドルと同様、画面上で一定距離になるよう view スケールで換算。


class _AnchorDotSet:
    """アンカードット（接続/接着先の種類別アンカー集合を示す UI）の生成・同期を担う
    共有ヘルパー（P4/P5契約 (B) B-3）。

    `ConnectorHandleSet`（sides=("source","target")）と `EndpointHandleSet`
    （sides=("p1","p2")）で共有する。`parent_item` は `anchor_positions(which)` /
    `current_anchor(which)` / `bound_box(which)` / `set_anchor(which, name)` を
    持つダックタイピング対象（`ConnectorItem`/`LineItem` の共通契約、B-1/B-2）。
    `owner` はドット `_HandleItem` の `owner`（マウスイベントの委譲先。呼び出し元の
    `ConnectorHandleSet`/`EndpointHandleSet` 自身を渡す——`begin_drag`/`drag_to`/
    `end_drag` の他ロール分岐と同じオブジェクトにまとめるため）。

    保存契約（`ConnectorHandleSet` 側で勝手に変えない。既存5ファイルが依拠）:
    ロール文字列は `f"anchor:{side}:{name}"`（自動ドットは `...:nearest`）のまま、
    辞書 `dots` は再構築のたびに identity を保つ（`clear()` してから詰める）。
    """

    _destroyed = False

    def __init__(self, parent_item: Any, owner: Any, sides: tuple[str, str]) -> None:
        self.parent_item = parent_item
        self.owner = owner
        self.sides = sides
        self.dots: dict[str, _HandleItem] = {}

    def destroy(self) -> None:
        self._destroyed = True
        for handle in self.dots.values():
            handle.detach()
        self.dots.clear()

    def auto_dot_offset(self) -> float:
        """自動ドットのオフセットを画面上で一定距離になるよう view の現在スケールで換算する。"""
        scene = self.parent_item.scene()
        if scene is not None:
            views = scene.views()
            if views:
                scale = views[0].transform().m11()
                if scale:
                    return _AUTO_DOT_OFFSET / scale
        return _AUTO_DOT_OFFSET

    def _connected_anchor_sets(self) -> dict[str, dict[str, Point]]:
        connected: dict[str, dict[str, Point]] = {}
        for which in self.sides:
            anchor_set = self.parent_item.anchor_positions(which)
            if anchor_set is not None:
                connected[which] = anchor_set
        return connected

    def _expected_roles(self, connected: dict[str, dict[str, Point]]) -> set[str]:
        expected: set[str] = set()
        for which, anchor_set in connected.items():
            for name in anchor_set:
                expected.add(f"anchor:{which}:{name}")
            expected.add(f"anchor:{which}:nearest")
        return expected

    def sync(self) -> None:
        if self._destroyed:
            return  # 破棄後に作り直すと孤児ドットになる（R5-1）
        connected = self._connected_anchor_sets()
        if set(self.dots) != self._expected_roles(connected):
            # 接続状態(付け替え/切り離し)や接続先の種類(箱型9点<->直線3点)が
            # 変わった場合は作り直す(契約 §3)。
            self._rebuild(connected)
            return
        for which, anchor_set in connected.items():
            current = self.parent_item.current_anchor(which)
            for name, (px, py) in anchor_set.items():
                dot = self.dots.get(f"anchor:{which}:{name}")
                if dot is None:
                    continue
                dot.place(QPointF(px, py))
                dot.set_highlighted(name == current)
            self._position_auto(which, current)

    def _position_auto(self, which: str, current: str) -> None:
        """自動(nearest)ドットを接続/接着先の**種類別アンカー基準点**の少し上に置く。

        軸並行 bbox の上辺中央（旧実装）だと、直線/矢印のように bbox が実体から
        大きく外れる形状（対角線など）では緑ドットが線から離れた空間に浮いて
        見えてしまう（バグ報告）。種類別アンカー集合（箱型9点/直線3点、
        `anchor_positions()`）を基準にすることで、箱型は従来どおり上辺の上、
        直線/矢印は線分の中点（`center`）の少し上＝線のすぐ近くに追従する。
        """
        auto_dot = self.dots.get(f"anchor:{which}:nearest")
        if auto_dot is None:
            return
        anchor_set = self.parent_item.anchor_positions(which)
        ref: Point | None = None
        if anchor_set is not None:
            ref = anchor_set.get("top") or anchor_set.get("center")
        if ref is None:
            box = self.parent_item.bound_box(which)
            if box is not None:
                x, y, w, _h = box
                ref = (x + w / 2.0, y)
        if ref is not None:
            offset = self.auto_dot_offset()
            auto_dot.place(QPointF(ref[0], ref[1] - offset))
        auto_dot.set_highlighted(current == "nearest")

    def _rebuild(self, connected: dict[str, dict[str, Point]]) -> None:
        # `detach()` は `active_handle_owner` を消すが、作り直しではセットは生きていて
        # 端点ドラッグも続きうる。消えたままだと release 取りこぼしの自己修復が届かない。
        scene = self.parent_item.scene()
        active = getattr(scene, "active_handle_owner", None)
        for handle in self.dots.values():
            handle.detach()
        self.dots.clear()
        if active is self.owner:
            scene.active_handle_owner = active
        for which, anchor_set in connected.items():
            current = self.parent_item.current_anchor(which)
            for name, (px, py) in anchor_set.items():
                role = f"anchor:{which}:{name}"
                dot = _HandleItem(
                    self.owner,
                    role,
                    self.parent_item,
                    shape="circle",
                    pen_color=_ANCHOR_DOT_COLOR,
                    brush_color=_ANCHOR_DOT_COLOR if name == current else "#FFFFFF",
                    size=_ANCHOR_DOT_SIZE,
                )
                dot.place(QPointF(px, py))
                self.dots[role] = dot
            auto_role = f"anchor:{which}:nearest"
            auto_dot = _HandleItem(
                self.owner,
                auto_role,
                self.parent_item,
                shape="circle",
                pen_color=_AUTO_DOT_COLOR,
                brush_color=_AUTO_DOT_COLOR if current == "nearest" else "#FFFFFF",
                size=_ANCHOR_DOT_SIZE,
            )
            self.dots[auto_role] = auto_dot
            self._position_auto(which, current)

    def begin_drag(self, role: str) -> bool:
        """`role` が `"anchor:<which>:<name>"` ならアンカーを変更して True(消費済み)を
        返す。それ以外（"source"/"target"/"p1"/"p2"）は何もせず False を返す。
        """
        if not role.startswith("anchor:"):
            return False
        _, which, name = role.split(":")
        self.parent_item.set_anchor(which, name)
        return True


_LABEL_SNAP_SCREEN_PX = 6.0  # ラベルが線の上へ吸着する距離(画面px)。
_LABEL_DRAG_START_SCREEN_PX = 3.0  # これ未満の揺れはクリック扱い(`ToolManager` と同じ)。


class _LabelHandle:
    """線のラベルの掴み用 item（role "label"）の生成・追従・ドラッグを担う共有ヘルパー。

    `EndpointHandleSet` と `ConnectorHandleSet` が持つ。掴み用 item はラベルがあり、
    かつ所有者が単独で選択され、入っていないグループのメンバーでない間だけ存在する
    （複数選択やグループでは、ラベルの上からのドラッグも全体の移動にする）。
    `parent_item` は `LineLabelMixin` を継承した item、
    `owner` は item の `_HandleItem.owner`（呼び出し元のハンドル集合）。
    """

    _destroyed = False

    def __init__(self, parent_item: Any, owner: Any) -> None:
        self.parent_item = parent_item
        self.owner = owner
        self.handle: _HandleItem | None = None
        # ドラッグ中だけ非 None: (押下位置, その時点のラベル中心)。
        self._drag: tuple[QPointF, Point] | None = None
        self._moved = False

    def sync(self) -> None:
        """ラベルの有無・位置・選択数に合わせて掴み用 item を生成・移動・破棄する。"""
        if self._destroyed:
            return  # 破棄後に作り直すと孤児ハンドルになる（R5-1）
        parent = self.parent_item
        scene = parent.scene()
        rect = parent.label_rect()
        if (
            rect is None
            or not parent.label_group_open()
            or (scene is not None and any(o is not parent for o in scene.selectedItems()))
        ):
            self._remove()
            return
        if self.handle is None:
            self.handle = _LabelGrabItem(self.owner, parent)
        self.handle.set_box(rect)

    def _remove(self) -> None:
        """掴み用 item だけを外す（セットは生きている）。"""
        if self.handle is None:
            return
        scene = self.parent_item.scene()
        active = getattr(scene, "active_handle_owner", None)
        self.handle.detach()
        self.handle = None
        if self._drag is not None:
            # ラベル自身のドラッグ中に消えた（Ctrl+Z・選択の追加等）。release は届かない。
            self.cancel()
        elif active is self.owner:
            # `detach()` が消した端点ドラッグの登録を戻す（`_AnchorDotSet._rebuild` と同じ）。
            scene.active_handle_owner = active

    def destroy(self) -> None:
        self._destroyed = True
        if self.handle is not None:
            self.handle.detach()
            self.handle = None
        self.cancel()

    def cancel(self) -> None:
        """ドラッグ中ならモデル変更なし・undo なしで捨てる。"""
        if self._drag is None:
            return
        self._drag = None
        self._moved = False
        item = self.parent_item
        if shiboken6.isValid(item) and item.live_label() != (None, None):
            item.set_live_label(None, None)

    def begin_drag(self, scene_pos: QPointF) -> None:
        obj = self.parent_item.obj
        center = label_anchor(
            self.parent_item._label_points(), obj.label_position, obj.label_offset
        )
        self._drag = (QPointF(scene_pos), center)
        self._moved = False

    def drag_to(self, scene_pos: QPointF) -> None:
        if self._drag is None:
            return
        press, center = self._drag
        scene = self.parent_item.scene()
        dx = scene_pos.x() - press.x()
        dy = scene_pos.y() - press.y()
        if not self._moved:
            if math.hypot(dx, dy) < scene_threshold(scene, _LABEL_DRAG_START_SCREEN_PX):
                return
            self._moved = True
        position, offset = project_onto_polyline(
            self.parent_item._label_points(), (center[0] + dx, center[1] + dy)
        )
        if math.hypot(*offset) < scene_threshold(scene, _LABEL_SNAP_SCREEN_PX) and not getattr(
            scene, "snap_bypassed", False
        ):
            offset = (0.0, 0.0)
        self.parent_item.set_live_label(position, offset)

    def end_drag(self) -> None:
        """見えていた位置を 1 undo で確定する。"""
        if self._drag is None:
            return
        self._drag = None
        self._moved = False
        item = self.parent_item
        # 一度も動かしていない、または途中のモデル同期（undo 等）で解除されていれば None。
        position, offset = item.live_label()
        item.set_live_label(None, None)
        obj = item.obj
        if position is None or offset is None or obj.locked or not obj.visible:
            return
        if not has_label(obj):
            return
        old = {"label_position": obj.label_position, "label_offset": list(obj.label_offset)}
        new = {"label_position": position, "label_offset": list(offset)}
        before = (old["label_position"], *old["label_offset"])
        after = (new["label_position"], *new["label_offset"])
        if all(
            math.isclose(a, b, rel_tol=0.0, abs_tol=1e-6)
            for a, b in zip(after, before, strict=True)
        ):
            return
        undo_stack = getattr(item.scene(), "undo_stack", None)
        if undo_stack is None:
            return
        from app.commands.commands import SetGeometryCommand

        # 2 キーで 1 エントリ。mergeable=False なのでドラッグごとに別の undo になる。
        undo_stack.push(SetGeometryCommand(item._document, obj, new, old, text="move label"))


_WAYPOINT_DRAG_START_SCREEN_PX = 3.0  # これ未満の揺れはクリック扱い。
_MIDPOINT_MIN_RUN_SCREEN_PX = 32.0  # これより短い直線には中点を出さない。
_MIDPOINT_LABEL_PAD_SCREEN_PX = 6.0  # 中点がラベルの箱から空ける距離。
_RUN_INSET = 24.0  # 端につながる直線をずらすとき、端点の手前に残す長さ（シーン px）。
# 中点の中心がアンカードットの中心から空ける距離（中点の半径 5 + ドットの半径 3）と、
# ドットをよけた残りに中点を置ける最小の長さ（中点の直径）。
_MIDPOINT_DOT_PAD_SCREEN_PX = 8.0
_MIDPOINT_MIN_PIECE_SCREEN_PX = 10.0

_SELECT_MODIFIERS = Qt.KeyboardModifier.ShiftModifier | Qt.KeyboardModifier.ControlModifier


def press_target_skipping(
    scene: Any, scene_pos: QPointF, event: Any, *kinds: str
) -> QGraphicsItem | None:
    """左 press が渡る item を、`kinds`（"midpoint" / "waypoint"）のハンドルを飛ばして返す。

    `press_target_item_at` と同じ規則（ロック済み・左を受けない item は飛ばす）。
    """
    for item in _items_at(scene, scene_pos, event):
        if str(getattr(item, "role", "")).partition(":")[0] in kinds:
            continue
        if getattr(getattr(item, "obj", None), "locked", False):
            continue
        if _accepts_button(item, Qt.MouseButton.LeftButton):
            return item
    return None


class _WaypointHandles:
    """コネクタの経由点と中点のハンドル。`ConnectorHandleSet` が持つ。

    コネクタが単独で選択されている間だけ存在する（ラベルの掴みと同じ条件）。
    orthogonal の中点は経路の直線 1 本ごとに置き、その直線を法線方向へずらす。
    straight の中点は区間ごとに置き、その位置に経由点を 1 つ作る。
    """

    _destroyed = False

    def __init__(self, parent_item: Any, owner: Any) -> None:
        self.parent_item = parent_item
        self.owner = owner
        self.points: list[_WaypointHandleItem] = []
        self.mids: list[_WaypointHandleItem] = []
        # ドラッグ中だけ非 None（`begin_drag` が作る）。
        self._drag: dict[str, Any] | None = None
        self._moved = False

    # -- 表示
    def sync(self) -> None:
        if self._destroyed:
            return  # 破棄後に作り直すと孤児ハンドルになる（R5-1）
        parent = self.parent_item
        scene = parent.scene()
        if not parent.label_group_open() or (
            scene is not None and any(o is not parent for o in scene.selectedItems())
        ):
            self._remove()
            return
        if self._drag is not None:
            # ドラッグ中は item を増減しない（掴んでいる item を外すと release が届かない）。
            grabbed = self._drag["item"]
            others = self.mids if "run" not in self._drag else [*self.mids, *self.points]
            for handle in others:
                handle.setVisible(handle is grabbed)
            grabbed.place(QPointF(*self._drag["at"]))
            return
        waypoints, legs = parent.route_legs()
        runs = self._runs()
        self._fit(self.points, len(waypoints), "waypoint")
        self._fit(self.mids, len(runs), "midpoint")
        for handle, p in zip(self.points, waypoints, strict=True):
            handle.set_cursor_shape(Qt.CursorShape.SizeAllCursor)
            handle.place(QPointF(*p))
        pad = scene_threshold(scene, _MIDPOINT_LABEL_PAD_SCREEN_PX)
        label = parent.label_rect()
        box = None if label is None else label.adjusted(-pad, -pad, pad, pad).getRect()
        room = scene_threshold(scene, _MIDPOINT_MIN_RUN_SCREEN_PX)
        piece = scene_threshold(scene, _MIDPOINT_MIN_PIECE_SCREEN_PX)
        dot_pad = scene_threshold(scene, _MIDPOINT_DOT_PAD_SCREEN_PX)
        dots = [
            (d.scenePos().x() - dot_pad, d.scenePos().y() - dot_pad, 2 * dot_pad, 2 * dot_pad)
            for d in self.owner._dot_set.dots.values()
        ]
        # straight は 1 点ずつ、orthogonal は直線を 1 本ずらすと最大で角の分だけ点が増える。
        grow = 1 if parent.obj.routing == "straight" else 4
        full = len(waypoints) + grow > MAX_WAYPOINTS
        for handle, (points, info) in zip(self.mids, runs, strict=True):
            clear = waypoint_edit.longest_clear_run(points, box)
            if full or clear is None or math.dist(*clear) < room:
                handle.setVisible(False)
                continue
            # アンカードットは中点より手前なので、重ならない部分へ寄せる。
            clear = waypoint_edit.longest_clear_run(points, box, *dots)
            if clear is None or math.dist(*clear) < piece:
                handle.setVisible(False)
                continue
            shape = Qt.CursorShape.SizeAllCursor
            if isinstance(info, tuple):
                horizontal = info[1].horizontal
                shape = Qt.CursorShape.SizeVerCursor if horizontal else Qt.CursorShape.SizeHorCursor
            handle.set_cursor_shape(shape)
            (ax, ay), (bx, by) = clear
            handle.place(QPointF((ax + bx) / 2.0, (ay + by) / 2.0))

    def _runs(self) -> list[tuple[list[Point], Any]]:
        """中点を置く直線の (点列, ドラッグに要る情報)。"""
        _waypoints, legs = self.parent_item.route_legs()
        if self.parent_item.obj.routing == "straight":
            return [(list(leg), k) for k, leg in enumerate(legs)]
        vertices = waypoint_edit.route_vertices(legs)
        return [
            ([vertices[r.first][0], vertices[r.last][0]], (vertices, r))
            for r in waypoint_edit.straight_runs(vertices)
        ]

    def _fit(self, pool: list[_WaypointHandleItem], count: int, kind: str) -> None:
        if len(pool) != count:
            scene = self.parent_item.scene()
            active = getattr(scene, "active_handle_owner", None)
            while len(pool) > count:
                pool.pop().detach()
            while len(pool) < count:
                pool.append(_WaypointHandleItem(self.owner, self.parent_item))
            if active is self.owner:
                # `detach()` が消した端点ドラッグの登録を戻す（`_AnchorDotSet._rebuild` と同じ）。
                scene.active_handle_owner = active
        for i, handle in enumerate(pool):
            if handle.role != f"{kind}:{i}" or handle.kind != kind:
                handle.become(kind, i)

    def _detach_all(self) -> None:
        for handle in (*self.points, *self.mids):
            handle.detach()
        self.points, self.mids = [], []

    def _remove(self) -> None:
        """item だけを外す（セットは生きている）。"""
        if not self.points and not self.mids:
            return
        scene = self.parent_item.scene()
        active = getattr(scene, "active_handle_owner", None)
        self._detach_all()
        if self._drag is not None:
            # ドラッグ中に消えた（選択の追加等）。release は届かない。
            self.cancel()
        elif active is self.owner:
            scene.active_handle_owner = active

    def destroy(self) -> None:
        self._destroyed = True
        self._detach_all()
        self.cancel()

    def cancel(self) -> None:
        """ドラッグ中ならモデル変更なし・undo なしで捨てる。"""
        if self._drag is None:
            return
        self._drag = None
        self._moved = False
        item = self.parent_item
        if shiboken6.isValid(item):
            _clear_snap_guides(item.scene())
            self._restore()

    def _restore(self) -> None:
        item = self.parent_item
        if item.live_waypoints() is not None:
            item.set_live_waypoints(None)
        elif item._handles is not None:
            item._handles.update_positions()

    # -- ドラッグ
    def begin_drag(self, role: str, scene_pos: QPointF) -> None:
        name, _, text = role.partition(":")
        index = int(text)
        pool = self.mids if name == "midpoint" else self.points
        if index >= len(pool):
            return
        item = pool[index]
        base = list(self.parent_item.route_legs()[0])
        at = (item.scenePos().x(), item.scenePos().y())
        drag: dict[str, Any] = {"item": item, "press": QPointF(scene_pos), "at": at}
        if name == "midpoint":
            drag["route"] = simplify_polyline(self.parent_item._points)
        if name == "waypoint":
            drag |= {"origin": base[index], "before": base[:index], "after": base[index + 1 :]}
        else:
            info = self._runs()[index][1]
            if isinstance(info, tuple):
                drag |= {"origin": at, "vertices": info[0], "run": info[1], "shift": None}
            else:
                drag |= {"origin": at, "before": base[:info], "after": base[info:]}
        self._drag = drag
        self._moved = False

    def drag_to(self, scene_pos: QPointF) -> None:
        drag = self._drag
        if drag is None:
            return
        scene = self.parent_item.scene()
        dx = scene_pos.x() - drag["press"].x()
        dy = scene_pos.y() - drag["press"].y()
        if not self._moved:
            if math.hypot(dx, dy) < scene_threshold(scene, _WAYPOINT_DRAG_START_SCREEN_PX):
                return
            self._moved = True
        ox, oy = drag["origin"]
        x, y = ox + dx, oy + dy
        run = drag.get("run")
        if run is not None:
            x, y = (ox, y) if run.horizontal else (x, oy)
        raw = (x, y)
        guides: list[tuple[str, float]] = []
        if guides_active(scene):
            xs, ys = self._snap_lines(drag)
            grid = _grid_size_for_snap(scene)
            limit = scene_threshold(scene, ALIGN_SNAP_SCREEN_PX)
            if run is None or not run.horizontal:
                x, hit = snap_edge(x, xs, grid, limit)
                if hit:
                    guides.append(("v", x))
            if run is None or run.horizontal:
                y, hit = snap_edge(y, ys, grid, limit)
                if hit:
                    guides.append(("h", y))
        set_guides = getattr(scene, "set_snap_guides", None)
        if callable(set_guides):
            set_guides(guides)
        drag["at"] = (x, y)
        if run is None:
            self.parent_item.set_live_waypoints([*drag["before"], (x, y), *drag["after"]])
            return
        shift = self._shifted(drag, y - oy if run.horizontal else x - ox)
        if (x, y) != raw and shift is not None and not self._reaches(shift):
            # 吸着先に直線を置けない（接続先の辺の高さなど）。吸着しない位置でやり直す。
            x, y = raw
            drag["at"] = raw
            if callable(set_guides):
                set_guides([])
            shift = self._shifted(drag, y - oy if run.horizontal else x - ox)
        drag["shift"] = shift
        self.parent_item.set_live_waypoints(None if shift is None else shift[0])

    def _shifted(self, drag: dict[str, Any], delta: float) -> Any:
        if abs(delta) < 1e-6:
            return None
        return waypoint_edit.shift_run(drag["vertices"], drag["run"], delta, _RUN_INSET)

    def _reaches(self, shift: Any) -> bool:
        """ずらした直線（の中ほど）を、解いた経路が通るか。"""
        points, _old, ((ax, ay), (bx, by)) = shift
        mx, my = (ax + bx) / 2.0, (ay + by) / 2.0
        route = self.parent_item.solve_waypoints(points)
        return any(
            min(p[0], q[0]) - 1e-6 <= mx <= max(p[0], q[0]) + 1e-6
            and min(p[1], q[1]) - 1e-6 <= my <= max(p[1], q[1]) + 1e-6
            for p, q in zip(route, route[1:], strict=False)
        )

    def _snap_lines(self, drag: dict[str, Any]) -> tuple[list[float], list[float]]:
        """そろえる x / y。動かしている点に依存しない値だけを使う。"""
        run = drag.get("run")
        if run is not None:
            vertices = drag["vertices"]
            near = [vertices[i][0] for i in (run.first - 1, run.last + 1) if 0 <= i < len(vertices)]
            return [p[0] for p in near], [p[1] for p in near]
        xs: list[float] = []
        ys: list[float] = []
        for points, index, which in ((drag["before"], -1, "source"), (drag["after"], 0, "target")):
            if points:
                lines = ([points[index][0]], [points[index][1]])
            else:
                lines = self.parent_item.end_snap_lines(which)
            xs += lines[0]
            ys += lines[1]
        return xs, ys

    def end_drag(self) -> None:
        """見えていた経路を 1 undo で確定する。"""
        drag = self._drag
        if drag is None:
            return
        self._drag = None
        self._moved = False
        item = self.parent_item
        _clear_snap_guides(item.scene())
        # 一度も動かしていない、または途中のモデル同期で解除されていれば None。
        live = item.live_waypoints()
        if live is not None and drag.get("run") is not None:
            live = waypoint_edit.prune(item.solve_waypoints, *drag["shift"])
        # 中点から引いても経路が変わらなければ、見えない経由点も空の undo も残さない。
        if live is not None and "route" in drag:
            if waypoint_edit.same_route(simplify_polyline(item._points), drag["route"]):
                live = None
        obj = item.obj
        old = [list(p) for p in obj.waypoints]
        new = None if live is None else [[float(x), float(y)] for x, y in live]
        undo_stack = getattr(item.scene(), "undo_stack", None)
        if (
            new is None
            or undo_stack is None
            or obj.locked
            or not obj.visible
            or len(new) > max(MAX_WAYPOINTS, len(old))
            or (
                len(new) == len(old)
                and all(math.dist(p, q) <= 1e-6 for p, q in zip(new, old, strict=True))
            )
        ):
            self._restore()
            return
        # 数が減るときは後ろから外すので、掴んでいる item を先頭へ寄せて残す
        # （自分の release の処理中に外さない）。
        pool = self.mids if drag["item"] in self.mids else self.points
        pool.insert(0, pool.pop(pool.index(drag["item"])))
        from app.commands.commands import SetGeometryCommand

        # live は残したまま push する（`sync_from_model` が消すので解くのは 1 回）。
        text = "経由点を追加" if len(new) > len(old) else "経由点を移動"
        undo_stack.push(
            SetGeometryCommand(
                item._document, obj, {"waypoints": new}, {"waypoints": old}, text=text
            )
        )


class EndpointHandleSet:
    """line/arrow 用: p1/p2 の2端点ハンドル + アンカードット（B-3）。

    アンカードットの生成・同期は `ConnectorHandleSet` と共有する `_AnchorDotSet`
    （sides=("p1","p2")）に委譲する。line は自分自身も他の line/connector の
    接着先になり得るため、`ConnectorItem` には無い「弦」（両端を同じオブジェクトに
    接着する）を禁止しない（`LineItem.commit_endpoint_drop` 参照）。
    """

    # destroy() 済み。破棄後の cancel_drag が place() で孤児ハンドルを再生成しないための印（R5-1）。
    _destroyed = False

    def __init__(self, parent_item: LineItem) -> None:
        self.parent_item = parent_item
        self._handles: dict[str, _HandleItem] = {
            "p1": _HandleItem(self, "p1", parent_item),
            "p2": _HandleItem(self, "p2", parent_item),
        }
        self._old_geom: dict[str, list[float]] | None = None
        # Shift 制約の軸（drag_to）専用のスナップショット。`_old_geom`（undo の
        # ベースライン、`model_geometry()`＝モデルの生キャッシュ）とは別に持つ
        # （レビュー major所見）。接着端は `obj.p1`/`obj.p2` が「最後に画面へ
        # 表示されていた座標」のキャッシュに過ぎず、接続先がドラッグ開始前に
        # 動いていると陳腐化している。Shift の軸には begin_drag 時点で画面に
        # 実際に見えている座標（`live_geometry()`）を使うことで、見えている線と
        # 同じ角度に制約できるようにする。
        self._anchor_geom: dict[str, list[float]] | None = None
        # click-without-drag ガード: `drag_to` が一度も呼ばれない(=マウスが動かない
        # まま press→release だけが来た)場合、`commit_endpoint_drop` を呼ばない。
        # `LineItem` は connector と違い「胴体でドロップしたら再接続」を行わない
        # ため、これが無いと接着済み端点のハンドルをただクリックしただけで
        # `_snap_target=None` のまま切り離し(detach)扱いになり、見た目は座標が
        # 変わらないのにモデルの p1_id/p2_id が消える(advisor 指摘のバグ)。
        self._drag_moved: bool = False
        self._dot_set = _AnchorDotSet(parent_item, self, sides=("p1", "p2"))
        self._label = _LabelHandle(parent_item, self)
        self.update_positions()

    @property
    def _anchor_dots(self) -> dict[str, _HandleItem]:
        """接着端のアンカードット（read-only。`_AnchorDotSet.dots` への委譲）。"""
        return self._dot_set.dots

    def destroy(self) -> None:
        dragging = self._old_geom is not None  # `detach()` より前に判定する
        self._destroyed = True
        for h in self._handles.values():
            h.detach()
        self._dot_set.destroy()
        self._label.destroy()
        if dragging:
            self._discard_drag()

    def sync_label_z(self) -> None:
        """持ち主の z が変わったとき、ラベルの掴み用 item だけを付いて行かせる。"""
        handle = self._label.handle
        if handle is not None:
            handle.sync_z()

    def update_positions(self) -> None:
        if self._destroyed:
            return  # 切り離したハンドルを place() がシーンへ戻さないように（R5-1）
        geom = self.parent_item.live_geometry()
        self._handles["p1"].place(QPointF(*geom["p1"]))
        self._handles["p2"].place(QPointF(*geom["p2"]))
        self._dot_set.sync()
        self._label.sync()

    def set_endpoint_snapped(self, which: str, snapped: bool) -> None:
        """`which`（"p1"/"p2"）の端点ハンドルの見た目をスナップ中/非スナップで
        切り替える（`ConnectorHandleSet.set_endpoint_snapped` と同型。B-3）。
        """
        handle = self._handles.get(which)
        if handle is not None:
            handle.set_snapped(snapped)

    def begin_drag(self, role: str, scene_pos: QPointF) -> None:
        if self._dot_set.begin_drag(role):
            return
        if role == "label":
            self._label.begin_drag(scene_pos)
            return
        if role not in ("p1", "p2"):
            return
        self._old_geom = self.parent_item.model_geometry()
        self._anchor_geom = self.parent_item.live_geometry()
        self._drag_moved = False
        # 新しいドラッグセッションの開始。前回セッションのスナップ先を持ち越さない
        # （`ConnectorHandleSet.begin_drag` と同じ、コネクタ端点スナップ契約 §4）。
        self.parent_item._snap_target = None

    def drag_to(
        self,
        role: str,
        scene_pos: QPointF,
        modifiers: Qt.KeyboardModifier = Qt.KeyboardModifier.NoModifier,
    ) -> None:
        if role == "label":
            self._label.drag_to(scene_pos)
            return
        if role not in ("p1", "p2") or self._old_geom is None:
            return
        self._drag_moved = True
        # LineItem の pos は常に (0,0)・rotation は常に 0 のため scene座標=ローカル座標。
        local = self.parent_item.mapFromScene(scene_pos)
        if modifiers & Qt.KeyboardModifier.ShiftModifier:
            # 反対側の端点を軸の起点にする（P4/P5契約 (A)）。基準はドラッグ開始時の
            # **画面上の実効座標**(`self._anchor_geom` = begin_drag 時点の
            # `live_geometry()`)を使う——`self._old_geom`(モデルの生キャッシュ)
            # だと、反対側が接着済みのとき「最後に画面に出ていた座標」からさらに
            # 古い、接続先が動いていれば無関係な値になり得る（レビュー major所見:
            # 接着済み line を Shift ドラッグすると、見えている角度とは無関係な
            # 45°倍数に制約されてしまう）。ドラッグ中に反対側の接続先が動くことは
            # 無いため、begin_drag 時点のスナップショットで意図（角度が流れない）は
            # 完全に保たれる。undo のベースラインである `self._old_geom` 自体は
            # 変更しない。
            other = "p2" if role == "p1" else "p1"
            assert self._anchor_geom is not None
            anchor = (self._anchor_geom[other][0], self._anchor_geom[other][1])
            constrained = constrain_to_axis_or_diagonal(anchor, (local.x(), local.y()))
            local = QPointF(constrained[0], constrained[1])
        # アンカー磁石吸着（B-3）は `LineItem.drag_endpoint` の窓口へ委譲する
        # （`ConnectorHandleSet.drag_to` → `ConnectorItem.drag_endpoint` と同型）。
        # Shift 押下中は上で既に制約済みの点を渡し、`drag_endpoint` 側は modifiers を
        # 見て吸着を行わない（45°制約と磁石を同時に効かせるとどちらの規則にも
        # 従わない点になるため。制約を優先し、接続したいときは Shift を離す）。
        self.parent_item.drag_endpoint(role, (local.x(), local.y()), modifiers)

    def cancel_drag(self) -> None:
        """左 release を取りこぼしたドラッグをモデル変更なしで破棄する（R4-ABORT-2）。"""
        if self._destroyed:
            return  # 破棄済み（後始末は `destroy()` が済ませている）
        self._label.cancel()
        self._discard_drag()

    def _discard_drag(self) -> None:
        """ドラッグのライブ状態をモデル変更なし・undo なしで捨てる。"""
        self._old_geom = None
        self._anchor_geom = None
        self._drag_moved = False
        if not shiboken6.isValid(self.parent_item):
            return
        self.parent_item._snap_target = None
        _release_item_to_model(self.parent_item)
        for which in ("p1", "p2"):
            self.set_endpoint_snapped(which, False)
        self.update_positions()
        _clear_snap_guides(self.parent_item.scene())

    def end_drag(self, role: str) -> None:
        if role == "label":
            self._label.end_drag()
            return
        if role not in ("p1", "p2") or self._old_geom is None:
            return
        old_geom = self._old_geom
        self._old_geom = None
        self._anchor_geom = None
        moved = self._drag_moved
        self._drag_moved = False
        if not moved:
            # click-without-drag: `drag_to` が一度も呼ばれていない。connector は
            # 「胴体でドロップしたら再接続」（`_hit_connectable_at`）があるため
            # クリックだけでも同じ接続先に自然に再ヒットし無害だが、line はその
            # フォールバックを持たない（ユーザー決定）ため、ここで何もせず
            # 返さないと接着済み端点がクリック1つで切り離されてしまう。
            self.parent_item._snap_target = None
            return
        drop = tuple(self.parent_item.live_geometry()[role])
        self.parent_item.commit_endpoint_drop(role, drop, old_geom)
        _clear_snap_guides(self.parent_item.scene())


class ConnectorHandleSet:
    """connector 用ハンドル集合（種類別アンカー契約 §3）。

    - 端点ハンドル×2（role "source"/"target"）: ドラッグで再ルーティング/付け替え/切り離し。
      `_HandleItem` の既定スタイル（青枠白四角）をそのまま使い、他 item の選択ハンドルと
      統一する。
    - アンカードット（role "anchor:<which>:<name>"）: 接続端ごとに、接続先の種類別
      アンカー集合（箱型9点/直線3点、`parent.anchor_positions(which)`）の全点に表示する。
      図形に接続している端にのみ表示し、クリックでアンカーを変更する。オレンジの円で
      端点ハンドルと視覚的に区別し、現在アンカーは塗りをアクセント色にしてハイライトする。
      生成・同期は `EndpointHandleSet` と共有する `_AnchorDotSet`（sides=("source",
      "target")、B-3）に委譲する。
    - 自動ドット（role "anchor:<which>:nearest"）: 接続端ごとに1個、接続先 bbox の上辺
      中央から画面上一定距離だけ上にオフセットした位置に緑系の円で表示する。クリックで
      アンカーを "nearest"（自動）に戻す。
    """

    # destroy() 済み。破棄後の cancel_drag が place() で孤児ハンドルを再生成しないための印（R5-1）。
    _destroyed = False

    def __init__(self, parent_item: ConnectorItem) -> None:
        self.parent_item = parent_item
        self._endpoint_handles: dict[str, _HandleItem] = {
            "source": _HandleItem(self, "source", parent_item),
            "target": _HandleItem(self, "target", parent_item),
        }
        self._dot_set = _AnchorDotSet(parent_item, self, sides=("source", "target"))
        self._label = _LabelHandle(parent_item, self)
        self._waypoints = _WaypointHandles(parent_item, self)
        # 端点ドラッグで `drag_to` が一度でも呼ばれたか（`EndpointHandleSet._drag_moved` と
        # 同型）。クリックだけで `commit_endpoint_drop` を呼ぶと、Alt 押下中は胴体
        # ドロップの再接続が止まっているため、接着済み端点がクリック 1 つで外れる。
        self._drag_moved = False
        # 端点ハンドルの press〜release の間 True（`destroy()` のドラッグ中判定。
        # `_drag_moved` は move が来るまで立たないので使えない）。
        self._dragging = False
        self.update_positions()

    @property
    def _anchor_dots(self) -> dict[str, _HandleItem]:
        """接続端のアンカードット（read-only。`_AnchorDotSet.dots` への委譲。
        `test_connector_ux.py`/`test_rotated_anchors.py`/`test_type_anchors.py` の
        保存契約——B-3で変えない）。
        """
        return self._dot_set.dots

    def destroy(self) -> None:
        dragging = self._dragging  # `detach()` より前に判定する
        self._destroyed = True
        for handle in self._endpoint_handles.values():
            handle.detach()
        self._dot_set.destroy()
        self._label.destroy()
        self._waypoints.destroy()
        if dragging:
            self._discard_drag()

    def sync_label_z(self) -> None:
        """持ち主の z が変わったとき、ラベルの掴み用 item だけを付いて行かせる。"""
        handle = self._label.handle
        if handle is not None:
            handle.sync_z()

    def update_positions(self) -> None:
        if self._destroyed:
            return  # 切り離したハンドルを place() がシーンへ戻さないように（R5-1）
        p1, p2 = self.parent_item.endpoint_scene_points()
        self._endpoint_handles["source"].place(QPointF(*p1))
        self._endpoint_handles["target"].place(QPointF(*p2))
        self._dot_set.sync()
        self._label.sync()
        self._waypoints.sync()

    def _auto_dot_offset(self) -> float:
        """自動ドットのオフセット（画面上で一定距離）。`_AnchorDotSet.auto_dot_offset`
        への委譲（保存契約 #3 — メソッドとして残す。`test_type_anchors.py`/
        `test_rotated_anchors.py` が参照）。
        """
        return self._dot_set.auto_dot_offset()

    # ------------------------------------------------------------------
    # `_HandleItem` から呼ばれるドラッグコールバック
    # ------------------------------------------------------------------
    def begin_drag(self, role: str, scene_pos: QPointF) -> None:
        if self._dot_set.begin_drag(role):
            return
        if role == "label":
            self._label.begin_drag(scene_pos)
            return
        if role.startswith(("waypoint:", "midpoint:")):
            self._waypoints.begin_drag(role, scene_pos)
            return
        if role in ("source", "target"):
            # 新しいドラッグセッションの開始。前回セッションのスナップ先を持ち
            # 越さないようリセットする（コネクタ端点スナップ契約 §4）。
            self.parent_item._snap_target = None
            self._drag_moved = False
            self._dragging = True

    def drag_to(
        self,
        role: str,
        scene_pos: QPointF,
        modifiers: Qt.KeyboardModifier = Qt.KeyboardModifier.NoModifier,
    ) -> None:
        if role == "label":
            self._label.drag_to(scene_pos)
            return
        if role.startswith(("waypoint:", "midpoint:")):
            self._waypoints.drag_to(scene_pos)
            return
        if role in ("source", "target"):
            if not self._dragging:
                return  # 取り消したドラッグの続きの move で動き直さない（Box/Endpoint と同じ）
            self._drag_moved = True
            self.parent_item.drag_endpoint(role, (scene_pos.x(), scene_pos.y()))

    def waypoint_dragging(self) -> bool:
        """経由点・中点をドラッグ中か（押下時の経路の形を前提にしている）。"""
        return self._waypoints._drag is not None

    def set_endpoint_snapped(self, which: str, snapped: bool) -> None:
        """`which`（"source"/"target"）の端点ハンドルの見た目をスナップ中/非スナップで
        切り替える（コネクタ端点スナップ契約 §5）。
        """
        handle = self._endpoint_handles.get(which)
        if handle is not None:
            handle.set_snapped(snapped)

    def cancel_drag(self) -> None:
        """左 release を取りこぼしたドラッグをモデル変更なしで破棄する（R4-ABORT-2）。"""
        if self._destroyed:
            return  # 破棄済み（後始末は `destroy()` が済ませている）
        self._label.cancel()
        self._waypoints.cancel()
        self._discard_drag()

    def _discard_drag(self) -> None:
        """ドラッグのライブ状態をモデル変更なし・undo なしで捨てる。"""
        self._dragging = False
        self._drag_moved = False
        if not shiboken6.isValid(self.parent_item):
            return
        self.parent_item._snap_target = None
        _release_item_to_model(self.parent_item)
        for which in ("source", "target"):
            self.set_endpoint_snapped(which, False)
        self.update_positions()
        _clear_snap_guides(self.parent_item.scene())

    def end_drag(self, role: str) -> None:
        if role == "label":
            self._label.end_drag()
            return
        if role.startswith(("waypoint:", "midpoint:")):
            self._waypoints.end_drag()
            return
        if role not in ("source", "target"):
            return
        self._dragging = False
        moved = self._drag_moved
        self._drag_moved = False
        if not moved:
            # click-without-drag: 何も変えない（undo も積まない）。
            self.parent_item._snap_target = None
            self.set_endpoint_snapped(role, False)
            return
        p1, p2 = self.parent_item.endpoint_scene_points()
        drop = p1 if role == "source" else p2
        self.parent_item.commit_endpoint_drop(role, drop)
