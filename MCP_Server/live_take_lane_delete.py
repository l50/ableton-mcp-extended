"""Delete a take-lane clip or an empty take lane, through Live's own UI.

What Live's script API can do (probed on Live 12.4.16, see the pull request):
list take lanes and their clips (``Track.take_lanes``, ``TakeLane.arrangement_clips``),
and nothing else. Neither ``Track`` nor ``TakeLane`` can delete a lane, and
``Track.delete_clip`` given a take-lane clip removes a MAIN-lane clip and leaves the
take-lane clip where it was. So this module never calls it: it does what a person
does, through the accessibility driver of live_export.py, with the guard and the
clean-up of live_ui_state.py.

The danger is a delete that lands on the wrong selection: a main-lane clip, a clip of
another lane, a time range across tracks, the whole track. So:

1. Nothing is sent to Live's UI for a request the listing already shows to be wrong
   (an index out of range, a lane that still has clips).
2. The whole Set is read first: every track's main lane in full (each clip's fields and,
   for a MIDI clip, its notes) and every track's take lanes.
3. The take-lane view of the track is switched on if it is off, and the one clip or lane
   is selected in the UI.
4. The selection is READ BACK. The delete is sent only when it is exactly the one
   take-lane clip or lane asked for (track, lane, and for a clip its name, start and end).
   Otherwise nothing is deleted and the selection is cleared again. Live's description of the
   selection carries a lane's name but not its position, and an unnamed clip reads "Untitled",
   so a title alone cannot tell same-named lanes or unnamed clips apart. A clip is therefore
   also proven by OBJECT IDENTITY: the Remote Script's read-only get_detail_clip_identity says
   which track, take lane and clip Song.View.detail_clip is, and the delete is sent only when
   that is the requested clip. A lane has no identity to read, so an EMPTY lane that shares its
   name is given a unique temporary name for the moment of its deletion (the one lane about to
   go; the name is read back in the listing and in the lane headers, the lane is selected and
   proven by it, and the original name is put back and read back on every failure path).
   Without these commands (an older Remote Script) the tools do what they did before and
   refuse what only they could prove.
5. After the delete the Set is read again. Every main lane must be equal to what it was,
   and the take lanes must differ by exactly the one item asked for. If something else
   changed, Live's own Undo is pressed (only when the Undo item names a delete), the Set
   is read again to prove it is as before, and the call fails saying what happened.
6. Everything changed to get there (the take-lane view, the track selection, keyboard
   focus) is put back and read back, and no time selection or open menu is left.

What a tool returns is what Live shows afterwards, never what was asked for. ``ok`` is
true only when every read-back agrees.
"""

from __future__ import annotations

import json
import re
import subprocess
import time
import uuid
from collections.abc import Callable
from typing import Any

from MCP_Server import (
    connection,
    live_export,
    live_time_edit,
    live_ui_state,
    remote_script_compat,
)
from MCP_Server.live_track_delay import resolve_track

CLIP = "clip"
LANE = "lane"

# What Live titles a clip whose name is the empty string.
UNTITLED = "Untitled"
# The read-only Remote Script command that names the selected take-lane clip by identity.
IDENTITY_COMMAND = "get_detail_clip_identity"
# The write that gives the one lane about to be deleted a unique name; it can change nothing else.
RENAME_COMMAND = "set_take_lane_name"
RENAME_FEATURE = "take_lane_rename"
TEMP_NAME_PREFIX = "mcp-delete-"
# After the temporary name is set the lane headers take a moment to show it.
HEADER_ATTEMPTS = 6
HEADER_POLL_SECONDS = 0.4
NEWER_SCRIPT = (
    "a newer Remote Script is needed "
    f"(run `{remote_script_compat.update_command()}` and restart Live)"
)
# Reads of the identity right after a click: Live updates the detail clip a moment after it.
IDENTITY_ATTEMPTS = 3
IDENTITY_POLL_SECONDS = 0.3

# How long to wait, polling, for the API to show a deletion the UI has just made, and how
# long it must then stay the same before it is believed.
SETTLE_TIMEOUT_SECONDS = 4.0
SETTLE_POLL_SECONDS = 0.25

# One accessibility step normally takes a second or two. A step that needs this long will not get
# better by being asked again, so the limit is well under the export driver's.
STEP_TIMEOUT_SECONDS = 20.0
# After this many steps ran out of time, nothing more is asked of Live's UI in the call: the first one
# ends the work, and the clean-up gets one more chance.
MAX_TIMEOUTS = 2
# The size check before the UI is touched. A delete reads the header rows about STATE_READS times and
# the whole Set SET_READS times, and the waits built into its steps come to about FIXED_SECONDS.
STATE_READS = 14
SET_READS = 4
FIXED_SECONDS = 30.0
MAX_ESTIMATE_SECONDS = 120.0
# A first read of the Set that takes longer than this is over the estimate whatever the headers take.
MAX_SET_READ_SECONDS = (MAX_ESTIMATE_SECONDS - FIXED_SECONDS) / SET_READS
FOCUS_MENUS = {"arrangement": "Arrangement View", "session": "Session View"}


BY_HAND = (
    "Nothing was changed. Delete the item by hand in Live, or remove tracks and take lanes the Set no "
    "longer needs and try again"
)
ONE_BY_ONE = (
    "The Remote Script in Live reads the clips one command at a time, which is slow in a large Set: "
    + NEWER_SCRIPT
)


class TakeLaneDeleteError(Exception):
    """A step failed or could not be proven; the message is reported verbatim."""


class Refused(TakeLaneDeleteError):
    """The request is wrong for the Set as the listing shows it: nothing was sent to Live's UI."""


# ── arguments ────────────────────────────────────────────────────


def _number(value: Any, field: str) -> int:
    """A 1-based position, as the tools take it."""
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{field} must be a 1-based integer (got {value!r})")
    if value < 1:
        raise ValueError(f"{field} must be at least 1 (got {value})")
    return value


# ── reading the Set ──────────────────────────────────────────────


def _default_live() -> Any:
    return connection.get_ableton_connection()


def _clip_key(clip: dict[str, Any]) -> tuple:
    return (clip.get("name"), clip.get("start"), clip.get("end"), clip.get("file"))


def display_name(name: Any) -> Any:
    """A clip's name as Live shows it: a clip with an empty name reads "Untitled".

    A clip really named "Untitled" reads the same, so the two cannot be told apart by name.
    """
    return UNTITLED if name == "" else name


def _display_key(clip: dict[str, Any]) -> tuple:
    return (display_name(clip.get("name")), clip.get("start"), clip.get("end"), clip.get("file"))


def lane_view(lanes: list[dict[str, Any]] | None) -> list[tuple]:
    """Take lanes as comparable data: each lane's name and its clips' (name, start, end, file).

    Indices are left out on purpose: deleting a clip or lane renumbers what follows.
    """
    if lanes is None:
        return []
    return [(lane.get("name"), [_clip_key(c) for c in lane.get("clips") or []]) for lane in lanes]


def _track_from_row(live: Any, row: dict[str, Any]) -> dict[str, Any]:
    """One track as Live reports it now: its main lane in full, and its take lanes.

    ``row`` is its row of get_arrangement_info. A MIDI clip of the main lane is read with its
    notes. A track without take lanes (a group track, say) has ``lanes`` None. What the row does
    not carry (an older Remote Script) is asked for clip by clip.
    """
    index = int(row["index"])
    main = []
    for position, clip in enumerate(row.get("arrangement_clips") or []):
        item = dict(clip)
        if clip.get("is_midi") and "notes" not in clip:
            reply = live.send_command(
                "get_arrangement_clip_notes", {"track_index": index, "clip_index": position}
            )
            item["notes"] = reply.get("notes")
        main.append(item)
    if "take_lanes" in row:
        lanes = row["take_lanes"]
    elif "take_lanes_error" in row:
        lanes = {"unreadable": row["take_lanes_error"]}
    else:
        try:
            lanes = live.send_command("get_take_lanes", {"track_index": index}).get("take_lanes")
        except (Refused, connection.AbletonTimeoutError):
            raise
        except Exception as e:
            lanes = {"unreadable": str(e)}
    return {
        "name": row.get("name"),
        "main": main,
        "lanes": lanes,
        "is_group": row.get("is_group_track"),
    }


class _TimedLive:
    """Passes commands on to Live until the time for the first read of the Set is up, then refuses."""

    def __init__(self, run: _Run):
        self.run = run
        self.deadline = run.clock() + MAX_SET_READ_SECONDS

    def send_command(self, name: str, params: dict[str, Any] | None = None) -> Any:
        if self.run.clock() > self.deadline:
            raise Refused(
                f"this Set is too large to delete from in reasonable time: its clips could not be read "
                f"within {MAX_SET_READ_SECONDS:.1f} s. {self.run.advice}"
            )
        reply = self.run.live.send_command(name, params)
        if name == "get_arrangement_info" and "next_index" not in reply:
            self.run.advice = f"{ONE_BY_ONE}. {BY_HAND}"
        return reply


def read_set(live: Any) -> dict[int, dict[str, Any]]:
    """Every track's main lane and take lanes, keyed by the Remote Script's 0-based index.

    Live answers a command only on its next tick, so the notes and take lanes are asked for in one
    command for the whole Set (in pages when it is large), not one command per clip and track.
    """
    tracks: dict[int, dict[str, Any]] = {}
    start: Any = 0
    while start is not None:
        reply = live.send_command(
            "get_arrangement_info",
            {"track_index": -1, "include_contents": True, "from_index": start},
        )
        for row in reply.get("tracks") or []:
            tracks[int(row["index"])] = _track_from_row(live, row)
        following = reply.get("next_index")
        if following is not None and following <= start:
            raise TakeLaneDeleteError("the Set could not be read: Live repeats the same tracks")
        start = following
    return tracks


def _canonical(value: Any) -> str:
    return json.dumps(value, sort_keys=True, default=str)


def _lane_state(track: dict[str, Any]) -> Any:
    lanes = track.get("lanes")
    return lane_view(lanes) if isinstance(lanes, list) else lanes


def expected_lanes(
    lanes: list[dict[str, Any]], kind: str, lane_index: int, clip_index: int | None
) -> list[tuple]:
    """The take-lane view the Set must show after deleting one clip or one empty lane."""
    view = lane_view(lanes)
    if kind == LANE:
        return view[:lane_index] + view[lane_index + 1 :]
    name, clips = view[lane_index]
    assert clip_index is not None
    return (
        view[:lane_index]
        + [(name, clips[:clip_index] + clips[clip_index + 1 :])]
        + view[lane_index + 1 :]
    )


def compare_sets(
    before: dict[int, dict[str, Any]],
    after: dict[int, dict[str, Any]],
    track: int,
    expected: list[tuple],
) -> dict[str, Any]:
    """What changed between two reads of the Set, against what the one deletion should change.

    Returns {main_lanes_equal, other_tracks_equal, lanes_as_expected, problems}. Every
    track's main lane must be equal in full, including the target track's, every other
    track's take lanes must be equal, and the target track's take lanes must be exactly
    ``expected``.
    """
    problems: list[str] = []
    main_equal = True
    others_equal = True
    if set(before) != set(after):
        problems.append(f"the Set's tracks changed: {sorted(before)} -> {sorted(after)}")
        main_equal = False
    for index in sorted(set(before) & set(after)):
        b, a = before[index], after[index]
        if _canonical(b.get("name")) != _canonical(a.get("name")):
            problems.append(
                f"track {index + 1} was renamed: {b.get('name')!r} -> {a.get('name')!r}"
            )
            main_equal = False
        if _canonical(b.get("main")) != _canonical(a.get("main")):
            main_equal = False
            problems.append(
                f"the main lane of track {index + 1} ({b.get('name')!r}) changed: "
                f"{_describe_main_change(b.get('main'), a.get('main'))}"
            )
        if index != track and _canonical(_lane_state(b)) != _canonical(_lane_state(a)):
            others_equal = False
            problems.append(f"the take lanes of track {index + 1} ({b.get('name')!r}) changed")
    lanes_ok = _canonical(_lane_state(after.get(track, {}))) == _canonical(expected)
    if not lanes_ok:
        problems.append(
            "the take lanes of the target track are not what deleting just the one item gives: "
            f"expected {expected!r}, Live shows {_lane_state(after.get(track, {}))!r}"
        )
    return {
        "main_lanes_equal": main_equal,
        "other_tracks_equal": others_equal,
        "lanes_as_expected": lanes_ok,
        "problems": problems,
    }


def _describe_main_change(before: Any, after: Any) -> str:
    if not isinstance(before, list) or not isinstance(after, list):
        return "it could not be read"

    def key(clip: dict[str, Any]) -> tuple:
        return (clip.get("name"), clip.get("start_time"), clip.get("end_time"))

    gone = [key(c) for c in before if _canonical(c) not in {_canonical(x) for x in after}]
    new = [key(c) for c in after if _canonical(c) not in {_canonical(x) for x in before}]
    return f"{len(before)} clip(s) before, {len(after)} after; gone or changed {gone}, new {new}"


def sets_equal(a: dict[int, dict[str, Any]], b: dict[int, dict[str, Any]]) -> bool:
    return _canonical(a) == _canonical(b)


# ── what the Remote Script says is selected ──────────────────────


class OldRemoteScript(TakeLaneDeleteError):
    """The Remote Script in Live does not know the identity command."""


def read_identity(live: Any) -> dict[str, Any]:
    """Song.View.detail_clip as the Remote Script names it, by object identity (read-only).

    Raises OldRemoteScript when the script does not know the command; any other failure is
    raised as is, never read as "an older script", so a flaky read cannot weaken a proof.
    """
    try:
        reply = live.send_command(IDENTITY_COMMAND, {})
    except Exception as e:
        if "unknown command" in str(e).lower():
            raise OldRemoteScript(str(e)) from e
        raise
    if not isinstance(reply, dict) or "is_take_lane_clip" not in reply:
        raise TakeLaneDeleteError(f"the Remote Script's {IDENTITY_COMMAND} answered {reply!r}")
    return reply


def script_features(live: Any) -> tuple[bool, bool]:
    """(identity, rename): what the Remote Script in Live can do. An older script has neither.

    One read; nothing changes. ``rename`` is the take-lane name setter that proves an empty lane
    among same-named lanes.
    """
    try:
        reply = read_identity(live)
    except OldRemoteScript:
        return False, False
    return True, RENAME_FEATURE in (reply.get("features") or [])


def identity_problems(reply: dict[str, Any], track: int, lane: int, clip: int) -> list[str]:
    """Why the detail clip is not the one take-lane clip asked for; empty when it is.

    ``track``, ``lane`` and ``clip`` are the 0-based indices the Remote Script uses.
    """
    if not reply.get("has_detail_clip"):
        return ["Live has no detail clip, so no clip is selected"]
    if not reply.get("is_take_lane_clip"):
        return [f"the selected clip {reply.get('name')!r} is not a take-lane clip"]
    if not reply.get("found"):
        return [
            "the selected take-lane clip is not in exactly one listed take lane "
            f"({reply.get('matches')} match(es))"
        ]
    got = (reply.get("track_index"), reply.get("lane_index"), reply.get("clip_index"))
    if got != (track, lane, clip):
        return [
            f"the selected clip is clip {got[2] + 1} of take lane {got[1] + 1} of track "
            f"{got[0] + 1}, not clip {clip + 1} of take lane {lane + 1} of track {track + 1}"
        ]
    return []


# ── which lane is which ──────────────────────────────────────────


def ui_lane_position(api_names: list[str], ui_names: list[str], api_index: int) -> int:
    """Where the UI shows the lane the API lists at ``api_index``, counted from the top.

    Live's lane order in the UI is proven from the names, not assumed: the UI's names
    must be the API's in the same order or in the reverse order, and the lane must be
    told apart from the others by that. Anything else (a palindrome of names, equal
    names, a different count) is refused, because the wrong lane might be selected.
    """
    if len(api_names) != len(ui_names):
        raise TakeLaneDeleteError(
            f"the API lists {len(api_names)} take lane(s) but Live's UI shows {len(ui_names)}"
        )
    same = ui_names == api_names
    reverse = ui_names == list(reversed(api_names))
    if same and reverse and len(api_names) > 1:
        raise TakeLaneDeleteError(
            "the take lanes' names do not tell which lane is which (the same names read in either "
            "order): rename them so that they differ"
        )
    if same:
        return api_index
    if reverse:
        return len(api_names) - 1 - api_index
    raise TakeLaneDeleteError(
        f"Live's UI shows the take lanes {ui_names!r} but the API lists {api_names!r}"
    )


def ui_lane_candidates(api_names: list[str], ui_names: list[str], api_index: int) -> list[int]:
    """UI positions that may hold the lane the API lists at ``api_index``, most likely first.

    For lanes that share a name the UI's names cannot say which row is which. Each position is
    only a place to click: a clip found there is accepted only when its identity says it is the
    requested one, so a wrong guess costs a click and never a wrong delete. The UI must still
    show the same lanes as the API (the same names, any order).
    """
    if len(api_names) != len(ui_names) or sorted(map(str, api_names)) != sorted(map(str, ui_names)):
        raise TakeLaneDeleteError(
            f"Live's UI shows the take lanes {ui_names!r} but the API lists {api_names!r}"
        )
    name = api_names[api_index]
    same = [p for p, n in enumerate(ui_names) if n == name]
    guesses = dict.fromkeys(p for p in (api_index, len(api_names) - 1 - api_index) if p in same)
    return list(guesses) + [p for p in same if p not in guesses]


# ── the accessibility ops ────────────────────────────────────────

# JavaScript for Automation added to the export driver's script. Written after the probe on a real
# Live 12.4.16 (see proof.md); the base script gives it findMain, press, requireFront, safe, delay,
# SE and uiRole/uiName.
TAKE_LANE_JXA = r"""
var TL_TITLE = 'Arrangement Editor', TL_HEADERS = 'Track Headers', TL_BRACE = 'Loop Brace';
var TL_SHOW = 'Show/Hide Take Lanes', TL_LANE_FIELD = 'Take Lane', TL_TRACK_FIELD = 'Track Title Bar';
// Reading one property of one element is one Apple Event, and each of them makes System Events find the
// element again from the top. A Set shows a header row for every track AND every take lane, so reading
// the rows control by control takes minutes in a large Set. list.uiElements.name() asks for the property
// of every child in ONE event, and list.uiElements.uiElements.name() for that of every grandchild (a
// list per child). Everything below that grows with the Set is read that way.
function tlArrangement(p) {
  var ws = safe(function () { return p.windows(); }, []);
  for (var i = 0; i < ws.length; i++) {
    var tops = safe(function () { return ws[i].uiElements.role(); }, []);
    for (var j = 0; j < tops.length; j++) {
      if (tops[j] !== 'AXGroup') continue;
      var top = ws[i].uiElements[j];
      var names = safe(function () { return top.uiElements.name(); }, []);
      var roles = safe(function () { return top.uiElements.role(); }, []);
      var at = {};
      for (var k = 0; k < names.length; k++)
        if (roles[k] === 'AXGroup' && at[names[k]] === undefined) at[names[k]] = k;
      if (at.Control === undefined) continue;
      return at.Arrangement === undefined ? null : top.uiElements[at.Arrangement];
    }
  }
  return null;
}
function tlChildBy(arr, desc, name) {
  var descs = desc ? safe(function () { return arr.uiElements.description(); }, []) : [];
  var names = name ? safe(function () { return arr.uiElements.name(); }, []) : [];
  var i = desc ? descs.indexOf(desc) : names.indexOf(name);
  return i < 0 ? null : arr.uiElements[i];
}
function tlFrame(el) {
  var pos = safe(function () { return el.position(); }, null), size = safe(function () { return el.size(); }, null);
  return pos && size ? {x: pos[0], y: pos[1], w: size[0], h: size[1]} : null;
}
function tlTitle(arr) {
  var ed = tlChildBy(arr, TL_TITLE, null);
  return ed ? String(uiName(ed)) : null;
}
// Every header row of the Set: its kind (track, lane, main or other), its name and where its Show/Hide
// Take Lanes checkbox is. Two events, however many rows there are.
// A row is only ever addressed by its INDEX, hdr.uiElements[i]: el.uiElements() hands back references by
// NAME where an element has one, so rows that share a name (lanes Live calls "Lane", two tracks with one
// name) would all resolve to the first of them: the same position and the same menu.
function tlRows(hdr) {
  var descs, values, problem = '';
  for (var attempt = 0; attempt < 2; attempt++) {
    try {
      descs = hdr.uiElements.uiElements.description();
      values = hdr.uiElements.uiElements.value();
      if (tlSameShape(descs, values)) { problem = ''; break; }
      problem = 'the rows changed while they were read';
    } catch (e) { problem = String((e && e.message) || e); }
    delay(0.3);
  }
  if (problem) throw new Error("the Arrangement's track headers could not be read: " + problem);
  return descs.map(function (ds, i) {
    var out = {index: i, el: hdr.uiElements[i], kind: 'other', name: '', toggle: null, on: null};
    ds.forEach(function (d, c) {
      var v = values[i][c];
      if (d === 'Main Track Title Bar') out.kind = 'main';
      else if (d === TL_TRACK_FIELD || d === TL_LANE_FIELD) {
        out.kind = d === TL_TRACK_FIELD ? 'track' : 'lane';
        out.name = String(v === null || v === undefined ? '' : v);
      } else if (d === TL_SHOW) { out.toggle = out.el.uiElements[c]; out.on = v === 1 || v === true; }
    });
    return out;
  });
}
function tlSameShape(a, b) {
  if (!Array.isArray(a) || !Array.isArray(b) || a.length !== b.length) return false;
  for (var i = 0; i < a.length; i++)
    if (!Array.isArray(a[i]) || !Array.isArray(b[i]) || a[i].length !== b[i].length) return false;
  return true;
}
// The name a single header row carries NOW, read from that row alone, for its kind of name field.
function tlNameNow(el, field) {
  var i = safe(function () { return el.uiElements.description(); }, []).indexOf(field);
  return i < 0 ? null : String(safe(function () { return el.uiElements[i].value(); }, ''));
}
// The frames of every header row, two events.
function tlRowFrames(hdr) {
  var pos = safe(function () { return hdr.uiElements.position(); }, []);
  var size = safe(function () { return hdr.uiElements.size(); }, []);
  return pos.map(function (at, i) {
    return at && size[i] ? {x: at[0], y: at[1], w: size[i][0], h: size[i][1]} : null;
  });
}
// The occurrence-th TRACK row named cmd.track_name and the lane rows that follow it.
function tlTrack(p, cmd) {
  var arr = tlArrangement(p);
  if (!arr) return {error: "the Arrangement view is not showing"};
  var hdr = tlChildBy(arr, TL_HEADERS, null);
  if (!hdr) return {error: "the Arrangement's track headers were not found"};
  var rows = tlRows(hdr), idx = [], main = null, i;
  for (i = 0; i < rows.length; i++) {
    if (rows[i].kind === 'track' && rows[i].name === cmd.track_name) idx.push(i);
    if (rows[i].kind === 'main') main = rows[i];
  }
  var at = idx[cmd.occurrence || 0];
  var out = {arr: arr, hdr: hdr, rows: rows.length, found: at !== undefined, count: idx.length, main: main};
  if (!out.found) return out;
  out.track = rows[at];
  out.lanes = [];
  for (i = at + 1; i < rows.length && rows[i].kind === 'lane'; i++) out.lanes.push(rows[i]);
  return out;
}
function tlMenuMark(p, menu, item) {
  var list = safe(function () { return p.menuBars[0].menuBarItems.byName(menu).menus[0]; }, null);
  var i = list ? safe(function () { return list.menuItems.name(); }, []).indexOf(item) : -1;
  if (i < 0) return {found: false};
  var it = list.menuItems[i];
  return {found: true, item: it,
          on: !!safe(function () { return it.attributes.byName('AXMenuItemMarkChar').value(); }, null),
          enabled: !!safe(function () { return it.enabled(); }, false)};
}
function tlDeleteEnabled(p) {
  var m = tlMenuMark(p, 'Edit', 'Delete');
  return m.found ? m.enabled : null;
}
function tlMenuWindowItems(p) {
  var items = [], ws = safe(function () { return p.windows(); }, []);
  for (var i = 0; i < ws.length; i++) {
    if (safe(function () { return ws[i].subrole(); }, '') !== 'AXUnknown') continue;
    var cs = safe(function () { return ws[i].entireContents(); }, []);
    for (var j = 0; j < cs.length; j++) if (uiRole(cs[j]) === 'AXMenuItem') items.push(cs[j]);
  }
  return items;
}
function tlState(p, cmd) {
  var t = tlTrack(p, cmd);
  if (t.error) return {ok: false, error: t.error};
  var editor = tlChildBy(t.arr, TL_TITLE, null);
  var out = {track_found: t.found, track_count: t.count, title: tlTitle(t.arr),
             frame: editor ? tlFrame(editor) : null,
             device_view: (function () { var m = tlMenuMark(p, 'View', 'Device View'); return m.found ? m.on : null; })()};
  var brace = tlChildBy(t.arr, null, TL_BRACE), marks = {};
  if (brace) {
    var frames = tlRowFrames(brace);
    safe(function () { return brace.uiElements.name(); }, []).forEach(function (n, i) {
      if (/Arrangement Loop Start$/.test(n)) marks.start = frames[i];
      if (/Arrangement Loop End$/.test(n)) marks.end = frames[i];
    });
  }
  out.loop_markers = marks;
  out.header_rows = t.rows;
  if (!t.found) return out;
  var at = tlRowFrames(t.hdr);
  out.main_row = t.main ? at[t.main.index] || null : null;
  out.lanes_shown = t.track.toggle ? t.track.on : null;
  out.track_row = at[t.track.index] || null;
  out.track_row_index = t.track.index;
  out.lane_names = t.lanes.map(function (l) { return l.name; });
  out.lane_rows = t.lanes.map(function (l) { return at[l.index] || null; });
  return out;
}
function tlLaneRow(t, cmd) {
  var lane = t.lanes[cmd.lane_position];
  if (!lane) return {error: 'the track shows no lane at position ' + cmd.lane_position};
  if (lane.name !== cmd.lane_name) return {error: "the lane at position " + cmd.lane_position + " is named '" + lane.name + "', not '" + cmd.lane_name + "'"};
  // the row is about to be acted on by its index: read that one row again, by itself
  var now = tlNameNow(lane.el, TL_LANE_FIELD);
  if (now !== cmd.lane_name) return {error: "the lane header at position " + cmd.lane_position + " now reads '" + now + "', not '" + cmd.lane_name + "'"};
  return {lane: lane};
}
// Whether a header row is on screen: a menu opened on a row outside the editor does not select it.
function tlRowShown(arr, row) {
  var ed = tlChildBy(arr, TL_TITLE, null), fe = ed ? tlFrame(ed) : null, fr = tlFrame(row);
  if (!fe || !fr) return false;
  var mid = fr.y + fr.h / 2;
  return mid >= fe.y && mid <= fe.y + fe.h;
}
// Open a header row's context menu. The menu is a separate window; it is closed again by Esc only
// when it is really open, so a menu that did not open never costs a stray key press.
function tlOpenMenu(p, cmd, row) {
  row.actions.byName('AXShowMenu').perform();
  delay(0.7);
  var items = tlMenuWindowItems(p);
  if (!items.length) return null;
  return items;
}
function tlCloseMenu(p, cmd) {
  if (!tlMenuWindowItems(p).length) return true;
  requireFront(p, cmd, 'Esc');
  ObjC.import('CoreGraphics');
  tlPost($.CGEventCreateKeyboardEvent($(), 53, true));
  tlPost($.CGEventCreateKeyboardEvent($(), 53, false));
  delay(0.4);
  return tlMenuWindowItems(p).length === 0;
}
// Every event this tool posts goes through here with no modifier flags: a new event takes over the modifier
// keys macOS reports as held, and with one a wheel event does not scroll the Arrangement, so a
// lane off screen is never reached, and a click adds to the selection.
function tlPost(ev) {
  $.CGEventSetFlags(ev, 0);
  $.CGEventPost($.kCGHIDEventTap, ev);
}
function tlClickAt(x, y) {
  var pt = $.CGPointMake(x, y);
  tlPost($.CGEventCreateMouseEvent($(), $.kCGEventLeftMouseDown, pt, $.kCGMouseButtonLeft));
  delay(0.05);
  tlPost($.CGEventCreateMouseEvent($(), $.kCGEventLeftMouseUp, pt, $.kCGMouseButtonLeft));
  delay(0.8);
}
function tlInside(frame, x, y, margin) {
  return !!frame && x >= frame.x + margin && x <= frame.x + frame.w - margin &&
         y >= frame.y + margin && y <= frame.y + frame.h - margin;
}
function tlDispatch(cmd, p) {
  if (cmd.op === 'tl_state') return tlState(p, cmd);
  if (cmd.op === 'tl_show') {
    var t = tlTrack(p, cmd);
    if (t.error || !t.found) return {ok: false, error: t.error || 'the track header was not found'};
    if (!t.track.toggle) return {ok: false, error: "the track has no '" + TL_SHOW + "' checkbox"};
    var was = safe(function () { return t.track.toggle.value() === 1; }, null);
    if (was !== !!cmd.on) { press(t.track.toggle); delay(0.8); }
    return {was: was, now: safe(function () { return t.track.toggle.value() === 1; }, null)};
  }
  if (cmd.op === 'tl_view') {
    var m = tlMenuMark(p, 'View', 'Device View');
    if (!m.found) return {ok: false, error: "the menu item 'View > Device View' was not found"};
    if (m.on !== !!cmd.device) {
      var name = cmd.device ? 'Device View' : 'Hide Device View';
      var target = tlMenuMark(p, 'View', name);
      if (!target.found || !target.enabled) return {ok: false, error: "the menu item 'View > " + name + "' is not available"};
      target.item.click();
      delay(1.0);
    }
    var now = tlMenuMark(p, 'View', 'Device View');
    return {was: m.on, now: now.found ? now.on : null};
  }
  if (cmd.op === 'tl_scroll') {
    // A scroll moves every row by the same distance, so one row says how far: cmd.row is the index of
    // the header row to watch. The whole header list is not read again for a step.
    var sa = tlArrangement(p);
    if (!sa) return {ok: false, error: 'the Arrangement view is not showing'};
    var ed = tlChildBy(sa, TL_TITLE, null), fr = ed ? tlFrame(ed) : null;
    if (!fr) return {ok: false, error: 'the Arrangement Editor was not found'};
    var sh = tlChildBy(sa, TL_HEADERS, null);
    requireFront(p, cmd, 'the scroll');
    ObjC.import('CoreGraphics');
    var px = fr.x + fr.w / 2, py = fr.y + fr.h / 2;
    $.CGWarpMouseCursorPosition($.CGPointMake(px, py));
    delay(0.2);
    tlPost($.CGEventCreateScrollWheelEvent($(), $.kCGScrollEventUnitLine, 1, cmd.lines));
    delay(0.6);
    return {scrolled: cmd.lines, row: sh && cmd.row !== undefined ? tlFrame(sh.uiElements[cmd.row]) : null};
  }
  // Esc for a menu a step left open when it was cut short; nothing is pressed when none is open.
  if (cmd.op === 'tl_close_menu') return {menu_closed: tlCloseMenu(p, cmd)};
  if (cmd.op === 'tl_click') {
    var c = tlTrack(p, cmd);
    if (c.error) return {ok: false, error: c.error};
    var ced = tlChildBy(c.arr, TL_TITLE, null), cf = ced ? tlFrame(ced) : null;
    if (!tlInside(cf, cmd.x, cmd.y, 2))
      return {ok: false, error: 'the click point (' + cmd.x + ', ' + cmd.y + ') is not inside the Arrangement Editor, so nothing was clicked'};
    var cmain = c.main ? tlFrame(c.main.el) : null;
    if (cmain && cmd.y >= cmain.y)
      return {ok: false, error: 'the click point is on the pinned Main track, so nothing was clicked'};
    requireFront(p, cmd, 'the click');
    ObjC.import('CoreGraphics');
    tlClickAt(cmd.x, cmd.y);
    return {clicked: [cmd.x, cmd.y]};
  }
  if (cmd.op === 'tl_select_lane') {
    var l = tlTrack(p, cmd);
    if (l.error || !l.found) return {ok: false, error: l.error || 'the track header was not found'};
    var lr = tlLaneRow(l, cmd);
    if (lr.error) return {ok: false, error: lr.error};
    if (!tlRowShown(l.arr, lr.lane.el)) return {ok: false, error: "the lane's header is not on screen, so its menu was not opened"};
    if (!tlOpenMenu(p, cmd, lr.lane.el)) return {ok: false, error: "the lane header's menu did not open"};
    var closed = tlCloseMenu(p, cmd);
    return {menu_closed: closed};
  }
  if (cmd.op === 'tl_select_track') {
    // A menu opened on a TRACK header does not select the track (a lane header's does), so the
    // track is selected the way a person does: one click on its header, on the blank right edge.
    var k = tlTrack(p, cmd);
    if (k.error || !k.found) return {ok: false, error: k.error || 'the track header was not found'};
    if (!tlRowShown(k.arr, k.track.el)) return {ok: false, error: "the track's header is not on screen, so it was not clicked"};
    var kf = tlFrame(k.track.el), hdr = tlChildBy(k.arr, TL_HEADERS, null), hf = hdr ? tlFrame(hdr) : null;
    var ked = tlChildBy(k.arr, TL_TITLE, null), kef = ked ? tlFrame(ked) : null;
    if (!hf || !kef) return {ok: false, error: 'the track headers or the Arrangement Editor could not be measured'};
    // the part of the row that is on screen and not under the pinned Main track
    var top = Math.max(kf.y, kef.y), bottom = Math.min(kf.y + kf.h, kef.y + kef.h, k.main ? tlFrame(k.main.el).y : 1e9);
    if (bottom - top < 12) return {ok: false, error: "only " + Math.round(bottom - top) + " pt of the track's header is free of the Main track, too little to click on safely"};
    var kx = kf.x + kf.w - 6, ky = (top + bottom) / 2;
    if (!tlInside(hf, kx, ky, 2))
      return {ok: false, error: 'the track header click point (' + kx + ', ' + ky + ') is not inside the track headers, so nothing was clicked'};
    requireFront(p, cmd, 'the click');
    ObjC.import('CoreGraphics');
    tlClickAt(kx, ky);
    return {clicked: [kx, ky]};
  }
  if (cmd.op === 'tl_selection') {
    var q = tlArrangement(p);
    if (!q) return {ok: false, error: 'the Arrangement view is not showing'};
    return {title: tlTitle(q), delete_enabled: tlDeleteEnabled(p)};
  }
  if (cmd.op === 'tl_deselect') return clickMenu(p, ['Playback', 'Move Insert Marker To Playhead']);
  if (cmd.op === 'tl_undo') {
    var items = safe(function () { return p.menuBars[0].menuBarItems.byName('Edit').menus[0].menuItems(); }, []);
    for (var i = 0; i < items.length; i++) {
      var n = String(safe(function () { return items[i].name(); }, ''));
      if (n.indexOf('Undo') !== 0) continue;
      if (n.indexOf(cmd.expect) < 0) return {ok: false, error: "the Undo item reads '" + n + "', not an undo of a " + cmd.expect};
      if (!safe(function () { return items[i].enabled(); }, false)) return {ok: false, error: "the Undo item '" + n + "' is disabled"};
      items[i].click();
      delay(0.8);
      return {clicked: n};
    }
    return {ok: false, error: 'the Edit menu has no Undo item'};
  }
  if (cmd.op === 'tl_delete') {
    var d = tlTrack(p, cmd);
    if (d.error || !d.found) return {ok: false, error: d.error || 'the track header was not found'};
    var da = tlArrangement(p);
    if (tlTitle(da) !== cmd.expect_title)
      return {ok: false, error: "the selection changed before the delete: Live now shows '" + tlTitle(da) + "'"};
    if (cmd.kind === 'clip') {
      var del = tlMenuMark(p, 'Edit', 'Delete');
      if (!del.found || !del.enabled) return {ok: false, error: "the menu item 'Edit > Delete' is not enabled"};
      del.item.click();
      delay(1.0);
      return {sent: 'Edit > Delete'};
    }
    var dl = tlLaneRow(d, cmd);
    if (dl.error) return {ok: false, error: dl.error};
    if (!tlRowShown(d.arr, dl.lane.el)) return {ok: false, error: "the lane's header is not on screen, so nothing was deleted"};
    var menu = tlOpenMenu(p, cmd, dl.lane.el);
    if (!menu) return {ok: false, error: "the lane header's menu did not open, so nothing was deleted"};
    if (tlTitle(da) !== cmd.expect_title) {
      tlCloseMenu(p, cmd);
      return {ok: false, error: "the selection changed when the lane's menu opened: Live now shows '" + tlTitle(da) + "'"};
    }
    var hit = null, names = [];
    for (var j = 0; j < menu.length; j++) {
      var mn = String(safe(function () { return menu[j].name(); }, ''));
      names.push(mn);
      if (mn === 'Delete' || mn.indexOf('Delete, ') === 0) hit = menu[j];
    }
    if (!hit) { tlCloseMenu(p, cmd); return {ok: false, error: "the lane's menu has no 'Delete' item", menu: names}; }
    hit.actions.byName('AXPress').perform();
    delay(1.0);
    return {sent: "lane header menu > Delete", menu: names};
  }
  return undefined;
}
function dispatchUi(cmd, p) {
  var tl = tlDispatch(cmd, p);
  if (tl !== undefined) return tl;
  return dispatchUiBase(cmd, p);
}
"""

_BASE_DISPATCH = "function dispatchUi(cmd, p) {"


def build_script() -> str:
    """The export driver's script with the take-lane ops in front of its UI ops."""
    base = live_export.JXA_DRIVER
    if base.count(_BASE_DISPATCH) != 1:
        raise TakeLaneDeleteError("the UI driver's dispatchUi was not found exactly once")
    return base.replace(_BASE_DISPATCH, "function dispatchUiBase(cmd, p) {") + TAKE_LANE_JXA


def _runner_with_script(script: str) -> Callable[..., Any]:
    def run(argv: list[str], **kwargs: Any) -> Any:
        argv = list(argv)
        argv[argv.index(live_export.JXA_DRIVER)] = script
        return subprocess.run(argv, **kwargs)

    return run


def default_driver() -> Any:
    """The accessibility driver with the take-lane ops added."""
    return live_export.JXADriver(
        runner=_runner_with_script(build_script()), timeout=STEP_TIMEOUT_SECONDS
    )


class _PatienceDriver:
    """Passes steps on to a driver until MAX_TIMEOUTS of them ran out of time, then asks no more.

    When Live's UI does not answer, every further step would use up its whole limit too, and the
    caller would wait minutes for an error that was known after the first one.
    """

    def __init__(self, driver: Any):
        self.driver = driver
        self.timed_out: list[str] = []

    def call(self, op: str, **params: Any) -> dict[str, Any]:
        if len(self.timed_out) >= MAX_TIMEOUTS:
            raise TakeLaneDeleteError(
                f"{op} was not tried: Live's UI stopped answering ({', '.join(self.timed_out)} timed out)"
            )
        try:
            return self.driver.call(op, **params)
        except live_export.UIScriptingTimeout:
            self.timed_out.append(op)
            raise


# ── what Live says is selected ──────────────────────────────────

# Live describes the selection in the title of the Arrangement Editor, the only place it can be
# read (clips are not accessibility elements). Observed on Live 12.4.16, for the take lane Edit of
# the track TL test:
#   lane header selected: "Timeline, 34, selected on Take Lane Edit in TL test, Track 4 of 6"
#   one clip selected:    "Timeline, 3 to 4, selected on Take Lane Edit in TL test, Track 4 of 6,
#                          1 selected clip: Middle, Cursor at 4"
#   a range over every lane: "Timeline, 3 to 4, selected on 12 Lanes, 1 selected clip: Middle, ..."
# The title is matched IN FULL against what the request allows, so a selection on several lanes,
# on the main lane, of two clips or of a time range is not mistaken for the one asked for.

# A position is bar[.beat[.sixteenth]], and Live appends "+" when the real position lies a little past
# that sixteenth (seen on Live 12.4.16: a clip ending at 3.85 beats reads "3.4.4+"). The "+" is read
# past, and the span check below has a sixteenth of tolerance for it.
_POSITION = r"(\d+(?:\.\d+){0,2})\+?"
_CURSOR = r"(?:, Cursor at " + _POSITION + r")?"
HEADER_OFFSET_PT = 8.0
# Where, right of the loop-brace end marker's left edge, the loop end lies (Live 12.4.16).
LOOP_END_MARKER_OFFSET_PT = 12.0
MIN_CLIP_WIDTH_PT = 10.0
MAX_SCROLL_STEPS = 40
# The most lines one step scrolls once a line has been measured: a lane may be thousands of points away.
MAX_SCROLL_LINES = 1000
# The fewest: Live 12.4.17 moves the rows 10 pt a line, but 30 pt for one, two or three lines alike.
MIN_SCROLL_LINES = 5
SCROLL_TOLERANCE_PT = 3.0
CLICK_MARGIN_PT = 4.0


# Live's default name for a lane it inserts. Its title does not repeat that name: Live words a
# lane that still has the default name as "Take Lane 3" (observed on 12.4.16 for lanes 1, 2 and 3 of
# a track whose three lanes are all named "Lane"), so a clip's title cannot tell such lanes apart
# either; the identity read-back does.
DEFAULT_LANE_NAME = "Lane"


def _lane_token(lane: str) -> str:
    """How a lane is named in the title: its name, or a number when it has Live's default name."""
    if lane == DEFAULT_LANE_NAME:
        return rf"(?:{re.escape(lane)}|\d+)"
    return re.escape(lane)


def lane_title_pattern(lane: str, track: str) -> re.Pattern[str]:
    return re.compile(
        rf"^Timeline, {_POSITION}, selected on Take Lane {_lane_token(lane)} in {re.escape(track)}, "
        rf"Track (\d+) of (\d+)$"
    )


def clip_title_pattern(lane: str, track: str, clip: str) -> re.Pattern[str]:
    return re.compile(
        rf"^Timeline, {_POSITION} to {_POSITION}, selected on Take Lane {_lane_token(lane)} in "
        rf"{re.escape(track)}, Track (\d+) of (\d+), 1 selected clip: {re.escape(clip)}{_CURSOR}$"
    )


def _without_plus(title: str) -> str:
    """The title with the "+" Live puts after an off-grid position of the leading range removed."""
    return re.sub(
        r"^(Timeline, \d+(?:\.\d+){0,2})\+?( to \d+(?:\.\d+){0,2})?\+?(?=,|$)", r"\1\2", title
    )


def selection_problems(
    title: Any,
    target: dict[str, Any],
    track: dict[str, Any],
    signature: tuple[int, int],
    delete_enabled: Any = None,
) -> list[str]:
    """Why Live's title is not exactly the one take-lane clip or lane asked for; empty when it is."""
    if not isinstance(title, str) or not title:
        return ["Live's selection could not be read"]
    if target["kind"] == LANE:
        match = lane_title_pattern(target["lane_name"], track["name"]).match(title)
        if not match:
            return [
                f"Live describes the selection as {title!r}, not as the take lane {target['lane_name']!r}"
            ]
        number = int(match.group(2))
    else:
        shown = display_name(target["clip_name"])
        match = clip_title_pattern(target["lane_name"], track["name"], shown).match(title)
        if not match:
            return [
                f"Live describes the selection as {title!r}, not as the one clip "
                f"{shown!r} of take lane {target['lane_name']!r}"
            ]
        number = int(match.group(3))
        try:
            span = live_time_edit.parse_timeline(_without_plus(title), signature)["selection"]
        except live_time_edit.TimeEditError as e:
            return [str(e)]
        if (
            span is None
            or abs(span["start"] - target["start"]) > SPAN_TOLERANCE
            or abs(span["end"] - target["end"]) > SPAN_TOLERANCE
        ):
            return [
                f"the selection spans {span!r} beats, not the clip's {target['start']}-{target['end']}"
            ]
        if delete_enabled is not True:
            return ["Edit > Delete is not enabled, so nothing deletable is selected"]
    if number != track["number"]:
        return [f"the selection is on track {number}, not track {track['number']}"]
    return []


SPAN_TOLERANCE = 0.25 + 1e-6


def selected_on(title: Any) -> str | None:
    """The part of a title that says where the selection is: 'selected on X, Track N of M'."""
    match = re.search(r"selected on (.+?, Track \d+ of \d+)", title or "")
    return match.group(1) if match else None


# ── where to click ───────────────────────────────────────────────


def read_loop(live: Any) -> dict[str, Any]:
    """The Arrangement loop (start, length) and the time signature, as Live reports them now."""
    transport = (
        live.send_command("get_arrangement_info", {"track_index": -1}).get("transport") or {}
    )
    return {
        "start": float(transport.get("loop_start", 0.0)),
        "length": float(transport.get("loop_length", 0.0)),
        "signature": (
            int(transport.get("signature_numerator") or 4),
            int(transport.get("signature_denominator") or 4),
        ),
    }


def beat_scale(markers: dict[str, Any], loop: dict[str, Any]) -> tuple[float, float]:
    """(x of beat 0, points per beat) from the loop brace's two markers, without touching the loop.

    The start marker's left edge lies at the loop start and the end marker's left edge a fixed
    distance before the loop end, so the markers and the loop the Remote Script reports give the
    scale. The loop is never changed to read it: Live ties the song length to it.
    """
    start, end = markers.get("start"), markers.get("end")
    if not start or not end or loop["length"] <= 0:
        raise TakeLaneDeleteError("the loop brace could not be read, so the clip cannot be placed")
    per_beat = (end["x"] + LOOP_END_MARKER_OFFSET_PT - start["x"]) / loop["length"]
    if per_beat <= 0:
        raise TakeLaneDeleteError("the Arrangement's horizontal scale could not be worked out")
    return start["x"] - loop["start"] * per_beat, per_beat


def click_candidates(
    frame: dict[str, float],
    row: dict[str, float],
    markers: dict[str, Any],
    loop: dict[str, Any],
    start: float,
    end: float,
) -> list[tuple[float, float]]:
    """Points on the clip's header strip to try, centre first; every one inside the editor.

    A clip is selected by a click on its header strip (the top of its lane row); a click in its
    body only moves the insert marker. Refuses a clip too narrow to hit or off screen.
    """
    x0, per_beat = beat_scale(markers, loop)
    left, right = x0 + start * per_beat, x0 + end * per_beat
    if right - left < MIN_CLIP_WIDTH_PT:
        raise TakeLaneDeleteError(
            f"the clip is only {right - left:.1f} pt wide on screen, too narrow to click on safely"
        )
    centre = (left + right) / 2
    quarter = (right - left) / 4
    y = row["y"] + HEADER_OFFSET_PT
    points = [(round(x), round(y)) for x in (centre, centre - quarter, centre + quarter)]
    inside = [
        pt
        for pt in points
        if frame["x"] + CLICK_MARGIN_PT <= pt[0] <= frame["x"] + frame["w"] - CLICK_MARGIN_PT
        and frame["y"] + CLICK_MARGIN_PT <= pt[1] <= frame["y"] + frame["h"] - CLICK_MARGIN_PT
        and left + 1 <= pt[0] <= right - 1
    ]
    if not inside:
        raise TakeLaneDeleteError(
            "the clip is not inside the visible part of the Arrangement (scroll or zoom it into view)"
        )
    return inside


# ── one call ─────────────────────────────────────────────────────


class _Run:
    """One tool call: what was read, what was changed in the UI and what must be put back."""

    def __init__(
        self,
        tool: str,
        kind: str,
        track: dict[str, Any],
        lane_index: int,
        clip_index: int | None,
        driver: Any,
        live: Any,
        armed_reader: Any,
        sleep: Callable[[float], None],
        clock: Callable[[], float],
    ):
        self.tool = tool
        self.kind = kind
        self.track = track
        self.lane_index = lane_index
        self.clip_index = clip_index
        self.driver = driver
        self.live = live
        self.armed_reader = armed_reader
        self.sleep = sleep
        self.clock = clock
        self.steps: list[dict[str, Any]] = []
        self.warnings: list[str] = []
        self.focus_before: dict[str, Any] = {}
        self.view_before: dict[str, Any] = {}
        self.lanes_changed = False
        self.device_changed = False
        self.per_line: float | None = None  # pt the rows move per wheel line, once measured
        self.advice = BY_HAND  # what a refusal of a Set that is too large tells the user to do
        self.title_before: str | None = None
        self.last_state: dict[str, Any] | None = None  # the UI state, when nothing was done since
        self.selection_touched = False
        self.identity = False  # the Remote Script can name the selected clip
        self.rename = False  # the Remote Script can rename a take lane
        self.temp: dict[str, Any] | None = None  # the temporary lane name, while one is in use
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
            raise TakeLaneDeleteError(f"{op}: {reply.get('error') or 'failed'}")
        return reply


def _target(run: _Run, lanes: list[dict[str, Any]]) -> dict[str, Any]:
    """The one item to delete, as the listing shows it."""
    lane = lanes[run.lane_index]
    target: dict[str, Any] = {
        "kind": run.kind,
        "lane_index": run.lane_index,
        "lane_name": lane.get("name"),
        "lane_clip_count": len(lane.get("clips") or []),
    }
    if run.kind == CLIP:
        clip = lane["clips"][run.clip_index]
        target.update(
            {
                "clip_index": run.clip_index,
                "clip_name": clip.get("name"),
                "start": clip.get("start"),
                "end": clip.get("end"),
            }
        )
    return target


def check_request(
    lanes: list[dict[str, Any]] | Any,
    kind: str,
    lane_index: int,
    clip_index: int | None,
    tell_apart: bool = False,
) -> None:
    """Refuse, before anything is sent to Live's UI, a request the listing shows to be wrong.

    ``tell_apart`` says the Remote Script can prove which item is selected by more than Live's
    title (object identity for a clip). Without it, lanes that share a name and a clip with no
    name are refused, because the title cannot tell them apart.
    """
    if not isinstance(lanes, list):
        raise Refused(f"the track's take lanes could not be read: {lanes!r}")
    if not lanes:
        raise Refused("the track has no take lanes")
    if lane_index >= len(lanes):
        raise Refused(
            f"lane {lane_index + 1} does not exist: the track has {len(lanes)} take lane(s)"
        )
    lane = lanes[lane_index]
    clips = lane.get("clips") or []
    same_lane = [ln for ln in lanes if ln.get("name") == lane.get("name")]
    if len(same_lane) > 1 and not tell_apart:
        raise Refused(
            f"{len(same_lane)} take lanes are named {lane.get('name')!r}: Live's own description of "
            f"the selection cannot tell them apart, so {NEWER_SCRIPT}, or rename the lanes first"
        )
    if kind == LANE:
        if clips:
            raise Refused(
                f"take lane {lane_index + 1} ({lane.get('name')!r}) still has {len(clips)} clip(s); "
                "only an empty lane is deleted"
            )
        return
    assert clip_index is not None
    if not clips:
        raise Refused(f"take lane {lane_index + 1} ({lane.get('name')!r}) has no clips")
    if clip_index >= len(clips):
        raise Refused(
            f"clip {clip_index + 1} does not exist: take lane {lane_index + 1} "
            f"({lane.get('name')!r}) has {len(clips)} clip(s)"
        )
    target = clips[clip_index]
    if target.get("name") == "" and not tell_apart:
        raise Refused(
            f"clip {clip_index + 1} of take lane {lane_index + 1} ({lane.get('name')!r}) has no "
            f"name: Live titles it {UNTITLED!r}, which cannot be told from other clips, so "
            f"{NEWER_SCRIPT}, or name the clip first"
        )
    same = [c for c in clips if _display_key(c) == _display_key(target)]
    if len(same) > 1:
        raise Refused(
            f"take lane {lane_index + 1} holds {len(same)} clips named {target.get('name')!r} "
            f"at the same place ({target.get('start')}-{target.get('end')}): "
            "the UI cannot tell them apart"
        )
    near = [
        c
        for c in clips
        if display_name(c.get("name")) == display_name(target.get("name"))
        and abs(c["start"] - target["start"]) <= 2 * SPAN_TOLERANCE
        and abs(c["end"] - target["end"]) <= 2 * SPAN_TOLERANCE
    ]
    if len(near) > 1:
        raise Refused(
            f"take lane {lane_index + 1} holds {len(near)} clips named {target.get('name')!r} "
            f"that sit at nearly the same place ({target.get('start')}-{target.get('end')}): "
            "Live's own description of the selection cannot tell them apart"
        )


def _settled(run: _Run, before: dict[int, dict[str, Any]]) -> dict[int, dict[str, Any]]:
    """Read the Set until it differs from ``before`` and then stays the same, or the time is up.

    Live applies a UI edit a moment before the script API shows it, so one read right after the
    delete could still show the old Set.
    """
    deadline = run.clock() + SETTLE_TIMEOUT_SECONDS
    current = read_set(run.live)
    while sets_equal(current, before) and run.clock() < deadline:
        run.sleep(SETTLE_POLL_SECONDS)
        current = read_set(run.live)
    if not sets_equal(current, before):
        run.sleep(SETTLE_POLL_SECONDS)
        again = read_set(run.live)
        while not sets_equal(again, current) and run.clock() < deadline:
            current = again
            run.sleep(SETTLE_POLL_SECONDS)
            again = read_set(run.live)
        current = again
    return current


# ── the temporary name of the one lane about to be deleted ───────


def temp_lane_name(lanes: list[dict[str, Any]]) -> str:
    """A name no lane of the track has (a fresh random one, so two calls never collide)."""
    taken = {ln.get("name") for ln in lanes}
    while True:
        name = TEMP_NAME_PREFIX + uuid.uuid4().hex[:8]
        if name not in taken:
            return name


def _lane_names_now(run: _Run) -> list[Any]:
    reply = run.live.send_command("get_take_lanes", {"track_index": run.track["number"] - 1})
    return [ln.get("name") for ln in reply.get("take_lanes") or []]


def _rename_lane(run: _Run, lane_index: int, expect: str, name: str) -> None:
    """Rename one take lane (only when it is named ``expect``) and check the reply."""
    params = {
        "track_index": run.track["number"] - 1,
        "lane_index": lane_index,
        "expect_lane_name": expect,
        "name": name,
    }
    reply = run.live.send_command(RENAME_COMMAND, params)
    run.steps.append({"op": RENAME_COMMAND, "lane_index": lane_index, "name": name})
    if reply.get("name") != name:
        raise TakeLaneDeleteError(
            f"take lane {lane_index + 1} reads {reply.get('name')!r} after it was renamed"
        )


def _use_temp_name(run: _Run, lanes: list[dict[str, Any]], lane_index: int) -> int:
    """Give the lane about to be deleted a name no other lane has, and prove it.

    Proven twice before the lane is selected: the listing must read the original names with only
    this lane's changed, and exactly one lane header must carry the new name. Returns the UI
    position of that header, which is where the lane is, by name and no longer by guess.
    """
    original = lanes[lane_index].get("name")
    names = [ln.get("name") for ln in lanes]
    temp = temp_lane_name(lanes)
    run.temp = {"lane_index": lane_index, "original": original, "temp": temp, "state": "pending"}
    _rename_lane(run, lane_index, original, temp)
    run.temp["state"] = "set"
    expected = names[:lane_index] + [temp] + names[lane_index + 1 :]
    listed = _lane_names_now(run)
    if listed != expected:
        raise TakeLaneDeleteError(
            f"after the temporary name was set the listing reads {listed!r}, not {expected!r}"
        )
    headers: list[Any] = []
    for attempt in range(HEADER_ATTEMPTS):
        if attempt:
            run.sleep(HEADER_POLL_SECONDS)
        headers = list(run.call("tl_state").get("lane_names") or [])
        if sorted(map(str, headers)) == sorted(map(str, expected)):
            break
    if headers.count(temp) != 1 or sorted(map(str, headers)) != sorted(map(str, expected)):
        raise TakeLaneDeleteError(
            f"the lane headers read {headers!r}: exactly one must carry the temporary name {temp!r}"
        )
    run.temp["header_position"] = headers.index(temp)
    return headers.index(temp)


def _restore_name(run: _Run, deleted: bool = False) -> None:
    """Put the original name back on the lane that was renamed, and read it back.

    Run on every path: when the delete worked (``deleted``, the Set was verified) the lane is gone
    and there is nothing to put back; when it was refused, failed or undone the lane is still there
    under the temporary name.
    """
    temp = run.temp
    if not temp or temp["state"] in ("restored", "gone"):
        return
    report: dict[str, Any] = {"temp": temp["temp"], "original": temp["original"]}
    run.result["temp_name"] = report
    if temp["state"] == "pending":
        # the rename was asked for and may or may not have happened: read before believing either
        try:
            if temp["temp"] not in _lane_names_now(run):
                temp["state"] = "gone"
                report.update({"restored": None, "note": "the temporary name was never set"})
                return
        except Exception as e:
            report.update({"restored": False, "error": str(e)})
            run.warnings.append(f"could not read the lane names to undo a rename: {e}")
            run.result["ok"] = False
            return
    try:
        names = _lane_names_now(run)
        holders = [i for i, n in enumerate(names) if n == temp["temp"]]
        if len(holders) > 1:
            raise TakeLaneDeleteError(f"{len(holders)} lanes carry the temporary name")
        if deleted and not holders:
            temp["state"] = "gone"
            report.update({"restored": None, "note": "the lane was deleted: no name to put back"})
            return
        # The listing is only a hint to where the lane is: the rename itself checks that the lane
        # is still named as the temporary name, which no other lane is, so it cannot hit another.
        at = holders[0] if holders else temp["lane_index"]
        try:
            _rename_lane(run, at, temp["temp"], temp["original"])
        except Exception as e:
            if holders or not re.search(r"is named|out of range", str(e)):
                raise
            temp["state"] = "gone"
            report.update({"restored": None, "note": "the lane was deleted: no name to put back"})
            return
        names = _lane_names_now(run)
        if names[at] != temp["original"] or temp["temp"] in names:
            raise TakeLaneDeleteError(f"after the name was put back the listing reads {names!r}")
        temp["state"] = "restored"
        report.update(
            {
                "restored": True,
                "lane": at + 1,
                "note": f"the lane's own name {temp['original']!r} was put back and read back",
            }
        )
    except Exception as e:
        report.update({"restored": False, "error": str(e)})
        message = (
            f"the lane's temporary name {temp['temp']!r} could NOT be put back to "
            f"{temp['original']!r} ({e}): rename it by hand in Live"
        )
        run.warnings.append(message)
        run.result["ok"] = False
        run.result["error"] = "; ".join(filter(None, [run.result.get("error"), message]))


def _undo(run: _Run, before: dict[int, dict[str, Any]]) -> dict[str, Any]:
    """Press Live's Undo (only when its menu item names a delete) and prove the Set is as before.

    A lane that was given a temporary name comes back under it, so its own name is put back
    before the Set is compared with how it was. An undo that ran out of time may have been done, so
    the Set decides then too; Undo is never pressed twice.
    """
    report: dict[str, Any] = {"attempted": True}
    try:
        try:
            reply = run.call("tl_undo", expect="Delete")
            report["menu_item"] = reply.get("clicked")
        except live_export.UIScriptingTimeout as e:
            report["menu_item"] = f"unknown: {e}"
            run.warnings.append(f"{e}: whether it undid the delete was read from the Set")
        _restore_name(run)
        state = read_set(run.live)
        if not sets_equal(state, before):
            run.sleep(SETTLE_POLL_SECONDS * 4)
            state = read_set(run.live)
        report["restored"] = sets_equal(state, before)
    except Exception as e:
        report.update({"restored": False, "error": str(e)})
    return report


def _usable_frame(ui: dict[str, Any]) -> dict[str, Any] | None:
    """The editor's frame less the strip the pinned Main track takes at its bottom."""
    frame, main = ui.get("frame"), ui.get("main_row")
    if not frame:
        return None
    if main and frame["y"] < main["y"] < frame["y"] + frame["h"]:
        return {**frame, "h": main["y"] - frame["y"]}
    return frame


def _row_inside(
    frame: dict[str, Any] | None, row: dict[str, Any] | None, full: bool = True
) -> bool:
    """Whether a header row is on screen: wholly inside the editor's frame, or only its middle."""
    if not frame or not row:
        return False
    if not full:
        return frame["y"] <= row["y"] + row["h"] / 2 <= frame["y"] + frame["h"]
    return (
        frame["y"] + CLICK_MARGIN_PT <= row["y"] and row["y"] + row["h"] <= frame["y"] + frame["h"]
    )


def _scroll_step(
    run: _Run, ui: dict[str, Any], lines: int, call: Callable[..., dict[str, Any]]
) -> tuple[dict[str, Any], float]:
    """Scroll by ``lines`` and return the state with every row moved, and how far the rows moved.

    A scroll moves all header rows by the same distance, so only the track's own row is read again
    and the other rows are moved by what it moved. The caller reads the whole state again before it
    acts on a row.
    """
    row = ui.get("track_row")
    reply = call("tl_scroll", lines=lines, row=ui.get("track_row_index"))
    now = reply.get("row")
    if not row or not now:
        raise TakeLaneDeleteError("the track's header could not be read after a scroll")
    moved = now["y"] - row["y"]

    def shifted(r: dict[str, Any] | None) -> dict[str, Any] | None:
        return {**r, "y": r["y"] + moved} if r else r

    return {
        **ui,
        "track_row": now,
        "lane_rows": [shifted(r) for r in ui.get("lane_rows") or []],
    }, moved


def _scroll_until_visible(
    run: _Run,
    ui: dict[str, Any],
    pick: Callable[[dict[str, Any]], dict[str, Any] | None],
    call: Callable[..., dict[str, Any]],
    what: str,
    full: bool = True,
) -> dict[str, Any]:
    """Scroll by mouse wheel until the row ``pick`` finds in ``ui`` is inside the editor.

    Which way a wheel line moves the rows and how far are measured, not assumed (see
    _scroll_by). ``call`` runs an op on the track the row belongs to. Between steps the rows are
    moved by what one row moved; where they really are is read once more at the end, and the row
    must be inside the editor in that read. The scroll position is put back by _restore_view.
    """
    fresh = True
    for _ in range(MAX_SCROLL_STEPS):
        row, frame = pick(ui), _usable_frame(ui)
        if not row or not frame:
            raise TakeLaneDeleteError(f"Live shows no row for {what}")
        if _row_inside(frame, row, full):
            if fresh:
                return ui
            ui, fresh = call("tl_state"), True
            continue
        if full:
            top, bottom = frame["y"] + CLICK_MARGIN_PT, frame["y"] + frame["h"] - row["h"]
            need = top - row["y"] if row["y"] < top else bottom - row["y"]
        else:
            need = (frame["y"] + frame["h"] / 2) - (row["y"] + row["h"] / 2)
        ui, moved = _scroll_by(run, ui, need, call)
        fresh = False
        if abs(moved) < 1:
            raise TakeLaneDeleteError(
                f"the Arrangement does not scroll, so {what} cannot be brought into view"
            )
    raise TakeLaneDeleteError(f"{what} could not be scrolled into view")


def _bring_into_view(
    run: _Run, position: int, full: bool = True, ui: dict[str, Any] | None = None
) -> dict[str, Any]:
    """Show the lane's row inside the Arrangement Editor.

    The Device View is hidden when the editor is too short to hold a lane (Live shows the
    Arrangement 61 pt tall with it); the lanes are then scrolled until the lane's row is inside
    the editor. ``ui`` is the state when it was read just before, else it is read here. Every change
    is put back by _restore_view.
    """
    ui = ui or run.call("tl_state")
    rows = ui.get("lane_rows") or []
    if position >= len(rows) or not rows[position] or not ui.get("frame"):
        raise TakeLaneDeleteError("Live shows no row for that take lane")
    usable = _usable_frame(ui) or ui["frame"]
    too_short = usable["h"] < rows[position]["h"] + 2 * CLICK_MARGIN_PT + HEADER_OFFSET_PT * 2
    if full and too_short and ui.get("device_view"):
        run.view_before.setdefault("device_view", True)
        run.device_changed = True
        run.call("tl_view", device=False)
        ui = run.call("tl_state")
    return _scroll_until_visible(
        run,
        ui,
        lambda u: (u.get("lane_rows") or [None] * (position + 1))[position],
        run.call,
        "that take lane",
        full,
    )


def _scroll_by(
    run: _Run, ui: dict[str, Any], need: float, call: Callable[..., dict[str, Any]]
) -> tuple[dict[str, Any], float]:
    """Scroll towards moving the rows by ``need`` pt; returns the state and how far they moved.

    Which way a positive line moves the rows, and how far a line goes, are not assumed: the first
    scroll is a short one, and every one after it uses what was measured, so a lane thousands of
    points away takes a few long scrolls. A way shorter than MIN_SCROLL_LINES is made by going that
    many lines back first, so that the scroll which ends at the place is long enough to be exact.
    """
    if run.per_line is None:
        lines = MIN_SCROLL_LINES
        ui, moved = _scroll_step(run, ui, lines, call)
        if abs(moved) < 1:  # the view is at that end and cannot move that way: try the other
            lines = -lines
            ui, moved = _scroll_step(run, ui, lines, call)
        _measure(run, moved, lines)
        return ui, moved
    lines, back = _scroll_lines(run.per_line, need), 0.0
    if abs(lines) < MIN_SCROLL_LINES:
        away = -MIN_SCROLL_LINES if lines > 0 else MIN_SCROLL_LINES
        ui, back = _scroll_step(run, ui, away, call)
        lines = _scroll_lines(run.per_line, lines * run.per_line - back)
    ui, moved = _scroll_step(run, ui, lines, call)
    _measure(run, moved, lines)
    return ui, back + moved


def _measure(run: _Run, moved: float, lines: int) -> None:
    """Remember how far a wheel line moves the rows.

    A scroll that ran into the end of the view moved them less far than its lines say, so the
    longest line seen is the one to go by. One of fewer than MIN_SCROLL_LINES moves them further
    than its lines say, so it tells nothing.
    """
    if abs(lines) < MIN_SCROLL_LINES:
        return
    per_line = moved / lines
    if abs(moved) >= 1 and (run.per_line is None or abs(per_line) > abs(run.per_line)):
        run.per_line = per_line


def _scroll_lines(per_line: float, need: float) -> int:
    """The wheel lines that move the rows by ``need`` pt: at least one, at most MAX_SCROLL_LINES."""
    lines = round(need / per_line) or (1 if need / per_line > 0 else -1)
    return max(-MAX_SCROLL_LINES, min(MAX_SCROLL_LINES, lines))


def _scroll_tolerance(run: _Run) -> float:
    """How near the anchor row must be put back: within one wheel line, which is as exact as Live scrolls."""
    return max(SCROLL_TOLERANCE_PT, 0.6 * abs(run.per_line or 0.0))


def _scroll_back(run: _Run) -> dict[str, Any]:
    """Scroll until the track's row is where it was found (to within a wheel line), and read the state."""
    anchor = run.view_before.get("anchor_y")
    now = run.call("tl_state")
    fresh = True
    for _ in range(MAX_SCROLL_STEPS):
        row = now.get("track_row")
        if anchor is None or not row or abs(row["y"] - anchor) <= _scroll_tolerance(run):
            if fresh:
                break
            now, fresh = run.call("tl_state"), True
            continue
        now, moved = _scroll_by(run, now, anchor - row["y"], run.call)
        fresh = False
        if abs(moved) < 1:
            break
    return now if fresh else run.call("tl_state")


def _proven_identity(run: _Run, target: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
    """Read which clip Live has selected, by identity, until it is the target or the reads run out.

    Live updates the detail clip a moment after a click, so a mismatch is read again a few times
    before it is believed. Returns the last reply and the reasons it is not the target.
    """
    index = run.track["number"] - 1
    reply: dict[str, Any] = {}
    problems: list[str] = []
    for attempt in range(IDENTITY_ATTEMPTS):
        if attempt:
            run.sleep(IDENTITY_POLL_SECONDS)
        reply = read_identity(run.live)
        problems = identity_problems(reply, index, target["lane_index"], target["clip_index"])
        if not problems:
            break
    return reply, problems


def _select_clip(
    run: _Run, ui: dict[str, Any], target: dict[str, Any], position: int
) -> dict[str, Any]:
    """Click the clip's header strip until Live's own description says that clip is selected.

    When the Remote Script can name the selected clip, a click is accepted only when it also
    names the requested clip by identity, so same-named lanes and unnamed clips cannot be mixed up.
    """
    loop = read_loop(run.live)
    candidates = click_candidates(
        _usable_frame(ui),
        ui["lane_rows"][position],
        ui.get("loop_markers") or {},
        loop,
        target["start"],
        target["end"],
    )
    last: dict[str, Any] = {}
    for x, y in candidates:
        run.call("tl_click", x=x, y=y)
        run.selection_touched = True
        last = run.call("tl_selection")
        problems = selection_problems(
            last.get("title"), target, run.track, loop["signature"], last.get("delete_enabled")
        )
        if not problems and run.identity:
            last["identity"], problems = _proven_identity(run, target)
            last["identity_problems"] = problems
        if not problems:
            last["clicked"] = [x, y]
            return last
    return last


def _restore_view(run: _Run) -> None:
    """Put the take-lane view, the Device View and the scroll position back as found, and read back."""
    report: dict[str, Any] = {"before": run.view_before, "restored": True}
    problems: list[str] = []
    try:
        if run.device_changed:
            run.call("tl_view", device=bool(run.view_before.get("device_view")))
        no_lanes_left = False
        if run.lanes_changed:
            # deleting a track's last lane takes its Show/Hide Take Lanes checkbox with it
            no_lanes_left = not (run.call("tl_state").get("lane_names") or [])
            if no_lanes_left:
                report["lanes_view"] = (
                    "the track has no take lanes left, so there is no view to put back"
                )
            else:
                run.call("tl_show", on=bool(run.view_before.get("lanes_shown")))
        now = _scroll_back(run)
        report["after"] = {
            "lanes_shown": now.get("lanes_shown"),
            "device_view": now.get("device_view"),
        }
        if not no_lanes_left and now.get("lanes_shown") != run.view_before.get("lanes_shown"):
            problems.append("the take lanes are not shown as they were")
        if (
            "device_view" in run.view_before
            and now.get("device_view") != run.view_before["device_view"]
        ):
            problems.append("the Device View is not as it was")
        anchor, row = run.view_before.get("anchor_y"), now.get("track_row")
        if anchor is not None and row:
            report["scroll_offset_pt"] = row["y"] - anchor
            if abs(row["y"] - anchor) > max(_scroll_tolerance(run), 1.1 * abs(run.per_line or 0.0)):
                problems.append("the Arrangement is not scrolled as it was")
    except Exception as e:
        problems.append(f"the view could not be put back: {e}")
    if problems:
        report["restored"] = False
        report["problems"] = problems
        run.warnings.extend(problems)
    run.result["view"] = report


def _restore_selection(run: _Run) -> None:
    """Clear an item selection the call made, and put the selection back where it was found.

    "Cleared" means no clip is selected any more. Where the selection was found is read from the
    title before anything was touched: a track, or a take lane of a track. A lane the call itself
    deleted cannot be selected again, so its track is selected instead and the report says so.
    """
    report: dict[str, Any] = {"cleared": True}
    if run.selection_touched:
        try:
            run.call("tl_deselect")
            now = run.call("tl_selection")
            report["title_after"] = now.get("title")
            title = now.get("title") or ""
            report["cleared"] = "selected clip" not in title
            where_before, where_after = selected_on(run.title_before), selected_on(title)
            if where_before is not None and where_before != where_after:
                _put_selection_back(run, where_before, report)
            else:
                report["track_restored"] = True
        except Exception as e:
            report["cleared"] = False
            run.warnings.append(f"could not clear the selection: {e}")
    report["before"] = selected_on(run.title_before)
    run.result["item_selection"] = report


def _put_selection_back(run: _Run, where_before: str, report: dict[str, Any]) -> None:
    match = re.match(r"(.+), Track (\d+) of \d+$", where_before)
    what = match.group(1) if match else ""
    if not match or re.match(r"\d+ Lanes?\b", what):
        report["track_restored"] = False
        run.warnings.append(f"the selection was on '{where_before}' and could not be put back")
        return
    lane = re.match(r"Take Lane (.+) in (.+)$", what)
    track = lane.group(2) if lane else what
    occurrence = run.track["occurrence"] if track == run.track["name"] else 0
    params = {"track_name": track, "occurrence": occurrence}
    restored_as = "track"

    def call(op: str, **more: Any) -> dict[str, Any]:
        return run.driver.call(op, **params, **more)

    state = call("tl_state")
    if lane:
        names = list(state.get("lane_names") or [])
        if names.count(lane.group(1)) == 1 and state.get("lanes_shown") is not False:
            position = names.index(lane.group(1))
            state = _scroll_until_visible(
                run,
                state,
                lambda u: (u.get("lane_rows") or [None] * (position + 1))[position],
                call,
                "the lane the selection was on",
                False,
            )
            call("tl_select_lane", lane_position=position, lane_name=lane.group(1))
            run.steps.append({"op": "tl_select_lane", "lane_name": lane.group(1)})
            restored_as = "lane"
    if restored_as == "track":
        _scroll_until_visible(
            run,
            state,
            lambda u: u.get("track_row"),
            call,
            "the track the selection was on",
            False,
        )
        call("tl_select_track")
        run.steps.append({"op": "tl_select_track", "track_name": track})
    where_after = selected_on(run.call("tl_selection").get("title"))
    if restored_as == "lane":
        report["track_restored"] = where_after == where_before
    else:
        # the selected lane no longer exists (the call deleted it), or could not be told apart
        report["track_restored"] = bool(where_after) and where_after.startswith(f"{track}, Track ")
        report["restored_as"] = "track"
    if not report["track_restored"]:
        run.warnings.append(f"the selection is on '{where_after}', was on '{where_before}'")


def _restore_focus(run: _Run) -> None:
    """Put keyboard focus back where it was found, and read it back."""
    before = run.focus_before.get("view")
    report: dict[str, Any] = {"before": before}
    try:
        run.last_state = live_ui_state.read_ui_state(run.driver, run.armed_reader)
        now = run.last_state["focus"]["view"]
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
                run.last_state = None
                run.driver.call("menu", path=[live_ui_state.NAVIGATE_MENU, item])
                run.steps.append({"op": "menu", "path": [live_ui_state.NAVIGATE_MENU, item]})
                run.last_state = live_ui_state.read_ui_state(run.driver, run.armed_reader)
                after = run.last_state["focus"]["view"]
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


def _selection_and_transport(run: _Run, transport_before: dict[str, Any]) -> dict[str, Any]:
    """Clear a time selection if there is one and check the transport against how it was found.

    The state _restore_focus read last is used when it has one: nothing was done after that read.
    """
    state = run.last_state or live_ui_state.read_ui_state(run.driver, run.armed_reader)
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


def _finish(run: _Run, transport_before: dict[str, Any], started: bool) -> None:
    """After every call that touched the UI: put back view, selection and focus, check the rest."""
    if not started:
        return
    timed_out = list(getattr(run.driver, "timed_out", []))
    if timed_out:
        # a step that was cut short may have left a header's menu open
        try:
            run.call("tl_close_menu")
        except Exception as e:
            run.warnings.append(f"could not check for an open menu: {e}")
    for step in (_restore_selection, _restore_view):
        try:
            step(run)
        except Exception as e:  # a step must not stop the others
            run.warnings.append(f"{step.__name__}: {e}")
    _restore_focus(run)
    try:
        outcome = _selection_and_transport(run, transport_before)
    except Exception as e:
        outcome = {
            "selection_cleared": None,
            "transport_unchanged": None,
            "error": f"could not check the selection and the transport: {e}",
        }
    run.result["selection_cleared"] = outcome.get("selection_cleared")
    run.result["transport_unchanged"] = outcome.get("transport_unchanged")
    if outcome.get("error"):
        run.warnings.append(outcome["error"])
    selection = run.result.get("item_selection", {})
    clean = (
        run.result.get("view", {}).get("restored", False)
        and selection.get("cleared", False)
        and selection.get("track_restored", True)
        and run.result.get("focus", {}).get("restored", False)
        and outcome.get("selection_cleared") is not False
        and outcome.get("transport_unchanged") is True
    )
    run.result["clean"] = bool(clean)
    if not clean and "error" not in run.result:
        run.result["error"] = "Live was not left as it was found: " + "; ".join(run.warnings)
    elif not clean and timed_out:
        run.result["error"] += (
            ". Live's UI did not answer in time, so the view, the selection or the focus may not be "
            "as found: warnings says what was not put back"
        )
    if not clean:
        run.result["ok"] = False


def _check_size(run: _Run, ui: dict[str, Any], set_seconds: float, state_seconds: float) -> None:
    """Refuse a Set in which the delete would take too long, from two reads that were timed.

    Both reads change nothing, so a refusal here leaves Live untouched.
    """
    estimate = FIXED_SECONDS + SET_READS * set_seconds + STATE_READS * state_seconds
    if estimate > MAX_ESTIMATE_SECONDS:
        raise Refused(
            f"this Set is too large to delete from in reasonable time: reading its "
            f"{ui.get('header_rows')} track and take-lane headers once took {state_seconds:.1f} s and "
            f"reading its clips {set_seconds:.1f} s, so the delete would take about {estimate:.0f} s "
            f"(the limit is {MAX_ESTIMATE_SECONDS:.0f} s). {run.advice}"
        )


def _first_state(run: _Run, set_seconds: float) -> dict[str, Any]:
    """The first read of the header rows, timed: nothing in Live's UI has been touched yet."""
    began = run.clock()
    ui = run.call("tl_state")
    _check_size(run, ui, set_seconds, run.clock() - began)
    return ui


def _listing_reply(lanes: Any) -> Any:
    """Lanes as the tools report them: 1-based lane and clip numbers."""
    if not isinstance(lanes, list):
        return lanes
    return [
        {
            "lane": i + 1,
            "name": lane.get("name"),
            "clips": [
                {
                    "clip": j + 1,
                    "name": c.get("name"),
                    "start": c.get("start"),
                    "end": c.get("end"),
                    "file": c.get("file"),
                }
                for j, c in enumerate(lane.get("clips") or [])
            ],
        }
        for i, lane in enumerate(lanes)
    ]


def _restore_name_after(run: _Run) -> None:
    """Put a temporary lane name back on whatever path the call ended, and say so in the reply."""
    if run.temp is None:
        return
    before_error = run.result.get("error")
    try:
        _restore_name(run, deleted=run.result.get("ok") is True)
    except Exception as e:  # the lane must not stay renamed because the restore itself broke
        run.result["ok"] = False
        run.result["error"] = f"{before_error or ''} the temporary name could not be put back: {e}"
    report = run.result.get("temp_name") or {}
    if report.get("restored") is True and before_error:
        run.result["error"] = f"{before_error}. {report['note']}"


def _selection_why(
    run: _Run, selection: dict[str, Any], target: dict[str, Any], signature: tuple[int, int]
) -> list[str]:
    """Everything that says Live's selection is not exactly the requested clip or lane."""
    why = selection_problems(
        selection.get("title"),
        target,
        run.track,
        signature,
        selection.get("delete_enabled"),
    )
    if not why and run.identity and target["kind"] == CLIP:
        if "identity" not in selection:
            why.append("the selection was not read back by identity")
        why.extend(selection.get("identity_problems") or [])
    return why


def _unexpected(result: dict[str, Any], e: Exception) -> str:
    return f"{type(e).__name__}: {e}" + (
        ". The delete had already been sent: list_take_lanes shows what Live holds now"
        if result.get("delete_sent")
        else ""
    )


def _delete(
    tool: str,
    kind: str,
    track: Any,
    lane: Any,
    clip: Any,
    driver: Any,
    live: Any,
    armed_reader: Callable[[], list[dict[str, Any]]] | None,
    sleep: Callable[[float], None],
    clock: Callable[[], float],
) -> dict[str, Any]:
    lane_index = _number(lane, "lane") - 1
    clip_index = _number(clip, "clip") - 1 if kind == CLIP else None
    live = live or _default_live()
    resolved = resolve_track(live, track)
    index = resolved["number"] - 1
    run = _Run(
        tool, kind, resolved, lane_index, clip_index, driver, live, armed_reader, sleep, clock
    )
    result = run.result
    result["lane"] = {"number": lane_index + 1}
    if clip_index is not None:
        result["clip"] = {"number": clip_index + 1}
    started = False
    transport_before: dict[str, Any] = {}
    try:
        run.identity, run.rename = script_features(live)
        result["identity_available"] = run.identity
        began = clock()
        before = read_set(_TimedLive(run))
        set_seconds = clock() - began
        track_before = before.get(index)
        if track_before is None:
            raise Refused(
                f"track {resolved['number']} ({resolved['name']!r}) has no arrangement lanes to read"
            )
        lanes = track_before.get("lanes")
        check_request(
            lanes,
            kind,
            lane_index,
            clip_index,
            tell_apart=run.identity if kind == CLIP else run.rename,
        )
        assert isinstance(lanes, list)
        target = _target(run, lanes)
        result["target"] = {k: v for k, v in target.items() if k != "kind"}
        result["take_lanes_before"] = _listing_reply(lanes)
        result["lane"]["name"] = target["lane_name"]
        if clip_index is not None:
            result["clip"].update(
                {"name": target["clip_name"], "start": target["start"], "end": target["end"]}
            )

        driver = _PatienceDriver(driver or default_driver())
        run.driver = driver
        state = live_ui_state.require_safe_to_drive(driver, armed_reader)
        run.focus_before = dict(state.get("focus") or {})
        transport_before = live_ui_state.transport_snapshot(state)
        ui = _first_state(run, set_seconds)
        run.title_before = ui.get("title")
        run.view_before = {
            "lanes_shown": ui.get("lanes_shown"),
            "anchor_y": (ui.get("track_row") or {}).get("y"),
        }
        if not ui.get("track_found"):
            raise TakeLaneDeleteError(f"Live shows no track header for {resolved['name']!r}")

        # From here Live's UI is touched.
        started = True
        if not ui.get("lanes_shown"):
            run.lanes_changed = True
            run.call("tl_show", on=True)
            ui = run.call("tl_state")
            if not ui.get("lanes_shown"):
                raise TakeLaneDeleteError("the track's take lanes would not show")
        api_names = [ln.get("name") for ln in lanes]
        ui_names = list(ui.get("lane_names") or [])
        shared = api_names.count(target["lane_name"]) > 1
        # Where the lane is in the UI is proven from the names when they are unique. When the lane
        # shares its name, the rows are only places to try: identity decides which clip is hit.
        baseline = before
        if shared and kind == LANE:
            # A lane's selection carries its name and no position, so a lane that shares its name
            # is given a unique one for the moment of its deletion. The Set as it is with that
            # name is what the deletion is waited for against.
            position = _use_temp_name(run, lanes, lane_index)
            assert run.temp is not None
            target["lane_name"] = run.temp["temp"]
            result["temp_name"] = {"temp": run.temp["temp"], "original": run.temp["original"]}
            baseline = read_set(live)
            positions = [position]
        elif shared:
            positions = ui_lane_candidates(api_names, ui_names, lane_index)
        else:
            positions = [ui_lane_position(api_names, ui_names, lane_index)]
        position = positions[0]
        result["lane_position"] = position

        run.selection_touched = True
        loop = read_loop(live)
        if kind == CLIP:
            for tried, position in enumerate(positions):
                # the first row is looked for in the state read just above, any other in a new read
                ui = _bring_into_view(run, position, ui=None if tried else ui)
                selection = _select_clip(run, ui, target, position)
                why = _selection_why(run, selection, target, loop["signature"])
                if not why:
                    break
            result["lane_position"] = position
        else:
            _bring_into_view(run, position, full=False, ui=None if shared else ui)
            run.call("tl_select_lane", lane_position=position, lane_name=target["lane_name"])
            selection = run.call("tl_selection")
            why = _selection_why(run, selection, target, loop["signature"])
        result["selection_read_back"] = selection
        if why:
            raise TakeLaneDeleteError(
                "the delete was NOT sent: the selection Live shows is not exactly the requested "
                + ("clip" if kind == CLIP else "lane")
                + " ("
                + "; ".join(why)
                + ")"
            )

        if kind == CLIP and run.identity:
            # once more, immediately before the delete: the selection must still be that clip
            again = read_identity(live)
            result["selection_identity"] = again
            late = identity_problems(again, index, lane_index, clip_index)
            if late:
                raise TakeLaneDeleteError(
                    "the delete was NOT sent: the selection changed before it ("
                    + "; ".join(late)
                    + ")"
                )

        expected = expected_lanes(lanes, kind, lane_index, clip_index)
        try:
            reply = run.call(
                "tl_delete",
                kind=kind,
                lane_position=position,
                lane_name=target["lane_name"],
                expect_title=selection["title"],
            )
            result["delete_sent"] = reply.get("sent")
        except live_export.UIScriptingTimeout as e:
            # Whether Live got the delete is not known, so the Set decides, as after any delete.
            result["delete_sent"] = f"unknown: {e}"
            run.warnings.append(f"{e}: whether it deleted anything was read from the Set")
        after = _settled(run, baseline)
        verdict = compare_sets(before, after, index, expected)
        result.update(
            {
                "main_lane_unchanged": verdict["main_lanes_equal"],
                "other_tracks_unchanged": verdict["other_tracks_equal"],
                "take_lanes_after": _listing_reply(after.get(index, {}).get("lanes")),
            }
        )
        if verdict["problems"]:
            if sets_equal(after, baseline):
                result["error"] = (
                    "Live did not delete anything: the Set is as it was, so nothing was undone"
                )
            else:
                undo = _undo(run, before)
                result["undo"] = undo
                result["error"] = (
                    "the deletion did not change only the requested "
                    + ("clip" if kind == CLIP else "lane")
                    + ": "
                    + "; ".join(verdict["problems"])
                    + (
                        ". It was undone and the Set is as before"
                        if undo.get("restored")
                        else ". UNDO FAILED: the Set is NOT as before, check Live now"
                    )
                )
        else:
            result["ok"] = True
    except (TakeLaneDeleteError, live_ui_state.UnsafeUIState) as e:
        result["error"] = str(e)
        if isinstance(e, Refused):
            result["refused"] = True
    except (live_export.UIScriptingTimeout, connection.AbletonTimeoutError) as e:
        if started:
            result["error"] = _unexpected(result, e)
        else:
            result["error"] = (
                f"this Set is too large, or Live is too busy, to delete from: it could not be read in "
                f"time ({e}). {run.advice}"
            )
            result["refused"] = True
    except Exception as e:
        result["error"] = _unexpected(result, e)
    finally:
        _restore_name_after(run)
        _finish(run, transport_before, started)
    return result


# ── the tools ────────────────────────────────────────────────────


def delete_take_lane_clip(
    track: Any,
    lane: Any,
    clip: Any,
    driver: Any = None,
    live: Any = None,
    armed_reader: Callable[[], list[dict[str, Any]]] | None = None,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
) -> dict[str, Any]:
    """Delete one clip of a take lane and read the Set back.

    ``ok`` is true only when the main lane of every track is equal to what it was, every other
    take lane too, the target track's take lanes differ by exactly that clip, and the view,
    selection, focus and transport are as found.
    """
    return _delete(
        "delete_take_lane_clip", CLIP, track, lane, clip, driver, live, armed_reader, sleep, clock
    )


def delete_take_lane(
    track: Any,
    lane: Any,
    driver: Any = None,
    live: Any = None,
    armed_reader: Callable[[], list[dict[str, Any]]] | None = None,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
) -> dict[str, Any]:
    """Delete one EMPTY take lane (a lane with clips is refused) and read the Set back."""
    return _delete(
        "delete_take_lane", LANE, track, lane, None, driver, live, armed_reader, sleep, clock
    )
