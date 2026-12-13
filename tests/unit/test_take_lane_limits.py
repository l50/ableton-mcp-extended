"""Take-lane deletes on tracks whose lanes share a name and for clips with no name.

Live describes a selection by the lane's name and the clip's name, so two lanes called "Lane"
and a clip that reads "Untitled" cannot be told apart by that description. These tests pin down
the proofs that replace it: the Remote Script's read-only identity of the selected clip, and a
unique temporary name for the one lane about to be deleted. Socket, accessibility driver and
screen are faked; tests/conftest.py blocks osascript and screencapture for the whole session.
"""

import copy
import json
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))

from MCP_Server import live_take_lane_delete as tl  # noqa: E402
from MCP_Server import remote_script_compat  # noqa: E402
from tests.unit.take_lane_fakes import lane, midi_clip, standard_tracks  # noqa: E402
from tests.unit.test_take_lane_delete import delete_clip, delete_lane, setup  # noqa: E402


def lane_names_track():
    """A track whose three lanes carry Live's default name, the first two holding the same clip."""
    return [
        {
            "name": "Test",
            "is_midi": True,
            "main": [midi_clip("Main keep", 0, 4)],
            "lanes": [
                lane("Lane", [midi_clip("Take", 0, 4)]),
                lane("Lane", [midi_clip("Take", 0, 4)]),
                lane("Lane"),
            ],
        },
        standard_tracks()[1],
    ]


def unnamed_track():
    return [
        {
            "name": "Test",
            "is_midi": True,
            "main": [midi_clip("Main keep", 0, 4)],
            "lanes": [
                lane("Names", [midi_clip("", 0, 4), midi_clip("", 8, 12), midi_clip("Named", 16, 20)])
            ],
        },
        standard_tracks()[1],
    ]


def lanes_of(model, track=0):
    return [
        (ln["name"], [(c["name"], c["start_time"], c["end_time"]) for c in ln["clips"]])
        for ln in model.tracks[track]["lanes"]
    ]


def untouched(model, ui, before):
    assert ui.deleted == []
    assert model.tracks == before


# ── display names ────────────────────────────────────────────────


def test_untitled_display_name_is_what_live_shows_for_an_empty_name():
    assert tl.display_name("") == "Untitled"
    assert tl.display_name("Untitled") == "Untitled"
    assert tl.display_name("Other") == "Other"
    assert tl.display_name(None) is None


def test_untitled_title_is_the_expected_title_of_an_unnamed_clip():
    target = {
        "kind": tl.CLIP,
        "lane_name": "Names",
        "clip_name": "",
        "start": 0.0,
        "end": 4.0,
    }
    track = {"name": "Test", "number": 1}
    title = "Timeline, 1 to 2, selected on Take Lane Names in Test, Track 1 of 2, "
    title += "1 selected clip: Untitled, Cursor at 2"
    assert tl.selection_problems(title, target, track, (4, 4), True) == []
    wrong = title.replace("Untitled", "Named")
    assert tl.selection_problems(wrong, target, track, (4, 4), True)
    blank = title.replace("Untitled", "")
    assert tl.selection_problems(blank, target, track, (4, 4), True)


# ── identity ─────────────────────────────────────────────────────


def identity_reply(**fields):
    reply = {
        "has_detail_clip": True,
        "is_take_lane_clip": True,
        "found": True,
        "matches": 1,
        "track_index": 0,
        "lane_index": 1,
        "clip_index": 0,
        "name": "x",
    }
    reply.update(fields)
    return reply


def test_identity_problems_name_every_way_the_selection_is_not_the_clip():
    assert tl.identity_problems(identity_reply(), 0, 1, 0) == []
    for fields in (
        {"has_detail_clip": False},
        {"is_take_lane_clip": False},
        {"found": False, "matches": 0},
        {"found": False, "matches": 2},
        {"track_index": 1},
        {"lane_index": 0},
        {"clip_index": 1},
    ):
        problems = tl.identity_problems(identity_reply(**fields), 0, 1, 0)
        assert len(problems) == 1, fields
    mismatch = tl.identity_problems(identity_reply(lane_index=2, clip_index=3), 0, 1, 0)[0]
    assert "clip 4 of take lane 3 of track 1, not clip 1 of take lane 2 of track 1" in mismatch


def test_a_malformed_identity_reply_is_an_error_not_an_old_script():
    class Live:
        def send_command(self, name, params=None):
            return {"unexpected": True}

    with pytest.raises(tl.TakeLaneDeleteError, match="answered"):
        tl.read_identity(Live())


def test_identity_available_only_for_the_unknown_command_error():
    class Old:
        def send_command(self, name, params=None):
            raise RuntimeError("Unknown command: get_detail_clip_identity")

    class Broken:
        def send_command(self, name, params=None):
            raise RuntimeError("Timeout waiting for Ableton response")

    assert tl.script_features(Old()) == (False, False)
    with pytest.raises(RuntimeError, match="Timeout"):
        tl.script_features(Broken())


def test_script_features_says_whether_a_lane_can_be_renamed():
    class New:
        def __init__(self, features):
            self.features = features

        def send_command(self, name, params=None):
            return identity_reply(features=self.features)

    assert tl.script_features(New(["take_lane_rename"])) == (True, True)
    assert tl.script_features(New([])) == (True, False)
    assert tl.script_features(New(None)) == (True, False)


def test_ui_lane_candidates_try_the_likely_rows_first_and_every_same_named_row():
    assert tl.ui_lane_candidates(["L", "L", "L"], ["L", "L", "L"], 0) == [0, 2, 1]
    assert tl.ui_lane_candidates(["L", "L", "L"], ["L", "L", "L"], 1) == [1, 0, 2]
    assert tl.ui_lane_candidates(["A", "L", "L"], ["L", "L", "A"], 1) == [1, 0]
    assert tl.ui_lane_candidates(["A", "L", "L"], ["A", "L", "L"], 2) == [2, 1]
    with pytest.raises(tl.TakeLaneDeleteError, match="shows the take lanes"):
        tl.ui_lane_candidates(["L", "L"], ["L", "M"], 0)
    with pytest.raises(tl.TakeLaneDeleteError, match="shows the take lanes"):
        tl.ui_lane_candidates(["L", "L"], ["L"], 0)


# ── an unnamed clip ──────────────────────────────────────────────


def test_unnamed_clip_deleted_by_identity_and_everything_else_is_equal():
    model, ui = setup(tracks=unnamed_track(), device_view=False)
    main = json.dumps([(t["name"], t["main"]) for t in model.tracks], sort_keys=True)
    result = delete_clip(model, ui, lane_no=1, clip_no=1)
    assert result["ok"] is True, result.get("error")
    assert lanes_of(model) == [("Names", [("", 8.0, 12.0), ("Named", 16.0, 20.0)])]
    assert json.dumps([(t["name"], t["main"]) for t in model.tracks], sort_keys=True) == main
    assert "Untitled" in result["selection_read_back"]["title"]
    assert result["selection_read_back"]["identity"]["clip_index"] == 0
    assert result["selection_identity"]["lane_index"] == 0
    assert result["clean"] is True


def test_unnamed_clip_deleted_second_of_two_leaves_the_first():
    model, ui = setup(tracks=unnamed_track(), device_view=False)
    result = delete_clip(model, ui, lane_no=1, clip_no=2)
    assert result["ok"] is True, result.get("error")
    assert lanes_of(model) == [("Names", [("", 0.0, 4.0), ("Named", 16.0, 20.0)])]
    assert result["selection_read_back"]["identity"]["clip_index"] == 1


def test_unnamed_clip_deleted_in_the_view_the_tool_found_it():
    model, ui = setup(tracks=unnamed_track(), device_view=True, lanes_shown=True)
    result = delete_clip(model, ui, lane_no=1, clip_no=2)
    assert result["ok"] is True, result.get("error")
    assert result["view"]["restored"] is True


@pytest.mark.parametrize("first,second", [("", "Untitled"), ("Untitled", "")])
def test_untitled_and_unnamed_clips_at_nearly_the_same_place_are_refused(first, second):
    tracks = standard_tracks()
    tracks[0]["lanes"][1]["clips"] = [
        midi_clip(first, 0.0, 4.0),
        midi_clip(second, tl.SPAN_TOLERANCE, 4.0 + tl.SPAN_TOLERANCE),
    ]
    for clip_no in (1, 2):
        model, ui = setup(tracks=copy.deepcopy(tracks), device_view=False)
        before = model.snapshot()
        result = delete_clip(model, ui, lane_no=2, clip_no=clip_no)
        assert result["refused"] is True, result
        assert "sit at nearly the same place" in result["error"]
        assert ui.calls == []
        untouched(model, ui, before)


@pytest.mark.parametrize("first,second", [("", "Untitled"), ("Untitled", ""), ("", "")])
def test_untitled_and_unnamed_clips_at_the_same_place_are_refused(first, second):
    tracks = standard_tracks()
    tracks[0]["lanes"][1]["clips"] = [midi_clip(first, 0.0, 4.0), midi_clip(second, 0.0, 4.0)]
    model, ui = setup(tracks=tracks, device_view=False)
    result = delete_clip(model, ui, lane_no=2, clip_no=1)
    assert result["refused"] is True
    assert "2 clips named 'Untitled'" in result["error"] or "2 clips named ''" in result["error"]
    assert ui.calls == []


def test_untitled_named_and_unnamed_clips_far_apart_are_each_deleted_correctly():
    tracks = standard_tracks()
    tracks[0]["lanes"][1]["clips"] = [midi_clip("Untitled", 0.0, 4.0), midi_clip("", 8.0, 12.0)]
    model, ui = setup(tracks=tracks, device_view=False)
    assert delete_clip(model, ui, lane_no=2, clip_no=2)["ok"] is True
    assert [c["name"] for c in model.tracks[0]["lanes"][1]["clips"]] == ["Untitled"]
    tracks[0]["lanes"][1]["clips"] = [midi_clip("Untitled", 0.0, 4.0), midi_clip("", 8.0, 12.0)]
    model, ui = setup(tracks=tracks, device_view=False)
    assert delete_clip(model, ui, lane_no=2, clip_no=1)["ok"] is True
    assert [c["name"] for c in model.tracks[0]["lanes"][1]["clips"]] == [""]


# ── clips in lanes that share a name ─────────────────────────────


@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("lane_no", [1, 2])
def test_same_named_lanes_clip_deleted_keeps_the_other_copy(reverse, lane_no):
    model, ui = setup(tracks=lane_names_track(), device_view=False, reverse_lanes=reverse)
    result = delete_clip(model, ui, lane_no=lane_no, clip_no=1)
    assert result["ok"] is True, result.get("error")
    kept = 2 if lane_no == 1 else 1
    expected = [("Lane", []), ("Lane", []), ("Lane", [])]
    expected[kept - 1] = ("Lane", [("Take", 0.0, 4.0)])
    assert lanes_of(model) == expected
    assert result["selection_identity"]["lane_index"] == lane_no - 1
    assert result["main_lane_unchanged"] is True and result["other_tracks_unchanged"] is True
    assert result["clean"] is True


def test_same_named_lanes_clip_found_after_a_wrong_row_was_tried_first():
    """The first row tried holds the other copy: identity refuses it and the next row is tried."""
    tracks = lane_names_track()
    del tracks[0]["lanes"][2]
    model, ui = setup(tracks=tracks, device_view=False, reverse_lanes=True)
    result = delete_clip(model, ui, lane_no=1, clip_no=1)
    assert result["ok"] is True, result.get("error")
    assert len(ui.clicks_at) >= 2
    assert result["lane_position"] == 1  # the first lane is the lower of the two rows
    assert lanes_of(model) == [("Lane", []), ("Lane", [("Take", 0.0, 4.0)])]


def test_same_named_lanes_clip_in_a_lane_with_a_third_empty_lane_is_not_confused():
    model, ui = setup(tracks=lane_names_track(), device_view=False)
    result = delete_clip(model, ui, lane_no=2, clip_no=1)
    assert result["ok"] is True
    assert [name for name, _ in lanes_of(model)] == ["Lane", "Lane", "Lane"]


def test_same_named_lanes_clip_not_deleted_when_no_row_holds_the_requested_copy():
    model, ui = setup(
        tracks=lane_names_track(), device_view=False, identity_lies=(2, 0)
    )
    before = model.snapshot()
    result = delete_clip(model, ui, lane_no=2, clip_no=1)
    assert result["ok"] is False and "the delete was NOT sent" in result["error"]
    untouched(model, ui, before)


# ── the identity read-back stops a delete the title would allow ──


@pytest.mark.parametrize(
    "lie,why",
    [
        ({"lane_index": 1, "clip_index": 0}, "take lane 2"),
        ({"clip_index": 1}, "clip 2"),
        ({"track_index": 1}, "track 2"),
    ],
)
def test_identity_mismatch_names_another_item_and_nothing_is_deleted(lie, why):
    tracks = standard_tracks()
    model, ui = setup(
        tracks=tracks, device_view=False, identity_script=[None] + [lie] * 20
    )
    before = model.snapshot()
    result = delete_clip(model, ui, lane_no=1, clip_no=1)
    assert result["ok"] is False
    assert "the delete was NOT sent" in result["error"] and why in result["error"]
    untouched(model, ui, before)
    assert result["clean"] is True


@pytest.mark.parametrize(
    "lie,why",
    [
        ({"is_take_lane_clip": False}, "is not a take-lane clip"),
        ({"has_detail_clip": False}, "no detail clip"),
        ({"found": False, "matches": 0}, "not in exactly one listed take lane"),
    ],
)
def test_identity_mismatch_without_a_take_lane_clip_deletes_nothing(lie, why):
    model, ui = setup(device_view=False, identity_script=[None] + [lie] * 20)
    before = model.snapshot()
    result = delete_clip(model, ui, lane_no=1, clip_no=1)
    assert result["ok"] is False and why in result["error"]
    untouched(model, ui, before)


def test_identity_mismatch_when_the_title_matches_a_copy_in_another_same_named_lane():
    """Title and span are the same for both copies: only identity can refuse the wrong one."""
    model, ui = setup(
        tracks=lane_names_track(), device_view=False, identity_script=[None] + [{"lane_index": 1}] * 20
    )
    before = model.snapshot()
    result = delete_clip(model, ui, lane_no=1, clip_no=1)
    assert result["ok"] is False and "the delete was NOT sent" in result["error"]
    assert "take lane 2" in result["error"]
    untouched(model, ui, before)


def test_identity_mismatch_just_before_the_delete_stops_it():
    model, ui = setup(device_view=False, identity_script=[None, None, {"lane_index": 0}])
    before = model.snapshot()
    result = delete_clip(model, ui, lane_no=2, clip_no=1)
    assert result["ok"] is False
    assert "the selection changed before it" in result["error"]
    untouched(model, ui, before)


def test_identity_mismatch_a_late_detail_clip_is_read_again_before_it_is_believed():
    late = {"has_detail_clip": False}
    model, ui = setup(device_view=False, identity_script=[None, late, late])
    result = delete_clip(model, ui, lane_no=2, clip_no=1)
    assert result["ok"] is True, result.get("error")


def test_identity_mismatch_in_every_read_after_the_click_is_not_believed():
    stale = {"has_detail_clip": False}
    model, ui = setup(device_view=False, identity_script=[None] + [stale] * 40)
    before = model.snapshot()
    result = delete_clip(model, ui, lane_no=2, clip_no=1)
    assert result["ok"] is False
    untouched(model, ui, before)


def test_identity_read_failure_is_an_error_and_never_an_old_script():
    model, ui = setup(
        device_view=False, identity_script=[None, RuntimeError("Timeout waiting for Ableton response")]
    )
    before = model.snapshot()
    result = delete_clip(model, ui, lane_no=2, clip_no=1)
    assert result["ok"] is False and "Timeout" in result["error"]
    untouched(model, ui, before)
    assert result["clean"] is True


def test_identity_read_failure_at_the_start_touches_nothing():
    model, ui = setup(identity_script=[RuntimeError("Timeout waiting for Ableton response")])
    before = model.snapshot()
    result = delete_clip(model, ui, lane_no=2, clip_no=1)
    assert result["ok"] is False and "Timeout" in result["error"]
    assert ui.calls == []
    assert model.tracks == before


def test_a_copy_deleted_instead_of_the_requested_one_is_undone_even_when_identity_agrees():
    """Defence in depth: Live deleting the other same-named copy fails the whole-Set comparison."""
    tracks = lane_names_track()
    for ln in tracks[0]["lanes"]:
        ln["name"] = "Same"  # a title that names the lane, so the two copies read alike
    model, ui = setup(tracks=tracks, device_view=False)
    original = ui.op_tl_delete

    def delete_the_other_copy(track_name, occurrence, kind, lane_position, lane_name, expect_title):
        ui.sel["lane_idx"] = 1 - ui.sel["lane_idx"]
        return original(track_name, occurrence, kind, lane_position, lane_name, expect_title)

    ui.op_tl_delete = delete_the_other_copy
    before = model.snapshot()
    result = delete_clip(model, ui, lane_no=1, clip_no=1)
    assert result["ok"] is False
    assert "It was undone and the Set is as before" in result["error"]
    assert model.tracks == before


# ── the older Remote Script, without the identity command ────────


def test_old_script_refuses_same_named_lanes_with_message_and_touches_nothing():
    model, ui = setup(tracks=lane_names_track(), old_script=True, device_view=False)
    before = model.snapshot()
    result = delete_clip(model, ui, lane_no=2, clip_no=1)
    assert result["ok"] is False and result["refused"] is True
    assert "3 take lanes are named 'Lane'" in result["error"]
    assert "a newer Remote Script is needed" in result["error"]
    assert f"run `{remote_script_compat.update_command()}` and restart Live" in result["error"]
    assert "install_remote_script.py" in result["error"]
    assert "MIDI Remote Scripts folder" not in result["error"]
    assert ui.calls == []
    untouched(model, ui, before)
    assert result["identity_available"] is False


def test_old_script_refuses_an_unnamed_clip_with_message_and_touches_nothing():
    model, ui = setup(tracks=unnamed_track(), old_script=True, device_view=False)
    before = model.snapshot()
    result = delete_clip(model, ui, lane_no=1, clip_no=1)
    assert result["ok"] is False and result["refused"] is True
    assert "has no name" in result["error"] and "Untitled" in result["error"]
    assert "a newer Remote Script is needed" in result["error"]
    assert f"run `{remote_script_compat.update_command()}` and restart Live" in result["error"]
    assert ui.calls == []
    untouched(model, ui, before)


def test_old_script_refuses_a_same_named_lane_delete_with_message():
    model, ui = setup(tracks=lane_names_track(), old_script=True, device_view=False)
    before = model.snapshot()
    result = delete_lane(model, ui, lane_no=3)
    assert result["ok"] is False and result["refused"] is True
    assert "a newer Remote Script is needed" in result["error"]
    assert f"run `{remote_script_compat.update_command()}` and restart Live" in result["error"]
    assert ui.calls == []
    untouched(model, ui, before)


def test_old_script_still_does_everything_main_did_for_uniquely_named_lanes():
    model, ui = setup(old_script=True, device_view=False)
    result = delete_clip(model, ui, lane_no=2, clip_no=1)
    assert result["ok"] is True, result.get("error")
    assert [n for n, _ in lanes_of(model)] == ["Keep", "Edit", "Empty"]
    assert [c[0] for c in lanes_of(model)[1][1]] == ["Middle", "Last"]
    assert "selection_identity" not in result
    result = delete_lane(model, ui, lane_no=3)
    assert result["ok"] is True, result.get("error")
    assert [n for n, _ in lanes_of(model)] == ["Keep", "Edit"]
    asked = [name for name, _ in model.calls if name == "get_detail_clip_identity"]
    assert len(asked) == 2  # once per call, only to learn the script is older


def test_old_script_never_falls_back_to_a_weaker_proof_for_a_selection_that_is_wrong():
    model, ui = setup(old_script=True, device_view=False, select_lands_on="other_clip")
    before = model.snapshot()
    result = delete_clip(model, ui, lane_no=2, clip_no=1)
    assert result["ok"] is False and "the delete was NOT sent" in result["error"]
    untouched(model, ui, before)


def test_old_script_named_untitled_clip_is_deleted_as_on_main():
    tracks = standard_tracks()
    tracks[0]["lanes"][1]["clips"][0] = midi_clip("Untitled", 0.0, 4.0)
    model, ui = setup(tracks=tracks, old_script=True, device_view=False)
    result = delete_clip(model, ui, lane_no=2, clip_no=1)
    assert result["ok"] is True, result.get("error")


def test_a_lane_delete_with_the_new_script_on_uniquely_named_lanes_is_as_before():
    model, ui = setup(device_view=False)
    result = delete_lane(model, ui, lane_no=3)
    assert result["ok"] is True, result.get("error")
    assert "selection_identity" not in result


# ── an empty lane among lanes that share a name ──────────────────


def around_a_lane_track():
    """Two empty lanes around a non-empty one, all named Lane."""
    return [
        {
            "name": "Test",
            "is_midi": True,
            "main": [midi_clip("Main keep", 0, 4)],
            "lanes": [lane("Lane"), lane("Lane", [midi_clip("Take", 0, 4)]), lane("Lane")],
        },
        standard_tracks()[1],
    ]


@pytest.mark.parametrize("reverse", [False, True])
def test_same_named_lanes_empty_lane_deleted_the_others_and_their_order_are_identical(reverse):
    model, ui = setup(tracks=lane_names_track(), device_view=False, reverse_lanes=reverse)
    main = json.dumps([(t["name"], t["main"]) for t in model.tracks], sort_keys=True)
    result = delete_lane(model, ui, lane_no=3)
    assert result["ok"] is True, result.get("error")
    assert lanes_of(model) == [("Lane", [("Take", 0.0, 4.0)]), ("Lane", [("Take", 0.0, 4.0)])]
    assert json.dumps([(t["name"], t["main"]) for t in model.tracks], sort_keys=True) == main
    assert result["main_lane_unchanged"] is True and result["other_tracks_unchanged"] is True
    temp = result["temp_name"]["temp"]
    assert temp.startswith(tl.TEMP_NAME_PREFIX) and temp != "Lane"
    assert f"Take Lane {temp} in Test" in result["selection_read_back"]["title"]
    assert [r["name"] for r in model.renames] == [temp]  # one rename, never put back: lane is gone
    assert result["temp_name"]["restored"] is None
    assert result["clean"] is True


@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("lane_no,expected", [
    (1, [("Lane", [("Take", 0.0, 4.0)]), ("Lane", [])]),
    (3, [("Lane", []), ("Lane", [("Take", 0.0, 4.0)])]),
])
def test_same_named_lanes_empty_lane_among_a_non_empty_one_leaves_the_expected_order(
    reverse, lane_no, expected
):
    model, ui = setup(tracks=around_a_lane_track(), device_view=False, reverse_lanes=reverse)
    result = delete_lane(model, ui, lane_no=lane_no)
    assert result["ok"] is True, result.get("error")
    assert lanes_of(model) == expected


def test_same_named_lanes_empty_lane_a_non_empty_lane_is_still_refused_untouched():
    model, ui = setup(tracks=around_a_lane_track(), device_view=False)
    before = model.snapshot()
    result = delete_lane(model, ui, lane_no=2)
    assert result["refused"] is True and "still has 1 clip(s)" in result["error"]
    assert ui.calls == [] and model.renames == []
    untouched(model, ui, before)


def test_a_uniquely_named_lane_is_deleted_without_any_rename():
    model, ui = setup(device_view=False)
    result = delete_lane(model, ui, lane_no=3)
    assert result["ok"] is True
    assert model.renames == [] and "temp_name" not in result


def test_a_script_that_cannot_rename_refuses_a_same_named_lane_and_still_deletes_clips():
    model, ui = setup(tracks=lane_names_track(), no_rename=True, device_view=False)
    before = model.snapshot()
    result = delete_lane(model, ui, lane_no=3)
    assert result["refused"] is True and "a newer Remote Script is needed" in result["error"]
    assert f"run `{remote_script_compat.update_command()}` and restart Live" in result["error"]
    assert ui.calls == [] and model.renames == []
    untouched(model, ui, before)
    assert delete_clip(model, ui, lane_no=2, clip_no=1)["ok"] is True


# ── the lane proof ───────────────────────────────────────────────


def test_lane_proof_needs_the_listing_to_show_the_temporary_name_on_that_lane_only():
    def lies(listing):
        for ln in listing["take_lanes"]:
            ln["name"] = "Lane"
        return listing

    model, ui = setup(tracks=lane_names_track(), device_view=False, list_lies=lies)
    before = model.snapshot()
    result = delete_lane(model, ui, lane_no=3)
    assert result["ok"] is False and "the listing reads" in result["error"]
    assert ui.deleted == [] and "tl_select_lane" not in ui.tl_ops()
    assert model.tracks == before


def test_lane_proof_needs_exactly_one_lane_header_with_the_temporary_name():
    def two_headers(names):
        temps = [n for n in names if n.startswith(tl.TEMP_NAME_PREFIX)]
        return [temps[0] if n == "Lane" else n for n in names] if temps else names

    model, ui = setup(tracks=lane_names_track(), device_view=False, ui_names_hook=two_headers)
    before = model.snapshot()
    result = delete_lane(model, ui, lane_no=3)
    assert result["ok"] is False and "exactly one must carry the temporary name" in result["error"]
    assert ui.deleted == [] and "tl_select_lane" not in ui.tl_ops()
    assert model.tracks == before


def test_lane_proof_needs_the_headers_to_show_the_temporary_name_at_all():
    model, ui = setup(
        tracks=lane_names_track(),
        device_view=False,
        ui_names_hook=lambda names: ["Lane"] * len(names),
    )
    before = model.snapshot()
    result = delete_lane(model, ui, lane_no=3)
    assert result["ok"] is False and "exactly one must carry the temporary name" in result["error"]
    assert ui.deleted == []
    assert model.tracks == before


def test_lane_proof_needs_the_title_to_name_the_temporary_lane_in_full():
    model, ui = setup(
        tracks=lane_names_track(), device_view=False, select_lands_on="other_lane"
    )
    before = model.snapshot()
    result = delete_lane(model, ui, lane_no=3)
    assert result["ok"] is False and "the delete was NOT sent" in result["error"]
    assert "not as the take lane" in result["error"]
    untouched(model, ui, before)


@pytest.mark.parametrize("lands_on", ["time_range", "track", "nothing", "main_clip"])
def test_lane_proof_refuses_any_other_selection_with_the_temporary_name_set(lands_on):
    model, ui = setup(tracks=lane_names_track(), device_view=False, select_lands_on=lands_on)
    before = model.snapshot()
    result = delete_lane(model, ui, lane_no=3)
    assert result["ok"] is False and "the delete was NOT sent" in result["error"]
    untouched(model, ui, before)
    assert result["temp_name"]["restored"] is True


# ── the original name is always put back ─────────────────────────


def assert_name_put_back(model, ui, before, result):
    assert result["ok"] is False
    assert model.tracks == before, lanes_of(model)
    report = result["temp_name"]
    assert report["restored"] is True and report["original"] == "Lane"
    assert "was put back and read back" in result["error"]
    assert [r["name"] for r in model.renames] == [report["temp"], "Lane"]


def test_temp_name_restored_when_the_selection_is_refused():
    model, ui = setup(tracks=lane_names_track(), device_view=False, select_lands_on="track")
    before = model.snapshot()
    result = delete_lane(model, ui, lane_no=3)
    assert_name_put_back(model, ui, before, result)
    assert ui.deleted == []


def test_temp_name_restored_when_a_ui_step_fails():
    model, ui = setup(tracks=lane_names_track(), device_view=False)
    ui.op_tl_select_lane = lambda **kw: {"ok": False, "error": "the lane header's menu did not open"}
    before = model.snapshot()
    result = delete_lane(model, ui, lane_no=3)
    assert "menu did not open" in result["error"]
    assert_name_put_back(model, ui, before, result)


def test_temp_name_restored_when_the_ui_step_raises():
    model, ui = setup(tracks=lane_names_track(), device_view=False)

    def boom(**kw):
        raise RuntimeError("the driver died")

    ui.op_tl_select_lane = boom
    before = model.snapshot()
    result = delete_lane(model, ui, lane_no=3)
    assert "the driver died" in result["error"]
    assert_name_put_back(model, ui, before, result)


def test_temp_name_restored_when_the_delete_is_undone():
    model, ui = setup(tracks=lane_names_track(), device_view=False, delete_does="also_main")
    before = model.snapshot()
    result = delete_lane(model, ui, lane_no=3)
    assert result["undo"]["restored"] is True
    assert "It was undone and the Set is as before" in result["error"]
    assert_name_put_back(model, ui, before, result)
    assert ui.undos == 1


def test_temp_name_restored_when_live_deletes_nothing():
    model, ui = setup(tracks=lane_names_track(), device_view=False, delete_does="nothing")
    before = model.snapshot()
    result = delete_lane(model, ui, lane_no=3)
    assert "Live did not delete anything" in result["error"]
    assert_name_put_back(model, ui, before, result)


def test_temp_name_restored_when_the_delete_removes_another_lane_instead():
    """Same-named lanes cannot show which one went: the whole-Set comparison still catches it."""
    model, ui = setup(tracks=lane_names_track(), device_view=False)
    original = ui.op_tl_delete

    def delete_the_first_lane(track_name, occurrence, kind, lane_position, lane_name, expect_title):
        ui.sel["lane_idx"] = 0
        return original(track_name, occurrence, kind, lane_position, lane_name, expect_title)

    ui.op_tl_delete = delete_the_first_lane
    before = model.snapshot()
    result = delete_lane(model, ui, lane_no=3)
    assert result["ok"] is False and "It was undone" in result["error"]
    assert_name_put_back(model, ui, before, result)


def test_temp_name_restored_after_an_undo_that_brings_the_lane_back_under_its_temporary_name():
    model, ui = setup(
        tracks=lane_names_track(),
        device_view=False,
        delete_does="also_main",
        rename_undoable=True,
    )
    before = model.snapshot()
    result = delete_lane(model, ui, lane_no=3)
    assert result["undo"]["restored"] is True
    assert lanes_of(model) == lanes_of(type("M", (), {"tracks": before})())
    assert result["temp_name"]["restored"] is True


def test_temp_name_restored_failure_is_reported_loudly():
    model, ui = setup(
        tracks=lane_names_track(), device_view=False, select_lands_on="track", rename_fails=2
    )
    result = delete_lane(model, ui, lane_no=3)
    assert result["ok"] is False
    assert result["temp_name"]["restored"] is False
    assert "could NOT be put back" in result["error"] and "rename it by hand" in result["error"]
    assert any("could NOT be put back" in w for w in result["warnings"])
    assert lanes_of(model)[2][0].startswith(tl.TEMP_NAME_PREFIX)


def test_temp_name_restored_when_the_first_rename_fails_nothing_was_renamed():
    model, ui = setup(tracks=lane_names_track(), device_view=False, rename_fails=1)
    before = model.snapshot()
    result = delete_lane(model, ui, lane_no=3)
    assert result["ok"] is False and "Live refused the rename" in result["error"]
    assert result["temp_name"]["restored"] is None
    assert result["temp_name"]["note"] == "the temporary name was never set"
    assert model.tracks == before and ui.deleted == []


def test_temp_name_restored_even_when_the_listing_cannot_be_read_to_check():
    model, ui = setup(tracks=lane_names_track(), device_view=False, select_lands_on="track")
    original = model.send_command

    def failing_listing(name, params=None):
        if name == "get_take_lanes" and model.renames and len(model.renames) >= 1:
            if not getattr(failing_listing, "armed", False):
                failing_listing.armed = True
                return original(name, params)
            raise RuntimeError("the socket dropped")
        return original(name, params)

    model.send_command = failing_listing
    result = delete_lane(model, ui, lane_no=3)
    assert result["ok"] is False
    assert result["temp_name"]["restored"] is False
    assert "the socket dropped" in result["temp_name"]["error"]


def test_the_reply_for_a_lane_delete_says_which_name_was_used_and_restored():
    model, ui = setup(tracks=lane_names_track(), device_view=False, select_lands_on="track")
    result = delete_lane(model, ui, lane_no=3)
    report = result["temp_name"]
    assert set(report) >= {"temp", "original", "restored", "note", "lane"}
    assert report["lane"] == 3 and report["restored"] is True


# ── what can go wrong with the temporary name itself ─────────────


def test_temp_name_restored_when_the_rename_is_answered_with_another_name():
    model, ui = setup(tracks=lane_names_track(), device_view=False)
    original = model.send_command

    def wrong_reply(name, params=None):
        reply = original(name, params)
        if name == "set_take_lane_name" and params["name"].startswith(tl.TEMP_NAME_PREFIX):
            return {**reply, "name": "Lane"}
        return reply

    model.send_command = wrong_reply
    before = model.snapshot()
    result = delete_lane(model, ui, lane_no=3)
    assert result["ok"] is False and "after it was renamed" in result["error"]
    assert model.tracks == before and ui.deleted == []
    assert result["temp_name"]["restored"] is True


def test_temp_name_restored_failure_when_the_lanes_cannot_be_read_after_a_failed_rename():
    model, ui = setup(tracks=lane_names_track(), device_view=False, rename_fails=1)
    original = model.send_command

    def unreadable(name, params=None):
        if name == "get_take_lanes" and model.renames:
            raise RuntimeError("the socket dropped")
        return original(name, params)

    model.send_command = unreadable
    result = delete_lane(model, ui, lane_no=3)
    assert result["ok"] is False
    assert result["temp_name"]["restored"] is False
    assert "the socket dropped" in result["temp_name"]["error"]
    assert any("could not read the lane names" in w for w in result["warnings"])


def test_temp_name_restored_failure_when_two_lanes_carry_the_temporary_name():
    model, ui = setup(tracks=lane_names_track(), device_view=False)
    original = model.send_command

    def renames_another_lane_too(name, params=None):
        reply = original(name, params)
        if name == "set_take_lane_name" and params["name"].startswith(tl.TEMP_NAME_PREFIX):
            model.tracks[0]["lanes"][0]["name"] = params["name"]
        return reply

    model.send_command = renames_another_lane_too
    result = delete_lane(model, ui, lane_no=3)
    assert result["ok"] is False and "the listing reads" in result["error"]
    assert result["temp_name"]["restored"] is False
    assert "2 lanes carry the temporary name" in result["temp_name"]["error"]
    assert "rename it by hand" in result["error"]


def test_temp_name_restored_failure_when_the_name_does_not_read_back():
    model, ui = setup(tracks=lane_names_track(), device_view=False, select_lands_on="track")

    def stuck(listing):
        if len(model.renames) >= 2:
            listing["take_lanes"][2]["name"] = model.renames[0]["name"]
        return listing

    model.list_lies = stuck
    result = delete_lane(model, ui, lane_no=3)
    assert result["ok"] is False and result["temp_name"]["restored"] is False
    assert "after the name was put back the listing reads" in result["temp_name"]["error"]


def test_temp_name_of_a_lane_deleted_although_the_call_failed_has_nothing_to_put_back():
    """The delete went through but its undo did not: the lane is gone, so no name is put back."""
    model, ui = setup(
        tracks=lane_names_track(), device_view=False, delete_does="also_main", undo_works=False
    )
    result = delete_lane(model, ui, lane_no=3)
    assert result["ok"] is False and "UNDO FAILED" in result["error"]
    assert result["temp_name"]["restored"] is None
    assert [n for n, _ in lanes_of(model)] == ["Lane", "Lane"]


def test_a_restore_that_breaks_is_reported_and_the_call_fails(monkeypatch):
    model, ui = setup(tracks=lane_names_track(), device_view=False, select_lands_on="track")

    def broken(run, deleted=False):
        raise RuntimeError("restore exploded")

    monkeypatch.setattr(tl, "_restore_name", broken)
    result = delete_lane(model, ui, lane_no=3)
    assert result["ok"] is False
    assert "the temporary name could not be put back: restore exploded" in result["error"]


def test_a_clip_selection_with_no_identity_read_back_is_not_enough():
    import types

    run = types.SimpleNamespace(identity=True, track={"name": "Test", "number": 1})
    target = {"kind": tl.CLIP, "lane_name": "L", "clip_name": "C", "start": 0.0, "end": 4.0}
    title = "Timeline, 1 to 2, selected on Take Lane L in Test, Track 1 of 1, "
    title += "1 selected clip: C, Cursor at 2"
    selection = {"title": title, "delete_enabled": True}
    assert tl._selection_why(run, selection, target, (4, 4)) == [
        "the selection was not read back by identity"
    ]
    selection["identity"], selection["identity_problems"] = {}, []
    assert tl._selection_why(run, selection, target, (4, 4)) == []


def test_a_lane_with_the_default_name_is_titled_by_number_and_still_proven_by_identity():
    model, ui = setup(tracks=lane_names_track(), device_view=False)
    result = delete_clip(model, ui, lane_no=2, clip_no=1)
    assert result["ok"] is True, result.get("error")
    assert "selected on Take Lane 2 in Test" in result["selection_read_back"]["title"]


def test_the_title_of_a_default_named_lane_matches_by_name_or_number_only_for_that_name():
    track = {"name": "T", "number": 1}
    target = {"kind": tl.LANE, "lane_name": "Lane"}
    for token in ("Lane", "3"):
        title = f"Timeline, 34, selected on Take Lane {token} in T, Track 1 of 1"
        assert tl.selection_problems(title, target, track, (4, 4)) == []
    other = {"kind": tl.LANE, "lane_name": "Edit"}
    assert tl.selection_problems(
        "Timeline, 34, selected on Take Lane 3 in T, Track 1 of 1", other, track, (4, 4)
    )
