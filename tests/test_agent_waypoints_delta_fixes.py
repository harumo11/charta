"""経由点の差分レビューで出たエージェント側の小さな所見の回帰テスト。"""

from __future__ import annotations

import importlib.util
import json
import time
from pathlib import Path

import numpy as np
import pytest

from app.agent import methods, schema
from app.agent.api import AgentAPI
from app.agent.validate import AgentError
from app.model.objects import TextObject
from app.model.properties import FONT_SIZE_LIMIT
from app.scene import arrange
from app.ui.main_window import MainWindow

_ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def window(qapp):
    win = MainWindow()
    yield win
    win.close()
    win.deleteLater()


@pytest.fixture
def api(window):
    return AgentAPI(window)


def _rect(ref, x, y, w=100, h=60, **extra):
    return {"type": "rect", "ref": ref, "x": x, "y": y, "width": w, "height": h, **extra}


def _state(api):
    return json.dumps(api._document.to_dict(), sort_keys=True)


def _obj(api, oid):
    return api._document.object_by_id(oid)


def _error(call) -> dict:
    with pytest.raises(AgentError) as caught:
        call()
    return caught.value.to_dict()


# -- 所見 1: NumPy の数値 ---------------------------------------------------


@pytest.mark.parametrize("kind", [np.int64, np.float32, np.float64])
def test_numpy_numbers_are_accepted_and_stored_as_float(api, tmp_path, monkeypatch, kind):
    a, b = [o["id"] for o in api.create_objects([_rect("A", 0, 0), _rect("B", 300, 0)])["created"]]
    api.move_objects([{"id": a, "dx": kind(10), "dy": kind(0)}])
    api.move_objects([{"id": a, "to": [kind(20), kind(30)]}])
    api.move_objects([{"id": b, "relative": {"to": a, "side": "below", "gap": kind(8)}}])
    api.layout_objects([a, b], gap=kind(5), gap_y=kind(5), origin=[kind(1), kind(2)])
    api.update_objects([{"id": a, "opacity": kind(1)}])
    for oid in (a, b):
        assert type(_obj(api, oid).x) is float and type(_obj(api, oid).y) is float
    from PIL import Image

    path = tmp_path / "p.png"
    Image.new("RGB", (40, 20)).save(path)
    monkeypatch.setattr(api, "_check_path", lambda p, **_: str(p))
    created = api.place_image(str(path), x=kind(100), y=kind(100), width=kind(80))["created"]
    assert created[0]["bbox"] == [60.0, 80.0, 80.0, 40.0]
    _state(api)  # NumPy の値が残っていると保存できない。


@pytest.mark.parametrize("value", ["5", True, np.bool_(True), None, float("nan")])
def test_non_numbers_are_still_rejected(api, value):
    a = api.create_objects([_rect("A", 0, 0)])["created"][0]["id"]
    error = _error(lambda: api.move_objects([{"id": a, "dx": value}]))
    assert error["code"] == "type_mismatch"
    assert error["key"] == "dx"  # nit 1


def test_coordinate_limit_is_published(api):
    assert api.describe_state()["limits"]["coordinate_abs_max"] == 1e7


# -- 所見 3: ブリッジの force ------------------------------------------------


def test_bridge_sends_force_only_when_true(monkeypatch):
    pytest.importorskip("mcp")
    spec = importlib.util.spec_from_file_location("_bridge", _ROOT / "tools" / "charta_mcp.py")
    bridge = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(bridge)
    sent = []
    monkeypatch.setattr(bridge._conn, "call", lambda method, params: sent.append(params) or {})
    bridge.move_objects([{"id": 1, "dx": 1}])
    bridge.move_objects([{"id": 1, "dx": 1}], force=True)
    assert sent[0]["force"] is None  # None の引数は送信前に落ちる
    assert sent[1]["force"] is True


# -- 所見 2: route の別名 ----------------------------------------------------

_ROUTE = [[150, 130], [320, 130], [320, 430], [500, 430]]


def test_route_alias_on_connect_tells_to_drop_the_ends(api):
    a, b = [
        o["id"] for o in api.create_objects([_rect("A", 0, 0), _rect("B", 500, 400)])["created"]
    ]
    item = {"source_id": a, "target_id": b, "route": _ROUTE}
    (error,) = _error(lambda: api.connect_objects([item]))["errors"]
    assert "両端" in error["message"]
    assert error["suggestion"] == "waypoints"
    assert error["waypoints"] == [[320.0, 130.0], [320.0, 430.0]]
    two_points = {**item, "route": [[0, 0], [9, 9]]}
    (error,) = _error(lambda: api.connect_objects([two_points]))["errors"]
    assert "両端" in error["message"] and "waypoints" not in error


def test_route_alias_on_update_says_so_in_the_note(api):
    a, b = [
        o["id"] for o in api.create_objects([_rect("A", 0, 0), _rect("B", 500, 400)])["created"]
    ]
    c = api.connect_objects([{"source_id": a, "target_id": b}])["created"][0]["id"]
    (error,) = _error(lambda: api.update_objects([{"id": c, "route": _ROUTE}]))["errors"]
    assert "両端" in error["corrected_call"]["note"]
    (error,) = _error(lambda: api.update_objects([{"id": c, "via": _ROUTE}]))["errors"]
    assert "両端" not in error["corrected_call"]["note"] + error["message"]


def test_route_sentence_is_in_all_three_places():
    sentence = "返すrouteを書き戻すときは、両端の点を除く"
    bridge = (_ROOT / "tools" / "charta_mcp.py").read_text("utf-8").replace("`", "")
    connect = methods.METHOD_SPECS["connect_objects"]
    for text in (schema._WAYPOINTS_NOTE, bridge, " ".join(connect.notes)):
        assert sentence in "".join(text.split())


# -- 所見 4: ロック済みを書き換える修正案 --------------------------------------


def _fixes(api, async_=False):
    if not async_:
        return api.critique()["findings"]
    from PySide6.QtWidgets import QApplication

    job = api.critique(async_=True)["job"]["job_id"]
    for _ in range(2000):
        state = api.get_job(job)
        if state.get("result"):
            return state["result"]["findings"]
        time.sleep(0.005)
        QApplication.processEvents()
    raise AssertionError("critique が終わらない")


@pytest.mark.parametrize("async_", [False, True])
def test_no_update_or_order_fix_for_locked_objects(api, async_):
    items = [
        _rect("ghost", 100, 100, fill=None),  # invisible -> update_objects
        {"type": "text", "x": 600, "y": 600, "text": "hidden", "name": "t"},
        _rect("cover", 560, 560, 300, 200),  # occluded -> order_objects
    ]
    ghost, text, _cover = [o["id"] for o in api.create_objects(items)["created"]]
    before = {
        f["id"]: f["corrected_call"]["tool"] for f in _fixes(api, async_) if "corrected_call" in f
    }
    assert before[ghost] == "update_objects" and before[text] == "order_objects"
    api.update_objects([{"ids": [ghost, text], "locked": True}])
    after = [f for f in _fixes(api, async_) if f["id"] in (ghost, text)]
    assert {f["id"] for f in after} == {ghost, text}  # 所見は残る
    assert not [f for f in after if "corrected_call" in f]


def test_locked_rear_label_moves_the_front_one(api):
    lines = [
        {"type": "line", "p1": [100, 500], "p2": [900, 500], "label": "first label"},
        {"type": "line", "p1": [100, 505], "p2": [900, 505], "label": "second label"},
    ]
    rear, front = [o["id"] for o in api.create_objects(lines)["created"]]
    api.update_objects([{"id": rear, "locked": True}])
    findings = api.critique()["findings"]
    calls = [f["corrected_call"] for f in findings if "corrected_call" in f]
    assert calls
    for call in calls:
        assert [i["id"] for i in call["arguments"]["items"]] == [front]
    pair = [f for f in findings if f.get("other_part") == "label" and f["id"] == rear]
    assert pair and "ロック" in pair[0]["corrected_call"]["note"]


# -- 所見 6: 文字サイズの上限 --------------------------------------------------


@pytest.mark.parametrize(
    "type_name, key",
    [("text", "font_size"), ("math", "font_size"), ("line", "label_font_size")],
)
def test_huge_font_size_is_rejected(api, type_name, key):
    item = {
        "text": {"type": "text", "x": 0, "y": 0, "text": "a"},
        "math": {"type": "math", "x": 0, "y": 0, "latex": "x"},
        "line": {"type": "line", "p1": [0, 0], "p2": [100, 0], "label": "a"},
    }[type_name]
    oid = api.create_objects([item])["created"][0]["id"]
    before = _state(api)
    (error,) = _error(lambda: api.update_objects([{"id": oid, key: 5e4}]))["errors"]
    assert error["code"] == "out_of_range" and error["maximum"] == FONT_SIZE_LIMIT
    assert _state(api) == before
    assert _error(lambda: api.create_objects([{**item, key: 5e4}]))["errors"]


def test_font_for_clamps_values_from_a_hand_written_file(qapp):
    from app.scene.items.text_item import font_for

    def px(size):
        return font_for(TextObject(id=1, font_size=size)).pixelSize()

    assert px(5e4) == px(1e9) == px(FONT_SIZE_LIMIT) == 6667
    assert px(4999.0) == 6665
    assert px(18.0) == 24


# -- 所見 7: set_artboard / columns / place_image ------------------------------


@pytest.mark.parametrize(
    "kwargs",
    [
        {"width_mm": float("nan")},
        {"width_mm": float("inf")},
        {"width_mm": -1e7},
        {"width_mm": 0},
        {"width_mm": 1e9},
        {"width_px": 3e9},
        {"width_px": 0},
        {"height_px": 20001},
        {"target_dpi": 3e9},
        {"target_dpi": 71},
        {"width_px": 800, "target_dpi": float("nan")},
    ],
)
def test_set_artboard_validates_before_applying(api, kwargs):
    before = _state(api)
    error = _error(lambda: api.set_artboard(**kwargs))
    assert error["code"] in ("out_of_range", "type_mismatch")
    assert _state(api) == before


def test_set_artboard_accepts_the_limits(api):
    api.set_artboard(width_px=20000, height_px=1, width_mm=7056.0, target_dpi=1200)
    api.set_artboard(target_dpi=72, width_px=np.int64(640))
    assert api._document.artboard.width_px == 640


@pytest.mark.parametrize("columns", [float("nan"), float("inf"), 2.5, "3", True])
def test_bad_columns_are_validation_errors(api, columns):
    ids = [o["id"] for o in api.create_objects([_rect("A", 0, 0), _rect("B", 9, 9)])["created"]]
    before = _state(api)
    assert _error(lambda: api.layout_objects(ids, mode="grid", columns=columns))["code"]
    assert _state(api) == before


def test_huge_columns_do_not_loop_over_empty_columns(monkeypatch):
    def bounded(*args):
        assert max(args) <= 1000, args
        return range(*args)

    monkeypatch.setattr(arrange, "range", bounded, raising=False)
    boxes = {1: (0.0, 0.0, 10.0, 10.0), 2: (50.0, 0.0, 10.0, 10.0)}
    huge = arrange.layout_positions(boxes, [1, 2], "grid", columns=10**6)
    assert huge == arrange.layout_positions(boxes, [1, 2], "grid", columns=2)


@pytest.mark.parametrize("width", [0, -20])
def test_place_image_rejects_non_positive_width(api, tmp_path, monkeypatch, width):
    from PIL import Image

    path = tmp_path / "p.png"
    Image.new("RGB", (40, 20)).save(path)
    monkeypatch.setattr(api, "_check_path", lambda p, **_: str(p))
    before = _state(api)
    assert _error(lambda: api.place_image(str(path), width=width))["code"] == "out_of_range"
    assert _state(api) == before


# -- 所見 8: ロックの説明 ------------------------------------------------------


def test_lock_texts_match_the_behaviour(api):
    a, b, c = [
        o["id"]
        for o in api.create_objects([_rect("A", 0, 0), _rect("B", 200, 50), _rect("C", 400, 90)])[
            "created"
        ]
    ]
    api.update_objects([{"id": a, "locked": True}])
    # 挙動（変えていない）
    for call in (
        lambda: api.update_objects([{"id": a, "opacity": 0.5}]),
        lambda: api.apply_style([a], {"stroke_width": 3}),
        lambda: api.move_objects([{"id": a, "dx": 1}]),
    ):
        assert _error(call)["errors"][0]["code"] == "locked"
    assert [m["id"] for m in api.arrange_objects([a, b, c], "top")["moved"]] == [c]
    assert a not in [r["id"] for r in api.order_objects([a, b], "front")["reordered"]]
    api.order_objects([a, b], "group", force=True)
    assert a in api.order_objects([a, b], "ungroup")["ungrouped"]
    assert api.delete_objects([a])["deleted"] == [a]
    # 説明
    (trap,) = [t for t in schema.TRAPS if t.startswith("locked=true")]
    for word in ("delete_objects", "ungroup", "layout_objects", "除いて"):
        assert word in trap
    for name in ("delete_objects", "order_objects", "arrange_objects"):
        assert "ロック" in " ".join(methods.METHOD_SPECS[name].notes)
