"""get_arrangement_info with include_contents: the whole Set in one reply, or in pages.

It must say exactly what get_arrangement_clip_notes and get_take_lanes say one clip and one track
at a time, because the take-lane delete tools compare the Set before and after with it.
"""

import copy
import sys
import types
from unittest.mock import MagicMock

import pytest


class _StubControlSurface:
    def __init__(self, c_instance):
        pass

    def log_message(self, msg):
        pass


_framework = types.ModuleType("_Framework.ControlSurface")
_framework.ControlSurface = _StubControlSurface
sys.modules.setdefault("_Framework", types.ModuleType("_Framework"))
sys.modules.setdefault("_Framework.ControlSurface", _framework)

import AbletonMCP_Remote_Script as rs  # noqa: E402
from AbletonMCP_Remote_Script import AbletonMCP  # noqa: E402


def lane_clip(name):
    return types.SimpleNamespace(
        name=name,
        start_time=0.0,
        end_time=4.0,
        start_marker=0.0,
        end_marker=4.0,
        is_audio_clip=False,
    )


def lane(name, *clips):
    return types.SimpleNamespace(name=name, arrangement_clips=list(clips))


def command(script, name, **params):
    return script._process_command({"type": name, "params": params})


class Track:
    def __init__(self, name, clips=0, lanes=(), group=False):
        self.name, self.is_foldable = name, group
        self.has_midi_input, self.has_audio_input = True, False
        self.arrangement_clips = [types.SimpleNamespace(name=f"{name} {i}") for i in range(clips)]
        self.take_lanes = list(lanes)


@pytest.fixture
def script(monkeypatch):
    obj = AbletonMCP.__new__(AbletonMCP)
    tracks = [
        Track("A", 2, [lane("L", lane_clip("T")), lane("Empty")]),
        Track("Group", group=True),
        Track("B", 1),
        Track("C", 3),
    ]
    obj._song = types.SimpleNamespace(tracks=tracks, return_tracks=[])
    obj.log_message = MagicMock()
    obj.schedule_message = MagicMock(side_effect=lambda _, fn: fn())
    monkeypatch.setattr(AbletonMCP, "_get_transport_info", lambda self: {"playing": False})
    monkeypatch.setattr(AbletonMCP, "_track_overridden_by_session", lambda self, t: False)
    monkeypatch.setattr(
        AbletonMCP,
        "_get_arrangement_clip_info",
        lambda self, c: {"name": c.name, "is_midi": not c.name.endswith("1")},
    )
    monkeypatch.setattr(
        AbletonMCP,
        "_get_arrangement_clip_notes",
        lambda self, p: {"notes": [{"pitch": 60 + p["track_index"], "of": p["clip_index"]}]},
    )
    return obj


def info(script, **params):
    reply = command(script, "get_arrangement_info", **{"track_index": -1, **params})
    assert reply["status"] == "success", reply
    return reply["result"]


def test_without_the_option_the_reply_is_as_before(script):
    reply = info(script)
    assert "next_index" not in reply
    assert [t["index"] for t in reply["tracks"]] == [0, 2, 3]
    assert all("take_lanes" not in t for t in reply["tracks"])
    assert all("notes" not in c for t in reply["tracks"] for c in t["arrangement_clips"])


def test_contents_are_what_the_single_reads_say(script):
    reply = info(script, include_contents=True)
    assert reply["next_index"] is None
    for row in reply["tracks"]:
        lanes = command(script, "get_take_lanes", track_index=row["index"])["result"]
        assert row["take_lanes"] == lanes["take_lanes"]
        for clip in row["arrangement_clips"]:
            if clip["is_midi"]:
                assert clip["notes"] == [{"pitch": 60 + row["index"], "of": clip["index"]}]
            else:
                assert "notes" not in clip
    script.schedule_message.assert_not_called()  # a read: it never waits for the main thread


@pytest.mark.parametrize("size", [1, 3, 5, 100])
def test_pages_together_are_the_whole_set_once(script, monkeypatch, size):
    whole = info(script, include_contents=True)["tracks"]
    monkeypatch.setattr(rs, "ARRANGEMENT_CONTENTS_PAGE", size)
    pages, start = [], 0
    while start is not None:
        reply = info(script, include_contents=True, from_index=start)
        assert reply["tracks"], "a page must bring at least one track"
        pages.append(copy.deepcopy(reply["tracks"]))
        start = reply["next_index"]
    assert [t for page in pages for t in page] == whole
    assert (len(pages) == 1) == (size == 100)


def test_take_lanes_that_cannot_be_read_are_reported_not_left_out(script, monkeypatch):
    def broken(self, params):
        raise RuntimeError("no lanes here")

    monkeypatch.setattr(AbletonMCP, "_list_take_lanes", broken)
    row = info(script, include_contents=True)["tracks"][0]
    assert row["take_lanes_error"] == "no lanes here" and "take_lanes" not in row


def test_notes_that_cannot_be_read_fail_the_command(script, monkeypatch):
    def broken(self, params):
        raise RuntimeError("no notes here")

    monkeypatch.setattr(AbletonMCP, "_get_arrangement_clip_notes", broken)
    reply = command(script, "get_arrangement_info", track_index=-1, include_contents=True)
    assert reply["status"] == "error" and "no notes here" in reply["message"]
