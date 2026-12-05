"""Unit tests for loading browser items by listed URI across Places, Places roots,
and built-in categories, including audio files and device presets."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import types
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

if "MCP_Server.server" not in sys.modules:
    _mock_fastmcp = MagicMock()
    _mock_fastmcp.FastMCP.return_value.tool.return_value = lambda fn: fn
    sys.modules["mcp"] = MagicMock()
    sys.modules["mcp.server"] = MagicMock()
    sys.modules["mcp.server.fastmcp"] = _mock_fastmcp

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))

from MCP_Server import connection, server, tools  # noqa: E402,F401
from tests.conftest import ScreenAccessBlocked  # noqa: E402
from tests.unit.test_remote_script_device_handlers import (  # noqa: E402
    Browser,
    Device,
    Item,
    Track,
    make_script,
)

CTX = MagicMock()


class ClipStub:
    def __init__(self, name: str, file_path: str | None = None, is_audio: bool = True):
        self.name = name
        self.file_path = file_path
        self.is_audio_clip = is_audio
        self.is_midi_clip = not is_audio


class ClipSlotStub:
    def __init__(self, clip: ClipStub | None = None):
        self.clip = clip

    @property
    def has_clip(self) -> bool:
        return self.clip is not None


def make_audio_track(name: str = "Guitar", slots: int = 4, filled_slots: tuple[int, ...] = ()) -> Track:
    track = Track(name)
    track.has_midi_input = False
    track.has_audio_input = True
    track.clip_slots = [
        ClipSlotStub(ClipStub(f"Existing {i}", f"/samples/existing_{i}.wav") if i in filled_slots else None)
        for i in range(slots)
    ]
    return track


def make_midi_track(name: str = "Synth", devices: tuple[Device, ...] = ()) -> Track:
    track = Track(name, devices)
    track.has_midi_input = True
    track.has_audio_input = False
    track.clip_slots = [ClipSlotStub() for _ in range(4)]
    return track


def make_group_track(name: str = "Guitars Group") -> Track:
    track = Track(name)
    track.is_foldable = True
    track.has_midi_input = False
    track.has_audio_input = False
    return track


CLIPS_URI = "userfolder:/music/Northwind%20Vault#Clips:"


def build_places_browser(song: Any = None, clip_file_drop: str = "selected_slot") -> Browser:
    """Construct a fake Live Browser with built-in categories, Places roots, and Places folders."""
    operator = Item("Operator", uri="query:Synths#Operator", is_device=True, is_loadable=True)
    chorus = Item("Chorus-Ensemble", uri="query:AudioFx#Chorus", is_device=True, is_loadable=True)
    kit_909 = Item("909 Core Kit", uri="query:Drums#909", is_device=True, is_loadable=True)

    places_preset = Item(
        "Amber Lead.adv",
        uri="userfolder:/music/Northwind%20Vault#Presets:Amber%20Lead.adv",
        is_device=False,
        is_loadable=True,
    )
    places_wav = Item(
        "Chill Riff.wav",
        uri="userfolder:/music/Northwind%20Vault#Riffs:Chill%20Riff.wav",
        is_device=False,
        is_loadable=True,
    )
    places_aif = Item(
        "Warm Hook.aif",
        uri="userfolder:/music/Northwind%20Vault#Riffs:Warm%20Hook.aif",
        is_device=False,
        is_loadable=True,
    )
    places_flac = Item(
        "Bass Take.flac",
        uri="userfolder:/music/Northwind%20Vault#Riffs:Bass%20Take.flac",
        is_device=False,
        is_loadable=True,
    )
    places_mp3 = Item(
        "Voice Memo.mp3",
        uri="userfolder:/music/Northwind%20Vault#Riffs:Voice%20Memo.mp3",
        is_device=False,
        is_loadable=True,
    )
    clip_files = [
        Item(
            file_name,
            uri="userfolder:/music/Northwind%20Vault#Clips:" + file_name.replace(" ", "%20"),
            is_device=False,
            is_loadable=True,
        )
        for file_name in ("Riff.mid", "Bassline.midi", "Groove.alc", "Strum.alc")
    ]
    places_als = Item(
        "Sketchbook.als",
        uri="userfolder:/music/Northwind%20Vault#Sketchbook.als",
        is_device=False,
        is_loadable=True,
    )
    places_txt = Item(
        "Notes.txt",
        uri="userfolder:/music/Northwind%20Vault#Notes.txt",
        is_device=False,
        is_loadable=False,
    )
    vault = Item(
        "Northwind Vault",
        [
            Item("Presets", [places_preset], uri="userfolder:/music/Northwind%20Vault#Presets"),
            Item(
                "Riffs",
                [places_wav, places_aif, places_flac, places_mp3],
                uri="userfolder:/music/Northwind%20Vault#Riffs",
            ),
            Item("Clips", clip_files, uri="userfolder:/music/Northwind%20Vault#Clips"),
            places_als,
            places_txt,
        ],
        uri="userfolder:/music/Northwind%20Vault",
        is_folder=True,
    )
    dup_one = Item(
        "Sketches",
        [Item("Idea One.wav", uri="userfolder:/a/Sketches#Idea%20One.wav", is_loadable=True)],
        uri="userfolder:/a/Sketches",
        is_folder=True,
    )
    dup_two = Item(
        "Sketches",
        [Item("Idea Two.adv", uri="userfolder:/b/Sketches#Idea%20Two.adv", is_loadable=True)],
        uri="userfolder:/b/Sketches",
        is_folder=True,
    )

    user_library = Item(
        "User Library",
        [
            Item(
                "Presets",
                [Item("Velvet Pad.adv", uri="query:UserLibrary#Presets:Velvet%20Pad.adv", is_loadable=True)],
                uri="query:UserLibrary#Presets",
            ),
            Item(
                "Samples",
                [Item("Room Clap.wav", uri="query:UserLibrary#Samples:Room%20Clap.wav", is_loadable=True)],
                uri="query:UserLibrary#Samples",
            ),
        ],
        uri="query:UserLibrary",
    )
    current_project = Item(
        "Current Project",
        [
            Item(
                "Samples",
                [Item("Recorded Take.wav", uri="query:CurrentProject#Samples:Recorded%20Take.wav", is_loadable=True)],
                uri="query:CurrentProject#Samples",
            ),
        ],
        uri="query:CurrentProject",
    )
    packs = Item(
        "Packs",
        [
            Item(
                "Core Library",
                [Item("Studio Rack.adg", uri="query:LivePacks#Core:Studio%20Rack.adg", is_loadable=True)],
                uri="query:LivePacks#Core",
            ),
        ],
        uri="query:LivePacks",
    )

    browser = Browser(
        instruments=Item("Instruments", [Item("Synths", [operator])], uri="root:inst"),
        audio_effects=Item("Audio Effects", [chorus], uri="root:afx"),
        drums=Item("Drums", [kit_909], uri="root:drums"),
    )
    browser.user_library = user_library
    browser.current_project = current_project
    browser.packs = packs
    browser.samples = Item(
        "Samples",
        [Item("Library Snare.wav", uri="query:Samples#Library%20Snare.wav", is_loadable=True)],
        uri="root:samples",
    )
    browser.user_folders = [vault, dup_one, dup_two]

    def simulate_live_load(item: Item) -> None:
        song_view = song.view if song is not None else None
        if song_view is None or song_view.selected_track is None:
            return
        target = song_view.selected_track
        stem = item.name.rsplit(".", 1)[0] if "." in item.name else item.name
        lower = item.name.lower()
        is_audio = lower.endswith((".wav", ".aif", ".aiff", ".flac", ".mp3", ".ogg"))
        if lower.endswith((".mid", ".midi", ".alc")):
            # clip_file_drop picks where this simulated Live puts a MIDI file or Live Clip:
            # the selected track's highlighted slot (over whatever is there) or Arrangement,
            # or a new track after the selected one.
            clip = ClipStub(stem, is_audio=False)
            clip.start_time = getattr(song, "current_song_time", 0.0)
            if clip_file_drop == "selected_slot":
                song_view.highlighted_clip_slot.clip = clip
            elif clip_file_drop == "selected_arrangement":
                target.arrangement_clips.append(clip)
            else:
                new_track = make_midi_track(stem)
                if clip_file_drop == "new_track_arrangement":
                    new_track.arrangement_clips = [clip]
                else:
                    new_track.clip_slots[0].clip = clip
                song.tracks.insert(song.tracks.index(target) + 1, new_track)
        elif is_audio:
            if target.has_audio_input and not target.is_foldable:
                slot = getattr(song_view, "highlighted_clip_slot", None)
                if slot is not None and slot in target.clip_slots:
                    slot.clip = ClipStub(stem, f"/synthetic/{item.name}")
            elif target.has_midi_input and not target.is_foldable:
                simpler = Device(stem, "OriginalSimpler", "Simpler", device_type=1)
                if target.devices and target.devices[0].type == 1:
                    target.devices[0] = simpler
                else:
                    target.devices.insert(0, simpler)
        else:
            dev = Device(stem, "InstrumentGroupDevice", stem, device_type=1)
            target.devices.append(dev)

    browser.load_item = MagicMock(side_effect=simulate_live_load)
    return browser


def make_wired_script(
    tracks: list[Track], arranger_visible: bool = False, clip_file_drop: str = "selected_slot"
):
    script = make_script(tracks)
    script._song.view.highlighted_clip_slot = None
    view_state = {"arranger": arranger_visible}

    app_view = types.SimpleNamespace(
        is_view_visible=MagicMock(side_effect=lambda name: view_state["arranger"] if name == "Arranger" else not view_state["arranger"]),
        show_view=MagicMock(side_effect=lambda name: view_state.__setitem__("arranger", name == "Arranger")),
    )
    browser = build_places_browser(script._song, clip_file_drop)
    script.application.return_value = types.SimpleNamespace(browser=browser, view=app_view)
    script.schedule_message = MagicMock(side_effect=lambda _delay, fn: fn())
    return script, browser, app_view


def wire_mcp_to_script(script):
    """Route connection.get_ableton_connection() directly into the stubbed Remote Script."""

    class DirectConnection:
        def send_command(self, command_type, params=None):
            resp = script._process_command({"type": command_type, "params": params or {}})
            if resp["status"] == "error":
                raise connection.AbletonError(resp["message"])
            return resp["result"]

    return DirectConnection()


class TestPlacesAndRootsUriLoading:
    def test_lists_and_loads_places_preset_and_audio_file_by_listed_uri(self):
        midi_track = make_midi_track("Lead Track")
        audio_track = make_audio_track("Riff Track")
        script, browser, _ = make_wired_script([midi_track, audio_track])
        conn = wire_mcp_to_script(script)

        with patch.object(connection, "get_ableton_connection", return_value=conn):
            presets_listing = json.loads(
                tools.browser.get_browser_items_at_path(CTX, "Places/Northwind Vault/Presets")
            )
            preset_uri = presets_listing["items"][0]["uri"]
            preset_reply = tools.browser.load_instrument_or_effect(CTX, 1, preset_uri)

            riffs_listing = json.loads(
                tools.browser.get_browser_items_at_path(CTX, "Places/Northwind Vault/Riffs")
            )
            wav_uri = next(i["uri"] for i in riffs_listing["items"] if i["name"] == "Chill Riff.wav")
            wav_reply = tools.browser.load_instrument_or_effect(CTX, 2, wav_uri)

        assert preset_reply == (
            "Loaded 'Amber Lead.adv' on track 1 ('Lead Track') as device 'Amber Lead' (device 1)."
        )
        assert [d.name for d in midi_track.devices] == ["Amber Lead"]

        assert wav_reply == (
            "Loaded 'Chill Riff.wav' on track 2 ('Riff Track') as clip 'Chill Riff' in slot 1."
        )
        assert audio_track.clip_slots[0].has_clip is True
        assert audio_track.clip_slots[0].clip.name == "Chill Riff"

    @pytest.mark.parametrize(
        "file_name,expected_clip",
        [
            ("Warm Hook.aif", "Warm Hook"),
            ("Bass Take.flac", "Bass Take"),
            ("Voice Memo.mp3", "Voice Memo"),
        ],
    )
    def test_loads_other_audio_formats_under_places_onto_audio_track(
        self, file_name: str, expected_clip: str
    ):
        audio_track = make_audio_track("Audio Stem", filled_slots=(0,))
        script, _, app_view = make_wired_script([audio_track], arranger_visible=True)
        conn = wire_mcp_to_script(script)

        with patch.object(connection, "get_ableton_connection", return_value=conn):
            riffs = json.loads(
                tools.browser.get_browser_items_at_path(CTX, "Places/Northwind Vault/Riffs")
            )
            uri = next(i["uri"] for i in riffs["items"] if i["name"] == file_name)
            reply = tools.browser.load_instrument_or_effect(CTX, 1, uri)

        # Slot 1 was already filled, so Live placed the new clip into slot 2 and restored Arranger.
        assert reply == (
            f"Loaded '{file_name}' on track 1 ('Audio Stem') as clip '{expected_clip}' in slot 2."
        )
        assert audio_track.clip_slots[1].clip.name == expected_clip
        assert [c.args[0] for c in app_view.show_view.call_args_list] == ["Session", "Arranger"]

    def test_uses_already_highlighted_empty_slot_on_target_audio_track(self):
        audio_track = make_audio_track("Guitar")
        script, _, _ = make_wired_script([audio_track])
        script._song.view.highlighted_clip_slot = audio_track.clip_slots[2]
        result = script._load_browser_item(
            0, "userfolder:/music/Northwind%20Vault#Riffs:Chill%20Riff.wav"
        )
        assert result["clip_slot"] == 2
        assert audio_track.clip_slots[2].clip.name == "Chill Riff"

    def test_audio_file_on_midi_track_loads_simpler_and_reports_device(self):
        midi_track = make_midi_track("Sampler Keys")
        script, _, _ = make_wired_script([midi_track])
        conn = wire_mcp_to_script(script)

        with patch.object(connection, "get_ableton_connection", return_value=conn):
            reply = tools.browser.load_instrument_or_effect(
                CTX, 1, "userfolder:/music/Northwind%20Vault#Riffs:Chill%20Riff.wav"
            )

        assert reply == (
            "Loaded 'Chill Riff.wav' on track 1 ('Sampler Keys') as device 'Chill Riff' (device 1)."
        )
        assert midi_track.devices[0].class_name == "OriginalSimpler"

    def test_audio_file_refuses_incompatible_tracks_before_changing_anything(self):
        group_track = make_group_track("Drums Bus")
        full_audio = make_audio_track("Full Audio", slots=2, filled_slots=(0, 1))
        dead_midi = make_midi_track("Silent MIDI")
        script, browser, _ = make_wired_script([group_track, full_audio, dead_midi])
        wav_uri = "userfolder:/music/Northwind%20Vault#Riffs:Chill%20Riff.wav"

        # 1. Group track is refused before load_item is called.
        with pytest.raises(ValueError, match="Cannot load audio file 'Chill Riff.wav' onto group track"):
            script._load_browser_item(0, wav_uri)
        browser.load_item.assert_not_called()
        assert script._song.view.selected_track is None

        # 2. Audio track with no empty clip slots is refused before load_item is called.
        with pytest.raises(ValueError, match="no empty session clip slot is available"):
            script._load_browser_item(1, wav_uri)
        browser.load_item.assert_not_called()

        # 3. MIDI track where Live's API adds nothing raises a clear error.
        browser.load_item.side_effect = lambda _item: None
        with pytest.raises(ValueError, match="Cannot load audio file 'Chill Riff.wav' onto MIDI track"):
            script._load_browser_item(2, wav_uri)

    def test_load_that_changes_no_device_is_not_reported_as_a_new_device(self):
        wavetable_keys = make_midi_track(
            "Wavetable Keys", (Device("Wavetable", "InstrumentVector", "Wavetable", device_type=1),)
        )
        fx_audio = make_audio_track("FX Audio")
        fx_audio.devices = [
            Device("Compressor", "Compressor2", "Compressor"),
            Device("EQ Eight", "Eq8", "EQ Eight"),
        ]
        script, browser, _ = make_wired_script([wavetable_keys, fx_audio])
        conn = wire_mcp_to_script(script)
        browser.load_item.side_effect = lambda _item: None

        with pytest.raises(ValueError, match="Cannot load audio file 'Chill Riff.wav' onto MIDI track"):
            script._load_browser_item(0, "userfolder:/music/Northwind%20Vault#Riffs:Chill%20Riff.wav")

        preset_uri = "userfolder:/music/Northwind%20Vault#Presets:Amber%20Lead.adv"
        result = script._load_browser_item(1, preset_uri)
        assert "created" not in result and "new_devices" not in result
        assert result["devices_after"] == ["Compressor", "EQ Eight"]
        with patch.object(connection, "get_ableton_connection", return_value=conn):
            reply = tools.browser.load_instrument_or_effect(CTX, 2, preset_uri)
        assert reply == (
            f"Loaded instrument with URI '{preset_uri}' on track 2. Devices on track: Compressor, EQ Eight"
        )

    def test_audio_file_replacing_an_identical_simpler_is_reported_as_that_simpler(self):
        simpler_keys = make_midi_track(
            "Simpler Keys", (Device("Chill Riff", "OriginalSimpler", "Simpler", device_type=1),)
        )
        script, _, _ = make_wired_script([simpler_keys])

        result = script._load_browser_item(0, "userfolder:/music/Northwind%20Vault#Riffs:Chill%20Riff.wav")

        assert result["created"] == "device"
        assert (result["device_name"], result["device_index"]) == ("Chill Riff", 0)

    @pytest.mark.parametrize(
        "simpler_name,sample_path,loads",
        [
            ("Kick", None, False),
            ("Kick", "/samples/Kick.wav", False),
            ("Chill Riff", "/samples/Other Take.wav", False),
            ("Simpler", "/music/Northwind Vault/Riffs/Chill Riff.wav", True),
        ],
    )
    def test_unchanged_simpler_counts_only_when_it_holds_the_loaded_file(
        self, simpler_name: str, sample_path: str | None, loads: bool
    ):
        simpler = Device(simpler_name, "OriginalSimpler", "Simpler", device_type=1)
        if sample_path is not None:
            simpler.sample = types.SimpleNamespace(file_path=sample_path)
        keys = make_midi_track("Simpler Keys", (simpler,))
        script, browser, _ = make_wired_script([keys])
        browser.load_item.side_effect = lambda _item: None
        uri = "userfolder:/music/Northwind%20Vault#Riffs:Chill%20Riff.wav"

        if loads:
            result = script._load_browser_item(0, uri)
            assert (result["created"], result["device_index"]) == ("device", 0)
        else:
            with pytest.raises(ValueError, match="did not place a clip or device"):
                script._load_browser_item(0, uri)

    @pytest.mark.parametrize(
        "browse_path,track_idx,expected_substring",
        [
            ("User Library/Presets", 1, "as device 'Velvet Pad' (device 1)"),
            ("User Library/Samples", 2, "as clip 'Room Clap' in slot 1"),
            ("Current Project/Samples", 2, "as clip 'Recorded Take' in slot 2"),
            ("Packs/Core Library", 1, "as device 'Studio Rack' (device 1)"),
            ("Places/Sketches (2)", 1, "as device 'Idea Two' (device 1)"),
            ("samples", 2, "as clip 'Library Snare' in slot 3"),
        ],
    )
    def test_loads_items_under_user_library_current_project_packs_and_numbered_places(
        self, browse_path: str, track_idx: int, expected_substring: str
    ):
        midi_track = make_midi_track("Keys")
        audio_track = make_audio_track("Audio")
        script, _, _ = make_wired_script([midi_track, audio_track])
        conn = wire_mcp_to_script(script)

        # Run sequentially on shared tracks only per parametrize invocation: pre-fill slots for 2/3.
        if "slot 2" in expected_substring:
            audio_track.clip_slots[0].clip = ClipStub("First")
        elif "slot 3" in expected_substring:
            audio_track.clip_slots[0].clip = ClipStub("First")
            audio_track.clip_slots[1].clip = ClipStub("Second")

        with patch.object(connection, "get_ableton_connection", return_value=conn):
            listing = json.loads(tools.browser.get_browser_items_at_path(CTX, browse_path))
            uri = listing["items"][0]["uri"]
            out = tools.browser.load_instrument_or_effect(CTX, track_idx, uri)

        assert expected_substring in out

    def test_unknown_and_empty_uris_error_cleanly(self):
        midi_track = make_midi_track("Keys")
        script, browser, _ = make_wired_script([midi_track])
        conn = wire_mcp_to_script(script)

        assert script._find_browser_item_by_uri(browser, "") is None
        assert script._find_browser_item_by_uri(browser, None) is None

        with pytest.raises(ValueError, match="Browser item with URI 'places:missing' not found"):
            script._load_browser_item(0, "places:missing")
        browser.load_item.assert_not_called()

        with patch.object(connection, "get_ableton_connection", return_value=conn):
            err = tools.browser.load_instrument_or_effect(CTX, 1, "places:missing")
            assert "Browser item with URI 'places:missing' not found" in err

    def test_refuses_als_folder_and_unloadable_items_before_load_item(self):
        midi_track = make_midi_track("Keys")
        script, browser, _ = make_wired_script([midi_track])

        with pytest.raises(ValueError, match="is a Live Set .* list_set_tracks and load_set_track"):
            script._load_browser_item(0, "userfolder:/music/Northwind%20Vault#Sketchbook.als")
        with pytest.raises(ValueError, match="is a folder and cannot be loaded"):
            script._load_browser_item(0, "userfolder:/music/Northwind%20Vault")
        with pytest.raises(ValueError, match="is not loadable and cannot be loaded"):
            script._load_browser_item(0, "userfolder:/music/Northwind%20Vault#Notes.txt")
        browser.load_item.assert_not_called()

    def test_builtin_category_loading_behaves_exactly_as_before(self):
        midi_track = make_midi_track("Synth")
        script, _, _ = make_wired_script([midi_track])
        conn = wire_mcp_to_script(script)

        with patch.object(connection, "get_ableton_connection", return_value=conn):
            out = tools.browser.load_instrument_or_effect(CTX, 1, "query:Synths#Operator")

        assert out == "Loaded instrument with URI 'query:Synths#Operator' on track 1. New devices: Operator"
        assert [d.name for d in midi_track.devices] == ["Operator"]

    def test_missing_app_browser_and_flaky_attributes_are_handled(self):
        track = make_midi_track("Keys")
        script = make_script([track])
        script.application.return_value = None
        with pytest.raises(RuntimeError, match="Could not access Live application"):
            script._load_browser_item(0, "query:Synths#Operator")

        script.application.return_value = types.SimpleNamespace(browser=None)
        with pytest.raises(RuntimeError, match="Browser is not available"):
            script._load_browser_item(0, "query:Synths#Operator")

        class FlakyBrowser:
            user_library = Item("User Library", [Item("Preset.adv", uri="ul:preset", is_loadable=True)])

            @property
            def instruments(self):
                raise RuntimeError("instruments unavailable")

            @property
            def broken_extra(self):
                raise RuntimeError("extra unavailable")

        script2 = make_script([track])
        found = script2._find_browser_item_by_uri(FlakyBrowser(), "ul:preset")
        assert found is not None and found.name == "Preset.adv"
        script2.log_message.assert_called()

    def test_view_switch_errors_and_failed_slot_placement_edges(self):
        audio_track = make_audio_track("Guitar")
        script, _, app_view = make_wired_script([audio_track], arranger_visible=True)
        app_view.is_view_visible.side_effect = RuntimeError("view err")

        res = script._load_browser_item(0, "userfolder:/music/Northwind%20Vault#Riffs:Chill%20Riff.wav")
        assert res["created"] == "clip" and res["clip_slot"] == 0
        assert res["file_path"] == "/synthetic/Chill Riff.wav"
        assert audio_track.clip_slots[0].clip.name == "Chill Riff"

        restore_track = make_audio_track("Restore")
        script_r, _, app_view_r = make_wired_script([restore_track], arranger_visible=True)
        app_view_r.show_view.side_effect = [None, RuntimeError("restore err")]
        res = script_r._load_browser_item(0, "userfolder:/music/Northwind%20Vault#Riffs:Chill%20Riff.wav")
        assert res["clip_slot"] == 0 and restore_track.clip_slots[0].has_clip

        audio_with_slots = make_audio_track("Silent Audio")
        script2, browser2, _ = make_wired_script([audio_with_slots])
        browser2.load_item.side_effect = lambda _item: None
        with pytest.raises(
            RuntimeError,
            match="Nothing was loaded: Live did not place audio file 'Chill Riff.wav' into clip slot 1",
        ):
            script2._load_browser_item(0, "userfolder:/music/Northwind%20Vault#Riffs:Chill%20Riff.wav")

    @pytest.mark.parametrize(
        "file_name,clip_name",
        [("Riff.mid", "Riff"), ("Bassline.midi", "Bassline"), ("Groove.alc", "Groove")],
    )
    def test_clip_file_dropped_on_the_selected_track_lands_in_an_empty_slot(
        self, file_name: str, clip_name: str
    ):
        keys = make_midi_track("Keys", (Device("Wavetable", "InstrumentVector", "Wavetable", device_type=1),))
        existing = ClipStub("Verse Chords", is_audio=False)
        keys.clip_slots[0].clip = existing
        script, browser, _ = make_wired_script([keys, make_audio_track("Guitar")])
        script._song.view.highlighted_clip_slot = keys.clip_slots[0]
        conn = wire_mcp_to_script(script)

        with patch.object(connection, "get_ableton_connection", return_value=conn):
            listing = json.loads(
                tools.browser.get_browser_items_at_path(CTX, "Places/Northwind Vault/Clips")
            )
            uri = next(i["uri"] for i in listing["items"] if i["name"] == file_name)
            reply = tools.browser.load_instrument_or_effect(CTX, 1, uri)

        assert reply == f"Loaded '{file_name}' on track 1 ('Keys') as clip '{clip_name}' in slot 2."
        assert keys.clip_slots[0].clip is existing
        assert keys.clip_slots[1].clip.name == clip_name
        assert [t.name for t in script._song.tracks] == ["Keys", "Guitar"]
        assert [d.name for d in keys.devices] == ["Wavetable"]
        browser.load_item.assert_called_once()

    def test_clip_file_dropped_in_the_selected_tracks_arrangement_reports_its_bar(self):
        keys = make_midi_track("Keys")
        keys.arrangement_clips = [ClipStub("Intro", is_audio=False)]
        script, _, _ = make_wired_script([keys], clip_file_drop="selected_arrangement")
        script._song.current_song_time = 8.0
        conn = wire_mcp_to_script(script)

        with patch.object(connection, "get_ableton_connection", return_value=conn):
            reply = tools.browser.load_instrument_or_effect(CTX, 1, CLIPS_URI + "Riff.mid")

        assert reply == "Loaded 'Riff.mid' on track 1 ('Keys') as clip 'Riff' in the Arrangement at bar 3."

    @pytest.mark.parametrize(
        "drop,location",
        [("new_track_slot", "slot 1"), ("new_track_arrangement", "the Arrangement at bar 3")],
    )
    def test_clip_file_live_puts_on_a_new_track_is_reported_on_that_track(self, drop, location):
        keys = make_midi_track("Keys")
        existing = ClipStub("Verse Chords", is_audio=False)
        keys.clip_slots[0].clip = existing
        script, _, _ = make_wired_script([keys, make_audio_track("Guitar")], clip_file_drop=drop)
        script._song.current_song_time = 8.0
        conn = wire_mcp_to_script(script)

        with patch.object(connection, "get_ableton_connection", return_value=conn):
            reply = tools.browser.load_instrument_or_effect(CTX, 1, CLIPS_URI + "Groove.alc")

        assert reply == (
            f"Loaded 'Groove.alc' onto new track 2 ('Groove') as clip 'Groove' in {location}. "
            "Live put it on a new track rather than the requested track 1."
        )
        assert [t.name for t in script._song.tracks] == ["Keys", "Groove", "Guitar"]
        assert keys.clip_slots[0].clip is existing
        assert not keys.clip_slots[1].has_clip

    @pytest.mark.parametrize("file_name", ["Riff.mid", "Bassline.midi"])
    def test_midi_file_on_audio_track_refused_without_changing_live_state(self, file_name):
        audio = make_audio_track("Guitar")
        keys = make_midi_track("Keys")
        script, browser, view = make_wired_script([keys, audio])
        script._song.view.selected_track = keys
        script._song.view.highlighted_clip_slot = keys.clip_slots[0]
        before_tracks = list(script._song.tracks)
        with pytest.raises(ValueError, match="onto audio track 'Guitar': choose a MIDI track"):
            script._load_browser_item(1, CLIPS_URI + file_name)
        assert script._song.tracks == before_tracks
        assert script._song.view.selected_track is keys
        assert script._song.view.highlighted_clip_slot is keys.clip_slots[0]
        browser.load_item.assert_not_called()
        view.show_view.assert_not_called()

    def test_clip_file_refused_before_loading_when_no_slot_is_empty(self):
        keys = make_midi_track("Keys")
        for i, slot in enumerate(keys.clip_slots):
            slot.clip = ClipStub(f"Existing {i}", is_audio=False)
        script, browser, _ = make_wired_script([keys])

        with pytest.raises(
            ValueError, match="Cannot load MIDI file 'Riff.mid' onto track 'Keys': no empty session clip slot"
        ):
            script._load_browser_item(0, CLIPS_URI + "Riff.mid")
        browser.load_item.assert_not_called()
        assert script._song.view.selected_track is None

    def test_clip_file_on_a_group_track_reports_the_new_track_live_made(self):
        class LiveGroupTrack(Track):
            @property
            def arrangement_clips(self):
                raise RuntimeError("arrangement_clips is only available on MIDI and audio tracks")

            @arrangement_clips.setter
            def arrangement_clips(self, _value):
                pass

        group = LiveGroupTrack("Bus")
        group.is_foldable = True
        group.has_midi_input = False
        group.has_audio_input = False
        group.clip_slots = [ClipSlotStub() for _ in range(2)]
        script, _, _ = make_wired_script([group], clip_file_drop="new_track_slot")
        conn = wire_mcp_to_script(script)

        with patch.object(connection, "get_ableton_connection", return_value=conn):
            reply = tools.browser.load_instrument_or_effect(CTX, 1, CLIPS_URI + "Riff.mid")

        assert reply == (
            "Loaded 'Riff.mid' onto new track 2 ('Riff') as clip 'Riff' in slot 1. "
            "Live put it on a new track rather than the requested track 1."
        )

    def test_clip_file_placed_in_another_empty_or_new_scene_slot_is_reported(self):
        keys = make_midi_track("Keys")
        existing = ClipStub("Verse Chords", is_audio=False)
        keys.clip_slots[0].clip = existing
        script, browser, _ = make_wired_script([keys])
        script._song.view.highlighted_clip_slot = keys.clip_slots[2]
        browser.load_item.side_effect = lambda _item: setattr(
            keys.clip_slots[1], "clip", ClipStub("Riff", is_audio=False)
        )
        conn = wire_mcp_to_script(script)

        with patch.object(connection, "get_ableton_connection", return_value=conn):
            reply = tools.browser.load_instrument_or_effect(CTX, 1, CLIPS_URI + "Riff.mid")

        assert reply == "Loaded 'Riff.mid' on track 1 ('Keys') as clip 'Riff' in slot 2."
        assert keys.clip_slots[0].clip is existing
        assert not keys.clip_slots[2].has_clip

        keys2 = make_midi_track("Pad")
        keys2.clip_slots[0].clip = ClipStub("Intro", is_audio=False)
        script2, browser2, _ = make_wired_script([keys2])
        script2._song.view.highlighted_clip_slot = keys2.clip_slots[1]
        browser2.load_item.side_effect = lambda _item: keys2.clip_slots.append(
            ClipSlotStub(ClipStub("Groove", is_audio=False))
        )
        conn2 = wire_mcp_to_script(script2)

        with patch.object(connection, "get_ableton_connection", return_value=conn2):
            reply2 = tools.browser.load_instrument_or_effect(CTX, 1, CLIPS_URI + "Groove.alc")

        assert reply2 == "Loaded 'Groove.alc' on track 1 ('Pad') as clip 'Groove' in slot 5."

    def test_audio_clip_placed_in_another_empty_slot_reads_file_path_from_placed_slot(self):
        guitar = make_audio_track("Guitar", filled_slots=(0,))
        script, browser, _ = make_wired_script([guitar])
        script._song.view.highlighted_clip_slot = guitar.clip_slots[2]
        browser.load_item.side_effect = lambda _item: setattr(
            guitar.clip_slots[1], "clip", ClipStub("Chill Riff", "/synthetic/Chill Riff.wav")
        )

        result = script._load_browser_item(
            0, "userfolder:/music/Northwind%20Vault#Riffs:Chill%20Riff.wav"
        )

        assert result["clip_slot"] == 1
        assert result["clip_name"] == "Chill Riff"
        assert result["file_path"] == "/synthetic/Chill Riff.wav"
        assert not guitar.clip_slots[2].has_clip

    def test_live_clip_renaming_target_track_reports_post_load_track_name(self):
        midi_track = make_midi_track("1-MIDI")
        script, browser, _ = make_wired_script([midi_track])

        def load_and_rename(_item):
            midi_track.clip_slots[0].clip = ClipStub("Groove", is_audio=False)
            midi_track.name = "Groove"

        browser.load_item.side_effect = load_and_rename
        conn = wire_mcp_to_script(script)

        with patch.object(connection, "get_ableton_connection", return_value=conn):
            reply = tools.browser.load_instrument_or_effect(CTX, 1, CLIPS_URI + "Groove.alc")

        assert reply == "Loaded 'Groove.alc' on track 1 ('Groove') as clip 'Groove' in slot 1."

    def test_invalidated_track_handle_after_load_falls_back_to_preload_name(self):
        class InvalidatingClipSlot(ClipSlotStub):
            def __init__(self, clip: ClipStub | None = None):
                super().__init__(clip)
                self._invalidated = False

            @property
            def has_clip(self) -> bool:
                if self._invalidated:
                    raise RuntimeError(
                        "Boost.Python.ArgumentError: TClipSlotPyHandle is no longer valid"
                    )
                return self.clip is not None

            def __eq__(self, other: object) -> bool:
                if self._invalidated:
                    raise RuntimeError(
                        "Boost.Python.ArgumentError: TClipSlotPyHandle is no longer valid"
                    )
                return self is other

        class InvalidatingClip(ClipStub):
            def __init__(self, name: str, start_time: float = 0.0, is_audio: bool = False):
                super().__init__(name, is_audio=is_audio)
                self.start_time = start_time
                self._invalidated = False

            def __eq__(self, other: object) -> bool:
                if self._invalidated:
                    raise RuntimeError(
                        "Boost.Python.ArgumentError: TClipPyHandle is no longer valid"
                    )
                return self is other

        class InvalidatingTrack(Track):
            def __init__(self, name: str):
                super().__init__(name)
                self._invalidated = False
                self._name = name
                self.has_midi_input = False
                self.has_audio_input = True
                self._slots = [InvalidatingClipSlot() for _ in range(4)]

            def invalidate(self, include_slots: bool = False) -> None:
                self._invalidated = True
                if include_slots:
                    for slot in self._slots:
                        slot._invalidated = True

            def __eq__(self, other: object) -> bool:
                if self._invalidated:
                    raise RuntimeError(
                        "Boost.Python.ArgumentError: TTrackPyHandle is no longer valid"
                    )
                return self is other

            @property
            def name(self):
                if self._invalidated:
                    raise RuntimeError(
                        "Boost.Python.ArgumentError: TTrackPyHandle is no longer valid"
                    )
                return self._name

            @name.setter
            def name(self, value):
                self._name = value

            @property
            def clip_slots(self):
                if self._invalidated:
                    raise RuntimeError(
                        "Boost.Python.ArgumentError: TTrackPyHandle is no longer valid"
                    )
                return self._slots

            @clip_slots.setter
            def clip_slots(self, value):
                self._slots = value

            @property
            def arrangement_clips(self):
                if self._invalidated:
                    raise RuntimeError(
                        "Boost.Python.ArgumentError: TTrackPyHandle is no longer valid"
                    )
                return []

            @arrangement_clips.setter
            def arrangement_clips(self, _value):
                pass

        audio = InvalidatingTrack("Guitar")
        script, browser, _ = make_wired_script([audio])

        def load_and_invalidate(_item):
            audio._slots[0].clip = ClipStub("Chill Riff", "/synthetic/Chill Riff.wav")
            audio.invalidate()

        browser.load_item.side_effect = load_and_invalidate
        conn = wire_mcp_to_script(script)

        with patch.object(connection, "get_ableton_connection", return_value=conn):
            reply = tools.browser.load_instrument_or_effect(
                CTX, 1, "userfolder:/music/Northwind%20Vault#Riffs:Chill%20Riff.wav"
            )

        assert reply == (
            "Loaded 'Chill Riff.wav' on track 1 ('Guitar') as clip 'Chill Riff' in slot 1."
        )

        audio2 = InvalidatingTrack("Vocal")
        script2, browser2, _ = make_wired_script([audio2])

        def invalidate_and_spawn(_item):
            audio2.invalidate(include_slots=True)
            new_track = make_midi_track("Groove")
            new_track.clip_slots[0].clip = ClipStub("Groove", is_audio=False)
            script2._song.tracks.append(new_track)

        browser2.load_item.side_effect = invalidate_and_spawn
        conn2 = wire_mcp_to_script(script2)

        with patch.object(connection, "get_ableton_connection", return_value=conn2):
            reply2 = tools.browser.load_instrument_or_effect(CTX, 1, CLIPS_URI + "Groove.alc")

        assert reply2 == (
            "Loaded 'Groove.alc' onto new track 2 ('Groove') as clip 'Groove' in slot 1. "
            "Live put it on a new track rather than the requested track 1."
        )

        audio3 = InvalidatingTrack("Bass")
        script3, browser3, _ = make_wired_script([audio3])
        browser3.load_item.side_effect = lambda _item: audio3.invalidate(include_slots=True)

        with pytest.raises(
            RuntimeError,
            match="Nothing was loaded: Live did not place audio file 'Chill Riff.wav' into clip slot 1 "
            "on track 'Bass' or on a new track",
        ):
            script3._load_browser_item(
                0, "userfolder:/music/Northwind%20Vault#Riffs:Chill%20Riff.wav"
            )

        keys = make_midi_track("Keys")
        keys.clip_slots = [InvalidatingClipSlot() for _ in range(4)]
        script4, browser4, _ = make_wired_script([keys])

        def invalidate_slot_and_refresh(_item):
            keys.clip_slots[0]._invalidated = True
            fresh_slots = [ClipSlotStub() for _ in range(4)]
            fresh_slots[1].clip = ClipStub("Riff", is_audio=False)
            keys.clip_slots = fresh_slots

        browser4.load_item.side_effect = invalidate_slot_and_refresh
        conn4 = wire_mcp_to_script(script4)

        with patch.object(connection, "get_ableton_connection", return_value=conn4):
            reply4 = tools.browser.load_instrument_or_effect(CTX, 1, CLIPS_URI + "Riff.mid")

        assert reply4 == "Loaded 'Riff.mid' on track 1 ('Keys') as clip 'Riff' in slot 2."

        keys2 = make_midi_track("Lead")
        old_arr_clip = InvalidatingClip("Intro", start_time=0.0, is_audio=False)
        keys2.arrangement_clips = [old_arr_clip]
        script5, browser5, _ = make_wired_script([keys2])

        def invalidate_arrangement_clip_and_add(_item):
            old_arr_clip._invalidated = True
            new_arr_clip = ClipStub("Groove", is_audio=False)
            new_arr_clip.start_time = 16.0
            keys2.arrangement_clips = [old_arr_clip, new_arr_clip]

        browser5.load_item.side_effect = invalidate_arrangement_clip_and_add
        conn5 = wire_mcp_to_script(script5)

        with patch.object(connection, "get_ableton_connection", return_value=conn5):
            reply5 = tools.browser.load_instrument_or_effect(CTX, 1, CLIPS_URI + "Groove.alc")

        assert reply5 == (
            "Loaded 'Groove.alc' on track 1 ('Lead') as clip 'Groove' in the Arrangement at bar 5."
        )

        stale_highlighted = InvalidatingClipSlot()
        stale_highlighted._invalidated = True
        keys3 = make_midi_track("Pad")
        script6, _, _ = make_wired_script([keys3])
        script6._song.view.highlighted_clip_slot = stale_highlighted
        conn6 = wire_mcp_to_script(script6)

        with patch.object(connection, "get_ableton_connection", return_value=conn6):
            reply6 = tools.browser.load_instrument_or_effect(CTX, 1, CLIPS_URI + "Riff.mid")

        assert reply6 == "Loaded 'Riff.mid' on track 1 ('Pad') as clip 'Riff' in slot 1."

    def test_clip_file_that_changes_nothing_reports_nothing_loaded(self):
        track = make_midi_track("Keys")
        script, browser, _ = make_wired_script([track])
        browser.load_item.side_effect = lambda _item: None

        with pytest.raises(
            RuntimeError,
            match="Nothing was loaded: Live did not place MIDI file 'Riff.mid' into clip slot 1 "
            "on track 'Keys' or on a new track",
        ):
            script._load_browser_item(0, CLIPS_URI + "Riff.mid")
        assert script._song.tracks == [track]

    def test_live_clip_whose_new_track_holds_no_clip_is_an_error(self):
        script, browser, _ = make_wired_script([make_midi_track("Keys")])
        browser.load_item.side_effect = lambda _item: script._song.tracks.append(make_midi_track("Groove"))

        with pytest.raises(
            RuntimeError, match=r"Live created track 2 \('Groove'\) for Live Clip 'Groove.alc' but it holds no clip"
        ):
            script._load_browser_item(0, CLIPS_URI + "Groove.alc")

    def test_audio_file_refused_without_clip_slots(self):
        track = make_audio_track("Bare Audio", slots=0)
        script, browser, _ = make_wired_script([track])
        with pytest.raises(ValueError, match="the track has no session clip slots"):
            script._load_browser_item(0, "userfolder:/music/Northwind%20Vault#Riffs:Chill%20Riff.wav")
        browser.load_item.assert_not_called()

    @pytest.mark.parametrize(
        "uri,reply,expected",
        [
            ("u:1", {"loaded": False}, "Failed to load instrument with URI 'u:1'"),
            (
                "query:UserLibrary#Presets:Rack.adg",
                {
                    "loaded": True,
                    "created": "device",
                    "item_name": "Rack.adg",
                    "track_name": "Keys",
                    "device_name": "Rack",
                    "device_index": 1,
                    "new_devices": ["Rack"],
                },
                "Loaded 'Rack.adg' on track 1 ('Keys') as device 'Rack' (device 2).",
            ),
            (
                "query:Synths#Rack",
                {
                    "loaded": True,
                    "created": "device",
                    "item_name": "Rack",
                    "track_name": "Keys",
                    "device_name": "Rack",
                    "device_index": 1,
                    "new_devices": ["Rack"],
                },
                "Loaded instrument with URI 'query:Synths#Rack' on track 1. New devices: Rack",
            ),
            (
                "query:Samples#Snare.wav",
                {
                    "loaded": True,
                    "is_audio_file": True,
                    "created": "clip",
                    "item_name": "Snare.wav",
                    "track_name": "Audio",
                    "clip_name": "Snare",
                    "clip_slot": 2,
                },
                "Loaded 'Snare.wav' on track 1 ('Audio') as clip 'Snare' in slot 3.",
            ),
        ],
    )
    def test_load_instrument_or_effect_reply_formatting(self, uri, reply, expected):
        with patch.object(
            connection,
            "get_ableton_connection",
            return_value=MagicMock(send_command=MagicMock(return_value=reply)),
        ):
            assert tools.browser.load_instrument_or_effect(CTX, 1, uri) == expected

    def test_places_uris_search_only_the_root_they_name(self):
        visited: list[str] = []

        class RecordingRoot(Item):
            @property
            def children(self):
                visited.append(self.name)
                return self._children

            @children.setter
            def children(self, value):
                self._children = value

        script, browser, _ = make_wired_script([make_midi_track("Keys")])
        for attr in ("instruments", "audio_effects", "drums", "user_library"):
            orig = getattr(browser, attr)
            setattr(browser, attr, RecordingRoot(orig.name, orig.children, uri=orig.uri))

        for uri in (
            "userfolder:/music/Northwind%20Vault#Riffs:Chill%20Riff.wav",
            "query:CurrentProject#Samples:Recorded%20Take.wav",
        ):
            assert script._find_browser_item_by_uri(browser, uri).uri == uri
        assert not {"Instruments", "Audio Effects", "Drums", "User Library"} & set(visited)

        assert script._find_browser_item_by_uri(browser, "userfolder:/elsewhere#Ghost.wav") is None
        assert script._find_browser_item_by_uri(browser, "query:LivePacks#Core:Missing.adg") is None

        visited.clear()
        found = script._find_browser_item_by_uri(browser, "query:Synths#Operator")
        assert found.name == "Operator"
        assert set(visited) == {"Instruments"}

    def test_userfolder_item_loads_when_folder_uri_is_not_a_prefix_of_its_uri(self):
        script, browser, _ = make_wired_script([make_midi_track("Keys")])
        browser.user_folders[0].uri = "userfolder:/music/Northwind Vault/"
        uri = "userfolder:/music/Northwind%20Vault#Presets:Amber%20Lead.adv"

        result = script._load_browser_item(0, uri)

        assert (result["uri"], result["created"]) == (uri, "device")

    def test_user_library_query_item_loads_from_outside_the_user_library_root(self):
        script, browser, _ = make_wired_script([make_midi_track("Keys")])
        presets = browser.user_library.children.pop(0)
        browser.user_folders[0].children.append(presets)
        uri = "query:UserLibrary#Presets:Velvet%20Pad.adv"

        result = script._load_browser_item(0, uri)

        assert (result["uri"], result["created"]) == (uri, "device")

    @pytest.mark.parametrize(
        "uri,root_name",
        [
            ("query:UserLibrary#Presets:Missing.adv", "User Library"),
            ("userfolder:/music/Northwind%20Vault#Riffs:Missing.wav", "Northwind Vault"),
        ],
    )
    def test_missed_uri_walks_the_root_it_names_once_with_fresh_live_wrappers(self, uri, root_name):
        script, base, _ = make_wired_script([make_midi_track("Keys")])

        def rewrap(item):
            return Item(item.name, item.children, uri=item.uri, is_folder=True)

        class FreshWrapperBrowser:
            """Live's Boost.Python browser builds a new wrapper on every attribute read."""

            def __dir__(self):
                return dir(base)

            def __getattr__(self, name):
                value = getattr(base, name)
                if name == "user_folders":
                    return [rewrap(folder) for folder in value]
                return rewrap(value) if isinstance(value, Item) else value

        original = script._find_browser_item_by_uri
        with patch.object(script, "_find_browser_item_by_uri", wraps=original) as spy:
            assert script._find_browser_item_by_uri(FreshWrapperBrowser(), uri) is None

        walked_roots = [c.args[0].name for c in spy.call_args_list if c.args[3:4] == (1,)]
        assert walked_roots.count(root_name) == 1

    def test_screen_access_guard_stays_active_in_unit_tests(self):
        with pytest.raises(ScreenAccessBlocked):
            subprocess.Popen(["osascript", "-e", "1"])
        with pytest.raises(ScreenAccessBlocked):
            subprocess.Popen(["screencapture", "-x", "/tmp/nope.png"])
