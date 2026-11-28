#!/usr/bin/python3 -I
"""Do Not Disturb while a Focus session runs.

Plasma keeps a notification inhibition only while the D-Bus client that asked for it stays connected,
so this process takes the inhibition, watches ~/.local/state/today-hub/focus.json, and exits (which
releases it) once the focus session is paused, finished or switched to a break.
Started by hub.py whenever the timer state changes; only one copy runs at a time.
"""
import fcntl, json, time
from pathlib import Path

import dbus

STATE = Path.home() / ".local/state/today-hub"


def focusing():
    try:
        st = json.loads((STATE / "focus.json").read_text())
        return st.get("mode") == "focus" and bool(st.get("running"))
    except Exception:
        return False


def main():
    STATE.mkdir(parents=True, exist_ok=True)
    lock = open(STATE / "focus-dnd.lock", "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        return                                   # another copy already holds DND
    if not focusing():
        return
    bus = dbus.SessionBus()
    notif = dbus.Interface(bus.get_object("org.freedesktop.Notifications", "/org/freedesktop/Notifications"),
                           "org.freedesktop.Notifications")
    cookie = notif.Inhibit("com.adot.focus", "Focus session", dbus.Dictionary({}, signature="sv"))
    try:
        while focusing():
            time.sleep(2)
    finally:
        try:
            notif.UnInhibit(cookie)
        except Exception:
            pass


if __name__ == "__main__":
    main()
