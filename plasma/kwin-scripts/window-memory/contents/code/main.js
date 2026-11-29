// Window memory: puts windows back on the virtual desktop and screen they were on, with their size and position.
//
// Plasma's session restore relaunches apps after login, but on Wayland they all open on the current desktop
// and screen. This script keeps a snapshot of every normal window (stored by window-memory.service, since
// KWin scripts can't write files) and, for windows that appear in the first minutes after KWin starts,
// matches each to a saved entry (same app first, then the closest title) and moves it back.
// "Restore window layout now" (Meta+Ctrl+Alt+R) applies the saved layout to the open windows.
// Apps Plasma doesn't bring back are relaunched by the service (see window-memory.py, relaunch.conf), in two
// passes: terminals and Dolphin, which Plasma can never restore, after 4 s; other apps after 12 s, so ones that
// restore themselves (Firefox) have had their chance and are skipped if they're already running.
const SERVICE = "org.adot.WindowMemory", PATH = "/org/adot/WindowMemory", IFACE = "org.adot.WindowMemory";
const RESTORE_FOR_MS = 180000;   // windows appearing this long after KWin starts are session-restored ones
const SAVE_DELAY_MS = 2000;      // debounce for snapshots
const PERIODIC_MS = 60000;       // fallback snapshot (titles change without other signals)
const KEEP_CLOSED_MS = 120000;   // closed windows stay in the snapshot this long, so logout's close cascade doesn't erase them
const RELAUNCH_EARLY_MS = 4000;  // terminals and Dolphin: nothing else will bring them back, so don't wait
const RELAUNCH_LATE_MS = 12000;  // everything else: Plasma's own restore and autostart go first
const EARLY_CLASSES = ["com.mitchellh.ghostty", "org.kde.dolphin"];
const SETTLE_MS = 3000;          // keep re-applying a restored geometry while the app is still sizing itself
const IGNORE = { "plasmashell": 1, "org.kde.plasmashell": 1, "xwaylandvideobridge": 1, "org.kde.xwaylandvideobridge": 1 };

const startedAt = Date.now();
let loaded = false, loadTries = 0;
let unclaimed = [];   // entries from the saved layout not yet given to a window
let autoRestore = false, saving = false, lastSent = "";
const entries = {};   // key -> last description of a live window
const closedEntries = {}; // key -> description of a recently closed window, with .closed = timestamp
const restored = {};  // key -> true once the window got (or kept) a saved entry
const userMoved = {}; // key -> moved or resized by hand since the screens last changed
const pending = {};   // key -> { r, until, tries } geometry we keep re-applying while the app settles
let queue = [];       // windows that appeared before the saved layout arrived
let tasks = [];       // { at, fn } deferred work, run by the ticker

function key(w) { return w.internalId.toString(); }
function eligible(w) {
    return !!w && w.managed && !w.deleted && w.normalWindow && !w.dialog && !w.utility && !w.transient &&
        !w.skipTaskbar && !w.specialWindow && !w.popupWindow && !IGNORE[w.resourceClass] && w.caption !== "Today note";
}
function rnd(v) { return Math.round(v * 100) / 100; }
function near(a, b) {
    return Math.abs(a.x - b.x) < 2 && Math.abs(a.y - b.y) < 2 && Math.abs(a.width - b.width) < 2 && Math.abs(a.height - b.height) < 2;
}

// ---- timers -------------------------------------------------------------------------------------
function timer(ms, repeat, fn) {
    const t = new QTimer();
    t.interval = ms; t.singleShot = !repeat;
    t.timeout.connect(fn);
    return t;
}
const ticker = timer(250, true, function () {
    const now = Date.now(), due = tasks.filter(function (t) { return t.at <= now; });
    tasks = tasks.filter(function (t) { return t.at > now; });
    due.forEach(function (t) { try { t.fn(); } catch (e) { console.warn("window-memory: " + e); } });
    if (!tasks.length) ticker.stop();
});
function later(ms, fn) { tasks.push({ at: Date.now() + ms, fn: fn }); if (!ticker.active) ticker.start(); }
const saveTimer = timer(SAVE_DELAY_MS, false, save);
const periodic = timer(PERIODIC_MS, true, save);
function scheduleSave() { if (saving) saveTimer.start(); }

// ---- describing windows -------------------------------------------------------------------------
function findOutput(s) {
    if (!s) return null;
    const outs = workspace.screens;
    for (let i = 0; i < outs.length; i++) if (outs[i].name === s.name) return outs[i];
    for (let i = 0; i < outs.length; i++)
        if (s.serial && outs[i].serialNumber === s.serial && outs[i].model === s.model) return outs[i];
    return null;
}
function findDesktop(s) {
    const ds = workspace.desktops;
    for (let i = 0; i < ds.length; i++) if (ds[i].id === s.id) return ds[i];
    for (let i = 0; i < ds.length; i++) if (s.name && ds[i].name === s.name) return ds[i];
    for (let i = 0; i < ds.length; i++) if (ds[i].x11DesktopNumber === s.n) return ds[i];
    return null;
}
function describe(w) {
    const o = w.output, og = o.geometry, g = w.frameGeometry;
    return {
        resourceClass: w.resourceClass, resourceName: w.resourceName, desktopFileName: w.desktopFileName, pid: w.pid,
        caption: w.caption,
        all: w.onAllDesktops,
        desktops: w.desktops.map(function (d) { return { id: d.id, name: d.name, n: d.x11DesktopNumber }; }),
        output: { name: o.name, model: o.model, serial: o.serialNumber },
        geo: { x: rnd(g.x - og.x), y: rnd(g.y - og.y), w: rnd(g.width), h: rnd(g.height) },   // relative to the output
        max: w.maximizeMode, fs: w.fullScreen
    };
}
// While a window's saved screen is unplugged, KWin parks it on another one; keep remembering the
// original screen and geometry (unless the user moves it), so docking again and restoring brings it back.
function describeKeeping(w, prev) {
    const d = describe(w);
    if (prev && prev.output && !findOutput(prev.output) && !userMoved[key(w)]) {
        d.output = prev.output; d.geo = prev.geo; d.max = prev.max; d.fs = prev.fs;
    }
    return d;
}

function save() {
    if (!saving) return;
    const now = Date.now(), list = [];
    workspace.windowList().forEach(function (w) {
        if (!eligible(w)) return;
        const k = key(w);
        try { entries[k] = describeKeeping(w, entries[k]); } catch (e) { return; }
        list.push(Object.assign({}, entries[k], { key: k }));
    });
    Object.keys(closedEntries).forEach(function (k) {
        if (now - closedEntries[k].closed > KEEP_CLOSED_MS) delete closedEntries[k];
        else list.push(closedEntries[k]);
    });
    const text = JSON.stringify({ version: 1, windows: list });
    if (text === lastSent) return;
    callDBus(SERVICE, PATH, IFACE, "Save", text, function (ok) { if (ok) lastSent = text; });
}

// ---- matching -----------------------------------------------------------------------------------
function similarity(a, b) {   // 1 - normalized Levenshtein distance
    a = (a || "").toLowerCase().slice(0, 120); b = (b || "").toLowerCase().slice(0, 120);
    if (a === b) return 1;
    if (!a.length || !b.length) return 0;
    let prev = [], cur = [];
    for (let j = 0; j <= b.length; j++) prev[j] = j;
    for (let i = 1; i <= a.length; i++) {
        cur = [i];
        for (let j = 1; j <= b.length; j++)
            cur[j] = Math.min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (a[i - 1] === b[j - 1] ? 0 : 1));
        prev = cur;
    }
    return 1 - prev[b.length] / Math.max(a.length, b.length);
}
function candidates(w) { return unclaimed.filter(function (e) { return e.resourceClass === w.resourceClass; }).length; }
function claim(w) {   // take the best unclaimed entry for w: same id, else same app with the closest title
    const k = key(w);
    let best = -1, score = -1;
    for (let i = 0; i < unclaimed.length; i++) {
        const e = unclaimed[i];
        if (e.key === k) { best = i; break; }
        if (e.resourceClass !== w.resourceClass) continue;
        const s = similarity(e.caption, w.caption) + (e.resourceName === w.resourceName ? 0.001 : 0);
        if (s > score) { score = s; best = i; }
    }
    return best < 0 ? null : unclaimed.splice(best, 1)[0];
}

// ---- applying -----------------------------------------------------------------------------------
function place(w, r) {
    pending[key(w)] = { r: r, until: Date.now() + SETTLE_MS, tries: 6 };
    w.frameGeometry = r;
}
function onGeometry(w) {
    const k = key(w), p = pending[k];
    if (!p) return;
    if (Date.now() > p.until || w.move || w.resize || w.maximizeMode !== 0 || w.fullScreen) { delete pending[k]; return; }
    if (!near(w.frameGeometry, p.r) && p.tries-- > 0) w.frameGeometry = p.r;
}
function apply(w, e) {   // returns true if anything changed
    let desk = null, changed = false;
    if (e.all) { if (!w.onAllDesktops) { w.onAllDesktops = true; changed = true; } }
    else {
        const ds = [];
        const ids = [];
        (e.desktops || []).forEach(function (s) { const d = findDesktop(s); if (d && ids.indexOf(d.id) < 0) { ds.push(d); ids.push(d.id); } });
        if (ds.length) {
            desk = ds[0];
            const cur = w.desktops.map(function (d) { return d.id; });
            const same = !w.onAllDesktops && cur.length === ids.length && ids.every(function (id) { return cur.indexOf(id) >= 0; });
            if (!same) { w.desktops = ds; changed = true; }
        }
    }
    const out = findOutput(e.output);
    if (!out || !e.geo) return changed;   // saved screen is gone: leave it on the screen it is on
    if (w.fullScreen && !e.fs) { w.fullScreen = false; changed = true; }
    if (w.maximizeMode !== 0 && w.maximizeMode !== e.max) { w.setMaximize(false, false); changed = true; }
    const a = workspace.clientArea(KWin.MaximizeArea, out, desk || workspace.currentDesktop), og = out.geometry;
    const width = Math.min(e.geo.w, a.width), height = Math.min(e.geo.h, a.height);
    const r = {
        x: Math.max(a.x, Math.min(og.x + e.geo.x, a.x + a.width - width)),
        y: Math.max(a.y, Math.min(og.y + e.geo.y, a.y + a.height - height)),
        width: width, height: height
    };
    if (w.maximizeMode === 0 && !w.fullScreen && w.moveable && !near(w.frameGeometry, r)) {
        if (w.resizeable) place(w, r);
        else place(w, { x: r.x, y: r.y, width: w.frameGeometry.width, height: w.frameGeometry.height });
        changed = true;
    } else if (w.output.name !== out.name && w.moveableAcrossScreens) { workspace.sendClientToScreen(w, out); changed = true; }
    if (e.max && w.maximizeMode !== e.max && w.maximizable) { w.setMaximize(!!(e.max & 1), !!(e.max & 2)); changed = true; }
    if (e.fs && !w.fullScreen && w.fullScreenable) { w.fullScreen = true; changed = true; }
    return changed;
}
function restoreFromLayout(w) {   // returns true if the window was moved
    if (!eligible(w) || restored[key(w)]) return false;
    const e = claim(w);
    if (!e) return false;
    restored[key(w)] = true;
    entries[key(w)] = e;
    try { return apply(w, e); } catch (err) { console.warn("window-memory: restore failed: " + err); return false; }
}
function autoMatch(w) {
    if (Date.now() - startedAt > RESTORE_FOR_MS || !eligible(w)) return;
    // With several saved windows of this app, give the title a moment to settle before choosing.
    const run = function () {
        const cls = w.resourceClass;
        if (restoreFromLayout(w)) console.info("window-memory: restored a window of " + cls);
    };
    if (candidates(w) > 1 || !w.caption) later(1500, function () { if (!w.deleted) run(); });
    else run();
}

// Manual "Restore window layout now": windows that never got a saved entry (e.g. apps that came back late)
// take one from the layout KWin started with; the rest go back to their last saved desktop, screen and geometry.
function restoreNow() {
    let seen = 0, moved = 0;
    workspace.windowList().forEach(function (w) {
        if (!eligible(w)) return;
        const k = key(w);
        seen++;
        try {
            if (!restored[k] && candidates(w)) { if (restoreFromLayout(w)) moved++; }
            else if (entries[k] && apply(w, entries[k])) moved++;
        } catch (err) { console.warn("window-memory: restore failed: " + err); }
    });
    console.info("window-memory: restore now: " + moved + " of " + seen + " windows moved");
}

// ---- wiring -------------------------------------------------------------------------------------
function setup(w) {
    if (!w.normalWindow) return;
    const k = key(w);
    w.frameGeometryChanged.connect(function () { onGeometry(w); scheduleSave(); });
    w.desktopsChanged.connect(scheduleSave);
    w.outputChanged.connect(scheduleSave);
    w.maximizedChanged.connect(scheduleSave);
    w.fullScreenChanged.connect(scheduleSave);
    w.interactiveMoveResizeFinished.connect(function () { userMoved[k] = true; scheduleSave(); });
}
function onAdded(w) {
    try { setup(w); } catch (e) { console.warn("window-memory: " + e); }
    if (!eligible(w)) return;
    scheduleSave();
    if (!autoRestore) return;
    if (loaded) autoMatch(w); else queue.push(w);
}
function onRemoved(w) {
    const k = key(w);
    let e = entries[k];
    try { if (eligible(w) || e) e = describeKeeping(w, e); } catch (err) { }
    if (e && saving) closedEntries[k] = Object.assign({}, e, { key: k, closed: Date.now() });
    delete entries[k]; delete restored[k]; delete userMoved[k]; delete pending[k];
    scheduleSave();
}

function onLoaded(text) {
    if (loaded) return;
    loaded = true;
    let saved = [];
    try { saved = text ? (JSON.parse(text).windows || []) : []; } catch (e) { console.warn("window-memory: bad layout: " + e); }
    unclaimed = saved.map(function (e) {   // layouts saved by version 1.0 used short key names
        if (e.cls && !e.resourceClass) { e.resourceClass = e.cls; e.resourceName = e.name; delete e.cls; delete e.name; }
        return e;
    });
    // Windows already open (the script was reloaded mid-session) keep their own entry.
    workspace.windowList().forEach(function (w) {
        if (!eligible(w)) return;
        const k = key(w);
        for (let i = 0; i < unclaimed.length; i++)
            if (unclaimed[i].key === k) { entries[k] = unclaimed.splice(i, 1)[0]; restored[k] = true; break; }
    });
    if (!autoRestore) unclaimed = [];   // mid-session: leftovers belong to windows closed earlier
    queue.forEach(function (w) { if (!w.deleted) autoMatch(w); });
    queue = [];
    if (!autoRestore) { saving = true; save(); }
}
// Ask the service to start the apps whose saved windows haven't come back; their windows then arrive
// inside the restore window and get placed like any other. Once per KWin start, and only after a login.
function relaunchMissing(phase) {
    if (!loaded) { if (Date.now() - startedAt < RESTORE_FOR_MS - 60000) later(2000, function () { relaunchMissing(phase); }); return; }
    const early = function (e) { return EARLY_CLASSES.indexOf(e.resourceClass || e.cls) >= 0; };
    const batch = unclaimed.filter(function (e) { return phase === "early" ? early(e) : !early(e); });
    if (!batch.length) return;
    callDBus(SERVICE, PATH, IFACE, "Relaunch", JSON.stringify({ version: 2, phase: phase, windows: batch }), function (summary) {
        console.info("window-memory: relaunch (" + phase + "): " + summary);
    });
}
function load() {
    if (loaded) return;
    callDBus(SERVICE, PATH, IFACE, "Load", onLoaded);
    if (++loadTries < 12) later(5000, load);   // the call has no reply if the service isn't up yet
    else if (!autoRestore) onLoaded("");
}

// KWin just started (no app windows yet): this is a login or a KWin restart, so restore what comes back.
autoRestore = !workspace.windowList().some(eligible);
workspace.windowList().forEach(setup);
workspace.windowAdded.connect(onAdded);
workspace.windowRemoved.connect(onRemoved);
workspace.desktopsChanged.connect(scheduleSave);
workspace.screensChanged.connect(function () { Object.keys(userMoved).forEach(function (k) { delete userMoved[k]; }); scheduleSave(); });
periodic.start();
const restoreEnd = timer(RESTORE_FOR_MS, false, function () { saving = true; save(); });   // don't overwrite the layout while restoring it
if (autoRestore) {
    restoreEnd.start();
    later(RELAUNCH_EARLY_MS, function () { relaunchMissing("early"); });
    later(RELAUNCH_LATE_MS, function () { relaunchMissing("late"); });
}
load();

registerShortcut("Window memory: restore layout", "Restore window layout now (window memory)", "Meta+Ctrl+Alt+R", restoreNow);
