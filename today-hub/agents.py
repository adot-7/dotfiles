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


def main():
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
