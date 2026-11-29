"""A stand-in for Live's mixer Track Delay field, its section toggle and its unit.

``FakeMixerUI`` is a ``FakeUI`` that also answers the Track Delay driver ops
(``delay_state``, ``delay_view``, ``delay_type``, ``delay_abandon``) from a
small model of what Live holds (as observed on Live 12.4.16): each track's
delay in milliseconds, whether the mixer and its Track Delay section are
showing, the unit the field shows (a per-track switch, ms or samples; in
samples the field's value is in samples), the field's text (two decimals in
ms, whole samples), and whether an edit field is open. Typing moves keyboard
focus to the mixer. Knobs on it make an action go wrong the way Live could:
rounding what is typed, ignoring it, refusing the unit switch, leaving the
edit field open or failing to put a view back.
"""

import struct

from tests.unit.ui_fakes import FakeUI

SAMPLE_RATE = 44100
SAMPLES_PER_MS = SAMPLE_RATE / 1000.0


class FakeTracks:
    """The Remote Script's list_tracks reply for a Set: tracks, two returns and the master."""

    def __init__(self, names=("Drums", "Bass", "Keys")):
        self.names = list(names)
        self.calls = []

    def send_command(self, name, params=None):
        self.calls.append((name, dict(params or {})))
        assert name == "list_tracks", name
        rows = [{"index": i, "name": n, "kind": "audio"} for i, n in enumerate(self.names)]  # 0-based, as Live
        if (params or {}).get("include_returns", True):
            rows += [{"index": None, "name": "A-Reverb", "kind": "return"},
                     {"index": None, "name": "B-Delay", "kind": "return"}]
        if (params or {}).get("include_master", True):
            rows.append({"index": None, "name": "Master", "kind": "master"})
        return {"tracks": rows}


class FakeMixerUI(FakeUI):
    def __init__(
        self,
        delays=None,
        names=("Drums", "Bass", "Keys"),
        mixer_visible=True,
        section_shown=True,
        unit="ms",
        step=None,
        **state,
    ):
        self.names = list(names)
        self.delays = dict(delays or {})            # track number (1-based) -> milliseconds
        self.mixer_visible = mixer_visible
        self.section_shown = section_shown
        self.unit = unit
        self.step = step                            # None: Live keeps the typed value as a 32-bit float
        # behaviours that make a write go wrong
        self.typed_shows = state.pop("typed_shows", None)     # {typed text: shown ms}
        self.ignore_typing = state.pop("ignore_typing", False)
        self.refuse_unit_switch = state.pop("refuse_unit_switch", False)
        self.edit_left_open = state.pop("edit_left_open", False)
        self.edit_stuck = state.pop("edit_stuck", False)       # Esc does not close it
        self.restore_fails = state.pop("restore_fails", False)  # a view is not put back
        self.type_error = state.pop("type_error", None)
        self.no_field = state.pop("no_field", False)
        self.no_strip = state.pop("no_strip", False)
        self.strip_count = state.pop("strip_count", None)      # strips Live shows for the name
        self.unit_unreadable = state.pop("unit_unreadable", False)
        self.text_override = state.pop("text_override", None)
        self.value_override = state.pop("value_override", None)
        self.state_error = state.pop("state_error", None)
        self.start_playing_on_type = state.pop("start_playing_on_type", False)
        self.unit_drift = state.pop("unit_drift", 0.0)         # putting samples back moves the value
        self.focus_stays = state.pop("focus_stays", False)     # Navigate does not move focus
        self.editing = False
        self.typed = []
        self.nav_log = []
        self._original = {"mixer_visible": mixer_visible, "section_shown": section_shown,
                          "unit": unit}
        super().__init__(**state)

    def _number(self, track_name):
        return self.names.index(track_name) + 1

    # -- driver ops
    def op_delay_state(self, track_name, occurrence):
        if self.state_error:
            return {"ok": False, "error": self.state_error}
        strips = self.strip_count if self.strip_count is not None else 1
        found = self.mixer_visible and not self.no_strip
        field = found and self.section_shown and not self.no_field
        out = {"ok": True, "mixer_visible": self.mixer_visible,
               "section_shown": self.section_shown,
               "strip_count": strips if found else 0, "strip_found": found,
               "strip_name": track_name, "field_found": bool(field), "unit": None,
               "value": None, "text": None, "min": None, "max": None, "editing": self.editing}
        if field and not self.editing:
            ms = self.delays.get(self._number(track_name), 0.0)
            if self.unit_unreadable:
                out["unit"] = None
            else:
                out["unit"] = self.unit
            if self.unit == "samples":
                out.update(value=ms * SAMPLES_PER_MS, text=f"{round(ms * SAMPLES_PER_MS)}",
                           min=-SAMPLE_RATE, max=SAMPLE_RATE)
            else:
                out.update(value=ms, text=f"{ms:.2f}" if abs(ms) < 1000 else f"{ms:.0f}",
                           min=-1000, max=1000)
            if self.value_override is not None:
                out["value"] = self.value_override
            if self.text_override is not None:
                out["text"] = self.text_override
        return out

    def op_delay_view(self, track_name, occurrence, mixer=None, section=None, unit=None):
        wanted = {"mixer_visible": mixer, "section_shown": section, "unit": unit}
        if self.restore_fails and any(
            value is not None and value == self._original[key] for key, value in wanted.items()
        ):
            return {"ok": True, "changed": []}   # Live ignores the click that puts a view back
        if unit is not None:
            if self.refuse_unit_switch:
                return {"ok": False, "error": "the Delay Unit switch did not change to ms"}
            if unit == "ms" and self.unit == "samples" and self.unit_drift:
                self.delays[self._number(track_name)] += self.unit_drift
            self.unit = unit
        if section is not None:
            self.section_shown = section
        if mixer is not None:
            self.mixer_visible = mixer
        return {"ok": True, "changed": []}

    def op_delay_type(self, track_name, occurrence, text):
        self.focus_group = "Mixer"
        if self.type_error:
            return {"ok": False, "error": self.type_error}
        self.typed.append((self._number(track_name), text))
        if self.start_playing_on_type:
            self.playing = True
        if self.edit_left_open:
            self.editing = True
        if self.ignore_typing or self.unit == "samples":
            return {"typed": text}
        shown = self.typed_shows[text] if self.typed_shows and text in self.typed_shows else float(text)
        stored = round(shown / self.step) * self.step if self.step else shown
        self.delays[self._number(track_name)] = struct.unpack("f", struct.pack("f", stored))[0]
        return {"typed": text}

    def op_delay_abandon(self, track_name, occurrence):
        if not self.edit_stuck:
            self.editing = False
        return {"editing": self.editing}

    def op_menu(self, path):
        if path[0] == "Navigate" and path[1] in ("Arrangement View", "Session View"):
            self.nav_log.append(path[1])
            if not self.focus_stays:
                self.focus_group = path[1].split()[0]
            return {"ok": True, "clicked": path[1]}
        return super().op_menu(path)

    def clicks(self):
        return [c for c in self.calls if c["op"] not in ("ui_state", "status", "texts", "controls",
                                                         "delay_state")]
