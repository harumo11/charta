"""まとめて削除するときは手前から消す（消すたびに残りの z を付け直さない）。"""

from __future__ import annotations

import pytest

pytest.importorskip("PySide6.QtWidgets")

from app.agent.api import AgentAPI
from app.ui.main_window import MainWindow


@pytest.fixture
def window(qapp):
    win = MainWindow()
    yield win
    win.close()
    win.deleteLater()


def _rects(n):
    return [{"type": "rect", "x": i * 10, "y": 0, "width": 8, "height": 8} for i in range(n)]


def test_deleting_everything_never_restacks_the_rest(window, monkeypatch):
    api = AgentAPI(window)
    ids = [c["id"] for c in api.create_objects(_rects(40))["created"]]
    calls = []
    items = [window.scene.item_for(obj) for obj in api._document.objects]
    assert len(items) == 40
    for item in items:
        original = item.setZValue
        monkeypatch.setattr(item, "setZValue", lambda z, f=original: (calls.append(z), f(z)))
    # 奥から消す順で渡しても、付け直しは起きない。
    api.delete_objects(ids=ids)
    assert api._document.objects == []
    assert calls == []


def test_partial_delete_and_undo_restore_the_order(window):
    api = AgentAPI(window)
    ids = [c["id"] for c in api.create_objects(_rects(12))["created"]]
    api.delete_objects(ids=[ids[1], ids[5], ids[6], ids[10]])
    left = [o.id for o in api._document.objects]
    assert left == [i for k, i in enumerate(ids) if k not in (1, 5, 6, 10)]
    for index, obj in enumerate(api._document.objects):
        assert window.scene.item_for(obj).zValue() == float(index)
    window.undo_stack.undo()
    assert [o.id for o in api._document.objects] == ids
    for index, obj in enumerate(api._document.objects):
        assert window.scene.item_for(obj).zValue() == float(index)
    window.undo_stack.redo()
    assert [o.id for o in api._document.objects] == left
