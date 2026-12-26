"""レイヤーパネル（P2契約 §4）。

`scene.document.objects` を z 降順（前面が上）で `QListWidget` に表示し、
型アイコン・名前・可視/ロックのトグルを提供する。リスト選択と scene 選択を
双方向に同期する。
"""

from __future__ import annotations

from bisect import bisect_left
from typing import TYPE_CHECKING, Any

import shiboken6
from PySide6.QtCore import QItemSelection, QItemSelectionModel, QSize, Qt
from PySide6.QtWidgets import (
    QAbstractItemView,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QSizePolicy,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from app.commands.commands import SetPropertyCommand
from app.model.objects import BaseObject
from app.ui.theme import icons

if TYPE_CHECKING:
    from app.scene.canvas_scene import CanvasScene

_ID_ROLE = Qt.ItemDataRole.UserRole

# 型アイコン(QLabel pixmap)・表示/ロックボタンの寸法(P2契約 §4)。
_TYPE_ICON_SIZE = 16
_TOGGLE_BUTTON_SIZE = 22
_TOGGLE_ICON_SIZE = 14


def _longest_increasing(values: list[int]) -> set[int]:
    """最長増加部分列に入る値の集合を返す（`values` は重複なし、O(n log n)）。"""
    tails: list[int] = []  # tails[k] = 長さ k+1 の増加列の末尾の最小値
    prev: dict[int, int | None] = {}
    for v in values:
        k = bisect_left(tails, v)
        prev[v] = tails[k - 1] if k else None
        tails[k : k + 1] = [v]
    keep: set[int] = set()
    cur = tails[-1] if tails else None
    while cur is not None:
        keep.add(cur)
        cur = prev[cur]
    return keep


def _runs(values: list[int]) -> list[tuple[int, int]]:
    """昇順の整数列を、連続する範囲 `(先頭, 個数)` に分ける。"""
    runs: list[tuple[int, int]] = []
    for v in values:
        if runs and runs[-1][0] + runs[-1][1] == v:
            runs[-1] = (runs[-1][0], runs[-1][1] + 1)
        else:
            runs.append((v, 1))
    return runs


class LayerPanel(QWidget):
    """オブジェクト一覧・可視/ロック切替・選択同期を行う最小レイヤーパネル。"""

    def __init__(self, scene: CanvasScene, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.scene = scene
        self._updating = False
        # 表示中の行の並びの署名（z降順の `id(obj)`）。並びが変わったときだけ行を差し替える。
        # `obj.id` ではなくインスタンスで比べるのは、行が `obj` を握っているため
        # （別の文書が同じ id の並びを持つと、行の目/錠が前の文書を書き換える）。
        # 行が `obj` を生かしているので、`id()` は使い回されない。
        self._current_signature: tuple[int, ...] = ()

        self._list = QListWidget()
        # scene 側の複数選択（multi モード）をリストにも複数行で映せるようにする。
        # 既定の SingleSelection のままだと _sync_selection_from_scene の
        # setSelected(True) が 1 行ごとに前の選択を打ち消し、最後の 1 行しか
        # ハイライトされない（P2 の複数選択編集導入で顕在化）。
        self._list.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)

        layout = QVBoxLayout(self)
        layout.addWidget(self._list)

        self._list.itemSelectionChanged.connect(self._on_list_selection_changed)
        self.scene.selectionChanged.connect(self.on_selection_changed)

        self.refresh()

    # ------------------------------------------------------------------
    # 構築・更新
    # ------------------------------------------------------------------

    def refresh(self) -> None:
        """`scene.document.objects` からリストを更新する（z 降順）。

        `undo_stack.indexChanged` はレイヤーパネル自身が push した編集
        （表示/ロックのトグル）の redo でも発火するため、この slot は
        「トグルボタンの toggled シグナルを発火中に自分自身を呼び出す」
        再入を起こし得る。表示中の行構造（id の並び順）が前回と同じであれば
        `self._list.clear()` によるウィジェット破棄（トグル中のボタン自身を
        破棄し use-after-free でクラッシュする — 実際に発生していたバグ）を
        避け、各行を in-place 更新するだけにする。オブジェクトの
        追加/削除/z順変更では、変わった行だけを差し替える（`_apply_row_diff`）。
        """
        if not shiboken6.isValid(self) or not shiboken6.isValid(self.scene):
            return
        objects = list(reversed(self.scene.document.objects))
        signature = tuple(id(obj) for obj in objects)
        if signature != self._current_signature:
            self._apply_row_diff(objects)
            self._current_signature = signature
        self._refresh_rows_in_place(objects)
        self._sync_selection_from_scene()

    def _apply_row_diff(self, objects: list[BaseObject]) -> None:
        """今の行から `objects`（z 降順）へ、変わった行だけを外して挿し直す。

        全行を作り直すと、図形 1 個の追加・削除・z 順変更に、図形の数だけの行ウィジェットの
        生成がかかる。並びが変わらない行（最長増加部分列）は残す。行は `obj` を直接
        握っているので、id が同じでも別のオブジェクトなら残さない。
        """
        target = {id(obj): i for i, obj in enumerate(objects)}
        rows = [
            target.get(id(getattr(self._list.itemWidget(self._list.item(i)), "_obj", None)), -1)
            for i in range(self._list.count())
        ]
        keep = _longest_increasing([i for i in rows if i >= 0])
        cur = self._list.currentRow()
        cur_to = rows[cur] if 0 <= cur < len(rows) else -1
        self._list.blockSignals(True)
        try:
            # 行の出し入れは連続する範囲ごとに 1 回にする。1 行ごとに行うと、そのたびに
            # Qt が残りの全ウィジェットを配置し直し、件数の 2 乗になる。同じ理由で、
            # ウィジェットは行を全部入れてから載せる。
            gone = [row for row, i in enumerate(rows) if i not in keep]
            for start, count in reversed(_runs(gone)):
                self._list.model().removeRows(start, count)
            missing = [i for i in range(len(objects)) if i not in keep]
            for start, count in _runs(missing):
                self._list.insertItems(start, [""] * count)
            added = [(self._list.item(i), objects[i]) for i in missing]
            for item, obj in added:
                item.setData(_ID_ROLE, obj.id)
                self._set_row_selectable(item, obj)
            for item, obj in added:
                row_widget = self._make_row_widget(obj)
                self._list.setItemWidget(item, row_widget)
                item.setSizeHint(row_widget.sizeHint())
            if cur_to >= 0 and cur_to not in keep:
                # 並べ替えで動いた行を Shift 範囲と矢印キーの起点のままにする。
                # 自動スクロールは止める（スクロール位置を動かさない）。
                auto = self._list.hasAutoScroll()
                self._list.setAutoScroll(False)
                self._list.setCurrentRow(cur_to, QItemSelectionModel.SelectionFlag.NoUpdate)
                self._list.setAutoScroll(auto)
        finally:
            self._list.blockSignals(False)

    def _refresh_rows_in_place(self, objects: list[BaseObject]) -> None:
        """行の追加/削除/並べ替えをせず、各行の表示と選択可否だけを更新する。"""
        by_id = {obj.id: obj for obj in objects}
        self._list.blockSignals(True)
        try:
            for i in range(self._list.count()):
                item = self._list.item(i)
                obj = by_id.get(item.data(_ID_ROLE))
                if obj is None:
                    continue
                self._set_row_selectable(item, obj)
                row_widget = self._list.itemWidget(item)
                if row_widget is not None:
                    self._update_row_widget(row_widget, obj)
        finally:
            self._list.blockSignals(False)

    @staticmethod
    def _set_row_selectable(item: QListWidgetItem, obj: BaseObject) -> None:
        """scene で選択できないオブジェクト（ロック済み/非表示）の行は選択不可にする。

        行クリック後に `_sync_selection_from_scene` でハイライトを戻す方式は使わない。
        操作の直後に `setSelected` を呼ぶと Qt が進行中の範囲選択を確定してしまい、
        Shift/Ctrl+ドラッグで範囲を縮められなくなる。行内の表示/ロックボタンは
        このフラグの影響を受けない。
        """
        flags = item.flags()
        selectable = Qt.ItemFlag.ItemIsSelectable
        wanted = flags | selectable if obj.visible and not obj.locked else flags & ~selectable
        if wanted != flags:
            item.setFlags(wanted)

    @staticmethod
    def _update_row_widget(row_widget: QWidget, obj: BaseObject) -> None:
        """行ウィジェット内の name/表示/ロック を signals ブロックしつつ再設定する。

        型アイコンは同一 id の行では type が変わらない（型変更 UI が無い）ため
        ここでは再設定しない。
        """
        name_label = getattr(row_widget, "_name_label", None)
        visible_cb = getattr(row_widget, "_visible_cb", None)
        locked_cb = getattr(row_widget, "_locked_cb", None)

        if name_label is not None and shiboken6.isValid(name_label):
            name_label.setText(obj.name or f"{obj.type}#{obj.id}")

        if visible_cb is not None and shiboken6.isValid(visible_cb):
            visible_cb.blockSignals(True)
            try:
                visible_cb.setChecked(obj.visible)
            finally:
                visible_cb.blockSignals(False)

        if locked_cb is not None and shiboken6.isValid(locked_cb):
            locked_cb.blockSignals(True)
            try:
                locked_cb.setChecked(obj.locked)
            finally:
                locked_cb.blockSignals(False)

    def _make_row_widget(self, obj: BaseObject) -> QWidget:
        widget = QWidget()
        hlayout = QHBoxLayout(widget)
        hlayout.setContentsMargins(4, 2, 4, 2)

        type_icon_label = QLabel()
        type_icon_label.setPixmap(
            icons.icon(icons.OBJECT_ICONS.get(obj.type, obj.type)).pixmap(
                _TYPE_ICON_SIZE, _TYPE_ICON_SIZE
            )
        )

        name_label = QLabel(obj.name or f"{obj.type}#{obj.id}")
        name_label.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Preferred)

        # 表示/ロックともに checkable QToolButton。属性名 _visible_cb/_locked_cb は
        # チェックボックス時代からの互換名として維持する（テストが setChecked/
        # isChecked のみを触るため型を変えても影響しない）。
        visible_cb = QToolButton()
        visible_cb.setCheckable(True)
        visible_cb.setAutoRaise(True)
        visible_cb.setFixedSize(_TOGGLE_BUTTON_SIZE, _TOGGLE_BUTTON_SIZE)
        visible_cb.setIconSize(QSize(_TOGGLE_ICON_SIZE, _TOGGLE_ICON_SIZE))
        visible_cb.setIcon(icons.icon_pair("mdi6.eye-outline", "mdi6.eye-off-outline"))
        visible_cb.setToolTip("表示")
        visible_cb.blockSignals(True)
        visible_cb.setChecked(obj.visible)
        visible_cb.blockSignals(False)

        locked_cb = QToolButton()
        locked_cb.setCheckable(True)
        locked_cb.setAutoRaise(True)
        locked_cb.setFixedSize(_TOGGLE_BUTTON_SIZE, _TOGGLE_BUTTON_SIZE)
        locked_cb.setIconSize(QSize(_TOGGLE_ICON_SIZE, _TOGGLE_ICON_SIZE))
        locked_cb.setIcon(icons.icon_pair("mdi6.lock-outline", "mdi6.lock-open-variant-outline"))
        locked_cb.setToolTip("ロック")
        locked_cb.blockSignals(True)
        locked_cb.setChecked(obj.locked)
        locked_cb.blockSignals(False)

        def on_visible_toggled(checked: bool, obj: BaseObject = obj) -> None:
            old_value = obj.visible
            if checked == old_value:
                return
            if not checked:
                # 編集中の対象を非表示にするなら、先に下書きを確定する（黙って捨てない）。
                self.scene.commit_edit_modes_for(obj)
            # 離散操作なので統合しない（プロパティパネルのチェックボックスと同じ。
            # 統合すると表示 OFF→ON の 2 回が no-op として消え、次の Ctrl+Z が
            # 無関係な直前の操作を取り消す。レビュー4巡目 minor）。
            self._push(
                SetPropertyCommand(
                    self.scene.document, obj, "visible", checked, old_value, mergeable=False
                )
            )

        def on_locked_toggled(checked: bool, obj: BaseObject = obj) -> None:
            old_value = obj.locked
            if checked == old_value:
                return
            if checked:
                # 編集中の対象をロックするなら、先に下書きを確定する（黙って捨てない）。
                self.scene.commit_edit_modes_for(obj)
            self._push(
                SetPropertyCommand(
                    self.scene.document, obj, "locked", checked, old_value, mergeable=False
                )
            )

        visible_cb.toggled.connect(on_visible_toggled)
        locked_cb.toggled.connect(on_locked_toggled)

        hlayout.addWidget(type_icon_label)
        hlayout.addWidget(name_label)
        hlayout.addStretch(1)
        hlayout.addWidget(visible_cb)
        hlayout.addWidget(locked_cb)

        # in-place 更新（_update_row_widget）が signal 再接続なしに参照できるよう、
        # 行ウィジェット自身に子ウィジェットを属性として保持する。
        widget._obj = obj  # type: ignore[attr-defined]
        widget._name_label = name_label  # type: ignore[attr-defined]
        widget._visible_cb = visible_cb  # type: ignore[attr-defined]
        widget._locked_cb = locked_cb  # type: ignore[attr-defined]
        return widget

    def _push(self, cmd: Any) -> None:
        if self.scene.undo_stack is not None:
            self.scene.undo_stack.push(cmd)

    # ------------------------------------------------------------------
    # 選択同期
    # ------------------------------------------------------------------

    def on_selection_changed(self) -> None:
        """scene 側の選択変更をリスト選択に反映する。"""
        if not shiboken6.isValid(self) or not shiboken6.isValid(self.scene):
            return
        self._sync_selection_from_scene()

    def _sync_selection_from_scene(self) -> None:
        if not shiboken6.isValid(self) or not shiboken6.isValid(self.scene):
            return
        if self._updating:
            return
        self._updating = True
        try:
            selected_ids = {obj.id for obj in self.scene.selected_objects()}
            self._list.blockSignals(True)
            try:
                for i in range(self._list.count()):
                    item = self._list.item(i)
                    item.setSelected(item.data(_ID_ROLE) in selected_ids)
            finally:
                self._list.blockSignals(False)
        finally:
            self._updating = False

    def _on_list_selection_changed(self) -> None:
        if not shiboken6.isValid(self) or not shiboken6.isValid(self.scene):
            return
        if self._updating:
            return
        self._updating = True
        try:
            selected_ids = {item.data(_ID_ROLE) for item in self._list.selectedItems()}
            # 行クリックはその集合ちょうどを選択する（グループの一員 1 個だけを
            # 選んだ場合もその 1 個だけになる。グループ全体は展開しない。
            # `select_exactly` が「入っている」状態の判定も兼ねる。
            # グループ内個別編集契約 §F-4）。
            objs = [obj for obj in self.scene.document.objects if obj.id in selected_ids]
            self.scene.select_exactly(objs)
            # `select_exactly` は複数グループの一部選択をグループ全体へ展開するので、
            # scene の実選択が行ハイライトと食い違うことがある。**食い違うときだけ**合わせる:
            # 毎回書き戻す（行ごとの `setSelected`）と Qt が進行中の範囲選択を確定してしまい、
            # Shift / Ctrl+ドラッグで範囲を縮められなくなる（2026-12-24 のレビュー B-1）。
            scene_ids = {obj.id for obj in self.scene.selected_objects()}
            if scene_ids != selected_ids:
                self._highlight_rows(scene_ids)
        finally:
            self._updating = False

    def _highlight_rows(self, ids: set[int]) -> None:
        """行ハイライトを `ids` ちょうどにする（1 個の `QItemSelection`、シグナルは止める）。"""
        selection = QItemSelection()
        model = self._list.model()
        for i in range(self._list.count()):
            if self._list.item(i).data(_ID_ROLE) in ids:
                index = model.index(i, 0)
                selection.select(index, index)
        self._list.blockSignals(True)
        try:
            self._list.selectionModel().select(
                selection, QItemSelectionModel.SelectionFlag.ClearAndSelect
            )
        finally:
            self._list.blockSignals(False)
