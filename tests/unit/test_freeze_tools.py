"""freeze_tracks and unfreeze_tracks as MCP tools: worker thread and progress notifications."""

import json
import logging
import os
import subprocess
import sys
import threading
from unittest.mock import MagicMock

import anyio

_mock_fastmcp = MagicMock()
_mock_fastmcp.FastMCP.return_value.tool.return_value = lambda fn: fn
sys.modules.setdefault("mcp", MagicMock())
sys.modules.setdefault("mcp.server", MagicMock())
sys.modules.setdefault("mcp.server.fastmcp", _mock_fastmcp)

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
sys.path.insert(0, REPO_ROOT)

from MCP_Server import connection, live_freeze, live_ui_state  # noqa: E402
from MCP_Server.tools import freeze  # noqa: E402
from tests.unit.test_freeze import Live, Menu, track  # noqa: E402
from tests.unit.ui_fakes import FakeUI  # noqa: E402

# Drives the tool through the real FastMCP server and client in a fresh
# interpreter, because other test modules replace mcp in sys.modules.
_PROBE = r"""
import json, threading
import anyio
from mcp.shared.memory import create_connected_server_and_client_session
from MCP_Server import connection, live_freeze, live_ui_state, server
from tests.unit.test_freeze import Live, Menu, track

live = Live([track("a"), track("b", is_frozen=True)])
send = live.send_command
on_loop_thread = []

def recording(command, params):
    on_loop_thread.append(threading.current_thread() is threading.main_thread())
    return send(command, params)

live.send_command = recording
connection.get_ableton_connection = lambda: live
live_freeze.Menu = lambda: Menu(live)
live_ui_state.require_safe_to_drive = lambda **_: None

async def main():
    seen = []

    async def on_progress(progress, total, message):
        seen.append([progress, total, json.loads(message)["status"]])

    async with create_connected_server_and_client_session(server.mcp._mcp_server) as client:
        reply = await client.call_tool(
            "freeze_tracks", {"track_indices": [1, 2]}, progress_callback=on_progress
        )
    print(json.dumps({
        "seen": seen,
        "result": json.loads(reply.content[0].text),
        "on_loop_thread": any(on_loop_thread),
        "calls": len(on_loop_thread),
    }))

anyio.run(main)
"""


def test_real_mcp_server_sends_progress_per_track_from_worker_thread():
    proc = subprocess.run(
        [sys.executable, "-c", _PROBE],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert proc.returncode == 0, proc.stderr
    out = json.loads(proc.stdout.strip().splitlines()[-1])
    assert out["result"]["ok"]
    assert [r["status"] for r in out["result"]["results"]] == ["completed", "skipped"]
    assert out["seen"] == [[1.0, 2.0, "completed"], [2.0, 2.0, "skipped"]]
    assert out["calls"] and not out["on_loop_thread"]


def _fake_live(monkeypatch, tracks):
    live = Live(tracks)
    monkeypatch.setattr(connection, "get_ableton_connection", lambda: live)
    monkeypatch.setattr(live_freeze, "Menu", lambda: Menu(live))
    monkeypatch.setattr(live_ui_state, "require_safe_to_drive", lambda **_: None)
    return live


def test_unfreeze_reports_progress_from_worker_thread(monkeypatch):
    live = _fake_live(monkeypatch, [track("a", is_frozen=True)])
    ctx = MagicMock()
    seen = []

    async def report_progress(done, total, message):
        seen.append((done, total, json.loads(message)["status"], threading.current_thread()))

    ctx.report_progress = report_progress
    out = json.loads(anyio.run(freeze.unfreeze_tracks, ctx, [1]))
    assert out["ok"] and not live.tracks[0]["is_frozen"]
    assert [s[:3] for s in seen] == [(1, 1, "completed")]
    assert seen[0][3] is threading.main_thread()


def test_progress_failure_is_logged_and_run_continues(monkeypatch, caplog):
    live = _fake_live(monkeypatch, [track("a"), track("b")])
    ctx = MagicMock()

    async def report_progress(done, total, message):
        raise RuntimeError("client went away")

    ctx.report_progress = report_progress
    with caplog.at_level(logging.WARNING, logger=freeze.__name__):
        out = json.loads(anyio.run(freeze.freeze_tracks, ctx, [1, 2]))
    assert out["ok"] and all(t["is_frozen"] for t in live.tracks)
    failures = [r for r in caplog.records if "Could not report freeze progress" in r.message]
    assert len(failures) == 2 and "client went away" in str(failures[0].exc_info[1])


_REAL_GUARD = live_ui_state.require_safe_to_drive


def _ui_refusal():
    try:
        _REAL_GUARD(FakeUI())
    except live_ui_state.UnsafeUIState as e:
        return str(e)
    return None


def test_claim_is_held_before_the_worker_starts(monkeypatch):
    started, go = threading.Event(), threading.Event()

    def blocked(*args, **kwargs):
        started.set()
        go.wait(5)
        return {"ok": True, "results": [], "stopped": None}

    monkeypatch.setattr(live_freeze, "run", blocked)

    async def main():
        async with anyio.create_task_group() as tg:
            tg.start_soon(freeze.freeze_tracks, MagicMock(), [1])
            await anyio.to_thread.run_sync(started.wait)
            during = _ui_refusal()
            go.set()
        return during

    assert anyio.run(main) == live_ui_state.UI_CLAIMED
    assert _ui_refusal() is None


def test_run_drives_with_its_claim_and_other_ui_drivers_refuse(monkeypatch):
    live = _fake_live(monkeypatch, [track("a")])
    monkeypatch.setattr(
        live_ui_state,
        "require_safe_to_drive",
        lambda claim=None: _REAL_GUARD(FakeUI(), claim=claim),
    )
    seen = {}

    class Watching(Menu):
        def press(self, title):
            seen["ui"] = _ui_refusal()
            seen["second"] = json.loads(anyio.run(freeze.freeze_tracks, MagicMock(), [1]))
            super().press(title)

    monkeypatch.setattr(live_freeze, "Menu", lambda: Watching(live))
    out = json.loads(anyio.run(freeze.freeze_tracks, MagicMock(), [1]))
    assert out["ok"] and live.tracks[0]["is_frozen"]
    assert seen["ui"] == live_ui_state.UI_CLAIMED
    assert seen["second"] == {"ok": False, "results": [], "stopped": live_ui_state.UI_CLAIMED}
    assert _ui_refusal() is None
