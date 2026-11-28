"""set_track_automation and get_track_automation on a faked Live (no osascript, no socket).

The fakes (track_automation_fakes.py) behave like Live 12.4's keyboard
automation editing as probed on a real Set, so these tests run the real tool
code end to end: the guard, the lane choice, the insert marker, the value
field, the read-back, the clean-up.
"""

import json
import math

import pytest

from MCP_Server import live_track_automation as ta
from tests.unit.track_automation_fakes import (
    AutomationWorld,
    FakeAutomationLive,
    FakeAutomationUI,
    db_raw,
)


def run_set(world, ui=None, **kwargs):
    ui = ui or FakeAutomationUI(world)
    live = FakeAutomationLive(world)
    args = {"track": "Drums", "parameter": "volume", "points": [[8, 2], [18, -70]]}
    args.update(kwargs)
    result = ta.set_track_automation(
        **args, driver=ui, live=live, sleep=lambda s: None, timeout=0.0, interval=0.0
    )
    return result, ui, live


def run_get(world, ui=None, **kwargs):
    ui = ui or FakeAutomationUI(world)
    live = FakeAutomationLive(world)
    result = ta.get_track_automation(
        **kwargs, driver=ui, live=live, sleep=lambda s: None, timeout=0.0, interval=0.0
    )
    return result, ui, live


def ui_actions(ui):
    """Every driver call that could change Live (reads excluded)."""
    reads = {"ui_state", "status", "arrangement_editor", "ta_focus"}
    out = []
    for c in ui.calls:
        if c["op"] in reads:
            continue
        if c["op"] in ("ta_automation_mode", "ta_fold") and c.get("on") is None:
            continue
        out.append(c)
    return out


# ── arguments ────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "track,parameter,remote,scope",
    [
        ("song", "tempo", {"song_tempo": True}, "song"),
        ("Song", "TEMPO", {"song_tempo": True}, "song"),
        (1, "volume", {"track_index": 0, "mixer": "volume"}, "mixer"),
        ("Drums", "pan", {"track_name": "Drums", "mixer": "panning"}, "mixer"),
        ("Drums", "send B", {"track_name": "Drums", "mixer": "send", "send_index": 1}, "mixer"),
        ("Drums", "send 3", {"track_name": "Drums", "mixer": "send", "send_index": 2}, "mixer"),
        (2, "Auto Filter/Frequency",
         {"track_index": 1, "device_name": "Auto Filter", "parameter_name": "Frequency"}, "device"),
        (2, "1/Frequency",
         {"track_index": 1, "device_index": 0, "parameter_name": "Frequency"}, "device"),
    ],
)
def test_resolve_target(track, parameter, remote, scope):
    target = ta.resolve_target(track, parameter)
    assert target.remote == remote
    assert target.scope == scope


@pytest.mark.parametrize(
    "track,parameter,message",
    [
        ("song", "volume", "only parameter is 'tempo'"),
        ("Drums", "tempo", "track='song'"),
        (True, "volume", "track must be"),
        (0, "volume", ">= 1"),
        ("Drums", "0/Frequency", "device number must be >= 1"),
        ("  ", "volume", "empty"),
        ("Drums", "", "parameter must be"),
        ("Drums", "send 0", ">= 1"),
        ("Drums", "Filter/", "<device>/<parameter>"),
        ("Drums", "cutoff", "unknown parameter"),
    ],
)
def test_resolve_target_refuses(track, parameter, message):
    with pytest.raises(ValueError, match=message):
        ta.resolve_target(track, parameter)


def test_validate_points_sorts_and_accepts_silence():
    assert ta.validate_points([[18, -70], {"beat": 8, "value": 2}, [20, "-inf"]]) == [
        (8.0, 2.0),
        (18.0, -70.0),
        (20.0, "-inf"),
    ]


@pytest.mark.parametrize(
    "points,message",
    [
        ([], "non-empty"),
        ("8,2", "non-empty"),
        ([[8]], "must be \\[beat, value\\]"),
        ([[-1, 2]], ">= 0"),
        ([[8, "loud"]], "must be a number"),
        ([[8, math.nan]], "finite"),
        ([[8, 1], [8, 2]], "two points are at beat 8"),
        ([[i, 0] for i in range(65)], "at most 64"),
    ],
)
def test_validate_points_refuses(points, message):
    with pytest.raises(ValueError, match=message):
        ta.validate_points(points)


@pytest.mark.parametrize("bad", [[4], [8, 4], [4, 4], "4-8", [-1, 4]])
def test_validate_range_refuses(bad):
    with pytest.raises(ValueError):
        ta.validate_range(bad)


def test_validate_range_accepts_dict_and_none():
    assert ta.validate_range(None) is None
    assert ta.validate_range({"start": 2, "end": 6}) == (2.0, 6.0)


def test_set_track_automation_invalid_arguments_touch_nothing():
    world = AutomationWorld()
    result, ui, live = run_set(world, points=[[8, 1], [8, 2]])
    assert result["ok"] is False
    assert result["nothing_was_changed"] == "Live was not touched"
    assert ui.calls == [] and live.calls == []


# ── display units: conversion through Live's own text ────────────


@pytest.mark.parametrize(
    "text,number",
    [
        ("-6.0 dB", -6.0),
        ("6.0 dB", 6.0),
        ("-69.565 dB", -69.565),
        ("-inf dB", -math.inf),
        ("−∞", -math.inf),
        ("120.00", 120.0),
        ("87.00", 87.0),
        ("C", 0.0),
        ("25L", -25.0),
        ("50R", 50.0),
        ("1.20 kHz", 1200.0),
        ("50.0 %", 50.0),
        ("Off", None),
        (None, None),
    ],
)
def test_conversion_parse_display(text, number):
    assert ta.parse_display(text) == number


@pytest.mark.parametrize(
    "value,text", [(2.0, "2"), (-70.0, "-70"), (87.0, "87"), (-6.25, "-6.25"), ("-inf", "-70"),
                   (-0.0, "0"), (0.1, "0.1")]
)
def test_conversion_value_text(value, text):
    assert ta.value_text(value) == text


def test_conversion_reads_back_through_live_text_at_top_middle_and_low():
    # The fake stores dB with its own curve (dB = 82 * (raw - 0.85)): the tool
    # types display units and reads Live's text back, so the values match
    # only if the conversion goes through Live.
    world = AutomationWorld()
    result, ui, live = run_set(world, points=[[4, 6], [8, 0], [12, -30], [16, -69]])
    assert result["ok"] is True, result.get("error")
    got = {b["beat"]: b["value"] for b in result["breakpoints"]}
    assert got == {4.0: 6.0, 8.0: 0.0, 12.0: -30.0, 16.0: -69.0}
    stored = dict((b, v) for b, v in world.envelopes[("Drums", "volume")])
    assert stored[4.0] == pytest.approx(db_raw(6)) and stored[16.0] == pytest.approx(db_raw(-69))
    assert [c["text"] for c in ui.calls if c["op"] == "ta_set_field"] == ["6", "0", "-30", "-69"]


def test_conversion_refuses_values_outside_the_parameter_range():
    world = AutomationWorld()
    result, ui, live = run_set(world, points=[[4, 15]])
    assert result["ok"] is False
    assert "outside this parameter's range" in result["error"]
    assert ui_actions(ui) == []


# ── silence ──────────────────────────────────────────────────────


def test_silence_is_typed_as_minus_70_and_reads_back_as_inf():
    world = AutomationWorld()
    result, ui, live = run_set(world, points=[[8, 2], [18, "-inf"], [20, -90]])
    assert result["ok"] is True, result.get("error")
    assert [c["text"] for c in ui.calls if c["op"] == "ta_set_field"] == ["2", "-70", "-70"]
    by_beat = {b["beat"]: b for b in result["breakpoints"]}
    assert by_beat[18.0]["value"] == "-inf" and by_beat[18.0]["display"] == "-inf dB"
    assert dict((b, v) for b, v in world.envelopes[("Drums", "volume")])[20.0] == 0.0
    assert result["requested"]["points"][1] == [18.0, "-inf"]


def test_silence_refused_for_a_parameter_without_it():
    world = AutomationWorld()
    result, ui, live = run_set(world, track="song", parameter="tempo", points=[[4, "-inf"]])
    assert result["ok"] is False
    assert "cannot be silent" in result["error"]
    assert ui_actions(ui) == []


def test_silence_is_stated_in_the_tool_description():
    from MCP_Server.tools import track_automation

    doc = track_automation.set_track_automation.__doc__
    assert '"-inf"' in doc and "-70" in doc and "-inf dB" in doc


# ── writing: volume ramp and tempo step ──────────────────────────


def test_set_track_automation_writes_a_volume_ramp_and_reads_it_back():
    world = AutomationWorld()
    result, ui, live = run_set(world, points=[[184, 2], [194, -70]])
    assert result["ok"] is True, result.get("error")
    assert [(b["beat"], b["value"]) for b in result["breakpoints"]] == [(184.0, 2.0), (194.0, "-inf")]
    assert [(s["beat"], s["value"]) for s in result["samples"]] == [(184.0, 2.0), (194.0, "-inf")]
    assert world.envelopes[("Drums", "volume")] == [[184.0, pytest.approx(db_raw(2))],
                                                   [194.0, 0.0]]
    assert result["automation_changed"] is True
    assert "sample_automation" in live.commands()


def test_set_track_automation_writes_a_tempo_step_and_restores_the_main_fold():
    world = AutomationWorld()
    result, ui, live = run_set(
        world, track="song", parameter="tempo", points=[[15.75, 120], [16, 87]]
    )
    assert result["ok"] is True, result.get("error")
    assert [(b["beat"], b["value"]) for b in result["breakpoints"]] == [(15.75, 120.0), (16.0, 87.0)]
    assert result["state_restored"]["main_track_unfolded"] == {
        "before": False, "after": False, "restored": True}
    assert world.main_unfolded is False
    show = [c for c in ui.calls if c["op"] == "ta_show_automation"]
    assert show == [{"op": "ta_show_automation", "scope": "song", "track": "Main",
                     "control": "Tempo"}]


def test_set_track_automation_device_parameter_steps_from_the_volume_lane():
    world = AutomationWorld()
    result, ui, live = run_set(world, parameter="Filter/Frequency", points=[[4, 25.0]])
    assert result["ok"] is True, result.get("error")
    show = [c for c in ui.calls if c["op"] == "ta_show_automation"][0]
    assert show["scope"] == "mixer" and show["control"] == "Track Volume"
    assert [c["key"] for c in ui.calls if c["op"] == "ta_key"].count("next_parameter") == 2
    assert result["breakpoints"][0]["display"] == "25.0 %"
    assert world.envelopes[("Drums", "Filter/Frequency")] == [[4.0, 0.25]]


def test_set_track_automation_device_parameter_name_shared_on_the_track_is_refused():
    world = AutomationWorld()
    world.same_name = 2
    result, ui, live = run_set(world, parameter="Filter/Frequency", points=[[4, 25.0]])
    assert result["ok"] is False and "2 automatable parameters named 'Frequency'" in result["error"]
    assert ui_actions(ui) == []


def test_set_track_automation_device_parameter_never_reached_is_refused():
    world = AutomationWorld()
    world.cycle = [("Drums", "volume"), ("Drums", "panning")]
    result, ui, live = run_set(world, parameter="Filter/Frequency", points=[[4, 25.0]])
    assert result["ok"] is False and "never reached 'Frequency'" in result["error"]
    assert not [c for c in ui.calls if c["op"] == "ta_key" and c["key"] == "enter"]
    assert world.automation_mode is False


def test_set_track_automation_reply_is_json_serialisable():
    world = AutomationWorld()
    result, ui, live = run_set(world)
    json.dumps(result)


# ── the read-back refuses a mismatch ─────────────────────────────


def test_set_track_automation_readback_mismatch_value_is_refused():
    world = AutomationWorld()
    world.typed_offset = 0.01  # Live stores 0.8 dB more than typed
    result, ui, live = run_set(world, points=[[8, 2], [18, -6]])
    assert result["ok"] is False
    assert "reads '2.8 dB', not 2" in result["error"]
    assert "The automation was changed" in result["error"]
    # what is reported is what Live holds, not the request
    assert [b["display"] for b in result["breakpoints"]] == ["2.8 dB", "-5.2 dB"]


def test_set_track_automation_readback_mismatch_time_is_refused():
    world = AutomationWorld()
    world.time_offset = 0.25  # the breakpoint lands a sixteenth late
    result, ui, live = run_set(world, points=[[8, 2], [18, -6]])
    assert result["ok"] is False
    assert "no breakpoint at beat 8" in result["error"]
    assert 8.25 in [b["beat"] for b in result["breakpoints"]]


def test_set_track_automation_readback_mismatch_when_live_refuses_the_text():
    world = AutomationWorld()
    world.refuse_text = {"2"}
    result, ui, live = run_set(world, points=[[8, 2]])
    assert result["ok"] is False
    assert "not 2" in result["error"]


def test_set_track_automation_fails_plainly_when_no_value_field_opens():
    world = AutomationWorld()
    world.no_field = True
    result, ui, live = run_set(world, points=[[8, 2]])
    assert result["ok"] is False
    assert "no value field opened" in result["error"]
    assert "breakpoints" not in result


def test_set_track_automation_refuses_when_the_lane_is_not_selected():
    world = AutomationWorld()
    world.show_automation_fails = True
    result, ui, live = run_set(world)
    assert result["ok"] is False
    assert "no control 'Track Volume'" in result["error"]
    assert result["automation_changed"] is False
    assert not [c for c in ui.calls if c["op"] == "ta_key" and c["key"] == "enter"]


# ── clear_range ──────────────────────────────────────────────────


def test_set_track_automation_clear_range_removes_only_that_parameter_inside_the_range():
    world = AutomationWorld(envelopes={
        ("Drums", "volume"): [[0, db_raw(0)], [4, db_raw(-6)], [10, db_raw(-12)],
                              [12, db_raw(-3)], [30, db_raw(-1)]],
        ("Drums", "panning"): [[0, -0.5], [10, 0.5], [20, 0.0]],
    })
    pan_before = [list(p) for p in world.envelopes[("Drums", "panning")]]
    result, ui, live = run_set(world, points=[[8, 2], [18, -70]], clear_range=[4, 20])
    assert result["ok"] is True, result.get("error")
    assert [r["beat"] for r in result["cleared"]["removed"]] == [4.0, 10.0, 12.0]
    assert [b for b, _ in world.envelopes[("Drums", "volume")]] == [0.0, 8.0, 18.0, 30.0]
    assert world.envelopes[("Drums", "volume")][0] == [0, db_raw(0)]
    assert world.envelopes[("Drums", "volume")][-1] == [30, db_raw(-1)]
    assert world.envelopes[("Drums", "panning")] == pan_before


def test_set_track_automation_clear_range_from_zero_reaches_a_breakpoint_at_zero():
    world = AutomationWorld(envelopes={("Drums", "volume"): [[0, db_raw(0)], [2, db_raw(-3)],
                                                             [9, db_raw(-9)]]})
    result, ui, live = run_set(world, points=[[4, 1]], clear_range=[0, 3])
    assert result["ok"] is True, result.get("error")
    assert [r["beat"] for r in result["cleared"]["removed"]] == [0.0, 2.0]
    assert [b for b, _ in world.envelopes[("Drums", "volume")]] == [4.0, 9.0]


def test_track_automation_sole_breakpoint_at_beat_zero():
    world = AutomationWorld()
    result, ui, live = run_set(world, points=[[0, 2]])
    assert result["ok"] is True, result.get("error")
    assert [(b["beat"], b["value"]) for b in result["breakpoints"]] == [(0.0, 2.0)]

    listed, _, _ = run_get(world, track="Drums", parameter="volume", start_beat=0, end_beat=4)
    assert listed["ok"] is True, listed.get("error")
    assert [(b["beat"], b["value"]) for b in listed["breakpoints"]] == [(0.0, 2.0)]

    cleared, _, _ = run_set(world, points=[[4, -6]], clear_range=[0, 2])
    assert cleared["ok"] is True, cleared.get("error")
    assert [r["beat"] for r in cleared["cleared"]["removed"]] == [0.0]
    assert [(b["beat"], b["value"]) for b in cleared["breakpoints"]] == [(4.0, -6.0)]


def test_set_track_automation_clear_range_left_behind_is_refused():
    world = AutomationWorld(envelopes={("Drums", "volume"): [[10, db_raw(-12)]]})
    world.delete_ignored = True
    result, ui, live = run_set(world, points=[[8, 2]], clear_range=[4, 20])
    assert result["ok"] is False
    assert "still inside clear_range: 10" in result["error"]


# ── state left behind, on success and failure ────────────────────


def test_set_track_automation_restored_state_after_success():
    world = AutomationWorld(playhead=3.0)
    result, ui, live = run_set(world)
    assert result["ok"] is True, result.get("error")
    restored = result["state_restored"]
    assert restored["automation_mode"] == {"before": False, "after": False, "restored": True}
    assert restored["playhead"]["restored"] is True and world.playhead == 3.0
    assert restored["breakpoint_selection_cleared"] is True
    assert world.automation_mode is False and world.selected is None
    assert world.focus == "timeline" and world.field is None
    assert result["selection"] == {"cleared": True}
    assert result["transport"]["unchanged"] is True


def test_set_track_automation_restored_state_after_failure():
    world = AutomationWorld(playhead=5.0, automation_mode=False)
    world.no_field = True
    result, ui, live = run_set(world, track="song", parameter="tempo", points=[[8, 90]])
    assert result["ok"] is False
    assert world.automation_mode is False and world.main_unfolded is False
    assert world.playhead == 5.0 and world.selected is None and world.field is None
    assert result["state_restored"]["automation_mode"]["restored"] is True
    assert result["state_restored"]["main_track_unfolded"]["restored"] is True


def test_set_track_automation_state_left_reports_a_fold_that_would_not_go_back():
    world = AutomationWorld()
    world.sticky_fold = True
    world.main_unfolded = False
    result, ui, live = run_set(world, track="song", parameter="tempo", points=[[8, 90]])
    # the fake keeps the fold where Show Automation put it
    assert result["ok"] is False
    assert "the Main track's fold was not put back" in result["error"]


def test_set_track_automation_restored_keeps_automation_mode_that_was_on():
    world = AutomationWorld(automation_mode=True)
    result, ui, live = run_set(world)
    assert result["ok"] is True
    assert world.automation_mode is True
    assert not [c for c in ui.calls if c["op"] == "ta_automation_mode" and c.get("on") is False]


def test_set_track_automation_transport_change_fails_the_tool():
    world = AutomationWorld()
    ui = FakeAutomationUI(world, marker_starts_playback=False)
    original = ui.op_ta_key

    def key_and_start_playing(key):
        if key == "enter":
            ui.playing = True
        return original(key)

    ui.op_ta_key = key_and_start_playing
    ui.stop_fails = True
    result, ui, live = run_set(world, ui=ui, points=[[8, 2]])
    assert result["ok"] is False
    assert "transport" in result["error"]


def test_set_track_automation_transport_unchanged_is_reported():
    world = AutomationWorld()
    result, ui, live = run_set(world)
    assert result["transport"]["before"]["playing"] is False
    assert result["transport"]["unchanged"] is True and result["transport"]["changes"] == []


# ── the guard ────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "state",
    [{"key_map": True}, {"midi_map": True}, {"playing": True},
     {"dialogs": [{"name": "Save", "subrole": "AXDialog", "modal": True, "sheets": 0,
                   "texts": [], "buttons": []}]}],
)
def test_set_track_automation_unsafe_ui_sends_nothing(state):
    world = AutomationWorld()
    ui = FakeAutomationUI(world, **state)
    result, ui, live = run_set(world, ui=ui)
    assert result["ok"] is False
    assert "not safe to drive" in result["error"]
    assert ui_actions(ui) == []
    assert live.calls == []


def test_get_track_automation_breakpoints_unsafe_ui_sends_nothing():
    world = AutomationWorld(envelopes={("Drums", "volume"): [[4, 0.5]]})
    ui = FakeAutomationUI(world, key_map=True)
    result, ui, live = run_get(world, ui=ui, track="Drums", parameter="volume",
                               start_beat=0, end_beat=8)
    assert result["ok"] is False and ui_actions(ui) == []


def test_set_track_automation_refuses_while_live_plays_through_the_remote_script():
    world = AutomationWorld(playing=True)
    result, ui, live = run_set(world)
    assert result["ok"] is False and "playing" in result["error"]
    assert ui_actions(ui) == []


def test_set_track_automation_refuses_overridden_automation():
    world = AutomationWorld(automation_state=2)
    result, ui, live = run_set(world)
    assert result["ok"] is False and "overridden" in result["error"]
    assert ui_actions(ui) == []


def test_set_track_automation_refuses_when_the_parameter_cannot_be_read():
    world = AutomationWorld()
    ui = FakeAutomationUI(world)
    live = FakeAutomationLive(world, fail={"get_automation_parameter"})
    result = ta.set_track_automation("Drums", "volume", [[8, 2]], driver=ui, live=live,
                                     sleep=lambda s: None, timeout=0.0, interval=0.0)
    assert result["ok"] is False and "could not read the parameter" in result["error"]
    assert ui_actions(ui) == []


# ── get_track_automation ─────────────────────────────────────────


def test_get_track_automation_samples_through_the_remote_script_only():
    world = AutomationWorld(envelopes={("Drums", "volume"): [[184, db_raw(2)], [194, 0.0]]},
                            playhead=7.0)
    result, ui, live = run_get(world, track="Drums", parameter="volume",
                               beats=[180, 184, 189, 194, 200])
    assert result["ok"] is True, result.get("error")
    assert ui.calls == []
    values = [s["value"] for s in result["samples"]]
    assert values[0] == 2.0 and values[1] == 2.0 and values[3] == "-inf" and values[4] == "-inf"
    assert -40 < values[2] < 0
    assert result["playhead"] == {"before": 7.0, "after": 7.0}
    assert result["parameter"]["automation_state"] == "playing"


def test_get_track_automation_samples_in_chunks():
    world = AutomationWorld(envelopes={("Main", "tempo"): [[0, 120.0], [16, 87.0]]})
    beats = [i * 0.5 for i in range(70)]
    result, ui, live = run_get(world, track="song", parameter="tempo", beats=beats)
    assert result["ok"] is True
    assert len(result["samples"]) == 70
    assert live.commands().count("sample_automation") == 3


def test_get_track_automation_warns_when_there_is_no_automation():
    world = AutomationWorld()
    result, ui, live = run_get(world, track="Drums", parameter="volume", beats=[0])
    assert result["ok"] is True and "no automation" in result["warnings"][0]


@pytest.mark.parametrize(
    "kwargs,message",
    [
        ({}, "give beats"),
        ({"beats": []}, "non-empty"),
        ({"beats": [1], "start_beat": 0, "end_beat": 4}, "not both"),
        ({"beats": [-1]}, ">= 0"),
        ({"beats": list(range(257))}, "at most 256"),
        ({"start_beat": 4, "end_beat": 2}, "must be after"),
    ],
)
def test_get_track_automation_refuses_bad_arguments(kwargs, message):
    world = AutomationWorld()
    result, ui, live = run_get(world, track="Drums", parameter="volume", **kwargs)
    assert result["ok"] is False and message in result["error"]
    assert ui.calls == [] and live.calls == []


def test_get_track_automation_refuses_overridden_and_playing():
    world = AutomationWorld(automation_state=2)
    result, _, _ = run_get(world, track="Drums", parameter="volume", beats=[0])
    assert result["ok"] is False and "overridden" in result["error"]
    world = AutomationWorld(playing=True)
    result, _, _ = run_get(world, track="Drums", parameter="volume", beats=[0])
    assert result["ok"] is False and "playing" in result["error"]


def test_get_track_automation_reports_a_socket_failure():
    world = AutomationWorld()
    live = FakeAutomationLive(world, fail={"sample_automation"})
    result = ta.get_track_automation("Drums", "volume", beats=[1], live=live)
    assert result["ok"] is False and "could not read the automation" in result["error"]


def test_get_track_automation_lists_breakpoints_and_restores():
    world = AutomationWorld(envelopes={("Drums", "volume"): [[2, db_raw(-3)], [6, db_raw(-6)],
                                                             [12, db_raw(0)]]}, playhead=1.0)
    result, ui, live = run_get(world, track="Drums", parameter="volume", start_beat=2,
                               end_beat=6)
    assert result["ok"] is True, result.get("error")
    assert [(b["beat"], b["value"]) for b in result["breakpoints"]] == [(2.0, -3.0), (6.0, -6.0)]
    assert world.playhead == 1.0 and world.automation_mode is False and world.selected is None
    assert not [c for c in ui.calls if c["op"] == "ta_key" and c["key"] in ("delete", "digit")]


def test_get_track_automation_listing_failure_is_reported_with_cleanup():
    world = AutomationWorld()
    world.show_automation_fails = True
    result, ui, live = run_get(world, track="Drums", parameter="volume", start_beat=0,
                               end_beat=4)
    assert result["ok"] is False and "no control" in result["error"]
    assert result["state_restored"]["automation_mode"]["restored"] is True


# ── the title ────────────────────────────────────────────────────


def test_parse_title_reads_marker_selection_and_lane():
    t = ta.parse_title(
        "Timeline, Automation mode, 2.3, selected on Automation lane Track Volume in Drums, "
        "Track 1 of 3"
    )
    assert t["automation_mode"] is True and t["position"] == 6.0 and t["selection_end"] is None
    assert ta.lane_label("Track Volume", "Drums") in t["selected_on"]
    t = ta.parse_title(
        "Timeline, Automation mode, 2.4.4+, selected on Automation lane Track Volume in Guitar, "
        "Track 2 of 3"
    )
    assert t["position"] == 7.75
    t = ta.parse_title("Timeline, 5 to 6, selected on 9 Tracks")
    assert t["position"] == 16.0 and t["selection_end"] == 20.0 and not t["automation_mode"]


def test_parse_title_refuses_unknown_text():
    with pytest.raises(ta.AutomationError, match="not one this tool can read"):
        ta.parse_title("Session, Scene 1")


# ── breakpoint values come from Live's label; tempo samples run ahead ──


def test_set_track_automation_tempo_step_matches_on_labels_though_samples_run_ahead():
    world = AutomationWorld()
    result, ui, live = run_set(world, track="song", parameter="tempo",
                               points=[[15.75, 120], [16, 90]])
    assert result["ok"] is True, result.get("error")
    # Live reports the tempo ahead of the playhead on the slope: the sample at
    # 15.75 is not 120, the label is.
    assert result["samples"][0]["value"] != 120.0
    assert [b["display"] for b in result["breakpoints"]] == ["120.00", "90.00"]
    assert result["breakpoints"][0]["played"] != "120.00"
    assert ta.TEMPO_SAMPLE_NOTE in result["warnings"]


def test_set_track_automation_readback_mismatch_in_samples_fails_for_volume():
    world = AutomationWorld()
    world.sample_offset = -0.05  # the Remote Script plays 4.1 dB less than the label says
    result, ui, live = run_set(world, points=[[8, 2]])
    assert result["ok"] is False
    assert "Live plays" in result["error"] and "not the value written" in result["error"]


@pytest.mark.parametrize("labels", [["-6.0 dB"], []])
def test_set_track_automation_label_count_must_be_one(labels):
    world = AutomationWorld()
    if labels:
        world.extra_labels = labels
    else:
        world.label = lambda: []
    result, ui, live = run_set(world, points=[[8, 2]])
    assert result["ok"] is False
    assert "value labels for the breakpoint" in result["error"]


def test_get_track_automation_tempo_samples_carry_the_read_ahead_note():
    world = AutomationWorld(envelopes={("Main", "tempo"): [[0, 120.0], [16, 120.0], [16.25, 90.0]]})
    result, ui, live = run_get(world, track="song", parameter="tempo", beats=[8, 16.25, 20])
    assert result["ok"] is True
    assert ta.TEMPO_READ_NOTE in result["warnings"]
    assert [s["value"] for s in result["samples"]] == [120.0, 90.0, 90.0]


def test_get_track_automation_breakpoint_listing_reads_labels_for_tempo():
    world = AutomationWorld(envelopes={("Main", "tempo"): [[0, 120.0], [15.75, 120.0], [16, 90.0]]})
    result, ui, live = run_get(world, track="song", parameter="tempo", start_beat=0, end_beat=20)
    assert result["ok"] is True, result.get("error")
    assert [(b["beat"], b["value"]) for b in result["breakpoints"]] == [
        (0.0, 120.0), (15.75, 120.0), (16.0, 90.0)]
    assert world.main_unfolded is False


# ── clip edges: Live stops there, nothing is deleted there ───────


def test_set_track_automation_clear_range_never_deletes_at_a_clip_edge():
    world = AutomationWorld(envelopes={("Drums", "volume"): [[150, db_raw(-3)], [160, db_raw(-9)],
                                                             [176, db_raw(2)]]})
    world.clips = {"Drums": [(172.0, 232.0)]}
    result, ui, live = run_set(world, points=[[184, 2], [194, -70]], clear_range=[155, 175])
    assert result["ok"] is True, result.get("error")
    removed = result["cleared"]["removed"]
    assert [(r["beat"], r["deleted"]) for r in removed] == [(160.0, True), (172.0, False)]
    assert removed[1]["clip_edge"] is True and "clip edge" in removed[1]["kept"]
    assert world.deleted_at_edge == []
    assert any("clip edges (172)" in w for w in result["warnings"])
    edge = [b for b in result["breakpoints"] if b["beat"] == 172.0][0]
    assert edge["clip_edge"] is True


def test_get_track_automation_marks_clip_edge_stops():
    world = AutomationWorld(envelopes={("Drums", "volume"): [[4, db_raw(-6)]]})
    world.clips = {"Drums": [(2.0, 6.0)]}
    result, ui, live = run_get(world, track=1, parameter="volume", start_beat=0, end_beat=8)
    assert result["ok"] is True, result.get("error")
    assert [(b["beat"], b.get("clip_edge", False)) for b in result["breakpoints"]] == [
        (2.0, True), (4.0, False), (6.0, True)]
    assert ("get_arrangement_info", {"track_index": 0}) in live.calls


def test_song_tempo_reads_no_clip_edges():
    world = AutomationWorld()
    result, ui, live = run_set(world, track="song", parameter="tempo", points=[[8, 100]])
    assert result["ok"] is True
    assert "get_arrangement_info" not in live.commands()


def test_set_track_automation_refuses_when_clips_cannot_be_read():
    world = AutomationWorld()
    ui = FakeAutomationUI(world)
    live = FakeAutomationLive(world, fail={"get_arrangement_info"})
    result = ta.set_track_automation("Drums", "volume", [[8, 2]], driver=ui, live=live,
                                     sleep=lambda s: None, timeout=0.0, interval=0.0)
    assert result["ok"] is False and "could not read the track's clips" in result["error"]
    assert ui_actions(ui) == []


def test_on_lane_needs_the_whole_track_name():
    label = ta.lane_label("Track Volume", "Drums")
    assert ta.on_lane(label + ", Track 1 of 3", label)
    assert ta.on_lane(label, label)
    assert not ta.on_lane("Automation lane Track Volume in Drums 2, Track 2 of 3", label)


# ── the MCP tool layer ───────────────────────────────────────────


def test_mcp_tools_reply_json_and_pass_the_armed_reader(monkeypatch):
    from MCP_Server.tools import track_automation as tools_ta
    from MCP_Server.tools.ui_state import armed_tracks_reader

    seen = {}

    def fake_set(track, parameter, points, clear_range, **deps):
        seen["set"] = (track, parameter, points, clear_range, deps)
        return {"ok": True, "tool": "set_track_automation"}

    def fake_get(track, parameter, **kw):
        seen["get"] = (track, parameter, kw)
        return {"ok": True, "tool": "get_track_automation"}

    monkeypatch.setattr(tools_ta.live_track_automation, "set_track_automation", fake_set)
    monkeypatch.setattr(tools_ta.live_track_automation, "get_track_automation", fake_get)
    assert json.loads(tools_ta.set_track_automation(None, "song", "tempo", [[0, 120]])) == {
        "ok": True, "tool": "set_track_automation"}
    assert seen["set"][:4] == ("song", "tempo", [[0, 120]], None)
    assert seen["set"][4]["armed_reader"] is armed_tracks_reader
    assert json.loads(tools_ta.get_track_automation(None, 2, "volume", beats=[1.0]))["ok"] is True
    assert seen["get"][2]["beats"] == [1.0] and seen["get"][2]["start_beat"] is None


def test_mcp_tools_turn_an_exception_into_a_failure_reply(monkeypatch):
    from MCP_Server.tools import track_automation as tools_ta

    def boom(*a, **kw):
        raise RuntimeError("socket closed")

    monkeypatch.setattr(tools_ta.live_track_automation, "set_track_automation", boom)
    monkeypatch.setattr(tools_ta.live_track_automation, "get_track_automation", boom)
    reply = json.loads(tools_ta.set_track_automation(None, 1, "volume", [[0, 0]]))
    assert reply == {"ok": False, "tool": "set_track_automation", "automation_changed": "unknown",
                     "error": "Error writing automation: socket closed"}
    reply = json.loads(tools_ta.get_track_automation(None, 1, "volume", beats=[0]))
    assert reply["ok"] is False and reply["error"] == "Error reading automation: socket closed"


def test_set_track_automation_value_field_text_that_does_not_stick_is_cancelled():
    world = AutomationWorld()
    ui = FakeAutomationUI(world)
    ui.op_ta_set_field = lambda text: {"ok": True, "value": "12"}
    result, ui, live = run_set(world, ui=ui, points=[[8, 2]])
    assert result["ok"] is False and "the value field reads '12', not '2'" in result["error"]
    assert world.field is None


def test_set_track_automation_field_left_open_is_reported():
    world = AutomationWorld()
    ui = FakeAutomationUI(world)
    original = ui.op_ta_key

    def enter_keeps_field(key):
        if key == "enter" and world.focus == "field":
            return {"ok": True, "sent": key}
        return original(key)

    ui.op_ta_key = enter_keeps_field
    result, ui, live = run_set(world, ui=ui, points=[[8, 2]])
    assert result["ok"] is False and "Live did not take the value '2'" in result["error"]
    assert world.field is None


def test_set_track_automation_timeline_focus_that_cannot_be_reached_sends_no_key():
    world = AutomationWorld()
    ui = FakeAutomationUI(world)
    ui.op_ta_focus = lambda: {"ok": True, "role": "AXButton", "description": "Browser"}
    result, ui, live = run_set(world, ui=ui, points=[[8, 2]])
    assert result["ok"] is False
    assert "does not have keyboard focus" in result["error"]
    assert not [c for c in ui.calls if c["op"] == "ta_key" and c["key"] in ("enter", "digit")]


def test_set_track_automation_automation_mode_unreadable_or_stuck():
    world = AutomationWorld()
    ui = FakeAutomationUI(world)
    ui.op_ta_automation_mode = lambda on=None: {"ok": True, "before": None, "after": None}
    result, _, _ = run_set(world, ui=ui)
    assert result["ok"] is False and "could not read whether Automation Mode is on" in result["error"]
    world = AutomationWorld()
    ui = FakeAutomationUI(world)
    ui.op_ta_automation_mode = lambda on=None: {"ok": True, "before": False, "after": False}
    result, _, _ = run_set(world, ui=ui)
    assert result["ok"] is False and "Automation Mode did not turn on" in result["error"]


def test_set_track_automation_marker_that_does_not_move_is_refused():
    world = AutomationWorld()
    live = FakeAutomationLive(world)
    original = live.send_command

    def stuck(name, params=None):
        if name == "set_song_time":
            return {"time": world.playhead}
        return original(name, params)

    live.send_command = stuck
    result = ta.set_track_automation("Drums", "volume", [[8, 2]], driver=FakeAutomationUI(world),
                                     live=live, sleep=lambda s: None, timeout=0.0, interval=0.0)
    assert result["ok"] is False and "playhead did not move to beat 8" in result["error"]
