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
_real = {n: getattr(phone, n) for n in ("list_agents", "list_panes", "agent_read", "agent_info", "pane_info",
                                       "herdr_control", "start_session", "hub", "digests_dir", "run_studio")}


def guarded_run(args, *a, **kw):
    """Belt and braces: no test may send input to a real herdr agent, start an agent, or open a session."""
    argv = [str(x) for x in (args if isinstance(args, (list, tuple)) else [args])]
    if any(x.endswith("herdr") for x in argv[:1]) and any(w in argv for w in ("prompt", "send-keys", "send-text", "run", "start")):
        raise AssertionError(f"test tried to run a real herdr input command: {argv[:6]}")
    if "new-session" in argv:
        raise AssertionError("test tried to open a real herdr session")
    if any(x.endswith(("hub.py", "digest.py", "studio.py")) for x in argv):
        raise AssertionError("test tried to run the real hub.py / digest.py / studio.py")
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
            mock.patch.object(phone, "STUDIO_DIR", self.tmp / "content-engine"),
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
        phone.list_panes = lambda proc=False: [phone.agent_dict(x["session"], self.fake_pane_info(x["session"], x["id"]))
                                               for x in self.agent_list]
        phone.pane_info = self.fake_pane_info
        phone.start_session = lambda name, folder, kind: (self.started.append((name, folder, kind)) or {"ok": True, "name": name})
        self.hub = FakeHub()
        phone.hub = self.hub
        phone.digests_dir = lambda: self.tmp / "vault/private/Digests"
        phone.run_studio = lambda: {"ok": False, "error": "studio.py must not run in tests"}
        phone.agent_read = lambda s, a, lines=120: (self.reads.append((s, a, lines)) or TERMINAL)
        self.write_cfg(chat_id=None)

    def tearDown(self):
        for t in threading.enumerate():                 # /new and live-view threads finish before the patches go
            if t.name in ("new-session", "new-session-start", "live", "studio"):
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

    def fake_pane_info(self, s, a):
        """Like `herdr pane get` (+ the foreground program for panes without an agent): the raw herdr fields."""
        for x in self.agent_list:
            if (x["session"], x["id"]) == (s, a):
                d = {"agent_status": x["status"], "cwd": x.get("cwd", ""), "pane_id": x["id"],
                     "terminal_id": x["terminal"], "terminal_title_stripped": x.get("title", "")}
                if x.get("agent", True):
                    d["agent"] = x["name"]
                else:
                    d.update(agent_status="unknown", proc=x.get("proc", "zsh"))
                return d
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
        self.assertTrue(a1["text"].startswith("🟡 <b>opencode</b> needs you\n<i>demo · /home/u/projects/demo</i>\n<pre>"), a1["text"])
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
        self.assertTrue(a2["text"].startswith("✅ <b>claude</b> finished\n<i>api · /home/u/projects/api-server</i>"))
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
        self.assertTrue(self.alerts()[-1]["text"].startswith("🟡 <b>codex</b> needs you\n<i>demo</i>"))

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
        self.assertTrue(more["text"].startswith("📜 <b>opencode</b> · more output"))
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
        self.assertEqual(t, "🤖 <b>Agents</b>\n<i>🔵 2 working</i>\nTap one to open it.")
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
        self.assertIn("📨 <b>Send to…</b>", sent[0])                          # nothing goes anywhere until a tap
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
        self.assertIn("<b>opencode</b> needs you", sent[1]["text"])
        self.assertIn("<b>claude</b> finished", sent[2]["text"])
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
        self.assertEqual(labels(msg), [["🟡 claude · api · api-server"], ["🔵 opencode · demo"], ["🔄 Refresh", "➕ New"]])
        self.assertIn("🟡 1 needs you · 🔵 1 working", msg["text"])
        self.assertTrue(all(len(d.encode()) <= 64 for d in all_callback_data(msg)))
        self.agent_list.clear()
        msg, _ = self.open_list()
        self.assertIn("no herdr sessions running", msg["text"])
        self.assertEqual(labels(msg), [["🔄 Refresh", "➕ New"]])

    def test_card_layout_and_replies(self):
        card, mid = self.open_card("🔵 opencode · demo")
        t = card["text"]
        self.assertRegex(t, r"^🔵 Working · \d\d:\d\d:\d\d\n<b>opencode</b>\n<i>demo · /home/u/projects/demo</i>\n<pre>")
        self.assertIn("<pre>", t)
        self.assertIn("Esc to cancel", t)
        self.assertNotIn("\x1b", t)
        self.assertNotIn("▀", t)
        self.assertLessEqual(len(t.split("<pre>")[1].split("</pre>")[0].splitlines()), 20)
        self.assertEqual(labels(card), [["↑", "↓", "⏎", "Esc"], ["Continue", "Yes", "No"],
                                        ["💬 Message", "🔄 Refresh", "📺 Live"], ["📜 More", "⬅ Back"]])
        self.assertTrue(all(len(d.encode()) <= 64 for d in all_callback_data(card)))
        self.assertEqual(phone.lookup(mid)["agent"], "w1:p1")
        self.bridge.handle_update(text_msg("run the tests", reply_to=mid, mid=60))      # reply to the card
        self.assertEqual(self.prompts[-1], ("demo", "prompt", "w1:p1", "run the tests"))
        self.assertTrue(self.fake.sent()[-1]["text"].startswith("✓ sent to demo · opencode"))
        # the title line shows for agents that set one, and HTML in it is escaped
        self.agent_list[1]["title"] = "<b>fix</b> & ship"
        card, _ = self.open_card("🔵 claude · api · api-server")
        self.assertIn("<b>claude</b> · &lt;b&gt;fix&lt;/b&gt; &amp; ship\n", card["text"])

    def test_card_buttons(self):
        self.set_status("api", "blocked")
        card, mid = self.open_card("🟡 claude · api · api-server")
        for label, word in (("Continue", "continue"), ("Yes", "yes"), ("No", "no")):
            before = len(self.edits(mid))
            self.assertEqual(self.press(data_for(card, label), mid), f"✓ sent {word}")
            self.assertEqual(self.prompts[-1], ("api", "prompt", "w2:p3", word))
            self.assertEqual(len(self.edits(mid)), before + 1)               # the card refreshed itself
        self.assertFalse(any(p["text"].startswith("✓ sent to") for p in self.fake.sent()))   # no chat spam
        self.assertEqual(self.press(data_for(card, "Esc"), mid), "Sent Esc")
        self.assertEqual(self.prompts[-1], ("api", "send-keys", "w2:p3", "esc"))
        self.assertEqual(self.press(data_for(card, "📜 More"), mid), "Last 60 lines")
        more = self.edits(mid)[-1]
        self.assertGreaterEqual(self.reads[-1][2], 240)
        self.assertGreater(len(more["text"].split("<pre>")[1].splitlines()), 25)
        self.assertEqual(labels(more)[-1][0], "📄 Less")
        self.assertIn(":60", data_for(more, "🔄 Refresh"))                      # refresh keeps the longer view
        self.press(data_for(more, "📄 Less"), mid)
        self.assertEqual(labels(self.edits(mid)[-1])[-1][0], "📜 More")
        self.assertEqual(self.press(data_for(card, "🔄 Refresh"), mid), "Refreshed")
        # 💬 Message: a ForceReply prompt; the reply goes to that agent
        self.assertEqual(self.press(data_for(card, "💬 Message"), mid), "Type your message")
        ask = self.fake.sent()[-1]
        self.assertEqual(ask["reply_markup"], {"force_reply": True, "input_field_placeholder": "Message for claude"})
        self.assertIn("<b>claude</b>\n<i>api</i>", ask["text"])
        self.bridge.handle_update(text_msg("use the staging db", reply_to=self.fake.last_id(), mid=70))
        self.assertEqual(self.prompts[-1], ("api", "prompt", "w2:p3", "use the staging db"))
        # ⬅ Back: the card turns back into the list, and replies to it no longer go to the agent
        self.press("L", mid)
        self.assertIn("Tap one", self.edits(mid)[-1]["text"])
        self.assertIsNone(phone.lookup(mid))
        self.assertEqual(len(self.fake.of("sendMessage")), 3)   # the /agents list, the ForceReply, the ✓ ack

    def test_gone_agent_and_stale_buttons(self):
        lst, mid = self.open_list()
        gone = self.agent_list.pop(0)
        self.assertEqual(self.press(data_for(lst, "🔵 opencode · demo"), mid), "That agent isn't running any more")
        e = self.edits(mid)[-1]
        self.assertIn("isn't there any more", e["text"])
        self.assertEqual(labels(e), [["⬅ Back to agents"]])
        ref = phone.ref_of(phone.info_of(gone))
        self.assertEqual(self.press(f"c:yes:{ref}:20", mid), "✗ agent gone")
        self.assertEqual(self.press(f"c:esc:{ref}:20", mid), "That pane isn't there any more")
        self.assertEqual(self.press(f"g:{ref}:20:enter", mid), "That pane isn't there any more")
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
        self.assertTrue(self.edits(mid)[-1]["text"].startswith("🟡 Needs you"))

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
        live = self.wait_edit(mid, "📺 live until")
        self.assertEqual(labels(live)[-2][2], "⏸ Stop")
        n = len(self.edits(mid))
        time.sleep(0.4)                                          # ~8 ticks with the same output: no edits
        self.assertEqual(len(self.edits(mid)), n)
        self.term = TERMINAL + "  wrote tests/test_api.py\n"
        self.wait_edit(mid, "wrote tests/test_api.py")
        self.assertIn(mid, self.bridge.live)
        self.set_status("demo", "blocked")
        end = self.wait_edit(mid, "Live view ended: needs you")
        self.assertEqual(labels(end)[-2][2], "📺 Live")
        self.assertTrue(self.fake.wait_for(lambda: mid not in self.bridge.live))

    def test_stop_button_timeout_and_idle(self):
        card, mid = self.open_card("🔵 opencode · demo")
        self.press(data_for(card, "📺 Live"), mid)
        self.wait_edit(mid, "📺 live until")
        self.assertEqual(self.press(data_for(card, "📺 Live"), mid), "Already live")
        self.assertEqual(self.press(data_for(self.edits(mid)[-1], "⏸ Stop"), mid), "Live view stopped")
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
        card, mid = self.open_card("🔵 claude · api · api-server")
        self.assertIn("live views at a time", self.press(data_for(card, "📺 Live"), mid))
        self.press("L", mids[0])                                   # Back while live: the list stays put
        self.assertIn("Tap one", self.edits(mids[0])[-1]["text"])
        time.sleep(0.3)
        self.assertIn("Tap one", self.edits(mids[0])[-1]["text"])
        self.assertNotIn(mids[0], self.bridge.live)

    def test_live_agent_disappears(self):
        card, mid = self.open_card("🔵 opencode · demo")
        self.press(data_for(card, "📺 Live"), mid)
        self.wait_edit(mid, "📺 live until")
        self.agent_list.pop(0)
        self.wait_edit(mid, "isn't there any more")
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
            mock.patch.object(phone, "PROMPT_POLL", 0.05),
        ]
        for p in self.npatches:
            p.start()
        self.agent_list.clear()

        def start(name, folder, kind):
            self.started.append((name, folder, kind))
            self.agent_list.append({"session": name, "id": "w1:p1", "terminal": "term_new", "status": "idle", "title": "",
                                    "name": "codex" if kind.startswith("codex") else kind, "project": os.path.basename(folder),
                                    "cwd": folder, "agent": kind != "shell"})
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
        self.assertIn("which folder?", folders["text"])
        self.assertEqual(len(labels(folders)), 3)                     # 2 existing folders + the action row
        self.assertEqual(labels(folders)[-1], ["✏️ Type a path", "⬅ Back", "✖ Cancel"])
        self.assertTrue(all(len(d.encode()) <= 64 for d in all_callback_data(folders)))
        self.press(keyboard(folders)[0][0]["callback_data"], mid)
        stage = self.edits(mid)[-1]
        self.assertIn(f"<i>demo-2 · {self.demo_dir}</i>", stage["text"])  # "demo" is taken
        self.assertEqual(labels(stage), [["▶ Start without a prompt"], ["✖ Cancel"]])
        ask, ask_id = self.fake.sent()[-1], self.fake.last_id()
        self.assertEqual(ask["reply_markup"]["input_field_placeholder"], "First prompt (optional)")
        self.bridge.handle_update(text_msg("add a /health endpoint", reply_to=ask_id, mid=90))
        card = self.wait_edit(mid, "⏳ Starting Claude… Your first prompt goes in once it's ready.")
        self.assertIn("<b>claude</b>\n<i>demo-2 · ", card["text"])
        self.assertTrue(self.fake.wait_for(lambda: any("✓ First prompt sent to <b>claude</b>" in p["text"] for p in self.fake.sent())))
        self.assertEqual(self.started, [("demo-2", str(self.demo_dir), "claude")])
        self.assertEqual(self.prompts, [("demo-2", "prompt", "w1:p1", "add a /health endpoint")])
        self.assertEqual(labels(self.fake.sent()[-1]), [["📋 Card"]])
        self.assertIn(ask_id, [p["message_id"] for p in self.fake.of("deleteMessage")])
        self.assertTrue(self.fake.wait_for(lambda: phone.lookup(mid) is not None))
        self.assertEqual(phone.lookup(mid)["session"], "demo-2")
        self.assertTrue(self.fake.wait_for(lambda: not self.bridge.flows))

    def test_codex2_skip_and_shell(self):
        folders, mid = self.begin("Codex 2")
        self.press(keyboard(folders)[1][0]["callback_data"], mid)     # api
        self.press(data_for(self.edits(mid)[-1], "▶ Start without a prompt"), mid)
        self.wait_edit(mid, "⏳ Starting Codex 2…")
        self.assertEqual(self.started, [("api", str(self.api_dir), "codex2")])
        self.assertEqual(self.prompts, [])
        folders, mid = self.begin("Shell")
        self.press(keyboard(folders)[0][0]["callback_data"], mid)
        shell = self.wait_edit(mid, "✓ Shell session started")
        self.assertTrue(shell["text"].startswith("🐚 Shell"))
        self.assertIn("^C", labels(shell)[0])
        self.assertEqual(self.started[-1], ("demo-2", str(self.demo_dir), "shell"))
        self.assertEqual(self.prompts, [])

    def test_typed_path_plain_text_prompt_back_and_cancel(self):
        folders, mid = self.begin("opencode")
        self.press(data_for(folders, "⬅ Back"), mid)
        self.assertIn("which one?", self.edits(mid)[-1]["text"])
        self.press(data_for(self.edits(mid)[-1], "opencode"), mid)
        self.assertEqual(self.press(data_for(folders, "✏️ Type a path"), mid), "Type the path")
        self.bridge.handle_update(text_msg("/no/such/folder", reply_to=self.fake.last_id(), mid=91))
        self.assertIn("No such folder", self.fake.sent()[-2]["text"])
        self.assertTrue(self.fake.sent()[-1]["reply_markup"]["force_reply"])
        self.bridge.handle_update(text_msg(str(self.api_dir), reply_to=self.fake.last_id(), mid=92))
        self.assertIn(f"<i>api · {self.api_dir}</i>", self.edits(mid)[-1]["text"])
        self.bridge.handle_update(text_msg("summarise the repo", mid=93))   # plain text answers the open question
        self.assertTrue(self.fake.wait_for(lambda: any("✓ First prompt sent" in p["text"] for p in self.fake.sent())))
        self.assertEqual(self.started, [("api", str(self.api_dir), "opencode")])
        self.assertEqual(self.prompts[-1], ("api", "prompt", "w1:p1", "summarise the repo"))
        # cancel
        self.bridge.handle_update(text_msg("/new"))
        menu, mid = self.fake.sent()[-1], self.fake.last_id()
        self.assertEqual(self.press(data_for(menu, "✖ Cancel"), mid), "Cancelled")
        self.assertEqual(self.edits(mid)[-1]["text"], "✖ Cancelled.")
        self.assertIn("expired", self.press(data_for(menu, "Claude"), mid))

    def test_card_shows_before_the_agent_is_detected(self):
        release = threading.Event()

        def slow_start(name, folder, kind):          # like agents.py waiting on `herdr agent start` (trust prompt)
            self.started.append((name, folder, kind))
            self.agent_list.append({"session": name, "id": "w1:p1", "terminal": "term_new", "name": "", "status": "unknown",
                                    "agent": False, "proc": "claude", "cwd": folder, "title": ""})
            release.wait(10)
            return {"ok": True, "name": name, "slow": True}
        phone.start_session = slow_start
        self.term = CLAUDE_TRUST
        folders, mid = self.begin("Claude")
        self.press(keyboard(folders)[1][0]["callback_data"], mid)
        self.bridge.handle_update(text_msg("write a README", reply_to=self.fake.last_id(), mid=98))
        card = self.wait_edit(mid, "⏳ Starting Claude…")
        self.assertTrue(card["text"].startswith("🟡 Needs you"))
        self.assertIn("<b>claude</b>\n<i>api · ", card["text"])
        self.assertEqual(labels(card)[1], ["Yes, I trust this folder"])
        self.press(data_for(card, "Yes, I trust this folder"), mid)
        self.assertEqual(self.prompts[-1], ("api", "pane-send-keys", "w1:p1", "down", "enter"))
        self.agent_list[-1].update(agent=True, name="claude", status="idle")
        release.set()
        time.sleep(0.4)
        self.assertFalse(any(p[1] == "prompt" for p in self.prompts))      # the trust menu is still on screen
        self.term = "Welcome to Claude Code\n> \n"
        self.assertTrue(self.fake.wait_for(lambda: any("✓ First prompt sent" in p["text"] for p in self.fake.sent())))
        self.assertEqual(self.prompts[-1], ("api", "prompt", "w1:p1", "write a README"))

    def test_new_from_list_and_failure(self):
        lst, mid = self.open_list()
        self.press(data_for(lst, "➕ New"), mid)
        menu = self.edits(mid)[-1]
        self.assertIn("which one?", menu["text"])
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
        self.assertEqual(labels(msg), [["→ 🟡 claude · api"], ["→ 🔵 opencode · demo"], ["✖ Cancel"]])
        self.assertTrue(all(len(d.encode()) <= 64 and "rebase" not in d for d in all_callback_data(msg)))
        self.assertEqual(list(phone.load_state()["pending"].values())[0]["text"], "please rebase on main & retry")
        self.assertEqual(self.prompts, [])
        self.assertEqual(self.press(data_for(msg, "→ 🟡 claude · api"), mid), "✓ Sent")
        self.assertEqual(self.prompts, [("api", "prompt", "w2:p3", "please rebase on main & retry")])
        done = self.edits(mid)[-1]
        self.assertTrue(done["text"].startswith("✓ Sent to <b>api · claude</b>"))
        self.assertEqual(labels(done), [["📋 Open card"]])
        self.assertEqual(phone.lookup(mid)["agent"], "w2:p3")
        self.assertEqual(self.press(data_for(msg, "→ 🔵 opencode · demo"), mid), "That message expired; send it again")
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
        self.assertIn("No herdr sessions are running", self.fake.sent()[-1]["text"])

    def test_target_gone_keeps_text(self):
        self.bridge.handle_update(text_msg("hello"))
        msg, mid = self.fake.sent()[-1], self.fake.last_id()
        self.agent_list.pop(0)
        self.assertEqual(self.press(data_for(msg, "→ 🔵 opencode · demo"), mid), "That agent isn't running any more")
        self.assertEqual(self.press(data_for(msg, "→ 🔵 claude · api"), mid), "✓ Sent")
        self.assertEqual(self.prompts, [("api", "prompt", "w2:p3", "hello")])


class TestProfile(Base):
    def setUp(self):
        super().setUp()
        self.write_cfg(chat_id=ME)

    def test_commands_and_descriptions_never_the_photo(self):
        self.bridge.setup_profile()
        cmds = self.fake.of("setMyCommands")[-1]["commands"]
        self.assertEqual([c["command"] for c in cmds], ["agents", "new", "tasks", "focus", "studio", "limits", "help"])
        self.assertTrue(all(1 <= len(c["description"]) <= 256 for c in cmds))
        self.assertLessEqual(len(self.fake.of("setMyDescription")[-1]["description"]), 512)
        self.assertLessEqual(len(self.fake.of("setMyShortDescription")[-1]["short_description"]), 120)
        phone.save_state({"icon": "old-hash-from-an-earlier-version"})
        phone.Bridge(phone.load_config()).setup_profile()
        self.assertEqual(len(self.fake.of("setMyCommands")), 2)
        # the user's own photo (BotFather /setuserpic) is never replaced or removed
        self.assertFalse([m for m, _ in self.fake.calls if "Photo" in m])
        self.assertFalse(hasattr(phone, "ICON_PATH"))


class TestTasks(CardBase):
    def open_tasks(self):
        self.bridge.handle_update(text_msg("/tasks"))
        return self.fake.sent()[-1], self.fake.last_id()

    def test_list_tick_and_move(self):
        msg, mid = self.open_tasks()
        t = msg["text"]
        self.assertTrue(t.startswith("📋 <b>Tasks</b>\n<i>1 open today · 1 later</i>"), t)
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
        self.assertIn("3. ☐ Fix the bike\n\n<b>Later</b>\n<i>empty</i>", e["text"])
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
        self.assertEqual(msg["text"].split("\n")[:3], ["🎯 <b>Focus</b> · Ready", "<i>25 min focus · 5 min break</i>",
                                                       "<i>today: 1 session · 25 min</i>"])
        self.assertEqual(labels(msg), [["▶ Start 25 min"], ["• 25 / 5", "50 / 10", "90 / 15"], ["🔄 Refresh", "📋 Tasks"]])
        self.assertEqual(self.press("f:toggle", mid), "▶ Focus started")
        self.assertIn(("focus-set", phone.enc(json.dumps({"action": "toggle"}))), self.hub.calls)
        e = self.edits(mid)[-1]
        self.assertIn("🎯 <b>Focus</b> · Focusing\n<b>2", e["text"])                 # 25:00 / 24:59 left
        self.assertIn("left · until", e["text"])
        self.assertIn("agent alerts are held", e["text"])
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
        self.assertIn("50 min focus · 10 min break", e["text"])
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
        self.assertIn("today: 2 sessions · 50 min", v["text"])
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


# Prompt screens as `herdr pane read` returns them (shapes taken from real Claude Code / Codex panes; generic paths)
CLAUDE_TRUST = """
\x1b[2m────────────────────────────────────────\x1b[0m
 Accessing workspace:

 /home/u/projects/demo

 Quick safety check: Is this a project you created
 or one you trust? (Like your own code, a well-known
 open source project, or work from your team). If
 not, take a moment to review what's in this folder
 first.

 Claude Code'll be able to read, edit, and execute
 files here.

 Security guide

 \x1b[36m❯ No, exit\x1b[0m
   Yes, I trust this folder

 Enter to confirm · Esc to cancel
"""
CLAUDE_EDIT = """
⏺ Update(src/app.py)
╭──────────────────────────────────────────────────────╮
│ Edit file                                            │
│ src/app.py                                           │
│  12 -    return None                                 │
│  12 +    return {"ok": True}                         │
│                                                      │
│ Do you want to make this edit to app.py?             │
│ ❯ 1. Yes                                             │
│   2. Yes, allow all edits during this session        │
│      (shift+tab)                                     │
│   3. No, and tell Claude what to do differently (esc)│
╰──────────────────────────────────────────────────────╯
"""
CODEX_HOOKS = """
  Hooks need review

  1 hook is new or changed.
  Hooks can run outside the sandbox after you trust
  them.

› 1. Review hooks
  2. Trust all and continue
  3. Continue without trusting (hooks won't run)

  enter confirm · esc skip
"""
CODEX_IDLE = """
  /review - review any changes and find issues

› Ask Codex to do anything

  GPT-6.1-Sol high · ~/projects/demo
  ← for agents             ⚠ 2 warnings · f2 to view
"""
SHELL_YN = "$ rm -i notes.txt\nremove notes.txt? (y/n) "


class TestPrompts(unittest.TestCase):
    def test_parse_real_shapes(self):
        p = phone.parse_prompt(CLAUDE_TRUST)
        self.assertEqual((p["kind"], p["cursor"], p["question"]), ("menu", 0, "Is this a project you created or one you trust?"))
        self.assertEqual([(o["label"], o["num"]) for o in p["options"]], [("No, exit", None), ("Yes, I trust this folder", None)])
        p = phone.parse_prompt(CLAUDE_EDIT)
        self.assertEqual(p["question"], "Do you want to make this edit to app.py?")
        self.assertEqual([o["label"] for o in p["options"]], ["Yes", "Yes, allow all edits during this session (shift+tab)",
                                                              "No, and tell Claude what to do differently (esc)"])
        p = phone.parse_prompt(CODEX_HOOKS)
        self.assertEqual((p["question"], p["cursor"]), ("Hooks need review", 0))
        self.assertEqual([o["num"] for o in p["options"]], [1, 2, 3])
        y = phone.parse_prompt(SHELL_YN)
        self.assertEqual((y["kind"], [o["label"] for o in y["options"]]), ("yn", ["Yes", "No"]))
        self.assertIsNone(phone.parse_prompt(CODEX_IDLE))              # Codex's "› Ask Codex…" input isn't a menu
        self.assertIsNone(phone.parse_prompt(TERMINAL))                # a menu far up in the scrollback is stale
        self.assertIsNone(phone.parse_prompt(""))
        self.assertEqual(phone.parse_prompt(CODEX_HOOKS)["sig"], phone.parse_prompt("old output\n" + CODEX_HOOKS)["sig"])
        self.assertNotEqual(phone.parse_prompt(CODEX_HOOKS)["sig"], phone.parse_prompt(CLAUDE_EDIT)["sig"])

    def test_option_keys(self):
        trust, edit, yn = (phone.parse_prompt(x) for x in (CLAUDE_TRUST, CLAUDE_EDIT, SHELL_YN))
        self.assertEqual(phone.option_keys(trust, 1), ["down", "enter"])      # unnumbered: arrows from the cursor + Enter
        self.assertEqual(phone.option_keys(trust, 0), ["enter"])
        self.assertEqual(phone.option_keys({**trust, "cursor": 1}, 0), ["up", "enter"])
        self.assertEqual(phone.option_keys(edit, 2), ["3"])                   # numbered: the digit selects
        self.assertEqual(phone.option_keys(yn, 0), ["y"])
        self.assertEqual(phone.option_keys(yn, 1, in_tui=False), ["n", "enter"])

    def test_chrome_is_trimmed(self):
        body = phone.clean_lines(CLAUDE_EDIT, 20)
        for chrome in ("│", "╭", "╰", "─"):
            self.assertNotIn(chrome, body)
        self.assertIn("Do you want to make this edit to app.py?", body)
        self.assertIn('12 +   return {"ok": True}', body)
        self.assertEqual(phone.clean_lines("  ▣  Build · 42m 29s   ▄\n  ┃ done ┃\n  ⠋\n"), "▣  Build · 42m 29s\n  done")


class TestInteractive(CardBase):
    def test_numbered_menu_card(self):
        self.term = CODEX_HOOKS
        card, mid = self.open_card("🔵 opencode · demo")
        self.assertTrue(card["text"].startswith("🟡 Needs you"))
        self.assertIn("❓ <b>Hooks need review</b>", card["text"])
        self.assertEqual(labels(card), [["▸ 1. Review hooks"], ["2. Trust all and continue"],
                                        ["3. Continue without trusting (hooks won't run)"], ["↑", "↓", "⏎", "Esc"],
                                        ["1", "2", "3"], ["💬 Message", "🔄 Refresh", "📺 Live"], ["📜 More", "⬅ Back"]])
        self.assertTrue(all(len(d.encode()) <= 64 for d in all_callback_data(card)))
        n = len(self.edits(mid))
        self.assertEqual(self.press(data_for(card, "3. Continue without trusting (hooks won't run)"), mid),
                         "✓ Continue without trusting (hooks won't run)")
        self.assertEqual(self.prompts[-1], ("demo", "send-keys", "w1:p1", "3"))
        self.assertEqual(len(self.edits(mid)), n + 1)                    # refreshed after the key
        self.assertEqual(self.press(data_for(card, "2"), mid), "Sent 2")
        self.assertEqual(self.prompts[-1], ("demo", "send-keys", "w1:p1", "2"))
        self.assertEqual(self.press(data_for(card, "↓"), mid), "Sent ↓")
        self.assertEqual(self.prompts[-1], ("demo", "send-keys", "w1:p1", "down"))
        ref = phone.ref_of(phone.lookup(mid))
        self.assertEqual(self.press(f"g:{ref}:20:rm", mid), "That button is no longer active")
        self.assertEqual(self.prompts[-1], ("demo", "send-keys", "w1:p1", "down"))

    def test_unnumbered_menu_and_changed_prompt(self):
        self.term = CLAUDE_TRUST
        card, mid = self.open_card("🔵 opencode · demo")
        self.assertEqual(labels(card)[:3], [["▸ No, exit"], ["Yes, I trust this folder"], ["↑", "↓", "⏎", "Esc"]])
        self.press(data_for(card, "Yes, I trust this folder"), mid)
        self.assertEqual(self.prompts[-1], ("demo", "send-keys", "w1:p1", "down", "enter"))
        self.term = CLAUDE_EDIT                                         # the screen moved on
        n = len(self.prompts)
        self.assertEqual(self.press(data_for(card, "▸ No, exit"), mid), "That prompt has changed; here's the latest")
        self.assertEqual(len(self.prompts), n)
        self.assertEqual(labels(self.edits(mid)[-1])[0], ["▸ 1. Yes"])

    def test_blocked_alert_offers_the_menu(self):
        self.term = CLAUDE_EDIT
        self.bridge.watch_once(now=1000)
        self.set_status("demo", "blocked")
        self.bridge.watch_once(now=1005)
        alert, mid = self.fake.sent()[-1], self.fake.last_id()
        self.assertIn("❓ Do you want to make this edit to app.py?", alert["text"])
        self.assertEqual(labels(alert)[0], ["▸ 1. Yes"])
        self.assertEqual(labels(alert)[-1], ["📋 Card", "📜 More"])
        self.assertNotIn(["Continue", "Yes", "No", "Show more"], labels(alert))   # text replies would break a menu
        self.press(data_for(alert, "▸ 1. Yes"), mid)
        self.assertEqual(self.prompts[-1], ("demo", "send-keys", "w1:p1", "1"))
        self.press(data_for(alert, "📜 More"), mid)
        self.assertTrue(self.fake.sent()[-1]["text"].startswith("📜 <b>opencode</b> · more output"))

    def test_shell_and_starting_panes(self):
        self.agent_list += [
            {"session": "demo", "id": "w1:p2", "terminal": "term_s", "name": "", "status": "unknown", "agent": False,
             "proc": "zsh", "cwd": "/home/u/projects/demo", "title": ""},
            {"session": "new", "id": "w1:p1", "terminal": "term_n", "name": "", "status": "unknown", "agent": False,
             "proc": "claude", "cwd": "/home/u/projects/new", "title": ""}]
        lst, mid = self.open_list()
        self.assertEqual(labels(lst)[:4], [["⏳ claude · new"], ["🔵 claude · api · api-server"], ["🔵 opencode · demo"],
                                           ["🐚 shell · demo"]])
        self.assertIn("⏳ 1 starting…", lst["text"])
        self.assertIn("🐚 1 shell", lst["text"])
        self.assertEqual([a["id"] for a in phone.list_agents()], ["w1:p1", "w2:p3"])   # alerts ignore shells
        self.press(data_for(lst, "🐚 shell · demo"), mid)
        card = self.edits(mid)[-1]
        self.assertTrue(card["text"].startswith("🐚 Shell"))
        self.assertEqual(labels(card)[0], ["↑", "↓", "⏎", "Esc", "^C"])
        self.assertNotIn(["Continue", "Yes", "No"], labels(card))
        self.press(data_for(card, "⏎"), mid)
        self.assertEqual(self.prompts[-1], ("demo", "pane-send-keys", "w1:p2", "enter"))
        self.press(data_for(card, "^C"), mid)
        self.assertEqual(self.prompts[-1], ("demo", "pane-send-keys", "w1:p2", "ctrl+c"))
        self.press(data_for(card, "💬 Message"), mid)
        self.bridge.handle_update(text_msg("ls -la", reply_to=self.fake.last_id(), mid=97))
        self.assertEqual(self.prompts[-1], ("demo", "pane-run", "w1:p2", "ls -la"))
        self.assertTrue(self.fake.sent()[-1]["text"].startswith("✓ sent to demo · shell"))
        self.assertEqual(self.press(data_for(card, "📺 Live"), mid), "📺 Live for up to 3 minutes")
        self.press(data_for(self.wait_live(mid), "⏸ Stop"), mid)
        # y/n in a shell: the letter, then Enter
        self.term = SHELL_YN
        self.press(data_for(card, "🔄 Refresh"), mid)
        yn = self.edits(mid)[-1]
        self.assertEqual(labels(yn)[:2], [["Yes"], ["No"]])
        self.press(data_for(yn, "Yes"), mid)
        self.assertEqual(self.prompts[-1], ("demo", "pane-send-keys", "w1:p2", "y", "enter"))
        # a pane still starting its agent (e.g. Claude on its trust prompt) gets the same card
        self.term = CLAUDE_TRUST
        lst, mid = self.open_list()
        self.press(data_for(lst, "⏳ claude · new"), mid)
        card = self.edits(mid)[-1]
        self.assertIn("<b>claude</b>\n<i>new · /home/u/projects/new</i>", card["text"])
        self.press(data_for(card, "Yes, I trust this folder"), mid)
        self.assertEqual(self.prompts[-1], ("new", "pane-send-keys", "w1:p1", "down", "enter"))

    def wait_live(self, mid):
        self.assertTrue(self.fake.wait_for(lambda: any("📺 live until" in e["text"] for e in self.edits(mid))))
        return next(e for e in reversed(self.edits(mid)) if "📺 live until" in e["text"])


class TestHerdrCommands(Base):
    def run_capture(self, fn, *args, stdout='{"result": {}}'):
        seen = []

        def fake_run(argv, **kw):
            seen.append([str(a) for a in argv])
            return subprocess.CompletedProcess(argv, 0, stdout, "")
        with mock.patch.object(subprocess, "run", fake_run):
            res = fn(*args)
        return seen, res

    def test_control_argv_and_key_whitelist(self):
        ctl, H = _real["herdr_control"], agents.HERDR
        self.assertEqual(self.run_capture(ctl, "demo", "pane-run", "w1:p2", "-x two words")[0],
                         [[H, "--session", "demo", "pane", "run", "w1:p2", "-x two words"]])
        self.assertEqual(self.run_capture(ctl, "default", "pane-send-keys", "w1:p2", "up", "enter")[0],
                         [[H, "pane", "send-keys", "w1:p2", "up", "enter"]])
        self.assertEqual(self.run_capture(ctl, "demo", "send-keys", "w1:p1", "esc")[0],
                         [[H, "--session", "demo", "agent", "send-keys", "w1:p1", "esc"]])
        self.assertEqual(self.run_capture(ctl, "demo", "prompt", "w1:p1", "hi")[0],
                         [[H, "--session", "demo", "agent", "prompt", "w1:p1", "hi"]])
        with self.assertRaises(ValueError):
            ctl("demo", "pane-send-keys", "w1:p1", "rm -rf")
        with self.assertRaises(ValueError):
            ctl("demo", "pane-close", "w1:p1")
        seen, _ = self.run_capture(_real["agent_read"], "demo", "w1:p2", 50, stdout="hello")
        self.assertEqual(seen[0], [H, "--session", "demo", "pane", "read", "w1:p2", "--source", "recent", "--lines", "50"])

    def test_list_panes_names_shells_and_starting_agents(self):
        snap = {"panes": [
            {"pane_id": "w1:p1", "agent": "codex", "agent_status": "idle", "terminal_id": "t1", "cwd": "/home/u/projects/demo"},
            {"pane_id": "w1:p2", "agent_status": "unknown", "terminal_id": "t2", "cwd": "/home/u/projects/demo"},
            {"pane_id": "w1:p3", "agent_status": "unknown", "terminal_id": "t3", "cwd": "/home/u/projects/demo"}]}
        procs = {"w1:p2": "zsh", "w1:p3": "claude"}
        with mock.patch.object(agents, "herdr_sessions", lambda: [{"name": "demo", "status": "running"},
                                                               {"name": "old", "status": "stopped"}]), \
                mock.patch.object(agents, "snapshot", lambda name: snap), \
                mock.patch.object(phone, "pane_proc", lambda s, p: procs[p]):
            rows = _real["list_panes"](proc=True)
            self.assertEqual([(r["name"], r["status"], r["agent"]) for r in rows],
                             [("codex", "idle", True), ("shell", "shell", False), ("claude", "starting", False)])
            self.assertEqual([r["name"] for r in _real["list_panes"]()], ["codex", "shell", "shell"])   # no process lookups
            phone.list_panes = _real["list_panes"]
            self.assertEqual([r["id"] for r in phone.list_agents()], ["w1:p1"])

    def test_pane_info(self):
        out = json.dumps({"result": {"pane": {"pane_id": "w1:p2", "agent_status": "unknown", "terminal_id": "t2"}}})
        with mock.patch.object(phone, "pane_proc", lambda s, p: "claude"):
            seen, info = self.run_capture(_real["pane_info"], "demo", "w1:p2", stdout=out)
        self.assertEqual(seen[0], [agents.HERDR, "--session", "demo", "pane", "get", "w1:p2"])
        self.assertEqual(info["proc"], "claude")
        self.assertEqual(phone.agent_dict("demo", info)["status"], "starting")


WEEK = """# Studio · 2026-W01
A demo week: a small CLI shipped and a talk drafted.

## This week in 5 lines
- 12 commits to demo-cli
- Released v0.2 with a --json flag
- Fixed a crash on empty input
- Drafted a talk outline
- Read about rate limiting

## Drafts

DRAFT 1 · Ship post · from demo-cli commits 1 to 3 Jan
Needs: [repo link], [screenshot]
Media: Screenshot of the --json output.

X:
```
Shipped demo-cli v0.2 <with> a --json flag & fewer crashes

[repo link]
```

LinkedIn:
```
Shipped demo-cli v0.2 this week.

- a --json flag
- no more crash on empty input
```

Alt hook: `v0.2 is out` → if you want it shorter

---

**DRAFT 2 · Build log · from the api notes**
Needs: [why]
Media: none

X post:

```
Rate limiting the api took one line
```

## Takes for you to write
- Tabs or spaces: write the defence

## Video session (record all of these in one sitting)

**1. I shipped a CLI**
- Hook: I shipped a CLI in a weekend.
- Beats: the problem · the flag · the demo
- End: What would you add?

## Face test

| Post | Type | Goes out with |
| --- | --- | --- |
| Draft 1 · demo-cli | Ship | Demo (screenshot) |
| Draft 2 · api | Build log | Face (short clip) |

Log views in the Sheet.

## Learnt this week
- Token buckets refill at a fixed rate

## What the material was missing
- No screenshots yet.

## Next week
- A new section studio.py might add
"""


class TestStudioFormat(unittest.TestCase):
    def test_parse(self):
        plan = phone.parse_studio(WEEK)
        self.assertEqual((plan["title"], plan["summary"]), ("Studio · 2026-W01", "A demo week: a small CLI shipped and a talk drafted."))
        d1, d2 = plan["drafts"]
        self.assertEqual((d1["num"], d1["template"], d1["source"]), (1, "Ship post", "from demo-cli commits 1 to 3 Jan"))
        self.assertEqual(d1["fields"], {"Needs": "[repo link], [screenshot]", "Media": "Screenshot of the --json output.",
                                        "Alt hook": "`v0.2 is out` → if you want it shorter"})
        self.assertEqual(d1["blocks"], [("X", "Shipped demo-cli v0.2 <with> a --json flag & fewer crashes\n\n[repo link]"),
                                        ("LinkedIn", "Shipped demo-cli v0.2 this week.\n\n- a --json flag\n- no more crash on empty input")])
        self.assertEqual((d2["num"], d2["template"], d2["source"]), (2, "Build log", "from the api notes"))   # bold header
        self.assertEqual(d2["blocks"], [("X post", "Rate limiting the api took one line")])               # blank line before the fence
        self.assertEqual(phone.parse_studio("")["drafts"], [])
        self.assertEqual(phone.studio_messages(phone.parse_studio("just text")), ["🎬 <b>Studio · this week</b>\n\n<i>just text</i>"])

    def test_messages(self):
        msgs = phone.studio_messages(phone.parse_studio(WEEK))
        self.assertEqual(len(msgs), 5)                           # header, 2 drafts, video + face test, the rest
        self.assertTrue(all(len(m) <= 4096 and m.count("<pre>") == m.count("</pre>") for m in msgs))
        head, d1, d2, video, rest = msgs
        self.assertTrue(head.startswith("🎬 <b>Studio · 2026-W01</b>\n\n<i>A demo week: a small CLI shipped and a talk drafted.</i>"))
        self.assertIn("• 12 commits to demo-cli\n• Released v0.2 with a --json flag", head)
        self.assertIn("<i>2 drafts below</i>", head)
        self.assertTrue(d1.startswith("✍️ <b>Draft 1 · Ship post</b>\n<i>from demo-cli commits 1 to 3 Jan</i>\n"
                                      "<b>Needs:</b> [repo link], [screenshot]\n<b>Media:</b> Screenshot of the --json output."))
        x = "Shipped demo-cli v0.2 <with> a --json flag & fewer crashes\n\n[repo link]"
        self.assertIn(f"<b>X</b> · {len(x)} chars\n<pre>Shipped demo-cli v0.2 &lt;with&gt; a --json flag &amp; fewer crashes\n\n[repo link]</pre>", d1)
        self.assertIn("<b>LinkedIn</b>\n<pre>Shipped demo-cli v0.2 this week.\n\n- a --json flag\n- no more crash on empty input</pre>", d1)
        self.assertTrue(d1.endswith("<b>Alt hook:</b> <code>v0.2 is out</code> → if you want it shorter"))
        self.assertIn("<b>X post</b> · 35 chars\n<pre>Rate limiting the api took one line</pre>", d2)
        self.assertTrue(video.startswith("🎥 <b>Video session (record all of these in one sitting)</b>\n<b>1. I shipped a CLI</b>\n"
                                         "• Hook: I shipped a CLI in a weekend."))
        self.assertIn("🧪 <b>Face test</b>\n<i>Post · Type · Goes out with</i>\n• <b>Draft 1 · demo-cli</b> · Ship · Demo (screenshot)", video)
        self.assertIn("Log views in the Sheet.", video)
        self.assertEqual(rest, "💭 <b>Takes for you to write</b>\n• Tabs or spaces: write the defence\n\n"
                               "📚 <b>Learnt this week</b>\n• Token buckets refill at a fixed rate\n\n"
                               "🕳 <b>What the material was missing</b>\n• No screenshots yet.\n\n"
                               "📝 <b>Next week</b>\n• A new section studio.py might add")

    def test_long_drafts_stay_within_limits(self):
        long = WEEK.replace("- no more crash on empty input", "\n".join(f"- point {i} & more <detail>" for i in range(400)))
        msgs = phone.studio_messages(phone.parse_studio(long))
        self.assertGreater(len(msgs), 5)
        for m in msgs:
            self.assertLessEqual(len(m), 4096)
            self.assertEqual(m.count("<pre>"), m.count("</pre>"))
        joined = "".join(msgs)
        self.assertIn("point 0 &amp; more &lt;detail&gt;", joined)
        self.assertIn("point 399 &amp; more", joined)


class TestStudio(Base):
    def setUp(self):
        super().setUp()
        self.write_cfg(chat_id=ME)
        self.weeks = self.tmp / "content-engine/weeks"
        self.weeks.mkdir(parents=True)

    def write_week(self, name="2026-W01.md", text=WEEK, age=60):
        path = self.weeks / name
        path.write_text(text)
        t = time.time() - age
        os.utime(path, (t, t))
        return path

    def test_command_runs_once_and_delivers(self):
        release = threading.Event()

        def run():
            release.wait(10)
            return {"ok": True, "path": str(self.write_week(age=0))}
        phone.run_studio = run
        self.bridge.check_studio()                              # set up (empty folder)
        self.bridge.handle_update(text_msg("/studio"))
        self.assertEqual(self.fake.sent()[-1]["text"], "✍️ Writing this week's drafts… (about a minute)")
        self.bridge.handle_update(text_msg("/studio"))
        self.assertIn("Already writing", self.fake.sent()[-1]["text"])
        self.bridge.check_studio()                              # the automatic check waits for the run
        release.set()
        self.assertTrue(self.fake.wait_for(lambda: len(self.fake.sent()) == 7))
        texts = [p["text"] for p in self.fake.sent()[2:]]
        self.assertTrue(texts[0].startswith("🎬 <b>Studio · 2026-W01</b>"))
        self.assertTrue(texts[1].startswith("✍️ <b>Draft 1 · Ship post</b>"))
        self.assertTrue(self.fake.wait_for(lambda: "2026-W01.md" in (phone.load_state().get("studio") or {})))
        self.bridge.check_studio(now=time.time() + 60)             # same file, same mtime: not again
        self.assertEqual(len(self.fake.sent()), 7)
        self.assertTrue(self.fake.wait_for(lambda: not self.bridge.studio_lock.locked()))

    def test_command_failure(self):
        phone.run_studio = lambda: {"ok": False, "error": "claude failed: <timeout>"}
        self.bridge.handle_update(text_msg("/studio"))
        self.assertTrue(self.fake.wait_for(lambda: "Studio didn't finish" in self.fake.sent()[-1]["text"]))
        self.assertIn("claude failed: &lt;timeout&gt;", self.fake.sent()[-1]["text"])
        self.assertTrue(self.fake.wait_for(lambda: not self.bridge.studio_lock.locked()))

    def test_automatic_delivery(self):
        b = self.bridge
        self.write_week("2025-W52.md")
        b.check_studio()                                        # first run: existing weeks aren't new
        self.assertEqual(self.fake.sent(), [])
        self.write_week("2026-W01.md", age=2)                    # still being written
        b.check_studio()
        self.assertEqual(self.fake.sent(), [])
        self.set_focus(running=True)
        self.write_week("2026-W01.md", age=60)
        b.check_studio()
        self.assertEqual(self.fake.sent(), [])                  # held while focusing
        self.set_focus(running=False)
        b.check_studio()
        self.assertEqual(len(self.fake.sent()), 5)
        b.check_studio()
        phone.Bridge(phone.load_config()).check_studio()         # restart: not again
        self.assertEqual(len(self.fake.sent()), 5)
        self.write_week("2026-W01.md", WEEK.replace("12 commits", "13 commits"), age=30)   # re-run: changed
        b.check_studio()
        self.assertEqual(len(self.fake.sent()), 10)
        self.assertIn("13 commits", self.fake.sent()[5]["text"])
        self.write_week("2025-W30.md", age=40 * 86400)          # an old week appearing (state lost): ignored
        b.check_studio()
        self.assertEqual(len(self.fake.sent()), 10)

    def test_real_run_studio(self):
        studio = self.tmp / "content-engine/studio.py"
        self.assertFalse(_real["run_studio"]()["ok"])           # no script
        studio.write_text("# demo\n")
        out = self.write_week()
        seen = []

        def fake_run(argv, **kw):
            seen.append(([str(a) for a in argv], kw.get("cwd")))
            return subprocess.CompletedProcess(argv, 0, f"progress\n{out}\n", "")
        with mock.patch.object(subprocess, "run", fake_run):
            self.assertEqual(_real["run_studio"](), {"ok": True, "path": str(out)})
        self.assertTrue(seen[0][0][0].endswith("python3"))
        self.assertEqual(seen[0][0][1:], [str(studio)])
        self.assertEqual(seen[0][1], str(self.tmp / "content-engine"))
        with mock.patch.object(subprocess, "run", lambda argv, **kw: subprocess.CompletedProcess(argv, 1, "", "claude failed: x")):
            self.assertEqual(_real["run_studio"](), {"ok": False, "error": "claude failed: x"})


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
        self.assertTrue(alert["text"].startswith(f"🟡 <b>{a['name']}</b> needs you\n<i>{a['session']}"))
        self.assertIn("<pre>", alert["text"])
        self.assertNotIn("\x1b", alert["text"])
        self.assertLessEqual(len(alert["text"]), 4096)
        self.assertEqual(alert["info"], {"session": a["session"], "agent": a["id"], "terminal": a["terminal"], "name": a["name"]})
        self.assertEqual(info["terminal_id"], a["terminal"])


if __name__ == "__main__":
    unittest.main()
