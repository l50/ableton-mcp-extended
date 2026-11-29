"""The JXA ops the Track Delay tools add, run under Node against a fake System Events.

The fake is laid out as Live 12.4.16 was observed: the set window's unnamed top group holds the
Control bar and a 'Mixer' group of strips (AXGroup 'Mixer Panel Group', named by track name),
each with a 'Delay Amount' slider, a 'Delay Unit' switch and more. View > Mixer and
View > Mixer Controls > Track Options are check-marked menu items. Focusing the slider and typing
turns it into a text field until Return (commit, clamped to the range) or Esc (abandon). Nothing
here reaches osascript or a screen.
"""

import json
import os
import shutil
import subprocess
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))

from MCP_Server import live_export, live_track_delay as td  # noqa: E402
from tests.unit.test_jxa_ui_state import control_bar, group  # noqa: E402

NODE = shutil.which("node")
pytestmark = pytest.mark.skipif(NODE is None, reason="node is not installed")

_PRELUDE = r"""
var WORLD = JSON.parse(process.argv[2]);
var LOG = {pressed: [], clicked: [], keys: [], frontmost_set: 0};
function delay() {}
var BY_ID = {};
var FOCUS = null;
var STATE = {menus: WORLD.menus, sliders: {}};
function numberOf(o) { return o.state.value; }
function build(spec, parent) {
  var o = {spec: spec, parent: parent, state: {value: spec.value, editing: false, typed: ''}};
  if (spec.id) BY_ID[spec.id] = o;
  o.role = function () { return o.state.editing ? 'AXTextField' : spec.role; };
  o.subrole = function () { return spec.subrole || null; };
  o.description = function () { return spec.description || ''; };
  o.title = function () { return spec.title || ''; };
  o.name = function () { return spec.name || ''; };
  o.value = function () { return o.state.editing ? o.state.typed : o.state.value; };
  o.enabled = function () { return spec.enabled !== false; };
  Object.defineProperty(o, 'focused', {
    get: function () { return function () { return FOCUS === o; }; },
    set: function (v) { if (v && !spec.refuseFocus) FOCUS = o; }
  });
  o.sheets = [];
  o.kids = (spec.kids || []).map(function (k) { return build(k, o); });
  o.uiElements = function () { return o.kids; };
  o.entireContents = function () {
    var out = [];
    (function walk(list) { list.forEach(function (c) { out.push(c); walk(c.kids); }); })(o.kids);
    return out;
  };
  o.attributes = {byName: function (n) { return {value: function () {
    if (n === 'AXParent') return o.parent;
    if (spec.slider) {
      if (n === 'AXValue') return o.state.value;
      if (n === 'AXMinValue') return o.state.unit === 'Smp' ? -44100 : -1000;
      if (n === 'AXMaxValue') return o.state.unit === 'Smp' ? 44100 : 1000;
      if (n === 'AXValueDescription') {
        var v = o.state.value;
        return o.state.unit === 'Smp' ? String(Math.round(v)) : (Math.abs(v) < 1000 ? v.toFixed(2) : String(Math.round(v)));
      }
    }
    throw new Error("Can't get object.");
  }}; }};
  o.actions = {byName: function () { return {perform: function () {
    LOG.pressed.push(spec.description || spec.name);
    if (spec.unitSwitch) {
      var slider = BY_ID.slider_of[spec.strip];
      var toSamples = o.state.value === 'ms';
      o.state.value = toSamples ? 'Smp' : 'ms';
      slider.state.unit = o.state.value;
      slider.state.value = toSamples ? slider.state.value * 44.1 : slider.state.value / 44.1;
    }
  }}; }};
  return o;
}
BY_ID.slider_of = {};
var windows = WORLD.windows.map(function (w) { return build(w, null); });
// every slider knows its unit and the switch that holds it
windows.forEach(function (w) {
  (function walk(list) { list.forEach(function (c) {
    if (c.spec.slider) { c.state.unit = 'ms'; BY_ID.slider_of[c.spec.strip] = c; }
    walk(c.kids); }); })(w.kids);
});
windows.forEach(function (w) {
  (function walk(list) { list.forEach(function (c) { if (c.spec.unitSwitch && WORLD.unit_smp === c.spec.strip) {
    c.state.value = 'Smp'; var s = BY_ID.slider_of[c.spec.strip]; s.state.unit = 'Smp'; s.state.value = s.state.value * 44.1; }
    walk(c.kids); }); })(w.kids);
});
if (WORLD.start_edit) {
  var started = BY_ID.slider_of[WORLD.start_edit];
  FOCUS = started; started.state.editing = true; started.state.typed = '-9';
}
function menuTree(name) { return STATE.menus[name]; }
function itemsOf(list) {
  return list.map(function (item) {
    var o = {name: function () { return item.name; }, enabled: function () { return item.enabled !== false; },
      attributes: {byName: function (n) { return {value: function () {
        if (n === 'AXMenuItemMarkChar') return item.on ? '✓' : null; throw new Error("Can't get object."); }}; }},
      click: function () { LOG.clicked.push(item.name); if (!item.stuck) item.on = !item.on; }};
    if (item.items) o.menus = [{menuItems: function () { return itemsOf(item.items); }}];
    return o;
  });
}
function menuWrap(list) {
  var w = {menus: [{menuItems: function () { return itemsOf(list); }}]};
  w.menus[0].menuItems.byName = function (name) {
    var found = list.filter(function (i) { return i.name === name; })[0];
    if (!found) throw new Error("Can't get object.");
    return {menus: [{menuItems: Object.assign(function () { return itemsOf(found.items); }, {byName: function (n2) {
      var f2 = found.items.filter(function (i) { return i.name === n2; })[0];
      if (!f2) throw new Error("Can't get object.");
      return {menus: [{menuItems: function () { return itemsOf(f2.items); }}]};
    }})}]};
  };
  return w.menus[0];
}
var FAKE_PROC = {
  windows: function () { return windows; },
  get frontmost() { var v = WORLD.frontmost !== false || LOG.frontmost_set > 0; return function () { return v; }; },
  set frontmost(v) { LOG.frontmost_set++; },
  attributes: {byName: function (n) { return {value: function () {
    if (n === 'AXFocusedUIElement') return FOCUS; throw new Error("Can't get object."); }}; }},
  menuBars: [{menuBarItems: {byName: function (menu) {
    if (!STATE.menus[menu]) throw new Error("Can't get object.");
    return {menus: [menuWrap(STATE.menus[menu])]};
  }}}]
};
var FAKE_SE = {
  processes: {whose: function () { return [FAKE_PROC]; }},
  keystroke: function (text) {
    LOG.keys.push('type:' + text);
    if (FOCUS && FOCUS.spec.slider && !WORLD.never_edits) { FOCUS.state.editing = true; FOCUS.state.typed = text; }
  },
  keyCode: function (code) {
    LOG.keys.push('key:' + code);
    if (!FOCUS || !FOCUS.state.editing) return;
    if (code === 36 && !WORLD.return_ignored) {
      var n = parseFloat(FOCUS.state.typed);
      if (!isNaN(n)) {
        var max = FOCUS.state.unit === 'Smp' ? 44100 : 1000;
        FOCUS.state.value = Math.max(-max, Math.min(max, n));
      }
      FOCUS.state.editing = false;
    } else if (code === 53 && !WORLD.esc_ignored) { FOCUS.state.editing = false; }
  }
};
function Application(name) { return FAKE_SE; }
"""

_EPILOGUE = r"""
var reply = JSON.parse(run([process.argv[1]]));
reply._log = LOG;
console.log(JSON.stringify(reply));
"""


def strip(name, value=0.0, unit_ms=True):
    sid = f"strip-{name}"
    return {
        "role": "AXGroup", "description": "Mixer Panel Group", "name": name,
        "kids": [
            {"role": "AXStaticText", "description": "text", "name": "Track Delay", "value": "Track Delay"},
            {"role": "AXSlider", "description": "Delay Amount", "value": value, "slider": True,
             "strip": sid, "id": f"field-{sid}"},
            {"role": "AXButton", "subrole": "AXSwitch", "description": "Delay Unit", "value": "ms",
             "unitSwitch": True, "strip": sid, "id": f"unit-{sid}"},
        ],
    }


def window(strips, mixer=True, control=None):
    kids = [control or control_bar(), group("Browser"), group("Arrangement")]
    if mixer:
        kids.append(group("Mixer", strips))
    return {"role": "AXWindow", "subrole": "AXStandardWindow", "name": "Song", "kids": [group("", kids)]}


def menus(mixer=True, section=False, stuck=()):
    return {"View": [
        {"name": "Mixer", "on": mixer, "stuck": "Mixer" in stuck},
        {"name": "Mixer Controls", "items": [
            {"name": "In/Out", "on": True}, {"name": "Track Options", "on": section,
                                             "stuck": "Track Options" in stuck}]},
    ]}


def world(strips=None, mixer=True, section=True, **extra):
    strips = strips if strips is not None else [strip("Drums"), strip("Bass", -15.0), strip("Keys")]
    shown = [s for s in strips] if section else [
        {**s, "kids": [k for k in s["kids"] if k.get("description") in (None, "text")][:0]} for s in strips]
    return {"windows": [window(shown, mixer)], "menus": menus(mixer, section), **extra}


def drive(op, w, **params):
    cmd = dict(params, op=op, bundle=live_export.LIVE_BUNDLE_ID)
    proc = subprocess.run(
        [NODE, "-e", _PRELUDE + td.build_script() + _EPILOGUE, "--", json.dumps(cmd), json.dumps(w)],
        capture_output=True, text=True, timeout=30,
    )
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout.strip().splitlines()[-1])


def state(w, name="Bass", occurrence=0):
    return drive("delay_state", w, track_name=name, occurrence=occurrence)


# ── delay_state ──────────────────────────────────────────────────


def test_state_reads_the_unit_value_text_range_and_the_menu_marks():
    reply = state(world())
    assert reply["ok"] is True
    assert reply["strip_found"] is True and reply["field_found"] is True
    assert (reply["unit"], reply["value"], reply["text"]) == ("ms", -15.0, "-15.00")
    assert (reply["min"], reply["max"]) == (-1000.0, 1000.0)
    assert reply["mixer_visible"] is True and reply["section_shown"] is True
    assert reply["editing"] is False and reply["strip_count"] == 1
    assert reply["_log"]["clicked"] == [] and reply["_log"]["keys"] == []


def test_state_in_samples_reports_samples_and_the_range_in_samples():
    reply = state(world(unit_smp="strip-Bass"))
    assert reply["unit"] == "samples"
    assert reply["value"] == pytest.approx(-15.0 * 44.1)
    assert reply["text"] == "-661" and (reply["min"], reply["max"]) == (-44100.0, 44100.0)


def test_state_with_the_section_hidden_finds_the_strip_but_no_field():
    reply = state(world(section=False))
    assert reply["strip_found"] is True and reply["field_found"] is False
    assert reply["section_shown"] is False and reply["unit"] is None


def test_state_with_the_mixer_hidden_finds_no_strip():
    reply = state(world(mixer=False, section=False))
    assert reply["mixer_visible"] is False and reply["strip_found"] is False
    assert reply["strip_count"] == 0


def test_state_picks_the_nth_strip_of_a_shared_name_and_counts_them():
    w = world(strips=[strip("Gtr", 1.0), strip("Gtr", 2.0), strip("Other")])
    first, second = state(w, "Gtr", 0), state(w, "Gtr", 1)
    assert (first["value"], second["value"]) == (1.0, 2.0)
    assert first["strip_count"] == 2 and state(w, "Gtr", 2)["strip_found"] is False


def test_state_for_an_unknown_name_finds_nothing():
    reply = state(world(), "Nope")
    assert reply["strip_found"] is False and reply["strip_count"] == 0


def test_state_without_a_set_window_is_an_error():
    reply = state({"windows": [], "menus": menus()})
    assert reply["ok"] is False and "set window could not be read" in reply["error"]


def test_state_with_unreadable_menus_reports_null_marks():
    w = world()
    w["menus"] = {}
    reply = state(w)
    assert reply["mixer_visible"] is None and reply["section_shown"] is None


def test_state_while_a_field_is_being_edited_says_so_and_reads_no_value():
    reply = state(world(start_edit="strip-Bass"))
    assert reply["editing"] is True and reply["field_found"] is True
    assert reply["value"] is None and reply["text"] is None


def test_state_does_not_call_a_slider_that_has_focus_an_edit():
    assert state(world())["editing"] is False


# ── delay_view ───────────────────────────────────────────────────


def test_view_turns_the_mixer_and_the_section_on_through_their_menu_items():
    reply = drive("delay_view", world(mixer=False, section=False), track_name="Bass",
                  occurrence=0, mixer=True, section=True)
    assert reply["ok"] is True and reply["changed"] == ["mixer", "section"]
    assert reply["_log"]["clicked"] == ["Mixer", "Track Options"]


def test_view_changes_nothing_that_is_already_as_asked():
    reply = drive("delay_view", world(), track_name="Bass", occurrence=0, mixer=True, section=True)
    assert reply["changed"] == [] and reply["_log"]["clicked"] == []


def test_view_reports_a_menu_item_that_did_not_change():
    w = world(section=False)
    w["menus"] = menus(True, False, stuck=("Track Options",))
    reply = drive("delay_view", w, track_name="Bass", occurrence=0, section=True)
    assert reply["ok"] is False and "did not turn on" in reply["error"]


def test_view_reports_a_menu_item_that_is_missing():
    w = world()
    w["menus"] = {"View": [{"name": "Mixer", "on": True}]}
    reply = drive("delay_view", w, track_name="Bass", occurrence=0, section=True)
    assert reply["ok"] is False and "was not found" in reply["error"]


def test_view_switches_the_unit_with_the_delay_unit_switch_and_the_value_follows():
    reply = drive("delay_view", world(unit_smp="strip-Bass"), track_name="Bass", occurrence=0, unit="ms")
    assert reply["ok"] is True and reply["changed"] == ["unit"]
    assert reply["_log"]["pressed"] == ["Delay Unit"]


def test_view_leaves_the_unit_alone_when_it_is_already_right():
    reply = drive("delay_view", world(), track_name="Bass", occurrence=0, unit="ms")
    assert reply["changed"] == [] and reply["_log"]["pressed"] == []


# ── delay_type ───────────────────────────────────────────────────


def test_type_focuses_the_field_types_the_text_and_commits_with_return():
    reply = drive("delay_type", world(), track_name="Bass", occurrence=0, text="-12.5")
    assert reply["ok"] is True and reply["typed"] == "-12.5"
    assert reply["_log"]["keys"] == ["type:-12.5", "key:36"]
    assert reply["_log"]["frontmost_set"] >= 0


def test_type_is_refused_when_the_field_does_not_get_keyboard_focus():
    w = world()
    w["windows"][0]["kids"][0]["kids"][3]["kids"][1]["kids"][1]["refuseFocus"] = True
    reply = drive("delay_type", w, track_name="Bass", occurrence=0, text="-12.5")
    assert reply["ok"] is False and "did not get keyboard focus" in reply["error"]
    assert reply["_log"]["keys"] == []


def test_type_sends_no_return_when_the_field_did_not_open_for_editing():
    reply = drive("delay_type", world(never_edits=True), track_name="Bass", occurrence=0, text="-3")
    assert reply["ok"] is False and "did not open for editing" in reply["error"]
    assert reply["_log"]["keys"] == ["type:-3"]


def test_type_reports_a_field_still_open_after_return():
    reply = drive("delay_type", world(return_ignored=True), track_name="Bass", occurrence=0, text="-3")
    assert reply["ok"] is False and "still open for editing after Return" in reply["error"]


def test_type_without_the_strip_or_the_field_is_an_error_and_types_nothing():
    missing = drive("delay_type", world(), track_name="Nope", occurrence=0, text="1")
    assert missing["ok"] is False and "strip of track Nope was not found" in missing["error"]
    hidden = drive("delay_type", world(section=False), track_name="Bass", occurrence=0, text="1")
    assert hidden["ok"] is False and "Track Delay field was not found" in hidden["error"]
    assert missing["_log"]["keys"] == [] and hidden["_log"]["keys"] == []


# ── delay_abandon ────────────────────────────────────────────────


def test_abandon_does_nothing_when_no_field_is_open():
    reply = drive("delay_abandon", world(), track_name="Bass", occurrence=0)
    assert reply["editing"] is False and reply["_log"]["keys"] == []


def test_abandon_presses_escape_on_an_open_field_and_the_value_is_unchanged():
    reply = drive("delay_abandon", world(start_edit="strip-Bass"), track_name="Bass", occurrence=0)
    assert reply["editing"] is False and reply["_log"]["keys"] == ["key:53"]


def test_abandon_reports_a_field_that_stayed_open():
    reply = drive("delay_abandon", world(start_edit="strip-Bass", esc_ignored=True),
                  track_name="Bass", occurrence=0)
    assert reply["editing"] is True


def test_base_ui_ops_fall_through_from_track_delay_dispatch():
    reply = drive("stop_transport", world())
    assert reply["ok"] is True and reply["pressed"] == "Stop"
    assert reply["_log"]["pressed"] == ["Stop"]
