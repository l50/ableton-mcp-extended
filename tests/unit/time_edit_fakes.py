"""A stand-in for Live's arrangement, its Remote Script socket and its menu bar.

``World`` holds what Live holds (clips, locators, loop, playhead, the time
selection, the insert marker and the time clipboard) and applies the five time
edits the way Live 12.4 was seen to apply them on a real Set: Delete Time cuts
a clip across the range, drops one inside, moves what follows and collapses a
loop that was the range; Insert Silence splits a clip it lands in and moves the
loop with the content. ``FakeTimeUI`` answers the JXA driver's ops from it
(``FakeUI`` plus ``menu_item`` and ``arrangement_editor``) and ``FakeLive``
answers the Remote Script commands the tools read and set.
"""

from MCP_Server import live_export
from tests.unit.ui_fakes import FakeUI

EDIT_TIME_ITEMS = ("Cut Time", "Copy Time", "Duplicate Time", "Delete Time")


def clip(track, name, start, end):
    return {"track_index": track, "track": f"T{track}", "name": name, "start": start, "end": end}


def default_clips():
    return [
        clip(0, "d-before", 0.0, 8.0),
        clip(0, "d-across", 12.0, 24.0),
        clip(0, "d-after", 28.0, 36.0),
        clip(1, "b-inside", 17.0, 19.0),
        clip(1, "b-after", 32.0, 40.0),
        clip(2, "l-ends-at-start", 8.0, 16.0),
        clip(2, "l-at-end", 20.0, 28.0),
    ]


class World:
    def __init__(self, clips=None, locators=None, loop=(False, 0.0, 480.0), playhead=0.0,
                 signature=(4, 4)):
        self.clips = [dict(c) for c in (default_clips() if clips is None else clips)]
        self.locators = [dict(name=n, time=t) for n, t in
                         (locators if locators is not None else
                          [("1", 8.0), ("2", 18.0), ("3", 24.0), ("4", 40.0)])]
        self.loop = {"enabled": loop[0], "start": loop[1], "length": loop[2]}
        self.min_loop = 1.0
        # Live keeps the song length at the last content or the loop's end, whichever is later,
        # plus a margin, and refuses a loop that ends behind it (seen on a real Set).
        self.content_end = 200.0
        self.margin = 32.0
        self.playhead = playhead
        self.signature = signature
        self.selection = None          # (start, end) or None
        self.marker = 0.0
        self.clipboard = None          # (length) or None
        self.playing = False
        self.shift_error = 0.0         # a Live that moves things by the wrong amount
        self.select_offset = 0.0       # Select Loop selects a range shifted by this
        self.changes = []

    def song_length(self):
        return max(self.loop["start"] + self.loop["length"], self.content_end) + self.margin

    def set_loop(self, enabled, start, length):
        """The Remote Script's set_arrangement_loop, with Live's refusal behind the song length."""
        def check(first, size, what="Loop"):
            if first + size > self.song_length():
                words = ("Cannot set the Loop behind the song length" if what == "Loop"
                         else "Cannot set the Loopstart behind the Songlength")
                raise RuntimeError("Communication error with Ableton: " + words)

        if start is not None and length is not None and length < self.loop["length"]:
            self.loop["length"] = max(length, self.min_loop)
            length = None
        if start is not None:
            check(start, self.loop["length"], "Loopstart")
            self.loop["start"] = start
        if length is not None:
            check(self.loop["start"], length)
            self.loop["length"] = max(length, self.min_loop)
        self.loop["enabled"] = bool(enabled)

    # -- time edits
    def _shift(self, start, delta):
        for c in self.clips:
            if c["start"] >= start:
                c["start"] += delta
                c["end"] += delta
        for cue in self.locators:
            if cue["time"] >= start:
                cue["time"] += delta

    def delete(self, start, end, keep=False):
        length = end - start
        out = []
        for c in self.clips:
            if c["end"] <= start or c["start"] >= end:
                out.append(c)
            elif c["start"] >= start and c["end"] <= end:
                continue                                    # wholly inside: gone
            elif c["start"] < start and c["end"] > end:
                tail = dict(c, start=start, end=c["end"] - length)   # across: split, tail moves up
                c["end"] = start
                out += [c, tail]
            elif c["start"] < start:
                c["end"] = start                             # ends inside: cut
                out.append(c)
            else:
                c["start"] = start                           # starts inside: cut
                c["end"] -= length
                out.append(c)
        self.clips = out
        self.locators = [q for q in self.locators if not start <= q["time"] < end]
        self._shift(end, -(length - self.shift_error))
        self.loop.update(start=start, length=self.min_loop)
        self.marker = start
        self.selection = None
        if keep:
            self.clipboard = length

    def insert(self, start, length, selection_after=True):
        split = []
        for c in self.clips:
            if c["start"] < start < c["end"]:
                tail = dict(c, start=start)
                c["end"] = start
                split.append(tail)
        self.clips += split
        self._shift(start, length - self.shift_error)
        if self.loop["start"] >= start:
            self.loop["start"] += length
        self.marker = start + length
        if selection_after:
            self.selection = (start, start + length)

    def duplicate(self, start, end):
        length = end - start
        copies = [dict(c, start=max(c["start"], start) + length, end=min(c["end"], end) + length)
                  for c in self.clips if c["start"] < end and c["end"] > start]
        self._shift(end, length - self.shift_error)
        self.clips += copies
        self.selection = (end, end + length)

    def paste(self, at):
        length = self.clipboard
        self.insert(at, length, selection_after=False)
        self.selection = (at, at + length)

    # -- the Arrangement Editor's title
    def _position(self, beats):
        bar, beat, sixteenth = live_export.beats_to_fields(beats, self.signature, one_based=True)
        parts = [bar, beat, sixteenth]
        while len(parts) > 1 and parts[-1] == 1:
            parts.pop()
        return ".".join(str(p) for p in parts)

    def title(self):
        if self.selection:
            start, end = self.selection
            return (f"Timeline, {self._position(start)} to {self._position(end)}, selected on "
                    f"{len(self.clips)} Tracks, Cursor at {self._position(end)}, Main Track")
        return f"Timeline, {self._position(self.marker)}, selected on 9 Tracks, Cursor at Main Track"


class FakeLive:
    """The Remote Script socket: the reads and writes the time-edit tools make."""

    def __init__(self, world, fail=()):
        self.world = world
        self.fail = set(fail)
        self.calls = []

    def send_command(self, name, params=None):
        params = params or {}
        self.calls.append((name, dict(params)))
        if name in self.fail:
            raise ConnectionError(f"Not connected to Ableton ({name})")
        w = self.world
        if name == "get_arrangement_info":
            tracks = {}
            for c in w.clips:
                tracks.setdefault(c["track_index"], {"index": c["track_index"], "name": c["track"],
                                                     "arrangement_clips": []})
                tracks[c["track_index"]]["arrangement_clips"].append(
                    {"name": c["name"], "start_time": c["start"], "end_time": c["end"]})
            return {"transport": {
                "is_playing": w.playing, "current_time": w.playhead,
                "song_length": w.song_length(),
                "signature_numerator": w.signature[0], "signature_denominator": w.signature[1],
                "loop_enabled": w.loop["enabled"], "loop_start": w.loop["start"],
                "loop_length": w.loop["length"]}, "tracks": list(tracks.values())}
        if name == "get_cue_points":
            return {"cue_points": [dict(c) for c in w.locators]}
        if name == "set_arrangement_loop":
            w.set_loop(params["enabled"], params.get("start"), params.get("length"))
            return {"enabled": w.loop["enabled"], "start": w.loop["start"],
                    "length": w.loop["length"], "requested": dict(params)}
        if name == "set_song_time":
            w.playhead = params["time"]
            return {"time": w.playhead}
        raise AssertionError(f"unexpected Remote Script command {name}")

    def commands(self):
        return [c[0] for c in self.calls]


class FakeTimeUI(FakeUI):
    """FakeUI whose Edit, Create, Playback and Navigate menus act on a World."""

    def __init__(self, world, disabled=(), missing=(), unreadable_title=None, **state):
        super().__init__(**state)
        self.world = world
        self.disabled = set(disabled)
        self.missing = set(missing)
        self.unreadable_title = unreadable_title
        self.stuck_selection = False   # the selection survives Move Insert Marker To Playhead
        self.selection = world.selection is not None
        self.menu_log = []

    def _sync(self):
        self.selection = self.world.selection is not None

    def _enabled(self, menu, item):
        w = self.world
        in_arrangement = self.focus_group == "Arrangement"
        if (menu, item) in self.disabled:
            return False
        if item in EDIT_TIME_ITEMS:
            return in_arrangement and w.selection is not None
        if item == "Insert Silence":
            return w.selection is not None
        if item == "Paste Time":
            return in_arrangement and w.clipboard is not None
        return True

    def op_menu_item(self, menu, item):
        if (menu, item) in self.missing:
            return {"ok": True, "found": False}
        suffix = "..." if item == "Insert Silence" else ""
        return {"ok": True, "found": True, "name": item + suffix,
                "enabled": self._enabled(menu, item)}

    def op_arrangement_editor(self):
        title = self.unreadable_title or self.world.title()
        return {"ok": True, "name": title, "value": title}

    def op_menu(self, path):
        menu, item = path[0], path[1].rstrip(".")
        self.menu_log.append((menu, item))
        w = self.world
        error = self.menu_errors.get(tuple(path))
        if error:
            return {"ok": False, "error": error}
        if menu == "Edit" and item == "Select Loop":
            if self.focus_group != "Arrangement":
                return {"ok": False, "disabled": True, "error": "menu item is disabled"}
            start = w.loop["start"] + w.select_offset
            w.selection = (start, start + w.loop["length"])
            w.playhead = start
            self._sync()
            return {"ok": True, "clicked": item}
        if not self._enabled(menu, item):
            return {"ok": False, "disabled": True, "error": f"menu item '{menu} > {item}' is disabled"}
        if menu == "Playback" and item == "Move Insert Marker To Playhead":
            if not (self.stuck_selection or self.marker_keeps_selection):
                w.selection = None
            w.marker = w.playhead
            if self.marker_starts_playback:
                self.playing = True
            self._sync()
            return {"ok": True, "clicked": item}
        if menu == "Edit" and item == "Delete Time":
            w.delete(*w.selection)
        elif menu == "Edit" and item == "Cut Time":
            w.delete(*w.selection, keep=True)
        elif menu == "Create" and item == "Insert Silence":
            start, end = w.selection
            w.insert(start, end - start)
        elif menu == "Edit" and item == "Duplicate Time":
            w.duplicate(*w.selection)
        elif menu == "Edit" and item == "Paste Time":
            w.paste(w.marker)
        else:
            return super().op_menu(path)
        self._sync()
        return {"ok": True, "clicked": item}
