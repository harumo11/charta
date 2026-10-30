"""選択ハンドルを最前面レイヤーへ出す修正（要望3・修正A、2026-10-30）の回帰テスト。

**原因**: `_HandleItem` は所有アイテムの**子**だったため、子の z（1001）は親の兄弟の中
でしか効かず、所有アイテムより z が上の別オブジェクトがあるとハンドル・アンカードット
はその下に積まれた。下にある矢印 A を選択して結合部の p2 ハンドルを押すと、64 デバイス px
のうち 0 px も A のハンドルに届かず、上の矢印 B の胴体が掴まれて B が動いた。

**修正**: ハンドルをトップレベル item にして `HANDLE_LAYER_Z` へ置き、所有者への追従
（位置・回転・表示・シーン離脱）は `BaseItem.itemChange` で明示的に行う。
"""

from __future__ import annotations

from typing import Any

import pytest
import shiboken6
from PySide6.QtCore import QPoint, QPointF, Qt
from PySide6.QtTest import QTest

from app.commands.commands import AddObjectCommand
from app.model.document import Document
from app.model.objects import LineObject, RectObject
from app.scene.handles import HANDLE_LAYER_Z, _HandleItem
from app.ui.main_window import MainWindow


@pytest.fixture
def window(qapp: Any) -> Any:
    w = MainWindow()
    w.resize(1400, 900)
    w.show()
    QTest.qWait(30)
    w._replace_document(Document())
    w.scene.set_snap_enabled(False)
    yield w
    if shiboken6.isValid(w):
        w.close()


def _zoom(w: Any, z: float, center: tuple[float, float] = (600.0, 500.0)) -> None:
    w.view._apply_zoom_factor(z / w.view.transform().m11())
    w.view.centerOn(QPointF(*center))
    QTest.qWait(0)


def _handles_of(scene: Any, owner_item: Any) -> list[_HandleItem]:
    return [i for i in scene.items() if isinstance(i, _HandleItem) and i.owner_item is owner_item]


def _all_handles(scene: Any) -> list[_HandleItem]:
    return [i for i in scene.items() if isinstance(i, _HandleItem)]


def _vp(w: Any, x: float, y: float) -> QPoint:
    return w.view.mapFromScene(QPointF(x, y))


def _drag(w: Any, start: QPoint, end: QPoint) -> None:
    vp = w.view.viewport()
    QTest.mousePress(vp, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, start)
    steps = 6
    for i in range(1, steps + 1):
        p = QPoint(
            start.x() + (end.x() - start.x()) * i // steps,
            start.y() + (end.y() - start.y()) * i // steps,
        )
        QTest.mouseMove(vp, p)
    QTest.mouseRelease(vp, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, end)
    QTest.qWait(0)


def _arrow(w: Any, name: str, p1: list[float], p2: list[float], **kw: Any) -> LineObject:
    d = w.scene.document
    o = LineObject(id=d.new_id(), type="arrow", name=name, p1=p1, p2=p2, arrow_end="triangle", **kw)
    w.undo_stack.push(AddObjectCommand(d, o))
    return o


def _select_only(w: Any, obj: Any) -> Any:
    w.scene.clearSelection()
    item = w.scene.item_for(obj)
    item.setSelected(True)
    QTest.qWait(0)
    return item


# ---------------------------------------------------------------------------
# 結合部の矢印: 選択中の矢印の端点ハンドルが上の矢印に奪われない
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("zoom", [0.548, 1.0, 2.0])
def test_lower_arrow_p2_handle_beats_upper_arrow_body(window: Any, zoom: float) -> None:
    """下の矢印 A（選択）の p2 ハンドルを押すと A の p2 が動き、上の B は動かない。"""
    w = window
    a = _arrow(w, "A", [400.0, 500.0], [600.0, 500.0])
    b = _arrow(w, "B", [600.0, 500.0], [800.0, 500.0])  # 後から追加 = 上
    _zoom(w, zoom)
    _select_only(w, a)

    _drag(w, _vp(w, 600, 500), _vp(w, 600, 500) + QPoint(0, -60))

    assert a.p2[1] < 500.0 - 10.0, "A の p2 が動く"
    assert list(a.p1) == [400.0, 500.0]
    assert list(b.p1) == [600.0, 500.0] and list(b.p2) == [800.0, 500.0], "B は動かない"
    assert [o.id for o in w.scene.selected_objects()] == [a.id]


@pytest.mark.parametrize("zoom", [0.548, 1.0, 2.0])
def test_lower_arrow_p1_handle_when_upper_is_the_other_way(window: Any, zoom: float) -> None:
    """逆配置（下の B が選択され、p1 側の結合部を掴む）。"""
    w = window
    b = _arrow(w, "B", [600.0, 500.0], [800.0, 500.0])  # 先に追加 = 下
    a = _arrow(w, "A", [400.0, 500.0], [600.0, 500.0])  # 上
    _zoom(w, zoom)
    _select_only(w, b)

    _drag(w, _vp(w, 600, 500), _vp(w, 600, 500) + QPoint(0, 60))

    assert b.p1[1] > 500.0 + 10.0, "下にある B の p1 が動く"
    assert list(a.p1) == [400.0, 500.0] and list(a.p2) == [600.0, 500.0], "上の A は動かない"


@pytest.mark.parametrize("zoom", [0.548, 1.0, 2.0])
def test_anchor_dot_of_bound_arrow_is_clickable_under_upper_arrow(window: Any, zoom: float) -> None:
    """A.p2 が B.p1 に接着（p2_id）しているとき、B の終点側アンカードットを押せる
    （修正前は全ドットを上の B の胴体に取られた）。"""
    w = window
    d = w.scene.document
    a = _arrow(w, "A", [400.0, 500.0], [600.0, 500.0])
    b = _arrow(w, "B", [600.0, 500.0], [800.0, 500.0])
    a.p2_id = b.id
    a.p2_anchor = "start"
    w.scene.rebind_connectors()
    w.scene.sync_item(a)
    _zoom(w, zoom, center=(700.0, 500.0))
    _select_only(w, a)
    handles = _handles_of(w.scene, w.scene.item_for(a))
    assert any(h.role == "anchor:p2:end" for h in handles)

    _drag(w, _vp(w, 800, 500), _vp(w, 800, 500))  # クリックだけ

    assert a.p2_anchor == "end", "アンカードットが押された（B の胴体に取られていない）"
    assert d.object_by_id(a.id) is a
    assert list(b.p2) == [800.0, 500.0]


def test_rect_resize_handle_beats_upper_rect(window: Any) -> None:
    """R1 選択・上の R2 が R1 の br ハンドルに重なる配置で、br の press が R1 のリサイズになる。"""
    w = window
    d = w.scene.document
    r1 = RectObject(id=d.new_id(), name="R1", x=300, y=300, width=200, height=150)
    r2 = RectObject(id=d.new_id(), name="R2", x=480, y=430, width=200, height=150)
    w.undo_stack.push(AddObjectCommand(d, r1))
    w.undo_stack.push(AddObjectCommand(d, r2))
    _zoom(w, 1.0, center=(500.0, 450.0))
    _select_only(w, r1)

    _drag(w, _vp(w, 500, 450), _vp(w, 500, 450) + QPoint(20, 20))

    assert (r1.width, r1.height) != (200, 150), "R1 がリサイズされる"
    assert (r2.x, r2.y) == (480, 430), "R2 は動かない"


def test_handles_live_above_every_document_object(window: Any) -> None:
    w = window
    r = RectObject(id=w.scene.document.new_id(), x=10, y=10, width=100, height=80)
    w.undo_stack.push(AddObjectCommand(w.scene.document, r))
    item = _select_only(w, r)
    handles = _handles_of(w.scene, item)
    assert handles
    for h in handles:
        assert h.parentItem() is None, "トップレベル item"
        assert h.zValue() >= HANDLE_LAYER_Z
        assert h.scene() is w.scene


# ---------------------------------------------------------------------------
# 位置と追従
# ---------------------------------------------------------------------------


def test_rotated_rect_handle_positions_match_owner_map_to_scene(window: Any) -> None:
    """回転 30° の矩形でも、ハンドルの scene 位置は `owner.mapToScene(local)`（従来と同一）。"""
    w = window
    r = RectObject(id=w.scene.document.new_id(), x=100, y=100, width=200, height=100, rotation=30.0)
    w.undo_stack.push(AddObjectCommand(w.scene.document, r))
    item = _select_only(w, r)
    by_role = {h.role: h for h in _handles_of(w.scene, item)}
    expected = {
        "tl": (0, 0),
        "tm": (100, 0),
        "tr": (200, 0),
        "ml": (0, 50),
        "mr": (200, 50),
        "bl": (0, 100),
        "bm": (100, 100),
        "br": (200, 100),
    }
    for role, (lx, ly) in expected.items():
        want = item.mapToScene(QPointF(lx, ly))
        got = by_role[role].scenePos()
        assert got.x() == pytest.approx(want.x(), abs=1e-6), role
        assert got.y() == pytest.approx(want.y(), abs=1e-6), role
    # 回転ハンドルは上辺中央の外（画面一定距離）
    rot = by_role["rotate"].scenePos()
    top_mid = item.mapToScene(QPointF(100, 0))
    assert ((rot.x() - top_mid.x()) ** 2 + (rot.y() - top_mid.y()) ** 2) ** 0.5 > 5.0


def test_handles_follow_body_drag_every_move(window: Any) -> None:
    """選択中の矩形を本体ドラッグすると、各 mouse move の後にハンドルが本体に張り付いている。"""
    w = window
    r = RectObject(id=w.scene.document.new_id(), x=200, y=200, width=160, height=100)
    w.undo_stack.push(AddObjectCommand(w.scene.document, r))
    _zoom(w, 1.0, center=(280.0, 250.0))
    item = _select_only(w, r)
    vp = w.view.viewport()
    start = _vp(w, 280, 250)
    QTest.mousePress(vp, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, start)
    moved = False
    for i in range(1, 6):
        QTest.mouseMove(vp, start + QPoint(14 * i, 9 * i))
        by_role = {h.role: h for h in _handles_of(w.scene, item)}
        want = item.mapToScene(QPointF(160, 100))
        got = by_role["br"].scenePos()
        assert got.x() == pytest.approx(want.x(), abs=1e-6)
        assert got.y() == pytest.approx(want.y(), abs=1e-6)
        moved = moved or item.pos().x() > 200.0
    QTest.mouseRelease(
        vp, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, start + QPoint(70, 45)
    )
    assert moved, "本体が実際に動いた"
    assert r.x > 200.0


def test_rotation_change_moves_handles(window: Any) -> None:
    w = window
    r = RectObject(id=w.scene.document.new_id(), x=100, y=100, width=200, height=100)
    w.undo_stack.push(AddObjectCommand(w.scene.document, r))
    item = _select_only(w, r)
    item.setRotation(45.0)  # Qt 経由の回転（update_positions を直接呼ばない）
    by_role = {h.role: h for h in _handles_of(w.scene, item)}
    want = item.mapToScene(QPointF(200, 100))
    assert by_role["br"].scenePos().x() == pytest.approx(want.x(), abs=1e-6)
    assert by_role["br"].scenePos().y() == pytest.approx(want.y(), abs=1e-6)


# ---------------------------------------------------------------------------
# 後始末: 孤児ハンドルがシーンに残らない
# ---------------------------------------------------------------------------


def test_no_orphan_handles_after_delete_undo_hide_and_replace(window: Any) -> None:
    w = window
    scene = w.scene
    r = RectObject(id=scene.document.new_id(), x=100, y=100, width=100, height=80)
    w.undo_stack.push(AddObjectCommand(scene.document, r))

    # 削除
    _select_only(w, r)
    assert _all_handles(scene)
    w.delete_selected()
    QTest.qWait(0)
    assert _all_handles(scene) == []

    # 追加を undo（選択中のまま消える）
    w.undo_stack.undo()  # 削除の undo -> r が戻る
    _select_only(w, r)
    assert _all_handles(scene)
    w.undo_stack.undo()  # 追加の undo -> r が消える
    QTest.qWait(0)
    assert _all_handles(scene) == []
    w.undo_stack.redo()
    QTest.qWait(0)

    # 非表示: ハンドルは hide される（子だった頃の「親が隠れれば隠れる」）
    item = _select_only(w, r)
    handles = _handles_of(scene, item)
    assert handles and all(h.isVisible() for h in handles)
    r.visible = False
    scene.sync_item(r)
    assert all(not h.isVisible() for h in _handles_of(scene, item))
    r.visible = True
    scene.sync_item(r)
    assert all(h.isVisible() for h in _handles_of(scene, item))

    # set_document で全差し替え（選択中のまま）
    w._replace_document(Document())
    assert _all_handles(w.scene) == []


def test_line_and_connector_handles_removed_with_owner(window: Any) -> None:
    w = window
    scene = w.scene
    a = _arrow(w, "A", [400.0, 500.0], [600.0, 500.0])
    _select_only(w, a)
    assert _all_handles(scene)
    scene.remove_item_for(a)
    assert _all_handles(scene) == []


def test_item_removed_via_scene_remove_item_does_not_leave_handles(window: Any) -> None:
    """保険の経路: `removeItem` を直接呼んでも `ItemSceneChange(None)` でハンドルが消える。"""
    w = window
    r = RectObject(id=w.scene.document.new_id(), x=100, y=100, width=100, height=80)
    w.undo_stack.push(AddObjectCommand(w.scene.document, r))
    item = _select_only(w, r)
    assert _all_handles(w.scene)
    w.scene.removeItem(item)
    assert _all_handles(w.scene) == []


# ---------------------------------------------------------------------------
# 右クリックメニュー / 書き出し
# ---------------------------------------------------------------------------


def test_topmost_object_at_on_handle_returns_owner(window: Any) -> None:
    w = window
    d = w.scene.document
    r1 = RectObject(id=d.new_id(), name="R1", x=300, y=300, width=200, height=150)
    r2 = RectObject(id=d.new_id(), name="R2", x=480, y=430, width=200, height=150)
    w.undo_stack.push(AddObjectCommand(d, r1))
    w.undo_stack.push(AddObjectCommand(d, r2))
    _zoom(w, 1.0, center=(500.0, 450.0))
    _select_only(w, r1)
    # br ハンドル中心（R2 の左上隅付近にも重なる）を右クリックしても持ち主は R1。
    assert w._topmost_object_at(QPointF(500, 450)) is r1


def test_export_scene_has_no_handles(window: Any) -> None:
    """書き出しは使い捨てシーン（選択なし）を render するのでハンドルは写らない。"""
    from app.export.png_exporter import render_artboard_image

    w = window
    r = RectObject(id=w.scene.document.new_id(), x=0, y=0, width=50, height=50)
    w.undo_stack.push(AddObjectCommand(w.scene.document, r))
    _select_only(w, r)
    assert _all_handles(w.scene)
    # 人間のシーンのハンドルは使い捨てシーンへは入らない（render_artboard_image は
    # 自前の CanvasScene を作る）。例外なく描けることだけ確認する。
    img = render_artboard_image(w.scene.document, transparent=True)
    assert not img.isNull()


# ---------------------------------------------------------------------------
# 曲線ノード編集 / crop: 所有者がオーバーレイのハンドルも同じ規約に従う
# ---------------------------------------------------------------------------


def test_curve_node_handles_are_top_level_follow_and_clean_up(window: Any) -> None:
    from app.model.objects import CurveObject

    w = window
    d = w.scene.document
    c = CurveObject(
        id=d.new_id(),
        x=100,
        y=100,
        width=80,
        height=60,
        points=[[0.0, 0.0], [0.5, 1.0], [1.0, 0.0]],
    )
    w.undo_stack.push(AddObjectCommand(d, c))
    item = w.scene.item_for(c)
    assert item.begin_node_edit()
    overlay = item._overlay
    nodes = _handles_of(w.scene, overlay)
    assert len(nodes) == 3
    assert all(n.parentItem() is None and n.zValue() >= HANDLE_LAYER_Z for n in nodes)
    by_role = {n.role: n for n in nodes}
    want = item.mapToScene(QPointF(40, 60))
    assert by_role["node:1"].scenePos().x() == pytest.approx(want.x(), abs=1e-6)
    assert by_role["node:1"].scenePos().y() == pytest.approx(want.y(), abs=1e-6)

    item.setPos(300, 250)  # 曲線本体が動くとノードハンドルも追従する
    want = item.mapToScene(QPointF(40, 60))
    assert by_role["node:1"].scenePos().x() == pytest.approx(want.x(), abs=1e-6)
    assert by_role["node:1"].scenePos().y() == pytest.approx(want.y(), abs=1e-6)

    item.cancel_node_edit()
    assert _all_handles(w.scene) == []


def test_curve_removed_during_node_edit_leaves_no_handles(window: Any) -> None:
    from app.model.objects import CurveObject

    w = window
    d = w.scene.document
    c = CurveObject(
        id=d.new_id(), x=10, y=10, width=80, height=60, points=[[0.0, 0.0], [0.5, 1.0], [1.0, 0.0]]
    )
    w.undo_stack.push(AddObjectCommand(d, c))
    item = w.scene.item_for(c)
    assert item.begin_node_edit()
    assert _all_handles(w.scene)
    w._replace_document(Document())
    assert _all_handles(w.scene) == []
