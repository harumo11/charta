"""critique: 線のラベルに他の線・他のラベルが掛かっていることの所見と、その修正案。"""

from __future__ import annotations

from typing import Any

import pytest

from app.agent import diagnose
from app.agent.api import AgentAPI
from app.export.line_label import model_label_box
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


@pytest.mark.parametrize("font_size", [18, 30])  # 18 は拡大の案（small_text）と同時に出る
@pytest.mark.parametrize("background", ["#FFFFFF", None])
def test_sending_the_corrected_calls_converges(
    window: Any, font_size: int, background: str | None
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


def test_a_see_through_label_is_not_moved_onto_a_shape() -> None:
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
    _add(doc, "rect", x=rx, y=ry, width=rw, height=rh)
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


def test_no_fallback_to_the_current_size_while_the_text_is_being_enlarged() -> None:
    """いまの寸法でだけ空く隙間へ移すと、同時に送る文字の拡大で段 0 でなくなる。"""
    doc = Document(artboard=Artboard(width_px=600, height_px=300))
    doc.artboard.physical.width_mm = 50.0  # 18px の文字は 6pt に満たない
    label = _add(doc, "line", p1=[0, 150], p2=[600, 150], label="abcdefgh", label_font_size=18)
    width = model_label_box(doc, label)[2]
    pitch = width + 20.0  # いまの箱は入り、拡大後の箱は入らない
    x = 300.0 - 3 * pitch
    while x < 600.0:
        _add(doc, "line", p1=[x, 0], p2=[x, 300])
        x += pitch
    # 掛かるものの無い別のラベル。探索の持ち分は未探索のラベル数で割るので、1 本だけだと
    # 2 回目の探索ができず、落とし戻しの有無が結果に出ない。
    for k in range(3):
        left = 300.0 - 3 * pitch + (k + 1) * pitch + 4.0
        _add(doc, "line", p1=[left, 40], p2=[left + 30, 40], label="i", label_font_size=18)

    def calls(checks: tuple[str, ...]) -> list[bool]:
        diagnose.invalidate_cache()
        findings, snapshot = diagnose.collect_detailed(doc, checks)
        enriched = diagnose.with_suggestions(findings, snapshot)
        return ["corrected_call" in f for f in enriched if "other_part" in f]

    assert calls(("overlap",)) and all(calls(("overlap",)))
    assert calls(("overlap", "small_text")) and not any(calls(("overlap", "small_text")))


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
