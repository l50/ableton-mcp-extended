"""A stand-in for Live's arrangement automation, its Remote Script and its keyboard editing.

``AutomationWorld`` holds what Live holds: envelopes (breakpoints per
parameter), the playhead and insert marker, which lane is selected, the
selected breakpoint, keyboard focus and the value field, Automation Mode and
the Main track's fold. It reacts to keys the way Live 12.4 was seen to on a
real Set (probe notes in the issue 14 proof): Esc cancels the field, else
deselects the breakpoint, else moves focus between the timeline and the lane's
chooser; Enter creates or selects the breakpoint at the insert marker; a digit
opens the value field of the selected breakpoint; Up nudges it (or moves the
lane selection when none is selected); Option+Right/Left jump to the next or
previous breakpoint and the playhead follows; Delete removes the selected one.

``FakeAutomationUI`` answers the JXA driver's ops from it (FakeUI's ui_state
and menus plus the ta_* ops and arrangement_editor); ``FakeAutomationLive``
answers the Remote Script commands. Values: volume is stored 0..1 with the
display dB = 82 * (raw - 0.85) (not Live's curve, on purpose: the tools must
convert through the fake's own text), 0 shows "-inf dB" and typing -70 stores
0; tempo is stored in BPM and shown "120.00"; panning -1..1 shows "C", "25L".
"""

import math

from tests.unit.ui_fakes import FakeUI

PARAMS = {
    ("Drums", "volume"): {"name": "Track Volume", "min": 0.0, "max": 1.0, "value": 0.85,
                          "kind": "db", "control": "Track Volume"},
    ("Drums", "panning"): {"name": "Track Panning", "min": -1.0, "max": 1.0, "value": 0.0,
                           "kind": "pan", "control": "Track Pan"},
    ("Main", "tempo"): {"name": "Song Tempo", "min": 20.0, "max": 999.0, "value": 120.0,
                        "kind": "bpm", "control": "Tempo"},
    ("Drums", "Filter/Frequency"): {"name": "Frequency", "min": 0.0, "max": 1.0, "value": 0.5,
                                    "kind": "pct", "control": "Frequency"},
}
TRACKS = ["Drums", "Bass"]


def db_text(raw):
    if raw <= 0.0:
        return "-inf dB"
    return f"{82.0 * (raw - 0.85):.1f} dB"


def display(kind, raw):
    if kind == "db":
        return db_text(raw)
    if kind == "bpm":
        return f"{raw:.2f}"
    if kind == "pan":
        amount = round(abs(raw) * 50)
        return "C" if amount == 0 else f"{amount}{'L' if raw < 0 else 'R'}"
    return f"{raw * 100:.1f} %"


def parse_typed(kind, text, lo, hi):
    """What Live stores for typed text, or None when it refuses the text."""
    try:
        number = float(text)
    except ValueError:
        return None
    if kind == "db":
        if number <= -70.0:
            return lo
        return min(hi, max(lo, number / 82.0 + 0.85))
    if kind == "bpm":
        return min(hi, max(lo, number))
    if kind == "pan":
        return min(hi, max(lo, number / 50.0))
    return min(hi, max(lo, number / 100.0))


def target_key(params):
    if params.get("song_tempo"):
        return ("Main", "tempo")
    track = params.get("track_name")
    if track is None and params.get("track_index") is not None:
        track = TRACKS[params["track_index"]]
    if params.get("mixer"):
        return (track, params["mixer"])
    device = params.get("device_name") or str(params.get("device_index"))
    return (track, f"{device}/{params.get('parameter_name')}")


class AutomationWorld:
    def __init__(self, envelopes=None, playhead=0.0, automation_mode=False, main_unfolded=False,
                 signature=(4, 4), playing=False, automation_state=None):
        self.params = {k: dict(v) for k, v in PARAMS.items()}
        # envelopes: key -> sorted list of [beat, raw]
        self.envelopes = {k: sorted([list(p) for p in v]) for k, v in (envelopes or {}).items()}
        self.playhead = playhead
        self.marker = playhead
        self.automation_mode = automation_mode
        self.main_unfolded = main_unfolded
        self.signature = signature
        self.playing = playing
        self.automation_state = automation_state      # force a state (2 = overridden)
        self.lane = None            # selected lane key
        self.other_lane = ("Bass", "volume")
        self.selected = None        # beat of the selected breakpoint
        self.focus = "timeline"     # timeline, chooser, field, track
        self.field = None
        # behaviours that make things go wrong
        self.typed_offset = 0.0     # Live stores the typed value plus this (a mismatch)
        self.time_offset = 0.0      # Enter creates the breakpoint this far from the marker
        self.no_field = False       # a digit opens no field
        self.show_automation_fails = False
        self.menu_moves_focus_to_chooser = True
        self.refuse_text = set()
        self.delete_ignored = False
        self.sticky_fold = False    # the Main track's fold does not change when set
        self.tempo_lookahead = 0.125  # Live reports the tempo this far ahead of the playhead
        self.sample_offset = 0.0    # a Remote Script read that is off by this (raw units)
        self.extra_labels = []      # more value labels than the selected breakpoint's
        self.clips = {}             # track name -> [(start, end)]: Option+Right also stops at their edges
        self.selected_track = "Bass"  # the track whose devices the Device View shows
        self.selection_sticks = True
        self.keys = []
        self.deleted_at_edge = []

    # -- values
    def kind(self, key):
        return self.params[key]["kind"]

    def value_at(self, key, beat):
        points = self.envelopes.get(key)
        if not points:
            return self.params[key]["value"]
        if beat <= points[0][0]:
            return points[0][1]
        for (b0, v0), (b1, v1) in zip(points, points[1:]):
            if b0 <= beat <= b1:
                if b1 == b0:
                    return v1
                return v0 + (v1 - v0) * (beat - b0) / (b1 - b0)
        return points[-1][1]

    def _at_edge(self, beat):
        lane = self.lane
        on_point = any(abs(b - beat) < 1e-9 for b, _ in self.envelopes.get(lane, []))
        edges = [e for clip in self.clips.get(lane[0], []) for e in clip] if lane else []
        return not on_point and any(abs(e - beat) < 1e-9 for e in edges)

    def played_at(self, key, beat):
        """What the Remote Script reads at the playhead: the tempo runs ahead on a slope."""
        ahead = self.tempo_lookahead if self.kind(key) == "bpm" else 0.0
        return self.value_at(key, beat + ahead) + self.sample_offset

    def label(self):
        """The value label Live shows next to the selected breakpoint."""
        lane = self.lane
        if self.selected is None or lane not in self.params:
            return []
        raw = self.value_at(lane, self.selected)
        return [display(self.kind(lane), raw)] + list(self.extra_labels)

    def state_of(self, key):
        if self.automation_state is not None:
            return self.automation_state
        return 1 if self.envelopes.get(key) else 0

    # -- the title
    def position(self, beats):
        num, den = self.signature
        per_bar = num * 4.0 / den
        bar = int(beats // per_bar)
        rest = beats - bar * per_bar
        beat_len = 4.0 / den
        beat = int(rest // beat_len)
        sixteenth = int(round((rest - beat * beat_len) * 4 // 1))
        parts = [bar + 1, beat + 1, sixteenth + 1]
        while len(parts) > 1 and parts[-1] == 1:
            parts.pop()
        return ".".join(str(p) for p in parts)

    def title(self):
        mode = "Automation mode, " if self.automation_mode else ""
        if self.lane:
            track, _ = self.lane
            name = self.params.get(self.lane, {"name": "Track Volume"})["name"]
            where = "Main Track" if track == "Main" else f"{track}, Track 1 of 2"
            lane = f"Automation lane {name} in {where}"
        else:
            lane = "Drums, Track 1 of 2"
        return f"Timeline, {mode}{self.position(self.marker)}, selected on {lane}"

    # -- keys
    def press(self, key):
        self.keys.append(key)
        lane = self.lane if self.lane in self.params else None
        if key == "esc":
            if self.focus == "field":
                self.focus, self.field = "timeline", None
            elif self.selected is not None:
                self.selected = None
            elif self.focus == "timeline":
                self.focus = "chooser"
            else:
                self.focus = "timeline"
        elif key == "enter":
            if self.focus == "field":
                self._commit()
            elif self.focus == "timeline" and lane:
                if self.selected is not None:
                    self.selected = None
                else:
                    at = self.marker + self.time_offset
                    points = self.envelopes.setdefault(lane, [])
                    if not any(abs(b - at) < 1e-9 for b, _ in points):
                        points.append([at, self.value_at(lane, at)])
                        points.sort()
                    self.selected = at
        elif key == "up":
            if self.focus == "chooser":
                self.lane = self.other_lane
            elif self.focus == "timeline" and self.selected is not None and lane:
                for p in self.envelopes[lane]:
                    if abs(p[0] - self.selected) < 1e-9:
                        p[1] = min(self.params[lane]["max"], p[1] + 0.01)
            elif self.focus == "timeline":
                self.lane = self.other_lane
        elif key == "down":
            pass
        elif key == "digit":
            if self.focus == "timeline" and self.selected is not None and not self.no_field:
                self.focus, self.field = "field", "0"
        elif key == "delete":
            if self.selected is not None and self._at_edge(self.selected):
                self.deleted_at_edge.append(self.selected)
            elif self.selected is not None and lane and not self.delete_ignored:
                self.envelopes[lane] = [p for p in self.envelopes[lane]
                                        if abs(p[0] - self.selected) > 1e-9]
                self.selected = None
        elif key in ("opt_right", "opt_left") and self.focus == "timeline" and lane:
            points = [b for b, _ in self.envelopes.get(lane, [])]
            points += [edge for clip in self.clips.get(lane[0], []) for edge in clip]
            if key == "opt_right":
                later = [b for b in points if b > self.marker + 1e-9]
                if later:
                    self.marker = self.playhead = min(later)
                    self.selected = self.marker
            else:
                earlier = [b for b in points if b < self.marker - 1e-9]
                if earlier:
                    self.marker = self.playhead = max(earlier)
                    self.selected = self.marker

    def _commit(self):
        lane = self.lane
        text = self.field
        self.focus, self.field = "timeline", None
        if text in self.refuse_text:
            return
        p = self.params[lane]
        raw = parse_typed(p["kind"], text, p["min"], p["max"])
        if raw is None:
            return
        raw = min(p["max"], max(p["min"], raw + self.typed_offset))
        for point in self.envelopes[lane]:
            if abs(point[0] - self.selected) < 1e-9:
                point[1] = raw


class FakeAutomationUI(FakeUI):
    def __init__(self, world, **state):
        super().__init__(**state)
        self.world = world

    def op_arrangement_editor(self):
        title = self.world.title()
        return {"ok": True, "name": title, "value": title}

    def op_menu(self, path):
        w = self.world
        if tuple(path) == ("Playback", "Move Insert Marker To Playhead"):
            w.marker = w.playhead
            if w.menu_moves_focus_to_chooser:
                w.focus = "chooser"
            return {"ok": True, "clicked": path[1]}
        return super().op_menu(path)

    def op_ta_automation_mode(self, on=None):
        w = self.world
        before = w.automation_mode
        if on is not None:
            w.automation_mode = on
        return {"ok": True, "before": before, "after": w.automation_mode}

    def op_ta_fold(self, row, on=None):
        w = self.world
        before = w.main_unfolded
        if on is not None and not w.sticky_fold:
            w.main_unfolded = on
        return {"ok": True, "before": before, "after": w.main_unfolded}

    def op_ta_show_automation(self, scope, track, control):
        w = self.world
        if w.show_automation_fails:
            return {"ok": False, "error": f"no control '{control}' in the mixer panel"}
        for key, p in w.params.items():
            if scope == "device" and key[0] != w.selected_track:
                continue
            if p["control"] == control and (scope == "song" or key[0] == track):
                w.lane = key
                break
        else:
            return {"ok": False, "error": f"no control '{control}'"}
        if scope == "song":
            w.main_unfolded = True
        w.focus = "timeline"
        return {"ok": True, "pressed": "Show Automation", "menu": ["Show Automation"]}

    def op_ta_breakpoint_label(self):
        return {"ok": True, "labels": self.world.label()}

    def op_ta_focus(self):
        w = self.world
        if w.focus == "field":
            return {"ok": True, "role": "AXTextField", "description": "", "name": "",
                    "value": w.field}
        if w.focus == "timeline":
            return {"ok": True, "role": "AXStaticText", "description": "Arrangement Editor",
                    "name": w.title(), "value": w.title()}
        return {"ok": True, "role": "AXPopUpButton", "description": "Automation Control Chooser",
                "name": "", "value": ""}

    def op_ta_set_field(self, text):
        w = self.world
        if w.focus != "field":
            return {"ok": False, "error": "no edit field has keyboard focus"}
        w.field = text
        return {"ok": True, "value": "−∞" if text == "-inf" else text}

    def op_ta_key(self, key):
        self.world.press(key)
        return {"ok": True, "sent": key}


class FakeAutomationLive:
    """The Remote Script commands the automation tools send."""

    def __init__(self, world, fail=()):
        self.world = world
        self.fail = set(fail)
        self.calls = []

    def commands(self):
        return [c[0] for c in self.calls]

    def send_command(self, name, params=None):
        params = dict(params or {})
        self.calls.append((name, params))
        if name in self.fail:
            raise ConnectionError(f"Not connected to Ableton ({name})")
        w = self.world
        if name == "get_session_info":
            return {"signature_numerator": w.signature[0], "signature_denominator": w.signature[1]}
        if name == "set_song_time":
            w.playhead = w.marker = float(params["time"])
            return {"time": w.playhead}
        if name == "get_recording_status":
            return {"armed_tracks": []}
        if name == "select_track":
            before = {"track_index": TRACKS.index(w.selected_track), "name": w.selected_track}
            track = params.get("track_name") or TRACKS[params["track_index"]]
            if w.selection_sticks:
                w.selected_track = track
            return {"before": before, "selected": track}
        if name == "get_arrangement_info":
            names = TRACKS if params["track_index"] == -1 else [TRACKS[params["track_index"]]]
            return {"tracks": [{"name": n, "arrangement_clips": [
                {"start_time": a, "end_time": b} for a, b in w.clips.get(n, [])]} for n in names]}
        key = target_key(params)
        if key not in w.params:
            raise ValueError(f"no such parameter {key}")
        p = w.params[key]
        if name == "get_automation_parameter":
            raw = w.played_at(key, w.playhead)
            return {
                "track": "Main" if key[0] == "Main" else key[0],
                "device": "Mixer" if "/" not in key[1] else key[1].split("/")[0],
                "parameter": p["name"],
                "min": p["min"], "max": p["max"], "value": raw,
                "display": display(p["kind"], raw),
                "automation_state": w.state_of(key),
                "is_quantized": False,
                "formatted": [[float(v), display(p["kind"], float(v))]
                              for v in params.get("values") or []],
                "playhead": w.playhead,
                "playing": w.playing,
                "selected_track": {"track_index": TRACKS.index(w.selected_track),
                                   "name": w.selected_track},
            }
        if name == "sample_automation":
            if w.playing:
                raise ValueError("Live is playing; stop playback before reading automation")
            was = w.playhead
            samples = []
            for beat in params["beats"]:
                raw = w.played_at(key, float(beat))
                samples.append({"beat": float(beat), "playhead": float(beat), "value": raw,
                                "display": display(p["kind"], raw)})
            return {"samples": samples, "automation_state": w.state_of(key),
                    "playhead_before": was, "playhead_after": w.playhead, "playing": w.playing,
                    "track": key[0], "parameter": p["name"]}
        raise AssertionError(f"unexpected Remote Script command {name}")


def db_raw(db):
    """The fake's stored volume for a dB value (the inverse of db_text)."""
    if db == -math.inf:
        return 0.0
    return db / 82.0 + 0.85
