"""Unit tests for multi-track selection protection on mixer setters (issue #51).

Models Ableton Live's linked multi-selection behaviour on a fake Song:
writing a mixer parameter (volume, panning, or track-strip state when enabled)
on one track of a multi-track selection applies the same change to every other
selected track. Covers both direct selection detection (is_part_of_selection)
and the before/after snapshot + restore fallback, automated parameters, return
tracks, and end-to-end MCP tool replies.
"""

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
from MCP_Server import connection, tools  # noqa: E402
from MCP_Server.tools.tracks import _format_db  # noqa: E402

CTX = MagicMock()

IN, AUTO, OFF = 0, 1, 2


class _Routing:
    def __init__(self, name):
        self.display_name = name

    def __eq__(self, other):
        return isinstance(other, _Routing) and self.display_name == other.display_name


_DEFAULT_INPUTS = {
    "Ext. In": ["1", "2", "1/2"],
    "No Input": [],
}


class LinkedParam:
    """DeviceParameter that mirrors Live's linked multi-selection delta."""

    def __init__(
        self,
        name,
        track,
        attr,
        value=0.85,
        min_val=0.0,
        max_val=1.0,
        automation_state=0,
        is_volume=False,
    ):
        self.name = name
        self._track = track
        self._attr = attr
        self._value = float(value)
        self.min = float(min_val)
        self.max = float(max_val)
        self.automation_state = automation_state
        self._is_volume = is_volume
        self.writes = []

    @property
    def value(self):
        return self._value

    @value.setter
    def value(self, new_val):
        clamped = max(self.min, min(self.max, float(new_val)))
        delta = clamped - self._value
        self._value = clamped
        self.writes.append(clamped)
        song = self._track._song
        if song is None or not song._linking_enabled:
            return
        if self._track in song.multi_selected and len(song.multi_selected) > 1:
            for other in song.multi_selected:
                if other is self._track:
                    continue
                other_param = getattr(other.mixer_device, self._attr, None)
                if other_param is None or other._freeze_param:
                    continue
                other_clamped = max(
                    other_param.min,
                    min(other_param.max, other_param._value + delta),
                )
                other_param._value = other_clamped
                if other_param.automation_state == 1 and abs(delta) > 1e-9:
                    other_param.automation_state = 2

    def str_for_value(self, val):
        if self._is_volume:
            return _format_db(val)
        return "{0:.2f}".format(val)


class LinkedMixer:
    def __init__(self, track, volume=0.85, panning=0.0, automation_state=0):
        self.volume = LinkedParam(
            "Track Volume",
            track,
            "volume",
            value=volume,
            min_val=0.0,
            max_val=1.0,
            automation_state=automation_state,
            is_volume=True,
        )
        self.panning = LinkedParam(
            "Track Panning",
            track,
            "panning",
            value=panning,
            min_val=-1.0,
            max_val=1.0,
            automation_state=0,
            is_volume=False,
        )
        self.sends = []


class LinkedTrack:
    """Track stub supporting multi-selection linking for mixer & strip controls."""

    is_foldable = False

    def __init__(
        self,
        name,
        volume=0.85,
        panning=0.0,
        automation_state=0,
        mute=False,
        solo=False,
        arm=False,
        monitoring=AUTO,
        input_type="Ext. In",
        input_channel="1",
        is_return=False,
        is_master=False,
    ):
        self.name = name
        self._song = None
        self._is_return = is_return
        self._is_master = is_master
        self._freeze_param = False
        self._reject_state_restore = False
        self.can_be_armed = not (is_return or is_master)
        self.is_frozen = False
        self.implicit_arm = False
        self.muted_via_solo = False
        self.has_audio_input = not (is_return or is_master)
        self.has_midi_input = False
        self.devices = []
        self.arrangement_clips = []
        self._mute = mute
        self._solo = solo
        self._arm = arm
        self._monitoring = monitoring
        self._types = {n: _Routing(n) for n in _DEFAULT_INPUTS}
        self._channels = {
            n: [_Routing(c) for c in chans] for n, chans in _DEFAULT_INPUTS.items()
        }
        self._input_type = self._types[input_type]
        self._input_channel = next(
            (c for c in self._channels[input_type] if c.display_name == input_channel),
            None,
        )
        self.mixer_device = LinkedMixer(
            self, volume=volume, panning=panning, automation_state=automation_state
        )

    def _linked_peers(self):
        song = self._song
        if song is None or not song._link_track_state:
            return []
        if self in song.multi_selected and len(song.multi_selected) > 1:
            return [t for t in song.multi_selected if t is not self]
        return []

    @property
    def mute(self):
        if self._is_master:
            raise RuntimeError("Master track has no mute")
        return self._mute

    @mute.setter
    def mute(self, value):
        if self._reject_state_restore:
            return
        self._mute = bool(value)
        for peer in self._linked_peers():
            if not peer._is_master and not peer._reject_state_restore:
                peer._mute = bool(value)

    @property
    def solo(self):
        if self._is_master:
            raise RuntimeError("Master track has no solo")
        return self._solo

    @solo.setter
    def solo(self, value):
        if self._reject_state_restore:
            return
        self._solo = bool(value)
        for peer in self._linked_peers():
            if not peer._is_master and not peer._reject_state_restore:
                peer._solo = bool(value)

    @property
    def arm(self):
        if not self.can_be_armed:
            raise RuntimeError("Track has no arm")
        return self._arm

    @arm.setter
    def arm(self, value):
        if self._reject_state_restore:
            return
        self._arm = bool(value)
        for peer in self._linked_peers():
            if peer.can_be_armed and not peer._reject_state_restore:
                peer._arm = bool(value)

    @property
    def current_monitoring_state(self):
        if not self.can_be_armed:
            raise RuntimeError("No monitoring")
        return self._monitoring

    @current_monitoring_state.setter
    def current_monitoring_state(self, value):
        if self._reject_state_restore:
            return
        self._monitoring = value
        for peer in self._linked_peers():
            if peer.can_be_armed and not peer._reject_state_restore:
                peer._monitoring = value

    @property
    def available_input_routing_types(self):
        return list(self._types.values())

    @property
    def available_input_routing_channels(self):
        return list(self._channels[self._input_type.display_name])

    @property
    def input_routing_type(self):
        if not self.can_be_armed:
            return None
        return self._input_type

    @input_routing_type.setter
    def input_routing_type(self, value):
        if self._reject_state_restore:
            return
        self._input_type = value
        chans = self._channels[value.display_name]
        self._input_channel = chans[0] if chans else None
        for peer in self._linked_peers():
            if peer.can_be_armed and not peer._reject_state_restore:
                peer._input_type = value
                peer_chans = peer._channels[value.display_name]
                peer._input_channel = peer_chans[0] if peer_chans else None

    @property
    def input_routing_channel(self):
        if not self.can_be_armed:
            return None
        return self._input_channel

    @input_routing_channel.setter
    def input_routing_channel(self, value):
        if self._reject_state_restore:
            return
        self._input_channel = value
        for peer in self._linked_peers():
            if peer.can_be_armed and not peer._reject_state_restore:
                peer._input_channel = value


class LinkedSong:
    """Fake Live Song modelling single-track and multi-track selections."""

    def __init__(
        self,
        tracks=(),
        returns=(),
        multi_selected=(),
        expose_is_part_of_selection=True,
        link_track_state=False,
    ):
        self.tracks = list(tracks)
        self.return_tracks = list(returns)
        self.master_track = LinkedTrack("Master", volume=0.85, panning=0.0, is_master=True)
        self.multi_selected = list(multi_selected)
        self._linking_enabled = True
        self._link_track_state = link_track_state
        for t in self.tracks + self.return_tracks + [self.master_track]:
            t._song = self
            if expose_is_part_of_selection:
                t.is_part_of_selection = t in self.multi_selected
        selected_primary = (
            self.multi_selected[0]
            if self.multi_selected
            else (self.tracks[0] if self.tracks else None)
        )
        self.view = types.SimpleNamespace(selected_track=selected_primary)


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
        response = self.script._process_command(
            {"type": command_type, "params": params or {}}
        )
        if response.get("status") == "error":
            raise connection.LiveCommandError(
                response.get("message", "Unknown error")
            )
        return response.get("result", {})


@pytest.fixture(autouse=True)
def _no_live_module(monkeypatch):
    monkeypatch.delitem(sys.modules, "Live", raising=False)


# ── Volume multi-track selection tests ───────────────────────────────


class TestLinkedTrackVolume:
    def test_single_selected_track_reply_is_unchanged(self):
        a = LinkedTrack("Guitar", volume=0.70)
        b = LinkedTrack("Bass", volume=0.715)
        song = LinkedSong([a, b], multi_selected=[a])
        bridge = _RemoteScriptBridge(_make_script(song))

        with patch.object(connection, "get_ableton_connection", return_value=bridge):
            reply = tools.tracks.set_track_volume(CTX, track_index=1, volume=0.4075)

        assert reply == "Set 'Guitar' fader to 0.4075 (≈ -17.7 dB)"
        assert "linked_changes" not in reply
        assert a.mixer_device.volume.value == pytest.approx(0.4075)
        assert b.mixer_device.volume.value == pytest.approx(0.715)

    def test_multi_selected_refuses_before_writing_via_is_part_of_selection(self):
        a = LinkedTrack("Track A", volume=0.70)
        b = LinkedTrack("Track B", volume=0.715)
        song = LinkedSong([a, b], multi_selected=[a, b], expose_is_part_of_selection=True)
        bridge = _RemoteScriptBridge(_make_script(song))

        with patch.object(connection, "get_ableton_connection", return_value=bridge):
            reply = tools.tracks.set_track_volume(CTX, track_index=1, volume=0.4075)

        assert reply.startswith("Error setting track volume:")
        assert "is part of a multi-track selection" in reply
        assert "deselect first or pass allow_linked=true" in reply
        assert "'Track A' (track 1)" in reply
        assert "'Track B' (track 2)" in reply
        # Nothing was written at all.
        assert a.mixer_device.volume.writes == []
        assert a.mixer_device.volume.value == pytest.approx(0.70)
        assert b.mixer_device.volume.value == pytest.approx(0.715)

    def test_snapshot_fallback_restores_all_tracks_and_raises_when_selection_api_absent(self):
        a = LinkedTrack("Track A", volume=0.70)
        b = LinkedTrack("Track B", volume=0.715)
        song = LinkedSong(
            [a, b],
            multi_selected=[a, b],
            expose_is_part_of_selection=False,
        )
        bridge = _RemoteScriptBridge(_make_script(song))

        with patch.object(connection, "get_ableton_connection", return_value=bridge):
            reply = tools.tracks.set_track_volume(CTX, track_index=1, volume=0.4075)

        assert reply.startswith("Error setting track volume:")
        assert "is part of a multi-track selection" in reply
        assert "restored to their original values" in reply
        assert "deselect first or pass allow_linked=true" in reply.lower()
        assert a.mixer_device.volume.value == pytest.approx(0.70)
        assert b.mixer_device.volume.value == pytest.approx(0.715)

    def test_snapshot_fallback_reports_unconfirmed_restore_on_clamping(self):
        # Track B starts at 0.20; moving Track A from 0.80 -> 0.20 clamps B to 0.00.
        # Restoring A (+0.60) moves B to 0.60, and restoring B (-0.40) moves A to 0.40.
        a = LinkedTrack("Track A", volume=0.80)
        b = LinkedTrack("Track B", volume=0.20)
        song = LinkedSong(
            [a, b],
            multi_selected=[a, b],
            expose_is_part_of_selection=False,
        )
        bridge = _RemoteScriptBridge(_make_script(song))

        with patch.object(connection, "get_ableton_connection", return_value=bridge):
            reply = tools.tracks.set_track_volume(CTX, track_index=1, volume=0.20)

        assert "could not confirm" in reply
        assert "Track A" in reply

    def test_allow_linked_true_writes_and_lists_both_tracks_with_before_after_db(self):
        a = LinkedTrack("Track A", volume=0.70)  # -6.0 dB
        b = LinkedTrack("Track B", volume=0.715)  # -5.4 dB
        c = LinkedTrack("Automated", volume=0.60, automation_state=1)  # unselected automated
        song = LinkedSong([a, b, c], multi_selected=[a, b], expose_is_part_of_selection=True)
        bridge = _RemoteScriptBridge(_make_script(song))

        with patch.object(connection, "get_ableton_connection", return_value=bridge):
            reply = tools.tracks.set_track_volume(
                CTX, track_index=1, volume=0.4075, allow_linked=True
            )

        assert reply.startswith("Set 'Track A' fader to 0.4075 (≈ -17.7 dB)")
        assert "linked_changes (2 tracks):" in reply
        assert "Track 1 'Track A': 0.7000 (-6.0 dB) -> 0.4075 (-17.7 dB)" in reply
        assert "Track 2 'Track B': 0.7150 (-5.4 dB) -> 0.4225 (-17.1 dB)" in reply
        assert "Automated" not in reply
        assert a.mixer_device.volume.value == pytest.approx(0.4075)
        assert b.mixer_device.volume.value == pytest.approx(0.4225)
        assert c.mixer_device.volume.value == pytest.approx(0.60)

    def test_unselected_track_succeeds_even_while_other_tracks_are_multi_selected(self):
        a = LinkedTrack("Track A", volume=0.70)
        b = LinkedTrack("Track B", volume=0.715)
        c = LinkedTrack("Track C", volume=0.85)
        song = LinkedSong([a, b, c], multi_selected=[a, b], expose_is_part_of_selection=True)
        bridge = _RemoteScriptBridge(_make_script(song))

        with patch.object(connection, "get_ableton_connection", return_value=bridge):
            reply = tools.tracks.set_track_volume(CTX, track_index=3, volume=0.50)

        assert reply == "Set 'Track C' fader to 0.5000 (≈ -14.0 dB)"
        assert a.mixer_device.volume.value == pytest.approx(0.70)
        assert b.mixer_device.volume.value == pytest.approx(0.715)
        assert c.mixer_device.volume.value == pytest.approx(0.50)

    def test_automated_selected_track_reported_only_when_it_actually_changes(self):
        a = LinkedTrack("Track A", volume=0.70)
        b = LinkedTrack("Auto B", volume=0.60, automation_state=1)
        b._freeze_param = True  # Live did not change Auto B's value at playhead
        song = LinkedSong([a, b], multi_selected=[a, b], expose_is_part_of_selection=True)
        bridge = _RemoteScriptBridge(_make_script(song))

        with patch.object(connection, "get_ableton_connection", return_value=bridge):
            reply = tools.tracks.set_track_volume(
                CTX, track_index=1, volume=0.50, allow_linked=True
            )

        # Only target changed -> reply unchanged, Auto B not reported.
        assert reply == "Set 'Track A' fader to 0.5000 (≈ -14.0 dB)"
        assert "linked_changes" not in reply

        # Now let Live actually move Auto B when Track A moves.
        b._freeze_param = False
        with patch.object(connection, "get_ableton_connection", return_value=bridge):
            reply2 = tools.tracks.set_track_volume(
                CTX, track_index=1, volume=0.40, allow_linked=True
            )
        assert "linked_changes (2 tracks):" in reply2
        assert "Track 2 'Auto B': 0.6000 (-10.0 dB) -> 0.5000 (-14.0 dB)" in reply2

    def test_allow_linked_true_with_single_track_keeps_reply_unchanged(self):
        a = LinkedTrack("Track A", volume=0.85)
        b = LinkedTrack("Track B", volume=0.85)
        song = LinkedSong([a, b], multi_selected=[a])
        bridge = _RemoteScriptBridge(_make_script(song))

        with patch.object(connection, "get_ableton_connection", return_value=bridge):
            reply = tools.tracks.set_track_volume(
                CTX, track_index=1, volume=0.70, allow_linked=True
            )

        assert reply == "Set 'Track A' fader to 0.7000 (≈ -6.0 dB)"

    def test_linked_return_tracks_format_return_letters(self):
        t = LinkedTrack("Drums", volume=0.85)
        r1 = LinkedTrack("A-Reverb", volume=0.70, is_return=True)
        r2 = LinkedTrack("B-Delay", volume=0.75, is_return=True)
        song = LinkedSong([t], returns=[r1, r2], multi_selected=[r1, r2])
        bridge = _RemoteScriptBridge(_make_script(song))

        with patch.object(connection, "get_ableton_connection", return_value=bridge):
            refused = tools.tracks.set_track_volume(CTX, track_index=2, volume=0.50)
            allowed = tools.tracks.set_track_volume(
                CTX, track_index=2, volume=0.50, allow_linked=True
            )

        assert "'A-Reverb' (return A)" in refused
        assert "'B-Delay' (return B)" in refused
        assert "Return A 'A-Reverb': 0.7000 (-6.0 dB) -> 0.5000 (-14.0 dB)" in allowed
        assert "Return B 'B-Delay': 0.7500 (-4.0 dB) -> 0.5500 (-12.0 dB)" in allowed


# ── Panning multi-track selection tests ──────────────────────────────


class TestLinkedTrackPanning:
    def test_single_selected_panning_reply_unchanged(self):
        a = LinkedTrack("Guitar", panning=0.0)
        b = LinkedTrack("Bass", panning=0.2)
        song = LinkedSong([a, b], multi_selected=[a])
        bridge = _RemoteScriptBridge(_make_script(song))

        with patch.object(connection, "get_ableton_connection", return_value=bridge):
            reply = tools.tracks.set_track_panning(CTX, track_index=1, panning=-0.5)

        assert reply == "Set 'Guitar' panning to -0.5000 (0.50 L)"
        assert b.mixer_device.panning.value == pytest.approx(0.2)

    def test_multi_selected_panning_refuses_by_default(self):
        a = LinkedTrack("Guitar", panning=0.0)
        b = LinkedTrack("Bass", panning=0.2)
        song = LinkedSong([a, b], multi_selected=[a, b], expose_is_part_of_selection=True)
        bridge = _RemoteScriptBridge(_make_script(song))

        with patch.object(connection, "get_ableton_connection", return_value=bridge):
            reply = tools.tracks.set_track_panning(CTX, track_index=1, panning=-0.5)

        assert reply.startswith("Error setting track panning:")
        assert "is part of a multi-track selection" in reply
        assert "deselect first or pass allow_linked=true" in reply
        assert a.mixer_device.panning.value == pytest.approx(0.0)
        assert b.mixer_device.panning.value == pytest.approx(0.2)

    def test_multi_selected_panning_fallback_restores_and_raises(self):
        a = LinkedTrack("Guitar", panning=0.0)
        b = LinkedTrack("Bass", panning=0.2)
        song = LinkedSong([a, b], multi_selected=[a, b], expose_is_part_of_selection=False)
        bridge = _RemoteScriptBridge(_make_script(song))

        with patch.object(connection, "get_ableton_connection", return_value=bridge):
            reply = tools.tracks.set_track_panning(CTX, track_index=1, panning=-0.5)

        assert "restored to their original values" in reply
        assert a.mixer_device.panning.value == pytest.approx(0.0)
        assert b.mixer_device.panning.value == pytest.approx(0.2)

    def test_multi_selected_panning_allow_linked_lists_both_tracks(self):
        a = LinkedTrack("Guitar", panning=0.0)
        b = LinkedTrack("Bass", panning=0.2)
        song = LinkedSong([a, b], multi_selected=[a, b], expose_is_part_of_selection=True)
        bridge = _RemoteScriptBridge(_make_script(song))

        with patch.object(connection, "get_ableton_connection", return_value=bridge):
            reply = tools.tracks.set_track_panning(
                CTX, track_index=1, panning=-0.5, allow_linked=True
            )

        assert reply.startswith("Set 'Guitar' panning to -0.5000 (0.50 L)")
        assert "linked_changes (2 tracks):" in reply
        assert "Track 1 'Guitar': 0.0000 (center) -> -0.5000 (0.50 L)" in reply
        assert "Track 2 'Bass': 0.2000 (0.20 R) -> -0.3000 (0.30 L)" in reply


# ── Recording / track-strip mixer setters ────────────────────────────


class TestLinkedTrackStripSetters:
    def test_mute_refuses_and_restores_when_linked_and_reports_with_allow_linked(self):
        a = LinkedTrack("Track A", mute=False)
        b = LinkedTrack("Track B", mute=False)
        song = LinkedSong([a, b], multi_selected=[a, b], link_track_state=True)
        bridge = _RemoteScriptBridge(_make_script(song))

        with patch.object(connection, "get_ableton_connection", return_value=bridge):
            refused = tools.recording.set_track_mute(CTX, track_index=1, mute=True)
            assert refused.startswith("Error setting track mute:")
            assert "is part of a multi-track selection" in refused
            assert a.mute is False and b.mute is False

            allowed = json.loads(
                tools.recording.set_track_mute(
                    CTX, track_index=1, mute=True, allow_linked=True
                )
            )
        assert allowed["ok"] is True
        assert a.mute is True and b.mute is True
        assert allowed["linked_changes"] == [
            {
                "track": {"index": 1, "name": "Track A"},
                "track_name": "Track A",
                "is_target": True,
                "before": False,
                "after": True,
            },
            {
                "track": {"index": 2, "name": "Track B"},
                "track_name": "Track B",
                "is_target": False,
                "before": False,
                "after": True,
            },
        ]

    def test_mute_unlinked_keeps_reply_unchanged(self):
        a = LinkedTrack("Track A", mute=False)
        b = LinkedTrack("Track B", mute=False)
        song = LinkedSong([a, b], multi_selected=[a], link_track_state=False)
        bridge = _RemoteScriptBridge(_make_script(song))

        with patch.object(connection, "get_ableton_connection", return_value=bridge):
            reply = json.loads(tools.recording.set_track_mute(CTX, track_index=1, mute=True))

        assert reply["ok"] is True
        assert "linked_changes" not in reply
        assert a.mute is True and b.mute is False

    def test_mute_fallback_restores_when_selection_api_absent(self):
        a = LinkedTrack("Track A", mute=False)
        b = LinkedTrack("Track B", mute=False)
        song = LinkedSong(
            [a, b],
            multi_selected=[a, b],
            expose_is_part_of_selection=False,
            link_track_state=True,
        )
        bridge = _RemoteScriptBridge(_make_script(song))

        with patch.object(connection, "get_ableton_connection", return_value=bridge):
            refused = tools.recording.set_track_mute(CTX, track_index=1, mute=True)

        assert "restored to their original values" in refused
        assert a.mute is False and b.mute is False

    def test_solo_and_exclusive_solo_with_linked_state(self):
        a = LinkedTrack("Track A", solo=False)
        b = LinkedTrack("Track B", solo=False)
        c = LinkedTrack("Track C", solo=True)
        song = LinkedSong([a, b, c], multi_selected=[a, b], link_track_state=True)
        bridge = _RemoteScriptBridge(_make_script(song))

        with patch.object(connection, "get_ableton_connection", return_value=bridge):
            refused = tools.recording.set_track_solo(CTX, track_index=1, solo=True)
            assert "is part of a multi-track selection" in refused
            assert a.solo is False and b.solo is False

            # With exclusive=True and allow_linked=True, C is intentionally unsoloed
            # and only the linked solo change on A and B appears in linked_changes.
            allowed = json.loads(
                tools.recording.set_track_solo(
                    CTX, track_index=1, solo=True, exclusive=True, allow_linked=True
                )
            )
        assert allowed["unsoloed"] == ["Track C"]
        assert [row["track_name"] for row in allowed["linked_changes"]] == ["Track A", "Track B"]

    def test_arm_linked_refuses_and_reports_with_allow_linked(self):
        a = LinkedTrack("Track A", arm=False)
        b = LinkedTrack("Track B", arm=False)
        song = LinkedSong([a, b], multi_selected=[a, b], link_track_state=True)
        bridge = _RemoteScriptBridge(_make_script(song))

        with patch.object(connection, "get_ableton_connection", return_value=bridge):
            refused = tools.recording.set_track_arm(CTX, track_index=1, arm=True)
            assert "is part of a multi-track selection" in refused
            assert a.arm is False and b.arm is False

            allowed = json.loads(
                tools.recording.set_track_arm(
                    CTX, track_index=1, arm=True, allow_linked=True
                )
            )
        assert allowed["ok"] is True
        assert len(allowed["linked_changes"]) == 2
        assert a.arm is True and b.arm is True

    def test_monitoring_linked_refuses_and_reports_with_allow_linked(self):
        a = LinkedTrack("Track A", monitoring=AUTO)
        b = LinkedTrack("Track B", monitoring=AUTO)
        song = LinkedSong([a, b], multi_selected=[a, b], link_track_state=True)
        bridge = _RemoteScriptBridge(_make_script(song))

        with patch.object(connection, "get_ableton_connection", return_value=bridge):
            refused = tools.recording.set_track_monitoring(CTX, state="in", track_index=1)
            assert "is part of a multi-track selection" in refused
            assert a.current_monitoring_state == AUTO
            assert b.current_monitoring_state == AUTO

            allowed = json.loads(
                tools.recording.set_track_monitoring(
                    CTX, state="in", track_index=1, allow_linked=True
                )
            )
        assert allowed["ok"] is True
        assert allowed["linked_changes"][0]["before"] == "auto"
        assert allowed["linked_changes"][0]["after"] == "in"
        assert allowed["linked_changes"][1]["track"] == {"index": 2, "name": "Track B"}

    def test_input_linked_refuses_and_reports_with_allow_linked(self):
        a = LinkedTrack("Track A", input_type="Ext. In", input_channel="1")
        b = LinkedTrack("Track B", input_type="Ext. In", input_channel="1")
        song = LinkedSong([a, b], multi_selected=[a, b], link_track_state=True)
        bridge = _RemoteScriptBridge(_make_script(song))

        with patch.object(connection, "get_ableton_connection", return_value=bridge):
            refused = tools.recording.set_track_input(
                CTX, input_type="No Input", track_index=1
            )
            assert "is part of a multi-track selection" in refused
            assert a.input_routing_type.display_name == "Ext. In"
            assert b.input_routing_type.display_name == "Ext. In"

            allowed = json.loads(
                tools.recording.set_track_input(
                    CTX, input_type="No Input", track_index=1, allow_linked=True
                )
            )
        assert allowed["ok"] is True
        assert len(allowed["linked_changes"]) == 2
        assert allowed["linked_changes"][1]["before"] == {"type": "Ext. In", "channel": "1"}
        assert allowed["linked_changes"][1]["after"] == {"type": "No Input", "channel": None}

    def test_input_fallback_restores_type_and_channel_when_selection_api_absent(self):
        a = LinkedTrack("Track A", input_type="Ext. In", input_channel="2")
        b = LinkedTrack("Track B", input_type="Ext. In", input_channel="2")
        song = LinkedSong(
            [a, b],
            multi_selected=[a, b],
            expose_is_part_of_selection=False,
            link_track_state=True,
        )
        bridge = _RemoteScriptBridge(_make_script(song))

        with patch.object(connection, "get_ableton_connection", return_value=bridge):
            refused = tools.recording.set_track_input(
                CTX, input_type="No Input", track_index=1
            )

        assert "restored to their original values" in refused
        assert a.input_routing_type.display_name == "Ext. In"
        assert a.input_routing_channel.display_name == "2"
        assert b.input_routing_type.display_name == "Ext. In"
        assert b.input_routing_channel.display_name == "2"

    def test_set_tracks_state_linked_refuses_and_reports_with_allow_linked(self):
        a = LinkedTrack("Track A", mute=False)
        b = LinkedTrack("Track B", mute=False)
        song = LinkedSong([a, b], multi_selected=[a, b], link_track_state=True)
        bridge = _RemoteScriptBridge(_make_script(song))

        with patch.object(connection, "get_ableton_connection", return_value=bridge):
            refused_mute = tools.recording.set_tracks_state(
                CTX, changes=[{"track_index": 1, "mute": True}]
            )
            assert "is part of a multi-track selection" in refused_mute
            assert a.mute is False and b.mute is False

            refused_mon = tools.recording.set_tracks_state(
                CTX, changes=[{"track_index": 1, "monitoring": "in"}]
            )
            assert "is part of a multi-track selection" in refused_mon

            refused_inp = tools.recording.set_tracks_state(
                CTX, changes=[{"track_index": 1, "input_type": "No Input"}]
            )
            assert "is part of a multi-track selection" in refused_inp

            allowed = json.loads(
                tools.recording.set_tracks_state(
                    CTX,
                    changes=[{"track_index": 1, "mute": True}],
                    allow_linked=True,
                )
            )
        assert allowed["ok"] is True
        assert len(allowed["linked_changes"]) == 2
        assert allowed["linked_changes"][1]["track"] == {"index": 2, "name": "Track B"}
        assert allowed["linked_changes"][1]["before"]["mute"] is False
        assert allowed["linked_changes"][1]["after"]["mute"] is True

    def test_set_tracks_state_fallback_restores_when_selection_api_absent(self):
        a = LinkedTrack("Track A", mute=False)
        b = LinkedTrack("Track B", mute=False)
        song = LinkedSong(
            [a, b],
            multi_selected=[a, b],
            expose_is_part_of_selection=False,
            link_track_state=True,
        )
        bridge = _RemoteScriptBridge(_make_script(song))

        with patch.object(connection, "get_ableton_connection", return_value=bridge):
            refused = tools.recording.set_tracks_state(
                CTX, changes=[{"track_index": 1, "mute": True}]
            )

        assert "restored to their original values" in refused
        assert a.mute is False and b.mute is False

    def test_track_state_unconfirmed_restore_raises_runtime_error(self):
        a = LinkedTrack("Track A", mute=False)
        b = LinkedTrack("Track B", mute=False)
        song = LinkedSong(
            [a, b],
            multi_selected=[a, b],
            expose_is_part_of_selection=False,
            link_track_state=True,
        )
        script = _make_script(song)

        # Let initial write succeed on both, then block restoring B.
        orig_guard = script._guard_track_state_write

        def _guard_and_jam(*args, **kwargs):
            write_fn = kwargs["write_fn"]

            def _write_then_jam():
                write_fn()
                b._reject_state_restore = True

            kwargs["write_fn"] = _write_then_jam
            return orig_guard(*args, **kwargs)

        script._guard_track_state_write = _guard_and_jam
        with pytest.raises(RuntimeError, match="could not confirm"):
            script._set_track_mute({"track_index": 0, "mute": True})

    def test_set_tracks_state_unconfirmed_restore_raises_runtime_error(self):
        a = LinkedTrack("Track A", mute=False)
        b = LinkedTrack("Track B", mute=False)
        song = LinkedSong(
            [a, b],
            multi_selected=[a, b],
            expose_is_part_of_selection=False,
            link_track_state=True,
        )
        script = _make_script(song)

        orig_apply = script._apply_track_change

        def _apply_then_jam(plan):
            orig_apply(plan)
            b._reject_state_restore = True

        script._apply_track_change = _apply_then_jam
        with pytest.raises(RuntimeError, match="could not confirm"):
            script._set_tracks_state({"changes": [{"track_index": 0, "mute": True}]})

    def test_exclusive_solo_restores_previously_soloed_track_on_linked_rollback(self):
        a = LinkedTrack("Track A", solo=False)
        b = LinkedTrack("Track B", solo=False)
        c = LinkedTrack("Track C", solo=True)
        song = LinkedSong([a, b, c], multi_selected=[a, b], link_track_state=True)
        bridge = _RemoteScriptBridge(_make_script(song))

        with patch.object(connection, "get_ableton_connection", return_value=bridge):
            refused = tools.recording.set_track_solo(
                CTX, track_index=1, solo=True, exclusive=True
            )

        assert "is part of a multi-track selection" in refused
        assert "restored to their original values" in refused
        assert a.solo is False
        assert b.solo is False
        assert c.solo is True

    def test_exclusive_solo_restores_both_linked_tracks_when_both_started_soloed(self):
        a = LinkedTrack("Track A", solo=True)
        b = LinkedTrack("Track B", solo=True)
        c = LinkedTrack("Track C", solo=False)
        song = LinkedSong([a, b, c], multi_selected=[a, b], link_track_state=True)
        bridge = _RemoteScriptBridge(_make_script(song))

        with patch.object(connection, "get_ableton_connection", return_value=bridge):
            refused = tools.recording.set_track_solo(
                CTX, track_index=1, solo=True, exclusive=True
            )

        assert "is part of a multi-track selection" in refused
        assert "restored to their original values" in refused
        assert a.solo is True
        assert b.solo is True
        assert c.solo is False

    def test_exclusive_arm_restores_previously_armed_track_on_linked_rollback(self):
        a = LinkedTrack("Track A", arm=False)
        b = LinkedTrack("Track B", arm=False)
        c = LinkedTrack("Track C", arm=True)
        song = LinkedSong([a, b, c], multi_selected=[a, b], link_track_state=True)
        bridge = _RemoteScriptBridge(_make_script(song))

        with patch.object(connection, "get_ableton_connection", return_value=bridge):
            refused = tools.recording.set_track_arm(
                CTX, track_index=1, arm=True, exclusive=True
            )

        assert "is part of a multi-track selection" in refused
        assert "restored to their original values" in refused
        assert a.arm is False
        assert b.arm is False
        assert c.arm is True

    def test_exclusive_arm_restores_both_linked_tracks_when_both_started_armed(self):
        a = LinkedTrack("Track A", arm=True)
        b = LinkedTrack("Track B", arm=True)
        c = LinkedTrack("Track C", arm=False)
        song = LinkedSong([a, b, c], multi_selected=[a, b], link_track_state=True)
        bridge = _RemoteScriptBridge(_make_script(song))

        with patch.object(connection, "get_ableton_connection", return_value=bridge):
            refused = tools.recording.set_track_arm(
                CTX, track_index=1, arm=True, exclusive=True
            )

        assert "is part of a multi-track selection" in refused
        assert "restored to their original values" in refused
        assert a.arm is True
        assert b.arm is True
        assert c.arm is False

    def test_set_tracks_state_batch_does_not_blame_unselected_track(self):
        a = LinkedTrack("Track A", solo=False)
        b = LinkedTrack("Track B", solo=False)
        c = LinkedTrack("Track C", mute=False)
        song = LinkedSong([a, b, c], multi_selected=[a, b], link_track_state=False)
        bridge = _RemoteScriptBridge(_make_script(song))

        with patch.object(connection, "get_ableton_connection", return_value=bridge):
            ok_reply = json.loads(
                tools.recording.set_tracks_state(
                    CTX,
                    changes=[
                        {"track_index": 3, "mute": True},
                        {"track_index": 1, "solo": True},
                    ],
                )
            )
        assert ok_reply["ok"] is True
        assert c.mute is True and a.solo is True and b.solo is False

        c._mute = False
        a._solo = False
        song._link_track_state = True
        with patch.object(connection, "get_ableton_connection", return_value=bridge):
            refused = tools.recording.set_tracks_state(
                CTX,
                changes=[
                    {"track_index": 3, "mute": True},
                    {"track_index": 1, "solo": True},
                ],
            )
        assert "'Track A' (track 1)" in refused
        assert "'Track B' (track 2)" in refused
        assert "'Track C'" not in refused
        assert c.mute is False and a.solo is False and b.solo is False

    def test_set_tracks_state_both_selected_tracks_in_batch_refused_and_reported(self):
        a = LinkedTrack("Track A", mute=False, solo=False)
        b = LinkedTrack("Track B", mute=False, solo=False)
        song = LinkedSong([a, b], multi_selected=[a, b], link_track_state=True)
        bridge = _RemoteScriptBridge(_make_script(song))

        with patch.object(connection, "get_ableton_connection", return_value=bridge):
            refused_pre = tools.recording.set_tracks_state(
                CTX,
                changes=[
                    {"track_index": 1, "mute": True},
                    {"track_index": 2, "mute": False},
                ],
            )
        assert "is part of a multi-track selection" in refused_pre
        assert a.mute is False and b.mute is False

        song_fallback = LinkedSong(
            [LinkedTrack("Track A", mute=False, solo=False),
             LinkedTrack("Track B", mute=False, solo=False)],
            multi_selected=[],
            expose_is_part_of_selection=False,
            link_track_state=True,
        )
        song_fallback.multi_selected = list(song_fallback.tracks)
        bridge_fallback = _RemoteScriptBridge(_make_script(song_fallback))
        with patch.object(connection, "get_ableton_connection", return_value=bridge_fallback):
            refused_clobber = tools.recording.set_tracks_state(
                CTX,
                changes=[
                    {"track_index": 1, "mute": True},
                    {"track_index": 2, "mute": False},
                ],
            )
            refused_ortho = tools.recording.set_tracks_state(
                CTX,
                changes=[
                    {"track_index": 1, "mute": True},
                    {"track_index": 2, "solo": True},
                ],
            )
        assert "restored to their original values" in refused_clobber
        assert "restored to their original values" in refused_ortho
        assert all(t.mute is False and t.solo is False for t in song_fallback.tracks)

        with patch.object(connection, "get_ableton_connection", return_value=bridge):
            allowed_clobber = json.loads(
                tools.recording.set_tracks_state(
                    CTX,
                    changes=[
                        {"track_index": 1, "mute": True},
                        {"track_index": 2, "mute": False},
                    ],
                    allow_linked=True,
                )
            )
        assert allowed_clobber["ok"] is True
        assert [row["track_name"] for row in allowed_clobber["linked_changes"]] == [
            "Track A",
            "Track B",
        ]

        with patch.object(connection, "get_ableton_connection", return_value=bridge):
            allowed_ortho = json.loads(
                tools.recording.set_tracks_state(
                    CTX,
                    changes=[
                        {"track_index": 1, "mute": True},
                        {"track_index": 2, "solo": True},
                    ],
                    allow_linked=True,
                )
            )
        assert allowed_ortho["ok"] is True
        assert [row["track_name"] for row in allowed_ortho["linked_changes"]] == [
            "Track A",
            "Track B",
        ]
        assert a.mute is True and a.solo is True
        assert b.mute is True and b.solo is True

    def test_input_write_exception_surfaces_unconfirmed_linked_peer_drift(self):
        a = LinkedTrack("Track A", input_type="Ext. In", input_channel="1")
        b = LinkedTrack("Track B", input_type="No Input", input_channel=None)
        song = LinkedSong([a, b], multi_selected=[a, b], link_track_state=True)
        script = _make_script(song)

        with pytest.raises(RuntimeError, match="could not confirm"):
            script._set_track_input(
                {
                    "track_index": 0,
                    "input_type": "No Input",
                    "input_channel": "99",
                    "allow_linked": True,
                }
            )

    def test_set_tracks_state_exception_rollback_verifies_restored_state(self):
        a = LinkedTrack("Track A", input_type="Ext. In", input_channel="1")
        b = LinkedTrack("Track B", input_type="No Input", input_channel=None)
        song = LinkedSong([a, b], multi_selected=[a, b], link_track_state=True)
        script = _make_script(song)

        with pytest.raises(RuntimeError) as excinfo:
            script._set_tracks_state(
                {
                    "changes": [
                        {
                            "track_index": 0,
                            "input_type": "No Input",
                            "input_channel": "99",
                        }
                    ],
                    "allow_linked": True,
                }
            )
        message = str(excinfo.value)
        assert "except:" in message
        assert "'Track A' (track 1)" in message

    def test_mixer_param_write_exception_restores_drifted_peer(self):
        a = LinkedTrack("Track A", volume=0.70)
        b = LinkedTrack("Track B", volume=0.75)
        song = LinkedSong(
            [a, b],
            multi_selected=[a, b],
            expose_is_part_of_selection=False,
        )
        script = _make_script(song)

        class _FailingLinkedParam(LinkedParam):
            @LinkedParam.value.setter
            def value(self, new_val):
                LinkedParam.value.fset(self, new_val)
                if not getattr(self, "_restoring", False):
                    self._restoring = True
                    raise RuntimeError("Live rejected write")

        a.mixer_device.volume = _FailingLinkedParam(
            "Track Volume", a, "volume", value=0.70, is_volume=True
        )
        with pytest.raises(RuntimeError, match="Live rejected write"):
            script._set_track_volume(0, 0.50)
        assert a.mixer_device.volume.value == pytest.approx(0.70)
        assert b.mixer_device.volume.value == pytest.approx(0.75)


# ── Label / formatting edge cases ────────────────────────────────────


class TestLinkedFormattingHelpers:
    def test_format_track_label_variants(self):
        fmt = tools.tracks._format_track_label
        assert fmt({"track": {"index": 0, "name": "Kick"}}) == "Track 1 'Kick'"
        assert fmt({"track": {"return_track": "A", "name": "Verb"}}) == "Return A 'Verb'"
        assert fmt({"track": {"master": True, "name": "Main"}}) == "Master 'Main'"
        assert fmt({"track_name": "Solo"}) == "Track 'Solo'"

    def test_describe_mixer_track_master(self):
        a = LinkedTrack("Drums")
        song = LinkedSong([a])
        script = _make_script(song)
        assert script._describe_mixer_track(song.master_track) == "'Master' (master)"

    def test_restore_handles_unreadable_param(self):
        class _BadParam:
            @property
            def value(self):
                raise RuntimeError("dead")

            @value.setter
            def value(self, _v):
                raise RuntimeError("dead")

        a = LinkedTrack("Drums")
        song = LinkedSong([a])
        script = _make_script(song)
        unconfirmed = script._restore_mixer_params([(a, _BadParam(), 0.5, None)], a)
        assert unconfirmed and "unreadable" in unconfirmed[0]

    def test_mixer_param_rejects_non_numeric_or_missing(self):
        a = LinkedTrack("Drums")
        song = LinkedSong([a])
        script = _make_script(song)
        assert script._mixer_param(types.SimpleNamespace(), "volume") is None
        bad = types.SimpleNamespace(mixer_device=types.SimpleNamespace(volume=types.SimpleNamespace(value=True)))
        assert script._mixer_param(bad, "volume") is None
        missing_param = types.SimpleNamespace(mixer_device=types.SimpleNamespace())
        assert script._mixer_param(missing_param, "volume") is None
