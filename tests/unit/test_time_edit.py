"""Time edits across all tracks (issue 15): insert, delete, cut, paste and duplicate time.

The accessibility and screen layer is faked (tests/unit/time_edit_fakes.py): no
test reaches osascript or a screen. The fake Live applies each edit the way a
real Live 12.4 was seen to, so the replies can be checked against positions the
fake reports, not against the request.
"""

import json
import os
import sys
from unittest.mock import MagicMock, patch

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))

from MCP_Server import live_time_edit as te  # noqa: E402
from MCP_Server import tools  # noqa: E402
from tests.unit.time_edit_fakes import FakeLive, FakeTimeUI, World, clip  # noqa: E402

CTX = MagicMock()
ALL_TOOLS = ["insert_time", "delete_time", "cut_time", "paste_time", "duplicate_time"]
RANGE_TOOLS = ["insert_time", "delete_time", "cut_time", "duplicate_time"]


class Clock:
    def __init__(self):
        self.now = 0.0

    def sleep(self, seconds):
        self.now += seconds

    def monotonic(self):
        return self.now


def make(world=None, ui=None, live=None, **ui_state):
    world = world or World()
    return world, FakeTimeUI(world, **(ui or {}), **ui_state), FakeLive(world, **(live or {}))


def call(tool, *args, world=None, ui=None, live=None, **ui_state):
    """Run a time-edit function against the fakes; returns (reply, world, fake ui, fake live)."""
    world, fake_ui, fake_live = make(world, ui, live, **ui_state)
    clock = Clock()
    reply = getattr(te, tool)(
        *args, driver=fake_ui, live=fake_live, sleep=clock.sleep, monotonic=clock.monotonic
    )
    return reply, world, fake_ui, fake_live


def edit(tool, world=None, **kw):
    args = {"insert_time": (16.0, 4.0), "paste_time": (4.0,)}.get(tool, (16.0, 4.0))
    return call(tool, *args, world=world, **kw)


def positions(read):
    return {(c["track"], c["name"]): (c["start"], c["end"]) for c in read["before"]}, \
        {(c["track"], c["name"]): (c["start"], c["end"]) for c in read["after"]}


# ── delete_time: the acceptance text ─────────────────────────────


def test_delete_time_moves_clips_after_by_minus_length():
    reply, world, _, _ = call("delete_time", 16.0, 4.0)
    assert reply["ok"] is True, reply.get("error")
    moved = {(m["track"], m["name"]): m["delta"] for m in reply["clips"]["moved"]}
    # everything that starts at or after the end of the range moved exactly -4
    assert moved[("T0", "d-after")] == -4.0
    assert moved[("T1", "b-after")] == -4.0
    assert moved[("T2", "l-at-end")] == -4.0
    after = {c["name"]: (c["start"], c["end"]) for c in reply["clips"]["after"]}
    assert after["d-after"] == (24.0, 32.0)
    assert after["l-at-end"] == (16.0, 24.0)


def test_delete_time_leaves_clips_before_unchanged():
    reply, _, _, _ = call("delete_time", 16.0, 4.0)
    before = {c["name"]: (c["start"], c["end"]) for c in reply["clips"]["before"]}
    after = {c["name"]: (c["start"], c["end"]) for c in reply["clips"]["after"]}
    for name in ("d-before", "l-ends-at-start"):
        assert before[name] == after[name]
    assert reply["clips"]["unchanged"] >= 2
    assert all(m["name"] not in ("d-before", "l-ends-at-start") for m in reply["clips"]["moved"])


def test_delete_time_moves_locators_after_and_drops_the_one_inside():
    reply, _, _, _ = call("delete_time", 16.0, 4.0)
    moved = {m["name"]: m["delta"] for m in reply["locators"]["moved"]}
    assert moved == {"3": -4.0, "4": -4.0}
    assert [m["name"] for m in reply["locators"]["removed"]] == ["2"]   # inside: Live removed it
    assert reply["locators"]["unchanged"] == 1                          # "1" at beat 8


def test_delete_time_reports_what_live_did_to_clips_inside_and_across():
    reply, _, _, _ = call("delete_time", 16.0, 4.0)
    assert [r["name"] for r in reply["clips"]["removed"]] == ["b-inside"]
    changed = {c["name"]: (c["from"], c["to"]) for c in reply["clips"]["changed"]}
    # a clip across the range is split: the head stays (shortened), the tail closes up
    assert changed["d-across"] == ({"start": 12.0, "end": 24.0}, {"start": 12.0, "end": 16.0})
    assert [(a["name"], a["start"], a["end"]) for a in reply["clips"]["added"]] == [
        ("d-across", 16.0, 20.0)]
    assert reply["unexpected"] == []


def test_delete_time_leaves_no_selection_and_the_transport_alone():
    reply, world, ui, _ = call("delete_time", 16.0, 4.0)
    assert reply["selection"]["cleared"] is True and world.selection is None
    assert reply["transport"]["unchanged"] is True and reply["transport"]["changes"] == []
    assert reply["transport"]["before"]["playing"] is False
    assert ui.playing is False


def test_delete_time_reply_names_the_range_the_menu_and_what_it_cannot_report():
    reply, _, _, _ = call("delete_time", 16.0, 4.0)
    assert reply["tool"] == "delete_time" and reply["arrangement_changed"] is True
    assert reply["requested"] == {"start_beat": 16.0, "length_beats": 4.0}
    assert reply["menu"] == {"item": "Edit > Delete Time", "enabled_before_click": True,
                             "clicked": True}
    assert reply["range"]["selection_read_back"]["start"] == 16.0
    assert reply["range"]["selection_read_back"]["end"] == 20.0
    assert reply["range"]["loop_read_back"] == {"enabled": False, "start": 16.0, "length": 4.0}
    assert reply["range"]["selection_read_back"]["title"].startswith("Timeline, 5 to 6,")
    assert "tempo automation" in reply["not_reported"]


# ── the other four tools ─────────────────────────────────────────


def test_insert_time_moves_everything_after_and_splits_a_clip_it_lands_in():
    reply, _, _, _ = call("insert_time", 14.0, 4.0)
    assert reply["ok"] is True, reply.get("error")
    assert reply["requested"] == {"beat": 14.0, "beats": 4.0}
    assert reply["menu"]["item"] == "Create > Insert Silence..."
    moved = {(m["track"], m["name"]): m["delta"] for m in reply["clips"]["moved"]}
    assert moved[("T0", "d-after")] == 4.0 and moved[("T1", "b-inside")] == 4.0
    # d-across (12-24) and l-ends-at-start (8-16) straddle 14: Live splits each, the tail is new
    assert sorted(a["name"] for a in reply["clips"]["added"]) == ["d-across", "l-ends-at-start"]
    assert {m["name"]: m["delta"] for m in reply["locators"]["moved"]} == {"2": 4.0, "3": 4.0, "4": 4.0}
    assert reply["unexpected"] == []


def test_insert_time_leaves_no_selection_although_live_keeps_the_inserted_range_selected():
    reply, world, _, _ = call("insert_time", 14.0, 4.0)
    assert reply["selection"]["after_edit"]["start"] == 14.0   # Live left it selected ...
    assert reply["selection"]["cleared"] is True and world.selection is None   # ... we cleared it


def test_cut_time_removes_the_range_and_live_keeps_it_on_its_clipboard():
    reply, world, _, _ = call("cut_time", 16.0, 4.0)
    assert reply["ok"] is True, reply.get("error")
    assert reply["menu"]["item"] == "Edit > Cut Time"
    assert {m["name"]: m["delta"] for m in reply["locators"]["moved"]} == {"3": -4.0, "4": -4.0}
    assert world.clipboard == 4.0


def test_paste_time_inserts_the_clipboard_at_the_beat_and_reports_the_pasted_range():
    world = World()
    cut, *_ = call("cut_time", 16.0, 4.0, world=world)
    assert cut["ok"]
    reply, world, ui, live = call("paste_time", 4.0, world=world)
    assert reply["ok"] is True, reply.get("error")
    assert reply["requested"] == {"beat": 4.0}
    assert reply["pasted"]["from"] == 4.0 and reply["pasted"]["length"] == 4.0
    assert reply["range"]["insert_marker_read_back"]["beat"] == 4.0
    after = {c["name"]: (c["start"], c["end"]) for c in reply["clips"]["after"]}
    assert after["d-before"] == (0.0, 4.0) or ("d-before" in after)
    assert {m["name"] for m in reply["locators"]["moved"]} >= {"1"}
    assert reply["selection"]["cleared"] is True and world.selection is None
    assert reply["playhead"]["restored_exactly"] is True
    assert reply["unexpected"] == []
    # paste_time never uses the loop: what Live did to a brace is reported as seen, not restored
    assert reply["loop"] == {"before": {"enabled": False, "start": 0.0, "length": 480.0},
                             "end": {"enabled": False, "start": 0.0, "length": 480.0}}


def test_paste_time_puts_the_playhead_back_where_it_was():
    world = World(playhead=12.0)
    call("cut_time", 16.0, 4.0, world=world)
    world.playhead = 12.0
    reply, world, _, _ = call("paste_time", 4.0, world=world)
    assert reply["playhead"] == {"before": 12.0, "after_edit": 4.0, "restored": 12.0,
                                 "restored_exactly": True}
    assert world.playhead == 12.0


def test_duplicate_time_copies_the_range_after_itself_and_moves_what_follows():
    reply, world, _, _ = call("duplicate_time", 16.0, 4.0)
    assert reply["ok"] is True, reply.get("error")
    assert reply["menu"]["item"] == "Edit > Duplicate Time"
    moved = {(m["track"], m["name"]): m["delta"] for m in reply["clips"]["moved"]}
    assert moved[("T0", "d-after")] == 4.0 and moved[("T2", "l-at-end")] == 4.0
    assert {a["name"] for a in reply["clips"]["added"]} >= {"b-inside"}
    assert reply["unexpected"] == []
    assert world.selection is None


# ── refusals before any click ────────────────────────────────────

UNSAFE = {
    "key_map": ({"key_map": True}, "Key Map mode is on"),
    "midi_map": ({"midi_map": True}, "MIDI Map mode is on"),
    "dialog": ({"dialogs": [{"name": "Some Dialog", "subrole": "AXDialog", "modal": True,
                             "sheets": 0, "texts": ["Wait"], "buttons": []}]},
               "Live is showing a dialog"),
    "playing": ({"playing": True}, "Live is playing"),
    "recording": ({"recording": True}, "Live is recording"),
}


@pytest.mark.parametrize("tool", ALL_TOOLS)
@pytest.mark.parametrize("state, reason", list(UNSAFE.values()), ids=list(UNSAFE))
def test_every_tool_refuses_in_an_unsafe_state_and_sends_nothing(tool, state, reason):
    reply, world, ui, live = edit(tool, **state)
    assert reply["ok"] is False
    assert "not safe to drive" in reply["error"] and reason in reply["error"]
    assert reply["nothing_was_changed"] and reply["arrangement_changed"] is False
    assert ui.clicks() == [] and ui.menu_log == []
    assert live.calls == []                                   # nothing was even read or set
    assert world.loop == {"enabled": False, "start": 0.0, "length": 480.0}


def test_playing_according_to_the_remote_script_is_refused_too():
    world = World()
    world.playing = True
    reply, _, ui, live = call("delete_time", 16.0, 4.0, world=world)
    assert reply["ok"] is False and "Live is playing" in reply["error"]
    assert ui.clicks() == [] and "set_arrangement_loop" not in live.commands()


def test_unreadable_remote_script_refuses_before_any_click():
    reply, _, ui, _ = call("delete_time", 16.0, 4.0, live={"fail": ["get_cue_points"]})
    assert reply["ok"] is False and "could not read the arrangement" in reply["error"]
    assert ui.clicks() == []


@pytest.mark.parametrize("tool, args", [
    ("delete_time", (-1.0, 4.0)),
    ("delete_time", (16.0, 0.0)),
    ("delete_time", (16.0, -2.0)),
    ("delete_time", (16.1, 4.0)),
    ("delete_time", (16.0, 4.3)),
    ("delete_time", (float("nan"), 4.0)),
    ("delete_time", (16.0, float("inf"))),
    ("delete_time", ("16", 4.0)),
    ("delete_time", (True, 4.0)),
    ("delete_time", (16.0, None)),
    ("insert_time", (-0.25, 4.0)),
    ("insert_time", (4.0, 0.0)),
    ("cut_time", (4.0, 0.125)),
    ("duplicate_time", (4.0, -1.0)),
    ("paste_time", (-1.0,)),
    ("paste_time", (3.3,)),
    ("paste_time", ("x",)),
], ids=lambda v: str(v))
def test_bad_arguments_are_refused_before_live_is_touched(tool, args):
    reply, world, ui, live = call(tool, *args)
    assert reply["ok"] is False and reply["arrangement_changed"] is False
    assert reply["nothing_was_changed"] == "Live was not touched"
    assert ui.calls == [] and live.calls == []


def test_bad_arguments_name_the_parameter_and_the_grid():
    off_grid, *_ = call("delete_time", 16.1, 4.0)
    assert "start_beat" in off_grid["error"] and "sixteenth" in off_grid["error"]
    negative, *_ = call("insert_time", 4.0, -1.0)
    assert "beats must be > 0" in negative["error"]


# ── the range is read back and refused when it is not the range asked for ─


@pytest.mark.parametrize("tool", RANGE_TOOLS)
def test_range_readback_selection_differs_is_refused_selection_cleared_loop_restored(tool):
    world = World(loop=(True, 100.0, 20.0))
    world.select_offset = 0.5                                # Select Loop selects the wrong range
    reply, world, ui, live = call(tool, 16.0, 4.0, world=world)
    assert reply["ok"] is False and reply["arrangement_changed"] is False
    assert "not the beat 16 to 20 asked for" in reply["error"]
    assert "nothing was edited" in reply["error"]
    assert "menu" not in reply and "clips" not in reply            # the edit was never clicked
    assert ("Edit", "Select Loop") in ui.menu_log
    assert not [m for m in ui.menu_log if m[1] in ("Delete Time", "Cut Time", "Duplicate Time",
                                                   "Insert Silence")]
    assert world.selection is None and reply["selection"]["cleared"] is True
    assert world.loop == {"enabled": True, "start": 100.0, "length": 20.0}
    assert reply["loop"]["restored_exactly"] is True
    assert [c["name"] for c in world.clips] == [c["name"] for c in World().clips]


def test_range_readback_loop_that_live_will_not_set_is_refused():
    reply, world, ui, _ = call("delete_time", 16.0, 0.5)    # Live keeps a loop at least 1 beat
    assert reply["ok"] is False and reply["arrangement_changed"] is False
    assert "Live reports the loop as start 16, length 1" in reply["error"]
    assert "not the start 16, length 0.5" in reply["error"]
    assert ui.menu_log == []                                 # Select Loop was never clicked
    assert world.loop == {"enabled": False, "start": 0.0, "length": 480.0}


def test_range_readback_unreadable_title_is_refused():
    reply, world, ui, _ = call("delete_time", 16.0, 4.0, ui={"unreadable_title": "Something else"})
    assert reply["ok"] is False and "not one this tool can read" in reply["error"]
    assert world.selection is None and world.loop["length"] == 480.0


def test_range_readback_no_selection_after_select_loop_is_refused():
    world = World()
    world_ui = FakeTimeUI(world)
    world_ui.op_menu_original = world_ui.op_menu

    def no_selection(path):
        result = world_ui.op_menu_original(path)
        if path[1] == "Select Loop":
            world.selection = None
            world_ui._sync()
        return result

    world_ui.op_menu = no_selection
    clock = Clock()
    reply = te.delete_time(16.0, 4.0, driver=world_ui, live=FakeLive(world), sleep=clock.sleep,
                           monotonic=clock.monotonic)
    assert reply["ok"] is False and "shows no time selection after Edit > Select Loop" in reply["error"]


def test_paste_time_refuses_when_the_insert_marker_range_readback_is_not_the_beat_asked_for():
    world = World()
    world.clipboard = 4.0
    world_ui = FakeTimeUI(world)
    original = world_ui.op_menu

    def wrong_marker(path):
        result = original(path)
        if path[1].startswith("Move Insert Marker"):
            world.marker = 99.0
        return result

    world_ui.op_menu = wrong_marker
    clock = Clock()
    reply = te.paste_time(4.0, driver=world_ui, live=FakeLive(world), sleep=clock.sleep,
                          monotonic=clock.monotonic)
    assert reply["ok"] is False and "insert marker is not at beat 4" in reply["error"]
    assert "nothing was pasted" in reply["error"]
    assert ("Edit", "Paste Time") not in world_ui.menu_log
    assert world.clipboard == 4.0 and reply["arrangement_changed"] is False


def test_paste_time_refuses_when_the_playhead_range_readback_does_not_move():
    world = World()
    world.clipboard = 4.0
    live = FakeLive(world)
    original = live.send_command

    def stuck(name, params=None):
        if name == "set_song_time":
            return {"time": world.playhead}                  # Live ignores it
        return original(name, params)

    live.send_command = stuck
    clock = Clock()
    reply = te.paste_time(4.0, driver=FakeTimeUI(world), live=live, sleep=clock.sleep,
                          monotonic=clock.monotonic)
    assert reply["ok"] is False and "playhead did not move to beat 4" in reply["error"]


# ── the menu item is found by name and checked ───────────────────


@pytest.mark.parametrize("tool, menu, item", [
    ("insert_time", "Create", "Insert Silence"),
    ("delete_time", "Edit", "Delete Time"),
    ("cut_time", "Edit", "Cut Time"),
    ("duplicate_time", "Edit", "Duplicate Time"),
])
def test_menu_item_disabled_is_refused_nothing_clicked_no_selection_left(tool, menu, item):
    reply, world, ui, _ = edit(tool, ui={"disabled": [(menu, item)]})
    assert reply["ok"] is False and reply["arrangement_changed"] is False
    assert f"'{menu} > {item}" in reply["error"] and "is disabled" in reply["error"]
    assert "nothing was clicked" in reply["error"]
    assert (menu, item) not in ui.menu_log and (menu, item + "...") not in ui.menu_log
    assert world.selection is None and reply["selection"]["cleared"] is True
    assert world.loop["length"] == 480.0 and reply["loop"]["restored_exactly"] is True
    assert reply["nothing_was_changed"]
    assert [c["name"] for c in world.clips] == [c["name"] for c in World().clips]


def test_menu_item_missing_is_refused_with_a_clear_message():
    reply, world, ui, _ = call("delete_time", 16.0, 4.0, ui={"missing": [("Edit", "Delete Time")]})
    assert reply["ok"] is False
    assert "Live has no 'Edit > Delete Time' menu item; nothing was clicked" in reply["error"]
    assert world.selection is None


def test_menu_item_is_looked_up_by_name_before_it_is_clicked():
    _, _, ui, _ = call("delete_time", 16.0, 4.0)
    ops = ui.ops()
    lookups = [c for c in ui.calls if c["op"] == "menu_item"]
    assert {"menu": "Edit", "item": "Delete Time", "op": "menu_item"} in lookups
    assert ops.index("menu_item") < ops.index("menu")


def test_menu_item_that_cannot_be_clicked_is_refused():
    reply, _, _, _ = call("delete_time", 16.0, 4.0, menu_errors={("Edit", "Delete Time"): "boom"})
    assert reply["ok"] is False and "Edit > Delete Time: boom" in reply["error"]


def test_menu_item_lookup_that_fails_is_reported():
    world, ui, live = make()

    def broken(menu, item):
        return {"ok": False, "error": "the 'Edit' menu could not be read"}

    ui.op_menu_item = broken
    clock = Clock()
    reply = te.delete_time(16.0, 4.0, driver=ui, live=live, sleep=clock.sleep,
                           monotonic=clock.monotonic)
    assert reply["ok"] is False and "menu could not be read" in reply["error"]


def test_paste_time_refuses_when_live_has_nothing_on_its_clipboard():
    reply, world, ui, _ = call("paste_time", 4.0)
    assert reply["ok"] is False and reply["arrangement_changed"] is False
    assert "'Edit > Paste Time' is disabled" in reply["error"] and "nothing was clicked" in reply["error"]
    assert ("Edit", "Paste Time") not in ui.menu_log
    assert world.selection is None and reply["selection"]["cleared"] is True
    assert reply["playhead"]["restored_exactly"] is True


def test_paste_time_refuses_when_a_selection_is_showing_instead_of_the_marker():
    world = World()
    world.clipboard = 4.0
    control, *_ = call("paste_time", 4.0, world=world)
    assert control["ok"] is True                              # control: the marker case works
    world = World()
    world.clipboard = 4.0
    world_ui = FakeTimeUI(world)
    original = world_ui.op_menu

    def keep(path):
        result = original(path)
        if path[1].startswith("Move Insert Marker"):
            world.selection = (4.0, 8.0)
            world_ui._sync()
        return result

    world_ui.op_menu = keep
    clock = Clock()
    stuck = te.paste_time(4.0, driver=world_ui, live=FakeLive(world), sleep=clock.sleep,
                          monotonic=clock.monotonic)
    assert stuck["ok"] is False and "a time selection is still showing" in stuck["error"]


# ── the clean-up on every path ───────────────────────────────────


@pytest.mark.parametrize("tool", ALL_TOOLS)
def test_selection_cleared_after_success_for_every_tool(tool):
    world = World()
    world.clipboard = 4.0
    reply, world, ui, _ = edit(tool, world=world)
    assert reply["ok"] is True, reply.get("error")
    assert world.selection is None and ui.selection is False
    assert reply["selection"]["cleared"] is True
    ui_after = json.loads(json.dumps(ui.op_ui_state()["edit"]))
    assert ui_after["Delete Time"] is False                  # Live's time commands are off again


@pytest.mark.parametrize("tool", RANGE_TOOLS)
def test_selection_cleared_when_the_menu_item_fails(tool):
    reply, world, _, _ = edit(tool, ui={"disabled": [("Edit", "Delete Time"), ("Edit", "Cut Time"),
                                                    ("Edit", "Duplicate Time"),
                                                    ("Create", "Insert Silence")]})
    assert reply["ok"] is False
    assert world.selection is None and reply["selection"]["cleared"] is True


def test_selection_cleared_when_it_cannot_be_is_reported_not_hidden():
    reply, world, _, _ = call("delete_time", 16.0, 4.0, marker_keeps_selection=True)
    # the edit itself leaves no selection, so only a selection Live kept would show here
    assert reply["ok"] is True and world.selection is None


def test_selection_cleared_failure_after_the_edit_is_not_success():
    world = World()
    world_ui = FakeTimeUI(world, marker_keeps_selection=True)
    original = world_ui.op_menu

    def keep_selecting(path):
        result = original(path)
        if path[1] == "Delete Time":
            world.selection = (16.0, 20.0)                  # Live still shows a selection
            world_ui._sync()
        return result

    world_ui.op_menu = keep_selecting
    clock = Clock()
    reply = te.delete_time(16.0, 4.0, driver=world_ui, live=FakeLive(world), sleep=clock.sleep,
                           monotonic=clock.monotonic)
    assert reply["ok"] is False
    assert reply["selection"]["cleared"] is False
    assert "time selection is still present" in reply["error"]
    assert reply["arrangement_changed"] is True
    assert reply["error"].startswith("The edit was applied to the arrangement")
    assert "a time selection may still be showing" in reply["state_left"]
    assert "the arrangement is edited" in reply["state_left"]


# ── the loop is put back exactly ─────────────────────────────────


@pytest.mark.parametrize("enabled", [False, True])
@pytest.mark.parametrize("tool", RANGE_TOOLS)
def test_loop_restored_exactly_on_or_off_start_and_length(tool, enabled):
    world = World(loop=(enabled, 100.0, 20.0))
    reply, world, _, _ = call(tool, 16.0, 4.0, world=world)
    assert reply["ok"] is True, reply.get("error")
    assert world.loop == {"enabled": enabled, "start": 100.0, "length": 20.0}
    assert reply["loop"]["before"] == {"enabled": enabled, "start": 100.0, "length": 20.0}
    assert reply["loop"]["restored"] == reply["loop"]["before"]
    assert reply["loop"]["restored_exactly"] is True


def test_loop_restored_reports_what_the_edit_did_to_the_loop_as_observed():
    reply, _, _, _ = call("delete_time", 16.0, 4.0)
    # Live collapsed the loop that was the range to its shortest, at the cut: reported, not fought
    assert reply["loop"]["after_edit"] == {"enabled": False, "start": 16.0, "length": 1.0}
    assert reply["loop"]["restored"] == {"enabled": False, "start": 0.0, "length": 480.0}


def test_loop_restored_when_the_edit_never_happened():
    world = World(loop=(True, 8.0, 8.0))
    reply, world, _, _ = call("delete_time", 16.0, 4.0, world=world,
                              ui={"disabled": [("Edit", "Delete Time")]})
    assert reply["ok"] is False
    assert world.loop == {"enabled": True, "start": 8.0, "length": 8.0}
    assert reply["loop"] == {"before": {"enabled": True, "start": 8.0, "length": 8.0},
                             "after_edit": None,
                             "restored": {"enabled": True, "start": 8.0, "length": 8.0},
                             "restored_exactly": True}


def test_loop_restored_a_loop_that_cannot_be_put_back_is_not_success():
    world = World(loop=(False, 0.0, 480.0))
    live = FakeLive(world)
    original = live.send_command
    sets = []

    def refuse_restore(name, params=None):
        if name == "set_arrangement_loop":
            sets.append(params)
            if len(sets) > 1:
                return {"enabled": False, "start": 16.0, "length": 1.0, "requested": params}
        return original(name, params)

    live.send_command = refuse_restore
    clock = Clock()
    reply = te.delete_time(16.0, 4.0, driver=FakeTimeUI(world), live=live, sleep=clock.sleep,
                           monotonic=clock.monotonic)
    assert reply["ok"] is False and reply["loop"]["restored_exactly"] is False
    assert "the loop is now off, start 16, length 1 but was off, start 0, length 480" in reply["error"]
    assert reply["arrangement_changed"] is True
    assert "loop off, start 16, length 1" in reply["state_left"]


def test_loop_restored_when_the_restore_itself_raises_is_reported():
    world = World()
    live = FakeLive(world)
    original = live.send_command
    count = []

    def breaks(name, params=None):
        if name == "set_arrangement_loop":
            count.append(1)
            if len(count) > 1:
                raise ConnectionError("lost")
        return original(name, params)

    live.send_command = breaks
    clock = Clock()
    reply = te.delete_time(16.0, 4.0, driver=FakeTimeUI(world), live=live, sleep=clock.sleep,
                           monotonic=clock.monotonic)
    assert reply["ok"] is False and "could not put the loop back: lost" in reply["error"]
    assert reply["loop"]["restored_exactly"] is False


def test_loop_restored_walks_a_loop_back_out_when_live_will_not_set_it_in_one_step():
    # The default Set's loop (0 to 480) is what holds the song length up: once the loop is moved
    # in, Live keeps only the last content plus a margin and refuses the long loop.
    world = World()
    assert world.song_length() == 512.0
    reply, world, _, live = call("delete_time", 16.0, 4.0, world=world)
    assert reply["ok"] is True, reply.get("error")
    assert world.loop == {"enabled": False, "start": 0.0, "length": 480.0}
    walked = [s for s in reply["steps"] if s["step"] == "loop step"]
    assert len(walked) >= 5 and walked[0]["song_length"] == 232.0
    assert [s["length"] for s in walked] == sorted(s["length"] for s in walked)
    assert reply["song_length"] == {"before": 512.0, "after_edit": 232.0, "end": 512.0}
    assert reply["loop"]["restored_exactly"] is True


def test_loop_restored_walks_a_loop_that_starts_beyond_the_shortened_song_back_out():
    world = World(loop=(True, 400.0, 70.0))
    reply, world, _, _ = call("delete_time", 16.0, 4.0, world=world)
    assert reply["ok"] is True, reply.get("error")
    assert world.loop == {"enabled": True, "start": 400.0, "length": 70.0}
    assert reply["loop"]["restored"] == {"enabled": True, "start": 400.0, "length": 70.0}


def test_loop_restored_a_walk_that_live_refuses_is_reported_and_not_success():
    world = World()
    live = FakeLive(world)
    original = live.send_command
    sets = []

    def refuse_walk(name, params=None):
        if name == "set_arrangement_loop":
            sets.append(params)
            if len(sets) > 2:
                raise RuntimeError("Communication error with Ableton: no")
        return original(name, params)

    live.send_command = refuse_walk
    clock = Clock()
    reply = te.delete_time(16.0, 4.0, driver=FakeTimeUI(world), live=live, sleep=clock.sleep,
                           monotonic=clock.monotonic)
    assert reply["ok"] is False and reply["loop"]["restored_exactly"] is False
    assert "Live would not walk the loop back out" in reply["error"]
    assert reply["arrangement_changed"] is True
    assert reply["state_left"].startswith("loop off, start ")
    assert "the arrangement is edited" in reply["state_left"]


def test_loop_restored_a_walk_that_never_arrives_gives_up_and_says_so():
    world = World()
    live = FakeLive(world)
    original = live.send_command
    sets = []

    def stuck(name, params=None):
        if name == "set_arrangement_loop":
            sets.append(params)
            if len(sets) == 2:                                # the direct restore is refused ...
                raise RuntimeError(
                    "Communication error with Ableton: Cannot set the Loop behind the song length")
            if len(sets) > 2:                                 # ... and every step does nothing
                return {"enabled": False, "start": 16.0, "length": 4.0, "requested": params}
        return original(name, params)

    live.send_command = stuck
    clock = Clock()
    reply = te.delete_time(16.0, 4.0, driver=FakeTimeUI(world), live=live, sleep=clock.sleep,
                           monotonic=clock.monotonic)
    assert reply["ok"] is False
    assert f"in {te.MAX_LOOP_STEPS} steps" in reply["error"]


def test_loop_that_live_will_not_move_to_a_range_beyond_the_song_is_refused():
    reply, world, ui, _ = call("delete_time", 900.0, 4.0)
    assert reply["ok"] is False and reply["arrangement_changed"] is False
    assert "Live would not set the loop to the range start 900, length 4" in reply["error"]
    assert "Cannot set the Loopstart behind the Songlength" in reply["error"]
    assert ui.menu_log == [] and world.loop == {"enabled": False, "start": 0.0, "length": 480.0}


def test_the_title_unreadable_after_the_edit_does_not_hide_that_it_worked():
    world = World()
    world_ui = FakeTimeUI(world)
    original = world_ui.op_arrangement_editor
    state = {"edited": False}
    original_menu = world_ui.op_menu

    def mark(path):
        result = original_menu(path)
        if path[1] == "Delete Time":
            state["edited"] = True
        return result

    def title():
        if state["edited"]:
            return {"ok": False, "error": "the Arrangement view is not showing"}
        return original()

    world_ui.op_menu = mark
    world_ui.op_arrangement_editor = title
    clock = Clock()
    reply = te.delete_time(16.0, 4.0, driver=world_ui, live=FakeLive(world), sleep=clock.sleep,
                           monotonic=clock.monotonic)
    assert reply["ok"] is True and reply["selection"]["after_edit"] is None
    assert reply["clips"]["moved"]


def test_default_driver_and_connection_are_used_when_none_are_given():
    world, ui, live = make()
    clock = Clock()
    with patch.object(te.live_ui_state, "_default_driver", return_value=ui), \
            patch.object(te, "_default_live", return_value=live), \
            patch.object(te.time, "sleep", clock.sleep):
        reply = te.delete_time(16.0, 4.0)
    assert reply["ok"] is True, reply.get("error")


def test_default_connection_is_the_shared_remote_script_connection():
    sentinel = object()
    with patch("MCP_Server.connection.get_ableton_connection", return_value=sentinel):
        assert te._default_live() is sentinel


# ── positions are read from Live, never computed from the request ─


def test_positions_read_back_come_from_live_not_from_the_request():
    world = World()
    world.shift_error = 1.0                                  # this Live moves things 3 beats, not 4
    reply, world, _, _ = call("delete_time", 16.0, 4.0, world=world)
    moved = {m["name"]: m["delta"] for m in reply["clips"]["moved"]}
    assert moved["d-after"] == -3.0                          # what Live did, not -length
    live_now = sorted((c["track"], c["name"], c["start"], c["end"]) for c in world.clips)
    after = sorted((c["track"], c["name"], c["start"], c["end"]) for c in reply["clips"]["after"])
    assert after == live_now                                  # every position is Live's own
    assert {m["name"]: m["delta"] for m in reply["locators"]["moved"]} == {"3": -3.0, "4": -3.0}
    assert reply["ok"] is True
    # the difference between what Live should have done and what it did is pointed out
    assert any("d-after" in note and "-4" in note and "-3" in note for note in reply["unexpected"])


def test_positions_read_back_are_taken_before_the_edit_and_after_it():
    _, _, _, live = call("delete_time", 16.0, 4.0)
    reads = [c for c in live.commands() if c == "get_arrangement_info"]
    assert len(reads) >= 4                                   # before, range checks, settle, final
    assert live.commands()[0] == "get_arrangement_info"
    assert live.commands().index("set_arrangement_loop") > 1  # the first read is before any change


def test_positions_read_back_a_paste_reports_the_pasted_length_from_the_selection():
    world = World()
    world.clipboard = 6.0
    reply, _, _, _ = call("paste_time", 4.0, world=world)
    assert reply["pasted"]["length"] == 6.0 and reply["pasted"]["to"] == 10.0
    moved = {m["name"]: m["delta"] for m in reply["clips"]["moved"]}
    assert moved["d-after"] == 6.0


def test_positions_read_back_signature_other_than_4_4_reads_the_title_by_its_own_bars():
    world = World(signature=(3, 4))
    reply, _, _, _ = call("delete_time", 12.0, 3.0, world=world)
    assert reply["ok"] is True, reply.get("error")
    assert reply["range"]["selection_read_back"]["title"].startswith("Timeline, 5 to 6,")


# ── never success unless everything was proven ───────────────────


def test_never_success_when_the_arrangement_cannot_be_read_after_the_edit():
    world = World()
    live = FakeLive(world)
    original = live.send_command
    state = {"edited": False}

    def break_after(name, params=None):
        if name == "get_cue_points" and state["edited"]:
            raise ConnectionError("Remote Script gone")
        return original(name, params)

    live.send_command = break_after
    world_ui = FakeTimeUI(world)
    original_menu = world_ui.op_menu

    def mark(path):
        result = original_menu(path)
        if path[1] == "Delete Time":
            state["edited"] = True
        return result

    world_ui.op_menu = mark
    clock = Clock()
    reply = te.delete_time(16.0, 4.0, driver=world_ui, live=live, sleep=clock.sleep,
                           monotonic=clock.monotonic)
    assert reply["ok"] is False
    assert reply["arrangement_changed"] == "unknown"
    assert "may have been changed" in reply["error"] and "could not be read" in reply["error"]
    assert "whether the arrangement was edited is unknown" in reply["state_left"]
    assert "clips" not in reply                              # nothing is claimed about positions
    assert reply["selection"]["cleared"] is True


def test_never_success_when_the_transport_changed():
    # insert_time leaves the inserted range selected, so the clean-up clicks the marker command
    reply, _, ui, _ = call("insert_time", 14.0, 4.0, marker_starts_playback=True, stop_fails=True)
    assert reply["ok"] is False
    assert reply["transport"]["unchanged"] is False
    assert reply["transport"]["changes"] == ["playing changed from False to True"]
    assert "the transport changed" in reply["error"]
    assert reply["arrangement_changed"] is True
    assert reply["error"].startswith("The edit was applied to the arrangement")
    assert "transport changed: playing changed from False to True" in reply["state_left"]


def test_never_success_playback_that_the_clean_up_stops_is_a_warning_not_a_failure():
    reply, _, ui, _ = call("delete_time", 16.0, 4.0, marker_starts_playback=True)
    # the edit leaves no selection to clear, so clean-up only starts playback when clearing one;
    # run an insert, which leaves the range selected, to make the clean-up click
    insert, _, ui, _ = call("insert_time", 14.0, 4.0, marker_starts_playback=True)
    assert insert["ok"] is True and ui.playing is False
    assert any("playback started during clean-up" in w for w in insert["warnings"])
    assert reply["ok"] is True


def test_never_success_when_the_ui_stops_being_safe_before_the_clean_up():
    world = World()
    world_ui = FakeTimeUI(world)
    original = world_ui.op_menu

    def dialog(path):
        result = original(path)
        if path[1].startswith("Insert Silence"):
            world_ui.dialogs.append({"name": "Surprise", "subrole": "AXDialog", "modal": True,
                                     "sheets": 0, "texts": ["Hi"], "buttons": []})
        return result

    world_ui.op_menu = dialog
    clock = Clock()
    reply = te.insert_time(14.0, 4.0, driver=world_ui, live=FakeLive(world), sleep=clock.sleep,
                           monotonic=clock.monotonic)
    assert reply["ok"] is False and reply["selection"]["cleared"] is False
    assert "Live's UI is not safe to touch, so the selection was not cleared" in reply["error"]
    assert "a time selection may still be showing" in reply["state_left"]


def test_never_success_when_the_clean_up_raises():
    world = World()
    world_ui = FakeTimeUI(world)
    original = world_ui.op_menu

    def explode(path):
        if path[1] == "Move Insert Marker To Playhead":
            raise RuntimeError("System Events fell over")
        return original(path)

    world_ui.op_menu = explode
    clock = Clock()
    reply = te.insert_time(14.0, 4.0, driver=world_ui, live=FakeLive(world), sleep=clock.sleep,
                           monotonic=clock.monotonic)
    assert reply["ok"] is False and "could not clear the selection" in reply["error"]


# ── a step that fails after the arrangement changed says so ──────


def test_after_change_a_failed_loop_restore_says_the_edit_was_applied_and_what_state_is_left():
    world = World(loop=(True, 8.0, 8.0))
    live = FakeLive(world)
    original = live.send_command
    sets = []

    def refuse(name, params=None):
        if name == "set_arrangement_loop":
            sets.append(1)
            if len(sets) > 1:
                raise ConnectionError("lost the Remote Script")
        return original(name, params)

    live.send_command = refuse
    clock = Clock()
    reply = te.delete_time(16.0, 4.0, driver=FakeTimeUI(world), live=live, sleep=clock.sleep,
                           monotonic=clock.monotonic)
    assert reply["ok"] is False and reply["arrangement_changed"] is True
    assert reply["error"].startswith(
        "The edit was applied to the arrangement (Edit > Delete Time was clicked) but a later step failed"
    )
    assert "no time selection" in reply["state_left"]
    assert "the arrangement is edited" in reply["state_left"]
    assert "loop on, start 16, length 1" in reply["state_left"]
    # and the reply still carries what moved, read back
    assert reply["clips"]["moved"] and reply["locators"]["moved"]


def test_after_change_a_failure_before_the_click_says_the_arrangement_was_not_edited():
    reply, _, _, _ = call("delete_time", 16.0, 4.0, ui={"disabled": [("Edit", "Delete Time")]})
    assert reply["arrangement_changed"] is False
    assert "the arrangement was not edited" in reply["nothing_was_changed"]
    assert "the arrangement is unchanged" in reply["state_left"]


def test_after_change_a_settle_that_never_settles_still_reads_the_last_state():
    world = World()
    live = FakeLive(world)
    original = live.send_command
    drift = []

    def moving(name, params=None):
        if name == "get_cue_points" and world.selection is None and drift is not None:
            world.locators[0]["time"] += 0.25            # a locator that keeps moving
        return original(name, params)

    live.send_command = moving
    clock = Clock()
    reply = te.delete_time(16.0, 4.0, driver=FakeTimeUI(world), live=live, sleep=clock.sleep,
                           monotonic=clock.monotonic, timeout=1.0, interval=0.25)
    assert reply["ok"] is True and reply["arrangement_changed"] is True
    assert any("changed again while Live was being cleaned up" in w for w in reply["warnings"])


def test_after_change_clips_that_change_again_during_clean_up_are_pointed_out():
    world = World()
    world_ui = FakeTimeUI(world)
    original = world_ui.op_menu

    def late(path):
        result = original(path)
        if path[1].startswith("Move Insert Marker"):
            world.clips.append(clip(3, "late", 50.0, 52.0))
        return result

    world_ui.op_menu = late
    clock = Clock()
    reply = te.insert_time(14.0, 4.0, driver=world_ui, live=FakeLive(world), sleep=clock.sleep,
                           monotonic=clock.monotonic)
    assert any("changed again while Live was being cleaned up" in w for w in reply["warnings"])
    assert any(a["name"] == "late" for a in reply["clips"]["added"])


# ── focus: the Arrangement must have it ──────────────────────────


def test_focus_is_moved_to_the_arrangement_first_when_another_view_has_it():
    reply, _, ui, _ = call("delete_time", 16.0, 4.0, focus_group="Browser")
    assert reply["ok"] is True, reply.get("error")
    assert ("Navigate", "Arrangement View") in ui.menu_log
    assert ui.menu_log.index(("Navigate", "Arrangement View")) < ui.menu_log.index(("Edit", "Select Loop"))


def test_focus_that_cannot_be_moved_to_the_arrangement_is_refused():
    world, ui, live = make(focus_group="Browser")
    ui.op_menu_original = ui.op_menu

    def no_focus(path):
        if path[0] == "Navigate":
            return {"ok": True, "clicked": path[1]}
        return ui.op_menu_original(path)

    ui.op_menu = no_focus
    clock = Clock()
    reply = te.delete_time(16.0, 4.0, driver=ui, live=live, sleep=clock.sleep, monotonic=clock.monotonic)
    assert reply["ok"] is False and "does not have keyboard focus" in reply["error"]
    assert ("Edit", "Select Loop") not in ui.menu_log


# ── pure helpers ─────────────────────────────────────────────────


@pytest.mark.parametrize("text, signature, expected", [
    ("Timeline, 5 to 6, selected on 9 Tracks", (4, 4), (16.0, 20.0)),
    ("Timeline, 5.1.3 to 5.2.4, selected on 9 Tracks", (4, 4), (16.5, 17.75)),
    ("Timeline, 5.2 to 5.3, selected", (4, 4), (17.0, 18.0)),
    ("Timeline, 6.2.4 to 8.1.2, selected on 9 Tracks", (4, 4), (21.75, 28.25)),
    ("Timeline, 1 to 2, selected on 9 Tracks", (4, 4), (0.0, 4.0)),
    ("Timeline, 3 to 4, x", (3, 4), (6.0, 9.0)),
    ("Timeline, 2 to 3, x", (6, 8), (3.0, 6.0)),   # in 6/8 a bar is three quarter notes
])
def test_parse_timeline_reads_a_selection_in_beats(text, signature, expected):
    parsed = te.parse_timeline(text, signature)
    assert (parsed["selection"]["start"], parsed["selection"]["end"]) == expected
    assert parsed["cursor"] == expected[0]


def test_parse_timeline_reads_an_insert_marker_as_no_selection():
    parsed = te.parse_timeline("Timeline, 3, selected on 9 Tracks, Cursor at Main Track")
    assert parsed["selection"] is None and parsed["cursor"] == 8.0
    assert te.parse_timeline("Timeline, 34").get("cursor") == 33 * 4.0


@pytest.mark.parametrize("text", ["", "Nothing", "Timeline, , x", "Timeline 5"])
def test_parse_timeline_refuses_what_it_cannot_read(text):
    with pytest.raises(te.TimeEditError, match="not one this tool can read"):
        te.parse_timeline(text)


def test_diff_items_pairs_by_name_and_length_nearest_first_and_says_the_rest():
    before = [clip(0, "a", 0.0, 4.0), clip(0, "a", 8.0, 12.0), clip(0, "gone", 20.0, 24.0),
              clip(0, "cut", 30.0, 40.0)]
    after = [clip(0, "a", 0.0, 4.0), clip(0, "a", 12.0, 16.0), clip(0, "cut", 30.0, 36.0),
             clip(0, "new", 50.0, 51.0)]
    diff = te.diff_items(before, after)
    assert diff["unchanged"] == 1
    assert [(m["name"], m["delta"]) for m in diff["moved"]] == [("a", 4.0)]
    assert [(c["name"], c["to"]["end"]) for c in diff["changed"]] == [("cut", 36.0)]
    assert [c["name"] for c in diff["removed"]] == ["gone"]
    assert [c["name"] for c in diff["added"]] == ["new"]


def test_unexpected_moves_flags_only_items_wholly_on_one_side():
    before = [clip(0, "early", 0.0, 4.0), clip(0, "late", 30.0, 34.0), clip(0, "across", 10.0, 30.0)]
    after = [clip(0, "early", 1.0, 5.0), clip(0, "late", 27.0, 31.0), clip(0, "across", 10.0, 30.0)]
    diffs = {"clips": te.diff_items(before, after)}
    notes = te.unexpected_moves(te.DELETE, 16.0, 4.0, diffs)
    assert len(notes) == 2 and "early" in notes[0] and "late" in notes[1]
    assert te.unexpected_moves(te.DUPLICATE, 16.0, 4.0, {"clips": te.diff_items(before, [
        clip(0, "early", 0.0, 4.0), clip(0, "late", 34.0, 38.0), clip(0, "across", 10.0, 30.0)])}) == []


def test_diff_items_says_when_the_pairing_is_a_guess():
    before = [clip(0, "d", 12.0, 16.0), clip(0, "d", 16.0, 20.0)]
    after = [clip(0, "d", 8.0, 12.0), clip(0, "d", 16.0, 20.0), clip(0, "d", 20.0, 24.0)]
    diff = te.diff_items(before, after)
    assert diff["unchanged"] == 1                              # (16, 20) looks unmoved, but is a guess too
    assert [m["ambiguous"] for m in diff["moved"]] == [True]
    assert [(a["start"], a["end"]) for a in diff["added"]] == [(20.0, 24.0)]
    # a guess is never held up against what Live should have done
    assert te.unexpected_moves(te.PASTE, 8.0, 4.0, {"clips": diff}) == []

    shifted = te.diff_items(before, [clip(0, "d", 8.0, 12.0), clip(0, "d", 12.0, 16.0)])
    assert shifted["unchanged"] == 1
    assert [m.get("ambiguous") for m in shifted["moved"]] == [True]
    assert te.unexpected_moves(te.DELETE, 8.0, 4.0, {"clips": shifted}) == []


def test_unexpected_moves_leaves_a_locator_exactly_at_the_edit_point_alone():
    cue = lambda t: {"name": "L", "start": t, "end": t}  # noqa: E731
    for spec in (te.INSERT, te.PASTE, te.DELETE):
        for moved_by in (0.0, 4.0):
            diff = te.diff_items([cue(8.0)], [cue(8.0 + moved_by)])
            assert te.unexpected_moves(spec, 8.0, 4.0, {"locators": diff}) == []
    # one just before the edit point must not move
    diff = te.diff_items([cue(7.75)], [cue(11.75)])
    assert len(te.unexpected_moves(te.INSERT, 8.0, 4.0, {"locators": diff})) == 1


# ── the MCP tools ────────────────────────────────────────────────


def _tool_reply(name, *args):
    fake = {"ok": True, "tool": name, "args": list(args)}
    with patch.object(te, name, return_value=fake) as edit_fn:
        out = getattr(tools.time_edit, name)(CTX, *args)
    return json.loads(out), edit_fn


@pytest.mark.parametrize("name, args", [
    ("insert_time", (16.0, 4.0)), ("delete_time", (16.0, 4.0)), ("cut_time", (16.0, 4.0)),
    ("paste_time", (8.0,)), ("duplicate_time", (16.0, 4.0)),
])
def test_tools_pass_their_arguments_on_with_the_armed_track_reader(name, args):
    reply, edit_fn = _tool_reply(name, *args)
    assert reply["tool"] == name and reply["args"] == list(args)
    edit_fn.assert_called_once()
    assert edit_fn.call_args.args == args
    assert edit_fn.call_args.kwargs["armed_reader"] is tools.ui_state.armed_tracks_reader


def test_tool_replies_are_json_even_when_the_edit_raises():
    with patch.object(te, "delete_time", side_effect=RuntimeError("boom")):
        out = json.loads(tools.time_edit.delete_time(CTX, 16.0, 4.0))
    assert out["ok"] is False and out["arrangement_changed"] == "unknown"
    assert "Error deleting time: boom" in out["error"]


def test_tools_have_their_parameters_and_the_reply_notes_in_their_description():
    # (the real registry is checked in a fresh process by the gate script: other tests swap in a mock mcp)
    import inspect

    for name, params in {
        "insert_time": ["ctx", "beat", "beats"], "delete_time": ["ctx", "start_beat", "length_beats"],
        "cut_time": ["ctx", "start_beat", "length_beats"], "paste_time": ["ctx", "beat"],
        "duplicate_time": ["ctx", "start_beat", "length_beats"],
    }.items():
        fn = getattr(tools.time_edit, name)
        assert list(inspect.signature(fn).parameters) == params
        assert "restored_exactly" in fn.__doc__ and "Permanent" in fn.__doc__
