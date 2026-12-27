"""font_size の単位（text / ラベルは pt、math は px）と、楕円の中の文字の診断。"""

from __future__ import annotations

from typing import Any

import pytest

from app.agent import diagnose, schema
from app.agent.api import AgentAPI
from app.export.line_label import label_font
from app.graphics import diagnostics, legibility
from app.model.objects import OBJECT_REGISTRY, TextObject
from app.scene.items.text_item import font_for
from app.ui.main_window import MainWindow


@pytest.fixture
def api(qapp: Any) -> Any:
    import shiboken6

    w = MainWindow()
    yield AgentAPI(w)
    if shiboken6.isValid(w):
        w.close()


def test_text_font_px_matches_the_drawn_font(qapp: Any) -> None:
    """純関数の換算が、画面・SVG が使う `font_for` の px と一致する（丸めの規則を含む）。"""
    sizes = [0.5, 1.0, 1.122, 1.873, 18.373, *(i / 8 for i in range(8, 640))]
    for size in sizes:
        drawn = font_for(TextObject(id=1, font_size=size)).pixelSize()
        assert legibility.text_font_px(size) == drawn, size
        line = OBJECT_REGISTRY["line"](id=1, label="x", label_font_size=size)
        assert label_font(line).pixelSize() == drawn


@pytest.mark.parametrize("dpi", [96.0, 120.0, 144.0])
def test_font_size_for_px_round_trips(dpi: float) -> None:
    for px in range(2, 400):
        assert legibility.text_font_px(legibility.font_size_for_px(px, dpi), dpi) == px


def test_default_text_on_the_default_artboard_is_readable(api: AgentAPI) -> None:
    """既定（18pt・1920px = 170mm）は 24px = 6.02pt。math の 18 は 18px なので小さい。"""
    items = [
        {"type": "text", "x": 50, "y": 50, "text": "abc"},
        {"type": "line", "p1": [50, 300], "p2": [900, 300], "label": "abc"},
        {"type": "math", "x": 50, "y": 500, "latex": "x^2"},
    ]
    ids = [c["id"] for c in api.create_objects(items)["created"]]
    findings = api.critique(checks=["small_text"])["findings"]
    assert [f["id"] for f in findings] == [ids[2]]
    assert findings[0]["font_size_px"] == 18.0


@pytest.mark.parametrize(
    ("width_px", "width_mm"),
    [(1920, 170.0), (2008, 170.0), (1000, 1000 * 25.4 / 300), (3333, 90.0), (4000, 170.0)],
)
@pytest.mark.parametrize("size", [1, 8, 13.5, 17.6, 18, 18.4, 18.75, 19.4])
def test_one_small_text_fix_is_enough(
    api: AgentAPI, width_px: int, width_mm: float, size: float
) -> None:
    api.set_artboard(width_px=width_px, height_px=1000, width_mm=width_mm)
    api.create_objects(
        [
            {"type": "text", "x": 50, "y": 50, "text": "abc", "font_size": size},
            {
                "type": "line",
                "p1": [50, 500],
                "p2": [900, 500],
                "label": "abc",
                "label_font_size": size,
            },
            {"type": "math", "x": 50, "y": 700, "latex": "x^2", "font_size": size},
        ]
    )
    for finding in api.critique(checks=["small_text"])["findings"]:
        assert round(finding["effective_pt"], 1) < diagnostics.MIN_EFFECTIVE_PT
        api.update_objects(**finding["corrected_call"]["arguments"])
    assert api.critique(checks=["small_text"])["findings"] == []


def test_text_at_exactly_the_limit_is_not_reported(api: AgentAPI) -> None:
    """300dpi で px = 書き出し px のアートボードでは 25px がちょうど 6pt（計算上 5.9996pt）。"""
    api.set_artboard(width_px=2008, height_px=1000, width_mm=170.0)
    api.create_objects([{"type": "text", "x": 50, "y": 50, "text": "abc", "font_size": 18.75}])
    assert api.critique(checks=["small_text"])["findings"] == []


@pytest.mark.parametrize("name", ["text", "math"])
def test_the_unit_of_font_size_is_documented(name: str) -> None:
    note = schema.all_keys(name)["font_size"]["note"]
    assert "ポイント" in note and "math" in note
    assert "ポイント" in schema.all_keys("arrow")["label_font_size"]["note"]


# -- 楕円の中の文字 -----------------------------------------------------------


def _ellipse_and_text(api: AgentAPI, w: float, h: float, **text: Any) -> dict[str, Any]:
    box = {"x": 515, "y": 400, "width": w, "height": h}
    base = {"type": "text", "align": "center", "valign": "middle"}
    if text.get("type") == "math":
        base = {}
    api.create_objects([{"type": "ellipse", **box}, {**base, **box, **text}])
    return {"checks": ["text_overflow"]}


def test_a_plus_in_a_circle_of_the_same_box_is_not_reported(api: AgentAPI) -> None:
    query = _ellipse_and_text(api, 40, 40, text="+", font_size=20, bold=True)
    assert api.critique(**query)["findings"] == []


def test_a_background_counts_as_part_of_the_text(api: AgentAPI) -> None:
    """背景は箱全体を塗るので、箱の角が楕円から出ていれば報告する。"""
    query = _ellipse_and_text(api, 40, 40, text="+", font_size=20, background="#ffffff")
    assert [f["kind"] for f in api.critique(**query)["findings"]] == ["host_shape"]


@pytest.mark.parametrize(
    ("w", "h", "text", "tool"),
    [
        (200, 80, {"text": "Softmax", "align": "left"}, "update_objects"),
        (200, 80, {"text": "Softmax", "align": "right", "valign": "top"}, "update_objects"),
        (300, 120, {"text": "Softmax", "align": "right", "rotation": 30}, "update_objects"),
        (200, 120, {"text": "a", "background": "#ffffff"}, "update_objects"),
        (200, 200, {"text": "Softmax layer", "font_size": 40}, "update_objects"),
        (300, 140, {"text": "Feed\nForward", "font_size": 40}, "update_objects"),
        (200, 120, {"text": "a", "font_size": 40, "background": "#ffffff"}, "update_objects"),
    ],
)
def test_one_fix_puts_the_text_inside_the_ellipse(
    api: AgentAPI, w: float, h: float, text: dict[str, Any], tool: str
) -> None:
    query = _ellipse_and_text(api, w, h, **text)
    findings = api.critique(**query)["findings"]
    assert [f["kind"] for f in findings] == ["host_shape"]
    call = findings[0]["corrected_call"]
    assert call["tool"] == tool
    getattr(api, tool)(**call["arguments"])
    # 全検査で見る（案が overlap や clipped を新しく作らないこと）。
    assert api.critique()["findings"] == []


@pytest.mark.parametrize(
    "item",
    [
        {"type": "text", "text": "Multi-Head Attention", "font_size": 14, "align": "center"},
        {"type": "math", "latex": "x^2", "font_size": 24},
    ],
)
def test_no_fix_when_shrinking_would_make_the_text_unreadable(
    api: AgentAPI, item: dict[str, Any]
) -> None:
    """縮めると small_text になる大きさなら案を付けない（大小の案で往復しないように）。"""
    query = _ellipse_and_text(api, 100, 100, **item)
    findings = api.critique(**query)["findings"]
    assert findings and "corrected_call" not in findings[0]


def test_a_rotated_text_is_checked_around_its_box_center() -> None:
    def obj(i: int, kind: str, **kw: Any) -> diagnostics.ObjectSnapshot:
        base = {"name": "o", "rotation": 0.0, "opacity": 1.0, "visible": True, "z_index": i}
        return diagnostics.ObjectSnapshot(id=i, type=kind, **{**base, **kw})

    box = (0.0, 0.0, 200.0, 60.0)
    host = obj(1, "ellipse", box=box, rotation=90.0, fill="#ffffff")
    # 左寄せの文字。90 度回すと、箱の中心の上側（楕円の先端の近く）に来る。
    near = {"text": "ab", "text_layout_size": (40.0, 20.0), "rotation": 90.0}
    out = obj(2, "text", box=box, text_block=(0.0, 20.0, 40.0, 20.0), **near)
    inside = obj(3, "text", box=box, text_block=(80.0, 20.0, 40.0, 20.0), **near)
    # 箱の中心まわりに回せば内側、文字の矩形の中心まわりに回すと外側になる配置。
    off_center = obj(4, "text", box=box, text_block=(40.0, 20.0, 40.0, 20.0), **near)
    board = diagnostics.ArtboardSnapshot(1920.0, 1080.0, 170.0, 300, "#ffffff")
    snap = diagnostics.DocumentSnapshot(artboard=board, objects=(host, out, inside, off_center))
    found = diagnostics.analyze(snap, ("text_overflow",))
    assert [f["id"] for f in found] == [2]


@pytest.mark.parametrize(
    ("w", "h", "text", "kind"),
    [
        # 箱（= 楕円の外接矩形）にも入らないものは own_box が先に出る。
        (32, 32, {"text": "+", "font_size": 24, "bold": True}, "own_box"),
        (120, 50, {"text": "Scaled Dot-Product Attention over all positions"}, "own_box"),
        (260, 50, {"text": "Scaled Dot-Product Attention", "font_size": 14}, "host_shape"),
    ],
)
def test_text_that_really_sticks_out_of_an_ellipse_is_still_reported(
    api: AgentAPI, w: float, h: float, text: dict[str, Any], kind: str
) -> None:
    query = _ellipse_and_text(api, w, h, **text)
    assert [f["kind"] for f in api.critique(**query)["findings"]] == [kind]


def test_the_font_and_box_are_kept_when_only_the_box_is_too_big(api: AgentAPI) -> None:
    """背景つきでも、箱を縮めれば入る文字は font_size を変えない。"""
    query = _ellipse_and_text(api, 200, 120, text="a", font_size=40, background="#ffffff")
    call = api.critique(**query)["findings"][0]["corrected_call"]
    assert "font_size" not in call["arguments"]["items"][0]


def test_a_fix_for_a_right_aligned_label_at_the_artboard_edge(api: AgentAPI) -> None:
    """箱を平行移動すると clipped と往復していた配置。"""
    box = {"x": 0, "y": 400, "width": 300, "height": 120}
    text = {"type": "text", "text": "Softmax", "align": "right", "valign": "middle"}
    api.create_objects([{"type": "ellipse", **box}, {**text, **box}])
    (finding,) = api.critique()["findings"]
    api.update_objects(**finding["corrected_call"]["arguments"])
    assert api.critique()["findings"] == []


@pytest.mark.parametrize(
    ("w", "h", "rotation", "text", "clean"),
    [
        (186, 78, 30, {"text": "Multi-Head Attention", "font_size": 8}, False),
        (201, 119, 30, {"text": "Softmax", "font_size": 40}, True),
        (67, 32, 0, {"text": "埋め込み", "font_size": 18}, False),
    ],
)
def test_a_fix_in_a_rectangle_does_not_loop(
    api: AgentAPI, w: float, h: float, rotation: float, text: dict[str, Any], clean: bool
) -> None:
    box = {"x": 600, "y": 500, "width": w, "height": h}
    host = {"type": "rect", **box, "rotation": rotation}
    api.create_objects([host, {"type": "text", "x": 605, "y": 505, **text}])
    findings = api.critique()["findings"]
    for _ in range(3):
        for finding in findings:
            if "corrected_call" in finding:
                call = finding["corrected_call"]
                getattr(api, call["tool"])(**call["arguments"])
        findings = api.critique()["findings"]
    assert not any("corrected_call" in f for f in findings)
    if clean:
        assert findings == []


def test_the_text_bbox_in_a_rectangle_is_not_rounded(api: AgentAPI) -> None:
    host = {"type": "rect", "x": 600, "y": 500, "width": 120, "height": 60}
    text = {"type": "text", "text": "abc", "x": 605.123, "y": 505.456}
    api.create_objects([host, {**text, "width": 150.789, "height": 40.111}])
    (finding,) = api.critique(checks=["text_overflow"])["findings"]
    assert finding["kind"] == "host_shape"
    assert finding["text_bbox"] == [605.123, 505.456, 150.789, 40.111]


@pytest.mark.parametrize("shape", ["rect", "ellipse"])
def test_no_fix_that_would_leave_the_artboard(api: AgentAPI, shape: str) -> None:
    """ラベル先が紙の外へ出ているとき、中央へ移す案は clipped を作るので付けない。"""
    host = {"type": shape, "x": -150, "y": 400, "width": 200, "height": 100}
    api.create_objects([host, {"type": "text", "x": 5, "y": 395, "text": "abcd"}])
    findings = api.critique(checks=["text_overflow"])["findings"]
    assert findings and "corrected_call" not in findings[0]


# -- 実際に描かれる px で決まる境界 ---------------------------------------------


@pytest.mark.parametrize(("size", "reported"), [(41, True), (42, False)])
def test_the_large_text_contrast_limit_uses_the_drawn_px(
    api: AgentAPI, size: int, reported: bool
) -> None:
    """既定アートボードで 42pt は 56px = 14.06pt（必要比 3.0）。px = font_size なら 10.5pt。"""
    grey = "#888888"  # 白に対して 3.5
    api.create_objects(
        [
            {"type": "text", "x": 50, "y": 50, "text": "abc", "font_size": size, "color": grey},
            {
                "type": "line",
                "p1": [50, 500],
                "p2": [900, 500],
                "label": "abc",
                "label_font_size": size,
                "label_color": grey,
            },
        ]
    )
    findings = api.critique(checks=["low_contrast"])["findings"]
    assert len(findings) == (2 if reported else 0)


def test_a_label_is_scaled_by_the_ratio_of_drawn_px() -> None:
    """10pt は 13px、18.8pt は 25px。pt の比（1.88）ではなく px の比で箱を見積もる。"""
    label = diagnostics.ObjectSnapshot(
        id=1,
        type="line",
        name="l",
        box=(0.0, 0.0, 1.0, 1.0),
        rotation=0.0,
        opacity=1.0,
        visible=True,
        z_index=0,
        label="a",
        label_font_size=10.0,
    )
    assert diagnose._label_scale(label, 18.8, 96.0) == 25 / 13
