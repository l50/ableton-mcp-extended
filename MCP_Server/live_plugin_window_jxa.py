"""JavaScript for Automation behind capture_device_window.

Appended to the export driver's script (live_export.JXA_DRIVER), so it shares that
script's helpers (``safe``, ``SE``, ``findMain``, ``uiKids``, ``uiName``, ``uiDesc``,
``uiRole``) and the ``arrangement_editor`` op of live_ui_state.py. ``dispatch`` hands it
every op it does not know. None of its ops clicks with the mouse or types a key: controls
are pressed or focused through accessibility actions and attributes, and every op that
changes something reads the result back. Layout as seen on Live 12.4.16:

- The track selected in Live is named by the Arrangement Editor's title, "Timeline, 34,
  selected on Guitar, Track 2 of 3" (read with ``arrangement_editor``). A track is
  selected by setting AXFocused on its row of the Arrangement's Track Headers outline.
- JXA resolves an element of a list by its name, so every child is reached by position
  (``parent.uiElements[i]``): two siblings can share a name (devices, track rows).
- The Device Detail group holds one "Device Group" per device of the selected track. A
  plug-in's group holds a "Show/Hide Plug-In Window" checkbox (value 1 while the
  window is open), the plug-in window's button.
- A plug-in window is an AXFloatingWindow of Live's process titled "<device>/<track>"
  and a window of the CoreGraphics window list under the same id Live's process owns.

Ops (the Python side is live_plugin_window.py):

- ``pw_env``: the frontmost application, the pointer position and Live's pid.
- ``pw_activate`` {pid}: make that process frontmost again (no input is sent).
- ``pw_windows``: Live's accessibility windows and the CoreGraphics window list.
- ``pw_select_track`` {index}: select the index-th (0-based) track header row.
- ``pw_device_button`` {device_index, device_name}: whether the device's plug-in window
  is open (read only).
- ``pw_press_device_button`` {device_index, device_name}: press that button, read back.
"""

PLUGIN_WINDOW_JXA = r"""
function pwImport() {
  if (typeof ObjC !== 'undefined' && !pwImport.done) {
    ObjC.import('CoreGraphics');
    ObjC.import('AppKit');
    pwImport.done = true;
  }
}
function pwFrontmost() {
  var fm = safe(function () { return SE.processes.whose({frontmost: true}); }, []);
  if (!fm.length) return null;
  return {name: safe(function () { return fm[0].name(); }, ''),
          bundle: safe(function () { return fm[0].bundleIdentifier(); }, ''),
          pid: safe(function () { return fm[0].unixId(); }, null)};
}
function pwPointer() {
  pwImport();
  var l = $.NSEvent.mouseLocation;
  return {x: l.x, y: l.y};
}
function pwCgWindows() {
  pwImport();
  var raw = $.CGWindowListCopyWindowInfo($.kCGWindowListOptionAll, $.kCGNullWindowID);
  var list = ObjC.deepUnwrap(ObjC.castRefToObject(raw)) || [];
  return list.map(function (d) {
    var b = d.kCGWindowBounds || {};
    return {id: d.kCGWindowNumber, pid: d.kCGWindowOwnerPID, name: d.kCGWindowName || '',
            x: b.X, y: b.Y, w: b.Width, h: b.Height, layer: d.kCGWindowLayer,
            onscreen: !!d.kCGWindowIsOnscreen};
  });
}
function pwGroup(p, name) {
  var content = findMain(p);
  if (!content) return null;
  for (var i = 0; i < content.kids.length; i++)
    if (uiRole(content.kids[i]) === 'AXGroup' && uiName(content.kids[i]) === name)
      return {el: content.kids[i], parent: content};
  return null;
}
// Children are always reached by position: JXA resolves a list element by its name, so two
// siblings with the same name (the same plug-in twice, two tracks with one name) would both
// read as the first one.
function pwCount(el) { return safe(function () { return el.uiElements.length; }, 0); }
function pwKid(el, i) { return el.uiElements[i]; }
function pwRole(el) { return safe(function () { return el.role(); }, ''); }
function pwDesc(el) { return safe(function () { return el.description(); }, ''); }
function pwName(el) { return safe(function () { return el.name(); }, ''); }
// The track header rows that are ordinary tracks (not a return track, the Main track or an
// automation lane): their positions in the Track Headers outline.
function pwTrackRows(p) {
  var arr = pwGroup(p, 'Arrangement');
  if (!arr) return null;
  for (var i = 0; i < pwCount(arr.el); i++) {
    var outline = pwKid(arr.el, i);
    if (pwDesc(outline) !== 'Track Headers') continue;
    var found = [];
    for (var r = 0; r < pwCount(outline); r++) {
      var row = pwKid(outline, r);
      if (pwCount(row) && pwDesc(pwKid(row, 0)) === 'Track Title Bar') found.push(r);
    }
    return {outline: outline, rows: found};
  }
  return null;
}
function pwDevice(p, cmd) {
  var detail = pwGroup(p, 'Device Detail');
  if (!detail) return {error: "Live's Device View is not showing"};
  var devices = [], names = [];
  for (var i = 0; i < pwCount(detail.el); i++) {
    var kid = pwKid(detail.el, i);
    if (pwRole(kid) === 'AXGroup' && pwDesc(kid) === 'Device Group') {
      devices.push(i);
      names.push(pwName(kid));
    }
  }
  if (cmd.device_index >= devices.length)
    return {found: false, devices: names,
            error: "the Device View shows " + devices.length + " device(s), not " + (cmd.device_index + 1)};
  var gi = devices[cmd.device_index], group = pwKid(detail.el, gi);
  if (pwName(group) !== cmd.device_name)
    return {found: false, devices: names,
            error: "device " + cmd.device_index + " in the Device View is '" + pwName(group) +
                   "', not '" + cmd.device_name + "'"};
  for (var j = 0; j < pwCount(group); j++) {
    var part = pwKid(group, j);
    if (pwRole(part) === 'AXCheckBox' && pwDesc(part) === 'Show/Hide Plug-In Window') {
      var v = safe(function () { return part.value(); }, null);
      return {found: true, name: cmd.device_name, devices: names,
              state: (v === 1 || v === true) ? true : ((v === 0 || v === false) ? false : null),
              button: part};
    }
  }
  return {found: false, devices: names, error: "device '" + cmd.device_name +
          "' has no 'Show/Hide Plug-In Window' button (not a plug-in?)"};
}
function dispatchPluginWindow(cmd, p) {
  if (cmd.op === 'pw_env') {
    return {frontmost: pwFrontmost(), pointer: pwPointer(), live_pid: safe(function () { return p.unixId(); }, null)};
  }
  if (cmd.op === 'pw_activate') {
    var targets = safe(function () { return SE.processes.whose({unixId: cmd.pid}); }, []);
    if (!targets.length) return {ok: false, error: 'no process with pid ' + cmd.pid};
    targets[0].frontmost = true;
    delay(0.4);
    return {frontmost: pwFrontmost()};
  }
  if (cmd.op === 'pw_windows') {
    var ax = safe(function () { return p.windows(); }, []).map(function (w) {
      var pos = safe(function () { return w.position(); }, [null, null]);
      var size = safe(function () { return w.size(); }, [null, null]);
      return {name: safe(function () { return w.name(); }, ''), subrole: safe(function () { return w.subrole(); }, ''),
              main: !!mainContent(w), x: pos[0], y: pos[1], w: size[0], h: size[1]};
    });
    return {live_pid: safe(function () { return p.unixId(); }, null), cg: pwCgWindows(), ax: ax};
  }
  if (cmd.op === 'pw_select_track') {
    var tr = pwTrackRows(p);
    if (!tr) return {ok: false, error: "the Arrangement's track headers were not found"};
    if (cmd.index < 0 || cmd.index >= tr.rows.length)
      return {ok: false, error: 'the track headers show ' + tr.rows.length + ' track(s), not ' + (cmd.index + 1)};
    // A plug-in window that is showing keeps keyboard focus, and Live then ignores focus set on
    // a track row: raise the set window first (an accessibility action, no input).
    var main = findMain(p);
    if (main) {
      safe(function () { main.window.actions.byName('AXRaise').perform(); return true; }, false);
      delay(0.3);
    }
    var row = pwKid(tr.outline, tr.rows[cmd.index]);
    row.attributes.byName('AXFocused').value = true;
    delay(0.6);
    return {pressed: 'track row ' + cmd.index};
  }
  if (cmd.op === 'pw_device_button' || cmd.op === 'pw_press_device_button') {
    var d = pwDevice(p, cmd);
    if (d.error && d.found === undefined) return {ok: false, error: d.error};
    if (!d.found) return {found: false, devices: d.devices, error: d.error};
    if (cmd.op === 'pw_device_button') return {found: true, name: d.name, state: d.state, devices: d.devices};
    d.button.actions.byName('AXPress').perform();
    delay(0.7);
    var again = pwDevice(p, cmd);
    return {found: true, pressed: true, state: again.found ? again.state : null, devices: again.devices};
  }
  return undefined;
}
"""
