"""critique のラベルの修正案: 計算量の上限・他の線やラベルを消さないこと・文字の拡大。"""

from __future__ import annotations

import random
import time
from typing import Any

import pytest

from app.agent import diagnose
from app.export.line_label import model_label_box
from app.graphics.polyline import length_outside_box, polyline_length
from app.model.document import Artboard, Document
from app.model.objects import new_object

_CHECKS = ("offscreen", "clipped", "overlap", "occluded")

pytestmark = pytest.mark.usefixtures("qapp")  # 文字の採寸に QGuiApplication が要る


def _add(doc: Document, type_name: str, **kw: Any) -> Any:
    obj = new_object(type_name, doc.new_id(), **kw)
    doc.objects.append(obj)
    return obj


def _calls(doc: Document, checks: tuple[str, ...] = _CHECKS) -> dict[int, dict[str, Any]]:
    diagnose.invalidate_cache()
    findings, snapshot = diagnose.collect_detailed(doc, checks)
    out: dict[int, dict[str, Any]] = {}
    for finding in diagnose.with_suggestions(findings, snapshot):
        if finding.get("part") == "label" and "corrected_call" in finding:
            item = finding["corrected_call"]["arguments"]["items"][0]
            out[item["id"]] = {**out.get(item["id"], {}), **item}
    return out


def _apply(obj: Any, item: dict[str, Any]) -> None:
    for key, value in item.items():
        if key != "id":
            setattr(obj, key, value)


def _inside_length(path: list[tuple[float, float]], box: tuple[float, ...]) -> float:
    return polyline_length(path) - length_outside_box(path, box)


def _boxes_overlap(a: tuple[float, ...], b: tuple[float, ...]) -> bool:
    return (
        min(a[0] + a[2], b[0] + b[2]) - max(a[0], b[0]) > 1.0
        and min(a[1] + a[3], b[1] + b[3]) - max(a[1], b[1]) > 1.0
    )


def _dense(rects: int, connectors: int) -> Document:
    rng = random.Random(1)
    doc = Document(artboard=Artboard(width_px=1920, height_px=1080))
    ids = [
        _add(doc, "rect", x=(i % 20) * 96, y=(i // 20) * 72, width=80, height=60).id
        for i in range(rects)
    ]
    for _ in range(connectors):
        source, target = rng.sample(ids, 2)
        _add(
            doc,
            "connector",
            source_id=source,
            target_id=target,
            label="activates",
            label_font_size=30,
        )
    return doc


def test_suggestions_stay_fast_on_a_dense_diagram_and_search_each_label_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    doc = _dense(300, 200)
    searched: list[int] = []
    original = diagnose._LabelPlanner._search

    def search(self: Any, obj: Any, **kw: Any) -> Any:
        searched.append(obj.id)
        return original(self, obj, **kw)

    monkeypatch.setattr(diagnose._LabelPlanner, "_search", search)
    diagnose.invalidate_cache()
    findings, snapshot = diagnose.collect_detailed(doc, None)
    label_findings = [f for f in findings if f.get("part") == "label"]
    assert len(label_findings) > len({f["id"] for f in label_findings})
    start = time.perf_counter()
    diagnose.with_suggestions(findings, snapshot)
    # 修正前は 100 秒超。CI の揺れを見込んだ緩い上限（通常は数秒）。
    assert time.perf_counter() - start < 30.0
    assert len(searched) <= 2 * len(set(searched))  # 寸法ごとに 1 回まで


def test_an_exhausted_budget_still_gives_suggestions(monkeypatch: pytest.MonkeyPatch) -> None:
    doc = Document()
    _add(doc, "arrow", p1=[200, 10], p2=[900, 10], label="off the page")
    monkeypatch.setattr(diagnose, "_LABEL_SEARCH_BUDGET", 0)
    assert _calls(doc)


def test_suggestions_on_a_large_grid_converge_in_one_call() -> None:
    doc = Document(artboard=Artboard(width_px=4000, height_px=3000))
    ids = [
        _add(doc, "rect", x=20 + (i % 20) * 160, y=20 + (i // 20) * 120, width=100, height=60).id
        for i in range(250)
    ]
    for i in range(249):
        if i % 20 != 19:
            _add(
                doc,
                "connector",
                source_id=ids[i],
                target_id=ids[i + 1],
                source_anchor="right",
                target_anchor="left",
                label="activates",
            )
    diagnose.invalidate_cache()
    findings, snapshot = diagnose.collect_detailed(doc, None)  # small_text も出る
    enriched = diagnose.with_suggestions(findings, snapshot)
    labeled = [f for f in enriched if f.get("part") == "label"]
    assert len({f["id"] for f in labeled}) > 200
    # 大きくした文字の置き場がほぼ無い図なので small_text の多くは案なし。位置の所見はほぼ
    # 全部に付く（先に決めた移し先にしか置けないラベルには付かない）。
    position = [f for f in labeled if f["code"] != "small_text"]
    assert sum("corrected_call" not in f for f in position) <= len(position) / 100

    def key(f: dict[str, Any]) -> tuple[Any, ...]:
        return (f["code"], f["id"], f.get("part"), f.get("other_id"), f.get("other_part"))

    sent = [f for f in labeled if "corrected_call" in f]
    for finding in sent:
        for item in finding["corrected_call"]["arguments"]["items"]:
            _apply(doc.object_by_id(item["id"]), item)
    diagnose.invalidate_cache()
    after = {key(f) for f in diagnose.collect(doc, None) if f.get("part") == "label"}
    assert not after & {key(f) for f in sent}
    assert after <= {key(f) for f in labeled}


@pytest.mark.parametrize("other_label", ["", "ATP"])
def test_suggestion_avoids_other_lines_and_labels(other_label: str) -> None:
    doc = Document()
    arrow = _add(doc, "arrow", p1=[300, 500], p2=[900, 500], label="inhibits")
    _add(doc, "rect", x=560, y=470, width=80, height=42)
    first = _calls(doc)[arrow.id]
    probe = Document()
    moved = _add(probe, "arrow", p1=[300, 500], p2=[900, 500], label="inhibits")
    _apply(moved, {k: v for k, v in first.items() if k != "id"})
    x, y, w, h = model_label_box(probe, moved)
    # 最初の案の場所に別の線（とそのラベル）を置くと、そこを避ける。
    other = _add(doc, "line", p1=[x - 30, y + h / 2], p2=[x + w + 30, y + h / 2], label=other_label)
    _apply(arrow, _calls(doc)[arrow.id])
    box = model_label_box(doc, arrow)
    assert _inside_length([tuple(other.p1), tuple(other.p2)], box) <= 1.0
    if other_label:
        assert not _boxes_overlap(box, model_label_box(doc, other))


def test_two_suggestions_from_one_critique_do_not_collide() -> None:
    doc = Document()
    arrows = [
        _add(doc, "arrow", p1=[300, y], p2=[900, y], label="phosphorylation") for y in (500, 530)
    ]
    _add(doc, "rect", x=560, y=480, width=80, height=120)
    calls = _calls(doc)
    assert set(calls) == {a.id for a in arrows}
    for arrow in arrows:
        _apply(arrow, calls[arrow.id])
    assert not _boxes_overlap(*(model_label_box(doc, a) for a in arrows))


def test_enlarging_the_font_also_moves_the_label_when_needed() -> None:
    doc = Document()
    # 文字は 18pt = 24px で描かれる。幅を 0.75 倍にして、以前と同じ拡大率の案を出させる。
    doc.artboard.physical.width_mm = 127.5
    a = _add(doc, "rect", x=300, y=400, width=150, height=80)
    b = _add(doc, "rect", x=584, y=400, width=150, height=80)
    connector = _add(doc, "connector", source_id=a.id, target_id=b.id, label="activates")
    assert _calls(doc) == {}
    item = _calls(doc, ("small_text",))[connector.id]
    assert item["label_font_size"] > 18 and "label_offset" in item
    _apply(connector, item)
    diagnose.invalidate_cache()
    findings, _snapshot = diagnose.collect_detailed(doc, None)
    assert [f for f in findings if f.get("part") == "label"] == []


@pytest.mark.parametrize("y", [441.0, 443.0])
def test_enlarging_the_font_in_place_does_not_cover_a_neighbouring_line(y: float) -> None:
    """文字をその場で大きくした箱が隣の線に掛かるなら、位置も直す（再レビュー B-2）。

    y=443 は、いまの箱が線の縁に 0.15px だけ触れている配置（「元から掛かっている」と
    みなして素通しすると、大きくした背景が線を消す）。
    """
    doc = Document()
    # 文字は 18pt = 24px で描かれる。幅を 0.75 倍にして、以前と同じ拡大率の案を出させる。
    doc.artboard.physical.width_mm = 127.5
    arrow = _add(
        doc, "arrow", p1=[300.0, 500.0], p2=[900.0, 500.0], label="inhibits", label_offset=[0, -40]
    )
    _add(doc, "line", p1=[500.0, y], p2=[700.0, y])
    path = [(500.0, y), (700.0, y)]
    assert _inside_length(path, model_label_box(doc, arrow)) == 0.0
    _apply(arrow, _calls(doc, ("small_text",))[arrow.id])
    assert arrow.label_font_size > 18
    assert _inside_length(path, model_label_box(doc, arrow)) <= 1.0
