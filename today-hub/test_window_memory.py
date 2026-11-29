#!/usr/bin/python3 -I
"""Tests for window-memory.py's relaunch decisions:  python3 -I test_window_memory.py"""
import importlib.util, os, tempfile, unittest
from pathlib import Path

spec = importlib.util.spec_from_file_location("window_memory", Path(__file__).with_name("window-memory.py"))
wm = importlib.util.module_from_spec(spec)
spec.loader.exec_module(wm)
HOME = str(wm.HOME)


class FakeProc:
    """pid -> (comm, args, children, cwd, on_tty)"""
    def __init__(self, table):
        self.t = table

    def comm(self, pid): return self.t.get(pid, ("",))[0]
    def args(self, pid): return self.t.get(pid, ("", []))[1]
    def children(self, pid): return self.t.get(pid, ("", [], []))[2]
    def cwd(self, pid): return self.t.get(pid, ("", [], [], None))[3]
    def on_tty(self, pid): return self.t.get(pid, ("", [], [], None, True))[4]


class FakeLaunchers:
    def __init__(self, dirs=(), sessions=("default", "alpha", "beta")):
        self.dirs, self.sessions = set(dirs), set(sessions)

    def desktop(self, desktop_id, cls):
        known = {"org.mozilla.firefox": ["firefox"], "obsidian": ["obsidian"]}
        did = desktop_id if desktop_id in known else cls if cls in known else None
        return (did, known[did]) if did else None

    def isdir(self, p): return p in self.dirs
    def xdg_dirs(self): return {"Downloads": HOME + "/Downloads"}
    def herdr(self): return "/h/herdr"
    def herdr_sessions(self): return self.sessions
    def ghostty(self): return "ghostty"


def win(key, cls, caption="", pid=None, desktop=None, **kw):
    return dict(key=key, resourceClass=cls, resourceName=cls.split(".")[-1], desktopFileName=desktop or cls,
                caption=caption, pid=pid, **kw)


CONF = {"enabled": True, "herdr": False, "terminals": True, "deny": set()}   # the defaults
HERDR = dict(CONF, herdr=True)


class ProcessTests(unittest.TestCase):
    def table(self):
        return {
            100: ("ghostty", ["ghostty", "-e", "herdr", "session", "attach", "alpha"], [101], "/", True),
            101: ("herdr", ["herdr", "session", "attach", "alpha"], [102], HOME, True),
            102: ("herdr", ["herdr", "server"], [], HOME, False),            # a server it started: not a client
            200: ("ghostty", ["ghostty"], [201], "/", True),
            201: ("zsh", ["zsh"], [202], HOME + "/projects/x", True),
            202: ("claude", ["claude"], [], HOME, True),
            300: ("ghostty", ["ghostty"], [301], "/", True),
            301: ("zsh", ["-zsh"], [302], HOME + "/notes", True),
            302: ("nvim", ["nvim"], [], HOME + "/notes", True),
            400: ("ghostty", ["ghostty"], [401, 402, 403], "/", True),        # one process, two windows, three tabs
            401: ("zsh", ["zsh"], [], HOME, True),
            402: ("herdr", ["herdr", "--session", "beta"], [], HOME, True),
            403: ("herdr", ["herdr"], [], HOME, True),                       # default session
        }

    def test_surfaces(self):
        p = FakeProc(self.table())
        self.assertEqual(wm.terminal_windows(p, 100, 1), [{"herdr": ["alpha"], "cwd": HOME}])
        self.assertEqual(wm.terminal_windows(p, 200, 1), [{"agent": True, "cwd": HOME + "/projects/x"}])
        self.assertEqual(wm.terminal_windows(p, 300, 1), [{"cwd": HOME + "/notes"}])
        self.assertEqual(wm.terminal_windows(p, 400, 2), [{"herdr": ["beta"], "cwd": HOME}, {"herdr": ["default"], "cwd": HOME}])
        self.assertEqual(wm.terminal_windows(p, 400, 1), [{"herdr": ["beta", "default"], "cwd": HOME}])
        self.assertEqual(wm.terminal_windows(p, 400, 4)[2:], [{"cwd": HOME}, {}])

    def test_herdr_client_needs_a_terminal(self):
        p = FakeProc({1: ("herdr", ["herdr", "session", "attach", "x"], [], HOME, False)})
        self.assertIsNone(wm.herdr_client(p, 1))

    def test_refresh_and_logout_race(self):
        t = self.table()
        p = FakeProc(t)
        windows = [win("a", wm.GHOSTTY, pid=100), win("b", wm.GHOSTTY, pid=300), win("f", "org.mozilla.firefox", pid=5)]
        terms = {"old": {"cwd": "/"}}
        self.assertTrue(wm.refresh_terminals(p, windows, terms, 1000))
        self.assertEqual(terms, {"a": {"herdr": ["alpha"], "cwd": HOME}, "b": {"cwd": HOME + "/notes"}})
        # herdr client gone but the window is still there (logout): keep the session for DOWNGRADE_S
        t[100] = ("ghostty", ["ghostty"], [], "/", True)
        wm.refresh_terminals(p, windows, terms, 1001)
        self.assertEqual(terms["a"]["herdr"], ["alpha"])
        wm.refresh_terminals(p, windows, terms, 1010)
        self.assertEqual(terms["a"]["herdr"], ["alpha"])
        wm.refresh_terminals(p, windows, terms, 1001 + wm.DOWNGRADE_S)
        self.assertEqual(terms["a"], {})                                     # nothing runs in it any more
        # closed windows and dead processes keep what we knew
        t2 = FakeProc({})
        terms = {"a": {"herdr": ["alpha"]}}
        self.assertFalse(wm.refresh_terminals(t2, [win("a", wm.GHOSTTY, pid=100)], terms, 0))
        self.assertFalse(wm.refresh_terminals(p, [win("a", wm.GHOSTTY, pid=100, closed=1)], terms, 0))
        self.assertEqual(terms, {"a": {"herdr": ["alpha"]}})


class PlanTests(unittest.TestCase):
    def test_plan(self):
        lx = FakeLaunchers(dirs={HOME + "/Downloads", HOME + "/projects/dotfiles", HOME + "/notes"})
        windows = [
            win("f1", "org.mozilla.firefox", "GitHub"), win("f2", "org.mozilla.firefox", "YouTube"),
            win("o", "obsidian", "Inbox - vault - Obsidian"),
            win("d1", wm.DOLPHIN, "Downloads — Dolphin"), win("d2", wm.DOLPHIN, "dotfiles — Dolphin"),
            win("d3", wm.DOLPHIN, "Trash — Dolphin"), win("d4", wm.DOLPHIN, "Downloads — Dolphin"),
            win("g1", wm.GHOSTTY, "herdr"), win("g2", wm.GHOSTTY, "herdr again"), win("g3", wm.GHOSTTY, "claude"),
            win("g4", wm.GHOSTTY, "zsh"), win("g5", wm.GHOSTTY, "unknown"), win("g6", wm.GHOSTTY, "gone"),
            win("s", "org.kde.systemsettings", "Settings"), win("k", "org.kde.kwalletd6", "KDE Wallet"),
            win("pk", "org.kde.polkit-kde-authentication-agent-1", "Authenticate"),
            win("h", "Handy", "Handy", desktop="handy"), win("sp", "org.kde.spectacle", "Spectacle"),
            win("x", "some.unknown.App", "?"),
        ]
        terms = {"g1": {"herdr": ["alpha"]}, "g2": {"herdr": ["alpha", "default"]}, "g3": {"agent": True},
                 "g4": {"cwd": HOME + "/notes"}, "g6": {"herdr": ["deleted-session"]}}
        launches, skipped = wm.plan(windows, terms, HERDR, lx)      # opt-in: reattach herdr sessions
        argvs = [a["argv"] for a in launches]
        self.assertEqual(argvs, [
            ["firefox"], ["obsidian"],
            ["dolphin", "--new-window", HOME + "/Downloads"], ["dolphin", "--new-window", HOME + "/projects/dotfiles"],
            ["dolphin"],
            ["ghostty", f"--working-directory={HOME}", "-e", "/h/herdr", "session", "attach", "alpha"],
            ["ghostty", f"--working-directory={HOME}", "-e", "/h/herdr"],
            ["env", "WM_RESTORED=1", "ghostty", f"--working-directory={HOME}"],          # had an agent: plain terminal
            ["env", "WM_RESTORED=1", "ghostty", f"--working-directory={HOME}/notes"],
        ])
        self.assertEqual([a["check_running"] for a in launches], [True, True] + [False] * 7)
        reasons = dict(skipped)
        self.assertEqual(reasons[f"{wm.GHOSTTY} “unknown”"], "no record of what ran in it")
        self.assertEqual(reasons["herdr session deleted-session"], "session no longer exists")
        for label in ("org.kde.systemsettings “Settings”", "org.kde.kwalletd6 “KDE Wallet”",
                      "org.kde.polkit-kde-authentication-agent-1 “Authenticate”", "Handy “Handy”",
                      "org.kde.spectacle “Spectacle”"):
            self.assertEqual(reasons[label], "never relaunched", label)
        self.assertEqual(reasons["some.unknown.App “?”"], "no launcher (.desktop file) found")

    def test_deny_and_switches(self):
        lx = FakeLaunchers()
        windows = [win("f", "org.mozilla.firefox", "x"), win("g1", wm.GHOSTTY, "a"), win("g2", wm.GHOSTTY, "b"),
                   win("g3", wm.GHOSTTY, "c")]
        terms = {"g1": {"herdr": ["alpha"]}, "g2": {"herdr": ["beta"]}, "g3": {"cwd": HOME}}
        conf = dict(CONF, deny={"org.mozilla.firefox", "beta"})
        launches, skipped = wm.plan(windows, terms, dict(HERDR, deny=conf["deny"]), lx)
        self.assertEqual([a["app"] for a in launches], ["ghostty + herdr session alpha", "ghostty in ~"])
        self.assertIn(("herdr session beta", "deny list"), skipped)
        launches, _ = wm.plan(windows, terms, dict(CONF, herdr=False, terminals=False), lx)
        self.assertEqual([a["app"] for a in launches], ["org.mozilla.firefox"])

    def test_old_snapshot_keys(self):
        launches, _ = wm.plan([{"key": "f", "cls": "obsidian", "name": "obsidian", "caption": ""}], {}, CONF, FakeLaunchers())
        self.assertEqual(launches[0]["argv"], ["obsidian"])

    def test_dolphin_titles(self):
        lx = FakeLaunchers(dirs={HOME, HOME + "/Downloads", "/etc"})
        self.assertEqual(wm.folder_from_caption("Downloads — Dolphin", lx), HOME + "/Downloads")
        self.assertEqual(wm.folder_from_caption(os.path.basename(HOME) + " — Dolphin", lx), HOME)
        self.assertEqual(wm.folder_from_caption("/etc — Dolphin", lx), "/etc")
        self.assertIsNone(wm.folder_from_caption("Recent Files — Dolphin", lx))
        self.assertIsNone(wm.folder_from_caption("Downloads", lx))


class DefaultTerminalTests(unittest.TestCase):
    def test_every_terminal_reopens_plain_in_its_folder(self):
        lx = FakeLaunchers(dirs={HOME + "/projects/x", HOME + "/notes"})
        windows = [win("g1", wm.GHOSTTY, "herdr"), win("g2", wm.GHOSTTY, "claude"), win("g3", wm.GHOSTTY, "zsh"),
                   win("g4", wm.GHOSTTY, "gone folder")]
        terms = {"g1": {"herdr": ["alpha"], "cwd": HOME + "/notes"}, "g2": {"agent": True, "cwd": HOME + "/projects/x"},
                 "g3": {"cwd": HOME}, "g4": {"cwd": HOME + "/deleted"}}
        launches, skipped = wm.plan(windows, terms, CONF, lx)
        self.assertEqual([a["argv"] for a in launches], [
            ["env", "WM_RESTORED=1", "ghostty", f"--working-directory={HOME}/notes"],
            ["env", "WM_RESTORED=1", "ghostty", f"--working-directory={HOME}/projects/x"],
            ["env", "WM_RESTORED=1", "ghostty", f"--working-directory={HOME}"],
            ["env", "WM_RESTORED=1", "ghostty", f"--working-directory={HOME}"],      # folder gone: home
        ])
        self.assertFalse(any("herdr" in " ".join(a["argv"]) or "claude" in " ".join(a["argv"]) for a in launches))


class ConfTests(unittest.TestCase):
    def test_conf(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "relaunch.conf"
            self.assertEqual(wm.read_conf(p), CONF)                       # missing file: on
            p.write_text("[relaunch]\nenabled = no\ndeny = Obsidian, org.kde.dolphin\n  test\n")
            c = wm.read_conf(p)
            self.assertFalse(c["enabled"])
            self.assertEqual(c["deny"], {"obsidian", "org.kde.dolphin", "test"})
            p.write_text(wm.DEFAULT_CONF)
            self.assertEqual(wm.read_conf(p), CONF)

    def test_exec_line(self):
        self.assertEqual(wm.exec_argv("firefox --new-window %u"), ["firefox", "--new-window"])
        self.assertEqual(wm.exec_argv('env FOO=1 "/opt/My App/app" %F --x=100%%'), ["env", "FOO=1", "/opt/My App/app", "--x=100%"])


if __name__ == "__main__":
    unittest.main()
