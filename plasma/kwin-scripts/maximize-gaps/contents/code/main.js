// Maximize with Gaps — turns a full maximize into "fill the work area minus GAP on every side".
// Maximizing a gapped window again restores its previous geometry. Fullscreen is untouched.
const GAP = 10;
const SETTLE_MS = 1500;   // how long we keep re-applying a geometry while the app catches up

const normalGeom = {};    // id -> last geometry while floating
const gapped = {};        // id -> geometry to restore when un-gapping
const pending = {};       // id -> { r, until, tries }  geometry we're waiting for the app to accept

function key(w) { return w.internalId.toString(); }
function eligible(w) { return w.normalWindow && w.resizeable && w.moveable && !w.fullScreen && !w.transient; }
function rect(r) { return { x: r.x, y: r.y, width: r.width, height: r.height }; }
function target(w) {
  const a = workspace.clientArea(KWin.MaximizeArea, w);
  return { x: a.x + GAP, y: a.y + GAP, width: a.width - 2 * GAP, height: a.height - 2 * GAP };
}
function near(a, b) {
  return Math.abs(a.x - b.x) < 4 && Math.abs(a.y - b.y) < 4 &&
         Math.abs(a.width - b.width) < 4 && Math.abs(a.height - b.height) < 4;
}
function place(w, r) {
  pending[key(w)] = { r: r, until: Date.now() + SETTLE_MS, tries: 10 };
  w.frameGeometry = r;
}

function onMaximized(w) {
  if (!eligible(w) || w.maximizeMode !== 3) return;   // only full (both-direction) maximize
  const id = key(w);
  const restoreTo = gapped[id];
  if (!restoreTo) gapped[id] = normalGeom[id] || null;
  w.setMaximize(false, false);
  if (restoreTo) { delete gapped[id]; place(w, restoreTo); }          // gapped -> restore
  else {                                                               // floating -> gapped
    if (!gapped[id]) gapped[id] = rect(w.frameGeometry);
    place(w, target(w));
  }
}

function onGeometry(w) {
  if (w.maximizeMode !== 0) return;
  const id = key(w), now = Date.now(), cur = rect(w.frameGeometry), p = pending[id];
  if (p && now < p.until) {
    // Keep enforcing for the whole settle window: the app's late reply to the
    // un-maximize can arrive after our geometry was first accepted.
    if (!near(cur, p.r) && p.tries-- > 0) { w.frameGeometry = p.r; }
    return;
  }
  delete pending[id];
  // KWin resizes to the full area a moment before it reports the maximize; ignore that step.
  if (near(cur, rect(workspace.clientArea(KWin.MaximizeArea, w)))) return;
  if (gapped[id]) { if (!near(cur, target(w))) delete gapped[id]; }   // user moved/resized: now floating
  else normalGeom[id] = cur;
}

// Snapped (quick-tiled) windows: inset by GAP at screen edges and GAP/2 between neighbours,
// so they never touch the top bar (which keeps it floating) and match maximized windows.
function onTile(w) {
  if (!eligible(w) || !w.tile) return;
  const t = w.tile.absoluteGeometry, a = workspace.clientArea(KWin.MaximizeArea, w);
  const edge = function (v, e) { return Math.abs(v - e) < 2; };
  const l = edge(t.x, a.x) ? GAP : GAP / 2;
  const r = edge(t.x + t.width, a.x + a.width) ? GAP : GAP / 2;
  const tp = edge(t.y, a.y) ? GAP : GAP / 2;
  const b = edge(t.y + t.height, a.y + a.height) ? GAP : GAP / 2;
  delete gapped[key(w)];
  place(w, { x: t.x + l, y: t.y + tp, width: t.width - l - r, height: t.height - tp - b });
}

function setup(w) {
  if (!w.normalWindow) return;
  try {
  if (w.tileChanged) w.tileChanged.connect(function () { onTile(w); });
  if (w.maximizeMode === 0) normalGeom[key(w)] = rect(w.frameGeometry);
  w.maximizedChanged.connect(function () { onMaximized(w); });
  w.frameGeometryChanged.connect(function () { onGeometry(w); });
  w.closed.connect(function () { const id = key(w); delete normalGeom[id]; delete gapped[id]; delete pending[id]; });
  } catch (e) { print('maximize-gaps setup error: ' + e); }
}

workspace.windowList().forEach(function (w) {
  setup(w);
  if (eligible(w) && w.maximizeMode === 3) onMaximized(w);
});
workspace.windowAdded.connect(setup);
