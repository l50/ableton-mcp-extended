"""Unit tests for select_track and get_selected_track with a fake Live Song."""

import json
import os
import sys
import types
from unittest.mock import MagicMock, patch

import pytest

if "MCP_Server.server" not in sys.modules:
    _mock_fastmcp = MagicMock()
    _mock_fastmcp.FastMCP.return_value.tool.return_value = lambda fn: fn
    sys.modules["mcp"] = MagicMock()
    sys.modules["mcp.server"] = MagicMock()
    sys.modules["mcp.server.fastmcp"] = _mock_fastmcp


class _StubControlSurface:
    def __init__(self, c_instance=None):
        pass

    def log_message(self, msg):
        pass


_framework = types.ModuleType("_Framework")
_cs_module = types.ModuleType("_Framework.ControlSurface")
_cs_module.ControlSurface = _StubControlSurface
sys.modules.setdefault("_Framework", _framework)
sys.modules.setdefault("_Framework.ControlSurface", _cs_module)

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))

from AbletonMCP_Remote_Script import AbletonMCP  # noqa: E402
from MCP_Server import connection, live_ui_state, tools  # noqa: E402
from tests.unit.ui_fakes import FakeUI  # noqa: E402

CTX = MagicMock()


class _FakeDevice:
    def __init__(self, name):
        self.name = name


class _FakeTrack:
    def __init__(self, name, devices=(), is_foldable=False):
        self.name = name
        self.devices = list(devices)
        self.is_foldable = is_foldable


class _FakeSongView:
    def __init__(self, initial=None, reject_selection=False, override_selected=None):
        self._selected_track = initial
        self.writes = []
        self.reject_selection = reject_selection
        self.override_selected = override_selected

    @property
    def selected_track(self):
        return self._selected_track

    @selected_track.setter
    def selected_track(self, track):
        self.writes.append(track)
        if self.reject_selection:
            if self.override_selected is not None:
                self._selected_track = self.override_selected
            return
        self._selected_track = track


class _FakeSong:
    def __init__(self, tracks=(), returns=(), selected=None, **view_kwargs):
        self.tracks = list(tracks)
        self.return_tracks = list(returns)
        self.master_track = _FakeTrack("Main")
        initial = selected if selected is not None else (self.tracks[0] if self.tracks else None)
        self.view = _FakeSongView(initial=initial, **view_kwargs)
        self.undo_history = []
        self.can_undo = False


def _make_script(song):
    script = AbletonMCP.__new__(AbletonMCP)
    script._song = song
    script.log_message = MagicMock()
    script.schedule_message = MagicMock(side_effect=lambda _delay, fn: fn())
    return script


class _RemoteScriptBridge:
    """Connects MCP tools directly to AbletonMCP._process_command on a fake song."""

    def __init__(self, script):
        self.script = script

    def send_command(self, command_type, params=None):
        response = self.script._process_command({"type": command_type, "params": params or {}})
        if response.get("status") == "error":
            raise connection.AbletonError(response.get("message", "Unknown error"))
        return response.get("result", {})


# ── Remote Script: select_track ────────────────────────────────────────


class TestRemoteSelectTrack:
    def test_selects_unselected_track_and_reads_it_back(self):
        drums = _FakeTrack("Drums", devices=[_FakeDevice("Drum Rack")])
        bass = _FakeTrack("Bass", devices=[_FakeDevice("EQ Eight")])
        guitar = _FakeTrack("Guitar", devices=[])
        song = _FakeSong([drums, bass, guitar], selected=drums)
        script = _make_script(song)

        response = script._process_command({"type": "select_track", "params": {"track_index": 2}})

        assert response == {
            "status": "success",
            "result": {"selected_track": {"index": 2, "name": "Guitar"}},
        }
        assert song.view.selected_track is guitar
        assert song.view.writes == [guitar]
        assert [d.name for d in drums.devices] == ["Drum Rack"]
        assert [d.name for d in bass.devices] == ["EQ Eight"]
        assert guitar.devices == []
        assert song.undo_history == []
        assert song.can_undo is False

    def test_selecting_already_selected_track_is_idempotent(self):
        drums = _FakeTrack("Drums")
        bass = _FakeTrack("Bass")
        song = _FakeSong([drums, bass], selected=bass)
        script = _make_script(song)

        response = script._process_command({"type": "select_track", "params": {"track_index": 1}})

        assert response == {
            "status": "success",
            "result": {"selected_track": {"index": 1, "name": "Bass"}},
        }
        assert song.view.selected_track is bass

    def test_selects_group_track(self):
        group = _FakeTrack("Vocals", is_foldable=True)
        lead = _FakeTrack("Lead Vox")
        song = _FakeSong([group, lead], selected=lead)
        script = _make_script(song)

        response = script._process_command({"type": "select_track", "params": {"track_index": 0}})

        assert response == {
            "status": "success",
            "result": {"selected_track": {"index": 0, "name": "Vocals"}},
        }
        assert song.view.selected_track is group

    def test_selects_session_track_when_master_was_selected(self):
        drums = _FakeTrack("Drums")
        song = _FakeSong([drums])
        song.view._selected_track = song.master_track
        script = _make_script(song)

        response = script._process_command({"type": "select_track", "params": {"track_index": 0}})

        assert response == {
            "status": "success",
            "result": {"selected_track": {"index": 0, "name": "Drums"}},
        }
        assert song.view.selected_track is drums

    @pytest.mark.parametrize("bad_index", [-1, 2, 99])
    def test_out_of_range_index_refused_before_changing_selection(self, bad_index):
        drums = _FakeTrack("Drums")
        bass = _FakeTrack("Bass")
        song = _FakeSong([drums, bass], selected=drums)
        script = _make_script(song)

        response = script._process_command(
            {"type": "select_track", "params": {"track_index": bad_index}}
        )

        assert response["status"] == "error"
        assert "out of range" in response["message"]
        assert "(1-2)" in response["message"]
        assert song.view.selected_track is drums
        assert song.view.writes == []

    def test_empty_set_refuses_without_range_hint(self):
        song = _FakeSong([])
        script = _make_script(song)

        response = script._process_command({"type": "select_track", "params": {"track_index": 0}})

        assert response["status"] == "error"
        assert "the Set has 0 track(s)" in response["message"]
        assert "(1-" not in response["message"]
        assert song.view.writes == []

    @pytest.mark.parametrize("bad_value", [None, True, False, "1", 1.5])
    def test_non_integer_index_refused_before_changing_selection(self, bad_value):
        drums = _FakeTrack("Drums")
        song = _FakeSong([drums], selected=drums)
        script = _make_script(song)

        response = script._process_command(
            {"type": "select_track", "params": {"track_index": bad_value}}
        )

        assert response["status"] == "error"
        assert "integer" in response["message"]
        assert song.view.selected_track is drums
        assert song.view.writes == []

    def test_fails_when_live_readback_does_not_match_target(self):
        drums = _FakeTrack("Drums")
        bass = _FakeTrack("Bass")
        song = _FakeSong([drums, bass], selected=drums, reject_selection=True)
        script = _make_script(song)

        response = script._process_command({"type": "select_track", "params": {"track_index": 1}})

        assert response["status"] == "error"
        assert "Live did not select track 'Bass' (track_index 2)" in response["message"]
        assert "selected track is {'index': 1, 'name': 'Drums'}" in response["message"]

    def test_readback_mismatch_reports_actual_track_one_based(self):
        tracks = [_FakeTrack(n) for n in ("Drums", "Bass", "Guitar L", "Guitar R")]
        song = _FakeSong(tracks, selected=tracks[2], reject_selection=True)
        script = _make_script(song)

        response = script._process_command({"type": "select_track", "params": {"track_index": 3}})

        assert response["status"] == "error"
        assert "Live did not select track 'Guitar R' (track_index 4)" in response["message"]
        assert "selected track is {'index': 3, 'name': 'Guitar L'}" in response["message"]

    def test_fails_cleanly_when_readback_is_none(self):
        drums = _FakeTrack("Drums")
        song = _FakeSong([drums], selected=None, reject_selection=True)
        song.view._selected_track = None
        script = _make_script(song)

        response = script._process_command({"type": "select_track", "params": {"track_index": 0}})

        assert response["status"] == "error"
        assert "selected track is None" in response["message"]


# ── Remote Script: get_selected_track ──────────────────────────────────


class TestRemoteGetSelectedTrack:
    def test_reports_selected_session_track(self):
        drums, bass = _FakeTrack("Drums"), _FakeTrack("Bass")
        song = _FakeSong([drums, bass], selected=bass)
        script = _make_script(song)

        response = script._process_command({"type": "get_selected_track", "params": {}})

        assert response == {
            "status": "success",
            "result": {"selected_track": {"index": 1, "name": "Bass"}},
        }
        assert song.view.writes == []

    def test_reports_selected_return_track(self):
        drums = _FakeTrack("Drums")
        reverb = _FakeTrack("A-Reverb")
        song = _FakeSong([drums], returns=[reverb], selected=reverb)
        script = _make_script(song)

        response = script._process_command({"type": "get_selected_track", "params": {}})

        assert response == {
            "status": "success",
            "result": {"selected_track": {"return_track": "A", "name": "A-Reverb"}},
        }

    def test_reports_selected_master_track(self):
        drums = _FakeTrack("Drums")
        song = _FakeSong([drums])
        song.view._selected_track = song.master_track
        script = _make_script(song)

        response = script._process_command({"type": "get_selected_track", "params": {}})

        assert response == {
            "status": "success",
            "result": {"selected_track": {"master": True, "name": "Main"}},
        }

    def test_reports_none_when_no_track_selected_or_view_missing(self):
        song = _FakeSong([])
        song.view = None
        script = _make_script(song)

        response = script._process_command({"type": "get_selected_track", "params": {}})

        assert response == {"status": "success", "result": {"selected_track": None}}

    def test_logs_and_reports_unexpected_error(self):
        class _BrokenSong:
            view = _FakeSongView(initial=_FakeTrack("Drums"))

            @property
            def tracks(self):
                raise RuntimeError("song unavailable")

        script = _make_script(_BrokenSong())

        response = script._process_command({"type": "get_selected_track", "params": {}})

        assert response["status"] == "error"
        assert "song unavailable" in response["message"]
        script.log_message.assert_called()


# ── MCP tool layer + end-to-end with fake song ─────────────────────────


class TestSelectTrackTool:
    @pytest.mark.parametrize("bad_index", [0, -1, True, False, "2", 1.5])
    def test_invalid_index_rejected_before_the_socket(self, bad_index):
        mock_ableton = MagicMock()
        with patch.object(connection, "get_ableton_connection", return_value=mock_ableton):
            result = tools.tracks.select_track(CTX, track_index=bad_index)
        assert result.startswith("Error selecting track:")
        mock_ableton.send_command.assert_not_called()

    def test_fails_if_remote_reply_does_not_confirm_requested_index(self):
        mock_ableton = MagicMock()
        mock_ableton.send_command.return_value = {
            "selected_track": {"index": 0, "name": "Drums"}
        }
        with patch.object(connection, "get_ableton_connection", return_value=mock_ableton):
            result = tools.tracks.select_track(CTX, track_index=2)
        assert "did not confirm track 2" in result

    def test_end_to_end_select_and_get_ui_state_with_fake_song(self, monkeypatch):
        drums = _FakeTrack("Drums", devices=[_FakeDevice("Drum Rack")])
        bass = _FakeTrack("Bass", devices=[_FakeDevice("Compressor")])
        guitar = _FakeTrack("Guitar", devices=[])
        song = _FakeSong([drums, bass, guitar], selected=drums)
        script = _make_script(song)
        bridge = _RemoteScriptBridge(script)
        monkeypatch.setattr(live_ui_state, "_default_driver", lambda: FakeUI())

        with patch.object(connection, "get_ableton_connection", return_value=bridge):
            before = json.loads(tools.ui_state.get_ui_state(CTX))
            selected = json.loads(tools.tracks.select_track(CTX, track_index=2))
            after = json.loads(tools.ui_state.get_ui_state(CTX))
            refused = tools.tracks.select_track(CTX, track_index=99)
            after_refused = json.loads(tools.ui_state.get_ui_state(CTX))

        assert before["selected_track"] == {"index": 1, "name": "Drums"}
        assert selected == {"ok": True, "selected_track": {"index": 2, "name": "Bass"}}
        assert after["selected_track"] == {"index": 2, "name": "Bass"}
        assert "out of range" in refused
        assert after_refused["selected_track"] == {"index": 2, "name": "Bass"}
        assert [d.name for d in drums.devices] == ["Drum Rack"]
        assert [d.name for d in bass.devices] == ["Compressor"]
        assert guitar.devices == []
        assert song.undo_history == []
