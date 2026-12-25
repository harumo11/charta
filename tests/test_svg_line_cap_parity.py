"""line/arrow/connector の線端・角の画面/SVG パリティ（MAIN-1・2026-10-30）。

画面（PNG/PDF も同経路）は `pen_for` の Qt 既定ペン（SquareCap / BevelJoin）。SVG が
round / join 未指定 / cap 未指定だった食い違いを固定する。freehand/curve は画面が
Round を明示しており SVG も round のまま。
"""

from __future__ import annotations

import re
from typing import Any

import pytest
from PySide6.QtCore import Qt

from app.export.svg_exporter import document_to_svg
from app.model.document import Document
from app.model.objects import ConnectorObject, CurveObject, FreehandObject, LineObject, RectObject
from app.scene.items.shape_item import pen_for

_CAP = {
    Qt.PenCapStyle.SquareCap: "square",
    Qt.PenCapStyle.RoundCap: "round",
    Qt.PenCapStyle.FlatCap: "butt",
}
_JOIN = {
    Qt.PenJoinStyle.BevelJoin: "bevel",
    Qt.PenJoinStyle.RoundJoin: "round",
    Qt.PenJoinStyle.MiterJoin: "miter",
}


def _stroked_paths(svg: str) -> list[str]:
    return [
        m for m in re.findall(r"<path [^>]*>", svg) if 'stroke="' in m and 'stroke="none"' not in m
    ]


def test_line_arrow_connector_svg_matches_screen_pen(qapp: Any) -> None:
    doc = Document()
    line = LineObject(id=doc.new_id(), p1=[0, 0], p2=[100, 0], arrow_end="none")
    arrow_open = LineObject(
        id=doc.new_id(), p1=[0, 20], p2=[100, 20], arrow_end="open", arrow_start="open"
    )
    arrow_tri = LineObject(id=doc.new_id(), p1=[0, 40], p2=[100, 40], arrow_end="triangle")
    a = RectObject(id=doc.new_id(), x=0, y=100, width=40, height=40)
    b = RectObject(id=doc.new_id(), x=200, y=100, width=40, height=40)
    conn = ConnectorObject(id=doc.new_id(), source_id=a.id, target_id=b.id, arrow_end="open")
    for o in (line, arrow_open, arrow_tri, a, b, conn):
        doc.add_object(o)

    pen = pen_for(line)
    cap, join = _CAP[pen.capStyle()], _JOIN[pen.joinStyle()]
    assert (cap, join) == ("square", "bevel")  # 画面の真実（Qt 既定）。変わったら SVG も追随させる

    svg = document_to_svg(doc)
    stroked = _stroked_paths(svg)
    # line 軸 1 + open 矢じり 2 軸+2 V字 + triangle 軸 1 + connector 軸 1 + open V字 1
    assert len(stroked) >= 7
    for tag in stroked:
        assert f'stroke-linecap="{cap}"' in tag, tag
        # connector の本体だけは miter: 画面は 1 本の drawPath を MiterJoin で描く
        # （`ConnectorItem.paint`。区間ごとの drawLine だった頃の四角い角と同じ見た目）。
        # `pen_for` の bevel は単一区間の line/arrow・open 矢じりにだけ当てはまる前提。
        # 横に並んだ接続の本体は 2 点（`arrow_axis` が直進の中間点を落とす）なので y で見分ける。
        is_connector_body = " 120.000 L " in tag and tag.count(" M ") == 0
        want = "miter" if is_connector_body else join
        assert f'stroke-linejoin="{want}"' in tag, tag


def test_freehand_and_curve_svg_stays_round(qapp: Any) -> None:
    doc = Document()
    fh = FreehandObject(
        id=doc.new_id(), x=0, y=0, width=50, height=50, points=[[0, 0], [1, 1], [0.5, 0.2]]
    )
    cv = CurveObject(
        id=doc.new_id(), x=60, y=0, width=50, height=50, points=[[0, 0], [1, 0.5], [0.5, 1]]
    )
    doc.add_object(fh)
    doc.add_object(cv)
    svg = document_to_svg(doc)
    assert svg.count('stroke-linecap="round" stroke-linejoin="round"') == 2


@pytest.mark.parametrize("dash", ["solid", "dash"])
def test_dash_does_not_change_cap(dash: str, qapp: Any) -> None:
    pen = pen_for(LineObject(id=1, p1=[0, 0], p2=[1, 0], dash=dash))
    assert pen.capStyle() == Qt.PenCapStyle.SquareCap
