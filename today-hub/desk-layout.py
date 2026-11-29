#!/usr/bin/python3 -I
"""Save and restore desktop widget layouts (Plasma keeps one per desktop and screen resolution).

  desk-layout list                 saved layouts
  desk-layout save NAME            remember every desktop's widget positions now
  desk-layout restore NAME         put them back (restarts plasmashell for a moment)

Plasma rewrites its layout file from memory, so restoring stops plasmashell, writes the saved
positions and starts it again. It refuses if apps launched from widgets still live inside
plasmashell's process group (they would close with it).
"""
import json, re, subprocess, sys, time
from pathlib import Path

HOME = Path.home()
RC = HOME / ".config/plasma-org.kde.plasma.desktop-appletsrc"
STORE = HOME / ".config/today-hub/desk-layouts.json"
CGROUP = Path("/sys/fs/cgroup/user.slice/user-1000.slice/user@1000.service/session.slice/plasma-plasmashell.service/cgroup.procs")
SAFE = {"plasmashell", "inotifywait", "kioworker", "notify-send"}


def parse_rc(text):
    """-> ({containment: {key: value}} for ItemGeometries*, {containment: {applet id: plugin}})"""
    geo, plugins, cur = {}, {}, None
    for line in text.splitlines():
        m = re.match(r"^\[(.*)\]$", line)
        if m:
            cur = m.group(1); continue
        if not cur or "=" not in line:
            continue
        key, val = line.split("=", 1)
        if re.fullmatch(r"Containments\]\[\d+", cur) and key.startswith("ItemGeometries") and val:
            geo.setdefault(cur.split("][")[1], {})[key] = val
        m = re.fullmatch(r"Containments\]\[(\d+)\]\[Applets\]\[(\d+)", cur)
        if m and key == "plugin":
            plugins.setdefault(m.group(1), {})[m.group(2)] = val
    return geo, plugins


def read_geometries():
    """Positions keyed by widget type (plugin), not applet id, so removing and re-adding a widget still restores."""
    geo, plugins = parse_rc(RC.read_text())
    out = {}
    for cid, keys in geo.items():
        for key, val in keys.items():
            items = []
            for part in filter(None, val.split(";")):
                aid, g = part.split(":", 1)
                plugin = plugins.get(cid, {}).get(aid.replace("Applet-", ""))
                if plugin:
                    items.append([plugin, g])
            out.setdefault(cid, {})[key] = items
    return out


def write_geometries(saved):
    text = RC.read_text()
    _, plugins = parse_rc(text)
    lines, cur = text.split("\n"), None
    for i, line in enumerate(lines):
        m = re.match(r"^\[(.*)\]$", line)
        if m:
            cur = m.group(1); continue
        if cur and re.fullmatch(r"Containments\]\[\d+", cur) and "=" in line:
            cid, key = cur.split("][")[1], line.split("=", 1)[0]
            if key not in saved.get(cid, {}):
                continue
            free = {}                                  # plugin -> current applet ids, in order
            for aid, plugin in plugins.get(cid, {}).items():
                free.setdefault(plugin, []).append(aid)
            parts = []
            for plugin, g in saved[cid][key]:
                if free.get(plugin):
                    parts.append(f"Applet-{free[plugin].pop(0)}:{g}")
            lines[i] = f"{key}={';'.join(parts)};"
    RC.write_text("\n".join(lines))


def unsafe_processes():
    try:
        pids = CGROUP.read_text().split()
    except OSError:
        return []
    names = []
    for pid in pids:
        try:
            names.append(Path(f"/proc/{pid}/comm").read_text().strip())
        except OSError:
            pass
    return [n for n in names if n not in SAFE]


def load():
    try:
        return json.loads(STORE.read_text())
    except (OSError, ValueError):
        return {}


def main(argv):
    cmd = argv[0] if argv else "list"
    store = load()
    if cmd == "list":
        for name, v in store.items():
            print(f"{name}  (saved {v.get('saved', '?')})")
        return 0 if store else print("no saved layouts yet: desk-layout save NAME") or 0
    if cmd == "save" and len(argv) == 2:
        store[argv[1]] = {"saved": time.strftime("%Y-%m-%d %H:%M"), "geometries": read_geometries()}
        STORE.parent.mkdir(parents=True, exist_ok=True)
        STORE.write_text(json.dumps(store, indent=2))
        print(f"saved '{argv[1]}'")
        return 0
    if cmd == "restore" and len(argv) == 2:
        if argv[1] not in store:
            print(f"no layout named '{argv[1]}'"); return 1
        bad = unsafe_processes()
        if bad:
            print("not restarting Plasma: these were opened from widgets and would close with it: " + ", ".join(sorted(set(bad))))
            return 1
        subprocess.run(["systemctl", "--user", "stop", "plasma-plasmashell.service"], check=True)
        try:
            write_geometries(store[argv[1]]["geometries"])
        finally:
            subprocess.run(["systemctl", "--user", "start", "plasma-plasmashell.service"], check=True)
        print(f"restored '{argv[1]}'")
        return 0
    print(__doc__); return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
