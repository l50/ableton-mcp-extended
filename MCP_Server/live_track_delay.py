"""A track's Track Delay: read it, set it, and report the value Live shows.

Track Delay (the mixer's per-track timing offset in milliseconds) is set from
Live's UI. This module runs the same steps a person would, through the
accessibility driver of live_export.py, with the guard and the clean-up of
live_ui_state.py:

1. Refuse (nothing touched) unless the UI is safe to drive.
2. Address the track through the Remote Script (its number and name), so a
   wrong strip is never typed into.
3. Read the mixer's Track Delay field as Live shows it. The field may be
   hidden until the mixer's Track Delay section is shown, and it can show
   milliseconds or samples: the view is read first, and anything changed to
   reach the field (the mixer, the section, the unit) is put back and read
   back afterwards, on success and on failure.
4. Type the value into the field with keystrokes (never the pasteboard),
   commit it, and read the field back.

What a tool returns is the value Live shows after the write, never the value
asked for. When that differs from the request by more than the tolerance the
tool fails and says so.
"""

from __future__ import annotations

import math
import re
from collections.abc import Callable
from typing import Any

from MCP_Server import live_ui_state

MS = "ms"
SAMPLES = "samples"
UNITS = (MS, SAMPLES)

# The tolerance on the read-back, in milliseconds: how far the value Live shows may be from the
# value asked for before the write is called a failure. It covers Live rounding to what the field
# displays and is checked against what Live was seen to do (see the tool descriptions).
TOLERANCE_MS = 0.01
# The most Track Delay Live's field accepts, in milliseconds, either way.
MIN_MS = -100.0
MAX_MS = 100.0

_MINUS = "−‒–-"
_TEXT = re.compile(
    rf"^\s*(?P<sign>[+{_MINUS}])?\s*(?P<number>\d+(?:[.,]\d+)?|[.,]\d+)\s*(?P<unit>[A-Za-z]+)?\s*$"
)
_UNIT_WORDS = {
    "ms": MS,
    "msec": MS,
    "millisecond": MS,
    "milliseconds": MS,
    "smp": SAMPLES,
    "smps": SAMPLES,
    "sample": SAMPLES,
    "samples": SAMPLES,
}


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


def parse_field_text(text: Any) -> dict[str, Any]:
    """Read what Live's Track Delay field shows: {value, unit, text}.

    The unit must be in the text: a number with no unit is refused, never read as
    milliseconds, because samples and milliseconds are both numbers.
    """
    shown = "" if text is None else str(text)
    match = _TEXT.match(shown)
    if not match:
        raise TrackDelayError(f"Live's Track Delay field shows {shown!r}, which cannot be read")
    word = (match.group("unit") or "").lower()
    if not word:
        raise TrackDelayError(
            f"Live's Track Delay field shows {shown!r} with no unit, so it cannot be told "
            "whether that is milliseconds or samples"
        )
    unit = _UNIT_WORDS.get(word)
    if unit is None:
        raise TrackDelayError(f"Live's Track Delay field shows the unit {word!r}, which is unknown")
    value = float(match.group("number").replace(",", "."))
    if match.group("sign") and match.group("sign") in _MINUS:
        value = -value
    return {"value": value, "unit": unit, "text": shown.strip()}


def format_ms(ms: float) -> str:
    """The text typed into the field for a delay in milliseconds."""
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
    """The track a tool was asked for: {number (1-based), name, kind}, read from Live.

    A number is the 1-based track number (groups included); text is a track
    name (case-insensitive, exact). Returns and the master track have no
    Track Delay and are refused.
    """
    if isinstance(track, bool) or not isinstance(track, (int, str)):
        raise ValueError(f"track must be a 1-based number or a track name (got {track!r})")
    rows = live.send_command("list_tracks", {"include_returns": False, "include_master": False})
    tracks = [dict(row) for row in rows.get("tracks") or []]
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
    return {"number": int(row["index"]), "name": str(row.get("name", "")), "kind": row.get("kind")}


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
        self.result: dict[str, Any] = {
            "ok": False,
            "tool": tool,
            "track": {"number": track["number"], "name": track["name"]},
            "steps": self.steps,
            "warnings": self.warnings,
        }

    def call(self, op: str, **params: Any) -> dict[str, Any]:
        reply = self.driver.call(
            op, track_number=self.track["number"], track_name=self.track["name"], **params
        )
        self.steps.append({"op": op, **params})
        if not reply.get("ok", True):
            raise TrackDelayError(f"{op}: {reply.get('error') or 'failed'}")
        return reply

    def state(self) -> dict[str, Any]:
        return self.call("delay_state")


def _require_field(state: dict[str, Any]) -> None:
    """Refuse a state in which the track's strip or its Track Delay field cannot be found."""
    if not state.get("strip_found"):
        raise TrackDelayError(
            f"the mixer shows no strip for track '{state.get('strip_name') or ''}'"
        )
    if not state.get("field_found"):
        raise TrackDelayError("the mixer's Track Delay field was not found")


def _field(state: dict[str, Any]) -> dict[str, Any]:
    """The field in a state read, parsed; refuses a state in which no field can be read."""
    _require_field(state)
    return parse_field_text(state.get("text"))


def _view(state: dict[str, Any], unit: str | None) -> dict[str, Any]:
    return {
        "mixer": state.get("mixer_visible"),
        "section": state.get("section_shown"),
        "unit": unit,
    }


def _show_field(run: _Run) -> dict[str, Any]:
    """Make the field readable in milliseconds, remembering what was changed to do it."""
    state = run.state()
    run.view_before = _view(state, state.get("unit"))
    wanted: dict[str, Any] = {}
    if not state.get("mixer_visible"):
        wanted["mixer"] = True
    if not state.get("section_shown"):
        wanted["section"] = True
    if wanted:
        run.view_changed.update({key: run.view_before[key] for key in wanted})
        run.call("delay_view", **wanted)
        state = run.state()
    _require_field(state)
    unit = state.get("unit")
    if run.view_before.get("unit") is None:
        run.view_before["unit"] = unit  # the unit is only readable once the field is showing
    if unit not in UNITS:
        raise TrackDelayError(f"could not tell which unit the Track Delay field shows ({unit!r})")
    if unit != MS:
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
    once the section is hidden), then the section, then the mixer.
    """
    report: dict[str, Any] = {"before": run.view_before, "changed": sorted(run.view_changed)}
    problems: list[str] = []
    for key in ("unit", "section", "mixer"):
        if key not in run.view_changed:
            continue
        was = run.view_changed[key]
        try:
            run.call("delay_view", **{key: was})
            now = run.state().get(_VIEW_STATE_KEYS[key])
        except Exception as e:
            problems.append(f"{key} could not be put back: {e}")
            continue
        if now != was:
            problems.append(f"{key} is {now!r} after putting it back, was {was!r}")
    report["restored"] = not problems
    if problems:
        report["problems"] = problems
    return report


def _abandon_edit(run: _Run) -> None:
    """Close an edit field a failed step left open, and prove it is closed."""
    try:
        state = run.driver.call(
            "delay_state", track_number=run.track["number"], track_name=run.track["name"]
        )
        if state.get("editing"):
            run.driver.call("delay_abandon")
            run.steps.append({"op": "delay_abandon"})
            state = run.driver.call(
                "delay_state", track_number=run.track["number"], track_name=run.track["name"]
            )
        run.result["edit_field_open"] = bool(state.get("editing"))
        if state.get("editing"):
            run.warnings.append("an edit field is still open in Live")
    except Exception as e:
        run.result["edit_field_open"] = None
        run.warnings.append(f"could not check for an open edit field: {e}")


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


def _finish(run: _Run, transport_before: dict[str, Any]) -> None:
    """After every call: no edit field, view put back, no selection, transport as found."""
    _abandon_edit(run)
    _stop_playback_a_click_started(run, transport_before)
    run.result["view"] = _restore_view(run)
    outcome = live_ui_state.finish_ui_tool(run.driver, transport_before, run.armed_reader)
    run.result["selection_cleared"] = outcome.get("selection_cleared")
    run.result["transport_unchanged"] = outcome.get("transport_unchanged")
    if outcome.get("error"):
        run.warnings.append(outcome["error"])
    clean = (
        run.result["view"]["restored"]
        and run.result.get("edit_field_open") is False
        and outcome.get("selection_cleared") is True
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
    driver = driver or live_ui_state._default_driver()
    state = live_ui_state.require_safe_to_drive(driver, armed_reader)
    return _Run(tool, resolved, driver, armed_reader), live_ui_state.transport_snapshot(state)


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
        state = _show_field(run)
        shown = _field(state)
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
    ``tolerance_ms``, no edit field is left open and the view, the selection
    and the transport are as found.
    """
    requested = validate_ms(ms)
    run, transport = _prepare("set_track_delay", track, driver, live, armed_reader)
    run.result.update({"requested_ms": requested, "tolerance_ms": tolerance_ms})
    try:
        before = _field(_show_field(run))
        run.result["delay_before_ms"] = before["value"]
        run.call("delay_type", text=format_ms(requested))
        after = _field(run.state())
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
                f"{format_ms(requested)} ms: it differs from the request by more than "
                f"{tolerance_ms:g} ms. The delay was {before['value']:g} ms before"
            )
    except TrackDelayError as e:
        run.result["error"] = str(e)
    finally:
        _finish(run, transport)
    return run.result
