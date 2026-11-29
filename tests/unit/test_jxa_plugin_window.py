"""The plug-in window JXA ops (live_plugin_window_jxa.PLUGIN_WINDOW_JXA) against a fake of Live.

The real script runs under Node with System Events, ObjC and the CoreGraphics window list
replaced by fakes laid out as Live 12.4.16 was observed: the set window holds one unnamed
group whose children include Control, Arrangement (with the Track Headers outline) and
Device Detail (one "Device Group" per device); a plug-in window is an AXFloatingWindow.
Nothing here reaches osascript or a screen. Every op that changes something does it with
an accessibility action or attribute; the fake records them, and no test lets a click happen.
"""

import json
import os
import shutil
import subprocess
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))

from MCP_Server import live_export as le  # noqa: E402

NODE = shutil.which("node")
pytestmark = pytest.mark.skipif(NODE is None, reason="node is not installed")

_PRELUDE = r"""
var WORLD = JSON.parse(process.argv[2]);
var LOG = {pressed: [], clicked: [], focused: [], activated: []};
function delay() {}
function build(spec, parent) {
  var o = {spec: spec, parent: parent};
  o.role = function () { return spec.role; };
  o.subrole = function () { return spec.subrole || null; };
  o.description = function () { return spec.description || ''; };
  o.title = function () { return ''; };
  o.name = function () { return spec.name || ''; };
  o.value = function () { return spec.value === undefined ? null : spec.value; };
  o.enabled = function () { return true; };
  o.position = function () { return spec.pos || [0, 0]; };
  o.size = function () { return spec.size || [0, 0]; };
  o.kids = (spec.kids || []).map(function (k) { return build(k, o); });
  o.sheets = [];
  // JXA resolves an element of a list by its name: a list element whose name is shared by an
  // earlier sibling is that sibling (seen on Live with the same plug-in twice on one track).
  var ui = function () {
    return o.kids.map(function (k) {
      return o.kids.filter(function (x) {
        return x.spec.name && x.spec.name === k.spec.name && x.spec.role === k.spec.role;
      })[0] || k;
    });
  };
  o.kids.forEach(function (k, i) { ui[i] = k; });
  Object.defineProperty(ui, 'length', {value: o.kids.length});
  o.uiElements = ui;
  o.entireContents = function () { return []; };
  o.attributes = {byName: function (n) {
    var holder = {};
    Object.defineProperty(holder, 'value', {
      get: function () { return function () {
        if (n === 'AXModal') return false;
        if (n === 'AXFocused') return !!spec.focused;
        throw new Error("Can't get object.");
      }; },
      set: function (v) {
        if (n !== 'AXFocused') throw new Error("Can't set " + n);
        LOG.focused.push(spec.rowIndex);
        WORLD.onFocus && WORLD.onFocus(spec.rowIndex);
        (parent ? parent.kids : []).forEach(function (s) { s.spec.focused = false; });
        spec.focused = !!v;
        if (spec.selects !== undefined) WORLD.selected = spec.selects;
      }
    });
    return holder;
  }};
  o.actions = {byName: function () { return {perform: function () {
    LOG.pressed.push(spec.description || spec.name);
    if (spec.onPress === 'toggle') spec.value = spec.value ? 0 : 1;
  }}; }};
  return o;
}
var windows = WORLD.windows.map(function (w) { return build(w, null); });
function fakeProc(spec) {
  return {
    name: function () { return spec.name; }, bundleIdentifier: function () { return spec.bundle; },
    unixId: function () { return spec.pid; },
    get frontmost() { return WORLD.front === spec.pid; },
    set frontmost(v) { if (v) { WORLD.front = spec.pid; LOG.activated.push(spec.pid); } },
    windows: function () { return windows; }
  };
}
var PROCS = WORLD.procs.map(fakeProc);
FAKE = {};
function Application(name) {
  return {processes: {whose: function (q) {
    return PROCS.filter(function (p) {
      if (q.bundleIdentifier !== undefined) return p.bundleIdentifier() === q.bundleIdentifier;
      if (q.unixId !== undefined) return p.unixId() === q.unixId;
      if (q.frontmost !== undefined) return p.frontmost === q.frontmost;
      return true;
    });
  }}};
}
var ObjC = {import: function () {}, castRefToObject: function (x) { return x; }, deepUnwrap: function (x) { return x; }};
var $ = {NSEvent: {mouseLocation: WORLD.pointer || {x: 5, y: 6}}, kCGWindowListOptionAll: 0, kCGNullWindowID: 0,
         CGWindowListCopyWindowInfo: function () { return WORLD.cg || []; }};
"""

_EPILOGUE = r"""
var reply = JSON.parse(run([process.argv[1]]));
reply._log = LOG;
console.log(JSON.stringify(reply));
"""

LIVE_PID = 777


def el(role, description="", name="", value=None, kids=(), **extra):
    return {"role": role, "description": description, "name": name, "value": value,
            "kids": list(kids), **extra}


def group(name, kids=(), description="group"):
    return el("AXGroup", description, name, kids=kids)


def track_row(name, index):
    return el("AXRow", "outline row", name, rowIndex=index, selects=index,
              kids=[el("AXTextField", "Track Title Bar", "", name)])


def extra_row(description, name):
    return el("AXRow", "outline row", name, kids=[el("AXTextField", description, "", name)])


def device_group(name, window_open=None):
    kids = [el("AXCheckBox", "Device Activator", "", 1)]
    if window_open is not None:
        kids.append(el("AXCheckBox", "Show/Hide Plug-In Window", "", 1 if window_open else 0,
                       onPress="toggle"))
    kids.append(el("AXStaticText", "text", name, name))
    return el("AXGroup", "Device Group", name, kids=kids)


def live_window(rows=None, devices=None, title="Song"):
    rows = rows if rows is not None else [
        track_row("Drums, Armed", 0), track_row("Guitar", 1), track_row("Vocals", 2),
        extra_row("Return Track Title Bar", "A-Reverb"),
        extra_row("Main Track Title Bar", "Main")]
    devices = devices if devices is not None else [device_group("kHs Gain", False)]
    control = group("Control", [group("Playback", [el("AXCheckBox", "Play", "", 0)])])
    top = group("", [
        control,
        group("Arrangement", [el("AXOutline", "Track Headers", "", kids=rows)]),
        group("Device Detail", devices)])
    return {"role": "AXWindow", "subrole": "AXStandardWindow", "name": title, "kids": [top],
            "pos": [0, 29], "size": [1496, 938]}


def plugin_window(title="kHs Gain/Vocals"):
    return {"role": "AXWindow", "subrole": "AXFloatingWindow", "name": title, "kids": [],
            "pos": [47, 72], "size": [235, 208]}


def world(**over):
    base = {"windows": [live_window()], "front": 501, "pointer": {"x": 185, "y": 271},
            "procs": [{"name": "Terminal", "bundle": "com.apple.Terminal", "pid": 501},
                      {"name": "Live", "bundle": le.LIVE_BUNDLE_ID, "pid": LIVE_PID}],
            "cg": []}
    base.update(over)
    return base


def drive(op, w, **params):
    cmd = dict(params, op=op, bundle=le.LIVE_BUNDLE_ID)
    done = subprocess.run(
        [NODE, "-e", _PRELUDE + le.JXA_DRIVER + _EPILOGUE, "--", json.dumps(cmd), json.dumps(w)],
        capture_output=True, text=True, timeout=30)
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout.strip().splitlines()[-1])


# ── environment ──────────────────────────────────────────────────


def test_pw_env_reports_the_frontmost_app_the_pointer_and_lives_pid():
    reply = drive("pw_env", world())
    assert reply["frontmost"] == {"name": "Terminal", "bundle": "com.apple.Terminal", "pid": 501}
    assert reply["pointer"] == {"x": 185, "y": 271} and reply["live_pid"] == LIVE_PID
    assert reply["_log"]["pressed"] == [] and reply["_log"]["clicked"] == []


def test_pw_activate_makes_that_process_frontmost_and_sends_no_input():
    reply = drive("pw_activate", world(front=LIVE_PID), pid=501)
    assert reply["frontmost"]["pid"] == 501 and reply["_log"]["activated"] == [501]
    assert reply["_log"]["pressed"] == [] and reply["_log"]["clicked"] == []


def test_pw_activate_refuses_a_process_that_does_not_exist():
    reply = drive("pw_activate", world(), pid=424242)
    assert reply["ok"] is False and "424242" in reply["error"]


# ── the window list ──────────────────────────────────────────────


def test_pw_windows_lists_live_windows_with_ids_titles_and_bounds_and_marks_the_set_window():
    cg = [{"kCGWindowNumber": 75348, "kCGWindowOwnerPID": LIVE_PID, "kCGWindowName": "kHs Gain/Vocals",
           "kCGWindowBounds": {"X": 47, "Y": 72, "Width": 235, "Height": 208},
           "kCGWindowLayer": 3, "kCGWindowIsOnscreen": 1},
          {"kCGWindowNumber": 9, "kCGWindowOwnerPID": 501, "kCGWindowBounds": {"X": 1, "Y": 2,
           "Width": 3, "Height": 4}, "kCGWindowLayer": 0}]
    reply = drive("pw_windows", world(windows=[live_window(), plugin_window()], cg=cg))
    assert reply["live_pid"] == LIVE_PID
    assert reply["cg"][0] == {"id": 75348, "pid": LIVE_PID, "name": "kHs Gain/Vocals", "x": 47,
                              "y": 72, "w": 235, "h": 208, "layer": 3, "onscreen": True}
    assert reply["cg"][1]["pid"] == 501 and reply["cg"][1]["name"] == "" and reply["cg"][1]["onscreen"] is False
    by_name = {w["name"]: w for w in reply["ax"]}
    assert by_name["Song"]["main"] is True and by_name["kHs Gain/Vocals"]["main"] is False
    assert by_name["kHs Gain/Vocals"]["subrole"] == "AXFloatingWindow"
    assert by_name["kHs Gain/Vocals"]["w"] == 235


# ── selecting a track ────────────────────────────────────────────


def test_pw_select_track_focuses_the_row_of_the_index_th_ordinary_track():
    reply = drive("pw_select_track", world(), index=2)
    assert reply["_log"]["focused"] == [2]
    # the only action is raising the set window, so that Live honours the focus
    assert reply["_log"]["pressed"] == ["Song"] and reply["_log"]["clicked"] == []


def test_pw_select_track_skips_return_main_and_automation_rows():
    rows = [extra_row("Automation Lane Header", "Volume"), track_row("Drums", 0),
            extra_row("Return Track Title Bar", "A"), track_row("Guitar", 1)]
    reply = drive("pw_select_track", world(windows=[live_window(rows=rows)]), index=1)
    assert reply["_log"]["focused"] == [1]


@pytest.mark.parametrize("index", [3, 9])
def test_pw_select_track_refuses_an_index_with_no_track_row(index):
    reply = drive("pw_select_track", world(), index=index)
    assert reply["ok"] is False and "3 track(s)" in reply["error"]
    assert reply["_log"]["focused"] == []


def test_pw_select_track_without_track_headers_says_so():
    bare = live_window(rows=[])
    bare["kids"][0]["kids"][1]["kids"] = []
    reply = drive("pw_select_track", world(windows=[bare]), index=0)
    assert reply["ok"] is False and "track headers" in reply["error"]


# ── the device's window button ───────────────────────────────────


@pytest.mark.parametrize("is_open", [False, True])
def test_pw_device_button_reads_whether_the_window_is_open_and_presses_nothing(is_open):
    w = world(windows=[live_window(devices=[device_group("kHs Gain", is_open)])])
    reply = drive("pw_device_button", w, device_index=0, device_name="kHs Gain")
    assert reply["found"] is True and reply["state"] is is_open
    assert reply["_log"]["pressed"] == []


def test_pw_press_device_button_presses_it_once_and_reads_the_new_state_back():
    w = world(windows=[live_window(devices=[device_group("kHs Gain", False)])])
    reply = drive("pw_press_device_button", w, device_index=0, device_name="kHs Gain")
    assert reply["pressed"] is True and reply["state"] is True
    assert reply["_log"]["pressed"] == ["Show/Hide Plug-In Window"] and reply["_log"]["clicked"] == []


def test_the_nth_device_is_found_among_several_in_the_chain():
    devices = [device_group("thall amp", False), device_group("kHs Gain", True)]
    reply = drive("pw_device_button", world(windows=[live_window(devices=devices)]),
                  device_index=1, device_name="kHs Gain")
    assert reply["found"] is True and reply["state"] is True
    assert reply["devices"] == ["thall amp", "kHs Gain"]


def test_a_device_with_another_name_at_that_position_is_not_found_and_nothing_is_pressed():
    reply = drive("pw_press_device_button", world(), device_index=0, device_name="Other")
    assert reply["found"] is False and "'kHs Gain', not 'Other'" in reply["error"]
    assert reply["_log"]["pressed"] == []


def test_a_device_index_past_the_devices_shown_is_not_found():
    reply = drive("pw_device_button", world(), device_index=3, device_name="kHs Gain")
    assert reply["found"] is False and "1 device(s)" in reply["error"]


def test_a_device_without_a_window_button_is_reported_as_not_a_plugin():
    w = world(windows=[live_window(devices=[device_group("Reverb", None)])])
    reply = drive("pw_device_button", w, device_index=0, device_name="Reverb")
    assert reply["found"] is False and "Show/Hide Plug-In Window" in reply["error"]


def test_a_missing_device_view_is_reported():
    w = live_window()
    w["kids"][0]["kids"] = w["kids"][0]["kids"][:2]
    reply = drive("pw_device_button", world(windows=[w]), device_index=0, device_name="x")
    assert reply["ok"] is False and "Device View" in reply["error"]


def test_two_devices_with_the_same_name_are_read_and_pressed_by_position():
    devices = [device_group("kHs Gain", False), device_group("kHs Gain", True)]
    w = world(windows=[live_window(devices=devices)])
    first = drive("pw_device_button", w, device_index=0, device_name="kHs Gain")
    second = drive("pw_device_button", w, device_index=1, device_name="kHs Gain")
    assert first["state"] is False and second["state"] is True
    pressed = drive("pw_press_device_button", w, device_index=1, device_name="kHs Gain")
    assert pressed["state"] is False and pressed["_log"]["pressed"] == ["Show/Hide Plug-In Window"]
    other = drive("pw_press_device_button", w, device_index=0, device_name="kHs Gain")
    assert other["state"] is True
