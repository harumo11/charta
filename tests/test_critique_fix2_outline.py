"""細い線・半透明の線が覆うだけの小さい図形は overlap にしない。"""

from __future__ import annotations

from typing import Any

import pytest

from .test_overlap_unfilled_shapes import _codes, _s


def _frame(**kw: Any):
    return _s(2, box=(200.0, 200.0, 400.0, 200.0), **{"stroke_width": 2.0, **kw})


@pytest.mark.parametrize(
    "box",
    [(190.0, 399.0, 420.0, 2.0), (230.0, 398.0, 2.0, 4.0), (230.0, 398.0, 4.0, 4.0)],
    ids=["axis", "tick", "dot"],
)
def test_thin_frame_over_rules_ticks_and_dots_is_silent(box) -> None:
    mark = _s(1, box=box, fill="#000000", stroke=None)
    assert _codes(mark, _frame()) == []


@pytest.mark.parametrize(
    "stroke_width,opacity,codes",
    [(7.0, 1.0, []), (8.0, 1.0, ["overlap"]), (10.0, 0.3, [])],
)
def test_width_floor_and_opacity(stroke_width, opacity, codes) -> None:
    marker = _s(1, box=(194.0, 294.0, 12.0, 12.0), fill="#0000ff", stroke=None)
    assert _codes(marker, _frame(stroke_width=stroke_width, opacity=opacity)) == codes
