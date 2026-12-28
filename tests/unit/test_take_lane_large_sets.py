"""Deleting take-lane items in large Sets: far lanes, the early refusal, and steps that time out.

The socket, the accessibility driver and the clock are faked (see take_lane_fakes.py).
"""

import json
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))

from MCP_Server import live_export  # noqa: E402
from MCP_Server import live_take_lane_delete as tl  # noqa: E402
from tests.unit.take_lane_fakes import lane, midi_clip, standard_tracks  # noqa: E402
from tests.unit.test_take_lane_delete import Clock, delete_clip, delete_lane, setup  # noqa: E402


def many_lanes(count=120):
    tracks = standard_tracks()
    tracks[0]["lanes"] = [
        lane(f"Take {i + 1}", [midi_clip(f"C{i + 1}", 0, 4), midi_clip("Stay", 8, 12)])
        for i in range(count - 1)
    ] + [lane("Spare")]
    return tracks


def timed_out(op):
    return live_export.UIScriptingTimeout(f"UI scripting op '{op}' timed out after 20s")


def time_out_on(ui, ops, does=None):
    """Make ``ops`` run out of time; ``does`` says what an op still did. Returns the ops tried."""
    original, tried = ui.call, []

    def call(op, **params):
        tried.append(op)
        if op in ops:
            if does:
                does(op, params, original)
            raise timed_out(op)
        return original(op, **params)

    ui.call = call
    return tried


def run_timed(model, ui, seconds_per_op=None, seconds_per_read=0.0):
    """delete_take_lane_clip with a clock that the UI steps and the socket reads move on."""
    clock = Clock()
    ui_call, send = ui.call, model.send_command

    def call(op, **params):
        clock.now += (seconds_per_op or {}).get(op, 0.0)
        return ui_call(op, **params)

    def send_command(name, params=None):
        clock.now += seconds_per_read
        return send(name, params)

    ui.call, model.send_command = call, send_command
    return tl.delete_take_lane_clip(
        "Test", 2, 1, driver=ui, live=model, armed_reader=lambda: [], sleep=clock.sleep, clock=clock
    )


# ── far lanes ────────────────────────────────────────────────────


@pytest.mark.parametrize("direction", [1, -1])
@pytest.mark.parametrize("lane_no", [1, 60, 119])
def test_a_lane_far_off_screen_is_reached_and_the_view_put_back_in_few_steps(lane_no, direction):
    model, ui = setup(tracks=many_lanes(), scroll_dir=direction)
    anchor = ui._track_row("Test")["y"]
    result = delete_clip(model, ui, lane_no=lane_no, clip_no=1)
    assert result["ok"] is True, result.get("error")
    left = [len(ln["clips"]) for ln in model.tracks[0]["lanes"]]
    assert left == [1 if i == lane_no - 1 else 2 for i in range(119)] + [0]
    assert ui.tl_ops().count("tl_scroll") <= 14
    assert abs(ui._track_row("Test")["y"] - anchor) <= 26.0
    assert result["view"]["restored"] is True


def test_the_last_empty_lane_of_many_is_deleted():
    model, ui = setup(tracks=many_lanes())
    result = delete_lane(model, ui, lane_no=120)
    assert result["ok"] is True, result.get("error")
    assert [ln["name"] for ln in model.tracks[0]["lanes"]] == [f"Take {i + 1}" for i in range(119)]


def test_the_header_rows_are_not_read_again_for_each_scroll_step():
    model, ui = setup(tracks=many_lanes())
    assert delete_clip(model, ui, lane_no=119)["ok"] is True
    assert ui.tl_ops().count("tl_state") <= tl.STATE_READS


def test_the_click_follows_a_full_read_made_after_the_last_scroll():
    model, ui = setup(tracks=many_lanes())
    assert delete_clip(model, ui, lane_no=100)["ok"] is True
    ops = ui.tl_ops()
    before_click = ops[: ops.index("tl_click")]
    assert before_click[-1] == "tl_state" and "tl_scroll" in before_click


def test_rows_that_do_not_move_with_the_track_are_noticed_before_the_click():
    # the watched row says the lane arrived, the full read says it did not: scrolling goes on
    model, ui = setup(tracks=many_lanes(20), device_view=False, lanes_shown=True)
    original, reads = ui.op_tl_state, {"n": 0}

    def late(track_name, occurrence):
        state = original(track_name, occurrence)
        reads["n"] += 1
        if reads["n"] == 2:
            state["lane_rows"] = [{**r, "y": r["y"] + 400.0} for r in state["lane_rows"]]
        return state

    ui.op_tl_state = late
    result = delete_clip(model, ui, lane_no=15)
    assert result["ok"] is True, result.get("error")
    assert reads["n"] >= 3 and len(ui.clicks_at) == 1


def test_a_scroll_that_does_not_say_where_the_track_went_stops_the_call():
    model, ui = setup(tracks=many_lanes(20), device_view=False)
    ui.op_tl_scroll = lambda track_name, occurrence, lines, row=None: {"ok": True, "row": None}
    result = delete_clip(model, ui, lane_no=15)
    assert result["ok"] is False and "could not be read after a scroll" in result["error"]
    assert ui.clicks_at == [] and ui.deleted == []


def test_a_long_scroll_cut_short_does_not_change_what_a_line_measures():
    assert tl._measured_line(None, 26.0, 1) == 26.0
    assert tl._measured_line(26.0, 60.0, 3) == 20.0
    assert tl._measured_line(26.0, 60.0, 50) == 26.0


# ── a Set that is too large ──────────────────────────────────────


def untouched(result, model, before):
    assert result["ok"] is False and result["refused"] is True
    assert "Nothing was changed" in result["error"] and "by hand" in result["error"]
    assert json.dumps(model.tracks) == before
    assert "clean" not in result  # nothing was touched, so there is nothing to put back


def test_a_set_whose_headers_read_too_slowly_is_refused_before_the_ui_is_touched():
    model, ui = setup()
    before = json.dumps(model.tracks)
    result = run_timed(model, ui, {"tl_state": 9.0})
    untouched(result, model, before)
    assert "too large" in result["error"] and "9.0 s" in result["error"]
    assert ui.ops() == ["ui_state", "tl_state"]


def test_a_set_whose_clips_read_too_slowly_is_refused_before_the_ui_is_touched():
    model, ui = setup()
    before = json.dumps(model.tracks)
    result = run_timed(model, ui, seconds_per_read=8.0)
    untouched(result, model, before)
    assert ui.ops() == ["ui_state", "tl_state"]


def test_a_set_that_reads_quickly_is_not_refused_and_the_estimate_is_reported():
    model, ui = setup()
    result = run_timed(model, ui, {"tl_state": 1.0})
    assert result["ok"] is True, result.get("error")
    assert result["estimate_seconds"] == tl.FIXED_SECONDS + tl.STATE_READS


def test_headers_that_cannot_be_read_in_time_are_refused_after_one_try():
    model, ui = setup()
    before = json.dumps(model.tracks)
    tried = time_out_on(ui, {"tl_state"})
    result = delete_clip(model, ui)
    untouched(result, model, before)
    assert "timed out after 20s" in result["error"]
    assert tried == ["ui_state", "tl_state"]


# ── steps that time out once the UI has been touched ─────────────


def test_a_step_that_times_out_ends_the_work_and_the_clean_up_still_runs():
    model, ui = setup()
    before = json.dumps(model.tracks)
    tried = time_out_on(ui, {"tl_click"})
    result = delete_clip(model, ui)
    assert result["ok"] is False and "'tl_click' timed out" in result["error"]
    assert tried.count("tl_click") == 1 and "tl_close_menu" in tried
    assert json.dumps(model.tracks) == before
    assert result["view"]["restored"] is True and ui.lanes_shown is False


def test_a_ui_that_stopped_answering_is_not_asked_again_and_again():
    model, ui = setup()
    dead = {"now": False}
    original, tried = ui.call, []

    def call(op, **params):
        if op == "tl_click":
            dead["now"] = True
        if dead["now"]:
            tried.append(op)
            raise timed_out(op)
        return original(op, **params)

    ui.call = call
    result = delete_clip(model, ui)
    assert len(tried) == tl.MAX_TIMEOUTS  # each of them cost a full limit; there are no more
    assert result["ok"] is False and result["clean"] is False
    assert "did not answer in time" in result["error"]
    assert any("was not tried" in w for w in result["warnings"])


def test_a_delete_that_timed_out_but_went_through_is_proven_by_the_set():
    model, ui = setup()
    time_out_on(ui, {"tl_delete"}, does=lambda op, params, original: original(op, **params))
    result = delete_clip(model, ui, lane_no=2, clip_no=1)
    assert result["ok"] is True, result.get("error")
    assert result["delete_sent"].startswith("unknown")
    assert [c["name"] for c in model.tracks[0]["lanes"][1]["clips"]] == ["Middle", "Last"]
    assert any("read from the Set" in w for w in result["warnings"])


def test_a_delete_that_timed_out_and_did_nothing_is_a_failure_and_is_not_undone():
    model, ui = setup()
    before = json.dumps(model.tracks)
    tried = time_out_on(ui, {"tl_delete"})
    result = delete_clip(model, ui)
    assert result["ok"] is False and "did not delete anything" in result["error"]
    assert "tl_undo" not in tried and json.dumps(model.tracks) == before


def test_a_delete_that_timed_out_and_removed_too_much_is_undone():
    model, ui = setup(delete_does="also_main")
    before = json.dumps(model.tracks)
    time_out_on(ui, {"tl_delete"}, does=lambda op, params, original: original(op, **params))
    result = delete_clip(model, ui)
    assert result["ok"] is False and result["undo"]["restored"] is True
    assert json.dumps(model.tracks) == before


def test_the_driver_gives_up_on_a_step_sooner_than_the_export_driver(monkeypatch):
    def slow(argv, **kwargs):
        raise tl.subprocess.TimeoutExpired(argv, kwargs["timeout"])

    monkeypatch.setattr(tl.subprocess, "run", slow)
    driver = tl.default_driver()
    assert driver.timeout == tl.STEP_TIMEOUT_SECONDS < live_export.JXADriver().timeout
    with pytest.raises(live_export.UIScriptingTimeout, match="'tl_state' timed out after 20s"):
        driver.call("tl_state")
