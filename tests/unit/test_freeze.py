"""No Live socket or UI: exercise the sequential freeze safety logic with fakes."""

import copy
import threading

import pytest

from MCP_Server import connection, live_freeze, live_ui_state
from tests.unit.ui_fakes import FakeUI


def track(name="Track", **changes):
    value = {
        "name": name,
        "is_frozen": False,
        "can_be_frozen": True,
        "arm": False,
        "implicit_arm": False,
        "is_group_track": False,
        "arrangement_clip_count": 1,
        "clip_slots": [],
    }
    value.update(changes)
    return value


class Live:
    def __init__(self, tracks):
        self.tracks = tracks
        self.transport = {"is_playing": False, "record_mode": False, "session_record": False}
        self.calls = []
        self.polls = 0
        self.collision = None

    def send_command(self, command, params):
        self.calls.append((command, params))
        if command == "get_recording_status":
            self.polls += 1
            if self.collision == self.polls:
                self.transport["session_record"] = True
            return {"transport": self.transport.copy()}
        if command == "list_tracks":
            return {"tracks": [{"name": t["name"]} for t in self.tracks]}
        if command == "get_track_info":
            return copy.deepcopy(self.tracks[params["track_index"]])
        if command == "get_selected_track":
            return {"selected_track": self.selected}
        if command == "select_track":
            i = params["track_index"]
            self.selected = {"index": i, "name": self.tracks[i]["name"]}
            return {"selected_track": self.selected}
        raise AssertionError(command)


class Menu:
    def __init__(self, live, effect=True, fail_first=False):
        self.live, self.effect, self.fail_first = live, effect, fail_first
        self.opens = []
        self.presses = []
        self.closed = False

    def open(self, name, occurrence, count, title):
        self.opens.append((name, occurrence, count, title))
        if self.fail_first and len(self.opens) == 1:
            return "NOT_OPEN"
        return "OK"

    def press(self, title):
        self.presses.append(title)
        if self.effect:
            index = [p["track_index"] for c, p in self.live.calls if c == "select_track"][-1]
            self.live.tracks[index]["is_frozen"] = title == "Freeze Track"

    def close(self):
        self.closed = True


def execute(tracks, indices=None, freeze=True, live=None, menu=None, timeout=10):
    live = live or Live(tracks)
    menu = menu or Menu(live)
    now = [0]

    def sleep(seconds):
        now[0] += seconds

    result = live_freeze.run(
        indices or [1],
        freeze,
        timeout,
        live=live,
        menu=menu,
        guard=lambda: None,
        sleep=sleep,
        clock=lambda: now[0],
    )
    return result, live, menu


@pytest.mark.parametrize("flag", ["is_playing", "record_mode", "session_record"])
def test_transport_refuses(flag):
    live = Live([track()])
    live.transport[flag] = True
    out, _, menu = execute([], live=live)
    assert not out["ok"] and flag in out["stopped"] and not menu.opens


@pytest.mark.parametrize(
    "changes,reason",
    [
        ({"arm": True}, "armed"),
        ({"implicit_arm": True}, "armed"),
        ({"is_group_track": True}, "group"),
        ({"is_frozen": True}, "already"),
        ({"can_be_frozen": False}, "cannot be frozen"),
        ({"arrangement_clip_count": 0}, "no clips"),
    ],
)
def test_skips(changes, reason):
    out, _, menu = execute([track(**changes)])
    assert out["ok"] and reason in out["results"][0]["reason"] and not menu.opens


def test_freeze_then_unfreeze_and_duplicate_occurrence():
    live = Live([track("same"), track("same"), track("empty", arrangement_clip_count=0)])
    out, _, menu = execute([], [1, 2, 3], live=live)
    assert out["ok"] and [r["status"] for r in out["results"]] == [
        "completed",
        "completed",
        "skipped",
    ]
    assert [call[1] for call in menu.opens] == [1, 2]
    out, _, _ = execute([], [1, 2], freeze=False, live=live)
    assert out["ok"] and all(not r["frozen"] for r in out["results"])


def test_menu_retry():
    live = Live([track()])
    menu = Menu(live, fail_first=True)
    out, _, _ = execute([], live=live, menu=menu)
    assert out["ok"] and len(menu.opens) == 2 and out["results"][0]["seconds"] == 3


def test_timeout_is_error():
    live = Live([track()])
    out, _, _ = execute([], live=live, menu=Menu(live, effect=False), timeout=4)
    assert (
        not out["ok"] and out["results"][0]["status"] == "error" and "timed out" in out["stopped"]
    )


def test_recording_collision_stops_before_next_track():
    live = Live([track("a"), track("b")])
    live.collision = 6
    out, _, menu = execute([], [1, 2], live=live, menu=Menu(live, effect=False))
    assert not out["ok"] and "session_record" in out["stopped"]
    assert len(out["results"]) == 1 and len(menu.presses) == 1


@pytest.mark.parametrize(
    "names", [["Kick", "Kick Sub"], ["Snare", "Snare Bottom"], ["Bass", "bass DI"]]
)
def test_name_prefix_of_another_track_is_frozen(names):
    out, _, menu = execute([track(n) for n in names])
    assert out["ok"] and out["results"][0]["status"] == "completed"
    assert menu.opens == [(names[0], 1, 1, "Freeze Track")]


def test_status_suffix_collision_refused():
    out, _, menu = execute([track("Kick"), track("Kick, Sub")])
    assert not out["ok"] and "ambiguous" in out["stopped"] and not menu.opens


def test_recording_starts_before_press_closes_menu():
    live = Live([track()])
    live.collision = 5
    out, _, menu = execute([], live=live)
    assert not out["ok"] and menu.closed and not menu.presses


def test_missing_freeze_capability_refuses():
    out, _, menu = execute([track(can_be_frozen=None)])
    assert not out["ok"] and "can_be_frozen unavailable" in out["stopped"] and not menu.opens


def test_unfrozen_is_skipped():
    out, _, menu = execute([track()], freeze=False)
    assert out["ok"] and "already unfrozen" in out["results"][0]["reason"] and not menu.opens


def test_connection_loss_reports_attempted_track():
    live = Live([track()])
    send = live.send_command

    def disconnected(command, params):
        if command == "get_track_info":
            raise ConnectionError("socket lost")
        return send(command, params)

    live.send_command = disconnected
    out, _, menu = execute([], live=live)
    assert not out["ok"] and "socket lost" in out["stopped"] and not menu.opens
    assert out["results"][0]["status"] == "error"


def test_menu_failure_stops_without_press():
    live = Live([track()])

    class FailedMenu(Menu):
        def open(self, name, occurrence, count, title):
            self.opens.append((name, occurrence, count, title))
            return "NOT_OPEN"

    menu = FailedMenu(live)
    out, _, _ = execute([], live=live, menu=menu)
    assert not out["ok"] and "context menu failed" in out["stopped"]
    assert len(menu.opens) == 2 and not menu.presses


def test_transient_socket_failure_is_retried():
    live = Live([track()])
    send = live.send_command
    failures = [2]

    def flaky(command, params):
        if command == "get_track_info" and failures[0]:
            failures[0] -= 1
            raise ConnectionError("busy")
        return send(command, params)

    live.send_command = flaky
    out, _, _ = execute([], live=live)
    assert out["ok"] and failures[0] == 0 and out["results"][0]["seconds"] == 10


def test_progress_reports_each_completed_or_skipped_track():
    live = Live([track("a"), track("b", is_frozen=True)])
    menu = Menu(live)
    calls = []
    out = live_freeze.run(
        [1, 2],
        True,
        live=live,
        menu=menu,
        guard=lambda: None,
        progress=lambda *args: calls.append(args),
    )
    assert out["ok"]
    assert [(done, total, item["status"]) for done, total, item in calls] == [
        (1, 2, "completed"),
        (2, 2, "skipped"),
    ]


def live_error(message):
    try:
        raise connection.LiveCommandError(message)
    except connection.LiveCommandError as e:
        try:
            raise connection.AbletonError(f"Communication error with Ableton: {message}") from e
        except connection.AbletonError as wrapped:
            return wrapped


@pytest.mark.parametrize(
    "error,retried",
    [
        (live_error("Unknown command: select_track"), False),
        (connection.LiveCommandError("Track index out of range"), False),
        (live_error("Timeout waiting for operation to complete"), True),
        (connection.AbletonError("Communication error with Ableton: No data received"), True),
        (TimeoutError("timed out"), True),
    ],
)
def test_only_transport_failures_are_retried(error, retried):
    live = Live([track()])
    send = live.send_command
    failures = [1]

    def failing(command, params):
        if command == "select_track" and failures[0]:
            failures[0] -= 1
            raise error
        return send(command, params)

    live.send_command = failing
    out, _, menu = execute([], live=live)
    assert out["ok"] is retried
    assert len([c for c, _ in live.calls if c == "select_track"]) == (1 if retried else 0)
    if not retried:
        assert str(error) in out["stopped"] and out["results"][0]["seconds"] == 0
        assert not menu.opens


def test_other_threads_cannot_drive_ui_during_a_run():
    live = Live([track()])
    seen = {}

    def other_thread():
        try:
            live_ui_state.require_safe_to_drive(FakeUI())
        except live_ui_state.UnsafeUIState as e:
            seen["ui"] = str(e)
        second = Live([track()])
        seen["second"] = live_freeze.run(
            [1], True, live=second, menu=Menu(second), guard=lambda: None
        )["stopped"]

    class Watching(Menu):
        def press(self, title):
            worker = threading.Thread(target=other_thread)
            worker.start()
            worker.join()
            seen["own"] = live_ui_state.require_safe_to_drive(FakeUI())["ok"]
            super().press(title)

    out, _, _ = execute([], live=live, menu=Watching(live))
    assert out["ok"] and seen["own"] is True
    assert seen["ui"] == seen["second"] == live_ui_state.UI_CLAIMED
    after = []
    worker = threading.Thread(
        target=lambda: after.append(live_ui_state.require_safe_to_drive(FakeUI())["ok"])
    )
    worker.start()
    worker.join()
    assert after == [True]
