#!/usr/bin/python3 -I
"""Window memory storage: keeps the window-memory KWin script's layout on disk.

KWin scripts can't write files, so the script sends its snapshot here over the session bus as one JSON
string and asks for it back when KWin starts. Everything about matching and restoring lives in the script
(~/.local/share/kwin/scripts/window-memory); this service only stores and serves the text.

  org.adot.WindowMemory  /org/adot/WindowMemory  org.adot.WindowMemory
    Save(s json) -> b   store the snapshot (written only when it changed)
    Load()       -> s   the last snapshot, or "" if there is none

The file holds window titles, so it stays private: ~/.local/state/window-memory/windows.json, mode 600.
"""
import ctypes, json, os, signal
from pathlib import Path

import dbus, dbus.service
from dbus.mainloop.glib import DBusGMainLoop

NAME, PATH, IFACE = "org.adot.WindowMemory", "/org/adot/WindowMemory", "org.adot.WindowMemory"
STATE = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state") / "window-memory"
FILE = STATE / "windows.json"
MAX_BYTES = 1 << 20     # a snapshot is a few KB; refuse anything absurd


class Store(dbus.service.Object):
    def __init__(self, bus):
        super().__init__(bus, PATH)
        try:
            self.text = FILE.read_text()
        except OSError:
            self.text = ""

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
        STATE.mkdir(parents=True, exist_ok=True, mode=0o700)
        tmp = FILE.with_suffix(".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write(text)
        os.replace(tmp, FILE)
        self.text = text
        return True

    @dbus.service.method(IFACE, in_signature="", out_signature="s")
    def Load(self):
        return self.text


def main():
    DBusGMainLoop(set_as_default=True)
    bus = dbus.SessionBus()
    name = dbus.service.BusName(NAME, bus, do_not_queue=True)   # noqa: F841 (keeps the name)
    Store(bus)
    # Run GLib's main loop straight from libglib (already loaded by dbus-python): importing gi for it
    # would cost ~11 MB. Writes are atomic, so SIGTERM/SIGINT can simply end the process.
    signal.signal(signal.SIGINT, signal.SIG_DFL)
    glib = ctypes.CDLL("libglib-2.0.so.0")
    glib.g_main_loop_new.restype = ctypes.c_void_p
    glib.g_main_loop_run.argtypes = [ctypes.c_void_p]
    glib.g_main_loop_run(glib.g_main_loop_new(None, False))


if __name__ == "__main__":
    main()
