"""The capture_device_window MCP tool: arguments passed on, replies always JSON, description."""

import inspect
import json
from unittest.mock import MagicMock, patch

from MCP_Server import live_plugin_window as pw
from MCP_Server import tools

CTX = MagicMock()


def test_plugin_window_tool_passes_its_arguments_on_with_the_armed_track_reader():
    fake = {"ok": True, "tool": "capture_device_window", "path": "/x/a.png"}
    with patch.object(pw, "capture_device_window", return_value=fake) as capture:
        out = json.loads(
            tools.plugin_window.capture_device_window(
                CTX, 2, 1, "/x/a.png", True, [4, 8, 2], True
            )
        )
    assert out == fake
    capture.assert_called_once()
    assert capture.call_args.args == (2, 1, "/x/a.png", True, [4, 8, 2], True)
    assert capture.call_args.kwargs["armed_reader"] is tools.ui_state.armed_tracks_reader


def test_plugin_window_tool_defaults_leave_everything_to_the_tool():
    with patch.object(pw, "capture_device_window", return_value={"ok": True}) as capture:
        tools.plugin_window.capture_device_window(CTX, 1, 1)
    assert capture.call_args.args == (1, 1, None, None, None, False)


def test_plugin_window_tool_rejects_zero_based_indices():
    out_track = json.loads(tools.plugin_window.capture_device_window(CTX, 0, 1))
    assert out_track["ok"] is False
    assert "track_index must be >= 1 (1-based), got 0" in out_track["error"]
    out_device = json.loads(tools.plugin_window.capture_device_window(CTX, 1, 0))
    assert out_device["ok"] is False
    assert "device_index must be >= 1 (1-based), got 0" in out_device["error"]


def test_plugin_window_tool_reply_is_json_even_when_the_capture_raises():
    with patch.object(pw, "capture_device_window", side_effect=RuntimeError("boom")):
        out = json.loads(tools.plugin_window.capture_device_window(CTX, 1, 1))
    assert out["ok"] is False and out["tool"] == "capture_device_window"
    assert "Error capturing a plug-in window: boom" in out["error"]


def test_plugin_window_tool_has_its_parameters_and_states_its_limits_in_the_description():
    fn = tools.plugin_window.capture_device_window
    assert list(inspect.signature(fn).parameters) == [
        "ctx", "track_index", "device_index", "output_path", "leave_open", "while_playing",
        "overwrite",
    ]
    doc = fn.__doc__
    for limit in (pw.MAX_FPS, pw.MAX_FRAMES, pw.MAX_SECONDS):
        assert f"{limit:g}" in doc
    assert "{fps}" not in doc and "window id" in doc and "PNG" in doc
    assert "never arms a track or records" in doc
    assert "1-based" in doc and "0-based" not in doc
