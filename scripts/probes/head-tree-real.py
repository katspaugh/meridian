#!/usr/bin/env python3
"""Probe: run the ready gate's head binding on real reviewed workstreams through an installed bundle's modules.

Usage: head-tree-real.py /Applications/Meridian.app/Contents/Resources

For every workstream whose latest Reviewer round exists, that links a GitHub pull request, and whose worktree is
still on disk, it prints the latest review's status, how many Local evidence and Attachment paths its handoff
names, and whether workstream_review.head_tree(head) reproduces the reviewed revision, for:
- the pull request's head on GitHub (`gh pr view`), and
- the worktree's own HEAD commit,
then manager.ready_note for the GitHub head. Read-only: git runs with a temporary index and object folder."""
import json
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, sys.argv[1])
import streams as bridge  # noqa: E402
import workstream_review as review  # noqa: E402
import manager  # noqa: E402

with bridge.database() as db:
    latest = db.execute("""SELECT r.id, r.stream, r.revision, r.packet FROM workstream_reviews r
        WHERE r.id = (SELECT MAX(id) FROM workstream_reviews WHERE stream=r.stream) ORDER BY r.id""").fetchall()
rows = {r["id"]: r for r in bridge.streams()}
for review_id, stream, revision, packet in latest:
    row = rows.get(stream)
    if row is None:
        continue
    issue, _ = bridge.terminal_issue(stream, allow_closed=True)
    root = Path(issue["metadata"].get("worktreeRoot") or "")
    if not root.name or not root.is_dir():
        continue
    try:
        handoff = json.loads((Path(packet) / "handoff.json").read_text())
    except (OSError, ValueError):
        handoff = {}
    evidence = len(handoff.get("localPaths", []) + handoff.get("attachmentPaths", []))
    status = (row.get("reviewHistory") or [{}])[0].get("status")
    local_head = subprocess.run(["git", "-C", str(root), "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
    for link in row.get("links", []):
        if link.get("kind") != "pr":
            continue
        url = link["url"]
        pull = bridge.links.pull_details([url], {}).get(url) or {}
        head = pull.get("head", "")
        on_github = review.head_tree(bridge, stream, head)
        on_disk = review.head_tree(bridge, stream, local_head)
        note = manager.ready_note(row, pull, lambda: review.current_revision(bridge, stream),
                                  lambda: review.head_tree(bridge, stream, head)) if pull else None
        print(f"review {review_id} {stream} {status} evidence={evidence} PR {url.rsplit('/', 1)[-1]} {pull.get('state')}"
              f" github-head {head[:12] or '-'} match={on_github == revision}"
              f" | worktree-HEAD {local_head[:12]} match={on_disk == revision} -> {note}")
