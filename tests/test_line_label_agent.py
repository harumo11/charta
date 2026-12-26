"""線のラベルの診断とエージェント API（契約 §2.7）。"""

from __future__ import annotations

import inspect
import random
from typing import Any

import pytest

from app.agent import diagnose, schema
from app.agent.api import AgentAPI
from app.agent.validate import AgentError, validate_values
from app.export.line_label import model_label_box
from app.graphics.polyline import point_at_fraction
from app.model.document import Artboard, Document
from app.model.objects import new_object
from app.ui.main_window import MainWindow

_LABEL_KEYS = (
    "label",
    "label_font_family",
    "label_font_size",
    "label_bold",
    "label_italic",
    "label_color",
    "label_background",
    "label_position",
    "label_offset",
)
_STYLE_LABEL_KEYS = (
    "label_font_family",
    "label_font_size",
    "label_bold",
    "label_italic",
    "label_color",
    "label_background",
)


@pytest.fixture
def window(qapp: Any) -> Any:
    import shiboken6

    w = MainWindow()
    w.resize(900, 700)
    w.show()
    yield w
    if shiboken6.isValid(w):
        w.close()


@pytest.fixture
def api(window: Any) -> AgentAPI:
    return AgentAPI(window)


def _make(api: AgentAPI, kind: str, **values: Any) -> int:
    """ラベル付きにできる 3 型のどれかを 1 本作って id を返す。"""
    if kind == "connector":
        result = api.connect_objects(
            [{"source_point": [200.0, 300.0], "target_point": [900.0, 300.0], **values}]
        )
    else:
        result = api.create_objects(
            [{"type": kind, "p1": [200.0, 300.0], "p2": [900.0, 300.0], **values}]
        )
    return result["created"][0]["id"]


def _obj(api: AgentAPI, oid: int) -> Any:
    return api._document.object_by_id(oid)


# -- スキーマと書き込み --------------------------------------------------------


@pytest.mark.parametrize("kind", ["line", "arrow", "connector"])
def test_schema_exposes_the_label_keys(api: AgentAPI, kind: str) -> None:
    entry = api.describe_schema(type=kind)["object_types"][kind]
    props = {p["key"]: p for p in entry["properties"]}
    for key in _LABEL_KEYS:
        assert props[key]["access"] == "edit", key
    assert props["label_background"]["nullable"] is True
    assert props["label_bold"]["kind"] == props["label_italic"]["kind"] == "bool"
    assert (props["label_offset"]["kind"], props["label_offset"]["default"]) == (
        "point",
        [0.0, 0.0],
    )
    assert (props["label_position"]["minimum"], props["label_position"]["maximum"]) == (0.0, 1.0)
    assert set(_STYLE_LABEL_KEYS) <= set(entry["style_keys"])
    assert not {"label", "label_position", "label_offset"} & set(entry["style_keys"])
    assert "1 = 終端" in props["label_position"]["note"]


@pytest.mark.parametrize("kind", ["line", "arrow", "connector"])
def test_create_with_label_and_dependent_keys_in_one_call(api: AgentAPI, kind: str) -> None:
    """`requires="label"` はパネルの表示条件で、書き込みは拒否しない。"""
    values = {
        "label": "yes\nno",
        "label_position": 0.25,
        "label_offset": [3.0, 14.0],
        "label_bold": True,
        "label_italic": True,
        "label_color": "#112233",
        "label_background": None,
        "label_font_size": 24.0,
    }
    obj = _obj(api, _make(api, kind, **values))
    for key, value in values.items():
        assert getattr(obj, key) == value, key


def test_create_objects_connections_accept_label(api: AgentAPI) -> None:
    result = api.create_objects(
        items=[
            {"ref": "A", "type": "rect", "x": 100, "y": 100, "width": 100, "height": 60},
            {"ref": "B", "type": "rect", "x": 600, "y": 100, "width": 100, "height": 60},
        ],
        connections=[{"source_ref": "A", "target_ref": "B", "label": "yes"}],
    )
    connector = next(o for o in api._document.objects if o.type == "connector")
    assert result["ok"] is True
    assert connector.label == "yes"


@pytest.mark.parametrize("kind", ["line", "connector"])
def test_update_objects_edits_and_clears_the_label(api: AgentAPI, kind: str) -> None:
    oid = _make(api, kind)
    api.update_objects([{"id": oid, "label": "ok", "label_position": 0.0}])
    assert (_obj(api, oid).label, _obj(api, oid).label_position) == ("ok", 0.0)
    api.update_objects([{"id": oid, "label": ""}])
    assert _obj(api, oid).label == ""


def test_out_of_range_position_is_rejected_without_applying(api: AgentAPI) -> None:
    oid = _make(api, "arrow")
    with pytest.raises(AgentError):
        api.update_objects([{"id": oid, "label": "x", "label_position": 1.5}])
    assert _obj(api, oid).label == ""


def test_apply_style_copies_label_looks_but_not_content(api: AgentAPI) -> None:
    source = _make(
        api,
        "arrow",
        label="src",
        label_position=0.2,
        label_offset=[5.0, -9.0],
        label_bold=True,
        label_italic=True,
        label_color="#aa0000",
        label_background=None,
        label_font_size=30.0,
    )
    target = _make(api, "connector", label="dst")
    rect = api.create_objects([{"type": "rect", "x": 0, "y": 0, "width": 10, "height": 10}])
    rect_id = rect["created"][0]["id"]
    result = api.apply_style([target, rect_id], from_id=source)

    obj = _obj(api, target)
    assert (obj.label_color, obj.label_background, obj.label_font_size) == ("#aa0000", None, 30.0)
    assert (obj.label, obj.label_position, obj.label_offset) == ("dst", 0.5, [0.0, 0.0])
    assert (obj.label_bold, obj.label_italic) == (True, True)
    styled = {entry["id"]: entry for entry in result["styled"]}
    skipped = styled[rect_id]["skipped"]
    assert set(_STYLE_LABEL_KEYS) <= set(skipped)


def test_method_docs_mention_the_label(api: AgentAPI) -> None:
    for method in ("create_objects", "connect_objects"):
        notes = api.describe_schema(method=method)["methods"][method]["notes"]
        assert any("label_position" in note for note in notes), method


def test_schema_key_notes_exist_for_label() -> None:
    for key in ("label", "label_position", "label_offset", "label_background"):
        assert key in schema._KEY_NOTES


# -- 診断 ----------------------------------------------------------------------


@pytest.mark.parametrize("kind", ["line", "arrow", "connector"])
def test_small_label_is_reported_and_the_fix_converges(api: AgentAPI, kind: str) -> None:
    oid = _make(api, kind, label="tiny", label_font_size=4.0)
    findings = api.critique(checks=["small_text"])["findings"]
    assert [(f["code"], f["id"], f["part"]) for f in findings] == [("small_text", oid, "label")]
    assert "ラベル" in findings[0]["message"]
    corrected = findings[0]["corrected_call"]
    assert corrected["tool"] == "update_objects"
    assert set(corrected["arguments"]["items"][0]) == {"id", "label_font_size"}
    api.update_objects(**corrected["arguments"])
    assert api.critique(checks=["small_text"])["findings"] == []


@pytest.mark.parametrize("background", ["#ffffff", "#001f3f", "#777777"])
@pytest.mark.parametrize("kind", ["line", "arrow", "connector"])
def test_low_contrast_label_fix_converges(api: AgentAPI, kind: str, background: str) -> None:
    oid = _make(api, kind, label="faint", label_color=background, label_background=background)
    findings = api.critique(checks=["low_contrast"])["findings"]
    assert [(f["id"], f["part"], f["background"]) for f in findings] == [(oid, "label", background)]
    assert "ラベル" in findings[0]["message"]
    corrected = findings[0]["corrected_call"]
    assert set(corrected["arguments"]["items"][0]) == {"id", "label_color"}
    api.update_objects(**corrected["arguments"])
    assert api.critique(checks=["low_contrast"])["findings"] == []


@pytest.mark.parametrize(
    "values",
    [
        {"label": "x", "label_color": "#ffffff", "label_background": None},
        {"label": "x", "label_color": "#ffffff", "opacity": 0.5},
        {"label": "", "label_color": "#ffffff", "label_font_size": 2.0},
        {"label": "x", "label_color": "#ffffff", "label_font_size": 2.0, "visible": False},
    ],
)
def test_label_findings_stay_silent_when_unsure(api: AgentAPI, values: dict[str, Any]) -> None:
    _make(api, "arrow", **values)
    checks = ["low_contrast", "small_text"]
    findings = api.critique(checks=checks)["findings"]
    if values.get("label_font_size") or not values["label"]:
        assert findings == []
    else:
        assert [f for f in findings if f["code"] == "low_contrast"] == []


def test_text_findings_keep_their_shape(api: AgentAPI) -> None:
    api.create_objects([{"type": "text", "x": 10, "y": 10, "text": "a", "color": "#ffffff"}])
    findings = api.critique(checks=["low_contrast"])["findings"]
    assert findings and all("part" not in f for f in findings)


# -- 2 次元のずれ: 書き込み ------------------------------------------------------


@pytest.mark.parametrize("kind", ["line", "arrow", "connector"])
def test_scalar_label_offset_is_rejected_with_a_working_call(api: AgentAPI, kind: str) -> None:
    oid = _make(api, kind, label="x")
    with pytest.raises(AgentError) as info:
        api.update_objects([{"id": oid, "label_offset": 20}])
    (error,) = info.value.to_dict()["errors"]
    assert "[dx, dy]" in error["message"] and "[0, -20]" in error["message"]
    call = error["corrected_call"]
    inspect.signature(AgentAPI.update_objects).bind_partial(None, **call["arguments"])
    getattr(api, call["tool"])(**call["arguments"])
    assert _obj(api, oid).label_offset == [0.0, -20.0]


@pytest.mark.parametrize(
    "type_name,tool", [("line", "create_objects"), ("connector", "connect_objects")]
)
def test_scalar_label_offset_without_an_id_names_the_tool(type_name: str, tool: str) -> None:
    _values, (error,) = validate_values(type_name, {"label_offset": -5.0})
    assert error.extra["corrected_call"]["tool"] == tool
    assert "arguments" not in error.extra["corrected_call"]


def test_label_toggles_must_be_bool(api: AgentAPI) -> None:
    oid = _make(api, "arrow", label="x")
    api.update_objects([{"id": oid, "label_bold": True, "label_italic": True}])
    with pytest.raises(AgentError):
        api.update_objects([{"id": oid, "label_bold": "yes"}])
    api.apply_style([oid], style={"label_italic": False})
    obj = _obj(api, oid)
    assert (obj.label_bold, obj.label_italic) == (True, False)


def test_blank_label_is_no_label_in_queries(api: AgentAPI) -> None:
    oid = _make(api, "arrow", label="\u3000 ", label_font_size=2.0)
    (entry,) = api.get_scene()["objects"]
    assert entry["id"] == oid and "label" not in entry
    for detail in ("summary", "full"):
        assert "label=" not in api.get_scene(format="outline", detail=detail)["outline"]
    assert api.critique()["findings"] == []


def test_unstroked_line_is_not_hidden_by_its_label(api: AgentAPI) -> None:
    values = {"label": "a long covering label", "label_font_size": 30.0}
    oid = _make(api, "line", p1=[200.0, 300.0], p2=[260.0, 300.0], **values)
    assert [f["id"] for f in api.critique(checks=["occluded"])["findings"]] == [oid]
    api.update_objects([{"id": oid, "stroke_width": 0}])
    assert api.critique(checks=["occluded"])["findings"] == []


# -- 重なり（part="label"） ------------------------------------------------------


def _label_overlaps(api: AgentAPI) -> list[dict[str, Any]]:
    findings = api.critique(checks=["overlap"])["findings"]
    return [f for f in findings if f.get("part") == "label"]


def _pair(api: AgentAPI, gap: float, **label: Any) -> tuple[int, int, Any]:
    """横に並べた 2 つの箱をラベル付きコネクタでつなぐ。(A, B, コネクタ)。"""
    result = api.create_objects(
        [
            {"type": "rect", "ref": "A", "x": 600, "y": 500, "width": 100, "height": 60},
            {"type": "rect", "ref": "B", "x": 700 + gap, "y": 500, "width": 100, "height": 60},
        ],
        connections=[
            {
                "source_ref": "A",
                "source_anchor": "right",
                "target_ref": "B",
                "target_anchor": "left",
                **{"label": "activates", "label_font_size": 30, **label},
            }
        ],
    )
    return result["refs"]["A"], result["refs"]["B"], api._document.objects[-1]


@pytest.mark.parametrize("gap", [40, 60, 63, 165])
def test_offset_is_kept_when_the_target_jogs(api: AgentAPI, gap: float) -> None:
    _a, b, conn = _pair(api, gap, label_offset=[7, -50])

    def relative() -> tuple[float, float]:
        from app.export.line_label import label_path

        x, y, w, h = model_label_box(api._document, conn)
        (mx, my), _ = point_at_fraction(label_path(api._document, conn), conn.label_position)
        return (x + w / 2 - mx, y + h / 2 - my)

    for dy in (0, 1, -1, 6, 20):
        api.update_objects([{"id": b, "y": 500 + dy}])
        assert relative() == pytest.approx((7.0, -50.0)), dy


@pytest.mark.parametrize("gap", [40, 60, 63, 120])
def test_label_cutting_the_neighbors_is_reported_and_fixed_once(api: AgentAPI, gap: float) -> None:
    a, b, conn = _pair(api, gap)
    findings = _label_overlaps(api)
    assert {f["other_id"] for f in findings} == {a, b}
    assert all(f["id"] == conn.id and f["code"] == "overlap" for f in findings)
    assert api.critique(ids=[b], checks=["overlap"])["findings"]
    api.update_objects(**findings[0]["corrected_call"]["arguments"])
    for y in (500, 501, 499):
        api.update_objects([{"id": b, "y": y}])
        found = api.critique(checks=["overlap", "occluded", "clipped", "offscreen"])
        assert found["findings"] == [], y


def test_label_overlap_respects_checks_and_render_has_no_call(api: AgentAPI) -> None:
    _pair(api, 40)
    others = [c for c in diagnose.CHECK_NAMES if c != "overlap"]
    assert not [f for f in api.critique(checks=others)["findings"] if f["code"] == "overlap"]
    warnings = api.render(include=["warnings"])["warnings"]
    labels = [w for w in warnings if w["code"] == "overlap" and w.get("part") == "label"]
    assert labels and all("corrected_call" not in w for w in labels)


@pytest.mark.parametrize("values", [{"label_background": None}, {"opacity": 0.5}, {"label": " "}])
def test_see_through_or_blank_labels_do_not_overlap(api: AgentAPI, values: dict[str, Any]) -> None:
    _pair(api, 40, **values)
    assert _label_overlaps(api) == []


def test_label_inside_a_panel_is_silent_and_a_partial_one_is_not(api: AgentAPI) -> None:
    api.create_objects([{"type": "rect", "x": 100, "y": 100, "width": 900, "height": 400}])
    oid = _make(api, "line", label="on the panel", label_font_size=30.0)
    assert _label_overlaps(api) == []
    api.update_objects([{"id": oid, "label_offset": [0, -200]}])  # パネルの上辺をまたぐ
    assert [f["id"] for f in _label_overlaps(api)] == [oid]


def test_no_call_when_no_position_avoids_the_overlap(api: AgentAPI) -> None:
    api.set_artboard(width_px=300, height_px=100)
    api.create_objects([{"type": "rect", "x": 100, "y": 0, "width": 100, "height": 100}])
    _make(
        api,
        "line",
        p1=[10.0, 50.0],
        p2=[290.0, 50.0],
        label="x" * 14,
        label_font_size=30.0,
    )
    findings = _label_overlaps(api)
    assert findings and all("corrected_call" not in f for f in findings)


# -- 乱数の図で 1 回の適用が収束する ----------------------------------------------


def random_label_document(seed: int) -> Document:
    """2 つの箱（間隔 40〜200px、縦横、アートボードの端を含む）とラベル付きコネクタ。"""
    rng = random.Random(seed)
    doc = Document(artboard=Artboard(width_px=900, height_px=600))
    horizontal = rng.random() < 0.5
    gap = rng.uniform(40, 200)
    w, h = rng.uniform(60, 160), rng.uniform(40, 100)
    total_w = 2 * w + gap if horizontal else w
    total_h = h if horizontal else 2 * h + gap

    def place(size: float, limit: float) -> float:
        return rng.choice([0.0, limit - size, rng.uniform(0.0, limit - size)])

    x, y = place(total_w, 900), place(total_h, 600)
    jog = rng.choice([0.0, 1.0, -1.0, 6.0, 20.0])
    second = (x + w + gap, y + jog) if horizontal else (x + jog, y + h + gap)
    ids = []
    for bx_, by_ in ((x, y), second):
        rect = new_object("rect", doc.new_id(), x=bx_, y=by_, width=w, height=h)
        doc.objects.append(rect)
        ids.append(rect.id)
    text = rng.choice(["yes", "activates", "phosphorylation", "step 1\nstep 2"])
    doc.objects.append(
        new_object(
            "connector",
            doc.new_id(),
            source_id=ids[0],
            target_id=ids[1],
            source_anchor="right" if horizontal else "bottom",
            target_anchor="left" if horizontal else "top",
            label=text,
            label_font_size=rng.choice([18.0, 30.0]),
            label_position=rng.choice([0.5, 0.0, 1.0, rng.random()]),
        )
    )
    return doc


_GEOMETRY_CHECKS = ("offscreen", "clipped", "overlap", "occluded")


def _finding_key(finding: dict[str, Any]) -> tuple[Any, ...]:
    return (finding["code"], finding.get("other_id"), finding.get("other_part"))


def apply_label_fix_once(doc: Document, *, allow_unfixed: bool = False) -> str:
    """ "clean" / "no_call" / "mixed" / "converged" / "failed"。

    "mixed" は案の有る所見と無い所見が混ざる図。`allow_unfixed` なら案の無い所見は
    残ってよいものとして適用まで行う。
    """

    def found() -> list[dict[str, Any]]:
        diagnose.invalidate_cache()
        findings, snapshot = diagnose.collect_detailed(doc, _GEOMETRY_CHECKS)
        return diagnose.with_suggestions(
            [f for f in findings if f.get("part") == "label"], snapshot
        )

    findings = found()
    if not findings:
        return "clean"
    calls = [f["corrected_call"] for f in findings if "corrected_call" in f]
    if not calls:
        return "no_call"
    unfixed = {_finding_key(f) for f in findings if "corrected_call" not in f}
    if unfixed and not allow_unfixed:
        return "mixed"
    item = calls[0]["arguments"]["items"][0]
    connector = doc.objects[-1]
    connector.label_position = item["label_position"]
    connector.label_offset = item["label_offset"]
    target = doc.object_by_id(connector.target_id)
    for dx, dy in ((0, 0), (1, 0), (-1, 0), (0, 1), (0, -1)):
        target.x, target.y = target.x + dx, target.y + dy
        # アートボードの端の接続先を外へ動かした分は、線のはみ出しになりラベルと無関係。
        remaining = [f for f in found() if _finding_key(f) not in unfixed]
        target.x, target.y = target.x - dx, target.y - dy
        if remaining:
            return "failed"
    return "converged"


def test_random_diagrams_converge_in_one_call(qapp: Any) -> None:
    results = [apply_label_fix_once(random_label_document(seed)) for seed in range(60)]
    assert "failed" not in results, [i for i, r in enumerate(results) if r == "failed"]
    # seed 52 は図形への重なりだけ案が無い（きれいな位置が線から 64px より遠い）。
    assert [i for i, r in enumerate(results) if r == "mixed"] == [52]
    assert results.count("converged") > 10


@pytest.mark.parametrize("seed", [52, 78, 147, 520])
def test_random_diagrams_with_some_findings_left_without_a_call(qapp: Any, seed: int) -> None:
    """案の無い所見は残るが、送った案の所見は戻らない（520 は接続先が 1px 動いても）。"""
    doc = random_label_document(seed)
    assert apply_label_fix_once(doc, allow_unfixed=True) == "converged"
