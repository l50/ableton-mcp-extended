"""Unit tests for the MCP server's socket layer, connection pool and entry point.

No real socket is opened: ``socket.create_connection`` and the socket object
are replaced with fakes that replay scripted ``recv`` chunks.
"""
import asyncio
import json
import os
import socket
import subprocess
import sys
import threading
import time
from unittest.mock import MagicMock, call, patch

import pytest

if "MCP_Server.server" not in sys.modules:
    _mock_fastmcp = MagicMock()
    _mock_fastmcp.FastMCP.return_value.tool.return_value = lambda fn: fn
    sys.modules["mcp"] = MagicMock()
    sys.modules["mcp.server"] = MagicMock()
    sys.modules["mcp.server.fastmcp"] = _mock_fastmcp

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))

from MCP_Server import server  # noqa: E402
from MCP_Server import (  # noqa: E402
    app,
    connection,
    plugin_discovery,
    remote_script_compat,
    supervisor,
)


class _FakeSocket:
    """Socket double: ``recv`` replays scripted chunks or raises exceptions."""

    def __init__(self, chunks=(), sendall_error=None, close_error=None):
        self.chunks = list(chunks)
        self.sent = []
        self.timeouts = []
        self.sendall_error = sendall_error
        self.close_error = close_error
        self.closed = False

    def settimeout(self, value):
        self.timeouts.append(value)

    def recv(self, _size):
        item = self.chunks.pop(0) if self.chunks else b""
        if isinstance(item, BaseException):
            raise item
        return item

    def sendall(self, data):
        if self.sendall_error is not None:
            raise self.sendall_error
        self.sent.append(data)

    def close(self):
        self.closed = True
        if self.close_error is not None:
            raise self.close_error


@pytest.fixture(autouse=True)
def _reset_global_connection():
    connection._ableton_connection = None
    plugin_discovery.invalidate_external_plugin_cache()
    yield
    connection._ableton_connection = None
    plugin_discovery.invalidate_external_plugin_cache()


def _conn(sock=None):
    return connection.AbletonConnection(host="localhost", port=9877, sock=sock)


class _OverlapSocket:
    """Socket double that notes a second request sent before the first reply was read."""

    def __init__(self):
        self.pending = []
        self.overlap = False

    def settimeout(self, value):
        pass

    def sendall(self, data):
        if self.pending:
            self.overlap = True
        self.pending.append(json.loads(data)["type"])

    def recv(self, _size):
        time.sleep(0.1)
        name = self.pending.pop(0)
        return json.dumps({"status": "success", "result": {"command": name}}).encode()


def test_concurrent_commands_on_one_connection_do_not_interleave():
    sock = _OverlapSocket()
    conn = _conn(sock=sock)
    replies = {}

    def call(name):
        replies[name] = conn.send_command(name)["command"]

    threads = [threading.Thread(target=call, args=(n,)) for n in ("get_cpu_load", "get_recording_status")]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not sock.overlap
    assert replies == {"get_cpu_load": "get_cpu_load", "get_recording_status": "get_recording_status"}


# ── AbletonConnection.connect / disconnect ───────────────────────────


class TestConnect:
    def test_already_connected_short_circuits(self):
        conn = _conn(sock=_FakeSocket())
        with patch.object(connection.socket, "create_connection") as create:
            assert conn.connect() is True
        create.assert_not_called()

    def test_successful_connect_uses_bounded_timeout(self):
        sock = _FakeSocket()
        conn = _conn()
        with patch.object(connection.socket, "create_connection", return_value=sock) as create:
            assert conn.connect() is True
        create.assert_called_once_with(("localhost", 9877), timeout=connection.CONNECT_TIMEOUT_SECONDS)
        assert conn.sock is sock
        assert sock.timeouts == [None]

    def test_failed_connect_returns_false(self):
        conn = _conn()
        with patch.object(connection.socket, "create_connection", side_effect=ConnectionRefusedError("no")):
            assert conn.connect() is False
        assert conn.sock is None


class TestDisconnect:
    def test_closes_socket(self):
        sock = _FakeSocket()
        conn = _conn(sock=sock)
        conn.disconnect()
        assert sock.closed and conn.sock is None

    def test_close_error_still_clears_socket(self):
        conn = _conn(sock=_FakeSocket(close_error=OSError("bad fd")))
        conn.disconnect()
        assert conn.sock is None

    def test_noop_without_socket(self):
        _conn().disconnect()


# ── AbletonConnection.receive_full_response ──────────────────────────


class TestReceiveFullResponse:
    def test_reassembles_json_split_across_chunks(self):
        sock = _FakeSocket([b'{"status": "suc', b'cess", "result": {}}'])
        data = _conn().receive_full_response(sock)
        assert json.loads(data) == {"status": "success", "result": {}}
        assert sock.timeouts == [15.0]

    @pytest.mark.parametrize("chunks,message", [
        ([b""], "Connection closed before receiving any data"),
        ([b'{"partial": ', b""], "Incomplete JSON response received"),
        ([socket.timeout()], "No data received"),
        ([b'{"partial": ', socket.timeout()], "Incomplete JSON response received"),
    ])
    def test_failure_modes(self, chunks, message):
        with pytest.raises(Exception, match=message):
            _conn().receive_full_response(_FakeSocket(chunks))

    def test_connection_reset_is_reraised(self):
        with pytest.raises(ConnectionResetError):
            _conn().receive_full_response(_FakeSocket([ConnectionResetError("reset")]))


# ── AbletonConnection.send_command ───────────────────────────────────


class TestSendCommand:
    def test_raises_when_cannot_connect(self):
        conn = _conn()
        with patch.object(conn, "connect", return_value=False):
            with pytest.raises(ConnectionError, match="Not connected"):
                conn.send_command("get_session_info")

    def test_read_command_round_trip(self):
        sock = _FakeSocket([b'{"status": "success", "result": {"tempo": 120}}'])
        conn = _conn(sock=sock)
        with patch("time.sleep") as sleep:
            result = conn.send_command("get_session_info")
        assert result == {"tempo": 120}
        assert json.loads(sock.sent[0]) == {"type": "get_session_info", "params": {}}
        assert sock.timeouts[0] == 10.0
        sleep.assert_not_called()

    def test_modifying_command_waits_and_uses_longer_timeout(self):
        sock = _FakeSocket([b'{"status": "success", "result": {"tempo": 90}}'])
        conn = _conn(sock=sock)
        with patch("time.sleep") as sleep:
            result = conn.send_command("set_tempo", {"tempo": 90})
        assert result == {"tempo": 90}
        assert json.loads(sock.sent[0]) == {"type": "set_tempo", "params": {"tempo": 90}}
        assert sock.timeouts[0] == 15.0
        assert sleep.call_args_list == [call(0.1), call(0.1)]

    def test_missing_result_returns_empty_dict(self):
        conn = _conn(sock=_FakeSocket([b'{"status": "success"}']))
        assert conn.send_command("get_cue_points") == {}

    def test_remote_error_status_raises_and_drops_socket(self):
        conn = _conn(sock=_FakeSocket([b'{"status": "error", "message": "Track index out of range"}']))
        with pytest.raises(Exception, match="Communication error with Ableton: Track index out of range"):
            conn.send_command("get_track_info", {"track_index": 99})
        assert conn.sock is None

    @pytest.mark.parametrize("error,message", [
        (socket.timeout(), "Timeout waiting for Ableton response"),
        (BrokenPipeError("pipe"), "Connection to Ableton lost: pipe"),
    ])
    def test_socket_errors_are_wrapped(self, error, message):
        conn = _conn(sock=_FakeSocket(sendall_error=error))
        with pytest.raises(Exception, match=message):
            conn.send_command("get_session_info")
        assert conn.sock is None

    @pytest.mark.parametrize("chunks,timed_out", [
        ([socket.timeout()], True),
        ([b'{"partial": ', socket.timeout()], True),
        ([b'{"partial": ', b""], False),
        ([b""], False),
    ])
    def test_a_reply_that_does_not_come_in_time_is_told_from_a_closed_socket(self, chunks, timed_out):
        conn = _conn(sock=_FakeSocket(chunks))
        with pytest.raises(connection.AbletonError) as caught:
            conn.send_command("get_session_info")
        assert isinstance(caught.value, connection.AbletonTimeoutError) is timed_out
        assert conn.sock is None

    def test_invalid_json_is_wrapped(self):
        conn = _conn(sock=_FakeSocket())
        with patch.object(conn, "receive_full_response", return_value=b"{not json"):
            with pytest.raises(Exception, match="Invalid response from Ableton"):
                conn.send_command("get_session_info")
        assert conn.sock is None


# ── get_ableton_connection ───────────────────────────────────────────


class _FakeConnection:
    """Stand-in for AbletonConnection created by get_ableton_connection."""

    instances = []
    connect_results = []
    validate_errors = []
    connect_raises = None

    def __init__(self, host, port):
        self.host, self.port = host, port
        self.sock = _FakeSocket()
        self.disconnected = False
        _FakeConnection.instances.append(self)

    def connect(self):
        if _FakeConnection.connect_raises is not None:
            raise _FakeConnection.connect_raises
        return _FakeConnection.connect_results.pop(0) if _FakeConnection.connect_results else True

    def send_command(self, command_type, params=None):
        if command_type == "get_capabilities":
            return {"commands": sorted(set().union(*remote_script_compat.TOOL_COMMANDS.values()))}
        assert command_type == "get_session_info"
        if _FakeConnection.validate_errors:
            err = _FakeConnection.validate_errors.pop(0)
            if err is not None:
                raise err
        return {}

    def disconnect(self):
        self.disconnected = True


@pytest.fixture
def fake_connection_cls():
    _FakeConnection.instances = []
    _FakeConnection.connect_results = []
    _FakeConnection.validate_errors = []
    _FakeConnection.connect_raises = None
    with patch.object(connection, "AbletonConnection", _FakeConnection), \
            patch.object(connection.time, "sleep") as sleep:
        _FakeConnection.sleep = sleep
        yield _FakeConnection


class TestGetAbletonConnection:
    def test_reuses_live_connection(self, fake_connection_cls):
        existing = MagicMock()
        connection._ableton_connection = existing
        assert connection.get_ableton_connection() is existing
        existing.sock.settimeout.assert_called_once_with(1.0)
        existing.sock.sendall.assert_called_once_with(b"")
        assert fake_connection_cls.instances == []

    def test_replaces_dead_connection(self, fake_connection_cls):
        dead = MagicMock()
        dead.sock.sendall.side_effect = BrokenPipeError("dead")
        dead.disconnect.side_effect = OSError("also dead")
        connection._ableton_connection = dead
        plugin_discovery._external_plugin_cache["plugins"] = [{"name": "stale"}]

        conn = connection.get_ableton_connection()

        assert conn is fake_connection_cls.instances[0]
        assert (conn.host, conn.port) == (connection.ABLETON_HOST, connection.ABLETON_PORT)
        dead.disconnect.assert_called_once()
        assert plugin_discovery._external_plugin_cache["plugins"] is None

    def test_retries_until_connect_succeeds(self, fake_connection_cls):
        fake_connection_cls.connect_results = [False, True]
        conn = connection.get_ableton_connection()
        assert conn is fake_connection_cls.instances[1]
        fake_connection_cls.sleep.assert_called_once_with(connection.CONNECT_RETRY_DELAY_SECONDS)

    def test_retries_after_failed_validation(self, fake_connection_cls):
        fake_connection_cls.validate_errors = [RuntimeError("bad handshake"), None]
        conn = connection.get_ableton_connection()
        assert fake_connection_cls.instances[0].disconnected is True
        assert conn is fake_connection_cls.instances[1]

    def test_gives_up_after_all_attempts(self, fake_connection_cls):
        fake_connection_cls.connect_results = [False] * connection.CONNECT_ATTEMPTS
        with pytest.raises(Exception, match="Could not connect to Ableton at localhost:9877"):
            connection.get_ableton_connection()
        assert len(fake_connection_cls.instances) == connection.CONNECT_ATTEMPTS
        assert fake_connection_cls.sleep.call_count == connection.CONNECT_ATTEMPTS - 1
        assert connection._ableton_connection is None

    def test_unexpected_connect_error_is_cleaned_up(self, fake_connection_cls):
        fake_connection_cls.connect_raises = RuntimeError("kaboom")
        with pytest.raises(Exception, match="Could not connect"):
            connection.get_ableton_connection()
        assert all(c.disconnected for c in fake_connection_cls.instances)


# ── lifespan and entry point ─────────────────────────────────────────


class TestServerLifespan:
    def _run(self):
        async def body():
            async with app.server_lifespan(None) as ctx:
                return ctx
        return asyncio.run(body())

    def test_yields_empty_context_and_disconnects(self):
        conn = MagicMock()
        connection._ableton_connection = conn
        plugin_discovery._external_plugin_cache["plugins"] = [{"name": "x"}]

        assert self._run() == {}

        conn.disconnect.assert_called_once()
        assert connection._ableton_connection is None
        assert plugin_discovery._external_plugin_cache["plugins"] is None

    def test_no_connection_to_close(self):
        assert self._run() == {}


class TestEntryPoint:
    def test_uses_the_package_supervisor(self):
        assert server.supervisor is sys.modules["MCP_Server.supervisor"]

    def test_runs_by_path_as_the_mcp_config_does(self, tmp_path):
        # Claude's MCP config runs `python <checkout>/MCP_Server/server.py`.
        # As a worker on a closed stdin it imports everything and exits cleanly.
        log_file = tmp_path / "worker.log"
        proc = subprocess.run(
            [sys.executable, os.path.abspath(server.__file__), "--worker"],
            stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=60,
            cwd=os.path.dirname(os.path.dirname(os.path.abspath(server.__file__))),
            env={**os.environ, supervisor.LOG_ENV: str(log_file)},
        )
        assert proc.returncode == 0, proc.stderr
        assert log_file.exists()

    def test_run_worker_sets_up_logging_and_runs_mcp(self):
        fake_sup = MagicMock()
        with patch.object(server, "supervisor", fake_sup), \
                patch.object(server.mcp, "run") as run:
            server._run_worker()
        fake_sup.setup_file_logging.assert_called_once_with("AbletonMCPWorker")
        fake_sup.install_signal_logging.assert_called_once_with(
            fake_sup.setup_file_logging.return_value)
        run.assert_called_once_with()

    @pytest.mark.parametrize("argv,env", [
        (["server.py", "--worker"], None),
        (["server.py"], "1"),
    ])
    def test_main_runs_worker_in_process(self, monkeypatch, argv, env):
        monkeypatch.setattr(sys, "argv", argv)
        if env is None:
            monkeypatch.delenv("ABLETON_MCP_NO_SUPERVISOR", raising=False)
        else:
            monkeypatch.setenv("ABLETON_MCP_NO_SUPERVISOR", env)
        with patch.object(server, "_run_worker") as run_worker, \
                patch.object(supervisor, "run_supervisor") as run_supervisor:
            server.main()
        run_worker.assert_called_once()
        run_supervisor.assert_not_called()

    def test_main_launches_supervisor_with_worker_command(self, monkeypatch):
        monkeypatch.setattr(sys, "argv", ["server.py"])
        monkeypatch.delenv("ABLETON_MCP_NO_SUPERVISOR", raising=False)
        with patch.object(supervisor, "run_supervisor", return_value=3) as run_supervisor:
            with pytest.raises(SystemExit) as exc:
                server.main()
        assert exc.value.code == 3
        server_file = os.path.abspath(server.__file__)
        run_supervisor.assert_called_once_with(
            [sys.executable, server_file, "--worker"],
            cwd=os.path.dirname(os.path.dirname(server_file)),
        )
