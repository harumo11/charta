"""コネクタの経由点（`ConnectorObject.waypoints`）のモデル。"""

from __future__ import annotations

from typing import Any

import pytest

from app.model.document import Document
from app.model.objects import MAX_WAYPOINTS, BaseObject, ConnectorObject, normalize_waypoints


def test_default_is_empty_and_key_is_omitted() -> None:
    conn = ConnectorObject(id=1)
    assert conn.waypoints == []
    assert conn.waypoints is not ConnectorObject(id=2).waypoints
    assert "waypoints" not in conn.to_dict()


def test_round_trip_copies_values() -> None:
    conn = ConnectorObject(id=1, waypoints=[[10.0, 20.0], [30.5, -4.0]])
    data = conn.to_dict()
    assert data["waypoints"] == [[10.0, 20.0], [30.5, -4.0]]
    data["waypoints"][0][0] = 99.0
    assert conn.waypoints[0][0] == 10.0
    restored = BaseObject.from_dict(conn.to_dict())
    assert isinstance(restored, ConnectorObject)
    assert restored.waypoints == conn.waypoints


def test_document_round_trip() -> None:
    doc = Document()
    doc.add_object(ConnectorObject(id=doc.new_id(), waypoints=[[1.0, 2.0]]))
    restored = Document.from_dict(doc.to_dict())
    assert restored.objects[0].waypoints == [[1.0, 2.0]]


@pytest.mark.parametrize(
    "value,expected",
    [
        (None, []),
        ("abc", []),
        ({"x": 1}, []),
        (3, []),
        ([(1, 2), [3, 4.5]], [[1.0, 2.0], [3.0, 4.5]]),
        (
            [[1, 2], [3], [4, 5, 6], ["1", 2], [True, 1], [float("nan"), 0], [10**400, 0], None],
            [[1.0, 2.0]],
        ),
    ],
)
def test_load_normalizes(value: Any, expected: list[list[float]]) -> None:
    obj = BaseObject.from_dict({"id": 1, "type": "connector", "waypoints": value})
    assert obj.waypoints == expected
    assert normalize_waypoints(value) == expected
    for point in obj.waypoints:
        assert type(point) is list and all(type(v) is float for v in point)


def test_load_does_not_truncate() -> None:
    points = [[float(i), 0.0] for i in range(MAX_WAYPOINTS + 8)]
    obj = BaseObject.from_dict({"id": 1, "type": "connector", "waypoints": points})
    assert obj.waypoints == points
