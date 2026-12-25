"""線のラベルの診断とエージェント API（契約 §2.7）。"""

from __future__ import annotations

from typing import Any

import pytest

from app.agent import schema
from app.agent.api import AgentAPI
from app.agent.validate import AgentError
from app.ui.main_window import MainWindow

_LABEL_KEYS = (
    "label",
    "label_font_family",
    "label_font_size",
    "label_color",
    "label_background",
    "label_position",
    "label_offset",
)
_STYLE_LABEL_KEYS = ("label_font_family", "label_font_size", "label_color", "label_background")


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
        "label_offset": -14.0,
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
        label_offset=9.0,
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
    assert (obj.label, obj.label_position, obj.label_offset) == ("dst", 0.5, 0.0)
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
