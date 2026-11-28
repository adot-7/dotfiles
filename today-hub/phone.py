#!/usr/bin/env python3
"""Phone bridge: herdr agent alerts on your phone via a Telegram bot, and replies back to the agents.

  phone.py            run the daemon (systemd user unit phone-bridge.service)
  phone.py check      print what the daemon would do with the current config (no network)

Config: ~/.config/today-hub/phone.json (created on first run, chmod 600)
  enabled, telegram_token, chat_id (set by pairing), pair_code, hold_during_focus, limit_warn_percent,
  optional api_base (default https://api.telegram.org; tests point it at a local fake server)

Pairing: send "/start <pair_code>" to the bot. Only that chat is obeyed from then on; everything else is ignored.
Message text is never run as a shell command: it's passed as a single argv element to herdr / hub.py.
Stdlib only.
"""
import datetime as dt
import hmac
import html
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import agents  # noqa: E402  (herdr parsing, usage limits)

HOME = Path.home()
CONFIG_PATH = HOME / ".config/today-hub/phone.json"
STATE_DIR = HOME / ".local/state/today-hub"
MAP_PATH = STATE_DIR / "phone-map.json"
STATE_PATH = STATE_DIR / "phone-state.json"
FOCUS_PATH = STATE_DIR / "focus.json"
HUB = HERE / "hub.py"
PYTHON = str(HERE / ".venv/bin/python") if (HERE / ".venv/bin/python").exists() else sys.executable
DEFAULT_API = "https://api.telegram.org"

WATCH_EVERY = 5          # s between herdr snapshots
FINISH_MIN_WORK = 60     # s an agent must have been working for a "finished" alert
USAGE_EVERY = 600        # s between agents.usage() reads
IDLE_RECHECK = 60        # s between config re-reads while disabled
POLL_TIMEOUT = 50        # s, getUpdates long-poll
MAP_KEEP = 200
CODE_MAX = 3500
NOTE_KEYWORDS = [("video idea", "video idea"), ("idea", "idea"), ("win", "win"),
                 ("learning", "learning"), ("learned", "learning"), ("til", "learning")]
STATUS_ICON = {"working": "🔵", "blocked": "🟡", "done": "✅", "idle": "⚪", "unknown": "❔"}
BUTTONS = {"inline_keyboard": [[{"text": "Continue", "callback_data": "a:continue"},
                                {"text": "Yes", "callback_data": "a:yes"},
                                {"text": "No", "callback_data": "a:no"},
                                {"text": "Show more", "callback_data": "a:more"}]]}
HELP = ("<b>Phone bridge</b>\n"
        "Alerts arrive when an agent needs you or finishes. Reply to an alert to send that text to the agent, "
        "or use its buttons (Continue / Yes / No / Show more).\n\n"
        "/agents – all agents and their status\n"
        "/limits – usage windows, resets, spare reset credits\n"
        "/note &lt;text&gt; – save a note\n"
        "/help – this message\n\n"
        "Any other text or voice note is saved as a note. Start it with "
        "<i>idea</i>, <i>video idea</i>, <i>win</i> or <i>learned/TIL</i> to set its type (default: log).")

_cfg_lock = threading.Lock()
_map_lock = threading.Lock()
_state_lock = threading.RLock()   # also guards Bridge.held / warned / reset_days


def log(msg):
    print(f"phone-bridge: {msg}", file=sys.stderr, flush=True)


def atomic_write(path, text, mode=None):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix="." + path.name)
    try:
        with os.fdopen(fd, "w") as f:
            f.write(text)
        if mode is not None:
            os.chmod(tmp, mode)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


# ---------- config & state ----------
def new_pair_code():
    alphabet = "abcdefghjkmnpqrstuvwxyz23456789"      # no 0/o/1/l/i
    return "".join(secrets.choice(alphabet) for _ in range(8))


def default_config():
    return {"enabled": False, "telegram_token": "", "chat_id": None, "pair_code": new_pair_code(),
            "hold_during_focus": True, "limit_warn_percent": 85}


def load_config():
    """Read the config, creating it (chmod 600) if missing. A broken file reads as disabled."""
    with _cfg_lock:
        if not CONFIG_PATH.exists():
            atomic_write(CONFIG_PATH, json.dumps(default_config(), indent=2) + "\n", 0o600)
        try:
            cfg = json.loads(CONFIG_PATH.read_text())
        except Exception as e:
            log(f"can't read {CONFIG_PATH}: {e.__class__.__name__}; treating as disabled")
            return {**default_config(), "enabled": False}
        if not cfg.get("pair_code"):                    # never allow pairing with an empty code
            cfg["pair_code"] = new_pair_code()
            atomic_write(CONFIG_PATH, json.dumps(cfg, indent=2) + "\n", 0o600)
        return cfg


def update_config(**changes):
    with _cfg_lock:
        cfg = json.loads(CONFIG_PATH.read_text())
        cfg.update(changes)
        atomic_write(CONFIG_PATH, json.dumps(cfg, indent=2) + "\n", 0o600)
        return cfg


def load_state():
    try:
        return json.loads(STATE_PATH.read_text())
    except Exception:
        return {}


def save_state(state):
    with _state_lock:
        atomic_write(STATE_PATH, json.dumps(state, ensure_ascii=False))


def load_map():
    try:
        return json.loads(MAP_PATH.read_text())
    except Exception:
        return {}


def remember(message_id, info):
    """message_id -> {session, agent, terminal, name}; keeps the last MAP_KEEP entries."""
    with _map_lock:
        m = load_map()
        m.pop(str(message_id), None)
        m[str(message_id)] = {**info, "ts": int(time.time())}
        if len(m) > MAP_KEEP:
            m = dict(list(m.items())[-MAP_KEEP:])
        atomic_write(MAP_PATH, json.dumps(m, ensure_ascii=False))


def lookup(message_id):
    with _map_lock:
        return load_map().get(str(message_id))


def focus_hold_active(cfg, now=None):
    """True while the shared Focus timer is running a focus segment (and holding is enabled)."""
    if not cfg.get("hold_during_focus", True):
        return False
    try:
        st = json.loads(FOCUS_PATH.read_text())
    except Exception:
        return False
    if st.get("mode") != "focus" or not st.get("running"):
        return False
    ends = (st.get("endsAt") or 0) / 1000
    # the widget flips the state when a segment ends; if no widget is alive to do so, stop holding 2 min after the end
    return not ends or (now or time.time()) < ends + 120


# ---------- Telegram ----------
class TgError(Exception):
    def __init__(self, msg, code=None, retry_after=None):
        super().__init__(msg)
        self.code, self.retry_after = code, retry_after


class Telegram:
    """Minimal Bot API client. The token is only ever part of the URL and is never logged."""

    def __init__(self, token, api_base=DEFAULT_API):
        self.token, self.base = token, (api_base or DEFAULT_API).rstrip("/")

    def call(self, method, http_timeout=20, **params):
        body = json.dumps({k: v for k, v in params.items() if v is not None}).encode()
        req = urllib.request.Request(f"{self.base}/bot{self.token}/{method}", data=body,
                                     headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=http_timeout) as r:
                data = json.loads(r.read().decode() or "{}")
        except urllib.error.HTTPError as e:
            try:
                data = json.loads(e.read().decode() or "{}")
            except Exception:
                data = {}
            raise TgError(f"{method}: HTTP {e.code} {data.get('description', '')}".strip(), e.code,
                          (data.get("parameters") or {}).get("retry_after")) from None
        except (urllib.error.URLError, OSError, ValueError) as e:
            reason = getattr(e, "reason", e)
            raise TgError(f"{method}: {e.__class__.__name__} {str(reason).replace(self.token, '***')[:120]}") from None
        if not data.get("ok"):
            raise TgError(f"{method}: {data.get('description', 'not ok')}", data.get("error_code"))
        return data.get("result")

    def download(self, file_path, dest, timeout=60):
        url = f"{self.base}/file/bot{self.token}/{urllib.parse.quote(file_path)}"
        try:
            with urllib.request.urlopen(url, timeout=timeout) as r, open(dest, "wb") as f:
                shutil.copyfileobj(r, f)
        except (urllib.error.URLError, OSError) as e:
            raise TgError(f"download: {e.__class__.__name__}") from None


# ---------- herdr ----------
def session_args(session):
    return [] if session == "default" else ["--session", session]


def herdr_json(args, timeout=8):
    """Run a read-only herdr command and parse its JSON ({"result": ...} or {"error": ...})."""
    try:
        r = subprocess.run([agents.HERDR, *args], capture_output=True, text=True, timeout=timeout)
        return json.loads(r.stdout or r.stderr or "{}")
    except Exception as e:
        return {"error": {"code": e.__class__.__name__}}


def herdr_control(session, subcmd, agent, *args):
    """The ONLY place that sends input to an agent (herdr agent prompt / send-keys). Tests replace this.
    Arguments go straight into argv (no shell). The prompt text is herdr's second positional, which herdr
    takes literally even when it starts with '-' (a '--' separator would NOT work: herdr would send '--')."""
    if subcmd not in ("prompt", "send-keys"):
        raise ValueError(subcmd)
    try:
        r = subprocess.run([agents.HERDR, *session_args(session), "agent", subcmd, agent, *args],
                           capture_output=True, text=True, timeout=20)
    except Exception as e:
        return {"ok": False, "error": e.__class__.__name__}
    try:
        out = json.loads(r.stdout or r.stderr or "{}")
    except Exception:
        out = {}
    err = (out.get("error") or {}) if isinstance(out, dict) else {}
    if r.returncode != 0 or err:
        return {"ok": False, "error": err.get("code") or err.get("message") or (r.stderr or "").strip()[:200] or f"exit {r.returncode}"}
    return {"ok": True, "result": out.get("result") if isinstance(out, dict) else None}


def agent_prompt(session, agent, text):
    return herdr_control(session, "prompt", agent, text)


def list_agents():
    """Every agent pane in every running herdr session (status as in agents.py: agent_status, else unknown)."""
    out = []
    for s in agents.herdr_sessions():
        if s["status"] != "running":
            continue
        snap = agents.snapshot(s["name"])
        if not snap:
            continue
        for p in snap.get("panes", []):
            name = p.get("display_agent") or p.get("agent") or ""
            if not name or not p.get("pane_id"):
                continue
            cwd = p.get("foreground_cwd") or p.get("cwd") or ""
            out.append({"session": s["name"], "id": p["pane_id"], "terminal": p.get("terminal_id") or "",
                        "name": name, "status": p.get("agent_status") or "unknown",
                        "project": agents.project(cwd), "title": p.get("terminal_title_stripped") or ""})
    return out


def agent_info(session, agent):
    d = herdr_json([*session_args(session), "agent", "get", agent])
    return ((d.get("result") or {}).get("agent")) if isinstance(d, dict) else None


def agent_read(session, agent, lines=120):
    """Raw recent terminal text of an agent ('' if it can't be read)."""
    try:
        r = subprocess.run([agents.HERDR, *session_args(session), "agent", "read", agent,
                            "--source", "recent", "--lines", str(lines)], capture_output=True, text=True, timeout=8)
    except Exception:
        return ""
    if r.returncode != 0 or r.stdout.startswith('{"error"') or r.stdout.startswith('{"id"'):
        return ""
    return r.stdout


ANSI_RE = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b[@-Z\\-_]|[\x00-\x08\x0b-\x1f\x7f]")
DECOR_RE = re.compile(r"^[\s─-▟⠀-⣿•·▪■□▣▶▸►◆◇○●_=\-~|>]*$")   # box drawing, blocks, braille spinners


def clean_lines(raw, keep=20, max_chars=CODE_MAX):
    """Strip ANSI, drop blank/decoration-only lines, keep the last `keep` lines within max_chars."""
    out = []
    for line in ANSI_RE.sub("", raw or "").replace("\r", "").split("\n"):
        line = re.sub(r"^(\s*)[┃│](\s?)", r"\1 \2", line.rstrip())          # TUI gutters
        indent = len(line) - len(line.lstrip())
        line = " " * indent + re.sub(r"\s{4,}", "   ", line.strip())   # squeeze padding, keep indentation
        if line.strip() and not DECOR_RE.match(line):
            out.append(line)
    out = out[-keep:]
    pad = min((len(l) - len(l.lstrip()) for l in out), default=0)
    out = [l[pad:] for l in out]
    while out and len("\n".join(out)) > max_chars:
        if len(out) == 1:
            out[0] = out[0][-max_chars:]
            break
        out.pop(0)
    return "\n".join(out)


def build_alert(agent, kind, lines=20, raw=None):
    """-> {"text", "reply_markup", "info"} for an agent dict from list_agents(). kind: blocked|finished|more."""
    title = {"blocked": f"🟡 {agent['session']} · {agent['name']} needs you",
             "finished": f"✅ {agent['session']} · {agent['name']} finished",
             "more": f"📜 {agent['session']} · {agent['name']} (more)"}[kind]
    body = clean_lines(agent_read(agent["session"], agent["id"], max(120, lines * 4)) if raw is None else raw, lines)
    text = f"<b>{html.escape(title)}</b>"
    if agent.get("project") and agent["project"] != agent["session"]:
        text += f"\n<i>{html.escape(agent['project'])}</i>"
    text += f"\n<pre>{html.escape(body or '(no output)')}</pre>"
    info = {"session": agent["session"], "agent": agent["id"], "terminal": agent.get("terminal", ""), "name": agent["name"]}
    return {"text": text, "reply_markup": BUTTONS, "info": info, "title": title, "kind": kind}


# ---------- notes ----------
def detect_type(text):
    """-> (type, text without the keyword). Leading word decides: idea, video idea, win, learning/learned/til, else log."""
    t = (text or "").strip()
    low = t.lower()
    for kw, kind in NOTE_KEYWORDS:
        if low.startswith(kw) and (len(low) == len(kw) or not low[len(kw)].isalnum()):
            rest = re.sub(r"^[\s:,.;!?—–\-]+", "", t[len(kw):]).strip()
            return kind, rest
    return "log", t


def save_note(kind, text):
    """Save via `hub.py note <type> <entry> <links>` (URL-encoded argv, no shell). -> (ok, error)."""
    q = urllib.parse.quote
    try:
        r = subprocess.run([PYTHON, str(HUB), "note", q(kind), q(text), ""], capture_output=True, text=True, timeout=30)
        res = json.loads(r.stdout.strip().splitlines()[-1]) if r.stdout.strip() else {}
    except Exception as e:
        return False, e.__class__.__name__
    return bool(res.get("ok")), res.get("error") or ("" if res.get("ok") else (r.stderr or "").strip()[-200:])


# ---------- usage limits ----------
def local_time(iso):
    try:
        return dt.datetime.fromisoformat(iso.replace("Z", "+00:00")).astimezone()
    except Exception:
        return None


def fmt_when(iso, with_time=True):
    t = local_time(iso or "")
    if not t:
        return "?"
    now = dt.datetime.now().astimezone()
    day = "today" if t.date() == now.date() else f"{t:%a} {t.day} {t:%b}"
    return f"{day} {t:%H:%M}" if with_time else f"{t:%a} {t.day} {t:%b}"


def reset_message(acc):
    n = acc.get("resets") or 0
    name = f"{acc['provider']} {acc['plan']}".strip()
    return (f"{name}: {n} free reset{'s' if n != 1 else ''}, next expires "
            f"{fmt_when(acc.get('resetsExpire'), with_time=False)} — use one before then?")


def format_limits(usage):
    if not usage:
        return "No usage data (CodexBar didn't answer)."
    lines = []
    for acc in usage:
        lines.append(f"<b>{html.escape((acc['provider'] + ' ' + acc.get('plan', '')).strip())}</b>")
        for w in acc.get("windows", []):
            used = w.get("used")
            lines.append(f"  {html.escape(str(w.get('label')))}: {used:.0f}% used · resets {fmt_when(w.get('resetsAt'))}"
                         if isinstance(used, (int, float)) else f"  {w.get('label')}: ?")
        if acc.get("resets"):
            lines.append(f"  {acc['resets']} spare full reset{'s' if acc['resets'] != 1 else ''}"
                         + (f" · next expires {fmt_when(acc['resetsExpire'])}" if acc.get("resetsExpire") else ""))
    return "\n".join(lines)


# ---------- the bridge ----------
class Bridge:
    def __init__(self, cfg):
        self.cfg = cfg
        self.tg = Telegram(cfg["telegram_token"], cfg.get("api_base") or DEFAULT_API)
        self.stop = threading.Event()
        st = load_state()
        self.offset = st.get("offset")
        self.warned = st.get("warned", {})          # "provider|label|resetsAt" -> ts
        self.reset_days = st.get("reset_days", {})  # provider -> "YYYY-MM-DD" last reminded
        self.held = st.get("held", [])              # alerts queued during focus
        self.agents = {}                            # (session, id, terminal) -> {"status", "work_start"}
        self.first_scan = True
        self.was_holding = False
        self.usage, self.usage_at = None, 0.0

    # --- persistence ---
    def persist(self):
        with _state_lock:
            save_state({"offset": self.offset, "warned": dict(self.warned), "reset_days": dict(self.reset_days),
                        "held": list(self.held)})

    def reload_cfg(self):
        self.cfg = {**self.cfg, **load_config()}
        return self.cfg

    # --- sending ---
    def send(self, text, reply_markup=None, reply_to=None, chat_id=None, attempts=3):
        chat = chat_id or self.cfg.get("chat_id")
        if not chat:
            return None
        for i in range(attempts):
            try:
                return self.tg.call("sendMessage", chat_id=chat, text=text, parse_mode="HTML",
                                    reply_markup=reply_markup, disable_web_page_preview=True,
                                    reply_to_message_id=reply_to, allow_sending_without_reply=True if reply_to else None)
            except TgError as e:
                log(f"send failed ({e})")
                if e.code == 400 and "parse" in str(e).lower():          # bad HTML: fall back to plain text
                    try:
                        return self.tg.call("sendMessage", chat_id=chat, text=html.unescape(re.sub(r"<[^>]+>", "", text))[:4096],
                                            reply_markup=reply_markup)
                    except TgError as e2:
                        log(f"plain-text send failed ({e2})")
                        return None
                if e.code in (400, 401, 403, 404):                        # retrying won't help
                    return None
                if i + 1 < attempts and not self.stop.is_set():
                    time.sleep(min(30, e.retry_after or 2 ** i))
        return None

    def send_alert(self, alert, reply_to=None):
        msg = self.send(alert["text"], alert["reply_markup"], reply_to=reply_to)
        if msg and msg.get("message_id"):
            remember(msg["message_id"], alert["info"])
        return msg

    # --- herdr watcher ---
    def watch_once(self, now=None, agent_list=None):
        """One snapshot: detect blocked / finished transitions, alert or queue, flush the queue after focus."""
        now = now or time.time()
        cfg = self.cfg
        holding = focus_hold_active(cfg, now)
        seen = {}
        for a in (list_agents() if agent_list is None else agent_list):
            key = (a["session"], a["id"], a["terminal"])
            prev = self.agents.get(key)
            st = a["status"]
            cur = {"status": st, "work_start": prev["work_start"] if prev else None}
            if st == "working" and cur["work_start"] is None:
                cur["work_start"] = now
            kind = None
            if not self.first_scan:                     # first scan only records state: no alerts at startup
                prev_status = prev["status"] if prev else "new"
                if st == "blocked" and prev_status != "blocked":
                    kind = "blocked"
                elif st in ("done", "idle") and prev_status in ("working", "blocked") and \
                        prev["work_start"] is not None and now - prev["work_start"] >= FINISH_MIN_WORK:
                    kind = "finished"
            if st in ("done", "idle", "unknown"):
                cur["work_start"] = None
            seen[key] = cur
            if kind:
                alert = build_alert(a, kind)
                if holding:
                    with _state_lock:
                        self.held.append({**{k: alert[k] for k in ("text", "info", "title", "kind")}, "at": now})
                        self.persist()
                    log(f"held alert: {alert['title']}")
                else:
                    log(f"alert: {alert['title']}")
                    self.send_alert(alert)
        self.agents = seen
        self.first_scan = False
        if self.was_holding and not holding and self.held:
            self.flush_held()
        self.was_holding = holding

    def flush_held(self):
        with _state_lock:
            held, self.held = self.held, []
        lines = ["🎯 <b>Focus over</b> — while you were heads-down:"]
        for h in held:
            lines.append(f"• {dt.datetime.fromtimestamp(h['at']):%H:%M} {html.escape(h['title'])}")
        latest = {}
        for h in held:                                  # latest alert per agent, in order of last event
            k = (h["info"]["session"], h["info"]["agent"], h["info"].get("terminal", ""))
            latest.pop(k, None)
            latest[k] = h
        lines.append(f"\nLatest from each agent below ({len(latest)}); the buttons work on them.")
        self.send("\n".join(lines))
        for h in latest.values():
            self.send_alert({"text": h["text"], "reply_markup": BUTTONS, "info": h["info"]})
        self.persist()

    # --- limits & resets ---
    def get_usage(self, max_age=USAGE_EVERY):
        if self.usage is None or time.time() - self.usage_at >= max_age:
            try:
                self.usage = agents.usage()
            except Exception as e:
                log(f"usage read failed: {e.__class__.__name__}")
                self.usage = self.usage or []
            self.usage_at = time.time()
        return self.usage

    def check_limits(self, usage=None, now=None):
        """Warn once per window above limit_warn_percent; remind once a day of reset credits expiring within 48 h."""
        now = now or time.time()
        usage = self.get_usage() if usage is None else usage
        pct = float(self.cfg.get("limit_warn_percent") or 85)
        changed = False
        for acc in usage or []:
            name = f"{acc['provider']} {acc.get('plan', '')}".strip()
            for w in acc.get("windows", []):
                used = w.get("used")
                key = f"{acc['provider']}|{w.get('label')}|{w.get('resetsAt')}"
                if isinstance(used, (int, float)) and used >= pct and key not in self.warned:
                    self.send(f"⚠️ <b>{html.escape(name)}</b> {html.escape(str(w.get('label')))} window at {used:.0f}% "
                              f"· resets {fmt_when(w.get('resetsAt'))}")
                    with _state_lock:
                        self.warned[key] = int(now)
                    changed = True
            exp = local_time(acc.get("resetsExpire") or "")
            today = dt.datetime.fromtimestamp(now).date().isoformat()
            if acc.get("resets") and exp and 0 < exp.timestamp() - now <= 48 * 3600 \
                    and self.reset_days.get(acc["provider"]) != today:
                self.send(html.escape(reset_message(acc)))
                with _state_lock:
                    self.reset_days[acc["provider"]] = today
                changed = True
        with _state_lock:
            stale = [k for k, ts in self.warned.items() if now - ts > 32 * 86400]   # longest window is a month
            for k in stale:
                del self.warned[k]
        if changed or stale:
            self.persist()

    # --- incoming updates ---
    def handle_update(self, upd):
        if "callback_query" in upd:
            return self.handle_callback(upd["callback_query"])
        msg = upd.get("message")
        if not msg:
            return                                       # edits, channel posts, etc.
        chat = (msg.get("chat") or {}).get("id")
        text = (msg.get("text") or "").strip()
        paired = self.cfg.get("chat_id")
        if paired is None:
            m = re.match(r"^/start(?:@\w+)?\s+(\S+)\s*$", text)
            if m and hmac.compare_digest(m.group(1).encode(), str(self.cfg.get("pair_code", "")).encode()) and chat:
                self.cfg = {**self.cfg, **update_config(chat_id=chat)}
                log("paired with a chat")
                self.send("✓ Paired. You'll get agent alerts here.\n\n" + HELP)
            else:
                log("ignored a message: not paired yet and no valid /start code")
            return
        if chat != paired:
            log("ignored a message from another chat")
            return
        if msg.get("voice") or msg.get("audio"):
            return self.handle_voice(msg)
        reply_to = (msg.get("reply_to_message") or {}).get("message_id")
        target = lookup(reply_to) if reply_to else None
        if target and text:
            return self.prompt_agent(target, text, reply_to=msg.get("message_id"))
        if not text:
            return
        cmd, _, arg = text.partition(" ")
        cmd = cmd.split("@")[0].lower() if cmd.startswith("/") else ""
        if cmd == "/start":
            self.send("Already paired. /help")
        elif cmd == "/help":
            self.send(HELP)
        elif cmd == "/agents":
            self.send(self.agents_text())
        elif cmd == "/limits":
            self.send(format_limits(self.get_usage()))
        elif cmd == "/note":
            self.save_and_reply(arg.strip())
        elif cmd:
            self.send("Unknown command.\n\n" + HELP)
        else:
            self.save_and_reply(text)

    def handle_callback(self, cq):
        msg = cq.get("message") or {}
        chat = (msg.get("chat") or {}).get("id")
        if not self.cfg.get("chat_id") or chat != self.cfg.get("chat_id"):
            log("ignored a button press from another chat")
            return
        action = (cq.get("data") or "").partition(":")[2]
        target = lookup(msg.get("message_id"))
        if not target or action not in ("continue", "yes", "no", "more"):
            self.answer(cq, "That alert is too old")
            return
        if action == "more":
            self.answer(cq, "Reading…")
            a = {"session": target["session"], "id": target["agent"], "terminal": target.get("terminal", ""),
                 "name": target.get("name", target["agent"])}
            alert = build_alert(a, "more", lines=60)
            self.send_alert(alert, reply_to=msg.get("message_id"))
            return
        res = self.prompt_agent(target, action, reply_to=msg.get("message_id"))
        self.answer(cq, f"✓ sent {action}" if res.get("ok") else f"✗ {res.get('error', 'failed')}"[:190])

    def answer(self, cq, text):
        try:
            self.tg.call("answerCallbackQuery", callback_query_id=cq.get("id"), text=text)
        except TgError as e:
            log(f"answerCallbackQuery failed ({e})")

    def prompt_agent(self, target, text, reply_to=None):
        """Send text to the agent behind an alert, if that agent is still the same terminal."""
        name = html.escape(f"{target['session']} · {target.get('name', target['agent'])}")
        info = agent_info(target["session"], target["agent"])
        if not info or (target.get("terminal") and info.get("terminal_id") and info["terminal_id"] != target["terminal"]):
            self.send(f"✗ {name} isn't running any more", reply_to=reply_to)
            return {"ok": False, "error": "agent gone"}
        res = agent_prompt(target["session"], target["agent"], text)
        log(f"prompt to {target['session']}/{target['agent']}: {'ok' if res.get('ok') else res.get('error')}")
        self.send(f"✓ sent to {name}" if res.get("ok") else f"✗ couldn't send to {name}: {html.escape(str(res.get('error')))}",
                  reply_to=reply_to)
        return res

    def agents_text(self):
        rows = list_agents()
        if not rows:
            return "No agents running in herdr."
        out, last = [], None
        for a in sorted(rows, key=lambda a: (a["session"], a["id"])):
            if a["session"] != last:
                out.append(f"<b>{html.escape(a['session'])}</b>")
                last = a["session"]
            extra = f" · {html.escape(a['project'])}" if a.get("project") and a["project"] != a["session"] else ""
            out.append(f"  {STATUS_ICON.get(a['status'], '❔')} {html.escape(a['name'])} ({html.escape(a['id'])}) — "
                       f"{html.escape(a['status'])}{extra}")
        return "\n".join(out)

    def save_and_reply(self, text, prefix=""):
        kind, body = detect_type(text)
        if not body:
            self.send(prefix + "Nothing to save.")
            return
        ok, err = save_note(kind, body)
        self.send(prefix + (f"Saved as {kind}" if ok else f"✗ couldn't save: {html.escape(err or 'error')}"))

    def handle_voice(self, msg):
        media = msg.get("voice") or msg.get("audio") or {}
        if not shutil.which("ffmpeg"):
            self.send("install ffmpeg")
            return
        if not shutil.which("handy"):
            self.send("install handy (speech-to-text)")
            return
        try:
            f = self.tg.call("getFile", file_id=media.get("file_id"))
            with tempfile.TemporaryDirectory(prefix="phone-voice-") as tmp:
                src, wav = os.path.join(tmp, "in.audio"), os.path.join(tmp, "out.wav")
                self.tg.download(f["file_path"], src)
                subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-i", src, "-ar", "16000",
                                "-ac", "1", "-c:a", "pcm_s16le", wav], check=True, capture_output=True, timeout=120)
                r = subprocess.run(["handy", "-f", wav, "--json"], capture_output=True, text=True, timeout=600)
            line = next((l for l in reversed(r.stdout.splitlines()) if l.startswith("{")), "{}")
            transcript = (json.loads(line).get("text") or "").strip()
        except (TgError, subprocess.SubprocessError, OSError, ValueError, KeyError, TypeError) as e:
            log(f"voice note failed: {e.__class__.__name__}")
            self.send("✗ couldn't transcribe that voice note")
            return
        if not transcript:
            self.send("🎙 (couldn't hear any words)")
            return
        kind, _ = detect_type(transcript)
        self.save_and_reply(transcript, prefix=f"🎙 “{html.escape(transcript)}”\nType: {kind} · ")

    # --- threads ---
    def poll_loop(self):
        delay = 1
        while not self.stop.is_set():
            try:
                updates = self.tg.call("getUpdates", http_timeout=POLL_TIMEOUT + 15, timeout=POLL_TIMEOUT,
                                       offset=self.offset, allowed_updates=["message", "callback_query"])
            except TgError as e:
                if e.code == 409:
                    log("getUpdates conflict (another poller or a webhook is set)")
                else:
                    log(f"getUpdates failed ({e}); retrying in {delay}s")
                self.stop.wait(e.retry_after or delay)
                delay = min(300 if e.code in (401, 404) else 60, delay * 2)
                continue
            delay = 1
            for upd in updates or []:
                self.offset = upd["update_id"] + 1
                try:
                    self.handle_update(upd)
                except Exception as e:                   # one bad update must not kill the poller
                    log(f"update handling failed: {e.__class__.__name__}: {str(e)[:200]}")
                self.persist()

    def watch_loop(self):
        while not self.stop.is_set():
            try:
                self.reload_cfg()
                self.watch_once()
            except Exception as e:
                log(f"watcher error: {e.__class__.__name__}: {str(e)[:200]}")
            self.stop.wait(WATCH_EVERY)

    def limits_loop(self):
        while not self.stop.is_set():
            try:
                if self.cfg.get("chat_id"):
                    self.check_limits()
            except Exception as e:
                log(f"limits error: {e.__class__.__name__}: {str(e)[:200]}")
            self.stop.wait(USAGE_EVERY)

    def start(self):
        self.threads = [threading.Thread(target=f, name=f.__name__, daemon=True)
                        for f in (self.poll_loop, self.watch_loop, self.limits_loop)]
        for t in self.threads:
            t.start()

    def shutdown(self):
        self.stop.set()
        for t in getattr(self, "threads", []):
            t.join(timeout=70)
        self.persist()


def runnable(cfg):
    return bool(cfg.get("enabled")) and bool(cfg.get("telegram_token"))


def main():
    if sys.argv[1:2] == ["check"]:
        cfg = load_config()
        print(json.dumps({"config": str(CONFIG_PATH), "enabled": bool(cfg.get("enabled")),
                          "token_set": bool(cfg.get("telegram_token")), "paired": cfg.get("chat_id") is not None,
                          "ffmpeg": bool(shutil.which("ffmpeg")), "handy": bool(shutil.which("handy")),
                          "agents": len(list_agents())}))
        return
    bridge, idle_logged = None, False
    while True:
        cfg = load_config()
        if not runnable(cfg):
            if bridge:
                log("disabled in config; stopping")
                bridge.shutdown(); bridge = None
            if not idle_logged:
                log(f"idle: not enabled or no telegram_token in {CONFIG_PATH} (re-checking every {IDLE_RECHECK}s)")
                idle_logged = True
        else:
            idle_logged = False
            if bridge and (bridge.cfg.get("telegram_token") != cfg["telegram_token"]
                           or (bridge.cfg.get("api_base") or DEFAULT_API) != (cfg.get("api_base") or DEFAULT_API)):
                log("token or api_base changed; restarting")
                bridge.shutdown(); bridge = None
            if not bridge:
                log("starting" + ("" if cfg.get("chat_id") else " (not paired yet: send /start <pair_code> to the bot)"))
                bridge = Bridge(cfg)
                bridge.start()
        time.sleep(IDLE_RECHECK)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
