#!/usr/bin/env python3
"""Phone bridge: a Telegram bot that remote-controls the herdr agents (Claude Code, Codex, opencode) on this laptop.

  phone.py            run the daemon (systemd user unit phone-bridge.service)
  phone.py check      print what the daemon would do with the current config (no network)

Config: ~/.config/today-hub/phone.json (created on first run, chmod 600)
  enabled, telegram_token, chat_id (set by pairing), pair_code, hold_during_focus, limit_warn_percent,
  optional api_base (default https://api.telegram.org; tests point it at a local fake server)

Pairing: send "/start <pair_code>" to the bot. Only that chat is obeyed from then on; everything else is ignored.
Message text is never run as a shell command: it's passed as a single argv element to herdr.

What the bot does
  alerts      an agent became blocked, or finished after >= 1 min of work (held during focus sessions)
  /agents     one button per agent -> a card: status, folder, last terminal lines, and buttons
              (Message, Continue/Yes/No, Refresh, Live, More lines, Interrupt, Back)
  /new        agent -> folder -> optional first prompt; starts a herdr session via agents.py new-session
  /tasks      Today / Later tasks from hub.py: tick, move, add ("/tasks add <text>")
  /focus      the shared Focus timer (hub.py focus-get / focus-set / focus-finish): start, pause, end, presets
  digest      when the nightly digest note appears, its X post / X thread / LinkedIn drafts (nothing else)
  /studio     run ~/projects/content-engine/studio.py and send this week's plan; new or re-run week files
              (weeks/<YYYY-Www>.md) are also sent on their own
  /limits     usage windows and spare resets (warnings arrive on their own)
  replies     replying to any alert, card or "Message" prompt sends the text to that agent
  plain text  asks which agent to send it to (the text waits server-side for 10 minutes)
Stdlib only.
"""
import datetime as dt
import hashlib
import hmac
import html
import json
import os
import re
import secrets
import shlex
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
import agents  # noqa: E402  (herdr parsing, usage limits, new sessions)

HOME = Path.home()
CONFIG_PATH = HOME / ".config/today-hub/phone.json"
STATE_DIR = HOME / ".local/state/today-hub"
MAP_PATH = STATE_DIR / "phone-map.json"
STATE_PATH = STATE_DIR / "phone-state.json"
FOCUS_PATH = STATE_DIR / "focus.json"
HUB_CONFIG = HOME / ".config/today-hub/config.json"   # vault_dir (for the digest notes)
STUDIO_DIR = HOME / "projects/content-engine"          # studio.py and weeks/<YYYY-Www>.md (private, outside dotfiles)
PYTHON = str(HERE / ".venv/bin/python") if (HERE / ".venv/bin/python").exists() else sys.executable
DEFAULT_API = "https://api.telegram.org"

WATCH_EVERY = 5          # s between herdr snapshots
FINISH_MIN_WORK = 60     # s an agent must have been working for a "finished" alert
USAGE_EVERY = 600        # s between agents.usage() reads
IDLE_RECHECK = 60        # s between config re-reads while disabled
POLL_TIMEOUT = 50        # s, getUpdates long-poll
MAP_KEEP = 200
REFS_KEEP = 300
CODE_MAX = 3500
LINE_MAX = 300           # chars per terminal line on a card
CARD_LINES = 20
MORE_LINES = 60
LIVE_EVERY = 5           # s between live-view edits
LIVE_MAX = 180           # s a live view runs at most
LIVE_MAX_VIEWS = 3       # live views at once (Telegram allows ~1 message/edit per second per chat)
ACTION_REFRESH_DELAY = 1.0   # s after a key / option / Continue-Yes-No before the card refreshes
PENDING_TTL = 600        # s plain text waits for a "Send to" tap
FLOW_TTL = 1800          # s a /new wizard stays usable
FLOW_TEXT_WINDOW = 600   # s plain text counts as the answer to a /new question
NEW_AGENT_WAIT = 30      # s to wait for a new session's first pane to show up
NEW_PROMPT_WAIT = 300    # s the first prompt waits for the new agent to be ready (e.g. past its trust prompt)
PROMPT_POLL = 2          # s between looks at a starting session
PANE_SETTLE = 1.5        # s between a new pane appearing and typing into it (as agents.new_session does)
FOLDERS_PER_PAGE = 8
TODAY_MAX, LATER_MAX = 15, 10   # tasks listed per section
TASK_VIEWS_KEEP = 10
DIGEST_EVERY = 60        # s between looks at the digest folder
DIGEST_DAYS = 2          # only digests for today and the 2 days before count as new
DRAFT_KINDS = ("X post", "X thread", "LinkedIn")
STUDIO_TIMEOUT = 1200    # s a /studio run may take
STUDIO_SETTLE = 15       # s a week file must be unchanged before it's sent (studio.py writes it non-atomically)
STUDIO_RECENT = 14 * 86400   # only week files changed in the last 2 weeks are sent automatically
MSG_LIMIT = 4000         # chars per message we aim for (Telegram allows 4096 after entity parsing)
FOCUS_PRESETS = ((25, 5), (50, 10), (90, 15))

STATUS_ICON = {"working": "🔵", "blocked": "🟡", "done": "✅", "idle": "⚪", "unknown": "❔", "starting": "⏳", "shell": "🐚"}
STATUS_LABEL = {"working": "Working", "blocked": "Needs you", "done": "Done", "idle": "Idle", "unknown": "Unknown",
                "starting": "Starting…", "shell": "Shell"}
STATUS_ORDER = {"blocked": 0, "starting": 1, "working": 2, "done": 3, "idle": 4, "unknown": 5, "shell": 6}
BUTTONS = {"inline_keyboard": [[{"text": "Continue", "callback_data": "a:continue"},
                                {"text": "Yes", "callback_data": "a:yes"},
                                {"text": "No", "callback_data": "a:no"},
                                {"text": "Show more", "callback_data": "a:more"}]]}
COMMANDS = [("agents", "Your agents: cards, replies, live view"),
            ("new", "Start Claude, Codex or opencode in a folder"),
            ("tasks", "Today and Later tasks: tick, move, add"),
            ("focus", "Focus timer: start, pause, end"),
            ("studio", "this week's drafts"),
            ("limits", "Usage windows and spare resets"),
            ("help", "How this bot works")]
DESCRIPTION = ("Remote control for the coding agents (Claude Code, Codex, opencode) running in herdr on your laptop.\n\n"
               "Get an alert when an agent needs you or finishes. Read its terminal, reply, approve, interrupt, "
               "watch it live, or start a new agent in a project folder, all from your phone. Also: your tasks, "
               "the Focus timer and the nightly post drafts.\n\n"
               "Only the paired chat is obeyed.")
SHORT_DESCRIPTION = "Your laptop from your phone: coding agents (alerts, live terminal, replies), tasks, focus timer."
HELP = ("📱 <b>Phone bridge</b>\n"
        "<i>your laptop's agents, tasks and focus timer</i>\n\n"
        "/agents – agents and shells; tap one for its card\n"
        "/new – start Claude, Codex or opencode in a folder\n"
        "/tasks – Today and Later (<code>/tasks add milk</code>)\n"
        "/focus – start, pause or end a focus session\n"
        "/studio – this week's post drafts\n"
        "/limits – usage windows and spare resets\n\n"
        "On a card: tap a menu option, or use ↑ ↓ ⏎ Esc. Reply to a card or alert to type to it. "
        "Plain text asks where to send it.")

_cfg_lock = threading.Lock()
_map_lock = threading.Lock()
_state_lock = threading.RLock()   # also guards Bridge.held / warned / reset_days / refs / pending / flows


def log(msg):
    print(f"phone-bridge: {msg}", file=sys.stderr, flush=True)


def esc(s):
    return html.escape(str(s if s is not None else ""), quote=False)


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


def forget(message_id):
    with _map_lock:
        m = load_map()
        if m.pop(str(message_id), None) is not None:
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
        return self._request(method, body, "application/json", http_timeout)

    def _request(self, method, body, ctype, http_timeout):
        req = urllib.request.Request(f"{self.base}/bot{self.token}/{method}", data=body, headers={"Content-Type": ctype})
        try:
            with urllib.request.urlopen(req, timeout=http_timeout) as r:
                data = json.loads(r.read().decode() or "{}")
        except urllib.error.HTTPError as e:
            try:
                data = json.loads(e.read().decode() or "{}")
            except Exception:
                data = {}
            finally:
                e.close()
            raise TgError(f"{method}: HTTP {e.code} {data.get('description', '')}".strip(), e.code,
                          (data.get("parameters") or {}).get("retry_after")) from None
        except (urllib.error.URLError, OSError, ValueError) as e:
            reason = getattr(e, "reason", e)
            raise TgError(f"{method}: {e.__class__.__name__} {str(reason).replace(self.token, '***')[:120]}") from None
        if not data.get("ok"):
            raise TgError(f"{method}: {data.get('description', 'not ok')}", data.get("error_code"),
                          (data.get("parameters") or {}).get("retry_after"))
        return data.get("result")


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


CONTROL = {"prompt": ("agent", "prompt"), "send-keys": ("agent", "send-keys"),
           "pane-send-keys": ("pane", "send-keys"), "pane-run": ("pane", "run")}
KEYS = {"up", "down", "enter", "esc", "ctrl+c", "y", "n", *"123456789"}   # keys the phone may send


def herdr_control(session, subcmd, target, *args):
    """The ONLY place that sends input to a pane. Tests replace this.
      prompt          herdr agent prompt <agent> <text>   (text + Enter, bracketed paste aware)
      send-keys       herdr agent send-keys <agent> <key>...
      pane-send-keys  herdr pane send-keys <pane> <key>...  (panes without a detected agent)
      pane-run        herdr pane run <pane> <text>          (text + Enter in a shell)
    Arguments go straight into argv (no shell). herdr takes the text positional literally even when it starts
    with '-' (a '--' separator would NOT work: herdr would send '--')."""
    if subcmd not in CONTROL:
        raise ValueError(subcmd)
    surface, verb = CONTROL[subcmd]
    if verb == "send-keys" and not all(k in KEYS for k in args):
        raise ValueError(f"key not allowed: {args}")
    try:
        r = subprocess.run([agents.HERDR, *session_args(session), surface, verb, target, *args],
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


SHELLS = {"zsh", "bash", "fish", "sh", "dash", "nu", "ksh", "tcsh", "xonsh", "elvish"}


def agent_dict(session, p):
    """herdr pane / agent JSON -> the dict the bridge passes around. Panes without a detected agent get
    name "shell" (status shell) or their foreground program (status starting, e.g. Claude on its trust prompt)."""
    cwd = p.get("foreground_cwd") or p.get("cwd") or ""
    name = p.get("display_agent") or p.get("agent") or ""
    is_agent = bool(name)
    status = p.get("agent_status") or "unknown"
    if not is_agent:
        proc = (p.get("proc") or "").strip()
        name, status = ("shell", "shell") if not proc or proc in SHELLS else (proc, "starting")
    return {"session": session, "id": p.get("pane_id") or "", "terminal": p.get("terminal_id") or "",
            "name": name, "status": status, "agent": is_agent, "project": agents.project(cwd), "cwd": cwd,
            "title": p.get("terminal_title_stripped") or ""}


def pane_proc(session, pane):
    """Foreground program of a pane ("zsh", "claude", ...), '' if unknown."""
    d = herdr_json([*session_args(session), "pane", "process-info", "--pane", pane])
    procs = (((d.get("result") or {}).get("process_info") or {}).get("foreground_processes") or []) if isinstance(d, dict) else []
    return os.path.basename(procs[0].get("name") or "") if procs else ""


def list_panes(proc=False):
    """Every pane in every running herdr session. proc=True also asks herdr for the foreground program of panes
    without a detected agent (for the UI; the 5 s watcher skips it)."""
    out = []
    for s in agents.herdr_sessions():
        if s["status"] != "running":
            continue
        snap = agents.snapshot(s["name"])
        if not snap:
            continue
        for p in snap.get("panes", []):
            if not p.get("pane_id"):
                continue
            if proc and not (p.get("display_agent") or p.get("agent")):
                p = {**p, "proc": pane_proc(s["name"], p["pane_id"])}
            out.append(agent_dict(s["name"], p))
    return out


def list_agents():
    """Panes with a detected agent (what alerts are about)."""
    return [a for a in list_panes() if a.get("agent", True)]


def agent_info(session, agent):
    d = herdr_json([*session_args(session), "agent", "get", agent])
    return ((d.get("result") or {}).get("agent")) if isinstance(d, dict) else None


def pane_info(session, pane):
    """herdr pane get (plus the foreground program when no agent is detected), or None if the pane is gone."""
    d = herdr_json([*session_args(session), "pane", "get", pane])
    p = ((d.get("result") or {}).get("pane")) if isinstance(d, dict) else None
    if p and not (p.get("display_agent") or p.get("agent")):
        p = {**p, "proc": pane_proc(session, pane)}
    return p


def agent_read(session, agent, lines=120):
    """Raw recent terminal text of a pane ('' if it can't be read). herdr pane read works with or without an agent."""
    try:
        r = subprocess.run([agents.HERDR, *session_args(session), "pane", "read", agent,
                            "--source", "recent", "--lines", str(lines)], capture_output=True, text=True, timeout=8)
    except Exception:
        return ""
    if r.returncode != 0 or r.stdout.startswith('{"error"') or r.stdout.startswith('{"id"'):
        return ""
    return r.stdout


def resolve(info):
    """Current state of the pane behind an info dict, or None if it's gone (or now runs another terminal)."""
    if not info:
        return None
    d = pane_info(info["session"], info["agent"])
    if not d or (info.get("terminal") and d.get("terminal_id") and d["terminal_id"] != info["terminal"]):
        return None
    return agent_dict(info["session"], {"pane_id": info["agent"], "terminal_id": info.get("terminal", ""), **d})


def info_of(a):
    return {"session": a["session"], "agent": a["id"], "terminal": a.get("terminal", ""), "name": a["name"]}


def ref_of(info):
    """Short stable id for a pane, used in callback_data (64-byte limit)."""
    return hashlib.sha1(f"{info['session']}|{info['agent']}|{info.get('terminal', '')}".encode()).hexdigest()[:8]


ANSI_RE = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b[@-Z\\-_]|[\x00-\x08\x0b-\x1f\x7f]")
DECOR_RE = re.compile(r"^[\s─-▟⠀-⣿•·▪■□▣▶▸►◆◇○●_=\-~|>↓↑]*$")   # box drawing, blocks, braille spinners, bare arrows
BORDER_L = re.compile(r"^(\s*)[┃│║▌▐](\s?)")
BORDER_R = re.compile(r"\s*[┃│║▌▐▀▄█░▒▓▖▗▘▝]+\s*$")     # right borders and half-block scrollbar / shadow cells


def strip_chrome(raw):
    """ANSI-free lines with TUI side borders removed (blank / decoration-only lines kept as '')."""
    out = []
    for line in ANSI_RE.sub("", raw or "").replace("\r", "").split("\n"):
        line = BORDER_R.sub("", BORDER_L.sub(r"\1 \2", line.rstrip()))
        out.append("" if DECOR_RE.match(line) else line.rstrip())
    return out


def clean_lines(raw, keep=20, max_chars=CODE_MAX, line_max=None):
    """Strip ANSI and TUI chrome, drop blank/decoration-only lines, keep the last `keep` lines within max_chars."""
    out = []
    for line in strip_chrome(raw):
        indent = len(line) - len(line.lstrip())
        line = " " * indent + re.sub(r"\s{4,}", "   ", line.strip())   # squeeze padding, keep indentation
        if line.strip():
            out.append(line)
    out = out[-keep:]
    pad = min((len(l) - len(l.lstrip()) for l in out), default=0)
    out = [l[pad:] for l in out]
    if line_max:
        out = [l if len(l) <= line_max else l[:line_max - 1] + "…" for l in out]
    while out and len("\n".join(out)) > max_chars:
        if len(out) == 1:
            out[0] = out[0][-max_chars:]
            break
        out.pop(0)
    return "\n".join(out)


# ---------- interactive prompts (selection menus, permission dialogs, y/n) ----------
CURSORS = "❯›>▶►➤▸→"
OPTION_RE = re.compile(rf"^(?P<pre>\s*)(?P<cur>[{CURSORS}])?(?P<gap>\s*)(?:(?P<num>\d{{1,2}})[.)]\s+)?(?P<label>\S.*?)\s*$")
HINT_RE = re.compile(r"(?i)((enter|return|⏎|↵)\s*(to\s+)?(confirm|select|submit|continue)|"
                     r"esc\s*(to\s+)?(cancel|skip|exit|close|go back)|to navigate|press enter|"
                     r"(enter|esc)\s*·)")
YN_RE = re.compile(r"[(\[]\s*([yY])\s*/\s*([nN])\s*[)\]]")
PROMPT_TAIL = 10          # a menu counts only if it ends within the last N non-empty lines (no stale scrollback menus)


def parse_prompt(raw):
    """Detect a selection menu or y/n question at the bottom of a pane.
    -> None, or {"kind": "menu"|"yn", "question", "options": [{"label", "num"}], "cursor": index|None, "sig"}
    Menus: lines like "❯ 1. Yes" / "  2. No" (Claude Code, Codex), or unnumbered "❯ No, exit" / "  Yes, I trust"
    lists. Unnumbered lists need a key hint ("Enter to confirm · Esc to cancel") so a prompt line such as Codex's
    "› Ask Codex to do anything" isn't mistaken for a menu."""
    every = strip_chrome(raw)
    idx = [i for i, l in enumerate(every) if l.strip()]
    if not idx:
        return None
    idx = idx[-(PROMPT_TAIL + 30):]
    tail = [every[i] for i in idx]
    n = len(tail)
    parsed = [OPTION_RE.match(l) for l in tail]
    best = None
    for start in range(n):
        m = parsed[start]
        if not m or not (m.group("cur") or m.group("num") == "1"):
            continue
        # grow a block of options from `start`
        col = len(m.group("pre")) + (1 if m.group("cur") else 0) + len(m.group("gap"))
        if m.group("cur") and not m.group("gap"):
            continue                                  # "›foo" without a space isn't a menu cursor
        opts, cursor, end, numbered = [], None, start, bool(m.group("num"))
        i = start
        while i < n:
            mm = parsed[i]
            if not mm:
                break
            pre, cur, gap, num, label = mm.group("pre"), mm.group("cur"), mm.group("gap"), mm.group("num"), mm.group("label")
            tcol = len(pre) + (1 if cur else 0) + len(gap)
            if numbered:
                if num and int(num) == len(opts) + 1 and abs(tcol - col) <= 2:
                    opts.append({"label": label, "num": int(num)})
                elif not num and not cur and opts and tcol > col and not HINT_RE.search(label):
                    opts[-1]["label"] += " " + label.strip()          # a wrapped option label
                    end = i
                    i += 1
                    continue
                else:
                    break
            else:
                if tcol != col or num or (cur and i != start and cursor is not None) or HINT_RE.search(label):
                    break
                opts.append({"label": label, "num": None})
            if cur:
                cursor = len(opts) - 1
            end = i
            i += 1
        if len(opts) < 2 or n - 1 - end > PROMPT_TAIL:
            continue
        after = " ".join(tail[end + 1:end + 5])
        hint = bool(HINT_RE.search(after))
        if not hint and not (numbered and cursor is not None):
            continue
        best = {"kind": "menu", "question": prompt_question(every, idx[start]), "options": opts, "cursor": cursor}
    if not best:
        for l in tail[-5:]:
            if YN_RE.search(l):
                best = {"kind": "yn", "question": l.strip(), "cursor": None,
                        "options": [{"label": "Yes", "num": None, "key": "y"}, {"label": "No", "num": None, "key": "n"}]}
    if best:
        best["question"] = best["question"][:200]
        best["sig"] = hashlib.sha1(json.dumps([best["question"], [o["label"] for o in best["options"]]]).encode()).hexdigest()[:6]
    return best


def prompt_question(every, at):
    """The question above a menu: the last sentence ending in "?" in the 4 paragraphs above (14 lines at most),
    else the first line of the nearest 2 paragraphs (a dialog title such as "Hooks need review")."""
    paras, cur, count = [], [], 0
    for l in reversed(every[max(0, at - 24):at]):
        if not l.strip():
            if cur:
                paras.append(cur)
                cur = []
                if len(paras) >= 4:
                    break
            continue
        cur.insert(0, l.strip())
        count += 1
        if count >= 14:
            break
    if cur and len(paras) < 4:
        paras.append(cur)
    for para in paras:                                   # nearest paragraph first
        text = " ".join(para)
        q = text.rfind("?")
        if q >= 0:
            start = max((m.end() for m in re.finditer(r"[.!?:]\s", text[:q])), default=0)
            return text[start:q + 1].strip()
    near = paras[:2]
    return near[-1][0] if near else ""


def option_keys(prompt, i, in_tui=True):
    """Keys that choose option i: its digit for numbered menus (Claude Code and Codex select on the digit),
    arrows from the cursor then Enter for unnumbered ones, the letter for y/n (plus Enter in a plain shell)."""
    opt = prompt["options"][i]
    if prompt["kind"] == "yn":
        return [opt["key"]] if in_tui else [opt["key"], "enter"]
    if opt.get("num") and opt["num"] <= 9:
        return [str(opt["num"])]
    cur = prompt.get("cursor") or 0
    step = "down" if i > cur else "up"
    return [step] * abs(i - cur) + ["enter"]


def btn(text, data):
    return {"text": text, "callback_data": data}


def option_rows(prompt, ref, n):
    rows = []
    for i, o in enumerate(prompt["options"][:8]):
        mark = "▸ " if prompt.get("cursor") == i else ""
        label = f"{o['num']}. {o['label']}" if o.get("num") else o["label"]
        rows.append([btn(short_label(mark + label, 48), f"k:{ref}:{n}:{prompt['sig']}:{i}")])
    return rows


def nav_rows(ref, n, prompt=None, shell=False):
    rows = [[btn("↑", f"g:{ref}:{n}:up"), btn("↓", f"g:{ref}:{n}:down"), btn("⏎", f"g:{ref}:{n}:enter"),
             btn("Esc", f"g:{ref}:{n}:esc")] + ([btn("^C", f"g:{ref}:{n}:ctrl+c")] if shell else [])]
    nums = [o["num"] for o in (prompt or {}).get("options", []) if o.get("num")]
    if nums:
        rows.append([btn(str(d), f"g:{ref}:{n}:{d}") for d in range(1, min(4, max(nums)) + 1)])
    return rows


def alert_markup(info, prompt=None):
    ref = ref_of(info)
    if prompt:
        return {"inline_keyboard": option_rows(prompt, ref, CARD_LINES) + nav_rows(ref, CARD_LINES, prompt)
                + [[btn("📋 Card", f"o:{ref}"), btn("📜 More", "a:more")]]}
    return {"inline_keyboard": BUTTONS["inline_keyboard"] + [[btn("📋 Open card", f"o:{ref}")]]}


def place_line(a):
    """Muted "session · folder" line."""
    where = agents.short(a["cwd"]) if a.get("cwd") else ""
    return f"<i>{esc(a['session'])}" + (f" · {esc(where)}" if where else "") + "</i>"


def build_alert(agent, kind, lines=20, raw=None):
    """-> {"text", "reply_markup", "info"} for an agent dict from list_agents(). kind: blocked|finished|more."""
    title = {"blocked": f"🟡 {agent['session']} · {agent['name']} needs you",
             "finished": f"✅ {agent['session']} · {agent['name']} finished",
             "more": f"📜 {agent['session']} · {agent['name']} (more)"}[kind]
    raw = agent_read(agent["session"], agent["id"], max(120, lines * 4)) if raw is None else raw
    body = clean_lines(raw, lines, line_max=LINE_MAX)
    head = {"blocked": f"🟡 <b>{esc(agent['name'])}</b> needs you", "finished": f"✅ <b>{esc(agent['name'])}</b> finished",
            "more": f"📜 <b>{esc(agent['name'])}</b> · more output"}[kind]
    prompt = parse_prompt(raw) if kind == "blocked" else None
    text = head + "\n" + place_line(agent)
    if prompt and prompt["question"]:
        text += f"\n❓ {esc(prompt['question'])}"
    text += f"\n<pre>{esc(body or '(no output)')}</pre>"
    info = {"session": agent["session"], "agent": agent["id"], "terminal": agent.get("terminal", ""), "name": agent["name"]}
    return {"text": text, "reply_markup": alert_markup(info, prompt), "info": info, "title": title, "kind": kind}


def card_keyboard(ref, n, live=False, prompt=None, agent=True):
    more = btn("📄 Less", f"c:less:{ref}:{n}") if n > CARD_LINES else btn("📜 More", f"c:more:{ref}:{n}")
    rows = option_rows(prompt, ref, n) if prompt else []
    rows += nav_rows(ref, n, prompt, shell=not agent)
    if agent and not prompt:
        rows.append([btn("Continue", f"c:cont:{ref}:{n}"), btn("Yes", f"c:yes:{ref}:{n}"), btn("No", f"c:no:{ref}:{n}")])
    rows.append([btn("💬 Message", f"c:msg:{ref}:{n}"), btn("🔄 Refresh", f"c:ref:{ref}:{n}"),
                 btn("⏸ Stop" if live else "📺 Live", f"c:{'stop' if live else 'live'}:{ref}:{n}")])
    rows.append([more, btn("⬅ Back", "L")])
    return {"inline_keyboard": rows}


def build_card(a, lines=CARD_LINES, live_until=None, note=None, raw=None):
    """Pane card -> {"text", "reply_markup", "sig", "prompt"}; sig ignores the clock so unchanged cards can be skipped."""
    ref = ref_of(info_of(a))
    raw = agent_read(a["session"], a["id"], max(120, lines * 4)) if raw is None else raw
    body = clean_lines(raw, lines, line_max=LINE_MAX)
    prompt = parse_prompt(raw)
    st = a.get("status") or "unknown"
    shown = "blocked" if prompt else st                  # a menu on screen needs you, whatever herdr says
    status = f"{STATUS_ICON.get(shown, '❔')} {STATUS_LABEL.get(shown, esc(shown))} · {dt.datetime.now():%H:%M:%S}"
    if live_until:
        status += f" · 📺 live until {dt.datetime.fromtimestamp(live_until):%H:%M}"
    title = (a.get("title") or "").strip()
    name = f"<b>{esc(a['name'])}</b>" + (f" · {esc(short_label(title, 50))}" if title else "")
    head = [status, name, place_line(a)]
    if note:
        head.append(note)
    if prompt and prompt["question"]:
        head.append(f"❓ <b>{esc(prompt['question'])}</b>")
    text = "\n".join(head) + f"\n<pre>{esc(body or '(no output yet)')}</pre>"
    return {"text": text, "reply_markup": card_keyboard(ref, lines, live=bool(live_until), prompt=prompt, agent=a.get("agent", True)),
            "sig": (st, body, lines, bool(live_until), note, title), "prompt": prompt}


def gone_view(info):
    name = f"{info.get('name') or info.get('agent', '?')}"
    return {"text": f"⚪ Gone\n<b>{esc(name)}</b>\n<i>{esc(info.get('session', '?'))}</i>\n"
                    "This pane isn't there any more (session closed or pane reused).",
            "reply_markup": {"inline_keyboard": [[btn("⬅ Back to agents", "L")]]}}


def sort_agents(rows):
    return sorted(rows, key=lambda a: (STATUS_ORDER.get(a["status"], 9), a["session"], a["name"], a["id"]))


def agents_text(rows):
    counts = {}
    for a in rows:
        counts[a["status"]] = counts.get(a["status"], 0) + 1
    summary = " · ".join(f"{STATUS_ICON[s]} {counts[s]} {STATUS_LABEL[s].lower()}" for s in STATUS_ORDER if counts.get(s))
    return f"🤖 <b>Agents</b>\n<i>{summary}</i>\nTap one to open it."


def agent_button_label(a):
    extra = f" · {a['project']}" if a.get("project") and a["project"] not in (a["session"], "~") else ""
    return short_label(f"{STATUS_ICON.get(a['status'], '❔')} {a['name']} · {a['session']}{extra}", 48)


def short_label(text, limit=40):
    return text if len(text) <= limit else text[:limit - 1] + "…"


def folder_label(path, limit=38):
    s = agents.short(path)
    return s if len(s) <= limit else "…" + s[-(limit - 1):]


# ---------- starting agents ----------
def agent_choices():
    """[(kind, label)] for /new. One extra Codex entry per additional CODEX_HOME (~/.codex-2, ...)."""
    out = [("claude", "Claude"), ("codex", "Codex")]
    for i, _ in enumerate(agents.CODEX_HOMES[1:], start=2):
        out.append((f"codex{i}", f"Codex {i}"))
    return out + [("opencode", "opencode"), ("shell", "Shell")]


def kind_label(kind):
    return dict(agent_choices()).get(kind, kind)


def unique_session_name(folder, taken=()):
    base = re.sub(r"[^A-Za-z0-9_-]", "-", os.path.basename(os.path.expanduser(folder).rstrip("/"))).strip("-").lower() or "session"
    used = {s["name"] for s in agents.herdr_sessions()} | set(taken)
    name, i = base, 2
    while name in used:
        name, i = f"{base}-{i}", i + 1
    return name


def wait_first_pane(name, timeout=20):
    end = time.time() + timeout
    while time.time() < end:
        snap = agents.snapshot(name)
        if snap and snap.get("focused_pane_id"):
            return snap["focused_pane_id"]
        time.sleep(0.5)
    return None


def start_session(name, folder, kind):
    """The ONLY place that creates sessions or launches agents (tests replace it). -> {"ok", "name", "error"?}
    claude / codex / shell: agents.py new-session (opens the session in a Ghostty window on the laptop).
    opencode: a shell session, then `herdr agent start --kind opencode` in its first pane.
    codexN:   a shell session, then `CODEX_HOME=<that home> codex` typed into its first pane."""
    base = kind if kind in ("claude", "codex") else ""
    try:
        r = subprocess.run([PYTHON, str(HERE / "agents.py"), "new-session", name, folder, base],
                           capture_output=True, text=True, timeout=120)
        res = json.loads(r.stdout or "{}")
    except subprocess.TimeoutExpired:
        res = {}
    except ValueError:
        res = {}
    except Exception as e:
        return {"ok": False, "name": name, "error": e.__class__.__name__}
    if not isinstance(res, dict) or "ok" not in res:
        # no answer: agents.py timed out or died while herdr was still starting the agent (its herdr call has a
        # 20 s limit, herdr's own readiness wait is 30 s). The window is open; the caller waits for the agent.
        res = {"ok": True, "name": name, "slow": True}
    if not res.get("ok") or base or kind == "shell":
        return res
    pane = wait_first_pane(name)
    if not pane:
        return {"ok": False, "name": name, "error": "the session didn't open a pane in time"}
    time.sleep(PANE_SETTLE)
    if kind == "opencode":
        args = [agents.HERDR, "--session", name, "agent", "start", f"{name}-opencode", "--kind", "opencode", "--pane", pane]
    elif re.fullmatch(r"codex\d+", kind) and int(kind[5:]) - 1 < len(agents.CODEX_HOMES):
        home = str(agents.CODEX_HOMES[int(kind[5:]) - 1])
        args = [agents.HERDR, "--session", name, "pane", "run", pane, f"CODEX_HOME={shlex.quote(home)} codex"]
    else:
        return {"ok": False, "name": name, "error": f"unknown agent {kind}"}
    try:
        r = subprocess.run(args, capture_output=True, text=True, timeout=60)
    except subprocess.TimeoutExpired:
        return {"ok": True, "name": name, "slow": True}
    except Exception as e:
        return {"ok": False, "name": name, "error": e.__class__.__name__}
    return {"ok": r.returncode == 0, "name": name, "error": (r.stderr or r.stdout or "").strip()[:200]}


# ---------- tasks & focus (hub.py, the Today / Focus widgets' backend) ----------
def hub(*args, timeout=15):
    """Run hub.py -> its JSON, or {"ok": False, "error": ...}. The ONLY way the bridge touches tasks or the
    Focus timer, so the desktop widgets stay in sync. Text arguments are URL-encoded as the widgets do. Tests replace it."""
    try:
        r = subprocess.run([PYTHON, str(HERE / "hub.py"), *args], capture_output=True, text=True, timeout=timeout)
        out = json.loads(r.stdout)
        return out if isinstance(out, dict) else {"ok": False, "error": "hub.py gave no answer"}
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": "hub.py timed out"}
    except Exception as e:
        return {"ok": False, "error": f"hub.py failed ({e.__class__.__name__})"}


def enc(text):
    return urllib.parse.quote(text, safe="")


def mmss(secs):
    secs = max(0, int(round(secs)))
    return f"{secs // 60}:{secs % 60:02d}"


def focus_left(st, now=None):
    if st.get("running"):
        return max(0.0, ((st.get("endsAt") or 0) - (now or time.time()) * 1000) / 1000)
    return float(st.get("remaining") or 0)


def focus_view(data, hold=False, note=None):
    """hub.py focus-get output -> {"text", "reply_markup"}."""
    st = data.get("state") or {}
    mode, running = st.get("mode", "focus"), bool(st.get("running"))
    fmin, bmin = int(st.get("focusMin") or 25), int(st.get("breakMin") or 5)
    left = focus_left(st)
    full = (fmin if mode == "focus" else bmin) * 60
    if mode == "focus":
        phase = "Focusing" if running else ("Paused" if left < full - 1 else "Ready")
    else:
        phase = "Break" if running else "Break (paused)"
    icon = "🎯" if mode == "focus" else "☕"
    lines = [f"{icon} <b>Focus</b> · {phase}"]
    if running:
        ends = dt.datetime.fromtimestamp((st.get("endsAt") or 0) / 1000)
        lines.append(f"<b>{mmss(left)}</b> left · until {ends:%H:%M}" if left > 0 else "Time's up; wrapping up…")
    elif phase == "Ready":
        lines.append(f"<i>{fmin} min focus · {bmin} min break</i>")
    else:
        lines.append(f"<b>{mmss(left)}</b> left")
    if st.get("task"):
        lines.append(f"<i>Task: {esc(st['task'])}</i>")
    lines.append(f"<i>today: {data.get('sessions', 0)} session{'s' if data.get('sessions', 0) != 1 else ''} · "
                 f"{data.get('minutes', 0)} min</i>")
    if hold and mode == "focus" and running:
        lines.append("<i>agent alerts are held until it ends</i>")
    if note:
        lines.append(note)
    if mode == "focus":
        main = ([btn("⏸ Pause", "f:toggle")] if running else
                [btn("▶ Resume" if phase == "Paused" else f"▶ Start {fmin} min", "f:toggle")])
        if phase != "Ready":
            main.append(btn("⏹ End now", "f:end"))
    else:
        main = [btn("⏸ Pause" if running else "▶ Resume", "f:toggle"), btn("⏭ Skip break", "f:end")]
    rows = [main]
    if phase == "Ready":
        rows.append([btn(("• " if (f, b) == (fmin, bmin) else "") + f"{f} / {b}", f"f:p:{f}:{b}") for f, b in FOCUS_PRESETS])
    elif not running:
        rows[0].append(btn("↺ Reset", "f:reset"))
    rows.append([btn("🔄 Refresh", "f:r"), btn("📋 Tasks", "T")])
    return {"text": "\n".join(lines), "reply_markup": {"inline_keyboard": rows}}


def tasks_view(tasks, vid, note=None):
    """hub.py tasks output -> {"text", "reply_markup", "items"}; items is the snapshot the buttons index into."""
    today = [t for t in tasks if t.get("section") != "later"]
    later = [t for t in tasks if t.get("section") == "later"]
    shown = today[:TODAY_MAX] + later[:LATER_MAX]
    open_today = sum(not t.get("done") for t in today)
    lines = [f"📋 <b>Tasks</b>\n<i>{open_today} open today · {sum(not t.get('done') for t in later)} later</i>"]
    rows, items = [], []
    for title, lst, cap, other in (("Today", today, TODAY_MAX, "Later"), ("Later", later, LATER_MAX, "Today")):
        lines.append(f"\n<b>{title}</b>")
        if not lst:
            lines.append("<i>empty</i>")
        for t in lst[:cap]:
            i = len(items)
            items.append([t["id"], t["text"], t.get("section", "today"), bool(t.get("done"))])
            mark = "✅" if t.get("done") else "☐"
            txt = f"<s>{esc(t['text'])}</s>" if t.get("done") else esc(t["text"])
            lines.append(f"{i + 1}. {mark} {txt}")
            rows.append([btn(short_label(f"{mark} {i + 1}. {t['text']}", 40), f"t:{vid}:{i}:x"),
                         btn(f"→ {other}", f"t:{vid}:{i}:m")])
        if len(lst) > cap:
            lines.append(f"<i>+{len(lst) - cap} more in Tasks.md</i>")
    if note:
        lines.append("\n" + note)
    rows.append([btn("➕ Add", f"t:{vid}:add"), btn("🔄 Refresh", f"t:{vid}:r"), btn("🎯 Focus", "F")])
    return {"text": "\n".join(lines), "reply_markup": {"inline_keyboard": rows}, "items": items}


# ---------- nightly digest drafts ----------
def digests_dir():
    """<vault>/private/Digests, where digest.py writes YYYY-MM-DD.md (None if the hub config is missing)."""
    try:
        return Path(json.loads(HUB_CONFIG.read_text())["vault_dir"]).expanduser() / "private/Digests"
    except Exception:
        return None


def digest_drafts(text):
    """Only the X post / X thread / LinkedIn drafts from a digest note's "## Post drafts" section."""
    m = re.search(r"^## Post drafts[ \t]*\n(.*?)(?=^## |^<!-- my notes -->|\Z)", text, re.M | re.S)
    if not m:
        return {}
    parts = re.split(r"^### +(.+?)[ \t]*$", m.group(1), flags=re.M)
    out = {}
    for title, body in zip(parts[1::2], parts[2::2]):
        kind = {k.lower(): k for k in DRAFT_KINDS}.get(title.strip().lower())
        if not kind:
            continue
        body = re.sub(r"<!--.*?-->", "", body, flags=re.S)
        body = "\n".join(l for l in body.splitlines() if not l.startswith("> [!")).strip()
        if body:
            out[kind] = body
    return out


def digest_messages(day, drafts, limit=4000):
    head = f"📝 <b>Digest {esc(day)}</b> · post drafts, ready to copy"
    blocks = []
    for kind in DRAFT_KINDS:
        if kind in drafts:
            extra = f" · {len(drafts[kind])} chars" if kind == "X post" else ""
            blocks.append(f"<b>{kind}</b>{extra}\n<pre>{esc(drafts[kind][:3800])}</pre>")
    full = head + "\n\n" + "\n\n".join(blocks)
    return [full] if len(full) <= limit else [head] + blocks


# ---------- weekly content studio ----------
def run_studio():
    """Run studio.py (about a minute; it calls `claude -p`) -> {"ok", "path"} or {"ok": False, "error"}. Tests replace it."""
    script = STUDIO_DIR / "studio.py"
    if not script.exists():
        return {"ok": False, "error": f"{agents.short(str(script))} not found"}
    try:
        r = subprocess.run([shutil.which("python3") or "/usr/bin/python3", str(script)], cwd=str(STUDIO_DIR),
                           capture_output=True, text=True, timeout=STUDIO_TIMEOUT)
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": f"studio.py took longer than {STUDIO_TIMEOUT // 60} min"}
    except Exception as e:
        return {"ok": False, "error": e.__class__.__name__}
    out = [l.strip() for l in (r.stdout or "").splitlines() if l.strip()]
    path = Path(out[-1]).expanduser() if out else None
    if r.returncode != 0 or not path or not path.is_file():
        tail = (r.stderr or r.stdout or "").strip()[-300:] or f"exit {r.returncode}"
        return {"ok": False, "error": tail}
    return {"ok": True, "path": str(path)}


def md_inline(text):
    """One line of the plan's Markdown -> Telegram HTML (escaped; **bold** and `code` kept)."""
    t = esc(text)
    t = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", t)
    return re.sub(r"`([^`]+)`", r"<code>\1</code>", t)


def md_lines(lines):
    """Plain Markdown lines -> short HTML lines: bullets as •, tables as "a · b · c", blank runs squeezed."""
    out, table_row = [], 0
    for l in lines:
        s = l.strip()
        if not s.startswith("|"):
            table_row = 0
        if not s or s == "---":
            if out and out[-1] != "":
                out.append("")
            continue
        if s.startswith("|"):
            cells = [c.strip() for c in s.strip("|").split("|")]
            if all(re.fullmatch(r":?-{2,}:?", c) for c in cells if c):
                continue
            table_row += 1
            cells = [md_inline(c) for c in cells if c]
            if table_row == 1:                            # header row
                out.append("<i>" + " · ".join(cells) + "</i>")
            else:
                out.append("• " + " · ".join([f"<b>{cells[0]}</b>"] + cells[1:]) if cells else "")
            continue
        m = re.match(r"^(?:[-*•]|\d+[.)])\s+(.*)$", s)
        if m and s[0] in "-*•":
            out.append("• " + md_inline(m.group(1)))
        else:
            out.append(md_inline(s))
    while out and out[-1] == "":
        out.pop()
    return out


def parse_studio(text):
    """Tolerant parser for a studio week file -> {"title", "summary", "sections": [(heading, lines)], "drafts": [...]}.
    Each draft: {"num", "template", "source", "fields": {"Needs": ..}, "blocks": [(label, text)]}."""
    lines = (text or "").replace("\r", "").split("\n")
    title, summary, sections, cur = "", [], [], None
    for l in lines:
        h1 = re.match(r"^#\s+(.*)$", l)
        h2 = re.match(r"^##\s+(.*?)\s*$", l)
        if h1 and not title and cur is None:
            title = h1.group(1).strip()
        elif h2:
            cur = (h2.group(1), [])
            sections.append(cur)
        elif cur is None:
            if l.strip():
                summary.append(l.strip())
        else:
            cur[1].append(l)
    drafts = []
    for heading, body in sections:
        if heading.lower().startswith("draft"):
            drafts = parse_drafts(body)
    return {"title": title, "summary": " ".join(summary), "sections": sections, "drafts": drafts}


DRAFT_RE = re.compile(r"^\W*DRAFT\s+(\d+)\s*[·:\-–]?\s*(.*?)\W*$", re.I)
FIELD_RE = re.compile(r"^\**([A-Za-z][\w /+-]{0,30}?)\**\s*:\s*(.*)$")


def parse_drafts(body):
    drafts, d, i = [], None, 0
    while i < len(body):
        l = body[i]
        m = DRAFT_RE.match(l.strip())
        if m:
            parts = [x.strip() for x in m.group(2).split("·")]
            d = {"num": int(m.group(1)), "template": parts[0] if parts else "", "source": " · ".join(parts[1:]),
                 "fields": {}, "blocks": [], "notes": []}
            drafts.append(d)
            i += 1
            continue
        if d is None:
            i += 1
            continue
        f = FIELD_RE.match(l.strip())
        nxt = next((j for j in range(i + 1, len(body)) if body[j].strip()), None)
        if f and nxt is not None and body[nxt].strip().startswith("```") and not f.group(2).strip():
            j, block = nxt + 1, []                        # "X:" then a fenced block
            while j < len(body) and not body[j].strip().startswith("```"):
                block.append(body[j])
                j += 1
            d["blocks"].append((f.group(1).strip(), "\n".join(block).strip("\n")))
            i = j + 1
            continue
        if f and f.group(2).strip():
            d["fields"][f.group(1).strip()] = f.group(2).strip()
        elif l.strip() and l.strip() != "---":
            d["notes"].append(l.strip())
        i += 1
    return drafts


def pre_chunks(text, limit=3500):
    """A long block as several <pre> blocks of whole lines, each at most `limit` chars once escaped."""
    lines = []
    for line in text.split("\n"):
        while len(esc(line)) > limit:
            cut = limit // 5                             # worst case: every char escapes to 5
            lines.append(line[:cut])
            line = line[cut:]
        lines.append(line)
    chunks, cur = [], None
    for line in lines:
        if cur is not None and len(esc(cur)) + 1 + len(esc(line)) > limit:
            chunks.append(cur)
            cur = None
        cur = line if cur is None else f"{cur}\n{line}"
    chunks.append(cur or "")
    return [f"<pre>{esc(c)}</pre>" for c in chunks]


def pack(parts, limit=MSG_LIMIT):
    """Join well-formed HTML parts into as few messages as fit; an oversize part is split on its lines."""
    msgs, cur = [], ""
    for part in parts:
        pieces = [part] if len(part) <= limit else part.split("\n")
        for piece in pieces:
            piece = piece if len(piece) <= limit else piece[:limit - 1] + "…"
            sep = "\n\n" if piece is part else "\n"
            if cur and len(cur) + len(sep) + len(piece) > limit:
                msgs.append(cur)
                cur = ""
            cur = (cur + sep + piece) if cur else piece
    if cur:
        msgs.append(cur)
    return msgs


def section(plan, *prefixes):
    for heading, body in plan["sections"]:
        if heading.lower().startswith(prefixes):
            return heading, body
    return None, []


def studio_messages(plan):
    """A parsed week -> the messages to send: header, one per draft, video + face test, then the rest."""
    week = re.sub(r"^studio\s*[·:\-–]?\s*", "", plan["title"], flags=re.I) or "this week"
    head = [f"🎬 <b>Studio · {esc(week)}</b>"]
    if plan["summary"]:
        head.append(f"<i>{md_inline(plan['summary'])}</i>")
    _, five = section(plan, "this week")
    body = md_lines(five)
    if body:
        head.append("\n".join(body))
    if plan["drafts"]:
        head.append(f"<i>{len(plan['drafts'])} draft{'s' if len(plan['drafts']) != 1 else ''} below</i>")
    msgs = pack(head)
    for d in plan["drafts"]:
        top = [f"✍️ <b>Draft {d['num']}" + (f" · {esc(d['template'])}" if d["template"] else "") + "</b>"]
        if d["source"]:
            top.append(f"<i>{md_inline(d['source'])}</i>")
        for k, v in d["fields"].items():
            if k.lower() != "alt hook":
                top.append(f"<b>{esc(k)}:</b> {md_inline(v)}")
        top += [md_inline(n) for n in d["notes"]]
        parts = ["\n".join(top)]
        for label, text in d["blocks"]:
            extra = f" · {len(text)} chars" if label.lower() in ("x", "x post") else ""
            chunks = pre_chunks(text)
            parts.append(f"<b>{esc(label)}</b>{extra}\n" + chunks[0])
            parts += chunks[1:]
        for k, v in d["fields"].items():
            if k.lower() == "alt hook":
                parts.append(f"<b>Alt hook:</b> {md_inline(v)}")
        msgs += pack(parts)
    video_h, video = section(plan, "video")
    face_h, face = section(plan, "face")
    vparts = []
    if video_h:
        vparts.append(f"🎥 <b>{md_inline(video_h)}</b>\n" + "\n".join(md_lines(video)))
    if face_h:
        vparts.append(f"🧪 <b>{md_inline(face_h)}</b>\n" + "\n".join(md_lines(face)))
    if vparts:
        msgs += pack(vparts)
    icons = {"takes": "💭", "learnt": "📚", "learned": "📚", "what the material": "🕳"}
    rest = []
    for heading, body in plan["sections"]:
        low = heading.lower()
        if low.startswith(("this week", "draft", "video", "face")):
            continue
        icon = next((v for k, v in icons.items() if low.startswith(k)), "📝")
        lines = md_lines(body)
        rest.append(f"{icon} <b>{md_inline(heading)}</b>" + ("\n" + "\n".join(lines) if lines else ""))
    if rest:
        msgs += pack(rest)
    return msgs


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
        return "📊 <b>Usage limits</b>\n<i>no data (CodexBar didn't answer)</i>"
    lines = ["📊 <b>Usage limits</b>"]
    for acc in usage:
        lines.append(f"\n<b>{esc((acc['provider'] + ' ' + acc.get('plan', '')).strip())}</b>")
        for w in acc.get("windows", []):
            used = w.get("used")
            lines.append(f"  {esc(w.get('label'))}: {used:.0f}% used · resets {fmt_when(w.get('resetsAt'))}"
                         if isinstance(used, (int, float)) else f"  {esc(w.get('label'))}: ?")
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
        self.refs = st.get("refs", {})              # short ref -> agent info (callback_data can't hold it)
        self.pending = st.get("pending", {})        # short id -> {"text", "ts"}: plain text awaiting "Send to"
        self.flows = {k: v for k, v in st.get("flows", {}).items() if not v.get("started")}   # /new wizards
        self.icon = st.get("icon")                  # legacy: the photo the bridge once uploaded (never re-uploaded)
        self.task_views = st.get("task_views", {})  # short id -> {"ts", "items"}: the task list a message's buttons index
        self.digests = st.get("digests")            # dates whose drafts were sent (None: not set up yet)
        self.digest_at = 0.0
        self.studio = st.get("studio")              # week file name -> mtime already sent (None: not set up yet)
        self.studio_lock = threading.Lock()         # one studio.py run / delivery at a time
        self.agents = {}                            # (session, id, terminal) -> {"status", "work_start"}
        self.first_scan = True
        self.was_holding = False
        self.usage, self.usage_at = None, 0.0
        self.live = {}                              # message_id -> {"stop", "ref", "n", "until"}
        self.live_lock = threading.Lock()

    # --- persistence ---
    def persist(self):
        with _state_lock:
            now = time.time()
            for k in [k for k, v in self.pending.items() if now - v.get("ts", 0) > PENDING_TTL]:
                del self.pending[k]
            for k in [k for k, v in self.flows.items() if now - v.get("ts", 0) > FLOW_TTL]:
                del self.flows[k]
            save_state({"offset": self.offset, "warned": dict(self.warned), "reset_days": dict(self.reset_days),
                        "held": list(self.held), "refs": dict(self.refs), "pending": dict(self.pending),
                        "flows": json.loads(json.dumps(self.flows)), "icon": self.icon,
                        "task_views": json.loads(json.dumps(self.task_views)), "digests": self.digests,
                        "studio": self.studio})

    def reload_cfg(self):
        self.cfg = {**self.cfg, **load_config()}
        return self.cfg

    def register(self, info):
        ref = ref_of(info)
        with _state_lock:
            self.refs.pop(ref, None)
            self.refs[ref] = {k: info.get(k, "") for k in ("session", "agent", "terminal", "name")}
            while len(self.refs) > REFS_KEEP:
                self.refs.pop(next(iter(self.refs)))
        return ref

    # --- bot profile (commands, descriptions, photo) ---
    def setup_profile(self):
        """Menu commands and descriptions. The profile photo is the user's (BotFather /setuserpic): never touched."""
        for method, params in (("setMyCommands", {"commands": [{"command": c, "description": d} for c, d in COMMANDS]}),
                               ("setMyDescription", {"description": DESCRIPTION}),
                               ("setMyShortDescription", {"short_description": SHORT_DESCRIPTION})):
            try:
                self.tg.call(method, **params)
            except TgError as e:
                log(f"{method} failed ({e})")

    # --- sending ---
    def send(self, text, reply_markup=None, reply_to=None, chat_id=None, attempts=3):
        chat = chat_id or self.cfg.get("chat_id")
        if not chat:
            return None
        reply = {"message_id": reply_to, "allow_sending_without_reply": True} if reply_to else None
        for i in range(attempts):
            try:
                return self.tg.call("sendMessage", chat_id=chat, text=text, parse_mode="HTML", reply_markup=reply_markup,
                                    link_preview_options={"is_disabled": True}, reply_parameters=reply)
            except TgError as e:
                log(f"send failed ({e})")
                if e.code == 400 and "parse" in str(e).lower():          # bad HTML: fall back to plain text
                    try:
                        return self.tg.call("sendMessage", chat_id=chat, text=html.unescape(re.sub(r"<[^>]+>", "", text))[:4096],
                                            reply_markup=reply_markup, reply_parameters=reply)
                    except TgError as e2:
                        log(f"plain-text send failed ({e2})")
                        return None
                if e.code in (400, 401, 403, 404):                        # retrying won't help
                    return None
                if i + 1 < attempts and not self.stop.is_set():
                    time.sleep(min(30, e.retry_after or 2 ** i))
        return None

    def edit(self, message_id, text, reply_markup=None):
        """Edit a message in place -> "ok" | "same" (not modified) | "gone" (can't be edited) | "error"."""
        for attempt in range(2):
            try:
                self.tg.call("editMessageText", chat_id=self.cfg.get("chat_id"), message_id=message_id, text=text,
                             parse_mode="HTML", reply_markup=reply_markup, link_preview_options={"is_disabled": True})
                return "ok"
            except TgError as e:
                msg = str(e).lower()
                if "not modified" in msg:
                    return "same"
                if e.code == 429 and attempt == 0 and not self.stop.is_set():
                    self.stop.wait(min(30, e.retry_after or 3))
                    continue
                log(f"edit failed ({e})")
                if e.code == 400 and ("not found" in msg or "can't be edited" in msg):
                    return "gone"
                return "error"
        return "error"

    def render(self, message_id, view):
        """Show a view in an existing message, or as a new message if that one can't be edited. -> message_id."""
        r = self.edit(message_id, view["text"], view.get("reply_markup")) if message_id else "gone"
        if r == "gone":
            msg = self.send(view["text"], view.get("reply_markup"))
            return msg.get("message_id") if msg else None
        return message_id

    def delete(self, message_id):
        try:
            self.tg.call("deleteMessage", chat_id=self.cfg.get("chat_id"), message_id=message_id)
        except TgError as e:
            log(f"deleteMessage failed ({e})")

    def send_alert(self, alert, reply_to=None):
        self.register(alert["info"])
        msg = self.send(alert["text"], alert["reply_markup"], reply_to=reply_to)
        if msg and msg.get("message_id"):
            remember(msg["message_id"], alert["info"])
        return msg

    def later(self, delay, fn, *args):
        if delay <= 0:
            return fn(*args)
        t = threading.Timer(delay, fn, args)
        t.daemon = True
        t.start()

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
            lines.append(f"• {dt.datetime.fromtimestamp(h['at']):%H:%M} {esc(h['title'])}")
        latest = {}
        for h in held:                                  # latest alert per agent, in order of last event
            k = (h["info"]["session"], h["info"]["agent"], h["info"].get("terminal", ""))
            latest.pop(k, None)
            latest[k] = h
        lines.append(f"\nLatest from each agent below ({len(latest)}); the buttons work on them.")
        self.send("\n".join(lines))
        for h in latest.values():
            self.send_alert({"text": h["text"], "reply_markup": alert_markup(h["info"]), "info": h["info"]})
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
                    self.send(f"⚠️ <b>{esc(name)}</b> {esc(w.get('label'))} window at {used:.0f}% "
                              f"· resets {fmt_when(w.get('resetsAt'))}")
                    with _state_lock:
                        self.warned[key] = int(now)
                    changed = True
            exp = local_time(acc.get("resetsExpire") or "")
            today = dt.datetime.fromtimestamp(now).date().isoformat()
            if acc.get("resets") and exp and 0 < exp.timestamp() - now <= 48 * 3600 \
                    and self.reset_days.get(acc["provider"]) != today:
                self.send(esc(reset_message(acc)))
                with _state_lock:
                    self.reset_days[acc["provider"]] = today
                changed = True
        with _state_lock:
            stale = [k for k, ts in self.warned.items() if now - ts > 32 * 86400]   # longest window is a month
            for k in stale:
                del self.warned[k]
        if changed or stale:
            self.persist()

    # --- incoming messages ---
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
        reply_to = (msg.get("reply_to_message") or {}).get("message_id")
        if text and reply_to:
            fid = self.flow_asking(reply_to)
            if fid:
                return self.flow_text(fid, text)
            target = lookup(reply_to)
            if target and target.get("ask") == "task":
                note = self.add_task(text)
                view = self.tasks_render(None, note)
                self.send(view["text"], view["reply_markup"])
                return
            if target and target.get("session"):
                return self.prompt_agent(target, text, reply_to=msg.get("message_id"))
        if not text:
            self.send("Only text can go to an agent: type a message, or reply to a card or alert. /help")
            return
        cmd, _, arg = text.partition(" ")
        cmd = cmd.split("@")[0].lower() if cmd.startswith("/") else ""
        if cmd == "/start":
            self.send("Already paired. /help")
        elif cmd == "/help":
            self.send(HELP)
        elif cmd == "/agents":
            view = self.list_view()
            self.send(view["text"], view["reply_markup"])
        elif cmd == "/new":
            fid = self.new_flow()
            view = self.flow_view(fid)
            msg = self.send(view["text"], view["reply_markup"])
            with _state_lock:
                if fid in self.flows and msg:
                    self.flows[fid]["mid"] = msg.get("message_id")
        elif cmd == "/tasks":
            sub, _, rest = arg.strip().partition(" ")
            note = None
            if sub.lower() == "add":
                if not rest.strip():
                    self.send("Usage: <code>/tasks add buy milk</code> (adds to Today)")
                    return
                note = self.add_task(rest.strip())
            elif arg.strip():
                self.send("Usage: /tasks, or <code>/tasks add buy milk</code>")
                return
            view = self.tasks_render(None, note)
            self.send(view["text"], view["reply_markup"])
        elif cmd == "/focus":
            view = self.focus_render()
            self.send(view["text"], view["reply_markup"])
        elif cmd == "/studio":
            self.studio_command()
        elif cmd == "/limits":
            self.send(format_limits(self.get_usage()))
        elif cmd:
            self.send("Unknown command.\n\n" + HELP)
        else:
            fid = self.flow_awaiting_text()
            if fid:
                return self.flow_text(fid, text)
            self.offer_targets(text)

    def prompt_agent(self, target, text, reply_to=None, ack=True):
        """Send text to the agent behind an alert/card, if that agent is still the same terminal."""
        name = esc(f"{target['session']} · {target.get('name', target['agent'])}")
        a = resolve(target)
        if not a:
            if ack:
                self.send(f"✗ {name} isn't running any more", reply_to=reply_to)
            return {"ok": False, "error": "agent gone"}
        res = (agent_prompt(target["session"], target["agent"], text) if a["agent"] else
               herdr_control(target["session"], "pane-run", target["agent"], text))   # a shell: text + Enter
        log(f"prompt to {target['session']}/{target['agent']}: {'ok' if res.get('ok') else res.get('error')}")
        if ack:
            if res.get("ok"):
                ref = self.register(target)
                msg = self.send(f"✓ sent to {name}", {"inline_keyboard": [[btn("📋 Open card", f"o:{ref}")]]},
                                reply_to=reply_to)
                if msg and msg.get("message_id"):
                    remember(msg["message_id"], {k: target.get(k, "") for k in ("session", "agent", "terminal", "name")})
            else:
                self.send(f"✗ couldn't send to {name}: {esc(res.get('error'))}", reply_to=reply_to)
        return res

    def list_view(self):
        rows = sort_agents(list_panes(proc=True))
        new_row = [btn("🔄 Refresh", "L"), btn("➕ New", "N")]
        if not rows:
            text = ("🤖 <b>Agents</b>\n<i>herdr isn't available on the laptop</i>" if not Path(agents.HERDR).exists()
                    else "🤖 <b>Agents</b>\n<i>no herdr sessions running</i>\n/new starts one.")
            return {"text": text, "reply_markup": {"inline_keyboard": [new_row]}}
        kb = [[btn(agent_button_label(a), f"o:{self.register(info_of(a))}")] for a in rows]
        return {"text": agents_text(rows), "reply_markup": {"inline_keyboard": kb + [new_row]}}

    def offer_targets(self, text):
        rows = sort_agents(list_panes(proc=True))
        if not rows:
            self.send("No herdr sessions are running, so there's nowhere to send that.\n/new starts one.")
            return
        pid = secrets.token_hex(3)
        with _state_lock:
            self.pending[pid] = {"text": text, "ts": time.time()}
        kb = [[btn(short_label(f"→ {STATUS_ICON.get(a['status'], '❔')} {a['name']} · {a['session']}", 48),
                   f"p:{pid}:{self.register(info_of(a))}")] for a in rows]
        kb.append([btn("✖ Cancel", f"p:{pid}:x")])
        preview = text if len(text) <= 300 else text[:299] + "…"
        self.send(f"📨 <b>Send to…</b>\n<blockquote>{esc(preview)}</blockquote>\n"
                  "<i>tip: reply to a card or alert to skip this</i>", {"inline_keyboard": kb})
        self.persist()

    # --- buttons ---
    def handle_callback(self, cq):
        msg = cq.get("message") or {}
        chat = (msg.get("chat") or {}).get("id")
        if not self.cfg.get("chat_id") or chat != self.cfg.get("chat_id"):
            log("ignored a button press from another chat")
            return
        data = cq.get("data") or ""
        mid = msg.get("message_id")
        try:
            kind, _, rest = data.partition(":")
            if kind == "a":
                self.cb_alert(cq, rest, mid)
            elif kind == "o":
                self.cb_open(cq, rest, mid)
            elif kind == "c":
                self.cb_card(cq, rest, mid)
            elif kind == "k":
                self.cb_option(cq, rest, mid)
            elif kind == "g":
                self.cb_key(cq, rest, mid)
            elif data == "L":
                self.stop_live(mid, quiet=True)
                forget(mid)
                self.render(mid, self.list_view())
            elif data == "N":
                self.stop_live(mid, quiet=True)
                forget(mid)
                fid = self.new_flow(mid)
                self.render(mid, self.flow_view(fid))
            elif kind == "n":
                self.cb_flow(cq, rest, mid)
            elif kind == "p":
                self.cb_pending(cq, rest, mid)
            elif kind == "t":
                self.cb_tasks(cq, rest, mid)
            elif data == "T":
                self.render(mid, self.tasks_render(None))
            elif kind == "f" or data == "F":
                self.cb_focus(cq, rest if kind == "f" else "r", mid)
            else:
                self.answer(cq, "That button is no longer active")
        finally:
            if not cq.get("_answered"):
                self.answer(cq, None)

    def answer(self, cq, text):
        cq["_answered"] = True
        try:
            self.tg.call("answerCallbackQuery", callback_query_id=cq.get("id"), text=(text or None) and text[:200])
        except TgError as e:
            log(f"answerCallbackQuery failed ({e})")

    def cb_alert(self, cq, action, mid):
        target = lookup(mid)
        if not target or not target.get("session") or action not in ("continue", "yes", "no", "more"):
            self.answer(cq, "That alert is too old")
            return
        if action == "more":
            self.answer(cq, "Reading…")
            a = {"session": target["session"], "id": target["agent"], "terminal": target.get("terminal", ""),
                 "name": target.get("name", target["agent"])}
            alert = build_alert(a, "more", lines=60)
            self.send_alert(alert, reply_to=mid)
            return
        res = self.prompt_agent(target, action, reply_to=mid)
        self.answer(cq, f"✓ sent {action}" if res.get("ok") else f"✗ {res.get('error', 'failed')}")

    def ref_info(self, ref, mid=None):
        info = self.refs.get(ref)
        if not info and mid:
            m = lookup(mid)
            if m and m.get("session") and ref_of(m) == ref:
                info = m
        return info

    def show_card(self, mid, ref, n=CARD_LINES, note=None):
        """Render an agent card into message `mid` (or a new message). -> "ok" | "gone" | "unknown"."""
        info = self.ref_info(ref, mid)
        if not info:
            return "unknown"
        a = resolve(info)
        if not a:
            forget(mid)
            self.render(mid, gone_view(info))
            return "gone"
        with self.live_lock:
            live = self.live.get(mid)
            if live:
                live["n"] = n
        card = build_card(a, n, live_until=live["until"] if live else None, note=note)
        new_mid = self.render(mid, card)
        if new_mid:
            remember(new_mid, info_of(a))
        return "ok"

    def cb_open(self, cq, ref, mid):
        r = self.show_card(mid, ref)
        if r == "unknown":
            self.answer(cq, "That list is out of date")
            self.render(mid, self.list_view())
        elif r == "gone":
            self.answer(cq, "That agent isn't running any more")

    def cb_card(self, cq, rest, mid):
        parts = rest.split(":")
        act, ref = parts[0], parts[1] if len(parts) > 1 else ""
        try:
            n = max(5, min(200, int(parts[2])))
        except (IndexError, ValueError):
            n = CARD_LINES
        info = self.ref_info(ref, mid)
        if not info:
            self.answer(cq, "This card is out of date")
            self.render(mid, self.list_view())
            return
        name = info.get("name") or info["agent"]
        if act in ("ref", "more", "less"):
            n = MORE_LINES if act == "more" else CARD_LINES if act == "less" else n
            r = self.show_card(mid, ref, n)
            self.answer(cq, "That agent isn't running any more" if r == "gone" else
                        "Refreshed" if act == "ref" else f"Last {n} lines")
        elif act == "msg":
            if not resolve(info):
                self.answer(cq, "That agent isn't running any more")
                self.show_card(mid, ref, n)
                return
            self.answer(cq, "Type your message")
            m = self.send(f"💬 <b>{esc(name)}</b>\n<i>{esc(info['session'])}</i>\n"
                          "Type your message; it's sent with Enter.",
                          {"force_reply": True, "input_field_placeholder": short_label(f"Message for {name}", 64)})
            if m and m.get("message_id"):
                remember(m["message_id"], info)
        elif act in ("cont", "yes", "no"):
            word = {"cont": "continue", "yes": "yes", "no": "no"}[act]
            res = self.prompt_agent(info, word, ack=False)
            self.answer(cq, f"✓ sent {word}" if res.get("ok") else f"✗ {res.get('error', 'failed')}")
            self.later(ACTION_REFRESH_DELAY, self.refresh_unless_live, mid, ref, n)
        elif act == "esc":                                   # cards from before the ↑ ↓ ⏎ Esc row
            self.press_keys(cq, mid, ref, n, info, ["esc"], "⏹ Sent Esc")
        elif act == "live":
            self.answer(cq, self.start_live(mid, ref, n))
        elif act == "stop":
            self.answer(cq, "Live view stopped" if self.stop_live(mid) else "Live view already ended")
            if not self.live.get(mid):
                self.show_card(mid, ref, n)
        else:
            self.answer(cq, "That button is no longer active")

    def press_keys(self, cq, mid, ref, n, info, keys, done_text):
        a = resolve(info)
        if not a:
            self.answer(cq, "That pane isn't there any more")
            self.show_card(mid, ref, n)
            return
        res = herdr_control(info["session"], "send-keys" if a["agent"] else "pane-send-keys", info["agent"], *keys)
        log(f"keys {' '.join(keys)} -> {info['session']}/{info['agent']}: {'ok' if res.get('ok') else res.get('error')}")
        self.answer(cq, done_text if res.get("ok") else f"✗ {res.get('error', 'failed')}")
        self.later(ACTION_REFRESH_DELAY, self.refresh_unless_live, mid, ref, n)

    def card_target(self, cq, rest, mid):
        """Parse "<ref>:<n>:<rest>" -> (ref, n, rest, info) or None (after answering)."""
        ref, _, rest = rest.partition(":")
        n_s, _, rest = rest.partition(":")
        n = max(5, min(200, int(n_s))) if n_s.isdigit() else CARD_LINES
        info = self.ref_info(ref, mid)
        if not info:
            self.answer(cq, "This card is out of date")
            self.render(mid, self.list_view())
            return None
        return ref, n, rest, info

    def cb_key(self, cq, rest, mid):
        t = self.card_target(cq, rest, mid)
        if not t:
            return
        ref, n, key, info = t
        if key not in KEYS:
            self.answer(cq, "That button is no longer active")
            return
        label = {"up": "↑", "down": "↓", "enter": "⏎", "esc": "Esc", "ctrl+c": "^C"}.get(key, key)
        self.press_keys(cq, mid, ref, n, info, [key], f"Sent {label}")

    def cb_option(self, cq, rest, mid):
        """A menu option button: re-read the pane, check it still shows the same menu, then send that option's keys."""
        t = self.card_target(cq, rest, mid)
        if not t:
            return
        ref, n, rest, info = t
        sig, _, idx = rest.partition(":")
        a = resolve(info)
        if not a:
            self.answer(cq, "That pane isn't there any more")
            self.show_card(mid, ref, n)
            return
        prompt = parse_prompt(agent_read(info["session"], info["agent"], 120))
        if not prompt or prompt["sig"] != sig or not idx.isdigit() or int(idx) >= len(prompt["options"]):
            self.answer(cq, "That prompt has changed; here's the latest")
            self.show_card(mid, ref, n)
            return
        i = int(idx)
        keys = option_keys(prompt, i, in_tui=a["agent"] or a["status"] == "starting")
        self.press_keys(cq, mid, ref, n, info, keys, f"✓ {short_label(prompt['options'][i]['label'], 60)}")

    def refresh_unless_live(self, mid, ref, n):
        with self.live_lock:
            if mid in self.live:
                return
        try:
            self.show_card(mid, ref, n)
        except Exception as e:
            log(f"card refresh failed: {e.__class__.__name__}")

    # --- live view ---
    def start_live(self, mid, ref, n):
        info = self.ref_info(ref, mid)
        a = resolve(info)
        if not a:
            self.show_card(mid, ref, n)
            return "That agent isn't running any more"
        with self.live_lock:
            if mid in self.live:
                self.live[mid]["n"] = n
                return "Already live"
            if len(self.live) >= LIVE_MAX_VIEWS:
                return f"Only {LIVE_MAX_VIEWS} live views at a time"
            if a["agent"] and a["status"] != "working":
                busy = False
            else:
                busy = True
                self.live[mid] = {"stop": threading.Event(), "ref": ref, "n": n, "until": time.time() + LIVE_MAX}
        if not busy:
            self.show_card(mid, ref, n)
            return f"{a['name']} isn't working right now; live view runs while it works"
        t = threading.Thread(target=self.live_loop, args=(mid,), name="live", daemon=True)
        self.live[mid]["thread"] = t
        t.start()
        return "📺 Live for up to 3 minutes"

    def stop_live(self, mid, quiet=False):
        """Stop a card's live view. quiet: the message is about to show something else, so skip the final edit."""
        with self.live_lock:
            live = self.live.get(mid)
        if not live:
            return False
        live["quiet"] = quiet or live.get("quiet", False)
        live["stop"].set()
        t = live.get("thread")
        if quiet and t and t is not threading.current_thread():
            t.join(timeout=5)
        return True

    def live_loop(self, mid):
        st = self.live[mid]
        info, last = self.ref_info(st["ref"], mid), None
        try:
            while True:
                a = resolve(info)
                if not a:
                    forget(mid)
                    if not st.get("quiet"):
                        view = gone_view(info)
                        self.edit(mid, view["text"], view["reply_markup"])
                    return
                now = time.time()
                why = ("stopped" if st["stop"].is_set() or self.stop.is_set() else
                       a["status"] if a["agent"] and a["status"] != "working" else "time" if now >= st["until"] else None)
                note = None if not why else {"stopped": "📺 Live view stopped", "time": "📺 Live view ended after 3 min"}.get(
                    why, f"📺 Live view ended: {STATUS_LABEL.get(why, why).lower()}")
                card = build_card(a, st["n"], live_until=None if why else st["until"], note=note)
                if st.get("quiet"):                      # the message moved on (Back / New): leave it alone
                    return
                if card["sig"] != last:
                    r = self.edit(mid, card["text"], card["reply_markup"])
                    if r == "gone":
                        return
                    last = card["sig"]
                if why:
                    return
                st["stop"].wait(LIVE_EVERY)
        except Exception as e:
            log(f"live view failed: {e.__class__.__name__}: {str(e)[:200]}")
        finally:
            with self.live_lock:
                self.live.pop(mid, None)

    # --- plain text waiting for a target ---
    def cb_pending(self, cq, rest, mid):
        pid, _, ref = rest.partition(":")
        with _state_lock:
            p = self.pending.get(pid)
            if p and time.time() - p.get("ts", 0) > PENDING_TTL:
                del self.pending[pid]
                p = None
        if not p:
            self.answer(cq, "That message expired; send it again")
            self.edit(mid, "⌛ Expired, not sent. Send the text again.")
            return
        preview = esc(p["text"] if len(p["text"]) <= 300 else p["text"][:299] + "…")
        if ref == "x":
            with _state_lock:
                self.pending.pop(pid, None)
            self.answer(cq, "Not sent")
            self.edit(mid, f"✖ Not sent\n<blockquote>{preview}</blockquote>")
            return
        info = self.ref_info(ref)
        if not info:
            self.answer(cq, "That agent list is out of date")
            return
        res = self.prompt_agent(info, p["text"], ack=False)
        if not res.get("ok"):
            self.answer(cq, "That agent isn't running any more" if res.get("error") == "agent gone"
                        else f"✗ {res.get('error', 'failed')}")
            return
        with _state_lock:
            self.pending.pop(pid, None)
        self.answer(cq, "✓ Sent")
        self.edit(mid, f"✓ Sent to <b>{esc(info['session'])} · {esc(info.get('name') or info['agent'])}</b>\n"
                       f"<blockquote>{preview}</blockquote>", {"inline_keyboard": [[btn("📋 Open card", f"o:{ref}")]]})
        remember(mid, info)

    # --- /new wizard ---
    def new_flow(self, mid=None):
        fid = secrets.token_hex(3)
        with _state_lock:
            self.flows[fid] = {"ts": time.time(), "mid": mid, "kind": None, "folders": [], "page": 0,
                               "folder": None, "name": None, "ask": None, "ask_mid": None, "started": False}
        return fid

    def flow_view(self, fid):
        f = self.flows[fid]
        cancel = btn("✖ Cancel", f"n:{fid}:x")
        if not f["kind"]:
            choices = [btn(label, f"n:{fid}:a:{kind}") for kind, label in agent_choices()]
            rows = [choices[i:i + 2] for i in range(0, len(choices), 2)]
            return {"text": "➕ <b>New agent</b>\n<i>which one?</i>", "reply_markup": {"inline_keyboard": rows + [[cancel]]}}
        label = esc(kind_label(f["kind"]))
        if not f["folder"]:
            page, folders = f["page"], f["folders"]
            start = page * FOLDERS_PER_PAGE
            rows = [[btn(folder_label(p), f"n:{fid}:f:{start + i}")] for i, p in enumerate(folders[start:start + FOLDERS_PER_PAGE])]
            nav = ([btn("◀ Previous", f"n:{fid}:pg:{page - 1}")] if page > 0 else []) + \
                  ([btn("More ▶", f"n:{fid}:pg:{page + 1}")] if start + FOLDERS_PER_PAGE < len(folders) else [])
            if nav:
                rows.append(nav)
            rows.append([btn("✏️ Type a path", f"n:{fid}:path"), btn("⬅ Back", f"n:{fid}:back"), cancel])
            text = f"➕ <b>New {label}</b>\n<i>which folder?</i>" if folders else f"➕ <b>New {label}</b>\n<i>no recent folders; type a path</i>"
            return {"text": text, "reply_markup": {"inline_keyboard": rows}}
        head = (f"➕ <b>New {label}</b>\n<i>{esc(f['name'])} · {esc(agents.short(f['folder']))}</i>")
        return {"text": head + "\nReply below with a first prompt, or start without one.",
                "reply_markup": {"inline_keyboard": [[btn("▶ Start without a prompt", f"n:{fid}:skip")], [cancel]]}}

    def flow_asking(self, reply_to):
        with _state_lock:
            for fid, f in self.flows.items():
                if f.get("ask") and f.get("ask_mid") == reply_to and not f.get("started"):
                    return fid
        return None

    def flow_awaiting_text(self):
        """The /new wizard waiting for typed input, if there's exactly one and it asked recently."""
        with _state_lock:
            waiting = [fid for fid, f in self.flows.items()
                       if f.get("ask") and not f.get("started") and time.time() - f.get("asked_at", 0) < FLOW_TEXT_WINDOW]
        return waiting[0] if len(waiting) == 1 else None

    def flow_ask(self, fid, what):
        f = self.flows[fid]
        if f.get("ask_mid"):
            self.delete(f["ask_mid"])
        if what == "folder":
            text, hint = "📁 Type the folder path (for example <code>~/projects/demo</code>):", "~/projects/…"
        else:
            text, hint = f"✏️ First prompt for {esc(kind_label(f['kind']))}:", "First prompt (optional)"
        m = self.send(text, {"force_reply": True, "input_field_placeholder": hint})
        with _state_lock:
            f.update(ask=what, ask_mid=m.get("message_id") if m else None, asked_at=time.time(), ts=time.time())

    def flow_text(self, fid, text):
        f = self.flows.get(fid)
        if not f:
            return
        if f["ask"] == "folder":
            folder = os.path.expanduser(text.strip())
            if not os.path.isdir(folder):
                self.send(f"✗ No such folder: <code>{esc(text.strip())}</code>")
                return self.flow_ask(fid, "folder")
            return self.flow_pick_folder(fid, os.path.abspath(folder))
        if f["ask"] == "prompt":
            return self.flow_launch(fid, text)

    def flow_pick_folder(self, fid, folder):
        f = self.flows[fid]
        taken = [x["name"] for k, x in self.flows.items() if k != fid and x.get("name")]
        with _state_lock:
            f.update(folder=folder, name=unique_session_name(folder, taken), ask=None, ts=time.time())
        if f.get("ask_mid"):
            self.delete(f["ask_mid"])
            f["ask_mid"] = None
        if f["kind"] == "shell":
            return self.flow_launch(fid, None)
        f["mid"] = self.render(f["mid"], self.flow_view(fid))
        self.flow_ask(fid, "prompt")

    def flow_launch(self, fid, prompt):
        f = self.flows[fid]
        with _state_lock:
            f.update(started=True, ask=None, ts=time.time())
        if f.get("ask_mid"):
            self.delete(f["ask_mid"])
            f["ask_mid"] = None
        label = esc(kind_label(f["kind"]))
        f["mid"] = self.render(f["mid"], {"text": f"⏳ Starting…\n<b>{label}</b>\n"
                                                  f"<i>{esc(f['name'])} · {esc(agents.short(f['folder']))}</i>"})
        self.persist()
        threading.Thread(target=self.run_new, args=(fid, prompt), name="new-session", daemon=True).start()

    def run_new(self, fid, prompt):
        """Start the session in the background and show its pane card as soon as the pane exists (before herdr
        has classified the agent, e.g. while Claude sits on its trust prompt). The first prompt waits until the
        agent is idle with no menu on screen."""
        f = self.flows.get(fid)
        if not f:
            return
        label, mid, name, kind = esc(kind_label(f["kind"])), f["mid"], f["name"], f["kind"]
        retry = {"inline_keyboard": [[btn("➕ Try again", "N"), btn("📋 Agents", "L")]]}
        result = {}

        def go():
            try:
                result.update(start_session(name, f["folder"], kind) or {})
            except Exception as e:
                result.update(ok=False, error=e.__class__.__name__)
            result["done"] = True

        def failed():
            return result.get("done") and not result.get("ok")

        try:
            log(f"starting {kind} session {name}")
            starter = threading.Thread(target=go, name="new-session-start", daemon=True)
            starter.start()
            pane, end = None, time.time() + NEW_AGENT_WAIT
            while not pane and not failed() and time.time() < end and not self.stop.is_set():
                rows = [a for a in list_panes(proc=True) if a["session"] == name]
                pane = next((r for r in rows if r["agent"]), rows[0] if rows else None)
                if not pane:
                    self.stop.wait(PROMPT_POLL)
            if failed():
                self.render(mid, {"text": f"✗ Couldn't start {label}\n<i>{esc(result.get('error') or 'unknown error')}</i>",
                                  "reply_markup": retry})
                return
            if not pane:
                self.render(mid, {"text": f"⏳ Session <code>{esc(name)}</code> is still starting.\nCheck /agents in a moment.",
                                  "reply_markup": {"inline_keyboard": [[btn("📋 Agents", "L")]]}})
                return
            info = info_of(pane)
            ref = self.register(info)
            note = ("✓ Shell session started" if kind == "shell" else
                    f"⏳ Starting {label}…" + (" Your first prompt goes in once it's ready." if prompt else ""))
            new_mid = self.render(mid, build_card(pane, CARD_LINES, note=note))
            if new_mid:
                remember(new_mid, info)
            log(f"new session {name}: pane {pane['id']} ({ref})")
            if kind == "shell":
                return
            starter.join(timeout=180)
            if failed():
                self.send(f"✗ {label} didn't start\n<i>{esc(name)} · {esc(result.get('error') or 'unknown error')}</i>",
                          {"inline_keyboard": [[btn("📋 Card", f"o:{ref}")]]})
                return
            if not prompt:
                return
            end = time.time() + NEW_PROMPT_WAIT
            while time.time() < end and not self.stop.is_set():
                a = resolve(info)
                if not a:
                    return
                if a["agent"] and a["status"] in ("idle", "done") and not parse_prompt(agent_read(name, info["agent"], 60)):
                    r = agent_prompt(name, info["agent"], prompt)
                    ok = r.get("ok")
                    m = self.send(f"✓ First prompt sent to <b>{esc(a['name'])}</b>\n<i>{esc(name)}</i>" if ok else
                                  f"✗ First prompt failed\n<i>{esc(name)} · {esc(r.get('error'))}</i>",
                                  {"inline_keyboard": [[btn("📋 Card", f"o:{ref}")]]})
                    if m and m.get("message_id"):
                        remember(m["message_id"], info)
                    return
                self.stop.wait(PROMPT_POLL)
            m = self.send(f"✗ First prompt not sent: {label} wasn't ready\n<blockquote>{esc(prompt[:300])}</blockquote>\n"
                          "<i>reply here to send it</i>", {"inline_keyboard": [[btn("📋 Card", f"o:{ref}")]]})
            if m and m.get("message_id"):
                remember(m["message_id"], info)
        except Exception as e:
            log(f"new session failed: {e.__class__.__name__}: {str(e)[:200]}")
            self.render(mid, {"text": f"✗ Couldn't start {label} ({esc(e.__class__.__name__)})", "reply_markup": retry})
        finally:
            with _state_lock:
                self.flows.pop(fid, None)
            self.persist()

    def cb_flow(self, cq, rest, mid):
        fid, _, op = rest.partition(":")
        f = self.flows.get(fid)
        if not f or f.get("started"):
            self.answer(cq, "That menu expired; /new starts again" if not f else "Already starting…")
            return
        f["mid"], f["ts"] = mid, time.time()
        op, _, arg = op.partition(":")
        if op == "x":
            with _state_lock:
                self.flows.pop(fid, None)
            if f.get("ask_mid"):
                self.delete(f["ask_mid"])
            self.answer(cq, "Cancelled")
            self.edit(mid, "✖ Cancelled.")
        elif op == "a" and arg in dict(agent_choices()):
            try:
                folders = agents.recent().get("folders") or []
            except Exception as e:
                log(f"recent folders failed: {e.__class__.__name__}")
                folders = []
            with _state_lock:
                f.update(kind=arg, folders=[p for p in folders if os.path.isdir(p)], page=0)
            self.answer(cq, kind_label(arg))
            self.render(mid, self.flow_view(fid))
        elif op == "pg" and f["kind"]:
            try:
                f["page"] = max(0, int(arg))
            except ValueError:
                pass
            self.render(mid, self.flow_view(fid))
        elif op == "back":
            with _state_lock:
                f.update(kind=None, folder=None, name=None, ask=None)
            self.render(mid, self.flow_view(fid))
        elif op == "path" and f["kind"]:
            self.answer(cq, "Type the path")
            self.flow_ask(fid, "folder")
        elif op == "f" and f["kind"]:
            try:
                folder = f["folders"][int(arg)]
            except (ValueError, IndexError):
                self.answer(cq, "That folder list is out of date")
                return
            if not os.path.isdir(folder):
                self.answer(cq, "That folder doesn't exist any more")
                return
            self.answer(cq, agents.project(folder))
            self.flow_pick_folder(fid, folder)
        elif op == "skip" and f["folder"]:
            self.answer(cq, "Starting…")
            self.flow_launch(fid, None)
        else:
            self.answer(cq, "That button is no longer active")
        self.persist()

    # --- tasks ---
    def add_task(self, text):
        res = hub("add-task", enc(text))
        return f"✓ Added <i>{esc(text)}</i> to Today" if res.get("ok") else \
            f"✗ Couldn't add the task: {esc(res.get('error') or 'empty task')}"

    def tasks_render(self, vid, note=None):
        data = hub("tasks")
        if "tasks" not in data:
            return {"text": f"✗ Couldn't read your tasks: {esc(data.get('error') or 'no answer from hub.py')}",
                    "reply_markup": {"inline_keyboard": [[btn("🔄 Try again", "T")]]}}
        vid = vid or secrets.token_hex(3)
        view = tasks_view(data["tasks"], vid, note)
        with _state_lock:
            self.task_views.pop(vid, None)
            self.task_views[vid] = {"ts": time.time(), "items": view["items"]}
            while len(self.task_views) > TASK_VIEWS_KEEP:
                self.task_views.pop(next(iter(self.task_views)))
        return view

    def cb_tasks(self, cq, rest, mid):
        vid, _, op = rest.partition(":")
        snap = self.task_views.get(vid)
        if not snap:
            self.answer(cq, "That list is old; here's the current one")
            self.render(mid, self.tasks_render(None))
            return
        if op == "r":
            self.answer(cq, "Refreshed")
            self.render(mid, self.tasks_render(vid))
            return
        if op == "add":
            self.answer(cq, "Type the task")
            m = self.send("➕ New task for Today:", {"force_reply": True, "input_field_placeholder": "Task"})
            if m and m.get("message_id"):
                remember(m["message_id"], {"ask": "task"})
            return
        i, _, act = op.partition(":")
        try:
            tid, text, section, done = snap["items"][int(i)]
        except (ValueError, IndexError):
            self.answer(cq, "That button is no longer active")
            return
        if act == "x":
            res = hub("toggle-task", tid, enc(text))
            msg = ("↩ Unticked" if done else "✅ Done") if res.get("ok") else None
        elif act == "m":
            dest = "later" if section == "today" else "today"
            res = hub("move-task", tid, enc(text), dest)
            msg = f"→ Moved to {dest.title()}" if res.get("ok") else None
        else:
            self.answer(cq, "That button is no longer active")
            return
        self.answer(cq, msg or f"✗ {res.get('error') or 'failed'}")
        self.render(mid, self.tasks_render(vid))

    # --- focus timer ---
    def focus_render(self, note=None):
        data = hub("focus-get")
        if "state" not in data:
            return {"text": f"✗ Couldn't read the Focus timer: {esc(data.get('error') or 'no answer from hub.py')}",
                    "reply_markup": {"inline_keyboard": [[btn("🔄 Try again", "F")]]}}
        return focus_view(data, hold=bool(self.cfg.get("hold_during_focus", True)), note=note)

    def cb_focus(self, cq, op, mid):
        if op == "r":
            self.answer(cq, "Refreshed")
            self.render(mid, self.focus_render())
            return
        cur = hub("focus-get")
        st = cur.get("state")
        if not st:
            self.answer(cq, f"✗ {cur.get('error') or 'Focus timer unavailable'}")
            return
        if op == "toggle":
            res = hub("focus-set", enc(json.dumps({"action": "toggle"})))
            msg = ("⏸ Paused" if st.get("running") else
                   "▶ Focus started" if st.get("mode") == "focus" else "▶ Break resumed")
        elif op == "end":
            res = hub("focus-finish", st.get("seg") or "", "force")
            msg = "⏹ Focus ended; break started" if st.get("mode") == "focus" else "⏭ Break skipped"
        elif op == "reset":
            res = hub("focus-set", enc(json.dumps({"action": "reset"})))
            msg = "↺ Reset"
        elif op.startswith("p:"):
            try:
                f, b = (int(x) for x in op[2:].split(":"))
            except ValueError:
                self.answer(cq, "That button is no longer active")
                return
            if (f, b) not in FOCUS_PRESETS:
                self.answer(cq, "That button is no longer active")
                return
            res = hub("focus-set", enc(json.dumps({"action": "preset", "focusMin": f, "breakMin": b})))
            msg = f"{f} / {b} min"
        else:
            self.answer(cq, "That button is no longer active")
            return
        ok = "state" in res
        log(f"focus {op}: {'ok' if ok else res.get('error')}")
        self.answer(cq, msg if ok else f"✗ {res.get('error') or 'failed'}")
        self.render(mid, self.focus_render())

    # --- nightly digest drafts ---
    def check_digest(self, now=None):
        """Send the post drafts of a new digest note once (held while a focus session runs)."""
        now = now or time.time()
        d = digests_dir()
        if not d or not d.is_dir() or not self.cfg.get("chat_id"):
            return
        files = sorted(d.glob("[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9].md"))
        if self.digests is None:                     # first run: what's already there isn't new
            with _state_lock:
                self.digests = [p.stem for p in files][-60:]
            self.persist()
            return
        if focus_hold_active(self.cfg, now):
            return
        oldest = (dt.datetime.fromtimestamp(now).date() - dt.timedelta(days=DIGEST_DAYS)).isoformat()
        for p in files:
            if p.stem < oldest or p.stem in self.digests:
                continue
            try:
                drafts = digest_drafts(p.read_text(errors="ignore"))
            except OSError:
                continue
            if not drafts:                           # no drafts (yet): a re-run of digest.py may add them
                continue
            if all(self.send(m) for m in digest_messages(p.stem, drafts)):
                log(f"sent digest drafts for {p.stem}")
                with _state_lock:
                    self.digests = (self.digests + [p.stem])[-60:]
                self.persist()

    # --- weekly content studio ---
    def studio_command(self):
        if not self.studio_lock.acquire(blocking=False):
            self.send("✍️ Already writing this week's drafts; they'll arrive here when done.")
            return
        self.send("✍️ Writing this week's drafts… (about a minute)")
        threading.Thread(target=self.studio_run, name="studio", daemon=True).start()

    def studio_run(self):
        try:
            res = run_studio()
            if not res.get("ok"):
                log(f"studio failed: {str(res.get('error'))[:200]}")
                self.send(f"✗ Studio didn't finish\n<pre>{esc(str(res.get('error') or 'unknown error')[-300:])}</pre>")
                return
            self.deliver_studio(Path(res["path"]))
        except Exception as e:
            log(f"studio error: {e.__class__.__name__}: {str(e)[:200]}")
            self.send(f"✗ Studio didn't finish ({esc(e.__class__.__name__)})")
        finally:
            self.studio_lock.release()

    def deliver_studio(self, path):
        """Send a week file and remember its mtime (so the automatic check doesn't send it again)."""
        try:
            mtime, text = path.stat().st_mtime, path.read_text(errors="ignore")
        except OSError as e:
            self.send(f"✗ Can't read the week file ({esc(e.__class__.__name__)})")
            return False
        msgs = studio_messages(parse_studio(text))
        ok = all(self.send(m) for m in msgs)
        if ok:
            with _state_lock:
                self.studio = {**(self.studio or {}), path.name: mtime}
                if len(self.studio) > 30:
                    self.studio = dict(sorted(self.studio.items())[-30:])
            self.persist()
            log(f"sent studio {path.name} ({len(msgs)} messages)")
        return ok

    def check_studio(self, now=None):
        """Send a new or re-run week file once it has settled (held while a focus session runs)."""
        now = now or time.time()
        weeks = STUDIO_DIR / "weeks"
        if not weeks.is_dir() or not self.cfg.get("chat_id"):
            return
        files = sorted(weeks.glob("*-W*.md"))
        if self.studio is None:                      # first run: what's already there isn't new
            with _state_lock:
                self.studio = {p.name: p.stat().st_mtime for p in files}
            self.persist()
            return
        if focus_hold_active(self.cfg, now) or not self.studio_lock.acquire(blocking=False):
            return
        try:
            for p in files:
                try:
                    mtime = p.stat().st_mtime
                except OSError:
                    continue
                if self.studio.get(p.name) == mtime or now - mtime < STUDIO_SETTLE or now - mtime > STUDIO_RECENT:
                    continue
                self.deliver_studio(p)
        finally:
            self.studio_lock.release()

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
            if time.time() - self.digest_at >= DIGEST_EVERY:
                self.digest_at = time.time()
                try:
                    self.check_digest()
                except Exception as e:
                    log(f"digest check error: {e.__class__.__name__}: {str(e)[:200]}")
                try:
                    self.check_studio()
                except Exception as e:
                    log(f"studio check error: {e.__class__.__name__}: {str(e)[:200]}")
            self.stop.wait(WATCH_EVERY)

    def limits_loop(self):
        while not self.stop.is_set():
            try:
                if self.cfg.get("chat_id"):
                    self.check_limits()
            except Exception as e:
                log(f"limits error: {e.__class__.__name__}: {str(e)[:200]}")
            self.stop.wait(USAGE_EVERY)

    def profile_once(self):
        try:
            self.setup_profile()
        except Exception as e:
            log(f"profile setup error: {e.__class__.__name__}: {str(e)[:200]}")

    def start(self):
        self.threads = [threading.Thread(target=f, name=f.__name__, daemon=True)
                        for f in (self.poll_loop, self.watch_loop, self.limits_loop)]
        threading.Thread(target=self.profile_once, name="profile", daemon=True).start()
        for t in self.threads:
            t.start()

    def shutdown(self):
        self.stop.set()
        with self.live_lock:
            lives = list(self.live.values())
        for live in lives:
            live["stop"].set()
        for live in lives:
            if live.get("thread"):
                live["thread"].join(timeout=5)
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
