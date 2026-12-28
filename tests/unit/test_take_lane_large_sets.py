"""Deleting take-lane items in large Sets: far lanes, the early refusal, and steps that time out.

The socket, the accessibility driver and the clock are faked (see take_lane_fakes.py).
"""

import json
import os
import sys
import types

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))

from MCP_Server import connection, live_export  # noqa: E402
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


@pytest.mark.parametrize("lane_no", [1, 2, 7, 60, 119])
def test_a_wheel_step_with_a_least_distance_still_puts_the_view_back(lane_no):
    # Live 12.4.17: a line is 10 pt, but one or two lines move the rows by 30 as well
    model, ui = setup(tracks=many_lanes())
    points = {"y": 0.0}
    ui._shift = lambda: -points["y"]

    def scroll(track_name, occurrence, lines, row=None):
        points["y"] += (1 if lines > 0 else -1) * max(30.0, abs(lines) * 10.0)
        return {"ok": True, "row": ui._track_row(track_name)}

    ui.op_tl_scroll = scroll
    result = delete_clip(model, ui, lane_no=lane_no, clip_no=1)
    assert result["ok"] is True, result.get("error")
    assert abs(result["view"]["scroll_offset_pt"]) <= 6.0
    assert ui.tl_ops().count("tl_scroll") <= 14


class Wheel:
    """The wheel of Live 12.4.17: 10 pt a line, never less than 30, and the view has two ends."""

    def __init__(self, low=-1e6, high=1e6, sign=1):
        self.y, self.low, self.high, self.sign, self.scrolls = 0.0, low, high, sign, 0

    def state(self):
        return {"track_row": {"y": self.y, "h": 20}, "track_row_index": 0}

    def call(self, op, lines=0, row=None):
        if op == "tl_scroll":
            self.scrolls += 1
            step = self.sign * (1 if lines > 0 else -1) * max(30.0, abs(lines) * 10.0)
            self.y = max(self.low, min(self.high, self.y + step))
            return {"row": {"y": self.y, "h": 20}}
        return self.state()


def scroll_back_to(anchor, wheel, per_line=None):
    run = types.SimpleNamespace(per_line=per_line, view_before={"anchor_y": anchor}, call=wheel.call)
    tl._scroll_back(run)
    return wheel


@pytest.mark.parametrize("sign", [1, -1])
@pytest.mark.parametrize("anchor", [7, 10, 15, 16, 24, 29, 31, 45, 55, 215, 8150])
def test_any_distance_is_reached_though_a_scroll_has_a_least_distance(anchor, sign):
    for target in (anchor, -anchor):
        wheel = scroll_back_to(float(target), Wheel(sign=sign))
        assert abs(wheel.y - target) <= 6.0
        assert wheel.scrolls <= 5


@pytest.mark.parametrize("sign", [1, -1])
@pytest.mark.parametrize("room", [0, 12, 30, 400])
def test_the_ends_of_the_view_do_not_keep_the_way_back_going(room, sign):
    # the place is at an end of the view, a little inside it, or cannot be reached any more
    for target, limits in ((200.0, {"high": 200.0 + room}), (-200.0, {"low": -200.0 - room})):
        wheel = scroll_back_to(target, Wheel(sign=sign, **limits))
        assert abs(wheel.y - target) <= 6.0 and wheel.scrolls <= 8
    wheel = scroll_back_to(500.0, Wheel(low=-room, high=100.0, sign=sign))
    assert wheel.y == 100.0 and wheel.scrolls <= 8


@pytest.mark.parametrize("sign", [1, -1])
@pytest.mark.parametrize("end", [1, -1])
@pytest.mark.parametrize("room", [0, 10, 20])
@pytest.mark.parametrize("away", [10, 14, 20, 30])
def test_a_short_way_from_an_end_of_the_view_is_exact_once_a_line_is_measured(
    away, room, end, sign
):
    limits = {"high": float(room)} if end > 0 else {"low": -float(room)}
    wheel = scroll_back_to(-end * float(away), Wheel(sign=sign, **limits), per_line=10.0 * sign)
    assert abs(wheel.y + end * away) <= 6.0
    assert wheel.scrolls <= 6


def test_a_scroll_cut_short_by_the_end_of_the_view_is_not_taken_as_the_length_of_a_line():
    run = types.SimpleNamespace(per_line=None)
    for moved, lines, per_line in ((20, 5, 4), (-500, -50, 10), (30, 400, 10), (0, 9, 10)):
        tl._measure(run, moved, lines)
        assert run.per_line == per_line


def test_the_transport_check_does_not_use_a_state_read_before_the_view_was_changed():
    model, ui = setup(focus_group="Session")
    press = ui.op_menu
    ui.op_menu = lambda path: {**press(path), "ok": False, "error": "no reply"}
    ui.calls.clear()
    delete_clip(model, ui)
    ops = [c["op"] for c in ui.calls]
    assert "ui_state" in ops[len(ops) - ops[::-1].index("menu") :]


# ── reading the Set ──────────────────────────────────────────────


@pytest.mark.parametrize("page", [1, 2, 50])
def test_the_set_read_in_bulk_is_the_set_read_command_by_command(page):
    old, _ = setup(tracks=many_lanes(5))
    new, _ = setup(tracks=many_lanes(5), page=page)
    assert tl.read_set(new) == tl.read_set(old)
    assert {name for name, _ in new.calls} == {"get_arrangement_info"}
    assert len(new.calls) == max(1, 2 // page) and len(old.calls) > len(new.calls)


@pytest.mark.parametrize("does", [None, "also_main", "wrong_clip"])
def test_a_delete_with_the_bulk_read_proves_and_undoes_as_before(does):
    model, ui = setup(page=1, delete_does=does)
    before = json.dumps(model.tracks)
    result = delete_clip(model, ui)
    assert result["ok"] is (does is None), result.get("error")
    assert does is None or (result["undo"]["restored"] and json.dumps(model.tracks) == before)
    assert not {"get_arrangement_clip_notes"} & {name for name, _ in model.calls}


def test_take_lanes_the_bulk_read_could_not_read_are_not_taken_for_none():
    row = {"index": 0, "name": "A", "take_lanes_error": "gone"}
    assert tl._track_from_row(None, row)["lanes"] == {"unreadable": "gone"}


def test_a_set_whose_pages_do_not_move_on_is_an_error():
    model, _ = setup(page=1)
    send = model.send_command
    model.send_command = lambda name, params=None: {**send(name, params), "next_index": 0}
    with pytest.raises(tl.TakeLaneDeleteError, match="repeats"):
        tl.read_set(model)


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
    model, ui = setup(page=50)
    before = json.dumps(model.tracks)
    result = run_timed(model, ui, {"tl_state": 1.0}, seconds_per_read=20.0)
    untouched(result, model, before)
    assert ui.ops() == ["ui_state", "tl_state"]


@pytest.mark.parametrize("page", [None, 1])
def test_a_first_read_of_many_slow_commands_is_given_up_part_way(page):
    # 40 tracks at 2 s a command: 80 s or more, when the four reads of one delete must fit in 90 s
    tracks = [{**standard_tracks()[0], "name": f"T{i}"} for i in range(39)]
    model, ui = setup(tracks=standard_tracks()[:1] + tracks, page=page)
    before = json.dumps(model.tracks)
    result = run_timed(model, ui, seconds_per_read=2.0)
    untouched(result, model, before)
    assert "too large" in result["error"]
    assert ("newer Remote Script is needed" in result["error"]) is (page is None)
    assert ui.ops() == [] and len(model.calls) <= 15


@pytest.mark.parametrize("page,seconds_per_read", [(None, 5.0), (50, 20.0)])
def test_only_a_set_read_clip_by_clip_is_refused_with_the_advice_to_update_the_script(
    page, seconds_per_read
):
    tracks = [{**t, "main": []} for t in standard_tracks()]  # few enough commands to meet the deadline
    model, ui = setup(tracks=tracks, page=page)
    before = json.dumps(model.tracks)
    result = run_timed(model, ui, {"tl_state": 5.0}, seconds_per_read=seconds_per_read)
    untouched(result, model, before)
    assert ui.ops() == ["ui_state", "tl_state"]
    assert ("newer Remote Script is needed" in result["error"]) is (page is None)


@pytest.mark.parametrize(
    "command,page",
    [
        ("get_detail_clip_identity", 50),
        ("get_arrangement_info", 50),
        ("get_arrangement_clip_notes", None),
        ("get_take_lanes", None),
    ],
)
def test_a_first_read_live_does_not_answer_is_refused(command, page):
    model, ui = setup(page=page)
    before, send = json.dumps(model.tracks), model.send_command

    def send_command(name, params=None):
        if name == command:
            raise connection.AbletonTimeoutError("No data received")
        return send(name, params)

    model.send_command = send_command
    result = delete_clip(model, ui)
    untouched(result, model, before)
    assert "too large" in result["error"] and ui.ops() == []


def test_a_first_ui_state_read_that_times_out_is_refused():
    model, ui = setup()
    before = json.dumps(model.tracks)
    tried = time_out_on(ui, {"ui_state"})
    result = delete_clip(model, ui)
    untouched(result, model, before)
    assert "timed out after 20s" in result["error"] and tried == ["ui_state"]


def test_a_set_that_reads_quickly_is_not_refused():
    model, ui = setup()
    result = run_timed(model, ui, {"tl_state": 1.0})
    assert result["ok"] is True, result.get("error")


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


@pytest.mark.parametrize("undone", [True, False])
def test_after_an_undo_that_timed_out_the_set_says_whether_it_was_undone(undone):
    model, ui = setup(delete_does="also_main")
    before = json.dumps(model.tracks)
    tried = time_out_on(
        ui, {"tl_undo"}, does=lambda op, params, original: undone and original(op, **params)
    )
    result = delete_clip(model, ui)
    assert result["ok"] is False and result["undo"]["restored"] is undone
    assert (json.dumps(model.tracks) == before) is undone
    assert ("the Set is as before" in result["error"]) is undone
    assert ("the Set is NOT as before" in result["error"]) is not undone
    assert tried.count("tl_undo") == 1


def test_a_set_that_cannot_be_read_after_the_undo_is_not_said_to_be_as_before():
    model, ui = setup(delete_does="also_main")
    send = model.send_command

    def unreadable(name, params=None):
        raise connection.AbletonTimeoutError("No data received")

    def undo_then_silence(op, params, original):
        model.send_command = unreadable

    time_out_on(ui, {"tl_undo"}, does=undo_then_silence)
    result = delete_clip(model, ui)
    model.send_command = send
    assert result["ok"] is False and result["undo"]["restored"] is False
    assert "the Set is NOT as before" in result["error"]


def test_the_driver_gives_up_on_a_step_sooner_than_the_export_driver(monkeypatch):
    def slow(argv, **kwargs):
        raise tl.subprocess.TimeoutExpired(argv, kwargs["timeout"])

    monkeypatch.setattr(tl.subprocess, "run", slow)
    driver = tl.default_driver()
    assert driver.timeout == tl.STEP_TIMEOUT_SECONDS < live_export.JXADriver().timeout
    with pytest.raises(live_export.UIScriptingTimeout, match="'tl_state' timed out after 20s"):
        driver.call("tl_state")
