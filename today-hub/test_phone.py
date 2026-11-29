#!/usr/bin/env python3
"""Offline tests for phone.py: a fake Telegram Bot API on 127.0.0.1, herdr prompt/send-keys mocked.

  ~/.local/share/today-hub/.venv/bin/python ~/.local/share/today-hub/test_phone.py -v

Nothing here talks to api.telegram.org or sends input to a real agent: phone.herdr_control is replaced, and
subprocess.run refuses any herdr "prompt"/"send-keys" call. The only real herdr use is read-only (smoke test).
"""
import datetime as dt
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
from email import policy
from email.parser import BytesParser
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
_real = {n: getattr(phone, n) for n in ("list_agents", "agent_read", "agent_info", "herdr_control", "start_session",
                                       "hub", "digests_dir")}


def guarded_run(args, *a, **kw):
    """Belt and braces: no test may send input to a real herdr agent, start an agent, or open a session."""
    argv = [str(x) for x in (args if isinstance(args, (list, tuple)) else [args])]
    if any(x.endswith("herdr") for x in argv[:1]) and any(w in argv for w in ("prompt", "send-keys", "send-text", "run", "start")):
        raise AssertionError(f"test tried to run a real herdr input command: {argv[:6]}")
    if "new-session" in argv:
        raise AssertionError("test tried to open a real herdr session")
    if any(x.endswith(("hub.py", "digest.py")) for x in argv):
        raise AssertionError("test tried to run the real hub.py / digest.py (they edit the vault)")
    return _real_run(args, *a, **kw)


_real_atomic_write = phone.atomic_write


def _guarded_write(path, *a, **kw):
    """Background threads can outlive a test's patches; never let them write the real state, map or config."""
    if not str(path).startswith(os.path.join(tempfile.gettempdir(), "phone-test-")):
        raise AssertionError(f"test tried to write outside its temp dir: {path}")
    return _real_atomic_write(path, *a, **kw)


phone.atomic_write = _guarded_write


class FakeHub:
    """In-memory stand-in for hub.py: tasks (toggle / move / add) and the Focus timer."""

    def __init__(self):
        self.calls, self.fail = [], None
        self.today = [{"text": "Write the <api> docs", "done": False}, {"text": "Call the bank", "done": True}]
        self.later = [{"text": "Fix the bike", "done": False}]
        self.state = {"mode": "focus", "focusMin": 25, "breakMin": 5, "running": False, "endsAt": 0,
                      "remaining": 1500, "task": "", "finished": "", "seg": "seg1"}

    def tasks(self):
        return [{"id": f"{sec}:{i}", "section": sec, "text": t["text"], "done": t["done"]}
                for sec, lst in (("today", self.today), ("later", self.later)) for i, t in enumerate(lst)]

    def find(self, tid, text):
        sec, _, i = tid.partition(":")
        lst = self.today if sec == "today" else self.later
        if i.isdigit() and int(i) < len(lst) and lst[int(i)]["text"] == text:
            return lst, int(i)
        return None, -1

    def __call__(self, *args, timeout=15):
        self.calls.append(args)
        if self.fail:
            return {"ok": False, "error": self.fail}
        cmd, now = args[0], int(time.time() * 1000)
        st = self.state
        if cmd == "tasks":
            return {"tasks": self.tasks()}
        if cmd == "add-task":
            self.today.append({"text": urllib.parse.unquote(args[1]), "done": False})
            return {"ok": True}
        if cmd in ("toggle-task", "move-task"):
            lst, i = self.find(args[1], urllib.parse.unquote(args[2]))
            if lst is None:
                return {"ok": False, "error": "Tasks.md changed; refreshed"}
            if cmd == "toggle-task":
                lst[i]["done"] = not lst[i]["done"]
            else:
                t = lst.pop(i)
                (self.today.append(t) if args[3] == "today" else self.later.insert(0, t))
            return {"ok": True}
        if cmd == "focus-get":
            return {"state": dict(st), "sessions": 1, "minutes": 25}
        if cmd == "focus-set":
            patch = json.loads(urllib.parse.unquote(args[1]))
            st.update({k: v for k, v in patch.items() if k in st})
            if patch.get("action") == "toggle":
                if st["running"]:
                    st.update(running=False, remaining=max(0, round((st["endsAt"] - now) / 1000)))
                else:
                    st.update(running=True, endsAt=now + st["remaining"] * 1000)
            elif patch.get("action") in ("reset", "preset"):
                st.update(running=False, mode="focus" if patch["action"] == "preset" else st["mode"])
                st["remaining"] = (st["focusMin"] if st["mode"] == "focus" else st["breakMin"]) * 60
            return {"state": dict(st)}
        if cmd == "focus-finish":
            if args[1] != st["seg"]:
                return {"claimed": False, "state": dict(st)}
            if st["mode"] == "focus":
                st.update(mode="break", running=True, endsAt=now + st["breakMin"] * 60000, remaining=st["breakMin"] * 60)
            else:
                st.update(mode="focus", running=False, remaining=st["focusMin"] * 60, endsAt=0)
            st["seg"] = "seg" + str(len(self.calls))
            return {"claimed": True, "state": dict(st), "sessions": 2, "minutes": 40}
        return {"ok": False, "error": f"unknown command {cmd}"}


class FakeError(Exception):
    def __init__(self, code, description, retry_after=None):
        self.code, self.description, self.retry_after = code, description, retry_after


# ---------- fake Telegram Bot API ----------
class FakeTelegram:
    def __init__(self):
        self.calls, self.updates, self.files, self.errors = [], [], {}, {}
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
                raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                ctype = self.headers.get("Content-Type", "")
                if ctype.startswith("multipart/form-data"):
                    msg = BytesParser(policy=policy.HTTP).parsebytes(b"Content-Type: " + ctype.encode() + b"\r\n\r\n" + raw)
                    params = {"_multipart": True}
                    for part in msg.iter_parts():
                        name = part.get_param("name", header="content-disposition")
                        params[name] = ({"filename": part.get_filename(), "type": part.get_content_type(),
                                         "data": part.get_payload(decode=True)} if part.get_filename()
                                        else part.get_payload(decode=True).decode())
                else:
                    params = json.loads(raw or b"{}")
                try:
                    self._json({"ok": True, "result": fake.handle(method, params)})
                except FakeError as e:
                    body = {"ok": False, "error_code": e.code, "description": e.description}
                    if e.retry_after:
                        body["parameters"] = {"retry_after": e.retry_after}
                    self._json(body, e.code)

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
            queue = self.errors.get(method)
            if queue:
                raise FakeError(*queue.pop(0))
        if method in ("editMessageText",):
            return {"message_id": p["message_id"], "chat": {"id": p["chat_id"], "type": "private"}, "text": p["text"]}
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

    def of(self, method):
        return [p for m, p in self.calls if m == method]

    def last_id(self):
        return self.next_id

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


_cb_ids = iter(range(1, 10 ** 6))


def button(data, message_id, chat=ME):
    return {"callback_query": {"id": f"cb{next(_cb_ids)}", "data": data, "from": {"id": chat},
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
            {"session": "demo", "id": "w1:p1", "terminal": "term_a", "name": "opencode", "status": "working", "project": "demo",
             "cwd": "/home/u/projects/demo", "title": ""},
            {"session": "api", "id": "w2:p3", "terminal": "term_b", "name": "claude", "status": "working", "project": "api-server",
             "cwd": "/home/u/projects/api-server", "title": "Fix the login test"},
        ]
        self.started = []
        phone.herdr_control = lambda session, sub, agent, *args: (self.prompts.append((session, sub, agent, *args)) or {"ok": True})
        phone.list_agents = lambda: [dict(a) for a in self.agent_list]
        phone.agent_info = self.fake_agent_info
        phone.start_session = lambda name, folder, kind: (self.started.append((name, folder, kind)) or {"ok": True, "name": name})
        self.hub = FakeHub()
        phone.hub = self.hub
        phone.digests_dir = lambda: self.tmp / "vault/private/Digests"
        phone.agent_read = lambda s, a, lines=120: (self.reads.append((s, a, lines)) or TERMINAL)
        self.write_cfg(chat_id=None)

    def tearDown(self):
        for t in threading.enumerate():                 # /new and live-view threads finish before the patches go
            if t.name in ("new-session", "live"):
                t.join(10)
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

    def fake_agent_info(self, s, a):
        """Like `herdr agent get`: the raw herdr fields."""
        for x in self.agent_list:
            if (x["session"], x["id"]) == (s, a):
                return {"agent": x["name"], "agent_status": x["status"], "cwd": x.get("cwd", ""), "pane_id": x["id"],
                        "terminal_id": x["terminal"], "terminal_title_stripped": x.get("title", "")}
        return None

    def answers(self):
        return self.fake.of("answerCallbackQuery")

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
        self.set_status("api", "idle")
        b.watch_once(now=1030)
        self.assertEqual(len(self.alerts()), 1)
        self.set_status("api", "working")
        b.watch_once(now=1040)
        self.set_status("api", "done")
        b.watch_once(now=1110)
        a2 = self.alerts()[-1]
        self.assertTrue(a2["text"].startswith("<b>✅ api · claude finished</b>"))
        self.assertIn("api-server", a2["text"])
        # done -> idle doesn't alert twice
        self.set_status("api", "idle")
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
                                        ("api", "prompt", "w2:p3", "--looks good, ship it")])
        acks = [p for p in self.fake.sent() if p["text"].startswith("✓ sent to")]
        self.assertEqual(len(acks), 2)
        self.assertEqual(acks[0]["reply_parameters"]["message_id"], 50)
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
        self.assertEqual(more["reply_parameters"]["message_id"], mid)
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
        self.assertIn("🔵 opencode — working", t)
        self.assertIn("claude — working · api-server", t)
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


class TestNoCapture(Base):
    def setUp(self):
        super().setUp()
        self.write_cfg(chat_id=ME)

    def test_plain_text_is_not_saved(self):
        self.bridge.handle_update(text_msg("idea a tour of my setup"))
        self.bridge.handle_update(text_msg("/note something"))
        self.bridge.handle_update({"message": {"message_id": 5, "chat": {"id": ME}, "voice": {"file_id": "v1", "duration": 2}}})
        self.assertEqual(self.prompts, [])
        sent = [m["text"] for m in self.fake.sent()[-3:]]
        self.assertIn("Send this to which agent?", sent[0])                  # nothing goes anywhere until a tap
        self.assertTrue(sent[1].startswith("Unknown command."))
        self.assertIn("Only text can go to an agent", sent[2])
        self.assertFalse(any("note" in k for k in phone.load_state()))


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
        self.set_status("api", "done")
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
        self.assertEqual(self.prompts[-1], ("api", "prompt", "w2:p3", "yes"))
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


def keyboard(msg):
    return (msg.get("reply_markup") or {}).get("inline_keyboard") or []


def labels(msg):
    return [[b["text"] for b in row] for row in keyboard(msg)]


def data_for(msg, label):
    return next(b["callback_data"] for row in keyboard(msg) for b in row if b["text"] == label)


def all_callback_data(msg):
    return [b["callback_data"] for row in keyboard(msg) for b in row]


class CardBase(Base):
    def setUp(self):
        super().setUp()
        self.write_cfg(chat_id=ME)
        self.term = TERMINAL
        phone.agent_read = lambda s, a, lines=120: (self.reads.append((s, a, lines)) or self.term)
        self.cpatches = [mock.patch.object(phone, "ACTION_REFRESH_DELAY", 0),
                         mock.patch.object(phone, "LIVE_EVERY", 0.05),
                         mock.patch.object(phone, "LIVE_MAX", 3)]
        for p in self.cpatches:
            p.start()

    def tearDown(self):
        self.bridge.shutdown()
        for p in self.cpatches:
            p.stop()
        super().tearDown()

    def press(self, data, mid):
        n = len(self.answers())
        self.bridge.handle_update(button(data, mid))
        self.assertEqual(len(self.answers()), n + 1, f"callback {data} was not answered exactly once")
        return self.answers()[-1].get("text")

    def open_list(self):
        self.bridge.handle_update(text_msg("/agents"))
        return self.fake.sent()[-1], self.fake.last_id()

    def edits(self, mid=None):
        return [e for e in self.fake.of("editMessageText") if mid is None or e["message_id"] == mid]

    def open_card(self, label):
        lst, mid = self.open_list()
        self.press(data_for(lst, label), mid)
        return self.edits(mid)[-1], mid


class TestCards(CardBase):
    def test_list_has_one_button_per_agent_blocked_first(self):
        self.set_status("api", "blocked")
        msg, _ = self.open_list()
        self.assertEqual(labels(msg), [["🟡 claude · api"], ["🔵 opencode · demo"], ["🔄 Refresh", "➕ New agent"]])
        self.assertIn("🟡 1 needs you · 🔵 1 working", msg["text"])
        self.assertTrue(all(len(d.encode()) <= 64 for d in all_callback_data(msg)))
        self.agent_list.clear()
        msg, _ = self.open_list()
        self.assertIn("No agents running", msg["text"])
        self.assertEqual(labels(msg), [["🔄 Refresh", "➕ New agent"]])

    def test_card_layout_and_replies(self):
        card, mid = self.open_card("🔵 opencode · demo")
        t = card["text"]
        self.assertTrue(t.startswith("🔵 <b>demo</b> · opencode\n📁 <code>/home/u/projects/demo</code>\n<b>Working</b> · updated "), t)
        self.assertIn("<pre>", t)
        self.assertIn("Esc to cancel", t)
        self.assertNotIn("\x1b", t)
        self.assertNotIn("▀", t)
        self.assertLessEqual(len(t.split("<pre>")[1].split("</pre>")[0].splitlines()), 20)
        self.assertEqual(labels(card), [["💬 Message", "🔄 Refresh", "📺 Live"], ["Continue", "Yes", "No"],
                                        ["📜 More lines", "⏹ Interrupt", "⬅ Back"]])
        self.assertTrue(all(len(d.encode()) <= 64 for d in all_callback_data(card)))
        self.assertEqual(phone.lookup(mid)["agent"], "w1:p1")
        self.bridge.handle_update(text_msg("run the tests", reply_to=mid, mid=60))      # reply to the card
        self.assertEqual(self.prompts[-1], ("demo", "prompt", "w1:p1", "run the tests"))
        self.assertTrue(self.fake.sent()[-1]["text"].startswith("✓ sent to demo · opencode"))
        # the title line shows for agents that set one, and HTML in it is escaped
        self.agent_list[1]["title"] = "<b>fix</b> & ship"
        card, _ = self.open_card("🔵 claude · api")
        self.assertIn("<i>&lt;b&gt;fix&lt;/b&gt; &amp; ship</i>", card["text"])

    def test_card_buttons(self):
        self.set_status("api", "blocked")
        card, mid = self.open_card("🟡 claude · api")
        for label, word in (("Continue", "continue"), ("Yes", "yes"), ("No", "no")):
            before = len(self.edits(mid))
            self.assertEqual(self.press(data_for(card, label), mid), f"✓ sent {word}")
            self.assertEqual(self.prompts[-1], ("api", "prompt", "w2:p3", word))
            self.assertEqual(len(self.edits(mid)), before + 1)               # the card refreshed itself
        self.assertFalse(any(p["text"].startswith("✓ sent to") for p in self.fake.sent()))   # no chat spam
        self.assertEqual(self.press(data_for(card, "⏹ Interrupt"), mid), "⏹ Sent Esc")
        self.assertEqual(self.prompts[-1], ("api", "send-keys", "w2:p3", "esc"))
        self.assertEqual(self.press(data_for(card, "📜 More lines"), mid), "Last 60 lines")
        more = self.edits(mid)[-1]
        self.assertGreaterEqual(self.reads[-1][2], 240)
        self.assertGreater(len(more["text"].split("<pre>")[1].splitlines()), 25)
        self.assertEqual(labels(more)[2][0], "📄 Fewer lines")
        self.assertIn(":60", data_for(more, "🔄 Refresh"))                      # refresh keeps the longer view
        self.press(data_for(more, "📄 Fewer lines"), mid)
        self.assertEqual(labels(self.edits(mid)[-1])[2][0], "📜 More lines")
        self.assertEqual(self.press(data_for(card, "🔄 Refresh"), mid), "Refreshed")
        # 💬 Message: a ForceReply prompt; the reply goes to that agent
        self.assertEqual(self.press(data_for(card, "💬 Message"), mid), "Type your message")
        ask = self.fake.sent()[-1]
        self.assertEqual(ask["reply_markup"], {"force_reply": True, "input_field_placeholder": "Message for claude"})
        self.assertIn("api · claude", ask["text"])
        self.bridge.handle_update(text_msg("use the staging db", reply_to=self.fake.last_id(), mid=70))
        self.assertEqual(self.prompts[-1], ("api", "prompt", "w2:p3", "use the staging db"))
        # ⬅ Back: the card turns back into the list, and replies to it no longer go to the agent
        self.press("L", mid)
        self.assertIn("Tap an agent", self.edits(mid)[-1]["text"])
        self.assertIsNone(phone.lookup(mid))
        self.assertEqual(len(self.fake.of("sendMessage")), 3)   # the /agents list, the ForceReply, the ✓ ack

    def test_gone_agent_and_stale_buttons(self):
        lst, mid = self.open_list()
        gone = self.agent_list.pop(0)
        self.assertEqual(self.press(data_for(lst, "🔵 opencode · demo"), mid), "That agent isn't running any more")
        e = self.edits(mid)[-1]
        self.assertIn("isn't running any more", e["text"])
        self.assertEqual(labels(e), [["⬅ Back to agents"]])
        ref = phone.ref_of(phone.info_of(gone))
        self.assertEqual(self.press(f"c:yes:{ref}:20", mid), "✗ agent gone")
        self.assertEqual(self.press(f"c:esc:{ref}:20", mid), "That agent isn't running any more")
        self.assertEqual(self.prompts, [])
        self.assertEqual(self.press("o:deadbeef", mid), "That list is out of date")
        self.assertEqual(self.press("zz:nonsense", mid), "That button is no longer active")
        # a pane reused by a new terminal counts as gone
        self.agent_list.insert(0, {**gone, "terminal": "term_other"})
        self.assertEqual(self.press(f"c:yes:{ref}:20", mid), "✗ agent gone")
        self.assertEqual(self.prompts, [])

    def test_alert_open_card_button(self):
        self.bridge.watch_once(now=1000)
        self.set_status("demo", "blocked")
        self.bridge.watch_once(now=1005)
        alert, mid = self.fake.sent()[-1], self.fake.last_id()
        self.assertEqual(labels(alert)[1], ["📋 Open card"])
        self.press(data_for(alert, "📋 Open card"), mid)
        self.assertTrue(self.edits(mid)[-1]["text"].startswith("🟡 <b>demo</b> · opencode"))

    def test_reply_ack_opens_card(self):
        self.bridge.watch_once(now=1000)
        self.set_status("demo", "blocked")
        self.bridge.watch_once(now=1005)
        self.bridge.handle_update(text_msg("yes, go", reply_to=self.fake.last_id(), mid=80))
        ack, ack_id = self.fake.sent()[-1], self.fake.last_id()
        self.assertEqual(labels(ack), [["📋 Open card"]])
        self.press(data_for(ack, "📋 Open card"), ack_id)
        self.assertIn("<pre>", self.edits(ack_id)[-1]["text"])

    def test_edit_errors(self):
        b = self.bridge
        self.fake.errors["editMessageText"] = [(400, "Bad Request: message is not modified: specified new message content "
                                                     "and reply markup are exactly the same")]
        self.assertEqual(b.edit(5, "x"), "same")
        self.fake.errors["editMessageText"] = [(400, "Bad Request: message to edit not found")]
        self.assertEqual(b.edit(5, "x"), "gone")
        self.fake.errors["editMessageText"] = [(429, "Too Many Requests: retry after 1", 1)]
        t = time.time()
        self.assertEqual(b.edit(5, "x"), "ok")
        self.assertGreaterEqual(time.time() - t, 0.9)
        # a card on a message that can't be edited any more arrives as a new message
        lst, mid = self.open_list()
        self.fake.errors["editMessageText"] = [(400, "Bad Request: message can't be edited")]
        n = len(self.fake.sent())
        self.press(data_for(lst, "🔵 opencode · demo"), mid)
        self.assertEqual(len(self.fake.sent()), n + 1)
        self.assertEqual(phone.lookup(self.fake.last_id())["agent"], "w1:p1")
        # "not modified" on a refresh is harmless
        card = self.fake.sent()[-1]
        self.fake.errors["editMessageText"] = [(400, "Bad Request: message is not modified")]
        self.assertEqual(self.press(data_for(card, "🔄 Refresh"), self.fake.last_id()), "Refreshed")


class TestLive(CardBase):
    def wait_edit(self, mid, needle, timeout=5):
        ok = self.fake.wait_for(lambda: any(needle in e["text"] for e in self.edits(mid)), timeout)
        self.assertTrue(ok, f"no edit containing {needle!r}: {[e['text'][:80] for e in self.edits(mid)][-3:]}")
        return next(e for e in reversed(self.edits(mid)) if needle in e["text"])

    def test_live_updates_skips_unchanged_and_stops_when_done(self):
        card, mid = self.open_card("🔵 opencode · demo")
        self.assertEqual(self.press(data_for(card, "📺 Live"), mid), "📺 Live for up to 3 minutes")
        live = self.wait_edit(mid, "📺 Live until")
        self.assertEqual(labels(live)[0][2], "⏸ Stop live")
        n = len(self.edits(mid))
        time.sleep(0.4)                                          # ~8 ticks with the same output: no edits
        self.assertEqual(len(self.edits(mid)), n)
        self.term = TERMINAL + "  wrote tests/test_api.py\n"
        self.wait_edit(mid, "wrote tests/test_api.py")
        self.assertIn(mid, self.bridge.live)
        self.set_status("demo", "blocked")
        end = self.wait_edit(mid, "Live view ended: needs you")
        self.assertEqual(labels(end)[0][2], "📺 Live")
        self.assertTrue(self.fake.wait_for(lambda: mid not in self.bridge.live))

    def test_stop_button_timeout_and_idle(self):
        card, mid = self.open_card("🔵 opencode · demo")
        self.press(data_for(card, "📺 Live"), mid)
        self.wait_edit(mid, "📺 Live until")
        self.assertEqual(self.press(data_for(card, "📺 Live"), mid), "Already live")
        self.assertEqual(self.press(data_for(self.edits(mid)[-1], "⏸ Stop live"), mid), "Live view stopped")
        self.wait_edit(mid, "Live view stopped")
        self.assertTrue(self.fake.wait_for(lambda: not self.bridge.live))
        with mock.patch.object(phone, "LIVE_MAX", 0.3):
            self.press(data_for(card, "📺 Live"), mid)
            self.wait_edit(mid, "Live view ended after")
            self.assertTrue(self.fake.wait_for(lambda: not self.bridge.live))
        self.set_status("demo", "idle")
        self.assertIn("isn't working right now", self.press(data_for(card, "📺 Live"), mid))
        self.assertEqual(self.bridge.live, {})

    def test_live_view_limit_and_back(self):
        mids = []
        for _ in range(phone.LIVE_MAX_VIEWS):
            card, mid = self.open_card("🔵 opencode · demo")
            self.press(data_for(card, "📺 Live"), mid)
            mids.append(mid)
        card, mid = self.open_card("🔵 claude · api")
        self.assertIn("live views at a time", self.press(data_for(card, "📺 Live"), mid))
        self.press("L", mids[0])                                   # Back while live: the list stays put
        self.assertIn("Tap an agent", self.edits(mids[0])[-1]["text"])
        time.sleep(0.3)
        self.assertIn("Tap an agent", self.edits(mids[0])[-1]["text"])
        self.assertNotIn(mids[0], self.bridge.live)

    def test_live_agent_disappears(self):
        card, mid = self.open_card("🔵 opencode · demo")
        self.press(data_for(card, "📺 Live"), mid)
        self.wait_edit(mid, "📺 Live until")
        self.agent_list.pop(0)
        self.wait_edit(mid, "isn't running any more")
        self.assertTrue(self.fake.wait_for(lambda: not self.bridge.live))


class TestNewAgent(CardBase):
    def setUp(self):
        super().setUp()
        self.demo_dir = self.tmp / "projects/demo"
        self.api_dir = self.tmp / "projects/api"
        self.demo_dir.mkdir(parents=True)
        self.api_dir.mkdir(parents=True)
        self.npatches = [
            mock.patch.object(agents, "recent", lambda: {"recent": [], "folders": [str(self.demo_dir), str(self.api_dir), "/no/such/dir"]}),
            mock.patch.object(agents, "herdr_sessions", lambda: [{"name": "demo", "status": "stopped"}]),
            mock.patch.object(agents, "CODEX_HOMES", [Path("/x/.codex"), Path("/x/.codex-2")]),
            mock.patch.object(phone, "NEW_AGENT_WAIT", 3),
        ]
        for p in self.npatches:
            p.start()
        self.agent_list.clear()

        def start(name, folder, kind):
            self.started.append((name, folder, kind))
            if kind != "shell":
                self.agent_list.append({"session": name, "id": "w1:p1", "terminal": "term_new", "status": "idle", "title": "",
                                        "name": "codex" if kind.startswith("codex") else kind, "project": os.path.basename(folder), "cwd": folder})
            return {"ok": True, "name": name}
        phone.start_session = start

    def tearDown(self):
        for p in self.npatches:
            p.stop()
        super().tearDown()

    def begin(self, label):
        self.bridge.handle_update(text_msg("/new"))
        menu, mid = self.fake.sent()[-1], self.fake.last_id()
        self.assertEqual(labels(menu), [["Claude", "Codex"], ["Codex 2", "opencode"], ["Shell"], ["✖ Cancel"]])
        self.press(data_for(menu, label), mid)
        return self.edits(mid)[-1], mid

    def wait_edit(self, mid, needle):
        self.assertTrue(self.fake.wait_for(lambda: any(needle in e["text"] for e in self.edits(mid)), 8),
                        [e["text"][:100] for e in self.edits(mid)])
        return next(e for e in reversed(self.edits(mid)) if needle in e["text"])

    def test_claude_with_first_prompt(self):
        folders, mid = self.begin("Claude")
        self.assertIn("Which folder?", folders["text"])
        self.assertEqual(len(labels(folders)), 3)                     # 2 existing folders + the action row
        self.assertEqual(labels(folders)[-1], ["✏️ Type a path", "⬅ Back", "✖ Cancel"])
        self.assertTrue(all(len(d.encode()) <= 64 for d in all_callback_data(folders)))
        self.press(keyboard(folders)[0][0]["callback_data"], mid)
        stage = self.edits(mid)[-1]
        self.assertIn("Session: <code>demo-2</code>", stage["text"])  # "demo" is taken
        self.assertEqual(labels(stage), [["▶ Start without a prompt"], ["✖ Cancel"]])
        ask, ask_id = self.fake.sent()[-1], self.fake.last_id()
        self.assertEqual(ask["reply_markup"]["input_field_placeholder"], "First prompt (optional)")
        self.bridge.handle_update(text_msg("add a /health endpoint", reply_to=ask_id, mid=90))
        card = self.wait_edit(mid, "✓ Started and sent your first prompt")
        self.assertEqual(self.started, [("demo-2", str(self.demo_dir), "claude")])
        self.assertEqual(self.prompts, [("demo-2", "prompt", "w1:p1", "add a /health endpoint")])
        self.assertTrue(card["text"].startswith("⚪ <b>demo-2</b> · claude"))
        self.assertEqual(labels(card)[0], ["💬 Message", "🔄 Refresh", "📺 Live"])
        self.assertIn(ask_id, [p["message_id"] for p in self.fake.of("deleteMessage")])
        self.assertTrue(self.fake.wait_for(lambda: phone.lookup(mid) is not None))
        self.assertEqual(phone.lookup(mid)["session"], "demo-2")
        self.assertTrue(self.fake.wait_for(lambda: not self.bridge.flows))

    def test_codex2_skip_and_shell(self):
        folders, mid = self.begin("Codex 2")
        self.press(keyboard(folders)[1][0]["callback_data"], mid)     # api
        self.press(data_for(self.edits(mid)[-1], "▶ Start without a prompt"), mid)
        self.wait_edit(mid, "✓ Started Codex 2")
        self.assertEqual(self.started, [("api", str(self.api_dir), "codex2")])
        self.assertEqual(self.prompts, [])
        folders, mid = self.begin("Shell")
        self.press(keyboard(folders)[0][0]["callback_data"], mid)
        self.wait_edit(mid, "Started a shell session <code>demo-2</code>")
        self.assertEqual(self.started[-1], ("demo-2", str(self.demo_dir), "shell"))

    def test_typed_path_plain_text_prompt_back_and_cancel(self):
        folders, mid = self.begin("opencode")
        self.press(data_for(folders, "⬅ Back"), mid)
        self.assertIn("Which agent", self.edits(mid)[-1]["text"])
        self.press(data_for(self.edits(mid)[-1], "opencode"), mid)
        self.assertEqual(self.press(data_for(folders, "✏️ Type a path"), mid), "Type the path")
        self.bridge.handle_update(text_msg("/no/such/folder", reply_to=self.fake.last_id(), mid=91))
        self.assertIn("No such folder", self.fake.sent()[-2]["text"])
        self.assertTrue(self.fake.sent()[-1]["reply_markup"]["force_reply"])
        self.bridge.handle_update(text_msg(str(self.api_dir), reply_to=self.fake.last_id(), mid=92))
        self.assertIn("Session: <code>api</code>", self.edits(mid)[-1]["text"])
        self.bridge.handle_update(text_msg("summarise the repo", mid=93))   # plain text answers the open question
        self.wait_edit(mid, "✓ Started and sent your first prompt")
        self.assertEqual(self.started, [("api", str(self.api_dir), "opencode")])
        self.assertEqual(self.prompts[-1], ("api", "prompt", "w1:p1", "summarise the repo"))
        # cancel
        self.bridge.handle_update(text_msg("/new"))
        menu, mid = self.fake.sent()[-1], self.fake.last_id()
        self.assertEqual(self.press(data_for(menu, "✖ Cancel"), mid), "Cancelled")
        self.assertEqual(self.edits(mid)[-1]["text"], "✖ Cancelled.")
        self.assertIn("expired", self.press(data_for(menu, "Claude"), mid))

    def test_new_from_list_and_failure(self):
        lst, mid = self.open_list()
        self.press(data_for(lst, "➕ New agent"), mid)
        menu = self.edits(mid)[-1]
        self.assertIn("Which agent", menu["text"])
        phone.start_session = lambda name, folder, kind: {"ok": False, "name": name, "error": "Folder not found: <x>"}
        self.press(data_for(menu, "Claude"), mid)
        self.press(keyboard(self.edits(mid)[-1])[0][0]["callback_data"], mid)
        self.press(data_for(self.edits(mid)[-1], "▶ Start without a prompt"), mid)
        fail = self.wait_edit(mid, "Couldn't start Claude")
        self.assertIn("Folder not found: &lt;x&gt;", fail["text"])
        self.assertEqual(labels(fail), [["➕ Try again", "📋 Agents"]])

    def test_codex_entries_follow_codex_homes(self):
        with mock.patch.object(agents, "CODEX_HOMES", [Path("/x/.codex")]):
            self.assertNotIn("codex2", dict(phone.agent_choices()))
        self.assertEqual(phone.kind_label("codex2"), "Codex 2")

    def test_unique_session_name(self):
        with mock.patch.object(agents, "herdr_sessions", lambda: [{"name": "demo"}, {"name": "demo-2"}]):
            self.assertEqual(phone.unique_session_name("/home/u/projects/demo"), "demo-3")
            self.assertEqual(phone.unique_session_name("/home/u/My Api!/"), "my-api")
            self.assertEqual(phone.unique_session_name("/home/u/projects/api", taken=["api"]), "api-2")

    def test_start_session_commands(self):
        calls = []

        def fake_run(args, **kw):
            calls.append([str(a) for a in args])
            if "new-session" in args:
                return subprocess.CompletedProcess(args, 0, json.dumps({"ok": True, "name": args[3]}), "")
            return subprocess.CompletedProcess(args, 0, "", "")
        start = _real["start_session"]
        with mock.patch.object(subprocess, "run", fake_run), mock.patch.object(phone, "PANE_SETTLE", 0), \
                mock.patch.object(agents, "snapshot", lambda name: {"focused_pane_id": "w1:p1"}):
            self.assertTrue(start("demo", "/srv/demo", "claude")["ok"])
            self.assertEqual(calls[-1][-4:], ["new-session", "demo", "/srv/demo", "claude"])
            self.assertTrue(calls[-1][1].endswith("agents.py"))
            calls.clear()
            self.assertTrue(start("demo", "/srv/demo", "opencode")["ok"])
            self.assertEqual(calls[0][-4:], ["new-session", "demo", "/srv/demo", ""])
            self.assertEqual(calls[1], [agents.HERDR, "--session", "demo", "agent", "start", "demo-opencode",
                                        "--kind", "opencode", "--pane", "w1:p1"])
            calls.clear()
            self.assertTrue(start("api", "/srv/api", "codex2")["ok"])
            self.assertEqual(calls[1], [agents.HERDR, "--session", "api", "pane", "run", "w1:p1", "CODEX_HOME=/x/.codex-2 codex"])
            calls.clear()
            self.assertTrue(start("api", "/srv/api", "shell")["ok"])
            self.assertEqual(len(calls), 1)
            self.assertFalse(start("api", "/srv/api", "codex9")["ok"])
        with mock.patch.object(subprocess, "run", lambda args, **kw: subprocess.CompletedProcess(args, 1, "", "Traceback")):
            self.assertEqual(start("api", "/srv/api", "claude"), {"ok": True, "name": "api", "slow": True})


class TestSendTo(CardBase):
    def test_plain_text_offers_agents_blocked_first(self):
        self.set_status("api", "blocked")
        self.bridge.handle_update(text_msg("please rebase on main & retry"))
        msg, mid = self.fake.sent()[-1], self.fake.last_id()
        self.assertIn("<blockquote>please rebase on main &amp; retry</blockquote>", msg["text"])
        self.assertEqual(labels(msg), [["Send to 🟡 claude · api"], ["Send to 🔵 opencode · demo"], ["✖ Cancel"]])
        self.assertTrue(all(len(d.encode()) <= 64 and "rebase" not in d for d in all_callback_data(msg)))
        self.assertEqual(list(phone.load_state()["pending"].values())[0]["text"], "please rebase on main & retry")
        self.assertEqual(self.prompts, [])
        self.assertEqual(self.press(data_for(msg, "Send to 🟡 claude · api"), mid), "✓ Sent")
        self.assertEqual(self.prompts, [("api", "prompt", "w2:p3", "please rebase on main & retry")])
        done = self.edits(mid)[-1]
        self.assertTrue(done["text"].startswith("✓ Sent to <b>api · claude</b>"))
        self.assertEqual(labels(done), [["📋 Open card"]])
        self.assertEqual(phone.lookup(mid)["agent"], "w2:p3")
        self.assertEqual(self.press(data_for(msg, "Send to 🔵 opencode · demo"), mid), "That message expired; send it again")
        self.assertEqual(len(self.prompts), 1)

    def test_expiry_cancel_restart_and_no_agents(self):
        self.bridge.handle_update(text_msg("first"))
        msg, mid = self.fake.sent()[-1], self.fake.last_id()
        self.bridge.persist()
        self.assertEqual(len(phone.Bridge(phone.load_config()).pending), 1)     # survives a restart
        for p in self.bridge.pending.values():
            p["ts"] -= phone.PENDING_TTL + 1
        self.assertEqual(self.press(keyboard(msg)[0][0]["callback_data"], mid), "That message expired; send it again")
        self.assertIn("Expired", self.edits(mid)[-1]["text"])
        self.bridge.persist()
        self.assertEqual(phone.load_state()["pending"], {})                     # pruned
        self.bridge.handle_update(text_msg("second"))
        msg, mid = self.fake.sent()[-1], self.fake.last_id()
        self.assertEqual(self.press(data_for(msg, "✖ Cancel"), mid), "Not sent")
        self.assertTrue(self.edits(mid)[-1]["text"].startswith("✖ Not sent"))
        self.assertEqual(self.prompts, [])
        self.agent_list.clear()
        self.bridge.handle_update(text_msg("third"))
        self.assertIn("No agents are running", self.fake.sent()[-1]["text"])

    def test_target_gone_keeps_text(self):
        self.bridge.handle_update(text_msg("hello"))
        msg, mid = self.fake.sent()[-1], self.fake.last_id()
        self.agent_list.pop(0)
        self.assertEqual(self.press(data_for(msg, "Send to 🔵 opencode · demo"), mid), "That agent isn't running any more")
        self.assertEqual(self.press(data_for(msg, "Send to 🔵 claude · api"), mid), "✓ Sent")
        self.assertEqual(self.prompts, [("api", "prompt", "w2:p3", "hello")])


class TestProfile(Base):
    def setUp(self):
        super().setUp()
        self.write_cfg(chat_id=ME)
        self.icon = self.tmp / "icon.jpg"
        self.icon.write_bytes(b"\xff\xd8\xff\xe0fake-jpeg\xff\xd9")
        self.p = mock.patch.object(phone, "ICON_PATH", self.icon)
        self.p.start()

    def tearDown(self):
        self.p.stop()
        super().tearDown()

    def test_commands_descriptions_and_photo_once(self):
        self.bridge.setup_profile()
        cmds = self.fake.of("setMyCommands")[-1]["commands"]
        self.assertEqual([c["command"] for c in cmds], ["agents", "new", "tasks", "focus", "limits", "help"])
        self.assertTrue(all(1 <= len(c["description"]) <= 256 for c in cmds))
        self.assertLessEqual(len(self.fake.of("setMyDescription")[-1]["description"]), 512)
        self.assertLessEqual(len(self.fake.of("setMyShortDescription")[-1]["short_description"]), 120)
        photos = self.fake.of("setMyProfilePhoto")
        self.assertEqual(len(photos), 1)
        self.assertTrue(photos[0]["_multipart"])
        self.assertEqual(json.loads(photos[0]["photo"]), {"type": "static", "photo": "attach://icon"})
        self.assertEqual(photos[0]["icon"]["data"], self.icon.read_bytes())
        self.assertEqual(photos[0]["icon"]["type"], "image/jpeg")
        phone.Bridge(phone.load_config()).setup_profile()                    # restart: photo not sent again
        self.assertEqual(len(self.fake.of("setMyProfilePhoto")), 1)
        self.assertEqual(len(self.fake.of("setMyCommands")), 2)
        self.icon.write_bytes(b"\xff\xd8\xff\xe0new-icon\xff\xd9")             # a new icon is uploaded once
        phone.Bridge(phone.load_config()).setup_profile()
        self.assertEqual(len(self.fake.of("setMyProfilePhoto")), 2)

    def test_photo_failure_is_retried_on_next_start(self):
        self.fake.errors["setMyProfilePhoto"] = [(400, "Bad Request: PHOTO_INVALID_DIMENSIONS")]
        self.bridge.setup_profile()
        self.assertIsNone(phone.load_state().get("icon"))
        phone.Bridge(phone.load_config()).setup_profile()
        self.assertEqual(len(self.fake.of("setMyProfilePhoto")), 2)
        self.assertTrue(phone.load_state().get("icon"))

    def test_shipped_icon_files(self):
        jpg = HERE / "phone-bot-icon.jpg"
        png = HERE / "phone-bot-icon.png"
        self.assertEqual(jpg.read_bytes()[:3], b"\xff\xd8\xff")
        self.assertEqual(png.read_bytes()[:8], b"\x89PNG\r\n\x1a\n")


class TestTasks(CardBase):
    def open_tasks(self):
        self.bridge.handle_update(text_msg("/tasks"))
        return self.fake.sent()[-1], self.fake.last_id()

    def test_list_tick_and_move(self):
        msg, mid = self.open_tasks()
        t = msg["text"]
        self.assertTrue(t.startswith("📋 <b>Tasks</b> · 1 open today · 1 later"), t)
        self.assertIn("1. ☐ Write the &lt;api&gt; docs", t)
        self.assertIn("2. ✅ <s>Call the bank</s>", t)
        self.assertIn("<b>Later</b>\n3. ☐ Fix the bike", t)
        self.assertEqual(labels(msg), [["☐ 1. Write the <api> docs", "→ Later"], ["✅ 2. Call the bank", "→ Later"],
                                       ["☐ 3. Fix the bike", "→ Today"], ["➕ Add", "🔄 Refresh", "🎯 Focus"]])
        self.assertTrue(all(len(d.encode()) <= 64 and "bike" not in d for d in all_callback_data(msg)))
        self.assertEqual(self.press(data_for(msg, "☐ 1. Write the <api> docs"), mid), "✅ Done")
        self.assertIn(("toggle-task", "today:0", "Write%20the%20%3Capi%3E%20docs"), self.hub.calls)
        e = self.edits(mid)[-1]
        self.assertIn("1. ✅ <s>Write the &lt;api&gt; docs</s>", e["text"])
        self.assertEqual(self.press(data_for(e, "✅ 1. Write the <api> docs"), mid), "↩ Unticked")
        self.assertEqual(self.press(keyboard(e)[2][1]["callback_data"], mid), "→ Moved to Today")
        self.assertIn(("move-task", "later:0", "Fix%20the%20bike", "today"), self.hub.calls)
        e = self.edits(mid)[-1]
        self.assertIn("3. ☐ Fix the bike\n\n<b>Later</b>\n<i>nothing here</i>", e["text"])
        self.assertEqual(self.press(data_for(e, "🔄 Refresh"), mid), "Refreshed")

    def test_stale_list_and_errors(self):
        msg, mid = self.open_tasks()
        self.hub.today[0]["text"] = "Write the docs (renamed on the laptop)"
        self.assertEqual(self.press(data_for(msg, "☐ 1. Write the <api> docs"), mid), "✗ Tasks.md changed; refreshed")
        self.assertIn("renamed on the laptop", self.edits(mid)[-1]["text"])
        self.assertEqual(self.press("t:zzzzzz:0:x", mid), "That list is old; here's the current one")
        self.assertEqual(self.press(keyboard(msg)[0][0]["callback_data"].rsplit(":", 2)[0] + ":99:x", mid),
                         "That button is no longer active")
        self.hub.fail = "hub.py timed out"
        self.bridge.handle_update(text_msg("/tasks"))
        self.assertIn("Couldn't read your tasks: hub.py timed out", self.fake.sent()[-1]["text"])
        self.assertEqual(labels(self.fake.sent()[-1]), [["🔄 Try again"]])

    def test_add(self):
        self.bridge.handle_update(text_msg("/tasks add Buy milk & eggs"))
        self.assertIn(("add-task", "Buy%20milk%20%26%20eggs"), self.hub.calls)
        t = self.fake.sent()[-1]["text"]
        self.assertIn("3. ☐ Buy milk &amp; eggs", t)
        self.assertIn("✓ Added <i>Buy milk &amp; eggs</i> to Today", t)
        self.bridge.handle_update(text_msg("/tasks add"))
        self.assertIn("Usage", self.fake.sent()[-1]["text"])
        self.bridge.handle_update(text_msg("/tasks remember the milk"))
        self.assertIn("Usage", self.fake.sent()[-1]["text"])
        msg, mid = self.open_tasks()
        self.assertEqual(self.press(data_for(msg, "➕ Add"), mid), "Type the task")
        ask = self.fake.sent()[-1]
        self.assertEqual(ask["reply_markup"]["force_reply"], True)
        self.bridge.handle_update(text_msg("Water the plants", reply_to=self.fake.last_id(), mid=95))
        self.assertIn(("add-task", "Water%20the%20plants"), self.hub.calls)
        self.assertIn("Water the plants", self.fake.sent()[-1]["text"])
        self.assertEqual(self.prompts, [])                     # never goes to an agent

    def test_long_lists_are_capped(self):
        self.hub.today = [{"text": f"task {i}", "done": False} for i in range(20)]
        self.hub.later = [{"text": f"someday {i}", "done": False} for i in range(13)]
        msg, _ = self.open_tasks()
        self.assertEqual(len(keyboard(msg)), phone.TODAY_MAX + phone.LATER_MAX + 1)
        self.assertIn("+5 more in Tasks.md", msg["text"])
        self.assertIn("+3 more in Tasks.md", msg["text"])
        self.assertLess(len(msg["text"]), 4096)

    def test_real_hub_argv(self):
        seen = []

        def fake_run(args, **kw):
            seen.append([str(a) for a in args])
            return subprocess.CompletedProcess(args, 0, '{"ok": true}', "")
        with mock.patch.object(subprocess, "run", fake_run):
            self.assertEqual(_real["hub"]("toggle-task", "today:0", phone.enc("a b/c")), {"ok": True})
        self.assertEqual(seen[0], [phone.PYTHON, str(HERE / "hub.py"), "toggle-task", "today:0", "a%20b%2Fc"])
        with mock.patch.object(subprocess, "run", lambda args, **kw: subprocess.CompletedProcess(args, 1, "Traceback", "")):
            self.assertFalse(_real["hub"]("tasks")["ok"])
        def slow(args, **kw):
            raise subprocess.TimeoutExpired(args, 15)
        with mock.patch.object(subprocess, "run", slow):
            self.assertEqual(_real["hub"]("tasks"), {"ok": False, "error": "hub.py timed out"})


class TestFocus(CardBase):
    def open_focus(self):
        self.bridge.handle_update(text_msg("/focus"))
        return self.fake.sent()[-1], self.fake.last_id()

    def test_start_pause_end_skip(self):
        msg, mid = self.open_focus()
        self.assertEqual(msg["text"].split("\n")[:3], ["🎯 <b>Focus</b> · Ready", "25 min focus, 5 min break",
                                                       "Today: 1 session · 25 min"])
        self.assertEqual(labels(msg), [["▶ Start 25 min"], ["• 25 / 5", "50 / 10", "90 / 15"], ["🔄 Refresh", "📋 Tasks"]])
        self.assertEqual(self.press("f:toggle", mid), "▶ Focus started")
        self.assertIn(("focus-set", phone.enc(json.dumps({"action": "toggle"}))), self.hub.calls)
        e = self.edits(mid)[-1]
        self.assertIn("🎯 <b>Focus</b> · Focusing\n<b>2", e["text"])                 # 25:00 / 24:59 left
        self.assertIn("left · until", e["text"])
        self.assertIn("Agent alerts are held", e["text"])
        self.assertEqual(labels(e), [["⏸ Pause", "⏹ End now"], ["🔄 Refresh", "📋 Tasks"]])
        self.hub.state["endsAt"] -= 600_000                                          # ten minutes later
        self.assertEqual(self.press("f:toggle", mid), "⏸ Paused")
        e = self.edits(mid)[-1]
        self.assertTrue(e["text"].startswith("🎯 <b>Focus</b> · Paused\n<b>1"), e["text"])
        self.assertEqual(labels(e)[0], ["▶ Resume", "⏹ End now", "↺ Reset"])
        self.assertEqual(self.press("f:end", mid), "⏹ Focus ended; break started")
        self.assertIn(("focus-finish", "seg1", "force"), self.hub.calls)
        e = self.edits(mid)[-1]
        self.assertTrue(e["text"].startswith("☕ <b>Focus</b> · Break"))
        self.assertEqual(labels(e)[0], ["⏸ Pause", "⏭ Skip break"])
        self.assertEqual(self.press("f:end", mid), "⏭ Break skipped")
        self.assertTrue(self.edits(mid)[-1]["text"].startswith("🎯 <b>Focus</b> · Ready"))

    def test_presets_reset_and_navigation(self):
        msg, mid = self.open_focus()
        self.assertEqual(self.press(data_for(msg, "50 / 10"), mid), "50 / 10 min")
        self.assertIn(("focus-set", phone.enc(json.dumps({"action": "preset", "focusMin": 50, "breakMin": 10}))), self.hub.calls)
        e = self.edits(mid)[-1]
        self.assertIn("50 min focus, 10 min break", e["text"])
        self.assertIn("• 50 / 10", labels(e)[1])
        n = len(self.hub.calls)
        self.assertEqual(self.press("f:p:1:1", mid), "That button is no longer active")
        self.assertEqual([c[0] for c in self.hub.calls[n:]], ["focus-get"])       # nothing was set
        self.hub.state.update(running=False, remaining=100)
        self.assertEqual(self.press("f:reset", mid), "↺ Reset")
        self.assertIn(("focus-set", phone.enc(json.dumps({"action": "reset"}))), self.hub.calls)
        self.press("T", mid)
        self.assertTrue(self.edits(mid)[-1]["text"].startswith("📋 <b>Tasks</b>"))
        self.press(data_for(self.edits(mid)[-1], "🎯 Focus"), mid)
        self.assertTrue(self.edits(mid)[-1]["text"].startswith("🎯 <b>Focus</b>"))
        self.hub.fail = "hub.py timed out"
        self.assertEqual(self.press("f:toggle", mid), "✗ hub.py timed out")

    def test_view_edge_cases(self):
        st = {"mode": "focus", "focusMin": 25, "breakMin": 5, "running": True, "endsAt": int(time.time() * 1000) - 5000,
              "remaining": 0, "task": "Write <docs>", "seg": "x"}
        v = phone.focus_view({"state": st, "sessions": 2, "minutes": 50}, hold=False)
        self.assertIn("Time's up", v["text"])
        self.assertIn("<i>Task: Write &lt;docs&gt;</i>", v["text"])
        self.assertIn("Today: 2 sessions · 50 min", v["text"])
        self.assertNotIn("held", v["text"])


DIGEST = """---
title: "Digest {day}"
---
> 3 commits · 1 repo

## Shipped

### secret-client-repo (3 commits)
- confidential thing for ACME-123

## Notes & ideas
- private note about the dentist

## Post drafts

<!-- generated by claude -p in 40s from redacted facts; review before posting -->

> [!warning] 1 possibly-confidential term(s) were scrubbed from the drafts. Review before posting.

### X post
shipped a phone remote for my coding agents <today> & it works

### X thread
1/ built a telegram bot for my agents

2/ it shows live terminal output

### LinkedIn
Today I worked on a small tool.

It lets me drive coding agents from my phone.

<!-- my notes -->
my own private notes
"""


class TestDigest(Base):
    def setUp(self):
        super().setUp()
        self.write_cfg(chat_id=ME)
        self.dir = self.tmp / "vault/private/Digests"
        self.dir.mkdir(parents=True)
        self.today = dt.date.today()

    def write(self, day, text=None):
        path = self.dir / f"{day.isoformat()}.md"
        path.write_text(DIGEST.format(day=day) if text is None else text)
        return path

    def test_sends_drafts_of_new_digest_once(self):
        b = self.bridge
        self.write(self.today - dt.timedelta(days=1))
        b.check_digest()                                         # first run: existing notes aren't new
        self.assertEqual(self.fake.sent(), [])
        self.assertEqual(phone.load_state()["digests"], [(self.today - dt.timedelta(days=1)).isoformat()])
        self.write(self.today)
        b.check_digest()
        sent = self.fake.sent()
        self.assertEqual(len(sent), 1)
        t = sent[0]["text"]
        self.assertTrue(t.startswith(f"📝 <b>Digest {self.today.isoformat()}</b>"))
        self.assertEqual(t.count("<pre>"), 3)
        self.assertIn("<b>X post</b> · 62 chars\n<pre>shipped a phone remote for my coding agents &lt;today&gt; &amp; it works</pre>", t)
        self.assertIn("<b>X thread</b>\n<pre>1/ built a telegram bot for my agents\n\n2/ it shows live terminal output</pre>", t)
        self.assertIn("<b>LinkedIn</b>\n<pre>Today I worked on a small tool.\n\nIt lets me drive coding agents from my phone.</pre>", t)
        for private in ("secret-client-repo", "ACME", "dentist", "my own private notes", "generated by", "[!warning]", "commits"):
            self.assertNotIn(private, t)
        b.check_digest()
        phone.Bridge(phone.load_config()).check_digest()         # restart: not again
        self.assertEqual(len(self.fake.sent()), 1)
        self.assertIn(self.today.isoformat(), phone.load_state()["digests"])

    def test_held_during_focus_no_drafts_and_old_dates(self):
        b = self.bridge
        b.check_digest()                                         # set up with an empty folder
        self.assertEqual(phone.load_state()["digests"], [])
        self.write(self.today - dt.timedelta(days=10))            # an old day re-run by hand: not news
        no_drafts = DIGEST.split("## Post drafts")[0] + "## Post drafts\n\n> [!warning] Drafts couldn't be generated.\n"
        self.write(self.today, no_drafts)
        b.check_digest()
        self.assertEqual(self.fake.sent(), [])
        self.assertEqual(phone.load_state()["digests"], [])      # a later re-run with drafts still counts
        self.write(self.today)
        self.set_focus(running=True)
        b.check_digest()
        self.assertEqual(self.fake.sent(), [])                   # held while focusing
        self.set_focus(running=False)
        b.check_digest()
        self.assertEqual(len(self.fake.sent()), 1)

    def test_long_drafts_split_and_unpaired(self):
        self.bridge.check_digest()
        long = DIGEST.replace("Today I worked on a small tool.", "word " * 900)
        self.write(self.today, long)
        self.write_cfg(chat_id=None)
        self.bridge.digests = []
        self.bridge.check_digest()
        self.assertEqual(self.fake.sent(), [])
        self.write_cfg(chat_id=ME)
        self.bridge.check_digest()
        sent = self.fake.sent()
        self.assertEqual(len(sent), 4)                            # heading + one message per draft
        self.assertTrue(all(len(p["text"]) <= 4096 for p in sent))
        self.assertTrue(sent[3]["text"].startswith("<b>LinkedIn</b>\n<pre>word word"))

    def test_parser(self):
        self.assertEqual(phone.digest_drafts("## Shipped\n- x\n"), {})
        self.assertEqual(phone.digest_drafts("## Post drafts\n\n_Skipped (`--no-ai`)._\n\n<!-- my notes -->\n"), {})
        d = phone.digest_drafts(DIGEST.format(day="2026-01-01"))
        self.assertEqual(list(d), ["X post", "X thread", "LinkedIn"])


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
