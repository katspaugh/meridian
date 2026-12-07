"""Sub-workstreams: ordinary workstreams that branch from, and open pull requests into, a parent's epic branch.

The parent workstream's own agent manages them. Their stops, review verdicts and pull request changes are
queued here and delivered to the parent's terminal; the parent answers through `tell`.
"""
import json
import os
import subprocess

import workstream_links as links

LIMIT = 4


def initialize(db):
    db.execute("""CREATE TABLE IF NOT EXISTS substream_events (id INTEGER PRIMARY KEY, parent TEXT NOT NULL,
               stream TEXT NOT NULL, kind TEXT NOT NULL, text TEXT NOT NULL, created REAL NOT NULL, delivered REAL)""")
    db.execute("""CREATE TABLE IF NOT EXISTS substream_messages (id INTEGER PRIMARY KEY, parent TEXT NOT NULL,
               stream TEXT NOT NULL, text TEXT NOT NULL, created REAL NOT NULL, delivered REAL)""")
    db.execute("CREATE TABLE IF NOT EXISTS substream_reported (key TEXT PRIMARY KEY)")
    db.execute("CREATE TABLE IF NOT EXISTS substream_briefs (stream TEXT PRIMARY KEY, prompt TEXT NOT NULL)")


def parent_of(issue):
    return (issue.get("metadata") or {}).get("parentStream") or None


def children(issues, parent):
    rows = [i for i in issues if not i.get("parent") and parent_of(i) == parent]
    return sorted(rows, key=lambda i: i.get("created_at") or "")


def git(folder, *args, check=True):
    proc = subprocess.run(["git", "-C", str(folder), *args], capture_output=True, text=True,
                          env=dict(os.environ, LC_ALL="C"), timeout=120)
    if check and proc.returncode:
        raise ValueError(proc.stderr.strip() or proc.stdout.strip() or "git " + args[0] + " failed.")
    return proc


def default_branch(folder):
    proc = git(folder, "symbolic-ref", "--short", "refs/remotes/origin/HEAD", check=False)
    if not proc.returncode and proc.stdout.strip().startswith("origin/"):
        return proc.stdout.strip()[len("origin/"):]
    proc = subprocess.run(["gh", "repo", "view", "--json", "defaultBranchRef", "-q", ".defaultBranchRef.name"],
                          cwd=str(folder), capture_output=True, text=True, timeout=30)
    if proc.returncode or not proc.stdout.strip():
        raise ValueError("Cannot find the repository's default branch on origin.")
    return proc.stdout.strip()


def create(bridge, parent, title, brief, provider=None, terminal=None):
    """Start a sub-workstream of `parent`. Returns its key and warnings for the parent agent."""
    issue, _ = bridge.terminal_issue(parent, allow_closed=True)
    if issue["id"] != parent or issue["status"] == "closed":
        raise ValueError("Reopen this workstream before starting sub-workstreams.")
    if parent_of(issue):
        raise ValueError("Sub-workstreams cannot create sub-workstreams.")
    if not title.strip() or not brief.strip():
        raise ValueError("Give the sub-workstream a title and a brief.")
    issues = json.loads(bridge.bd("list", "--all", "--limit", "0", "--json")) or []
    if len([c for c in children(issues, parent) if c["status"] != "closed"]) >= LIMIT:
        raise ValueError(f"This workstream already has {LIMIT} active sub-workstreams. Merge or close one first.")
    meta = issue["metadata"]
    root, branch = meta.get("worktreeRoot"), meta.get("worktreeBranch")
    if not root or not branch or not links.repository(root, "origin"):
        raise ValueError("Sub-workstreams need a Git workstream with a GitHub remote.")
    default = default_branch(root)
    git(root, "fetch", "--quiet", "--no-tags", "origin", default)
    if git(root, "merge-base", "--is-ancestor", meta["worktreeBase"], "refs/remotes/origin/" + default,
           check=False).returncode:
        raise ValueError(f"This workstream did not start from {default}, so it cannot be an epic. "
                         f"Start a new workstream from {default}.")
    warnings = []
    if git(root, "status", "--porcelain").stdout.strip():
        warnings.append("Uncommitted changes in this workstream are not included in the sub-workstream.")
    if git(root, "push", "--quiet", "origin", f"{branch}:refs/heads/{branch}", check=False).returncode:
        raise ValueError("Pull the epic branch from origin, then try again.")
    git(root, "fetch", "--quiet", "--no-tags", "origin", f"{branch}:refs/remotes/origin/{branch}")
    tip = git(root, "rev-parse", "refs/remotes/origin/" + branch).stdout.strip()
    key = bridge.create_stream(title, meta.get("sourceFolder") or meta["folder"], "",
                               provider or meta.get("provider", "claude"), start_commit=tip, brief=brief,
                               extra_metadata=dict(parentStream=parent, epicBranch=branch,
                                                   parentTerminal=terminal or parent))
    prompt = (brief.strip() + f"\n\nYou are a sub-workstream of {parent} ({issue['title']}), which manages you. "
              f"Your PR base is {branch}.")
    with bridge.database() as db:
        db.execute("INSERT OR REPLACE INTO substream_briefs VALUES (?,?)", (key, prompt))
        # The brief arrives as the first prompt; it is the parent's, not the owner's.
        bridge.manager_store.note_tell(db, key, prompt)
    bridge.launch(key)
    return key, warnings


def initial_prompt(db, stream):
    row = db.execute("SELECT prompt FROM substream_briefs WHERE stream=?", (stream,)).fetchone()
    return row[0] if row else None
