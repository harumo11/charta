"""文字サイズの ▲▼ ボタン（`PropSpec.widget="stepper"`、要望1・2026-10-30）。

ボタンは spin の `stepUp/stepDown` を呼ぶだけで、コミットは spin 既存の
`valueChanged` ハンドラ（mergeWith・箱の追従）を通る。その契約を固定する。
"""

from __future__ import annotations

from typing import Any

import pytest
import shiboken6
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QDoubleSpinBox, QToolButton

from app.commands.commands import AddObjectCommand
from app.model.objects import MathObject, TextObject
from app.model.properties import PROPERTIES
from app.ui.main_window import MainWindow


@pytest.fixture
def window(qapp: Any) -> Any:
    w = MainWindow()
    w.resize(900, 700)
    w.show()
    yield w
    if shiboken6.isValid(w):
        w.close()


def _add(window: Any, obj: Any) -> Any:
    window.undo_stack.push(AddObjectCommand(window.scene.document, obj))
    return obj


def _select(window: Any, qapp: Any, *objs: Any) -> None:
    window.scene.clearSelection()
    for o in objs:
        window.scene.item_for(o).setSelected(True)
    qapp.processEvents()


def _text(window: Any, size: float = 12.0, text: str = "A") -> TextObject:
    return _add(
        window,
        TextObject(
            id=window.scene.document.new_id(),
            text=text,
            x=10.0,
            y=10.0,
            width=60.0,
            height=30.0,
            font_size=size,
        ),
    )


def _buttons(window: Any) -> tuple[QToolButton, QToolButton]:
    pair = window.property_panel.stepper_buttons_for("font_size")
    assert pair is not None
    return pair


def test_text_up_adds_one_point_and_one_undo_reverts(window: Any, qapp: Any) -> None:
    t = _text(window)
    _select(window, qapp, t)
    up, _down = _buttons(window)
    idx = window.undo_stack.index()
    up.click()
    assert t.font_size == pytest.approx(13.0)
    assert window.undo_stack.index() == idx + 1
    window.undo_stack.undo()
    assert t.font_size == pytest.approx(12.0)


def test_math_up_down(window: Any, qapp: Any) -> None:
    m = _add(
        window,
        MathObject(
            id=window.scene.document.new_id(),
            x=0.0,
            y=0.0,
            width=60.0,
            height=40.0,
            latex="x^2",
            font_size=18.0,
        ),
    )
    _select(window, qapp, m)
    up, down = _buttons(window)
    idx = window.undo_stack.index()
    up.click()
    assert m.font_size == pytest.approx(19.0)
    down.click()
    down.click()
    assert m.font_size == pytest.approx(17.0)
    # ▲▼▼ は 1 ジェスチャ 1 undo に統合される（undo 1 回で元のサイズ）。
    assert window.undo_stack.index() == idx + 1
    window.undo_stack.undo()
    assert m.font_size == pytest.approx(18.0)
    assert m in window.scene.document.objects


def test_multi_select_up_changes_both(window: Any, qapp: Any) -> None:
    t1 = _text(window, 12.0)
    t2 = _text(window, 12.0, "B")
    _select(window, qapp, t1, t2)
    up, _down = _buttons(window)
    idx = window.undo_stack.index()
    up.click()
    assert (t1.font_size, t2.font_size) == (pytest.approx(13.0), pytest.approx(13.0))
    assert window.undo_stack.index() == idx + 1
    window.undo_stack.undo()
    assert (t1.font_size, t2.font_size) == (pytest.approx(12.0), pytest.approx(12.0))


def test_multi_select_mixed_steps_each_value_relatively(window: Any, qapp: Any) -> None:
    """混在のとき ▲ は各オブジェクトの現在値から +1（全員を 1 つの値へそろえない）。

    以前は混在表示のスピンの内部 value() が 0.0 のままで、2 回目の ▲ で全員が
    1.0pt になっていた。ボタンとキーボード ↑ の両方で固定する。
    """
    for use_button in (True, False):
        t1 = _text(window, 12.0)
        t2 = _text(window, 20.0, "B")
        _select(window, qapp, t1, t2)
        spin = window.property_panel.field_widget_for("font_size")
        idx = window.undo_stack.index()
        for _ in range(3):
            if use_button:
                _buttons(window)[0].click()
            else:
                spin.setFocus()
                QTest.keyClick(spin, Qt.Key.Key_Up)
        assert (t1.font_size, t2.font_size) == (pytest.approx(15.0), pytest.approx(23.0))
        assert window.undo_stack.index() == idx + 1
        window.undo_stack.undo()
        assert (t1.font_size, t2.font_size) == (pytest.approx(12.0), pytest.approx(20.0))


def test_multi_mixed_math_steps_relatively(window: Any, qapp: Any) -> None:
    ms = [
        _add(
            window,
            MathObject(
                id=window.scene.document.new_id(),
                x=0.0,
                y=0.0,
                width=60.0,
                height=40.0,
                latex="x^2",
                font_size=size,
            ),
        )
        for size in (14.0, 18.0)
    ]
    _select(window, qapp, *ms)
    up, down = _buttons(window)
    up.click()
    up.click()
    down.click()
    assert [m.font_size for m in ms] == [pytest.approx(15.0), pytest.approx(19.0)]


@pytest.mark.parametrize(("key", "values"), [("stroke_width", (3.0, 6.0)), ("opacity", (0.5, 0.8))])
def test_multi_mixed_other_number_rows_keep_their_values(
    window: Any, qapp: Any, key: str, values: tuple[float, float]
) -> None:
    from app.model.objects import RectObject

    rects = [
        _add(
            window,
            RectObject(
                id=window.scene.document.new_id(),
                x=0.0,
                y=0.0,
                width=40.0,
                height=40.0,
                stroke="#000000",
                **{key: v},
            ),
        )
        for v in values
    ]
    _select(window, qapp, *rects)
    spin = window.property_panel.field_widget_for(key)
    step = spin.singleStep()
    spin.setFocus()
    for _ in range(2):
        QTest.keyClick(spin, Qt.Key.Key_Up)
    got = [getattr(r, key) for r in rects]
    assert got[0] != got[1]
    assert got == [pytest.approx(min(v + 2 * step, spin.maximum())) for v in values]


def test_down_clamps_at_minimum(window: Any, qapp: Any) -> None:
    t = _text(window, 1.0)
    _select(window, qapp, t)
    _up, down = _buttons(window)
    for _ in range(5):
        down.click()
    spin = window.property_panel.field_widget_for("font_size")
    # スピンの最小は spec の 0.01 を桁数（小数第1位）へ切り上げた 0.1。0.0 は
    # スキーマ違反でエージェントの検証に弾かれる。
    assert spin.minimum() == pytest.approx(0.1)
    assert t.font_size == pytest.approx(0.1)
    assert t.font_size >= next(s for s in PROPERTIES["text"] if s.key == "font_size").minimum


def test_spin_bounds_stay_inside_spec(window: Any, qapp: Any) -> None:
    """全 number spec で、単一/複数選択のスピンの範囲が spec の外へ出ない。"""
    from app.model.objects import OBJECT_REGISTRY

    for typ, specs in PROPERTIES.items():
        if typ not in OBJECT_REGISTRY:
            continue
        objs = []
        for _ in range(2):
            o = OBJECT_REGISTRY[typ](id=window.scene.document.new_id())
            objs.append(_add(window, o))
        for sel in (objs[:1], objs):
            _select(window, qapp, *sel)
            for spec in specs:
                if spec.kind != "number":
                    continue
                if spec.key not in window.property_panel.keys_in_form():
                    continue  # requires で隠れた行
                spin = window.property_panel.field_widget_for(spec.key)
                if not isinstance(spin, QDoubleSpinBox):
                    continue
                if spec.minimum is not None:
                    assert spin.minimum() >= spec.minimum - 1e-9, (typ, spec.key)
                if spec.maximum is not None:
                    assert spin.maximum() <= spec.maximum + 1e-9, (typ, spec.key)


def test_stepper_button_icon_is_not_squashed_by_padding(window: Any, qapp: Any) -> None:
    t = _text(window)
    _select(window, qapp, t)
    up, _down = _buttons(window)
    assert up.objectName() == "propertyStepperButton"
    img = up.grab().toImage()
    bg = img.pixelColor(0, 0)
    xs, ys = [], []
    for y in range(img.height()):
        for x in range(img.width()):
            c = img.pixelColor(x, y)
            if abs(c.red() - bg.red()) + abs(c.green() - bg.green()) > 60:
                xs.append(x)
                ys.append(y)
    assert xs and max(xs) - min(xs) + 1 >= 6


def test_box_height_follows_font_size(window: Any, qapp: Any) -> None:
    t = _text(window, 12.0)
    _select(window, qapp, t)
    up, _ = _buttons(window)
    h0 = t.height
    for _ in range(12):
        up.click()
    assert t.font_size == pytest.approx(24.0)
    assert t.height > h0


def test_field_widget_is_still_the_spin(window: Any, qapp: Any) -> None:
    t = _text(window)
    _select(window, qapp, t)
    panel = window.property_panel
    assert isinstance(panel.field_widget_for("font_size"), QDoubleSpinBox)
    # 他の数値行にはボタンを付けない
    assert panel.stepper_buttons_for("x") is None
    up, down = _buttons(window)
    for b, tip in ((up, "大きく"), (down, "小さく")):
        assert b.focusPolicy() == Qt.FocusPolicy.NoFocus
        assert b.autoRepeat()
        assert b.toolTip() == tip


def test_only_font_size_specs_use_stepper() -> None:
    users = {
        (typ, s.key) for typ, specs in PROPERTIES.items() for s in specs if s.widget == "stepper"
    }
    labels = {(typ, "label_font_size") for typ in ("line", "arrow", "connector")}
    assert users == {("text", "font_size"), ("math", "font_size")} | labels


def _wheel_down(spin: Any) -> None:
    from PySide6.QtCore import QPoint, QPointF
    from PySide6.QtGui import QWheelEvent

    pos = QPointF(spin.rect().center())
    ev = QWheelEvent(
        pos,
        spin.mapToGlobal(pos),
        QPoint(0, 0),
        QPoint(0, -120),
        Qt.MouseButton.NoButton,
        Qt.KeyboardModifier.NoModifier,
        Qt.ScrollPhase.NoScrollPhase,
        False,
    )
    from PySide6.QtWidgets import QApplication

    QApplication.sendEvent(spin, ev)


@pytest.mark.parametrize("via", ["key", "wheel"])
def test_multi_mixed_down_works_when_hidden_value_sits_at_minimum(
    window: Any, qapp: Any, via: str
) -> None:
    """混在の隠れた value() は最小値に張り付く。↓/ホイール下も ▼ ボタンと同様に効く。

    素の stepEnabled だと StepDown が無効で、keyPress/wheel は stepBy に届かなかった
    （S1-R2-1）。font_size（min 0.01 > 0 の行）・opacity（min 0）・幅で固定する。
    """
    from app.model.objects import RectObject

    t1, t2 = _text(window, 12.0), _text(window, 20.0, "B")
    _select(window, qapp, t1, t2)
    spin = window.property_panel.field_widget_for("font_size")
    spin.setFocus()
    idx = window.undo_stack.index()
    if via == "key":
        QTest.keyClick(spin, Qt.Key.Key_Down)
    else:
        _wheel_down(spin)
    assert (t1.font_size, t2.font_size) == (pytest.approx(11.0), pytest.approx(19.0))
    assert window.undo_stack.index() == idx + 1

    rects = [
        _add(
            window,
            RectObject(
                id=window.scene.document.new_id(),
                x=0.0,
                y=0.0,
                width=40.0,
                height=40.0,
                opacity=o,
            ),
        )
        for o in (0.5, 1.0)
    ]
    _select(window, qapp, *rects)
    op = window.property_panel.field_widget_for("opacity")
    op.setFocus()
    step = op.singleStep()
    if via == "key":
        QTest.keyClick(op, Qt.Key.Key_Down)
    else:
        _wheel_down(op)
    assert [r.opacity for r in rects] == [pytest.approx(0.5 - step), pytest.approx(1.0 - step)]


def test_mixed_spin_step_enabled_both_directions() -> None:
    from app.panels.property_panel import _MixedDoubleSpinBox, _MixedSpinBox

    for cls in (_MixedDoubleSpinBox, _MixedSpinBox):
        sp = cls()
        sp.setRange(0, 10)
        sp.mixed = True
        sp.setValue(0)
        flags = sp.stepEnabled()
        assert flags & cls.StepEnabledFlag.StepUpEnabled
        assert flags & cls.StepEnabledFlag.StepDownEnabled
        sp.mixed = False
        assert not (sp.stepEnabled() & cls.StepEnabledFlag.StepDownEnabled)
