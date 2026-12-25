"""折れ線の短縮・角丸、bar 矢じり、始端の向き、connector の新フィールド（Qt 不要）。"""

from __future__ import annotations

import math

import pytest

from app.graphics.arrows import (
    BAR_HALF_LENGTH_RATIO,
    SHORTEN,
    STROKED_HEADS,
    arrow_visible,
    bar_segment_ends,
    shorten_amount,
)
from app.graphics.polyline import rounded_path, segments_to_svg_d, shorten_polyline
from app.graphics.routing import endpoint_direction, start_direction
from app.model.objects import BaseObject, ConnectorObject
from app.model.properties import PROPERTIES


def _fmt(v: float) -> str:
    return f"{v:.3f}"


def _bezier(p0, c1, c2, p3, t):
    s = 1.0 - t
    return tuple(
        s**3 * p0[i] + 3 * s * s * t * c1[i] + 3 * s * t * t * c2[i] + t**3 * p3[i]
        for i in range(2)
    )


# -- shorten_polyline ---------------------------------------------------------


def test_shorten_one_end() -> None:
    points = [(0.0, 0.0), (100.0, 0.0), (100.0, 50.0)]
    assert shorten_polyline(points, 10.0, 0.0) == [(10.0, 0.0), (100.0, 0.0), (100.0, 50.0)]
    assert shorten_polyline(points, 0.0, 10.0) == [(0.0, 0.0), (100.0, 0.0), (100.0, 40.0)]
    assert points[0] == (0.0, 0.0)  # 入力は書き換えない


def test_shorten_end_is_bit_identical_to_the_legacy_expression() -> None:
    points = [(0.1, 0.2), (33.3, 7.7), (101.9, 58.3)]
    amount = 11.7
    dx, dy = endpoint_direction(points)
    x, y = points[-1]
    assert shorten_polyline(points, 0.0, amount)[-1] == (x - dx * amount, y - dy * amount)


def test_shorten_both_ends_of_two_points_uses_the_original_direction() -> None:
    # 両端の合計が全長を超えて向きが反転しても、それぞれ元の向きで計算する。
    assert shorten_polyline([(0.0, 0.0), (10.0, 0.0)], 8.0, 8.0) == [(8.0, 0.0), (2.0, 0.0)]


def test_shorten_leaves_degenerate_ends_alone() -> None:
    assert shorten_polyline([], 5.0, 5.0) == []
    assert shorten_polyline([(1.0, 2.0)], 5.0, 5.0) == [(1.0, 2.0)]
    assert shorten_polyline([(1.0, 1.0), (1.0, 1.0)], 5.0, 5.0) == [(1.0, 1.0), (1.0, 1.0)]
    points = [(0.0, 0.0), (0.0, 0.0), (10.0, 0.0), (10.0, 0.0)]
    assert shorten_polyline(points, 5.0, 5.0) == points
    assert shorten_polyline([(0.0, 0.0), (10.0, 0.0)], -1.0, 0.0) == [(0.0, 0.0), (10.0, 0.0)]


def test_shorten_amount_longer_than_segment_is_not_clamped() -> None:
    assert shorten_polyline([(0.0, 0.0), (10.0, 0.0)], 0.0, 25.0)[-1] == (-15.0, 0.0)


# -- rounded_path -------------------------------------------------------------

_CORNER = [(0.0, 0.0), (100.0, 0.0), (100.0, 80.0)]


@pytest.mark.parametrize("radius", [0.0, -3.0])
def test_radius_zero_is_the_plain_polyline(radius: float) -> None:
    assert rounded_path(_CORNER, radius) == [
        ("M", _CORNER[0]),
        ("L", _CORNER[1]),
        ("L", _CORNER[2]),
    ]


def test_two_points_have_no_corner() -> None:
    assert rounded_path(_CORNER[:2], 10.0) == [("M", _CORNER[0]), ("L", _CORNER[1])]


def test_right_angle_corner_tangent_points_and_directions() -> None:
    segments = rounded_path(_CORNER, 20.0)
    assert [s[0] for s in segments] == ["M", "L", "C", "L"]
    start = segments[1][1]
    _, c1, c2, end = segments[2]
    assert start == pytest.approx((80.0, 0.0))
    assert end == pytest.approx((100.0, 20.0))
    assert c1[1] == pytest.approx(start[1])  # u = +x
    assert c1[0] > start[0]
    assert c2[0] == pytest.approx(end[0])  # v = +y
    assert c2[1] < end[1]
    assert segments[-1] == ("L", _CORNER[2])


def test_radius_is_capped_at_half_of_the_shorter_segment() -> None:
    segments = rounded_path(_CORNER, 1000.0)
    assert segments[1][1] == pytest.approx((60.0, 0.0))  # d = 80 / 2
    assert segments[2][3] == pytest.approx((100.0, 40.0))


@pytest.mark.parametrize(
    "points",
    [
        [(0.0, 0.0), (50.0, 0.0), (100.0, 0.0)],  # 直進
        [(0.0, 0.0), (100.0, 0.0), (40.0, 0.0)],  # 折り返し
        [(0.0, 0.0), (0.0, 0.0), (10.0, 10.0)],  # 長さ 0
    ],
)
def test_corners_that_are_not_rounded(points: list[tuple[float, float]]) -> None:
    assert rounded_path(points, 10.0) == [("M", points[0]), ("L", points[1]), ("L", points[2])]


def test_adjacent_corners_do_not_overlap() -> None:
    points = [(0.0, 0.0), (100.0, 0.0), (100.0, 30.0), (200.0, 30.0)]
    segments = rounded_path(points, 1000.0)
    assert [s[0] for s in segments] == ["M", "L", "C", "L", "C", "L"]
    first_end = segments[2][3]
    second_start = segments[3][1]
    assert first_end == pytest.approx((100.0, 15.0))
    assert second_start == pytest.approx((100.0, 15.0))


@pytest.mark.parametrize("turn_deg", [45.0, 90.0, 135.0])
def test_arc_stays_within_half_percent_of_the_circle(turn_deg: float) -> None:
    phi = math.radians(turn_deg)
    radius = 20.0
    points = [
        (0.0, 0.0),
        (200.0, 0.0),
        (200.0 + 200.0 * math.cos(phi), 200.0 * math.sin(phi)),
    ]
    segments = rounded_path(points, radius)
    start = segments[1][1]
    _, c1, c2, end = segments[2]
    center = (start[0], start[1] + radius)
    for i in range(21):
        p = _bezier(start, c1, c2, end, i / 20)
        assert math.dist(p, center) == pytest.approx(radius, rel=0.005)


# -- segments_to_svg_d --------------------------------------------------------


def test_svg_d_of_straight_segments_matches_the_legacy_format() -> None:
    points = [(0.0, 0.5), (12.3456, 7.0), (-3.0, 9.25)]
    legacy = " ".join(
        f"{'M' if i == 0 else 'L'} {_fmt(x)} {_fmt(y)}" for i, (x, y) in enumerate(points)
    )
    assert segments_to_svg_d(rounded_path(points, 0.0), _fmt) == legacy


def test_svg_d_with_a_curve() -> None:
    segments = [("M", (0, 0)), ("C", (1, 2), (3, 4), (5, 6))]
    assert segments_to_svg_d(segments, str) == "M 0 0 C 1 2 3 4 5 6"


# -- 矢じり・向き -------------------------------------------------------------


def test_bar_segment_is_perpendicular_and_centered_on_the_tip() -> None:
    assert BAR_HALF_LENGTH_RATIO == 0.5
    plus, minus = bar_segment_ends((10.0, 20.0), (1.0, 0.0), 12.0)
    assert plus == pytest.approx((10.0, 26.0))
    assert minus == pytest.approx((10.0, 14.0))
    plus, minus = bar_segment_ends((0.0, 0.0), (0.6, 0.8), 10.0)
    assert plus == pytest.approx((-4.0, 3.0))
    assert minus == pytest.approx((4.0, -3.0))


def test_bar_constants() -> None:
    assert SHORTEN["bar"] == 0.0
    assert shorten_amount("bar", 30.0) == 0.0
    assert arrow_visible("bar", 12.0)
    assert STROKED_HEADS == {"open", "bar"}


def test_start_direction_points_toward_the_start_tip() -> None:
    assert start_direction(_CORNER) == (-1.0, 0.0)
    assert start_direction([(3.0, 4.0), (0.0, 0.0)]) == pytest.approx((0.6, 0.8))
    assert start_direction([(1.0, 1.0)]) == (-1.0, 0.0)
    assert start_direction([(1.0, 1.0), (1.0, 1.0)]) == (-1.0, 0.0)


# -- モデル -------------------------------------------------------------------


def test_old_connector_dict_reads_with_defaults() -> None:
    d = ConnectorObject(id=1).to_dict()
    del d["arrow_start"], d["corner_radius"]
    obj = BaseObject.from_dict(d)
    assert isinstance(obj, ConnectorObject)
    assert obj.arrow_start == "none"
    assert obj.corner_radius == 0.0


def test_new_connector_fields_round_trip() -> None:
    obj = ConnectorObject(id=1, arrow_start="bar", corner_radius=14.0)
    restored = BaseObject.from_dict(obj.to_dict())
    assert restored.arrow_start == "bar"
    assert restored.corner_radius == 14.0


def test_connector_property_order_and_arrow_options() -> None:
    specs = PROPERTIES["connector"]
    keys = [s.key for s in specs]
    assert keys[keys.index("routing") + 1] == "corner_radius"
    assert keys[keys.index("arrow_end") - 1] == "arrow_start"
    by_key = {s.key: s for s in specs}
    expected = ("none", "triangle", "open", "circle", "bar")
    assert by_key["arrow_start"].options == expected
    assert by_key["arrow_end"].options == expected
    assert by_key["corner_radius"].minimum == 0.0
    for spec in PROPERTIES["line"]:
        if spec.key in ("arrow_start", "arrow_end"):
            assert spec.options == expected
