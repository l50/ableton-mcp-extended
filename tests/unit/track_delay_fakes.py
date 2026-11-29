"""A stand-in for Live's mixer Track Delay field, its section toggle and its unit.

``FakeMixerUI`` is a ``FakeUI`` that also answers the Track Delay driver ops
(``delay_state``, ``delay_view``, ``delay_type``, ``delay_abandon``) from a
small model of what Live holds: the tracks' delays, whether the mixer and its
Track Delay section are showing, which unit the field shows, and whether an
edit field is open. Knobs on it make an action go wrong the way Live could:
rounding what is typed, ignoring it, refusing the unit switch, leaving the
edit field open or failing to put a view back.
"""

from tests.unit.ui_fakes import FakeUI

SAMPLE_RATE = 44100


class FakeTracks:
    """The Remote Script's list_tracks reply for a Set."""

    def __init__(self, names=("Drums", "Bass", "Keys"), kinds=None):
        self.names = list(names)
        self.kinds = kinds or ["audio"] * len(self.names)
        self.calls = []

    def send_command(self, name, params=None):
        self.calls.append((name, dict(params or {})))
        assert name == "list_tracks", name
        return {
            "tracks": [
                {"index": i + 1, "name": n, "kind": self.kinds[i]} for i, n in enumerate(self.names)
            ]
        }


class FakeMixerUI(FakeUI):
    def __init__(
        self,
        delays=None,
        mixer_visible=True,
        section_shown=True,
        unit="ms",
        step=0.01,
        **state,
    ):
        self.delays = dict(delays or {})            # track number -> milliseconds
        self.mixer_visible = mixer_visible
        self.section_shown = section_shown
        self.unit = unit
        self.step = step                            # Live keeps the delay to this many ms
        # behaviours that make a write go wrong
        self.typed_shows = state.pop("typed_shows", None)     # {typed text: shown ms}
        self.ignore_typing = state.pop("ignore_typing", False)
        self.refuse_unit_switch = state.pop("refuse_unit_switch", False)
        self.edit_left_open = state.pop("edit_left_open", False)
        self.edit_stuck = state.pop("edit_stuck", False)       # Esc does not close it
        self.restore_fails = state.pop("restore_fails", False)  # delay_view toggles nothing back
        self.type_error = state.pop("type_error", None)
        self.no_field = state.pop("no_field", False)
        self.no_strip = state.pop("no_strip", False)
        self.unitless = state.pop("unitless", False)
        self.text_override = state.pop("text_override", None)
        self.state_error = state.pop("state_error", None)
        self.start_playing_on_type = state.pop("start_playing_on_type", False)
        self.editing = False
        self.typed = []
        self._original = {"mixer_visible": mixer_visible, "section_shown": section_shown,
                          "unit": unit}
        super().__init__(**state)

    # -- what the field shows
    def _shown(self, number):
        ms = self.delays.get(number, 0.0)
        if self.unit == "samples":
            return f"{round(ms * SAMPLE_RATE / 1000.0)} smp"
        text = f"{ms:.2f}"
        return text if self.unitless else f"{text} ms"

    # -- driver ops
    def op_delay_state(self, track_number, track_name):
        if self.state_error:
            return {"ok": False, "error": self.state_error}
        field = self.mixer_visible and self.section_shown and not self.no_strip
        return {
            "ok": True,
            "mixer_visible": self.mixer_visible,
            "section_shown": self.section_shown if self.mixer_visible else False,
            "strip_found": self.mixer_visible and not self.no_strip,
            "strip_name": track_name,
            "field_found": bool(field and not self.no_field),
            "unit": self.unit if field else None,
            "text": (self.text_override or self._shown(track_number)) if field else None,
            "editing": self.editing,
        }

    def op_delay_view(self, track_number, track_name, mixer=None, section=None, unit=None):
        wanted = {"mixer_visible": mixer, "section_shown": section, "unit": unit}
        if self.restore_fails and any(
            value is not None and value == self._original[key] for key, value in wanted.items()
        ):
            return {"ok": True}                  # Live ignores the click that puts a view back
        if unit is not None:
            if self.refuse_unit_switch:
                return {"ok": True}
            self.unit = unit
        if section is not None:
            self.section_shown = section
        if mixer is not None:
            self.mixer_visible = mixer
        return {"ok": True}

    def op_delay_type(self, track_number, track_name, text):
        if self.type_error:
            return {"ok": False, "error": self.type_error}
        self.typed.append((track_number, text))
        if self.start_playing_on_type:
            self.playing = True
        if self.edit_left_open:
            self.editing = True
        if self.ignore_typing:
            return {"ok": True}
        if self.typed_shows and text in self.typed_shows:
            shown = self.typed_shows[text]
        else:
            shown = float(text)
        if self.unit == "samples":
            return {"ok": True}
        self.delays[track_number] = round(shown / self.step) * self.step
        return {"ok": True}

    def op_delay_abandon(self):
        if not self.edit_stuck:
            self.editing = False
        return {"ok": True, "editing": self.editing}

    def clicks(self):
        return [c for c in self.calls if c["op"] not in ("ui_state", "status", "texts", "controls", "delay_state")]
