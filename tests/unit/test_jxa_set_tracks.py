"""Unit tests running the Set-tracks Browser UI JXA ops under Node against a fake
System Events model matching Live 12.4.16's Browser accessibility hierarchy."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from typing import Any

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))

from MCP_Server import live_set_tracks  # noqa: E402

NODE = shutil.which("node")
pytestmark = pytest.mark.skipif(NODE is None, reason="node is not installed")

_NODE_HARNESS = r"""
var WORLD = JSON.parse(process.argv[1]);
var CMD = JSON.parse(process.argv[2]);
function delay() {}

var FOCUSED = null;
var COPIED_ROW = null;
var PASTED_ON = null;
var CLICKED_MENUS = [];

function makeAttr(getter, setter) {
  var obj = {value: getter};
  if (setter) {
    Object.defineProperty(obj, 'value', {
      get: function () { return getter; },
      set: setter
    });
  }
  return obj;
}

// Sidebar model
var sidebarRowsData = WORLD.sidebar || [];
var selectedSidebarIdx = 0;

function flattenTree(nodes, level, out) {
  nodes.forEach(function (n) {
    out.push({node: n, level: level});
    if (n.disclosing && n.children) {
      flattenTree(n.children, level + 1, out);
    }
  });
  return out;
}

var contentTrees = WORLD.content_by_sidebar || {};
var selectedContentIdx = 0;
var activeArea = 'arrangement'; // 'sidebar', 'content', 'session_headers', 'arrangement'
var headerNames = WORLD.track_headers || ['1-MIDI', 'mcp-import-abcd1234', 'A-Reverb', 'Main'];
var selectedHeaderIdx = WORLD.initial_header_idx || 0;
var inSessionClipGrid = true;
var sessionSceneRow = WORLD.session_scene_row || 0;
var clipGridRow = sessionSceneRow;

function currentSidebarKey() {
  var item = sidebarRowsData[selectedSidebarIdx];
  if (!item) return '';
  return item.key || item.name;
}

function visibleContentList() {
  var tree = contentTrees[currentSidebarKey()] || [];
  return flattenTree(tree, 0, []);
}

function makeSidebarRow(item, idx) {
  var firstIdx = idx;
  for (var fi = 0; fi < sidebarRowsData.length; fi++) {
    if (sidebarRowsData[fi].name === item.name) { firstIdx = fi; break; }
  }
  return {
    role: function () { return 'AXRow'; },
    subrole: function () { return 'AXOutlineRow'; },
    name: function () { return item.name; },
    description: function () { return 'outline row'; },
    value: function () { return null; },
    uiElements: function () { return []; },
    attributes: {
      byName: function (n) {
        if (n === 'AXIndex') return {value: function () { return firstIdx; }};
        if (n === 'AXDisclosureLevel') return {value: function () { return 0; }};
        if (n === 'AXDisclosing') return {value: function () { return null; }};
        if (n === 'AXFocused') return {value: function () { return activeArea === 'sidebar' && selectedSidebarIdx === idx; }};
        if (n === 'AXParent') return {value: function () { return sidebarOutline; }};
        throw new Error('no attr ' + n);
      }
    }
  };
}

function makeContentRow(entry, idx) {
  var n = entry.node;
  return {
    role: function () { return 'AXRow'; },
    subrole: function () { return 'AXOutlineRow'; },
    name: function () { return n.name; },
    description: function () { return 'outline row'; },
    value: function () { return null; },
    uiElements: function () { return []; },
    attributes: {
      byName: function (attr) {
        if (attr === 'AXIndex') return {value: function () { return idx; }};
        if (attr === 'AXDisclosureLevel') return {value: function () { return entry.level; }};
        if (attr === 'AXDisclosing') return {value: function () { return n.expandable ? !!n.disclosing : null; }};
        if (attr === 'AXFocused') return {value: function () { return activeArea === 'content' && selectedContentIdx === idx; }};
        if (attr === 'AXParent') return {value: function () { return contentOutline; }};
        throw new Error('no attr ' + attr);
      }
    }
  };
}

var sidebarOutline = {
  role: function () { return 'AXOutline'; },
  name: function () { return null; },
  description: function () { return 'Browser Sidebar'; },
  uiElements: function () { return sidebarRowsData.map(makeSidebarRow); },
  rows: function () { return sidebarRowsData.map(makeSidebarRow); },
  attributes: {
    byName: function (n) {
      if (n === 'AXFocused') {
        return {
          get value() { return function () { return activeArea === 'sidebar'; }; },
          set value(v) {
        if ( v ) {
          // Only switches outline focus inside Browser if Browser pane already has focus!
          if (activeArea === 'sidebar' || activeArea === 'content') {
            activeArea = 'sidebar';
            while (selectedSidebarIdx < sidebarRowsData.length && sidebarRowsData[selectedSidebarIdx].header) {
              selectedSidebarIdx++;
            }
          }
        }
          }
        };
      }
      throw new Error('no attr');
    }
  }
};

var contentOutline = {
  role: function () { return 'AXOutline'; },
  name: function () { return null; },
  description: function () { return 'Content List'; },
  uiElements: function () { return visibleContentList().map(makeContentRow); },
  rows: function () { return visibleContentList().map(makeContentRow); },
  attributes: {
    byName: function (n) {
      if (n === 'AXFocused') {
        return {
          get value() { return function () { return activeArea === 'content'; }; },
          set value(v) {
            if (v) {
              if (activeArea === 'sidebar' || activeArea === 'content') {
                activeArea = 'content';
                var list = visibleContentList();
                if (selectedContentIdx >= list.length) selectedContentIdx = Math.max(0, list.length - 1);
              }
            }
          }
        };
      }
      throw new Error('no attr');
    }
  }
};

var searchField = {
  role: function () { return 'AXTextField'; },
  name: function () { return null; },
  description: function () { return 'Search'; },
  value: function () { return WORLD.search_text || ''; },
  uiElements: function () { return []; }
};

var filtersGroup = {
  role: function () { return 'AXGroup'; },
  name: function () { return 'Filters'; },
  description: function () { return 'group'; },
  uiElements: function () {
    return (WORLD.filters || []).map(function (f) {
      var boxes = [{
        role: function () { return 'AXCheckBox'; },
        name: function () { return null; },
        description: function () { return f.name; },
        value: function () { return f.expanded ? 1 : 0; },
        uiElements: function () { return []; }
      }];
      (f.tags || []).forEach(function (t) {
        boxes.push({
          role: function () { return 'AXCheckBox'; },
          name: function () { return null; },
          description: function () { return t.name; },
          value: function () { return t.on ? 1 : 0; },
          uiElements: function () { return []; }
        });
      });
      return {
        role: function () { return 'AXGroup'; },
        name: function () { return f.name; },
        description: function () { return 'group'; },
        uiElements: function () { return boxes; }
      };
    });
  }
};

var browserGroup = {
  role: function () { return 'AXGroup'; },
  name: function () { return 'Browser'; },
  description: function () { return 'group'; },
  uiElements: function () { return [searchField, filtersGroup, sidebarOutline, contentOutline]; }
};

var controlGroup = {
  role: function () { return 'AXGroup'; },
  name: function () { return 'Control'; },
  description: function () { return 'group'; },
  uiElements: function () { return []; }
};

var browserShown = WORLD.browser_shown !== false;

var mainWin = {
  role: function () { return 'AXWindow'; },
  subrole: function () { return 'AXStandardWindow'; },
  name: function () { return 'Scratch'; },
  title: function () { return 'Scratch'; },
  uiElements: function () {
    return [{
      role: function () { return 'AXGroup'; },
      name: function () { return ''; },
      description: function () { return ''; },
      uiElements: function () {
        return browserShown ? [controlGroup, browserGroup] : [controlGroup];
      }
    }];
  },
  sheets: function () { return []; }
};

function focusedElement() {
  if (activeArea === 'sidebar') {
    var sr = sidebarRowsData[selectedSidebarIdx];
    return sr ? makeSidebarRow(sr, selectedSidebarIdx) : null;
  }
  if (activeArea === 'content') {
    var list = visibleContentList();
    var cr = list[selectedContentIdx];
    return cr ? makeContentRow(cr, selectedContentIdx) : null;
  }
  if (activeArea === 'session_headers') {
    if (inSessionClipGrid) {
      return {
        role: function () { return 'AXCell'; },
        description: function () { return 'Clip Slot'; },
        name: function () { return ''; }
      };
    }
    var hname = headerNames[selectedHeaderIdx] || '';
    var hpos = [100 + selectedHeaderIdx * 80, 40];
    return {
      role: function () { return 'AXRow'; },
      description: function () { return 'Track Header'; },
      name: function () { return hname; },
      position: function () { return hpos; }
    };
  }
  return null;
}

var menusState = {
  View: {
    Browser: {
      enabled: true,
      get on() { return browserShown; },
      click: function () { browserShown = !browserShown; CLICKED_MENUS.push('View > Browser'); }
    }
  },
  Edit: {
    Copy: {
      get enabled() {
        if (activeArea !== 'content') return false;
        var list = visibleContentList();
        var cur = list[selectedContentIdx];
        return !!(cur && cur.node.copyable !== false);
      },
      on: false,
      click: function () {
        var list = visibleContentList();
        COPIED_ROW = list[selectedContentIdx].node.name;
        CLICKED_MENUS.push('Edit > Copy');
      }
    },
    Paste: {
      get enabled() {
        return activeArea === 'session_headers' && !inSessionClipGrid && COPIED_ROW !== null && WORLD.paste_disabled !== true;
      },
      on: false,
      click: function () {
        PASTED_ON = headerNames[selectedHeaderIdx];
        CLICKED_MENUS.push('Edit > Paste');
      }
    }
  },
  Navigate: {
    Browser: {
      enabled: true,
      on: false,
      click: function () {
        if (activeArea !== 'sidebar' && activeArea !== 'content') {
          activeArea = 'sidebar';
          while (selectedSidebarIdx < sidebarRowsData.length && sidebarRowsData[selectedSidebarIdx].header) {
            selectedSidebarIdx++;
          }
        }
        CLICKED_MENUS.push('Navigate > Browser');
      }
    },
    'Session View': {
      enabled: true,
      on: false,
      click: function () {
        activeArea = 'session_headers';
        inSessionClipGrid = true;
        clipGridRow = sessionSceneRow;
        CLICKED_MENUS.push('Navigate > Session View');
      }
    },
    'Arrangement View': {
      enabled: true,
      on: false,
      click: function () {
        activeArea = 'arrangement';
        CLICKED_MENUS.push('Navigate > Arrangement View');
      }
    }
  }
};

function makeMenuBarItem(menuName) {
  var entries = menusState[menuName] || {};
  var itemObjs = Object.keys(entries).map(function (k) {
    var spec = entries[k];
    return {
      name: function () { return k; },
      enabled: function () { return spec.enabled; },
      click: function () { spec.click(); },
      attributes: {
        byName: function (an) {
          if (an === 'AXMenuItemMarkChar') return {value: function () { return spec.on ? '✓' : null; }};
          throw new Error('no attr');
        }
      },
      menus: []
    };
  });
  return {
    menus: [{
      menuItems: function () { return itemObjs; }
    }]
  };
}

var liveProc = {
  frontmost: function () { return true; },
  windows: function () { return [mainWin]; },
  attributes: {
    byName: function (n) {
      if (n === 'AXFocusedUIElement') return {value: focusedElement};
      throw new Error('no attr ' + n);
    }
  },
  menuBars: [{
    menuBarItems: {
      byName: function (n) { return makeMenuBarItem(n); }
    }
  }]
};

var FAKE_SE = {
  processes: {
    byName: function () { return liveProc; },
    whose: function () { return [liveProc]; }
  },
  keyCode: function (code) {
    if (activeArea === 'sidebar') {
      if (code === 126) {
        var u = selectedSidebarIdx - 1;
        while (u >= 0 && sidebarRowsData[u].header) u--;
        if (u >= 0) selectedSidebarIdx = u;
      } else if (code === 125) {
        var d = selectedSidebarIdx + 1;
        while (d < sidebarRowsData.length && sidebarRowsData[d].header) d++;
        if (d < sidebarRowsData.length) selectedSidebarIdx = d;
      } else if (code === 124) {
        if (visibleContentList().length > 0) {
          activeArea = 'content';
          selectedContentIdx = 0;
        }
      }
    } else if (activeArea === 'content') {
      var list = visibleContentList();
      if (code === 126) {
        if (selectedContentIdx > 0) selectedContentIdx--;
      } else if (code === 125) {
        if (selectedContentIdx + 1 < list.length) selectedContentIdx++;
      } else if (code === 124) {
        var cur = list[selectedContentIdx];
        if (cur && cur.node.expandable && !cur.node.refuseExpand) {
          cur.node.disclosing = true;
        }
      } else if (code === 123) {
        var curL = list[selectedContentIdx];
        if (curL && curL.node.expandable) {
          curL.node.disclosing = false;
        }
      }
    } else if (activeArea === 'session_headers') {
      if (code === 126) {
        if (clipGridRow > 0) clipGridRow--;
        else inSessionClipGrid = false;
      } else if (code === 123) {
        if (!inSessionClipGrid && selectedHeaderIdx > 0) selectedHeaderIdx--;
      } else if (code === 124) {
        if (!inSessionClipGrid && selectedHeaderIdx + 1 < headerNames.length) selectedHeaderIdx++;
      }
    }
  }
};

function Application(name) {
  if (name === 'System Events') return FAKE_SE;
  return {activate: function () {}};
}
"""


def run_jxa_in_node(world: dict[str, Any], cmds: list[dict[str, Any]]) -> dict[str, Any]:
    """Execute one or more ``st_*`` commands inside a single Node state session."""
    script = live_set_tracks.build_script()
    # Replace the JXA run(argv) entry point's trailing invocation if any; JXA_DRIVER defines run(argv) without calling it.
    runner_tail = """
var results = [];
var CMDS = CMD;
for (var ci = 0; ci < CMDS.length; ci++) {
  results.push(dispatchUi(CMDS[ci], liveProc));
}
console.log(JSON.stringify({
  results: results,
  browserShown: browserShown,
  copied: COPIED_ROW,
  pastedOn: PASTED_ON,
  clickedMenus: CLICKED_MENUS,
  contentBySidebar: contentTrees
}));
"""
    full_js = _NODE_HARNESS + "\n" + script + "\n" + runner_tail
    completed = subprocess.run(
        [NODE, "-e", full_js, "--", json.dumps(world), json.dumps(cmds)],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert completed.returncode == 0, completed.stderr
    return json.loads(completed.stdout)


def standard_world(**overrides: Any) -> dict[str, Any]:
    world: dict[str, Any] = {
        "browser_shown": True,
        "search_text": "",
        "filters": [
            {"name": "Sounds", "expanded": True, "tags": [{"name": "Bass", "on": False}, {"name": "Lead", "on": False}]},
            {"name": "Devices", "expanded": False, "tags": []},
        ],
        "sidebar": [
            {"name": "Library", "header": True},
            {"name": "Samples", "key": "lib_samples"},
            {"name": "Places", "header": True},
            {"name": "Packs", "key": "places_packs"},
            {"name": "User Library", "key": "places_ul"},
            {"name": "Current Project", "key": "places_cp"},
            {"name": "Samples", "key": "places_samples"},
            {"name": "Archive", "key": "archive_1"},
            {"name": "Archive", "key": "archive_2"},
        ],
        "content_by_sidebar": {
            "lib_samples": [{"name": "Kick.wav"}],
            "places_samples": [
                {
                    "name": "Horizon Project",
                    "expandable": True,
                    "disclosing": False,
                    "children": [
                        {
                            "name": "Horizon.als",
                            "expandable": True,
                            "disclosing": False,
                            "children": [
                                {"name": "Scratch Chill Riff", "copyable": True},
                                {"name": "Drums", "copyable": True},
                                {"name": "Main", "copyable": False},
                                {"name": "Grooves", "copyable": False},
                            ],
                        },
                        {"name": "Notes.txt"},
                    ],
                }
            ],
            "archive_2": [
                {
                    "name": "Second.als",
                    "expandable": True,
                    "disclosing": False,
                    "children": [{"name": "Lead Hook", "copyable": True}],
                }
            ],
        },
        "track_headers": ["1-MIDI", "Drums", "mcp-import-deadbeef", "A-Reverb", "Main"],
        "initial_header_idx": 0,
    }
    world.update(overrides)
    return world


class TestSetTracksJxaUnderNode:
    def test_set_tracks_ops_and_base_ui_ops_share_one_dispatcher(self):
        out = run_jxa_in_node(
            standard_world(),
            [
                {"op": "st_prepare", "bring_to_front": True},
                {"op": "menu_item", "menu": "View", "item": "Browser"},
            ],
        )
        assert out["results"] == [
            {"ok": True, "browser_was_on": True},
            {"found": True, "name": "Browser", "enabled": True},
        ]

    def test_expand_copy_paste_and_cleanup_round_trip(self):
        world = standard_world(browser_shown=False)
        out = run_jxa_in_node(
            world,
            [
                {"op": "st_prepare", "bring_to_front": True},
                {
                    "op": "st_expand_als",
                    "bring_to_front": True,
                    "sidebar_section": "places",
                    "sidebar_name": "Samples",
                    "sidebar_occurrence": 0,
                    "content_path": ["Horizon Project", "Horizon.als"],
                },
                {
                    "op": "st_copy_paste",
                    "bring_to_front": True,
                    "als_level": 1,
                    "als_name": "Horizon.als",
                    "track_row_index": 0,
                    "track_name": "Scratch Chill Riff",
                    "sentinel_name": "mcp-import-deadbeef",
                },
                {
                    "op": "st_cleanup",
                    "bring_to_front": True,
                    "disclosed": [
                        {"name": "Horizon Project", "level": 0},
                        {"name": "Horizon.als", "level": 1},
                    ],
                    "hide_browser": True,
                    "restore_focus_menu": ["Navigate", "Arrangement View"],
                },
            ],
        )

        prep, expand, paste, cleanup = out["results"]
        assert prep == {"ok": True, "browser_was_on": False}
        # Picked Places > Samples (skipping Library > Samples) and stripped trailing Grooves!
        assert expand["ok"] is True
        assert expand["tracks"] == ["Scratch Chill Riff", "Drums", "Main"]
        assert paste == {
            "ok": True,
            "copied": "Scratch Chill Riff",
            "pasted_before": "mcp-import-deadbeef",
        }
        assert cleanup == {"ok": True}
        assert out["copied"] == "Scratch Chill Riff"
        assert out["pastedOn"] == "mcp-import-deadbeef"
        assert out["browserShown"] is False
        # Both disclosed nodes were collapsed back during cleanup!
        proj_node = out["contentBySidebar"]["places_samples"][0]
        assert proj_node["disclosing"] is False
        assert proj_node["children"][0]["disclosing"] is False

    @pytest.mark.parametrize(
        "track_headers,initial_header_idx,session_scene_row",
        [
            (["Vox", "Vox", "Vox", "mcp-import-deadbeef", "Main"], 4, 0),
            (["1-MIDI", "Drums", "mcp-import-deadbeef", "A-Reverb", "Main"], 0, 40),
        ],
        ids=["same-named-headers-before-sentinel", "selection-on-scene-41"],
    )
    def test_paste_reaches_sentinel_header(
        self, track_headers: list[str], initial_header_idx: int, session_scene_row: int
    ):
        out = run_jxa_in_node(
            standard_world(
                track_headers=track_headers,
                initial_header_idx=initial_header_idx,
                session_scene_row=session_scene_row,
            ),
            [
                {
                    "op": "st_expand_als",
                    "bring_to_front": True,
                    "sidebar_section": "places",
                    "sidebar_name": "Archive",
                    "sidebar_occurrence": 1,
                    "content_path": ["Second.als"],
                },
                {
                    "op": "st_copy_paste",
                    "bring_to_front": True,
                    "als_level": 0,
                    "als_name": "Second.als",
                    "track_row_index": 0,
                    "track_name": "Lead Hook",
                    "sentinel_name": "mcp-import-deadbeef",
                },
            ],
        )
        assert out["results"][1] == {
            "ok": True,
            "copied": "Lead Hook",
            "pasted_before": "mcp-import-deadbeef",
        }
        assert out["pastedOn"] == "mcp-import-deadbeef"

    def test_selects_second_duplicate_places_folder_by_occurrence(self):
        out = run_jxa_in_node(
            standard_world(),
            [
                {
                    "op": "st_expand_als",
                    "bring_to_front": True,
                    "sidebar_section": "places",
                    "sidebar_name": "Archive",
                    "sidebar_occurrence": 1,
                    "content_path": ["Second.als"],
                }
            ],
        )
        assert out["results"][0]["ok"] is True
        assert out["results"][0]["tracks"] == ["Lead Hook"]

    def test_refuses_dirty_search_or_filter_and_unexpandable_or_uncopyable_items(self):
        search_out = run_jxa_in_node(
            standard_world(search_text="kick"),
            [{"op": "st_prepare", "bring_to_front": True}],
        )
        assert search_out["results"][0]["ok"] is False
        assert "Search field has active text" in search_out["results"][0]["error"]

        filter_out = run_jxa_in_node(
            standard_world(
                filters=[{"name": "Sounds", "expanded": True, "tags": [{"name": "Lead", "on": True}]}]
            ),
            [
                {
                    "op": "st_expand_als",
                    "bring_to_front": True,
                    "sidebar_section": "places",
                    "sidebar_name": "Archive",
                    "sidebar_occurrence": 1,
                    "content_path": ["Second.als"],
                }
            ],
        )
        assert filter_out["results"][0]["ok"] is False
        assert "active filter ('Lead')" in filter_out["results"][0]["error"]

        unexpandable_world = standard_world()
        unexpandable_world["content_by_sidebar"]["archive_2"][0]["refuseExpand"] = True
        unexp_out = run_jxa_in_node(
            unexpandable_world,
            [
                {
                    "op": "st_expand_als",
                    "bring_to_front": True,
                    "sidebar_section": "places",
                    "sidebar_name": "Archive",
                    "sidebar_occurrence": 1,
                    "content_path": ["Second.als"],
                }
            ],
        )
        assert unexp_out["results"][0]["ok"] is False
        assert "could not expand" in unexp_out["results"][0]["error"]

        # Non-copyable track ("Main") refuses before touching Session View or Paste
        main_out = run_jxa_in_node(
            standard_world(),
            [
                {
                    "op": "st_expand_als",
                    "bring_to_front": True,
                    "sidebar_section": "places",
                    "sidebar_name": "Samples",
                    "sidebar_occurrence": 0,
                    "content_path": ["Horizon Project", "Horizon.als"],
                },
                {
                    "op": "st_copy_paste",
                    "bring_to_front": True,
                    "als_level": 1,
                    "als_name": "Horizon.als",
                    "track_row_index": 2,
                    "track_name": "Main",
                    "sentinel_name": "mcp-import-deadbeef",
                },
            ],
        )
        assert main_out["results"][1]["ok"] is False
        assert "disabled Edit > Copy" in main_out["results"][1]["error"]
        assert main_out["pastedOn"] is None
