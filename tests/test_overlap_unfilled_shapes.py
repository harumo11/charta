"""塗りなしの図形（rect / ellipse / curve で `fill=None`）の `overlap` 判定。

輪郭線しか描かない図形は、下にあるものを隠さない。`overlap` は描かれるものが実際に
損なわれるときだけ出す（`diagnostics.overlap_harms`）。黙る例には、同じ配置で塗りのある
図形なら報告される対を置き、黙る理由が別の免除（面積比・内包・ラベル）でないことを示す。
"""

from __future__ import annotations

import random
import time
from typing import Any

import pytest

from app.agent import diagnose
from app.agent.api import AgentAPI
from app.graphics import diagnostics as dx
from app.graphics.strokes import is_unfilled
from app.model.document import Document
from app.model.objects import DEFAULT_SHAPE_FILL, new_object
from app.scene.items.text_item import default_text_size, font_for
from app.ui.main_window import MainWindow

_STROKE = "#C77700"


def _s(oid: int, type_name: str = "rect", **kwargs: Any) -> dx.ObjectSnapshot:
    """塗りなし・線ありの図形、または text / image のスナップショット（z は id 順）。"""
    values: dict[str, Any] = {
        "id": oid,
        "type": type_name,
        "name": f"{type_name} {oid}",
        "box": (0.0, 0.0, 100.0, 100.0),
        "rotation": 0.0,
        "opacity": 1.0,
        "visible": True,
        "z_index": oid,
    }
    if type_name in ("rect", "ellipse", "curve"):
        values.update(stroke=_STROKE, stroke_width=2.0)
    if type_name == "text":
        values["text"] = "x"
    values.update(kwargs)
    return dx.ObjectSnapshot(**values)


def _find(*objects: dx.ObjectSnapshot, checks: tuple[str, ...] = ("overlap",)) -> list[dict]:
    snapshot = dx.DocumentSnapshot(
        artboard=dx.ArtboardSnapshot(
            width_px=1920.0,
            height_px=1080.0,
            width_mm=170.0,
            target_dpi=300,
            background="#ffffff",
        ),
        objects=objects,
    )
    return dx.analyze(snapshot, checks)


def _codes(*objects: dx.ObjectSnapshot, checks: tuple[str, ...] = ("overlap",)) -> list[str]:
    return [f["code"] for f in _find(*objects, checks=checks)]


# -- 図形どうし -----------------------------------------------------------


@pytest.mark.parametrize(
    "back",
    [
        {"type_name": "rect"},
        {"type_name": "rect", "fill": "#eeeeee"},
        {"type_name": "ellipse", "fill": "#eeeeee"},
        {"type_name": "image"},
    ],
)
def test_unfilled_front_hides_nothing(back: dict[str, Any]) -> None:
    under = _s(1, **back)
    box = (50.0, 50.0, 100.0, 100.0)
    assert _codes(under, _s(2, box=box)) == []
    assert _codes(under, _s(2, box=box, fill="#dddddd")) == ["overlap"]


@pytest.mark.parametrize(
    "front", [{"type_name": "rect", "fill": "#dddddd"}, {"type_name": "image"}]
)
def test_filled_front_over_an_outline_is_reported(front: dict[str, Any]) -> None:
    assert _codes(_s(1), _s(2, box=(50.0, 50.0, 100.0, 100.0), **front)) == ["overlap"]


@pytest.mark.parametrize("nothing", [{"stroke": None}, {"stroke_width": 0.0}])
def test_shape_that_draws_nothing_never_overlaps(nothing: dict[str, Any]) -> None:
    box = (50.0, 50.0, 100.0, 100.0)
    for other in (
        _s(2, box=box),
        _s(2, box=box, fill="#dddddd"),
        _s(2, "image", box=box),
        _s(2, "text", box=box),
    ):
        ghost = _s(1, **nothing)
        above = _s(3, box=ghost.box, **nothing)
        assert _codes(ghost, other) == []
        assert _codes(other, above) == []
        assert _codes(ghost, other, checks=("overlap", "invisible")) == ["invisible"]
    assert _codes(_s(1, fill="#eeeeee"), _s(2, box=box, fill="#dddddd")) == ["overlap"]


# -- 図形と文字 -----------------------------------------------------------


def test_outline_around_a_text_is_silent_but_through_it_is_reported() -> None:
    text = _s(1, "text", box=(100.0, 100.0, 80.0, 30.0))
    around = (50.0, 50.0, 200.0, 150.0)
    assert _codes(text, _s(2, box=around)) == []
    assert _codes(text, _s(2, box=around, fill="#dddddd")) == ["overlap"]
    [finding] = _find(text, _s(2, box=(140.0, 50.0, 200.0, 150.0)))
    assert finding["code"] == "overlap"
    assert finding["id"] == 1


def test_outline_in_the_empty_part_of_a_wide_text_box_is_silent() -> None:
    box = (0.0, 0.0, 300.0, 40.0)
    outline = _s(2, box=(200.0, -50.0, 200.0, 200.0))
    assert _codes(_s(1, "text", box=box, text_rect=(0.0, 0.0, 60.0, 40.0)), outline) == []
    assert _codes(_s(1, "text", box=box), outline) == ["overlap"]


def test_text_background_counts_only_when_the_text_is_in_front() -> None:
    values = {
        "box": (0.0, 0.0, 300.0, 40.0),
        "text_rect": (0.0, 0.0, 60.0, 40.0),
        "background": "#ffffff",
    }
    outline_box = (200.0, -50.0, 200.0, 200.0)
    assert _codes(_s(1, box=outline_box), _s(2, "text", **values)) == ["overlap"]
    assert _codes(_s(1, "text", **values), _s(2, box=outline_box)) == []
    assert _codes(_s(1, "text", **values), _s(2, box=outline_box, fill="#dddddd")) == ["overlap"]


@pytest.mark.parametrize(
    "shape", [{"type_name": "ellipse"}, {"type_name": "rect", "corner_radius": 80.0}]
)
def test_text_in_the_bbox_corner_outside_the_curve_is_silent(shape: dict[str, Any]) -> None:
    text = _s(1, "text", box=(2.0, 2.0, 20.0, 14.0))
    box = (0.0, 0.0, 200.0, 200.0)
    assert _codes(text, _s(2, box=box, **shape)) == []
    assert _codes(text, _s(2, box=box, fill="#dddddd", **shape)) == ["overlap"]


def test_rotated_outline_is_judged_where_it_is_drawn() -> None:
    # 回転後は x 180..220、y 20..220 を占める。
    values = {"box": (100.0, 100.0, 200.0, 40.0), "rotation": 90.0}
    struck = _s(1, "text", box=(205.0, 40.0, 40.0, 20.0))
    inside = _s(1, "text", box=(190.0, 80.0, 20.0, 20.0))
    assert _codes(struck, _s(2, **values)) == ["overlap"]
    assert _codes(inside, _s(2, **values)) == []
    assert _codes(inside, _s(2, fill="#dddddd", **values)) == ["overlap"]


def test_rotated_text_is_judged_where_it_is_drawn() -> None:
    # 回転後の文字は x 140..160、y 60..160 を占める。
    text = _s(1, "text", box=(100.0, 100.0, 100.0, 20.0), rotation=90.0)
    around = (120.0, 40.0, 100.0, 140.0)  # 回転前の文字なら左辺 x=120 が横切る
    assert _codes(text, _s(2, box=around)) == []
    assert _codes(text, _s(2, box=around, fill="#dddddd")) == ["overlap"]
    assert _codes(text, _s(2, box=(155.0, 0.0, 100.0, 300.0))) == ["overlap"]


def test_thin_stroke_on_the_glyph_edge_is_within_tolerance() -> None:
    text = _s(1, "text", box=(80.0, 50.0, 100.0, 20.0), text_rect=(100.0, 50.0, 60.0, 20.0))
    box = (0.0, 0.0, 100.0, 200.0)  # 右辺が文字の矩形の左辺に一致する
    assert _codes(text, _s(2, box=box, stroke_width=2.0)) == []
    assert _codes(text, _s(2, box=box, stroke_width=12.0)) == ["overlap"]


# -- occluded は変えない --------------------------------------------------


def test_occluded_is_unchanged_for_unfilled_shapes() -> None:
    big = (0.0, 0.0, 200.0, 200.0)
    small = (50.0, 50.0, 50.0, 50.0)
    checks = ("overlap", "occluded")
    under = _s(1, box=small, fill="#eeeeee")
    assert _codes(under, _s(2, box=big), checks=checks) == []
    assert _codes(_s(1, box=small), _s(2, box=big, fill="#dddddd"), checks=checks) == ["occluded"]


# -- 単一の真実源・性質 ----------------------------------------------------


@pytest.mark.parametrize("fill,expected", [(None, True), ("#ffffff", False)])
def test_is_unfilled_agrees_between_model_and_snapshot(fill: str | None, expected: bool) -> None:
    assert is_unfilled(new_object("rect", 1, fill=fill)) is expected
    assert is_unfilled(_s(1, fill=fill)) is expected


def test_overlap_harms_properties_on_random_pairs() -> None:
    rng = random.Random(0)

    def make(oid: int) -> dx.ObjectSnapshot:
        type_name = rng.choice(["rect", "ellipse", "image", "text"])
        values: dict[str, Any] = {
            "box": (rng.uniform(0, 200), rng.uniform(0, 200), rng.uniform(10, 200), 60.0),
            "rotation": rng.choice([0.0, 30.0]),
        }
        if type_name in ("rect", "ellipse"):
            values["fill"] = rng.choice([None, "#dddddd"])
            values["stroke"] = rng.choice([None, _STROKE])
            values["stroke_width"] = rng.choice([2.0, 2.0, 40.0, 80.0])
        return _s(oid, type_name, **values)

    hiding = 0
    for _ in range(600):
        back, front = make(1), make(2)
        if not (is_unfilled(front) or is_unfilled(back)):
            assert dx.overlap_harms(front, back)
        if is_unfilled(front) and back.type != "text":
            # 手前の輪郭線は、太くて奥の塗りを半分以上覆うときだけ害になる。
            if dx.overlap_harms(front, back):
                hiding += 1
                assert not is_unfilled(back)
                assert front.stroke_width >= 0.5 * min(back.box[2], back.box[3])
                assert dx.hidden_share(front, back) >= 0.5
    assert hiding > 0


# -- 実際の Document ------------------------------------------------------


def _figure(document: Document) -> None:
    """塗りなしの枠の行列 2 つと文字、最後に行と列の強調枠を重ねた図。"""
    next_id = 1

    def add(type_name: str, **values: Any) -> None:
        nonlocal next_id
        document.objects.append(new_object(type_name, next_id, **values))
        next_id += 1

    for left in (200.0, 700.0):
        add("rect", x=left, y=200.0, width=360.0, height=240.0, fill=None, stroke="#000000")
        for row in range(3):
            for column in range(3):
                cell = new_object("text", 0, text="0.30", font_size=24.0, color="#000000")
                width, height = default_text_size(cell.text, font_for(cell))
                add(
                    "text",
                    text=cell.text,
                    font_size=24.0,
                    color="#000000",
                    x=left + 60.0 + 120.0 * column - width / 2.0,
                    y=240.0 + 80.0 * row - height / 2.0,
                    width=width,
                    height=height,
                )
    amber = {"fill": None, "stroke": _STROKE, "stroke_width": 3.0}
    add("rect", x=190.0, y=280.0, width=380.0, height=80.0, **amber)
    add("rect", x=820.0, y=190.0, width=120.0, height=260.0, **amber)


def test_highlight_outlines_over_matrix_frames_are_clean(qapp: Any) -> None:
    document = Document()
    _figure(document)
    diagnose.invalidate_cache()
    assert diagnose.collect(document) == []


def test_overlap_only_run_agrees_with_the_full_run(qapp: Any) -> None:
    """`checks=["overlap"]` だけでも字面を採寸する（箱で代用すると結果が食い違う）。"""
    document = Document()
    document.objects.append(
        new_object("text", 1, x=100.0, y=100.0, width=400.0, height=40.0, text="ab")
    )
    document.objects.append(
        new_object(
            "rect", 2, x=350.0, y=60.0, width=300.0, height=120.0, fill=None, stroke="#000000"
        )
    )
    diagnose.invalidate_cache()
    full = [f for f in diagnose.collect(document) if f["code"] == "overlap"]
    diagnose.invalidate_cache()
    assert diagnose.collect(document, ("overlap",)) == full == []


# -- API（同期と非同期） ---------------------------------------------------


@pytest.fixture
def window(qapp: Any) -> Any:
    import shiboken6

    w = MainWindow()
    w.resize(900, 700)
    w.show()
    yield w
    if shiboken6.isValid(w):
        w.close()


def test_sync_and_async_critique_agree(window: Any, qapp: Any) -> None:
    api = AgentAPI(window)
    figure = Document()
    _figure(figure)
    keys = ("type", "x", "y", "width", "height", "fill", "stroke", "stroke_width")
    items = []
    for obj in figure.objects:
        item = {k: getattr(obj, k) for k in keys if hasattr(obj, k)}
        if obj.type == "text":
            item.update(text=obj.text, font_size=obj.font_size, color=obj.color)
        items.append(item)
    items += [
        # 文字の上を線が通る枠と、塗りのある箱どうしの衝突。
        {"type": "text", "x": 200, "y": 600, "text": "struck label", "font_size": 24},
        {"type": "rect", "x": 240, "y": 570, "width": 200, "height": 100, "fill": None,
         "stroke": _STROKE},  # fmt: skip
        {"type": "rect", "x": 700, "y": 600, "width": 200, "height": 100,
         "fill": DEFAULT_SHAPE_FILL},  # fmt: skip
        {"type": "rect", "x": 800, "y": 650, "width": 200, "height": 100,
         "fill": DEFAULT_SHAPE_FILL},  # fmt: skip
    ]
    api.create_objects(items)

    diagnose.invalidate_cache()
    sync = api.critique()["findings"]
    assert [f["code"] for f in sync] == ["overlap", "overlap"]
    assert all("corrected_call" in f for f in sync)

    diagnose.invalidate_cache()
    job = api.critique(async_=True)["job"]
    deadline = time.time() + 10.0
    while job["state"] == "running" and time.time() < deadline:
        qapp.processEvents()
        time.sleep(0.01)
        job = api.get_job(job["job_id"])
    assert job["state"] == "done", job
    assert job["result"]["findings"] == sync
