"""線のラベルの画面側（描画・矩形と当たり判定・追従・ダブルクリック・パネル・既定値）。"""

from __future__ import annotations

from typing import Any

import numpy as np
import pytest
import shiboken6
from PySide6.QtCore import QPoint, QPointF, QRectF, Qt
from PySide6.QtGui import QImage, QPainter, QUndoStack
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from app.commands.commands import AddObjectCommand, GroupCommand
from app.export.png_exporter import render_artboard_image
from app.model.document import Artboard, Document
from app.model.objects import BaseObject, new_object
from app.prefs import Preferences
from app.scene.canvas_scene import CanvasScene
from app.tools.tool_manager import ToolManager
from app.ui.main_window import MainWindow

LINE_TYPES = ["line", "arrow", "connector"]
ROWS = (
    "label_font_family",
    "label_font_size",
    "label_bold",
    "label_italic",
    "label_color",
    "label_background",
    "label_position",
    "label_offset",
)


def _ends(type_name: str, p1: list[float], p2: list[float]) -> dict[str, Any]:
    if type_name == "connector":
        return {"source_point": p1, "target_point": p2, "routing": "straight"}
    return {"p1": p1, "p2": p2}


def _new(doc: Document, type_name: str, **kw: Any) -> BaseObject:
    return new_object(type_name, doc.new_id(), **kw)


def _add(doc: Document, type_name: str, **kw: Any) -> BaseObject:
    obj = _new(doc, type_name, **kw)
    doc.add_object(obj)
    return obj


def _scene(width: int = 600, height: int = 300) -> CanvasScene:
    scene = CanvasScene(Document(artboard=Artboard(width_px=width, height_px=height)))
    scene.undo_stack = QUndoStack()
    return scene


def _pixels(doc: Document) -> np.ndarray:
    image = render_artboard_image(doc, transparent=False).convertToFormat(
        QImage.Format.Format_RGBA8888
    )
    arr = np.frombuffer(bytes(image.constBits()), dtype=np.uint8)
    return arr.reshape(image.height(), image.bytesPerLine() // 4, 4)[:, : image.width()].copy()


# -- 描画 ---------------------------------------------------------------


def _draw(type_name: str, **kw: Any) -> np.ndarray:
    doc = Document(artboard=Artboard(width_px=400, height_px=120))
    _add(doc, type_name, **_ends(type_name, [20.0, 60.0], [380.0, 60.0]), **kw)
    return _pixels(doc)


@pytest.mark.parametrize("type_name", LINE_TYPES)
def test_label_is_painted_and_background_hides_the_line(qapp: Any, type_name: str) -> None:
    plain = _draw(type_name)
    white = _draw(type_name, label="ABC")
    none = _draw(type_name, label="ABC", label_background=None)
    assert plain.shape == white.shape
    assert (plain != white).any()
    scale = plain.shape[1] / 400.0
    row, mid = int(60 * scale), int(200 * scale)
    # 箱の左余白の中の線の画素: 白背景は隠し、背景なしは通す。
    doc = Document(artboard=Artboard(width_px=400, height_px=120))
    obj = _add(doc, type_name, **_ends(type_name, [20.0, 60.0], [380.0, 60.0]), label="ABC")
    with CanvasScene(doc) as scene:
        rect = scene.item_for(obj).label_rect()
    pad = int((rect.left() + 2.0) * scale)
    assert pad < mid
    assert plain[row, pad, 0] < 128
    assert white[row, pad, 0] > 240
    assert none[row, pad, 0] < 128


@pytest.mark.parametrize("type_name", LINE_TYPES)
def test_empty_label_ignores_the_label_fields(qapp: Any, type_name: str) -> None:
    styled = _draw(
        type_name,
        label="",
        label_color="#FF0000",
        label_background="#00FF00",
        label_offset=[0.0, -30.0],
        label_font_size=40.0,
    )
    assert np.array_equal(_draw(type_name), styled)
    doc = Document()
    obj = _add(
        doc, type_name, **_ends(type_name, [20.0, 60.0], [380.0, 60.0]), label_offset=[0.0, -50.0]
    )
    with CanvasScene(doc) as scene:
        item = scene.item_for(obj)
        assert item.label_rect() is None
        assert item.shape().boundingRect().bottom() < 80.0


# -- 矩形と当たり判定 -----------------------------------------------------


@pytest.mark.parametrize("type_name", LINE_TYPES)
def test_bounds_and_shape_contain_the_label(qapp: Any, type_name: str) -> None:
    scene = _scene()
    obj = _add(
        scene.document,
        type_name,
        **_ends(type_name, [50.0, 200.0], [500.0, 200.0]),
        label="far label\nsecond",
        label_offset=[0.0, -80.0],
    )
    item = scene.item_for(obj)
    label = item.label_rect()
    assert label.bottom() < 160.0
    assert item.boundingRect().contains(item.shape().boundingRect())
    assert item.shape().boundingRect().contains(label)
    assert item.ink_rect().contains(label)
    for point in (label.center(), label.topLeft() + QPointF(1, 1)):
        assert item.shape().contains(point)
        assert item in scene.items(point)
    # ラベルと線の間の何も無い所は掴めない。
    assert not item.shape().contains(QPointF(label.center().x(), (label.bottom() + 200) / 2))


def test_label_follows_endpoints_and_connected_objects(qapp: Any) -> None:
    scene = _scene()
    doc = scene.document
    a = _add(doc, "rect", x=20, y=100, width=40, height=40)
    b = _add(doc, "rect", x=420, y=100, width=40, height=40)
    conn = _add(
        doc,
        "connector",
        source_id=a.id,
        target_id=b.id,
        source_anchor="right",
        target_anchor="left",
        label="c",
    )
    line = _add(
        doc, "line", p1_id=a.id, p1_anchor="center", p2=[440.0, 250.0], label="l"
    )  # p1 は接着
    conn_item, line_item = scene.item_for(conn), scene.item_for(line)
    conn_before = conn_item.label_rect().center()
    line_before = line_item.label_rect().center()

    doc.set_values(a, {"y": 180.0})
    qapp.processEvents()
    assert conn_item.label_rect().center().y() > conn_before.y() + 20
    assert line_item.label_rect().center().y() > line_before.y() + 20

    doc.set_values(line, {"p2": [440.0, 20.0]})
    assert line_item.label_rect().center().y() < line_before.y()

    line_item.set_live_points(p2=[300.0, 290.0])
    center = line_item.label_rect().center()
    assert center.x() == pytest.approx((40.0 + 300.0) / 2, abs=0.6)


@pytest.mark.parametrize("type_name", LINE_TYPES)
def test_set_live_label_does_not_touch_the_model(qapp: Any, type_name: str) -> None:
    scene = _scene()
    obj = _add(
        scene.document, type_name, **_ends(type_name, [50.0, 200.0], [450.0, 200.0]), label="x"
    )
    item = scene.item_for(obj)
    item.setSelected(True)
    revision = scene.document.revision
    item.set_live_label(0.0, [0.0, -40.0])
    assert item.label_rect().center() == QPointF(50.0, 160.0)
    assert item.boundingRect().contains(item.label_rect())
    assert (obj.label_position, obj.label_offset) == (0.5, [0.0, 0.0])
    assert scene.document.revision == revision
    item.set_live_label(None, None)
    assert item.label_rect().center() == QPointF(250.0, 200.0)
    # モデル同期はライブ値より優先する。
    item.set_live_label(0.0, [0.0, -40.0])
    scene.document.set_values(obj, {"label_position": 1.0})
    assert item.label_rect().center() == QPointF(450.0, 200.0)


@pytest.mark.parametrize("type_name", LINE_TYPES)
@pytest.mark.parametrize("how", ["shorten", "clear", "font", "offset", "live", "zoom"])
def test_no_stale_index_entries_after_the_label_shrinks(
    qapp: Any, type_name: str, how: str
) -> None:
    scene = _scene(1600, 900)
    view = None
    if how == "zoom":
        from app.scene.canvas_view import CanvasView

        view = CanvasView(scene)
    objs = []
    for i in range(40):
        x, y = float(i % 8) * 190.0, float(i // 8) * 170.0
        objs.append(
            _add(
                scene.document,
                type_name,
                **_ends(type_name, [x, y], [x + 60.0, y]),
                label="a very long label that sticks far out\nand down",
                label_offset=[0.0, 90.0],
                label_font_size=30.0,
            )
        )
    held = [scene.item_for(o) for o in objs]
    everywhere = QRectF(-500, -500, 2800, 2000)
    scene.items(QPointF(5, 5))
    qapp.processEvents()
    scene.items(everywhere)

    change = {
        "shorten": {"label": "a"},
        "clear": {"label": ""},
        "font": {"label_font_size": 6.0},
        "offset": {"label_offset": [0.0, 0.0]},
    }.get(how)
    before = held[0].boundingRect()
    if change:
        # 通知前（モデルだけが変わった瞬間）に矩形が縮まない。
        obj = objs[0]
        old = {k: getattr(obj, k) for k in change}
        for key, value in change.items():
            setattr(obj, key, value)
        assert held[0].boundingRect().contains(before)
        for key, value in old.items():
            setattr(obj, key, value)
        for obj in objs:
            scene.document.set_values(obj, change)
    elif how == "live":
        for item in held:
            item.set_live_label(0.0, [0.0, -300.0])
        scene.items(everywhere)
        for item in held:
            item.set_live_label(None, None)
    else:
        assert view is not None
        view.scale(8.0, 8.0)
        for item in held:
            item.refresh_hit_shape()
    qapp.processEvents()
    scene.items(everywhere)
    for obj in objs:
        scene.document.remove_object(obj)

    for x in range(-400, 2000, 60):
        for y in range(-400, 1400, 60):
            assert all(f.scene() is not None for f in scene.items(QRectF(x, y, 60, 60)))
    assert all(i.scene() is None for i in held)


# -- MainWindow（実イベント） ----------------------------------------------


@pytest.fixture
def window(qapp: Any) -> Any:
    w = MainWindow()
    w.resize(1200, 800)
    w.show()
    w.activateWindow()
    qapp.processEvents()
    w.tool_manager.set_tool("select")
    w.view.centerOn(500.0, 330.0)
    qapp.processEvents()
    yield w
    if shiboken6.isValid(w):
        w.undo_stack.setClean()
        w.close()


def _push(window: Any, type_name: str, **kw: Any) -> BaseObject:
    doc = window.scene.document
    obj = _new(doc, type_name, **kw)
    window.undo_stack.push(AddObjectCommand(doc, obj))
    return obj


def _line(window: Any, type_name: str = "line", y: float = 300.0, **kw: Any) -> BaseObject:
    return _push(window, type_name, **_ends(type_name, [200.0, y], [800.0, y]), **kw)


def _vpos(window: Any, x: float, y: float) -> QPoint:
    pos = window.view.mapFromScene(QPointF(x, y))
    # ビューポート外へ送った押下はフォーカス移動が起きず、実操作と別の経路になる。
    assert window.view.viewport().rect().contains(pos), (x, y, pos)
    return pos


def _send(window: Any, x: float, y: float, *, double: bool) -> None:
    """実際の順（press→release、ダブルなら DblClick→release を続ける）で送る。"""
    viewport = window.view.viewport()
    pos = _vpos(window, x, y)
    left, none = Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier
    QTest.mousePress(viewport, left, none, pos)
    QTest.mouseRelease(viewport, left, none, pos)
    if double:
        QTest.mouseDClick(viewport, left, none, pos)
        QTest.mouseRelease(viewport, left, none, pos)
    QApplication.processEvents()


def _assert_label_focused(window: Any, obj: BaseObject) -> None:
    assert [o.id for o in window.scene.selected_objects()] == [obj.id]
    field = window.property_panel.field_widget_for("label")
    assert QApplication.focusWidget() is field
    assert field.selectedText() == field.text()


def test_click_on_an_offset_label_selects_the_line(window: Any) -> None:
    obj = _line(window, label="offset label", label_offset=[0.0, -120.0])
    _send(window, 500.0, 180.0, double=False)
    assert window.scene.selected_objects() == [obj]


@pytest.mark.parametrize("type_name", LINE_TYPES)
@pytest.mark.parametrize("label", ["", "old"])
def test_double_click_focuses_the_label_field(window: Any, type_name: str, label: str) -> None:
    obj = _line(window, type_name, label=label)
    _send(window, 350.0, 300.0, double=True)
    _assert_label_focused(window, obj)
    assert window.property_panel.field_widget_for("label").text() == label


def test_double_click_with_a_draw_tool_behaves_like_text_items(window: Any) -> None:
    obj = _line(window)
    window.tool_manager.set_tool("rect")
    _send(window, 350.0, 300.0, double=True)
    _assert_label_focused(window, obj)


def test_double_click_on_a_group_member_enters_the_group(window: Any) -> None:
    a = _line(window, y=300.0)
    b = _line(window, "arrow", y=400.0)
    doc = window.scene.document
    group_id = doc.new_id()
    window.undo_stack.push(GroupCommand(doc, [a, b], group_id))
    _send(window, 350.0, 300.0, double=True)
    assert window.scene.entered_group_id() == group_id
    _assert_label_focused(window, a)


def test_two_single_clicks_on_a_group_member_do_not_focus_the_field(window: Any) -> None:
    a = _line(window, y=300.0)
    b = _line(window, y=400.0)
    doc = window.scene.document
    window.undo_stack.push(GroupCommand(doc, [a, b], doc.new_id()))
    _send(window, 350.0, 300.0, double=False)
    assert {o.id for o in window.scene.selected_objects()} == {a.id, b.id}
    _send(window, 350.0, 300.0, double=False)
    assert window.scene.selected_objects() == [a]
    assert QApplication.focusWidget() is not window.property_panel.field_widget_for("label")


def test_double_click_on_a_locked_line_does_nothing(window: Any) -> None:
    _line(window, locked=True)
    _send(window, 350.0, 300.0, double=True)
    assert window.scene.selected_objects() == []
    assert not window.property_panel.focus_field("label")


@pytest.mark.parametrize("key", [Qt.Key.Key_Return, Qt.Key.Key_Tab])
@pytest.mark.parametrize("type_name", LINE_TYPES)
def test_rows_appear_and_disappear_on_commit(window: Any, type_name: str, key: Qt.Key) -> None:
    obj = _line(window, type_name)
    panel = window.property_panel
    _send(window, 350.0, 300.0, double=True)
    assert not set(ROWS) & set(panel.keys_in_form())
    count = window.undo_stack.count()

    field = panel.field_widget_for("label")
    QTest.keyClicks(field, "yes")
    QTest.keyClick(field, key)
    assert shiboken6.isValid(field)  # シグナルを出した欄はまだ破棄しない
    assert obj.label == "yes"
    QApplication.processEvents()
    assert set(ROWS) <= set(panel.keys_in_form())
    assert window.undo_stack.count() == count + 1
    focused = QApplication.focusWidget()
    assert focused is not None
    if key == Qt.Key.Key_Return:
        # ダブルクリックから来た編集は Enter でキャンバスへ戻る（Ctrl+Z / Delete が効く）。
        assert focused is window.view
    else:
        assert panel.isAncestorOf(focused)

    assert panel.focus_field("label")
    field = panel.field_widget_for("label")
    QTest.keyClick(field, Qt.Key.Key_Delete)  # 全選択されているので空になる
    QTest.keyClick(field, key)
    assert shiboken6.isValid(field)
    assert obj.label == ""
    QApplication.processEvents()
    assert "label" in panel.keys_in_form()
    assert not set(ROWS) & set(panel.keys_in_form())

    window.undo_stack.undo()
    QApplication.processEvents()
    assert obj.label == "yes" and set(ROWS) <= set(panel.keys_in_form())
    window.undo_stack.undo()
    QApplication.processEvents()
    assert obj.label == "" and not set(ROWS) & set(panel.keys_in_form())
    window.undo_stack.redo()
    QApplication.processEvents()
    assert obj.label == "yes" and set(ROWS) <= set(panel.keys_in_form())
    assert window.scene.item_for(obj).label_rect() is not None


def test_uncommitted_label_survives_a_click_elsewhere(window: Any) -> None:
    a = _line(window, y=300.0)
    b = _line(window, y=400.0)
    _send(window, 350.0, 300.0, double=True)
    QTest.keyClicks(window.property_panel.field_widget_for("label"), "typed")
    _send(window, 350.0, 400.0, double=False)
    assert a.label == "typed" and b.label == ""
    assert window.scene.selected_objects() == [b]


def test_multiline_label_is_not_rewritten_by_the_line_edit(window: Any) -> None:
    obj = _line(window, label="a\nb")
    _send(window, 350.0, 300.0, double=True)
    count = window.undo_stack.count()
    QTest.keyClick(window.property_panel.field_widget_for("label"), Qt.Key.Key_Return)
    assert obj.label == "a\nb" and window.undo_stack.count() == count


def test_multi_selection_with_an_unlabeled_line_has_no_label_rows(window: Any) -> None:
    a = _line(window, y=300.0, label="a")
    b = _line(window, "connector", y=400.0)
    window.scene.select_exactly([a, b])
    QApplication.processEvents()
    keys = window.property_panel.keys_in_form()
    assert not [k for k in keys if k.startswith("label")]
    assert not window.property_panel.focus_field("label")
    window.undo_stack.undo()
    window.undo_stack.redo()
    QApplication.processEvents()


# -- 既定値 -----------------------------------------------------------------


@pytest.mark.parametrize("type_name", LINE_TYPES)
def test_prefs_and_sticky_defaults(qapp: Any, type_name: str) -> None:
    scene = _scene()
    prefs = Preferences(default_font_size=33.0, initial_color="#112233")
    tools = ToolManager(scene, prefs=prefs)
    first = _new(scene.document, type_name)
    tools._apply_pref_defaults(first)
    assert first.label_font_size == 33.0
    assert first.label_font_family == prefs.default_font_family
    assert first.label_color == "#112233"

    scene.document.add_object(first)
    scene.document.set_values(
        first, {"label_color": "#445566", "label_background": None, "label_font_size": 12.0}
    )
    second = _new(scene.document, type_name)
    tools._apply_pref_defaults(second)
    tools._apply_style_memory(second)
    assert (second.label_color, second.label_background, second.label_font_size) == (
        "#445566",
        None,
        12.0,
    )
    assert second.label == ""


def test_export_outline_paints_the_label_in_the_same_place(qapp: Any) -> None:
    scene = _scene()
    obj = _add(
        scene.document,
        "line",
        p1=[50.0, 150.0],
        p2=[550.0, 150.0],
        label="OUTLINE",
        label_offset=[0.0, -60.0],
        label_background=None,
        label_font_size=30.0,
    )
    item = scene.item_for(obj)

    def ink() -> QRectF:
        image = QImage(600, 300, QImage.Format.Format_ARGB32)
        image.fill(0xFFFFFFFF)
        painter = QPainter(image)
        scene.render(painter, QRectF(0, 0, 600, 300), QRectF(0, 0, 600, 300))
        painter.end()
        dark = [
            (x, y)
            for x in range(150, 450)
            for y in range(60, 120)
            if image.pixelColor(x, y).red() < 128
        ]
        assert dark
        xs, ys = [p[0] for p in dark], [p[1] for p in dark]
        return QRectF(min(xs), min(ys), max(xs) - min(xs), max(ys) - min(ys))

    live = ink()
    item.set_export_outline(True)
    outlined = ink()
    for a, b in zip(live.getRect(), outlined.getRect(), strict=True):
        assert abs(a - b) <= 2


@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("type_name", LINE_TYPES)
def test_label_on_the_line_has_no_hole_in_the_shape(
    qapp: Any, type_name: str, reverse: bool
) -> None:
    ends = [[50.0, 100.0], [350.0, 100.0]]
    p1, p2 = ends[::-1] if reverse else ends
    scene = _scene()
    obj = _add(scene.document, type_name, **_ends(type_name, p1, p2), label="on the line")
    item = scene.item_for(obj)
    rect, shape = item.label_rect(), item.shape()
    for dx in np.linspace(0.05, 0.95, 7):
        for dy in np.linspace(0.05, 0.95, 7):
            point = QPointF(rect.left() + rect.width() * dx, rect.top() + rect.height() * dy)
            assert shape.contains(point), (dx, dy)


def test_tab_after_adding_or_clearing_a_label(window: Any) -> None:
    obj = _line(window)
    panel = window.property_panel
    _send(window, 350.0, 300.0, double=True)
    after = panel.keys_in_form()[panel.keys_in_form().index("label") + 1]
    field = panel.field_widget_for("label")
    QTest.keyClicks(field, "x")
    QTest.keyClick(field, Qt.Key.Key_Tab)
    QApplication.processEvents()
    # Tab が移った先（旧フォームでラベルの次の行）に、作り直した後も残る。
    assert QApplication.focusWidget() is panel.field_widget_for(after)

    panel.focus_field("label")
    field = panel.field_widget_for("label")
    QTest.keyClick(field, Qt.Key.Key_Delete)
    QTest.keyClick(field, Qt.Key.Key_Tab)
    QApplication.processEvents()
    assert obj.label == ""
    # Tab の移り先（ラベルの行）は消える。フォーカスはパネル内の後続の行に残る。
    focused = QApplication.focusWidget()
    assert focused is not None and panel.isAncestorOf(focused)
