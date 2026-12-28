"""エージェント API の配置指定（points_px / center）と作成時のグループ（group）。"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

pytest.importorskip("PySide6.QtWidgets")

from PySide6.QtCore import QByteArray, QPointF, QRectF, Qt
from PySide6.QtGui import QImage, QPainter
from PySide6.QtSvg import QSvgRenderer

from app.agent import methods, paths, schema
from app.agent.api import AgentAPI
from app.agent.validate import AgentError
from app.export.svg_exporter import document_to_svg
from app.graphics import curves
from app.ui.main_window import MainWindow

TRAPEZOID = [[700, 760], [1220, 760], [1120, 960], [800, 960]]


@pytest.fixture
def window(qapp):
    win = MainWindow()
    yield win
    win.close()
    win.deleteLater()


@pytest.fixture
def api(window):
    return AgentAPI(window)


def _obj(api, oid):
    return api._document.object_by_id(oid)


def _make(api, *items, **kwargs):
    result = api.create_objects(list(items), **kwargs)
    return [c["id"] for c in result["created"]]


def _curve(points, **extra):
    return {"type": "curve", "points_px": points, "closed": True, "tension": 0, **extra}


def _scene_points(window, obj):
    item = window.scene.item_for(obj)
    local = curves.local_points(obj.points, obj.width, obj.height)
    mapped = [item.mapToScene(QPointF(x, y)) for x, y in local]
    return [[p.x(), p.y()] for p in mapped]


def _assert_points(actual, expected):
    assert len(actual) == len(expected)
    for a, e in zip(actual, expected, strict=True):
        assert a == pytest.approx(e, abs=1e-6)


def _read(api, oid):
    return api.get_scene(ids=[oid], detail="full")["objects"][0]


def _state(api):
    return api._document.revision, api._window.undo_stack.index()


def _center_of(obj):
    return [obj.x + obj.width / 2, obj.y + obj.height / 2]


# ---------------------------------------------------------------- points_px


def test_points_px_places_vertices_on_the_given_px(api, window):
    (oid,) = _make(api, _curve(TRAPEZOID))
    obj = _obj(api, oid)
    assert (obj.x, obj.y, obj.width, obj.height) == (700, 760, 520, 200)
    _assert_points(_scene_points(window, obj), TRAPEZOID)
    _assert_points(_read(api, oid)["points_px"], TRAPEZOID)


def test_points_px_on_a_rotated_object(api, window):
    (oid,) = _make(api, _curve(TRAPEZOID))
    api.update_objects([{"id": oid, "rotation": 30}])
    api.update_objects([{"id": oid, "points_px": TRAPEZOID}])
    obj = _obj(api, oid)
    assert obj.rotation == 30
    _assert_points(_scene_points(window, obj), TRAPEZOID)


def test_points_px_allows_zero_rotation(api):
    (oid,) = _make(api, _curve(TRAPEZOID, rotation=0))
    assert _obj(api, oid).rotation == 0


@pytest.mark.parametrize(
    "points",
    [
        [[100, 200], [400, 200], [250, 200]],
        [[300, 100], [300, 500]],
        [[100, 200], [400, 200.3], [250, 200.1]],
    ],
)
def test_thin_point_sets_round_trip(api, window, points):
    (oid,) = _make(api, {"type": "freehand", "points_px": points})
    _assert_points(_read(api, oid)["points_px"], points)
    _assert_points(_scene_points(window, _obj(api, oid)), points)


def test_repeated_closing_point_is_dropped_only_when_closed(api):
    looped = [*TRAPEZOID, TRAPEZOID[0]]
    closed, opened = _make(api, _curve(looped), _curve(looped, closed=False))
    assert len(_obj(api, closed).points) == 4
    assert len(_obj(api, opened).points) == 5


def test_many_points_are_elided(api):
    points = [[100 + i * 10, 100 + (i % 2) * 50] for i in range(33)]
    (oid,) = _make(api, {"type": "curve", "points_px": points})
    assert _read(api, oid)["points_px"] == "<33 点を省略>"


def test_tension_zero_polygon_has_straight_edges_and_matches_svg(api, window):
    _make(api, _curve(TRAPEZOID, stroke="#000000", stroke_width=40, fill="#D9D9D9"))
    local = curves.local_points(_obj(api, 1).points, 520, 200)
    start = local[0]
    for c1, c2, end in curves.catmull_rom_segments(local, closed=True, tension=0.0):
        assert c1 == pytest.approx(start)
        assert c2 == pytest.approx(end)
        start = end

    board = api._document.artboard
    size = (board.width_px, board.height_px)
    images = []
    for draw in (
        lambda p: window.scene.render(p, QRectF(0, 0, *size), QRectF(0, 0, *size)),
        lambda p: QSvgRenderer(QByteArray(document_to_svg(api._document).encode())).render(
            p, QRectF(0, 0, *size)
        ),
    ):
        image = QImage(*size, QImage.Format.Format_ARGB32)
        image.fill(Qt.GlobalColor.white)
        painter = QPainter(image)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        draw(painter)
        painter.end()
        images.append(image)
    screen, svg = images
    differing = 0
    for y in range(730, 1000):
        for x in range(670, 1250):
            if abs(screen.pixelColor(x, y).red() - svg.pixelColor(x, y).red()) > 64:
                differing += 1
    assert differing == 0


# ---------------------------------------------------------------- center


@pytest.mark.parametrize(
    "item",
    [
        {"type": "math", "latex": "\\frac{a}{b}", "font_size": 40},
        {"type": "text", "text": "encoder"},
        {"type": "rect", "width": 200, "height": 100},
        {"type": "rect", "width": 200, "height": 100, "rotation": 25},
        {"type": "freehand", "points": [[0, 0], [1, 1]], "width": 90, "height": 40},
    ],
)
def test_center_on_create(api, window, item):
    (oid,) = _make(api, {**item, "center": [960, 540]})
    obj = _obj(api, oid)
    assert _center_of(obj) == pytest.approx([960, 540], abs=1e-6)
    mapped = window.scene.item_for(obj).mapToScene(QPointF(obj.width / 2, obj.height / 2))
    assert [mapped.x(), mapped.y()] == pytest.approx([960, 540], abs=1e-6)


@pytest.mark.parametrize(
    ("item", "change"),
    [
        ({"type": "math", "latex": "x"}, {"latex": "\\frac{a+b+c}{d}"}),
        ({"type": "text", "text": "label", "align": "center"}, {"bold": True}),
        ({"type": "text", "text": "label", "align": "right"}, {"font_size": 40}),
        ({"type": "text", "text": "label"}, {"width": 300}),
    ],
)
def test_center_on_update_with_a_size_change(api, window, item, change):
    (oid,) = _make(api, {**item, "x": 100, "y": 100})
    obj = _obj(api, oid)
    before = (obj.x, obj.y, obj.width, obj.height)
    index = window.undo_stack.index()
    result = api.update_objects([{"id": oid, **change, "center": [400, 300]}])
    assert {"x", "y"} <= set(result["updated"][0]["changed"])
    assert _center_of(obj) == pytest.approx([400, 300], abs=1e-6)
    assert obj.width != before[2] or obj.height != before[3]
    if "width" in change:
        assert obj.width == 300
    assert window.undo_stack.index() == index + 1
    window.undo_stack.undo()
    assert (obj.x, obj.y, obj.width, obj.height) == before


def test_center_on_several_ids(api):
    ids = _make(
        api,
        {"type": "rect", "x": 0, "y": 0, "width": 10, "height": 10},
        {"type": "rect", "x": 0, "y": 0, "width": 30, "height": 50},
    )
    api.update_objects([{"ids": ids, "center": [200, 200]}])
    for oid in ids:
        assert _center_of(_obj(api, oid)) == [200, 200]


def test_waypoints_left_is_reported_after_a_center_update(api):
    result = api.create_objects(
        [
            {"ref": "A", "type": "rect", "x": 100, "y": 100, "width": 100, "height": 60},
            {"ref": "B", "type": "rect", "x": 500, "y": 400, "width": 100, "height": 60},
        ],
        connections=[{"source_ref": "A", "target_ref": "B", "waypoints": [[320, 300]]}],
    )
    updated = api.update_objects([{"id": result["refs"]["A"], "center": [200, 200]}])
    assert updated["waypoints_left"] == [result["connectors"][0]["id"]]


# ---------------------------------------------------------------- group


def test_group_at_creation(api, window):
    overlapping = [
        {"ref": "A", "type": "rect", "x": 100, "y": 100, "width": 200, "height": 200},
        {"ref": "B", "type": "rect", "x": 200, "y": 200, "width": 200, "height": 200},
    ]
    api.create_objects(overlapping)
    assert api.critique(checks=["overlap", "occluded"])["findings"]
    api.manage_project("new")

    index = window.undo_stack.index()
    result = api.create_objects(
        [{**item, "group": "g"} for item in overlapping],
        connections=[{"source_ref": "A", "target_ref": "B", "group": "g"}],
    )
    ids = [*result["refs"].values(), result["connectors"][0]["id"]]
    gid = result["groups"]["g"]
    assert [_obj(api, i).group_id for i in ids] == [gid] * 3
    assert window.undo_stack.index() == index + 1
    assert not api.critique(checks=["overlap", "occluded"])["findings"]

    window.scene.item_for(_obj(api, ids[0])).setSelected(True)
    assert {i.obj.id for i in window.scene.selectedItems()} == set(ids)
    window.scene.clearSelection()

    window.undo_stack.undo()
    assert not api._document.objects
    window.undo_stack.redo()
    assert [_obj(api, i).group_id for i in ids] == [gid] * 3

    # 整数は既存のグループに加わる（1 個でもよい）。
    (more,) = _make(api, {"type": "rect", "x": 0, "y": 0, "width": 9, "height": 9, "group": gid})
    assert _obj(api, more).group_id == gid


# ---------------------------------------------------------------- エラー


def _rect(**extra):
    return {"type": "rect", "x": 0, "y": 0, "width": 40, "height": 30, **extra}


#: エラーの種類ごとに必ず付く追加情報。
_EXTRAS = {
    "conflicting_keys": ("conflicts", "corrected_call"),
    "degenerate_points": ("minimum",),
    "missing_size": ("suggestion",),
    "out_of_range": ("suggestion", "corrected_call"),
    "unknown_type": ("allowed", "suggestion", "corrected_call"),
    "single_member_group": ("allowed", "suggestion", "param"),
    "unknown_group": ("allowed", "param"),
    "not_editable": ("tool", "suggestion"),
}


@pytest.mark.parametrize(
    ("item", "code", "key"),
    [
        (_curve(TRAPEZOID, x=1, width=2), "conflicting_keys", "points_px"),
        (_curve(TRAPEZOID, rotation=10), "conflicting_keys", "points_px"),
        (_curve(TRAPEZOID, center=[1, 2]), "conflicting_keys", "points_px"),
        (_rect(center=[50, 50]), "conflicting_keys", "center"),
        (_curve([[1, 1], [1, 1]]), "degenerate_points", "points_px"),
        (_curve([]), "degenerate_points", "points_px"),
        (_curve([1, 2]), "type_mismatch", "points_px"),
        ({"type": "curve", "points": [[0, 0], [1, 1]]}, "missing_size", "points"),
        (
            {"type": "curve", "points": [[0, 0], [1, 1]], "center": [5, 5]},
            "missing_size",
            "points",
        ),
        ({"type": "curve", "points": [[10, 10], [90, 10]]}, "out_of_range", "points"),
        ({"type": "polygon", "points_px": TRAPEZOID}, "unknown_type", None),
        ({"type": "polyline"}, "unknown_type", None),
        (
            {"type": "arrow", "p1": [0, 0], "p2": [9, 9], "center": [1, 1]},
            "wrong_geometry_key",
            "center",
        ),
        ({"type": "line", "points_px": [[0, 0], [9, 9]]}, "key_not_on_type", "points_px"),
        (_rect(points_px=[[0, 0], [9, 9]]), "key_not_on_type", "points_px"),
        (_rect(group="solo"), "single_member_group", "group"),
        (_rect(group=99), "unknown_group", "group"),
        (_rect(group=True), "type_mismatch", "group"),
        (_rect(group=""), "type_mismatch", "group"),
        (_rect(group_id=3), "not_editable", "group_id"),
    ],
)
def test_create_errors_apply_nothing(api, item, code, key):
    before = _state(api)
    with pytest.raises(AgentError) as excinfo:
        api.create_objects([item])
    (error,) = excinfo.value.to_dict()["errors"]
    assert (error["code"], error.get("key")) == (code, key)
    assert error["index"] == 0
    assert _state(api) == before
    for extra in _EXTRAS.get(code, ()):
        assert extra in error


def test_shape_names_and_polyline_point_at_curve(api):
    for name, closed in (("trapezoid", True), ("polyline", False)):
        with pytest.raises(AgentError) as excinfo:
            api.create_objects([{"type": name, "points_px": TRAPEZOID, "x": 3, "name": "n"}])
        (error,) = excinfo.value.to_dict()["errors"]
        assert error["suggestion"] == "curve"
        item = error["corrected_call"]["arguments"]["items"][0]
        assert item == {
            "type": "curve",
            "points_px": TRAPEZOID,
            "closed": closed,
            "tension": 0,
            "name": "n",
        }


def test_shape_name_keeps_normalised_points_with_a_box(api):
    spec = {"type": "diamond", "points": [[0.5, 0], [1, 0.5], [0.5, 1], [0, 0.5]]}
    with pytest.raises(AgentError) as excinfo:
        api.create_objects([{**spec, "x": 10, "y": 10, "width": 80, "height": 80}])
    (error,) = excinfo.value.to_dict()["errors"]
    call = error["corrected_call"]
    assert call["arguments"]["items"][0]["width"] == 80
    assert getattr(api, call["tool"])(**call["arguments"])["ok"]

    with pytest.raises(AgentError) as excinfo:
        api.create_objects([{**spec, "center": [90, 90], "width": 80, "height": 80}])
    (error,) = excinfo.value.to_dict()["errors"]
    assert error["corrected_call"]["arguments"]["items"][0]["center"] == [90, 90]


@pytest.mark.parametrize(
    "item",
    [
        _curve(TRAPEZOID, x=1),
        _rect(center=[50, 50]),
        {"type": "curve", "points": [[10, 10], [90, 10]]},
        _curve([{"x": 0, "y": 0}, {"x": 9, "y": 9}]),
        {"type": "hexagon", "points_px": TRAPEZOID},
    ],
)
def test_create_corrected_calls_succeed(api, item):
    with pytest.raises(AgentError) as excinfo:
        api.create_objects([item])
    call = excinfo.value.to_dict()["errors"][0]["corrected_call"]
    assert getattr(api, call["tool"])(**call["arguments"])["ok"]


@pytest.mark.parametrize(
    ("kind", "values", "code"),
    [
        ("curve", {"points_px": TRAPEZOID, "height": 4}, "conflicting_keys"),
        ("curve", {"center": [5, 5], "y": 4}, "conflicting_keys"),
        ("curve", {"points": [[10, 10], [90, 10]]}, "out_of_range"),
        ("curve", {"points_px": [{"x": 0, "y": 0}, {"x": 9, "y": 9}]}, "type_mismatch"),
        ("line", {"center": [50, 60]}, "wrong_geometry_key"),
        ("line", {"points_px": [[0, 0], [9, 9]]}, "key_not_on_type"),
    ],
)
def test_update_errors_and_their_corrected_calls(api, kind, values, code):
    spec = _curve(TRAPEZOID) if kind == "curve" else {"type": "line", "p1": [0, 0], "p2": [90, 0]}
    (oid,) = _make(api, spec)
    before = _state(api)
    with pytest.raises(AgentError) as excinfo:
        api.update_objects([{"id": oid, **values}])
    (error,) = excinfo.value.to_dict()["errors"]
    assert (error["code"], error["id"]) == (code, oid)
    assert _state(api) == before
    call = error["corrected_call"]
    assert getattr(api, call["tool"])(**call["arguments"])["ok"]


@pytest.mark.parametrize("key", ["group", "group_id"])
def test_group_on_update_points_at_order_objects(api, key):
    (oid,) = _make(api, _rect())
    before = _state(api)
    with pytest.raises(AgentError) as excinfo:
        api.update_objects([{"id": oid, key: 1}], force=True)
    (error,) = excinfo.value.to_dict()["errors"]
    assert (error["code"], error["tool"]) == ("not_editable", "order_objects")
    assert "arguments" not in error["corrected_call"]
    assert _state(api) == before


def test_locked_line_center_correction_carries_force(api):
    (oid,) = _make(api, {"type": "line", "p1": [0, 0], "p2": [90, 0], "locked": True})
    with pytest.raises(AgentError) as excinfo:
        api.update_objects([{"id": oid, "center": [200, 200]}], force=True)
    call = excinfo.value.to_dict()["errors"][0]["corrected_call"]
    assert (call["tool"], call["arguments"]["force"]) == ("move_objects", True)
    assert getattr(api, call["tool"])(**call["arguments"])["ok"]
    assert (_obj(api, oid).p1, _obj(api, oid).p2) == ([155, 200], [245, 200])


def test_center_on_image(api, tmp_path, monkeypatch):
    monkeypatch.setenv(paths.ALLOWED_PATHS_ENV, str(tmp_path))
    source = tmp_path / "img.png"
    image = QImage(40, 20, QImage.Format.Format_ARGB32)
    image.fill(Qt.GlobalColor.red)
    assert image.save(str(source))
    oid = api.place_image(str(source), x=100, y=100)["created"][0]["id"]
    api.update_objects([{"id": oid, "center": [500, 400]}])
    assert _center_of(_obj(api, oid)) == pytest.approx([500, 400])


def test_group_in_connect_objects(api):
    ids = _make(api, _rect(), _rect(x=300))
    before = _state(api)
    spec = {"source_id": ids[0], "target_id": ids[1]}
    with pytest.raises(AgentError) as excinfo:
        api.connect_objects([{**spec, "group": "g"}])
    (error,) = excinfo.value.to_dict()["errors"]
    assert error["code"] == "group_not_supported"
    assert _state(api) == before
    call = error["corrected_call"]
    assert call["arguments"] == {"items": [spec]}
    assert getattr(api, call["tool"])(**call["arguments"])["ok"]


def test_a_failing_member_does_not_add_single_member_group(api):
    with pytest.raises(AgentError) as excinfo:
        api.create_objects([_rect(group="g"), _rect(group="g", opacity=5)])
    codes = [e["code"] for e in excinfo.value.to_dict()["errors"]]
    assert codes == ["out_of_range"]


# ---------------------------------------------------------------- 説明文


def test_method_example_runs(api):
    example = methods.METHOD_SPECS["create_objects"].example
    result = api.create_objects(**example)
    assert result["ok"] and result["groups"]


def test_notes_are_identical_in_the_bridge():
    def norm(text):
        return re.sub(r"[\s`]", "", text)

    source = Path(__file__).resolve().parents[1] / "tools" / "charta_mcp.py"
    bridge = norm(source.read_text(encoding="utf-8"))
    notes = (schema._POINTS_PX_NOTE, schema._CENTER_NOTE, schema._GROUP_NOTE)
    for note in notes:
        assert norm(note) in bridge
    create = methods.METHOD_SPECS["create_objects"].notes
    assert set(notes) <= set(create)
    assert set(notes[:2]) <= set(methods.METHOD_SPECS["update_objects"].notes)


# ---------------------------------------------------------------- at + anchor


def _anchor_point(obj, anchor):
    fx, fy = schema.BOX_ANCHOR_FRACTIONS[anchor]
    return [obj.x + fx * obj.width, obj.y + fy * obj.height]


@pytest.mark.parametrize(
    "anchor", ["tl", "top", "tr", "left", "center", "right", "bl", "bottom", "br"]
)
@pytest.mark.parametrize(
    "item",
    [{"type": "math", "latex": "d_k", "font_size": 30}, {"type": "text", "text": "encoder"}],
)
def test_at_anchor_on_create_with_omitted_size(api, item, anchor):
    (oid,) = _make(api, {**item, "at": [300, 200], "anchor": anchor})
    assert _anchor_point(_obj(api, oid), anchor) == pytest.approx([300, 200], abs=1e-6)


def test_center_equals_at_with_center_anchor(api):
    item = {"type": "math", "latex": "\\frac{a}{b}"}
    a, b = _make(
        api,
        {**item, "center": [500, 400]},
        {**item, "at": [500, 400], "anchor": "center"},
    )
    first, second = _obj(api, a), _obj(api, b)
    assert (first.x, first.y, first.width, first.height) == (
        second.x,
        second.y,
        second.width,
        second.height,
    )


@pytest.mark.parametrize(
    ("item", "change"),
    [
        ({"type": "math", "latex": "x"}, {"latex": "\\frac{a+b+c}{d}"}),
        ({"type": "math", "latex": "x"}, {"font_size": 60}),
        ({"type": "text", "text": "label"}, {"font_size": 40}),
    ],
)
def test_at_anchor_on_update_with_a_size_change(api, item, change):
    (oid,) = _make(api, {**item, "x": 100, "y": 100})
    obj = _obj(api, oid)
    before = (obj.width, obj.height)
    result = api.update_objects([{"id": oid, **change, "at": [400, 300], "anchor": "right"}])
    assert {"x", "y"} <= set(result["updated"][0]["changed"])
    assert _anchor_point(obj, "right") == pytest.approx([400, 300], abs=1e-6)
    assert (obj.width, obj.height) != before


def test_at_tl_on_a_rotated_rect_places_the_unrotated_corner(api):
    (oid,) = _make(api, {**_rect(rotation=25), "x": 0, "y": 0})
    api.update_objects([{"id": oid, "at": [120, 80], "anchor": "tl"}])
    assert (_obj(api, oid).x, _obj(api, oid).y) == (120, 80)


def _sized(**extra):
    return {"type": "rect", "width": 40, "height": 30, **extra}


@pytest.mark.parametrize(
    ("item", "code", "key", "has_call"),
    [
        (_sized(at=[5, 5]), "missing_anchor", "anchor", False),
        (_sized(at=[5, 5], x=1), "missing_anchor", "anchor", False),
        (_sized(anchor="left"), "missing_at", "at", False),
        (_sized(at=[5, 5], anchor="nearest"), "invalid_enum", "anchor", False),
        (_sized(at=[5, 5], anchor=["tl"]), "invalid_enum", "anchor", False),
        (_sized(at=[5, 5], anchor="top_left"), "invalid_enum", "anchor", True),
        (_sized(at=[5, 5], anchor="middle"), "invalid_enum", "anchor", True),
        (_sized(at=[5], anchor="tl"), "type_mismatch", "at", False),
        (_sized(at=[5, 5], anchor="tl", x=1, y=2), "conflicting_keys", "at", True),
        (_sized(at=[5, 5], anchor="tl", center=[1, 1]), "conflicting_keys", "at", True),
        (_sized(center=[5, 5], anchor="right"), "conflicting_keys", "center", True),
        (_sized(center=[5, 5], anchor="right", x=1), "conflicting_keys", "center", True),
        (_curve(TRAPEZOID, at=[5, 5], anchor="tl"), "conflicting_keys", "points_px", True),
        (_curve(TRAPEZOID, anchor="tl"), "conflicting_keys", "points_px", True),
        (
            {"type": "arrow", "p1": [0, 0], "p2": [9, 9], "at": [1, 1], "anchor": "tl"},
            "wrong_geometry_key",
            "at",
            False,
        ),
    ],
)
def test_at_anchor_create_errors(api, item, code, key, has_call):
    before = _state(api)
    with pytest.raises(AgentError) as excinfo:
        api.create_objects([item])
    (error,) = excinfo.value.to_dict()["errors"]
    assert (error["code"], error.get("key")) == (code, key)
    assert _state(api) == before
    assert ("corrected_call" in error) == has_call
    if code in ("missing_anchor", "invalid_enum"):
        assert error["allowed"] == list(schema.ANCHOR_NAMES["box"])
    if has_call:
        call = error["corrected_call"]
        assert getattr(api, call["tool"])(**call["arguments"])["ok"]


@pytest.mark.parametrize(("name", "expected"), [("top_left", "tl"), ("middle", "center")])
def test_anchor_alias_suggestion(api, name, expected):
    with pytest.raises(AgentError) as excinfo:
        api.create_objects([_sized(at=[5, 5], anchor=name)])
    assert excinfo.value.to_dict()["errors"][0]["suggestion"] == expected


@pytest.mark.parametrize(
    ("values", "code"),
    [
        ({"at": [5, 5]}, "missing_anchor"),
        ({"anchor": "tl"}, "missing_at"),
        ({"center": [50, 50], "anchor": "left"}, "conflicting_keys"),
    ],
)
def test_at_anchor_update_errors(api, values, code):
    (oid,) = _make(api, _rect())
    before = _state(api)
    with pytest.raises(AgentError) as excinfo:
        api.update_objects([{"id": oid, **values}])
    (error,) = excinfo.value.to_dict()["errors"]
    assert (error["code"], error["id"]) == (code, oid)
    assert _state(api) == before
    if "corrected_call" in error:
        call = error["corrected_call"]
        assert getattr(api, call["tool"])(**call["arguments"])["ok"]


@pytest.mark.parametrize(
    ("anchor", "expected"),
    [("br", "br"), ("top_left", "tl"), (None, "center"), ("bogus", "center")],
)
def test_at_on_a_locked_line_points_at_move_objects(api, anchor, expected):
    (oid,) = _make(api, {"type": "line", "p1": [0, 0], "p2": [90, 0], "locked": True})
    values = {"at": [200, 200]} if anchor is None else {"at": [200, 200], "anchor": anchor}
    with pytest.raises(AgentError) as excinfo:
        api.update_objects([{"id": oid, **values}], force=True)
    (error,) = excinfo.value.to_dict()["errors"]
    assert (error["code"], error["key"]) == ("wrong_geometry_key", "at")
    call = error["corrected_call"]
    assert call["arguments"]["items"][0]["anchor"] == expected
    assert getattr(api, call["tool"])(**call["arguments"])["ok"]


def test_shape_name_carries_at_and_anchor(api):
    spec = {"type": "diamond", "points": [[0.5, 0], [1, 0.5], [0.5, 1], [0, 0.5]]}
    with pytest.raises(AgentError) as excinfo:
        api.create_objects([{**spec, "at": [90, 90], "anchor": "br", "width": 80, "height": 80}])
    call = excinfo.value.to_dict()["errors"][0]["corrected_call"]
    item = call["arguments"]["items"][0]
    assert (item["at"], item["anchor"]) == ([90, 90], "br")
    assert getattr(api, call["tool"])(**call["arguments"])["ok"]


@pytest.mark.parametrize(
    ("anchor", "expected"),
    [
        ("right", (460, 285)),
        ("bl", (500, 270)),
        ("top_left", (500, 300)),
        ("tl", (500, 300)),
        ("center", (480, 285)),
    ],
)
def test_move_objects_anchor_names(api, anchor, expected):
    (oid,) = _make(api, _rect())
    api.move_objects([{"id": oid, "to": [500, 300], "anchor": anchor}])
    assert (_obj(api, oid).x, _obj(api, oid).y) == expected


def test_move_objects_invalid_anchor(api):
    (oid,) = _make(api, _rect())
    before = _state(api)
    with pytest.raises(AgentError) as excinfo:
        api.move_objects([{"id": oid, "to": [500, 300], "anchor": "middle"}])
    error = excinfo.value.to_dict()
    assert error["code"] == "invalid_enum"
    assert error["allowed"] == ["top_left", *schema.ANCHOR_NAMES["box"]]
    assert _state(api) == before
