"""要望レビュー 3 巡目の所見（R3-S1〜S4, R3-SVG-1〜3, R3-PANEL-1）の回帰テスト。"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest
import shiboken6
from PySide6.QtCore import QEvent, QPoint, QPointF, Qt
from PySide6.QtGui import QMouseEvent, QPen, QUndoStack
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from app.commands.commands import AddObjectCommand
from app.export.svg_exporter import document_to_svg
from app.model.document import Document
from app.model.objects import ConnectorObject, ImageObject, LineObject, RectObject
from app.model.serialize import import_image, save_document
from app.scene.canvas_scene import CanvasScene
from app.scene.canvas_view import CanvasView
from app.scene.items.image_item import ImageItem
from app.tools.tool_manager import ToolManager
from app.ui.main_window import MainWindow

LEFT = Qt.MouseButton.LeftButton
NOB = Qt.MouseButton.NoButton
NOMOD = Qt.KeyboardModifier.NoModifier


@pytest.fixture
def window(qapp: Any) -> Any:
    w = MainWindow()
    w.resize(1400, 900)
    w.show()
    QTest.qWait(30)
    w._replace_document(Document())
    w.scene.set_snap_enabled(True)
    w.view._apply_zoom_factor(1.0 / w.view.transform().m11())
    w.view.centerOn(QPointF(400.0, 450.0))
    QTest.qWait(0)
    yield w
    if shiboken6.isValid(w):
        w.close()


def _send(w: Any, typ: QEvent.Type, sp: tuple[float, float], button: Any, buttons: Any) -> None:
    vp = w.view.viewport()
    p = QPoint(w.view.mapFromScene(QPointF(*sp)))
    QApplication.sendEvent(
        vp, QMouseEvent(typ, QPointF(p), QPointF(vp.mapToGlobal(p)), button, buttons, NOMOD)
    )


# ---------------------------------------------------------------------------
# R3-S1: 左 release を取りこぼしたあと、ボタン無しの hover で動き続けない
# ---------------------------------------------------------------------------


def _lost_release_scenario(w: Any) -> tuple[Any, Any]:
    r = RectObject(id=w.scene.document.new_id(), x=300, y=300, width=100, height=80)
    w.undo_stack.push(AddObjectCommand(w.scene.document, r))
    item = w.scene.item_for(r)
    item.setSelected(True)
    w.view.setFocus()
    QTest.qWait(0)
    _send(w, QEvent.Type.MouseButtonPress, (350, 340), LEFT, LEFT)
    for i in range(1, 5):
        _send(w, QEvent.Type.MouseMove, (350 + 10 * i, 340 + 5 * i), NOB, LEFT)
    # release は届かない（モーダルメニューがグラブを取った想定）。
    _send(w, QEvent.Type.MouseMove, (600, 600), NOB, NOB)
    _send(w, QEvent.Type.MouseMove, (650, 650), NOB, NOB)
    return r, item


def test_lost_left_release_does_not_follow_hover(window: Any) -> None:
    w = window
    r, item = _lost_release_scenario(w)
    assert (item.pos().x(), item.pos().y()) == (r.x, r.y)
    assert (r.x, r.y) == (300, 300)
    assert w.view._left_down is False
    assert w.tool_manager.is_interacting() is False
    # 次のクリックでもずれない
    _send(w, QEvent.Type.MouseButtonPress, (900, 800), LEFT, LEFT)
    _send(w, QEvent.Type.MouseButtonRelease, (900, 800), LEFT, NOB)
    assert (item.pos().x(), item.pos().y()) == (r.x, r.y)


def test_lost_release_guard_is_what_fixes_it(window: Any, monkeypatch: Any) -> None:
    monkeypatch.setattr(ToolManager, "_abort_select_drag", lambda self: None)
    w = window
    r, item = _lost_release_scenario(w)
    assert (item.pos().x(), item.pos().y()) != (r.x, r.y)


# ---------------------------------------------------------------------------
# R3-S2 / S3: crop 枠（ズーム追従・回転ハンドルを出さない）
# ---------------------------------------------------------------------------


def _crop_item(tmp_path: Path) -> tuple[CanvasScene, CanvasView, ImageItem]:
    from tests.test_image import _make_source_image

    doc = Document()
    proj = tmp_path / "proj"
    save_document(doc, proj)
    src = tmp_path / "src.png"
    _make_source_image(src, w=80, h=60)
    rel = import_image(doc, str(src))
    obj = ImageObject(id=doc.new_id(), src=rel, x=0, y=0, width=80, height=60)
    scene = CanvasScene(doc)
    stack = QUndoStack()
    scene.set_undo_stack(stack)
    stack.push(AddObjectCommand(doc, obj))
    item = scene.item_for(obj)
    assert isinstance(item, ImageItem)
    return scene, CanvasView(scene), item


def test_crop_frame_has_no_rotate_handle(qapp: Any, tmp_path: Path) -> None:
    scene, _view, item = _crop_item(tmp_path)
    item.begin_crop()
    handles = item._crop_overlay._handles
    assert handles is not None
    assert handles._rotate_handle is None
    assert len(handles._handles) == 8
    item.cancel_crop()


def test_zoom_refreshes_child_overlay_handles(qapp: Any, tmp_path: Path, monkeypatch: Any) -> None:
    """ズームは `_sync_handle_layer`（子オーバーレイ込み）を通る。"""
    scene, view, item = _crop_item(tmp_path)
    item.setSelected(True)
    calls: list[int] = []
    orig = ImageItem._sync_handle_layer

    def spy(self: Any) -> None:
        calls.append(1)
        orig(self)

    monkeypatch.setattr(ImageItem, "_sync_handle_layer", spy)
    item.begin_crop()
    calls.clear()
    view._apply_zoom_factor(1.7)
    assert calls, "ズームで crop 枠のハンドルが置き直されない"
    item.cancel_crop()


# ---------------------------------------------------------------------------
# R3-S4: 退化した connector（全経路点が同一）も掴める
# ---------------------------------------------------------------------------


def test_degenerate_orthogonal_connector_is_hittable(window: Any) -> None:
    w = window
    d = w.scene.document
    a = RectObject(id=d.new_id(), x=300, y=300, width=100, height=80)
    b = RectObject(id=d.new_id(), x=300, y=300, width=100, height=80)
    w.undo_stack.push(AddObjectCommand(d, a))
    w.undo_stack.push(AddObjectCommand(d, b))
    c = ConnectorObject(
        id=d.new_id(),
        source_id=a.id,
        target_id=b.id,
        source_anchor="center",
        target_anchor="center",
        routing="orthogonal",
    )
    w.undo_stack.push(AddObjectCommand(d, c))
    item = w.scene.item_for(c)
    pts = {tuple(round(v, 6) for v in p) for p in item._points}
    assert len(pts) == 1 and len(item._points) >= 3
    assert not item.shape().isEmpty()
    assert item.shape().contains(QPointF(*item._points[0]))


# ---------------------------------------------------------------------------
# R3-SVG-1/2/3: connector・open 矢じりの画面/SVG パリティ
# ---------------------------------------------------------------------------


def test_connector_svg_body_uses_miter_join(qapp: Any) -> None:
    doc = Document()
    a = RectObject(id=doc.new_id(), x=0, y=0, width=40, height=40)
    b = RectObject(id=doc.new_id(), x=200, y=100, width=40, height=40)
    c = ConnectorObject(id=doc.new_id(), source_id=a.id, target_id=b.id, arrow_end="open")
    for o in (a, b, c):
        doc.add_object(o)
    svg = document_to_svg(doc)
    body = [m for m in re.findall(r"<path [^>]*>", svg) if 'fill="none"' in m and " L " in m]
    assert any('stroke-linejoin="miter"' in m for m in body), body


def _render_connector(w: Any, dash: str) -> Any:
    from PySide6.QtGui import QColor, QImage, QPainter

    d = w.scene.document
    a = RectObject(id=d.new_id(), x=0, y=0, width=20, height=20, fill=None)
    b = RectObject(id=d.new_id(), x=200, y=160, width=20, height=20, fill=None)
    for o in (a, b):
        w.undo_stack.push(AddObjectCommand(d, o))
    c = ConnectorObject(
        id=d.new_id(),
        source_id=a.id,
        target_id=b.id,
        arrow_end="none",
        stroke_width=12.0,
        dash=dash,
    )
    w.undo_stack.push(AddObjectCommand(d, c))
    item = w.scene.item_for(c)
    img = QImage(260, 220, QImage.Format.Format_ARGB32)
    img.fill(QColor("white"))
    p = QPainter(img)
    p.translate(10, 10)
    item.paint(p, None)
    p.end()
    return img, item


def test_connector_body_is_one_path_with_miter_join(window: Any) -> None:
    """画面の本体は 1 本の drawPath（破線の位相が角をまたいで続く）。join は miter、
    折れ角の外側は四角く塗られる（面取りされない）。"""
    from PySide6.QtGui import QColor, QImage, QPainter

    w = window
    _img, item = _render_connector(w, "dash")
    calls: dict[str, int] = {"path": 0, "line": 0}
    joins: list[Any] = []

    class Spy(QPainter):
        def drawPath(self, path: Any) -> None:  # type: ignore[override]
            calls["path"] += 1
            joins.append(self.pen().joinStyle())
            super().drawPath(path)

        def drawLine(self, *a: Any) -> None:  # type: ignore[override]
            calls["line"] += 1
            super().drawLine(*a)

    img = QImage(260, 220, QImage.Format.Format_ARGB32)
    img.fill(QColor("white"))
    p = Spy(img)
    item.paint(p, None)
    p.end()
    assert calls == {"path": 1, "line": 0}
    assert joins == [Qt.PenJoinStyle.SvgMiterJoin]

    img, item = _render_connector(w, "solid")
    (x0, y0), (x1, y1), (x2, y2) = item._points[:3]
    sx = 1 if x1 >= x0 else -1
    sy = 1 if y2 >= y1 else -1
    # 水平→垂直の折れ（stroke 12）の外角の 1px 内側が塗られている
    px = img.pixelColor(round(x1 + sx * 5 + 10 - sx), round(y1 - sy * 5 + 10 + sy))
    assert px.red() < 128, "折れ角が面取りされている"


def test_open_arrowhead_v_is_solid_on_screen(qapp: Any) -> None:
    from PySide6.QtGui import QColor, QImage, QPainter

    from app.scene.items.arrow_paint import paint_arrowhead
    from app.scene.items.shape_item import pen_for

    obj = LineObject(
        id=1, p1=[0, 0], p2=[100, 0], dash="dash", arrow_end="open", arrow_size=40, stroke_width=4
    )
    pen = pen_for(obj)
    assert pen.style() != Qt.PenStyle.SolidLine
    seen: list[QPen] = []

    class Spy(QPainter):
        def setPen(self, p: Any) -> None:  # type: ignore[override]
            if isinstance(p, QPen):
                seen.append(QPen(p))
            super().setPen(p)

    img = QImage(150, 100, QImage.Format.Format_ARGB32)
    img.fill(QColor("white"))
    p = Spy(img)
    paint_arrowhead(p, QPointF(100, 50), (1.0, 0.0), "open", 40.0, pen, QColor("black"))
    p.end()
    assert seen[-1].style() == Qt.PenStyle.SolidLine
    # 呼び出し元のペンは書き換えない
    assert pen.style() != Qt.PenStyle.SolidLine


# ---------------------------------------------------------------------------
# R3-PANEL-1: ▲▼ のグリフが視認できる大きさで描かれる
# ---------------------------------------------------------------------------


def test_stepper_glyph_is_visibly_large(window: Any) -> None:
    from app.model.objects import TextObject

    w = window
    t = TextObject(id=w.scene.document.new_id(), x=10, y=10, width=100, height=30, text="a")
    w.undo_stack.push(AddObjectCommand(w.scene.document, t))
    w.scene.item_for(t).setSelected(True)
    QTest.qWait(0)
    pair = w.property_panel.stepper_buttons_for("font_size")
    assert pair is not None
    img = pair[0].grab().toImage()
    xs, ys = [], []
    bg = img.pixelColor(3, img.height() // 2)  # ボタン面（グリフの左）
    for y in range(2, img.height() - 2):
        for x in range(2, img.width() - 2):
            c = img.pixelColor(x, y)
            if (
                abs(c.red() - bg.red()) + abs(c.green() - bg.green()) + abs(c.blue() - bg.blue())
                > 90
            ):
                xs.append(x)
                ys.append(y)
    assert xs, "グリフが描かれていない"
    assert max(xs) - min(xs) + 1 >= 9, (min(xs), max(xs))
    assert max(ys) - min(ys) + 1 >= 5, (min(ys), max(ys))
