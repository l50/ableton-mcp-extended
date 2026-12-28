"""The JXA ops the take-lane delete tools add, run under Node against a fake System Events.

The fake is laid out as Live 12.4.16 was observed (see proof.md): the set window's unnamed top group
holds a 'Control' group and the 'Arrangement' group; that holds the 'Arrangement Editor' static
text (its name is Live's description of the selection), the 'Track Headers' outline (rows: a track
row has a 'Track Title Bar' text field and a 'Show/Hide Take Lanes' checkbox, a lane row a 'Take
Lane' text field) and the 'Loop Brace' with its two markers. A header row's AXShowMenu opens a
context menu in its own window and selects the row; Esc closes it. Mouse and scroll events are
recorded and answered from the world. Nothing here reaches osascript or a screen.
"""

import json
import os
import shutil
import subprocess
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))

from MCP_Server import live_export  # noqa: E402
from MCP_Server import live_take_lane_delete as tl  # noqa: E402

NODE = shutil.which("node")
pytestmark = pytest.mark.skipif(NODE is None, reason="node is not installed")

_PRELUDE = r"""
var WORLD = JSON.parse(process.argv[2]);
var LOG = {pressed: [], clicked: [], keys: [], events: [], warps: [], frontmost_set: 0, menu_opened: [], menu_rows: [], reads: 0};
var STATE = {title: WORLD.title, popup: null, shown: WORLD.shown, device: WORLD.device,
             lastRow: null};
function delay() {}
// A property asked of an element list is ONE Apple Event and answers with a list; an element without
// the property gives null. LOG.reads counts every event that reads the UI.
var IN_BULK = false;
var PROPS = ['name', 'role', 'description', 'value', 'position', 'size', 'enabled'];
function bulk(fn, each) {
  PROPS.forEach(function (prop) {
    Object.defineProperty(fn, prop, {value: function () {
      var before = LOG.reads;
      IN_BULK = true;
      var out = each(function (el) { var v = el[prop](); return v === undefined ? null : v; });
      IN_BULK = false;
      LOG.reads = before + 1;
      if (WORLD.torn_reads && prop === 'value' && Array.isArray(out[0])) { WORLD.torn_reads--; out.pop(); }
      return out;
    }});
  });
  return fn;
}
function wrap(spec, parent) {
  var o = {spec: spec, parent: parent};
  o.role = function () { LOG.reads++; return spec.role; };
  o.subrole = function () { return spec.subrole || null; };
  o.description = function () { LOG.reads++; return spec.description || ''; };
  o.title = function () { LOG.reads++; return spec.title || ''; };
  o.name = function () {
    LOG.reads++;
    if (spec.live === 'title') return STATE.title;
    return spec.name || '';
  };
  o.value = function () {
    LOG.reads++;
    if (spec.live === 'shown') return STATE.shown ? 1 : 0;
    if (!IN_BULK && spec.value_now !== undefined) return spec.value_now;  // changed since the bulk read
    return spec.value;
  };
  o.position = function () { LOG.reads++; return spec.pos || null; };
  o.size = function () { LOG.reads++; return spec.size || null; };
  o.enabled = function () { LOG.reads++; return spec.enabled !== false; };
  o.attributes = {byName: function (n) { return {value: function () { throw new Error("Can't get object."); }}; }};
  o.actions = {byName: function (n) { return {perform: function () {
    LOG.pressed.push(n + ':' + (spec.description || spec.name || spec.label));
    if (n === 'AXPress' && spec.live === 'shown') STATE.shown = !STATE.shown;
    if (n === 'AXPress' && spec.popupItem) LOG.clicked.push('popup:' + spec.name);
    if (n === 'AXShowMenu' && spec.menu) {
      STATE.popup = spec.menu; STATE.lastRow = spec.label;
      LOG.menu_opened.push(spec.label);
      LOG.menu_rows.push(spec.pos ? spec.pos[1] : null);
      if (WORLD.menu_select) STATE.title = WORLD.menu_select[spec.label] || STATE.title;
      if (WORLD.menu_never_opens) STATE.popup = null;
    }
  }}; }};
  o.kids = (spec.kids || []).map(function (k) { return wrap(k, o); });
  // JXA hands back references by NAME where an element has one: siblings that share a name all
  // resolve to the first of them. el.uiElements[i] is the i-th child itself.
  o.uiElements = function () {
    LOG.reads++;
    return o.kids.map(function (k) {
      var first = o.kids.filter(function (x) { return x.spec.name && x.spec.name === k.spec.name; })[0];
      return first || k;
    });
  };
  o.kids.forEach(function (k, i) { o.uiElements[i] = k; });
  bulk(o.uiElements, function (get) { return o.kids.map(get); });
  // list.uiElements.uiElements.<property>(): one event, a list per child
  o.uiElements.uiElements = function () { throw new Error('not faked'); };
  bulk(o.uiElements.uiElements, function (get) {
    return o.kids.map(function (k) { return k.kids.map(get); });
  });
  o.entireContents = function () {
    var out = [];
    (function walk(list) { list.forEach(function (c) { out.push(c); walk(c.kids); }); })(o.kids);
    return out;
  };
  o.sheets = [];
  return o;
}
var main = wrap(WORLD.window, null);
function popupWindow() {
  if (!STATE.popup) return null;
  return wrap({role: 'AXWindow', subrole: 'AXUnknown', name: '', kids: STATE.popup.map(function (n) {
    return {role: 'AXMenuItem', name: n, popupItem: true};
  })}, null);
}
function menuItems(list) {
  return list.map(function (item) { return {
    name: function () { LOG.reads++; return item.name; },
    enabled: function () { return item.enabled !== false; },
    attributes: {byName: function (n) { return {value: function () {
      if (n === 'AXMenuItemMarkChar') return item.on ? '✓' : null; throw new Error("Can't get object."); }}; }},
    click: function () {
      LOG.clicked.push(item.name);
      if (item.name === 'Hide Device View' && !item.stuck) STATE.device = false;
      if (item.name === 'Device View' && !item.stuck) STATE.device = true;
      if (WORLD.after_click && WORLD.after_click[item.name]) STATE.title = WORLD.after_click[item.name];
    }}; });
}
function menuFor(name) {
  var list = JSON.parse(JSON.stringify(WORLD.menus[name] || null));
  if (!list) return null;
  list.forEach(function (i) { if (name === 'View' && i.name === 'Device View') i.on = STATE.device; });
  return list;
}
var FAKE_PROC = {
  windows: function () { var p = popupWindow(); return p ? [main, p] : [main]; },
  get frontmost() { var v = WORLD.frontmost !== false || LOG.frontmost_set > 0; return function () { return v; }; },
  set frontmost(v) { LOG.frontmost_set++; },
  attributes: {byName: function (n) { return {value: function () { throw new Error("Can't get object."); }}; }},
  menuBars: [{menuBarItems: {byName: function (menu) {
    var list = menuFor(menu);
    if (!list) throw new Error("Can't get object.");
    var items = menuItems(list), get = function () { LOG.reads++; return items; };
    items.forEach(function (it, i) { get[i] = it; });
    return {menus: [{menuItems: bulk(get, function (f) { return items.map(f); })}]};
  }}}]
};
var FAKE_SE = {
  processes: {whose: function () { return [FAKE_PROC]; }},
  keystroke: function (text) { LOG.keys.push('type:' + text); },
  keyCode: function (code) { LOG.keys.push('key:' + code); if (code === 53) STATE.popup = null; }
};
function Application(name) { return FAKE_SE; }
var ObjC = {import: function () {}};
var $ = function () { return null; };
Object.assign($, {
  CGPointMake: function (x, y) { return {x: x, y: y}; },
  CGWarpMouseCursorPosition: function (pt) { LOG.warps.push([pt.x, pt.y]); },
  CGEventCreateScrollWheelEvent: function (a, unit, n, lines) { return {type: 'scroll', lines: lines}; },
  CGEventCreateMouseEvent: function (a, type, pt, b) { return {type: type, x: pt.x, y: pt.y}; },
  CGEventCreateKeyboardEvent: function (a, code, down) { return {type: 'key', code: code, down: down}; },
  CGEventSetFlags: function (ev, flags) { ev.flags = flags; },
  CGEventPost: function (tap, ev) {
    if (ev.flags !== 0) throw new Error('an event was sent with the modifier keys that happen to be held');
    delete ev.flags;
    if (ev.type === 'key') {
      if (ev.down) { LOG.keys.push('key:' + ev.code); if (ev.code === 53) STATE.popup = null; }
      return;
    }
    LOG.events.push(ev);
    if (ev.type === 'up' && WORLD.click_title) STATE.title = WORLD.click_title;
  },
  kCGHIDEventTap: 0, kCGScrollEventUnitLine: 1, kCGEventLeftMouseDown: 'down',
  kCGEventLeftMouseUp: 'up', kCGMouseButtonLeft: 0
});
"""

_EPILOGUE = r"""
var reply = JSON.parse(run([process.argv[1]]));
reply._log = LOG;
reply._title = STATE.title;
console.log(JSON.stringify(reply));
"""

TITLE = "Timeline, 34, selected on TL audio, Track 6 of 6"
FRAME = {"pos": [419, 172], "size": [702, 308]}


def el(role, description="", name="", **extra):
    return {"role": role, "description": description, "name": name, **extra}


def track_row(name, y, shown_live=True, lanes_menu=None):
    kids = [el("AXTextField", "Track Title Bar", value=name)]
    if shown_live:
        kids.append(el("AXCheckBox", "Show/Hide Take Lanes", live="shown"))
    return el(
        "AXRow",
        "outline row",
        name,
        pos=[1123, y],
        size=[116, 107],
        kids=kids,
        menu=lanes_menu or ["Duplicate, ⌘D", "Delete, Del"],
        label=f"track:{name}",
    )


def lane_row(name, y, menu=None):
    return el(
        "AXRow",
        "outline row",
        name,
        pos=[1123, y],
        size=[116, 63],
        kids=[
            el("AXTextField", "Take Lane", value=name),
            el("AXCheckBox", "Audition Take Lane", value=0),
        ],
        menu=menu
        or [
            "Duplicate, ⌘D",
            "Delete, Del",
            "Rename, ⌘R",
            "Delete All Take Lanes",
            "Delete Unused Take Lanes",
        ],
        label=f"lane:{name}",
    )


def main_row(y=459):
    return el(
        "AXRow",
        "outline row",
        "Main",
        pos=[1123, y],
        size=[116, 21],
        kids=[el("AXTextField", "Main Track Title Bar", value="Main")],
    )


def world(rows=None, **extra):
    rows = (
        rows
        if rows is not None
        else [
            track_row("Drums", -300),
            track_row("TL test", -48),
            lane_row("Keep", 190),
            lane_row("Edit", 255),
            lane_row("Empty", 320),
            track_row("TL audio", 386),
            lane_row("AEdit", 495),
            main_row(),
        ]
    )
    arrangement = el(
        "AXGroup",
        "group",
        "Arrangement",
        kids=[
            el(
                "AXStaticText",
                "Arrangement Editor",
                live="title",
                pos=FRAME["pos"],
                size=FRAME["size"],
            ),
            el("AXOutline", "Track Headers", pos=[1121, 172], size=[118, 308], kids=rows),
            el(
                "AXGroup",
                "group",
                "Loop Brace",
                kids=[
                    el(
                        "AXGroup",
                        "Marker",
                        "3, Arrangement Loop Start",
                        pos=[456, 142],
                        size=[14, 340],
                    ),
                    el(
                        "AXGroup",
                        "Marker",
                        "4, Arrangement Loop End",
                        pos=[2000, 142],
                        size=[13, 340],
                    ),
                ],
            ),
        ],
    )
    control = el("AXGroup", "group", "Control", kids=[])
    top = el("AXGroup", "group", "", kids=[control, arrangement])
    menus = {
        "Edit": [{"name": "Undo Delete Clip(s)"}, {"name": "Delete"}, {"name": "Delete Time"}],
        "View": [{"name": "Device View", "on": True}, {"name": "Hide Device View"}],
        "Playback": [{"name": "Move Insert Marker To Playhead"}],
    }
    return {
        "window": el(
            "AXWindow", "standard window", "Untitled", subrole="AXStandardWindow", kids=[top]
        ),
        "title": TITLE,
        "shown": False,
        "device": True,
        "menus": menus,
        **extra,
    }


def drive(op, w, **params):
    cmd = dict(params, op=op, bundle=live_export.LIVE_BUNDLE_ID)
    proc = subprocess.run(
        [
            NODE,
            "-e",
            _PRELUDE + tl.build_script() + _EPILOGUE,
            "--",
            json.dumps(cmd),
            json.dumps(w),
        ],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout.strip().splitlines()[-1])


def on(track="TL test", **kw):
    return {"track_name": track, "occurrence": 0, **kw}


# ── tl_state ─────────────────────────────────────────────────────


def test_state_reads_the_title_frame_lanes_rows_view_and_loop_markers():
    reply = drive("tl_state", world(shown=True), **on())
    assert reply["ok"] is True and reply["track_found"] is True
    assert reply["title"] == TITLE
    assert reply["frame"] == {"x": 419, "y": 172, "w": 702, "h": 308}
    assert reply["lanes_shown"] is True
    assert reply["lane_names"] == ["Keep", "Edit", "Empty"]
    assert [r["y"] for r in reply["lane_rows"]] == [190, 255, 320]
    assert reply["lane_rows"][0]["h"] == 63
    assert reply["device_view"] is True
    assert reply["loop_markers"]["start"]["x"] == 456 and reply["loop_markers"]["end"]["x"] == 2000
    assert (
        reply["_log"]["clicked"] == []
        and reply["_log"]["events"] == []
        and reply["_log"]["keys"] == []
    )


def test_state_reports_hidden_lanes_and_a_hidden_device_view():
    reply = drive("tl_state", world(shown=False, device=False), **on())
    assert reply["lanes_shown"] is False and reply["device_view"] is False
    assert reply["lane_names"] == ["Keep", "Edit", "Empty"]  # the rows exist while hidden


def test_state_takes_the_lanes_that_follow_the_named_track_only():
    reply = drive("tl_state", world(), **on("TL audio"))
    assert reply["lane_names"] == ["AEdit"]
    assert drive("tl_state", world(), **on("Drums"))["lane_names"] == []


def test_state_does_not_mistake_a_lane_for_a_track_of_the_same_name():
    rows = [track_row("TL test", 0), lane_row("TL test", 100), lane_row("Edit", 165)]
    reply = drive("tl_state", world(rows), **on("TL test"))
    assert reply["track_count"] == 1 and reply["lane_names"] == ["TL test", "Edit"]


def test_state_picks_the_nth_track_of_a_shared_name():
    rows = [track_row("Gtr", 0), lane_row("A", 100), track_row("Gtr", 200), lane_row("B", 300)]
    w = world(rows)
    assert drive("tl_state", w, track_name="Gtr", occurrence=0)["lane_names"] == ["A"]
    assert drive("tl_state", w, track_name="Gtr", occurrence=1)["lane_names"] == ["B"]
    assert drive("tl_state", w, track_name="Gtr", occurrence=1)["track_count"] == 2
    assert drive("tl_state", w, track_name="Gtr", occurrence=2)["track_found"] is False


def test_state_for_an_unknown_track_finds_nothing():
    reply = drive("tl_state", world(), **on("Nope"))
    assert reply["track_found"] is False and reply["track_count"] == 0


def test_state_without_the_arrangement_is_an_error():
    w = world()
    w["window"]["kids"][0]["kids"] = w["window"]["kids"][0]["kids"][:1]
    reply = drive("tl_state", w, **on())
    assert reply["ok"] is False


# ── tl_show and tl_view ──────────────────────────────────────────


def test_show_presses_the_checkbox_only_when_it_differs():
    reply = drive("tl_show", world(shown=False), **on(on=True))
    assert reply["was"] is False and reply["now"] is True
    assert reply["_log"]["pressed"] == ["AXPress:Show/Hide Take Lanes"]
    again = drive("tl_show", world(shown=True), **on(on=True))
    assert again["was"] is True and again["_log"]["pressed"] == []
    off = drive("tl_show", world(shown=True), **on(on=False))
    assert off["now"] is False


def test_show_without_the_track_or_the_checkbox_is_an_error():
    assert drive("tl_show", world(), **on("Nope", on=True))["ok"] is False
    rows = [track_row("TL test", 0, shown_live=False)]
    reply = drive("tl_show", world(rows), **on(on=True))
    assert reply["ok"] is False and "checkbox" in reply["error"]


def test_view_hides_the_device_view_with_its_own_menu_item_and_reads_it_back():
    reply = drive("tl_view", world(device=True), **on(device=False))
    assert reply["was"] is True and reply["now"] is False
    assert reply["_log"]["clicked"] == ["Hide Device View"]
    shown = drive("tl_view", world(device=False), **on(device=True))
    assert shown["now"] is True and shown["_log"]["clicked"] == ["Device View"]
    same = drive("tl_view", world(device=True), **on(device=True))
    assert same["_log"]["clicked"] == []


def test_view_reports_a_menu_item_that_is_missing_or_does_not_take():
    w = world()
    w["menus"]["View"] = [{"name": "Device View", "on": True}]
    reply = drive("tl_view", w, **on(device=False))
    assert reply["ok"] is False and "Hide Device View" in reply["error"]
    w = world()
    w["menus"]["View"][1]["stuck"] = True
    assert drive("tl_view", w, **on(device=False))["now"] is True
    w["menus"].pop("View")
    assert drive("tl_view", w, **on(device=False))["ok"] is False


# ── tl_scroll and tl_click ───────────────────────────────────────


def test_scroll_moves_the_pointer_into_the_editor_and_posts_one_wheel_event():
    reply = drive("tl_scroll", world(), **on(lines=3))
    log = reply["_log"]
    assert log["warps"] == [[419 + 351, 172 + 154]]
    assert log["events"] == [{"type": "scroll", "lines": 3}]
    assert log["keys"] == []


def test_scroll_needs_live_in_front_and_an_editor():
    reply = drive("tl_scroll", world(frontmost=False), **on(lines=1))
    assert reply["_log"]["frontmost_set"] >= 1 and reply["_log"]["events"][0]["type"] == "scroll"
    w = world()
    w["window"]["kids"][0]["kids"][1]["kids"][0]["pos"] = None
    assert drive("tl_scroll", w, **on(lines=1))["ok"] is False


def test_click_posts_a_press_and_release_inside_the_editor():
    reply = drive(
        "tl_click",
        world(
            click_title="Timeline, 3 to 4, selected on Take Lane Edit in TL test, "
            "Track 2 of 6, 1 selected clip: Middle"
        ),
        **on(x=466, y=263),
    )
    assert reply["clicked"] == [466, 263]
    assert [e["type"] for e in reply["_log"]["events"]] == ["down", "up"]
    assert all((e["x"], e["y"]) == (466, 263) for e in reply["_log"]["events"])
    assert "1 selected clip: Middle" in reply["_title"]


@pytest.mark.parametrize(
    "x,y",
    [
        (100, 300),
        (700, 100),
        (418, 300),
        (420, 173),
        (1120, 300),
        (700, 479),
        (2000, 2000),
        (-5, -5),
    ],
)
def test_click_outside_the_editor_clicks_nothing(x, y):
    reply = drive("tl_click", world(), **on(x=x, y=y))
    assert reply["ok"] is False and "not inside the Arrangement Editor" in reply["error"]
    assert reply["_log"]["events"] == []


def test_click_needs_an_editor_and_a_track():
    w = world()
    w["window"]["kids"][0]["kids"][1]["kids"][0]["size"] = None
    assert drive("tl_click", w, **on(x=500, y=300))["ok"] is False


# ── tl_select_lane and tl_select_track ───────────────────────────


def test_select_lane_opens_the_menu_of_that_row_and_closes_it_with_escape():
    w = world(
        menu_select={
            "lane:Edit": "Timeline, 34, selected on Take Lane Edit in TL test, Track 2 of 6"
        }
    )
    reply = drive("tl_select_lane", w, **on(lane_position=1, lane_name="Edit"))
    assert reply["menu_closed"] is True
    assert reply["_log"]["menu_opened"] == ["lane:Edit"]
    assert reply["_log"]["keys"] == ["key:53"]
    assert reply["_title"].endswith("Take Lane Edit in TL test, Track 2 of 6")


def test_select_lane_refuses_a_lane_that_is_not_the_one_asked_for():
    reply = drive("tl_select_lane", world(), **on(lane_position=1, lane_name="Keep"))
    assert reply["ok"] is False and "'Edit', not 'Keep'" in reply["error"]
    assert reply["_log"]["menu_opened"] == [] and reply["_log"]["keys"] == []
    far = drive("tl_select_lane", world(), **on(lane_position=7, lane_name="Edit"))
    assert far["ok"] is False and "no lane at position 7" in far["error"]


def test_select_lane_sends_no_escape_when_the_menu_did_not_open():
    reply = drive(
        "tl_select_lane", world(menu_never_opens=True), **on(lane_position=1, lane_name="Edit")
    )
    assert reply["ok"] is False and "did not open" in reply["error"]
    assert reply["_log"]["keys"] == []


def test_menus_are_not_opened_on_rows_outside_the_editor():
    track = drive("tl_select_track", world(), **on("TL test"))  # its row is scrolled above the editor
    assert track["ok"] is False and "not on screen" in track["error"]
    assert track["_log"]["events"] == [] and track["_log"]["keys"] == []
    rows = [track_row("TL test", 0), lane_row("Edit", -200)]
    lane = drive("tl_select_lane", world(rows), **on(lane_position=0, lane_name="Edit"))
    assert lane["ok"] is False and "not on screen" in lane["error"]
    assert lane["_log"]["menu_opened"] == []
    delete = drive(
        "tl_delete",
        world(rows, title=LANE_TITLE),
        **on(kind="lane", lane_position=0, lane_name="Edit", expect_title=LANE_TITLE),
    )
    assert delete["ok"] is False and delete["_log"]["menu_opened"] == []


def test_select_track_clicks_the_blank_right_edge_of_its_header():
    reply = drive(
        "tl_select_track",
        world(click_title="Timeline, 1, selected on TL audio, Track 6 of 6"),
        **on("TL audio"),
    )
    assert reply["clicked"] == [1233, 422.5]  # the middle of 386..459, above the Main row
    assert [e["type"] for e in reply["_log"]["events"]] == ["down", "up"]
    assert reply["_log"]["menu_opened"] == [] and reply["_log"]["keys"] == []
    assert reply["_title"].startswith("Timeline, 1, selected on TL audio")


def test_select_track_clicks_nothing_for_an_unknown_track_or_a_header_outside_the_outline():
    assert drive("tl_select_track", world(), **on("Nope"))["ok"] is False
    w = world()
    w["window"]["kids"][0]["kids"][1]["kids"][1]["size"] = [60, 308]  # the outline ends before the click
    reply = drive("tl_select_track", w, **on("TL audio"))
    assert reply["ok"] is False and "not inside the track headers" in reply["error"]
    assert reply["_log"]["events"] == []
    w = world()
    w["window"]["kids"][0]["kids"][1]["kids"][1]["pos"] = None
    assert drive("tl_select_track", w, **on("TL audio"))["ok"] is False


# ── tl_selection, tl_deselect, tl_undo ───────────────────────────


def test_selection_reads_the_title_and_whether_delete_is_enabled():
    w = world()
    reply = drive("tl_selection", w, **on())
    assert reply["title"] == TITLE and reply["delete_enabled"] is True
    w["menus"]["Edit"][1]["enabled"] = False
    assert drive("tl_selection", w, **on())["delete_enabled"] is False
    assert reply["_log"]["clicked"] == []


def test_deselect_uses_the_playback_menu_command():
    reply = drive("tl_deselect", world(), **on())
    assert reply["_log"]["clicked"] == ["Move Insert Marker To Playhead"]


def test_undo_presses_only_an_undo_item_that_names_a_delete():
    reply = drive("tl_undo", world(), **on(expect="Delete"))
    assert reply["clicked"] == "Undo Delete Clip(s)" and reply["_log"]["clicked"] == [
        "Undo Delete Clip(s)"
    ]
    w = world()
    w["menus"]["Edit"][0]["name"] = "Undo Custom Action"
    refused = drive("tl_undo", w, **on(expect="Delete"))
    assert refused["ok"] is False and "Undo Custom Action" in refused["error"]
    assert refused["_log"]["clicked"] == []
    w["menus"]["Edit"][0] = {"name": "Undo Delete Clip(s)", "enabled": False}
    assert drive("tl_undo", w, **on(expect="Delete"))["ok"] is False
    w["menus"]["Edit"] = [{"name": "Cut"}]
    assert "no Undo item" in drive("tl_undo", w, **on(expect="Delete"))["error"]


# ── tl_delete ────────────────────────────────────────────────────

CLIP_TITLE = (
    "Timeline, 3 to 4, selected on Take Lane Edit in TL test, Track 2 of 6, "
    "1 selected clip: Middle, Cursor at 4"
)
LANE_TITLE = "Timeline, 34, selected on Take Lane Empty in TL test, Track 2 of 6"


def test_delete_clip_presses_edit_delete_and_not_delete_time():
    reply = drive(
        "tl_delete",
        world(title=CLIP_TITLE),
        **on(kind="clip", lane_position=1, lane_name="Edit", expect_title=CLIP_TITLE),
    )
    assert reply["sent"] == "Edit > Delete"
    assert reply["_log"]["clicked"] == ["Delete"]
    assert reply["_log"]["menu_opened"] == []


def test_delete_clip_is_not_sent_when_the_selection_is_not_the_proven_one():
    reply = drive(
        "tl_delete",
        world(title=TITLE),
        **on(kind="clip", lane_position=1, lane_name="Edit", expect_title=CLIP_TITLE),
    )
    assert reply["ok"] is False and "selection changed before the delete" in reply["error"]
    assert reply["_log"]["clicked"] == []


def test_delete_clip_is_not_sent_when_edit_delete_is_disabled_or_missing():
    w = world(title=CLIP_TITLE)
    w["menus"]["Edit"][1]["enabled"] = False
    reply = drive(
        "tl_delete",
        w,
        **on(kind="clip", lane_position=1, lane_name="Edit", expect_title=CLIP_TITLE),
    )
    assert (
        reply["ok"] is False and "not enabled" in reply["error"] and reply["_log"]["clicked"] == []
    )
    w["menus"]["Edit"] = [{"name": "Delete Time"}]
    reply = drive(
        "tl_delete",
        w,
        **on(kind="clip", lane_position=1, lane_name="Edit", expect_title=CLIP_TITLE),
    )
    assert reply["ok"] is False and reply["_log"]["clicked"] == []


def test_delete_lane_presses_the_delete_item_of_that_lanes_menu_only():
    w = world(title=LANE_TITLE)
    reply = drive(
        "tl_delete",
        w,
        **on(kind="lane", lane_position=2, lane_name="Empty", expect_title=LANE_TITLE),
    )
    assert reply["sent"] == "lane header menu > Delete"
    assert reply["_log"]["menu_opened"] == ["lane:Empty"]
    assert reply["_log"]["clicked"] == ["popup:Delete, Del"]
    assert "Delete All Take Lanes" in reply["menu"] and "Delete Unused Take Lanes" in reply["menu"]


@pytest.mark.parametrize(
    "items", [["Delete All Take Lanes", "Delete Unused Take Lanes"], ["Duplicate, ⌘D"]]
)
def test_delete_lane_never_presses_a_bulk_delete_item(items):
    w = world(title=LANE_TITLE)
    w["window"]["kids"][0]["kids"][1]["kids"][1]["kids"][4]["menu"] = items
    reply = drive(
        "tl_delete",
        w,
        **on(kind="lane", lane_position=2, lane_name="Empty", expect_title=LANE_TITLE),
    )
    assert reply["ok"] is False and "no 'Delete' item" in reply["error"]
    assert reply["_log"]["clicked"] == []
    assert reply["_log"]["keys"] == ["key:53"]  # the menu is closed again


def test_delete_lane_stops_when_opening_the_menu_changed_the_selection():
    w = world(title=LANE_TITLE, menu_select={"lane:Empty": "Timeline, 34, selected on 12 Lanes"})
    reply = drive(
        "tl_delete",
        w,
        **on(kind="lane", lane_position=2, lane_name="Empty", expect_title=LANE_TITLE),
    )
    assert (
        reply["ok"] is False and "selection changed when the lane's menu opened" in reply["error"]
    )
    assert reply["_log"]["clicked"] == []


def test_delete_lane_stops_for_the_wrong_lane_a_stale_title_or_a_menu_that_never_opens():
    wrong = drive(
        "tl_delete",
        world(title=LANE_TITLE),
        **on(kind="lane", lane_position=1, lane_name="Empty", expect_title=LANE_TITLE),
    )
    assert (
        wrong["ok"] is False and "named 'Edit'" in wrong["error"] and wrong["_log"]["clicked"] == []
    )
    stale = drive(
        "tl_delete",
        world(title=TITLE),
        **on(kind="lane", lane_position=2, lane_name="Empty", expect_title=LANE_TITLE),
    )
    assert stale["ok"] is False and stale["_log"]["menu_opened"] == []
    never = drive(
        "tl_delete",
        world(title=LANE_TITLE, menu_never_opens=True),
        **on(kind="lane", lane_position=2, lane_name="Empty", expect_title=LANE_TITLE),
    )
    assert (
        never["ok"] is False
        and "nothing was deleted" in never["error"]
        and never["_log"]["keys"] == []
    )
    gone = drive(
        "tl_delete",
        world(title=LANE_TITLE),
        **on("Nope", kind="lane", lane_position=2, lane_name="Empty", expect_title=LANE_TITLE),
    )
    assert gone["ok"] is False


def test_unknown_ops_fall_through_to_the_base_driver():
    reply = drive("no_such_op", world(), **on())
    assert reply["ok"] is False and "unknown op" in reply["error"]


def test_state_reports_the_pinned_main_track_row():
    reply = drive("tl_state", world(shown=True), **on())
    assert reply["main_row"] == {"x": 1123, "y": 459, "w": 116, "h": 21}


def test_a_click_on_the_pinned_main_track_clicks_nothing():
    reply = drive("tl_click", world(), **on(x=600, y=470))
    assert reply["ok"] is False and "pinned Main track" in reply["error"]
    assert reply["_log"]["events"] == []


def test_select_track_clicks_the_part_of_the_row_above_the_main_track():
    rows = [track_row("TL test", 400), main_row()]  # 400..507: the Main row (459..480) covers its lower part
    reply = drive("tl_select_track", world(rows), **on("TL test"))
    assert reply["clicked"] == [1233, 429.5]  # the middle of 400..459, not of the whole row
    sliver = [track_row("TL test", 330), main_row(340)]
    refused = drive("tl_select_track", world(sliver), **on("TL test"))
    assert refused["ok"] is False and "too little to click on safely" in refused["error"]
    assert refused["_log"]["events"] == []


# ── header rows that share a name ────────────────────────────────


def same_named_rows():
    return [
        track_row("TL id", -48),
        lane_row("Lane", 190),
        lane_row("Lane", 255),
        lane_row("Lane", 320),
        main_row(),
    ]


def test_same_named_lanes_report_their_own_rows_not_the_first_ones():
    reply = drive("tl_state", world(same_named_rows(), shown=True), **on("TL id"))
    assert reply["lane_names"] == ["Lane", "Lane", "Lane"]
    assert [r["y"] for r in reply["lane_rows"]] == [190, 255, 320]


def test_same_named_tracks_report_their_own_rows():
    rows = [track_row("Gtr", 0), lane_row("A", 100), track_row("Gtr", 200), lane_row("B", 300)]
    reply = drive("tl_state", world(rows), **{"track_name": "Gtr", "occurrence": 1})
    assert reply["lane_names"] == ["B"] and reply["track_row"]["y"] == 200


@pytest.mark.parametrize("position,y", [(0, 190), (1, 255), (2, 320)])
def test_same_named_lanes_open_the_menu_of_the_row_asked_for(position, y):
    w = world(same_named_rows(), shown=True)
    reply = drive("tl_select_lane", w, **on("TL id", lane_position=position, lane_name="Lane"))
    assert reply["ok"] is True, reply
    assert reply["_log"]["menu_rows"] == [y]


# ── how many reads a step makes ──────────────────────────────────


def large_rows(tracks=25, lanes=120):
    """A Set of ``tracks`` tracks whose second one shows ``lanes`` take lanes."""
    rows = [track_row("Drums", -300), track_row("TL test", -48)]
    rows += [lane_row(f"Take {i}", 60 + 65 * i) for i in range(lanes)]
    rows += [track_row(f"Other {i}", 60 + 65 * lanes + 107 * i) for i in range(tracks - 2)]
    return rows + [main_row()]


@pytest.mark.parametrize(
    "op,params",
    [
        ("tl_state", {}),
        ("tl_show", {"on": True}),
        ("tl_click", {"x": 600, "y": 300}),
        ("tl_select_lane", {"lane_position": 3, "lane_name": "Take 3"}),
        (
            "tl_delete",
            {
                "kind": "lane",
                "lane_position": 3,
                "lane_name": "Take 3",
                "expect_title": "Timeline, 34, selected on Take Lane Take 3 in TL test, Track 2 of 25",
            },
        ),
        ("tl_scroll", {"lines": 3, "row": 1}),
    ],
)
def test_the_number_of_reads_does_not_grow_with_the_set(op, params):
    title = "Timeline, 34, selected on Take Lane Take 3 in TL test, Track 2 of 25"
    small = drive(op, world(large_rows(3, 5), title=title), **on(**params))
    large = drive(op, world(large_rows(40, 400), title=title), **on(**params))
    assert small["ok"] is True and large["ok"] is True, (small, large)
    assert large["_log"]["reads"] == small["_log"]["reads"] < 80


def test_state_of_a_large_set_names_every_lane_and_its_own_row():
    reply = drive("tl_state", world(large_rows(), shown=True), **on())
    assert reply["lane_names"] == [f"Take {i}" for i in range(120)]
    assert [r["y"] for r in reply["lane_rows"]] == [60 + 65 * i for i in range(120)]
    assert reply["header_rows"] == 25 + 120 + 1 and reply["track_row_index"] == 1


def test_header_rows_that_change_while_they_are_read_are_read_again():
    reply = drive("tl_state", world(torn_reads=1), **on())
    assert reply["ok"] is True and reply["lane_names"] == ["Keep", "Edit", "Empty"]
    torn = drive("tl_state", world(torn_reads=2), **on())
    assert torn["ok"] is False and "changed while they were read" in torn["error"]


@pytest.mark.parametrize("op", ["tl_select_lane", "tl_delete"])
def test_a_lane_header_is_read_again_by_itself_before_its_menu_is_opened(op):
    w = world(title=LANE_TITLE)
    lane = w["window"]["kids"][0]["kids"][1]["kids"][1]["kids"][4]
    lane["kids"][0]["value_now"] = "Another"  # the row at that index is no longer the lane
    reply = drive(
        op, w, **on(kind="lane", lane_position=2, lane_name="Empty", expect_title=LANE_TITLE)
    )
    assert reply["ok"] is False and "now reads 'Another'" in reply["error"]
    assert reply["_log"]["menu_opened"] == [] and reply["_log"]["clicked"] == []


def test_scroll_answers_with_the_frame_of_the_watched_row():
    reply = drive("tl_scroll", world(same_named_rows()), **on("TL id", lines=2, row=2))
    assert reply["row"] == {"x": 1123, "y": 255, "w": 116, "h": 63}
    assert drive("tl_scroll", world(), **on(lines=2))["row"] is None
    w = world()
    w["window"]["kids"][0]["kids"] = w["window"]["kids"][0]["kids"][:1]
    assert drive("tl_scroll", w, **on(lines=2))["ok"] is False


def test_close_menu_presses_escape_only_when_a_menu_is_open():
    reply = drive("tl_close_menu", world(), **on())
    assert reply["menu_closed"] is True and reply["_log"]["keys"] == []
