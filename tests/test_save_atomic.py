"""project.json の書き出しは、失敗しても元のファイルを壊さない。"""

from __future__ import annotations

import json
import os
import stat
from pathlib import Path
from typing import Any

import pytest

from app.model.document import Document
from app.model.objects import RectObject, TextObject
from app.model.serialize import load_document, save_document, write_project_json


def _document(text: str = '日本語 \u2028 \\ "q"') -> Document:
    doc = Document()
    doc.add_object(RectObject(id=doc.new_id(), x=0.1 + 0.2, width=10, height=10))
    doc.add_object(TextObject(id=doc.new_id(), text=text))
    doc.styles["見出し"] = {"color": "#112233", "opacity": 0.5}
    return doc


def _legacy_bytes(doc: Document, path: Path) -> bytes:
    """以前の書き方（開いたファイルへ json.dump）。"""
    with path.open("w", encoding="utf-8") as f:
        json.dump(doc.to_dict(), f, indent=2, ensure_ascii=False)
    return path.read_bytes()


@pytest.mark.parametrize("doc", [Document(), _document()], ids=["empty", "objects"])
def test_saved_bytes_are_unchanged(tmp_path: Path, doc: Document) -> None:
    save_document(doc, tmp_path / "p")
    assert (tmp_path / "p" / "project.json").read_bytes() == _legacy_bytes(doc, tmp_path / "g")


def _assert_untouched(root: Path, before: bytes) -> None:
    assert (root / "project.json").read_bytes() == before
    assert sorted(p.name for p in root.iterdir()) == ["assets", "exports", "project.json"]


def test_encode_error_leaves_the_previous_file(tmp_path: Path) -> None:
    save_document(_document(), tmp_path)
    before = (tmp_path / "project.json").read_bytes()
    with pytest.raises(UnicodeEncodeError):
        save_document(_document("a\ud800b"), tmp_path)
    _assert_untouched(tmp_path, before)


@pytest.mark.parametrize("name", ["fsync", "replace"])
def test_late_write_error_leaves_the_previous_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    save_document(_document(), tmp_path)
    before = (tmp_path / "project.json").read_bytes()

    def fail(*args: Any) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(os, name, fail)
    with pytest.raises(OSError, match="disk full"):
        save_document(_document("new"), tmp_path)
    _assert_untouched(tmp_path, before)


def test_mode_symlink_and_readonly(tmp_path: Path) -> None:
    real = tmp_path / "real.json"
    old_umask = os.umask(0o022)
    try:
        write_project_json(real, _document())
    finally:
        os.umask(old_umask)
    assert stat.S_IMODE(real.stat().st_mode) == 0o644
    real.chmod(0o664)
    link = tmp_path / "link.json"
    link.symlink_to(real)
    write_project_json(link, _document("via link"))
    assert link.is_symlink() and stat.S_IMODE(real.stat().st_mode) == 0o664
    assert "via link" in real.read_text(encoding="utf-8")
    real.chmod(0o444)
    before = real.read_bytes()
    if os.access(real, os.W_OK):
        pytest.skip("root では読み取り専用を確かめられない")
    with pytest.raises(PermissionError):
        write_project_json(real, _document("readonly"))
    assert real.read_bytes() == before


def test_autosave_uses_the_atomic_writer(qapp: Any, tmp_path: Path) -> None:
    from app.ui.main_window import MainWindow

    window = MainWindow()
    try:
        io = window._project_io
        io.project_dir = str(tmp_path)
        io.autosave()
        saved = (tmp_path / "project.autosave.json").read_bytes()
        assert saved == (tmp_path / "project.json").read_bytes()
        window.scene.document.add_object(TextObject(id=99, text="a\ud800b"))
        io.autosave()
        assert (tmp_path / "project.autosave.json").read_bytes() == saved
        assert load_document(tmp_path).objects == []
        assert not list(tmp_path.glob(".*.tmp"))
    finally:
        window.close()
