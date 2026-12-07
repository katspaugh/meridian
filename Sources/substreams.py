"""Sub-workstreams: ordinary workstreams that branch from, and open pull requests into, a parent's epic branch.

The parent workstream's own agent manages them. Their stops, review verdicts and pull request changes are
queued here and delivered to the parent's terminal; the parent answers through `tell`.
"""
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import time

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


def command(bridge, *args):
    return shlex.join([sys.executable, str(Path(bridge.__file__).resolve()), *args])


def queue(db, parent, stream, kind, text):
    db.execute("INSERT INTO substream_events (parent,stream,kind,text,created) VALUES (?,?,?,?,?)",
               (parent, stream, kind, text, time.time()))


def queued(db, parent):
    return db.execute("SELECT count(*) FROM substream_events WHERE parent=? AND delivered IS NULL", (parent,)).fetchone()[0]


def guide(bridge, key, issues, session_start):
    """The part of an agent's context that explains its place in an epic."""
    issue = next((i for i in issues if i["id"] == key), None)
    if not issue:
        return ""
    meta = issue.get("metadata") or {}
    parent = parent_of(issue)
    if parent:
        epic = meta.get("epicBranch", "")
        title = next((i["title"] for i in issues if i["id"] == parent), parent)
        return (f"\nThis is a sub-workstream of {parent} ({title}), which manages you. Your PR base is {epic}: "
                f"open it with gh pr create --base {epic}, never against the default branch. "
                "Do not use AskUserQuestion or plan mode: end your turn with the question as text and your manager "
                "will answer. Do not create sub-workstreams or merge pull requests.")
    if not meta.get("worktreeRoot"):
        return ""
    text = (f"\nPrefer sub-workstreams over Task-tool subagents for parallel work that changes code. "
            "Each gets its own worktree, terminal and pull request that the owner can watch. Start one with "
            f"{command(bridge, 'substream', key)} \"Title\" \"Brief with the acceptance criteria\" [claude|codex]. "
            f"Up to {LIMIT} can be active at once. They branch from this workstream's branch, which becomes the epic "
            "branch, and their pull requests target it. Keep using subagents for short searches and reading.")
    open_children = [c for c in children(issues, key) if c["status"] != "closed"]
    if not children(issues, key):
        return text
    text += ("\nYou manage this workstream's sub-workstreams. Meridian types their updates into this terminal. "
             f"Check them with {command(bridge, 'substreams', key)}. Answer one with "
             f"{command(bridge, 'tell', key)} SUB \"message\". Once a sub-workstream's review passed and its CI is "
             f"green, merge its pull request into the epic branch with {command(bridge, 'substream-merge', key)} SUB, "
             "then git pull. If two conflict, tell the right one to merge the epic branch. Abandon one with "
             f"{command(bridge, 'substream-close', key)} SUB \"reason\". Never merge the epic pull request or "
             "anything into the default branch: that is the owner's decision. Do not open another pull request from "
             "this branch; Meridian opens the epic draft pull request. Escalate to the owner only what you cannot decide.")
    if session_start:
        lines = [f"{c['id']} [{c['status']}] {c['title'][:140]}" for c in open_children]
        with bridge.database() as db:
            count = queued(db, key)
        text += "\nOpen sub-workstreams:\n" + ("\n".join(lines) or "(none)") + f"\nQueued updates: {count}"
    return text
