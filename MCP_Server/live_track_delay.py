"""A track's Track Delay: read it, set it, and report the value Live shows.

What Live's script API can do (probed on Live 12.4.16, see the pull request):
nothing. ``Track`` (210 public attributes) and ``MixerDevice`` (23) have no
delay, latency or offset attribute, so Track Delay can be neither read nor
written through the Remote Script. It lives in the mixer, so this module runs
the steps a person would, through the accessibility driver of live_export.py,
with the guard and the clean-up of live_ui_state.py:

1. Refuse (nothing touched) unless the UI is safe to drive.
2. Address the track through the Remote Script (its number and name), so a
   wrong strip is never typed into. The mixer's strips are named by track name.
3. Make the field readable. The mixer's Track Delay field is hidden until
   View > Mixer Controls > Track Options is on, and the unit it shows
   (ms or samples) is a per-track switch. The mixer, the section and the unit
   are switched only as far as needed, and put back and read back afterwards.
4. Type the value into the field with keystrokes (never the pasteboard):
   focus the field, type, Return. Live keeps the value as a 32-bit float, so
   the field's value reads back to a few millionths of a millisecond, and its
   text shows two decimals in ms.
5. Put everything back (no open edit field, view, keyboard focus, no time
   selection, the transport as found) and say so.

What a tool returns is the value Live shows after the write, never the value
asked for. When that differs from the request by more than the tolerance the
tool fails and says so.
"""

from __future__ import annotations

import math
import re
import subprocess
from collections.abc import Callable
from typing import Any

from MCP_Server import live_export, live_ui_state

MS = "ms"
SAMPLES = "samples"
UNITS = (MS, SAMPLES)

# The value Live shows after a write must be within this many milliseconds of the request. Live
# keeps the value as a 32-bit float (a typed -15.123 reads back as -15.123000145), so a good write
# lands within about a millionth of a millisecond; the typed text is rounded to four decimals
# (0.00005 ms). A thousandth of a millisecond is far below one sample (0.0227 ms at 44.1 kHz).
TOLERANCE_MS = 0.001
# The field's text shows two decimals in milliseconds: its number may differ from the value by this.
DISPLAY_RESOLUTION_MS = 0.01
# Live accepts this much delay either way (+-44100 samples at 44.1 kHz) and clamps anything beyond.
MIN_MS = -1000.0
MAX_MS = 1000.0

MIXER_MENU = ["View", "Mixer"]
SECTION_MENU = ["View", "Mixer Controls", "Track Options"]
FOCUS_MENUS = {"arrangement": "Arrangement View", "session": "Session View"}
MASTER_STRIP_NAME = "Main"

_TEXT = re.compile(r"^\s*(?P<sign>[+\-−‒–])?\s*(?P<number>\d+(?:[.,]\d+)?|[.,]\d+)\s*$")
_TYPED = re.compile(r"^-?\d+(?:\.\d+)?$")


class TrackDelayError(Exception):
    """A step failed or could not be proven; the message is reported verbatim."""


# ── arguments and text ───────────────────────────────────────────


def validate_ms(ms: Any) -> float:
    """A delay in milliseconds: a finite number inside the range Live's field accepts."""
    if isinstance(ms, bool) or not isinstance(ms, (int, float)):
        raise ValueError(f"ms must be a number of milliseconds (got {ms!r})")
    value = float(ms)
    if not math.isfinite(value):
        raise ValueError(f"ms must be a finite number of milliseconds (got {ms!r})")
    if not MIN_MS <= value <= MAX_MS:
        raise ValueError(
            f"ms {value:g} is outside the range Live's Track Delay accepts "
            f"({MIN_MS:g} to {MAX_MS:g} ms)"
        )
    return value


def parse_shown_number(text: Any) -> float:
    """The number in what Live's Track Delay field shows ("-15.00", "1000", "-661").

    The field's text carries no unit: the unit comes from the field's Delay Unit
    switch, so a text is only a number here.
    """
    shown = "" if text is None else str(text)
    match = _TEXT.match(shown)
    if not match:
        raise TrackDelayError(f"Live's Track Delay field shows {shown!r}, which is not a number")
    value = float(match.group("number").replace(",", "."))
    if match.group("sign") and match.group("sign") != "+":
        value = -value
    return value


def format_ms(ms: float) -> str:
    """The text typed into the field for a delay in milliseconds (at most four decimals)."""
    text = f"{ms:.4f}".rstrip("0").rstrip(".")
    return "0" if text in ("", "-0") else text


def same_within(shown: float, requested: float, tolerance: float = TOLERANCE_MS) -> bool:
    """Whether the value Live shows is the one asked for, to the tolerance."""
    return abs(shown - requested) <= tolerance + 1e-9


# ── addressing the track ─────────────────────────────────────────


def _default_live() -> Any:
    from MCP_Server import connection

    return connection.get_ableton_connection()


def resolve_track(live: Any, track: Any) -> dict[str, Any]:
    """The track a tool was asked for, read from Live.

    Returns {number (1-based), name, kind, occurrence, same_name}: where the
    track's strip is among the mixer strips of that name (tracks in order, then
    returns, then the master), and how many strips carry that name. A number
    is the 1-based track number (groups included); text is a track name
    (case-insensitive, exact). Returns and the master track have no
    Track Delay here and are refused.
    """
    if isinstance(track, bool) or not isinstance(track, (int, str)):
        raise ValueError(f"track must be a 1-based number or a track name (got {track!r})")
    rows = live.send_command("list_tracks", {"include_returns": True, "include_master": True})
    # The Remote Script's rows number tracks from 0; the tools' numbers start at 1.
    all_rows = [dict(row) for row in rows.get("tracks") or []]
    for row in all_rows:
        if row.get("index") is not None:
            row["index"] = int(row["index"]) + 1
    tracks = [row for row in all_rows if row.get("index") is not None]

    def strip_name(row: dict[str, Any]) -> str:
        return MASTER_STRIP_NAME if row.get("kind") == "master" else str(row.get("name", ""))

    if isinstance(track, int):
        matches = [row for row in tracks if row.get("index") == track]
        if not matches:
            raise ValueError(f"track {track} does not exist: the Set has {len(tracks)} track(s)")
    else:
        matches = [row for row in tracks if str(row.get("name", "")).lower() == track.lower()]
        if not matches:
            raise ValueError(f"no track is named {track!r}")
        if len(matches) > 1:
            numbers = ", ".join(str(row.get("index")) for row in matches)
            raise ValueError(
                f"{len(matches)} tracks are named {matches[0].get('name')!r} "
                f"(tracks {numbers}): use the number"
            )
    row = matches[0]
    name = str(row.get("name", ""))
    same = [r for r in all_rows if strip_name(r) == name]
    return {
        "number": int(row["index"]),
        "name": name,
        "kind": row.get("kind"),
        "occurrence": same.index(row),
        "same_name": len(same),
    }


# ── the accessibility ops ────────────────────────────────────────

# JavaScript for Automation added to the export driver's script. The base script (live_export.py)
# gives it findMain, focusChain, press, requireFront, safe, delay, SE, uiKids/uiRole/uiDesc/uiName.
TRACK_DELAY_JXA = r"""
var TD_FIELD = 'Delay Amount', TD_UNIT = 'Delay Unit', TD_STRIP = 'Mixer Panel Group';
var TD_MENUS = {mixer: ['View', 'Mixer'], section: ['View', 'Mixer Controls', 'Track Options']};
// A menu item by its path: whether it exists, is enabled and carries a check mark. The mark is read
// from the menu's item list (reading it through a name specifier returns a stale value).
function tdMenu(p, path) {
  var menu = safe(function () {
    var m = p.menuBars[0].menuBarItems.byName(path[0]).menus[0];
    for (var i = 1; i < path.length - 1; i++) m = m.menuItems.byName(path[i]).menus[0];
    return m;
  }, null);
  if (!menu) return {found: false};
  var items = safe(function () { return menu.menuItems(); }, []);
  for (var i = 0; i < items.length; i++) {
    if (safe(function () { return items[i].name(); }, '') !== path[path.length - 1]) continue;
    return {found: true, item: items[i],
            on: !!safe(function () { return items[i].attributes.byName('AXMenuItemMarkChar').value(); }, null),
            enabled: !!safe(function () { return items[i].enabled(); }, false)};
  }
  return {found: false};
}
// The strip named cmd.track_name: the cmd.occurrence-th of the Mixer group's strips with that name.
function tdStrip(p, cmd) {
  var content = findMain(p);
  if (!content) return {error: "Live's set window could not be read"};
  var mixer = null;
  for (var i = 0; i < content.kids.length; i++)
    if (uiRole(content.kids[i]) === 'AXGroup' && uiName(content.kids[i]) === 'Mixer') mixer = content.kids[i];
  if (!mixer) return {mixer: false, count: 0, strip: null};
  var all = safe(function () { return mixer.entireContents(); }, []), strips = [];
  for (var j = 0; j < all.length; j++)
    if (uiRole(all[j]) === 'AXGroup' && uiDesc(all[j]) === TD_STRIP && uiName(all[j]) === cmd.track_name)
      strips.push(all[j]);
  return {mixer: true, count: strips.length, strip: strips[cmd.occurrence] || null};
}
function tdControls(strip) {
  var out = {field: null, unit: null};
  var all = safe(function () { return strip.entireContents(); }, []);
  for (var i = 0; i < all.length; i++) {
    var d = uiDesc(all[i]);
    if (d === TD_FIELD) out.field = all[i];
    else if (d === TD_UNIT) out.unit = all[i];
  }
  return out;
}
function tdEditing(p) {
  var chain = focusChain(p);
  return chain.length > 0 && chain[0].role === 'AXTextField' && chain[0].description === TD_FIELD;
}
function tdUnit(el) {
  var v = el ? String(safe(function () { return el.value(); }, '')) : '';
  return v === 'ms' ? 'ms' : (v === 'Smp' ? 'samples' : null);
}
function tdNumber(el, attr) {
  var v = safe(function () { return el.attributes.byName(attr).value(); }, null);
  return v === null ? null : parseFloat(String(v));
}
function tdState(p, cmd) {
  var mixerMenu = tdMenu(p, TD_MENUS.mixer), sectionMenu = tdMenu(p, TD_MENUS.section);
  var found = tdStrip(p, cmd);
  if (found.error) return {ok: false, error: found.error};
  var out = {mixer_visible: mixerMenu.found ? mixerMenu.on : null,
             section_shown: sectionMenu.found ? sectionMenu.on : null,
             strip_count: found.count, strip_found: !!found.strip, strip_name: cmd.track_name,
             field_found: false, unit: null, value: null, text: null, min: null, max: null,
             editing: tdEditing(p)};
  if (!found.strip) return out;
  var c = tdControls(found.strip);
  out.field_found = !!c.field;
  if (c.field && !out.editing) {
    out.unit = tdUnit(c.unit);
    out.value = tdNumber(c.field, 'AXValue');
    out.text = String(safe(function () { return c.field.attributes.byName('AXValueDescription').value(); }, ''));
    out.min = tdNumber(c.field, 'AXMinValue');
    out.max = tdNumber(c.field, 'AXMaxValue');
  }
  return out;
}
function tdSetMenu(p, key, want) {
  var m = tdMenu(p, TD_MENUS[key]);
  if (!m.found) return {ok: false, error: "the menu item '" + TD_MENUS[key].join(' > ') + "' was not found"};
  if (m.on === want) return {ok: true, changed: false};
  if (!m.enabled) return {ok: false, error: "the menu item '" + TD_MENUS[key].join(' > ') + "' is disabled"};
  m.item.click();
  delay(0.8);
  var now = tdMenu(p, TD_MENUS[key]);
  if (!now.found || now.on !== want)
    return {ok: false, error: "'" + TD_MENUS[key].join(' > ') + "' did not turn " + (want ? 'on' : 'off')};
  return {ok: true, changed: true};
}
function tdDispatch(cmd, p) {
  if (cmd.op === 'delay_state') return tdState(p, cmd);
  if (cmd.op === 'delay_view') {
    var out = {changed: []};
    var order = ['mixer', 'section'];
    for (var i = 0; i < order.length; i++) {
      if (cmd[order[i]] === undefined || cmd[order[i]] === null) continue;
      var r = tdSetMenu(p, order[i], !!cmd[order[i]]);
      if (!r.ok) return r;
      if (r.changed) out.changed.push(order[i]);
    }
    if (cmd.unit) {
      var s = tdStrip(p, cmd);
      if (!s.strip) return {ok: false, error: 'the strip of track ' + cmd.track_name + ' was not found'};
      var c = tdControls(s.strip);
      if (!c.unit) return {ok: false, error: 'the Delay Unit switch was not found'};
      if (tdUnit(c.unit) !== cmd.unit) {
        press(c.unit);
        delay(0.5);
        if (tdUnit(c.unit) !== cmd.unit)
          return {ok: false, error: 'the Delay Unit switch did not change to ' + cmd.unit};
        out.changed.push('unit');
      }
    }
    return out;
  }
  if (cmd.op === 'delay_type') {
    var found = tdStrip(p, cmd);
    if (!found.strip) return {ok: false, error: 'the strip of track ' + cmd.track_name + ' was not found'};
    var ctl = tdControls(found.strip);
    if (!ctl.field) return {ok: false, error: 'the Track Delay field was not found'};
    requireFront(p, cmd, 'the delay value');
    ctl.field.focused = true;
    delay(0.3);
    var chain = focusChain(p);
    if (!(chain.length > 1 && chain[0].role === 'AXSlider' && chain[0].description === TD_FIELD &&
          chain[1].description === TD_STRIP && chain[1].name === cmd.track_name))
      return {ok: false, error: "the Track Delay field of '" + cmd.track_name + "' did not get keyboard focus"};
    SE.keystroke(cmd.text);
    delay(0.3);
    if (!tdEditing(p))
      return {ok: false, error: 'the Track Delay field did not open for editing, so Return was not sent'};
    SE.keyCode(36);
    delay(0.5);
    if (tdEditing(p)) return {ok: false, error: 'the Track Delay field is still open for editing after Return'};
    return {typed: cmd.text};
  }
  if (cmd.op === 'delay_abandon') {
    if (!tdEditing(p)) return {editing: false};
    requireFront(p, cmd, 'Esc');
    SE.keyCode(53);
    delay(0.4);
    return {editing: tdEditing(p)};
  }
  return undefined;
}
function dispatchUi(cmd, p) {
  var td = tdDispatch(cmd, p);
  if (td !== undefined) return td;
  return dispatchUiBase(cmd, p);
}
"""

_BASE_DISPATCH = "function dispatchUi(cmd, p) {"


def build_script() -> str:
    """The export driver's script with the Track Delay ops in front of its UI ops."""
    base = live_export.JXA_DRIVER
    if base.count(_BASE_DISPATCH) != 1:
        raise TrackDelayError("the UI driver's dispatchUi was not found exactly once")
    return base.replace(_BASE_DISPATCH, "function dispatchUiBase(cmd, p) {") + TRACK_DELAY_JXA


def _runner_with_script(script: str) -> Callable[..., Any]:
    def run(argv: list[str], **kwargs: Any) -> Any:
        argv = list(argv)
        argv[argv.index(live_export.JXA_DRIVER)] = script
        return subprocess.run(argv, **kwargs)

    return run


def default_driver() -> Any:
    """The accessibility driver with the Track Delay ops added."""
    return live_export.JXADriver(runner=_runner_with_script(build_script()))


# ── reading and changing the view ────────────────────────────────


class _Run:
    """One tool call: the driver, what was read, what was changed and what must be put back."""

    def __init__(self, tool: str, track: dict[str, Any], driver: Any, armed_reader: Any):
        self.tool = tool
        self.track = track
        self.driver = driver
        self.armed_reader = armed_reader
        self.steps: list[dict[str, Any]] = []
        self.warnings: list[str] = []
        self.view_before: dict[str, Any] = {}
        self.view_changed: dict[str, Any] = {}
        self.raw_before: dict[str, Any] = {}
        self.wrote = False
        self.focus_before: dict[str, Any] = {}
        self.result: dict[str, Any] = {
            "ok": False,
            "tool": tool,
            "track": {"number": track["number"], "name": track["name"]},
            "steps": self.steps,
            "warnings": self.warnings,
        }

    def _params(self) -> dict[str, Any]:
        return {"track_name": self.track["name"], "occurrence": self.track["occurrence"]}

    def call(self, op: str, **params: Any) -> dict[str, Any]:
        reply = self.driver.call(op, **self._params(), **params)
        self.steps.append({"op": op, **params})
        if not reply.get("ok", True):
            raise TrackDelayError(f"{op}: {reply.get('error') or 'failed'}")
        return reply

    def state(self) -> dict[str, Any]:
        return self.call("delay_state")


def _require_field(run: _Run, state: dict[str, Any]) -> None:
    """Refuse a state in which the track's strip or its Track Delay field cannot be found."""
    expected = run.track["same_name"]
    if state.get("strip_count") not in (None, expected) and state.get("strip_count"):
        raise TrackDelayError(
            f"the mixer shows {state.get('strip_count')} strip(s) named '{run.track['name']}' but "
            f"the Set has {expected} track(s) with that name (a track inside a folded group has "
            "no strip), so the strip cannot be matched to the track"
        )
    if not state.get("strip_found"):
        raise TrackDelayError(f"the mixer shows no strip for track '{run.track['name']}'")
    if not state.get("field_found"):
        raise TrackDelayError("the mixer's Track Delay field was not found")
    if state.get("editing"):
        raise TrackDelayError("an edit field is open in Live, so the Track Delay cannot be read")


def _field(run: _Run, state: dict[str, Any]) -> dict[str, Any]:
    """What the field shows, in milliseconds; refuses anything that cannot be proven to be ms."""
    _require_field(run, state)
    if state.get("unit") != MS:
        raise TrackDelayError(
            f"the Track Delay field shows {state.get('unit')!r}, not milliseconds"
        )
    value = state.get("value")
    if not isinstance(value, (int, float)) or isinstance(value, bool) or not math.isfinite(value):
        raise TrackDelayError(f"Live's Track Delay field has no readable value ({value!r})")
    number = parse_shown_number(state.get("text"))
    if abs(number - float(value)) > DISPLAY_RESOLUTION_MS / 2 + 1e-6:
        raise TrackDelayError(
            f"Live's Track Delay field shows {state.get('text')!r} but its value is {value!r} ms: "
            "they disagree, so neither is trusted"
        )
    return {"value": float(value), "text": str(state.get("text")), "unit": MS}


def _show_field(run: _Run) -> dict[str, Any]:
    """Make the field readable in milliseconds, remembering what was changed to do it."""
    state = run.state()
    run.view_before = {"mixer": state.get("mixer_visible"), "section": state.get("section_shown")}
    wanted: dict[str, Any] = {}
    if not state.get("mixer_visible"):
        wanted["mixer"] = True
    if not state.get("section_shown"):
        wanted["section"] = True
    if wanted:
        run.view_changed.update({key: run.view_before[key] for key in wanted})
        run.call("delay_view", **wanted)
        state = run.state()
    _require_field(run, state)
    unit = state.get("unit")
    run.view_before["unit"] = unit  # only readable once the field is showing
    if unit not in UNITS:
        raise TrackDelayError(f"could not tell which unit the Track Delay field shows ({unit!r})")
    if unit != MS:
        run.raw_before = {"unit": unit, "value": state.get("value"), "text": state.get("text")}
        run.view_changed["unit"] = unit
        run.call("delay_view", unit=MS)
        state = run.state()
        if state.get("unit") != MS:
            raise TrackDelayError(
                "the Track Delay field would not switch from samples to milliseconds"
            )
    return state


_VIEW_STATE_KEYS = {"unit": "unit", "section": "section_shown", "mixer": "mixer_visible"}


def _restore_view(run: _Run) -> dict[str, Any]:
    """Put back what _show_field changed, one thing at a time, and read each back.

    The unit goes first, while the field is still showing (it cannot be read
    once the section is hidden), then the section, then the mixer. After a call
    that wrote nothing, a unit put back is also checked against the value the
    field held in that unit before.
    """
    report: dict[str, Any] = {"before": run.view_before, "changed": sorted(run.view_changed)}
    problems: list[str] = []
    for key in ("unit", "section", "mixer"):
        if key not in run.view_changed:
            continue
        was = run.view_changed[key]
        try:
            run.call("delay_view", **{key: was})
            state = run.state()
        except Exception as e:
            problems.append(f"{key} could not be put back: {e}")
            continue
        now = state.get(_VIEW_STATE_KEYS[key])
        if now != was:
            problems.append(f"{key} is {now!r} after putting it back, was {was!r}")
        elif (
            key == "unit"
            and not run.wrote
            and run.raw_before.get("value") is not None
            and abs(float(state.get("value")) - float(run.raw_before["value"])) > 1e-3
        ):
            problems.append(
                f"the field held {run.raw_before['value']!r} {was} before and holds "
                f"{state.get('value')!r} after the unit was put back"
            )
    report["restored"] = not problems
    if problems:
        report["problems"] = problems
    return report


def _abandon_edit(run: _Run) -> None:
    """Close an edit field a failed step left open, and prove it is closed."""
    try:
        state = run.driver.call("delay_state", **run._params())
        if state.get("editing"):
            run.driver.call("delay_abandon", **run._params())
            run.steps.append({"op": "delay_abandon"})
            state = run.driver.call("delay_state", **run._params())
        run.result["edit_field_open"] = bool(state.get("editing"))
        if state.get("editing"):
            run.warnings.append("an edit field is still open in Live")
    except Exception as e:
        run.result["edit_field_open"] = None
        run.warnings.append(f"could not check for an open edit field: {e}")


def _restore_focus(run: _Run) -> None:
    """Typing in the mixer moves keyboard focus there: put it back where it was, and read it back."""
    before = run.focus_before.get("view")
    report: dict[str, Any] = {"before": before}
    try:
        now = live_ui_state.read_ui_state(run.driver, run.armed_reader)["focus"]["view"]
        report["after"] = now
        if now != before:
            item = FOCUS_MENUS.get(before)
            if item is None:
                report["restored"] = False
                run.warnings.append(
                    f"keyboard focus was on '{before}' and is now on '{now}'; "
                    "only the Arrangement and Session views can be put back"
                )
            else:
                run.driver.call("menu", path=[live_ui_state.NAVIGATE_MENU, item])
                run.steps.append({"op": "menu", "path": [live_ui_state.NAVIGATE_MENU, item]})
                after = live_ui_state.read_ui_state(run.driver, run.armed_reader)["focus"]["view"]
                report["after"] = after
                report["restored"] = after == before
                if after != before:
                    run.warnings.append(f"keyboard focus is on '{after}', was on '{before}'")
        else:
            report["restored"] = True
    except Exception as e:
        report["restored"] = False
        run.warnings.append(f"could not put keyboard focus back: {e}")
    run.result["focus"] = report


def _stop_playback_a_click_started(run: _Run, transport_before: dict[str, Any]) -> None:
    """If the transport started playing during the call and was stopped before it, press Stop."""
    try:
        now = live_ui_state.read_ui_state(run.driver, run.armed_reader)
        if transport_before.get("playing") is False and live_ui_state.transport_snapshot(now).get(
            "playing"
        ):
            run.driver.call("stop_transport")
            run.steps.append({"op": "stop_transport"})
            run.warnings.append("playback started during the call; stopped it")
    except Exception as e:
        run.warnings.append(f"could not check whether playback started: {e}")


def _selection_and_transport(run: _Run, transport_before: dict[str, Any]) -> dict[str, Any]:
    """Clear a time selection if there is one and check the transport against how it was found.

    These tools never make a selection. While keyboard focus is outside the Arrangement
    Live's menus cannot tell whether one exists (selection_cleared is then None), and
    the shared clear-selection step is not run there: it would move focus to the Arrangement
    view, which is a view change this call must not leave behind.
    """
    state = live_ui_state.read_ui_state(run.driver, run.armed_reader)
    present = state["time_selection"]["present"]
    if present is True:
        return live_ui_state.finish_ui_tool(run.driver, transport_before, run.armed_reader)
    changes = live_ui_state.compare_transport(
        transport_before, live_ui_state.transport_snapshot(state)
    )
    outcome: dict[str, Any] = {
        "selection_cleared": True if present is False else None,
        "transport_unchanged": not changes,
    }
    if changes:
        outcome["error"] = "the transport changed: " + "; ".join(changes)
    return outcome


def _finish(run: _Run, transport_before: dict[str, Any]) -> None:
    """After every call: no edit field, view and focus put back, no selection, transport as found."""
    _abandon_edit(run)
    _stop_playback_a_click_started(run, transport_before)
    run.result["view"] = _restore_view(run)
    _restore_focus(run)
    outcome = _selection_and_transport(run, transport_before)
    run.result["selection_cleared"] = outcome.get("selection_cleared")
    run.result["transport_unchanged"] = outcome.get("transport_unchanged")
    if outcome.get("error"):
        run.warnings.append(outcome["error"])
    clean = (
        run.result["view"]["restored"]
        and run.result["focus"]["restored"]
        and run.result.get("edit_field_open") is False
        and outcome.get("selection_cleared") is not False
        and outcome.get("transport_unchanged") is True
    )
    run.result["clean"] = bool(clean)
    if not clean and "error" not in run.result:
        run.result["error"] = "Live was not left as it was found: " + "; ".join(run.warnings)
    if not clean:
        run.result["ok"] = False


def _prepare(
    tool: str,
    track: Any,
    driver: Any,
    live: Any,
    armed_reader: Callable[[], list[dict[str, Any]]] | None,
) -> tuple[_Run, dict[str, Any]]:
    live = live or _default_live()
    resolved = resolve_track(live, track)
    driver = driver or default_driver()
    state = live_ui_state.require_safe_to_drive(driver, armed_reader)
    run = _Run(tool, resolved, driver, armed_reader)
    run.focus_before = dict(state.get("focus") or {})
    return run, live_ui_state.transport_snapshot(state)


# ── the tools ────────────────────────────────────────────────────


def get_track_delay(
    track: Any,
    driver: Any = None,
    live: Any = None,
    armed_reader: Callable[[], list[dict[str, Any]]] | None = None,
) -> dict[str, Any]:
    """Read a track's Track Delay as Live shows it, in milliseconds.

    Changes nothing: where the field is hidden the view is shown to read it and put back.
    """
    run, transport = _prepare("get_track_delay", track, driver, live, armed_reader)
    try:
        shown = _field(run, _show_field(run))
        run.result.update(
            {
                "delay_ms": shown["value"],
                "shown_text": shown["text"],
                "unit_shown": shown["unit"],
                "ok": True,
            }
        )
    except TrackDelayError as e:
        run.result["error"] = str(e)
    finally:
        _finish(run, transport)
    return run.result


def set_track_delay(
    track: Any,
    ms: Any,
    driver: Any = None,
    live: Any = None,
    armed_reader: Callable[[], list[dict[str, Any]]] | None = None,
    tolerance_ms: float = TOLERANCE_MS,
) -> dict[str, Any]:
    """Set a track's Track Delay and return the value Live shows afterwards.

    ``ok`` is true only when the value Live shows is the one asked for to
    ``tolerance_ms``, no edit field is left open and the view, the keyboard
    focus, the selection and the transport are as found.
    """
    requested = validate_ms(ms)
    run, transport = _prepare("set_track_delay", track, driver, live, armed_reader)
    run.result.update({"requested_ms": requested, "tolerance_ms": tolerance_ms})
    try:
        before = _field(run, _show_field(run))
        run.result["delay_before_ms"] = before["value"]
        typed = format_ms(requested)
        if not _TYPED.match(typed):
            raise TrackDelayError(f"{typed!r} is not a value that can be typed")
        run.wrote = True
        run.call("delay_type", text=typed)
        after = _field(run, run.state())
        run.result.update(
            {
                "delay_ms": after["value"],
                "shown_text": after["text"],
                "unit_shown": after["unit"],
                "changed": not same_within(after["value"], before["value"], 0.0),
            }
        )
        if same_within(after["value"], requested, tolerance_ms):
            run.result["ok"] = True
        else:
            run.result["error"] = (
                f"Live shows {after['text']!r} ({after['value']:g} ms) after typing "
                f"{typed} ms: it differs from the request by more than "
                f"{tolerance_ms:g} ms. The delay was {before['value']:g} ms before"
            )
    except TrackDelayError as e:
        run.result["error"] = str(e)
    finally:
        _finish(run, transport)
    return run.result
