#!/usr/bin/env python3
"""Probe: would the ready gate's head-tree check match real passing reviews?

For each workstream whose latest review passed with every reviewer, and that links a GitHub pull request,
compare the reviewed revision with the tree of the pull request's head commit on GitHub, and say whether the
workstream's worktree still exists. Read-only: it reads activity.sqlite and calls `gh api`."""
import json
import os
import re
import sqlite3
import subprocess
from pathlib import Path

DATA = Path.home() / "Library/Application Support/Meridian"
db = sqlite3.connect(f"file:{DATA / 'activity.sqlite'}?mode=ro", uri=True)
latest = db.execute("""SELECT r.id, r.stream, r.revision, r.packet FROM workstream_reviews r
    WHERE r.id = (SELECT MAX(id) FROM workstream_reviews WHERE stream=r.stream)
    AND NOT EXISTS (SELECT 1 FROM workstream_reviewers WHERE review=r.id AND status!='Passed')
    AND EXISTS (SELECT 1 FROM workstream_reviewers WHERE review=r.id)
    ORDER BY r.id""").fetchall()
rows = []
for review, stream, revision, packet in latest:
    for (url,) in db.execute("SELECT url FROM links WHERE stream=? AND kind='pr'", (stream,)):
        m = re.match(r"https://github\.com/([^/]+/[^/]+)/pull/(\d+)", url or "")
        if not m:
            continue
        repo, number = m.groups()
        try:
            pr = json.loads(subprocess.run(["gh", "api", f"repos/{repo}/pulls/{number}"], capture_output=True,
                                           text=True, timeout=60, check=True).stdout)
            head = pr["head"]["sha"]
            tree = json.loads(subprocess.run(["gh", "api", f"repos/{repo}/git/commits/{head}"], capture_output=True,
                                             text=True, timeout=60, check=True).stdout)["tree"]["sha"]
            state = "merged" if pr.get("merged_at") else pr["state"]
        except Exception as exc:  # noqa: BLE001 - a probe reports and goes on
            rows.append((review, stream, url, "lookup-failed", type(exc).__name__, "", ""))
            continue
        handoff = Path(packet) / "handoff.json"
        files = len(json.loads(handoff.read_text()).get("files", [])) if handoff.exists() else -1
        rows.append((review, stream, url, state, "match" if tree == revision else "MISMATCH", head[:12], files))
for row in rows:
    print(*row, sep="\t")
match = sum(r[4] == "match" for r in rows)
print(f"passed reviews with a PR: {len(rows)}; head tree == reviewed revision: {match}; mismatch: "
      f"{sum(r[4] == 'MISMATCH' for r in rows)}; lookup failed: {sum(r[3] == 'lookup-failed' for r in rows)}")
