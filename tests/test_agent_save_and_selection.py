"""エージェント API の保存（画像の引き継ぎ）と選択（選べなかった id の報告）。"""

from __future__ import annotations

import json
import os
import re
import shutil
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from PIL import Image

from app.agent.api import AgentAPI
from app.agent.validate import AgentError
from app.commands.commands import SetPropertyCommand
from app.model.serialize import load_document, resolve_asset_path, save_mask_png
from app.ui.main_window import MainWindow


@pytest.fixture
def window(qapp: Any) -> Any:
    import shiboken6

    w = MainWindow()
    w.show()
    yield w
    if shiboken6.isValid(w):
        w.close()


@pytest.fixture
def api(window: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> AgentAPI:
    monkeypatch.setenv("CHARTA_AGENT_PATHS", str(tmp_path))
    return AgentAPI(window)


def _place(api: AgentAPI, tmp_path: Path) -> int:
    png = tmp_path / "src.png"
    Image.new("RGB", (40, 30), "red").save(png)
    return api.place_image(str(png))["created"][0]["id"]


def _add_mask(window: Any, oid: int) -> None:
    document = window.scene.document
    obj = document.object_by_id(oid)
    src = save_mask_png(document, np.full((30, 40), 255, dtype=np.uint8))
    window.undo_stack.push(SetPropertyCommand(document, obj, "mask_src", src, None))
    assert obj.mask_src == src


def _assets(project: Path) -> set[str]:
    return {p.name for p in (project / "assets").iterdir()}


def _assert_images_resolve(project: Path) -> None:
    document = load_document(project)
    images = [o for o in document.objects if o.type == "image"]
    assert images
    for obj in images:
        assert Path(resolve_asset_path(document, obj.src)).is_file()
        if obj.mask_src is not None:
            assert Path(resolve_asset_path(document, obj.mask_src)).is_file()


# --------------------------------------------------------------------------
# manage_project の保存
# --------------------------------------------------------------------------


@pytest.mark.parametrize("action", ["save", "save_as"])
def test_agent_save_of_unsaved_document_carries_images(
    api: AgentAPI, window: Any, tmp_path: Path, action: str
) -> None:
    _place(api, tmp_path)
    project = tmp_path / "proj"

    api.manage_project(action, str(project))

    _assert_images_resolve(project)
    assert window._project_dir == str(project)
    assert window.scene.document.base_dir == str(project)


def test_agent_save_as_to_another_directory_carries_image_and_mask(
    api: AgentAPI, window: Any, tmp_path: Path
) -> None:
    oid = _place(api, tmp_path)
    first = tmp_path / "first"
    api.manage_project("save", str(first))
    _add_mask(window, oid)
    second = tmp_path / "second"

    api.manage_project("save_as", str(second))

    assert _assets(second) == _assets(first) == {"img_001.png", "mask_001.png"}
    assert load_document(second).object_by_id(oid).mask_src == "assets/mask_001.png"
    _assert_images_resolve(second)


@pytest.mark.parametrize("pass_path", [True, False])
def test_agent_save_to_the_same_directory_keeps_assets(
    api: AgentAPI, tmp_path: Path, pass_path: bool
) -> None:
    _place(api, tmp_path)
    project = tmp_path / "proj"
    api.manage_project("save", str(project))
    before = (project / "assets" / "img_001.png").read_bytes()

    api.manage_project("save", str(project) if pass_path else None)

    assert (project / "assets" / "img_001.png").read_bytes() == before
    _assert_images_resolve(project)


def test_agent_save_matches_human_save_as(
    api: AgentAPI, window: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    oid = _place(api, tmp_path)
    _add_mask(window, oid)
    temp_base = window.scene.document.base_dir
    human, agent = tmp_path / "human", tmp_path / "agent"
    monkeypatch.setattr(
        "app.ui.controllers.project_io.QFileDialog.getExistingDirectory",
        lambda *a, **k: str(human),
    )
    window.save_project_as()
    # 同じ出発点（未保存の一時基点）からエージェント側を走らせる。
    window.scene.document.base_dir = temp_base
    window._project_dir = None

    api.manage_project("save", str(agent))

    assert _assets(agent) == _assets(human)
    assert (agent / "project.json").read_text() == (human / "project.json").read_text()


def test_agent_save_failure_is_an_agent_error_and_keeps_state(
    api: AgentAPI, window: Any, tmp_path: Path
) -> None:
    _place(api, tmp_path)
    base = window.scene.document.base_dir
    not_a_dir = tmp_path / "file"
    not_a_dir.write_text("x")

    with pytest.raises(AgentError) as excinfo:
        api.manage_project("save", str(not_a_dir))

    assert excinfo.value.code == "save_failed"
    assert window._project_dir is None
    assert window.scene.document.base_dir == base


@pytest.mark.skipif(os.geteuid() == 0, reason="root は権限を無視する")
def test_failed_save_into_another_project_keeps_its_images(
    api: AgentAPI, window: Any, tmp_path: Path, qapp: Any
) -> None:
    _place(api, tmp_path)
    other = tmp_path / "other"
    api.manage_project("save", str(other))
    before = (other / "assets" / "img_001.png").read_bytes()

    second = MainWindow()
    try:
        second_api = AgentAPI(second)
        blue = tmp_path / "blue.png"
        Image.new("RGB", (40, 30), "blue").save(blue)
        oid = second_api.place_image(str(blue))["created"][0]["id"]
        document = second.scene.document
        assert document.object_by_id(oid).src == "assets/img_001.png"  # 名前が衝突する前提
        base = document.base_dir
        (other / "project.json").chmod(0o444)

        with pytest.raises(AgentError) as excinfo:
            second_api.manage_project("save", str(other))

        assert excinfo.value.code == "save_failed"
        assert (other / "assets" / "img_001.png").read_bytes() == before
        assert second._project_dir is None
        assert document.base_dir == base
    finally:
        second.close()


@pytest.mark.parametrize("target", ["assets", "assets/sub"])
def test_save_into_own_assets_is_rejected_without_writing(
    api: AgentAPI, window: Any, tmp_path: Path, target: str
) -> None:
    _place(api, tmp_path)
    project = tmp_path / "proj"
    api.manage_project("save", str(project))
    (project / "assets" / "sub").mkdir()
    before = set(project.rglob("*"))

    with pytest.raises(AgentError, match="assets の中には保存できません") as excinfo:
        api.manage_project("save_as", str(project / target))

    assert excinfo.value.code == "save_failed"
    assert set(project.rglob("*")) == before
    assert window._project_dir == str(project)
    assert window.scene.document.base_dir == str(project)


@pytest.mark.skipif(os.geteuid() == 0, reason="root は権限を無視する")
def test_save_as_back_and_forth_with_read_only_image(api: AgentAPI, tmp_path: Path) -> None:
    png = tmp_path / "ro.png"
    Image.new("RGB", (40, 30), "red").save(png)
    png.chmod(0o444)
    api.place_image(str(png))
    first, second = tmp_path / "first", tmp_path / "second"

    api.manage_project("save", str(first))
    api.manage_project("save_as", str(second))
    api.manage_project("save_as", str(first))

    _assert_images_resolve(first)


def test_save_reports_missing_assets(api: AgentAPI, window: Any, tmp_path: Path) -> None:
    oid = _place(api, tmp_path)
    _add_mask(window, oid)
    shutil.rmtree(window.scene.document.base_dir)

    result = api.manage_project("save", str(tmp_path / "proj"))

    assert result["ok"] is True
    assert result["missing_assets"] == [
        {"id": oid, "src": "assets/img_001.png"},
        {"id": oid, "src": "assets/mask_001.png"},
    ]


def test_save_without_missing_assets_has_no_extra_key(api: AgentAPI, tmp_path: Path) -> None:
    _place(api, tmp_path)

    assert "missing_assets" not in api.manage_project("save", str(tmp_path / "proj"))


# --------------------------------------------------------------------------
# set_selection
# --------------------------------------------------------------------------


def _rects(api: AgentAPI, count: int) -> list[int]:
    created = api.create_objects(
        [{"type": "rect", "x": 100.0 * i, "width": 80.0, "height": 40.0} for i in range(count)]
    )["created"]
    return [entry["id"] for entry in created]


def _run_hint(api: AgentAPI, hint: str) -> None:
    """hint が名指しする `update_objects` 呼び出しをそのまま実行する。"""
    match = re.search(r"update_objects\(items=(\[.*\])(, force=true)?\)", hint)
    assert match, hint
    api.update_objects(json.loads(match.group(1)), force=bool(match.group(2)))


def test_set_selection_reports_skipped_ids_and_the_hint_works(api: AgentAPI) -> None:
    locked, hidden, both, free = _rects(api, 4)
    api.update_objects(
        [
            {"id": locked, "locked": True},
            {"id": hidden, "visible": False},
            {"id": both, "locked": True, "visible": False},
        ]
    )

    result = api.set_selection([locked, hidden, both, free, locked])

    assert result["ok"] is True
    assert result["selection"] == [free]
    assert result["skipped"] == [
        {"id": locked, "reason": "locked"},
        {"id": hidden, "reason": "hidden"},
        {"id": both, "reason": "locked"},
    ]
    _run_hint(api, result["hint"])
    again = api.set_selection([locked, hidden, both, free])
    assert again["skipped"] == []
    assert sorted(again["selection"]) == sorted([locked, hidden, both, free])
    assert "hint" not in again


def test_hint_for_hidden_only_needs_no_force(api: AgentAPI) -> None:
    (oid,) = _rects(api, 1)
    api.update_objects([{"id": oid, "visible": False}])

    hint = api.set_selection([oid])["hint"]

    assert "force" not in hint
    _run_hint(api, hint)
    assert api.set_selection([oid])["selection"] == [oid]


def test_group_expanded_members_are_in_selection_not_skipped(api: AgentAPI) -> None:
    a, b, c = _rects(api, 3)
    api.order_objects([a, b, c], "group")
    api.update_objects([{"id": c, "locked": True}])

    result = api.set_selection([a, b, c])

    assert sorted(result["selection"]) == [a, b]
    assert result["skipped"] == [{"id": c, "reason": "locked"}]


def test_group_members_not_in_ids_appear_in_selection(api: AgentAPI) -> None:
    a, b, c, d = _rects(api, 4)
    api.order_objects([a, b], "group")
    api.order_objects([c, d], "group")

    result = api.set_selection([a, c])

    assert sorted(result["selection"]) == [a, b, c, d]
    assert result["skipped"] == []


def test_unexplained_skip_still_gets_a_hint(
    api: AgentAPI, window: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    (oid,) = _rects(api, 1)
    monkeypatch.setattr(window.scene, "select_exactly", lambda objs: None)

    result = api.set_selection([oid])

    assert result["skipped"] == [{"id": oid, "reason": "not_selectable"}]
    assert result["hint"]
