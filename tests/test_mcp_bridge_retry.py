"""MCP ブリッジの再送規則（`tools/charta_mcp.py` の `ChartaConnection.call`）。

変更系は、要求が charta に届いた可能性があれば再送しない（charta は切断済み
クライアントの要求も処理するので、再送すると二重に適用される）。
"""

from __future__ import annotations

import json
import os
import shutil
import socket
import sys
import tempfile
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("mcp")

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))

import charta_mcp  # noqa: E402

from app.agent.host import READ_ONLY_METHODS  # noqa: E402


class FakeCharta:
    """改行区切り JSON を受ける偽サーバ。

    mode: "silent"=応答しない / "drop"=読んだ直後に切断 / "partial"=応答の途中で切断 /
    "reply"=正常応答。
    """

    def __init__(self, path: str, mode: str) -> None:
        self.mode = mode
        self.received: list[str] = []
        self._conns: list[socket.socket] = []
        self._threads: list[threading.Thread] = []
        self._server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self._server.bind(path)
        self._server.listen()
        self._accepter = threading.Thread(target=self._accept, daemon=True)
        self._accepter.start()

    def _accept(self) -> None:
        while True:
            try:
                conn, _ = self._server.accept()
            except OSError:
                return
            self._conns.append(conn)
            thread = threading.Thread(target=self._serve, args=(conn,), daemon=True)
            self._threads.append(thread)
            thread.start()

    def _serve(self, conn: socket.socket) -> None:
        with conn, conn.makefile("rb") as reader:
            for line in reader:
                request = json.loads(line)
                self.received.append(request["method"])
                if self.mode == "drop":
                    return
                if self.mode == "partial":
                    conn.sendall(b'{"jsonrpc":')
                    return
                if self.mode == "reply":
                    reply = {"jsonrpc": "2.0", "id": request["id"], "result": {"ok": True}}
                    conn.sendall(json.dumps(reply).encode() + b"\n")

    def stop(self) -> None:
        """接続をすべて切り、受信し終わるまで待つ。"""
        for sock in [self._server, *self._conns]:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
        self._server.close()
        for thread in [self._accepter, *self._threads]:
            thread.join(timeout=5)


@pytest.fixture
def sock_path(monkeypatch: pytest.MonkeyPatch) -> Iterator[str]:
    # tmp_path は AF_UNIX のパス長上限（約 107 バイト）を超えうる。
    directory = tempfile.mkdtemp(prefix="cmcp-")
    path = os.path.join(directory, "s.sock")
    # 自動発見に落ちると、動作中の本物の charta を操作してしまう。
    monkeypatch.setenv("CHARTA_SOCKET", path)
    monkeypatch.setattr(charta_mcp, "CALL_TIMEOUT_S", 0.2)
    yield path
    shutil.rmtree(directory, ignore_errors=True)


def _fail(sock_path: str, mode: str, method: str) -> tuple[dict[str, Any], list[str]]:
    """`method` を呼んで失敗させ、(エラー, サーバに届いた要求) を返す。"""
    server = FakeCharta(sock_path, mode)
    conn = charta_mcp.ChartaConnection()
    try:
        with pytest.raises(charta_mcp.ChartaError) as excinfo:
            conn.call(method, {})
        time.sleep(0.2)  # 再送があれば届くのを待つ
    finally:
        conn.close()
        server.stop()
    return json.loads(str(excinfo.value)), server.received


@pytest.mark.parametrize("mode", ["silent", "drop", "partial"])
@pytest.mark.parametrize("method", ["create_objects", "charta_exec"])
def test_mutation_is_not_resent_after_send(sock_path: str, mode: str, method: str) -> None:
    error, received = _fail(sock_path, mode, method)
    assert received == [method]
    assert error["ok"] is False
    assert error["code"] == "result_unknown"
    for word in ("届いた可能性", "get_scene", "describe_state", "revision"):
        assert word in error["message"]


@pytest.mark.parametrize("mode", ["silent", "drop", "partial"])
def test_read_only_is_resent_once(sock_path: str, mode: str) -> None:
    error, received = _fail(sock_path, mode, "get_scene")
    assert received == ["get_scene", "get_scene"]
    assert error["code"] == "connection_lost"


@pytest.mark.parametrize("method", ["create_objects", "get_scene"])
def test_failure_before_send_reconnects(
    sock_path: str, monkeypatch: pytest.MonkeyPatch, method: str
) -> None:
    """charta の再起動をまたいだ呼び出しは、変更系でも張り直して成功する。"""
    # ここは応答を待つ側なので、負荷で偽サーバが遅れても落ちない長さにする。
    monkeypatch.setattr(charta_mcp, "CALL_TIMEOUT_S", 5.0)
    old = FakeCharta(sock_path, "reply")
    conn = charta_mcp.ChartaConnection()
    try:
        assert conn.call("create_objects", {}) == {"ok": True}
        old.stop()
        os.unlink(sock_path)
        new = FakeCharta(sock_path, "reply")
        try:
            assert conn.call(method, {}) == {"ok": True}
        finally:
            conn.close()
            new.stop()
        assert new.received == [method]
    finally:
        conn.close()


class _BrokenSendSocket:
    """先頭の数バイトだけ受理して、以後の送信が失敗するソケット。"""

    def __init__(self) -> None:
        self.calls = 0

    def send(self, data: Any) -> int:
        self.calls += 1
        if self.calls == 1:
            return 3
        raise BrokenPipeError("boom")

    def close(self) -> None:
        pass


class _ClosableFile:
    def close(self) -> None:
        pass


def test_partial_send_is_not_resent(monkeypatch: pytest.MonkeyPatch) -> None:
    conn = charta_mcp.ChartaConnection()
    fake = _BrokenSendSocket()
    conn._sock = fake  # type: ignore[assignment]
    conn._file = _ClosableFile()
    monkeypatch.setattr(conn, "_connect", lambda: pytest.fail("再送してはいけない"))
    with pytest.raises(charta_mcp.ChartaError) as excinfo:
        conn.call("delete_objects", {"ids": [1]})
    assert json.loads(str(excinfo.value))["code"] == "result_unknown"


def test_read_only_set_matches_host() -> None:
    assert charta_mcp.READ_ONLY_METHODS == READ_ONLY_METHODS


@pytest.mark.parametrize("mode", ["silent", "drop"])
def test_timeout_is_not_reported_as_a_lost_connection(sock_path: str, mode: str) -> None:
    """応答待ちのタイムアウトは「切断」ではない（charta がまだ処理中かもしれない）。"""
    error, _received = _fail(sock_path, mode, "create_objects")
    timed_out = mode == "silent"
    assert ("応答がありません" in error["message"]) is timed_out
    assert ("接続が切れました" in error["message"]) is False or not timed_out
