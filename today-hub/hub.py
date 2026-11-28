#!/usr/bin/env python3
"""Backend for the "Today" Plasma widget.

Commands (all print JSON):
  data                         events + tasks for the widget
  add-thought <urlencoded>     append a timestamped line to Inbox.md
  add-task    <urlencoded>     append "- [ ] text" to Tasks.md
  note <type> <entry> <links>  sticky-note entry (all URL-encoded): Inbox.md + the Google Sheet "Log" tab
  sheet-flush                  retry Sheet rows that couldn't be sent earlier
  toggle-task <line> <urlenc>  flip [ ]/[x] on that line if its text still matches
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


def read_tasks():
    if not TASKS.exists():
        return []
    tasks = []
    for i, line in enumerate(TASKS.read_text().splitlines(), start=1):
        m = TASK_RE.match(line)
        if m:
            tasks.append({"line": i, "text": m.group(4).strip(), "done": m.group(2).lower() == "x"})
    return tasks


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
            append_line(TASKS, f"- [ ] {text}")
        out({"ok": bool(text)})
    elif cmd == "log-focus":
        minutes, task = int(args[0]), urllib.parse.unquote(args[1]).strip() if len(args) > 1 else ""
        append_line(FOCUS, f"- {dt.datetime.now():%Y-%m-%d %H:%M} · {minutes} min" + (f" · {task}" if task else ""))
        out({"ok": True, **focus_today()})
    elif cmd == "tasks":                       # fast: no calendar work, safe to poll every few seconds
        out({"tasks": read_tasks()})
    elif cmd == "focus-today":
        out(focus_today())
    elif cmd == "toggle-task":
        n, expected = int(args[0]), urllib.parse.unquote(args[1]).strip()
        lines = TASKS.read_text().splitlines()
        m = TASK_RE.match(lines[n - 1]) if 0 < n <= len(lines) else None
        if not m or m.group(4).strip() != expected:
            out({"ok": False, "error": "Tasks.md changed; refreshed"})
            return
        lines[n - 1] = m.group(1) + (" " if m.group(2).lower() == "x" else "x") + m.group(3) + m.group(4)
        TASKS.write_text("\n".join(lines) + "\n")
        out({"ok": True})
    else:
        out({"ok": False, "error": f"unknown command {cmd}"})


if __name__ == "__main__":
    main()
