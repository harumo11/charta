"""プロパティパネルのラベル行（単一選択の書式・ずれ、複数選択の共通行）。"""

from __future__ import annotations

import subprocess
import sys
import textwrap
from pathlib import Path
from typing import Any

import pytest
import shiboken6
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QDoubleSpinBox

from app.commands.commands import AddObjectCommand, SetPropertyCommand
from app.model.objects import new_object
from app.ui.main_window import MainWindow

_COMMON = (
    "label_font_family",
    "label_font_size",
    "label_bold",
    "label_italic",
    "label_color",
    "label_background",
    "label_position",
    "label_offset",
)


@pytest.fixture
def window(qapp: Any) -> Any:
    w = MainWindow()
    w.show()
    QApplication.processEvents()
    yield w
    if shiboken6.isValid(w):
        w.close()


def _add(window: Any, type_name: str, **kwargs: Any) -> Any:
    document = window.scene.document
    if type_name in ("line", "arrow"):
        kwargs = {"p1": [100.0, 100.0], "p2": [400.0, 100.0], **kwargs}
    elif type_name == "connector":
        kwargs = {
            "source_id": None,
            "target_id": None,
            "source_point": [100.0, 300.0],
            "target_point": [400.0, 300.0],
            **kwargs,
        }
    else:
        kwargs = {"x": 0.0, "y": 0.0, "width": 50.0, "height": 40.0, **kwargs}
    obj = new_object(type_name, id=document.new_id(), **kwargs)
    window.undo_stack.push(AddObjectCommand(document, obj))
    return obj


def _select(window: Any, *objs: Any) -> Any:
    window.scene.select_exactly(list(objs))
    QApplication.processEvents()
    return window.property_panel


def _label_keys(panel: Any) -> set[str]:
    return {k for k in panel.keys_in_form() if k.startswith("label")}


def _spins(panel: Any, key: str) -> list[QDoubleSpinBox]:
    return panel.field_widget_for(key).findChildren(QDoubleSpinBox)


def _type(spin: QDoubleSpinBox, text: str) -> None:
    spin.setFocus()
    spin.selectAll()
    QTest.keyClicks(spin, text)
    QTest.keyClick(spin, Qt.Key.Key_Return)
    QApplication.processEvents()


# -- 単一選択 -----------------------------------------------------------------


@pytest.mark.parametrize("type_name", ["line", "arrow", "connector"])
def test_label_rows_appear_only_with_a_visible_label(window: Any, type_name: str) -> None:
    obj = _add(window, type_name, label="　 \n ")
    panel = _select(window, obj)
    assert _label_keys(panel) == {"label"}

    window.undo_stack.push(SetPropertyCommand(window.scene.document, obj, "label", "a", obj.label))
    QApplication.processEvents()
    assert _label_keys(panel) == {"label", *_COMMON}
    assert panel.row_for_key("label_bold") == panel.row_for_key("label_italic")
    assert panel.label_widget_for("label_bold").text() == "書式"

    window.undo_stack.undo()
    QApplication.processEvents()
    assert _label_keys(panel) == {"label"}


def test_each_toggle_click_is_one_undo_entry(window: Any) -> None:
    obj = _add(window, "arrow", label="a")
    panel = _select(window, obj)
    start = window.undo_stack.index()
    button = panel.field_widget_for("label_italic")
    button.click()
    button.click()
    assert obj.label_italic is False
    assert window.undo_stack.index() == start + 2
    assert window.undo_stack.undoText() == "斜体を変更"
    window.undo_stack.undo()
    assert obj.label_italic is True and button.isChecked()


def test_offset_spins_merge_among_themselves_but_not_with_the_endpoints(window: Any) -> None:
    obj = _add(window, "line", label="a")
    panel = _select(window, obj)
    start = window.undo_stack.index()

    _spins(panel, "p1")[0].setValue(120.0)
    x, y = _spins(panel, "label_offset")
    y.stepDown()
    y.stepDown()
    x.stepUp()
    assert obj.label_offset == [1.0, -2.0]
    assert window.undo_stack.index() == start + 2

    window.undo_stack.undo()
    assert obj.label_offset == [0.0, 0.0] and obj.p1 == [120.0, 100.0]
    assert [s.value() for s in (x, y)] == [0.0, 0.0]


# -- 複数選択 -----------------------------------------------------------------


@pytest.mark.parametrize("types", [("line", "connector"), ("arrow", "arrow")])
def test_labelled_lines_share_the_label_rows(window: Any, types: tuple[str, str]) -> None:
    objs = [_add(window, t, label="a") for t in types]
    panel = _select(window, *objs)
    assert _label_keys(panel) == set(_COMMON)
    assert panel.row_for_key("label_bold") == panel.row_for_key("label_italic")


@pytest.mark.parametrize(
    "specs",
    [
        [("arrow", {"label": "a"}), ("rect", {})],
        [("arrow", {"label": "a"}), ("arrow", {})],
        [("line", {"label": "a"}), ("connector", {"label": "　"})],
    ],
)
def test_no_label_rows_unless_every_object_has_a_label(
    window: Any, specs: list[tuple[str, dict[str, Any]]]
) -> None:
    panel = _select(window, *[_add(window, t, **kw) for t, kw in specs])
    assert _label_keys(panel) == set()


def test_mask_rows_follow_the_same_rule(window: Any) -> None:
    def image(**kwargs: Any) -> Any:
        return _add(window, "image", src="assets/none.png", **kwargs)

    masked = [image(mask_src="assets/m.png"), image(mask_src="assets/m.png")]
    mask_keys = {"mask_color", "mask_opacity", "mask_enabled"}
    assert mask_keys <= set(_select(window, *masked).keys_in_form())
    assert not mask_keys & set(_select(window, masked[0], image()).keys_in_form())


def test_bulk_changes_are_one_undo_entry_each(window: Any) -> None:
    a = _add(window, "line", label="a")
    b = _add(window, "connector", label="b", label_bold=True)
    panel = _select(window, a, b)
    stack = window.undo_stack

    def one_entry(action: Any, key: str, expected: Any) -> None:
        start = stack.index()
        before = (getattr(a, key), getattr(b, key))
        action()
        QApplication.processEvents()
        assert (getattr(a, key), getattr(b, key)) == (expected, expected)
        assert stack.index() == start + 1
        stack.undo()
        assert (getattr(a, key), getattr(b, key)) == before
        stack.redo()

    bold = panel.field_widget_for("label_bold")
    assert not bold.isChecked() and "混在" in bold.toolTip()
    one_entry(bold.click, "label_bold", True)
    one_entry(panel.field_widget_for("label_italic").click, "label_italic", True)
    color = panel.field_widget_for("label_color")
    one_entry(lambda: color.color_chosen.emit("#FF0000"), "label_color", "#FF0000")
    background = panel.field_widget_for("label_background")
    one_entry(lambda: background.color_chosen.emit(None), "label_background", None)
    family = panel.field_widget_for("label_font_family")
    one_entry(
        lambda: family.family_chosen.emit("DejaVu Serif"), "label_font_family", "DejaVu Serif"
    )


def test_mixed_font_size_steps_are_relative_and_merge(window: Any) -> None:
    a = _add(window, "line", label="a", label_font_size=12.0)
    b = _add(window, "arrow", label="b", label_font_size=30.0)
    panel = _select(window, a, b)
    spin = panel.field_widget_for("label_font_size")
    assert spin.text() == "混在"
    start = window.undo_stack.index()
    up, _down = panel.stepper_buttons_for("label_font_size")
    up.click()
    up.click()
    assert (a.label_font_size, b.label_font_size) == (14.0, 32.0)
    assert window.undo_stack.index() == start + 1
    window.undo_stack.undo()
    assert (a.label_font_size, b.label_font_size) == (12.0, 30.0)


def test_typing_the_lower_bound_into_a_mixed_position_applies_it(window: Any) -> None:
    a = _add(window, "line", label="a", label_position=0.2)
    b = _add(window, "arrow", label="b", label_position=0.8)
    panel = _select(window, a, b)
    spin = panel.field_widget_for("label_position")
    assert spin.text() == "混在"
    start = window.undo_stack.index()
    _type(spin, "0")
    assert (a.label_position, b.label_position) == (0.0, 0.0)
    assert window.undo_stack.index() == start + 1


def test_leaving_an_untouched_mixed_spin_changes_nothing(window: Any) -> None:
    a = _add(window, "line", label="a", label_position=0.2)
    b = _add(window, "arrow", label="b", label_position=0.8)
    panel = _select(window, a, b)
    start = window.undo_stack.index()
    spin = panel.field_widget_for("label_position")
    spin.setFocus()
    QTest.keyClick(spin, Qt.Key.Key_Return)
    panel.field_widget_for("label_color").setFocus()
    assert window.undo_stack.index() == start
    assert (a.label_position, b.label_position) == (0.2, 0.8)


def test_offset_components_are_edited_independently(window: Any) -> None:
    a = _add(window, "line", label="a", label_offset=[0.0, -20.0])
    b = _add(window, "connector", label="b", label_offset=[5.0, 20.0])
    panel = _select(window, a, b)
    x, y = _spins(panel, "label_offset")
    assert (x.text(), y.text()) == ("混在", "混在")
    start = window.undo_stack.index()

    _type(y, "0")  # 全員を線の高さへ。x はそれぞれのまま
    assert (a.label_offset, b.label_offset) == ([0.0, 0.0], [5.0, 0.0])
    x.stepUp()  # 混在中は相対ステップ
    x.stepUp()
    assert (a.label_offset, b.label_offset) == ([2.0, 0.0], [7.0, 0.0])
    assert window.undo_stack.index() == start + 1

    window.undo_stack.undo()
    QApplication.processEvents()
    assert (a.label_offset, b.label_offset) == ([0.0, -20.0], [5.0, 20.0])
    assert (x.text(), y.text()) == ("混在", "混在")


def test_rows_follow_labels_changed_from_outside_and_keep_focus(window: Any) -> None:
    a = _add(window, "line", label="a")
    b = _add(window, "arrow", label="b")
    panel = _select(window, a, b)
    panel.field_widget_for("stroke_width").setFocus()

    window.undo_stack.push(SetPropertyCommand(window.scene.document, b, "label", "", "b"))
    QApplication.processEvents()
    assert _label_keys(panel) == set()
    assert QApplication.focusWidget() is panel.field_widget_for("stroke_width")

    window.undo_stack.undo()
    QApplication.processEvents()
    assert _label_keys(panel) == set(_COMMON)
    assert QApplication.focusWidget() is panel.field_widget_for("stroke_width")


_STRESS = """
    import faulthandler, gc, os, sys
    import shiboken6
    faulthandler.enable()
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication, QDoubleSpinBox
    app = QApplication([])
    from app.commands.commands import AddObjectCommand, SetPropertyCommand
    from app.model.objects import new_object
    from app.ui.main_window import MainWindow

    w = MainWindow()
    w.show()
    doc = w.scene.document
    objs = []
    for y, size in ((100.0, 12.0), (300.0, 30.0)):
        o = new_object("arrow", id=doc.new_id(), p1=[100.0, y], p2=[400.0, y],
                       label="a", label_font_size=size)
        w.undo_stack.push(AddObjectCommand(doc, o))
        objs.append(o)
    w.scene.select_exactly(objs)
    panel = w.property_panel
    keys = ("label_font_size", "label_bold", "label_offset", "label_color")
    for i in range(100):
        app.processEvents()
        assert "label_offset" in panel.keys_in_form(), i
        widget = panel.field_widget_for(keys[i % len(keys)])
        widget.setFocus()
        spins = widget.findChildren(QDoubleSpinBox) or (
            [widget] if isinstance(widget, QDoubleSpinBox) else [])
        if spins:  # 未確定の入力を残したまま行を消す
            spins[0].selectAll()
            QTest.keyClicks(spins[0], "7")
        w.undo_stack.push(SetPropertyCommand(doc, objs[1], "label", "", "a", mergeable=False))
        app.processEvents()
        assert "label_offset" not in panel.keys_in_form(), i
        w.undo_stack.undo()
        app.processEvents()
        w.undo_stack.redo()
        app.processEvents()
        w.undo_stack.undo()
        app.processEvents()

        # パネル自身の push 中に行構成が変わる（再入）: 発火中の部品は壊さず、後で作り直す。
        button = panel.field_widget_for("label_bold")
        def reenter(_checked):
            button.toggled.disconnect(reenter)
            panel._push(SetPropertyCommand(doc, objs[1], "label", "", "a", mergeable=False))
            assert shiboken6.isValid(button), i
            assert "label_bold" in panel.keys_in_form(), i
        button.toggled.connect(reenter)
        button.click()
        app.processEvents()
        assert "label_bold" not in panel.keys_in_form(), i
        w.undo_stack.undo()
        gc.collect()
    print("done", flush=True)
    os._exit(0)
"""


def test_rebuilding_the_multi_form_repeatedly_does_not_crash(tmp_path: Path) -> None:
    root = Path(__file__).resolve().parents[1]
    result = subprocess.run(
        [sys.executable, "-u", "-c", textwrap.dedent(_STRESS)],
        cwd=root,
        env={
            "QT_QPA_PLATFORM": "offscreen",
            "CHARTA_CONFIG_DIR": str(tmp_path),
            "PATH": "/usr/bin:/bin",
        },
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert result.returncode == 0 and "done" in result.stdout, result.stderr[-3000:]
