"""Unit tests for listing and importing tracks from another Live Set (.als),
covering both the Remote Script API path and the macOS Browser UI fallback."""

from __future__ import annotations

import json
import os
import re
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

from MCP_Server import connection, live_export, live_set_tracks, live_ui_state, server, tools  # noqa: E402,F401
from tests.unit.test_remote_script_device_handlers import (  # noqa: E402
    Browser,
    Device,
    Item,
    Track,
    make_script,
)

CTX = MagicMock()


class ArrClipStub:
    def __init__(self, name: str, start: float, end: float, is_audio: bool = False):
        self.name = name
        self.start_time = start
        self.end_time = end
        self.is_audio_clip = is_audio


class SessionSlotStub:
    def __init__(self, clip_name: str | None = None):
        self.has_clip = clip_name is not None
        self.clip = types.SimpleNamespace(name=clip_name) if clip_name is not None else None


def build_set_browser(with_api_children: bool) -> Browser:
    """Build a fake Browser containing .als files under Places, Current Project, User Library and Packs."""
    als_children = (
        [
            Item("Riff Idea", uri="als:track:riff", is_loadable=True),
            Item("Warm Pad", uri="als:track:pad", is_loadable=True),
            Item("Dup Track", uri="als:track:dup1", is_loadable=True),
            Item("Dup Track", uri="als:track:dup2", is_loadable=True),
            Item("Folded", uri="als:track:foldA", is_loadable=True),
            Item("folded", uri="als:track:foldB", is_loadable=True),
            Item("Locked", uri="als:track:locked", is_loadable=False),
            Item("Main", uri="als:track:main", is_loadable=False),
            Item("Grooves", uri="als:grooves", is_loadable=False),
        ]
        if with_api_children
        else []
    )
    horizon_als = Item(
        "Horizon Session.als",
        als_children,
        uri="userfolder:/sets/Northwind#Horizon%20Project:Horizon%20Session.als",
        is_folder=False,
        is_loadable=True,
    )
    project_folder = Item(
        "Horizon Project",
        [horizon_als, Item("Bounce.wav", uri="userfolder:/sets/Northwind#Bounce.wav", is_loadable=True)],
        uri="userfolder:/sets/Northwind#Horizon%20Project",
        is_folder=True,
    )
    vault = Item("Northwind Sets", [project_folder], uri="userfolder:/sets/Northwind", is_folder=True)

    dup_first = Item(
        "Archive",
        [Item("Old.als", [], uri="userfolder:/a/Archive#Old.als", is_loadable=True)],
        uri="userfolder:/a/Archive",
        is_folder=True,
    )
    dup_second = Item(
        "Archive",
        [Item("Newer.als", list(als_children), uri="userfolder:/b/Archive#Newer.als", is_loadable=True)],
        uri="userfolder:/b/Archive",
        is_folder=True,
    )
    packs_named_user_folder = Item(
        "Packs",
        [Item("Custom.als", [], uri="userfolder:/c/Packs#Custom.als", is_loadable=True)],
        uri="userfolder:/c/Packs",
        is_folder=True,
    )

    browser = Browser(
        templates=Item(
            "Templates",
            [Item("Starter.als", [], uri="query:Templates#Starter.als", is_loadable=True)],
            uri="root:templates",
        )
    )
    browser.current_project = Item(
        "Current Project",
        [Item("Draft.als", list(als_children), uri="query:CurrentProject#Draft.als", is_loadable=True)],
        uri="query:CurrentProject",
    )
    browser.user_library = Item(
        "User Library",
        [Item("Saved.als", [], uri="query:UserLibrary#Saved.als", is_loadable=True)],
        uri="query:UserLibrary",
    )
    browser.packs = Item(
        "Packs",
        [Item("Demo.als", [], uri="query:LivePacks#Demo.als", is_loadable=True)],
        uri="query:LivePacks",
    )
    browser.user_folders = [vault, dup_first, dup_second, packs_named_user_folder]
    return browser


class TestRemoteScriptSetTracksApiMode:
    def _setup(self, with_api_children: bool = True):
        existing = Track("Empty 1")
        script = make_script([existing])
        script._song.signature_numerator = 4
        script._song.signature_denominator = 4
        browser = build_set_browser(with_api_children=with_api_children)

        def on_load(item: Item) -> None:
            imported = Track(item.name, [Device("Operator", "Operator", "Operator", device_type=1)])
            imported.arrangement_clips = [ArrClipStub("Main Riff", 16.0, 20.0)]
            imported.clip_slots = [SessionSlotStub("Session Idea")]
            selected = script._song.view.selected_track
            tracks = script._song.tracks
            at = tracks.index(selected) + 1 if selected in tracks else len(tracks)
            tracks.insert(at, imported)

        browser.load_item = MagicMock(side_effect=on_load)
        script.application.return_value = types.SimpleNamespace(browser=browser)
        script.schedule_message = MagicMock(side_effect=lambda _delay, fn: fn())
        return script, browser

    def test_lists_tracks_via_api_and_strips_trailing_grooves(self):
        script, _ = self._setup(with_api_children=True)
        res = script._get_set_tracks("Places/Northwind Sets/Horizon Project/Horizon Session.als")
        assert res["needs_ui"] is False
        assert res["via"] == "api"
        names = [t["name"] for t in res["tracks"]]
        assert "Riff Idea" in names and "Main" in names
        assert "Grooves" not in names

    def test_iter_children_fallback_when_children_is_empty(self):
        script, browser = self._setup(with_api_children=False)
        als_item = browser.current_project.children[0]
        als_item.iter_children = [
            Item("Iter Track", uri="als:iter:1", is_loadable=True),
            Item("Grooves", uri="als:iter:g", is_loadable=False),
        ]
        res = script._get_set_tracks("Current Project/Draft.als")
        assert res["needs_ui"] is False
        assert [t["name"] for t in res["tracks"]] == ["Iter Track"]

        class BrokenIter:
            name = "BrokenIter.als"
            children = []

            @property
            def iter_children(self):
                raise RuntimeError("iter failed")

        browser.current_project.children.append(BrokenIter())
        res2 = script._get_set_tracks("Current Project/BrokenIter.als")
        assert res2["needs_ui"] is True

    @pytest.mark.parametrize("position", [None, 2])
    def test_loads_track_via_api_with_devices_and_bar_positions(self, position):
        script, _ = self._setup(with_api_children=True)
        script._song.tracks.append(Track("Empty 2"))

        class DirectConn:
            def send_command(self, cmd, params=None):
                r = script._process_command({"type": cmd, "params": params or {}})
                if r["status"] == "error":
                    raise connection.AbletonError(r["message"])
                return r["result"]

        with patch.object(connection, "get_ableton_connection", return_value=DirectConn()):
            listed = json.loads(
                tools.browser.list_set_tracks(
                    CTX, "Places/Northwind Sets/Horizon Project/Horizon Session.als"
                )
            )
            loaded = json.loads(
                tools.browser.load_set_track(
                    CTX,
                    "Places/Northwind Sets/Horizon Project/Horizon Session.als",
                    "Riff Idea",
                    position=position,
                )
            )

        assert listed["via"] == "api"
        assert listed["tracks"][0] == {
            "index": 1,
            "name": "Riff Idea",
            "uri": "als:track:riff",
        }
        assert loaded["ok"] is True
        assert loaded["via"] == "api"
        assert loaded["track_index"] == (3 if position is None else position)
        assert loaded["track_name"] == "Riff Idea"
        assert loaded["devices"] == ["Operator"]
        assert loaded["arrangement_clips"] == [
            {
                "name": "Main Riff",
                "start_beat": 16.0,
                "end_beat": 20.0,
                "start_bar": 5,
                "end_bar": 6,
                "is_audio": False,
            }
        ]
        assert loaded["session_clips"] == [{"slot": 1, "name": "Session Idea"}]

    @pytest.mark.parametrize(
        "als_path,expected_target",
        [
            (
                "Places/Northwind Sets/Horizon Project/Horizon Session.als",
                {
                    "sidebar_section": "places",
                    "sidebar_name": "Northwind Sets",
                    "sidebar_occurrence": 0,
                    "content_path": ["Horizon Project", "Horizon Session.als"],
                },
            ),
            (
                "Northwind Sets/Horizon Project/Horizon Session.als",
                {
                    "sidebar_section": "places",
                    "sidebar_name": "Northwind Sets",
                    "sidebar_occurrence": 0,
                    "content_path": ["Horizon Project", "Horizon Session.als"],
                },
            ),
            (
                "Places/Archive (2)/Newer.als",
                {
                    "sidebar_section": "places",
                    "sidebar_name": "Archive",
                    "sidebar_occurrence": 1,
                    "content_path": ["Newer.als"],
                },
            ),
            (
                "Places/Packs/Custom.als",
                {
                    "sidebar_section": "places",
                    "sidebar_name": "Packs",
                    "sidebar_occurrence": 1,
                    "content_path": ["Custom.als"],
                },
            ),
            (
                "Current Project/Draft.als",
                {
                    "sidebar_section": "places",
                    "sidebar_name": "Current Project",
                    "sidebar_occurrence": 0,
                    "content_path": ["Draft.als"],
                },
            ),
            (
                "User Library/Saved.als",
                {
                    "sidebar_section": "places",
                    "sidebar_name": "User Library",
                    "sidebar_occurrence": 0,
                    "content_path": ["Saved.als"],
                },
            ),
            (
                "Packs/Demo.als",
                {
                    "sidebar_section": "places",
                    "sidebar_name": "Packs",
                    "sidebar_occurrence": 0,
                    "content_path": ["Demo.als"],
                },
            ),
            (
                "templates/Starter.als",
                {
                    "sidebar_section": "library",
                    "sidebar_name": "Templates",
                    "sidebar_occurrence": 0,
                    "content_path": ["Starter.als"],
                },
            ),
        ],
    )
    def test_resolves_canonical_browser_target_when_api_has_no_children(
        self, als_path: str, expected_target: dict[str, Any]
    ):
        script, _ = self._setup(with_api_children=False)
        res = script._get_set_tracks(als_path)
        assert res["needs_ui"] is True
        assert res["browser_target"] == expected_target

    def test_resolves_places_occurrence_when_user_folders_returns_fresh_wrappers(self):
        """Live's Boost.Python browser.user_folders constructs fresh wrappers on each access."""

        class FreshWrapperItem:
            def __init__(self, name: str, children: list[Any], uri: str, is_folder: bool = True):
                self.name = name
                self.children = children
                self.uri = uri
                self.is_folder = is_folder
                self.is_loadable = not is_folder

            def __eq__(self, other: object) -> bool:
                if type(other) is not FreshWrapperItem:
                    raise TypeError("Boost.Python incompatible comparison")
                return self is other

        class FreshBrowser:
            @property
            def user_folders(self):
                return [
                    FreshWrapperItem(
                        "Northwind Sets",
                        [FreshWrapperItem("SetA.als", [], "userfolder:/nw#SetA.als", False)],
                        "userfolder:/nw",
                    ),
                    FreshWrapperItem(
                        "Archive",
                        [FreshWrapperItem("One.als", [], "userfolder:/a1#One.als", False)],
                        "userfolder:/a1",
                    ),
                    FreshWrapperItem(
                        "Archive",
                        [FreshWrapperItem("Two.als", [], "userfolder:/a2#Two.als", False)],
                        "userfolder:/a2",
                    ),
                ]

        script = make_script([Track("Empty 1")])
        script.application.return_value.browser = FreshBrowser()

        first = script._get_set_tracks("Places/Northwind Sets/SetA.als")
        assert first["browser_target"] == {
            "sidebar_section": "places",
            "sidebar_name": "Northwind Sets",
            "sidebar_occurrence": 0,
            "content_path": ["SetA.als"],
        }
        bare = script._get_set_tracks("Northwind Sets/SetA.als")
        assert bare["browser_target"]["sidebar_section"] == "places"
        assert bare["browser_target"]["sidebar_occurrence"] == 0

        dup2 = script._get_set_tracks("Places/Archive (2)/Two.als")
        assert dup2["browser_target"]["sidebar_occurrence"] == 1

    @pytest.mark.parametrize(
        "als_path,error_cls,match",
        [
            ("", ValueError, "als_path is empty"),
            ("Places/../Bad.als", ValueError, r"must not contain '\.' or '\.\.'"),
            ("Places/NoSuchFolder/Song.als", ValueError, "Unknown or unavailable category: Places/NoSuchFolder"),
            ("NoSuchRoot/Song.als", ValueError, "Unknown or unavailable category: nosuchroot"),
            ("Places/Archive/Old.als", ValueError, "Several Places folders are named 'Archive'"),
            ("Current Project", ValueError, "is a browser location, not a Live Set"),
            ("Places/Northwind Sets/Missing/Song.als", ValueError, "Path part 'Missing' not found"),
            ("Places/Northwind Sets/Horizon Project/Bounce.wav", ValueError, "is not a Live Set"),
        ],
    )
    def test_resolve_set_als_errors(self, als_path: str, error_cls: type[Exception], match: str):
        script, _ = self._setup(with_api_children=False)
        with pytest.raises(error_cls, match=match):
            script._get_set_tracks(als_path)

    def test_api_import_at_first_position_defers_to_ui_without_loading(self):
        script, browser = self._setup(with_api_children=True)
        res = script._load_set_track(
            {"als_path": "Current Project/Draft.als", "track_name": "Riff Idea", "insert_index": 0}
        )
        assert res["needs_ui"] is True and res["loaded"] is False
        browser.load_item.assert_not_called()
        assert [t.name for t in script._song.tracks] == ["Empty 1"]

    def test_api_import_landing_off_requested_position_is_an_error(self):
        script, browser = self._setup(with_api_children=True)
        script._song.tracks.extend([Track("Empty 2"), Track("Empty 3")])
        browser.load_item.side_effect = lambda item: script._song.tracks.append(Track(item.name))
        with pytest.raises(RuntimeError, match="at track 4, not the requested track 2"):
            script._load_set_track(
                {"als_path": "Current Project/Draft.als", "track_name": "Riff Idea", "insert_index": 1}
            )

    def test_load_set_track_validation_and_matching_errors(self):
        script, browser = self._setup(with_api_children=True)

        with pytest.raises(ValueError, match="track_name is required"):
            script._load_set_track({"als_path": "Current Project/Draft.als", "track_name": "  "})
        with pytest.raises(ValueError, match="insert_index must be an integer"):
            script._load_set_track(
                {"als_path": "Current Project/Draft.als", "track_name": "Riff Idea", "insert_index": True}
            )
        with pytest.raises(IndexError, match="Position out of range"):
            script._load_set_track(
                {"als_path": "Current Project/Draft.als", "track_name": "Riff Idea", "insert_index": 5}
            )
        with pytest.raises(ValueError, match="Multiple tracks named 'Dup Track'"):
            script._load_set_track(
                {"als_path": "Current Project/Draft.als", "track_name": "Dup Track"}
            )
        with pytest.raises(ValueError, match="Track 'FOLDEd' not found"):
            script._load_set_track(
                {"als_path": "Current Project/Draft.als", "track_name": "FOLDEd"}
            )
        with pytest.raises(ValueError, match="Track 'riff idea' not found"):
            script._load_set_track(
                {"als_path": "Current Project/Draft.als", "track_name": "riff idea"}
            )
        with pytest.raises(ValueError, match="Path part 'Draft' not found"):
            script._load_set_track({"als_path": "Current Project/Draft", "track_name": "Riff Idea"})
        browser.load_item.assert_not_called()
        with pytest.raises(ValueError, match="Track 'Nope' not found"):
            script._load_set_track(
                {"als_path": "Current Project/Draft.als", "track_name": "Nope"}
            )
        with pytest.raises(ValueError, match="is not loadable"):
            script._load_set_track(
                {"als_path": "Current Project/Draft.als", "track_name": "Locked"}
            )

        browser.load_item.side_effect = lambda _it: None
        with pytest.raises(RuntimeError, match="no new track appeared"):
            script._load_set_track(
                {"als_path": "Current Project/Draft.als", "track_name": "Riff Idea"}
            )

        # Leaf without children attr error
        leaf = types.SimpleNamespace(name="Leaf")
        browser.current_project.children.append(leaf)
        with pytest.raises(ValueError, match="has no children"):
            script._get_set_tracks("Current Project/Leaf/Sub.als")

        # Missing app / browser errors
        script.application.return_value = None
        with pytest.raises(RuntimeError, match="Could not access Live application"):
            script._get_set_tracks("Current Project/Draft.als")
        with pytest.raises(RuntimeError, match="Could not access Live application"):
            script._load_set_track({"als_path": "Current Project/Draft.als", "track_name": "Riff Idea"})

        script.application.return_value = types.SimpleNamespace(browser=None)
        with pytest.raises(RuntimeError, match="Browser is not available"):
            script._get_set_tracks("Current Project/Draft.als")
        with pytest.raises(RuntimeError, match="Browser is not available"):
            script._load_set_track({"als_path": "Current Project/Draft.als", "track_name": "Riff Idea"})


class FakeBrowserUIDriver:
    """Stub UI driver simulating Live's accessibility responses with zero osascript calls."""

    def __init__(
        self,
        tracks_in_als: list[str] | None = None,
        *,
        safe: bool = True,
        browser_was_on: bool = True,
        prep_error: str | None = None,
        expand_error: str | None = None,
        paste_error: str | None = None,
        on_paste: Any = None,
    ):
        self.tracks_in_als = list(tracks_in_als if tracks_in_als is not None else ["Scratch Chill Riff", "Drums"])
        self.safe = safe
        self.browser_was_on = browser_was_on
        self.prep_error = prep_error
        self.expand_error = expand_error
        self.paste_error = paste_error
        self.on_paste = on_paste
        self.ops: list[dict[str, Any]] = []

    def call(self, op: str, **params: Any) -> dict[str, Any]:
        cmd = dict(params, op=op)
        self.ops.append(cmd)
        if op == "ui_state":
            return {
                "ok": True,
                "running": True,
                "frontmost": True,
                "windows": [{"name": "Scratch", "subrole": "AXStandardWindow", "main": True, "modal": False, "sheets": 0}],
                "main": {
                    "name": "Scratch",
                    "document": "file:///tmp/Scratch.als",
                    "switches": {
                        "Key Map Mode": False,
                        "MIDI Map Mode": False,
                        "Computer MIDI Keyboard": False,
                        "Play": not self.safe,
                        "Arrangement Record": False,
                        "Session Record": False,
                        "MIDI Arrangement Overdub": False,
                        "Arrangement Loop": False,
                        "Punch-In": False,
                        "Punch-Out": False,
                    },
                    "groups": ["Control", "Browser", "Arrangement"],
                },
                "focus": [
                    {"role": "AXGroup", "description": "", "name": "Arrangement"},
                    {"role": "AXWindow", "description": "", "name": "Scratch"},
                ],
                "edit": {"Cut Time": False, "Copy Time": False, "Duplicate Time": False, "Delete Time": False, "Delete": False},
                "unreadable": [],
            }
        if op == "st_prepare":
            if self.prep_error:
                return {"ok": False, "error": self.prep_error}
            return {"ok": True, "browser_was_on": self.browser_was_on}
        if op == "st_expand_als":
            if self.expand_error:
                return {"ok": False, "disclosed": [{"name": "Folder", "level": 0}], "error": self.expand_error}
            return {
                "ok": True,
                "tracks": list(self.tracks_in_als),
                "disclosed": [{"name": "Horizon Project", "level": 0}, {"name": "Horizon Session.als", "level": 1}],
                "als_level": 1,
                "als_name": "Horizon Session.als",
            }
        if op == "st_copy_paste":
            if self.paste_error:
                return {"ok": False, "error": self.paste_error}
            if self.on_paste is not None:
                self.on_paste(cmd)
            return {"ok": True, "copied": cmd["track_name"], "pasted_before": cmd["sentinel_name"]}
        if op == "st_cleanup":
            return {"ok": True}
        raise AssertionError(f"Unexpected UI op: {op}")


class FakeLiveForSetImport:
    """In-memory Live session model tracking sentinel creation, paste insertion, and deletion."""

    def __init__(
        self,
        initial_tracks: list[str] | None = None,
        paste_creates_track: bool = True,
        renumber_default_names: bool = False,
    ):
        self.tracks: list[dict[str, Any]] = [
            {"name": name, "devices": [], "arr_clips": [], "session_clips": []}
            for name in (initial_tracks if initial_tracks is not None else ["1-MIDI"])
        ]
        self.paste_creates_track = paste_creates_track
        self.renumber_default_names = renumber_default_names
        self.commands: list[tuple[str, Any]] = []

    def _renumber(self) -> None:
        """Mimic Live renaming default track names like '2-MIDI' to their new position."""
        if not self.renumber_default_names:
            return
        for i, track in enumerate(self.tracks):
            match = re.match(r"^\d+-(.*)$", track["name"])
            if match:
                track["name"] = f"{i + 1}-{match.group(1)}"

    def paste_before_sentinel(self, cmd: dict[str, Any]) -> None:
        if not self.paste_creates_track:
            return
        sentinel = cmd["sentinel_name"]
        idx = next(i for i, t in enumerate(self.tracks) if t["name"] == sentinel)
        self.tracks.insert(
            idx,
            {
                "name": cmd["track_name"],
                "devices": [{"name": "Wavetable"}, {"name": "Auto Filter"}],
                "arr_clips": [{"name": "Chill Riff", "start_time": 8.0, "end_time": 16.0, "is_audio": False}],
                "session_clips": [{"index": 0, "has_clip": True, "clip": {"name": "Loop A"}}],
            },
        )
        self._renumber()

    def send_command(self, cmd_type: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        params = params or {}
        self.commands.append((cmd_type, params))
        if cmd_type == "get_session_info":
            return {"signature_numerator": 4, "signature_denominator": 4, "track_count": len(self.tracks)}
        if cmd_type == "list_tracks":
            return {
                "tracks": [{"index": i, "name": t["name"], "kind": "midi"} for i, t in enumerate(self.tracks)]
            }
        if cmd_type == "create_midi_track":
            idx = params.get("index", -1)
            if idx < 0 or idx >= len(self.tracks):
                self.tracks.append({"name": "New MIDI", "devices": [], "arr_clips": [], "session_clips": []})
            else:
                self.tracks.insert(idx, {"name": "New MIDI", "devices": [], "arr_clips": [], "session_clips": []})
            self._renumber()
            return {"name": "New MIDI"}
        if cmd_type == "set_track_name":
            self.tracks[params["track_index"]]["name"] = params["name"]
            return {"name": params["name"]}
        if cmd_type == "delete_track":
            removed = self.tracks.pop(params["track_index"])
            self._renumber()
            return {"deleted_track": removed["name"], "remaining_tracks": len(self.tracks)}
        if cmd_type == "get_track_info":
            t = self.tracks[params["track_index"]]
            return {
                "name": t["name"],
                "devices": t["devices"],
                "clip_slots": t["session_clips"],
            }
        if cmd_type == "get_arrangement_info":
            t = self.tracks[params["track_index"]]
            return {
                "transport": {"signature_numerator": 4, "signature_denominator": 4},
                "tracks": [{"index": params["track_index"], "name": t["name"], "arrangement_clips": t["arr_clips"]}],
            }
        if cmd_type in ("get_set_tracks", "load_set_track"):
            return {
                "loaded": False,
                "needs_ui": True,
                "als_path": params.get("als_path"),
                "als_name": "Horizon Session.als",
                "als_uri": "userfolder:/sets/Northwind#Horizon%20Session.als",
                "browser_target": {
                    "sidebar_section": "places",
                    "sidebar_name": "Northwind Sets",
                    "sidebar_occurrence": 0,
                    "content_path": ["Horizon Project", "Horizon Session.als"],
                },
            }
        raise AssertionError(f"Unexpected command: {cmd_type}")


class TestBrowserUiFallback:
    ALS_INFO = {
        "als_path": "Places/Northwind Sets/Horizon Project/Horizon Session.als",
        "als_name": "Horizon Session.als",
        "als_uri": "userfolder:/sets/Northwind#Horizon%20Session.als",
        "needs_ui": True,
        "browser_target": {
            "sidebar_section": "places",
            "sidebar_name": "Northwind Sets",
            "sidebar_occurrence": 0,
            "content_path": ["Horizon Project", "Horizon Session.als"],
        },
    }

    def test_list_set_tracks_falls_back_to_ui_and_cleans_up(self):
        driver = FakeBrowserUIDriver(["Scratch Chill Riff", "Bassline"], browser_was_on=False)
        res = live_set_tracks.list_set_tracks_via_ui(
            self.ALS_INFO, driver=driver, armed_reader=lambda: []
        )
        assert res == {
            "als_path": "Places/Northwind Sets/Horizon Project/Horizon Session.als",
            "als_name": "Horizon Session.als",
            "als_uri": "userfolder:/sets/Northwind#Horizon%20Session.als",
            "via": "browser_ui",
            "track_count": 2,
            "tracks": [
                {"index": 1, "name": "Scratch Chill Riff"},
                {"index": 2, "name": "Bassline"},
            ],
        }
        cleanup = next(op for op in driver.ops if op["op"] == "st_cleanup")
        assert cleanup["hide_browser"] is True
        assert cleanup["restore_focus_menu"] == ["Navigate", "Arrangement View"]
        assert cleanup["disclosed"] == [
            {"name": "Horizon Project", "level": 0},
            {"name": "Horizon Session.als", "level": 1},
        ]

    @pytest.mark.parametrize(
        "position,expected_track_number,expected_order",
        [
            (None, 3, ["Intro", "Drums", "Scratch Chill Riff"]),
            (1, 1, ["Scratch Chill Riff", "Intro", "Drums"]),
            (2, 2, ["Intro", "Scratch Chill Riff", "Drums"]),
        ],
    )
    def test_load_set_track_via_ui_imports_at_requested_position_and_removes_sentinel(
        self, position: int | None, expected_track_number: int, expected_order: list[str]
    ):
        live = FakeLiveForSetImport(["Intro", "Drums"])
        driver = FakeBrowserUIDriver(
            ["Scratch Chill Riff", "Bass"],
            on_paste=live.paste_before_sentinel,
        )

        res = live_set_tracks.load_set_track_via_ui(
            self.ALS_INFO,
            "Scratch Chill Riff",
            position=position,
            live=live,
            driver=driver,
            armed_reader=lambda: [],
            sleep=lambda _s: None,
        )

        assert res["ok"] is True
        assert res["via"] == "browser_ui"
        assert res["track_index"] == expected_track_number
        assert res["track_name"] == "Scratch Chill Riff"
        assert res["devices"] == ["Wavetable", "Auto Filter"]
        assert res["arrangement_clips"] == [
            {
                "name": "Chill Riff",
                "start_beat": 8.0,
                "end_beat": 16.0,
                "start_bar": 3,
                "end_bar": 5,
                "is_audio": False,
            }
        ]
        assert res["session_clips"] == [{"slot": 1, "name": "Loop A"}]
        assert [t["name"] for t in live.tracks] == expected_order
        assert not any(t["name"].startswith(live_set_tracks.SENTINEL_PREFIX) for t in live.tracks)

    @pytest.mark.parametrize(
        "position,expected_order",
        [
            (1, ["Scratch Chill Riff", "2-MIDI", "3-MIDI", "4-Audio", "5-Audio"]),
            (3, ["1-MIDI", "2-MIDI", "Scratch Chill Riff", "4-Audio", "5-Audio"]),
        ],
    )
    def test_load_set_track_via_ui_accepts_renumbered_default_track_names(
        self, position: int, expected_order: list[str]
    ):
        live = FakeLiveForSetImport(
            ["1-MIDI", "2-MIDI", "3-Audio", "4-Audio"], renumber_default_names=True
        )
        driver = FakeBrowserUIDriver(["Scratch Chill Riff"], on_paste=live.paste_before_sentinel)

        res = live_set_tracks.load_set_track_via_ui(
            self.ALS_INFO,
            "Scratch Chill Riff",
            position=position,
            live=live,
            driver=driver,
            armed_reader=lambda: [],
            sleep=lambda _s: None,
        )

        assert res["ok"] is True
        assert res["track_index"] == position
        assert res["track_name"] == "Scratch Chill Riff"
        assert [t["name"] for t in live.tracks] == expected_order

    def test_load_set_track_via_ui_rejects_paste_that_lands_elsewhere(self):
        live = FakeLiveForSetImport(["Intro", "Drums"])

        def paste_at_end(cmd: dict[str, Any]) -> None:
            live.tracks.append({"name": cmd["track_name"], "devices": [], "arr_clips": [], "session_clips": []})

        driver = FakeBrowserUIDriver(["Scratch Chill Riff"], on_paste=paste_at_end)
        with pytest.raises(live_set_tracks.SetTracksError, match="did not land at track 1"):
            live_set_tracks.load_set_track_via_ui(
                self.ALS_INFO,
                "Scratch Chill Riff",
                position=1,
                live=live,
                driver=driver,
                armed_reader=lambda: [],
                sleep=lambda _s: None,
            )
        assert [t["name"] for t in live.tracks] == ["Intro", "Drums", "Scratch Chill Riff"]
        assert driver.ops[-1]["op"] == "st_cleanup"

    def test_list_set_tracks_via_ui_keeps_result_and_error_when_cleanup_fails(self):
        class CleanupFails(FakeBrowserUIDriver):
            def call(self, op: str, **params: Any) -> dict[str, Any]:
                if op == "st_cleanup":
                    raise TimeoutError("osascript timed out")
                return super().call(op, **params)

        res = live_set_tracks.list_set_tracks_via_ui(
            self.ALS_INFO, driver=CleanupFails(["Scratch Chill Riff"]), armed_reader=lambda: []
        )
        assert res["tracks"] == [{"index": 1, "name": "Scratch Chill Riff"}]

        with pytest.raises(live_set_tracks.SetTracksError, match="cannot expand"):
            live_set_tracks.list_set_tracks_via_ui(
                self.ALS_INFO, driver=CleanupFails(expand_error="cannot expand"), armed_reader=lambda: []
            )

    def test_mcp_tools_wire_into_ui_fallback_and_validate_inputs(self):
        live = FakeLiveForSetImport(["1-MIDI"])
        driver = FakeBrowserUIDriver(["Scratch Chill Riff"], on_paste=live.paste_before_sentinel)

        with patch.object(connection, "get_ableton_connection", return_value=live), patch.object(
            live_set_tracks, "_require_macos_or_driver", return_value=driver
        ), patch.object(tools.browser, "armed_tracks_reader", lambda: []):
            listed = json.loads(
                tools.browser.list_set_tracks(CTX, "Places/Northwind Sets/Horizon Project/Horizon Session.als")
            )
            loaded = json.loads(
                tools.browser.load_set_track(
                    CTX,
                    "Places/Northwind Sets/Horizon Project/Horizon Session.als",
                    "Scratch Chill Riff",
                )
            )

        assert listed["via"] == "browser_ui" and listed["track_count"] == 1
        assert loaded["via"] == "browser_ui" and loaded["track_index"] == 2

        assert tools.browser.list_set_tracks(CTX, "  ") == "Error: als_path is required."
        assert tools.browser.load_set_track(CTX, "", "Riff") == "Error: als_path is required."
        assert tools.browser.load_set_track(CTX, "a.als", "  ") == "Error: track_name is required."
        assert "position must be a 1-based integer" in tools.browser.load_set_track(
            CTX, "a.als", "Riff", position=True  # type: ignore[arg-type]
        )
        with patch.object(
            connection,
            "get_ableton_connection",
            return_value=MagicMock(send_command=MagicMock(return_value={"loaded": False})),
        ):
            assert (
                tools.browser.load_set_track(CTX, "a.als", "Riff")
                == "Failed to load track 'Riff' from 'a.als'."
            )

    def test_ui_fallback_error_paths_clean_up_sentinel_and_browser(self):
        # 1. Unsafe UI refuses before touching Browser
        unsafe_driver = FakeBrowserUIDriver(safe=False)
        with pytest.raises(live_set_tracks.SetTracksError, match="not safe to drive"):
            live_set_tracks.list_set_tracks_via_ui(
                self.ALS_INFO, driver=unsafe_driver, armed_reader=lambda: []
            )
        live = FakeLiveForSetImport(["1-MIDI"])
        with pytest.raises(live_set_tracks.SetTracksError, match="not safe to drive"):
            live_set_tracks.load_set_track_via_ui(
                self.ALS_INFO, "Scratch Chill Riff", live=live, driver=unsafe_driver, armed_reader=lambda: []
            )
        assert [op["op"] for op in unsafe_driver.ops] == ["ui_state", "ui_state"]

        # 2. Invalid position fails before UI
        with pytest.raises(ValueError, match="position must be a 1-based integer"):
            live_set_tracks.load_set_track_via_ui(
                self.ALS_INFO, "Riff", position=False, live=live, driver=FakeBrowserUIDriver()  # type: ignore[arg-type]
            )
        with pytest.raises(ValueError, match="position 5 out of range"):
            live_set_tracks.load_set_track_via_ui(
                self.ALS_INFO, "Riff", position=5, live=live, driver=FakeBrowserUIDriver()
            )

        # 3. Prepare and expand failures
        with pytest.raises(live_set_tracks.SetTracksError, match="search active"):
            live_set_tracks.list_set_tracks_via_ui(
                self.ALS_INFO, driver=FakeBrowserUIDriver(prep_error="search active"), armed_reader=lambda: []
            )
        with pytest.raises(live_set_tracks.SetTracksError, match="search active"):
            live_set_tracks.load_set_track_via_ui(
                self.ALS_INFO, "Riff", live=live, driver=FakeBrowserUIDriver(prep_error="search active"), armed_reader=lambda: []
            )
        expand_fail = FakeBrowserUIDriver(expand_error="cannot expand")
        with pytest.raises(live_set_tracks.SetTracksError, match="cannot expand"):
            live_set_tracks.list_set_tracks_via_ui(
                self.ALS_INFO, driver=expand_fail, armed_reader=lambda: []
            )
        assert expand_fail.ops[-1]["op"] == "st_cleanup"
        with pytest.raises(live_set_tracks.SetTracksError, match="cannot expand"):
            live_set_tracks.load_set_track_via_ui(
                self.ALS_INFO, "Riff", live=live, driver=FakeBrowserUIDriver(expand_error="cannot expand"), armed_reader=lambda: []
            )

        # 4. Missing or duplicate track in .als creates no sentinel track
        live_untouched = FakeLiveForSetImport(["1-MIDI"])
        with pytest.raises(live_set_tracks.SetTracksError, match="Track 'Missing' not found"):
            live_set_tracks.load_set_track_via_ui(
                self.ALS_INFO,
                "Missing",
                live=live_untouched,
                driver=FakeBrowserUIDriver(["Lead"]),
                armed_reader=lambda: [],
            )
        assert not any(c == "create_midi_track" for c, _ in live_untouched.commands)

        with pytest.raises(live_set_tracks.SetTracksError, match="Multiple tracks are named 'Dup'"):
            live_set_tracks.load_set_track_via_ui(
                self.ALS_INFO,
                "Dup",
                live=live_untouched,
                driver=FakeBrowserUIDriver(["Dup", "Dup"]),
                armed_reader=lambda: [],
            )
        with pytest.raises(live_set_tracks.SetTracksError, match="Track 'lead' not found"):
            live_set_tracks.load_set_track_via_ui(
                self.ALS_INFO,
                "lead",
                live=live_untouched,
                driver=FakeBrowserUIDriver(["Lead", "LEAD"]),
                armed_reader=lambda: [],
            )
        with pytest.raises(ValueError, match="track_name is required"):
            live_set_tracks._match_track_row(["Lead"], "  ", "Set.als")

        # 5. Paste failure still deletes sentinel track and cleans up Browser
        live_paste_fail = FakeLiveForSetImport(["1-MIDI"])
        paste_fail_driver = FakeBrowserUIDriver(["Scratch Chill Riff"], paste_error="Paste disabled")
        with pytest.raises(live_set_tracks.SetTracksError, match="Paste disabled"):
            live_set_tracks.load_set_track_via_ui(
                self.ALS_INFO,
                "Scratch Chill Riff",
                live=live_paste_fail,
                driver=paste_fail_driver,
                armed_reader=lambda: [],
            )
        assert [t["name"] for t in live_paste_fail.tracks] == ["1-MIDI"]
        assert paste_fail_driver.ops[-1]["op"] == "st_cleanup"

        # 6. Paste succeeds in UI but no new track appears after polling
        live_silent = FakeLiveForSetImport(["1-MIDI"], paste_creates_track=False)
        silent_driver = FakeBrowserUIDriver(["Scratch Chill Riff"], on_paste=live_silent.paste_before_sentinel)
        with pytest.raises(live_set_tracks.SetTracksError, match="no new track appeared"):
            live_set_tracks.load_set_track_via_ui(
                self.ALS_INFO,
                "Scratch Chill Riff",
                live=live_silent,
                driver=silent_driver,
                armed_reader=lambda: [],
                sleep=lambda _s: None,
            )
        assert [t["name"] for t in live_silent.tracks] == ["1-MIDI"]

    def test_build_script_and_platform_checks(self):
        with patch.object(live_export, "JXA_DRIVER", "no dispatch here"):
            with pytest.raises(live_set_tracks.SetTracksError, match="dispatchUi was not found"):
                live_set_tracks.build_script()

        with patch.object(sys, "platform", "linux"):
            with pytest.raises(live_set_tracks.SetTracksError, match="only supported on macOS"):
                live_set_tracks._require_macos_or_driver(None)

        fake_run = MagicMock(return_value="ran")
        wrapped = live_set_tracks._runner_with_script("CUSTOM_SCRIPT")
        with patch.object(subprocess, "run", fake_run):
            assert wrapped(["osascript", "-l", "JavaScript", "-e", live_export.JXA_DRIVER]) == "ran"
        assert fake_run.call_args[0][0][-1] == "CUSTOM_SCRIPT"

        with patch.object(sys, "platform", "darwin"):
            drv = live_set_tracks._require_macos_or_driver(None)
            assert isinstance(drv, live_export.JXADriver)
