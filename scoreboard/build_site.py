"""
Builds the student scoreboard website (index.html + scores.json of this repository, served by GitHub Pages).

It does NOT use the grading bot or the lab PC. Everything is read from GitHub itself:
  marks       the "autograder" status on the latest commit of each team repo (Autograder: x/120),
              or, while a commit is still being graded, the score in the team's "Autograder Report" issue
  submission  the time of the latest push to the team's main branch (GitHub's own record of pushes),
              ignoring pushes made by the staff account that runs this script
  names, USN  scoreboard/roster.csv  (team,usn,name)

Run by the GitHub Actions workflow in .github/workflows/scoreboard.yml, or by hand:
  set GH_TOKEN=<token that can read the team repos>      (Windows)   /  export GH_TOKEN=...  (Linux/Mac)
  python scoreboard/update_scoreboard.py
Only the Python standard library is used.
"""
import base64
import csv
import datetime as dt
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

ORG = os.environ.get("SCOREBOARD_ORG", "ambit-oop-2026")
TOKEN = os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN") or ""
API = "https://api.github.com"
ROOT = Path(__file__).resolve().parent.parent
ROSTER = ROOT / "scoreboard" / "roster.csv"
HTML = ROOT / "index.html"
JSON_OUT = ROOT / "scores.json"
TEMPLATE = ROOT / "scoreboard" / "template.html"
EXCLUDE = {t.strip().upper() for t in os.environ.get("SCOREBOARD_EXCLUDE", "T00").split(",") if t.strip()}
TITLE = os.environ.get("SCOREBOARD_TITLE", "OOP with Java (1BCS302) – Micro-project Scoreboard")
INSTITUTION = os.environ.get("SCOREBOARD_INSTITUTION", "AMBIT, Belagavi")
ISSUE_TITLE = "Autograder Report"
REPO_NAME = re.compile(r"^(T\d+)-(P\d+)$", re.I)
IST = dt.timezone(dt.timedelta(hours=5, minutes=30), "IST")


class NotFound(Exception):
    pass


def api(path, params=None):
    url = API + path + ("?" + urllib.parse.urlencode(params) if params else "")
    req = urllib.request.Request(url, headers={"Authorization": f"Bearer {TOKEN}",
                                               "Accept": "application/vnd.github+json",
                                               "X-GitHub-Api-Version": "2022-11-28",
                                               "User-Agent": "scoreboard"})
    for attempt in range(4):
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return json.loads(r.read() or b"null")
        except urllib.error.HTTPError as e:
            if e.code in (404, 409):           # 409: empty repository
                raise NotFound(path) from None
            if e.code in (403, 429, 500, 502, 503) and attempt < 3:
                time.sleep(5 * (attempt + 1))
                continue
            raise SystemExit(f"GitHub API error {e.code} for {path}: {e.read()[:300]!r}")
        except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
            if attempt < 3:
                time.sleep(5 * (attempt + 1))
                continue
            raise SystemExit(f"Network error for {path}: {e}")


def team_repos():
    repos, page = [], 1
    while True:
        batch = api(f"/orgs/{ORG}/repos", {"type": "all", "per_page": 100, "page": page})
        for r in batch:
            m = REPO_NAME.match(r["name"])
            if m and not r.get("archived") and m.group(1).upper() not in EXCLUDE:
                repos.append({"name": r["name"], "team": m.group(1).upper(), "problem": m.group(2).upper(),
                              "branch": r.get("default_branch") or "main"})
        if len(batch) < 100:
            return sorted(repos, key=lambda r: (int(r["team"][1:]), r["name"]))
        page += 1


def load_roster():
    people = {}
    if ROSTER.exists():
        with open(ROSTER, newline="", encoding="utf-8-sig") as f:
            for row in csv.DictReader(f):
                team = (row.get("team") or "").strip().upper()
                name, usn = (row.get("name") or "").strip(), (row.get("usn") or "").strip().upper()
                if team and (name or usn):
                    people.setdefault(team, []).append(f"{name} ({usn})" if name and usn else name or usn)
    return people


def problem_title(repo):
    """'Parking Lot' from the first line of the repo's README ('# Problem 9 : Parking Lot')."""
    try:
        f = api(f"/repos/{ORG}/{repo}/contents/README.md")
        first = base64.b64decode(f["content"]).decode("utf-8", "replace").splitlines()[0]
        return first.split(":", 1)[1].strip() if ":" in first else first.lstrip("# ").strip()
    except (NotFound, KeyError, IndexError, ValueError):
        return ""


def parse_score(text):
    m = re.search(r"([\d.]+)\s*/\s*([\d.]+)", text or "")
    return (float(m.group(1)), float(m.group(2))) if m else None


def latest_marks(repo, branch):
    """(score, max, label) from the autograder status of the latest commit, else from the report issue."""
    try:
        sha = api(f"/repos/{ORG}/{repo}/commits/{branch}")["sha"]
        statuses = api(f"/repos/{ORG}/{repo}/commits/{sha}/statuses", {"per_page": 100})
    except NotFound:
        return None
    mine = [s for s in statuses if s.get("context") == "autograder"]       # newest first
    grading = bool(mine) and mine[0].get("state") == "pending"
    for s in mine:
        if s.get("state") != "pending":
            score = parse_score(s.get("description"))
            if score:
                desc = (s.get("description") or "").lower()
                return (*score, "compile" if "does not compile" in desc else "timeout" if "timed out" in desc
                        else "error" if "error" in desc else "")
    # the newest commit has no final score yet: show the last score from the report issue
    try:
        for issue in api(f"/repos/{ORG}/{repo}/issues", {"state": "all", "per_page": 100}):
            if issue.get("title") == ISSUE_TITLE and not issue.get("pull_request"):
                m = re.search(r"## Score: \*\*([\d.]+) / ([\d.]+)\*\*", issue.get("body") or "")
                if m:
                    return float(m.group(1)), float(m.group(2)), "grading" if grading else "previous"
    except NotFound:
        pass
    return (None, None, "grading") if grading else None


def last_submission(repo, branch, staff):
    """Time of the newest push to the main branch by anyone except the staff account (or None)."""
    try:
        events = api(f"/repos/{ORG}/{repo}/events", {"per_page": 100})
    except NotFound:
        return None
    for e in events:                                   # newest first
        if (e.get("type") == "PushEvent" and (e.get("payload") or {}).get("ref") == f"refs/heads/{branch}"
                and (e.get("actor") or {}).get("login", "").lower() not in staff):
            return dt.datetime.fromisoformat(e["created_at"].replace("Z", "+00:00"))
    return None


def status_label(score, top, note):
    if note == "grading" and score is None:
        return "⏳ Grading…"
    if note == "compile":
        return "❌ Does not compile"
    if note == "timeout":
        return "⏱️ Tests timed out"
    if note == "error":
        return "⚠️ Grading problem"
    label = "✅ All checks passed" if score >= top else "🟡 Some checks failing"
    return label + (" (new push being graded)" if note == "grading" else "")


def collect():
    """List of team rows (dicts) read from GitHub."""
    staff = {s.strip().lower() for s in os.environ.get("SCOREBOARD_STAFF", "").split(",") if s.strip()}
    try:
        staff.add(api("/user")["login"].lower())        # the account running this script
    except (NotFound, KeyError, TypeError, SystemExit):
        pass
    roster = load_roster()
    rows = []
    for r in team_repos():
        marks = latest_marks(r["name"], r["branch"])
        when = last_submission(r["name"], r["branch"], staff)
        score = top = None
        if marks and marks[0] is not None:
            score, top, note = marks
            status = status_label(score, top, note)
        elif marks:
            status = status_label(None, None, "grading")
        else:
            status = "⏳ Not graded yet"
        if not when and not marks:
            status = "No submission yet"
        rows.append({"team": r["team"], "problem": r["problem"], "title": problem_title(r["name"]),
                     "members": roster.get(r["team"], []), "score": score, "max": top or 120,
                     "status": status, "submitted": when.astimezone(IST).isoformat() if when else None})
    return rows


def render(rows, updated):
    graded = [r["score"] for r in rows if r["score"] is not None]
    data = {"title": TITLE, "institution": INSTITUTION, "updated": updated,
            "teams": len(rows), "graded": len(graded),
            "average": round(sum(graded) / len(graded), 1) if graded else None,
            "full": sum(1 for r in rows if r["score"] is not None and r["score"] >= r["max"]),
            "rows": rows}
    page = TEMPLATE.read_text(encoding="utf-8")
    blob = json.dumps(data, ensure_ascii=False).replace("</", "<\\/")
    return data, page.replace("/*__DATA__*/null", blob).replace("__TITLE__", TITLE)


def main():
    if not TOKEN:
        raise SystemExit("Set GH_TOKEN to a token that can read the team repositories.")
    rows = collect()
    old = json.loads(JSON_OUT.read_text(encoding="utf-8")) if JSON_OUT.exists() else {}
    if old.get("rows") == rows and HTML.exists():
        print("Scores unchanged - nothing to publish.")
        return
    data, page = render(rows, dt.datetime.now(IST).isoformat(timespec="minutes"))
    JSON_OUT.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    HTML.write_text(page, encoding="utf-8")
    print(f"Scoreboard written: {HTML} ({data['teams']} teams, {data['graded']} graded)")


if __name__ == "__main__":
    sys.exit(main())
