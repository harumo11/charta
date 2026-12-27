"""critique: 線のラベルに他の線・他のラベルが掛かっていることの所見と、その修正案。"""

from __future__ import annotations

from typing import Any

import pytest

from app.agent import diagnose
from app.agent.api import AgentAPI
from app.export.line_label import label_path, model_label_box
from app.graphics import diagnostics
from app.model.document import Artboard, Document
from app.model.objects import new_object
from app.ui.main_window import MainWindow

pytestmark = pytest.mark.usefixtures("qapp")  # 文字の採寸に QGuiApplication が要る


def _add(doc: Document, type_name: str, **kw: Any) -> Any:
    obj = new_object(type_name, doc.new_id(), **kw)
    doc.objects.append(obj)
    return obj


def _labeled(doc: Document, y: float = 500.0, **kw: Any) -> Any:
    """y の高さの水平な線。ラベルの中心は (550, y)。"""
    values: dict[str, Any] = {"label": "abcdef", "label_font_size": 30, **kw}
    return _add(doc, "line", p1=[200, y], p2=[900, y], **values)


def _vertical(doc: Document, x: float = 550.0, **kw: Any) -> Any:
    return _add(doc, "line", p1=[x, 300], p2=[x, 700], **kw)


def _findings(doc: Document) -> list[dict[str, Any]]:
    """他の線・他のラベルへの重なりの所見。"""
    diagnose.invalidate_cache()
    return [f for f in diagnose.collect(doc, ("overlap",)) if "other_part" in f]


def _summary(doc: Document) -> list[tuple[Any, ...]]:
    return [(f["id"], f["other_id"], f["other_part"], f.get("relation")) for f in _findings(doc)]


# -- 線 × ラベル ---------------------------------------------------------------


def test_a_line_in_front_strikes_through_the_label() -> None:
    doc = Document()
    a = _labeled(doc)
    b = _vertical(doc)
    assert _summary(doc) == [(a.id, b.id, "line", "struck")]
    finding = _findings(doc)[0]
    assert (finding["code"], finding["part"]) == ("overlap", "label")
    assert f"{a.id} (line) のラベル" in finding["message"]
    assert f"{b.id} (line) の線" in finding["message"]
    assert diagnose.collect(doc, ("overlap",), ids=(b.id,)) == [finding]


def test_a_line_behind_an_opaque_label_is_covered() -> None:
    doc = Document()
    b = _vertical(doc)
    a = _labeled(doc)
    assert _summary(doc) == [(a.id, b.id, "line", "covers")]
    assert "隠しています" in _findings(doc)[0]["message"]


@pytest.mark.parametrize("extra", [{"label_background": None}, {"opacity": 0.5}])
def test_a_line_behind_a_see_through_label_strikes_through_it(extra: dict[str, Any]) -> None:
    doc = Document()
    b = _vertical(doc)
    a = _labeled(doc, **extra)
    assert _summary(doc) == [(a.id, b.id, "line", "struck")]


@pytest.mark.parametrize("behind, expected", [(True, []), (False, ["struck"])])
def test_the_return_line_on_the_same_route(behind: bool, expected: list[str]) -> None:
    """往復の線は、下に隠れるだけなら黙る。手前にあれば文字を横切る。"""
    doc = Document()
    back = {"p1": [900, 500], "p2": [200, 500]}
    if behind:
        _add(doc, "arrow", **back)
    _labeled(doc)
    if not behind:
        _add(doc, "arrow", **back)
    assert [f["relation"] for f in _findings(doc)] == expected


@pytest.mark.parametrize("gap, expected", [(0.8, []), (4.0, ["covers"])])
def test_the_same_route_tolerance(gap: float, expected: list[str]) -> None:
    doc = Document()
    _add(doc, "line", p1=[200, 500 + gap], p2=[900, 500 + gap])
    _labeled(doc)
    assert [f["relation"] for f in _findings(doc)] == expected


@pytest.mark.parametrize("depth, expected", [(0.5, 0), (1.6, 1)])
def test_a_line_that_only_touches_the_edge_is_ignored(depth: float, expected: int) -> None:
    doc = Document()
    a = _labeled(doc)
    top = model_label_box(doc, a)[1]
    b = _add(doc, "line", p1=[550, 300], p2=[550, 400])
    b.p2 = [550, top - b.stroke_width / 2.0 + depth]
    assert len(_findings(doc)) == expected


@pytest.mark.parametrize("extra", [{"visible": False}, {"stroke_width": 0}, {"opacity": 0.0}])
def test_lines_that_are_not_drawn_are_ignored(extra: dict[str, Any]) -> None:
    doc = Document()
    _labeled(doc)
    _vertical(doc, **extra)
    assert _findings(doc) == []


def test_the_own_line_and_other_kinds_of_outlines_are_ignored() -> None:
    doc = Document()
    _labeled(doc)
    _add(doc, "freehand", x=540, y=400, width=20, height=200, points=[[0.5, 0.0], [0.5, 1.0]])
    _add(doc, "rect", x=550, y=300, width=300, height=400, fill=None, stroke="#000000")
    assert _findings(doc) == []


def test_the_same_group_is_not_exempt_and_a_pair_is_reported_once() -> None:
    doc = Document()
    a = _labeled(doc, group_id=1)
    elbow = _add(doc, "connector", source_point=[450, 500], target_point=[650, 512], group_id=1)
    assert [(f["id"], f["other_id"]) for f in _findings(doc)] == [(a.id, elbow.id)]


# -- ラベル × ラベル -----------------------------------------------------------


@pytest.mark.parametrize("front_text", ["abcdef", "a"])  # 部分的な重なりと内包
def test_overlapping_labels_are_reported_once_on_the_back_one(front_text: str) -> None:
    doc = Document()
    back = _labeled(doc, y=200.0, label_offset=[0, 300])
    front = _labeled(doc, y=800.0, label=front_text, label_offset=[0, -300])
    assert _summary(doc) == [(back.id, front.id, "label", None)]
    finding = _findings(doc)[0]
    assert finding["ratio"] == 1.0 and finding["area"] > 0.0
    assert f"{front.id} (line) のラベルと重なっています" in finding["message"]


def test_labels_side_by_side_are_silent() -> None:
    doc = Document()
    a = _labeled(doc, y=200.0, label_offset=[0, 300])
    width = model_label_box(doc, a)[2]
    _labeled(doc, y=800.0, label_offset=[width, -300])
    assert _findings(doc) == []


# -- 既存の所見は変わらない ----------------------------------------------------


def test_the_label_over_shape_finding_keeps_its_keys() -> None:
    doc = Document()
    _add(doc, "rect", x=540, y=450, width=200, height=100)
    _labeled(doc)
    diagnose.invalidate_cache()
    findings = [f for f in diagnose.collect(doc, ("overlap",)) if f.get("part") == "label"]
    assert len(findings) == 1
    assert set(findings[0]) == {
        "code",
        "id",
        "severity",
        "message",
        "part",
        "other_id",
        "ratio",
        "area",
    }


def test_a_diagram_without_labels_reports_nothing() -> None:
    doc = Document()
    _add(doc, "line", p1=[200, 500], p2=[900, 500])
    _vertical(doc)
    diagnose.invalidate_cache()
    assert diagnose.collect(doc, None) == []


# -- 修正案 -------------------------------------------------------------------


def _suggestions(doc: Document) -> list[dict[str, Any]]:
    diagnose.invalidate_cache()
    findings, snapshot = diagnose.collect_detailed(doc, ("overlap",))
    return [f for f in diagnose.with_suggestions(findings, snapshot) if "other_part" in f]


@pytest.fixture
def window(qapp: Any) -> Any:
    import shiboken6

    w = MainWindow()
    w.resize(900, 700)
    w.show()
    yield w
    if shiboken6.isValid(w):
        w.close()


@pytest.mark.parametrize("font_size", [13.5, 30])  # 13.5 は拡大の案（small_text）と同時に出る
@pytest.mark.parametrize("background", ["#FFFFFF", None])
def test_sending_the_corrected_calls_converges(
    window: Any, font_size: float, background: str | None
) -> None:
    api = AgentAPI(window)
    label = {"label_font_size": font_size, "label_background": background}
    api.create_objects(
        [
            {"type": "line", "p1": [200, 500], "p2": [900, 500], "label": "abcdef", **label},
            {"type": "line", "p1": [550, 300], "p2": [550, 700]},
            {
                "type": "line",
                "p1": [200, 200],
                "p2": [900, 200],
                "label": "second",
                "label_offset": [60, 300],
                **label,
            },
        ]
    )
    findings = api.critique()["findings"]
    crossing = [f for f in findings if "other_part" in f]
    assert {f["other_part"] for f in crossing} == {"line", "label"}
    assert all("corrected_call" in f for f in crossing)
    for finding in findings:
        if "corrected_call" in finding:
            assert finding["corrected_call"]["tool"] == "update_objects"
            api.update_objects(**finding["corrected_call"]["arguments"])
    assert api.critique()["findings"] == []


@pytest.mark.parametrize("front", [False, True])
def test_a_see_through_label_is_not_moved_onto_a_shape(front: bool) -> None:
    """背景の無いラベルが図形に掛かっても所見にならないので、移し先で避ける。"""

    def suggested_box(doc: Document, label: Any) -> tuple[float, ...]:
        item = _suggestions(doc)[0]["corrected_call"]["arguments"]["items"][0]
        label.label_position, label.label_offset = item["label_position"], item["label_offset"]
        box = model_label_box(doc, label)
        label.label_position, label.label_offset = 0.5, [0.0, 0.0]
        return box

    doc = Document()
    label = _labeled(doc, label_background=None)
    _vertical(doc)
    x, y, w, h = suggested_box(doc, label)
    # 図形が無いときの移し先の右半分に、はみ出す形で図形を置く。
    rx, ry, rw, rh = x + w / 2.0, y - 20.0, w, h + 40.0
    # 手前に置くときは半透明にする（不透明だと線が隠れ、所見そのものが出ない）。
    _add(doc, "rect", x=rx, y=ry, width=rw, height=rh, opacity=0.9 if front else 1.0)
    if not front:
        doc.objects.insert(0, doc.objects.pop())
    bx, by, bw, bh = suggested_box(doc, label)
    assert min(bx + bw, rx + rw) - max(bx, rx) <= 1.0 or min(by + bh, ry + rh) - max(by, ry) <= 1.0


@pytest.mark.parametrize("background", ["#FFFFFF", None])
def test_no_suggestion_when_every_position_is_crossed(background: str | None) -> None:
    doc = Document(artboard=Artboard(width_px=600, height_px=300))
    _add(
        doc,
        "line",
        p1=[20, 150],
        p2=[580, 150],
        label="abcdef",
        label_font_size=30,
        label_background=background,
    )
    for y in range(5, 300, 15):
        _add(doc, "line", p1=[0, y], p2=[600, y])
    crossing = _suggestions(doc)
    assert crossing
    assert all("corrected_call" not in f for f in crossing)


def test_a_text_that_cannot_be_enlarged_is_still_moved_at_its_current_size() -> None:
    """大きくした文字の置き場が無ければ small_text は案なしで、重なりはいまの寸法で直す。"""
    doc = Document(artboard=Artboard(width_px=600, height_px=300))
    doc.artboard.physical.width_mm = 37.5  # 18pt（24px）の文字は出力で 6pt に満たない
    label = _add(doc, "line", p1=[0, 150], p2=[600, 150], label="abcdefgh", label_font_size=18)
    width = model_label_box(doc, label)[2]
    pitch = width + 20.0  # いまの箱は入り、拡大後の箱は入らない
    x = 300.0 - 3 * pitch
    while x < 600.0:
        _add(doc, "line", p1=[x, 0], p2=[x, 300])
        x += pitch

    diagnose.invalidate_cache()
    findings, snapshot = diagnose.collect_detailed(doc, ("overlap", "small_text"))
    enriched = diagnose.with_suggestions(findings, snapshot)
    small = [f for f in enriched if f["code"] == "small_text"]
    crossing = [f for f in enriched if "other_part" in f]
    assert small and all("corrected_call" not in f for f in small)
    assert crossing and all("corrected_call" in f for f in crossing)
    _apply_first(label, crossing)
    assert _findings(doc) == []


def _apply_first(label: Any, findings: list[dict[str, Any]]) -> None:
    item = findings[0]["corrected_call"]["arguments"]["items"][0]
    assert item["id"] == label.id
    for key, value in item.items():
        if key != "id":
            setattr(label, key, value)


def test_a_labelled_line_of_zero_width_still_reports_its_label() -> None:
    doc = Document()
    a = _labeled(doc, y=200.0, label_offset=[0, 300], stroke_width=0)
    assert _findings(doc) == []
    b = _labeled(doc, y=800.0, label_offset=[0, -300], stroke_width=0)
    assert _summary(doc) == [(a.id, b.id, "label", None)]
    c = _vertical(doc)
    assert (a.id, c.id, "line", "struck") in _summary(doc)


def test_render_warnings_carry_the_finding_without_a_corrected_call(window: Any) -> None:
    api = AgentAPI(window)
    api.create_objects(
        [
            {"type": "line", "p1": [200, 500], "p2": [900, 500], "label": "abcdef"},
            {"type": "line", "p1": [550, 300], "p2": [550, 700]},
        ]
    )
    warnings = api.render(include=["warnings"])["warnings"]
    crossing = [w for w in warnings if "other_part" in w]
    assert crossing and all("corrected_call" not in w for w in crossing)


def test_two_labels_moved_by_one_critique_do_not_take_the_same_place(window: Any) -> None:
    api = AgentAPI(window)
    label = {"label": "abcdef", "label_font_size": 30}
    api.create_objects(
        [
            {"type": "line", "p1": [200, 500], "p2": [900, 500], **label},
            {"type": "line", "p1": [200, 501], "p2": [900, 501], **label},
            {"type": "line", "p1": [550, 300], "p2": [550, 700]},
        ]
    )
    findings = api.critique(checks=["overlap"])["findings"]
    calls = [f["corrected_call"] for f in findings if "corrected_call" in f]
    moved = {c["arguments"]["items"][0]["id"] for c in calls}
    assert len(moved) == 2
    for call in calls:
        api.update_objects(**call["arguments"])
    assert api.critique(checks=["overlap"])["findings"] == []


# -- 縁をかすめる線 ------------------------------------------------------------


@pytest.mark.parametrize("side", ["top", "bottom", "left", "right"])
@pytest.mark.parametrize("depth, expected", [(0.0, 0), (0.9, 0), (1.0, 0), (1.2, 1)])
def test_a_parallel_line_must_reach_into_the_label(side: str, depth: float, expected: int) -> None:
    """箱の縁に沿う線は、縁に沿った長さではなく、入った深さで判定する。"""
    doc = Document()
    a = _labeled(doc)
    x, y, w, h = model_label_box(doc, a)
    b = _add(doc, "line", p1=[0, 0], p2=[1, 1], stroke_width=3)
    reach = b.stroke_width / 2.0 - depth  # 箱の縁から線の中心まで
    at = {"top": y - reach, "bottom": y + h + reach, "left": x - reach, "right": x + w + reach}
    if side in ("top", "bottom"):
        b.p1, b.p2 = [0, at[side]], [1200, at[side]]
    else:
        b.p1, b.p2 = [at[side], 0], [at[side], 1000]
    assert len(_findings(doc)) == expected


# -- 見た目が変わらない線は出さない ----------------------------------------------


@pytest.mark.parametrize(
    "extra, expected",
    [
        ({}, []),
        ({"fill": None, "stroke": "#000000"}, ["covers"]),
        ({"type": "ellipse"}, ["covers"]),
        ({"rotation": 10}, ["covers"]),
        ({"opacity": 0.5}, ["covers"]),
        ({"width": 70}, ["covers"]),  # 箱の中の線を覆いきらない
    ],
)
def test_a_line_hidden_under_a_shape_is_not_reported(
    extra: dict[str, Any], expected: list[str]
) -> None:
    doc = Document()
    _vertical(doc)
    values = {"x": 400.0, "y": 400.0, "width": 300.0, "height": 200.0, **extra}
    _add(doc, values.pop("type", "rect"), **values)
    _labeled(doc)
    assert [f["relation"] for f in _findings(doc)] == expected


def test_a_shape_under_the_line_does_not_hide_it() -> None:
    doc = Document()
    _add(doc, "rect", x=400, y=400, width=300, height=200)
    _vertical(doc)
    _labeled(doc)
    assert [f["relation"] for f in _findings(doc)] == ["covers"]


def test_a_shape_over_the_label_hides_the_line_that_strikes_it() -> None:
    doc = Document()
    _labeled(doc)
    _vertical(doc)
    _add(doc, "rect", x=400, y=400, width=300, height=200)
    assert _findings(doc) == []


def test_images_and_round_corners_do_not_count_as_hiding() -> None:
    values: dict[str, Any] = {
        "id": 1,
        "name": "",
        "box": (0.0, 0.0, 100.0, 100.0),
        "rotation": 0.0,
        "opacity": 1.0,
        "visible": True,
        "z_index": 1,
        "fill": "#FFFFFF",
    }
    snap = diagnostics.ObjectSnapshot
    assert snap(type="image", **values).hiding_box is None
    x, y, w, h = snap(type="rect", corner_radius=20.0, **values).hiding_box
    assert x == y > 5.0 and w == h < 90.0


@pytest.mark.parametrize("extra", [{"label_background": None}, {"opacity": 0.5}])
def test_a_line_in_front_on_the_same_route_is_silent_for_a_see_through_label(
    extra: dict[str, Any],
) -> None:
    doc = Document()
    _labeled(doc, **extra)
    _add(doc, "arrow", p1=[900, 500], p2=[200, 500])
    assert _findings(doc) == []


@pytest.mark.parametrize("extra", [{"visible": False}, {"opacity": 0.0}])
def test_the_label_of_a_line_that_is_not_drawn_is_ignored(extra: dict[str, Any]) -> None:
    doc = Document()
    _labeled(doc, **extra)
    _vertical(doc)
    assert _findings(doc) == []


def test_a_line_slightly_off_the_own_route_is_covered() -> None:
    doc = Document()
    _add(doc, "line", p1=[200, 501.7], p2=[900, 501.7])
    _labeled(doc)
    assert [f["relation"] for f in _findings(doc)] == ["covers"]


def test_a_line_that_leaves_the_own_route_inside_the_label_is_covered() -> None:
    """途中まで同じ経路でも、箱の中で 10px ほど離れれば隠していると言う。"""
    doc = Document()
    b = _add(
        doc,
        "connector",
        source_point=[200, 500],
        target_point=[980, 700],  # 中点 x = 590（箱の中）で下へ折れる
        routing="orthogonal",
    )
    a = _labeled(doc)
    height = model_label_box(doc, a)[3]
    a.label_offset = [0.0, 10.0 - height / 2.0]  # 箱の下端は線の 10px 下
    assert [(f["other_id"], f["relation"]) for f in _findings(doc)] == [(b.id, "covers")]


def test_the_same_route_is_measured_with_the_whole_box() -> None:
    """同じ経路かどうかは、許容量で縮めていない箱の中の全区間で決める。"""
    doc = Document()
    a = _labeled(doc)
    height = model_label_box(doc, a)[3]
    a.label_offset = [0.0, height / 2.0 - 1.1]  # 箱の上端は線の 1.1px 上
    a.label_position = 0.5
    line = _add(
        doc,
        "connector",
        source_point=[200, 500],
        target_point=[800, 498],  # x = 500 で 2px 上へずれ、箱の上の縁に沿って走る
        routing="orthogonal",
    )
    doc.objects.reverse()
    assert [(f["other_id"], f["relation"]) for f in _findings(doc)] == [(line.id, "covers")]


def test_enlarging_a_see_through_label_avoids_a_neighbouring_line() -> None:
    doc = Document()
    doc.artboard.physical.width_mm = 100.0  # 18pt（24px）の文字は出力で 6pt に満たない
    a = _labeled(doc, label_font_size=18, label_background=None)
    _x, y, _w, h = model_label_box(doc, a)
    _add(doc, "line", p1=[200, y - 4.0], p2=[900, y - 4.0])
    diagnose.invalidate_cache()
    findings, snapshot = diagnose.collect_detailed(doc, ("overlap", "small_text"))
    assert [f["code"] for f in findings] == ["small_text"]
    item = diagnose.with_suggestions(findings, snapshot)[0]["corrected_call"]["arguments"]["items"]
    for key, value in item[0].items():
        if key != "id":
            setattr(a, key, value)
    assert model_label_box(doc, a)[3] > h
    assert _findings(doc) == []


# -- 移し先 -------------------------------------------------------------------


@pytest.mark.parametrize(
    "kind, expected",
    [
        ("panel", True),
        ("curve", True),
        ("front", False),
        ("faint front", False),
        ("front curve", False),
        ("front image", False),
        ("text", False),
        ("beside", False),
    ],
)
def test_where_a_label_may_be_moved_inside_a_shape(kind: str, expected: bool) -> None:
    """内側へ移してよいのは、自分の線が通る、手前でも文字でもない図形だけ。

    自分の線の近くを丸ごと 1 つの図形で覆い、移し先が出るかを見る。
    """
    doc = Document()
    area = {"x": 0.0, "y": 0.0, "width": 1200.0, "height": 1000.0}
    curve = {
        "points": [[0.0, 0.0], [1.0, 0.0], [1.0, 1.0], [0.0, 1.0]],
        "closed": True,
        "tension": 0.0,
        "fill": "#88AADD",
    }
    if kind == "panel":
        _add(doc, "rect", **area)
    elif kind == "curve":
        _add(doc, "curve", **curve, **area)
    elif kind == "text":
        _add(doc, "text", text="paragraph", **area)
    elif kind == "beside":
        _add(doc, "rect", x=0.0, y=0.0, width=1200.0, height=496.0)
        _add(doc, "rect", x=0.0, y=504.0, width=1200.0, height=496.0)
    label = _labeled(doc)
    if kind == "front":
        _add(doc, "rect", **area)
    elif kind == "faint front":
        _add(doc, "rect", opacity=0.9, **area)
    elif kind == "front curve":
        _add(doc, "curve", **curve, **area)
    elif kind == "front image":
        _add(doc, "image", src="assets/none.png", **area)
    _vertical(doc)
    calls = [f for f in _suggestions(doc) if "corrected_call" in f]
    assert bool(calls) is expected
    if kind == "beside":
        return
    if expected:
        _apply_first(label, calls)
        assert _findings(doc) == []


@pytest.mark.parametrize("reach, expected", [(160, False), (8, True)])
def test_a_label_is_not_moved_far_from_its_line(reach: int, expected: bool) -> None:
    """線の近くが別の線で埋まっていたら、遠く（図形の脇）が空いていても案を出さない。"""
    doc = Document()
    _labeled(doc)
    _vertical(doc)
    for offset in range(8, reach, 14):
        _add(doc, "line", p1=[0, 500 - offset], p2=[1920, 500 - offset])
        _add(doc, "line", p1=[0, 500 + offset], p2=[1920, 500 + offset])
    _add(doc, "rect", x=300, y=720, width=500, height=60)  # この脇にも移し先の候補ができる
    crossing = _suggestions(doc)
    assert crossing
    assert any("corrected_call" in f for f in crossing) is expected


def test_the_front_label_is_moved_when_the_back_one_has_no_room() -> None:
    doc = Document()
    back = _labeled(doc, y=200.0, label="a long long long label")
    for offset in range(14, 160, 14):
        _add(doc, "line", p1=[0, 200 - offset], p2=[1920, 200 - offset])
        _add(doc, "line", p1=[0, 200 + offset], p2=[1920, 200 + offset])
    front = _labeled(doc, y=800.0, label="b", label_offset=[0, -600])
    finding = next(f for f in _suggestions(doc) if f["other_part"] == "label")
    assert (finding["id"], finding["other_id"]) == (back.id, front.id)
    call = finding["corrected_call"]
    assert call["arguments"]["items"][0]["id"] == front.id
    assert str(front.id) in call["note"]
    _apply_first(front, [finding])
    assert not [f for f in _findings(doc) if f["other_part"] == "label"]


@pytest.mark.parametrize("y", [10.0, 500.0])
def test_a_fallback_position_keeps_off_a_label_already_moved(
    monkeypatch: pytest.MonkeyPatch, y: float
) -> None:
    """何にも掛からない位置が無いときの移し先も、先に決めた移し先には重ねない。"""
    monkeypatch.setattr(diagnose._LabelPlanner, "_search_unobstructed", lambda *a: None)
    doc = Document()
    rect = {"x": 500.0, "y": y - 10.0, "width": 100.0, "height": 40.0}
    lines = [_labeled(doc, y=y), _labeled(doc, y=y + 1.0)]
    _add(doc, "rect", **rect)
    doc.objects.insert(0, doc.objects.pop())
    diagnose.invalidate_cache()
    findings, snapshot = diagnose.collect_detailed(doc, ("overlap", "clipped"))
    for finding in diagnose.with_suggestions(findings, snapshot):
        if "corrected_call" not in finding:
            continue
        item = finding["corrected_call"]["arguments"]["items"][0]
        line = next(o for o in lines if o.id == item["id"])
        line.label_position, line.label_offset = item["label_position"], item["label_offset"]
    first, second = (model_label_box(doc, o) for o in lines)
    assert min(first[0] + first[2], second[0] + second[2]) - max(first[0], second[0]) <= 1.0 or (
        min(first[1] + first[3], second[1] + second[3]) - max(first[1], second[1]) <= 1.0
    )


def test_a_transparent_image_in_front_does_not_silence_the_line(
    window: Any, tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from PIL import Image

    from app.agent import paths

    monkeypatch.setenv(paths.ALLOWED_PATHS_ENV, str(tmp_path))

    path = tmp_path / "ring.png"
    ring = Image.new("RGBA", (400, 300), (0, 0, 0, 0))
    ring.paste((200, 0, 0, 255), (0, 0, 400, 10))
    ring.save(path)
    api = AgentAPI(window)
    api.create_objects(
        [
            {"type": "line", "p1": [200, 500], "p2": [900, 500], "label": "abcdef"},
            {"type": "line", "p1": [550, 300], "p2": [550, 700]},
        ]
    )
    before = [f for f in api.critique(checks=["overlap"])["findings"] if "other_part" in f]
    assert [f["relation"] for f in before] == ["struck"]
    api.place_image(str(path), x=550, y=500, width=400)
    after = [f for f in api.critique(checks=["overlap"])["findings"] if "other_part" in f]
    assert [f["relation"] for f in after] == ["struck"]


def test_round_corners_of_the_shape_in_front_do_not_hide_the_line() -> None:
    doc = Document()
    label = _labeled(doc)
    left = model_label_box(doc, label)[0]
    doc.objects.clear()
    _vertical(doc, x=left + 8.0)
    rect = _add(doc, "rect", x=left - 5.0, y=400, width=300, height=200)
    _labeled(doc)
    assert _findings(doc) == []
    rect.corner_radius = 100.0
    assert [f["relation"] for f in _findings(doc)] == ["covers"]


@pytest.mark.parametrize(
    "own, other, expected",
    [(2, 4, []), (2, 5, ["struck"]), (2, 12, ["struck"]), (0, 2, ["struck"])],
)
def test_the_same_route_of_a_see_through_label_needs_a_drawn_and_similar_line(
    own: int, other: int, expected: list[str]
) -> None:
    doc = Document()
    _labeled(doc, label_background=None, stroke_width=own)
    _add(doc, "line", p1=[200, 500], p2=[900, 500], stroke_width=other)
    assert [f["relation"] for f in _findings(doc)] == expected


def test_the_square_end_of_a_thick_line_must_be_covered_too() -> None:
    """覆いが線の端の点で終わると、四角い端だけがラベルの中に見える。"""
    doc = Document()
    _add(doc, "line", p1=[550, 300], p2=[550, 500], stroke_width=12)
    cover = _add(doc, "rect", x=450, y=400, width=200, height=100)
    _labeled(doc)
    assert [f["relation"] for f in _findings(doc)] == ["covers"]
    cover.height = 106.0
    assert _findings(doc) == []


def test_the_distance_to_a_slanted_path_uses_the_corners_of_the_box() -> None:
    boxes = diagnostics.box_corners([(60.0, 0.0, 20.0, 20.0)])
    distance = diagnostics.distance_to_path(boxes, ((0.0, 0.0), (100.0, 100.0)))
    assert distance[0] == pytest.approx(40.0 / 2**0.5)


def test_a_tall_label_may_move_as_far_as_its_height() -> None:
    doc = Document()
    _labeled(doc, label="ab\ncd", label_font_size=60)
    _vertical(doc)
    for offset in range(8, 80, 14):
        _add(doc, "line", p1=[0, 500 - offset], p2=[1920, 500 - offset])
        _add(doc, "line", p1=[0, 500 + offset], p2=[1920, 500 + offset])
    _add(doc, "rect", x=250, y=540, width=200, height=40)  # この下の移し先は線から 84px
    label = doc.objects[0]
    fix = [f for f in _suggestions(doc) if f["id"] == label.id and "corrected_call" in f]
    assert fix
    _apply_first(label, fix)
    x, y, w, h = model_label_box(doc, label)
    assert y - 500.0 > 64.0 and h > 100.0


def _label_calls(doc: Document, checks: tuple[str, ...]) -> list[dict[str, Any]]:
    diagnose.invalidate_cache()
    findings, snapshot = diagnose.collect_detailed(doc, checks)
    return [f for f in diagnose.with_suggestions(findings, snapshot) if f.get("part") == "label"]


def test_a_font_is_not_enlarged_in_place_under_a_shape_in_front() -> None:
    doc = Document()
    doc.artboard.physical.width_mm = 100.0  # 18pt（24px）の文字は出力で 6pt に満たない
    _labeled(doc, label_font_size=18)
    _add(doc, "rect", x=0, y=0, width=1920, height=1000, opacity=0.9)
    small = _label_calls(doc, ("small_text",))
    assert small and all("corrected_call" not in f for f in small)


def test_a_clipped_label_is_not_moved_under_a_shape_it_partly_overlaps() -> None:
    doc = Document()
    label = _labeled(doc, y=10.0, label_font_size=30)
    _add(doc, "rect", x=0, y=0, width=1920, height=500, opacity=0.9)
    assert model_label_box(doc, label)[1] < 0.0
    clipped = _label_calls(doc, ("clipped",))
    assert clipped and all("corrected_call" not in f for f in clipped)


@pytest.mark.parametrize("kind", ["line", "label", "shape"])
def test_a_fallback_position_takes_on_no_new_clash(
    monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    """何にも掛からない位置が無くても、いま掛かっていないものには新しく掛けない。"""
    monkeypatch.setattr(diagnose._LabelPlanner, "_search_unobstructed", lambda *a: None)
    doc = Document()
    label = _labeled(doc, y=10.0, label_offset=[0, -60])  # ラベルは紙の外
    if kind == "shape":
        # 縦の帯を並べ、どの候補も図形を欠く状況にする。
        for x in range(0, 1920, 60):
            _add(doc, "rect", x=x, y=-100, width=10, height=400)

    def suggested() -> tuple[float, ...]:
        fix = [f for f in _label_calls(doc, ("offscreen",)) if f["id"] == label.id]
        assert "corrected_call" in fix[0]
        item = fix[0]["corrected_call"]["arguments"]["items"][0]
        now = label.label_position, label.label_offset
        label.label_position, label.label_offset = item["label_position"], item["label_offset"]
        box = model_label_box(doc, label)
        label.label_position, label.label_offset = now
        return box

    x, y, w, h = suggested()
    middle = x + w / 2.0
    if kind == "line":
        obstacle = (middle - 1.0, y - 2.0, 2.0, 10.0)
        _add(doc, "line", p1=[middle, y - 2.0], p2=[middle, y + 8.0])
    elif kind == "label":
        other = _labeled(doc, y=800.0, label="z", stroke_width=0)
        other.label_offset = [middle - 550.0, y - 800.0]
        obstacle = model_label_box(doc, other)
    else:
        obstacle = (middle - 4.0, 0.0, 8.0, y + 5.0)
        _add(doc, "rect", x=obstacle[0], y=0.0, width=8.0, height=obstacle[3])
    x, y, w, h = suggested()
    ox, oy, ow, oh = obstacle
    assert min(x + w, ox + ow) - max(x, ox) <= 1.0 or min(y + h, oy + oh) - max(y, oy) <= 1.0


def test_an_enlarged_label_is_not_moved_farther_than_its_real_size_allows() -> None:
    """大きくする文字の寸法は見積りなので、実物で測っても線から離れすぎないこと。"""
    doc = Document(artboard=Artboard(width_px=1000, height_px=700))
    doc.artboard.physical.width_mm = 60.0
    label = _add(doc, "line", p1=[291, 66], p2=[636, 66], label="abcdef", label_font_size=10)
    label.label_offset = [-19.0, 50.0]
    _add(doc, "image", src="assets/none.png", x=311, y=27, width=200, height=96)
    fixes = [f for f in _label_calls(doc, ("small_text", "overlap")) if "corrected_call" in f]
    assert fixes
    for fix in fixes:
        _apply_first(label, [fix])
    x, y, w, h = model_label_box(doc, label)
    assert label.label_font_size > 10
    gap = diagnostics.distance_to_path(
        diagnostics.box_corners([(x, y, w, h)]), ((291.0, 66.0), (636.0, 66.0))
    )[0]
    assert gap <= max(64.0, h)


def test_a_curve_behind_the_line_does_not_push_the_label_off_it() -> None:
    """線より奥の塗りつき曲線は文字を隠さないので、移し先は自分の線の上に残る。"""
    doc = Document(artboard=Artboard(width_px=1000, height_px=700))
    blob = [[0.05, 0.1], [0.5, 0.0], [0.95, 0.1], [1.0, 0.5]]
    blob += [[0.9, 0.95], [0.5, 1.0], [0.05, 0.9], [0.0, 0.5]]
    _add(doc, "curve", x=57, y=57, width=224, height=258, points=blob, closed=True, fill="#DDEEDD")
    arrows = [
        _add(doc, "arrow", p1=list(p1), p2=list(p2), label=label, label_font_size=18)
        for p1, p2, label in (
            ((204, 458), (723, 131), "ATP"),
            ((749, 116), (259, 442), "ATP"),
            ((203, 511), (658, 163), "輸送"),
            ((230, 465), (695, 109), "拡散"),
        )
    ]
    by_id = {a.id: a for a in arrows}
    fixes = [f for f in _label_calls(doc, ("overlap",)) if "corrected_call" in f]
    assert fixes
    for fix in fixes:
        moved = by_id[fix["corrected_call"]["arguments"]["items"][0]["id"]]
        _apply_first(moved, [fix])
        gap = diagnostics.distance_to_path(
            diagnostics.box_corners([model_label_box(doc, moved)]),
            (tuple(moved.p1), tuple(moved.p2)),
        )[0]
        assert gap <= 20.0


@pytest.mark.parametrize("neighbour", ["lines", "label"])
def test_a_label_already_crossed_may_be_moved_while_staying_crossed(neighbour: str) -> None:
    """いま掛かっている線・ラベルは避けないので、はみ出しを直す案は残る。"""
    doc = Document()
    label = _labeled_at_top(doc, "あいうえおかきくけこ" if neighbour == "lines" else "あいうえ")
    if neighbour == "lines":
        for x in range(400, 680, 20):
            _add(doc, "line", p1=[x, 0], p2=[x, 400])
    else:
        _add(
            doc,
            "line",
            p1=[530, 700],
            p2=[531, 700],
            label="\n".join(["あ" * 16] * 12),
            label_font_size=30,
            label_offset=[0, -420],
        )
    fix = [f for f in _label_calls(doc, ("clipped",)) if f["id"] == label.id]
    note = fix[0]["corrected_call"]["note"]
    assert "欠かない" in note and "掛からない" not in note  # 段 1 の案


def _labeled_at_top(doc: Document, text: str) -> Any:
    """紙の上端にはみ出すラベルを持つ、短い水平な線。"""
    return _add(doc, "line", p1=[500, 10], p2=[560, 10], label=text, label_font_size=18)


def test_a_label_that_stays_small_is_moved_by_its_current_size() -> None:
    """文字の拡大をやめたラベルの、線からの距離はいまの寸法で測る。"""
    doc = Document(artboard=Artboard(width_px=860, height_px=390))
    # 文字は px = pt × 4/3 で描かれるので、幅を 0.75 倍（80 → 60）にして以前と同じ拡大率にする。
    doc.artboard.physical.width_mm = 60.0
    rect_ids = {}
    for key, x, y, fill in (
        ("a", 200, 40, "#EAF2FB"),
        ("b", 360, 40, "#D9D9D9"),
        ("c", 680, 260, "#D9D9D9"),
    ):
        rect_ids[key] = _add(
            doc, "rect", x=x, y=y, width=100, height=50, fill=fill, stroke="#1F4E79"
        ).id
    plain = {"label": "フィードバック", "label_background": None}
    first = _add(
        doc,
        "connector",
        source_id=rect_ids["a"],
        target_id=rect_ids["b"],
        source_anchor="top",
        target_anchor="top",
        stroke_width=1,
        **plain,
    )
    second = _add(
        doc,
        "connector",
        source_id=rect_ids["a"],
        target_id=rect_ids["b"],
        source_anchor="nearest",
        target_anchor="nearest",
        stroke="#CC0000",
        label_font_size=14,
        **plain,
    )
    _add(
        doc,
        "connector",
        source_id=rect_ids["b"],
        target_id=rect_ids["c"],
        source_anchor="left",
        target_anchor="right",
    )
    by_id = {first.id: first, second.id: second}
    fixes = _label_calls(doc, ("offscreen", "clipped", "overlap", "occluded", "small_text"))
    fixes = [f for f in fixes if "corrected_call" in f]
    assert fixes
    for fix in fixes:
        _apply_first(by_id[fix["corrected_call"]["arguments"]["items"][0]["id"]], [fix])
    for label in by_id.values():
        box = model_label_box(doc, label)
        gap = diagnostics.distance_to_path(
            diagnostics.box_corners([box]), tuple(label_path(doc, label))
        )[0]
        assert gap <= max(64.0, box[3])
