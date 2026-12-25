"""orthogonal のアンカーの向き・辺の選択が、書き出しとエージェントに反映されること。

画面の `ConnectorItem._points` と比べるテスト以外はモデルだけで閉じる。
"""

from __future__ import annotations

import math
import re
from pathlib import Path
from typing import Any

import pytest

from app.export.line_label import label_path, model_label_box
from app.export.svg_exporter import _fmt, document_to_svg
from app.graphics.arrows import bar_setback
from app.graphics.avoid import collect_obstacles
from app.graphics.polyline import arrow_axis, label_anchor, rounded_path, segments_to_svg_d
from app.graphics.routing import (
    anchor_set_for_object,
    connector_endpoints_from_model,
    connector_route,
    connector_route_bounding_box,
)
from app.model.document import Document
from app.model.objects import new_object

# 左上の A と右下の B（契約 §2.2 の表の配置）。
_A = {"x": 40.0, "y": 60.0, "width": 100.0, "height": 60.0}
_B = {"x": 180.0, "y": 170.0, "width": 100.0, "height": 60.0}

#: 各辺のアンカーから外へ出る向き（回転 0）。
_OUTWARD = {"top": (0.0, -1.0), "bottom": (0.0, 1.0), "left": (-1.0, 0.0), "right": (1.0, 0.0)}

# (始点アンカー, 終点アンカー, A の回転, B の回転, 障害物あり, 角丸)
_CASES = {
    "right_left": ("right", "left", 0.0, 0.0, False, 0.0),
    "bottom_top": ("bottom", "top", 0.0, 0.0, False, 0.0),
    "right_right": ("right", "right", 0.0, 0.0, False, 0.0),
    "left_right": ("left", "right", 0.0, 0.0, False, 0.0),
    "nearest": ("nearest", "nearest", 0.0, 0.0, False, 0.0),
    "rotated": ("nearest", "nearest", 25.0, 45.0, False, 0.0),
    "rotated_explicit": ("right", "top", 30.0, 0.0, False, 0.0),
    "obstacle": ("right", "left", 0.0, 0.0, True, 0.0),
    "rounded": ("right", "left", 0.0, 0.0, False, 10.0),
    # 斜めの nearest は L 字（下へ出て横から入る）なので、障害物は L 字の横の区間の上に置く。
    "rotated_obstacle": ("nearest", "nearest", 25.0, 45.0, (120.0, 155.0, 20.0, 20.0), 0.0),
}


def _document(
    source_anchor: str,
    target_anchor: str,
    source_rotation: float = 0.0,
    target_rotation: float = 0.0,
    obstacle: bool | tuple[float, float, float, float] = False,
    corner_radius: float = 0.0,
    **connector: Any,
) -> Document:
    document = Document()
    document.add_object(new_object("rect", 1, rotation=source_rotation, **_A))
    document.add_object(new_object("rect", 2, rotation=target_rotation, **_B))
    if obstacle:
        ox, oy, ow, oh = (156.0, 125.0, 8.0, 20.0) if obstacle is True else obstacle
        document.add_object(new_object("rect", 3, x=ox, y=oy, width=ow, height=oh))
    document.add_object(
        new_object(
            "connector",
            4,
            source_id=1,
            target_id=2,
            source_anchor=source_anchor,
            target_anchor=target_anchor,
            corner_radius=corner_radius,
            **connector,
        )
    )
    return document


def _route(document: Document) -> list[tuple[float, float]]:
    """モデルから `connector_route` を直接呼んだ経路（期待値の基準）。"""
    conn = document.object_by_id(4)
    return connector_route(
        conn,
        anchor_set_for_object(document.object_by_id(conn.source_id), document),
        anchor_set_for_object(document.object_by_id(conn.target_id), document),
        collect_obstacles(document, conn),
    )


def _expected_d(document: Document, points: list[tuple[float, float]]) -> str:
    """経路点列から、SVG の軸の `d` を画面と同じ規則（短縮・角丸）で作る。"""
    conn = document.object_by_id(4)
    axis, _start, _end = arrow_axis(
        points, conn.arrow_start, conn.arrow_end, conn.arrow_size, conn.stroke_width
    )
    return segments_to_svg_d(rounded_path(axis, conn.corner_radius), _fmt)


def _length(a: tuple[float, float], b: tuple[float, float]) -> float:
    return math.hypot(b[0] - a[0], b[1] - a[1])


@pytest.mark.parametrize("case", _CASES)
def test_svg_axis_follows_connector_route(qapp, case: str) -> None:
    document = _document(*_CASES[case])
    assert f'<path d="{_expected_d(document, _route(document))}"' in document_to_svg(document)


@pytest.mark.parametrize(
    ("case", "plain"), [("obstacle", "right_left"), ("rotated_obstacle", "rotated")]
)
def test_obstacle_case_really_blocks_the_route(qapp, case: str, plain: str) -> None:
    """障害物ありのケースが、障害物なしと同じ経路に退化していないこと。"""
    assert _route(_document(*_CASES[case])) != _route(_document(*_CASES[plain]))


#: 向きを持たない図（center / 固定点 / straight）のコネクタと、その経路。
#: 期待値はアンカーの向きの対応を入れる前の実装（9b6403a）の出力。
_UNCHANGED = [
    (
        dict(source_id=1, target_id=2, source_anchor="center", target_anchor="center"),
        [(90.0, 90.0), (90.0, 87.0), (450.0, 87.0), (450.0, 290.0)],
    ),
    (
        dict(source_point=[60.0, 200.0], target_point=[520.0, 180.0]),
        [(60.0, 200.0), (60.0, 87.0), (520.0, 87.0), (520.0, 180.0)],
    ),
    (
        dict(source_point=[20.0, 400.0], target_id=2, target_anchor="center"),
        [(20.0, 400.0), (450.0, 400.0), (450.0, 290.0)],
    ),
    (
        dict(
            source_id=1,
            target_id=2,
            source_anchor="nearest",
            target_anchor="nearest",
            routing="straight",
        ),
        [(140.0, 120.0), (413.276, 244.708)],
    ),
    (
        dict(
            source_id=1,
            target_id=2,
            source_anchor="right",
            target_anchor="tl",
            routing="straight",
        ),
        [(140.0, 90.0), (413.276, 244.708)],
    ),
]


@pytest.mark.parametrize(("fields", "expected"), _UNCHANGED)
def test_undirected_figures_are_unchanged(qapp, fields: dict, expected: list) -> None:
    document = Document()
    document.add_object(new_object("rect", 1, **_A))
    document.add_object(
        new_object("rect", 2, x=400.0, y=260.0, width=100.0, height=60.0, rotation=20.0)
    )
    document.add_object(new_object("rect", 3, x=200.0, y=100.0, width=80.0, height=200.0))
    document.add_object(new_object("connector", 4, **fields))
    route = label_path(document, document.object_by_id(4))
    assert [(round(x, 3), round(y, 3)) for x, y in route] == expected


@pytest.mark.parametrize("case", _CASES)
def test_label_path_and_endpoints_share_the_route(qapp, case: str) -> None:
    document = _document(*_CASES[case], label="yes", label_position=0.3)
    conn = document.object_by_id(4)
    route = _route(document)
    assert label_path(document, conn) == route
    assert connector_endpoints_from_model(document, conn) == (route[0], route[-1])
    box = model_label_box(document, conn)
    assert box is not None
    center = (box[0] + box[2] / 2.0, box[1] + box[3] / 2.0)
    assert center == pytest.approx(label_anchor(route, 0.3, conn.label_offset))


@pytest.mark.parametrize("case", _CASES)
def test_screen_points_match_the_svg(qapp, case: str) -> None:
    from app.scene.canvas_scene import CanvasScene

    document = _document(*_CASES[case])
    with CanvasScene(document) as scene:
        item = scene.item_for(document.object_by_id(4))
        item.refresh_route()
        screen = [(float(x), float(y)) for x, y in item._points]
    assert f'<path d="{_expected_d(document, screen)}"' in document_to_svg(document)


@pytest.mark.parametrize("shape", ["triangle", "bar"])
@pytest.mark.parametrize(
    ("source_anchor", "target_anchor"),
    [
        ("right", "left"),
        ("bottom", "top"),
        ("right", "top"),
        ("bottom", "left"),
        ("right", "right"),
        ("bottom", "bottom"),
    ],
)
def test_arrowhead_sits_on_the_last_straight_segment(
    qapp, source_anchor: str, target_anchor: str, shape: str
) -> None:
    document = _document(source_anchor, target_anchor, arrow_end=shape, arrow_size=20.0)
    conn = document.object_by_id(4)
    route = _route(document)
    tip = route[-1]
    outward = _OUTWARD[target_anchor]
    inward = (-outward[0], -outward[1])

    # 最後の区間は辺に垂直で、矢じりが収まる長さがある。
    last = _length(route[-2], tip)
    assert ((tip[0] - route[-2][0]) / last, (tip[1] - route[-2][1]) / last) == pytest.approx(inward)
    needed = 20.0 if shape == "triangle" else bar_setback(20.0, conn.stroke_width)
    assert last >= needed

    svg = document_to_svg(document)
    number = r"(-?[\d.]+) (-?[\d.]+)"
    if shape == "triangle":
        match = re.search(rf'<path d="M {number} L {number} L {number} Z"', svg)
        assert match is not None
        values = [float(v) for v in match.groups()]
        assert (values[0], values[1]) == pytest.approx(tip, abs=1e-3)
        base = ((values[2] + values[4]) / 2.0, (values[3] + values[5]) / 2.0)
        axis = ((tip[0] - base[0]) / 20.0, (tip[1] - base[1]) / 20.0)
        assert axis == pytest.approx(inward, abs=1e-3)
    else:
        bars = re.findall(rf'<path d="M {number} L {number}" fill="none" stroke=', svg)
        assert len(bars) == 1
        x1, y1, x2, y2 = (float(v) for v in bars[0])
        # 棒は最後の区間に直交し、中心は tip から setback だけ手前。
        assert (x2 - x1) * inward[0] + (y2 - y1) * inward[1] == pytest.approx(0.0, abs=1e-3)
        center = ((x1 + x2) / 2.0, (y1 + y2) / 2.0)
        expected = (tip[0] - inward[0] * needed, tip[1] - inward[1] * needed)
        assert center == pytest.approx(expected, abs=1e-3)


# --------------------------------------------------------------------------
# エージェント
# --------------------------------------------------------------------------


@pytest.fixture
def window(qapp: Any) -> Any:
    import shiboken6

    from app.ui.main_window import MainWindow

    w = MainWindow()
    w.resize(900, 700)
    w.show()
    yield w
    if shiboken6.isValid(w):
        w.close()


@pytest.fixture
def api(window: Any) -> Any:
    from app.agent.api import AgentAPI

    return AgentAPI(window)


@pytest.mark.parametrize(
    ("source_anchor", "target_anchor"),
    [("nearest", "nearest"), ("right", "right"), ("bottom", "left"), ("center", "nearest")],
)
def test_agent_endpoints_match_the_screen(
    api: Any, window: Any, source_anchor: str, target_anchor: str
) -> None:
    created = api.create_objects(
        items=[{"type": "rect", "ref": "A", **_A}, {"type": "rect", "ref": "B", **_B}]
    )
    ids = created["refs"]
    connected = api.connect_objects(
        items=[
            {
                "source_id": ids["A"],
                "target_id": ids["B"],
                "source_anchor": source_anchor,
                "target_anchor": target_anchor,
            }
        ]
    )
    entry = connected["created"][0]
    conn = api._document.object_by_id(entry["id"])
    source, target = connector_endpoints_from_model(api._document, conn)

    # 作成時に焼き込むキャッシュも、解き直した端点と同じ。
    assert tuple(conn.source_point) == source
    assert tuple(conn.target_point) == target

    item = window.scene.item_for(conn)
    item.refresh_route()
    assert tuple(item._points[0]) == pytest.approx(source)
    assert tuple(item._points[-1]) == pytest.approx(target)

    scene = api.get_scene(ids=[conn.id], detail="full")["objects"][0]
    assert scene["properties"]["source_point"] == list(source)
    assert scene["properties"]["target_point"] == list(target)
    # bbox は端点 2 点の矩形（回り込みを含む経路全体ではない）。
    box = [
        min(source[0], target[0]),
        min(source[1], target[1]),
        abs(target[0] - source[0]),
        abs(target[1] - source[1]),
    ]
    assert entry["bbox"] == pytest.approx(box)
    assert scene["bbox"] == pytest.approx(box)


def test_schema_and_method_notes_describe_the_anchor_sides(api: Any) -> None:
    import json

    schema = api.describe_schema(type="connector")
    dumped = json.dumps(schema, ensure_ascii=False)
    assert "相手に向いた辺の中点" in dumped
    assert "center は向きを持たない" in dumped
    assert "接続先の中を通らない" not in dumped
    method = json.dumps(api.describe_schema(method="connect_objects"), ensure_ascii=False)
    assert "相手に向いた辺の中点" in method
    assert "接続先の中を通らない" not in method
    # line / arrow のアンカー説明には付けない（端の解決は変わっていない）。
    line = json.dumps(api.describe_schema(type="line")["object_types"], ensure_ascii=False)
    assert "相手に向いた辺の中点" not in line


def test_line_center_screen_matches_svg(qapp) -> None:
    from app.scene.canvas_scene import CanvasScene

    document = Document()
    document.add_object(new_object("rect", 1, x=160.0, y=680.0, width=90.0, height=50.0))
    document.add_object(new_object("line", 2, p1=[320.0, 670.0], p2=[320.0, 790.0]))
    document.add_object(
        new_object(
            "connector",
            4,
            source_id=1,
            target_id=2,
            source_anchor="nearest",
            target_anchor="center",
        )
    )
    with CanvasScene(document) as scene:
        item = scene.item_for(document.object_by_id(4))
        item.refresh_route()
        screen = [(float(x), float(y)) for x, y in item._points]
    assert screen[-1] == (320.0, 730.0)
    assert screen[-2][1] == 730.0  # 最後の区間は線に直角（水平）
    assert f'<path d="{_expected_d(document, screen)}"' in document_to_svg(document)


def test_agent_sees_a_route_outside_the_artboard(api: Any, window: Any) -> None:
    """経路だけがアートボードの外へ出る線を critique が拾う（bbox は端点のまま）。"""
    created = api.create_objects(
        items=[
            {"type": "rect", "ref": "A", **_A, "x": 5.0},
            {"type": "rect", "ref": "B", **_B},
        ],
        connections=[
            {"source_ref": "A", "target_ref": "B", "source_anchor": "left", "target_anchor": "left"}
        ],
    )
    conn = next(o for o in api._document.objects if o.type == "connector")
    assert created["ok"] is True
    assert min(conn.source_point[0], conn.target_point[0]) >= 0.0
    scene = api.get_scene(ids=[conn.id])["objects"][0]
    assert scene["bbox"][0] >= 0.0
    assert connector_route_bounding_box(api._document, conn)[0] < 0.0
    findings = api.critique(checks=["clipped"])["findings"]
    found = [f for f in findings if f["id"] == conn.id]
    assert [f["code"] for f in found] == ["clipped"]
    # 接着したコネクタは move_objects で動かないので、収束しない修正案は付けない。
    assert "corrected_call" not in found[0]


# ふさがれて辺を選び直す両端 nearest の 2 配置: (箱の並び, 始点の番号, 終点の番号)。
_BLOCKED = {
    "pipeline": ([(30.0 + i * 200.0, 120.0, 130.0, 60.0) for i in range(6)], 5, 1),
    "diagonal": (
        [(270.0, 265.0, 120.0, 70.0), (65.0, 95.0, 90.0, 50.0), (285.0, 150.0, 90.0, 50.0)],
        0,
        1,
    ),
}


@pytest.mark.parametrize("name", list(_BLOCKED))
def test_reselected_ends_match_everywhere(api: Any, window: Any, qapp: Any, name: str) -> None:
    """選び直した端点が、画面・モデル・エージェント・SVG・削除後の固定点で一致する。"""
    boxes, first, second = _BLOCKED[name]
    api.create_objects(
        items=[
            {"type": "rect", "ref": f"r{i}", "x": x, "y": y, "width": w, "height": h}
            for i, (x, y, w, h) in enumerate(boxes)
        ],
        connections=[{"source_ref": f"r{first}", "target_ref": f"r{second}"}],
    )
    qapp.processEvents()
    document = api._document
    conn = next(o for o in document.objects if o.type == "connector")
    item = window.scene.item_for(conn)
    screen = list(item._points)
    ends = (screen[0], screen[-1])
    # 障害物を見ない既定の組とは違う端点になっている。
    sets = [
        anchor_set_for_object(document.object_by_id(oid), document)
        for oid in (conn.source_id, conn.target_id)
    ]
    default = connector_route(conn, sets[0], sets[1], [])
    assert (default[0], default[-1]) != ends

    assert (tuple(conn.source_point), tuple(conn.target_point)) == ends
    assert connector_endpoints_from_model(document, conn) == ends
    properties = api.get_scene(ids=[conn.id], detail="full")["objects"][0]["properties"]
    assert (tuple(properties["source_point"]), tuple(properties["target_point"])) == ends
    axis, _start, _end = arrow_axis(
        screen, conn.arrow_start, conn.arrow_end, conn.arrow_size, conn.stroke_width
    )
    d = segments_to_svg_d(rounded_path(axis, conn.corner_radius), _fmt)
    assert f'<path d="{d}"' in document_to_svg(document)

    target_id = conn.target_id
    window._edit.delete_objects([document.object_by_id(target_id)])
    qapp.processEvents()
    assert conn.target_id is None
    assert tuple(conn.target_point) == ends[1]


def test_the_three_orthogonal_descriptions_are_the_same_text(api: Any) -> None:
    """schema / methods / MCP ブリッジの docstring は同じ文面（片方だけ古くならないように）。"""
    from app.agent import methods, schema

    note = schema._ORTHOGONAL_ANCHOR_NOTE
    assert note in methods.METHOD_SPECS["connect_objects"].notes[0]
    bridge = (Path(__file__).resolve().parents[1] / "tools" / "charta_mcp.py").read_text("utf-8")
    start = bridge.index("    orthogonal は辺のアンカー")
    end = bridge.index("    `label` で線に付いて動くラベル", start)
    joined = "".join(line.strip() for line in bridge[start:end].splitlines())
    assert joined.rstrip("。") == note
    assert "その箱から出入りする線がまっすぐ横切る" in schema._KEY_NOTES["routing"]
    assert "背景を付けた text" in schema._KEY_NOTES["routing"]
    assert schema._KEY_NOTES["routing"].count("キャプション）") == 1
