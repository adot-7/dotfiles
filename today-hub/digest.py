#!/usr/bin/env python3
"""Daily "what I shipped" digest -> <vault>/private/Digests/YYYY-MM-DD.md

usage: digest.py [YYYY-MM-DD] [--no-ai] [--stdout] [--catch-up]

  YYYY-MM-DD   day to digest (local time); default today
  --no-ai      skip the post drafts (no call to the local `claude` CLI)
  --stdout     print the note instead of writing it (no notification)
  --catch-up   (used by the timer) if it's before 22:30 and yesterday has no digest yet,
               digest yesterday instead; covers a laptop that was off at 22:30

Collects, for that day: your commits in every repo under ~/projects (all branches, matched
on git author email or name), PRs you opened / got merged (gh, read-only search), Claude and
Codex sessions, Inbox entries, done tasks and Focus sessions. Then asks `claude -p` (run in an
empty temp dir, no tools) for build-in-public post drafts from a redacted copy of the facts:
private repo names, remote owners, ticket IDs, URLs, e-mails and token-like strings are removed
before anything is sent.
"""
import datetime as dt
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import agents  # noqa: E402  (first_prompt, project, short, codex_files, CODEX_HOMES)

HOME = Path.home()
CFG = json.loads((HOME / ".config/today-hub/config.json").read_text())
VAULT = Path(CFG["vault_dir"])
VAULT_NAME = CFG.get("vault_name") or VAULT.name
INBOX = VAULT / CFG.get("inbox", "private/Inbox.md")
TASKS = VAULT / CFG.get("tasks", "private/Tasks.md")
ARCHIVE = VAULT / CFG.get("tasks_archive", "private/Tasks Archive.md")
FOCUS = VAULT / "private/Focus.md"
DIGESTS = VAULT / "private/Digests"
PROJECTS = HOME / "projects"
CACHE = HOME / ".cache/today-hub"
MARKER = "<!-- my notes -->"
AI_TIMEOUT = 180
SKIP_DIRS = {"node_modules", ".venv", "venv", "env", "__pycache__", "target", "dist", "build", "vendor",
             ".next", ".cache", ".git", ".svelte-kit", ".turbo", "site-packages"}
NOTE_TYPES = ("win", "log", "learning", "idea", "video idea")
TYPE_TITLES = {"win": "Wins", "log": "Log", "learning": "Learnings", "idea": "Ideas",
               "video idea": "Video ideas", "": "Notes"}


def log(msg):
    print(f"digest: {msg}", file=sys.stderr)


def run(args, cwd=None, timeout=20):
    try:
        r = subprocess.run(args, cwd=cwd, capture_output=True, text=True, timeout=timeout)
        return r.returncode, r.stdout
    except Exception:
        return 1, ""


# ---------------------------------------------------------------- day window
def day_bounds(day):
    start = dt.datetime.combine(day, dt.time()).astimezone()      # local tz (Asia/Kolkata)
    return start, start + dt.timedelta(days=1)


def parse_ts(s):
    try:
        t = dt.datetime.fromisoformat(s.replace("Z", "+00:00"))
        return t if t.tzinfo else t.astimezone()
    except Exception:
        return None


# ---------------------------------------------------------------- git
def find_repos(root=PROJECTS, max_depth=4):
    repos = []
    if not root.is_dir():
        return repos
    base = len(root.parts)
    for d, dirs, files in os.walk(root):
        p = Path(d)
        if ".git" in dirs or ".git" in files:
            repos.append(p)
        depth = len(p.parts) - base
        dirs[:] = [x for x in dirs if x not in SKIP_DIRS and not x.startswith(".") and depth < max_depth]
    return repos


def github_slug(repo):
    code, out = run(["git", "-C", str(repo), "remote", "-v"])
    for line in out.splitlines():
        m = re.search(r"github\.com[:/]([^/\s]+)/([^\s]+?)(?:\.git)?\s", line + " ")
        if m:
            return f"{m.group(1)}/{m.group(2)}"
    return ""


_login = None
def gh_login():
    global _login
    if _login is None:
        code, out = run(["gh", "api", "user", "--jq", ".login"], timeout=15)
        _login = out.strip().lower() if code == 0 else ""
    return _login


_vis_cache = None
def repo_is_public(slug):
    """True only for a repo you own on GitHub that gh confirms public (cached a week).
    Repos owned by anyone else (orgs, clients, friends) or unknown -> False, i.e. never named in drafts."""
    global _vis_cache
    if not slug or slug.split("/")[0].lower() != gh_login():
        return False
    path = CACHE / "repo-visibility.json"
    if _vis_cache is None:
        try:
            _vis_cache = json.loads(path.read_text())
        except Exception:
            _vis_cache = {}
    hit = _vis_cache.get(slug)
    if hit and time.time() - hit.get("t", 0) < 7 * 86400:
        return hit["public"]
    code, out = run(["gh", "api", f"repos/{slug}", "--jq", ".private"], timeout=15)
    if code != 0 or out.strip() not in ("true", "false"):
        return False
    public = out.strip() == "false"
    _vis_cache[slug] = {"public": public, "t": time.time()}
    try:
        CACHE.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(_vis_cache))
    except Exception:
        pass
    return public


def git_identity():
    name = run(["git", "config", "--global", "user.name"])[1].strip()
    email = run(["git", "config", "--global", "user.email"])[1].strip()
    return name.lower(), email.lower()


def repo_commits(repo, start, end, ident):
    name_id, email_id = ident
    fmt = "%x1e%H%x1f%h%x1f%an%x1f%ae%x1f%aI%x1f%s"
    code, out = run(["git", "-C", str(repo), "log", "--all", "--no-merges", f"--since={start.isoformat()}",
                     f"--format={fmt}", "--numstat"], timeout=40)
    commits = []
    for rec in out.split("\x1e")[1:]:
        head, _, stat = rec.partition("\n")
        parts = head.split("\x1f")
        if len(parts) != 6:
            continue
        h, sh, an, ae, ad, subj = parts
        if not ((email_id and ae.lower() == email_id) or (name_id and an.lower() == name_id)):
            continue
        t = parse_ts(ad)
        if not t or not (start <= t < end):
            continue
        files, add, rem = [], 0, 0
        for line in stat.strip().splitlines():
            cols = line.split("\t")
            if len(cols) == 3:
                files.append(cols[2])
                add += int(cols[0]) if cols[0].isdigit() else 0
                rem += int(cols[1]) if cols[1].isdigit() else 0
        commits.append({"hash": h, "short": sh, "time": t, "subject": subj, "files": files, "add": add, "del": rem})
    return commits


def collect_commits(start, end):
    ident = git_identity()
    repos = find_repos()
    seen, out = set(), {}

    def one(repo):
        return repo, repo_commits(repo, start, end, ident)

    with ThreadPoolExecutor(max_workers=8) as ex:
        results = list(ex.map(one, repos))
    for repo, commits in results:
        if not commits:
            continue
        slug = github_slug(repo)
        name = slug.split("/")[1] if slug else repo.name
        for c in commits:
            key = c["hash"]
            dup = (name, c["subject"], c["time"])          # same patch rebased onto another branch
            if key in seen or dup in seen:
                continue
            seen.update({key, dup})
            r = out.setdefault(name, {"name": name, "slug": slug, "path": agents.short(str(repo)), "commits": []})
            r["commits"].append(c)
    for r in out.values():
        r["commits"].sort(key=lambda c: c["time"])
        r["public"] = repo_is_public(r["slug"])
    return sorted(out.values(), key=lambda r: -len(r["commits"]))


# ---------------------------------------------------------------- GitHub PRs
def collect_prs(start, end):
    rng = f"{start.strftime('%Y-%m-%dT%H:%M:%S%z')}..{(end - dt.timedelta(seconds=1)).strftime('%Y-%m-%dT%H:%M:%S%z')}"
    rng = re.sub(r"([+-]\d\d)(\d\d)(?=$|\.)", r"\1:\2", rng)
    fields = "repository,title,number,url,state,createdAt,closedAt,isDraft"
    prs = {}
    for flag, what in (("--created", "opened"), ("--merged-at", "merged")):
        code, out = run(["gh", "search", "prs", "--author", "@me", flag, rng, "--json", fields, "--limit", "50"], timeout=40)
        if code != 0:
            continue
        try:
            items = json.loads(out)
        except Exception:
            continue
        for p in items:
            e = prs.setdefault(p["url"], {**p, "events": []})
            e["events"].append(what)
    res = []
    for p in prs.values():
        slug = (p.get("repository") or {}).get("nameWithOwner", "")
        res.append({"repo": slug.split("/")[-1], "slug": slug, "number": p["number"], "title": p["title"],
                    "url": p["url"], "events": p["events"], "draft": p.get("isDraft"), "public": repo_is_public(slug)})
    return sorted(res, key=lambda p: (p["repo"], p["number"]))


# ---------------------------------------------------------------- agent sessions
def _is_tmp(cwd):
    return cwd.startswith((tempfile.gettempdir() + "/", "/tmp/"))


def _real_prompt(text):
    t = (text or "").strip()
    return "" if t.startswith("[Request interrupted") else agents.first_prompt([t])


def claude_sessions(start, end):
    out = []
    root = HOME / ".claude/projects"
    for f in root.glob("*/*.jsonl") if root.is_dir() else []:
        try:
            if f.stat().st_mtime < start.timestamp():
                continue
        except OSError:
            continue
        cwd, texts, turns = "", [], 0
        try:
            with open(f, errors="ignore") as fh:
                for line in fh:
                    if '"type":"user"' not in line:
                        continue
                    try:
                        d = json.loads(line)
                    except Exception:
                        continue
                    if d.get("type") != "user" or d.get("isMeta") or d.get("isSidechain"):
                        continue
                    cwd = cwd or d.get("cwd", "")
                    c = (d.get("message") or {}).get("content")
                    text = c if isinstance(c, str) else " ".join(
                        x.get("text", "") for x in c or [] if isinstance(x, dict) and x.get("type") == "text")
                    if not _real_prompt(text):
                        continue
                    if len(texts) < 8:
                        texts.append(text)
                    t = parse_ts(d.get("timestamp", ""))
                    if t and start <= t < end:
                        turns += 1
        except OSError:
            continue
        if turns and cwd and not _is_tmp(cwd):
            out.append({"agent": "claude", "cwd": cwd, "project": agents.project(cwd),
                        "prompt": agents.first_prompt(texts), "turns": turns})
    return out


def codex_sessions(start, end):
    out = []
    for home, f in agents.codex_files("*/*/*/rollout-*.jsonl"):
        try:
            if f.stat().st_mtime < start.timestamp():
                continue
        except OSError:
            continue
        meta, texts, turns = {}, [], 0
        try:
            with open(f, errors="ignore") as fh:
                for line in fh:
                    if '"session_meta"' not in line and '"user"' not in line:
                        continue
                    try:
                        d = json.loads(line)
                    except Exception:
                        continue
                    p = d.get("payload") or {}
                    if d.get("type") == "session_meta":
                        meta = meta or p
                    elif d.get("type") == "response_item" and p.get("role") == "user":
                        for x in p.get("content") or []:
                            if x.get("type") != "input_text" or not _real_prompt(x.get("text", "")):
                                continue
                            if len(texts) < 10:
                                texts.append(x["text"])
                            t = parse_ts(d.get("timestamp", ""))
                            if t and start <= t < end:
                                turns += 1
        except OSError:
            continue
        cwd = meta.get("cwd", "")
        if turns and cwd and not _is_tmp(cwd):
            label = "codex" if home == HOME / ".codex" else home.name.lstrip(".")
            out.append({"agent": label, "cwd": cwd, "project": agents.project(cwd),
                        "prompt": agents.first_prompt(texts), "turns": turns})
    return out


def collect_agents(start, end):
    sessions = claude_sessions(start, end) + codex_sessions(start, end)
    for s in sessions:                                   # is the folder a public GitHub repo?
        top = run(["git", "-C", s["cwd"], "rev-parse", "--show-toplevel"])[1].strip() if os.path.isdir(s["cwd"]) else ""
        slug = github_slug(top) if top else ""
        s["repo"] = slug.split("/")[1] if slug else ""
        s["public"] = s["cwd"] == str(HOME) or repo_is_public(slug)
    return sorted(sessions, key=lambda s: -s["turns"])


# ---------------------------------------------------------------- vault files
ENTRY_RE = re.compile(r"^- (\d{4}-\d{2}-\d{2}) (\d{2}:\d{2}) · (?:\*\*(.+?)\*\* · )?(.*)$")


def collect_inbox(day):
    entries, cur = [], None
    lines = INBOX.read_text(errors="ignore").splitlines() if INBOX.exists() else []
    for line in lines:
        m = ENTRY_RE.match(line)
        if m:
            cur = None
            if m.group(1) == day.isoformat():
                kind = (m.group(3) or "").strip().lower()
                cur = {"time": m.group(2), "type": kind, "text": m.group(4).strip(), "more": [], "links": []}
                entries.append(cur)
        elif cur is not None and line.startswith("    ") and line.strip():
            s = line.strip()
            if s.startswith("- ") and re.match(r"https?://", s[2:].strip()):
                cur["links"].append(s[2:].strip())
            else:
                cur["more"].append(s)
        elif not line.strip():
            continue
        else:
            cur = None
    return entries


META_RE = re.compile(r"\s*(➕|⏳|✅|📅|🛫|⏫|🔼|🔽)\s*(\d{4}-\d{2}-\d{2})?")


def collect_done(day):
    done, seen = [], set()
    mark = f"✅ {day.isoformat()}"
    for path in (TASKS, ARCHIVE):
        if not path.exists():
            continue
        for line in path.read_text(errors="ignore").splitlines():
            m = re.match(r"^\s*[-*] \[[xX]\] (.*)$", line)
            if not m or mark not in m.group(1):
                continue
            text = META_RE.sub("", m.group(1)).strip()
            if text and text.lower() not in seen:
                seen.add(text.lower())
                done.append(text)
    return done


def collect_focus(day):
    sessions = []
    if FOCUS.exists():
        for line in FOCUS.read_text(errors="ignore").splitlines():
            m = re.match(r"^- (\d{4}-\d{2}-\d{2}) (\d{2}:\d{2}) · (\d+) min(?: · (.*))?$", line.strip())
            if m and m.group(1) == day.isoformat():
                sessions.append({"time": m.group(2), "min": int(m.group(3)), "task": (m.group(4) or "").strip()})
    return {"sessions": sessions, "minutes": sum(s["min"] for s in sessions)}


def collect(day):
    start, end = day_bounds(day)
    with ThreadPoolExecutor(max_workers=3) as ex:
        f_commits = ex.submit(collect_commits, start, end)
        f_prs = ex.submit(collect_prs, start, end)
        f_agents = ex.submit(collect_agents, start, end)
        facts = {"day": day, "repos": f_commits.result(), "prs": f_prs.result(), "agents": f_agents.result()}
    facts.update(inbox=collect_inbox(day), done=collect_done(day), focus=collect_focus(day))
    facts["n_commits"] = sum(len(r["commits"]) for r in facts["repos"])
    return facts


# ---------------------------------------------------------------- note
def md_escape(s):
    return s.replace("\n", " ").strip()


def plural(n, word):
    return f"{n} {word}{'' if n == 1 else 's'}"


def render(facts, drafts):
    day = facts["day"].isoformat()
    f = facts
    L = ["---", f'title: "Digest {day}"', f"date: {day}", "draft: true", "tags: [digest]", "---", ""]
    summary = [plural(f["n_commits"], "commit"), plural(len(f["repos"]), "repo"), plural(len(f["prs"]), "PR"),
               plural(len(f["agents"]), "agent session"), plural(len(f["inbox"]), "note"),
               f"{f['focus']['minutes']} focus min", f"{len(f['done'])} done"]
    L += ["> " + " · ".join(summary), ""]

    L += ["## Shipped", ""]
    if not f["repos"] and not f["prs"]:
        L += ["_No commits or PRs today._", ""]
    for r in f["repos"]:
        n = len(r["commits"])
        L += [f"### {r['name']} ({n} commit{'s' if n != 1 else ''})", ""]
        for c in r["commits"]:
            nf = len(c["files"])
            L.append(f"- `{c['short']}` {md_escape(c['subject'])} · {nf} file{'s' if nf != 1 else ''} (+{c['add']}/−{c['del']})")
        L.append("")
    if f["prs"]:
        L += ["### Pull requests", ""]
        for p in f["prs"]:
            ev = " + ".join(p["events"]) + (" (draft)" if p.get("draft") else "")
            L.append(f"- [{p['repo']}#{p['number']}]({p['url']}) {md_escape(p['title'])} · {ev}")
        L.append("")

    L += ["## Agents", ""]
    if not f["agents"]:
        L += ["_No agent sessions._", ""]
    else:
        for s in f["agents"]:
            prompt = md_escape(s["prompt"])[:140]
            L.append(f"- **{s['agent']}** · {s['project']} · ~{s['turns']} turn{'s' if s['turns'] != 1 else ''}"
                     + (f" · “{prompt}”" if prompt else ""))
        L.append("")

    L += ["## Notes & ideas", ""]
    if not f["inbox"]:
        L += ["_Nothing captured._", ""]
    else:
        order = list(NOTE_TYPES) + sorted({e["type"] for e in f["inbox"]} - set(NOTE_TYPES) - {""}) + [""]
        for kind in order:
            items = [e for e in f["inbox"] if e["type"] == kind]
            if not items:
                continue
            L += [f"### {TYPE_TITLES.get(kind, kind.title())}", ""]
            for e in items:
                L.append(f"- {e['time']} · {e['text']}")
                L += [f"    {m}" for m in e["more"]]
                L += [f"    - {u}" for u in e["links"]]
            L.append("")

    L += ["## Focus", ""]
    fo = f["focus"]
    if not fo["sessions"]:
        L += ["_No focus sessions._", ""]
    else:
        n = len(fo["sessions"])
        L += [f"**{fo['minutes']} min** across {n} session{'s' if n != 1 else ''}", ""]
        L += [f"- {s['time']} · {s['min']} min · {s['task'] or '—'}" for s in fo["sessions"]] + [""]

    L += ["## Done", ""]
    L += ([f"- [x] {t}" for t in f["done"]] or ["_No tasks ticked._"]) + [""]

    L += ["## Post drafts", ""] + drafts + [""]
    return "\n".join(L)


def write_note(day, body):
    DIGESTS.mkdir(parents=True, exist_ok=True)
    path = DIGESTS / f"{day.isoformat()}.md"
    mine = ""
    if path.exists():
        old = path.read_text(errors="ignore")
        if MARKER in old:
            mine = old.split(MARKER, 1)[1].lstrip("\n")
    text = body.rstrip("\n") + f"\n\n{MARKER}\n" + (mine if mine else "\n")
    tmp = path.with_suffix(".md.tmp")
    tmp.write_text(text)
    os.replace(tmp, path)
    return path


# ---------------------------------------------------------------- AI drafts
TICKET_RES = [re.compile(r"\b[A-Z][A-Z0-9]{1,9}-\d+\b"), re.compile(r"\b[A-Za-z]{2,8}-\d{2,6}\b")]
SECRET_RES = [re.compile(r"https?://\S+"), re.compile(r"\b[\w.+-]+@[\w-]+\.[\w.-]+\b"),
              re.compile(r"\b(?:sk|pk|ghp|gho|ghs|github_pat|xox[abp]|AKIA)[-_A-Za-z0-9]{8,}\b"),
              re.compile(r"\b[A-Za-z0-9_\-]{32,}\b")]


class Redactor:
    """Replaces private repo/folder names, GitHub owners, ticket IDs, URLs, e-mails and token-like strings."""

    def __init__(self, facts):
        self.names = {}                                   # lowercase private name -> placeholder
        owners = set()
        letters = iter("ABCDEFGHIJKLMNOPQRSTUVWXYZ")
        def add(name, public):
            if name and not public and name.lower() not in self.names and name not in ("~",):
                self.names[name.lower()] = f"private project {next(letters, 'X')}"
        for r in facts["repos"]:
            add(r["name"], r["public"]); owners.add(r["slug"].split("/")[0] if r["slug"] else "")
            add(Path(r["path"]).name, r["public"])
        for p in facts["prs"]:
            add(p["repo"], p["public"]); owners.add(p["slug"].split("/")[0] if p["slug"] else "")
        for s in facts["agents"]:
            add(s["repo"], s["public"]); add(s["project"], s["public"])
        self.owners = {o.lower() for o in owners if o}
        # longest first so "project-feature-12" wins over "project"
        alts = sorted(self.names, key=len, reverse=True) + sorted(self.owners, key=len, reverse=True)
        self.name_re = re.compile(r"(?<![\w-])(" + "|".join(map(re.escape, alts)) + r")(?![\w])", re.I) if alts else None

    def placeholder(self, m):
        return self.names.get(m.group(1).lower(), "someone")

    def __call__(self, s):
        s = s or ""
        for r in SECRET_RES:
            s = r.sub("[redacted]", s)
        if self.name_re:
            s = self.name_re.sub(self.placeholder, s)
        for r in TICKET_RES:
            s = r.sub("[ticket]", s)
        return s

    def leaks(self, s):
        found = set()
        if self.name_re:
            found |= {m.group(1) for m in self.name_re.finditer(s)}
        for r in TICKET_RES:
            found |= set(r.findall(s))
        return found


def facts_text(facts, red):
    f, L = facts, [f"Day: {facts['day'].strftime('%A %d %B %Y')}"]
    if f["repos"]:
        L.append("\nCommits (by project):")
        for r in f["repos"]:
            label = r["name"] if r["public"] else red(r["name"])
            L.append(f"- {label} ({'public repo' if r['public'] else 'private, do not name it'}):")
            for c in r["commits"]:
                L.append(f"  - {red(c['subject'])} ({len(c['files'])} files, +{c['add']}/-{c['del']})")
    if f["prs"]:
        L.append("\nPull requests:")
        for p in f["prs"]:
            label = p["repo"] if p["public"] else red(p["repo"])
            L.append(f"- [{' + '.join(p['events'])}] {label}: {red(p['title'])}")
    if f["agents"]:
        L.append("\nAI coding-agent sessions (Claude Code / Codex):")
        for s in f["agents"]:
            label = s["project"] if s["public"] else red(s["project"])
            L.append(f"- {s['agent']} in {label}, ~{s['turns']} prompts; started with: {red(s['prompt'])[:140]}")
    if f["inbox"]:
        L.append("\nNotes I jotted down:")
        for e in f["inbox"]:
            extra = " ".join(e["more"])
            L.append(f"- [{e['type'] or 'note'}] {red(e['text'] + (' ' + extra if extra else ''))}")
    if f["focus"]["sessions"]:
        tasks = sorted({s["task"] for s in f["focus"]["sessions"] if s["task"]})
        L.append(f"\nFocus: {f['focus']['minutes']} minutes in {len(f['focus']['sessions'])} pomodoro sessions"
                 + (f" on: {red('; '.join(tasks))}" if tasks else ""))
    if f["done"]:
        L.append("\nTasks ticked off:")
        L += [f"- {red(t)}" for t in f["done"]]
    return "\n".join(L)


PROMPT = """You write build-in-public social posts for a solo developer, from their own activity log.

Use ONLY the facts below. Do not invent features, numbers, users or results. If the day was light, keep the posts short and honest.

Write, in first person, casual build-in-public tone (lowercase-friendly, plain words, no corporate speak, no hashtag spam, at most one or two emojis in total, none is fine):

1. One X post, under 280 characters.
2. One X thread of 3 to 5 posts (number them 1/, 2/, ...; each under 280 characters).
3. One LinkedIn post (short paragraphs, 80-200 words, no hashtag wall).

Confidentiality rules (strict):
- Never mention client or company names, private repo or project names, ticket IDs (like ABC-123), people's names, URLs, or anything that looks confidential or internal.
- Anything labelled "private project X" or "[ticket]" must be described generically by what the work is (e.g. "a clinical timeline view", "a client dashboard"), never by the label itself.
- Public repo names may be mentioned.
- Skip personal notes that aren't about building (food, chores) unless they make a light, harmless aside.

Output exactly this Markdown and nothing else:

### X post
<post>

### X thread
1/ ...

2/ ...

### LinkedIn
<post>

FACTS:
"""


def claude_bin():
    found = shutil.which("claude")
    if found:
        return found
    fallback = HOME / ".local/bin/claude"
    return str(fallback) if os.access(fallback, os.X_OK) else ""


def _drop_empty_project_dir(cwd):
    """claude -p still creates ~/.claude/projects/<encoded cwd>/memory/ (empty); remove it if nothing else is there."""
    d = HOME / ".claude/projects" / re.sub(r"[/.]", "-", os.path.realpath(cwd))
    if not d.is_dir():
        return
    for sub, dirs, files in os.walk(d, topdown=False):
        if files:
            return
        try:
            os.rmdir(sub)
        except OSError:
            return


def ai_drafts(facts):
    """-> (markdown lines, seconds, ok)"""
    red = Redactor(facts)
    exe = claude_bin()
    if not exe:
        return ["> [!warning] Drafts couldn't be generated: `claude` CLI not found."], 0.0, False
    prompt = PROMPT + facts_text(facts, red)
    env = {k: v for k, v in os.environ.items()
           if k not in ("CLAUDECODE", "CLAUDE_PID", "CLAUDE_EFFORT")
           and not re.match(r"CLAUDE_CODE_(ENTRYPOINT|MESSAGING_|BRIDGE_|EXECPATH|SESSION_|CHILD_)", k)}
    t0 = time.monotonic()
    with tempfile.TemporaryDirectory(prefix="digest-ai-") as tmp:   # empty cwd: no project instructions
        try:
            r = subprocess.run([exe, "-p", "--no-session-persistence", "--tools", "", "--output-format", "text"],
                               input=prompt, cwd=tmp, env=env, capture_output=True, text=True, timeout=AI_TIMEOUT)
            out, ok = r.stdout.strip(), r.returncode == 0 and bool(r.stdout.strip())
            why = f"exit code {r.returncode}"
        except subprocess.TimeoutExpired:
            out, ok, why = "", False, f"timed out after {AI_TIMEOUT}s"
        except Exception as e:
            out, ok, why = "", False, type(e).__name__
        _drop_empty_project_dir(tmp)
    secs = time.monotonic() - t0
    if not ok:
        return [f"> [!warning] Drafts couldn't be generated ({why}). Re-run `digest.py {facts['day']}` later."], secs, False
    lines = [f"<!-- generated by claude -p in {secs:.0f}s from redacted facts; review before posting -->", ""]
    leaks = red.leaks(out)
    if leaks:
        out = red(out)
        lines += [f"> [!warning] {len(leaks)} possibly-confidential term(s) were scrubbed from the drafts. Review before posting.", ""]
    return lines + out.splitlines(), secs, True


# ---------------------------------------------------------------- notification
def notify(day, n_commits, n_notes, drafts_ok):
    url = f"obsidian://open?vault={VAULT_NAME}&file=private/Digests/{day.isoformat()}"
    body = f"{n_commits} commits · {n_notes} notes · " + ("drafts inside" if drafts_ok else "no drafts")
    script = ('a=$(notify-send -a Digest -A open=Open "$1" "$2"); '
              '[ "$a" = open ] && exec xdg-open "$3"; exit 0')
    cmd = ["timeout", "600", "sh", "-c", script, "notify", "Today's digest is ready", body, url]
    if os.environ.get("INVOCATION_ID") and shutil.which("systemd-run"):
        # under the timer's oneshot unit: own transient unit, so it outlives the service's cgroup
        cmd = ["systemd-run", "--user", "--collect", "--quiet", "--"] + cmd
    try:
        subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         start_new_session=True)
    except Exception as e:
        log(f"notification failed: {type(e).__name__}")


# ---------------------------------------------------------------- main
def main(argv):
    flags = {a for a in argv if a.startswith("--")}
    unknown = flags - {"--no-ai", "--stdout", "--catch-up", "--help", "-h"}
    if "--help" in flags or "-h" in argv or unknown:
        print(__doc__.strip()); return 0 if not unknown else 2
    dates = [a for a in argv if not a.startswith("-")]
    try:
        day = dt.date.fromisoformat(dates[0]) if dates else dt.date.today()
    except ValueError:
        print(f"bad date: {dates[0]} (want YYYY-MM-DD)", file=sys.stderr); return 2
    if "--catch-up" in flags and not dates:
        now = dt.datetime.now()
        yday = day - dt.timedelta(days=1)
        if now.time() < dt.time(22, 30) and not (DIGESTS / f"{yday.isoformat()}.md").exists():
            day = yday

    t0 = time.monotonic()
    facts = collect(day)
    log(f"{day}: {facts['n_commits']} commits in {len(facts['repos'])} repos, {len(facts['prs'])} PRs, "
        f"{len(facts['agents'])} agent sessions, {len(facts['inbox'])} notes, {len(facts['done'])} done, "
        f"{facts['focus']['minutes']} focus min (collected in {time.monotonic() - t0:.1f}s)")

    if "--no-ai" in flags:
        drafts, ok = ["_Skipped (`--no-ai`)._"], False
    else:
        drafts, secs, ok = ai_drafts(facts)
        log(f"post drafts {'ok' if ok else 'FAILED'} in {secs:.1f}s")
    note = render(facts, drafts)

    if "--stdout" in flags:
        print(note)
        return 0
    path = write_note(day, note)
    log(f"wrote {agents.short(str(path))}")
    notify(day, facts["n_commits"], len(facts["inbox"]), ok)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
