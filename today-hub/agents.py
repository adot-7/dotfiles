#!/usr/bin/env python3
"""Backend for the Agents board widget. Prints JSON.

sessions:   every herdr session; running ones list their panes (folder, agent, status)
standalone: claude / codex processes running outside herdr
Each agent gets stats from its own session log:
  Claude Code  ~/.claude/projects/<encoded cwd>/<session>.jsonl  (usage on the latest reply)
  Codex        ~/.codex/sessions/**/rollout-*.jsonl              (token_count events)
"""
import json, os, re, subprocess, time
from pathlib import Path

HOME = Path.home()
HERDR = str(HOME / ".local/bin/herdr")          # Plasma's PATH doesn't include ~/.local/bin
AGENT_NAMES = {"claude", "codex", "gemini", "aider", "opencode", "goose"}


def run(args, timeout=4):
    try:
        return subprocess.run(args, capture_output=True, text=True, timeout=timeout).stdout
    except Exception:
        return ""


def short(path):
    return ("~" + path[len(str(HOME)):]) if path and path.startswith(str(HOME)) else (path or "")


def project(path):
    return os.path.basename(path.rstrip("/")) if path and path.rstrip("/") != str(HOME) else "~"


def tail_lines(path, max_bytes=400_000):
    with open(path, "rb") as f:
        f.seek(0, 2); size = f.tell(); f.seek(max(0, size - max_bytes))
        return f.read().decode(errors="ignore").splitlines()


# ---------- per-agent stats from session logs ----------
def claude_stats(cwd):
    d = HOME / ".claude/projects" / re.sub(r"[/.]", "-", cwd)
    files = sorted(d.glob("*.jsonl"), key=lambda p: p.stat().st_mtime, reverse=True) if d.is_dir() else []
    if not files:
        return {}
    f = files[0]
    for line in reversed(tail_lines(f)):
        if '"usage"' not in line:
            continue
        try:
            m = json.loads(line).get("message") or {}
        except Exception:
            continue
        u = m.get("usage") or {}
        ctx = u.get("input_tokens", 0) + u.get("cache_read_input_tokens", 0) + u.get("cache_creation_input_tokens", 0)
        window = 1_000_000 if ctx > 200_000 or "1m" in (m.get("model") or "") else 200_000
        return {"model": (m.get("model") or "").replace("claude-", ""), "context": ctx, "window": window,
                "contextPct": round(100 * ctx / window), "idleSec": int(time.time() - f.stat().st_mtime)}
    return {"idleSec": int(time.time() - f.stat().st_mtime)}


_codex_index = None
def codex_stats(cwd):
    global _codex_index
    if _codex_index is None:                       # newest rollout file per cwd (files from the last 3 days)
        _codex_index, cutoff = {}, time.time() - 3 * 86400
        root = HOME / ".codex/sessions"
        for f in sorted(root.glob("*/*/*/rollout-*.jsonl"), key=lambda p: p.stat().st_mtime) if root.is_dir() else []:
            if f.stat().st_mtime < cutoff:
                continue
            try:
                with open(f) as fh:
                    meta = json.loads(fh.readline()).get("payload") or {}
                _codex_index[meta.get("cwd")] = f
            except Exception:
                pass
    f = _codex_index.get(cwd)
    if not f:
        return {}
    out = {"idleSec": int(time.time() - f.stat().st_mtime)}
    for line in reversed(tail_lines(f)):
        if '"token_count"' not in line:
            continue
        try:
            info = (json.loads(line).get("payload") or {}).get("info") or {}
        except Exception:
            continue
        last, total, window = info.get("last_token_usage") or {}, info.get("total_token_usage") or {}, info.get("model_context_window") or 0
        ctx = last.get("input_tokens", 0)
        out.update({"context": ctx, "window": window, "contextPct": round(100 * ctx / window) if window else None,
                    "total": total.get("total_tokens")})
        break
    return out


def stats_for(agent, cwd):
    if not cwd:
        return {}
    if agent == "claude":
        return claude_stats(cwd)
    if agent == "codex":
        return codex_stats(cwd)
    return {}


# ---------- herdr ----------
def herdr_sessions():
    out = []
    for line in run([HERDR, "session", "list"]).splitlines()[1:]:
        parts = line.split()
        if len(parts) >= 2:
            out.append({"name": parts[0], "status": parts[1], "panes": [], "tabs": 0})
    return out


def snapshot(name):
    args = [HERDR, "api", "snapshot"] if name == "default" else [HERDR, "--session", name, "api", "snapshot"]
    try:
        d = json.loads(run(args, timeout=5))
    except Exception:
        return None
    if "error" in d:
        return None
    r = d.get("result", d)
    return r.get("snapshot", r)


def attached_sessions():
    """Session names that have an interactive herdr client open in a terminal."""
    names = set()
    for p in Path("/proc").iterdir():
        if not p.name.isdigit():
            continue
        try:
            if (p / "comm").read_text().strip() != "herdr":
                continue
            args = [a.decode(errors="ignore") for a in (p / "cmdline").read_bytes().split(b"\0") if a]
            if "server" in args or not os.readlink(p / "fd/0").startswith("/dev/pts/"):
                continue
        except Exception:
            continue
        name = "default"
        if "attach" in args and args.index("attach") + 1 < len(args):
            name = args[args.index("attach") + 1]
        for flag in ("--session", "-s"):
            if flag in args and args.index(flag) + 1 < len(args):
                name = args[args.index(flag) + 1]
        names.add(name)
    return names


# ---------- agents outside herdr ----------
def proc_parent(pid):
    try:
        return int(Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[1]), Path(f"/proc/{pid}/comm").read_text().strip()
    except Exception:
        return 0, ""


def inside_herdr(pid):
    for _ in range(40):
        pid, comm = proc_parent(pid)
        if comm.startswith("herdr"):
            return True
        if pid <= 1:
            return False
    return False


def standalone_agents():
    found = {}
    clk = os.sysconf("SC_CLK_TCK"); uptime = float(Path("/proc/uptime").read_text().split()[0])
    for p in Path("/proc").iterdir():
        if not p.name.isdigit():
            continue
        try:
            cmd = (p / "cmdline").read_bytes().split(b"\0")
            a0 = os.path.basename(cmd[0].decode(errors="ignore")); a1 = os.path.basename(cmd[1].decode(errors="ignore")) if len(cmd) > 1 else ""
        except Exception:
            continue
        name = a0 if a0 in AGENT_NAMES else (a1 if a0 in ("node", "bun") and a1 in AGENT_NAMES else None)
        if not name or inside_herdr(int(p.name)):
            continue
        try:                                   # interactive agents only: skip background daemons (e.g. codex app-server)
            if not os.readlink(p / "fd/0").startswith("/dev/pts/"):
                continue
        except Exception:
            continue
        try:
            cwd = os.readlink(p / "cwd"); start = int((p / "stat").read_text().rsplit(")", 1)[1].split()[19]) / clk
        except Exception:
            continue
        key = (name, cwd)
        if key not in found:
            found[key] = {"agent": name, "pid": int(p.name), "cwd": short(cwd), "project": project(cwd),
                          "minutes": int((uptime - start) / 60), **stats_for(name, cwd)}
    for a in found.values():
        a["status"] = "working" if a.get("idleSec", 9999) < 45 else "idle"
    return sorted(found.values(), key=lambda a: a.get("idleSec", 9999))


# ---------- usage limits (via CodexBar's CLI, cached) ----------
CODEXBAR = HOME / ".local/share/codexbar-plasma/cli/current/codexbar"
USAGE_CACHE = HOME / ".cache/today-hub/usage.json"


def usage(force=False):
    USAGE_CACHE.parent.mkdir(parents=True, exist_ok=True)
    if not force and USAGE_CACHE.exists() and time.time() - USAGE_CACHE.stat().st_mtime < 180:
        return json.loads(USAGE_CACHE.read_text())
    out = []
    for prov, label in (("claude", "Claude"), ("codex", "Codex")):
        try:
            raw = subprocess.run([str(CODEXBAR), "usage", "--provider", prov, "--json"],
                                 capture_output=True, text=True, timeout=40).stdout
            e = json.loads(raw)[0]
        except Exception:
            continue
        u, pace, labels = e.get("usage") or {}, e.get("pace") or {}, e.get("rateWindowLabels") or {}
        windows = []
        for key in ("primary", "secondary"):
            w = u.get(key) or {}
            if w.get("usedPercent") is None:
                continue
            p = pace.get(key) or {}
            mins = w.get("windowMinutes") or 0
            windows.append({"label": labels.get(key) or ("5h" if mins == 300 else "Week" if mins == 10080 else f"{mins // 60}h"),
                            "used": w.get("usedPercent"), "resetsAt": w.get("resetsAt"),
                            "willLast": p.get("willLastToReset"), "delta": p.get("deltaPercent")})
        if windows:                                   # account e-mail etc. are deliberately not passed on
            out.append({"provider": label, "windows": windows})
    USAGE_CACHE.write_text(json.dumps(out))
    return out


# ---------- recent conversations (resume) ----------
def first_prompt(texts):
    for t in texts:
        t = (t or "").strip()
        if t and not t.startswith(("<", "Caveat:", "# AGENTS.md", "Base directory for this skill", "<environment_context")):
            return t.replace("\n", " ")[:140]
    return ""


def claude_recent(limit):
    items = []
    files = sorted((HOME / ".claude/projects").glob("*/*.jsonl"), key=lambda p: p.stat().st_mtime, reverse=True)[:limit * 3]
    for f in files:
        cwd, texts = "", []
        try:
            with open(f) as fh:
                for i, line in enumerate(fh):
                    if i > 400 or len(texts) >= 8:
                        break
                    if '"type":"user"' not in line:
                        continue
                    d = json.loads(line)
                    cwd = cwd or d.get("cwd", "")
                    c = (d.get("message") or {}).get("content")
                    texts.append(c if isinstance(c, str) else " ".join(x.get("text", "") for x in c or [] if isinstance(x, dict) and x.get("type") == "text"))
        except Exception:
            continue
        prompt = first_prompt(texts)
        if cwd and prompt:
            items.append({"agent": "claude", "id": f.stem, "cwd": cwd, "short": short(cwd), "project": project(cwd),
                          "prompt": prompt, "ago": int(time.time() - f.stat().st_mtime)})
    return items[:limit]


def codex_recent(limit):
    items = []
    root = HOME / ".codex/sessions"
    files = sorted(root.glob("*/*/*/rollout-*.jsonl"), key=lambda p: p.stat().st_mtime, reverse=True)[:limit * 3] if root.is_dir() else []
    for f in files:
        meta, texts = {}, []
        try:
            with open(f) as fh:
                for i, line in enumerate(fh):
                    if i > 400 or len(texts) >= 10:
                        break
                    d = json.loads(line); p = d.get("payload") or {}
                    if d.get("type") == "session_meta":
                        meta = p
                    elif d.get("type") == "response_item" and p.get("role") == "user":
                        texts += [x.get("text", "") for x in p.get("content") or [] if x.get("type") == "input_text"]
        except Exception:
            continue
        prompt, cwd = first_prompt(texts), meta.get("cwd", "")
        if cwd and prompt and meta.get("id"):
            items.append({"agent": "codex", "id": meta["id"], "cwd": cwd, "short": short(cwd), "project": project(cwd),
                          "prompt": prompt, "ago": int(time.time() - f.stat().st_mtime)})
    return items[:limit]


def recent():
    items = sorted(claude_recent(8) + codex_recent(5), key=lambda x: x["ago"])[:8]
    folders = []
    for it in items:
        if it["cwd"] not in folders:
            folders.append(it["cwd"])
    for base in (HOME / "projects").glob("*/*"):
        if base.is_dir() and not base.name.startswith(".") and str(base) not in folders and len(folders) < 30:
            folders.append(str(base))
    return {"recent": items, "folders": folders}


# ---------- new herdr session in a folder (optionally with an agent) ----------
def new_session(name, folder, agent):
    import re as _re
    name = _re.sub(r"[^A-Za-z0-9_-]", "-", name).strip("-") or "session"
    folder = os.path.expanduser(folder)
    if not os.path.isdir(folder):
        return {"ok": False, "error": f"Folder not found: {folder}"}
    subprocess.Popen(["setsid", "-f", "/usr/bin/ghostty", f"--working-directory={folder}", "-e", HERDR, "--session", name],
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    if agent not in ("claude", "codex"):
        return {"ok": True, "name": name}
    for _ in range(40):                                # wait for the session's first pane to reach a shell prompt
        time.sleep(0.5)
        snap = snapshot(name)
        if snap and snap.get("focused_pane_id"):
            time.sleep(1.5)
            r = subprocess.run([HERDR, "--session", name, "agent", "start", f"{name}-{agent}", "--kind", agent,
                                "--pane", snap["focused_pane_id"]], capture_output=True, text=True, timeout=20)
            return {"ok": r.returncode == 0, "name": name, "error": (r.stderr or "").strip()[:200]}
    return {"ok": False, "name": name, "error": "Session didn't start in time"}


def main():
    import sys
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    if cmd == "usage":
        print(json.dumps(usage(force=len(sys.argv) > 2 and sys.argv[2] == "refresh"))); return
    if cmd == "recent":
        print(json.dumps(recent())); return
    if cmd == "new-session":
        print(json.dumps(new_session(sys.argv[2], sys.argv[3], sys.argv[4] if len(sys.argv) > 4 else ""))); return
    sessions = herdr_sessions()
    attached = attached_sessions()
    for s in sessions:
        s["attached"] = s["name"] in attached
    counts = {"working": 0, "blocked": 0, "idle": 0, "done": 0}
    for s in sessions:
        if s["status"] != "running":
            continue
        snap = snapshot(s["name"])
        if not snap:
            continue
        s["tabs"] = sum(w.get("tab_count") or 0 for w in snap.get("workspaces", []))
        tokens = [w.get("tokens") for w in snap.get("workspaces", []) if w.get("tokens")]
        s["tokens"] = tokens[0] if tokens else None
        for p in snap.get("panes", []):
            cwd = p.get("foreground_cwd") or p.get("cwd") or ""
            agent = p.get("display_agent") or p.get("agent") or ""
            status = p.get("agent_status") or "unknown"
            entry = {"agent": agent or "shell", "status": status if agent else "shell",
                     "cwd": short(cwd), "project": project(cwd), "title": p.get("terminal_title_stripped") or ""}
            if agent:
                entry.update(stats_for(agent.lower(), cwd))
                if status in counts:
                    counts[status] += 1
            s["panes"].append(entry)
    standalone = standalone_agents()
    counts["working"] += sum(a["status"] == "working" for a in standalone)
    counts["idle"] += sum(a["status"] == "idle" for a in standalone)
    sessions.sort(key=lambda s: (s["status"] != "running", s["name"] != "default", s["name"]))
    print(json.dumps({"sessions": sessions, "standalone": standalone, "counts": counts}))


if __name__ == "__main__":
    main()
