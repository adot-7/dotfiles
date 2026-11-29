#!/usr/bin/python3 -I
"""Window memory service: stores the window-memory KWin script's layout and relaunches apps at login.

KWin scripts can't write files or start programs, so the script (~/.local/share/kwin/scripts/window-memory)
sends its snapshot here over the session bus as one JSON string, asks for it back when KWin starts, and
about 20 s after a login hands back the saved windows that haven't reappeared, so their apps get started
again (Plasma's session restore on Wayland only relaunches apps that support it). Matching and placing
windows stays in the script: relaunched windows arrive inside its restore window and land where they were.

  org.adot.WindowMemory  /org/adot/WindowMemory  org.adot.WindowMemory
    Save(s json)     -> b   store the snapshot (written only when it changed)
    Load()           -> s   the last snapshot, or "" if there is none
    Relaunch(s json) -> s   start the apps of these missing windows (once per login); returns a summary

What gets relaunched:
  - Ghostty: one window per herdr session that had a client attached in it (`herdr session attach NAME`,
    herdr resumes its agents itself); plain Ghostty windows reopen in the folder their shell was in;
    windows running claude/codex outside herdr are left alone. Which window ran what is read from /proc
    while the windows are open (terminals.json).
  - Dolphin: the folder named in the title, if it exists (~/X, ~/projects/X, XDG folders), else plain dolphin.
  - Other apps: once each, from their .desktop file, unless the app is already running.
  - Never: Plasma/KDE system windows, Handy, Spectacle, and anything in the deny list.
Settings: ~/.config/window-memory/relaunch.conf ([relaunch] enabled, herdr, terminals, deny).

  window-memory.py           run the D-Bus service (systemd: window-memory.service)
  window-memory.py plan      print what a login right now would relaunch (starts nothing)

State (holds window titles, so private, mode 600): ~/.local/state/window-memory/
"""
import configparser, json, os, re, shlex, shutil, subprocess, sys, time
from pathlib import Path

NAME, PATH, IFACE = "org.adot.WindowMemory", "/org/adot/WindowMemory", "org.adot.WindowMemory"
HOME = Path.home()
STATE = Path(os.environ.get("XDG_STATE_HOME") or HOME / ".local/state") / "window-memory"
FILE = STATE / "windows.json"          # the KWin script's snapshot, verbatim
TERMS = STATE / "terminals.json"       # window key -> what ran in that terminal window
DONE = STATE / "relaunched"            # login id of the last relaunch (once per login)
CONF = Path(os.environ.get("XDG_CONFIG_HOME") or HOME / ".config") / "window-memory" / "relaunch.conf"
MAX_BYTES = 1 << 20                    # a snapshot is a few KB; refuse anything absurd
REFRESH_S = 60                         # re-read terminal processes this often
DOWNGRADE_S = 20                       # a herdr window must look plain this long before we believe it

GHOSTTY, DOLPHIN = "com.mitchellh.ghostty", "org.kde.dolphin"
TERMINAL_COMMS = {GHOSTTY: "ghostty"}
AGENT_COMMS = {"claude", "codex", "opencode", "gemini", "aider", "goose", "amp", "cursor-agent", "crush"}
NEVER = {   # lower-case window classes, resource names or desktop file names
    "plasmashell", "org.kde.plasmashell", "krunner", "org.kde.krunner", "systemsettings", "org.kde.systemsettings",
    "kwalletd5", "kwalletd6", "org.kde.kwalletd5", "org.kde.kwalletd6", "ksecretd", "org.kde.ksecretd",
    "polkit-kde-authentication-agent-1", "org.kde.polkit-kde-authentication-agent-1", "handy", "com.pais.handy",
    "spectacle", "org.kde.spectacle", "xwaylandvideobridge", "org.kde.xwaylandvideobridge", "kded6",
    "org.kde.kded6", "ksmserver", "ksmserver-logout-greeter", "org.kde.ksmserver-logout-greeter", "ksplashqml",
    "org.kde.plasma.emojier", "kdialog", "org.kde.kdialog", "drkonqi", "org.kde.drkonqi", "kscreen_osd_service",
    "xdg-desktop-portal-kde", "org.freedesktop.impl.portal.desktop.kde", "kwin_wayland", "org.kde.kwin",
}
NEVER_PARTS = ("polkit", "kwalletd", "ksecretd", "xdg-desktop-portal", "logout-greeter", "drkonqi")
DEFAULT_CONF = """\
# Window memory: relaunch at login (read by ~/.local/share/today-hub/window-memory.py)
# About 20 s after you log in, apps whose saved windows haven't come back are started again, and their
# windows go back to their saved desktop and screen. Plasma's own session restore and autostart run first.
# Preview what would start:  python3 ~/.local/share/today-hub/window-memory.py plan
[relaunch]
# false turns relaunching off (putting windows back on their desktop and screen keeps working)
enabled = true
# true: windows that had a herdr session reattach it (herdr session attach NAME, which also resumes its agents).
# false (default): they reopen as a plain terminal in their folder, like every other terminal
herdr = false
# reopen Ghostty windows in the folder their shell was in. Nothing that ran in them is restarted; the shell
# shows the last commands you ran in that folder (Ctrl+R for the rest)
terminals = true
# never relaunch these: desktop file names, window classes or herdr session names, separated by commas
# deny = org.kde.dolphin, obsidian, test
deny =
"""


# ---- settings -----------------------------------------------------------------------------------
def read_conf(path=CONF):
    c = configparser.ConfigParser(interpolation=None)
    c.read_string(DEFAULT_CONF)
    try:
        c.read(path)
    except configparser.Error as e:
        print(f"relaunch.conf: {e}; using defaults", flush=True)
    s = c["relaunch"]

    def flag(k):
        try:
            return s.getboolean(k)
        except ValueError:
            return True
    return {"enabled": flag("enabled"), "herdr": flag("herdr"), "terminals": flag("terminals"),
            "deny": {d.strip().lower() for d in re.split(r"[,\s]+", s.get("deny", "")) if d.strip()}}


# ---- processes ----------------------------------------------------------------------------------
class Proc:
    """/proc access (replaced by a fake in the tests)."""
    def __init__(self, root="/proc"):
        self.root = Path(root)

    def _read(self, pid, name):
        try:
            return (self.root / str(pid) / name).read_bytes()
        except OSError:
            return b""

    def comm(self, pid):
        return self._read(pid, "comm").decode(errors="ignore").strip()

    def args(self, pid):
        return [a.decode(errors="ignore") for a in self._read(pid, "cmdline").split(b"\0") if a]

    def children(self, pid):
        out = []
        try:
            for t in (self.root / str(pid) / "task").iterdir():
                out += [int(c) for c in (t / "children").read_text().split()]
        except OSError:
            pass
        return out

    def cwd(self, pid):
        try:
            return os.readlink(self.root / str(pid) / "cwd")
        except OSError:
            return None

    def on_tty(self, pid):
        try:
            return os.readlink(self.root / str(pid) / "fd/0").startswith("/dev/pts/")
        except OSError:
            return False

    def pids(self):
        return [int(p.name) for p in self.root.iterdir() if p.name.isdigit()]

    def exe(self, pid):
        try:
            return os.readlink(self.root / str(pid) / "exe")
        except OSError:
            return ""


def herdr_client(proc, pid):
    """Session name if pid is an interactive herdr client (same rule as the Agents widget), else None."""
    if proc.comm(pid) != "herdr":
        return None
    args = proc.args(pid)
    if "server" in args or not proc.on_tty(pid):
        return None
    name = "default"
    if "attach" in args and args.index("attach") + 1 < len(args):
        name = args[args.index("attach") + 1]
    for flag in ("--session", "-s"):
        if flag in args and args.index(flag) + 1 < len(args):
            name = args[args.index(flag) + 1]
    return name


def surface(proc, pid):
    """What runs under one terminal child (a tab or window): {"herdr": name} | {"agent": True} | {"cwd": dir}."""
    herdr, agent, stack, seen = [], False, [pid], 0
    while stack and seen < 200:
        p = stack.pop()
        seen += 1
        name = herdr_client(proc, p)
        if name:
            herdr.append(name)
            continue                         # its children are herdr's own business
        if proc.comm(p) in AGENT_COMMS or os.path.basename((proc.args(p) or [""])[0]) in AGENT_COMMS:
            agent = True
        stack += proc.children(p)
    cwd = proc.cwd(pid)                       # the shell's folder: where the terminal reopens
    if herdr:
        return {"herdr": herdr[0], "cwd": cwd}
    if agent:
        return {"agent": True, "cwd": cwd}
    return {"cwd": cwd}


def terminal_windows(proc, pid, nwin):
    """Split what runs in terminal process pid over its nwin windows (in snapshot order).
    Usually one process = one window; with a shared process the herdr sessions come first, and extra
    surfaces (tabs) only add herdr sessions to the last window."""
    surfaces = [surface(proc, c) for c in proc.children(pid)]
    surfaces.sort(key=lambda s: 0 if "herdr" in s else 1 if "cwd" in s else 2)
    out = []
    for i in range(nwin):
        if i >= len(surfaces):
            out.append({})
            continue
        s = surfaces[i]
        info = {"herdr": [s["herdr"]], "cwd": s.get("cwd")} if "herdr" in s else dict(s)
        if i == nwin - 1:
            extra = [x["herdr"] for x in surfaces[i + 1:] if "herdr" in x]
            if extra:
                info = {"herdr": info.get("herdr", []) + extra, "cwd": info.get("cwd")}
        out.append(info)
    return out


def refresh_terminals(proc, windows, terms, now):
    """Update terms (key -> info) from live processes. Returns True if anything changed."""
    changed = False
    groups = {}
    for w in windows:
        cls = w.get("resourceClass") or w.get("cls")
        if cls in TERMINAL_COMMS and w.get("pid") and not w.get("closed"):
            groups.setdefault((w["pid"], TERMINAL_COMMS[cls]), []).append(w)
    for (pid, comm), ws in groups.items():
        if proc.comm(pid) != comm:
            continue                         # gone (or the pid was reused): keep what we knew
        for w, info in zip(ws, terminal_windows(proc, pid, len(ws))):
            old = terms.get(w["key"])
            if old and old.get("herdr") and not info.get("herdr"):
                # at logout the herdr client can die a moment before its window closes; don't forget the session
                since = old.get("plain_since")
                if since is None:
                    old["plain_since"] = now
                    changed = True
                if since is None or now - since < DOWNGRADE_S:
                    continue
            if old != info:
                terms[w["key"]] = info
                changed = True
    keys = {w.get("key") for w in windows}
    for k in [k for k in terms if k not in keys]:
        del terms[k]
        changed = True
    return changed


# ---- launchers ----------------------------------------------------------------------------------
def app_dirs():
    data_home = Path(os.environ.get("XDG_DATA_HOME") or HOME / ".local/share")
    dirs = [data_home] + [Path(d) for d in (os.environ.get("XDG_DATA_DIRS") or "/usr/local/share:/usr/share").split(":") if d]
    dirs += [data_home / "flatpak/exports/share", Path("/var/lib/flatpak/exports/share")]
    seen, out = set(), []
    for d in dirs:
        a = d / "applications"
        if a not in seen and a.is_dir():
            seen.add(a)
            out.append(a)
    return out


def desktop_entry(path):
    c = configparser.ConfigParser(interpolation=None, strict=False)
    try:
        c.read(path, encoding="utf-8")
        e = c["Desktop Entry"]
    except (configparser.Error, KeyError, UnicodeDecodeError):
        return None
    if e.get("Hidden", "").lower() == "true" or e.get("Type", "Application") != "Application" or not e.get("Exec"):
        return None
    return e


def exec_argv(exec_line):
    """Exec= line -> argv, without field codes (%u %F ...)."""
    try:
        parts = shlex.split(exec_line)
    except ValueError:
        return None
    argv = []
    for p in parts:
        if re.fullmatch(r"%[fFuUdDnNickvm]", p):
            continue
        argv.append(p.replace("%%", "%"))
    return argv or None


class Launchers:
    """Finds .desktop launchers, folders and running apps (replaced by a fake in the tests)."""
    def __init__(self, proc=None):
        self.proc = proc or Proc()
        self._index = None

    def desktop(self, desktop_id, cls):
        """-> (desktop id, argv) for a window's app, or None."""
        names = [n for n in (desktop_id, cls, (cls or "").lower()) if n]
        for d in app_dirs():
            for n in names:
                p = d / (n if n.endswith(".desktop") else n + ".desktop")
                if p.is_file():
                    e = desktop_entry(p)
                    argv = e and exec_argv(e["Exec"])
                    if argv:
                        return p.stem, argv
        if self._index is None:                       # fall back to StartupWMClass
            self._index = {}
            for d in app_dirs():
                for p in d.glob("*.desktop"):
                    e = desktop_entry(p)
                    if e and e.get("StartupWMClass"):
                        self._index.setdefault(e["StartupWMClass"].lower(), p)
        p = self._index.get((cls or "").lower())
        e = p and desktop_entry(p)
        argv = e and exec_argv(e["Exec"])
        return (p.stem, argv) if argv else None

    def isdir(self, path):
        return os.path.isdir(path)

    def xdg_dirs(self):
        out = {}
        try:
            for line in (HOME / ".config/user-dirs.dirs").read_text().splitlines():
                m = re.match(r'XDG_\w+_DIR="(.*)"', line)
                if m:
                    p = m.group(1).replace("$HOME", str(HOME))
                    out[os.path.basename(p.rstrip("/"))] = p
        except OSError:
            pass
        return out

    def herdr(self):
        return shutil.which("herdr", path=os.environ.get("PATH", "") + f":{HOME}/.local/bin")

    def herdr_sessions(self):
        h = self.herdr()
        if not h:
            return None
        try:
            r = subprocess.run([h, "session", "list", "--json"], capture_output=True, text=True, timeout=5)
            return {s["name"] for s in json.loads(r.stdout)["sessions"]}
        except Exception:
            return None

    def ghostty(self):
        return shutil.which("ghostty") or "ghostty"

    def running(self, argv, names=()):
        """Is this app already running for us? By its launcher's program, or by names (e.g. the window's
        resource name: an AppImage's process isn't called like the AppImage file)."""
        prog = next((a for a in argv if a != "env" and "=" not in a), "")
        if os.path.basename(prog) == "flatpak":
            app = next((a for a in argv[argv.index(prog) + 1:] if a != "run" and not a.startswith("-")), None)
            try:
                out = subprocess.run(["flatpak", "ps", "--columns=application"], capture_output=True, text=True, timeout=5).stdout
            except (OSError, subprocess.SubprocessError):
                return False
            return bool(app) and app in out.split()
        name = os.path.basename(prog)
        if not name:
            return False
        real = os.path.basename(os.path.realpath(shutil.which(prog) or prog))
        want = {n[:15] for n in (name, real, *names) if n}
        uid = os.getuid()
        for p in self.proc.pids():
            try:
                if os.stat(f"/proc/{p}").st_uid != uid:
                    continue
            except OSError:
                continue
            c = self.proc.comm(p)
            if c and c in want:
                return True
            if os.path.basename(self.proc.exe(p)) in (name, real, *names):
                return True
        return False


def folder_from_caption(caption, lx):
    """Dolphin's title "Downloads — Dolphin" -> an existing folder, or None."""
    if not caption:
        return None
    title = re.split(r"\s+[—–-]\s+Dolphin\s*$", caption)[0].strip()
    if not title or title == caption.strip():
        return None
    if title.startswith("~"):
        title = str(HOME) + title[1:]
    cands = [title] if title.startswith("/") else []
    if not cands:
        if title in (HOME.name, "Home"):
            cands.append(str(HOME))
        if title in lx.xdg_dirs():
            cands.append(lx.xdg_dirs()[title])
        cands += [str(HOME / title), str(HOME / "projects" / title)]
    return next((c for c in cands if lx.isdir(c)), None)


def short(text, n=40):
    text = (text or "").replace("\n", " ")
    return text if len(text) <= n else text[:n - 1] + "…"


def plan(windows, terms, conf, lx):
    """-> (launches, skipped). launches: [{"app", "argv", "why", "check_running"}]; skipped: [(label, reason)]."""
    launches, skipped, seen = [], [], set()
    sessions = None
    for e in windows:
        cls = e.get("resourceClass") or e.get("cls") or ""
        ids = {x.lower() for x in (cls, e.get("resourceName") or e.get("name"), e.get("desktopFileName")) if x}
        label = f"{cls} “{short(e.get('caption'))}”"
        if ids & NEVER or any(part in i for i in ids for part in NEVER_PARTS):
            skipped.append((label, "never relaunched"))
            continue
        if ids & conf["deny"]:
            skipped.append((label, "deny list"))
            continue
        if cls == GHOSTTY:
            info = terms.get(e.get("key"))
            if info is None:
                skipped.append((label, "no record of what ran in it"))
            elif info.get("herdr") and conf["herdr"]:
                h = lx.herdr()
                if sessions is None:
                    sessions = lx.herdr_sessions() or set()
                for name in info["herdr"]:
                    if ("herdr", name) in seen:
                        continue
                    seen.add(("herdr", name))
                    if name.lower() in conf["deny"]:
                        skipped.append((f"herdr session {name}", "deny list"))
                    elif not h or (sessions and name not in sessions):
                        skipped.append((f"herdr session {name}", "session no longer exists"))
                    else:
                        cmd = [h] if name == "default" else [h, "session", "attach", name]
                        launches.append({"app": f"ghostty + herdr session {name}", "check_running": False,
                                         "argv": [lx.ghostty(), f"--working-directory={HOME}", "-e", *cmd]})
            elif "cwd" in info or info.get("herdr") or info.get("agent"):
                # just the terminal, in its folder: nothing that ran in it (herdr, agents) is restarted.
                # WM_RESTORED makes the shell show the last commands run in that folder (atuin).
                if not conf["terminals"]:
                    skipped.append((label, "terminals = false"))
                    continue
                cwd = info.get("cwd") if info.get("cwd") and lx.isdir(info["cwd"]) else str(HOME)
                was = " (had herdr)" if info.get("herdr") else " (had an agent)" if info.get("agent") else ""
                launches.append({"app": f"ghostty in {cwd.replace(str(HOME), '~', 1)}{was}", "check_running": False,
                                 "argv": ["env", "WM_RESTORED=1", lx.ghostty(), f"--working-directory={cwd}"]})
            else:
                skipped.append((label, "nothing known ran in it"))
        elif cls == DOLPHIN:
            folder = folder_from_caption(e.get("caption"), lx)
            if ("dolphin", folder) in seen:
                continue
            seen.add(("dolphin", folder))
            launches.append({"app": f"dolphin {folder.replace(str(HOME), '~', 1)}" if folder else "dolphin",
                             "argv": ["dolphin", "--new-window", folder] if folder else ["dolphin"], "check_running": False})
        else:
            d = lx.desktop(e.get("desktopFileName"), cls)
            if not d:
                skipped.append((label, "no launcher (.desktop file) found"))
                continue
            did, argv = d
            if did.lower() in conf["deny"] or did.lower() in NEVER:
                skipped.append((label, "deny list" if did.lower() in conf["deny"] else "never relaunched"))
                continue
            if ("app", did) in seen:
                continue                     # one launch per app; it reopens its own windows
            seen.add(("app", did))
            launches.append({"app": did, "argv": argv, "check_running": True,
                             "names": sorted({x for x in (e.get("resourceName") or e.get("name"), cls.split(".")[-1].lower()) if x})})
    return launches, skipped


# ---- the service --------------------------------------------------------------------------------
def write_private(path, text):
    STATE.mkdir(parents=True, exist_ok=True, mode=0o700)
    tmp = path.with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(text)
    os.replace(tmp, path)


def load_json(path, default):
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return default


def login_id():
    """Boot id + start time of our systemd --user manager: new for every login (lingering is off)."""
    try:
        boot = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
        start = Path(f"/proc/{os.getppid()}/stat").read_text().rsplit(")", 1)[1].split()[19]
        return f"{boot}:{start}"
    except (OSError, IndexError):
        return None


def session_env(bus):
    """The user manager's current environment (WAYLAND_DISPLAY etc. may arrive after this service started)."""
    env = dict(os.environ)
    try:
        import dbus
        mgr = bus.get_object("org.freedesktop.systemd1", "/org/freedesktop/systemd1")
        for kv in mgr.Get("org.freedesktop.systemd1.Manager", "Environment", dbus_interface="org.freedesktop.DBus.Properties"):
            k, _, v = str(kv).partition("=")
            env[k] = v
    except Exception as e:
        print(f"couldn't read the session environment: {e}", flush=True)
    return env


def launch(argv, env):
    # own scope in app.slice, so a Plasma restart can't take the app down; setsid -f so we never wait on it
    subprocess.run(["setsid", "-f", "systemd-run", "--user", "--scope", "--collect", "--slice=app.slice", "-q", "--", *argv],
                   cwd=HOME, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def serve():
    import ctypes, signal
    import dbus, dbus.service
    from dbus.mainloop.glib import DBusGMainLoop

    class Store(dbus.service.Object):
        def __init__(self, bus):
            super().__init__(bus, PATH)
            self.bus = bus
            try:
                self.text = FILE.read_text()
            except OSError:
                self.text = ""
            self.windows = self._windows(self.text)
            self.terms = load_json(TERMS, {})
            self.proc = Proc()
            self.relaunched = set()

        @staticmethod
        def _windows(text):
            try:
                return json.loads(text).get("windows", []) if text else []
            except (ValueError, AttributeError):
                return []

        def refresh(self):
            try:
                if refresh_terminals(self.proc, self.windows, self.terms, time.time()):
                    write_private(TERMS, json.dumps(self.terms))
            except Exception as e:
                print(f"terminal refresh failed: {e}", flush=True)
            return True

        @dbus.service.method(IFACE, in_signature="s", out_signature="b")
        def Save(self, text):
            text = str(text)
            if text == self.text:
                return True
            if len(text) > MAX_BYTES:
                return False
            try:
                data = json.loads(text)
                if not isinstance(data, dict) or not isinstance(data.get("windows"), list):
                    return False
            except ValueError:
                return False
            write_private(FILE, text)
            self.text, self.windows = text, data["windows"]
            self.refresh()
            return True

        @dbus.service.method(IFACE, in_signature="", out_signature="s")
        def Load(self):
            return self.text

        @dbus.service.method(IFACE, in_signature="s", out_signature="s")
        def Relaunch(self, text):
            conf = read_conf()
            if not conf["enabled"]:
                return "off (relaunch.conf)"
            try:
                req = json.loads(str(text))
                windows, phase = req.get("windows", []), str(req.get("phase", "all"))
            except (ValueError, AttributeError):
                return "bad request"
            # once per login and phase ("early": terminals + Dolphin, "late": the rest; "all" = older scripts)
            lid = login_id()
            done = DONE.read_text().split() if DONE.exists() else []
            stamp = f"{lid}:{phase}"
            if phase in self.relaunched or (lid and (stamp in done or f"{lid}:all" in done or lid in done)):
                return "already done for this login"
            self.relaunched.add(phase)
            if lid:
                write_private(DONE, " ".join([d for d in done if d.startswith(lid + ":")] + [stamp]))
            lx = Launchers(self.proc)
            launches, skipped = plan(windows, self.terms, conf, lx)
            env, started = session_env(self.bus), []
            for a in launches:
                if a["check_running"] and lx.running(a["argv"], a.get("names", ())):
                    skipped.append((a["app"], "already running"))
                    continue
                try:
                    launch(a["argv"], env)
                    started.append(a["app"])
                except OSError as e:
                    skipped.append((a["app"], f"failed: {e}"))
            for app in started:
                print(f"relaunched {app}", flush=True)
            for label, why in skipped:
                print(f"not relaunched: {label}: {why}", flush=True)
            return f"started {len(started)} ({', '.join(started) or 'nothing'}), skipped {len(skipped)}"

    if not CONF.exists():
        try:
            CONF.parent.mkdir(parents=True, exist_ok=True)
            CONF.write_text(DEFAULT_CONF)
        except OSError:
            pass
    DBusGMainLoop(set_as_default=True)
    bus = dbus.SessionBus()
    name = dbus.service.BusName(NAME, bus, do_not_queue=True)   # noqa: F841 (keeps the name)
    store = Store(bus)
    # Run GLib's main loop straight from libglib (already loaded by dbus-python): importing gi for it
    # would cost ~11 MB. Writes are atomic, so SIGTERM/SIGINT can simply end the process.
    signal.signal(signal.SIGINT, signal.SIG_DFL)
    glib = ctypes.CDLL("libglib-2.0.so.0")
    tick = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_void_p)(lambda _: int(store.refresh()))
    glib.g_timeout_add_seconds.argtypes = [ctypes.c_uint, ctypes.c_void_p, ctypes.c_void_p]
    glib.g_timeout_add_seconds(REFRESH_S, ctypes.cast(tick, ctypes.c_void_p), None)
    glib.g_main_loop_new.restype = ctypes.c_void_p
    glib.g_main_loop_run.argtypes = [ctypes.c_void_p]
    glib.g_main_loop_run(glib.g_main_loop_new(None, False))


def cli_plan():
    """What a login right now would relaunch: every saved window counts as missing; nothing is started."""
    snap = load_json(FILE, {})
    windows = snap.get("windows", []) if isinstance(snap, dict) else []
    terms = load_json(TERMS, {})
    refresh_terminals(Proc(), windows, terms, time.time())          # live view, not written
    conf = read_conf()
    lx = Launchers()
    launches, skipped = plan(windows, terms, conf, lx)
    print(f"Relaunch at login: {'on' if conf['enabled'] else 'OFF'} ({CONF})")
    print(f"Saved windows: {len(windows)}\n\nWould start:")
    for a in launches:
        note = "  (skipped at login if it's already running, e.g. restored by Plasma)" if a["check_running"] else ""
        print(f"  {a['app']}: {shlex.join(a['argv'])}{note}")
    if not launches:
        print("  nothing")
    print("\nWould not start:")
    for label, why in skipped:
        print(f"  {label}: {why}")
    if not skipped:
        print("  -")


if __name__ == "__main__":
    if sys.argv[1:2] in (["plan"], ["--dry-run"]):
        cli_plan()
    else:
        serve()
