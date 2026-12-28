"""critique の overlap の輪郭線判定: 太い枠の隠し込み・楕円の隅・弧の分割・速度。"""

from __future__ import annotations

import math
from typing import Any

import pytest

from app.graphics import diagnostics as dx

from .test_overlap_unfilled_shapes import _codes, _s


def _ring(stroke_width: float, **kw: Any) -> dx.ObjectSnapshot:
    box = (200.0, 150.0, 400.0, 400.0)
    return _s(2, "ellipse", box=box, stroke_width=stroke_width, **kw)


def _node(box: tuple[float, float, float, float], type_name: str = "rect") -> dx.ObjectSnapshot:
    extra = {} if type_name == "image" else {"fill": "#cc3333", "stroke": None}
    return _s(1, type_name, box=box, **extra)


@pytest.mark.parametrize("type_name", ["rect", "image"])
def test_thick_ring_that_hides_a_small_shape_is_reported(type_name: str) -> None:
    node = _node((585.0, 335.0, 30.0, 30.0), type_name)
    assert _codes(node, _ring(40.0)) == ["overlap"]
    assert _codes(node, _ring(12.0)) == []  # 覆うのは 4 割未満


def test_thick_frame_edge_that_hides_a_dot_is_reported() -> None:
    dot = _s(1, "ellipse", box=(588.0, 338.0, 24.0, 24.0), fill="#cc3333", stroke=None)
    frame = _s(2, box=(200.0, 150.0, 400.0, 400.0), stroke_width=24.0)
    assert _codes(dot, frame) == ["overlap"]


@pytest.mark.parametrize("height,stroke", [(3.0, 2.0), (6.0, 4.0)])
def test_thin_bar_crossed_by_a_frame_stays_silent(height: float, stroke: float) -> None:
    bar = _node((500.0, 340.0, 200.0, height))
    frame = _s(2, box=(200.0, 150.0, 400.0, 400.0), stroke_width=stroke)
    assert _codes(bar, frame) == []


@pytest.mark.parametrize("corner,expected", [((370.0, 270.0), []), ((360.0, 220.0), ["overlap"])])
def test_badge_in_the_bbox_corner_of_an_unfilled_ellipse(corner, expected) -> None:
    ring = _s(1, "ellipse", box=(100.0, 100.0, 300.0, 200.0))
    badge = _s(2, box=(*corner, 60.0, 60.0), fill="#dddddd", stroke=None)
    assert _codes(ring, badge) == expected


@pytest.mark.parametrize("left_offset,struck", [(-2.0, True), (-44.0, False)])
def test_large_arc_is_not_cut_short_by_the_chords(left_offset: float, struck: bool) -> None:
    """幅 40 の矩形の左辺を弧の 2px 内側（線がまたぐ）と 44px 内側（右辺が 4px 手前）に置く。"""
    cx, cy, rx, ry = 960.0, 540.0, 930.0, 520.0
    theta = math.pi / 32.0
    left, mid = cx + rx * math.cos(theta) + left_offset, cy + ry * math.sin(theta)
    ring = _s(2, "ellipse", box=(cx - rx, cy - ry, 2 * rx, 2 * ry))
    rect = (left, mid - 10.0, 40.0, 20.0)
    assert dx.outline_enters(ring, _s(1, "text", box=rect), rect) is struck


@pytest.mark.parametrize("radius", [0.0, 0.05, 0.125, 1.0, 1e7])
def test_arc_steps_accept_any_radius(radius: float) -> None:
    assert 8 <= dx._arc_steps(radius, 8, 4) <= 512


def test_texts_inside_rounded_frames_build_no_segments(monkeypatch: pytest.MonkeyPatch) -> None:
    built: list[int] = []
    original = dx.outline_segments
    monkeypatch.setattr(dx, "outline_segments", lambda s: built.append(s.id) or original(s))
    frames = [
        _s(i, box=(0.0, 0.0, 1000.0, 1000.0), corner_radius=20.0, group_id=1) for i in range(1, 6)
    ]
    texts = [
        _s(100 + i, "text", box=(100.0, 40.0 * i, 40.0, 20.0), z_index=0) for i in range(2, 20)
    ]
    assert _codes(*frames, *texts) == []
    assert built == []


def test_segments_are_built_once_per_shape(monkeypatch: pytest.MonkeyPatch) -> None:
    built: list[int] = []
    original = dx.outline_segments
    monkeypatch.setattr(dx, "outline_segments", lambda s: built.append(s.id) or original(s))
    ring = _s(1, "ellipse", box=(0.0, 0.0, 1000.0, 1000.0))
    texts = [_s(10 + i, "text", box=(300.0, 30.0 * i, 40.0, 20.0), z_index=0) for i in range(8, 20)]
    _codes(ring, *texts)
    assert built == [1]
