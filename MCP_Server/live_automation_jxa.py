"""JavaScript for Automation behind the arrangement-automation tools.

Appended to the export driver's script (live_export.JXA_DRIVER), so it shares
that script's helpers (``safe``, ``press``, ``requireFront``, ``SE``) and the
UI-state helpers of live_ui_state.UI_STATE_JXA (``findMain``, ``uiKids``,
``uiName``, ``uiDesc``, ``uiRole``). ``dispatchUi`` hands it every op it does
not know. Every op reads back what it changed; none clicks with the mouse:
controls are pressed or set through accessibility, the context menu is opened
with AXShowMenu, and keys go to Live only after ``requireFront``.

Ops (the Python side is live_track_automation.py):

- ``ta_automation_mode`` {on?}: the Arrangement's Automation Mode switch,
  before and after (pressed only when ``on`` differs).
- ``ta_show_automation`` {scope, track?, control}: open the context menu of a
  control (the Tempo field, a mixer control in the track's mixer panel, or a
  Device View control) and choose "Show Automation".
- ``ta_fold`` {row, on?}: a Track Headers row's fold state (AXDisclosing).
- ``ta_focus``: the element that has keyboard focus.
- ``ta_breakpoint_label``: the value label Live shows next to the selected
  breakpoint (an unfocused edit field in the Arrangement group).
- ``ta_set_field`` {text}: set the focused edit field's text and read it back.
- ``ta_key`` {key}: one key (enter, esc, up, down, delete, opt_left,
  opt_right, digit) to Live, which must be frontmost.
"""

AUTOMATION_JXA = r"""
var TA_KEYS = {enter: [36, []], esc: [53, []], up: [126, []], down: [125, []],
               'delete': [51, []], opt_left: [123, ['option down']],
               opt_right: [124, ['option down']]};
function taArrangement(p) {
  var content = findMain(p);
  if (!content) return null;
  for (var i = 0; i < content.kids.length; i++)
    if (uiRole(content.kids[i]) === 'AXGroup' && uiName(content.kids[i]) === 'Arrangement')
      return content.kids[i];
  return null;
}
function taAutomationSwitch(p) {
  var arr = taArrangement(p);
  if (!arr) return null;
  var groups = uiKids(arr);
  for (var i = 0; i < groups.length; i++) {
    if (uiName(groups[i]) !== 'Arrangement Controls') continue;
    var cs = uiKids(groups[i]);
    for (var j = 0; j < cs.length; j++)
      if (uiDesc(cs[j]) === 'Automation Mode') return cs[j];
  }
  return null;
}
function taSwitchValue(el) {
  var v = safe(function () { return el.value(); }, null);
  return (v === 1 || v === true) ? true : ((v === 0 || v === false) ? false : null);
}
function taRows(p) {
  var arr = taArrangement(p);
  if (!arr) return null;
  var kids = uiKids(arr);
  for (var i = 0; i < kids.length; i++)
    if (uiDesc(kids[i]) === 'Track Headers') return uiKids(kids[i]);
  return null;
}
function taRowName(row) { return String(uiName(row) || '').split(',')[0]; }
function taShowMenuTargets(p, cmd) {
  var content = findMain(p);
  if (!content) return {error: "Live's set window could not be read"};
  var found = [];
  if (cmd.scope === 'song') {
    content.kids.forEach(function (g) {
      if (uiName(g) !== 'Control') return;
      uiKids(g).forEach(function (sub) {
        uiKids(sub).forEach(function (el) { if (uiDesc(el) === 'Tempo') found.push(el); });
      });
    });
    return {found: found, where: 'the Control bar'};
  }
  if (cmd.scope === 'mixer') {
    // The track's mixer panel in the Arrangement (and the Mixer, when shown).
    content.kids.forEach(function (top) {
      uiKids(top).forEach(function (g) {
        if (uiDesc(g) !== 'Mixer Panel Group' || uiName(g) !== cmd.track) return;
        uiKids(g).forEach(function (el) { if (uiDesc(el) === cmd.control) found.push(el); });
      });
    });
    return {found: found.slice(0, 1), where: "the mixer panel of track '" + cmd.track + "'"};
  }
  content.kids.forEach(function (g) {
    if (String(uiName(g) || '').indexOf('Device') < 0 || String(uiName(g) || '').indexOf('Detail') < 0) return;
    var all = safe(function () { return g.entireContents(); }, []);
    for (var i = 0; i < all.length; i++)
      if (uiDesc(all[i]) === cmd.control && uiRole(all[i]) !== 'AXStaticText') found.push(all[i]);
  });
  return {found: found, where: 'the Device View'};
}
function taMenuItems(p) {
  var items = [];
  var ws = safe(function () { return p.windows(); }, []);
  for (var i = 0; i < ws.length; i++) {
    if (safe(function () { return ws[i].subrole(); }, '') !== 'AXUnknown') continue;
    var cs = safe(function () { return ws[i].entireContents(); }, []);
    for (var j = 0; j < cs.length; j++)
      if (uiRole(cs[j]) === 'AXMenuItem') items.push(cs[j]);
  }
  return items;
}
function dispatchAutomation(cmd, p) {
  if (cmd.op === 'ta_automation_mode') {
    var sw = taAutomationSwitch(p);
    if (!sw) return {ok: false, error: "the Arrangement's Automation Mode switch was not found"};
    var before = taSwitchValue(sw);
    if (cmd.on !== undefined && cmd.on !== null && before !== cmd.on) {
      press(sw);
      delay(0.5);
    }
    return {before: before, after: taSwitchValue(sw)};
  }
  if (cmd.op === 'ta_fold') {
    var rows = taRows(p);
    if (!rows) return {ok: false, error: "the Arrangement's track headers were not found"};
    for (var r = 0; r < rows.length; r++) {
      if (taRowName(rows[r]) !== cmd.row || uiName(rows[r]) === 'Automation Lane Header') continue;
      var attr = rows[r].attributes.byName('AXDisclosing');
      var was = safe(function () { return attr.value(); }, null);
      if (cmd.on !== undefined && cmd.on !== null && was !== cmd.on) {
        attr.value = cmd.on;
        delay(0.5);
      }
      return {before: was, after: safe(function () { return attr.value(); }, null)};
    }
    return {ok: false, error: "no track header row named '" + cmd.row + "'"};
  }
  if (cmd.op === 'ta_show_automation') {
    var t = taShowMenuTargets(p, cmd);
    if (t.error) return {ok: false, error: t.error};
    if (t.found.length === 0)
      return {ok: false, error: "no control '" + cmd.control + "' in " + t.where};
    if (t.found.length > 1)
      return {ok: false, error: t.found.length + " controls are named '" + cmd.control + "' in " +
              t.where + ', so the one meant cannot be told apart'};
    t.found[0].actions.byName('AXShowMenu').perform();
    delay(0.7);
    var items = taMenuItems(p), seen = [];
    for (var i = 0; i < items.length; i++) {
      var n = String(safe(function () { return items[i].name(); }, ''));
      seen.push(n);
      if (n === 'Show Automation') {
        items[i].actions.byName('AXPress').perform();
        delay(0.6);
        return {pressed: 'Show Automation', menu: seen};
      }
    }
    requireFront(p, cmd, 'Esc');
    SE.keyCode(53);
    delay(0.3);
    return {ok: false, menu: seen, menu_closed: taMenuItems(p).length === 0,
            error: "the context menu of '" + cmd.control + "' has no 'Show Automation' item"};
  }
  if (cmd.op === 'ta_breakpoint_label') {
    var arrangement = taArrangement(p);
    if (!arrangement) return {ok: false, error: 'the Arrangement view is not showing'};
    var labels = [];
    uiKids(arrangement).forEach(function (el) {
      if (uiRole(el) === 'AXTextField') labels.push(String(safe(function () { return el.value(); }, '') || ''));
    });
    return {labels: labels};
  }
  if (cmd.op === 'ta_focus') {
    var f = safe(function () { return p.attributes.byName('AXFocusedUIElement').value(); }, null);
    if (!f) return {role: null};
    return {role: uiRole(f), description: uiDesc(f), name: String(uiName(f) || ''),
            value: String(safe(function () { return f.value(); }, '') || '')};
  }
  if (cmd.op === 'ta_set_field') {
    var field = safe(function () { return p.attributes.byName('AXFocusedUIElement').value(); }, null);
    if (!field || uiRole(field) !== 'AXTextField')
      return {ok: false, error: 'no edit field has keyboard focus', role: field ? uiRole(field) : null};
    field.value = cmd.text;
    delay(0.2);
    return {value: String(safe(function () { return field.value(); }, ''))};
  }
  if (cmd.op === 'ta_key') {
    var spec = cmd.key === 'digit' ? null : TA_KEYS[cmd.key];
    if (cmd.key !== 'digit' && !spec) return {ok: false, error: 'unknown key ' + cmd.key};
    requireFront(p, cmd, cmd.key);
    if (spec) SE.keyCode(spec[0], {using: spec[1]});
    else SE.keystroke('0');
    delay(0.4);
    return {sent: cmd.key};
  }
  return undefined;
}
"""
