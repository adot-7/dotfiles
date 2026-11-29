#!/usr/bin/python3 -I
"""Meta+Shift+N voice note, straight to the Inbox and the Sheet.

First press: start recording (a notification says so). Second press: stop, transcribe offline with
Handy (well under a second), and save the note. Start speaking with "idea", "video idea", "win" or
"learned" to set the type; the rest is saved exactly as transcribed. Recordings stop by themselves
after 10 minutes. Run by today-voice-note.service (bound by the today-shortcuts KWin script).
"""
import json, os, re, subprocess, time, urllib.parse
from pathlib import Path

HERE = Path(__file__).resolve().parent
RUN = Path(os.environ.get("XDG_RUNTIME_DIR", "/tmp"))
WAV = RUN / "today-voice-note.wav"
NID = RUN / "today-voice-note.nid"                # notification id, so each step replaces the last one
UNIT = "today-voice-rec"
PYTHON = str(HERE / ".venv/bin/python") if (HERE / ".venv/bin/python").exists() else "/usr/bin/python3"
KINDS = [("video idea", "video idea"), ("idea", "idea"), ("win", "win"), ("learning", "learning"),
         ("learned", "learning"), ("til", "learning"), ("log", "log")]


def notify(title, body="", icon="audio-input-microphone", urgency="normal", timeout=None):
    args = ["notify-send", "-a", "Voice note", "-i", icon, "-u", urgency, "-p",
            "-h", "string:x-kde-origin-name:Voice note"]
    if timeout is not None:
        args += ["-t", str(timeout)]
    try:
        old = NID.read_text().strip()
        if old:
            args += ["-r", old]
    except OSError:
        pass
    r = subprocess.run(args + [title, body], capture_output=True, text=True)
    if r.stdout.strip():
        NID.write_text(r.stdout.strip())


def sound(name):
    subprocess.Popen(["canberra-gtk-play", "-i", name], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def recording():
    return subprocess.run(["systemctl", "--user", "is-active", "--quiet", UNIT]).returncode == 0


def leading_kind(text):
    """Same rule as the sticky note: a leading keyword sets the type and is dropped; nothing else changes."""
    s = text.lstrip()
    low = s.lower()
    for word, kind in KINDS:
        if low.startswith(word) and (len(low) == len(word) or not low[len(word)].isalnum()):
            return kind, re.sub(r"^[\s:,.;!?\-–—]+", "", s[len(word):])
    return "log", s


def start():
    WAV.unlink(missing_ok=True)
    NID.unlink(missing_ok=True)
    subprocess.run(["systemctl", "--user", "reset-failed", UNIT], capture_output=True)
    r = subprocess.run(["systemd-run", "--user", "--unit", UNIT, "--collect", "-q",
                        "-p", "RuntimeMaxSec=600", "-p", "KillSignal=SIGINT",
                        "pw-record", "--rate", "16000", "--channels", "1", "--format", "s16", str(WAV)],
                       capture_output=True, text=True)
    if r.returncode != 0:
        notify("Couldn't start recording", r.stderr.strip()[-200:], icon="dialog-error")
        return
    sound("device-added")
    notify("Recording…", "Press Meta+Shift+N again to save it to your notes", urgency="critical", timeout=0)


def stop():
    subprocess.run(["systemctl", "--user", "stop", UNIT], capture_output=True)   # SIGINT: pw-record finishes the file
    sound("device-removed")
    for _ in range(20):
        if not recording():
            break
        time.sleep(0.1)
    if not WAV.exists() or WAV.stat().st_size < 16000:          # under half a second of audio
        notify("Nothing recorded", icon="audio-input-microphone-muted", timeout=3000)
        WAV.unlink(missing_ok=True)
        return
    notify("Transcribing…", timeout=0)
    try:
        r = subprocess.run(["handy", "-f", str(WAV), "--json"], capture_output=True, text=True, timeout=300)
        line = next((l for l in reversed(r.stdout.splitlines()) if l.startswith("{")), "{}")
        text = (json.loads(line).get("text") or "").strip()
    except (subprocess.SubprocessError, OSError, ValueError) as e:
        notify("Couldn't transcribe", e.__class__.__name__, icon="dialog-error", timeout=8000)
        return
    finally:
        WAV.unlink(missing_ok=True)
    if not text:
        notify("Didn't catch any words", icon="audio-input-microphone-muted", timeout=4000)
        return
    kind, entry = leading_kind(text)
    if not entry.strip():
        notify("Only heard the type", f"“{text}”", icon="dialog-warning", timeout=6000)
        return
    q = urllib.parse.quote
    try:
        r = subprocess.run([PYTHON, "-I", str(HERE / "hub.py"), "note", q(kind), q(entry), q("voice note")],
                           capture_output=True, text=True, timeout=30)
        res = json.loads(r.stdout.strip().splitlines()[-1])
    except Exception as e:
        res = {"ok": False, "error": e.__class__.__name__}
    if res.get("ok"):
        notify(f"Saved as {kind}", entry, icon="document-save", timeout=6000)
        # send the Sheet row now: background senders would be stopped with this service
        subprocess.run([PYTHON, "-I", str(HERE / "hub.py"), "sheet-flush"], capture_output=True, timeout=60)
    else:
        notify("Couldn't save the note", f"{res.get('error', '')}\n“{text}”", icon="dialog-error", timeout=0)


if __name__ == "__main__":
    stop() if recording() else start()
