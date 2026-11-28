"""The JXA ops the time-edit tools add: ``menu_item`` and ``arrangement_editor``.

They run the real script under Node against the fake System Events of
test_jxa_ui_state.py (laid out as Live 12.4 was observed), so nothing reaches
osascript or a screen. Both are read-only: no test below lets one press or
click anything.
"""

import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))

from tests.unit.test_jxa_ui_state import (  # noqa: E402
    NODE,
    control_bar,
    drive,
    group,
)

pytestmark = pytest.mark.skipif(NODE is None, reason="node is not installed")

TITLE = "Timeline, 5.2 to 6.1, selected on 9 Tracks, 4 selected clips in 4 tracks: a, b, Cursor at 6"


def editor(title=TITLE, value=None):
    return {"role": "AXStaticText", "description": "Arrangement Editor", "name": title,
            "value": title if value is None else value}


def window(arrangement_kids=None, arrangement_name="Arrangement", with_control=True):
    kids = [control_bar()] if with_control else []
    kids += [group("Browser"), group(arrangement_name, arrangement_kids if arrangement_kids is not None
                                     else [editor(), group("Arrangement Controls")]),
             group("Mixer")]
    return {"role": "AXWindow", "subrole": "AXStandardWindow", "name": "Song",
            "kids": [group("", kids)]}


EDIT = [{"name": "Select Loop", "enabled": True}, {"name": "Delete", "enabled": False},
        {"name": "Delete Time", "enabled": True}, {"name": "Cut Time", "enabled": False},
        {"name": "Paste Time", "enabled": False}, {"name": "", "enabled": False}]
CREATE = [{"name": "Insert Audio Track", "enabled": True},
          {"name": "Insert Silence...", "enabled": True}]


def item(menu, name, menus=None):
    world = {"windows": [window()], "menus": menus or {"Edit": EDIT, "Create": CREATE}}
    return drive("menu_item", world, menu=menu, item=name)


# ── menu_item ────────────────────────────────────────────────────


def test_menu_item_reports_an_enabled_item_by_its_exact_name():
    reply = item("Edit", "Delete Time")
    assert reply["ok"] is True and reply["found"] is True
    assert reply["name"] == "Delete Time" and reply["enabled"] is True


def test_menu_item_reports_a_disabled_item_as_disabled():
    reply = item("Edit", "Cut Time")
    assert reply["found"] is True and reply["enabled"] is False


def test_menu_item_ignores_a_trailing_ellipsis_on_either_side():
    assert item("Create", "Insert Silence")["name"] == "Insert Silence..."
    assert item("Create", "Insert Silence...")["name"] == "Insert Silence..."
    assert item("Create", "insert  silence")["found"] is True


def test_menu_item_is_an_exact_match_not_a_prefix_match():
    assert item("Edit", "Delete")["name"] == "Delete" and item("Edit", "Delete")["enabled"] is False
    assert item("Edit", "Delete Tim")["found"] is False
    assert item("Edit", "Select")["found"] is False


def test_menu_item_that_is_not_in_the_menu_is_not_found_rather_than_an_error():
    reply = item("Edit", "Duplicate Time")
    assert reply["ok"] is True and reply["found"] is False and "name" not in reply


def test_menu_item_in_a_menu_that_cannot_be_read_is_an_error():
    reply = item("Edit", "Delete Time", menus={"Create": CREATE})
    assert reply["ok"] is False and "'Edit' menu could not be read" in reply["error"]


def test_menu_item_only_reads_it_never_clicks():
    reply = item("Edit", "Delete Time")
    assert reply["_log"]["clicked"] == [] and reply["_log"]["pressed"] == []


# ── arrangement_editor ───────────────────────────────────────────


def test_arrangement_editor_gives_the_title_and_value_of_the_editor_element():
    reply = drive("arrangement_editor", {"windows": [window()]})
    assert reply["ok"] is True
    assert reply["name"] == TITLE and reply["value"] == TITLE
    assert reply["_log"]["clicked"] == [] and reply["_log"]["pressed"] == []


def test_arrangement_editor_tells_the_value_from_the_name():
    reply = drive("arrangement_editor", {"windows": [window([editor("Timeline, 3, x", "other")])]})
    assert reply["name"] == "Timeline, 3, x" and reply["value"] == "other"


def test_arrangement_editor_without_the_element_is_an_error():
    reply = drive("arrangement_editor", {"windows": [window([group("Arrangement Controls")])]})
    assert reply["ok"] is False and "no 'Arrangement Editor' element" in reply["error"]


def test_arrangement_editor_while_the_session_view_shows_is_an_error():
    reply = drive("arrangement_editor", {"windows": [window(arrangement_name="Session")]})
    assert reply["ok"] is False and "Arrangement view is not showing" in reply["error"]


def test_arrangement_editor_without_a_set_window_is_an_error():
    reply = drive("arrangement_editor", {"windows": []})
    assert reply["ok"] is False and "set window could not be read" in reply["error"]
