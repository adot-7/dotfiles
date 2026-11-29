#!/usr/bin/env python3
"""Backend for the GitHub card widget (uses your `gh` login). Prints JSON; caches for 10 minutes.
  github.py          cached data
  github.py refresh  force a new fetch
"""
import datetime as dt, json, os, shutil, subprocess, sys, time
from pathlib import Path

CACHE = Path("~/.cache/today-hub/github.json").expanduser()
MAX_AGE = 600

QUERY = """
query {
  viewer {
    login name avatarUrl url
    contributionsCollection {
      contributionCalendar { totalContributions weeks { contributionDays { date contributionCount } } }
    }
  }
  mine: search(query: "is:pr is:open author:@me archived:false sort:updated-desc", type: ISSUE, first: 8) {
    issueCount
    nodes { ... on PullRequest {
      title url number isDraft reviewDecision updatedAt
      repository { nameWithOwner }
      commits(last: 1) { nodes { commit { statusCheckRollup { state } } } }
    } }
  }
  review: search(query: "is:pr is:open review-requested:@me archived:false sort:updated-desc", type: ISSUE, first: 6) {
    issueCount
    nodes { ... on PullRequest { title url number updatedAt repository { nameWithOwner } author { login } } }
  }
}
"""


class Hint(Exception):
    """A setup problem the widget shows as is."""


def gh_path():
    home = Path.home()
    return shutil.which("gh") or next((str(p) for p in (home / ".local/bin/gh", Path("/home/linuxbrew/.linuxbrew/bin/gh"))
                                       if os.access(p, os.X_OK)), "")


def fetch():
    gh = gh_path()
    if not gh:
        raise Hint("Needs the GitHub CLI: sudo dnf install gh, then gh auth login")
    r = subprocess.run([gh, "api", "graphql", "-f", f"query={QUERY}"], capture_output=True, text=True, timeout=30)
    if r.returncode != 0:
        err = (r.stderr or r.stdout).strip()
        if "auth login" in err or "not logged" in err.lower() or "401" in err:
            raise Hint("Sign in once in a terminal: gh auth login")
        raise RuntimeError(err[:200])
    d = json.loads(r.stdout)["data"]
    v = d["viewer"]
    days = [x for w in v["contributionsCollection"]["contributionCalendar"]["weeks"] for x in w["contributionDays"]]
    today = dt.date.today().isoformat()
    # current streak: consecutive days with contributions, ending today (or yesterday if today is still 0)
    streak, started = 0, False
    for day in reversed(days):
        if day["date"] > today:
            continue
        if day["contributionCount"] > 0:
            streak += 1; started = True
        elif day["date"] == today and not started:
            continue
        else:
            break
    def ci(n):
        try:
            return (n["commits"]["nodes"][0]["commit"]["statusCheckRollup"] or {}).get("state") or ""
        except Exception:
            return ""
    return {
        "login": v["login"], "name": v.get("name") or v["login"], "avatar": v["avatarUrl"], "url": v["url"],
        "total": v["contributionsCollection"]["contributionCalendar"]["totalContributions"],
        "streak": streak,
        # last 18 calendar weeks, Sunday-aligned (GitHub's own week grouping), so heatmap columns are weeks
        "days": [{"date": x["date"], "count": x["contributionCount"]}
                 for w in v["contributionsCollection"]["contributionCalendar"]["weeks"][-18:] for x in w["contributionDays"]],
        "prs": [{"title": n["title"], "url": n["url"], "number": n["number"], "repo": n["repository"]["nameWithOwner"],
                 "draft": n["isDraft"], "review": n.get("reviewDecision") or "", "ci": ci(n)} for n in d["mine"]["nodes"] if n],
        "prCount": d["mine"]["issueCount"],
        "reviews": [{"title": n["title"], "url": n["url"], "number": n["number"], "repo": n["repository"]["nameWithOwner"],
                     "author": (n.get("author") or {}).get("login", "")} for n in d["review"]["nodes"] if n],
        "reviewCount": d["review"]["issueCount"],
        "fetched": int(time.time()),
    }


def main():
    force = len(sys.argv) > 1 and sys.argv[1] == "refresh"
    CACHE.parent.mkdir(parents=True, exist_ok=True)
    fresh = CACHE.exists() and time.time() - CACHE.stat().st_mtime < MAX_AGE
    if force or not fresh:
        try:
            data = fetch()
            CACHE.write_text(json.dumps(data))
        except Hint as e:
            print(json.dumps({"error": str(e), "hint": True})); return
        except Exception as e:
            if CACHE.exists():
                data = json.loads(CACHE.read_text()); data["error"] = f"Showing cached data ({e.__class__.__name__})"
            else:
                data = {"error": f"Couldn't reach GitHub: {e}"}
            print(json.dumps(data)); return
    print(CACHE.read_text())


if __name__ == "__main__":
    main()
