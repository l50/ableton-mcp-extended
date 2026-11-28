"""Arrangement (track) automation: write breakpoints and read them back, song tempo included.

What Live's script API can do (probed on Live 12.4.16): it has no handle on an
arrangement envelope. ``Clip.automation_envelope`` is the only way to an
``Envelope``, and that is a clip envelope; Track, Song, MixerDevice and
DeviceParameter have no accessor. It can read what an envelope plays: with the
transport stopped a parameter follows its automation when the playhead moves,
and ``str_for_value`` gives Live's own text for any value. So:

- Reading values at given beats is API only (the Remote Script's
  ``sample_automation`` moves the stopped playhead, reads the parameter and
  puts the playhead back). No UI is touched.
- Writing, clearing a range and listing breakpoints go through Live's own
  keyboard editing of automation (Live 12 manual, "Accessibility and Keyboard
  Navigation"): the lane is chosen with the control's context menu > Show
  Automation (for a device parameter, stepped from the track's volume lane
  with Shift+Option+Down); the insert marker is put on the beat with the
  playhead and
  Playback > Move Insert Marker To Playhead; Enter creates (or selects) the
  breakpoint at the insert marker, typing a digit opens its value field, the
  field's text is set through accessibility and Return commits it. Option +
  Right jumps to the next breakpoint (the playhead follows, so its exact time
  is read through the API) and Delete removes the selected breakpoint.

Every step is read back: the Arrangement Editor's accessibility title names
the selected lane ("selected on Automation lane Track Volume in Drums") and
the insert marker's position; the edit field is read before Return; what was
written is listed again and sampled through the API afterwards. The reply
reports breakpoints and values as Live gives them, never the request, and is
``ok`` only when they match the request within the tolerance and Live was put
back (Automation Mode, the Main track's fold, the playhead, no time
selection, the transport as it was). Nothing here saves the Set.

Values are in display units (dB, BPM, ...): the text is typed into Live's own
value field, so Live does the conversion, and the read-back goes through
Live's own text for the stored value. Live accepts -70 dB but not "-inf": a
request for silence ("-inf", or a dB value at or below -70) is typed as -70,
which Live stores as the fader's minimum and shows as "-inf dB".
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

# A breakpoint's value must read back within this many display units (dB,
# BPM, %, ...) of the request: Live shows dB to a thousandth and stores values
# as 32-bit floats, so 0.05 is well above rounding and well below anything
# audible or musically meaningful.
VALUE_TOLERANCE = 0.05
# A breakpoint's time must read back within this many beats of the request
# (the insert marker is placed from the playhead, an exact float).
TIME_TOLERANCE = 1e-4
# Live's lowest typed fader value. It stores it as the parameter's minimum,
# which it shows as "-inf dB".
SILENCE_DB = -70.0
SILENCE_WORDS = ("-inf", "-infinity", "silence", "silent")
MAX_POINTS = 64
MAX_SAMPLES = 256
SAMPLE_CHUNK = 32
MAX_LISTED = 256
MAX_PARAMETER_STEPS = 512
# A beat before the range start from which Option+Right lands on a breakpoint at the start.
LEAD_IN = 1.0 / 64.0
MAIN_ROW = "Main"
TEMPO_READ_NOTE = (
    "on a tempo slope Live reports the song tempo a little ahead of the playhead (measured: "
    "about an eighth of a beat), so on a slope these values run ahead of the envelope; for "
    "exact breakpoint values list them with start_beat and end_beat"
)
TEMPO_SAMPLE_NOTE = (
    "on a tempo slope Live reports the song tempo a little ahead of the playhead (measured: "
    "about an eighth of a beat), so the tempo samples are reported but the breakpoint values "
    "(Live's own labels) decide the match"
)
MAIN_LANE_TRACK = "Main Track"

ARRANGEMENT_EDITOR = "Arrangement Editor"
TEXT_FIELD = "AXTextField"
PLAYBACK_MENU = live_ui_state.PLAYBACK_MENU
MOVE_MARKER = live_ui_state.MOVE_MARKER_MENU_ITEM

DEFAULT_TIMEOUT = 4.0
DEFAULT_INTERVAL = 0.2

_TITLE = re.compile(
    r"^Timeline, (?:(Automation mode), )?(\d+(?:\.\d+){0,2})\+?(?: to (\d+(?:\.\d+){0,2})\+?)?"
    r"(?:, selected on (.*))?$"
)
_NUMBER = re.compile(r"^\s*([+-]?(?:\d+(?:\.\d*)?|\.\d+))\s*([a-zA-Z%°]*)")
_PAN = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*([LR])\s*$")
_INF = re.compile(r"^\s*[-−]\s*(?:inf|∞)", re.IGNORECASE)


class AutomationError(Exception):
    """A step failed or could not be proven; the message is reported verbatim."""


@dataclass
class _Clock:
    sleep: Callable[[float], None] = time.sleep
    monotonic: Callable[[], float] = time.monotonic


# ── arguments ────────────────────────────────────────────────────


def _finite(value: Any, what: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{what} must be a number (got {value!r})")
    number = float(value)
    if not math.isfinite(number):
        raise ValueError(f"{what} must be a finite number (got {value!r})")
    return number


def _beat(value: Any, what: str) -> float:
    number = _finite(value, what)
    if number < 0:
        raise ValueError(f"{what} must be >= 0 (got {number:g})")
    return number


@dataclass(frozen=True)
class Target:
    """What a (track, parameter) pair addresses, for the Remote Script and for the UI."""

    remote: dict[str, Any]
    scope: str  # "song", "mixer" or "device"
    kind: str  # "tempo", "volume", "panning", "send" or "device"
    control: str | None  # the accessibility description of the control, when fixed

    @property
    def is_song(self) -> bool:
        return self.scope == "song"


def resolve_target(track: Any, parameter: Any) -> Target:
    """Turn the tool's track and parameter into a Remote Script target.

    track: a track number (1-based, as Live numbers them), a track name, or
    "song" for the song tempo.
    parameter: "tempo" (with track "song"), "volume", "panning", "send A"
    (a letter, or a 1-based number), or "<device>/<parameter>" where device
    is a device name or 1-based number on the track.
    """
    if not isinstance(parameter, str) or not parameter.strip():
        raise ValueError("parameter must be a name such as 'volume' or 'tempo'")
    name = parameter.strip()
    lowered = name.lower()
    if isinstance(track, str) and track.strip().lower() == "song":
        if lowered != "tempo":
            raise ValueError("with track 'song' the only parameter is 'tempo'")
        return Target({"song_tempo": True}, "song", "tempo", "Tempo")
    if lowered == "tempo":
        raise ValueError("the song tempo is addressed as track='song', parameter='tempo'")
    if isinstance(track, bool) or not isinstance(track, (int, str)):
        raise ValueError("track must be a track number (1-based), a track name, or 'song'")
    if isinstance(track, int):
        if track < 1:
            raise ValueError(f"track number must be >= 1 (got {track})")
        selector: dict[str, Any] = {"track_index": track - 1}
    else:
        if not track.strip():
            raise ValueError("track name is empty")
        selector = {"track_name": track.strip()}
    if lowered == "volume":
        return Target({**selector, "mixer": "volume"}, "mixer", "volume", "Track Volume")
    if lowered in ("pan", "panning"):
        return Target({**selector, "mixer": "panning"}, "mixer", "panning", "Track Pan")
    send = re.fullmatch(r"send\s+([a-l]|\d+)", lowered)
    if send:
        key = send.group(1)
        index = ord(key) - ord("a") if key.isalpha() else int(key) - 1
        if index < 0:
            raise ValueError(f"send number must be >= 1 (got {key})")
        return Target({**selector, "mixer": "send", "send_index": index}, "mixer", "send", None)
    if "/" in name:
        device, _, param = name.partition("/")
        device, param = device.strip(), param.strip()
        if not device or not param:
            raise ValueError("a device parameter is written '<device>/<parameter>'")
        remote = {**selector, "parameter_name": param}
        if device.isdigit():
            if int(device) < 1:
                raise ValueError(f"device number must be >= 1 (got {device})")
            remote["device_index"] = int(device) - 1
        else:
            remote["device_name"] = device
        # The lane is reached from the track's volume lane by stepping through its parameters.
        return Target(remote, "device", "device", "Track Volume")
    raise ValueError(
        f"unknown parameter {parameter!r}: use 'volume', 'panning', 'send A', "
        "'<device>/<parameter>', or 'tempo' with track 'song'"
    )


def _is_silence_word(value: Any) -> bool:
    return isinstance(value, str) and value.strip().lower() in SILENCE_WORDS


def validate_points(points: Any) -> list[tuple[float, Any]]:
    """Points as (beat, value) pairs, sorted by beat, beats unique.

    A value is a number in display units, or "-inf" for silence.
    """
    if not isinstance(points, (list, tuple)) or not points:
        raise ValueError("points must be a non-empty list of [beat, value] pairs")
    if len(points) > MAX_POINTS:
        raise ValueError(f"at most {MAX_POINTS} points can be written at once")
    out: list[tuple[float, Any]] = []
    for i, point in enumerate(points):
        if isinstance(point, dict):
            pair = (point.get("beat"), point.get("value"))
        elif isinstance(point, (list, tuple)) and len(point) == 2:
            pair = (point[0], point[1])
        else:
            raise ValueError(f"point {i + 1} must be [beat, value] (got {point!r})")
        beat = _beat(pair[0], f"point {i + 1} beat")
        value = "-inf" if _is_silence_word(pair[1]) else _finite(pair[1], f"point {i + 1} value")
        out.append((beat, value))
    out.sort(key=lambda p: p[0])
    for a, b in zip(out, out[1:], strict=False):
        if abs(a[0] - b[0]) <= TIME_TOLERANCE:
            raise ValueError(
                f"two points are at beat {a[0]:g}; Live keeps one breakpoint per position "
                "written this way, so give each point its own beat"
            )
    return out


def validate_range(clear_range: Any) -> tuple[float, float] | None:
    if clear_range is None:
        return None
    if isinstance(clear_range, dict):
        clear_range = (clear_range.get("start"), clear_range.get("end"))
    if not isinstance(clear_range, (list, tuple)) or len(clear_range) != 2:
        raise ValueError("clear_range must be [start_beat, end_beat]")
    start = _beat(clear_range[0], "clear_range start")
    end = _beat(clear_range[1], "clear_range end")
    if end <= start:
        raise ValueError(f"clear_range end ({end:g}) must be after its start ({start:g})")
    return start, end


# ── display units ────────────────────────────────────────────────


def parse_display(text: Any) -> float | None:
    """A number from Live's text for a value: "-6.0 dB" -6, "-inf dB" -inf, "120.00" 120,
    "25L" -25, "C" 0, "1.20 kHz" 1200. None when the text has no number."""
    if text is None:
        return None
    s = str(text).strip()
    if _INF.match(s):
        return -math.inf
    if s.upper() == "C":
        return 0.0
    pan = _PAN.match(s)
    if pan:
        amount = float(pan.group(1))
        return -amount if pan.group(2) == "L" else amount
    m = _NUMBER.match(s.replace("−", "-"))
    if not m:
        return None
    number = float(m.group(1))
    if m.group(2).lower().startswith("k"):
        number *= 1000.0
    return number


def value_text(value: Any) -> str:
    """The text typed into Live's value field for a requested value."""
    if value == "-inf":
        return f"{SILENCE_DB:g}"
    text = f"{float(value):.6f}".rstrip("0").rstrip(".")
    return "0" if text in ("-0", "") else text


@dataclass
class Scale:
    """A parameter's range as Live shows it, from str_for_value at its min and max."""

    minimum: float | None
    maximum: float | None
    min_text: str
    max_text: str
    min_value: float
    max_value: float

    @property
    def has_silence(self) -> bool:
        return self.minimum == -math.inf


def scale_of(info: dict[str, Any]) -> Scale:
    formatted = {float(v): text for v, text in info.get("formatted") or []}
    lo, hi = float(info["min"]), float(info["max"])
    lo_text, hi_text = formatted.get(lo, ""), formatted.get(hi, "")
    return Scale(parse_display(lo_text), parse_display(hi_text), lo_text, hi_text, lo, hi)


def check_requested(value: Any, scale: Scale) -> Any:
    """Normalise one requested value against the parameter's displayed range.

    A dB value at or below -70 on a parameter whose minimum shows "-inf" is a
    request for silence. Raises ValueError for a value Live would not take.
    """
    if value == "-inf":
        if not scale.has_silence:
            raise ValueError(
                f"this parameter cannot be silent: its lowest value is {scale.min_text!r}"
            )
        return "-inf"
    if scale.has_silence and value <= SILENCE_DB:
        return "-inf"
    lo = SILENCE_DB if scale.has_silence else scale.minimum
    hi = scale.maximum
    if (
        lo is not None
        and hi is not None
        and not (lo - VALUE_TOLERANCE <= value <= hi + VALUE_TOLERANCE)
    ):
        raise ValueError(
            f"value {value:g} is outside this parameter's range, {scale.min_text} to "
            f"{scale.max_text}"
        )
    return value


def value_matches(requested: Any, display: str, raw: float | None, scale: Scale) -> bool:
    """Whether Live's value (its text, and the raw value when known) is the value requested."""
    if requested == "-inf":
        return parse_display(display) == -math.inf or (
            raw is not None and raw <= scale.min_value + 1e-9
        )
    got = parse_display(display)
    if got is None or got == -math.inf:
        return False
    return abs(got - float(requested)) <= VALUE_TOLERANCE


def _display_number(display: str) -> float | str | None:
    number = parse_display(display)
    if number == -math.inf:
        return "-inf"
    return number


# ── the Arrangement Editor's title ───────────────────────────────


def parse_title(text: str, signature: tuple[int, int] = (4, 4)) -> dict[str, Any]:
    """The insert marker (or selection) and the selected lane from the Arrangement Editor title.

    Live titles it "Timeline, Automation mode, 2.3, selected on Automation lane
    Track Volume in Drums, Track 1 of 3": bar.beat.sixteenth with trailing ".1"
    parts dropped, a "+" when the position lies after that sixteenth (off the
    grid), "A to B" for a time selection.
    """
    m = _TITLE.match(text or "")
    if not m:
        raise AutomationError(f"the Arrangement's title is not one this tool can read: {text!r}")

    def beats(position: str) -> float:
        parts = [int(p) for p in position.split(".")]
        parts += [1] * (3 - len(parts))
        return fields_to_beats(parts, signature, one_based=True)

    return {
        "automation_mode": bool(m.group(1)),
        "position": beats(m.group(2)),
        "selection_end": beats(m.group(3)) if m.group(3) else None,
        "selected_on": m.group(4) or "",
        "text": text,
    }


def lane_label(parameter: str, track: str) -> str:
    return f"Automation lane {parameter} in {track}"


def on_lane(selected_on: str, label: str) -> bool:
    """Whether the title's "selected on" part names exactly this lane (a track called
    "Drums 2" is not the lane "... in Drums")."""
    return selected_on == label or selected_on.startswith(label + ", ")


# ── the run ──────────────────────────────────────────────────────


class _Run:
    """One tool call: Live's state before, the steps, and putting things back."""

    def __init__(
        self,
        tool: str,
        target: Target,
        driver: Any,
        live: Any,
        armed_reader: Callable[[], list[dict[str, Any]]] | None,
        clock: _Clock,
        timeout: float,
        interval: float,
    ):
        self.tool = tool
        self.target = target
        self.driver = driver
        self.live = live
        self.armed_reader = armed_reader
        self.clock = clock
        self.timeout = timeout
        self.interval = interval
        self.result: dict[str, Any] = {"ok": False, "tool": tool, "steps": [], "warnings": []}
        self.info: dict[str, Any] = {}
        self.scale: Scale | None = None
        self.signature = (4, 4)
        self.transport_before: dict[str, Any] = {}
        self.playhead_before: float | None = None
        self.automation_mode_before: bool | None = None
        self.fold_before: bool | None = None
        self.ui_touched = False
        self.automation_changed = False
        self.edges: list[float] = []

    # -- small helpers

    def _step(self, what: str, **detail: Any) -> None:
        self.result["steps"].append({"step": what, **detail})

    def _ui(self, op: str, **params: Any) -> dict[str, Any]:
        reply = self.driver.call(op, **params)
        if not reply.get("ok", True):
            raise AutomationError(f"{op}: {reply.get('error') or 'failed'}")
        return reply

    def _wait_until(self, predicate: Callable[[], Any]) -> Any:
        deadline = self.clock.monotonic() + self.timeout
        while True:
            value = predicate()
            if value or self.clock.monotonic() >= deadline:
                return value
            self.clock.sleep(self.interval)

    def describe(self) -> dict[str, Any]:
        """The parameter now: value at the playhead, Live's text, range, automation state."""
        info = self.live.send_command(
            "get_automation_parameter",
            {**self.target.remote, "values": [self.info.get("min"), self.info.get("max")]}
            if self.info
            else self.target.remote,
        )
        return info

    def load_parameter(self) -> None:
        first = self.live.send_command("get_automation_parameter", self.target.remote)
        self.info = self.live.send_command(
            "get_automation_parameter",
            {**self.target.remote, "values": [first["min"], first["max"]]},
        )
        self.scale = scale_of(self.info)
        self.result["parameter"] = {
            "track": self.info.get("track"),
            "device": self.info.get("device"),
            "name": self.info.get("parameter"),
            "range": [self.scale.min_text, self.scale.max_text],
            "automation_state": _state_name(self.info.get("automation_state")),
        }
        session = self.live.send_command("get_session_info")
        self.signature = (
            int(session.get("signature_numerator") or 4),
            int(session.get("signature_denominator") or 4),
        )

    def control(self) -> str:
        if self.target.control:
            return self.target.control
        return str(self.info.get("parameter") or "")

    def lane(self) -> str:
        track = MAIN_LANE_TRACK if self.target.is_song else str(self.info.get("track"))
        return lane_label(str(self.info.get("parameter")), track)

    def playhead(self) -> float:
        return float(self.describe()["playhead"])

    def title(self) -> dict[str, Any]:
        reply = self._ui("arrangement_editor")
        return parse_title(reply.get("name") or reply.get("value") or "", self.signature)

    def focus(self) -> dict[str, Any]:
        return self._ui("ta_focus")

    def key(self, key: str) -> None:
        self._ui("ta_key", key=key)

    # -- getting ready

    def preflight(self) -> bool:
        """Guard first: nothing is touched unless the UI is safe to drive."""
        try:
            state = live_ui_state.require_safe_to_drive(self.driver, self.armed_reader)
        except live_ui_state.UnsafeUIState as e:
            self.result["error"] = "Live's UI is not safe to drive, so nothing was touched: " + (
                "; ".join(e.reasons)
            )
            self.result["unsafe_reasons"] = e.reasons
            return False
        self.transport_before = live_ui_state.transport_snapshot(state)
        self.result["transport"] = {"before": self.transport_before}
        try:
            self.load_parameter()
        except Exception as e:
            self.result["error"] = (
                f"could not read the parameter from Live, so nothing was touched: {e}"
            )
            return False
        if self.info.get("playing"):
            self.result["error"] = "Live is playing; stop playback first. Nothing was touched"
            return False
        if self.target.scope == "device" and (self.info.get("same_name_on_track") or 1) > 1:
            self.result["error"] = (
                f"track '{self.info.get('track')}' has {self.info.get('same_name_on_track')} "
                f"automatable parameters named '{self.info.get('parameter')}', and Live names a "
                "lane by the parameter alone, so the lane cannot be told apart. Nothing was touched"
            )
            return False
        if self.info.get("automation_state") == 2:
            self.result["error"] = (
                "this parameter's automation is overridden (Live plays a manual value, not the "
                "envelope), so the envelope cannot be read back; re-enable its automation first. "
                "Nothing was touched"
            )
            return False
        self.playhead_before = float(self.info.get("playhead") or 0.0)
        try:
            self.edges = self.clip_edges()
        except Exception as e:
            self.result["error"] = (
                f"could not read the track's clips from Live, so nothing was touched: {e}"
            )
            return False
        return True

    def clip_edges(self) -> list[float]:
        """Where the target track's arrangement clips start and end.

        Option+Right also stops at a clip edge, where Live shows the envelope's
        value but there may be no breakpoint; those stops are marked and are
        never deleted (Delete there could act on the clip, not the envelope).
        """
        if self.target.is_song or self.info.get("track") == "Main":
            return []
        index = self.target.remote.get("track_index")
        reply = self.live.send_command(
            "get_arrangement_info", {"track_index": -1 if index is None else index}
        )
        edges: set[float] = set()
        for track in reply.get("tracks") or []:
            if index is None and track.get("name") != self.info.get("track"):
                continue
            for clip in track.get("arrangement_clips") or []:
                edges.update((float(clip["start_time"]), float(clip["end_time"])))
        return sorted(edges)

    def at_clip_edge(self, beat: float) -> bool:
        return any(abs(edge - beat) <= TIME_TOLERANCE for edge in self.edges)

    def open_lane(self) -> None:
        """Automation Mode on, the parameter's lane shown and selected, read back."""
        self.ui_touched = True
        mode = self._ui("ta_automation_mode")
        self.automation_mode_before = mode.get("before")
        if self.automation_mode_before is None:
            raise AutomationError("could not read whether Automation Mode is on")
        if self.target.is_song:
            fold = self._ui("ta_fold", row=MAIN_ROW)
            self.fold_before = fold.get("before")
        if not self.automation_mode_before:
            mode = self._ui("ta_automation_mode", on=True)
            self._step("automation mode", before=False, after=mode.get("after"))
            if mode.get("after") is not True:
                raise AutomationError("Automation Mode did not turn on")
        device = self.target.scope == "device"
        first_lane = (
            lane_label("Track Volume", str(self.info.get("track"))) if device else self.lane()
        )
        shown = self._ui(
            "ta_show_automation",
            scope="mixer" if device else self.target.scope,
            track=self.info.get("track"),
            control=self.control(),
        )
        self._step("show automation", control=self.control(), menu=shown.get("pressed"))
        seen = self._wait_until(
            lambda: (lambda t: t if on_lane(t["selected_on"], first_lane) else None)(self.title())
        )
        if not seen:
            raise AutomationError(
                f"Live did not select the lane '{first_lane}' after Show Automation (the "
                f"Arrangement title reads {self.title()['text']!r})"
            )
        if device:
            seen = self.step_to_parameter(seen)
        self._step("lane selected", title=seen["text"])

    def step_to_parameter(self, seen: dict[str, Any]) -> dict[str, Any]:
        """From the track's volume lane, step the lane through the track's parameters
        (Shift+Option+Down) until the title names the device parameter; refuse when the
        steps come round to where they started."""
        start = seen["selected_on"]
        for _ in range(MAX_PARAMETER_STEPS):
            if on_lane(seen["selected_on"], self.lane()):
                return seen
            self.focus_timeline()
            self.key("next_parameter")
            seen = self.title()
            if seen["selected_on"] == start:
                break
        raise AutomationError(
            f"stepping through the parameters of track '{self.info.get('track')}' never reached "
            f"'{self.info.get('parameter')}'"
        )

    # -- keyboard focus and selection

    def focus_timeline(self) -> None:
        """Keyboard focus on the Arrangement timeline, or raise: keys go nowhere else."""
        for _ in range(3):
            f = self.focus()
            if f.get("description") == ARRANGEMENT_EDITOR:
                return
            self.key("esc")
        f = self.focus()
        if f.get("description") != ARRANGEMENT_EDITOR:
            raise AutomationError(
                "the Arrangement timeline does not have keyboard focus (focus is on "
                f"{f.get('description') or f.get('role')!r}), so no key was sent"
            )

    def deselect(self) -> None:
        """No breakpoint selected: Esc deselects, and only once nothing is selected does
        Esc move focus off the timeline (which is how this knows), then back."""
        self.focus_timeline()
        for _ in range(4):
            self.key("esc")
            f = self.focus()
            if f.get("role") == TEXT_FIELD:
                continue
            if f.get("description") != ARRANGEMENT_EDITOR:
                self.focus_timeline()
                return
        raise AutomationError("Esc did not clear the breakpoint selection")

    def place_marker(self, beat: float) -> dict[str, Any]:
        """Insert marker at the beat on the target lane, read back from Live and the title."""
        self.live.send_command("set_song_time", {"time": beat})
        if not self._wait_until(lambda: abs(self.playhead() - beat) <= TIME_TOLERANCE):
            raise AutomationError(f"Live's playhead did not move to beat {beat:g}")
        self._ui("menu", path=[PLAYBACK_MENU, MOVE_MARKER])
        seen = self.title()
        self.check_title(seen, beat)
        return seen

    def check_title(self, seen: dict[str, Any], beat: float | None = None) -> None:
        if not on_lane(seen["selected_on"], self.lane()):
            raise AutomationError(
                f"the insert marker is not on the lane '{self.lane()}' (the Arrangement title "
                f"reads {seen['text']!r}); no key was sent"
            )
        if seen["selection_end"] is not None:
            raise AutomationError(
                f"a time selection is showing ({seen['text']!r}) instead of the insert marker; "
                "no key was sent"
            )
        if beat is not None:
            sixteenth = 1.0 / SIXTEENTHS_PER_BEAT
            if not (seen["position"] - TIME_TOLERANCE <= beat < seen["position"] + sixteenth):
                raise AutomationError(
                    f"the insert marker shows at beat {seen['position']:g}, not at beat {beat:g} "
                    f"({seen['text']!r}); no key was sent"
                )

    # -- writing one breakpoint

    def write_point(self, beat: float, value: Any) -> dict[str, Any]:
        text = value_text(value)
        self.deselect()
        self.place_marker(beat)
        self.focus_timeline()
        self.key("enter")
        self.automation_changed = True
        # Up nudges a selected breakpoint; with nothing selected it would move the
        # selection to another lane, which the title would show.
        self.key("up")
        self.check_title(self.title(), beat)
        self.key("digit")
        field = self.focus()
        if field.get("role") != TEXT_FIELD:
            raise AutomationError(
                f"no value field opened for the breakpoint at beat {beat:g} (focus is on "
                f"{field.get('description') or field.get('role')!r})"
            )
        typed = self._ui("ta_set_field", text=text)
        if (typed.get("value") or "").strip() != text:
            self.key("esc")
            raise AutomationError(
                f"the value field reads {typed.get('value')!r}, not {text!r}; it was cancelled"
            )
        self.key("enter")
        after = self.focus()
        if after.get("role") == TEXT_FIELD:
            self.key("esc")
            raise AutomationError(f"Live did not take the value {text!r} at beat {beat:g}")
        step = {"beat": beat, "typed": text}
        self._step("breakpoint", **step)
        return step

    # -- walking breakpoints

    def walk(self, start: float, end: float, delete: bool) -> list[dict[str, Any]]:
        """Breakpoints from start to end with Option+Right; each is deleted when asked.

        Each landing is read from Live: the playhead follows the insert marker
        to the breakpoint, so its time is exact, and its value comes from the
        label Live shows next to the selected breakpoint (see ``_land``). The
        walk starts a little before ``start`` so a breakpoint exactly at the
        start is landed on; from beat 0 that is impossible, so a breakpoint at
        0 is found by stepping to the next one (or from ``LEAD_IN`` when there
        is none) and back with Option+Left.
        """
        found: list[dict[str, Any]] = []
        first = max(0.0, start - LEAD_IN)
        self.deselect()
        self.place_marker(first)
        self.focus_timeline()
        at = first
        if start <= TIME_TOLERANCE:
            self.key("opt_right")
            info = self.describe()
            next_one = float(info["playhead"])
            if next_one <= TIME_TOLERANCE:
                self.place_marker(LEAD_IN)
                self.focus_timeline()
                self.key("opt_left")
                back = self.describe()
                if float(back["playhead"]) <= TIME_TOLERANCE:
                    self._land(0.0, back, delete, found)
                self.deselect()
                return found
            self.key("opt_left")
            back = self.describe()
            if float(back["playhead"]) <= TIME_TOLERANCE:
                self._land(0.0, back, delete, found)  # a breakpoint at 0; Option+Right goes on
            else:
                at = next_one  # none at 0: the marker stays on the next one, which counts
                if next_one > end + TIME_TOLERANCE:
                    self.deselect()
                    return found
                self._land(next_one, back, delete, found)
        for _ in range(MAX_LISTED):
            self.key("opt_right")
            info = self.describe()
            now = float(info["playhead"])
            if now <= at + TIME_TOLERANCE / 10:
                break  # no breakpoint after this one
            if now > end + TIME_TOLERANCE:
                break
            at = now
            if now < start - TIME_TOLERANCE:
                continue
            self._land(now, info, delete, found)
        else:
            raise AutomationError(f"more than {MAX_LISTED} breakpoints in the range")
        self.deselect()
        return found

    def _land(self, beat: float, info: dict[str, Any], delete: bool, found: list) -> None:
        """Record the breakpoint the marker landed on, deleting it when asked.

        Its value is the label Live shows next to the selected breakpoint;
        what the parameter plays at the playhead is kept as ``played`` (for the
        song tempo Live reports that slightly ahead of the playhead on a slope).
        """
        labels = [t for t in self._ui("ta_breakpoint_label").get("labels") or [] if t.strip()]
        if len(labels) != 1:
            raise AutomationError(
                f"Live shows {len(labels)} value labels for the breakpoint at beat {beat:g} "
                f"({labels!r}), so its value cannot be read"
            )
        entry = self._entry(beat, info, labels[0])
        if self.at_clip_edge(beat):
            entry["clip_edge"] = True
            if delete:
                entry["deleted"] = False
                entry["kept"] = "a clip starts or ends here; Delete is not pressed at a clip edge"
                delete = False
        if delete:
            self.check_title(self.title())
            self.key("delete")
            self.automation_changed = True
            entry["deleted"] = True
        found.append(entry)

    def _entry(self, beat: float, info: dict[str, Any], label: str) -> dict[str, Any]:
        return {
            "beat": beat,
            "value": _display_number(label),
            "display": label,
            "played": str(info.get("display") or ""),
        }

    def sample(self, beats: list[float]) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for i in range(0, len(beats), SAMPLE_CHUNK):
            chunk = beats[i : i + SAMPLE_CHUNK]
            reply = self.live.send_command(
                "sample_automation", {**self.target.remote, "beats": chunk}
            )
            for s in reply.get("samples") or []:
                display = str(s.get("display") or "")
                out.append(
                    {
                        "beat": float(s["beat"]),
                        "value": _display_number(display),
                        "display": display,
                        "raw": float(s["value"]),
                    }
                )
        return out

    # -- putting things back

    def restore(self) -> dict[str, Any]:
        """Breakpoint selection, Automation Mode, the Main fold and the playhead as they
        were; every failure is recorded, none raised."""
        back: dict[str, Any] = {}
        if self.ui_touched:
            try:
                self.deselect()
                back["breakpoint_selection_cleared"] = True
            except Exception as e:
                back["breakpoint_selection_cleared"] = False
                back["problems"] = [f"could not clear the breakpoint selection: {e}"]
            if self.automation_mode_before is not None:
                try:
                    mode = self._ui("ta_automation_mode", on=self.automation_mode_before)
                    back["automation_mode"] = {
                        "before": self.automation_mode_before,
                        "after": mode.get("after"),
                        "restored": mode.get("after") == self.automation_mode_before,
                    }
                except Exception as e:
                    back["automation_mode"] = {"restored": False, "error": str(e)}
            if self.target.is_song and self.fold_before is not None:
                try:
                    fold = self._ui("ta_fold", row=MAIN_ROW, on=self.fold_before)
                    back["main_track_unfolded"] = {
                        "before": self.fold_before,
                        "after": fold.get("after"),
                        "restored": fold.get("after") == self.fold_before,
                    }
                except Exception as e:
                    back["main_track_unfolded"] = {"restored": False, "error": str(e)}
        if self.playhead_before is not None:
            want = self.playhead_before
            try:
                if abs(self.playhead() - want) > TIME_TOLERANCE:
                    self.live.send_command("set_song_time", {"time": want})
                    self._wait_until(lambda: abs(self.playhead() - want) <= TIME_TOLERANCE)
                now = self.playhead()
                back["playhead"] = {
                    "before": want,
                    "after": now,
                    "restored": abs(now - want) <= TIME_TOLERANCE,
                }
            except Exception as e:
                back["playhead"] = {"before": want, "restored": False, "error": str(e)}
        return back

    def finish(self) -> dict[str, Any]:
        if not self.ui_touched:
            return {}
        return live_ui_state.finish_ui_tool(self.driver, self.transport_before, self.armed_reader)

    def report_cleanup(self, back: dict[str, Any], cleanup: dict[str, Any]) -> list[str]:
        problems = list(back.get("problems") or [])
        self.result["state_restored"] = back
        for key, label in (
            ("automation_mode", "Automation Mode"),
            ("main_track_unfolded", "the Main track's fold"),
            ("playhead", "the playhead"),
        ):
            if key in back and not back[key].get("restored"):
                detail = back[key].get("error") or (
                    f"it is {back[key].get('after')} but was {back[key].get('before')}"
                )
                problems.append(f"{label} was not put back: {detail}")
        if self.ui_touched:
            self.result["selection"] = {"cleared": bool(cleanup.get("selection_cleared"))}
            if not cleanup.get("selection_cleared"):
                problems.append(cleanup.get("error") or "the time selection could not be cleared")
            changes = cleanup.get("transport_changed") or []
            self.result["transport"]["unchanged"] = bool(cleanup.get("transport_unchanged"))
            self.result["transport"]["changes"] = changes
            if cleanup.get("stopped_playback"):
                self.result["warnings"].append("playback started during clean-up; it was stopped")
            if cleanup.get("transport_unchanged") is False:
                problems.append("the transport changed: " + "; ".join(changes))
            elif cleanup.get("transport_unchanged") is None and cleanup.get("error"):
                problems.append(cleanup["error"])
        return problems


def _state_name(state: Any) -> str:
    return {0: "none", 1: "playing", 2: "overridden"}.get(state, str(state))


# ── the tools ────────────────────────────────────────────────────


def _deps(deps: dict[str, Any]) -> dict[str, Any]:
    return {
        "driver": deps.get("driver") or live_ui_state._default_driver(),
        "live": deps.get("live") or _default_live(),
        "armed_reader": deps.get("armed_reader"),
        "clock": _Clock(deps.get("sleep", time.sleep), deps.get("monotonic", time.monotonic)),
        "timeout": deps.get("timeout", DEFAULT_TIMEOUT),
        "interval": deps.get("interval", DEFAULT_INTERVAL),
    }


def _default_live() -> Any:
    from MCP_Server import connection

    return connection.get_ableton_connection()


def _invalid(tool: str, error: Exception) -> dict[str, Any]:
    return {
        "ok": False,
        "tool": tool,
        "automation_changed": False,
        "error": str(error),
        "nothing_was_changed": "Live was not touched",
    }


def set_track_automation(
    track: Any, parameter: Any, points: Any, clear_range: Any = None, **deps: Any
) -> dict[str, Any]:
    """Write arrangement breakpoints for one parameter and return them as read back from Live."""
    tool = "set_track_automation"
    try:
        target = resolve_target(track, parameter)
        wanted = validate_points(points)
        cleared = validate_range(clear_range)
    except ValueError as e:
        return _invalid(tool, e)
    run = _Run(tool, target, **_deps(deps))
    result = run.result
    result["requested"] = {
        "track": track,
        "parameter": parameter,
        "points": [[b, v] for b, v in wanted],
        "clear_range": list(cleared) if cleared else None,
    }
    result["automation_changed"] = False
    if not run.preflight():
        result["nothing_was_changed"] = "Live was not touched"
        return result
    assert run.scale is not None
    try:
        wanted = [(b, check_requested(v, run.scale)) for b, v in wanted]
    except ValueError as e:
        result["error"] = f"{e}; nothing was touched"
        result["nothing_was_changed"] = "Live was not touched"
        return result
    failure: str | None = None
    lo = min([b for b, _ in wanted] + ([cleared[0]] if cleared else []))
    hi = max([b for b, _ in wanted] + ([cleared[1]] if cleared else []))
    try:
        run.open_lane()
        if cleared:
            removed = run.walk(cleared[0], cleared[1], delete=True)
            result["cleared"] = {"range": list(cleared), "removed": removed}
        for beat, value in wanted:
            run.write_point(beat, value)
        result["breakpoints"] = run.walk(lo, hi, delete=False)
    except Exception as e:
        failure = str(e)
    back = run.restore()
    cleanup = run.finish()
    problems = [failure] if failure else []
    problems += run.report_cleanup(back, cleanup)
    result["automation_changed"] = run.automation_changed
    try:
        result["samples"] = run.sample([b for b, _ in wanted])
    except Exception as e:
        problems.append(f"could not sample the envelope through the Remote Script: {e}")
    if failure is None and "samples" in result:
        edges = [
            p
            for p in (result.get("breakpoints") or [])
            if p.get("clip_edge")
            and cleared
            and cleared[0] - TIME_TOLERANCE <= p["beat"] <= cleared[1] + TIME_TOLERANCE
        ]
        if edges:
            result["warnings"].append(
                "inside clear_range Live stops at clip edges ("
                + ", ".join(f"{p['beat']:g}" for p in edges)
                + "); there it shows the envelope's value, which may not be a breakpoint, and "
                "nothing was deleted there"
            )
        checked = None if target.kind == "tempo" else result["samples"]
        if checked is None:
            result["warnings"].append(TEMPO_SAMPLE_NOTE)
        problems += _compare(wanted, result.get("breakpoints") or [], checked, run.scale, cleared)
    result["tolerance"] = {"value": VALUE_TOLERANCE, "beats": TIME_TOLERANCE}
    result["ok"] = not problems
    if problems:
        message = "; ".join(dict.fromkeys(problems))
        if run.automation_changed:
            message = (
                "The automation was changed but the result does not match the request or "
                f"Live was not put back: {message}"
            )
        result["error"] = message
    return result


def _compare(
    wanted: list[tuple[float, Any]],
    listed: list[dict[str, Any]],
    samples: list[dict[str, Any]] | None,
    scale: Scale,
    cleared: tuple[float, float] | None,
) -> list[str]:
    """Why what Live reads back is not what was asked for; empty when it matches."""
    problems: list[str] = []
    for beat, value in wanted:
        at = [p for p in listed if abs(p["beat"] - beat) <= TIME_TOLERANCE]
        if not at:
            problems.append(f"Live shows no breakpoint at beat {beat:g}")
        elif not value_matches(value, at[0]["display"], None, scale):
            problems.append(
                f"the breakpoint at beat {beat:g} reads {at[0]['display']!r}, not "
                f"{value_text(value) if value != '-inf' else '-inf'}"
            )
        if samples is None:
            continue
        sampled = [s for s in samples if abs(s["beat"] - beat) <= TIME_TOLERANCE]
        if not sampled:
            problems.append(f"Live returned no value for beat {beat:g}")
        elif not value_matches(value, sampled[0]["display"], sampled[0]["raw"], scale):
            problems.append(
                f"Live plays {sampled[0]['display']!r} at beat {beat:g}, not the value written"
            )
    if cleared:
        stray = [
            p
            for p in listed
            if cleared[0] - TIME_TOLERANCE <= p["beat"] <= cleared[1] + TIME_TOLERANCE
            and not any(abs(p["beat"] - b) <= TIME_TOLERANCE for b, _ in wanted)
            and not p.get("clip_edge")
        ]
        if stray:
            problems.append(
                "breakpoints are still inside clear_range: "
                + ", ".join(f"{p['beat']:g} ({p['display']})" for p in stray)
            )
    return problems


def get_track_automation(
    track: Any,
    parameter: Any,
    beats: Any = None,
    start_beat: Any = None,
    end_beat: Any = None,
    **deps: Any,
) -> dict[str, Any]:
    """Read a parameter's arrangement automation: values at beats (API only) or the
    breakpoints between two beats (keyboard navigation, read back from Live)."""
    tool = "get_track_automation"
    try:
        target = resolve_target(track, parameter)
        if beats is not None:
            if start_beat is not None or end_beat is not None:
                raise ValueError("give either beats or start_beat and end_beat, not both")
            if not isinstance(beats, (list, tuple)) or not beats:
                raise ValueError("beats must be a non-empty list of beats")
            if len(beats) > MAX_SAMPLES:
                raise ValueError(f"at most {MAX_SAMPLES} beats can be read at once")
            sample_at = [_beat(b, "beat") for b in beats]
        elif start_beat is not None and end_beat is not None:
            first, last = validate_range([start_beat, end_beat]) or (0.0, 0.0)
        else:
            raise ValueError("give beats (values there) or start_beat and end_beat (breakpoints)")
    except ValueError as e:
        return {"ok": False, "tool": tool, "error": str(e)}
    if beats is not None:
        return _sample_only(tool, target, sample_at, deps)
    run = _Run(tool, target, **_deps(deps))
    result = run.result
    result["requested"] = {"track": track, "parameter": parameter, "range": [first, last]}
    if not run.preflight():
        result["nothing_was_changed"] = "Live was not touched"
        return result
    failure = None
    try:
        run.open_lane()
        result["breakpoints"] = run.walk(first, last, delete=False)
    except Exception as e:
        failure = str(e)
    back = run.restore()
    cleanup = run.finish()
    problems = ([failure] if failure else []) + run.report_cleanup(back, cleanup)
    result["ok"] = not problems
    if problems:
        result["error"] = "; ".join(dict.fromkeys(problems))
    return result


def _sample_only(
    tool: str, target: Target, beats: list[float], deps: dict[str, Any]
) -> dict[str, Any]:
    live = deps.get("live") or _default_live()
    result: dict[str, Any] = {"ok": False, "tool": tool, "ui_touched": False}
    try:
        first = live.send_command("get_automation_parameter", target.remote)
        info = live.send_command(
            "get_automation_parameter", {**target.remote, "values": [first["min"], first["max"]]}
        )
        scale = scale_of(info)
        result["parameter"] = {
            "track": info.get("track"),
            "device": info.get("device"),
            "name": info.get("parameter"),
            "range": [scale.min_text, scale.max_text],
            "automation_state": _state_name(info.get("automation_state")),
        }
        if info.get("playing"):
            result["error"] = "Live is playing; stop playback before reading automation"
            return result
        if info.get("automation_state") == 2:
            result["error"] = (
                "this parameter's automation is overridden, so Live plays a manual value and the "
                "envelope cannot be read; re-enable its automation first"
            )
            return result
        samples: list[dict[str, Any]] = []
        playhead = None
        for i in range(0, len(beats), SAMPLE_CHUNK):
            reply = live.send_command(
                "sample_automation", {**target.remote, "beats": beats[i : i + SAMPLE_CHUNK]}
            )
            playhead = playhead or {"before": reply.get("playhead_before")}
            playhead["after"] = reply.get("playhead_after")
            for s in reply.get("samples") or []:
                display = str(s.get("display") or "")
                samples.append(
                    {
                        "beat": float(s["beat"]),
                        "value": _display_number(display),
                        "display": display,
                        "raw": float(s["value"]),
                    }
                )
        result["samples"] = samples
        result["playhead"] = playhead
        warnings = []
        if info.get("automation_state") == 0:
            warnings.append("this parameter has no automation; the values are its fixed value")
        if target.kind == "tempo":
            warnings.append(TEMPO_READ_NOTE)
        if warnings:
            result["warnings"] = warnings
        if playhead and abs(float(playhead["after"]) - float(playhead["before"])) > TIME_TOLERANCE:
            result["error"] = (
                f"the playhead was not put back: it is at {playhead['after']} but was at "
                f"{playhead['before']}"
            )
            return result
        result["ok"] = True
    except Exception as e:
        result["error"] = f"could not read the automation from Live: {e}"
    return result
