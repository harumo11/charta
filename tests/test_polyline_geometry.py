"""折れ線の短縮・角丸、bar 矢じり、始端の向き、connector の新フィールド（Qt 不要）。"""

from __future__ import annotations

import math
import random

import pytest

from app.graphics.arrows import (
    BAR_HALF_LENGTH_RATIO,
    BAR_SETBACK_RATIO,
    SHORTEN,
    STROKED_HEADS,
    arrow_visible,
    bar_segment_ends,
    bar_setback,
    shorten_amount,
)
from app.graphics.avoid import build_orthogonal_route
from app.graphics.polyline import (
    arrow_axis,
    label_anchor,
    point_at_fraction,
    polyline_length,
    project_onto_polyline,
    rounded_path,
    segments_to_svg_d,
    shorten_polyline,
    simplify_polyline,
)
from app.graphics.routing import endpoint_direction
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
    # 両端の合計が全長を超えるときは比を保って全長に収める（向きは反転しない）。
    assert shorten_polyline([(0.0, 0.0), (10.0, 0.0)], 8.0, 8.0) == [(5.0, 0.0), (5.0, 0.0)]


def test_shorten_leaves_degenerate_ends_alone() -> None:
    assert shorten_polyline([], 5.0, 5.0) == []
    assert shorten_polyline([(1.0, 2.0)], 5.0, 5.0) == [(1.0, 2.0)]
    assert shorten_polyline([(1.0, 1.0), (1.0, 1.0)], 5.0, 5.0) == [(1.0, 1.0), (1.0, 1.0)]
    points = [(0.0, 0.0), (0.0, 0.0), (10.0, 0.0), (10.0, 0.0)]
    assert shorten_polyline(points, 5.0, 5.0) == points
    assert shorten_polyline([(0.0, 0.0), (10.0, 0.0)], -1.0, 0.0) == [(0.0, 0.0), (10.0, 0.0)]


def test_shorten_amount_is_clamped_to_the_end_segment() -> None:
    assert shorten_polyline([(0.0, 0.0), (10.0, 0.0)], 0.0, 25.0)[-1] == (0.0, 0.0)
    elbow = [(0.0, 0.0), (50.0, 0.0), (50.0, 8.0)]
    # 角を越えて (50,-4) へ折り返さない。角丸も逆向きの円弧を作らない。
    assert shorten_polyline(elbow, 0.0, 12.0)[-1] == (50.0, 0.0)
    assert "C" not in [s[0] for s in rounded_path(shorten_polyline(elbow, 0.0, 12.0), 8.0)]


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


def test_bar_segment_is_perpendicular_and_set_back_from_the_tip() -> None:
    assert BAR_HALF_LENGTH_RATIO == 0.5
    plus, minus = bar_segment_ends((10.0, 20.0), (1.0, 0.0), 12.0, 0.0)
    assert plus == pytest.approx((5.2, 26.0))
    assert minus == pytest.approx((5.2, 14.0))
    plus, minus = bar_segment_ends((0.0, 0.0), (0.6, 0.8), 10.0, 0.0)
    assert plus == pytest.approx((-6.4, -0.2))
    assert minus == pytest.approx((1.6, -6.2))


def test_bar_setback_keeps_the_gap_for_thick_lines() -> None:
    # 棒の中心は 0.4 * size + 線幅だけ手前。同じ線幅の輪郭線（中心が tip）との隙間は
    # 線幅によらず 0.4 * size になる。
    for width in (0.0, 2.0, 6.0, 12.0):
        plus, minus = bar_segment_ends((100.0, 0.0), (1.0, 0.0), 12.0, width)
        assert plus[0] == minus[0] == pytest.approx(100.0 - 4.8 - width)
        bar_edge, outline_edge = plus[0] + width / 2.0, 100.0 - width / 2.0
        assert outline_edge - bar_edge == pytest.approx(4.8)
        assert shorten_amount("bar", 12.0, width) == pytest.approx(100.0 - plus[0])
    assert bar_setback(12.0, -3.0) == pytest.approx(4.8)


def test_bar_constants() -> None:
    assert SHORTEN["bar"] == BAR_SETBACK_RATIO == 0.4
    assert shorten_amount("bar", 30.0, 0.0) == 12.0
    assert shorten_amount("triangle", 30.0, 8.0) == 30.0  # 線幅を使うのは bar だけ
    assert arrow_visible("bar", 12.0)
    assert STROKED_HEADS == {"open", "bar"}


# -- arrow_axis ---------------------------------------------------------------


def test_simplify_drops_duplicates_and_straight_through_points() -> None:
    aligned = [(0.0, 5.0), (20.0, 5.0), (20.0, 5.0), (40.0, 5.0)]
    assert simplify_polyline(aligned) == [(0.0, 5.0), (40.0, 5.0)]
    elbow = [(0.0, 0.0), (50.0, 0.0), (50.0, 0.0), (50.0, 30.0)]
    assert simplify_polyline(elbow) == [(0.0, 0.0), (50.0, 0.0), (50.0, 30.0)]
    fold = [(0.0, 0.0), (50.0, 0.0), (20.0, 0.0)]  # 折り返しの頂点は残す
    assert simplify_polyline(fold) == fold
    assert simplify_polyline([(1.0, 1.0), (1.0, 1.0)]) == [(1.0, 1.0)]


@pytest.mark.parametrize("gap", [4.0, 10.0, 16.0, 40.0, 200.0])
@pytest.mark.parametrize("shapes", [("none", "bar"), ("triangle", "bar"), ("circle", "open")])
def test_aligned_orthogonal_axis_equals_straight(gap: float, shapes: tuple[str, str]) -> None:
    """整列した orthogonal（`[p1, 中点, 中点, p2]`）は straight と同じ軸・同じ矢じりになる。"""
    p1, p2 = (10.0, 50.0), (10.0 + gap, 50.0)
    straight = arrow_axis([p1, p2], *shapes, 24.0, 2.0)
    assert arrow_axis(build_orthogonal_route(p1, p2, []), *shapes, 24.0, 2.0) == straight


def test_axis_is_empty_when_the_heads_use_up_the_whole_line() -> None:
    axis, start, end = arrow_axis([(0.0, 0.0), (10.0, 0.0)], "none", "triangle", 12.0, 2.0)
    assert axis == [] and start is None and end == ((10.0, 0.0), (1.0, 0.0))
    axis, start, end = arrow_axis([(0.0, 0.0), (16.0, 0.0)], "bar", "bar", 24.0, 2.0)
    assert axis == [] and start is not None and end is not None
    # 角のある経路は端のセグメントが潰れても軸が残る。
    axis, _start, _end = arrow_axis(
        [(0.0, 0.0), (50.0, 0.0), (50.0, 8.0)], "none", "bar", 24.0, 2.0
    )
    assert axis == [(0.0, 0.0), (50.0, 0.0), (50.0, 0.0)]


def test_axis_of_a_zero_length_line_is_one_point_twice_without_heads() -> None:
    same = [(3.0, 4.0)] * 4
    assert arrow_axis(same, "triangle", "bar", 12.0, 2.0) == ([(3.0, 4.0), (3.0, 4.0)], None, None)
    assert arrow_axis([(3.0, 4.0)], "triangle", "bar", 12.0, 2.0) == ([(3.0, 4.0)], None, None)


def test_rounded_path_ignores_a_nan_radius() -> None:
    assert rounded_path(_CORNER, float("nan")) == rounded_path(_CORNER, 0.0)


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


# -- 経路上の位置（線のラベル） -------------------------------------------------

# 100 + 200 の L 字。頂点の割合 1/3 は 2 進で割り切れない。
_ELL = [(0.0, 0.0), (100.0, 0.0), (100.0, 200.0)]


def test_polyline_length_skips_nothing_and_handles_degenerate_input() -> None:
    assert polyline_length(_ELL) == 300.0
    assert polyline_length([(0.0, 0.0), (0.0, 0.0), (3.0, 4.0)]) == 5.0
    assert polyline_length([(1.0, 1.0)]) == 0.0
    assert polyline_length([]) == 0.0


def test_point_at_fraction_clamps_and_uses_the_segment_ending_at_a_vertex() -> None:
    assert point_at_fraction(_ELL, -1.0) == ((0.0, 0.0), (1.0, 0.0))
    assert point_at_fraction(_ELL, 0.0) == ((0.0, 0.0), (1.0, 0.0))
    assert point_at_fraction(_ELL, 2.0) == ((100.0, 200.0), (0.0, 1.0))
    point, direction = point_at_fraction(_ELL, 1.0 / 3.0)
    assert point == pytest.approx((100.0, 0.0)) and direction == (1.0, 0.0)
    point, direction = point_at_fraction(_ELL, 0.5)
    assert point == pytest.approx((100.0, 50.0)) and direction == (0.0, 1.0)


def test_point_at_fraction_skips_zero_length_segments() -> None:
    points = [(0.0, 0.0), (0.0, 0.0), (10.0, 0.0), (10.0, 0.0), (10.0, 10.0)]
    assert point_at_fraction(points, 0.0) == ((0.0, 0.0), (1.0, 0.0))
    assert point_at_fraction(points, 0.5) == ((10.0, 0.0), (1.0, 0.0))
    assert point_at_fraction(points, 0.75) == ((10.0, 5.0), (0.0, 1.0))


def test_point_at_fraction_without_length() -> None:
    assert point_at_fraction([(3.0, 4.0)], 0.7) == ((3.0, 4.0), (1.0, 0.0))
    assert point_at_fraction([(3.0, 4.0)] * 3, 0.7) == ((3.0, 4.0), (1.0, 0.0))
    assert point_at_fraction([], 0.7) == ((0.0, 0.0), (1.0, 0.0))


def test_label_anchor_adds_the_vector_regardless_of_the_path_direction() -> None:
    line = [(0.0, 0.0), (100.0, 0.0)]
    assert label_anchor(line, 0.5, (0.0, 0.0)) == (50.0, 0.0)
    assert label_anchor(line, 0.5, (3.0, -10.0)) == (53.0, -10.0)
    assert label_anchor(line[::-1], 0.5, (3.0, -10.0)) == (53.0, -10.0)
    assert label_anchor(_ELL, 0.5, [3.0, -10.0]) == pytest.approx((103.0, 40.0))


def test_label_anchor_never_returns_nan() -> None:
    line = [(0.0, 0.0), (100.0, 0.0)]
    nan, inf = float("nan"), float("inf")
    assert label_anchor(line, nan, (nan, inf)) == (0.0, 0.0)
    assert label_anchor(line, inf, (-inf, 5.0)) == (100.0, 5.0)


@pytest.mark.parametrize("gap", [40.0, 60.0, 63.0, 165.0])
@pytest.mark.parametrize("dy", [0.0, 1.0, -1.0, 6.0, 20.0])
@pytest.mark.parametrize("position", [0.2, 0.5, 0.8])
def test_label_moves_exactly_with_the_path_when_the_jog_changes(
    gap: float, dy: float, position: float
) -> None:
    def path(step: float) -> list[tuple[float, float]]:
        mid = 300.0 + gap / 2.0
        return [(300.0, 230.0), (mid, 230.0), (mid, 230.0 + step), (300.0 + gap, 230.0 + step)]

    offset = (4.0, -24.0)
    before, after = label_anchor(path(0.0), position, offset), label_anchor(
        path(dy), position, offset
    )
    moved = [b - a for a, b in zip(before, after, strict=True)]
    base = point_at_fraction(path(0.0), position)[0]
    now = point_at_fraction(path(dy), position)[0]
    assert moved == pytest.approx([b - a for a, b in zip(base, now, strict=True)], abs=1e-9)


@pytest.mark.parametrize(
    "path",
    [
        [(10.0, 20.0), (130.0, 110.0)],
        _ELL,
        [(0.0, 0.0), (0.0, 0.0), (80.0, 0.0), (80.0, 1.0), (160.0, 1.0), (160.0, 1.0)],
        [(0.0, 0.0), (100.0, 0.0), (0.0, 0.0)],
        [(3.0, 4.0), (3.0, 4.0)],
        [(3.0, 4.0)],
    ],
)
def test_projection_then_anchor_returns_the_point_itself(
    path: list[tuple[float, float]],
) -> None:
    rng = random.Random(1)
    targets = [(rng.uniform(-400, 500), rng.uniform(-400, 500)) for _ in range(500)]
    for p in targets + list(path):
        t, offset = project_onto_polyline(path, p)
        assert 0.0 <= t <= 1.0
        assert label_anchor(path, t, offset) == pytest.approx(p, abs=1e-9)


def test_projection_picks_the_nearest_point() -> None:
    assert project_onto_polyline(_ELL, (40.0, -30.0)) == (pytest.approx(40 / 300), (0.0, -30.0))
    t, offset = project_onto_polyline(_ELL, (130.0, 120.0))
    assert t == pytest.approx(220 / 300) and offset == pytest.approx((30.0, 0.0))
    # 端の先・角の外側は、端と頂点が最も近い点になる（ずれは 2 方向とも残る）。
    assert project_onto_polyline(_ELL, (-30.0, -5.0)) == (0.0, (-30.0, -5.0))
    t, offset = project_onto_polyline(_ELL, (110.0, -10.0))
    assert t == pytest.approx(1 / 3) and offset == pytest.approx((10.0, -10.0))


def test_projection_prefers_the_earlier_point_on_a_tie() -> None:
    hairpin = [(0.0, 0.0), (100.0, 0.0), (100.0, 20.0), (0.0, 20.0)]
    t, offset = project_onto_polyline(hairpin, (50.0, 10.0))
    assert t == pytest.approx(50 / 220) and offset == pytest.approx((0.0, 10.0))


def test_projection_without_length_or_points() -> None:
    assert project_onto_polyline([(3.0, 4.0)] * 2, (50.0, 50.0)) == (0.5, (47.0, 46.0))
    assert project_onto_polyline([(3.0, 4.0)], (3.0, 4.0)) == (0.5, (0.0, 0.0))
    assert project_onto_polyline([], (50.0, 50.0)) == (0.5, (0.0, 0.0))
