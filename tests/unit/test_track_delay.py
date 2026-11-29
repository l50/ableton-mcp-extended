"""Track Delay tools: get_track_delay and set_track_delay, with Live's mixer faked.

The socket, the accessibility driver and the screen are all fakes
(tests/unit/track_delay_fakes.py); tests/conftest.py blocks osascript and
screencapture for the whole session.
"""

import json
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))

from MCP_Server import live_track_delay as td  # noqa: E402
from MCP_Server import live_ui_state  # noqa: E402
from tests.unit.track_delay_fakes import FakeMixerUI, FakeTracks  # noqa: E402


def setting(ui, track=2, ms=-15.0, **kw):
    return td.set_track_delay(track, ms, driver=ui, live=FakeTracks(), armed_reader=lambda: [], **kw)


def getting(ui, track=2, **kw):
    return td.get_track_delay(track, driver=ui, live=FakeTracks(), armed_reader=lambda: [], **kw)


def view_of(ui):
    return (ui.mixer_visible, ui.section_shown, ui.unit)


# ── the value Live shows, never the value asked for ─────────────


def test_set_types_the_value_and_returns_what_live_shows():
    ui = FakeMixerUI(delays={2: 3.0})
    result = setting(ui, ms=-15.0)
    assert result["ok"] is True
    assert result["requested_ms"] == -15.0
    assert result["delay_ms"] == -15.0
    assert result["delay_before_ms"] == 3.0
    assert result["changed"] is True
    assert result["track"] == {"number": 2, "name": "Bass"}
    assert ui.typed == [(2, "-15")]
    assert ui.delays[2] == -15.0


def test_the_shown_value_is_returned_when_live_rounds_the_request():
    ui = FakeMixerUI()
    result = setting(ui, ms=-15.004)
    assert result["ok"] is True
    assert result["requested_ms"] == -15.004
    assert result["delay_ms"] == -15.0
    assert result["shown_text"] == "-15.00 ms"
    assert result["delay_ms"] != result["requested_ms"]


def test_a_read_back_that_differs_beyond_the_tolerance_fails_plainly():
    ui = FakeMixerUI(typed_shows={"-15": -14.0})
    result = setting(ui, ms=-15.0)
    assert result["ok"] is False
    assert result["delay_ms"] == -14.0
    assert "differs from the request by more than 0.01 ms" in result["error"]
    assert "-14" in result["error"] and "-15" in result["error"]


def test_mismatch_just_inside_and_just_outside_the_tolerance():
    inside = setting(FakeMixerUI(typed_shows={"-15": -15.01}, step=0.001), ms=-15.0)
    assert inside["ok"] is True
    outside = setting(FakeMixerUI(typed_shows={"-15": -15.02}, step=0.001), ms=-15.0)
    assert outside["ok"] is False
    assert setting(FakeMixerUI(typed_shows={"-15": -15.4}), ms=-15.0, tolerance_ms=0.5)["ok"] is True


def test_a_write_live_ignored_is_a_mismatch_not_a_success():
    ui = FakeMixerUI(delays={2: 2.0}, ignore_typing=True)
    result = setting(ui, ms=-15.0)
    assert result["ok"] is False
    assert result["delay_ms"] == 2.0
    assert result["changed"] is False


def test_get_reads_the_field_and_changes_nothing():
    ui = FakeMixerUI(delays={2: -7.25})
    result = getting(ui)
    assert result["ok"] is True
    assert result["delay_ms"] == -7.25
    assert result["unit_shown"] == "ms"
    assert ui.typed == []
    assert ui.delays == {2: -7.25}


def test_get_by_track_name():
    ui = FakeMixerUI(delays={1: 4.0})
    assert getting(ui, track="drums")["delay_ms"] == 4.0


# ── samples are not milliseconds ─────────────────────────────────


@pytest.mark.parametrize(
    "text,value,unit",
    [
        ("-15.00 ms", -15.0, "ms"),
        ("-15 ms", -15.0, "ms"),
        ("−15.5 ms", -15.5, "ms"),
        ("+3.25 ms", 3.25, "ms"),
        ("0 ms", 0.0, "ms"),
        ("-661 smp", -661.0, "samples"),
        ("12 samples", 12.0, "samples"),
        ("0,50 ms", 0.5, "ms"),
    ],
)
def test_field_text_is_read_with_its_unit(text, value, unit):
    parsed = td.parse_field_text(text)
    assert (parsed["value"], parsed["unit"]) == (value, unit)


@pytest.mark.parametrize("text", ["-15.00", "", None, "fast", "15 furlongs", "ms"])
def test_field_text_with_no_unit_or_nonsense_is_refused(text):
    with pytest.raises(td.TrackDelayError):
        td.parse_field_text(text)


def test_a_field_showing_samples_is_never_read_as_milliseconds():
    ui = FakeMixerUI(delays={2: -15.0}, unit="samples")
    result = getting(ui)
    assert result["ok"] is True
    assert result["delay_ms"] == pytest.approx(-15.0, abs=0.03)
    assert result["delay_ms"] != -661
    assert result["unit_shown"] == "ms"
    assert view_of(ui) == (True, True, "samples")          # the unit is put back
    assert result["view"]["restored"] is True


def test_set_in_a_samples_field_switches_to_ms_types_and_puts_the_unit_back():
    ui = FakeMixerUI(unit="samples")
    result = setting(ui, ms=-15.0)
    assert result["ok"] is True
    assert result["delay_ms"] == -15.0
    assert ui.typed == [(2, "-15")]
    assert view_of(ui) == (True, True, "samples")
    assert result["view"]["changed"] == ["unit"]


def test_a_field_that_will_not_switch_to_ms_is_refused_not_guessed():
    ui = FakeMixerUI(delays={2: -15.0}, unit="samples", refuse_unit_switch=True)
    result = getting(ui)
    assert result["ok"] is False
    assert "delay_ms" not in result
    assert "samples to milliseconds" in result["error"]
    assert setting(ui, ms=-15.0)["ok"] is False
    assert ui.typed == []


def test_a_field_with_no_unit_in_its_text_is_refused():
    result = getting(FakeMixerUI(unitless=True))
    assert result["ok"] is False and "no unit" in result["error"]


# ── the view is put back, on success and on failure ──────────────


def test_a_hidden_section_and_mixer_are_shown_and_put_back():
    ui = FakeMixerUI(delays={2: 1.5}, mixer_visible=False, section_shown=False)
    result = getting(ui)
    assert result["ok"] is True and result["delay_ms"] == 1.5
    assert view_of(ui) == (False, False, "ms")
    assert result["view"]["restored"] is True
    assert result["view"]["before"] == {"mixer": False, "section": False, "unit": "ms"}
    assert sorted(result["view"]["changed"]) == ["mixer", "section"]


def test_the_view_is_put_back_after_a_failed_write():
    ui = FakeMixerUI(
        mixer_visible=False, section_shown=False, unit="samples", typed_shows={"-15": -9.0}
    )
    result = setting(ui, ms=-15.0)
    assert result["ok"] is False
    assert view_of(ui) == (False, False, "samples")
    assert result["view"]["restored"] is True
    assert result["clean"] is True


def test_the_view_is_put_back_when_the_typing_step_itself_fails():
    ui = FakeMixerUI(section_shown=False, unit="samples", type_error="the field would not take focus")
    result = setting(ui, ms=-15.0)
    assert result["ok"] is False
    assert "would not take focus" in result["error"]
    assert view_of(ui) == (True, False, "samples")
    assert result["view"]["restored"] is True


def test_a_view_that_could_not_be_put_back_is_reported_and_is_not_ok():
    ui = FakeMixerUI(section_shown=False, restore_fails=True)
    result = getting(ui)
    assert view_of(ui) == (True, True, "ms")
    assert result["view"]["restored"] is False
    assert result["view"]["problems"]
    assert result["ok"] is False and result["clean"] is False
    assert "not left as it was found" in result["error"] or "section" in result["error"]


def test_an_edit_field_left_open_is_closed_and_read_back():
    ui = FakeMixerUI(edit_left_open=True)
    result = setting(ui, ms=-15.0)
    assert result["edit_field_open"] is False
    assert ui.editing is False
    assert "delay_abandon" in ui.ops()
    assert result["ok"] is True and result["clean"] is True


def test_an_edit_field_that_will_not_close_makes_the_call_fail():
    ui = FakeMixerUI(edit_left_open=True, edit_stuck=True)
    result = setting(ui, ms=-15.0)
    assert result["edit_field_open"] is True
    assert result["ok"] is False and result["clean"] is False
    assert "edit field is still open" in " ".join(result["warnings"])


def test_a_transport_that_changed_makes_the_call_fail():
    ui = FakeMixerUI(start_playing_on_type=True)
    result = setting(ui, ms=-15.0)
    assert result["transport_unchanged"] is True      # the clean-up stops playback a click started
    ui2 = FakeMixerUI(start_playing_on_type=True, stop_fails=True)
    bad = setting(ui2, ms=-15.0)
    assert bad["ok"] is False and bad["transport_unchanged"] is not True


def test_the_selection_step_runs_and_leaves_no_time_selection():
    ui = FakeMixerUI(selection=True)
    result = setting(ui, ms=-15.0)
    assert result["selection_cleared"] is True
    assert ui.selection is False


def test_a_missing_strip_or_field_is_an_error_naming_it():
    assert "no strip for track 'Bass'" in setting(FakeMixerUI(no_strip=True))["error"]
    assert "Track Delay field was not found" in setting(FakeMixerUI(no_field=True))["error"]
    assert "unreadable" not in setting(FakeMixerUI(state_error="the mixer could not be read"))["error"]


# ── the guard and the arguments ──────────────────────────────────


@pytest.mark.parametrize(
    "state",
    [{"key_map": True}, {"midi_map": True}, {"playing": True}, {"recording": True},
     {"dialogs": [{"name": "Preferences", "subrole": "AXDialog", "modal": True, "sheets": 0,
                   "texts": [], "buttons": []}]}],
)
def test_both_tools_refuse_in_an_unsafe_state_and_click_nothing(state):
    for call in (setting, getting):
        ui = FakeMixerUI(**state)
        with pytest.raises(live_ui_state.UnsafeUIState):
            call(ui)
        assert ui.clicks() == []
        assert ui.typed == []


def test_the_guard_runs_before_any_driver_op_that_changes_anything():
    ui = FakeMixerUI(key_map=True)
    with pytest.raises(live_ui_state.UnsafeUIState):
        setting(ui)
    assert ui.ops() == ["ui_state"]


@pytest.mark.parametrize("ms", [True, "5", None, float("nan"), float("inf"), -100.5, 100.5, [1]])
def test_a_bad_value_refuses_before_touching_live(ms):
    ui = FakeMixerUI()
    with pytest.raises(ValueError):
        setting(ui, ms=ms)
    assert ui.calls == []


@pytest.mark.parametrize("track,message", [(9, "does not exist"), ("Nope", "no track is named"),
                                           (True, "must be a 1-based number"), (2.5, "must be a 1-based number")])
def test_a_bad_track_refuses_before_touching_live(track, message):
    ui = FakeMixerUI()
    with pytest.raises(ValueError, match=message):
        td.get_track_delay(track, driver=ui, live=FakeTracks(), armed_reader=lambda: [])
    assert ui.calls == []


def test_two_tracks_with_one_name_must_be_addressed_by_number():
    live = FakeTracks(names=["Gtr", "Gtr", "Bass"])
    with pytest.raises(ValueError, match="2 tracks are named 'Gtr' \\(tracks 1, 2\\)"):
        td.get_track_delay("gtr", driver=FakeMixerUI(), live=live, armed_reader=lambda: [])
    assert td.get_track_delay(2, driver=FakeMixerUI(delays={2: 1.0}), live=live,
                              armed_reader=lambda: [])["delay_ms"] == 1.0


def test_limits_of_the_range_are_accepted():
    for ms in (td.MIN_MS, td.MAX_MS, 0, 0.0):
        assert setting(FakeMixerUI(), ms=ms)["ok"] is True


def test_the_text_typed_for_a_value():
    assert [td.format_ms(v) for v in (-15, -15.5, 0, -0.0, 3.25, -0.00001, 12.34567)] == [
        "-15", "-15.5", "0", "0", "3.25", "0", "12.3457"]


# ── the MCP tools ────────────────────────────────────────────────


@pytest.fixture
def tool_env(monkeypatch):
    from MCP_Server.tools import track_delay as tool

    ui = FakeMixerUI(delays={2: 5.0})
    monkeypatch.setattr(live_ui_state, "_default_driver", lambda: ui)
    monkeypatch.setattr(td, "_default_live", lambda: FakeTracks())
    monkeypatch.setattr(tool, "armed_tracks_reader", lambda: [])
    return tool, ui


def test_the_tools_reply_with_json(tool_env):
    tool, ui = tool_env
    reply = json.loads(tool.set_track_delay(None, 2, -15.0))
    assert reply["ok"] is True and reply["delay_ms"] == -15.0
    assert json.loads(tool.get_track_delay(None, "bass"))["delay_ms"] == -15.0


def test_the_tools_turn_every_failure_into_a_json_error(tool_env):
    tool, ui = tool_env
    bad = json.loads(tool.set_track_delay(None, 99, -15.0))
    assert bad["ok"] is False and "Error setting Track Delay" in bad["error"]
    ui.key_map = True
    refused = json.loads(tool.get_track_delay(None, 2))
    assert refused["ok"] is False and "Key Map mode is on" in refused["error"]


def test_the_tool_descriptions_state_the_individual_track_export_gotcha():
    from MCP_Server.tools import track_delay as tool

    for fn in (tool.set_track_delay, tool.get_track_delay):
        assert "individual-track export" in fn.__doc__
        assert "never the value asked for" in fn.__doc__
