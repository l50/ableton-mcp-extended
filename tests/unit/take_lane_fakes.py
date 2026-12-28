"""A stand-in for a Set with take lanes, and for Live's UI that deletes from them.

``FakeSet`` answers the Remote Script commands the take-lane delete tools read
(``list_tracks``, ``get_arrangement_info``, ``get_arrangement_clip_notes``,
``get_take_lanes``) from a small model of the tracks: each has a main lane of
clips (with notes for MIDI) and take lanes of clips. ``FakeTakeLaneUI`` is a
``FakeUI`` that also answers the take-lane driver ops (``tl_state``,
``tl_show``, ``tl_select_clip``, ``tl_select_lane``, ``tl_selection``,
``tl_delete``, ``tl_undo``, ``tl_deselect``) on that same model, with an undo
stack like Live's. Knobs make an action go wrong the way Live could: a
selection that lands on the main lane, another lane, a time range or the
whole track; a delete that removes more or something else, or nothing; an
undo that does nothing; an API that shows a deletion late; a view that is not
put back.
"""

import copy

from tests.unit.ui_fakes import FakeUI


def midi_clip(name, start, end, notes=None):
    return {
        "name": name,
        "start_time": float(start),
        "end_time": float(end),
        "length": float(end - start),
        "is_midi": True,
        "is_audio": False,
        "muted": False,
        "color": 1,
        "looping": False,
        "loop_start": 0.0,
        "loop_end": float(end - start),
        "start_marker": 0.0,
        "end_marker": float(end - start),
        "notes": notes
        if notes is not None
        else [{"pitch": 60, "start_time": 0.0, "duration": 1.0}],
    }


def audio_clip(name, start, end, path):
    clip = midi_clip(name, start, end)
    clip.update({"is_midi": False, "is_audio": True, "file_path": path, "warping": False})
    clip.pop("notes")
    return clip


def lane(name, clips=()):
    return {"name": name, "clips": [dict(c) for c in clips]}


def lane_clip(clip):
    """A take-lane clip as the Remote Script lists it."""
    return {
        "name": clip["name"],
        "start": clip["start_time"],
        "end": clip["end_time"],
        "file": clip.get("file_path"),
    }


def standard_tracks():
    """The acceptance set: a test track with three lanes and a main clip, and a bystander track."""
    return [
        {
            "name": "Test",
            "is_midi": True,
            "main": [midi_clip("Main keep", 0, 4)],
            "lanes": [
                lane("Keep", [midi_clip("Keep", 0, 4)]),
                lane(
                    "Edit",
                    [
                        midi_clip("First", 0, 4),
                        midi_clip("Middle", 8, 12),
                        midi_clip("Last", 16, 20),
                    ],
                ),
                lane("Empty"),
            ],
        },
        {
            "name": "Bystander",
            "is_midi": True,
            "main": [midi_clip("Bystander main", 0, 8)],
            "lanes": [lane("By lane", [midi_clip("By clip", 0, 4)])],
        },
    ]


class FakeSet:
    """The Remote Script's view of a Set, with an undo stack."""

    def __init__(
        self,
        tracks=None,
        lag=0,
        old_script=False,
        identity_lies=None,
        identity_script=None,
        no_rename=False,
        rename_fails=None,
        rename_undoable=False,
        list_lies=None,
        page=None,
    ):
        self.page = page  # tracks per include_contents reply; None: a script without that option
        self.tracks = tracks if tracks is not None else standard_tracks()
        # What Song.View.detail_clip is: set by the UI when a clip is selected, never reset
        # (Live keeps the last selected clip when something else is selected).
        self.detail = None
        self.old_script = old_script  # a Remote Script without get_detail_clip_identity
        self.identity_lies = identity_lies  # (lane_index, clip_index) to report instead
        # one entry per read of the identity: None for the true answer, or a dict of fields that
        # replace it, or an Exception to raise
        self.identity_script = list(identity_script or [])
        self.identity_reads = 0
        self.no_rename = no_rename  # a script that names the clip but cannot rename a lane
        # which rename (1 = the temporary name, 2 = putting the name back) raises, or None
        self.rename_fails = rename_fails
        self.rename_undoable = rename_undoable  # a rename is a step of Live's undo history
        self.list_lies = list_lies  # callable(listing) -> listing, after a rename
        self.renames = []
        self.undo_stack = []
        self.lag = lag  # reads that still show the old Set after a change
        self.transport = {
            "is_playing": False,
            "loop_start": 0.0,
            "loop_length": 480.0,
            "signature_numerator": 4,
            "signature_denominator": 4,
        }
        self._stale = None
        self._stale_reads = 0
        self.calls = []

    # -- model
    def snapshot(self):
        return copy.deepcopy(self.tracks)

    def remember(self):
        self.undo_stack.append(self.snapshot())

    def changed(self, previous):
        if self.lag:
            self._stale, self._stale_reads = previous, self.lag

    def undo(self):
        if not self.undo_stack:
            return False
        previous = self.snapshot()
        self.tracks = self.undo_stack.pop()
        self.changed(previous)
        return True

    @staticmethod
    def _lanes(track):
        return [
            {
                "lane_index": a,
                "name": ln["name"],
                "clips": [dict(lane_clip(c), clip_index=b) for b, c in enumerate(ln["clips"])],
            }
            for a, ln in enumerate(track["lanes"])
        ]

    def _view(self):
        if self._stale is not None and self._stale_reads > 0:
            return self._stale
        return self.tracks

    # -- the socket
    def identity(self):
        """The reply of get_detail_clip_identity for the clip the UI selected last."""
        reply = {
            "has_detail_clip": self.detail is not None,
            "is_take_lane_clip": False,
            "found": False,
            "matches": 0,
            "track_index": None,
            "lane_index": None,
            "clip_index": None,
            "name": None,
            "start": None,
            "end": None,
        }
        if not self.no_rename:
            reply["features"] = ["take_lane_rename"]
        detail = self.detail
        if detail is None:
            return reply
        reply["name"], reply["start"], reply["end"] = detail["name"], detail["start"], detail["end"]
        if detail["kind"] == "take":
            reply.update(
                is_take_lane_clip=True,
                found=True,
                matches=1,
                track_index=detail["track_index"],
                lane_index=detail["lane_index"],
                clip_index=detail["clip_index"],
            )
            if self.identity_lies is not None:
                reply["lane_index"], reply["clip_index"] = self.identity_lies
        return reply

    def send_command(self, name, params=None):
        params = dict(params or {})
        self.calls.append((name, params))
        if name == "set_take_lane_name":
            if self.old_script or self.no_rename:
                raise RuntimeError("Unknown command: set_take_lane_name")
            self.renames.append(dict(params))
            if self.rename_fails == len(self.renames):
                raise RuntimeError("Live refused the rename")
            lane_ = self.tracks[params["track_index"]]["lanes"][params["lane_index"]]
            if lane_["name"] != params["expect_lane_name"]:
                raise RuntimeError(
                    f"Take lane {params['lane_index']} is named '{lane_['name']}', "
                    f"not '{params['expect_lane_name']}'"
                )
            if self.rename_undoable:
                self.remember()
            lane_["name"] = params["name"]
            return {
                "track_index": params["track_index"],
                "lane_index": params["lane_index"],
                "name": lane_["name"],
            }
        if name == "get_detail_clip_identity":
            if self.old_script:
                raise RuntimeError("Unknown command: get_detail_clip_identity")
            n, self.identity_reads = self.identity_reads, self.identity_reads + 1
            scripted = self.identity_script[n] if n < len(self.identity_script) else None
            if isinstance(scripted, Exception):
                raise scripted
            return {**self.identity(), **(scripted or {})}
        view = self._view()
        if name == "list_tracks":
            return {
                "tracks": [
                    {"index": i, "name": t["name"], "kind": "midi"} for i, t in enumerate(view)
                ]
            }
        if name == "get_arrangement_info":
            if self._stale_reads > 0:
                self._stale_reads -= 1
            index = params["track_index"]
            rows = []
            for i, t in enumerate(view):
                if index not in (-1, i):
                    continue
                clips = []
                for j, c in enumerate(t["main"]):
                    info = {k: v for k, v in c.items() if k != "notes"}
                    info["index"] = j
                    clips.append(info)
                rows.append(
                    {
                        "index": i,
                        "name": t["name"],
                        "is_midi": t["is_midi"],
                        "is_audio": not t["is_midi"],
                        "is_group_track": False,
                        "arrangement_clips": clips,
                        "clip_count": len(clips),
                    }
                )
            reply = {"transport": dict(self.transport), "tracks": rows}
            if self.page and params.get("include_contents"):
                start = params["from_index"]
                reply["tracks"] = rows = rows[start : start + self.page]
                end = start + self.page
                reply["next_index"] = end if end < len(view) else None
                for row in rows:
                    track = view[row["index"]]
                    for info, clip in zip(row["arrangement_clips"], track["main"]):
                        if clip["is_midi"]:
                            info["notes"] = copy.deepcopy(clip["notes"])
                    row["take_lanes"] = self._lanes(track)
            return reply
        if name == "get_arrangement_clip_notes":
            clip = view[params["track_index"]]["main"][params["clip_index"]]
            return {
                "track": view[params["track_index"]]["name"],
                "notes": copy.deepcopy(clip["notes"]),
            }
        if name == "get_take_lanes":
            i = params["track_index"]
            listing = {
                "track_index": i,
                "take_lanes": self._lanes(view[i]),
            }
            if self.list_lies and self.renames:
                listing = self.list_lies(listing)
            return listing
        raise AssertionError(f"unexpected command {name}")


PT_PER_BEAT = 4.69
X0 = 419.0
LANE_H = 63.0
SCROLL_PT = 26.0


def fmt_bars(beat):
    """A beat as Live prints a position in 4/4: bar, then .beat and .sixteenth when not 1."""
    sixteenths = int(beat * 4)
    bar, rest = divmod(sixteenths, 16)
    bt, sixteenth = divmod(rest, 4)
    if sixteenth:
        return f"{bar + 1}.{bt + 1}.{sixteenth + 1}"
    return str(bar + 1) if bt == 0 else f"{bar + 1}.{bt + 1}"


class FakeTakeLaneUI(FakeUI):
    """Live's UI as the take-lane ops see it, acting on a FakeSet.

    It models what was observed on Live 12.4.16: the Arrangement Editor's title is the only
    description of the selection; a click on a take-lane clip's header strip selects that clip, a
    click in its body only moves the insert marker; the Edit menu's Delete and a lane header's
    menu delete the selection; the Device View makes the editor 61 pt tall instead of 308; the
    lanes can be scrolled out of view. UI order of the lanes is the API's, or reversed with
    ``reverse_lanes``. Knobs make an action go wrong: ``select_lands_on`` makes the selection one
    of main_clip, time_range, track, two, nothing, other_lane, other_clip or unreadable;
    ``delete_does`` makes the delete remove more or something else.
    """

    def __init__(
        self,
        model,
        track="Test",
        lanes_shown=False,
        reverse_lanes=False,
        select_lands_on=None,
        delete_does=None,
        undo_works=True,
        show_fails=False,
        restore_fails=False,
        deselect_fails=False,
        undo_menu="Undo Delete Clip(s)",
        device_view=True,
        scroll=0,
        scroll_dir=1,
        selected_on="Bystander",
        markers_missing=False,
        click_offset=0.0,
        selected_lane=None,
        selection_restore_fails=False,
        ui_names_hook=None,
        selected_text=None,
        scroll_range=None,
        **state,
    ):
        self.model = model
        self.track = track
        self.lanes_shown = lanes_shown
        self.reverse_lanes = reverse_lanes
        self.select_lands_on = select_lands_on
        self.delete_does = delete_does
        self.undo_works = undo_works
        self.show_fails = show_fails
        self.restore_fails = restore_fails
        self.deselect_fails = deselect_fails
        self.undo_menu = undo_menu
        self.device_view = device_view
        self.scroll_range = scroll_range  # (lowest, highest) scroll position, or None
        self.scroll_dir = scroll_dir  # 1: a positive wheel line moves the rows up, -1: down
        self.scroll = scroll  # lines the lanes are scrolled up out of view
        self.markers_missing = markers_missing
        self.click_offset = click_offset  # pt the real click lands away from the point asked for
        self.selected_on = selected_on  # the track selected when the call starts
        self.sel = {"kind": "track", "track": selected_on}
        if selected_lane:
            self.sel = {"kind": "lane", "lane": selected_lane}
        if selected_text:
            self.sel = {"kind": "text", "text": selected_text}
        self.selection_restore_fails = selection_restore_fails
        self.ui_names_hook = ui_names_hook  # callable(names) -> the names the headers show
        self.shown_before = lanes_shown
        self.device_before = device_view
        self.scroll_before = scroll
        self.deleted = []
        self.undos = 0
        self.clicks_at = []
        self.nav_log = []
        self.open_menus = 0
        super().__init__(**state)

    # -- the model's track
    def _track(self):
        return next(t for t in self.model.tracks if t["name"] == self.track)

    def _number(self, name=None):
        return [t["name"] for t in self.model.tracks].index(name or self.track) + 1

    def _ui_names(self):
        names = [ln["name"] for ln in self._track()["lanes"]]
        names = list(reversed(names)) if self.reverse_lanes else names
        return self.ui_names_hook(names) if self.ui_names_hook else names

    def _api_index(self, position):
        n = len(self._track()["lanes"])
        return n - 1 - position if self.reverse_lanes else position

    def _frame(self):
        return {"x": X0, "y": 172.0, "w": 702.0, "h": 61.0 if self.device_view else 308.0}

    def _main_row(self):
        frame = self._frame()
        return {"x": 1123.0, "y": frame["y"] + frame["h"] - 21.0, "w": 116.0, "h": 21.0}

    def _shift(self):
        return -self.scroll_dir * self.scroll * SCROLL_PT

    def _row(self, position):
        return {"x": 1123.0, "y": 190.0 + position * 65.0 + self._shift(), "w": 116.0, "h": LANE_H}

    def _track_row(self, name):
        # another track: below the editor until it is scrolled to
        y = 81.0 if name == self.track else 500.0
        return {"x": 1123.0, "y": y + self._shift(), "w": 116.0, "h": 107.0}

    def _header_rows(self):
        return sum(1 + len(t["lanes"]) for t in self.model.tracks) + 1

    # -- the title
    def _where(self):
        total = len(self.model.tracks)
        sel = self.sel
        if sel["kind"] == "track":
            return f"selected on {sel['track']}, Track {self._number(sel['track'])} of {total}"
        lane_ = sel["lane"]
        if lane_ == "Lane" and "lane_idx" in sel:
            lane_ = str(sel["lane_idx"] + 1)  # Live words a default-named lane by its number
        owner = sel.get("in", self.track)
        return f"selected on Take Lane {lane_} in {owner}, Track {self._number(owner)} of {total}"

    def arrangement_title(self):
        if self.select_lands_on == "unreadable" and self.sel["kind"] in ("clip", "lane"):
            return None
        sel, total = self.sel, len(self.model.tracks)
        if sel["kind"] == "blank":
            return "Timeline, 1, selected on "
        if sel["kind"] == "text":
            return f"Timeline, 1 to 2, {sel['text']}"
        if sel["kind"] == "clip":
            t = f"Timeline, {fmt_bars(sel['start'])} to {fmt_bars(sel['end'])}, {self._where()}"
            return t + f", 1 selected clip: {sel['name'] or 'Untitled'}, Cursor at {fmt_bars(sel['end'])}"
        if sel["kind"] == "lane":
            return f"Timeline, 34, {self._where()}"
        if sel["kind"] == "main_clip":
            return (
                f"Timeline, 1 to 2, selected on {self.track}, Track {self._number()} of {total}, "
                f"1 selected clip: {sel['name'] or 'Untitled'}, Cursor at 2"
            )
        if sel["kind"] == "range":
            return (
                f"Timeline, {fmt_bars(sel['start'])} to {fmt_bars(sel['end'])}, selected on "
                f"{sel['lanes']} Lanes, 1 selected clip: {sel['name'] or 'Untitled'}, Cursor at "
                f"{fmt_bars(sel['end'])}, {self._where()}"
            )
        if sel["kind"] == "two":
            return (
                f"Timeline, {fmt_bars(sel['start'])} to {fmt_bars(sel['end'])}, {self._where()}, "
                f"2 selected clips: {sel['name'] or 'Untitled'}, other"
            )
        if sel["kind"] == "cursor":
            return f"Timeline, 4, {self._where()}, Selection at clip end {sel['name'] or 'Untitled'}"
        return f"Timeline, 34, {self._where()}"

    # -- ops
    def op_tl_state(self, track_name, occurrence):
        if track_name != self.track:
            other = next(t for t in self.model.tracks if t["name"] == track_name)
            names = [ln["name"] for ln in other["lanes"]]
            base = self._track_row(track_name)["y"]
            return {
                "ok": True,
                "track_found": True,
                "track_count": 1,
                "title": self.arrangement_title(),
                "frame": self._frame(),
                "main_row": self._main_row(),
                "lanes_shown": True,
                "lane_names": names,
                "track_row": self._track_row(track_name),
                "track_row_index": 9,
                "header_rows": self._header_rows(),
                "lane_rows": [
                    {"x": 1123.0, "y": base + 110.0 + i * 65.0, "w": 116.0, "h": LANE_H}
                    for i in range(len(names))
                ],
            }
        out = {
            "ok": True,
            "track_found": True,
            "track_count": 1,
            "title": self.arrangement_title(),
            "frame": self._frame(),
            "device_view": self.device_view,
            "lanes_shown": self.lanes_shown,
            "lane_names": self._ui_names(),
            "lane_rows": [self._row(i) for i in range(len(self._ui_names()))],
            "track_row": self._track_row(track_name),
            "track_row_index": 0,
            "header_rows": self._header_rows(),
            "main_row": self._main_row(),
            "loop_markers": {},
        }
        if not self.markers_missing:
            transport = self.model.transport
            out["loop_markers"] = {
                "start": {
                    "x": X0 + transport["loop_start"] * PT_PER_BEAT,
                    "y": 142.0,
                    "w": 14.0,
                    "h": 94.0,
                },
                "end": {
                    "x": X0
                    + (transport["loop_start"] + transport["loop_length"]) * PT_PER_BEAT
                    - 12.0,
                    "y": 142.0,
                    "w": 14.0,
                    "h": 94.0,
                },
            }
        return out

    def op_tl_show(self, track_name, occurrence, on):
        if not self._track()["lanes"]:
            return {"ok": False, "error": "the track has no 'Show/Hide Take Lanes' checkbox"}
        if self.show_fails:
            return {"ok": False, "error": "the Show/Hide Take Lanes checkbox did not change"}
        if self.restore_fails and on == self.shown_before:
            return {"ok": True}
        self.lanes_shown = on
        return {"ok": True}

    def op_tl_view(self, track_name, occurrence, device):
        if self.restore_fails and device == self.device_before:
            return {"ok": True}
        self.device_view = device
        return {"ok": True, "now": device}

    def op_tl_scroll(self, track_name, occurrence, lines, row=None):
        self.scroll += lines
        if self.scroll_range:
            self.scroll = max(self.scroll_range[0], min(self.scroll_range[1], self.scroll))
        return {"ok": True, "scrolled": lines, "row": self._track_row(track_name)}

    def op_tl_close_menu(self, track_name, occurrence):
        return {"ok": True, "menu_closed": True}

    def _detail(self, kind, lane_index=None, clip_index=None, clip=None):
        """Song.View.detail_clip follows a selected clip, a main-lane or a take-lane one."""
        if clip is None:
            return
        self.model.detail = {
            "kind": kind,
            "track_index": self._number() - 1,
            "lane_index": lane_index,
            "clip_index": clip_index,
            "name": clip["name"],
            "start": clip["start_time"],
            "end": clip["end_time"],
        }

    def _select_item(self, position, clip=None):
        track = self._track()
        lane_index = self._api_index(position)
        lane_ = track["lanes"][lane_index]
        mode = self.select_lands_on
        if mode == "main_clip":
            self.sel = {"kind": "main_clip", "name": track["main"][0]["name"]}
            self._detail("main", clip=track["main"][0])
            return
        if mode == "time_range":
            c = clip or {"name": "x", "start_time": 0.0, "end_time": 4.0}
            self.sel = {
                "kind": "range",
                "name": c["name"],
                "start": c["start_time"],
                "end": c["end_time"],
                "lanes": 12,
                "lane": lane_["name"],
            }
            return
        if mode == "track":
            self.sel = {"kind": "track", "track": self.track}
            return
        if mode == "other_lane":
            lane_index = (lane_index + 1) % len(track["lanes"])
            lane_ = track["lanes"][lane_index]
        lane_name = lane_["name"]
        if clip is None:
            self.sel = (
                {"kind": "cursor", "lane": lane_name, "lane_idx": lane_index, "name": "x"}
                if mode == "nothing"
                else {"kind": "lane", "lane": lane_name, "lane_idx": lane_index}
            )
            return
        if mode == "other_clip":
            clip = next(
                c
                for c in lane_["clips"]
                if (c["name"], c["start_time"], c["end_time"])
                != (clip["name"], clip["start_time"], clip["end_time"])
            )
        clip_index = next((i for i, c in enumerate(lane_["clips"]) if c is clip or c == clip), None)
        base = {"lane": lane_name, "lane_idx": lane_index, "clip_idx": clip_index}
        if mode == "nothing":
            self.sel = {"kind": "cursor", "name": clip["name"], **base}
        elif mode == "two":
            self.sel = {
                "kind": "two",
                "name": clip["name"],
                "start": clip["start_time"],
                "end": clip["end_time"],
                **base,
            }
        else:
            self.sel = {
                "kind": "clip",
                "name": clip["name"],
                "start": clip["start_time"],
                "end": clip["end_time"],
                **base,
            }
            if clip_index is not None:
                self._detail("take", lane_index, clip_index, clip)

    def op_tl_click(self, track_name, occurrence, x, y):
        frame = self._frame()
        if not (
            frame["x"] <= x <= frame["x"] + frame["w"]
            and frame["y"] <= y <= frame["y"] + frame["h"]
        ):
            return {"ok": False, "error": "the click point is not inside the Arrangement Editor"}
        self.focus_group = "Arrangement"
        self.clicks_at.append((x, y))
        actual_x = x + self.click_offset
        for position in range(len(self._ui_names())):
            row = self._row(position)
            if not (row["y"] <= y < row["y"] + row["h"]):
                continue
            beat = (actual_x - X0) / PT_PER_BEAT
            for clip in self._track()["lanes"][self._api_index(position)]["clips"]:
                if clip["start_time"] <= beat <= clip["end_time"]:
                    if y - row["y"] < 14.0:
                        self._select_item(position, clip)
                    else:
                        self.sel = {
                            "kind": "cursor",
                            "lane": self._track()["lanes"][self._api_index(position)]["name"],
                            "lane_idx": self._api_index(position),
                            "name": clip["name"],
                        }
                    return {"ok": True, "clicked": [x, y]}
            self.sel = {
                "kind": "lane",
                "lane": self._track()["lanes"][self._api_index(position)]["name"],
                "lane_idx": self._api_index(position),
            }
            return {"ok": True, "clicked": [x, y]}
        return {"ok": True, "clicked": [x, y]}

    def op_tl_select_lane(self, track_name, occurrence, lane_position, lane_name):
        self.focus_group = "Arrangement"
        if track_name != self.track:
            self.sel = {"kind": "lane", "lane": lane_name, "in": track_name}
        else:
            self._select_item(lane_position)
        return {"ok": True, "menu_closed": True}

    def op_tl_select_track(self, track_name, occurrence):
        if not self.selection_restore_fails:
            self.sel = {"kind": "track", "track": track_name}
        return {"ok": True, "menu_closed": True}

    def op_tl_selection(self, track_name, occurrence):
        deletable = self.sel["kind"] in ("clip", "main_clip", "range", "two", "track", "blank")
        return {"ok": True, "title": self.arrangement_title(), "delete_enabled": deletable}

    def op_tl_deselect(self, track_name, occurrence):
        if not self.deselect_fails:
            lane_ = self.sel.get("lane")
            if self.sel["kind"] not in ("blank", "text"):
                self.sel = (
                    {"kind": "lane", "lane": lane_}
                    if lane_
                    else {"kind": "track", "track": self.track}
                )
        return {"ok": True}

    def op_tl_delete(self, track_name, occurrence, kind, lane_position, lane_name, expect_title):
        if self.arrangement_title() != expect_title:
            return {"ok": False, "error": "the selection changed before the delete"}
        sel = dict(self.sel)
        self.deleted.append(sel)
        self.model.remember()
        previous = self.model.snapshot()
        track = self._track()
        do = self.delete_does
        if do == "nothing":
            self.model.undo_stack.pop()
        else:
            if sel["kind"] == "lane":
                del track["lanes"][sel["lane_idx"]]
            elif sel["kind"] in ("clip", "two"):
                lane_ = track["lanes"][sel["lane_idx"]]
                hit = sel["clip_idx"]
                keep = [c for i, c in enumerate(lane_["clips"]) if i != hit]
                if do == "wrong_clip":
                    keep = [lane_["clips"][hit]]
                if do == "two_clips":
                    keep = keep[1:]
                lane_["clips"] = keep
            elif sel["kind"] == "main_clip":
                track["main"] = [c for c in track["main"] if c["name"] != sel["name"]]
            elif sel["kind"] == "range":
                for t in self.model.tracks:
                    t["main"] = []
            if do == "also_main":
                track["main"] = []
        self.model.changed(previous)
        self.sel = (
            {"kind": "blank"} if sel["kind"] == "lane" else {"kind": "track", "track": self.track}
        )
        return {"ok": True, "sent": "Edit > Delete"}

    def op_tl_undo(self, track_name, occurrence, expect):
        if expect not in self.undo_menu:
            return {
                "ok": False,
                "error": f"the Undo item reads {self.undo_menu!r}, not an undo of a {expect}",
            }
        self.undos += 1
        if self.undo_works:
            self.model.undo()
        return {"ok": True, "clicked": self.undo_menu}

    def op_menu(self, path):
        if path[0] == "Navigate" and path[1] in ("Arrangement View", "Session View"):
            self.nav_log.append(path[1])
            self.focus_group = path[1].split()[0]
            return {"ok": True, "clicked": path[1]}
        return super().op_menu(path)

    def tl_ops(self):
        return [c["op"] for c in self.calls if c["op"].startswith("tl_")]
