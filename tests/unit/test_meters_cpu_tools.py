"""MCP-side unit tests for get_output_meters and get_cpu_load."""

import json
import os
import sys
from unittest.mock import MagicMock, patch

import pytest

_mock_fastmcp = MagicMock()
_mock_fastmcp.FastMCP.return_value.tool.return_value = lambda fn: fn
sys.modules.setdefault("mcp", MagicMock())
sys.modules.setdefault("mcp.server", MagicMock())
sys.modules.setdefault("mcp.server.fastmcp", _mock_fastmcp)

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))

from MCP_Server import connection, tools  # noqa: E402
from MCP_Server.tools import meters as meters_module  # noqa: E402
from MCP_Server.tools.meters import (  # noqa: E402
    get_cpu_load,
    get_output_meters,
    raw_meter_to_db,
)
from tests.unit.test_remote_script_meters_cpu import (  # noqa: E402
    FakeApplication,
    FakeTrack,
    _make_script,
)

CTX = MagicMock()


class TestRawMeterToDb:
    @pytest.mark.parametrize(
        "raw,expected",
        [
            (0.0, None),
            (-0.1, None),
            (1.0, 6.0),
            (1.2, 6.0),
            (70.0 / 76.0, 0.0),
            (64.0 / 76.0, -6.0),
            (58.0 / 76.0, -12.0),
            (10.0 / 76.0, -60.0),
        ],
    )
    def test_converts_live_meter_scale_to_dbfs(self, raw, expected):
        assert raw_meter_to_db(raw) == expected


class TestGetOutputMetersTool:
    def test_module_registered_in_tool_modules(self):
        assert meters_module in tools.TOOL_MODULES

    def test_default_call_converts_indices_and_formats_db_and_raw(self):
        mock_conn = MagicMock()
        mock_conn.send_command.return_value = {
            "duration_ms": 500.0,
            "elapsed_ms": 508.2,
            "sample_count": 6,
            "is_playing": True,
            "tracks": [
                {
                    "index": 0,
                    "name": "Vocals",
                    "kind": "audio",
                    "has_audio_output": True,
                    "peak": {"left": 0.763158, "right": 0.763158, "level": 0.763158},
                    "average": {"left": 0.684211, "right": 0.684211, "level": 0.684211},
                },
                {
                    "index": 1,
                    "name": "Silent",
                    "kind": "audio",
                    "has_audio_output": True,
                    "peak": {"left": 0.0, "right": 0.0, "level": 0.0},
                    "average": {"left": 0.0, "right": 0.0, "level": 0.0},
                },
            ],
            "return_tracks": [
                {
                    "return_track": "A",
                    "name": "A-Reverb",
                    "has_audio_output": True,
                    "peak": {"left": 0.0, "right": 0.0, "level": 0.0},
                    "average": {"left": 0.0, "right": 0.0, "level": 0.0},
                }
            ],
            "main": {
                "name": "Main",
                "has_audio_output": True,
                "peak": {"left": 0.763158, "right": 0.763158, "level": 0.763158},
                "average": {"left": 0.684211, "right": 0.684211, "level": 0.684211},
            },
        }

        with patch.object(connection, "get_ableton_connection", return_value=mock_conn):
            raw_out = get_output_meters(CTX)

        mock_conn.send_command.assert_called_once_with(
            "get_output_meters", {"duration_ms": 500.0}
        )
        out = json.loads(raw_out)
        assert out["duration_ms"] == 500.0
        assert out["sample_count"] == 6
        assert out["is_playing"] is True
        assert out["tracks"][0]["track_index"] == 1
        assert "index" not in out["tracks"][0]
        assert out["tracks"][0]["peak"]["level"] == 0.763158
        assert out["tracks"][0]["peak"]["level_db"] == -12.0
        assert out["tracks"][0]["average"]["level_db"] == -18.0
        assert out["tracks"][1]["track_index"] == 2
        assert out["tracks"][1]["peak"]["level"] == 0.0
        assert out["tracks"][1]["peak"]["level_db"] is None
        assert out["return_tracks"][0]["return_track"] == "A"
        assert out["main"]["peak"]["level_db"] == -12.0

    def test_converts_and_deduplicates_one_based_track_indices(self):
        mock_conn = MagicMock()
        mock_conn.send_command.return_value = {
            "duration_ms": 250.0,
            "elapsed_ms": 255.0,
            "sample_count": 3,
            "is_playing": False,
            "tracks": [],
            "return_tracks": [],
            "main": None,
        }

        with patch.object(connection, "get_ableton_connection", return_value=mock_conn):
            out = json.loads(get_output_meters(CTX, track_indices=[3, 1, 3], duration_ms=250))

        mock_conn.send_command.assert_called_once_with(
            "get_output_meters", {"duration_ms": 250.0, "track_indices": [2, 0]}
        )
        assert out["main"] is None

    @pytest.mark.parametrize(
        "kwargs,expected",
        [
            ({"duration_ms": 0}, "between 1 and 5000"),
            ({"duration_ms": -100}, "between 1 and 5000"),
            ({"duration_ms": 5001}, "between 1 and 5000"),
            ({"duration_ms": True}, "must be a number"),
            ({"duration_ms": "500"}, "must be a number"),
            ({"duration_ms": float("nan")}, "finite"),
            ({"duration_ms": float("inf")}, "finite"),
            ({"track_indices": []}, "must not be empty"),
            ({"track_indices": [0]}, "1-based"),
            ({"track_indices": [-2]}, "1-based"),
            ({"track_indices": [True]}, "1-based integers"),
            ({"track_indices": ["1"]}, "1-based integers"),
            ({"track_indices": "1"}, "must be a list"),
            ({"track_indices": 1}, "must be a list"),
        ],
    )
    def test_validates_inputs_before_connecting_to_live(self, kwargs, expected):
        with patch.object(connection, "get_ableton_connection") as mock_get_conn:
            out = get_output_meters(CTX, **kwargs)

        assert out.startswith("Error reading output meters:")
        assert expected in out
        mock_get_conn.assert_not_called()

    def test_surfaces_remote_error_cleanly(self):
        mock_conn = MagicMock()
        mock_conn.send_command.side_effect = connection.AbletonError("track_index 9 is out of range")

        with patch.object(connection, "get_ableton_connection", return_value=mock_conn):
            out = get_output_meters(CTX, track_indices=[9])

        assert out == "Error reading output meters: track_index 9 is out of range"

    def test_end_to_end_with_fake_remote_script_matches_acceptance(self):
        """One playing track and Main above -60 dB; silent tracks at 0."""
        tracks = [
            FakeTrack("Active", samples=[(0.763158, 0.763158, 0.763158)]),
            FakeTrack("Quiet", samples=[(0.0, 0.0, 0.0)]),
            FakeTrack("Empty MIDI", is_audio=False, has_audio_output=False),
        ]
        main = FakeTrack("Main", samples=[(0.763158, 0.763158, 0.763158)])
        script, _ = _make_script(
            tracks=tracks, return_tracks=[], master_track=main, is_playing=True
        )

        class _Bridge:
            def send_command(self, cmd, params=None):
                reply = script._process_command({"type": cmd, "params": params or {}})
                assert reply["status"] == "success", reply
                return reply["result"]

        with patch.object(connection, "get_ableton_connection", return_value=_Bridge()):
            out = json.loads(get_output_meters(CTX, duration_ms=300))

        assert out["tracks"][0]["track_index"] == 1
        assert out["tracks"][0]["peak"]["level_db"] > -60.0
        assert out["main"]["peak"]["level_db"] > -60.0
        assert out["tracks"][1]["peak"]["level"] == 0.0
        assert out["tracks"][1]["peak"]["level_db"] is None
        assert out["tracks"][2]["has_audio_output"] is False
        assert out["tracks"][2]["peak"]["level"] == 0.0


class TestGetCpuLoadTool:
    def test_returns_average_and_peak_usage_json(self):
        mock_conn = MagicMock()
        mock_conn.send_command.return_value = {
            "average_process_usage": 4.5,
            "peak_process_usage": 6.25,
        }

        with patch.object(connection, "get_ableton_connection", return_value=mock_conn):
            out = json.loads(get_cpu_load(CTX))

        mock_conn.send_command.assert_called_once_with("get_cpu_load")
        assert out == {
            "average_process_usage": 4.5,
            "peak_process_usage": 6.25,
        }

    def test_end_to_end_rises_when_heavy_plugin_turns_on(self):
        app = FakeApplication(average_process_usage=1.2, peak_process_usage=1.5)
        script, _ = _make_script(app=app)

        class _Bridge:
            def send_command(self, cmd, params=None):
                reply = script._process_command({"type": cmd, "params": params or {}})
                assert reply["status"] == "success", reply
                return reply["result"]

        with patch.object(connection, "get_ableton_connection", return_value=_Bridge()):
            before = json.loads(get_cpu_load(CTX))
            app.average_process_usage = 9.5
            app.peak_process_usage = 12.0
            after = json.loads(get_cpu_load(CTX))

        assert after["average_process_usage"] > before["average_process_usage"]
        assert after["peak_process_usage"] > before["peak_process_usage"]

    def test_surfaces_connection_error_cleanly(self):
        with patch.object(
            connection,
            "get_ableton_connection",
            side_effect=connection.AbletonError("Could not connect"),
        ):
            out = get_cpu_load(CTX)

        assert out == "Error reading CPU load: Could not connect"
