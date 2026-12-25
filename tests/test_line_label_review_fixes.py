"""線のラベルのレビュー所見を固定するテスト（経路上の向き・接続判定・診断・切り出し・入力欄）。"""

from __future__ import annotations

import xml.etree.ElementTree as ET
from typing import Any

import pytest
from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import QImage, QPainter
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from app.agent.api import AgentAPI
from app.agent.render import union_region
from app.agent.validate import AgentError
from app.export.line_label import label_text_object, model_label_box
from app.export.svg_exporter import document_to_svg
from app.graphics.polyline import label_anchor, project_onto_polyline
from app.ui.main_window import MainWindow


@pytest.fixture
def window(qapp: Any) -> Any:
    import shiboken6

    w = MainWindow()
    w.resize(1100, 800)
    w.show()
    w.activateWindow()
    QApplication.processEvents()
    yield w
    if shiboken6.isValid(w):
        w.undo_stack.setClean()
        w.close()


@pytest.fixture
def api(window: Any) -> AgentAPI:
    return AgentAPI(window)


def _make(api: AgentAPI, **item: Any) -> int:
    return api.create_objects([item])["created"][0]["id"]


def _arrow(api: AgentAPI, p1: list[float], p2: list[float], **kw: Any) -> int:
    return _make(api, type="arrow", p1=p1, p2=p2, **kw)


def _obj(api: AgentAPI, oid: int) -> Any:
    return api._document.object_by_id(oid)


# -- R1-1: 短い段の法線 ---------------------------------------------------


def _jog(dy: float) -> list[tuple[float, float]]:
    return [(140.0, 150.0), (305.0, 150.0), (305.0, 150.0 + dy), (470.0, 150.0 + dy)]


@pytest.mark.parametrize("dy", [0.0, 1.0, 6.0, 20.0, -6.0])
def test_small_jog_keeps_the_label_above_the_line(dy: float) -> None:
    x, y = label_anchor(_jog(dy), 0.5, 20.0)
    assert x == pytest.approx(305.0, abs=10.5)
    assert y == pytest.approx(150.0 + dy / 2.0 - 20.0, abs=0.5)


def test_projection_uses_the_same_normal_as_the_anchor() -> None:
    position, offset = project_onto_polyline(_jog(20.0), (305.0, 140.0))
    assert offset == pytest.approx(10.0)
    position, offset = project_onto_polyline(_jog(20.0), (307.0, 160.0))
    assert offset == pytest.approx(0.0)  # 段の上の点。横方向のずれは法線ではない
    assert label_anchor(_jog(20.0), position, offset)[0] == pytest.approx(305.0)


def test_long_segments_keep_their_own_normal() -> None:
    path = [(0.0, 0.0), (100.0, 0.0), (100.0, 100.0)]
    assert label_anchor(path, 0.75, 10.0) == pytest.approx((110.0, 50.0))
    # 長いセグメントが無ければ自分の向き。
    assert label_anchor([(0.0, 0.0), (0.0, 10.0)], 0.5, 5.0) == pytest.approx((5.0, 5.0))


def _narrow(gap: float, dy: float) -> list[tuple[float, float]]:
    """間隔 gap の箱をつなぐ orthogonal の経路（段差 dy）。どの足も 32px に届かない。"""
    mid = 300.0 + gap / 2.0
    return [(300.0, 230.0), (mid, 230.0), (mid, 230.0 + dy), (300.0 + gap, 230.0 + dy)]


@pytest.mark.parametrize("gap", [40.0, 50.0, 60.0, 63.0, 64.0])
@pytest.mark.parametrize("dy", [0.0, 1.0, -1.0])
def test_small_jog_between_close_boxes_keeps_the_label_above(gap: float, dy: float) -> None:
    path = _narrow(gap, dy)
    x, y = label_anchor(path, 0.5, 24.0)
    assert x == pytest.approx(300.0 + gap / 2.0, abs=1.0)
    assert y == pytest.approx(230.0 + dy / 2.0 - 24.0, abs=0.5)
    position, offset = project_onto_polyline(path, (x, y))
    assert label_anchor(path, position, offset) == pytest.approx((x, y))


def _close_boxes(api: AgentAPI, **label: Any) -> tuple[int, Any]:
    """間隔 60px の 2 つの箱をラベル付きコネクタでつなぐ。(B の id, コネクタ)。"""
    result = api.create_objects(
        [
            {"type": "rect", "x": 200, "y": 400, "width": 100, "height": 60, "ref": "A"},
            {"type": "rect", "x": 360, "y": 400, "width": 100, "height": 60, "ref": "B"},
        ],
        connections=[
            {
                "source_ref": "A",
                "source_anchor": "right",
                "target_ref": "B",
                "target_anchor": "left",
                **label,
            }
        ],
    )
    return result["refs"]["B"], api._document.objects[-1]


def test_one_pixel_move_keeps_the_label_of_a_short_connector(api: AgentAPI) -> None:
    b, conn = _close_boxes(api, label="act", label_offset=24)
    before = model_label_box(api._document, conn)
    assert before is not None
    for y in (401, 399):
        api.update_objects([{"id": b, "y": y}])
        box = model_label_box(api._document, conn)
        assert box is not None
        assert box[:2] == pytest.approx(before[:2], abs=1.0)


def test_suggested_offset_survives_a_one_pixel_move(api: AgentAPI) -> None:
    b, conn = _close_boxes(api, label="activates")
    finding = next(f for f in _label_findings(api) if "corrected_call" in f)
    _apply(api, finding["corrected_call"])
    for y in (400, 401, 399):
        api.update_objects([{"id": b, "y": y}])
        # small_text は位置と無関係（既定の文字サイズが既定のアートボードに対して小さい）。
        assert [f["code"] for f in _label_findings(api) if f["code"] != "small_text"] == [], y


# -- R2-1: ラベルは接続先にしない -----------------------------------------


def test_label_does_not_steal_connections(window: Any, api: AgentAPI) -> None:
    rect = _make(api, type="rect", x=300, y=450, width=200, height=120)
    line = _make(
        api,
        type="line",
        p1=[200, 300],
        p2=[600, 300],
        label="a far label",
        label_offset=-210,
        label_background=None,
    )
    box = model_label_box(api._document, _obj(api, line))
    assert box is not None
    point = (box[0] + 4.0, box[1] + box[3] / 2.0)
    assert 300 < point[0] < 500 and 450 < point[1] < 570
    picked = window.tool_manager._pick_connectable(QPointF(*point))
    assert picked is not None and picked.id == rect
    conn = api.connect_objects([{"source_point": [50.0, 50.0], "target_point": [80.0, 80.0]}])[
        "created"
    ][0]["id"]
    hit = window.scene.item_for(_obj(api, conn))._hit_connectable_at(window.scene, point)
    assert hit is not None and hit.obj.id == rect
    # 下に何も無い場所のラベルは、接続先にならない（選択の当たり判定には残る）。
    line_obj = _obj(api, line)
    api.delete_objects([rect])
    assert window.tool_manager._pick_connectable(QPointF(*point)) is None
    item = window.scene.item_for(line_obj)
    assert item.shape().contains(item.mapFromScene(QPointF(*point)))


# -- R3-1 / R1-3 / R2-8: 診断 ---------------------------------------------


def _label_findings(api: AgentAPI) -> list[dict[str, Any]]:
    return [f for f in api.critique()["findings"] if f.get("part") == "label"]


def _apply(api: AgentAPI, call: dict[str, Any]) -> None:
    getattr(api, call["tool"])(**call["arguments"])


def _converge(api: AgentAPI, rounds: int = 3) -> None:
    for _ in range(rounds):
        findings = api.critique()["findings"]
        calls = [f["corrected_call"] for f in findings if "corrected_call" in f]
        if not calls:
            break
        _apply(api, calls[0])
    assert api.critique()["findings"] == []


@pytest.mark.parametrize(
    "p1,p2,extra,code",
    [
        ([200, 10], [900, 10], {"label_offset": 5}, "clipped"),
        ([1900, 200], [1900, 600], {}, "clipped"),
        ([200, 300], [900, 300], {"label_offset": 900}, "offscreen"),
        ([2, 500], [700, 500], {"label_position": 0.0}, "clipped"),
    ],
)
def test_label_outside_the_artboard_is_reported_and_fixable(
    api: AgentAPI, p1: list[float], p2: list[float], extra: dict[str, Any], code: str
) -> None:
    _arrow(api, p1, p2, label="long label off page", label_font_size=30, **extra)
    (finding,) = _label_findings(api)
    assert finding["code"] == code
    assert finding["corrected_call"]["tool"] == "update_objects"
    _converge(api)


def test_line_outside_reports_only_the_line(api: AgentAPI) -> None:
    _arrow(api, [1800, 300], [2100, 300], label="x")
    findings = [f for f in api.critique()["findings"] if f["code"] == "clipped"]
    assert len(findings) == 1 and "part" not in findings[0]


# -- R3-2 / R2-7: 短い線を隠すラベル --------------------------------------


def _short_connector(api: AgentAPI, y: float, **kw: Any) -> int:
    api.create_objects(
        [
            {"type": "rect", "ref": "a", "x": 200, "y": y, "width": 100, "height": 60},
            {"type": "rect", "ref": "b", "x": 380, "y": y, "width": 100, "height": 60},
        ],
        connections=[
            {
                "source_ref": "a",
                "target_ref": "b",
                "label": "activates",
                "label_font_size": 30,
                **kw,
            }
        ],
    )
    return api._document.objects[-1].id


@pytest.mark.parametrize("y", [400.0, -20.0])
def test_label_covering_a_short_connector_is_reported_and_fixable(api: AgentAPI, y: float) -> None:
    oid = _short_connector(api, y)
    if y < 0:  # アートボードの端でも、はみ出しと線隠しの修正案が往復しない
        api.update_objects([{"id": oid, "label_position": 0.5}])
    covering = [f for f in _label_findings(api) if f["code"] == "occluded"]
    assert [f["id"] for f in covering] == [oid]
    for _ in range(3):
        labels = [f for f in _label_findings(api) if "corrected_call" in f]
        if not labels:
            break
        _apply(api, labels[0]["corrected_call"])
    assert _label_findings(api) == []


@pytest.mark.parametrize("kw", [{"label_background": None}, {"opacity": 0.5}])
def test_see_through_labels_do_not_hide_the_line(api: AgentAPI, kw: dict[str, Any]) -> None:
    _short_connector(api, 400.0, **kw)
    assert [f for f in _label_findings(api) if f["code"] == "occluded"] == []


def test_long_line_label_is_not_covering(api: AgentAPI) -> None:
    _arrow(api, [200, 300], [900, 300], label="yes", label_font_size=30)
    assert _label_findings(api) == []


# -- R3-3 / R1-4 / R2-12: ラベルを含む外接矩形 ------------------------------


def test_render_region_scene_query_and_highlight_include_the_label(
    window: Any, api: AgentAPI
) -> None:
    oid = _arrow(api, [300, 300], [700, 300], label="LBL", label_offset=60)
    box = model_label_box(api._document, _obj(api, oid))
    assert box is not None
    region = union_region(api._document, [oid])
    assert region is not None and region[1] <= box[1]
    found = api.get_scene(intersecting=[box[0], box[1], box[2], 5.0])["objects"]
    assert [o["id"] for o in found] == [oid]
    assert api.get_scene(intersecting=[300, 200, 50, 10])["objects"] == []
    api.highlight_objects([oid])
    assert api._highlight_items[0]._rect.top() <= box[1]


# -- R3-4 / R2-9 / R3-6: エージェント向けの表示と誘導 -----------------------


def test_summary_and_outline_show_the_label(api: AgentAPI) -> None:
    oid = _arrow(api, [300, 300], [700, 300], label="yes\nplease")
    plain = _arrow(api, [300, 400], [700, 400])
    entries = {o["id"]: o for o in api.get_scene()["objects"]}
    assert entries[oid]["label"] == "yes\nplease"
    assert "label" not in entries[plain]
    for detail in ("summary", "full"):
        outline = api.get_scene(format="outline", detail=detail)["outline"]
        assert "label='yes\\nplease'" in outline


@pytest.mark.parametrize(
    "key,expected",
    [("text", "label"), ("font_size", "label_font_size"), ("color", "label_color")],
)
def test_text_keys_on_a_line_point_to_the_label(api: AgentAPI, key: str, expected: str) -> None:
    value = {"text": "yes", "font_size": 20, "color": "#000000"}[key]
    with pytest.raises(AgentError) as info:
        api.connect_objects(
            [{"source_point": [10.0, 10.0], "target_point": [90.0, 10.0], key: value}]
        )
    assert f"'suggestion': '{expected}'" in str(info.value.__dict__)


# -- R1-5 / R1-8 / R1-10: 文字列の正規化 ------------------------------------


def test_control_characters_do_not_break_the_svg(api: AgentAPI) -> None:
    oid = _arrow(api, [300, 300], [700, 300])
    _obj(api, oid).label = "yes\x0bno\x01"
    text = _make(api, type="text", x=10, y=10, text="a")
    _obj(api, text).text = "a\x0bb\x02"
    root = ET.fromstring(document_to_svg(api._document))
    spans = [e.text for e in root.iter() if e.tag.endswith("tspan") and e.text]
    assert spans == ["yes", "no", "a", "b"]


def test_trailing_spaces_do_not_shift_the_label(api: AgentAPI) -> None:
    oid = _arrow(api, [300, 300], [700, 300], label="abc")
    obj = _obj(api, oid)
    points = [(300.0, 300.0), (700.0, 300.0)]
    plain = label_text_object(obj, points)
    obj.label = "abc    "
    spaced = label_text_object(obj, points)
    assert plain is not None and spaced is not None
    assert (spaced.text, spaced.x, spaced.width) == ("abc", plain.x, plain.width)


def test_blank_label_box_is_not_widened(api: AgentAPI) -> None:
    oid = _arrow(api, [300, 300], [700, 300], label=" ")
    box = model_label_box(api._document, _obj(api, oid))
    assert box is not None and box[2] < 20.0


def test_null_label_values_from_a_file(api: AgentAPI) -> None:
    oid = _arrow(api, [300, 300], [700, 300], label="x", label_font_size=2)
    obj = _obj(api, oid)
    obj.label_color = None
    ET.fromstring(document_to_svg(api._document))
    obj.label = None
    assert _label_findings(api) == []


# -- R1-6 / R2-2 / R2-3 / R3-8 / R3-9 / R2-5: 入力欄 ------------------------


def _edit_label(window: Any, api: AgentAPI, label: str = "") -> tuple[Any, Any]:
    oid = _arrow(api, [200, 300], [600, 300], label=label)
    obj = _obj(api, oid)
    window._on_label_edit_requested(obj)
    QApplication.processEvents()
    return obj, window.property_panel.field_widget_for("label")


def test_shift_enter_inserts_a_newline(window: Any, api: AgentAPI) -> None:
    obj, field = _edit_label(window, api)
    QTest.keyClicks(field, "one")
    QTest.keyClick(field, Qt.Key.Key_Return, Qt.KeyboardModifier.ShiftModifier)
    QTest.keyClicks(field, "two")
    assert obj.label == ""
    QTest.keyClick(field, Qt.Key.Key_Return)
    assert obj.label == "one\ntwo"
    assert QApplication.focusWidget() is window.view


def test_escape_discards_the_input_and_returns_to_the_canvas(window: Any, api: AgentAPI) -> None:
    obj, field = _edit_label(window, api, "keep")
    QTest.keyClicks(field, "abandon")
    count = window.undo_stack.count()
    QTest.keyClick(field, Qt.Key.Key_Escape)
    QApplication.processEvents()
    assert obj.label == "keep" and field.text() == "keep"
    assert window.undo_stack.count() == count
    assert QApplication.focusWidget() is window.view


def test_typing_survives_unrelated_changes(window: Any, api: AgentAPI) -> None:
    obj, field = _edit_label(window, api, "a")
    QTest.keyClicks(field, "typing")
    _make(api, type="rect", x=10, y=10, width=20, height=20)
    QApplication.processEvents()
    assert field.text() == "typing"
    # 対象そのものが変われば上書きする。
    api.update_objects([{"id": obj.id, "label": "other"}])
    assert field.text() == "other"


def test_double_click_on_the_label_handle_opens_the_field(window: Any, api: AgentAPI) -> None:
    oid = _arrow(api, [200, 300], [600, 300], label="hello")
    obj = _obj(api, oid)
    window.scene.select_exactly([obj])
    QApplication.processEvents()
    rect = window.scene.item_for(obj).label_rect()
    pos = window.view.mapFromScene(QPointF(rect.center().x(), rect.top() + 0.5))
    viewport = window.view.viewport()
    QTest.mouseClick(viewport, Qt.MouseButton.LeftButton, pos=pos)
    QTest.mouseDClick(viewport, Qt.MouseButton.LeftButton, pos=pos)
    QApplication.processEvents()
    assert QApplication.focusWidget() is window.property_panel.field_widget_for("label")
    assert (obj.label_position, obj.label_offset) == (0.5, 0.0)


# -- R1-2: 破線の角丸（半透明） ----------------------------------------------


@pytest.mark.parametrize("dash", ["dash", "dot"])
def test_dashed_round_corner_stays_round_when_zoomed(window: Any, api: AgentAPI, dash: str) -> None:
    from PySide6.QtCore import QByteArray, QRectF
    from PySide6.QtSvg import QSvgRenderer

    api.connect_objects(
        [
            {
                "source_point": [40.0, 40.0],
                "target_point": [260.0, 150.0],
                "corner_radius": 40,
                "dash": dash,
                "stroke_width": 3,
                "opacity": 0.5,
            }
        ]
    )
    api.set_artboard(width_px=300, height_px=200)
    scale = 8

    def blank() -> QImage:
        image = QImage(300 * scale, 200 * scale, QImage.Format.Format_RGB32)
        image.fill(Qt.GlobalColor.white)
        return image

    screen, svg = blank(), blank()
    painter = QPainter(screen)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    window.scene.clearSelection()
    window.scene.render(painter, QRectF(screen.rect()), QRectF(0, 0, 300, 200))
    painter.end()
    painter = QPainter(svg)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    QSvgRenderer(QByteArray(document_to_svg(api._document).encode())).render(painter)
    painter.end()
    different = sum(
        abs(screen.pixelColor(x, y).red() - svg.pixelColor(x, y).red()) > 32
        for x in range(0, 300 * scale, 2)
        for y in range(0, 200 * scale, 2)
    )
    assert different < 40
