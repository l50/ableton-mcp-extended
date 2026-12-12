"""Freeze tracks through Live's context menu, checking transport throughout."""

from __future__ import annotations

import contextlib
import subprocess
import time
from typing import Any

from MCP_Server import connection, live_ui_state, remote_script_compat


class FreezeError(Exception):
    """A freeze operation could not safely continue."""


# Opening and pressing are separate so the transport is checked between them.
_OPEN = r"""
on run argv
 tell application "Live" to activate
 delay 0.3
 tell application "System Events" to tell process "Live"
  set candidates to {}
  repeat with w in windows
   try
    set o to outline 1 of group "Arrangement" of group 1 of w
    set end of candidates to o
   end try
  end repeat
  if (count of candidates) is not 1 then return "ERROR: Arrangement outline not unique or unavailable"
  set rs to {}
  considering case
   repeat with r in rows of item 1 of candidates
    try
     set nm to name of r as text
     if nm is (item 1 of argv) or nm starts with ((item 1 of argv) & ", ") then set end of rs to contents of r
    end try
   end repeat
  end considering
  set n to (item 2 of argv) as integer
  if (count of rs) is not ((item 3 of argv) as integer) then return "ERROR: track rows differ from API"
  perform action "AXShowMenu" of item n of rs
  delay 0.8
  repeat with w in windows
   try
    set nm to name of w as text
    if nm is "" or nm is "missing value" then
     set mis to (menu items of group 1 of group 1 of w whose title starts with (item 4 of argv))
     if (count of mis) is 1 then
      set mt to title of item 1 of mis as text
      if mt is (item 4 of argv) or mt starts with ((item 4 of argv) & ",") then return "OK"
      key code 53
      return "ERROR: multiple tracks selected"
     end if
    end if
   end try
  end repeat
  key code 53
  return "NOT_OPEN"
 end tell
end run
"""
_PRESS = r"""
on run argv
 tell application "System Events" to tell process "Live"
  repeat with w in windows
   try
    set nm to name of w as text
    if nm is "" or nm is "missing value" then
     set mis to (menu items of group 1 of group 1 of w whose title starts with (item 1 of argv))
     if (count of mis) is 1 then
      set mt to title of item 1 of mis as text
      if mt is not (item 1 of argv) and mt does not start with ((item 1 of argv) & ",") then return "ERROR: multiple tracks selected"
      perform action "AXPress" of item 1 of mis
      return "OK"
     end if
    end if
   end try
  end repeat
  return "ERROR: expected menu item unavailable"
 end tell
end run
"""
_CLOSE = 'tell application "System Events" to tell process "Live" to key code 53'


class Menu:
    def run(self, script: str, *args: str) -> str:
        p = subprocess.run(
            ["osascript", "-e", script, *args],
            capture_output=True,
            text=True,
            timeout=45,
            check=False,
        )
        if p.returncode:
            raise FreezeError(f"Accessibility failed (check macOS permissions): {p.stderr.strip()}")
        return p.stdout.strip()

    def open(self, name: str, occurrence: int, count: int, title: str) -> str:
        return self.run(_OPEN, name, str(occurrence), str(count), title)

    def press(self, title: str) -> None:
        reply = self.run(_PRESS, title)
        if reply != "OK":
            raise FreezeError(reply)

    def close(self) -> None:
        self.run(_CLOSE)


def run(
    track_indices: list[int],
    freeze: bool,
    timeout: float = 300,
    *,
    live: Any = None,
    menu: Any = None,
    guard: Any = None,
    sleep: Any = time.sleep,
    clock: Any = time.monotonic,
    progress: Any = None,
    claim: Any = None,
) -> dict[str, Any]:
    """Run sequentially; stop on transport change, timeout, or lost connection.

    Indices are 1-based. Target names and their occurrence are captured before any
    mutation and resolved again at each stage. Duplicate names cannot be tracked
    across a change in their count, so such a change is refused. ``claim`` is
    the caller's ``live_ui_state.claim_ui`` token, which the UI guard accepts.
    """
    result: dict[str, Any] = {"ok": False, "results": [], "stopped": None}
    tool = "freeze_tracks" if freeze else "unfreeze_tracks"
    refused = remote_script_compat.refusal(tool)
    if refused:
        result["stopped"] = refused
        return result
    menu = menu or Menu()
    guard = guard or (lambda: live_ui_state.require_safe_to_drive(claim=claim))

    def send(command: str, params: dict | None = None) -> Any:
        for attempt in range(12):
            try:
                return (live or connection.get_ableton_connection()).send_command(
                    command, params or {}
                )
            except (connection.AbletonError, OSError) as exc:
                reported = exc if isinstance(exc, connection.LiveCommandError) else exc.__cause__
                if attempt == 11 or (
                    isinstance(reported, connection.LiveCommandError)
                    and not str(reported).startswith("Timeout waiting")
                ):
                    raise
                sleep(5)
        raise FreezeError("Live did not respond")

    def safe_transport() -> None:
        status = send("get_recording_status").get("transport", {})
        for key in ("is_playing", "record_mode", "session_record"):
            if status.get(key) is None:
                raise FreezeError(f"transport {key} unavailable")
            if status[key]:
                raise FreezeError(f"transport {key} is on; stopped")

    def names() -> list[str]:
        rows = send("list_tracks", {"include_returns": False, "include_master": False})["tracks"]
        return [row["name"] for row in rows]

    def resolve(target: dict[str, Any]) -> tuple[int, int]:
        current = names()
        matches = [i for i, name in enumerate(current) if name == target["name"]]
        # A row matches its exact name or the name plus a ", <status>" suffix.
        suffixed = [name for name in current if name.startswith(target["name"] + ", ")]
        if len(matches) != target["count"] or suffixed:
            raise FreezeError(f"track identity for {target['name']!r} is ambiguous or changed")
        return matches[target["occurrence"] - 1], len(matches)

    def info(target: dict[str, Any]) -> tuple[int, dict]:
        index, _ = resolve(target)
        row = send("get_track_info", {"track_index": index})
        if row.get("name") != target["name"]:
            raise FreezeError("track changed while resolving it")
        return index, row

    entry = None

    def report(item: dict[str, Any]) -> None:
        if progress is not None:
            progress(len(result["results"]), len(track_indices), dict(item))

    try:
        if not isinstance(track_indices, list) or any(
            type(i) is not int or i < 1 for i in track_indices
        ):
            raise FreezeError("track_indices must be a list of 1-based integers")
        if len(set(track_indices)) != len(track_indices):
            raise FreezeError("duplicate track indices")
        if (
            isinstance(timeout, bool)
            or not isinstance(timeout, (int, float))
            or not 0 < timeout <= 3600
        ):
            raise FreezeError("timeout must be between 0 and 3600 seconds")
        safe_transport()
        guard()
        initial = names()
        targets = []
        for n in track_indices:
            if n > len(initial):
                raise FreezeError(f"track {n} does not exist")
            name = initial[n - 1]
            targets.append(
                {
                    "index": n,
                    "name": name,
                    "occurrence": initial[:n].count(name),
                    "count": initial.count(name),
                }
            )
        for target in targets:
            start = clock()
            entry = {
                "track_index": target["index"],
                "name": target["name"],
                "frozen": None,
                "seconds": 0,
                "status": "error",
            }
            result["results"].append(entry)
            safe_transport()
            guard()
            index, row = info(target)
            state = row.get("is_frozen")
            if state is None:
                raise FreezeError("is_frozen unavailable")
            entry["frozen"] = bool(state)
            reason = None
            if bool(state) == freeze:
                reason = "already frozen" if freeze else "already unfrozen"
            elif row.get("arm") or row.get("implicit_arm"):
                reason = "track is armed"
            elif row.get("is_group_track"):
                reason = "group track"
            elif freeze:
                if row.get("can_be_frozen") is None:
                    raise FreezeError(
                        remote_script_compat.stale_message(tool, ["the can_be_frozen track field"])
                    )
                if not row["can_be_frozen"]:
                    reason = "Live reports track cannot be frozen"
                elif row.get("arrangement_clip_count") == 0 and not any(
                    slot.get("has_clip") for slot in row.get("clip_slots", [])
                ):
                    reason = "track has no clips"
            if reason:
                entry.update(status="skipped", reason=reason, seconds=round(clock() - start, 2))
                report(entry)
                continue
            selected = send("select_track", {"track_index": index}).get("selected_track", {})
            if selected.get("index") != index or selected.get("name") != target["name"]:
                raise FreezeError("Live did not confirm selected track")
            index2, count = resolve(target)
            if index2 != index:
                raise FreezeError("track moved after selection")
            title = "Freeze Track" if freeze else "Unfreeze Track"
            for attempt in range(2):
                safe_transport()
                opened = menu.open(target["name"], target["occurrence"], count, title)
                if opened == "OK":
                    break
                if opened != "NOT_OPEN" or attempt:
                    raise FreezeError(f"context menu failed: {opened}")
                sleep(3)
                index2, count = resolve(target)
                if index2 != index:
                    raise FreezeError("track moved after selection")
            try:
                safe_transport()
                index2, _ = resolve(target)
                if index2 != index:
                    raise FreezeError("track moved before menu press")
                selected = send("get_selected_track").get("selected_track", {})
                if selected.get("index") != index or selected.get("name") != target["name"]:
                    raise FreezeError("selected track changed before menu press")
                safe_transport()
                menu.press(title)
            except Exception:
                with contextlib.suppress(Exception):
                    menu.close()
                raise
            while True:
                safe_transport()
                _, row = info(target)
                if row.get("is_frozen") is None:
                    raise FreezeError("is_frozen unavailable during poll")
                entry["frozen"] = bool(row["is_frozen"])
                if entry["frozen"] == freeze:
                    entry.update(status="completed", seconds=round(clock() - start, 2))
                    report(entry)
                    break
                if clock() - start >= timeout:
                    raise FreezeError(f"timed out after {timeout} seconds waiting for freeze state")
                sleep(2)
        result["ok"] = True
    except Exception as exc:
        result["stopped"] = str(exc)
        if entry is not None and entry["status"] == "error":
            entry.update(reason=str(exc), seconds=round(clock() - start, 2))
            report(entry)
    return result
