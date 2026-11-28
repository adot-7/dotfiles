#!/usr/bin/env python3
"""Offline tests for phone.py: a fake Telegram Bot API on 127.0.0.1, herdr prompt/send-keys mocked.

  ~/.local/share/today-hub/.venv/bin/python ~/.local/share/today-hub/test_phone.py -v

Nothing here talks to api.telegram.org or sends input to a real agent: phone.herdr_control is replaced, and
subprocess.run refuses any herdr "prompt"/"send-keys" call. The only real herdr use is read-only (smoke test).
"""
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import agents  # noqa: E402
import phone  # noqa: E402

TOKEN = "123456:TEST-token-not-real"
PAIR = "abcd2345"
ME = 111
STRANGER = 222

_real_run = subprocess.run
_real = {n: getattr(phone, n) for n in ("list_agents", "agent_read", "agent_info", "herdr_control", "save_note")}


def guarded_run(args, *a, **kw):
    """Belt and braces: no test may send keys or prompts to a real herdr agent."""
    argv = [str(x) for x in (args if isinstance(args, (list, tuple)) else [args])]
    if any(x.endswith("herdr") for x in argv[:1]) and ("prompt" in argv or "send-keys" in argv):
        raise AssertionError(f"test tried to run a real herdr input command: {argv[:6]}")
    return _real_run(args, *a, **kw)


# ---------- fake Telegram Bot API ----------
class FakeTelegram:
    def __init__(self):
        self.calls, self.updates, self.files = [], [], {}
        self.next_id, self.next_update = 1000, 1
        self.cond = threading.Condition()
        fake = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _json(self, obj, code=200):
                body = json.dumps(obj).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                prefix = f"/file/bot{TOKEN}/"
                path = urllib.parse.unquote(self.path[len(prefix):]) if self.path.startswith(prefix) else None
                if path not in fake.files:
                    return self._json({"ok": False, "error_code": 404, "description": "Not Found"}, 404)
                data = fake.files[path]
                self.send_response(200)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_POST(self):
                prefix = f"/bot{TOKEN}/"
                if not self.path.startswith(prefix):
                    return self._json({"ok": False, "error_code": 401, "description": "Unauthorized"}, 401)
                method = self.path[len(prefix):]
                params = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
                self._json({"ok": True, "result": fake.handle(method, params)})

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def handle(self, method, p):
        if method == "getUpdates":
            off, deadline = p.get("offset") or 0, time.time() + min(p.get("timeout", 0), 2)
            with self.cond:
                while time.time() < deadline:
                    ready = [u for u in self.updates if u["update_id"] >= off]
                    if ready:
                        return ready
                    self.cond.wait(0.05)
                return []
        with self.cond:
            self.calls.append((method, p))
            self.cond.notify_all()
        if method == "sendMessage":
            self.next_id += 1
            return {"message_id": self.next_id, "chat": {"id": p["chat_id"], "type": "private"}, "text": p["text"]}
        if method == "getFile":
            return {"file_id": p["file_id"], "file_path": f"voice/{p['file_id']}.oga"}
        return True

    def push(self, upd):
        with self.cond:
            upd["update_id"] = self.next_update
            self.next_update += 1
            self.updates.append(upd)
            self.cond.notify_all()

    def sent(self):
        return [p for m, p in self.calls if m == "sendMessage"]

    def wait_for(self, pred, timeout=5):
        end = time.time() + timeout
        with self.cond:
            while time.time() < end:
                if pred():
                    return True
                self.cond.wait(0.05)
        return pred()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


def text_msg(text, chat=ME, reply_to=None, mid=1):
    m = {"message_id": mid, "chat": {"id": chat, "type": "private"}, "from": {"id": chat}, "text": text}
    if reply_to:
        m["reply_to_message"] = {"message_id": reply_to, "chat": {"id": chat}}
    return {"message": m}


def button(data, message_id, chat=ME):
    return {"callback_query": {"id": "cb1", "data": data, "from": {"id": chat},
                               "message": {"message_id": message_id, "chat": {"id": chat}}}}


TERMINAL = ("\x1b[1;33m  Allow edit to src/app.py?\x1b[0m\n\n  ┃ \x1b[32m1. Yes\x1b[0m\n  ┃ 2. No\n"
            "  ╹▀▀▀▀▀▀▀▀\n" + "".join(f"  line {i}\n" for i in range(40)) + "  Esc to cancel\n")


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="phone-test-"))
        self.fake = FakeTelegram()
        self.patches = [
            mock.patch.object(phone, "CONFIG_PATH", self.tmp / "phone.json"),
            mock.patch.object(phone, "STATE_DIR", self.tmp / "state"),
            mock.patch.object(phone, "MAP_PATH", self.tmp / "state/phone-map.json"),
            mock.patch.object(phone, "STATE_PATH", self.tmp / "state/phone-state.json"),
            mock.patch.object(phone, "FOCUS_PATH", self.tmp / "state/focus.json"),
            mock.patch.object(subprocess, "run", guarded_run),
        ]
        for p in self.patches:
            p.start()
        # herdr mocks
        self.prompts, self.notes, self.reads = [], [], []
        self.agent_list = [
            {"session": "demo", "id": "w1:p1", "terminal": "term_a", "name": "opencode", "status": "working", "project": "demo", "title": ""},
            {"session": "occam", "id": "w2:p3", "terminal": "term_b", "name": "claude", "status": "working", "project": "occam-api", "title": ""},
        ]
        phone.herdr_control = lambda session, sub, agent, *args: (self.prompts.append((session, sub, agent, *args)) or {"ok": True})
        phone.list_agents = lambda: [dict(a) for a in self.agent_list]
        phone.agent_info = lambda s, a: next(({"terminal_id": x["terminal"]} for x in self.agent_list
                                              if (x["session"], x["id"]) == (s, a)), None)
        phone.agent_read = lambda s, a, lines=120: (self.reads.append((s, a, lines)) or TERMINAL)
        phone.save_note = lambda kind, text: (self.notes.append((kind, text)) or (True, ""))
        self.write_cfg(chat_id=None)

    def tearDown(self):
        for p in self.patches:
            p.stop()
        for n, f in _real.items():
            setattr(phone, n, f)
        self.fake.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def write_cfg(self, **kw):
        cfg = {"enabled": True, "telegram_token": TOKEN, "chat_id": ME, "pair_code": PAIR,
               "hold_during_focus": True, "limit_warn_percent": 85, "api_base": self.fake.url, **kw}
        phone.atomic_write(phone.CONFIG_PATH, json.dumps(cfg), 0o600)
        self.bridge = phone.Bridge(phone.load_config())
        return cfg

    def set_focus(self, mode="focus", running=True, ends_in=1500):
        phone.atomic_write(phone.FOCUS_PATH, json.dumps({"mode": mode, "running": running,
                                                          "endsAt": int((time.time() + ends_in) * 1000)}))

    def set_status(self, session, status):
        for a in self.agent_list:
            if a["session"] == session:
                a["status"] = status


# ---------- tests ----------
class TestPairing(Base):
    def test_pairing_over_long_poll(self):
        t = threading.Thread(target=self.bridge.poll_loop, daemon=True)
        t.start()
        try:
            self.fake.push(text_msg("/start wrongcode"))
            self.fake.push(text_msg("hello"))
            time.sleep(0.5)
            self.assertIsNone(json.loads(phone.CONFIG_PATH.read_text())["chat_id"])
            self.assertEqual(self.fake.sent(), [])
            self.fake.push(text_msg(f"/start {PAIR}"))
            self.assertTrue(self.fake.wait_for(lambda: any("Paired" in p["text"] for p in self.fake.sent())))
            self.assertEqual(json.loads(phone.CONFIG_PATH.read_text())["chat_id"], ME)
            self.assertEqual(stat.S_IMODE(phone.CONFIG_PATH.stat().st_mode), 0o600)
            # a second pairing attempt from someone else is ignored
            self.fake.push(text_msg(f"/start {PAIR}", chat=STRANGER))
            self.fake.push(text_msg("win stranger danger", chat=STRANGER))
            time.sleep(0.5)
            self.assertEqual(json.loads(phone.CONFIG_PATH.read_text())["chat_id"], ME)
            self.assertFalse(any(p["chat_id"] == STRANGER for p in self.fake.sent()))
            self.assertEqual(self.notes, [])
            # the offset moved past every update, and is persisted
            self.assertTrue(self.fake.wait_for(lambda: phone.load_state().get("offset") == 6))
        finally:
            self.bridge.stop.set()
            t.join(5)

    def test_empty_pair_code_never_pairs(self):
        self.write_cfg(chat_id=None, pair_code="")
        self.assertTrue(self.bridge.cfg["pair_code"])          # load_config generated a fresh one
        self.bridge.handle_update(text_msg("/start "))
        self.assertIsNone(json.loads(phone.CONFIG_PATH.read_text())["chat_id"])

    def test_default_config_created_600(self):
        phone.CONFIG_PATH.unlink()
        cfg = phone.load_config()
        self.assertEqual(stat.S_IMODE(phone.CONFIG_PATH.stat().st_mode), 0o600)
        self.assertEqual(set(cfg), {"enabled", "telegram_token", "chat_id", "pair_code", "hold_during_focus", "limit_warn_percent"})
        self.assertFalse(cfg["enabled"])
        self.assertEqual(len(cfg["pair_code"]), 8)
        self.assertFalse(phone.runnable(cfg))


class TestOtherChats(Base):
    def test_rejects_other_chat(self):
        self.write_cfg(chat_id=ME)
        self.bridge.watch_once(now=1000)
        self.set_status("demo", "blocked")
        self.bridge.watch_once(now=1005)
        alert_id = self.fake.sent()[-1] and max(int(k) for k in phone.load_map())
        n = len(self.fake.calls)
        for upd in (text_msg("/agents", chat=STRANGER), text_msg("idea steal", chat=STRANGER),
                    text_msg("rm -rf /", chat=STRANGER, reply_to=alert_id), button("a:yes", alert_id, chat=STRANGER)):
            self.bridge.handle_update(upd)
        self.assertEqual(len(self.fake.calls), n)
        self.assertEqual(self.prompts, [])
        self.assertEqual(self.notes, [])


class TestAlerts(Base):
    def setUp(self):
        super().setUp()
        self.write_cfg(chat_id=ME)

    def alerts(self):
        return [p for p in self.fake.sent() if p.get("reply_markup")]

    def test_blocked_and_finished_alerts_then_reply_routes(self):
        b = self.bridge
        b.watch_once(now=1000)                         # first scan: record only
        self.assertEqual(self.fake.sent(), [])
        self.set_status("demo", "blocked")
        b.watch_once(now=1005)
        a1 = self.alerts()[-1]
        self.assertTrue(a1["text"].startswith("<b>🟡 demo · opencode needs you</b>"))
        self.assertIn("<pre>", a1["text"])
        self.assertNotIn("\x1b", a1["text"])
        self.assertIn("Esc to cancel", a1["text"])
        self.assertNotIn("▀", a1["text"])
        body = a1["text"].split("<pre>")[1].split("</pre>")[0]
        self.assertLessEqual(len(body.splitlines()), 20)
        self.assertLessEqual(len(body), 3500)
        self.assertEqual([b["text"] for b in a1["reply_markup"]["inline_keyboard"][0]], ["Continue", "Yes", "No", "Show more"])
        # short work does not produce "finished"; long work does
        self.set_status("occam", "idle")
        b.watch_once(now=1030)
        self.assertEqual(len(self.alerts()), 1)
        self.set_status("occam", "working")
        b.watch_once(now=1040)
        self.set_status("occam", "done")
        b.watch_once(now=1110)
        a2 = self.alerts()[-1]
        self.assertTrue(a2["text"].startswith("<b>✅ occam · claude finished</b>"))
        self.assertIn("occam-api", a2["text"])
        # done -> idle doesn't alert twice
        self.set_status("occam", "idle")
        b.watch_once(now=1115)
        self.assertEqual(len(self.alerts()), 2)
        # mapping persisted
        m = phone.load_map()
        ids = sorted(int(k) for k in m)
        self.assertEqual(m[str(ids[0])]["session"], "demo")
        self.assertEqual(m[str(ids[0])]["agent"], "w1:p1")
        self.assertEqual(m[str(ids[1])]["agent"], "w2:p3")
        # replies go to the right agent
        b.handle_update(text_msg("use option 2, then run the tests", reply_to=ids[0], mid=50))
        b.handle_update(text_msg("--looks good, ship it", reply_to=ids[1], mid=51))
        self.assertEqual(self.prompts, [("demo", "prompt", "w1:p1", "use option 2, then run the tests"),
                                        ("occam", "prompt", "w2:p3", "--looks good, ship it")])
        acks = [p for p in self.fake.sent() if p["text"].startswith("✓ sent to")]
        self.assertEqual(len(acks), 2)
        self.assertEqual(acks[0]["reply_to_message_id"], 50)
        self.assertEqual(self.notes, [])

    def test_new_agent_appearing_blocked_alerts(self):
        self.bridge.watch_once(now=1000)
        self.agent_list.append({"session": "demo", "id": "w1:p9", "terminal": "term_c", "name": "codex",
                                "status": "blocked", "project": "demo", "title": ""})
        self.bridge.watch_once(now=1005)
        self.assertIn("demo · codex needs you", self.alerts()[-1]["text"])

    def test_buttons(self):
        b = self.bridge
        b.watch_once(now=1000)
        self.set_status("demo", "blocked")
        b.watch_once(now=1005)
        mid = max(int(k) for k in phone.load_map())
        for data, sent in (("a:continue", "continue"), ("a:yes", "yes"), ("a:no", "no")):
            b.handle_update(button(data, mid))
            self.assertEqual(self.prompts[-1], ("demo", "prompt", "w1:p1", sent))
            ans = [p for m, p in self.fake.calls if m == "answerCallbackQuery"][-1]
            self.assertEqual(ans["text"], f"✓ sent {sent}")
        self.reads.clear()
        b.handle_update(button("a:more", mid))
        self.assertEqual(len(self.prompts), 3)                   # "Show more" sends nothing to the agent
        self.assertGreater(self.reads[-1][2], 120)
        more = self.fake.sent()[-1]
        self.assertIn("opencode (more)", more["text"])
        self.assertEqual(more["reply_to_message_id"], mid)
        self.assertGreater(more["text"].count("\n"), 25)
        self.assertEqual(phone.lookup(max(int(k) for k in phone.load_map()))["agent"], "w1:p1")   # replies work on it too
        b.handle_update(button("a:yes", 999999))                 # unknown message
        self.assertEqual([p for m, p in self.fake.calls if m == "answerCallbackQuery"][-1]["text"], "That alert is too old")
        self.assertEqual(len(self.prompts), 3)

    def test_agent_gone_is_not_prompted(self):
        b = self.bridge
        b.watch_once(now=1000)
        self.set_status("demo", "blocked")
        b.watch_once(now=1005)
        mid = max(int(k) for k in phone.load_map())
        self.agent_list[0]["terminal"] = "term_new"              # same pane id, different terminal
        b.handle_update(button("a:yes", mid))
        self.assertEqual(self.prompts, [])
        self.assertIn("isn't running any more", self.fake.sent()[-1]["text"])

    def test_map_keeps_last_200(self):
        for i in range(230):
            phone.remember(i, {"session": "s", "agent": "a"})
        m = phone.load_map()
        self.assertEqual(len(m), 200)
        self.assertNotIn("29", m)
        self.assertIn("229", m)

    def test_commands(self):
        b = self.bridge
        b.handle_update(text_msg("/agents"))
        t = self.fake.sent()[-1]["text"]
        self.assertIn("<b>demo</b>", t)
        self.assertIn("opencode (w1:p1)", t)
        self.assertIn("claude (w2:p3) — working", t)
        b.handle_update(text_msg("/help"))
        self.assertIn("/limits", self.fake.sent()[-1]["text"])
        b.handle_update(text_msg("/bogus"))
        self.assertIn("Unknown command", self.fake.sent()[-1]["text"])
        b.usage, b.usage_at = USAGE, time.time()
        b.handle_update(text_msg("/limits"))
        t = self.fake.sent()[-1]["text"]
        self.assertIn("<b>Claude Team</b>", t)
        self.assertIn("5h: 91% used · resets", t)
        self.assertIn("3 spare full resets · next expires", t)


class TestNotes(Base):
    def setUp(self):
        super().setUp()
        self.write_cfg(chat_id=ME)

    def test_type_detection(self):
        cases = {
            "idea: a bot for my agents": ("idea", "a bot for my agents"),
            "Idea build a phone bridge": ("idea", "build a phone bridge"),
            "video idea — herdr tour": ("video idea", "herdr tour"),
            "Video Idea, demo": ("video idea", "demo"),
            "win shipped the bridge": ("win", "shipped the bridge"),
            "WIN!": ("win", ""),
            "learning: clap has no -- here": ("learning", "clap has no -- here"),
            "learned that herdr has hooks": ("learning", "that herdr has hooks"),
            "TIL - zsh globs": ("learning", "zsh globs"),
            "window cleaning tomorrow": ("log", "window cleaning tomorrow"),
            "till the end": ("log", "till the end"),
            "ideas are cheap": ("log", "ideas are cheap"),
            "  just a log line ": ("log", "just a log line"),
        }
        for text, want in cases.items():
            self.assertEqual(phone.detect_type(text), want, text)

    def test_plain_text_and_note_command(self):
        self.bridge.handle_update(text_msg("win shipped it"))
        self.assertEqual(self.notes[-1], ("win", "shipped it"))
        self.assertEqual(self.fake.sent()[-1]["text"], "Saved as win")
        self.bridge.handle_update(text_msg("/note video idea herdr in 60s"))
        self.assertEqual(self.notes[-1], ("video idea", "herdr in 60s"))
        self.assertEqual(self.fake.sent()[-1]["text"], "Saved as video idea")
        self.bridge.handle_update(text_msg("$(rm -rf ~); `id`"))
        self.assertEqual(self.notes[-1], ("log", "$(rm -rf ~); `id`"))
        self.bridge.handle_update(text_msg("idea"))
        self.assertEqual(self.fake.sent()[-1]["text"], "Nothing to save.")
        self.assertEqual(self.prompts, [])

    def test_hub_note_subprocess_in_temp_home(self):
        """The real hub.py, run with HOME pointing at a temp dir (no sheet.json -> no network)."""
        home = self.tmp / "home"
        vault = home / "vault"
        (home / ".config/today-hub").mkdir(parents=True)
        (home / ".config/today-hub/config.json").write_text(json.dumps(
            {"vault_dir": str(vault), "inbox": "Inbox.md", "tasks": "Tasks.md", "ical_url_file": str(home / "none")}))
        with mock.patch.dict(os.environ, {"HOME": str(home)}):
            ok, err = _real["save_note"]("idea", "phone bridge & \"quotes\" $(id)\nline two")
        self.assertTrue(ok, err)
        inbox = (vault / "Inbox.md").read_text()
        self.assertIn("**idea** · phone bridge & \"quotes\" $(id)", inbox)
        self.assertIn("    line two", inbox)

    def test_voice_without_ffmpeg(self):
        real_which = shutil.which
        with mock.patch.object(phone.shutil, "which", lambda n: None if n == "ffmpeg" else real_which(n)):
            self.bridge.handle_update({"message": {"message_id": 5, "chat": {"id": ME}, "voice": {"file_id": "v1", "duration": 2}}})
        self.assertEqual(self.fake.sent()[-1]["text"], "install ffmpeg")
        self.assertEqual(self.notes, [])

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("handy") and shutil.which("espeak-ng"),
                         "needs ffmpeg, handy and espeak-ng")
    def test_voice_note_end_to_end(self):
        """espeak-ng -> Opus .oga served by the fake API -> getFile/download -> ffmpeg -> handy -> note."""
        wav, oga = self.tmp / "s.wav", self.tmp / "s.oga"
        _real_run(["espeak-ng", "-w", str(wav), "video idea a tour of my agent setup"], check=True, capture_output=True)
        _real_run(["ffmpeg", "-loglevel", "error", "-y", "-i", str(wav), "-c:a", "libopus", str(oga)], check=True, capture_output=True)
        self.fake.files["voice/v1.oga"] = oga.read_bytes()
        self.bridge.handle_update({"message": {"message_id": 5, "chat": {"id": ME}, "voice": {"file_id": "v1", "duration": 2}}})
        self.assertEqual(len(self.notes), 1, self.fake.sent())
        kind, text = self.notes[0]
        self.assertEqual(kind, "video idea")
        self.assertIn("tour", text.lower())
        reply = self.fake.sent()[-1]["text"]
        self.assertTrue(reply.startswith("🎙 “"), reply)
        self.assertIn("Type: video idea", reply)
        self.assertIn("Saved as video idea", reply)


class TestFocusHold(Base):
    def setUp(self):
        super().setUp()
        self.write_cfg(chat_id=ME)

    def test_hold_queue_and_summary(self):
        b = self.bridge
        self.set_focus(running=True)
        b.watch_once(now=1000)
        self.set_status("demo", "blocked")
        b.watch_once(now=1005)
        self.set_status("demo", "working")
        b.watch_once(now=1010)
        self.set_status("demo", "blocked")
        b.watch_once(now=1100)
        self.set_status("occam", "done")
        b.watch_once(now=1105)
        self.assertEqual(self.fake.sent(), [])                         # nothing sent during focus
        self.assertEqual(len(b.held), 3)
        self.assertEqual(len(phone.load_state()["held"]), 3)          # survives a restart
        self.set_focus(mode="break", running=True, ends_in=300)
        b.watch_once(now=1110)
        sent = self.fake.sent()
        self.assertEqual(len(sent), 3)                                  # summary + latest alert per agent
        summary = sent[0]["text"]
        self.assertIn("Focus over", summary)
        self.assertEqual(summary.count("• "), 3)
        self.assertEqual(summary.count("opencode needs you"), 2)
        self.assertIn("claude finished", summary)
        self.assertIn("(2)", summary)
        self.assertIn("opencode needs you", sent[1]["text"])
        self.assertIn("claude finished", sent[2]["text"])
        self.assertTrue(all(p.get("reply_markup") for p in sent[1:]))
        self.assertEqual(b.held, [])
        # the attached alerts' buttons work
        mid = max(int(k) for k in phone.load_map())
        b.handle_update(button("a:yes", mid))
        self.assertEqual(self.prompts[-1], ("occam", "prompt", "w2:p3", "yes"))
        # no repeat summary
        b.watch_once(now=1115)
        self.assertEqual(len(self.fake.sent()), 4)                       # only the ✓ ack was added

    def test_no_hold_when_disabled_or_paused(self):
        self.write_cfg(chat_id=ME, hold_during_focus=False)
        self.set_focus(running=True)
        self.bridge.watch_once(now=1000)
        self.set_status("demo", "blocked")
        self.bridge.watch_once(now=1005)
        self.assertEqual(len(self.fake.sent()), 1)
        self.write_cfg(chat_id=ME)
        self.set_focus(running=False)
        self.assertFalse(phone.focus_hold_active(self.bridge.cfg))
        self.set_focus(running=True, ends_in=-600)                      # stale "running" state: stop holding
        self.assertFalse(phone.focus_hold_active(self.bridge.cfg))
        self.set_focus(running=True)
        self.assertTrue(phone.focus_hold_active(self.bridge.cfg))


USAGE = [
    {"provider": "Claude", "plan": "Team", "windows": [{"label": "5h", "used": 91, "resetsAt": "2026-11-29T22:40:00Z"},
                                                      {"label": "Week", "used": 23, "resetsAt": "2026-12-05T03:00:00Z"}],
     "resets": 0, "resetsExpire": None},
    {"provider": "Codex", "plan": "Plus", "windows": [{"label": "Week", "used": 10, "resetsAt": "2026-12-05T19:26:41Z"}],
     "resets": 3, "resetsExpire": "2026-12-01T12:00:00Z"},
    {"provider": "Codex 2", "plan": "Free", "windows": [{"label": "Month", "used": 0, "resetsAt": "2026-12-28T19:26:43Z"}],
     "resets": 1, "resetsExpire": "2026-12-20T12:00:00Z"},
]


class TestLimits(Base):
    def setUp(self):
        super().setUp()
        self.write_cfg(chat_id=ME)

    def test_reset_message_format(self):
        self.assertEqual(phone.reset_message(USAGE[1]), "Codex Plus: 3 free resets, next expires Tue 1 Dec — use one before then?")
        self.assertEqual(phone.reset_message({**USAGE[2], "resetsExpire": "2026-12-01T12:00:00Z"}),
                         "Codex 2 Free: 1 free reset, next expires Tue 1 Dec — use one before then?")

    def test_warn_once_per_window_and_daily_reset_reminder(self):
        now = phone.local_time("2026-11-29T15:00:00Z").timestamp()
        b = self.bridge
        b.check_limits(USAGE, now=now)
        texts = [p["text"] for p in self.fake.sent()]
        self.assertEqual(len(texts), 2, texts)
        self.assertTrue(texts[0].startswith("⚠️ <b>Claude Team</b> 5h window at 91%"))
        self.assertEqual(texts[1], "Codex Plus: 3 free resets, next expires Tue 1 Dec — use one before then?")
        b.check_limits(USAGE, now=now + 600)                                     # same window, same day: quiet
        self.assertEqual(len(self.fake.sent()), 2)
        b2 = phone.Bridge(phone.load_config())                                   # restart: still quiet
        b2.check_limits(USAGE, now=now + 1200)
        self.assertEqual(len(self.fake.sent()), 2)
        nxt = json.loads(json.dumps(USAGE))
        nxt[0]["windows"][0]["resetsAt"] = "2026-11-30T03:40:00Z"                # a new 5h window crosses again
        b2.check_limits(nxt, now=now + 86400)                                    # and it's the next day
        texts = [p["text"] for p in self.fake.sent()[2:]]
        self.assertEqual(len(texts), 2, texts)
        self.assertIn("5h window at 91%", texts[0])
        self.assertIn("Codex Plus: 3 free resets", texts[1])
        b2.check_limits(USAGE, now=phone.local_time("2026-12-02T12:00:00Z").timestamp())   # expired: no reminder
        self.assertFalse(any("free reset" in p["text"] for p in self.fake.sent()[4:]))

    def test_usage_read_at_most_every_10_min(self):
        calls = []
        with mock.patch.object(agents, "usage", lambda force=False: calls.append(1) or USAGE):
            self.bridge.get_usage()
            self.bridge.get_usage()
            self.bridge.usage_at -= 601
            self.bridge.get_usage()
        self.assertEqual(len(calls), 2)


class TestRobustness(Base):
    def test_network_error_hides_token(self):
        tg = phone.Telegram(TOKEN, "http://127.0.0.1:9")                        # discard port: refused
        with self.assertRaises(phone.TgError) as cm:
            tg.call("getMe", http_timeout=2)
        self.assertNotIn(TOKEN, str(cm.exception))
        tg = phone.Telegram("wrong:token", self.fake.url)
        with self.assertRaises(phone.TgError) as cm:
            tg.call("getMe")
        self.assertEqual(cm.exception.code, 401)

    def test_poll_backoff_survives_errors(self):
        self.write_cfg(chat_id=ME, api_base="http://127.0.0.1:9")
        t = threading.Thread(target=self.bridge.poll_loop, daemon=True)
        t.start()
        time.sleep(1.5)
        self.assertTrue(t.is_alive())
        self.bridge.stop.set()
        t.join(5)
        self.assertFalse(t.is_alive())

    def test_daemon_idles_when_disabled(self):
        """Run the real daemon with a temp HOME: it creates phone.json (600), logs one idle line, keeps running."""
        home = self.tmp / "home"
        home.mkdir()
        p = subprocess.Popen([sys.executable, str(HERE / "phone.py")], env={**os.environ, "HOME": str(home)},
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        try:
            time.sleep(2)
            self.assertIsNone(p.poll())
        finally:
            p.terminate()
            _, err = p.communicate(5)
        cfg_path = home / ".config/today-hub/phone.json"
        self.assertEqual(stat.S_IMODE(cfg_path.stat().st_mode), 0o600)
        self.assertFalse(json.loads(cfg_path.read_text())["enabled"])
        self.assertEqual(len([l for l in err.splitlines() if "idle" in l]), 1, err)


class TestRealHerdrSmoke(unittest.TestCase):
    """Read-only: build (never send) an alert for a real agent in a running herdr session."""

    def test_build_alert_for_real_agent(self):
        with mock.patch.object(subprocess, "run", guarded_run):
            found = _real["list_agents"]()
            if not found:
                self.skipTest("no agents running in herdr")
            a = found[0]
            with mock.patch.object(phone, "agent_read", _real["agent_read"]):
                alert = phone.build_alert(a, "blocked")
            info = _real["agent_info"](a["session"], a["id"])
        self.assertTrue(alert["text"].startswith(f"<b>🟡 {a['session']} · {a['name']} needs you</b>"))
        self.assertIn("<pre>", alert["text"])
        self.assertNotIn("\x1b", alert["text"])
        self.assertLessEqual(len(alert["text"]), 4096)
        self.assertEqual(alert["info"], {"session": a["session"], "agent": a["id"], "terminal": a["terminal"], "name": a["name"]})
        self.assertEqual(info["terminal_id"], a["terminal"])


if __name__ == "__main__":
    unittest.main()
