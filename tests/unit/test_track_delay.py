"""Track Delay tools: get_track_delay and set_track_delay, with Live's mixer faked.

The socket, the accessibility driver and the screen are all fakes
(tests/unit/track_delay_fakes.py); tests/conftest.py blocks osascript and
screencapture for the whole session.
"""

import json
import os
import subprocess
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))

from MCP_Server import live_export  # noqa: E402
from MCP_Server import live_track_delay as td  # noqa: E402
from MCP_Server import live_ui_state  # noqa: E402
from tests.unit.track_delay_fakes import FakeMixerUI, FakeTracks  # noqa: E402


def setting(ui, track=2, ms=-15.0, live=None, **kw):
    return td.set_track_delay(track, ms, driver=ui, live=live or FakeTracks(),
                              armed_reader=lambda: [], **kw)


def getting(ui, track=2, live=None, **kw):
    return td.get_track_delay(track, driver=ui, live=live or FakeTracks(),
                              armed_reader=lambda: [], **kw)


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


def test_the_shown_value_is_returned_not_the_request():
    ui = FakeMixerUI()
    result = setting(ui, ms=-15.123)
    assert result["ok"] is True
    assert result["requested_ms"] == -15.123
    assert result["delay_ms"] == pytest.approx(-15.123, abs=1e-6)
    assert result["delay_ms"] != result["requested_ms"]      # Live keeps a 32-bit float
    assert result["shown_text"] == "-15.12"                   # and shows two decimals


def test_a_read_back_that_differs_beyond_the_tolerance_fails_plainly():
    ui = FakeMixerUI(typed_shows={"-15": -14.0})
    result = setting(ui, ms=-15.0)
    assert result["ok"] is False
    assert result["delay_ms"] == -14.0
    assert "differs from the request by more than 0.001 ms" in result["error"]
    assert "-14" in result["error"] and "-15" in result["error"]


def test_mismatch_just_inside_and_just_outside_the_tolerance():
    inside = setting(FakeMixerUI(typed_shows={"-15": -15.0009}, step=0.0001), ms=-15.0)
    assert inside["ok"] is True
    outside = setting(FakeMixerUI(typed_shows={"-15": -15.002}, step=0.0001), ms=-15.0)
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


def test_the_end_of_the_range_shows_no_decimals_and_is_read():
    assert getting(FakeMixerUI(delays={2: 1000.0}))["delay_ms"] == 1000.0
    assert setting(FakeMixerUI(), ms=-1000.0)["delay_ms"] == -1000.0


# ── samples are not milliseconds ─────────────────────────────────


@pytest.mark.parametrize(
    "text,value",
    [("-15.00", -15.0), ("-15", -15.0), ("−15.5", -15.5), ("+3.25", 3.25), ("0", 0.0),
     ("-661", -661.0), ("1000", 1000.0), ("0,50", 0.5), (".5", 0.5)],
)
def test_the_fields_number_is_read(text, value):
    assert td.parse_shown_number(text) == value


@pytest.mark.parametrize("text", ["", None, "fast", "15 ms", "ms", "1.2.3"])
def test_a_text_that_is_not_a_bare_number_is_refused(text):
    with pytest.raises(td.TrackDelayError):
        td.parse_shown_number(text)


def test_a_field_showing_samples_is_never_read_as_milliseconds():
    ui = FakeMixerUI(delays={2: -15.0}, unit="samples")
    result = getting(ui)
    assert result["ok"] is True
    assert result["delay_ms"] == pytest.approx(-15.0)
    assert result["delay_ms"] != -661.5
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
    assert "did not change to ms" in result["error"]
    assert setting(ui, ms=-15.0)["ok"] is False
    assert ui.typed == []


def test_a_field_whose_unit_cannot_be_read_is_refused():
    result = getting(FakeMixerUI(unit_unreadable=True))
    assert result["ok"] is False and "could not tell which unit" in result["error"]


def test_a_unit_put_back_that_changed_the_value_is_reported():
    ui = FakeMixerUI(delays={2: -15.0}, unit="samples", unit_drift=0.01)
    result = getting(ui)
    assert result["view"]["restored"] is False
    assert "before and holds" in " ".join(result["view"]["problems"])
    assert result["ok"] is False and result["clean"] is False


def test_a_text_and_a_value_that_disagree_are_not_trusted():
    result = getting(FakeMixerUI(delays={2: -15.0}, text_override="-9.00"))
    assert result["ok"] is False and "they disagree" in result["error"]
    bad = getting(FakeMixerUI(delays={2: -15.0}, value_override=None, text_override="n/a"))
    assert bad["ok"] is False and "not a number" in bad["error"]


def test_a_value_that_is_not_a_number_is_refused():
    result = getting(FakeMixerUI(delays={2: -15.0}, value_override=float("nan")))
    assert result["ok"] is False and "no readable value" in result["error"]


# ── the view is put back, on success and on failure ──────────────


def test_a_hidden_section_and_mixer_are_shown_and_put_back():
    ui = FakeMixerUI(delays={2: 1.5}, mixer_visible=False, section_shown=False)
    result = getting(ui)
    assert result["ok"] is True and result["delay_ms"] == 1.5
    assert view_of(ui) == (False, False, "ms")
    assert result["view"]["restored"] is True
    assert result["view"]["before"] == {"mixer": False, "section": False, "unit": "ms"}
    assert sorted(result["view"]["changed"]) == ["mixer", "section"]


def test_a_hidden_section_alone_is_shown_and_put_back():
    ui = FakeMixerUI(delays={2: 1.5}, section_shown=False)
    result = getting(ui)
    assert result["delay_ms"] == 1.5
    assert view_of(ui) == (True, False, "ms")
    assert result["view"]["changed"] == ["section"]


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


def test_a_view_op_that_raises_while_putting_back_is_reported():
    class Dies(FakeMixerUI):
        def op_delay_view(self, track_name, occurrence, mixer=None, section=None, unit=None):
            if section is False:
                raise RuntimeError("System Events timed out")
            return super().op_delay_view(track_name, occurrence, mixer, section, unit)

    result = getting(Dies(section_shown=False))
    assert result["view"]["restored"] is False
    assert "System Events timed out" in " ".join(result["view"]["problems"])


# ── keyboard focus, edit fields, selection and transport ─────────


def test_keyboard_focus_moves_to_the_mixer_on_typing_and_is_put_back():
    ui = FakeMixerUI(focus_group="Arrangement")
    result = setting(ui, ms=-15.0)
    assert ui.focus_group == "Arrangement"
    assert result["focus"] == {"before": "arrangement", "after": "arrangement", "restored": True}
    assert ui.nav_log == ["Arrangement View"]


def test_keyboard_focus_that_was_on_the_session_view_goes_back_there():
    ui = FakeMixerUI(focus_group="Session")
    result = setting(ui, ms=-15.0)
    assert ui.focus_group == "Session"
    assert result["focus"]["restored"] is True


def test_get_does_not_move_focus():
    ui = FakeMixerUI(focus_group="Arrangement")
    result = getting(ui)
    assert result["focus"] == {"before": "arrangement", "restored": True, "after": "arrangement"}
    assert ui.nav_log == []


def test_focus_that_cannot_be_put_back_makes_the_call_not_clean():
    ui = FakeMixerUI(focus_group="Arrangement", focus_stays=True)
    result = setting(ui, ms=-15.0)
    assert result["focus"]["restored"] is False
    assert result["clean"] is False and result["ok"] is False
    assert "keyboard focus is on 'mixer', was on 'arrangement'" in " ".join(result["warnings"])


def test_focus_that_was_somewhere_only_a_person_can_put_back_is_reported():
    ui = FakeMixerUI(focus_group="Browser")
    result = setting(ui, ms=-15.0)
    assert result["focus"]["restored"] is False
    assert "only the Arrangement and Session views can be put back" in " ".join(result["warnings"])


def test_an_edit_field_left_open_is_closed_and_read_back():
    ui = FakeMixerUI(edit_left_open=True)
    result = setting(ui, ms=-15.0)
    assert result["edit_field_open"] is False
    assert ui.editing is False
    assert "delay_abandon" in ui.ops()
    assert result["ok"] is False                       # the value was unreadable while it was open
    assert "an edit field is open" in result["error"]
    assert result["clean"] is True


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
    assert "stop_transport" in ui.ops()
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
    assert "mixer could not be read" in setting(FakeMixerUI(state_error="the mixer could not be read"))["error"]


def test_strips_that_cannot_be_matched_to_tracks_are_refused():
    result = setting(FakeMixerUI(strip_count=2))
    assert result["ok"] is False
    assert "shows 2 strip(s) named 'Bass'" in result["error"]
    assert FakeMixerUI().typed == []


# ── addressing tracks ────────────────────────────────────────────


def test_two_tracks_with_one_name_must_be_addressed_by_number():
    live = FakeTracks(names=["Gtr", "Gtr", "Bass"])
    with pytest.raises(ValueError, match="2 tracks are named 'Gtr' \\(tracks 1, 2\\)"):
        td.get_track_delay("gtr", driver=FakeMixerUI(names=live.names), live=live, armed_reader=lambda: [])
    ui = FakeMixerUI(names=["Gtr", "Gtr", "Bass"])
    resolved = td.resolve_track(live, 2)
    assert (resolved["occurrence"], resolved["same_name"]) == (1, 2)
    assert ui is not None


def test_a_return_or_master_name_counts_among_the_strips_of_that_name():
    live = FakeTracks(names=["A-Reverb", "Bass"])
    resolved = td.resolve_track(live, 1)
    assert resolved["same_name"] == 2 and resolved["occurrence"] == 0
    assert td.resolve_track(live, "Bass")["same_name"] == 1


def test_returns_and_the_master_are_not_tracks_with_a_delay_here():
    with pytest.raises(ValueError, match="no track is named"):
        td.resolve_track(FakeTracks(), "A-Reverb")
    with pytest.raises(ValueError, match="does not exist"):
        td.resolve_track(FakeTracks(), 4)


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


@pytest.mark.parametrize("ms", [True, "5", None, float("nan"), float("inf"), -1000.5, 1000.5, [1]])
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


def test_limits_of_the_range_are_accepted():
    for ms in (td.MIN_MS, td.MAX_MS, 0, 0.0):
        assert setting(FakeMixerUI(), ms=ms)["ok"] is True


def test_the_text_typed_for_a_value():
    assert [td.format_ms(v) for v in (-15, -15.5, 0, -0.0, 3.25, -0.00001, 12.34567)] == [
        "-15", "-15.5", "0", "0", "3.25", "0", "12.3457"]


def test_a_value_that_cannot_be_typed_is_refused(monkeypatch):
    monkeypatch.setattr(td, "format_ms", lambda ms: "1e-05")
    ui = FakeMixerUI()
    result = setting(ui, ms=0.00001)
    assert result["ok"] is False and "is not a value that can be typed" in result["error"]
    assert ui.typed == []


# ── the driver and its script ────────────────────────────────────


def test_the_script_has_the_track_delay_ops_in_front_of_the_ui_ops():
    script = td.build_script()
    assert script.count("function dispatchUi(cmd, p) {") == 1
    assert script.count("function dispatchUiBase(cmd, p) {") == 1
    assert script.index("function tdDispatch") < script.index("function dispatchUi(cmd, p)")
    assert "return dispatchUiBase(cmd, p);" in script
    for op in ("delay_state", "delay_view", "delay_type", "delay_abandon"):
        assert f"'{op}'" in script


def test_the_script_never_uses_the_pasteboard():
    script = td.build_script().lower()
    assert "pasteboard" not in script and "pbcopy" not in script and "clipboard" not in script


def test_a_changed_driver_script_is_refused(monkeypatch):
    monkeypatch.setattr(live_export, "JXA_DRIVER", "function nothing() {}")
    with pytest.raises(td.TrackDelayError, match="dispatchUi was not found"):
        td.build_script()


def test_the_default_driver_runs_the_swapped_script(monkeypatch):
    seen = {}

    def fake_run(argv, **kwargs):
        seen["argv"] = argv
        return subprocess.CompletedProcess(argv, 0, stdout='{"ok": true}', stderr="")

    monkeypatch.setattr(td.subprocess, "run", fake_run)
    reply = td.default_driver().call("delay_state", track_name="Bass", occurrence=0)
    assert reply["ok"] is True
    argv = seen["argv"]
    assert argv[0] == "osascript" and live_export.JXA_DRIVER not in argv
    assert argv[argv.index("-e") + 1] == td.build_script()
    assert json.loads(argv[-1])["op"] == "delay_state"


# ── the MCP tools ────────────────────────────────────────────────


@pytest.fixture
def tool_env(monkeypatch):
    from MCP_Server.tools import track_delay as tool

    ui = FakeMixerUI(delays={2: 5.0})
    monkeypatch.setattr(td, "default_driver", lambda: ui)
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


# ── failures of the checks themselves ────────────────────────────


def test_the_default_live_is_the_remote_script_connection(monkeypatch):
    from MCP_Server import connection

    sentinel = object()
    monkeypatch.setattr(connection, "get_ableton_connection", lambda: sentinel)
    assert td._default_live() is sentinel


def test_a_unit_switch_that_reports_success_but_does_nothing_is_refused():
    class Lies(FakeMixerUI):
        def op_delay_view(self, track_name, occurrence, mixer=None, section=None, unit=None):
            return {"ok": True, "changed": []}

    result = getting(Lies(unit="samples"))
    assert result["ok"] is False
    assert "would not switch from samples to milliseconds" in result["error"]


def test_a_field_that_is_in_samples_when_read_is_refused_as_not_milliseconds():
    state = FakeMixerUI(unit="samples").op_delay_state("Bass", 0)
    with pytest.raises(td.TrackDelayError, match="not milliseconds"):
        td._field(td._Run("t", {"number": 2, "name": "Bass", "occurrence": 0, "same_name": 1},
                          None, None), state)


@pytest.mark.parametrize("breaks", ["abandon", "focus", "playback"])
def test_a_check_that_cannot_run_is_reported_not_swallowed(breaks, monkeypatch):
    ui = FakeMixerUI(edit_left_open=True, focus_group="Arrangement")
    real_read = live_ui_state.read_ui_state
    calls = {"n": 0}

    if breaks == "abandon":
        original = ui.op_delay_state

        def op(track_name, occurrence):
            if ui.typed:
                calls["n"] += 1
                if calls["n"] == 2:           # the first is the read after typing
                    raise RuntimeError("System Events timed out")
            return original(track_name, occurrence)

        ui.op_delay_state = op
    else:
        def read(driver=None, armed_reader=None):
            calls["n"] += 1
            if (breaks == "focus" and calls["n"] == 3) or (breaks == "playback" and calls["n"] == 2):
                raise RuntimeError("System Events timed out")
            return real_read(driver, armed_reader)

        monkeypatch.setattr(live_ui_state, "read_ui_state", read)
        monkeypatch.setattr(td.live_ui_state, "read_ui_state", read)
    result = setting(ui, ms=-15.0)
    joined = " ".join(result["warnings"])
    assert "timed out" in joined
    if breaks == "abandon":
        assert result["edit_field_open"] is None
    if breaks == "focus":
        assert result["focus"]["restored"] is False
        assert result["clean"] is False
    if breaks == "playback":
        assert "could not check whether playback started" in joined
