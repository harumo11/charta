"""線のラベル: モデル・プロパティ定義・スタイル語彙・レイアウト。"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from app.graphics.polyline import label_anchor
from app.model import styles
from app.model.document import Document
from app.model.objects import BaseObject, TextObject, new_object
from app.model.properties import GROUP_LABEL, PROPERTIES
from app.model.serialize import load_document, save_document

_DEFAULTS: dict[str, Any] = {
    "label": "",
    "label_position": 0.5,
    "label_offset": 0.0,
    "label_font_family": "Noto Sans CJK JP",
    "label_font_size": 18.0,
    "label_color": "#000000",
    "label_background": "#FFFFFF",
}
_TYPES = ("line", "arrow", "connector")
_PATH = [(0.0, 0.0), (100.0, 0.0), (100.0, 200.0)]


@pytest.fixture(scope="module")
def qapp() -> Any:
    from PySide6.QtWidgets import QApplication

    return QApplication.instance() or QApplication([])


@pytest.mark.parametrize("type_name", _TYPES)
def test_old_dict_without_label_keys_reads_with_defaults(type_name: str) -> None:
    d = new_object(type_name, 1).to_dict()
    for key in _DEFAULTS:
        assert d.pop(key) == _DEFAULTS[key]
    obj = BaseObject.from_dict(d)
    assert {key: getattr(obj, key) for key in _DEFAULTS} == _DEFAULTS


@pytest.mark.parametrize("type_name", _TYPES)
def test_label_fields_survive_a_project_round_trip(type_name: str, tmp_path: Path) -> None:
    values = {
        "label": "yes\nいいえ",
        "label_position": 0.0,
        "label_offset": -12.5,
        "label_font_family": "DejaVu Sans",
        "label_font_size": 24.0,
        "label_color": "#112233",
        "label_background": None,
    }
    document = Document()
    document.add_object(new_object(type_name, 1, **values))
    save_document(document, tmp_path)
    json.loads((tmp_path / "project.json").read_text(encoding="utf-8"))
    loaded = load_document(tmp_path).objects[0]
    assert {key: getattr(loaded, key) for key in values} == values


@pytest.mark.parametrize("type_name", _TYPES)
def test_label_property_rows(type_name: str) -> None:
    specs = PROPERTIES[type_name]
    rows = [s for s in specs if s.group == GROUP_LABEL]
    assert [(s.key, s.label, s.kind, s.requires) for s in rows] == [
        ("label", "ラベル", "text", None),
        ("label_font_family", "フォント", "text", "label"),
        ("label_font_size", "サイズ", "number", "label"),
        ("label_color", "文字色", "color", "label"),
        ("label_background", "背景色", "color_opt", "label"),
        ("label_position", "位置", "number", "label"),
        ("label_offset", "ずれ", "number", "label"),
    ]
    by_key = {s.key: s for s in rows}
    assert by_key["label_font_family"].widget == "font_family"
    assert by_key["label_font_size"].widget == "stepper"
    assert by_key["label_font_size"].minimum == 0.01
    position = by_key["label_position"]
    assert (position.minimum, position.maximum, position.step, position.decimals) == (0, 1, 0.05, 2)
    assert by_key["label_background"].null_label == "なし"
    # 連続した 1 ブロックで、内容の位置（見た目グループより前）に置く。
    keys = [s.key for s in specs]
    start = keys.index("label")
    assert keys[start : start + 7] == [s.key for s in rows]
    assert start < keys.index("stroke")


def test_only_lines_and_connectors_have_label_rows() -> None:
    for type_name, specs in PROPERTIES.items():
        assert any(s.key == "label" for s in specs) == (type_name in _TYPES)


def test_label_look_keys_are_style_keys_but_content_and_geometry_are_not() -> None:
    look = ("label_font_family", "label_font_size", "label_color", "label_background")
    for type_name in _TYPES:
        assert set(look) <= set(styles.style_keys_for(type_name))
    for key in ("label", "label_position", "label_offset"):
        assert not styles.is_style_key(key)
    assert "label_color" not in styles.style_keys_for("text")


@pytest.mark.parametrize("type_name", _TYPES)
def test_empty_label_or_too_few_points_gives_no_text_object(type_name: str) -> None:
    from app.export.line_label import has_label, label_text_object

    obj = new_object(type_name, 1)
    assert not has_label(obj)
    assert label_text_object(obj, _PATH) is None
    obj.label = "a"
    assert has_label(obj)
    assert label_text_object(obj, _PATH[:1]) is None
    assert label_text_object(obj, []) is None
    assert not has_label(TextObject(id=2, text="a"))


def test_label_text_object_layout(qapp: Any) -> None:
    from app.export.line_label import LABEL_PAD_X, LABEL_PAD_Y, label_font, label_text_object
    from app.scene.items.text_item import default_text_size, font_for

    obj = new_object(
        "connector",
        7,
        label="yes",
        label_position=0.25,
        label_offset=15.0,
        label_font_size=24.0,
        label_color="#112233",
        label_background=None,
        opacity=0.5,
    )
    result = label_text_object(obj, _PATH)
    assert isinstance(result, TextObject)
    font = label_font(obj)
    assert font.key() == font_for(result).key()
    assert not (font.bold() or font.italic() or font.underline())
    tw, th = default_text_size("yes", font)
    assert (result.width, result.height) == (tw + 2 * LABEL_PAD_X, th + 2 * LABEL_PAD_Y)
    cx, cy = label_anchor(_PATH, 0.25, 15.0)
    assert result.x + result.width / 2 == pytest.approx(cx)
    assert result.y + result.height / 2 == pytest.approx(cy)
    assert (result.id, result.text, result.font_size) == (7, "yes", 24.0)
    assert (result.color, result.background) == ("#112233", None)
    assert (result.align, result.valign, result.opacity) == ("center", "middle", 1.0)


def test_zero_overrides_are_not_treated_as_none(qapp: Any) -> None:
    from app.export.line_label import label_text_object

    obj = new_object("line", 1, label="a", label_position=0.75, label_offset=30.0)
    result = label_text_object(obj, _PATH, position=0.0, offset=0.0)
    assert result is not None
    assert result.x + result.width / 2 == pytest.approx(0.0)
    assert result.y + result.height / 2 == pytest.approx(0.0)


def test_multiline_label_grows_the_box(qapp: Any) -> None:
    from app.export.line_label import label_text_object
    from app.export.text_outline import wrapped_lines
    from app.scene.items.text_item import font_for

    one = label_text_object(new_object("line", 1, label="abc"), _PATH)
    two = label_text_object(new_object("line", 1, label="abc\nlonger line"), _PATH)
    assert one is not None and two is not None
    assert two.height > one.height and two.width > one.width
    lines = wrapped_lines(two.text, font_for(two), two.width)
    assert [line[0] for line in lines] == ["abc", "longer line"]
