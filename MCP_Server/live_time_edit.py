"""Edits to time across every track: insert, delete, cut, paste and duplicate time.

These are Live's own commands (Create > Insert Silence, Edit > Delete Time,
Cut Time, Paste Time, Duplicate Time). They move clips, locators, tempo and
track automation together, which no clip tool does. They are not in the Live
Object Model, so this drives the menu through the accessibility driver of
live_export.py, after the guard and with the clean-up of live_ui_state.py.

Setting the range. Live 12 has no selection field to type into or step (the
Control bar shows only the playhead). The range is set with the Arrangement
loop: the loop is set to the range through the Remote Script, Edit > Select
Loop turns it into the time selection, and the selection is read back from
the Arrangement Editor element, whose accessibility title says "Timeline, 5.2
to 6.1, selected on ..." to the sixteenth. The loop is put back afterwards.
Paste Time pastes at the insert marker, which is placed with the playhead
(Playback > Move Insert Marker To Playhead) and read back the same way.

Order of every tool:

1. Refuse (nothing touched) unless the UI is safe to drive.
2. Read clips, locators, loop and playhead from Live.
3. Set the range and read it back (loop from Live, selection from the
   accessibility title); refuse, with the selection cleared and the loop
   put back, if either is not the range asked for.
4. Find the menu item by name, refuse if it is missing or disabled, click it.
5. Wait for Live to settle, read clips, locators, loop and playhead again.
6. Put the loop and the playhead back, clear the selection, check the
   transport, and read once more.

The reply reports positions read back from Live before and after, never
computed from the request. The edit changes the arrangement for good: there
is no undo, confirmation or dry run here. When a step fails after the menu
item was clicked the reply says the arrangement was changed and what state
Live was left in. Tempo and track automation move with the edit but cannot be
read through the Remote Script, so they are not in the report.

Nothing here imports the ``mcp`` package. It uses neither the macOS pasteboard
nor any key: Cut Time and Paste Time use Live's own clipboard.
"""

from __future__ import annotations

import math
import re
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from MCP_Server import live_ui_state
from MCP_Server.live_export import SIXTEENTHS_PER_BEAT, fields_to_beats

EDIT_MENU = "Edit"
CREATE_MENU = "Create"
SELECT_LOOP_ITEM = "Select Loop"

DEFAULT_SIGNATURE = (4, 4)
# Beats are compared to a thousandth of a sixteenth: Live reports floats.
TOLERANCE = 1e-6
ALL_TRACKS = -1
MAX_LOOP_STEPS = 40
NOT_REPORTED = ["tempo automation", "track automation"]

DEFAULT_TIMEOUT = 5.0
DEFAULT_INTERVAL = 0.25
SETTLE_PASSES = 2

# Live says "Cannot set the Loop behind the song length" for a length and "Loopstart behind the
# Songlength" for a start.
_BEHIND_SONG = re.compile(r"behind the song\s*length", re.IGNORECASE)
_TIMELINE = re.compile(r"^Timeline, (\d+(?:\.\d+){0,2})(?: to (\d+(?:\.\d+){0,2}))?(?:,|$)")


class TimeEditError(Exception):
    """A step failed or could not be proven; the message is reported verbatim."""


@dataclass(frozen=True)
class EditSpec:
    """One time-edit command: the tool's name and the menu item that runs it."""

    tool: str
    menu: str
    item: str
    verb: str


INSERT = EditSpec("insert_time", CREATE_MENU, "Insert Silence", "inserted")
DELETE = EditSpec("delete_time", EDIT_MENU, "Delete Time", "deleted")
CUT = EditSpec("cut_time", EDIT_MENU, "Cut Time", "cut")
PASTE = EditSpec("paste_time", EDIT_MENU, "Paste Time", "pasted")
DUPLICATE = EditSpec("duplicate_time", EDIT_MENU, "Duplicate Time", "duplicated")


@dataclass
class _Clock:
    sleep: Callable[[float], None] = time.sleep
    monotonic: Callable[[], float] = time.monotonic


# ── arguments ────────────────────────────────────────────────────


def _number(value: Any, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} must be a number of beats (got {value!r})")
    number = float(value)
    if not math.isfinite(number):
        raise ValueError(f"{name} must be a finite number of beats (got {value!r})")
    return number


def _on_grid(value: float, name: str) -> float:
    scaled = value * SIXTEENTHS_PER_BEAT
    if abs(scaled - round(scaled)) > TOLERANCE:
        raise ValueError(
            f"{name} {value:g} is not a whole number of sixteenth notes; Live shows the "
            "selection to a sixteenth, so only a multiple of 0.25 beats can be read back"
        )
    return value


def validate_position(beat: Any, name: str = "beat") -> float:
    """A position in beats from the song start: finite, not negative, on the sixteenth grid."""
    number = _number(beat, name)
    if number < 0:
        raise ValueError(f"{name} must be >= 0 (got {number:g})")
    return _on_grid(number, name)


def validate_length(length: Any, name: str = "length_beats") -> float:
    """A length in beats: finite, above zero, on the sixteenth grid."""
    number = _number(length, name)
    if number <= 0:
        raise ValueError(f"{name} must be > 0 (got {number:g})")
    return _on_grid(number, name)


# ── reading Live ─────────────────────────────────────────────────


def _default_live() -> Any:
    from MCP_Server import connection

    return connection.get_ableton_connection()


def read_arrangement(live: Any) -> dict[str, Any]:
    """Clips, locators, loop, playhead and time signature as Live reports them now."""
    info = live.send_command("get_arrangement_info", {"track_index": ALL_TRACKS})
    cues = live.send_command("get_cue_points")
    transport = info.get("transport") or {}
    clips = []
    for track in info.get("tracks") or []:
        for clip in track.get("arrangement_clips") or []:
            clips.append(
                {
                    "track_index": int(track["index"]),
                    "track": track.get("name", ""),
                    "name": clip.get("name", ""),
                    "start": float(clip["start_time"]),
                    "end": float(clip["end_time"]),
                }
            )
    clips.sort(key=lambda c: (c["track_index"], c["start"], c["end"], c["name"]))
    locators = sorted(
        (
            {"name": cue.get("name", ""), "start": float(cue["time"]), "end": float(cue["time"])}
            for cue in cues.get("cue_points") or []
        ),
        key=lambda c: (c["start"], c["name"]),
    )
    return {
        "clips": clips,
        "locators": locators,
        "loop": {
            "enabled": bool(transport.get("loop_enabled")),
            "start": float(transport.get("loop_start", 0.0)),
            "length": float(transport.get("loop_length", 0.0)),
        },
        "playhead": float(transport.get("current_time", 0.0)),
        "song_length": float(transport.get("song_length", 0.0)),
        "playing": bool(transport.get("is_playing")),
        "signature": (
            int(transport.get("signature_numerator") or DEFAULT_SIGNATURE[0]),
            int(transport.get("signature_denominator") or DEFAULT_SIGNATURE[1]),
        ),
    }


def _items_key(read: dict[str, Any]) -> tuple:
    return (
        tuple((c["track_index"], c["name"], c["start"], c["end"]) for c in read["clips"]),
        tuple((c["name"], c["start"]) for c in read["locators"]),
    )


def parse_timeline(text: str, signature: tuple[int, int] = DEFAULT_SIGNATURE) -> dict[str, Any]:
    """The cursor or time selection in the Arrangement Editor's title, in beats.

    Live titles the element "Timeline, 5.2, selected on ..." for an insert
    marker and "Timeline, 5.2 to 6.1, selected on ..." for a selection; a
    bar.beat.sixteenth position drops trailing ".1" parts ("5" is 5.1.1).
    """
    match = _TIMELINE.match(text or "")
    if not match:
        raise TimeEditError(f"the Arrangement's title is not one this tool can read: {text!r}")

    def beats(position: str) -> float:
        parts = [int(p) for p in position.split(".")]
        parts += [1] * (3 - len(parts))
        return fields_to_beats(parts, signature, one_based=True)

    start, end = match.group(1), match.group(2)
    if end is None:
        return {"selection": None, "cursor": beats(start), "text": text}
    return {
        "selection": {"start": beats(start), "end": beats(end)},
        "cursor": beats(start),
        "text": text,
    }


def _same(a: float, b: float) -> bool:
    return abs(a - b) <= TOLERANCE


def _loop_matches(read: dict[str, Any], start: float, length: float) -> bool:
    return _same(read["loop"]["start"], start) and _same(read["loop"]["length"], length)


# ── what moved ───────────────────────────────────────────────────


def _span(item: dict[str, Any]) -> dict[str, float]:
    return {"start": item["start"], "end": item["end"]}


def _item(item: dict[str, Any]) -> dict[str, Any]:
    out = {"name": item["name"], **_span(item)}
    if "track" in item:
        out = {"track": item["track"], **out}
    return out


def diff_items(before: list[dict], after: list[dict]) -> dict[str, Any]:
    """Pair items before and after and say which moved, changed, vanished or appeared.

    Live gives no id for a clip or a locator, so an item is paired with the
    one on the same track with the same name and length that is nearest to
    where it was; items left over are paired by name alone ("changed": the
    edit cut or resized them) and the rest are "removed" or "added". When more
    than one item on the track has that name and length the pairing is a guess
    and a moved item says ``ambiguous``: trust the full before and after lists,
    which are always reported too.
    """
    moved, changed, removed, added, pairs = [], [], [], [], []
    unchanged = 0
    tracks = sorted({c.get("track_index", 0) for c in before + after})
    for track in tracks:
        mine = [c for c in before if c.get("track_index", 0) == track]
        theirs = [c for c in after if c.get("track_index", 0) == track]
        free = list(theirs)
        leftover = []
        for item in mine:
            length = item["end"] - item["start"]
            same = [
                c
                for c in free
                if c["name"] == item["name"] and _same(c["end"] - c["start"], length)
            ]
            if not same:
                leftover.append(item)
                continue
            best = min(same, key=lambda c: abs(c["start"] - item["start"]))
            free.remove(best)
            delta = best["start"] - item["start"]
            ambiguous = any(
                sum(
                    1
                    for c in items
                    if c["name"] == item["name"] and _same(c["end"] - c["start"], length)
                )
                > 1
                for items in (mine, theirs)
            )
            pairs.append((item, best, ambiguous))
            if _same(delta, 0.0):
                unchanged += 1
            else:
                note = {"ambiguous": True} if ambiguous else {}
                moved.append({**_pair(item, best), "delta": delta, **note})
        for item in leftover:
            named = [c for c in free if c["name"] == item["name"]]
            if not named:
                removed.append(_item(item))
                continue
            best = min(named, key=lambda c: abs(c["start"] - item["start"]))
            free.remove(best)
            changed.append(_pair(item, best))
        added.extend(_item(c) for c in free)
    return {
        "moved": moved,
        "unchanged": unchanged,
        "changed": changed,
        "removed": removed,
        "added": added,
        "_pairs": pairs,
    }


def _pair(before: dict[str, Any], after: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {"name": before["name"], "from": _span(before), "to": _span(after)}
    if "track" in before:
        out = {"track": before["track"], **out}
    return out


def _public(diff: dict[str, Any], before: list[dict], after: list[dict]) -> dict[str, Any]:
    out = {key: value for key, value in diff.items() if not key.startswith("_")}
    out["before"] = [_item(c) for c in before]
    out["after"] = [_item(c) for c in after]
    return out


def _expected_delta(spec: EditSpec, start: float, length: float) -> Callable[[dict], float | None]:
    """What Live was seen to do to an item that lies wholly on one side of the edit."""
    end = start + length

    def delta(item: dict[str, Any]) -> float | None:
        if item["end"] <= item["start"] + TOLERANCE and _same(item["start"], start):
            return None  # a locator exactly at the edit point: Live decides which side it is on
        if item["end"] <= start + TOLERANCE:
            return 0.0
        if spec is INSERT or spec is PASTE:
            return length if item["start"] >= start - TOLERANCE else None
        if item["start"] >= end - TOLERANCE:
            return length if spec is DUPLICATE else -length
        return None

    return delta


def unexpected_moves(
    spec: EditSpec, start: float, length: float, diffs: dict[str, dict[str, Any]]
) -> list[str]:
    """Items on one side of the edit that did not move the way Live's command should move them.

    A note for the reader, never a failure: the positions reported are what Live says.
    """
    rule = _expected_delta(spec, start, length)
    notes = []
    for kind, diff in diffs.items():
        for before, after, ambiguous in diff["_pairs"]:
            if ambiguous:
                continue
            want = rule(before)
            got = after["start"] - before["start"]
            if want is not None and not _same(got, want):
                label = f"{before.get('track', kind)} / {before['name']}"
                notes.append(
                    f"{kind[:-1]} {label} at {before['start']:g} was expected to move "
                    f"{want:+g} beats but moved {got:+g}"
                )
    return notes


# ── the edit ─────────────────────────────────────────────────────


class _Edit:
    def __init__(
        self,
        spec: EditSpec,
        start: float,
        length: float | None,
        driver: Any,
        live: Any,
        armed_reader: Callable[[], list[dict[str, Any]]] | None,
        clock: _Clock,
        timeout: float,
        interval: float,
    ):
        self.spec = spec
        self.start = start
        self.length = length
        self.driver = driver
        self.live = live
        self.armed_reader = armed_reader
        self.clock = clock
        self.timeout = timeout
        self.interval = interval
        self.result: dict[str, Any] = {
            "ok": False,
            "tool": spec.tool,
            "arrangement_changed": False,
            "steps": [],
            "warnings": [],
        }
        self.before: dict[str, Any] | None = None
        self.after: dict[str, Any] | None = None
        self.transport_before: dict[str, Any] = {}
        self.loop_moved = False
        self.clicked = False
        self.pasted_length: float | None = None

    # -- helpers

    def _step(self, what: str, **detail: Any) -> None:
        self.result["steps"].append({"step": what, **detail})

    def _wait_until(self, predicate: Callable[[], Any]) -> Any:
        deadline = self.clock.monotonic() + self.timeout
        while True:
            value = predicate()
            if value:
                return value
            if self.clock.monotonic() >= deadline:
                return value
            self.clock.sleep(self.interval)

    def _call(self, op: str, **params: Any) -> dict[str, Any]:
        reply = self.driver.call(op, **params)
        if not reply.get("ok", True):
            raise TimeEditError(f"{op}: {reply.get('error') or 'failed'}")
        return reply

    def _editor(self) -> dict[str, Any]:
        reply = self._call("arrangement_editor")
        return parse_timeline(reply.get("name") or reply.get("value") or "", self.signature)

    @property
    def signature(self) -> tuple[int, int]:
        return (self.before or {}).get("signature", DEFAULT_SIGNATURE)

    def _view_is_arrangement(self) -> bool:
        state = live_ui_state.read_ui_state(self.driver, self.armed_reader)
        return state.get("focus", {}).get("view") == "arrangement"

    def _focus_arrangement(self) -> None:
        if self._view_is_arrangement():
            return
        self._menu(live_ui_state.NAVIGATE_MENU, live_ui_state.ARRANGEMENT_VIEW_MENU_ITEM)
        if not self._view_is_arrangement():
            raise TimeEditError(
                "the Arrangement does not have keyboard focus, so Live's time commands would "
                "not act on it; nothing was clicked in the arrangement"
            )

    def _menu(self, menu: str, item: str) -> dict[str, Any]:
        """Click a menu item found by name, refusing if it is missing or disabled."""
        found = self._call("menu_item", menu=menu, item=item)
        if not found.get("found"):
            raise TimeEditError(f"Live has no '{menu} > {item}' menu item; nothing was clicked")
        name = found.get("name") or item
        if not found.get("enabled"):
            raise TimeEditError(
                f"'{menu} > {name}' is disabled in Live right now (Live enables its time "
                "commands only while the Arrangement has focus and, for most, a time selection "
                "or something to paste); nothing was clicked"
            )
        clicked = self.driver.call("menu", path=[menu, name])
        self._step("menu", path=[menu, name], clicked=clicked.get("clicked"))
        if not clicked.get("ok", False):
            raise TimeEditError(f"{menu} > {name}: {clicked.get('error') or 'failed'}")
        return found

    # -- steps

    def preflight(self) -> bool:
        try:
            state = live_ui_state.require_safe_to_drive(self.driver, self.armed_reader)
        except live_ui_state.UnsafeUIState as e:
            self.result["error"] = (
                "Live's UI is not safe to drive, so nothing was clicked: " + "; ".join(e.reasons)
            )
            self.result["unsafe_reasons"] = e.reasons
            return False
        self.transport_before = live_ui_state.transport_snapshot(state)
        self.result["transport"] = {"before": self.transport_before}
        try:
            self.before = read_arrangement(self.live)
        except Exception as e:
            self.result["error"] = (
                f"could not read the arrangement from Live's Remote Script, so nothing was "
                f"clicked: {e}"
            )
            return False
        if self.before["playing"]:
            self.result["error"] = "Live is playing; stop playback first. Nothing was clicked"
            return False
        return True

    def _set_loop(self, enabled: bool, start: float, length: float) -> dict[str, Any]:
        self.live.send_command(
            "set_arrangement_loop", {"enabled": enabled, "start": start, "length": length}
        )
        read = self._wait_until(
            lambda: (lambda r: r if _loop_matches(r, start, length) else None)(
                read_arrangement(self.live)
            )
        )
        return read or read_arrangement(self.live)

    def _step_loop_to(self, enabled: bool, start: float, length: float) -> dict[str, Any]:
        """Set the loop, growing it in steps when Live will not set it in one.

        Live refuses a loop that ends behind the song length, and the song
        length follows the loop's end down to the end of the last content (plus
        a fixed margin) when the loop is moved in. A loop that ran past the
        content cannot then be set back in one command, but each command may
        end the loop as far out as the song length now reaches, and that grows
        the song length again: so the loop is walked back out, one reach at a
        time, until it is the loop it was.
        """
        try:
            return self._set_loop(enabled, start, length)
        except Exception as e:
            if not _BEHIND_SONG.search(str(e)):
                raise
        for _ in range(MAX_LOOP_STEPS):
            read = read_arrangement(self.live)
            if _loop_matches(read, start, length):
                break
            cap = read["song_length"]
            first = min(start, cap - 1)
            step = min(length, cap - first)
            self._step("loop step", start=first, length=step, song_length=cap)
            try:
                self.live.send_command(
                    "set_arrangement_loop", {"enabled": enabled, "start": first, "length": step}
                )
            except Exception as e:
                raise TimeEditError(f"Live would not walk the loop back out: {e}") from e
            self.clock.sleep(self.interval)
        else:
            raise TimeEditError(
                f"the loop could not be walked back to start {start:g}, length {length:g} "
                f"in {MAX_LOOP_STEPS} steps"
            )
        return self._set_loop(enabled, start, length)

    def select_range(self) -> None:
        start, length = self.start, self.length
        assert self.before is not None and length is not None
        end = start + length
        was = self.before["loop"]
        self.loop_moved = True
        try:
            read = self._set_loop(was["enabled"], start, length)
        except Exception as e:
            raise TimeEditError(
                f"Live would not set the loop to the range start {start:g}, length {length:g} "
                f"({e}), so the range cannot be set; the arrangement was not changed"
            ) from e
        self._step("set loop", start=start, length=length, read_back=read["loop"])
        if not _loop_matches(read, start, length):
            raise TimeEditError(
                f"Live reports the loop as start {read['loop']['start']:g}, length "
                f"{read['loop']['length']:g}, not the start {start:g}, length {length:g} asked "
                "for (Live may limit how short or long a loop can be), so the range cannot be "
                "set; the arrangement was not changed"
            )
        self._focus_arrangement()
        self._menu(EDIT_MENU, SELECT_LOOP_ITEM)
        seen = self._wait_until(self._selection_or_none)
        if not seen:
            raise TimeEditError(
                "Live shows no time selection after Edit > Select Loop, so the range cannot be "
                "read back; nothing was edited"
            )
        selection = seen["selection"]
        self.result["range"] = {
            "requested": {"start": start, "end": end, "length": length},
            "loop_read_back": read["loop"],
            "selection_read_back": {**selection, "title": seen["text"]},
        }
        if not (_same(selection["start"], start) and _same(selection["end"], end)):
            raise TimeEditError(
                f"the selection Live shows runs from beat {selection['start']:g} to "
                f"{selection['end']:g}, not the beat {start:g} to {end:g} asked for; "
                "nothing was edited"
            )

    def _selection_or_none(self) -> dict[str, Any] | None:
        seen = self._editor()
        return seen if seen["selection"] else None

    def place_marker(self) -> None:
        beat = self.start
        assert self.before is not None
        self.live.send_command("set_song_time", {"time": beat})
        read = self._wait_until(
            lambda: (lambda r: r if _same(r["playhead"], beat) else None)(
                read_arrangement(self.live)
            )
        )
        if not read:
            raise TimeEditError(
                f"Live's playhead did not move to beat {beat:g}, so the insert marker cannot "
                "be placed there; nothing was pasted"
            )
        self._focus_arrangement()
        self._menu(live_ui_state.PLAYBACK_MENU, live_ui_state.MOVE_MARKER_MENU_ITEM)
        seen = self._wait_until(
            lambda: (lambda s: s if _same(s["cursor"], beat) else None)(self._editor())
        )
        if not seen:
            raise TimeEditError(
                f"Live's insert marker is not at beat {beat:g} after moving it to the playhead "
                "(the Arrangement title reads "
                f"{self._editor()['text']!r}); nothing was pasted"
            )
        if seen["selection"]:
            raise TimeEditError(
                "a time selection is still showing instead of the insert marker; nothing was pasted"
            )
        self.result["range"] = {
            "requested": {"beat": beat},
            "insert_marker_read_back": {"beat": seen["cursor"], "title": seen["text"]},
        }

    def click(self) -> None:
        spec = self.spec
        found = self._menu(spec.menu, spec.item)
        self.clicked = True
        self.result["menu"] = {
            "item": f"{spec.menu} > {found.get('name') or spec.item}",
            "enabled_before_click": True,
            "clicked": True,
        }

    def settle(self) -> dict[str, Any]:
        """Read the arrangement until two reads in a row agree."""
        last = None
        stable = 0
        deadline = self.clock.monotonic() + self.timeout
        while True:
            self.clock.sleep(self.interval)
            read = read_arrangement(self.live)
            key = _items_key(read) + (read["loop"]["start"], read["loop"]["length"])
            stable = stable + 1 if key == last else 0
            last = key
            if stable >= SETTLE_PASSES - 1 or self.clock.monotonic() >= deadline:
                return read

    def after_edit(self) -> None:
        assert self.before is not None
        self.after = self.settle()
        try:
            seen = self._editor()
        except Exception:
            seen = None
        if seen is not None and self.spec is PASTE and seen["selection"]:
            self.pasted_length = seen["selection"]["end"] - seen["selection"]["start"]
            self.result["pasted"] = {
                "from": seen["selection"]["start"],
                "to": seen["selection"]["end"],
                "length": self.pasted_length,
                "title": seen["text"],
            }
        self.result["selection_after_edit"] = (
            None if seen is None else (seen["selection"] or {"cursor": seen["cursor"]})
        )

    # -- putting things back

    def restore(self) -> dict[str, Any]:
        """Loop and playhead back as they were; every failure is recorded, none raised."""
        assert self.before is not None
        back: dict[str, Any] = {}
        was = self.before["loop"]
        if self.loop_moved:
            try:
                read = self._step_loop_to(was["enabled"], was["start"], was["length"])
                same = read["loop"]["enabled"] == was["enabled"] and _loop_matches(
                    read, was["start"], was["length"]
                )
                back["loop_restored"] = same
                back["loop_read_back"] = read["loop"]
                if not same:
                    back["loop_problem"] = (
                        f"the loop is now {_loop_text(read['loop'])} but was {_loop_text(was)}"
                    )
            except Exception as e:
                back["loop_restored"] = False
                back["loop_problem"] = f"could not put the loop back: {e}"
        want = self.before["playhead"]
        try:
            now = read_arrangement(self.live)
            if not _same(now["playhead"], want):
                self.live.send_command("set_song_time", {"time": want})
                now = self._wait_until(
                    lambda: (lambda r: r if _same(r["playhead"], want) else None)(
                        read_arrangement(self.live)
                    )
                ) or read_arrangement(self.live)
            back["playhead_read_back"] = now["playhead"]
            back["playhead_restored"] = _same(now["playhead"], want)
        except Exception as e:
            back["playhead_restored"] = False
            back["playhead_problem"] = f"could not put the playhead back: {e}"
        return back

    def finish(self) -> dict[str, Any]:
        return live_ui_state.finish_ui_tool(self.driver, self.transport_before, self.armed_reader)

    # -- running

    def run(self) -> dict[str, Any]:
        result = self.result
        if not self.preflight():
            result["nothing_was_changed"] = "Live was not touched"
            return result
        failure: str | None = None
        try:
            if self.spec is PASTE:
                self.place_marker()
            else:
                self.select_range()
            self.click()
            self.after_edit()
        except Exception as e:
            failure = str(e)
        back = self.restore()
        cleanup = self.finish()
        return self._report(failure, back, cleanup)

    # -- the reply

    def _report(self, failure: str | None, back: dict[str, Any], cleanup: dict[str, Any]) -> dict:
        result = self.result
        before = self.before
        assert before is not None
        problems: list[str] = [failure] if failure else []
        final: dict[str, Any] | None = None
        try:
            final = read_arrangement(self.live)
        except Exception as e:
            result["warnings"].append(f"could not read the arrangement at the end: {e}")
        # The latest read Live gave: positions are reported from it, never from the request.
        latest = final if final is not None else self.after

        self._report_loop_and_playhead(back, problems, latest)
        self._report_cleanup(cleanup, problems)
        if self.clicked:
            if latest is None:
                result["arrangement_changed"] = "unknown"
                problems.append(
                    "the menu item was clicked, so the arrangement may have been changed, but "
                    "it could not be read afterwards"
                )
            else:
                result["arrangement_changed"] = _items_key(latest) != _items_key(before)
                self._report_positions(latest, final)
        result["not_reported"] = NOT_REPORTED

        result["ok"] = not problems and self.clicked
        if problems:
            self._report_failure(problems, final, cleanup)
        return result

    def _report_loop_and_playhead(
        self, back: dict[str, Any], problems: list[str], latest: dict[str, Any] | None
    ) -> None:
        result, before = self.result, self.before
        assert before is not None
        if self.loop_moved:
            result["loop"] = {
                "before": before["loop"],
                "after_edit": None if self.after is None else self.after["loop"],
                "restored": back.get("loop_read_back"),
                "restored_exactly": bool(back.get("loop_restored")),
            }
            if not back.get("loop_restored"):
                problems.append(back.get("loop_problem") or "the loop was not put back")
        elif latest is not None:
            # paste_time leaves the loop alone: whatever Live did to a brace around the paste is seen here
            result["loop"] = {"before": before["loop"], "end": latest["loop"]}
        result["playhead"] = {
            "before": before["playhead"],
            "after_edit": None if self.after is None else self.after["playhead"],
            "restored": back.get("playhead_read_back"),
            "restored_exactly": bool(back.get("playhead_restored")),
        }
        if not back.get("playhead_restored"):
            problems.append(back.get("playhead_problem") or "the playhead was not put back")

    def _report_cleanup(self, cleanup: dict[str, Any], problems: list[str]) -> None:
        result = self.result
        result["selection"] = {
            "cleared": bool(cleanup.get("selection_cleared")),
            "after_edit": result.pop("selection_after_edit", None),
        }
        if not cleanup.get("selection_cleared"):
            problems.append(cleanup.get("error") or "the time selection could not be cleared")
        changes = cleanup.get("transport_changed") or []
        result["transport"]["unchanged"] = bool(cleanup.get("transport_unchanged"))
        result["transport"]["changes"] = changes
        if cleanup.get("stopped_playback"):
            result["warnings"].append("playback started during clean-up; it was stopped")
        if cleanup.get("transport_unchanged") is False:
            problems.append("the transport changed: " + "; ".join(changes))
        elif cleanup.get("transport_unchanged") is None and cleanup.get("error"):
            problems.append(cleanup["error"])

    def _report_positions(self, latest: dict[str, Any], final: dict[str, Any] | None) -> None:
        result, before = self.result, self.before
        assert before is not None
        diffs = {
            "clips": diff_items(before["clips"], latest["clips"]),
            "locators": diff_items(before["locators"], latest["locators"]),
        }
        result["clips"] = _public(diffs["clips"], before["clips"], latest["clips"])
        result["locators"] = _public(diffs["locators"], before["locators"], latest["locators"])
        length = self.length if self.length is not None else self.pasted_length
        if length is not None:
            result["unexpected"] = unexpected_moves(self.spec, self.start, length, diffs)
        result["song_length"] = {
            "before": before["song_length"],
            "after_edit": None if self.after is None else self.after["song_length"],
            "end": latest["song_length"],
        }
        if (
            final is not None
            and self.after is not None
            and _items_key(final) != _items_key(self.after)
        ):
            result["warnings"].append(
                "clips or locators changed again while Live was being cleaned up; the lists "
                "above are the last read"
            )

    def _report_failure(
        self, problems: list[str], final: dict[str, Any] | None, cleanup: dict[str, Any]
    ) -> None:
        result, spec = self.result, self.spec
        message = "; ".join(dict.fromkeys(problems))
        if self.clicked and result["arrangement_changed"] is True:
            message = (
                f"The edit was applied to the arrangement ({spec.menu} > {spec.item} was "
                f"clicked) but a later step failed: {message}"
            )
        result["error"] = message
        result["state_left"] = self._state_left(final, cleanup)
        if not self.clicked:
            result["nothing_was_changed"] = (
                "the arrangement was not edited (the menu item was never clicked)"
            )

    def _state_left(self, final: dict[str, Any] | None, cleanup: dict[str, Any]) -> str:
        if final is not None:
            parts = [f"loop {_loop_text(final['loop'])}", f"playhead at beat {final['playhead']:g}"]
        else:
            parts = ["loop and playhead unknown"]
        parts.append(
            "no time selection"
            if cleanup.get("selection_cleared")
            else "a time selection may still be showing"
        )
        changes = cleanup.get("transport_changed") or []
        if cleanup.get("transport_unchanged"):
            parts.append("transport as before")
        elif changes:
            parts.append("transport changed: " + "; ".join(changes))
        else:
            parts.append("transport unknown")
        edited = self.result["arrangement_changed"]
        parts.append(
            "the arrangement is edited"
            if edited is True
            else "the arrangement is unchanged"
            if edited is False
            else "whether the arrangement was edited is unknown"
        )
        return "; ".join(parts)


def _loop_text(loop: dict[str, Any]) -> str:
    state = "on" if loop["enabled"] else "off"
    return f"{state}, start {loop['start']:g}, length {loop['length']:g}"


# ── the five edits ───────────────────────────────────────────────


def _run(
    spec: EditSpec,
    start: float,
    length: float | None,
    driver: Any,
    live: Any,
    armed_reader: Callable[[], list[dict[str, Any]]] | None,
    sleep: Callable[[float], None],
    monotonic: Callable[[], float],
    timeout: float,
    interval: float,
) -> dict[str, Any]:
    driver = driver or live_ui_state._default_driver()
    live = live or _default_live()
    edit = _Edit(
        spec,
        start,
        length,
        driver,
        live,
        armed_reader,
        _Clock(sleep, monotonic),
        timeout,
        interval,
    )
    return edit.run()


def _invalid(tool: str, error: Exception) -> dict[str, Any]:
    return {
        "ok": False,
        "tool": tool,
        "arrangement_changed": False,
        "error": str(error),
        "nothing_was_changed": "Live was not touched",
    }


def _range_edit(
    spec: EditSpec,
    start: Any,
    length: Any,
    names: tuple[str, str],
    **deps: Any,
) -> dict[str, Any]:
    try:
        first = validate_position(start, names[0])
        second = validate_length(length, names[1])
    except ValueError as e:
        return _invalid(spec.tool, e)
    result = _run(spec, first, second, **_deps(deps))
    result["requested"] = {names[0]: first, names[1]: second}
    return result


def _deps(deps: dict[str, Any]) -> dict[str, Any]:
    return {
        "driver": deps.get("driver"),
        "live": deps.get("live"),
        "armed_reader": deps.get("armed_reader"),
        "sleep": deps.get("sleep", time.sleep),
        "monotonic": deps.get("monotonic", time.monotonic),
        "timeout": deps.get("timeout", DEFAULT_TIMEOUT),
        "interval": deps.get("interval", DEFAULT_INTERVAL),
    }


def insert_time(beat: Any, beats: Any, **deps: Any) -> dict[str, Any]:
    """Create > Insert Silence: ``beats`` of silence at ``beat`` in every track."""
    return _range_edit(INSERT, beat, beats, ("beat", "beats"), **deps)


def delete_time(start_beat: Any, length_beats: Any, **deps: Any) -> dict[str, Any]:
    """Edit > Delete Time: remove the range from every track and close the gap."""
    return _range_edit(DELETE, start_beat, length_beats, ("start_beat", "length_beats"), **deps)


def cut_time(start_beat: Any, length_beats: Any, **deps: Any) -> dict[str, Any]:
    """Edit > Cut Time: remove the range from every track into Live's clipboard."""
    return _range_edit(CUT, start_beat, length_beats, ("start_beat", "length_beats"), **deps)


def duplicate_time(start_beat: Any, length_beats: Any, **deps: Any) -> dict[str, Any]:
    """Edit > Duplicate Time: copy the range into the time right after it."""
    return _range_edit(DUPLICATE, start_beat, length_beats, ("start_beat", "length_beats"), **deps)


def paste_time(beat: Any, **deps: Any) -> dict[str, Any]:
    """Edit > Paste Time: paste what Live's clipboard holds at ``beat`` in every track."""
    try:
        position = validate_position(beat, "beat")
    except ValueError as e:
        return _invalid(PASTE.tool, e)
    result = _run(PASTE, position, None, **_deps(deps))
    result["requested"] = {"beat": position}
    return result
