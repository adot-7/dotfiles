#!/usr/bin/env python3
"""Backend for the "Today" Plasma widget.

Commands (all print JSON):
  data                         events + tasks for the widget
  add-thought <urlencoded>     append a timestamped line to Inbox.md
  add-task    <urlencoded>     append "- [ ] text" to Tasks.md
  note <type> <entry> <links>  sticky-note entry (all URL-encoded): Inbox.md + the Google Sheet "Log" tab
  sheet-flush                  retry Sheet rows that couldn't be sent earlier
  toggle-task <id> <urlenc>    tick/untick a task (id from the task list; text must still match)
  move-task <id> <urlenc> today|later
  tasks                        tasks only (also tidies: stale Today -> Later, yesterday's done -> archive)
  refresh                      force re-download of the calendar
Text arguments are URL-encoded by the widget so nothing is interpreted by the shell.
"""
import datetime as dt
import fcntl
import subprocess
import time
import json
import os
import re
import sys
import tempfile
import urllib.parse
import urllib.request
from pathlib import Path

CFG = json.loads(Path("~/.config/today-hub/config.json").expanduser().read_text())
VAULT = Path(CFG["vault_dir"])
INBOX = VAULT / CFG["inbox"]
TASKS = VAULT / CFG["tasks"]
CACHE = Path("~/.cache/today-hub/calendar.ics").expanduser()
TASK_RE = re.compile(r"^(\s*[-*] \[)([ xX])(\] )(.*)$")


def out(obj):
    print(json.dumps(obj, ensure_ascii=False))


def local_tz():
    return dt.datetime.now().astimezone().tzinfo


def fetch_calendar(force=False):
    """Return ICS bytes, using a cache refreshed every refresh_minutes."""
    CACHE.parent.mkdir(parents=True, exist_ok=True)
    max_age = CFG.get("refresh_minutes", 10) * 60
    fresh = CACHE.exists() and (dt.datetime.now().timestamp() - CACHE.stat().st_mtime) < max_age
    error = None
    if force or not fresh:
        try:
            url = Path(CFG["ical_url_file"]).read_text().strip()
            req = urllib.request.Request(url, headers={"User-Agent": "today-hub/1.0"})
            with urllib.request.urlopen(req, timeout=15) as r:
                data = r.read()
            fd, tmp = tempfile.mkstemp(dir=CACHE.parent)
            with os.fdopen(fd, "wb") as f:
                f.write(data)
            os.replace(tmp, CACHE)
        except Exception as e:  # offline etc. -> fall back to cache
            error = f"Couldn't refresh calendar: {e.__class__.__name__}"
    return (CACHE.read_bytes() if CACHE.exists() else None), error


def events():
    import icalendar
    import recurring_ical_events

    raw, error = fetch_calendar()
    if raw is None:
        return [], error or "No calendar data yet"
    tz = local_tz()
    today = dt.date.today()
    start = dt.datetime.combine(today.replace(day=1), dt.time(), tz)   # whole current month for the grid
    end = dt.datetime.combine(today + dt.timedelta(days=CFG.get("days_ahead", 30)), dt.time(), tz)
    cal = icalendar.Calendar.from_ical(raw)
    items = []
    for ev in recurring_ical_events.of(cal).between(start, end):
        s, e = ev.get("DTSTART").dt, (ev.get("DTEND").dt if ev.get("DTEND") else None)
        all_day = not isinstance(s, dt.datetime)
        if all_day:
            s_local = dt.datetime.combine(s, dt.time(), tz)
            e_local = dt.datetime.combine(e, dt.time(), tz) if e else s_local + dt.timedelta(days=1)
        else:
            s_local = (s if s.tzinfo else s.replace(tzinfo=tz)).astimezone(tz)
            e_local = (e if (e and e.tzinfo) else (e.replace(tzinfo=tz) if e else s_local)).astimezone(tz)
        if str(ev.get("STATUS", "")).upper() == "CANCELLED":
            continue
        items.append({
            "title": str(ev.get("SUMMARY", "(no title)")),
            "start": s_local.isoformat(),
            "end": e_local.isoformat(),
            "allDay": all_day,
            "location": str(ev.get("LOCATION", "") or ""),
        })
    items.sort(key=lambda x: (x["start"], not x["allDay"]))
    return items, error


# ---------- tasks: "## Today" / "## Later" in Tasks.md, Obsidian-Tasks-style date markers ----------
#   ➕ date  created      ⏳ date  put on Today (scheduled)      ✅ date  done
# Tidy rules (applied whenever tasks are read; the file is only rewritten if something changes):
#   * done tasks stay visible the day they're ticked, then move to "Tasks Archive.md" under their date
#   * a Today task left undone for STALE_DAYS drops to Later
#   * tasks outside the two sections (older files, hand edits) join Today
ARCHIVE = VAULT / CFG.get("tasks_archive", "private/Tasks Archive.md")
STALE_DAYS = int(CFG.get("stale_days", 2))
LATER_OLD_DAYS = 14
META_RE = re.compile(r"\s*(➕|⏳|✅)\s*(\d{4}-\d{2}-\d{2})")


def _meta(text):
    found = {k: dt.date.fromisoformat(v) for k, v in META_RE.findall(text)}
    return META_RE.sub("", text).strip(), found


def _task_line(done, text, meta):
    order = [("➕", "created"), ("⏳", "today"), ("✅", "done")]
    tail = "".join(f" {sym} {meta[key].isoformat()}" for sym, key in order if meta.get(key))
    return f"- [{'x' if done else ' '}] {text}{tail}"


def _load_tasks():
    """-> (preamble lines, today, later, other trailing lines). Tasks are dicts."""
    lines = TASKS.read_text().splitlines() if TASKS.exists() else ["---", "title: Tasks", "tags: [tasks]", "---"]
    pre, other, today, later, section = [], [], [], [], None
    for line in lines:
        h = re.match(r"^##\s+(.*?)\s*$", line)
        if h:
            name = h.group(1).lower()
            section = name if name in ("today", "later") else "other"
            if section == "other":
                other.append(line)
            continue
        m = TASK_RE.match(line)
        if m and section != "other":
            text, found = _meta(m.group(4))
            t = {"done": m.group(2).lower() == "x", "text": text,
                 "meta": {{"➕": "created", "⏳": "today", "✅": "done"}[k]: v for k, v in found.items()}}
            (later if section == "later" else today).append(t)
        elif section == "other":
            other.append(line)
        elif section is None:
            pre.append(line)
        # blank/stray lines inside Today/Later are dropped; the sections are regenerated
    while pre and not pre[-1].strip():
        pre.pop()
    return pre, today, later, other


def _save_tasks(pre, today, later, other):
    out = pre + ["", "## Today"] + [_task_line(t["done"], t["text"], t["meta"]) for t in today]
    out += ["", "## Later"] + [_task_line(t["done"], t["text"], t["meta"]) for t in later]
    if other:
        out += [""] + other
    text = "\n".join(out).rstrip("\n") + "\n"
    if not TASKS.exists() or TASKS.read_text() != text:
        tmp = TASKS.with_name("." + TASKS.name + ".tmp")
        tmp.write_text(text); tmp.replace(TASKS)


def tidy_tasks():
    pre, today, later, other = _load_tasks()
    if not TASKS.exists():
        pre += ["To-dos from the desktop widget. Tick them here or in the widget; both edit this file."]
    now = dt.date.today()
    archive = []
    for lst in (today, later):
        for t in list(lst):
            if t["done"]:
                t["meta"].setdefault("done", now)
                if t["meta"]["done"] < now:
                    archive.append(t); lst.remove(t)
            else:
                t["meta"].pop("done", None)
    for t in list(today):
        if t["done"]:
            continue
        t["meta"].setdefault("today", now)
        if (now - t["meta"]["today"]).days >= STALE_DAYS:
            t["meta"].pop("today"); today.remove(t); later.insert(0, t)
    for t in later:
        if not t["done"]:
            t["meta"].pop("today", None)
    if archive:
        _archive(archive)
    _save_tasks(pre, today, later, other)
    return today, later


def _archive(tasks):
    body = ARCHIVE.read_text() if ARCHIVE.exists() else "---\ntitle: Tasks Archive\ntags: [tasks]\n---\nDone tasks, moved here the day after they were ticked.\n"
    by_day = {}
    for t in tasks:
        by_day.setdefault(t["meta"]["done"].isoformat(), []).append(_task_line(True, t["text"], t["meta"]))
    for day in sorted(by_day):
        heading = f"## {day}"
        if heading in body.splitlines():
            lines = body.splitlines(); i = lines.index(heading) + 1
            while i < len(lines) and lines[i].startswith("- "):
                i += 1
            lines[i:i] = by_day[day]; body = "\n".join(lines) + "\n"
        else:
            body = body.rstrip("\n") + f"\n\n{heading}\n" + "\n".join(by_day[day]) + "\n"
    ARCHIVE.write_text(body)


def read_tasks():
    """Tasks for the widgets. id = "<section>:<index>"; text has the date markers stripped."""
    today, later = tidy_tasks()
    now, out = dt.date.today(), []
    for sec, lst in (("today", today), ("later", later)):
        for i, t in enumerate(lst):
            m = t["meta"]
            out.append({"id": f"{sec}:{i}", "section": sec, "text": t["text"], "done": t["done"],
                        "daysOnToday": (now - m["today"]).days if sec == "today" and m.get("today") else None,
                        "ageDays": (now - m["created"]).days if m.get("created") else None,
                        "old": sec == "later" and m.get("created") is not None and (now - m["created"]).days >= LATER_OLD_DAYS})
    return out


def _find(lst_today, lst_later, tid, expected):
    sec, _, idx = tid.partition(":")
    lst = lst_today if sec == "today" else lst_later
    i = int(idx) if idx.isdigit() else -1
    if 0 <= i < len(lst) and lst[i]["text"] == expected:
        return lst, i
    for lst2 in (lst_today, lst_later):                       # file changed underneath: match by text
        for j, t in enumerate(lst2):
            if t["text"] == expected:
                return lst2, j
    return None, -1


def task_op(op, tid, expected, arg=""):
    pre, today, later, other = _load_tasks()
    lst, i = _find(today, later, tid, expected)
    if lst is None:
        return {"ok": False, "error": "Tasks.md changed; refreshed"}
    t, now = lst[i], dt.date.today()
    if op == "toggle":
        t["done"] = not t["done"]
        t["meta"]["done"] = now
        if not t["done"]:
            t["meta"].pop("done")
    elif op == "move":
        lst.pop(i)
        if arg == "today":
            t["meta"]["today"] = now; today.append(t)
        else:
            t["meta"].pop("today", None); later.insert(0, t)
    _save_tasks(pre, today, later, other)
    return {"ok": True}


def add_task(text, where="today"):
    pre, today, later, other = _load_tasks()
    now = dt.date.today()
    t = {"done": False, "text": text, "meta": {"created": now, **({"today": now} if where == "today" else {})}}
    (today if where == "today" else later).append(t)
    _save_tasks(pre, today, later, other)


FOCUS = VAULT / "private/Focus.md"


def focus_today():
    """Number of focus sessions and minutes logged today."""
    if not FOCUS.exists():
        return {"sessions": 0, "minutes": 0}
    prefix, n, mins = f"- {dt.date.today():%Y-%m-%d}", 0, 0
    for line in FOCUS.read_text().splitlines():
        if line.startswith(prefix):
            m = re.search(r"· (\d+) min", line)
            if m:
                n += 1; mins += int(m.group(1))
    return {"sessions": n, "minutes": mins}


# ---------- Google Sheet log (Apps Script web app; URL + token in ~/.config/today-hub/sheet.json) ----------
SHEET_CFG = Path("~/.config/today-hub/sheet.json").expanduser()
SHEET_QUEUE = Path("~/.local/share/today-hub/sheet-queue")     # one JSON file per row, sent oldest first
OLD_QUEUE = Path("~/.local/share/today-hub/sheet-queue.jsonl").expanduser()
SHEET_QUEUE = SHEET_QUEUE.expanduser()
NOTE_TYPES = ("log", "win", "learning", "idea", "video idea")


def _sheet_cfg():
    try:
        cfg = json.loads(SHEET_CFG.read_text())
        return cfg if cfg.get("url") and cfg.get("token") else None
    except Exception:
        return None


def _post_row(cfg, row):
    body = json.dumps({"token": cfg["token"], **row}).encode()
    req = urllib.request.Request(cfg["url"], data=body, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=15) as r:      # Apps Script answers via a redirect; urllib follows it
        return json.loads(r.read().decode() or "{}").get("ok") is True


def queue_row(row):
    """Queue a row (atomic file write) and start a background sender. Returns at once: 'pending' | 'off'."""
    if not _sheet_cfg():
        return "off"
    SHEET_QUEUE.mkdir(parents=True, exist_ok=True)
    name = f"{time.time_ns()}-{os.getpid()}.json"
    tmp = SHEET_QUEUE / ("." + name)
    tmp.write_text(json.dumps(row)); tmp.rename(SHEET_QUEUE / name)
    start_flush()
    return "pending"


def queued():
    if OLD_QUEUE.exists():                                   # migrate the earlier single-file queue
        SHEET_QUEUE.mkdir(parents=True, exist_ok=True)
        for i, l in enumerate(OLD_QUEUE.read_text().splitlines()):
            if l.strip():
                (SHEET_QUEUE / f"0{i:04d}-old.json").write_text(l)
        OLD_QUEUE.unlink()
    return sorted(SHEET_QUEUE.glob("[!.]*.json")) if SHEET_QUEUE.is_dir() else []


def start_flush():
    subprocess.Popen([sys.executable, os.path.abspath(__file__), "sheet-flush"], start_new_session=True,
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def sheet_flush():
    """Send every queued row; only one sender runs at a time. Rows that fail stay queued for the next try."""
    cfg = _sheet_cfg()
    if not cfg:
        return "off"
    lock = open(SHEET_QUEUE.parent / "sheet-queue.lock", "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        return "busy"                                        # another sender is running and will pick new rows up
    while True:
        rows = queued()
        if not rows:
            return "sent"
        for f in rows:
            try:
                if not _post_row(cfg, json.loads(f.read_text())):
                    raise RuntimeError
                f.unlink()
            except Exception:
                return "queued"


def sheet_row(kind, entry, links=""):
    return {"epochMs": int(dt.datetime.now().timestamp() * 1000), "type": kind, "entry": entry, "links": links}


# ---------- shared Focus timer state (all widget instances read/write one file) ----------
STATE_DIR = Path("~/.local/state/today-hub").expanduser()
FOCUS_STATE = STATE_DIR / "focus.json"
FOCUS_DEFAULT = {"mode": "focus", "focusMin": 25, "breakMin": 5, "running": False, "endsAt": 0,
                 "remaining": 25 * 60, "task": "", "finished": "", "seg": ""}


def _now_ms():
    return int(time.time() * 1000)


def _focus_locked(fn):
    """Run fn(state) -> (state, result) under an exclusive lock; write state atomically."""
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    with open(STATE_DIR / "focus.lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            st = {**FOCUS_DEFAULT, **json.loads(FOCUS_STATE.read_text())}
        except Exception:
            st = dict(FOCUS_DEFAULT)
        new, result = fn(dict(st))
        if new != st:
            new["seg"] = new.get("seg") or os.urandom(4).hex()
            tmp = FOCUS_STATE.with_suffix(".tmp"); tmp.write_text(json.dumps(new)); tmp.replace(FOCUS_STATE)
            if new.get("mode") == "focus" and new.get("running"):     # deep focus: Do Not Disturb while it runs
                subprocess.Popen(["/usr/bin/python3", "-I", str(Path(__file__).with_name("focus-dnd.py"))],
                                 start_new_session=True, stdin=subprocess.DEVNULL,
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return new, result


def focus_set(patch):
    def apply(st):
        cur_running = st["running"]
        st.update({k: v for k, v in patch.items() if k in FOCUS_DEFAULT and k != "seg"})
        if patch.get("action") == "toggle":                   # start / pause
            if cur_running:
                st["remaining"] = max(0, round((st["endsAt"] - _now_ms()) / 1000)); st["running"] = False
            else:
                st["endsAt"] = _now_ms() + st["remaining"] * 1000; st["running"] = True
        elif patch.get("action") in ("reset", "preset"):
            st["running"] = False
            if patch.get("action") == "preset":
                st["mode"] = "focus"
            st["remaining"] = (st["focusMin"] if st["mode"] == "focus" else st["breakMin"]) * 60
            st["seg"] = os.urandom(4).hex()
        return st, None
    st, _ = _focus_locked(apply)
    return st


def focus_finish(seg, force=False):
    """End the current segment once (the first widget to ask wins); log focus minutes; start the break."""
    def apply(st):
        if st["seg"] != seg:
            return st, {"claimed": False}
        left = max(0, (st["endsAt"] - _now_ms()) / 1000) if st["running"] else st["remaining"]
        if not force and (not st["running"] or left > 1.5):
            return st, {"claimed": False}
        res = {"claimed": True}
        if st["mode"] == "focus":
            minutes = st["focusMin"] if not force else max(0, round((st["focusMin"] * 60 - left) / 60))
            if minutes:
                append_line(FOCUS, f"- {dt.datetime.now():%Y-%m-%d %H:%M} · {minutes} min" + (f" · {st['task']}" if st["task"] else ""))
            res["notify"] = ["Focus session done", (st["task"] + " · " if st["task"] else "") + f"take a {st['breakMin']} min break"]
            st.update(mode="break", running=True, endsAt=_now_ms() + st["breakMin"] * 60_000,
                      remaining=st["breakMin"] * 60, finished=st["task"])
        else:
            res["notify"] = ["Break over", "Ready for the next focus session"]
            st.update(mode="focus", running=False, remaining=st["focusMin"] * 60, endsAt=0)
        st["seg"] = os.urandom(4).hex()
        return st, res
    st, res = _focus_locked(apply)
    return {**res, "state": st, **focus_today()}


def append_line(path: Path, line: str):
    path.parent.mkdir(parents=True, exist_ok=True)
    text = path.read_text() if path.exists() else ""
    if text and not text.endswith("\n"):
        text += "\n"
    path.write_text(text + line + "\n")


def main():
    cmd, args = (sys.argv[1] if len(sys.argv) > 1 else "data"), sys.argv[2:]
    if cmd in ("data", "refresh"):
        if cmd == "refresh":
            fetch_calendar(force=True)
        ev, err = events()
        tasks = read_tasks()
        if queued():                              # retry rows that failed earlier (offline etc.), in the background
            start_flush()
        out({"events": ev, "tasks": tasks, "error": err, "vaultName": CFG.get("vault_name", ""),
             "openTasks": sum(not t["done"] for t in tasks),
             "inboxLines": sum(1 for l in INBOX.read_text().splitlines() if l.startswith("- ")) if INBOX.exists() else 0})
    elif cmd == "add-thought":
        text = urllib.parse.unquote(args[0]).strip()
        sheet = "off"
        if text:
            append_line(INBOX, f"- {dt.datetime.now():%Y-%m-%d %H:%M} · {text}")
            sheet = queue_row(sheet_row("log", text))
        out({"ok": bool(text), "sheet": sheet})
    elif cmd == "note":
        kind, entry, links = (urllib.parse.unquote(a) for a in (args + ["", "", ""])[:3])
        kind = kind if kind in NOTE_TYPES else "log"
        if not entry.strip():
            out({"ok": False, "error": "empty note"}); return
        body = entry.rstrip().replace("\n", "\n    ")          # keep multi-line notes inside one bullet
        line = f"- {dt.datetime.now():%Y-%m-%d %H:%M} · **{kind}** · {body}"
        for l in (x.strip() for x in links.splitlines()):
            if l:
                line += f"\n    - {l}"
        append_line(INBOX, line)
        out({"ok": True, "sheet": queue_row(sheet_row(kind, entry.rstrip(), links.strip()))})
    elif cmd == "sheet-flush":
        out({"sheet": sheet_flush()})
    elif cmd == "add-task":
        text = urllib.parse.unquote(args[0]).strip()
        if text:
            add_task(text, args[1] if len(args) > 1 and args[1] == "later" else "today")
        out({"ok": bool(text)})
    elif cmd == "move-task":                   # move-task <id> <urlenc text> today|later
        out(task_op("move", args[0], urllib.parse.unquote(args[1]).strip(), args[2]))
    elif cmd == "log-focus":
        minutes, task = int(args[0]), urllib.parse.unquote(args[1]).strip() if len(args) > 1 else ""
        append_line(FOCUS, f"- {dt.datetime.now():%Y-%m-%d %H:%M} · {minutes} min" + (f" · {task}" if task else ""))
        out({"ok": True, **focus_today()})
    elif cmd == "tasks":                       # fast: no calendar work, safe to poll every few seconds
        out({"tasks": read_tasks()})
    elif cmd == "focus-today":
        out(focus_today())
    elif cmd == "focus-get":
        st, _ = _focus_locked(lambda st: (st, None))
        out({"state": st, **focus_today()})
    elif cmd == "focus-set":                  # focus-set <urlenc json>: fields and/or "action": toggle|reset|preset
        out({"state": focus_set(json.loads(urllib.parse.unquote(args[0])))})
    elif cmd == "focus-finish":               # focus-finish <seg> [force]
        out(focus_finish(args[0], len(args) > 1 and args[1] == "force"))
    elif cmd == "watch-dirs":                 # directories the widgets watch for instant refresh
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        out({"tasks": str(TASKS.parent), "state": str(STATE_DIR)})
    elif cmd == "toggle-task":                 # toggle-task <id> <urlenc text>
        out(task_op("toggle", args[0], urllib.parse.unquote(args[1]).strip()))
    else:
        out({"ok": False, "error": f"unknown command {cmd}"})


if __name__ == "__main__":
    main()
