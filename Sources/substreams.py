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

import manager
import manager_store
import workstream_links as links
import workstream_review

LIMIT = 4
OWNER_WINDOW = 300
POLL_INTERVAL = 60
ASK = "End your turn and write the question as text. Your manager workstream will answer."


def initialize(db):
    db.execute("""CREATE TABLE IF NOT EXISTS substream_events (id INTEGER PRIMARY KEY, parent TEXT NOT NULL,
               stream TEXT NOT NULL, kind TEXT NOT NULL, text TEXT NOT NULL, created REAL NOT NULL, delivered REAL)""")
    db.execute("""CREATE TABLE IF NOT EXISTS substream_messages (id INTEGER PRIMARY KEY, parent TEXT NOT NULL,
               stream TEXT NOT NULL, text TEXT NOT NULL, created REAL NOT NULL, delivered REAL)""")
    db.execute("CREATE TABLE IF NOT EXISTS substream_reported (key TEXT PRIMARY KEY)")
    db.execute("CREATE TABLE IF NOT EXISTS substream_briefs (stream TEXT PRIMARY KEY, prompt TEXT NOT NULL)")
    # Mirrors Beads metadata so hooks, which fire for every tool call, never need to run bd.
    db.execute("""CREATE TABLE IF NOT EXISTS substream_links (stream TEXT PRIMARY KEY, parent TEXT NOT NULL,
               epic TEXT NOT NULL, terminal TEXT NOT NULL, title TEXT NOT NULL)""")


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
        db.execute("INSERT OR REPLACE INTO substream_links VALUES (?,?,?,?,?)",
                   (key, parent, branch, terminal or parent, title.strip()))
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


def link(db, stream):
    """(parent, epic, terminal, title) when `stream` is a sub-workstream."""
    return db.execute("SELECT parent,epic,terminal,title FROM substream_links WHERE stream=?", (stream,)).fetchone()


def kids(db, parent):
    return [row[0] for row in db.execute("SELECT stream FROM substream_links WHERE parent=? ORDER BY rowid", (parent,))]


def owner_turn(db, terminal):
    """True while the owner is in a conversation with this terminal: they prompted it last, recently."""
    row = db.execute("SELECT user_prompt_time, tell_time FROM manager_terminals WHERE terminal=?", (terminal,)).fetchone()
    if not row or row[0] is None:
        return False
    return time.time() - row[0] < OWNER_WINDOW and (row[1] is None or row[0] > row[1])


def handed_off(reply):
    return reply.rstrip().rpartition("\n")[2].strip().startswith(workstream_review.MARKER)


def turn_ended(bridge, key, reply):
    """Queue what a sub-workstream's finished turn means for its parent."""
    stream = bridge.terminal_owner(key)
    with bridge.database() as db:
        row = link(db, stream)
        if not row or handed_off(reply):
            return  # A handoff reaches the parent with its review verdict.
        if owner_turn(db, key):
            queue(db, row[0], stream, "owner", "The owner is working with this sub-workstream directly.")
        else:
            queue(db, row[0], stream, "stopped", " ".join(reply.split())[:600] or "Finished its turn.")


VERDICTS = {"Passed": "Review passed. Merge it when CI is green.",
            "Changes requested": "Reviewers requested changes; the findings went to the sub-workstream.",
            "Incomplete": "Review could not finish. Look at the sub-workstream's review in Meridian."}


def report_reviews(bridge):
    with bridge.database() as db:
        rows = db.execute("""SELECT r.id, r.stream, l.parent FROM workstream_reviews r JOIN substream_links l ON l.stream=r.stream
                             WHERE NOT EXISTS (SELECT 1 FROM substream_reported WHERE key='review:'||r.id)""").fetchall()
        for review, stream, parent in rows:
            statuses = [s for s, in db.execute("SELECT status FROM workstream_reviewers WHERE review=?", (review,))]
            stage = workstream_review.stage(statuses)
            if stage in VERDICTS:
                queue(db, parent, stream, "review", VERDICTS[stage])
                db.execute("INSERT INTO substream_reported VALUES (?)", ("review:%d" % review,))


def pull_text(kind, url, extra=""):
    """Event text that names a pull request by number only, so the parent never collects it as its own link."""
    number = "PR #" + url.rstrip("/").rsplit("/", 1)[-1]
    return {"pr-opened": f"Opened {number}.",
            "merged": f"{number} was merged into the epic branch.",
            "closed": f"{number} was closed without merging.",
            "wrong-base": f"{number} targets {extra} instead of the epic branch. It was asked to retarget it."}[kind]


def target_terminal(bridge, db, parent):
    """The parent terminal that started the newest sub-workstream, or the parent's first terminal."""
    for (terminal,) in db.execute("SELECT terminal FROM substream_links WHERE parent=? ORDER BY rowid DESC", (parent,)):
        owner = db.execute("SELECT stream FROM workstream_terminals WHERE id=?", (terminal,)).fetchone()
        closed = db.execute("SELECT 1 FROM closed_terminals WHERE id=?", (terminal,)).fetchone()
        if owner and owner[0] == parent and not closed:
            return terminal
    return parent


def message(bridge, db, rows):
    titles = {}
    lines = ["Updates from your sub-workstreams:"]
    for stream, text in rows:
        if stream not in titles:
            row = link(db, stream)
            titles[stream] = row[3] if row else stream
        lines.append(f"- {stream} · {titles[stream]}: {text}")
    parent = link(db, rows[0][0])[0]
    lines.append(f"Run {command(bridge, 'substreams', parent)} for status. "
                 f"Reply with {command(bridge, 'tell', parent)} SUB \"message\".")
    return "\n".join(lines)


def deliver(bridge, parent, force=False):
    """Type the parent's queued updates into its terminal. Returns whether they were delivered."""
    with bridge.database() as db:
        rows = db.execute("SELECT id,stream,text FROM substream_events WHERE parent=? AND delivered IS NULL ORDER BY id",
                          (parent,)).fetchall()
        if not rows:
            return False
        terminal = target_terminal(bridge, db, parent)
        if not force and manager_store.setting(db, "focus") == terminal:
            return False  # Never paste into a prompt the owner may be typing.
        text = message(bridge, db, [(stream, body) for _, stream, body in rows])
    if not manager.tell(bridge, terminal, text):
        return False
    with bridge.database() as db:
        db.executemany("UPDATE substream_events SET delivered=? WHERE id=?", [(time.time(), i) for i, _, _ in rows])
    return True


def send(bridge, parent, stream, text):
    """The parent's message to one sub-workstream: typed now if it is idle, otherwise when it next is."""
    with bridge.database() as db:
        row = link(db, stream)
    if not row or row[0] != parent:
        raise ValueError("Not a sub-workstream of this workstream.")
    if not text.strip():
        raise ValueError("Write a message for the sub-workstream.")
    with bridge.database() as db:
        waiting = db.execute("SELECT 1 FROM substream_messages WHERE stream=? AND delivered IS NULL", (stream,)).fetchone()
    if not waiting and manager.tell(bridge, stream, text):
        return "sent"
    with bridge.database() as db:
        db.execute("INSERT INTO substream_messages (parent,stream,text,created) VALUES (?,?,?,?)",
                   (parent, stream, text, time.time()))
    return "queued"


def tick(bridge):
    report_reviews(bridge)
    with bridge.database() as db:
        pending = db.execute("""SELECT stream, min(id) FROM substream_messages WHERE delivered IS NULL
                                GROUP BY stream ORDER BY min(id)""").fetchall()
    for stream, message_id in pending:
        # One message per tick: the next waits until the agent has taken this one and stopped again.
        with bridge.database() as db:
            text, = db.execute("SELECT text FROM substream_messages WHERE id=?", (message_id,)).fetchone()
        if manager.tell(bridge, stream, text):
            with bridge.database() as db:
                db.execute("UPDATE substream_messages SET delivered=? WHERE id=?", (time.time(), message_id))
    with bridge.database() as db:
        parents = [p for p, in db.execute("SELECT DISTINCT parent FROM substream_events WHERE delivered IS NULL")]
    for parent in parents:
        deliver(bridge, parent)


def hook_outcome(bridge, key, sid, event):
    """Decide a hook event for a parent or sub-workstream terminal, or return None to leave it to the manager."""
    if event.get("agent_id"):
        return None
    name, tool = event.get("hook_event_name"), event.get("tool_name") or ""
    stream = bridge.terminal_owner(key)
    with bridge.database() as db:
        sub, children_keys = link(db, stream), kids(db, stream)
    if sub:
        if name == "PreToolUse" and tool == "AskUserQuestion":
            return manager.Outcome(manager.pre_tool("deny", permissionDecisionReason=ASK), "Working",
                                   "Claude is writing its question for the manager.")
        if name == "Stop":
            return manager.NOTHING  # Its parent reviews its stops, not the global manager.
        return None
    if not children_keys or name != "Stop" or handed_off(str(event.get("last_assistant_message") or "")):
        return None
    with bridge.database() as db:
        if owner_turn(db, key):
            return None
        rows = db.execute("SELECT id,stream,text FROM substream_events WHERE parent=? AND delivered IS NULL ORDER BY id",
                          (stream,)).fetchall()
        if rows:
            db.executemany("UPDATE substream_events SET delivered=? WHERE id=?", [(time.time(), i) for i, _, _ in rows])
            return manager.Outcome({"decision": "block", "reason": message(bridge, db, [(s, t) for _, s, t in rows])},
                                   "Working", "Reading updates from sub-workstreams.")
        marks = ",".join("?" * len(children_keys))
        working = db.execute(f"""SELECT 1 FROM workstream_terminals t JOIN activity a ON a.id=t.id
                                 WHERE t.stream IN ({marks}) AND a.state='Working'""", children_keys).fetchone()
    return manager.NOTHING if working else None


def status(bridge, parent):
    """Plain-text status of a parent's sub-workstreams, for its agent."""
    with bridge.bridge_lock():
        rows = {row["id"]: row for row in bridge.streams()}
    with bridge.database() as db:
        keys = kids(db, parent)
        events = db.execute("SELECT stream,text FROM substream_events WHERE parent=? AND delivered IS NULL ORDER BY id",
                            (parent,)).fetchall()
    lines = []
    for key in keys:
        row = rows.get(key)
        if not row:
            continue
        lines.append(f"{key} · {row['title']} · {row['state']} · {' '.join(str(row['detail']).split())[:300]}")
        if row.get("reviewHistory"):
            lines.append(f"  Review: {row['reviewHistory'][0]['status']}")
    lines.append(f"Queued updates: {len(events)}")
    lines += [f"- {stream}: {text}" for stream, text in events]
    return "\n".join(lines) if keys else "This workstream has no sub-workstreams."
