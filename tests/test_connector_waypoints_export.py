"""経由点つきコネクタの SVG 出力と画面の経路の一致。"""

from __future__ import annotations

import re
from typing import Any

import pytest

from app.export.line_label import visual_bounding_box
from app.export.svg_exporter import document_to_svg
from app.graphics.routing import connector_route_bounding_box, model_connector_route
from app.model.document import Document
from app.model.objects import ConnectorObject, RectObject
from app.scene.canvas_scene import CanvasScene


def _document(waypoints: list[list[float]], **kwargs: Any) -> tuple[Document, ConnectorObject]:
    doc = Document()
    a = RectObject(id=doc.new_id(), x=0, y=0, width=100, height=60)
    b = RectObject(id=doc.new_id(), x=400, y=200, width=100, height=60)
    conn = ConnectorObject(
        id=doc.new_id(),
        source_id=a.id,
        target_id=b.id,
        source_anchor="right",
        target_anchor="left",
        waypoints=waypoints,
        arrow_end="none",
        **kwargs,
    )
    for obj in (a, b, conn):
        doc.add_object(obj)
    return doc, conn


def _body(svg: str) -> str:
    return re.search(r'<path d="M [^>]*fill="none"[^>]*>', svg).group(0)  # type: ignore[union-attr]


def _points(tag: str) -> list[tuple[float, float]]:
    d = re.search(r' d="([^"]*)"', tag).group(1)  # type: ignore[union-attr]
    return [(float(x), float(y)) for x, y in re.findall(r"[ML] (\S+) (\S+)", d)]


@pytest.mark.parametrize("routing", ["orthogonal", "straight"])
def test_screen_and_svg_share_the_route(qapp: Any, routing: str) -> None:
    doc, conn = _document([[250.0, 30.0], [180.0, 330.0]], routing=routing)
    route = model_connector_route(doc, conn)
    assert (180.0, 330.0) in route
    item = CanvasScene(doc).item_for(conn)
    assert item._points == route
    for drawn, solved in zip(_points(_body(document_to_svg(doc))), route, strict=True):
        assert drawn == pytest.approx(solved, abs=1e-3)


@pytest.mark.parametrize(
    "routing,waypoints,limited",
    [
        ("straight", [[250.0, 300.0]], True),
        ("straight", [], False),
        ("orthogonal", [[250.0, 300.0]], False),
        ("orthogonal", [], False),
    ],
)
def test_miter_limit_only_for_straight_with_waypoints(
    qapp: Any, routing: str, waypoints: list[list[float]], limited: bool
) -> None:
    doc, _conn = _document(waypoints, routing=routing)
    svg = document_to_svg(doc)
    assert ('stroke-miterlimit="2"' in _body(svg)) is limited
    assert svg.count("stroke-miterlimit") == int(limited)


@pytest.mark.parametrize("routing", ["orthogonal", "straight"])
def test_corner_radius_rounds_waypoint_corners(qapp: Any, routing: str) -> None:
    doc, _conn = _document([[250.0, 300.0]], routing=routing, corner_radius=20.0)
    assert " C " in _body(document_to_svg(doc))


def test_bounding_boxes_and_label_follow_the_route(qapp: Any) -> None:
    doc, conn = _document([[250.0, 420.0]], label="yes")
    route = model_connector_route(doc, conn)
    x, y, w, h = connector_route_bounding_box(doc, conn)
    assert y + h == max(p[1] for p in route) == 420.0
    assert visual_bounding_box(doc, conn)[3] >= h
    # コネクタは最前面なので、最後の translate がラベル
    pattern = r'<g transform="translate\(([^,]+),([^)]+)\)">'
    moved = re.findall(pattern, document_to_svg(doc))[-1]
    conn.waypoints = []
    assert re.findall(pattern, document_to_svg(doc))[-1] != moved
