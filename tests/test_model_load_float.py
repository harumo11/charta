"""手編集の project.json の壊れた float 値を、読み込みで既定値にする（GRID-5）。"""

from __future__ import annotations

import json
import warnings
from dataclasses import fields
from typing import Any

import numpy as np
import pytest

from app.export.png_exporter import render_artboard_image
from app.export.svg_exporter import document_to_svg
from app.model.document import Artboard, Document
from app.model.objects import OBJECT_REGISTRY, BaseObject

_CASES = [
    (type_name, f.name, f.default)
    for type_name, cls in OBJECT_REGISTRY.items()
    for f in fields(cls)
    if f.type == "float"
]

#: 値が描画に使われるようにする最小限の内容。
_CONTENT: dict[str, dict[str, Any]] = {
    "rect": {"stroke": "#000000"},
    "ellipse": {"stroke": "#000000"},
    "line": {"p2": [50.0, 40.0], "label": "a"},
    "arrow": {"p2": [50.0, 40.0], "arrow_end": "triangle", "label": "a"},
    "freehand": {"points": [[0.0, 0.0], [1.0, 1.0]]},
    "text": {"text": "a"},
    "math": {"latex": "x"},
    "connector": {"target_point": [50.0, 40.0], "label": "a"},
    "curve": {"points": [[0.0, 0.0], [0.5, 1.0], [1.0, 0.0]]},
    "grid": {"stroke": "#000000", "cell_stroke": "#000000"},
}


def _object_dict(type_name: str, **kw: Any) -> dict[str, Any]:
    base = {"id": 1, "type": type_name, "x": 10.0, "y": 10.0, "width": 60.0, "height": 50.0}
    return {**base, **_CONTENT.get(type_name, {}), **kw}


@pytest.mark.parametrize("bad", [None, "x", float("nan"), True], ids=["null", "str", "nan", "bool"])
@pytest.mark.parametrize(("type_name", "key", "default"), _CASES)
def test_bad_float_loads_as_default_and_exports(
    qapp: Any, type_name: str, key: str, default: float, bad: Any
) -> None:
    data = Document(artboard=Artboard(width_px=100, height_px=80)).to_dict()
    data["objects"] = [_object_dict(type_name, **{key: bad})]
    with pytest.warns(UserWarning) as caught:
        document = Document.from_dict(json.loads(json.dumps(data)))
    assert len(caught) == 1
    assert "id=1" in str(caught[0].message) and key in str(caught[0].message)
    assert getattr(document.objects[0], key) == default
    document_to_svg(document)
    assert not render_artboard_image(document).isNull()


def test_valid_values_round_trip_unchanged_without_warnings() -> None:
    source = _object_dict("grid", x=10, width=60, cell_gap=0, opacity=1)
    first = BaseObject.from_dict(source).to_dict()
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        second = BaseObject.from_dict(first).to_dict()
    assert json.dumps(first) == json.dumps(second)
    assert type(first["x"]) is int and type(first["cell_gap"]) is int


def test_one_warning_names_every_bad_key() -> None:
    with pytest.warns(UserWarning) as caught:
        BaseObject.from_dict({"id": 7, "type": "rect", "x": None, "stroke_width": "2"})
    assert len(caught) == 1
    assert all(s in str(caught[0].message) for s in ("id=7", "x", "stroke_width"))


@pytest.mark.parametrize("value", [np.float32(3.5), np.int64(4)])
def test_numpy_scalars_are_kept_without_warnings(value: Any) -> None:
    """複製・貼付も `from_dict` を通る。`charta_exec` が書いた NumPy の値は残す。"""
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        obj = BaseObject.from_dict({"id": 1, "type": "rect", "x": value})
    assert obj.x == value
