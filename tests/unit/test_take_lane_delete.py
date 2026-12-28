"""delete_take_lane_clip and delete_take_lane, with the socket, the accessibility driver and the screen faked.

The danger these tests pin down is a delete that lands on the wrong selection or removes more
than was asked. tests/conftest.py blocks osascript and screencapture for the whole session.
"""

import json
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))

from MCP_Server import live_take_lane_delete as tl  # noqa: E402
from tests.unit.take_lane_fakes import (  # noqa: E402
    FakeSet,
    FakeTakeLaneUI,
    audio_clip,
    lane,
    midi_clip,
    standard_tracks,
)


class Clock:
    """A clock that only moves when the code sleeps, so settling takes no real time."""

    def __init__(self):
        self.now = 0.0

    def sleep(self, seconds):
        self.now += seconds

    def __call__(self):
        return self.now


def setup(**ui_kw):
    model = FakeSet(
        lag=ui_kw.pop("lag", 0),
        tracks=ui_kw.pop("tracks", None),
        old_script=ui_kw.pop("old_script", False),
        identity_lies=ui_kw.pop("identity_lies", None),
        identity_script=ui_kw.pop("identity_script", None),
        no_rename=ui_kw.pop("no_rename", False),
        rename_fails=ui_kw.pop("rename_fails", None),
        rename_undoable=ui_kw.pop("rename_undoable", False),
        list_lies=ui_kw.pop("list_lies", None),
    )
    return model, FakeTakeLaneUI(model, **ui_kw)


def delete_clip(model, ui, track="Test", lane_no=2, clip_no=1):
    clock = Clock()
    return tl.delete_take_lane_clip(
        track,
        lane_no,
        clip_no,
        driver=ui,
        live=model,
        armed_reader=lambda: [],
        sleep=clock.sleep,
        clock=clock,
    )


def delete_lane(model, ui, track="Test", lane_no=3):
    clock = Clock()
    return tl.delete_take_lane(
        track,
        lane_no,
        driver=ui,
        live=model,
        armed_reader=lambda: [],
        sleep=clock.sleep,
        clock=clock,
    )


def names(model, track=0):
    return [(ln["name"], [c["name"] for c in ln["clips"]]) for ln in model.tracks[track]["lanes"]]


def everything_but_the_target_lanes(model):
    return json.dumps([(t["name"], t["main"]) for t in model.tracks], sort_keys=True)


# ── the happy paths ──────────────────────────────────────────────


def test_deletes_requested_clip_and_reports_what_live_shows():
    model, ui = setup()
    before_main = everything_but_the_target_lanes(model)
    result = delete_clip(model, ui, lane_no=2, clip_no=1)
    assert result["ok"] is True, result.get("error")
    assert names(model) == [("Keep", ["Keep"]), ("Edit", ["Middle", "Last"]), ("Empty", [])]
    assert everything_but_the_target_lanes(model) == before_main
    assert result["main_lane_unchanged"] is True
    assert result["other_tracks_unchanged"] is True
    assert result["track"] == {"number": 1, "name": "Test"}
    assert result["lane"] == {"number": 2, "name": "Edit"}
    assert result["clip"] == {"number": 1, "name": "First", "start": 0.0, "end": 4.0}
    # what Live shows afterwards, 1-based, not what was asked for
    after = {ln["name"]: [c["name"] for c in ln["clips"]] for ln in result["take_lanes_after"]}
    assert after == {"Keep": ["Keep"], "Edit": ["Middle", "Last"], "Empty": []}
    assert result["delete_sent"] == "Edit > Delete"
    assert result["clean"] is True


def test_deletes_requested_empty_lane():
    model, ui = setup()
    before_main = everything_but_the_target_lanes(model)
    result = delete_lane(model, ui, lane_no=3)
    assert result["ok"] is True, result.get("error")
    assert [n for n, _ in names(model)] == ["Keep", "Edit"]
    assert everything_but_the_target_lanes(model) == before_main
    assert result["lane"] == {"number": 3, "name": "Empty"}
    assert [ln["name"] for ln in result["take_lanes_after"]] == ["Keep", "Edit"]


@pytest.mark.parametrize("clip_no,gone", [(1, "First"), (2, "Middle"), (3, "Last")])
def test_deletes_requested_first_middle_and_last_clip(clip_no, gone):
    model, ui = setup()
    result = delete_clip(model, ui, lane_no=2, clip_no=clip_no)
    assert result["ok"] is True, result.get("error")
    left = [c["name"] for c in model.tracks[0]["lanes"][1]["clips"]]
    assert gone not in left and len(left) == 2
    assert ui.deleted[0]["name"] == gone


def test_deletes_requested_audio_clip_with_its_file():
    tracks = standard_tracks()
    tracks[0]["lanes"][1]["clips"].append(audio_clip("Rec", 24, 28, "/tmp/rec.wav"))
    model, ui = setup(tracks=tracks)
    result = delete_clip(model, ui, lane_no=2, clip_no=4)
    assert result["ok"] is True, result.get("error")
    assert result["clip"]["name"] == "Rec"
    assert [c["name"] for c in model.tracks[0]["lanes"][1]["clips"]] == ["First", "Middle", "Last"]


def test_deletes_requested_clip_when_the_ui_lists_lanes_in_reverse_order():
    model, ui = setup(reverse_lanes=True)
    result = delete_clip(model, ui, lane_no=2, clip_no=2)
    assert result["ok"] is True, result.get("error")
    assert result["lane_position"] == 1
    assert [c["name"] for c in model.tracks[0]["lanes"][1]["clips"]] == ["First", "Last"]
    result = delete_lane(model, ui, lane_no=3)
    assert result["ok"] is True and result["lane_position"] == 0


def test_a_track_can_be_addressed_by_number_and_by_name():
    model, ui = setup()
    clock = Clock()
    result = tl.delete_take_lane_clip(
        1, 2, 1, driver=ui, live=model, armed_reader=lambda: [], sleep=clock.sleep, clock=clock
    )
    assert result["ok"] is True
    model2, ui2 = setup()
    assert delete_clip(model2, ui2, track="test")["ok"] is True


def test_deletes_requested_clip_even_when_the_api_shows_the_deletion_late():
    model, ui = setup(lag=3)
    result = delete_clip(model, ui, lane_no=2, clip_no=1)
    assert result["ok"] is True, result.get("error")
    assert [c["name"] for c in result["take_lanes_after"][1]["clips"]] == ["Middle", "Last"]


# ── refusals: nothing is sent to the UI ──────────────────────────


@pytest.mark.parametrize(
    "call,args,why",
    [
        ("clip", dict(lane_no=9, clip_no=1), "lane 9 does not exist"),
        ("clip", dict(lane_no=2, clip_no=9), "clip 9 does not exist"),
        ("clip", dict(lane_no=3, clip_no=1), "has no clips"),
        ("lane", dict(lane_no=9), "lane 9 does not exist"),
        ("lane", dict(lane_no=1), "still has 1 clip(s)"),
        ("lane", dict(lane_no=2), "still has 3 clip(s)"),
    ],
)
def test_refused_nothing_sent(call, args, why):
    model, ui = setup()
    before = model.snapshot()
    result = (delete_clip if call == "clip" else delete_lane)(model, ui, **args)
    assert result["ok"] is False and result["refused"] is True
    assert why in result["error"]
    assert ui.calls == []  # not even a read of Live's UI
    assert model.tracks == before


@pytest.mark.parametrize("bad", [0, -1, 1.5, "2", None, True])
def test_refused_nothing_sent_for_a_bad_number(bad):
    model, ui = setup()
    with pytest.raises(ValueError):
        delete_clip(model, ui, lane_no=bad)
    with pytest.raises(ValueError):
        delete_clip(model, ui, clip_no=bad)
    with pytest.raises(ValueError):
        delete_lane(model, ui, lane_no=bad)
    assert ui.calls == []


def test_refused_nothing_sent_for_an_unknown_track():
    model, ui = setup()
    with pytest.raises(ValueError):
        delete_clip(model, ui, track="Nope")
    with pytest.raises(ValueError):
        delete_clip(model, ui, track=9)
    assert ui.calls == []


def test_refused_nothing_sent_for_two_clips_the_ui_cannot_tell_apart():
    tracks = standard_tracks()
    tracks[0]["lanes"][1]["clips"] = [midi_clip("Dup", 0, 4), midi_clip("Dup", 0, 4)]
    model, ui = setup(tracks=tracks)
    result = delete_clip(model, ui, lane_no=2, clip_no=1)
    assert result["refused"] is True and "cannot tell them apart" in result["error"]
    assert ui.calls == []


def test_refused_when_the_track_has_no_take_lanes():
    tracks = standard_tracks()
    tracks[0]["lanes"] = []
    model, ui = setup(tracks=tracks)
    result = delete_clip(model, ui)
    assert result["refused"] is True and "no take lanes" in result["error"]
    assert ui.calls == []


# ── the UI guard ─────────────────────────────────────────────────


@pytest.mark.parametrize(
    "state,why",
    [
        ({"key_map": True}, "Key Map mode"),
        ({"midi_map": True}, "MIDI Map mode"),
        ({"playing": True}, "Live is playing"),
        ({"recording": True}, "recording"),
    ],
)
def test_unsafe_ui_refuses_before_any_click(state, why):
    model, ui = setup(**state)
    before = model.snapshot()
    result = delete_clip(model, ui)
    assert result["ok"] is False and why in result["error"]
    assert ui.tl_ops() == []
    assert model.tracks == before


# ── the selection is proven before the delete ────────────────────


@pytest.mark.parametrize(
    "lands_on",
    [
        "main_clip",
        "other_lane",
        "other_clip",
        "time_range",
        "track",
        "two",
        "nothing",
        "unreadable",
    ],
)
def test_selection_proof_stops_the_delete_when_the_selection_is_wrong(lands_on):
    model, ui = setup(select_lands_on=lands_on, device_view=False)
    before = model.snapshot()
    result = delete_clip(model, ui, lane_no=2, clip_no=1)
    assert result["ok"] is False
    assert "the delete was NOT sent" in result["error"]
    assert ui.deleted == []
    assert "tl_delete" not in ui.tl_ops()
    assert model.tracks == before
    assert result["selection_cleared"] is not False


@pytest.mark.parametrize(
    "lands_on", ["main_clip", "other_lane", "time_range", "track", "nothing", "unreadable"]
)
def test_selection_proof_stops_the_lane_delete_when_the_selection_is_wrong(lands_on):
    model, ui = setup(select_lands_on=lands_on, device_view=False)
    before = model.snapshot()
    result = delete_lane(model, ui, lane_no=3)
    assert result["ok"] is False and "the delete was NOT sent" in result["error"]
    assert ui.deleted == [] and model.tracks == before


def test_selection_proof_names_what_is_wrong():
    model, ui = setup(select_lands_on="time_range", device_view=False)
    assert "12 Lanes" in delete_clip(model, ui)["error"]
    model, ui = setup(select_lands_on="main_clip", device_view=False)
    assert "not as the one clip 'First' of take lane 'Edit'" in delete_clip(model, ui)["error"]


def test_selection_proof_accepts_only_the_exact_title_and_span():
    target = {
        "kind": tl.CLIP,
        "lane_name": "Edit",
        "clip_name": "Middle",
        "start": 8.0,
        "end": 12.0,
    }
    track = {"number": 1, "name": "Test"}
    good = (
        "Timeline, 3 to 4, selected on Take Lane Edit in Test, Track 1 of 2, "
        "1 selected clip: Middle, Cursor at 4"
    )
    problems = lambda title, enabled=True: tl.selection_problems(
        title, target, track, (4, 4), enabled
    )  # noqa: E731
    assert problems(good) == []
    assert problems(good.replace(", Cursor at 4", "")) == []
    assert problems(None) and problems("")
    assert problems(good, enabled=False) == [
        "Edit > Delete is not enabled, so nothing deletable is selected"
    ]
    assert problems(good, enabled=None)
    assert problems(good.replace("3 to 4", "3 to 5"))  # wrong span
    assert problems(good.replace("3 to 4", "2 to 4"))
    assert problems(good.replace("Track 1 of 2", "Track 2 of 2"))  # wrong track number
    assert problems(good.replace("selected on Take", "selected on 12 Lanes, Take"))
    assert problems(good.replace("1 selected clip", "2 selected clips"))
    assert problems(good.replace("Middle", "Middle2"))
    assert problems(good + " extra")
    assert problems("x" + good)
    assert problems(good.replace("Take Lane Edit", "Take Lane Keep"))
    assert problems(good.replace("in Test", "in Other"))
    assert problems(
        "Timeline, 3, selected on Take Lane Edit in Test, Track 1 of 2"
    )  # a lane, not a clip
    lane_target = {"kind": tl.LANE, "lane_name": "Empty"}
    lane = "Timeline, 34, selected on Take Lane Empty in Test, Track 1 of 2"
    assert tl.selection_problems(lane, lane_target, track, (4, 4)) == []
    assert tl.selection_problems(lane + ", Selection at clip end X", lane_target, track, (4, 4))
    assert tl.selection_problems(lane.replace("Empty", "Edit"), lane_target, track, (4, 4))
    assert tl.selection_problems(good, lane_target, track, (4, 4))
    assert tl.selection_problems(lane.replace("Track 1", "Track 2"), lane_target, track, (4, 4))


def test_selection_proof_escapes_names_that_look_like_patterns():
    target = {
        "kind": tl.CLIP,
        "lane_name": "Take (1)",
        "clip_name": "a.b",
        "start": 0.0,
        "end": 4.0,
    }
    track = {"number": 1, "name": "T+"}
    title = (
        "Timeline, 1 to 2, selected on Take Lane Take (1) in T+, Track 1 of 1, "
        "1 selected clip: a.b, Cursor at 2"
    )
    assert tl.selection_problems(title, target, track, (4, 4), True) == []
    assert tl.selection_problems(title.replace("a.b", "aXb"), target, track, (4, 4), True)


def test_the_delete_is_sent_with_the_proven_title_and_the_lane_it_proved():
    model, ui = setup(device_view=False)
    result = delete_clip(model, ui, lane_no=2, clip_no=2)
    call = next(c for c in ui.calls if c["op"] == "tl_delete")
    assert call["expect_title"] == result["selection_read_back"]["title"]
    assert call["lane_name"] == "Edit" and call["lane_position"] == 1 and call["kind"] == tl.CLIP
    assert "1 selected clip: Middle" in call["expect_title"]


def test_a_selection_that_changes_between_proof_and_delete_is_not_deleted():
    model, ui = setup(device_view=False)
    original = ui.op_tl_selection

    def drifting(track_name, occurrence):
        reply = original(track_name, occurrence)
        ui.sel = {"kind": "main_clip", "name": "Main keep"}  # Live's selection moves after the read
        return reply

    ui.op_tl_selection = drifting
    before = model.snapshot()
    result = delete_clip(model, ui)
    assert result["ok"] is False and "selection changed before the delete" in result["error"]
    assert model.tracks == before


def test_lane_delete_selects_the_lane_header_and_deletes_with_its_title():
    model, ui = setup(device_view=False)
    result = delete_lane(model, ui, lane_no=3)
    assert result["ok"] is True
    assert "tl_select_lane" in ui.tl_ops() and "tl_click" not in ui.tl_ops()
    assert (
        result["selection_read_back"]["title"]
        == "Timeline, 34, selected on Take Lane Empty in Test, Track 1 of 2"
    )


# ── where the clip is clicked ────────────────────────────────────


def test_the_click_lands_on_the_clips_header_strip_inside_the_editor():
    model, ui = setup(device_view=False)
    result = delete_clip(model, ui, lane_no=2, clip_no=2)
    assert result["ok"] is True
    ((x, y),) = ui.clicks_at
    row = ui._row(1)
    assert row["y"] < y < row["y"] + 14  # the header strip of the Edit lane
    assert 8 * 4.69 + 419 < x < 12 * 4.69 + 419  # within the clip's span
    frame = ui._frame()
    assert frame["x"] < x < frame["x"] + frame["w"] and frame["y"] < y < frame["y"] + frame["h"]


def test_the_device_view_is_hidden_when_the_editor_is_too_short_and_shown_again():
    model, ui = setup(device_view=True)
    result = delete_clip(model, ui)
    assert result["ok"] is True
    assert ui.device_view is True
    assert result["view"]["restored"] is True
    ops = [c["op"] for c in ui.calls if c["op"] == "tl_view"]
    assert ops == ["tl_view", "tl_view"]
    assert [c["device"] for c in ui.calls if c["op"] == "tl_view"] == [False, True]


def test_the_device_view_is_left_alone_when_it_was_already_hidden():
    model, ui = setup(device_view=False)
    assert delete_clip(model, ui)["ok"] is True
    assert [c for c in ui.calls if c["op"] == "tl_view"] == []


@pytest.mark.parametrize("direction", [1, -1])
def test_the_lanes_are_scrolled_into_view_and_scrolled_back_whichever_way_a_line_moves_them(
    direction,
):
    model, ui = setup(
        device_view=False, scroll=4 * direction, scroll_dir=direction, lanes_shown=True
    )
    first_y, anchor = ui._row(0)["y"], ui.op_tl_state("Test", 0)["track_row"]["y"]
    assert first_y < ui._frame()["y"]  # the Keep lane starts above the editor
    assert ui._row(1)["y"] < ui._frame()["y"]  # and so does the Edit lane
    result = delete_clip(model, ui, lane_no=2, clip_no=1)
    assert result["ok"] is True, result.get("error")
    assert any(c["op"] == "tl_scroll" for c in ui.calls)
    assert ui.scroll == 4 * direction and ui._row(0)["y"] == first_y  # back where it was found
    assert ui.op_tl_state("Test", 0)["track_row"]["y"] == anchor
    assert result["view"]["restored"] is True


def test_a_scroll_that_overshoots_is_corrected_from_what_the_last_step_measured():
    model, ui = setup(device_view=False, scroll=4, lanes_shown=True)
    original = ui.op_tl_scroll

    def coarse(track_name, occurrence, lines, row=None):  # every line moves three times as far
        return original(track_name, occurrence, lines * 3)

    ui.op_tl_scroll = coarse
    result = delete_clip(model, ui, lane_no=2, clip_no=1)
    assert result["ok"] is True, result.get("error")
    assert ui.scroll == 4


def test_a_view_at_the_end_of_its_scroll_range_is_scrolled_the_other_way():
    # the rows are above the editor and the first line (the wrong way for this fake) cannot move at all
    model, ui = setup(device_view=False, scroll=4, lanes_shown=True, scroll_range=(0, 4))
    result = delete_clip(model, ui, lane_no=2, clip_no=1)
    assert result["ok"] is True, result.get("error")
    assert ui.scroll == 4


def test_a_scroll_position_within_one_wheel_line_of_the_original_counts_as_restored():
    model, ui = setup(device_view=False, scroll=4, lanes_shown=True)
    original = ui.op_tl_scroll

    def stiff(track_name, occurrence, lines, row=None):  # the way back stops one line short
        return original(track_name, occurrence, lines + 1 if ui.deleted and lines > 0 else lines)

    ui.op_tl_scroll = stiff
    result = delete_clip(model, ui, lane_no=2, clip_no=1)
    assert result["ok"] is True, result.get("error")
    assert abs(result["view"]["scroll_offset_pt"]) <= 26.0


def test_a_lane_that_cannot_be_scrolled_into_view_stops_the_call():
    model, ui = setup(device_view=False, scroll=4, lanes_shown=True)
    ui.op_tl_scroll = lambda track_name, occurrence, lines, row=None: {
        "ok": True,
        "row": ui._track_row(track_name),
    }
    result = delete_clip(model, ui, lane_no=2, clip_no=1)
    assert result["ok"] is False and "does not scroll" in result["error"]
    assert ui.clicks_at == [] and ui.deleted == []


def test_a_lane_that_keeps_moving_but_never_arrives_stops_the_call():
    model, ui = setup(device_view=False, scroll=4, lanes_shown=True)
    original = ui.op_tl_scroll
    calls = []

    def wobble(track_name, occurrence, lines, row=None):  # moves, but away from the lane every time
        calls.append(lines)
        return original(track_name, occurrence, abs(lines))

    ui.op_tl_scroll = wobble
    result = delete_clip(model, ui, lane_no=2, clip_no=1)
    assert result["ok"] is False and len(calls) >= tl.MAX_SCROLL_STEPS
    assert ui.clicks_at == [] and ui.deleted == []


def test_a_scroll_that_is_not_undone_fails_the_call():
    model, ui = setup(device_view=False, scroll=8, lanes_shown=True)
    original = ui.op_tl_scroll
    state = {"moves": 0}

    def forget_the_way_back(track_name, occurrence, lines, row=None):
        state["moves"] += 1
        return original(track_name, occurrence, 0 if ui.deleted else lines)

    ui.op_tl_scroll = forget_the_way_back
    result = delete_clip(model, ui, lane_no=2, clip_no=1)
    assert result["ok"] is False and result["view"]["restored"] is False
    assert "not scrolled as it was" in result["error"]


def test_beat_scale_comes_from_the_loop_brace_without_touching_the_loop():
    markers = {"start": {"x": 419.0}, "end": {"x": 454.0}}
    x0, per_beat = tl.beat_scale(markers, {"start": 0.0, "length": 10.0})
    assert x0 == 419.0 and per_beat == pytest.approx(4.7)
    x0, per_beat = tl.beat_scale(
        {"start": {"x": 888.0}, "end": {"x": 923.0}}, {"start": 100.0, "length": 10.0}
    )
    assert x0 == pytest.approx(888 - 100 * 4.7) and per_beat == pytest.approx(4.7)
    for bad in ({}, {"start": {"x": 1.0}}, {"end": {"x": 1.0}}):
        with pytest.raises(tl.TakeLaneDeleteError, match="loop brace"):
            tl.beat_scale(bad, {"start": 0.0, "length": 10.0})
    with pytest.raises(tl.TakeLaneDeleteError, match="loop brace"):
        tl.beat_scale(markers, {"start": 0.0, "length": 0.0})
    with pytest.raises(tl.TakeLaneDeleteError, match="scale"):
        tl.beat_scale({"start": {"x": 500.0}, "end": {"x": 400.0}}, {"start": 0.0, "length": 10.0})


def test_the_loop_is_never_changed_by_a_delete():
    model, ui = setup(device_view=False)
    delete_clip(model, ui)
    assert not any(name in ("set_arrangement_loop", "set_song_time") for name, _ in model.calls)


def test_click_candidates_refuse_a_clip_too_narrow_or_off_screen():
    frame = {"x": 419.0, "y": 172.0, "w": 702.0, "h": 308.0}
    row = {"y": 255.0, "h": 63.0}
    markers = {"start": {"x": 419.0}, "end": {"x": 419.0 + 480 * 4.69 - 12}}
    loop = {"start": 0.0, "length": 480.0}
    points = tl.click_candidates(frame, row, markers, loop, 8.0, 12.0)
    assert len(points) == 3 and points[0] == (466, 263)
    with pytest.raises(tl.TakeLaneDeleteError, match="too narrow"):
        tl.click_candidates(frame, row, markers, loop, 8.0, 8.5)
    with pytest.raises(tl.TakeLaneDeleteError, match="not inside the visible"):
        tl.click_candidates(frame, row, markers, loop, 300.0, 304.0)
    with pytest.raises(tl.TakeLaneDeleteError, match="not inside the visible"):
        tl.click_candidates(frame, {"y": 100.0, "h": 63.0}, markers, loop, 8.0, 12.0)


def test_a_click_that_lands_beside_the_clip_is_retried_nearer_and_checked_each_time():
    model, ui = setup(
        device_view=False, click_offset=-12.0
    )  # the real click lands 8 pt left of the point
    result = delete_clip(model, ui, lane_no=2, clip_no=2)
    assert result["ok"] is True
    assert len(ui.clicks_at) >= 2  # the first points missed, a later one hit
    assert [c for c in ui.deleted][0]["name"] == "Middle"


def test_a_clip_that_cannot_be_hit_stops_the_call_with_nothing_deleted():
    model, ui = setup(device_view=False, click_offset=-300.0)
    before = model.snapshot()
    result = delete_clip(model, ui, lane_no=2, clip_no=2)
    assert result["ok"] is False and "the delete was NOT sent" in result["error"]
    assert model.tracks == before and ui.deleted == []


def test_missing_loop_markers_stop_the_call_before_any_click():
    model, ui = setup(device_view=False, markers_missing=True)
    result = delete_clip(model, ui)
    assert result["ok"] is False and "loop brace" in result["error"]
    assert ui.clicks_at == [] and ui.deleted == []


# ── a wrong deletion is undone ───────────────────────────────────


@pytest.mark.parametrize("does", ["also_main", "wrong_clip", "two_clips"])
def test_wrong_deletion_undone_with_lives_undo_and_the_call_fails(does):
    model, ui = setup(delete_does=does, device_view=False)
    before = model.snapshot()
    result = delete_clip(model, ui, lane_no=2, clip_no=2)
    assert result["ok"] is False
    assert result["undo"]["restored"] is True and ui.undos == 1
    assert result["undo"]["menu_item"] == "Undo Delete Clip(s)"
    assert model.tracks == before  # everything is as before
    assert "was undone and the Set is as before" in result["error"]
    assert "did not change only the requested clip" in result["error"]


def test_wrong_deletion_undone_names_the_main_lane_loss():
    model, ui = setup(delete_does="also_main", device_view=False)
    result = delete_clip(model, ui)
    assert result["main_lane_unchanged"] is False
    assert "the main lane of track 1 ('Test') changed" in result["error"]
    assert "Main keep" in result["error"]


def test_wrong_deletion_whose_undo_fails_says_so_and_never_reports_ok():
    model, ui = setup(delete_does="also_main", undo_works=False, device_view=False)
    result = delete_clip(model, ui)
    assert result["ok"] is False
    assert result["undo"]["restored"] is False
    assert "UNDO FAILED" in result["error"]
    assert model.tracks[0]["main"] == []


def test_wrong_deletion_with_an_undo_item_that_is_not_a_delete_presses_nothing():
    model, ui = setup(delete_does="also_main", undo_menu="Undo Move Clip", device_view=False)
    result = delete_clip(model, ui)
    assert result["ok"] is False and result["undo"]["restored"] is False
    assert ui.undos == 0
    assert "not an undo of a Delete" in result["undo"]["error"]


def test_a_delete_that_changed_nothing_is_not_undone():
    model, ui = setup(delete_does="nothing", device_view=False)
    model.undo_stack.append(model.snapshot())  # an earlier edit that Undo would revert
    result = delete_clip(model, ui)
    assert result["ok"] is False
    assert "did not delete anything" in result["error"]
    assert ui.undos == 0 and "undo" not in result


# ── the main lane is compared in full ────────────────────────────


@pytest.mark.parametrize(
    "mutate",
    [
        lambda t: t[0]["main"][0].__setitem__("name", "Renamed"),
        lambda t: t[0]["main"][0].__setitem__("end_time", 5.0),
        lambda t: t[0]["main"][0].__setitem__("looping", True),
        lambda t: t[0]["main"][0].__setitem__("loop_end", 9.0),
        lambda t: t[0]["main"][0]["notes"].append(
            {"pitch": 61, "start_time": 1.0, "duration": 1.0}
        ),
        lambda t: t[0]["main"][0]["notes"][0].__setitem__("pitch", 62),
        lambda t: t[0]["main"].append(midi_clip("Extra", 20, 24)),
        lambda t: t[1]["main"].clear(),
        lambda t: t[1]["lanes"][0]["clips"].clear(),
        lambda t: t[1]["lanes"].append(lane("New lane")),
        lambda t: t[1].__setitem__("name", "Renamed track"),
    ],
)
def test_main_lane_mismatch_fails_the_call_and_is_undone(mutate):
    """Anything that differs besides the one item (other tracks included) fails the call."""
    model, ui = setup()
    original = ui.op_tl_delete

    def delete_and_also_change(**kw):
        reply = original(**kw)
        mutate(model.tracks)
        return reply

    ui.op_tl_delete = delete_and_also_change
    before = model.snapshot()
    result = delete_clip(model, ui, lane_no=2, clip_no=1)
    assert result["ok"] is False
    assert result["error"]
    assert result["undo"]["attempted"] is True and result["undo"]["restored"] is True
    assert model.tracks == before


def test_main_lane_mismatch_reports_each_flag():
    model, ui = setup()
    original = ui.op_tl_delete

    def delete_and_hurt_bystander(**kw):
        reply = original(**kw)
        model.tracks[1]["main"].clear()
        return reply

    ui.op_tl_delete = delete_and_hurt_bystander
    result = delete_clip(model, ui)
    assert result["ok"] is False
    assert result["main_lane_unchanged"] is False
    assert "the main lane of track 2 ('Bystander') changed" in result["error"]


def test_main_lane_mismatch_in_a_notes_read_fails_even_when_clip_fields_agree():
    before = {
        0: {
            "name": "T",
            "main": [{"name": "a", "start_time": 0, "end_time": 4, "notes": [1]}],
            "lanes": [],
        }
    }
    after = {
        0: {
            "name": "T",
            "main": [{"name": "a", "start_time": 0, "end_time": 4, "notes": [1, 2]}],
            "lanes": [],
        }
    }
    verdict = tl.compare_sets(before, after, 0, [])
    assert verdict["main_lanes_equal"] is False and verdict["lanes_as_expected"] is True


def test_compare_sets_flags_a_track_that_vanished_or_appeared():
    base = {0: {"name": "A", "main": [], "lanes": []}, 1: {"name": "B", "main": [], "lanes": []}}
    verdict = tl.compare_sets(base, {0: base[0]}, 0, [])
    assert verdict["main_lanes_equal"] is False
    assert "the Set's tracks changed" in verdict["problems"][0]


def test_unreadable_take_lanes_are_not_taken_for_empty():
    class Live(FakeSet):
        def send_command(self, name, params=None):
            if name == "get_take_lanes":
                raise RuntimeError("no take lanes here")
            return super().send_command(name, params)

    state = tl.read_set(Live())
    assert state[0]["lanes"] == {"unreadable": "no take lanes here"}
    with pytest.raises(tl.Refused, match="could not be read"):
        tl.check_request(state[0]["lanes"], tl.LANE, 0, None)


def test_an_error_after_the_delete_was_sent_is_reported_with_the_view_put_back():
    model, ui = setup(lanes_shown=False)

    class Failing(FakeSet):
        def send_command(self, name, params=None):
            if name == "get_arrangement_info" and ui.deleted:
                raise ConnectionError("socket dropped")
            return super().send_command(name, params)

    failing = Failing()
    ui = FakeTakeLaneUI(failing, lanes_shown=False)
    result = delete_clip(failing, ui)
    assert result["ok"] is False
    assert "socket dropped" in result["error"] and "already been sent" in result["error"]
    assert ui.lanes_shown is False and ui.sel["kind"] != "clip"


# ── the view is put back ─────────────────────────────────────────


def test_view_restored_after_a_successful_delete():
    model, ui = setup(lanes_shown=False)
    result = delete_clip(model, ui)
    assert result["ok"] is True
    assert ui.lanes_shown is False
    assert result["view"]["restored"] is True
    assert result["view"]["after"] == {"lanes_shown": False, "device_view": True}
    assert ui.sel == {
        "kind": "track",
        "track": "Bystander",
    }  # the track selected when the call began
    assert result["item_selection"]["cleared"] is True
    assert result["item_selection"]["track_restored"] is True
    assert result["focus"]["restored"] is True


def test_view_restored_when_lanes_were_already_showing_is_left_alone():
    model, ui = setup(lanes_shown=True)
    result = delete_clip(model, ui)
    assert result["ok"] is True and ui.lanes_shown is True
    assert [c["op"] for c in ui.calls if c["op"] == "tl_show"] == []


def test_view_restored_after_a_refused_selection():
    model, ui = setup(lanes_shown=False, select_lands_on="main_clip")
    result = delete_clip(model, ui)
    assert result["ok"] is False
    assert ui.lanes_shown is False and result["view"]["restored"] is True


def test_view_restored_after_a_wrong_deletion_was_undone():
    model, ui = setup(lanes_shown=False, delete_does="also_main")
    result = delete_clip(model, ui)
    assert result["ok"] is False and ui.lanes_shown is False


def test_view_not_restored_fails_the_call_even_when_the_deletion_was_right():
    model, ui = setup(lanes_shown=False, restore_fails=True)
    result = delete_clip(model, ui)
    assert result["ok"] is False
    assert result["clean"] is False and result["view"]["restored"] is False
    assert "Live was not left as it was found" in result["error"] or "view" in result["error"]
    assert [c["name"] for c in model.tracks[0]["lanes"][1]["clips"]] == ["Middle", "Last"]


def test_view_restored_when_lanes_cannot_be_shown():
    model, ui = setup(lanes_shown=False, show_fails=True)
    result = delete_clip(model, ui)
    assert result["ok"] is False and "Show/Hide Take Lanes" in result["error"]
    assert ui.deleted == [] and "tl_select_clip" not in ui.tl_ops()


def test_selection_not_cleared_fails_the_call():
    model, ui = setup(select_lands_on="main_clip", deselect_fails=True)
    result = delete_clip(model, ui)
    assert result["ok"] is False
    assert result["item_selection"]["cleared"] is False


def test_focus_is_put_back_on_the_view_it_was_found_on():
    model, ui = setup(focus_group="Session")
    result = delete_clip(model, ui)
    assert result["ok"] is True
    assert result["focus"] == {"before": "session", "after": "session", "restored": True} or (
        result["focus"]["restored"] is True
    )
    assert ui.focus_group == "Session"


def test_the_time_selection_is_left_cleared_and_the_transport_stopped():
    model, ui = setup()
    result = delete_clip(model, ui)
    assert result["selection_cleared"] is True and result["transport_unchanged"] is True
    assert ui.playing is False and ui.selection is False


def test_a_time_selection_left_behind_is_cleared():
    model, ui = setup(selection=True)
    result = delete_clip(model, ui)
    assert result["ok"] is True and ui.selection is False


# ── the selection is put back where it was found ────────────────


def test_a_selection_found_on_a_lane_is_put_back_on_that_lane():
    model, ui = setup(device_view=False, selected_lane="Keep")
    result = delete_clip(model, ui, lane_no=2, clip_no=1)
    assert result["ok"] is True
    assert result["item_selection"]["track_restored"] is True
    assert ui.sel["kind"] == "lane" and ui.sel["lane"] == "Keep"
    assert ui.sel.get("in", "Test") == "Test"
    assert "tl_select_lane" in ui.tl_ops()


def test_a_selection_found_on_the_lane_the_call_deleted_is_put_back_on_its_track():
    model, ui = setup(device_view=False, selected_lane="Empty")
    result = delete_lane(model, ui, lane_no=3)
    assert result["ok"] is True
    assert result["item_selection"]["restored_as"] == "track"
    assert ui.sel == {"kind": "track", "track": "Test"}
    assert result["clean"] is True


def test_the_blank_selection_a_lane_delete_leaves_is_replaced_by_the_original_selection():
    model, ui = setup(device_view=False)
    result = delete_lane(model, ui, lane_no=3)
    assert result["ok"] is True
    assert ui.sel == {"kind": "track", "track": "Bystander"}
    assert result["item_selection"]["track_restored"] is True


def test_a_selection_that_cannot_be_put_back_fails_the_call():
    model, ui = setup(device_view=False, selection_restore_fails=True)
    result = delete_clip(model, ui)
    assert result["ok"] is False and result["clean"] is False
    assert result["item_selection"]["track_restored"] is False
    assert "was on 'Bystander, Track 2 of 2'" in result["error"]


def test_a_selection_found_on_many_lanes_is_reported_not_restored():
    text = "selected on 12 Lanes, 1 selected clip: X, Cursor at 2, Take Lane Edit in Test, Track 1 of 2"
    model, ui = setup(device_view=False, selected_text=text)
    result = delete_clip(model, ui)
    assert result["clean"] is False and result["ok"] is False
    assert "could not be put back" in result["error"]


def test_a_selection_the_title_does_not_place_is_left_for_the_time_selection_step():
    model, ui = setup(device_view=False, selected_text="selected nowhere")
    result = delete_clip(model, ui)
    assert result["ok"] is True and result["item_selection"]["before"] is None


# ── lane order in the UI ─────────────────────────────────────────


def test_ui_lane_position_follows_the_names_in_either_order():
    assert tl.ui_lane_position(["A", "B", "C"], ["A", "B", "C"], 1) == 1
    assert tl.ui_lane_position(["A", "B", "C"], ["C", "B", "A"], 0) == 2
    assert tl.ui_lane_position(["A"], ["A"], 0) == 0


@pytest.mark.parametrize(
    "api,ui",
    [
        (["A", "A"], ["A", "A"]),
        (["A", "B", "A"], ["A", "B", "A"]),
        (["A", "B"], ["A"]),
        (["A", "B", "C"], ["B", "A", "C"]),
    ],
)
def test_ui_lane_position_refuses_what_the_names_do_not_settle(api, ui):
    with pytest.raises(tl.TakeLaneDeleteError):
        tl.ui_lane_position(api, ui, 0)


def test_ui_lanes_that_disagree_with_the_api_stop_the_call_before_selecting():
    model, ui = setup()
    ui.op_tl_state = lambda track_name, occurrence: {
        "ok": True,
        "track_found": True,
        "lanes_shown": True,
        "lane_names": ["Keep", "Other", "Empty"],
    }
    result = delete_clip(model, ui)
    assert result["ok"] is False and "Live's UI shows the take lanes" in result["error"]
    assert "tl_select_clip" not in ui.tl_ops()


def test_a_missing_track_header_stops_the_call():
    model, ui = setup()
    ui.op_tl_state = lambda track_name, occurrence: {"ok": True, "track_found": False}
    result = delete_clip(model, ui)
    assert result["ok"] is False and "no track header" in result["error"]


# ── the tools ────────────────────────────────────────────────────


def test_tools_registered_with_one_based_numbers_and_a_json_reply(monkeypatch):
    import subprocess
    from pathlib import Path

    from MCP_Server.tools import take_lanes

    proc = subprocess.run(
        [
            sys.executable,
            "-c",
            """
import asyncio, json
from MCP_Server.app import mcp
import MCP_Server.tools
tools = {t.name: t.description for t in asyncio.run(mcp.list_tools())}
print(json.dumps(tools))
""",
        ],
        cwd=Path(__file__).resolve().parents[2],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert proc.returncode == 0, proc.stderr
    tools = json.loads(proc.stdout.strip().splitlines()[-1])
    assert {"list_take_lanes", "delete_take_lane_clip", "delete_take_lane"} <= set(tools)
    for name in ("delete_take_lane_clip", "delete_take_lane"):
        assert "1-based" in tools[name]
        assert "Undo" in tools[name]
        assert "main lane" in tools[name]
    seen = {}
    monkeypatch.setattr(
        take_lanes.live_take_lane_delete,
        "delete_take_lane_clip",
        lambda track, lane, clip, armed_reader=None: (
            seen.update(clip=(track, lane, clip)) or {"ok": True}
        ),
    )
    monkeypatch.setattr(
        take_lanes.live_take_lane_delete,
        "delete_take_lane",
        lambda track, lane, armed_reader=None: seen.update(lane=(track, lane)) or {"ok": True},
    )
    assert json.loads(take_lanes.delete_take_lane_clip(None, "Test", 2, 3)) == {"ok": True}
    assert json.loads(take_lanes.delete_take_lane(None, 1, 3)) == {"ok": True}
    assert seen == {"clip": ("Test", 2, 3), "lane": (1, 3)}


def test_tools_reply_is_a_json_object_when_the_call_raises(monkeypatch):
    from MCP_Server.tools import take_lanes

    def boom(*a, **k):
        raise ValueError("lane must be a 1-based integer (got 0)")

    monkeypatch.setattr(take_lanes.live_take_lane_delete, "delete_take_lane", boom)
    reply = json.loads(take_lanes.delete_take_lane(None, 1, 0))
    assert reply["ok"] is False and "1-based" in reply["error"]
    assert "deleting a take lane" in reply["error"]


def test_the_armed_tracks_reader_is_handed_to_the_guard(monkeypatch):
    from MCP_Server.tools import take_lanes

    got = {}
    monkeypatch.setattr(
        take_lanes.live_take_lane_delete,
        "delete_take_lane",
        lambda track, lane, armed_reader=None: got.update(reader=armed_reader) or {"ok": True},
    )
    take_lanes.delete_take_lane(None, 1, 1)
    assert got["reader"] is take_lanes.armed_tracks_reader


# ── the script ───────────────────────────────────────────────────


def test_build_script_refuses_a_base_script_without_one_dispatch(monkeypatch):
    monkeypatch.setattr(tl.live_export, "JXA_DRIVER", "var x = 1;")
    with pytest.raises(tl.TakeLaneDeleteError, match="exactly once"):
        tl.build_script()


def test_the_driver_runs_the_built_script_instead_of_the_base_script(monkeypatch):
    seen = {}

    def fake_run(argv, **kwargs):
        seen["argv"] = argv

        class Done:
            returncode = 0
            stdout = '{"ok": true}'
            stderr = ""

        return Done()

    monkeypatch.setattr(tl.subprocess, "run", fake_run)
    driver = tl.default_driver()
    reply = driver.call("ui_state")
    assert reply["ok"] is True
    argv = seen["argv"]
    assert argv[0] == "osascript" and tl.live_export.JXA_DRIVER not in argv
    assert argv[argv.index("-e") + 1] == tl.build_script()
    assert json.loads(argv[-1])["op"] == "ui_state"


# ── edges ────────────────────────────────────────────────────────


def test_two_lanes_or_clips_with_the_same_name_are_refused_before_the_ui():
    tracks = standard_tracks()
    tracks[0]["lanes"][2]["name"] = "Keep"
    model, ui = setup(tracks=tracks, old_script=True)
    result = delete_clip(model, ui, lane_no=1, clip_no=1)
    assert result["refused"] is True and "2 take lanes are named 'Keep'" in result["error"]
    assert ui.calls == []
    tracks = standard_tracks()
    tracks[0]["lanes"][1]["clips"] = [
        midi_clip("First", 0.0, 4.0),
        midi_clip("First", tl.SPAN_TOLERANCE, 4.0 + tl.SPAN_TOLERANCE),
    ]
    model, ui = setup(tracks=tracks)
    result = delete_clip(model, ui, lane_no=2, clip_no=1)
    assert result["refused"] is True and "2 clips named 'First'" in result["error"]
    assert "sit at nearly the same place" in result["error"]
    assert ui.calls == []


def test_two_same_named_clips_at_different_places_can_be_deleted_and_told_apart():
    tracks = standard_tracks()
    tracks[0]["lanes"][1]["clips"][1]["name"] = "First"
    model, ui = setup(tracks=tracks, device_view=False)
    result = delete_clip(model, ui, lane_no=2, clip_no=2)
    assert result["ok"] is True, result.get("error")
    assert [(c["name"], c["start_time"], c["end_time"]) for c in model.tracks[0]["lanes"][1]["clips"]] == [
        ("First", 0.0, 4.0),
        ("Last", 16.0, 20.0),
    ]
    tracks = standard_tracks()
    tracks[0]["lanes"][1]["clips"][1]["name"] = "First"
    model, ui = setup(tracks=tracks, device_view=False, select_lands_on="other_clip")
    before = model.snapshot()
    result = delete_clip(model, ui, lane_no=2, clip_no=1)
    assert result["ok"] is False and "the delete was NOT sent" in result["error"]
    assert ui.deleted == [] and model.tracks == before


def test_deletes_an_unquantized_clip_whose_span_is_off_the_sixteenth_grid():
    tracks = standard_tracks()
    tracks[0]["lanes"][1]["clips"][0] = midi_clip("Unquantized", 0.0, 3.85)
    model, ui = setup(tracks=tracks, device_view=False)
    result = delete_clip(model, ui, lane_no=2, clip_no=1)
    assert result["ok"] is True, result.get("error")
    assert [c["name"] for c in model.tracks[0]["lanes"][1]["clips"]] == ["Middle", "Last"]


def test_a_track_with_no_arrangement_lanes_is_refused():
    class Groupish(FakeSet):
        def send_command(self, name, params=None):
            out = super().send_command(name, params)
            if name == "get_arrangement_info" and params["track_index"] == -1:
                out["tracks"] = [r for r in out["tracks"] if r["index"] != 0]
            return out

    model = Groupish()
    ui = FakeTakeLaneUI(model)
    result = delete_clip(model, ui)
    assert result["refused"] is True and "no arrangement lanes" in result["error"]


def test_small_helpers_cope_with_missing_data():
    assert tl.lane_view(None) == []
    assert tl._describe_main_change(None, []) == "it could not be read"
    assert tl._listing_reply(None) is None
    class Empty(FakeSet):
        def send_command(self, name, params=None):
            out = super().send_command(name, params)
            if name == "get_arrangement_info" and params["track_index"] == 0:
                out["tracks"] = []
            return out
    assert tl.read_track(Empty(), 0) == {"name": None, "main": None, "lanes": None}


def test_a_title_the_time_parser_cannot_read_is_a_problem_not_a_crash():
    target = {"kind": tl.CLIP, "lane_name": "Edit", "clip_name": "M", "start": 0.0, "end": 4.0}
    track = {"number": 1, "name": "T"}
    title = "Timeline, 1 to 2, selected on Take Lane Edit in T, Track 1 of 1, 1 selected clip: M"
    assert tl.selection_problems(title, target, track, (4, 4), True) == []

    def boom(*a, **k):
        raise tl.live_time_edit.TimeEditError("not a title")

    original = tl.live_time_edit.parse_timeline
    tl.live_time_edit.parse_timeline = boom
    try:
        assert tl.selection_problems(title, target, track, (4, 4), True) == ["not a title"]
    finally:
        tl.live_time_edit.parse_timeline = original


def test_the_selection_settles_when_the_set_keeps_changing_for_a_moment():
    model, ui = setup(device_view=False, lag=1)
    reads = {"n": 0}
    original = model.send_command

    def flicker(name, params=None):
        out = original(name, params)
        if name == "get_arrangement_info" and ui.deleted:
            reads["n"] += 1
            if reads["n"] in (2, 3):
                out = dict(out, tracks=[dict(r, arrangement_clips=list(r["arrangement_clips"])) for r in out["tracks"]])
                out["tracks"][0]["name"] = f"flicker{reads['n']}"
        return out

    model.send_command = flicker
    result = delete_clip(model, ui)
    assert result["ok"] is True or "renamed" in result["error"]


def test_keyboard_focus_that_cannot_be_put_back_fails_the_call():
    model, ui = setup(device_view=False, focus_group="Mixer")
    result = delete_clip(model, ui)
    assert result["ok"] is False and result["focus"]["restored"] is False
    assert "only the Arrangement and Session views can be put back" in result["error"]


def test_a_failing_focus_read_fails_the_call():
    model, ui = setup(device_view=False)
    calls = {"n": 0}
    original = ui.op_ui_state

    def flaky():
        calls["n"] += 1
        if calls["n"] >= 2:
            raise RuntimeError("accessibility died")
        return original()

    ui.op_ui_state = flaky
    result = delete_clip(model, ui)
    assert result["ok"] is False and "accessibility died" in result["error"]
    assert result["transport_unchanged"] is None and result["clean"] is False


def test_a_transport_that_started_playing_fails_the_call():
    model, ui = setup(device_view=False)
    original = ui.op_tl_delete

    def delete_and_play(**kw):
        reply = original(**kw)
        ui.playing = True
        return reply

    ui.op_tl_delete = delete_and_play
    result = delete_clip(model, ui)
    assert result["ok"] is False and result["transport_unchanged"] is False


def test_lanes_that_would_not_show_stop_the_call():
    model, ui = setup(lanes_shown=False)
    ui.op_tl_show = lambda track_name, occurrence, on: {"ok": True}
    result = delete_clip(model, ui)
    assert result["ok"] is False and "would not show" in result["error"]


def test_the_default_live_is_the_servers_connection(monkeypatch):
    from MCP_Server import connection

    sentinel = object()
    monkeypatch.setattr(connection, "get_ableton_connection", lambda: sentinel)
    assert tl._default_live() is sentinel


def test_deleting_the_last_lane_of_a_track_leaves_no_lane_view_to_put_back():
    tracks = standard_tracks()
    tracks[0]["lanes"] = [lane("Only")]
    model, ui = setup(tracks=tracks, device_view=False)
    result = delete_lane(model, ui, lane_no=1)
    assert result["ok"] is True, result.get("error")
    assert model.tracks[0]["lanes"] == []
    assert result["take_lanes_after"] == []
    assert "no take lanes left" in result["view"]["lanes_view"]
    assert result["clean"] is True


def test_the_strip_under_the_pinned_main_track_is_not_usable():
    ui = {"frame": {"x": 0, "y": 172.0, "w": 700, "h": 61.0}, "main_row": {"y": 212.0}}
    assert tl._usable_frame(ui)["h"] == 40.0
    assert tl._usable_frame({"frame": ui["frame"]}) == ui["frame"]
    assert tl._usable_frame({}) is None
    assert tl._usable_frame({"frame": ui["frame"], "main_row": {"y": 500.0}}) == ui["frame"]


def test_a_lane_row_under_the_main_track_is_scrolled_clear_of_it():
    model, ui = setup(device_view=True, lanes_shown=True)
    ui.scroll = 3  # the Empty lane is then centred in the strip the Main track covers
    result = delete_lane(model, ui, lane_no=3)
    assert result["ok"] is True, result.get("error")


def test_a_title_whose_range_carries_live_plus_marks_for_off_grid_ends_is_accepted():
    # observed on Live 12.4.16: a clip from 8 to 11.85 beats is described "3 to 3.4.4+"
    target = {"kind": tl.CLIP, "lane_name": "Off", "clip_name": "Odd", "start": 8.0, "end": 11.85}
    track = {"number": 7, "name": "TL foff"}
    title = (
        "Timeline, 3 to 3.4.4+, selected on Take Lane Off in TL foff, Track 7 of 9, "
        "1 selected clip: Odd, Cursor at 3.4.4+"
    )
    assert tl.selection_problems(title, target, track, (4, 4), True) == []
    start_off = dict(target, start=16.1, end=20.1)
    title2 = title.replace("3 to 3.4.4+", "5.1.1+ to 6.1.1+").replace("Cursor at 3.4.4+", "Cursor at 6.1.1+")
    assert tl.selection_problems(title2, start_off, track, (4, 4), True) == []
    # a span too far from the clip's is still refused, plus mark or not
    assert tl.selection_problems(title.replace("3.4.4+", "5.1.1+"), target, track, (4, 4), True)
    # the lane form reads a "+" too, and a name that ends in "+" is not mangled
    lane_target = {"kind": tl.LANE, "lane_name": "Empty"}
    lane = "Timeline, 5.2.1+, selected on Take Lane Empty in TL foff, Track 7 of 9"
    assert tl.selection_problems(lane, lane_target, track, (4, 4)) == []
    plus_name = {"kind": tl.CLIP, "lane_name": "L+", "clip_name": "C+", "start": 0.0, "end": 4.0}
    title3 = "Timeline, 1 to 2, selected on Take Lane L+ in T+, Track 1 of 1, 1 selected clip: C+"
    assert tl.selection_problems(title3, plus_name, {"number": 1, "name": "T+"}, (4, 4), True) == []


def test_without_plus_only_touches_the_leading_range():
    assert tl._without_plus("Timeline, 3 to 3.4.4+, selected on X+") == "Timeline, 3 to 3.4.4, selected on X+"
    assert tl._without_plus("Timeline, 5.1.1+ to 6.1.1+, a") == "Timeline, 5.1.1 to 6.1.1, a"
    assert tl._without_plus("Timeline, 3.4.4+, a") == "Timeline, 3.4.4, a"
    assert tl._without_plus("selected on C+") == "selected on C+"
