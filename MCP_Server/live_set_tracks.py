"""List and import tracks from another Ableton Live Set (.als) via API or Browser UI.

Live's Remote Script API exposes ``.als`` files in Places, Current Project, User
Library and Packs as ``BrowserItem`` nodes, and the tools always query the
Remote Script first (`get_set_tracks` / `load_set_track`). When Live's Python
API exposes track children on the ``.als`` item, listing and loading stay
entirely inside the Remote Script.

On Live 12.4.16, ``BrowserItem.children`` and ``iter_children`` are empty for
``.als`` files, and ``browser.load_item`` on the ``.als`` item itself would
replace the open Set rather than importing one track. In that case the Remote
Script resolves the ``.als`` path (including ``Places/<label>``, numbered
duplicate Places folders, ``Current Project``, ``User Library`` and ``Packs``)
and returns ``needs_ui: True`` with the canonical sidebar and content path, and
this module falls back to Live's Browser UI through macOS accessibility:

1. Verify Live's UI is safe to drive (`live_ui_state.require_safe_to_drive`),
   that the Browser panel has no active search query or filter, and open
   ``View > Browser`` temporarily if hidden.
2. Select the resolved sidebar root, walk the Browser content outline to the
   ``.als`` row, expand it, and read its direct track rows (excluding Live's
   trailing ``Grooves`` pool entry).
3. To import one track (`load_set_track`), verify the track name is unique
   inside the expanded ``.als``, insert a uniquely named temporary sentinel MIDI
   track at the requested position via the Remote Script, copy the track row in
   the Browser (`Edit > Copy`), focus the sentinel track's Track Header in
   Session View, verify the focused header's name, and paste (`Edit > Paste`),
   which inserts the imported track immediately before the sentinel.
4. Remove the sentinel track, collapse every Browser row this call expanded,
   restore Browser visibility and view focus, and verify the imported track's
   devices and clips through the Remote Script.
"""

from __future__ import annotations

import contextlib
import subprocess
import sys
import time
import uuid
from collections.abc import Callable
from typing import Any

from MCP_Server import live_export, live_ui_state
from MCP_Server.conversions import DEFAULT_TIME_SIGNATURE, beat_to_bar

SENTINEL_PREFIX = "mcp-import-"
FOCUS_MENUS = {
    "arrangement": ["Navigate", "Arrangement View"],
    "session": ["Navigate", "Session View"],
}
IMPORT_SETTLE_ATTEMPTS = 8
IMPORT_SETTLE_SECONDS = 0.25


class SetTracksError(Exception):
    """Listing or importing a Set track failed; reported verbatim by the tool."""


SET_TRACKS_JXA = r"""
var ST_BROWSER_MENU = ['View', 'Browser'];
var ST_COPY_MENU = ['Edit', 'Copy'];
var ST_PASTE_MENU = ['Edit', 'Paste'];
var ST_NAV_BROWSER = ['Navigate', 'Browser'];
var ST_NAV_SESSION = ['Navigate', 'Session View'];
var ST_PLACES_BUILTINS = ['packs', 'splice', 'cloud', 'push', 'user library', 'current project'];

function stMenu(p, path) {
  var menu = safe(function () { return p.menuBars[0].menuBarItems.byName(path[0]).menus[0]; }, null);
  if (!menu) return {found: false};
  for (var i = 1; i < path.length - 1; i++) {
    menu = safe(function () { return menu.menuItems.byName(path[i]).menus[0]; }, null);
    if (!menu) return {found: false};
  }
  var want = path[path.length - 1];
  var items = safe(function () { return menu.menuItems(); }, []);
  for (var j = 0; j < items.length; j++) {
    if (safe(function () { return items[j].name(); }, '') !== want) continue;
    var mark = safe(function () { return items[j].attributes.byName('AXMenuItemMarkChar').value(); }, null);
    return {
      found: true,
      item: items[j],
      enabled: !!safe(function () { return items[j].enabled(); }, false),
      on: mark !== null && mark !== ''
    };
  }
  return {found: false};
}

function stSetBrowserShown(p, want) {
  var m = stMenu(p, ST_BROWSER_MENU);
  if (!m.found) return {ok: false, error: "the menu item 'View > Browser' was not found"};
  if (m.on === want) return {ok: true, changed: false};
  if (!m.enabled) return {ok: false, error: "the menu item 'View > Browser' is disabled"};
  m.item.click();
  delay(0.4);
  var now = stMenu(p, ST_BROWSER_MENU);
  if (!now.found || now.on !== want)
    return {ok: false, error: "'View > Browser' did not turn " + (want ? 'on' : 'off')};
  return {ok: true, changed: true};
}

function stBrowserGroup(p) {
  var main = findMain(p);
  if (!main) return null;
  for (var i = 0; i < main.kids.length; i++) {
    if (uiRole(main.kids[i]) === 'AXGroup' && uiName(main.kids[i]) === 'Browser')
      return main.kids[i];
  }
  return null;
}

function stCheckSearchClean(browserGroup) {
  var kids = uiKids(browserGroup);
  for (var i = 0; i < kids.length; i++) {
    if (uiRole(kids[i]) === 'AXTextField' && uiDesc(kids[i]) === 'Search') {
      var val = String(safe(function () { return kids[i].value(); }, '') || '');
      if (val.length > 0)
        return {ok: false, error: "Live's Browser Search field has active text (" + JSON.stringify(val) + "); clear the browser search first"};
    }
  }
  return {ok: true};
}

function stCheckFiltersClean(browserGroup) {
  var kids = uiKids(browserGroup);
  for (var i = 0; i < kids.length; i++) {
    if (uiRole(kids[i]) === 'AXGroup' && uiName(kids[i]) === 'Filters') {
      var fgroups = uiKids(kids[i]);
      for (var j = 0; j < fgroups.length; j++) {
        var groupName = String(uiName(fgroups[j]) || '');
        var boxes = uiKids(fgroups[j]);
        for (var k = 0; k < boxes.length; k++) {
          if (uiRole(boxes[k]) !== 'AXCheckBox') continue;
          var boxDesc = String(uiDesc(boxes[k]) || '');
          // In Live 12, the first checkbox whose description matches the group's
          // own name is the section's expand/collapse header, not a tag filter.
          if (k === 0 && boxDesc === groupName) continue;
          var bv = safe(function () { return boxes[k].value(); }, 0);
          if (bv === 1 || bv === true) {
            var fn = boxDesc || groupName || 'filter';
            return {ok: false, error: "Live's Browser has an active filter ('" + fn + "'); clear browser filters first"};
          }
        }
      }
    }
  }
  return {ok: true};
}

function stOutlines(p) {
  var bg = stBrowserGroup(p);
  if (!bg) return {error: 'the Browser panel was not found in Live'};
  var outlines = [];
  var kids = uiKids(bg);
  for (var i = 0; i < kids.length; i++) {
    if (uiRole(kids[i]) === 'AXOutline') outlines.push(kids[i]);
  }
  if (outlines.length < 2) return {error: 'the Browser sidebar and content outlines were not found'};
  return {browser: bg, sidebar: outlines[0], content: outlines[1]};
}

function stRowInfo(el) {
  if (!el || uiRole(el) !== 'AXRow') return null;
  return {
    el: el,
    name: String(uiName(el) || ''),
    level: safe(function () { return el.attributes.byName('AXDisclosureLevel').value(); }, 0),
    disclosing: safe(function () { return el.attributes.byName('AXDisclosing').value(); }, null),
    index: safe(function () { return el.attributes.byName('AXIndex').value(); }, -1)
  };
}

function stFocusedRow(p, outline) {
  var outlineDesc = String(uiDesc(outline) || '');
  var f = safe(function () { return p.attributes.byName('AXFocusedUIElement').value(); }, null);
  if (f && uiRole(f) === 'AXRow') {
    var parentDesc = String(safe(function () {
      return uiDesc(f.attributes.byName('AXParent').value());
    }, '') || '');
    if (!outlineDesc || !parentDesc || parentDesc === outlineDesc) {
      return stRowInfo(f);
    }
  }
  var rows = safe(function () { return outline.rows(); }, []);
  for (var i = 0; i < rows.length; i++) {
    if (safe(function () { return rows[i].attributes.byName('AXFocused').value(); }, false))
      return stRowInfo(rows[i]);
  }
  return null;
}

function stFocusedArrayIndex(outline, fallback) {
  var rows = safe(function () { return outline.rows(); }, []);
  for (var i = 0; i < rows.length; i++) {
    if (safe(function () { return rows[i].attributes.byName('AXFocused').value(); }, false))
      return i;
  }
  return fallback;
}

function stStepKey(outline, row, prevRawKey) {
  var rawKey = row.index + ':' + row.name;
  if (rawKey !== prevRawKey) {
    return {rawKey: rawKey, key: rawKey, pos: row.index};
  }
  var truePos = stFocusedArrayIndex(outline, row.index);
  return {rawKey: rawKey, key: truePos + ':' + row.name, pos: truePos};
}

function stIsInBrowser(p) {
  var f = safe(function () { return p.attributes.byName('AXFocusedUIElement').value(); }, null);
  if (!f) return false;
  var role = uiRole(f);
  var desc = String(uiDesc(f) || '');
  if (role === 'AXOutline' && (desc === 'Browser Sidebar' || desc.indexOf(' List') >= 0 || desc === 'Content List'))
    return true;
  if (role === 'AXRow' && desc === 'outline row')
    return true;
  return false;
}

function stEnsureBrowserFocus(p) {
  if (stIsInBrowser(p)) return {ok: true};
  var m = stMenu(p, ST_NAV_BROWSER);
  if (!m.found || !m.enabled)
    return {ok: false, error: "the menu item 'Navigate > Browser' is not available"};
  m.item.click();
  delay(0.2);
  return {ok: true};
}

function stFocusOutline(p, outline) {
  var nav = stEnsureBrowserFocus(p);
  if (!nav.ok) return nav;
  safe(function () { outline.attributes.byName('AXFocused').value = true; }, null);
  delay(0.1);
  if (!stFocusedRow(p, outline)) {
    SE.keyCode(125);
    delay(0.08);
  }
  return {ok: true};
}

function stMoveToTop(p, outline, maxSteps) {
  var foc = stFocusOutline(p, outline);
  if (!foc.ok) return null;
  var stagnant = 0;
  var prevRawKey = '';
  var prevKey = '';
  for (var i = 0; i < maxSteps; i++) {
    var cur = stFocusedRow(p, outline);
    if (!cur) return null;
    var sk = stStepKey(outline, cur, prevRawKey);
    if (sk.pos === 0) return cur;
    if (i > 0 && sk.key === prevKey) {
      stagnant++;
      if (stagnant >= 3) return cur;
    } else {
      stagnant = 0;
    }
    prevRawKey = sk.rawKey;
    prevKey = sk.key;
    SE.keyCode(126);
    delay(0.025);
  }
  return stFocusedRow(p, outline);
}

function stPlacesHeaderIndex(sidebar) {
  var rows = safe(function () { return sidebar.rows(); }, []);
  for (var i = 0; i < rows.length; i++) {
    if (String(uiName(rows[i]) || '').trim() === 'Places') {
      return i;
    }
  }
  return -1;
}

function stSelectSidebar(p, cmd, sidebar) {
  requireFront(p, cmd, 'selecting the Browser sidebar root');
  var nav = stEnsureBrowserFocus(p);
  if (!nav.ok) return nav;
  stMoveToTop(p, sidebar, 80);
  var pIdx = stPlacesHeaderIndex(sidebar);
  var wantSection = String(cmd.sidebar_section || 'places').toLowerCase();
  var wantName = String(cmd.sidebar_name || '').trim().toLowerCase();
  var wantOcc = Number(cmd.sidebar_occurrence || 0);
  var inPlaces = false;
  var seenOcc = 0;
  var stagnant = 0;
  var prevRawKey = '';
  var prevKey = '';

  for (var step = 0; step < 120; step++) {
    var cur = stFocusedRow(p, sidebar);
    if (!cur) return {ok: false, error: 'Browser Sidebar has no focused row'};
    var sk = stStepKey(sidebar, cur, prevRawKey);
    var curLower = cur.name.trim().toLowerCase();
    if (!inPlaces) {
      if ((pIdx >= 0 && sk.pos > pIdx) || ST_PLACES_BUILTINS.indexOf(curLower) >= 0) {
        inPlaces = true;
      }
    }
    var isNewRow = (step === 0 || sk.key !== prevKey);
    if (isNewRow) {
      var sectionMatches = (wantSection === 'places') ? inPlaces : !inPlaces;
      if (sectionMatches && curLower === wantName) {
        if (seenOcc === wantOcc) {
          delay(0.2);
          return {ok: true, selected: cur.name};
        }
        seenOcc++;
      }
      stagnant = 0;
    } else {
      stagnant++;
      if (stagnant >= 2) break;
    }
    prevRawKey = sk.rawKey;
    prevKey = sk.key;
    SE.keyCode(125);
    delay(0.035);
  }
  return {
    ok: false,
    error: "Browser Sidebar item '" + cmd.sidebar_name + "' was not found"
  };
}

function stCollapseDisclosed(p, content, disclosed) {
  if (!disclosed || !disclosed.length) return;
  for (var d = disclosed.length - 1; d >= 0; d--) {
    var target = disclosed[d];
    stMoveToTop(p, content, 200);
    var prevRawKey = '';
    var prevKey = '';
    var stagnant = 0;
    for (var step = 0; step < 300; step++) {
      var cur = stFocusedRow(p, content);
      if (!cur) break;
      var sk = stStepKey(content, cur, prevRawKey);
      if (cur.level === target.level && cur.name === target.name) {
        if (cur.disclosing === true) {
          SE.keyCode(123);
          delay(0.15);
        }
        break;
      }
      if (step > 0 && sk.key === prevKey) {
        stagnant++;
        if (stagnant >= 2) break;
      } else {
        stagnant = 0;
      }
      prevRawKey = sk.rawKey;
      prevKey = sk.key;
      SE.keyCode(125);
      delay(0.025);
    }
  }
}

function stExpandAls(p, cmd) {
  var o = stOutlines(p);
  if (o.error) return {ok: false, error: o.error};
  var searchClean = stCheckSearchClean(o.browser);
  if (!searchClean.ok) return searchClean;

  var sbRes = stSelectSidebar(p, cmd, o.sidebar);
  if (!sbRes.ok) return sbRes;

  // Step Right from the selected sidebar row into the content list's first row.
  SE.keyCode(124);
  delay(0.1);

  o = stOutlines(p);
  if (o.error) return {ok: false, error: o.error};
  var filterClean = stCheckFiltersClean(o.browser);
  if (!filterClean.ok) return filterClean;
  requireFront(p, cmd, 'expanding the Live Set in the Browser');
  stMoveToTop(p, o.content, 200);

  var pathParts = cmd.content_path || [];
  var expectedLevel = 0;
  var disclosed = [];

  for (var s = 0; s < pathParts.length; s++) {
    var want = String(pathParts[s]).trim().toLowerCase();
    var isLast = (s === pathParts.length - 1);
    var foundStep = false;
    var prevRawKey = '';
    var prevKey = '';
    var stagnant = 0;

    for (var iter = 0; iter < 400; iter++) {
      var cur = stFocusedRow(p, o.content);
      if (!cur) {
        return {
          ok: false,
          disclosed: disclosed,
          error: "Browser content list did not contain '" + pathParts[s] + "'"
        };
      }
      if (cur.level < expectedLevel) {
        return {
          ok: false,
          disclosed: disclosed,
          error: "Browser content list did not contain '" + pathParts[s] + "'"
        };
      }
      var sk = stStepKey(o.content, cur, prevRawKey);
      if (cur.level === expectedLevel && cur.name.trim().toLowerCase() === want) {
        foundStep = true;
        if (cur.disclosing !== true) {
          SE.keyCode(124);
          var after = null;
          var maxWait = isLast ? 10 : 5;
          for (var w = 0; w < maxWait; w++) {
            delay(0.25);
            after = stFocusedRow(p, o.content);
            if (after && after.disclosing === true) break;
          }
          if (!after || after.disclosing !== true) {
            return {
              ok: false,
              disclosed: disclosed,
              error: "Live's browser could not expand '" + cur.name + "' (if this is the currently open Set, save a copy or switch to the destination Set first)"
            };
          }
          disclosed.push({name: cur.name, level: expectedLevel});
        }
        expectedLevel++;
        SE.keyCode(125);
        delay(0.05);
        break;
      }
      if (iter > 0 && sk.key === prevKey) {
        stagnant++;
        if (stagnant >= 2) break;
      } else {
        stagnant = 0;
      }
      prevRawKey = sk.rawKey;
      prevKey = sk.key;
      SE.keyCode(125);
      delay(0.03);
    }

    if (!foundStep) {
      return {
        ok: false,
        disclosed: disclosed,
        error: "Browser content list did not contain '" + pathParts[s] + "'"
      };
    }
  }

  var alsLevel = pathParts.length - 1;
  var childLevel = alsLevel + 1;
  var tracks = [];
  var prevChildRawKey = '';
  var prevChildKey = '';
  var childStagnant = 0;

  for (var cIter = 0; cIter < 500; cIter++) {
    var row = stFocusedRow(p, o.content);
    if (!row || row.level < childLevel) break;
    var csk = stStepKey(o.content, row, prevChildRawKey);
    if (cIter === 0 || csk.key !== prevChildKey) {
      if (row.level === childLevel) {
        tracks.push(row.name);
      }
      childStagnant = 0;
    } else {
      childStagnant++;
      if (childStagnant >= 1) break;
    }
    prevChildRawKey = csk.rawKey;
    prevChildKey = csk.key;
    SE.keyCode(125);
    delay(0.03);
  }

  if (tracks.length > 0 && tracks[tracks.length - 1].trim().toLowerCase() === 'grooves') {
    tracks.pop();
  }

  return {
    ok: true,
    tracks: tracks,
    disclosed: disclosed,
    als_level: alsLevel,
    als_name: pathParts[pathParts.length - 1]
  };
}

function stCopyAndPasteTrack(p, cmd) {
  var o = stOutlines(p);
  if (o.error) return {ok: false, error: o.error};
  requireFront(p, cmd, 'importing the track from the Browser');
  var foc = stFocusOutline(p, o.content);
  if (!foc.ok) return foc;

  var alsLevel = Number(cmd.als_level);
  var childLevel = alsLevel + 1;
  var alsLower = String(cmd.als_name || '').trim().toLowerCase();

  // Walk up to the expanded .als row itself, or from top if needed.
  var onAls = false;
  for (var u = 0; u < 500; u++) {
    var curUp = stFocusedRow(p, o.content);
    if (!curUp) break;
    if (curUp.level === alsLevel && curUp.name.trim().toLowerCase() === alsLower) {
      onAls = true;
      break;
    }
    if (curUp.index === 0) break;
    SE.keyCode(126);
    delay(0.025);
  }
  if (!onAls) {
    stMoveToTop(p, o.content, 200);
    for (var d0 = 0; d0 < 400; d0++) {
      var curD = stFocusedRow(p, o.content);
      if (!curD) break;
      if (curD.level === alsLevel && curD.name.trim().toLowerCase() === alsLower) {
        onAls = true;
        break;
      }
      SE.keyCode(125);
      delay(0.025);
    }
  }
  if (!onAls) {
    return {ok: false, error: "Could not locate expanded Set '" + cmd.als_name + "' in Browser"};
  }

  // Step down into the .als's direct children to reach track_row_index.
  SE.keyCode(125);
  delay(0.05);
  var directIdx = 0;
  var targetRow = null;
  for (var step = 0; step < 500; step++) {
    var r = stFocusedRow(p, o.content);
    if (!r || r.level < childLevel) break;
    if (r.level === childLevel) {
      if (directIdx === Number(cmd.track_row_index)) {
        targetRow = r;
        break;
      }
      directIdx++;
    }
    SE.keyCode(125);
    delay(0.03);
  }

  if (!targetRow || targetRow.name !== cmd.track_name) {
    var gotName = targetRow ? targetRow.name : 'none';
    return {
      ok: false,
      error: "Browser selection read '" + gotName + "', expected track '" + cmd.track_name + "'"
    };
  }

  var copyMenu = stMenu(p, ST_COPY_MENU);
  if (!copyMenu.found || !copyMenu.enabled) {
    return {
      ok: false,
      error: "Live disabled Edit > Copy for '" + cmd.track_name + "', so it cannot be imported as a track"
    };
  }
  copyMenu.item.click();
  delay(0.25);

  var navSession = stMenu(p, ST_NAV_SESSION);
  if (!navSession.found || !navSession.enabled) {
    return {ok: false, error: "the menu item 'Navigate > Session View' is not available"};
  }
  navSession.item.click();
  delay(0.2);

  function focusedHeader() {
    var f = safe(function () { return p.attributes.byName('AXFocusedUIElement').value(); }, null);
    if (!f) return null;
    return {
      role: uiRole(f),
      desc: uiDesc(f),
      name: String(uiName(f) || '')
    };
  }

  // Move up in Session View from clip slot to Track Header.
  for (var up = 0; up < 15; up++) {
    var fh = focusedHeader();
    if (fh && fh.desc === 'Track Header') break;
    SE.keyCode(126);
    delay(0.03);
  }

  var curHdr = focusedHeader();
  if (!curHdr || curHdr.desc !== 'Track Header') {
    return {ok: false, error: 'Session View did not focus a Track Header, so Paste was not sent'};
  }

  if (curHdr.name !== cmd.sentinel_name) {
    // Sweep to leftmost Track Header, then step right to sentinel_name.
    var prevHdr = '';
    var hdrStag = 0;
    for (var left = 0; left < 150; left++) {
      var lh = focusedHeader();
      if (!lh || lh.desc !== 'Track Header') break;
      if (left > 0 && lh.name === prevHdr) {
        hdrStag++;
        if (hdrStag >= 2) break;
      } else {
        hdrStag = 0;
      }
      prevHdr = lh.name;
      SE.keyCode(123);
      delay(0.025);
    }
    prevHdr = '';
    hdrStag = 0;
    for (var right = 0; right < 150; right++) {
      var rh = focusedHeader();
      if (!rh || rh.desc !== 'Track Header') break;
      if (rh.name === cmd.sentinel_name) break;
      if (right > 0 && rh.name === prevHdr) {
        hdrStag++;
        if (hdrStag >= 2) break;
      } else {
        hdrStag = 0;
      }
      prevHdr = rh.name;
      SE.keyCode(124);
      delay(0.03);
    }
  }

  var finalHdr = focusedHeader();
  if (!finalHdr || finalHdr.desc !== 'Track Header' || finalHdr.name !== cmd.sentinel_name) {
    var seenHdr = finalHdr ? (finalHdr.desc + ':' + finalHdr.name) : 'none';
    return {
      ok: false,
      error: "Could not focus sentinel Track Header '" + cmd.sentinel_name + "' (saw " + seenHdr + "), so Paste was not sent"
    };
  }

  var pasteMenu = stMenu(p, ST_PASTE_MENU);
  if (!pasteMenu.found || !pasteMenu.enabled) {
    return {
      ok: false,
      error: "Edit > Paste is disabled on Track Header '" + cmd.sentinel_name + "'"
    };
  }
  pasteMenu.item.click();
  delay(0.8);
  return {ok: true, copied: cmd.track_name, pasted_before: cmd.sentinel_name};
}

function stDispatch(cmd, p) {
  if (cmd.op === 'st_prepare') {
    var m = stMenu(p, ST_BROWSER_MENU);
    if (!m.found) return {ok: false, error: "the menu item 'View > Browser' was not found"};
    var browserWasOn = m.on;
    if (!browserWasOn) {
      var shown = stSetBrowserShown(p, true);
      if (!shown.ok) return shown;
    }
    var o = stOutlines(p);
    if (o.error) {
      if (!browserWasOn) stSetBrowserShown(p, false);
      return {ok: false, error: o.error};
    }
    var clean = stCheckSearchClean(o.browser);
    if (!clean.ok) {
      if (!browserWasOn) stSetBrowserShown(p, false);
      return clean;
    }
    return {ok: true, browser_was_on: browserWasOn};
  }
  if (cmd.op === 'st_expand_als') {
    return stExpandAls(p, cmd);
  }
  if (cmd.op === 'st_copy_paste') {
    return stCopyAndPasteTrack(p, cmd);
  }
  if (cmd.op === 'st_cleanup') {
    var o2 = stOutlines(p);
    if (!o2.error && cmd.disclosed && cmd.disclosed.length) {
      requireFront(p, cmd, 'collapsing Browser folders');
      stCollapseDisclosed(p, o2.content, cmd.disclosed);
    }
    if (cmd.hide_browser) {
      stSetBrowserShown(p, false);
    }
    if (cmd.restore_focus_menu) {
      var fm = stMenu(p, cmd.restore_focus_menu);
      if (fm.found && fm.enabled) {
        fm.item.click();
        delay(0.2);
      }
    }
    return {ok: true};
  }
  return undefined;
}

function dispatchUi(cmd, p) {
  var st = stDispatch(cmd, p);
  if (st !== undefined) return st;
  return dispatchUiBase(cmd, p);
}
"""

_BASE_DISPATCH = "function dispatchUi(cmd, p) {"


def build_script() -> str:
    """Return ``live_export.JXA_DRIVER`` extended with the Set-tracks Browser UI ops."""
    base = live_export.JXA_DRIVER
    if base.count(_BASE_DISPATCH) != 1:
        raise SetTracksError("the UI driver's dispatchUi was not found exactly once")
    return base.replace(_BASE_DISPATCH, "function dispatchUiBase(cmd, p) {") + SET_TRACKS_JXA


def _runner_with_script(script: str) -> Callable[..., Any]:
    def run(argv: list[str], **kwargs: Any) -> Any:
        argv = list(argv)
        argv[argv.index(live_export.JXA_DRIVER)] = script
        return subprocess.run(argv, **kwargs)

    return run


def default_driver() -> Any:
    """Create the macOS accessibility driver with the Set-tracks Browser UI ops."""
    return live_export.JXADriver(runner=_runner_with_script(build_script()))


def _default_live() -> Any:
    from MCP_Server import connection

    return connection.get_ableton_connection()


def _require_macos_or_driver(driver: Any) -> Any:
    if driver is not None:
        return driver
    if sys.platform != "darwin":
        raise SetTracksError(
            "Live's Python API returned no tracks inside the .als file, and the "
            "Browser UI fallback is only supported on macOS"
        )
    return default_driver()


def _match_track_row(tracks: list[str], track_name: str, als_name: str) -> tuple[int, str]:
    """Return ``(row_index, canonical_name)`` for *track_name* inside *tracks*."""
    wanted = (track_name or "").strip()
    if not wanted:
        raise ValueError("track_name is required")
    exact = [(i, name) for i, name in enumerate(tracks) if name.strip() == wanted]
    if len(exact) == 1:
        return exact[0]
    if len(exact) > 1:
        raise SetTracksError(f"Multiple tracks are named '{wanted}' in '{als_name}'")
    lowered = wanted.lower()
    folded = [(i, name) for i, name in enumerate(tracks) if name.strip().lower() == lowered]
    if len(folded) == 1:
        return folded[0]
    if len(folded) > 1:
        names = ", ".join(name for _, name in folded)
        raise SetTracksError(f"Multiple tracks match '{wanted}' in '{als_name}': {names}")
    available = ", ".join(tracks) if tracks else "none"
    raise SetTracksError(
        f"Track '{wanted}' not found in '{als_name}'. Available tracks: {available}"
    )


def _validate_position(position: int | None, track_count: int) -> int:
    """Convert an optional 1-based *position* into a 0-based insertion index."""
    if position is None:
        return track_count
    if isinstance(position, bool) or not isinstance(position, int):
        raise ValueError(f"position must be a 1-based integer, got {position!r}")
    if position < 1 or position > track_count + 1:
        raise ValueError(
            f"position {position} out of range: valid 1-based positions are 1..{track_count + 1}"
        )
    return position - 1


def format_clip_bars(clips: list[dict[str, Any]], num: int, denom: int) -> list[dict[str, Any]]:
    """Attach 1-based ``start_bar`` and ``end_bar`` to arrangement clip dicts."""
    formatted = []
    for clip in clips:
        start_beat = float(clip.get("start_time", clip.get("start_beat", 0.0)))
        end_beat = float(clip.get("end_time", clip.get("end_beat", start_beat)))
        formatted.append(
            {
                "name": clip.get("name", ""),
                "start_beat": start_beat,
                "end_beat": end_beat,
                "start_bar": beat_to_bar(start_beat, num, denom),
                "end_bar": beat_to_bar(end_beat, num, denom),
                "is_audio": bool(clip.get("is_audio", False)),
            }
        )
    return formatted


def _delete_sentinel(live: Any, sentinel_name: str) -> None:
    """Remove the temporary sentinel track by its unique name, if still present."""
    rows = live.send_command("list_tracks", {"include_returns": False, "include_master": False})
    tracks = rows.get("tracks") or []
    if len(tracks) <= 1:
        return
    for row in tracks:
        if row.get("name") == sentinel_name and isinstance(row.get("index"), int):
            live.send_command("delete_track", {"track_index": row["index"]})
            return


def list_set_tracks_via_ui(
    als_info: dict[str, Any],
    *,
    driver: Any = None,
    armed_reader: Callable[[], list[dict[str, Any]]] | None = None,
) -> dict[str, Any]:
    """Expand *als_info*'s Set in Live's Browser UI and return its track list."""
    driver = _require_macos_or_driver(driver)
    try:
        state_before = live_ui_state.require_safe_to_drive(driver, armed_reader)
    except live_ui_state.UnsafeUIState as exc:
        raise SetTracksError(
            "Live's UI is not safe to drive, so nothing was clicked: " + "; ".join(exc.reasons)
        ) from exc

    focus_view = (state_before.get("focus") or {}).get("view")
    restore_focus_menu = FOCUS_MENUS.get(focus_view)
    browser_target = als_info.get("browser_target") or {}

    prep = driver.call("st_prepare")
    if not prep.get("ok"):
        raise SetTracksError(prep.get("error") or "Failed to prepare Live's Browser panel")

    hide_browser = not bool(prep.get("browser_was_on", True))
    disclosed: list[dict[str, Any]] = []
    try:
        expanded = driver.call("st_expand_als", **browser_target)
        disclosed = list(expanded.get("disclosed") or [])
        if not expanded.get("ok"):
            raise SetTracksError(
                expanded.get("error") or f"Failed to expand '{als_info.get('als_name')}'"
            )
        track_names = list(expanded.get("tracks") or [])
        return {
            "als_path": als_info.get("als_path"),
            "als_name": als_info.get("als_name"),
            "als_uri": als_info.get("als_uri"),
            "via": "browser_ui",
            "track_count": len(track_names),
            "tracks": [{"index": idx + 1, "name": name} for idx, name in enumerate(track_names)],
        }
    finally:
        with contextlib.suppress(Exception):
            driver.call(
                "st_cleanup",
                disclosed=disclosed,
                hide_browser=hide_browser,
                restore_focus_menu=restore_focus_menu,
            )


def load_set_track_via_ui(
    als_info: dict[str, Any],
    track_name: str,
    position: int | None = None,
    *,
    live: Any = None,
    driver: Any = None,
    armed_reader: Callable[[], list[dict[str, Any]]] | None = None,
    sleep: Callable[[float], None] = time.sleep,
) -> dict[str, Any]:
    """Import *track_name* from *als_info*'s Set through Live's Browser UI."""
    live = live or _default_live()
    session_info = live.send_command("get_session_info")
    num = int(session_info.get("signature_numerator", DEFAULT_TIME_SIGNATURE[0]))
    denom = int(session_info.get("signature_denominator", DEFAULT_TIME_SIGNATURE[1]))

    rows_before = live.send_command(
        "list_tracks", {"include_returns": False, "include_master": False}
    )
    tracks_before = list(rows_before.get("tracks") or [])
    insert_index = _validate_position(position, len(tracks_before))

    driver = _require_macos_or_driver(driver)
    try:
        state_before = live_ui_state.require_safe_to_drive(driver, armed_reader)
    except live_ui_state.UnsafeUIState as exc:
        raise SetTracksError(
            "Live's UI is not safe to drive, so nothing was clicked: " + "; ".join(exc.reasons)
        ) from exc

    focus_view = (state_before.get("focus") or {}).get("view")
    restore_focus_menu = FOCUS_MENUS.get(focus_view)
    browser_target = als_info.get("browser_target") or {}
    als_name = str(als_info.get("als_name") or als_info.get("als_path") or "")

    prep = driver.call("st_prepare")
    if not prep.get("ok"):
        raise SetTracksError(prep.get("error") or "Failed to prepare Live's Browser panel")

    hide_browser = not bool(prep.get("browser_was_on", True))
    disclosed: list[dict[str, Any]] = []
    sentinel_name: str | None = None
    try:
        expanded = driver.call("st_expand_als", **browser_target)
        disclosed = list(expanded.get("disclosed") or [])
        if not expanded.get("ok"):
            raise SetTracksError(expanded.get("error") or f"Failed to expand '{als_name}'")

        als_tracks = list(expanded.get("tracks") or [])
        track_row_index, matched_name = _match_track_row(als_tracks, track_name, als_name)

        sentinel_name = f"{SENTINEL_PREFIX}{uuid.uuid4().hex[:8]}"
        live.send_command("create_midi_track", {"index": insert_index})
        live.send_command("set_track_name", {"track_index": insert_index, "name": sentinel_name})

        pasted = driver.call(
            "st_copy_paste",
            als_level=expanded.get("als_level", len(browser_target.get("content_path") or [1]) - 1),
            als_name=expanded.get("als_name", als_name),
            track_row_index=track_row_index,
            track_name=matched_name,
            sentinel_name=sentinel_name,
        )
        if not pasted.get("ok"):
            raise SetTracksError(
                pasted.get("error") or f"Failed to import '{matched_name}' from '{als_name}'"
            )

        imported_count = 0
        for _ in range(IMPORT_SETTLE_ATTEMPTS):
            current_rows = live.send_command(
                "list_tracks", {"include_returns": False, "include_master": False}
            )
            current_tracks = list(current_rows.get("tracks") or [])
            # While sentinel is still present, total tracks is len(tracks_before) + 1 + imported_count.
            imported_count = len(current_tracks) - (len(tracks_before) + 1)
            if imported_count >= 1:
                break
            sleep(IMPORT_SETTLE_SECONDS)

        _delete_sentinel(live, sentinel_name)
        sentinel_name = None

        after_rows = live.send_command(
            "list_tracks", {"include_returns": False, "include_master": False}
        )
        tracks_after = list(after_rows.get("tracks") or [])
        imported_total = len(tracks_after) - len(tracks_before)
        if imported_total < 1 or insert_index >= len(tracks_after):
            raise SetTracksError(
                f"Pasted '{matched_name}' from '{als_name}', but no new track appeared in the Set"
            )
        names_before = [row.get("name") for row in tracks_before]
        names_after = [row.get("name") for row in tracks_after]
        if (
            names_after[:insert_index] != names_before[:insert_index]
            or names_after[insert_index + imported_total :] != names_before[insert_index:]
        ):
            raise SetTracksError(
                f"Pasted '{matched_name}' from '{als_name}', but the new track did not land at "
                f"track {insert_index + 1}; check the Set before retrying"
            )

        track_info = live.send_command(
            "get_track_info", {"track_index": insert_index, "include_clip_slots": True}
        )
        arr_info = live.send_command("get_arrangement_info", {"track_index": insert_index})
        arr_tracks = arr_info.get("tracks") or []
        raw_arr_clips = arr_tracks[0].get("arrangement_clips", []) if arr_tracks else []

        devices = [d.get("name", "?") for d in track_info.get("devices") or []]
        session_clips = [
            {
                "slot": int(slot.get("index", idx)) + 1,
                "name": (slot.get("clip") or {}).get("name", ""),
            }
            for idx, slot in enumerate(track_info.get("clip_slots") or [])
            if slot.get("has_clip")
        ]

        return {
            "ok": True,
            "loaded": True,
            "via": "browser_ui",
            "als_path": als_info.get("als_path"),
            "als_name": als_info.get("als_name"),
            "als_uri": als_info.get("als_uri"),
            "track_index": insert_index + 1,
            "track_name": track_info.get("name", matched_name),
            "tracks_imported": imported_total,
            "devices": devices,
            "arrangement_clips": format_clip_bars(raw_arr_clips, num, denom),
            "session_clips": session_clips,
        }
    finally:
        if sentinel_name is not None:
            with contextlib.suppress(Exception):
                _delete_sentinel(live, sentinel_name)
        with contextlib.suppress(Exception):
            driver.call(
                "st_cleanup",
                disclosed=disclosed,
                hide_browser=hide_browser,
                restore_focus_menu=restore_focus_menu,
            )
