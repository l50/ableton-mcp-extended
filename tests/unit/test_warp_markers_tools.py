"""Unit tests for the MCP warp marker tools."""

import json
import os
import sys
from unittest.mock import MagicMock, patch

import pytest

if "MCP_Server.server" not in sys.modules:
    _mock_fastmcp = MagicMock()
    _mock_fastmcp.FastMCP.return_value.tool.return_value = lambda fn: fn
    sys.modules["mcp"] = MagicMock()
    sys.modules["mcp.server"] = MagicMock()
    sys.modules["mcp.server.fastmcp"] = _mock_fastmcp

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))

from MCP_Server.connection import LiveCommandError  # noqa: E402
from MCP_Server.tools import warp_markers  # noqa: E402
from tests.unit.test_remote_script_warp_markers import (  # noqa: E402
    FakeClip,
    FakeSong,
    FakeTrack,
    _make_script,
)


class FakeAbleton:
    def __init__(self, replies=None):
        self.replies = dict(replies or {})
        self.calls = []

    def send_command(self, command_type, params=None):
        self.calls.append((command_type, params))
        reply = self.replies.get(command_type, {})
        if isinstance(reply, BaseException):
            raise reply
        return reply


class ScriptBridge:
    """Connects MCP tools directly to the Remote Script running on fake Live objects."""

    def __init__(self, script):
        self.script = script

    def send_command(self, command_type, params=None):
        resp = self.script._process_command({"type": command_type, "params": params or {}})
        if resp["status"] == "error":
            raise LiveCommandError(resp["message"])
        return resp["result"]


def _run(tool, replies=None, **kwargs):
    fake = FakeAbleton(replies)
    with patch("MCP_Server.connection.get_ableton_connection", return_value=fake):
        return tool(MagicMock(), **kwargs), fake


class TestWarpMarkerToolsWireAndFormatting:
    def test_get_clip_warp_markers_converts_indices(self):
        reply = {
            "track_index": 1,
            "track_name": "Northwind Guitar",
            "clip_index": 2,
            "clip_name": "Acme Take",
            "warp_markers": [
                {"beat_time": 0.0, "sample_time": 0.0},
                {"beat_time": 4.0, "sample_time": 2.0},
            ],
        }
        out, fake = _run(
            warp_markers.get_clip_warp_markers,
            {"get_clip_warp_markers": reply},
            track_index=2,
            clip_index=3,
        )
        assert fake.calls == [("get_clip_warp_markers", {"track_index": 1, "clip_index": 2})]
        data = json.loads(out)
        assert data["track_index"] == 2
        assert data["clip_index"] == 3
        assert data["warp_markers"] == reply["warp_markers"]

    def test_add_warp_marker_omits_none_sample_time(self):
        reply = {
            "track_index": 0,
            "track_name": "Northwind Guitar",
            "clip_index": 0,
            "clip_name": "Acme Take",
            "added": {"beat_time": 2.0, "sample_time": 1.0},
            "before": [{"beat_time": 0.0, "sample_time": 0.0}],
            "after": [
                {"beat_time": 0.0, "sample_time": 0.0},
                {"beat_time": 2.0, "sample_time": 1.0},
            ],
        }
        out, fake = _run(
            warp_markers.add_warp_marker,
            {"add_warp_marker": reply},
            track_index=1,
            clip_index=1,
            beat_time=2.0,
        )
        assert fake.calls == [
            ("add_warp_marker", {"track_index": 0, "clip_index": 0, "beat_time": 2.0})
        ]
        data = json.loads(out)
        assert data["track_index"] == 1
        assert data["clip_index"] == 1
        assert data["added"] == {"beat_time": 2.0, "sample_time": 1.0}

    def test_add_warp_marker_sends_explicit_sample_time(self):
        out, fake = _run(
            warp_markers.add_warp_marker,
            {"add_warp_marker": {"added": {"beat_time": 2.0, "sample_time": 1.25}}},
            track_index=1,
            clip_index=2,
            beat_time=2.0,
            sample_time=1.25,
        )
        assert fake.calls == [
            (
                "add_warp_marker",
                {"track_index": 0, "clip_index": 1, "beat_time": 2.0, "sample_time": 1.25},
            )
        ]
        data = json.loads(out)
        assert data["track_index"] == 1
        assert data["clip_index"] == 2

    def test_move_warp_marker_sends_distance(self):
        reply = {
            "track_index": 0,
            "clip_index": 0,
            "moved": {
                "from_beat_time": 2.0,
                "to_beat_time": 1.95,
                "beat_time_distance": -0.05,
                "sample_time": 1.0,
            },
            "before": [],
            "after": [],
        }
        out, fake = _run(
            warp_markers.move_warp_marker,
            {"move_warp_marker": reply},
            track_index=1,
            clip_index=1,
            beat_time=2.0,
            beat_time_distance=-0.05,
        )
        assert fake.calls == [
            (
                "move_warp_marker",
                {
                    "track_index": 0,
                    "clip_index": 0,
                    "beat_time": 2.0,
                    "beat_time_distance": -0.05,
                },
            )
        ]
        data = json.loads(out)
        assert data["moved"]["to_beat_time"] == 1.95

    def test_remove_warp_marker_sends_beat_time(self):
        reply = {
            "track_index": 0,
            "clip_index": 0,
            "removed": {"beat_time": 2.0, "sample_time": 1.0},
            "before": [],
            "after": [],
        }
        out, fake = _run(
            warp_markers.remove_warp_marker,
            {"remove_warp_marker": reply},
            track_index=1,
            clip_index=1,
            beat_time=2.0,
        )
        assert fake.calls == [
            ("remove_warp_marker", {"track_index": 0, "clip_index": 0, "beat_time": 2.0})
        ]
        assert json.loads(out)["removed"] == {"beat_time": 2.0, "sample_time": 1.0}


class TestWarpMarkerToolsValidationBeforeConnect:
    @pytest.mark.parametrize(
        "tool,kwargs,expected",
        [
            (warp_markers.get_clip_warp_markers, {"track_index": 0, "clip_index": 1}, "track_index must be >= 1"),
            (warp_markers.get_clip_warp_markers, {"track_index": 1, "clip_index": 0}, "clip_index must be >= 1"),
            (warp_markers.get_clip_warp_markers, {"track_index": True, "clip_index": 1}, "track_index must be a 1-based integer"),
            (warp_markers.get_clip_warp_markers, {"track_index": 1, "clip_index": "1"}, "clip_index must be a 1-based integer"),
            (warp_markers.add_warp_marker, {"track_index": 1, "clip_index": 1, "beat_time": float("nan")}, "beat_time must be a finite number"),
            (warp_markers.add_warp_marker, {"track_index": 1, "clip_index": 1, "beat_time": True}, "beat_time must be a finite number"),
            (warp_markers.add_warp_marker, {"track_index": 1, "clip_index": 1, "beat_time": 2.0, "sample_time": -0.5}, "sample_time must be >= 0"),
            (warp_markers.add_warp_marker, {"track_index": 1, "clip_index": 1, "beat_time": 2.0, "sample_time": float("inf")}, "sample_time must be a finite number"),
            (warp_markers.move_warp_marker, {"track_index": 1, "clip_index": 1, "beat_time": 2.0, "beat_time_distance": float("inf")}, "beat_time_distance must be a finite number"),
            (warp_markers.remove_warp_marker, {"track_index": 1, "clip_index": 1, "beat_time": "bad"}, "beat_time must be a finite number"),
        ],
    )
    def test_invalid_arguments_fail_before_connecting(self, tool, kwargs, expected):
        with patch("MCP_Server.connection.get_ableton_connection") as get_conn:
            out = tool(MagicMock(), **kwargs)
        assert expected in out
        get_conn.assert_not_called()

    def test_remote_error_is_surfaced(self):
        out, _ = _run(
            warp_markers.move_warp_marker,
            {"move_warp_marker": LiveCommandError("Clip is not warped")},
            track_index=1,
            clip_index=1,
            beat_time=2.0,
            beat_time_distance=-0.05,
        )
        assert out == "Error moving warp marker: Clip is not warped"


class TestWarpMarkerToolsEndToEndWithFakeScript:
    def test_full_pin_move_remove_and_refusals(self):
        warped = FakeClip(name="Acme Strum", warp_markers=[(0.0, 0.0), (8.0, 4.0)])
        unwarped = FakeClip(name="Acme Dry", warping=False, warp_markers=[(0.0, 0.0)])
        midi = FakeClip(name="Acme Keys", is_audio=False, warping=False)
        song = FakeSong([FakeTrack("Northwind", [warped, unwarped, midi])])
        bridge = ScriptBridge(_make_script(song))

        with patch("MCP_Server.connection.get_ableton_connection", return_value=bridge):
            added = json.loads(warp_markers.add_warp_marker(MagicMock(), 1, 1, 2.0))
            warp_markers.add_warp_marker(MagicMock(), 1, 1, 1.0)
            warp_markers.add_warp_marker(MagicMock(), 1, 1, 3.0)
            moved = json.loads(warp_markers.move_warp_marker(MagicMock(), 1, 1, 2.0, -0.05))
            listed = json.loads(warp_markers.get_clip_warp_markers(MagicMock(), 1, 1))
            removed = json.loads(warp_markers.remove_warp_marker(MagicMock(), 1, 1, 1.95))

            unwarped_err = warp_markers.add_warp_marker(MagicMock(), 1, 2, 1.0)
            midi_err = warp_markers.get_clip_warp_markers(MagicMock(), 1, 3)
            cross_err = warp_markers.move_warp_marker(MagicMock(), 1, 1, 1.0, 2.5)
            missing_err = warp_markers.remove_warp_marker(MagicMock(), 1, 1, 5.5)

        assert added["track_index"] == 1
        assert added["clip_index"] == 1
        assert moved["moved"]["to_beat_time"] == pytest.approx(1.95)
        assert moved["moved"]["sample_time"] == pytest.approx(added["added"]["sample_time"])
        assert listed["warp_markers"] == moved["after"]
        assert len(removed["after"]) == len(removed["before"]) - 1
        assert "not warped" in unwarped_err
        assert "not an audio clip" in midi_err
        assert "would cross or reach the next warp marker" in cross_err
        assert "No warp marker found" in missing_err
