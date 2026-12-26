"""Sub-workstreams: ordinary workstreams that branch from, and open pull requests into, a parent's epic branch.

The parent workstream's own agent manages them. Their stops, review verdicts and pull request changes are
queued here and delivered to the parent's terminal; the parent answers through `tell`.
"""
import json
import os
import re
from pathlib import Path
import shlex
import subprocess
import sys
import time

from generated_states import ReviewStatus, State
import beads
import effects
import manager
import manager_store
import workstream_links as links
import workstream_review

LIMIT = 4
MERGED_REASON = "Merged into the epic branch"  # The close reason that tells a merged sub-workstream from an abandoned one.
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
    """Start a sub-workstream of `parent`. Returns its key and warnings for the parent agent.

    Fetches and pushes run without bridge.lock, which every other command and hook waits on;
    the cap check, the new workstream and its launch hold it."""
    issue, _ = bridge.terminal_issue(parent, allow_closed=True)
    if issue["id"] != parent or issue["status"] == "closed":
        raise ValueError("Reopen this workstream before starting sub-workstreams.")
    if parent_of(issue):
        raise ValueError("Sub-workstreams cannot create sub-workstreams.")
    if not title.strip() or not brief.strip():
        raise ValueError("Give the sub-workstream a title and a brief.")
    check_cap(bridge, parent)
    meta = issue["metadata"]
    root, own = meta.get("worktreeRoot"), meta.get("worktreeBranch")
    if not root or not own or not meta.get("worktreeBase") or not links.repository(root, "origin"):
        raise ValueError("Sub-workstreams need a Git workstream with a GitHub remote.")
    with bridge.database() as db:
        branch = configured_epic(db, parent) or own
    warnings = []
    if branch == own:
        default = default_branch(root)
        git(root, "fetch", "--quiet", "--no-tags", "origin", default)
        if git(root, "merge-base", "--is-ancestor", meta["worktreeBase"], "refs/remotes/origin/" + default,
               check=False).returncode:
            raise ValueError(f"This workstream did not start from {default}, so it cannot be an epic. "
                             f"Start a new workstream from {default}, or use an existing branch with "
                             f"{command(bridge, 'substream-epic', parent)} BRANCH.")
        if git(root, "status", "--porcelain").stdout.strip():
            warnings.append("Uncommitted changes in this workstream are not included in the sub-workstream.")
        pushed = git(root, "push", "--quiet", "origin", f"{branch}:refs/heads/{branch}", check=False)
        if pushed.returncode:
            raise ValueError("Could not push the epic branch to origin. Pull it from origin if it moved, then try again.\n"
                             + pushed.stderr.strip()[-500:])
    # A configured epic branch lives on origin; the parent's own branch is not part of it.
    fetched = git(root, "fetch", "--quiet", "--no-tags", "origin", f"+{branch}:refs/remotes/origin/{branch}", check=False)
    if fetched.returncode:
        raise ValueError(f"Cannot fetch the epic branch {branch} from origin.\n" + fetched.stderr.strip()[-500:])
    tip = git(root, "rev-parse", "refs/remotes/origin/" + branch).stdout.strip()
    prompt = (brief.strip() + f"\n\nYou are a sub-workstream of {parent} ({issue['title']}), which manages you. "
              f"Your PR base is {branch}.")
    with bridge.bridge_lock():
        check_cap(bridge, parent)
        key = bridge.create_stream(title, meta.get("sourceFolder") or meta["folder"], "",
                                   provider or meta.get("provider", "claude"), start_commit=tip, brief=brief,
                                   extra_metadata=dict(parentStream=parent, epicBranch=branch,
                                                       parentTerminal=terminal or parent))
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


def guide(bridge, key, session_start, *, metadata=None):
    """The part of an agent's context that explains its place in an epic."""
    with bridge.database() as db:
        sub, children_keys = link(db, key), kids(db, key)
    if sub:
        parent, epic = sub[0], sub[1]
        return (f"\nThis is a sub-workstream of {parent}, which manages you. Your PR base is {epic}: "
                f"open it with gh pr create --base {epic}, never against the default branch. "
                "Do not use AskUserQuestion or plan mode: end your turn with the question as text and your manager "
                "will answer. Do not create sub-workstreams or merge pull requests.")
    if not children_keys and not offer(bridge, key, refresh=session_start, metadata=metadata):
        return ""
    text = (f"\nPrefer sub-workstreams over Task-tool subagents for parallel work that changes code. "
            "Each gets its own worktree, terminal and pull request that the owner can watch. Start one with "
            f"{command(bridge, 'substream', key)} \"Title\" \"Brief with the acceptance criteria\" [claude|codex|opencode]. "
            f"Up to {LIMIT} can be active at once. " + epic_text(bridge, key)
            + " Keep using subagents for short searches and reading.")
    if not children_keys:
        return text
    text += duties(bridge, key)
    if session_start:
        issues, current = beads.known(bridge)
        lines = [f"{c['id']} [{c['status']}] {c['title'][:140]}" for c in children(issues or [], key) if c["status"] != "closed"]
        with bridge.database() as db:
            count = queued(db, key)
        text += "\nOpen sub-workstreams:\n" + ("\n".join(lines) or "(none)" if current else "\n".join(
            [*lines, f"The list may miss the latest changes. Check it with {command(bridge, 'substreams', key)}"]))
        text += f"\nQueued updates: {count}"
    return text


def link(db, stream):
    """(parent, epic, terminal, title) when `stream` is a sub-workstream."""
    return db.execute("SELECT parent,epic,terminal,title FROM substream_links WHERE stream=?", (stream,)).fetchone()


def configured_epic(db, parent):
    """An existing branch chosen as the parent's epic branch, or None when the parent's own branch is the epic."""
    return manager_store.setting(db, "epic_branch:" + parent) or None


def set_epic(bridge, parent, branch):
    """Use an existing branch on origin, instead of the parent's own branch, as the epic branch.

    New sub-workstreams branch from it and target it, and the epic pull request is the one from it."""
    branch = branch.strip()
    issue_ = issue(bridge, parent)
    if issue_["id"] != parent or issue_["status"] == "closed":
        raise ValueError("Reopen this workstream before choosing its epic branch.")
    if parent_of(issue_):
        raise ValueError("A sub-workstream cannot have its own epic branch.")
    meta = issue_.get("metadata") or {}
    root = meta.get("worktreeRoot")
    if not root or not meta.get("worktreeBranch") or not links.repository(root, "origin"):
        raise ValueError("Epic branches need a Git workstream with a GitHub remote.")
    if not branch or branch.startswith("-") or git(root, "check-ref-format", "--branch", branch, check=False).returncode:
        raise ValueError(f"{branch!r} is not a branch name.")
    default = default_branch(root)
    if branch == default:
        raise ValueError(f"The default branch {default} cannot be an epic branch.")
    if git(root, "fetch", "--quiet", "--no-tags", "origin", f"+{branch}:refs/remotes/origin/{branch}",
           check=False).returncode:
        raise ValueError(f"Cannot find {branch} on origin. Push it first.")
    issues = beads.issues(bridge)
    open_keys = {c["id"] for c in children(issues, parent) if c["status"] != "closed"}
    with bridge.database() as db:
        others = sorted(s for s, epic in db.execute("SELECT stream,epic FROM substream_links WHERE parent=?", (parent,))
                        if s in open_keys and epic != branch)
        if others:
            raise ValueError(f"Open sub-workstreams target another epic branch: {', '.join(others)}. "
                             "Merge or close them first.")
        if branch == meta["worktreeBranch"]:
            db.execute("DELETE FROM manager_settings WHERE key=?", ("epic_branch:" + parent,))
        else:
            manager_store.set_setting(db, "epic_branch:" + parent, branch)
        # The epic pull request is the one from the new branch; Meridian adopts or opens it.
        db.execute("DELETE FROM manager_settings WHERE key=?", ("epic_pr:" + parent,))
        manager_store.set_setting(db, "substream_offer:" + parent, "1")
    try:
        # Choosing a branch only adopts its pull request; a draft is opened after the first sub-workstream merge.
        url = ensure_epic_pr(bridge, parent, create=False)
    except Exception as error:
        return f"Epic branch: {branch}. Its pull request could not be adopted ({str(error)[:300]})."
    return f"Epic branch: {branch}." + (f" Epic pull request: {url}" if url else "")


def kids(db, parent):
    return [row[0] for row in db.execute("SELECT stream FROM substream_links WHERE parent=? ORDER BY rowid", (parent,))]


def owner_turn(db, terminal):
    """True while the owner is in a recent conversation with this terminal."""
    row = db.execute("SELECT user_prompt_time FROM manager_terminals WHERE terminal=?", (terminal,)).fetchone()
    return owner_spoke_last(db, terminal) and time.time() - row[0] < OWNER_WINDOW


def handed_off(reply):
    return workstream_review.split_handoff(reply) is not None


def awaiting_verdict(db, stream):
    """Whether a review of this sub-workstream has a verdict its parent has not been sent."""
    return db.execute("""SELECT 1 FROM workstream_reviews r WHERE r.stream=? AND NOT EXISTS
                         (SELECT 1 FROM substream_reported WHERE key='review:'||r.id)""", (stream,)).fetchone() is not None


def turn_ended(bridge, key, reply, current=None):
    """Queue what a sub-workstream's finished turn means for its parent. `current(db)`, when given, says whether
    the turn that wrote `reply` is still the terminal's; it is checked in the transaction that queues the event."""
    if key.startswith("review-"):
        return  # Reviewer verdicts reach the parent through report_reviews.
    stream = bridge.terminal_owner(key)
    with bridge.database() as db:
        db.execute("BEGIN IMMEDIATE")
        if current is not None and not current(db):
            return
        row = link(db, stream)
        if not row:
            return
        found = workstream_review.split_handoff(reply)
        if found and awaiting_verdict(db, stream):
            return  # A handoff reaches the parent with its review verdict.
        if found:
            reply = found[0]  # It started no review, so the parent hears of this stop like any other.
        if owner_spoke_last(db, key):
            queue(db, row[0], stream, "owner", "The owner is working with this sub-workstream directly.")
        else:
            queue(db, row[0], stream, "stopped", numbered(" ".join(reply.split()))[:600] or "Finished its turn.")


VERDICTS = {ReviewStatus.PASSED: "Review passed. If its pull request is not open yet, tell it to open it. "
                      "Meridian tells you when its CI is green.",
            ReviewStatus.CHANGES_REQUESTED: "Reviewers requested changes; the findings go to the sub-workstream. There is no second "
                                 "review: check its fixes yourself before you merge.",
            ReviewStatus.INCOMPLETE: "Review could not finish. Look at the sub-workstream's review in Meridian. If neither "
                          "reviewer requested changes, it can hand off again."}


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
            "wrong-base": f"{number} targets {extra} instead of the epic branch. It was asked to retarget it.",
            "wrong-base-merged": f"{number} was merged into {extra}, not the epic branch. Its changes are not in the "
                                 "epic, and the sub-workstream stays open.",
            "ready": f"{number} passed review and its CI is green. Merge it with {extra} SUB.",
            "ready-changed": f"{number} had its review and its CI is green, but the code changed after the review. "
                             f"Check those changes, then merge it with {extra} SUB HEAD, the commit you checked.",
            "ready-unfixed": f"{number} has a green CI, but its reviewers requested changes and the code has not changed "
                             f"since. Settle the findings with it before you merge it with {extra} SUB HEAD, the commit you checked."}[kind]


def target_terminal(bridge, db, parent):
    """The parent terminal that started the newest sub-workstream, or the parent's first terminal."""
    for (terminal,) in db.execute("SELECT terminal FROM substream_links WHERE parent=? ORDER BY rowid DESC", (parent,)):
        if live_terminal(db, parent, terminal):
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
    """Type the parent's queued updates into the terminals that started each sub-workstream."""
    with bridge.database() as db:
        groups = routed(bridge, db, parent)
        focus = manager_store.setting(db, "focus")
        batches = [(terminal, rows, message(bridge, db, [(s, t) for _, s, t in rows]))
                   for terminal, rows in groups.items() if force or terminal != focus]  # Never paste into the owner's prompt.
    delivered = False
    for terminal, rows, text in batches:
        events = [i for i, _, _ in rows]
        key = f"substream-events:{events[0]}"
        if manager.tell(bridge, terminal, text, key=key, events=events):
            delivered = True
            with bridge.database() as db:
                # Another process may have typed this one, before the later events were there.
                typed = effects.message(db, key)["events"]
                db.executemany("UPDATE substream_events SET delivered=? WHERE id=?", [(time.time(), i) for i in typed])
    return delivered


def sub_terminal(bridge, db, stream):
    """The sub-workstream's agent terminal to type into: its first while open, else its newest open one that runs."""
    open_terminals = [t for t, in db.execute(
        """SELECT t.id FROM workstream_terminals t WHERE t.stream=? AND t.id NOT LIKE 'review-%'
           AND t.provider IN ('claude','codex','agy','opencode') AND NOT EXISTS (SELECT 1 FROM closed_terminals c WHERE c.id=t.id)
           ORDER BY t.id=? DESC, t.rowid DESC""", (stream, stream))]
    if open_terminals[:1] == [stream]:
        return stream
    live = bridge.terminals() if open_terminals else set()
    return next((t for t in open_terminals if t in live), None)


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
        # Queued first, so that a message whose sender is killed is typed later, or known to have been typed.
        message_id = db.execute("INSERT INTO substream_messages (parent,stream,text,created) VALUES (?,?,?,?)",
                                (parent, stream, text, time.time())).lastrowid
        terminal = sub_terminal(bridge, db, stream)
        busy = waiting or not terminal or focused(db, terminal)  # Never paste into a prompt the owner may be typing.
    return "sent" if not busy and type_message(bridge, terminal, message_id, text) else "queued"


def type_message(bridge, terminal, message_id, text):
    if not manager.tell(bridge, terminal, text, key=f"substream-message:{message_id}"):
        return False
    with bridge.database() as db:
        db.execute("UPDATE substream_messages SET delivered=? WHERE id=?", (time.time(), message_id))
    return True


def tick(bridge):
    report_reviews(bridge)
    with bridge.database() as db:
        pending = []
        for stream, message_id in db.execute("""SELECT stream, min(id) FROM substream_messages WHERE delivered IS NULL
                                                GROUP BY stream ORDER BY min(id)""").fetchall():
            terminal = sub_terminal(bridge, db, stream)
            if terminal and not focused(db, terminal):
                pending.append((terminal, message_id))
    for terminal, message_id in pending:
        # One message per tick: the next waits until the agent has taken this one and stopped again.
        with bridge.database() as db:
            text, = db.execute("SELECT text FROM substream_messages WHERE id=?", (message_id,)).fetchone()
        type_message(bridge, terminal, message_id, text)
    with bridge.database() as db:
        due = time.time() - float(manager_store.setting(db, "substream_poll_time") or 0) >= POLL_INTERVAL
        if due:
            manager_store.set_setting(db, "substream_poll_time", str(time.time()))
    if due:
        poll_pulls(bridge)
    with bridge.database() as db:
        parents = [p for p, in db.execute("SELECT DISTINCT parent FROM substream_events WHERE delivered IS NULL")]
    for parent in parents:
        deliver(bridge, parent)


def once(db, key):
    return db.execute("INSERT OR IGNORE INTO substream_reported VALUES (?)", (key,)).rowcount == 1


def gh(folder, *args, check=True):
    proc = subprocess.run(["gh", *args], cwd=str(folder), capture_output=True, text=True, timeout=90)
    if check and proc.returncode:
        raise ValueError(proc.stderr.strip() or proc.stdout.strip() or "gh " + " ".join(args[:2]) + " failed.")
    return proc


def branch_pull(folder, branch, state="all"):
    """The newest pull request whose head is this repository's `branch`. gh compares only the name, which a fork's branch
    may have too. A pull request that does not say where it is from counts as a fork's."""
    out = gh(folder, "pr", "list", "--head", branch, "--state", state, "--json",
             "number,url,state,baseRefName,headRefOid,updatedAt,isCrossRepository", "--limit", "1000").stdout
    return next((pull for pull in json.loads(out or "[]") if pull.get("isCrossRepository") is False), None)


def label(url):
    _, _, _, owner, repo, _, number = url.rstrip("/").split("/")[:7]
    return f"{owner}/{repo}#{number}"


def issue(bridge, key):
    return json.loads(bridge.bd("show", key, "--json"))[0]


def ensure_epic_pr(bridge, parent, create=True):
    """Adopt or open the parent's draft pull request into the default branch, once the epic branch is ahead.

    With create=False it only adopts an open pull request, and returns None when there is none."""
    meta = issue(bridge, parent)["metadata"]
    root = meta["worktreeRoot"]
    with bridge.database() as db:
        branch = configured_epic(db, parent) or meta["worktreeBranch"]
    default = default_branch(root)
    existing = branch_pull(root, branch, "open")
    if not existing and not create:
        return None
    if not existing:
        git(root, "fetch", "--quiet", "--no-tags", "origin", f"+{default}:refs/remotes/origin/{default}",
            f"+{branch}:refs/remotes/origin/{branch}")
        ahead = git(root, "rev-list", "--count", f"refs/remotes/origin/{default}..refs/remotes/origin/{branch}").stdout
        if not int(ahead.strip() or 0):
            return None
        title = issue(bridge, parent)["title"]
        # A new one after the last one was merged or closed is another action. The last one is noted at the first attempt, so
        # that a retry after a kill does not take the pull request which that attempt opened for an older one.
        with bridge.database() as db:
            noted, _, last = manager_store.setting(db, "epic_last:" + parent, "").rpartition(":")
        if noted != branch:
            last = (branch_pull(root, branch) or {}).get("number", 0)
            with bridge.database() as db:
                manager_store.set_setting(db, "epic_last:" + parent, f"{branch}:{last}")
        made = effects.run(bridge, "github-pull-create", f"{parent}:{branch}:{last}", parent,
                           dict(folder=root, branch=branch, base=default, after=int(last), title=title,
                                body=f"Epic for the sub-workstreams of {title}."))
        # An earlier attempt may have opened it, and someone closed or merged it since.
        existing = branch_pull(root, branch, "open") or dict(made, baseRefName=default)
    if existing.get("baseRefName") != default:
        raise ValueError(f"The open pull request from {branch} targets {existing.get('baseRefName')}, not {default}. "
                         f"Retarget it to {default} to make it the epic pull request.")
    url = existing["url"]
    with bridge.database() as db:
        links.save(db, parent, "pr", label(url), url)
        manager_store.set_setting(db, "epic_pr:" + parent, url)
    return url


def poll_pulls(bridge):
    with bridge.database() as db:
        rows = db.execute("SELECT stream,parent,epic FROM substream_links ORDER BY rowid").fetchall()
    if rows:
        issues = {i["id"]: i for i in beads.issues(bridge)}
        for stream, parent, epic in rows:
            item = issues.get(stream)
            if not item or item["status"] == "closed":
                continue
            try:
                poll_one(bridge, stream, parent, epic, item["metadata"])
            except Exception as error:
                # One sub-workstream that cannot be read must not stop the others.
                trace(bridge, f"sub-workstream poll failed stream={stream} type={type(error).__name__}")
    retry_epic_prs(bridge)


def relation(bridge, parent, stream):
    with bridge.database() as db:
        row = link(db, stream)
    if not row or row[0] != parent:
        raise ValueError("Not a sub-workstream of this workstream.")
    return row


def merge(bridge, parent, stream, checked=""):
    """Squash-merge a reviewed sub-workstream pull request into the epic branch. Returns what to tell the parent.

    `checked` is the head commit whose changes since the review the parent has read. Nothing reviews those again, so
    without it such a pull request is refused."""
    epic = relation(bridge, parent, stream)[1]
    item = issue(bridge, stream)
    meta = item["metadata"]
    root = meta["worktreeRoot"]
    pull = branch_pull(root, meta["worktreeBranch"])
    if not pull or pull["state"] != "OPEN":
        raise ValueError("This sub-workstream has no open pull request.")
    number = str(pull["number"])
    if pull["baseRefName"] != epic:
        raise ValueError(f"PR #{number} targets {pull['baseRefName']}, not the epic branch {epic}. Retarget it first.")
    with bridge.database() as db:
        review = settled_review(db, stream)
        busy = working(bridge, db, stream)
    if not review and item["status"] == "closed":
        # Nothing reviews a closed sub-workstream, so waiting would never end.
        again = (f"Its agent gets one when it hands off again: {command(bridge, 'tell', parent)} {stream} "
                 "\"Hand off your new work for review.\" If its terminal is closed, start a new sub-workstream."
                 if item.get("close_reason") == MERGED_REASON else "Start a new sub-workstream for this work.")
        raise ValueError(f"PR #{number} has no review, because this sub-workstream is closed. {again}")
    if not review:
        raise ValueError(f"PR #{number} has not finished its review. Wait for the sub-workstream's review.")
    if busy:
        raise ValueError(f"The sub-workstream is still working on PR #{number}. Wait until it stops.")
    # Untracked files are never part of the PR; only handoff evidence may stay untracked.
    handoff = json.loads((Path(review[2]) / "handoff.json").read_text())
    evidence = set(handoff.get("attachmentPaths", [])) | set(handoff.get("localPaths", []))
    untracked = [f for f in git(root, "ls-files", "--others", "--exclude-standard", "-z").stdout.split("\0") if f]
    missing = sorted(set(untracked) - evidence)
    if missing:
        raise ValueError(f"PR #{number} would merge without uncommitted files: {', '.join(missing[:5])}. "
                         "Ask the sub-workstream to commit or remove them.")
    head = git(root, "rev-parse", "HEAD").stdout.strip()
    if git(root, "status", "--porcelain", "--untracked-files=no").stdout.strip() or pull.get("headRefOid") != head:
        raise ValueError(f"Push the sub-workstream's commits before merging PR #{number}.")
    if (review[3] or workstream_review.head_tree(bridge, stream, head) != review[1]) and checked != head:
        raise ValueError(f"PR #{number} is not the code its reviewers passed, and it gets no second review. Read its "
                         f"findings and changes in {root}, then merge it with "
                         f"{command(bridge, 'substream-merge', parent)} {stream} {head}.")
    green = checks_green(root, number, meta["worktreeBranch"])
    if green is None:
        raise ValueError(f"CI on PR #{number} has not reported yet. Meridian tells you when it is green.")
    if not green:
        raise ValueError(f"CI on PR #{number} is not green yet. Meridian tells you when it is.")
    # GitHub refuses the merge if anything was pushed after the reviewed head.
    effects.run(bridge, "github-merge", pull["url"], stream, dict(folder=root, number=number, head=head, base=epic))
    with bridge.database() as db:
        once(db, "merged:" + pull["url"])  # The parent knows; the poll must not report it again.
        want_epic_pr(db, parent)
    try:
        close_merged(bridge, stream, pull["url"])
    except Exception as error:
        trace(bridge, f"sub-workstream close failed stream={stream} type={type(error).__name__}")
        return (f"Merged. Closing the sub-workstream failed ({str(error)[:200]}); Meridian retries it. "
                "The epic pull request is checked on the next poll.")
    try:
        epic_pr = ensure_epic_pr(bridge, parent)
    except Exception as error:
        return (f"Merged. The epic pull request could not be opened yet ({str(error)[:300]}); "
                "Meridian retries it.")
    with bridge.database() as db:
        manager_store.set_setting(db, "epic_pending:" + parent, "0")
    return "Merged." + (" Epic pull request: " + epic_pr if epic_pr else "")


def check_follow_up(bridge, item):
    """Refuse a handoff from a closed workstream, unless it is a sub-workstream that its merge closed. Its agent can
    still go on in the same terminal, and that new work gets a review of its own."""
    with bridge.database() as db:
        row = link(db, item["id"])
    if not row:
        raise ValueError("This workstream is closed. Reopen it, then hand off again.")
    if item.get("close_reason") != MERGED_REASON:
        raise ValueError("This sub-workstream is closed, so its new work needs a new sub-workstream.")
    if issue(bridge, row[0])["status"] == "closed":
        raise ValueError("The parent workstream is closed, so nobody would merge this. Reopen the parent first.")
    check_cap(bridge, row[0])


def check_unmerged(bridge, item, revision):
    """Refuse a merged sub-workstream's handoff when its files, the tree `revision`, are what was merged."""
    meta = item["metadata"]
    pull = branch_pull(meta["worktreeRoot"], meta["worktreeBranch"])
    if pull and pull["state"] == "MERGED" and workstream_review.head_tree(bridge, item["id"], pull["headRefOid"]) == revision:
        raise ValueError("This code is already merged into the epic branch.")


def close_again(bridge, stream):
    """A handoff reopened a merged sub-workstream and then queued no review: leave it as its merge did."""
    try:
        bridge.bd("close", stream, "--force", "--reason", MERGED_REASON)
    except Exception as error:
        trace(bridge, f"sub-workstream close failed stream={stream} type={type(error).__name__}")


def close(bridge, parent, stream, reason):
    relation(bridge, parent, stream)
    if not reason.strip():
        raise ValueError("Say why the sub-workstream is abandoned.")
    meta = issue(bridge, stream)["metadata"]
    pull = branch_pull(meta["worktreeRoot"], meta["worktreeBranch"], "open")
    if pull:
        # Closing it again after someone reopened it is another action, and reopening changed its time.
        effects.run(bridge, "github-pull-close", f"{pull['url']}:{pull.get('updatedAt', '')}", stream,
                    dict(folder=meta["worktreeRoot"], number=str(pull["number"])))
        with bridge.database() as db:
            once(db, "closed:" + pull["url"])
    bridge.bd("close", stream, "--force", "--reason", reason)




def guard(bridge, key, stream, sub, event):
    """Deny merges, wrong-base pull requests and pushes to the default branch outside the epic's rules."""
    tool, tool_input = event.get("tool_name") or "", event.get("tool_input") or {}
    merges, pushes, bases, clicking, acting = [], [], [], False, False
    if MCP_MERGE.search(tool):
        owner, repo = tool_input.get("owner"), tool_input.get("repo")
        merges.append(([str(tool_input.get(name)) for name in ("pullNumber", "pull_number", "number")
                        if tool_input.get(name)], f"{owner}/{repo}" if owner or repo else None))
    else:
        line = str(tool_input.get("command") or "")
        # GH_REPO, or a cd before the merge, points gh at a repository the hook's cwd does not show.
        moved = "GH_REPO" in line
        for tokens in segments(line):
            moved = moved or Path(tokens[0]).name in ("cd", "pushd")
            found = merge_args(tokens)
            if found is not None:
                repo = explicit_repo(tokens)
                merges.append((found, "" if repo is None and moved else repo))
            pushes += push_targets(tokens) or []
            base = pull_base(tokens)
            if base:
                bases.append(base)
            # Pressing Meridian Lead's buttons, such as Merge, is the owner's alone.
            clicking = clicking or (any(Path(t).name == "streams.py" for t in tokens) and "manager-message" in tokens)
            # That would merge without this check, and without those of substream-merge.
            acting = acting or any(Path(t).name.lower() == "meridian" for t in tokens) and {"call", "effects"} <= set(tokens)
    reason = None
    if acting:
        reason = "Only Meridian itself runs meridian call effects. Use its commands, or gh."
    if clicking:
        reason = "Only the owner presses Meridian Lead's buttons."
    if reason is None and merges:
        if sub:
            reason = "Sub-workstreams do not merge pull requests. Your manager workstream merges them."
        elif any(not approved(bridge, key, merging, event.get("cwd"), repo) for merging, repo in merges):
            reoffered = [url for merging, repo in merges if not approved(bridge, key, merging, event.get("cwd"), repo)
                         for url in reoffer(bridge, stream, merging, event.get("cwd"), repo)]
            reason = (f"Merge sub-workstream pull requests with {command(bridge, 'substream-merge', stream)} SUB. "
                      "Any other pull request, such as the epic pull request, is merged only after the owner "
                      "presses Merge on it in Meridian Lead."
                      + (" Meridian Lead offers it to the owner again while its checks are green."
                         if reoffered else ""))
    if reason is None and sub:
        epic = sub[1]
        for subcommand, base in bases:
            if base != epic and (subcommand == "create" or base is not None):
                reason = f"Your pull request must target the epic branch: use --base {epic}."
    if reason is None and pushes and event.get("cwd"):
        try:
            default = default_branch(event["cwd"])
        except (ValueError, OSError, subprocess.SubprocessError):
            default = "main"
        if default in pushes:
            reason = f"Pushing to {default} is the owner's decision."
    if reason:
        return manager.Outcome(manager.pre_tool("deny", permissionDecisionReason=reason), None, None)
    return None


def hook_outcome(bridge, key, sid, event):
    """Decide a hook event for a parent or sub-workstream terminal, or return None to leave it to the manager."""
    name, tool = event.get("hook_event_name"), event.get("tool_name") or ""
    stream = bridge.terminal_owner(key)
    with bridge.database() as db:
        sub, children_keys = link(db, stream), kids(db, stream)
    if not sub and not children_keys:
        return None
    if name == "PreToolUse" and (tool == "Bash" or MCP_MERGE.search(tool)):
        return guard(bridge, key, stream, sub, event)  # Subagents act for this terminal too.
    if event.get("agent_id"):
        return None
    if sub:
        if name == "PreToolUse" and tool == "AskUserQuestion":
            return manager.Outcome(manager.pre_tool("deny", permissionDecisionReason=ASK), State.WORKING,
                                   "Claude is writing its question for the parent.")
        if name == "Stop":
            return manager.NOTHING  # Its parent reviews its stops, not the global manager.
        return None
    if name != "Stop" or handed_off(str(event.get("last_assistant_message") or "")):
        return None
    with bridge.database() as db:
        # Updates go back to the conversation that started the sub-workstreams, outside the owner's own turn.
        rows = routed(bridge, db, stream).get(key) if not owner_turn(db, key) else None
        if rows:
            db.executemany("UPDATE substream_events SET delivered=? WHERE id=?", [(time.time(), i) for i, _, _ in rows])
            return manager.Outcome({"decision": "block", "reason": message(bridge, db, [(s, t) for _, s, t in rows])},
                                   State.WORKING, "Reading updates from sub-workstreams.")
        marks = ",".join("?" * len(children_keys))
        working = [t for t, in db.execute(f"""SELECT t.id FROM workstream_terminals t JOIN activity a ON a.id=t.id
            WHERE t.stream IN ({marks}) AND a.state='{State.WORKING}' AND t.id NOT LIKE 'review-%'
            AND NOT EXISTS (SELECT 1 FROM closed_terminals c WHERE c.id=t.id)""", children_keys)]
    live = bridge.terminals() if working else set()
    return manager.NOTHING if any(t in live for t in working) else None


def annotate(db, rows):
    """Parent rows wait on their sub-workstreams."""
    counts = dict(db.execute("SELECT parent, count(*) FROM substream_events WHERE delivered IS NULL GROUP BY parent"))
    kids = {}
    for row in rows:
        if row.get("parentStream"):
            kids.setdefault(row["parentStream"], []).append(row)
    for row in rows:
        row["queuedUpdates"] = counts.get(row["id"], 0)
        if row["state"] not in (State.REVIEW, State.READY):
            continue
        working = sum(1 for k in kids.get(row["id"], []) if k["state"] == State.WORKING)
        if working:
            row["state"] = State.WORKING
            row["detail"] = f"Waiting on {working} sub-workstream" + ("" if working == 1 else "s")
        if row["queuedUpdates"]:
            n = row["queuedUpdates"]
            row["detail"] = f"{n} update{'' if n == 1 else 's'} for the parent"


def managed(rows):
    """Rows as the global manager sees them: each sub-workstream folded into its parent."""
    kids = {}
    for row in rows:
        if row.get("parentStream"):
            kids.setdefault(row["parentStream"], []).append(row)
    result = []
    for row in rows:
        if row.get("parentStream"):
            continue
        if row["id"] in kids:
            extra = [link for k in kids[row["id"]] for link in k.get("links") or []
                     if link.get("kind") == "pr" and link not in (row.get("links") or [])]
            row = dict(row, links=list(row.get("links") or []) + extra,
                       subStreams=[dict(id=k["id"], title=k["title"], state=k["state"],
                                        detail=" ".join(str(k.get("detail") or "").split())[:200]) for k in kids[row["id"]]])
        result.append(row)
    return result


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


def check_cap(bridge, parent):
    issues = beads.issues(bridge, fresh=True)
    if len([c for c in children(issues, parent) if c["status"] != "closed"]) >= LIMIT:
        raise ValueError(f"This workstream already has {LIMIT} active sub-workstreams. Merge or close one first.")


def epic_text(bridge, key):
    with bridge.database() as db:
        epic = configured_epic(db, key)
    if epic:
        return f"They branch from the epic branch {epic} and their pull requests target it."
    return ("They branch from this workstream's branch, which becomes the epic branch, and their pull requests "
            "target it. To make an existing branch on origin the epic branch instead, run "
            f"{command(bridge, 'substream-epic', key)} BRANCH before starting them.")


def duties(bridge, key):
    with bridge.database() as db:
        epic = configured_epic(db, key)
    after = f"then fetch origin {epic}" if epic else "then git pull"
    return ("\nYou manage this workstream's sub-workstreams. Meridian types their updates into this terminal. "
            f"Check them with {command(bridge, 'substreams', key)}. Answer one with "
            f"{command(bridge, 'tell', key)} SUB \"message\". Each sub-workstream is reviewed once, before its "
            "pull request opens. When Meridian says it is ready, check any changes made after that review and that "
            f"its CI is green, then merge its pull request into the epic branch{' ' + epic if epic else ''} with "
            f"{command(bridge, 'substream-merge', key)} SUB (add the head commit you checked if the code changed after its review), {after}. If two conflict, tell the right one to merge "
            "the epic branch. Abandon one with "
            f"{command(bridge, 'substream-close', key)} SUB \"reason\". Never merge the epic pull request or "
            "anything into the default branch: that is the owner's decision. Do not open another pull request from "
            "the epic branch; Meridian opens or adopts the epic draft pull request. Pull requests that are not a "
            "sub-workstream's are merged after the owner presses Merge. Escalate to the owner only what you cannot decide.")


def offer(bridge, key, refresh=False, *, metadata=None):
    """Whether this workstream may start sub-workstreams. Cached, so a prompt never has to run git. Without the
    workstream's metadata the answer stays as it was."""
    with bridge.database() as db:
        cached = manager_store.setting(db, "substream_offer:" + key)
    if cached is not None and not refresh:
        return cached == "1"
    meta = metadata if metadata is not None else beads.known_metadata(bridge, key)
    if meta is None:
        return cached == "1"
    root = meta.get("worktreeRoot")
    allowed = bool(root and meta.get("worktreeBranch") and not meta.get("parentStream")
                   and links.repository(root, "origin"))
    with bridge.database() as db:
        manager_store.set_setting(db, "substream_offer:" + key, "1" if allowed else "0")
    return allowed


def owner_spoke_last(db, terminal):
    """The owner prompted this terminal after the last message Meridian or a manager typed into it."""
    row = db.execute("SELECT user_prompt_time, tell_time FROM manager_terminals WHERE terminal=?", (terminal,)).fetchone()
    return bool(row and row[0] is not None and (row[1] is None or row[0] > row[1]))


def numbered(text):
    """Name pull requests by number only, so a parent never collects a sub-workstream's PR as its own link."""
    return links.PR.sub(lambda m: "PR #" + m.group(3), text)


def focused(db, terminal):
    return manager_store.setting(db, "focus") == terminal


def poll_one(bridge, stream, parent, epic, meta):
    pull = branch_pull(meta["worktreeRoot"], meta["worktreeBranch"])
    if not pull:
        return
    url, number, retarget = pull["url"], str(pull["number"]), None
    base, state = pull["baseRefName"], pull["state"]
    with bridge.database() as db:
        links.save(db, stream, "pr", label(url), url)
        if once(db, "opened:" + url):
            queue(db, parent, stream, "pr-opened", pull_text("pr-opened", url))
        if state == "OPEN" and base != epic and once(db, f"base:{url}:{pull.get('headRefOid', '')}"):
            queue(db, parent, stream, "wrong-base", pull_text("wrong-base", url, base))
            retarget = f"Retarget PR #{number} to {epic} with gh pr edit {number} --base {epic}."
        if state == "CLOSED" and once(db, "closed:" + url):
            queue(db, parent, stream, "closed", pull_text("closed", url))
        if state == "MERGED" and base != epic:
            if once(db, "wrong-merge:" + url):
                queue(db, parent, stream, "wrong-base-merged", pull_text("wrong-base-merged", url, base))
        elif state == "MERGED":
            if once(db, "merged:" + url):
                queue(db, parent, stream, "merged", pull_text("merged", url))
                want_epic_pr(db, parent)
    if retarget:
        send(bridge, parent, stream, retarget)
    if state == "MERGED" and base == epic:
        close_merged(bridge, stream, url)
    if state == "OPEN" and base == epic:
        notify_ready(bridge, stream, parent, meta, pull)


MCP_MERGE = re.compile(r"merge_pull_request$")


def merge_args(tokens):
    """The arguments of a command that merges a pull request with gh, or None."""
    rest = gh_rest(tokens)
    if rest is None:
        return None
    if rest[:2] == ["pr", "merge"] and not {"--help", "-h"} & set(rest):
        return rest[2:]
    if rest[:1] == ["api"] and any(re.search(r"/pulls/\d+/merge$", t) for t in rest):
        return rest
    return None


def push_targets(tokens):
    """The destination branches of a git push command, or None for other commands."""
    if not tokens or Path(tokens[0]).name != "git":
        return None
    rest = tokens[1:]
    while rest[:1] and rest[0] in ("-C", "-c", "--git-dir", "--work-tree"):
        rest = rest[2:]
    if rest[:1] != ["push"]:
        return None
    args = [t for t in rest[1:] if not t.startswith("-")]
    targets = []
    for spec in args[1:]:
        dest = spec.lstrip("+").split(":")[-1]
        targets.append(dest[len("refs/heads/"):] if dest.startswith("refs/heads/") else dest)
    return targets


def live_terminal(db, parent, terminal):
    owner = db.execute("SELECT stream FROM workstream_terminals WHERE id=?", (terminal,)).fetchone()
    closed = db.execute("SELECT 1 FROM closed_terminals WHERE id=?", (terminal,)).fetchone()
    return bool(owner and owner[0] == parent and not closed)


def route(bridge, db, parent, stream):
    """The parent conversation that started this sub-workstream, while it is open."""
    row = link(db, stream)
    if row and live_terminal(db, parent, row[2]):
        return row[2]
    return target_terminal(bridge, db, parent)


def routed(bridge, db, parent):
    """Undelivered events of a parent, grouped by the terminal each one goes to, in queue order. One that a killed
    process typed, or may have typed, leaves the queue: it is never typed again."""
    tried = {i: state for state, about in effects.messages(db, "substream-events:") if state != "failed"
             for i in about["events"]}
    groups = {}
    for event_id, stream, text in db.execute(
            "SELECT id,stream,text FROM substream_events WHERE parent=? AND delivered IS NULL ORDER BY id", (parent,)).fetchall():
        if event_id not in tried:
            groups.setdefault(route(bridge, db, parent, stream), []).append((event_id, stream, text))
        elif tried[event_id] != "running":
            db.execute("UPDATE substream_events SET delivered=? WHERE id=?", (time.time(), event_id))
    return groups


def want_epic_pr(db, parent):
    """Something was merged into the epic branch: it needs an open pull request, a new one if the last one is over."""
    manager_store.set_setting(db, "epic_pending:" + parent, "1")
    db.execute("DELETE FROM manager_settings WHERE key=?", ("epic_last:" + parent,))


def retry_epic_prs(bridge):
    with bridge.database() as db:
        parents = [key[len("epic_pending:"):] for key, in db.execute(
            "SELECT key FROM manager_settings WHERE key LIKE 'epic_pending:%' AND value='1'")]
    for parent in parents:
        try:
            ensure_epic_pr(bridge, parent)
        except Exception as error:
            trace(bridge, f"epic pull request failed parent={parent} type={type(error).__name__}")
            continue
        with bridge.database() as db:
            manager_store.set_setting(db, "epic_pending:" + parent, "0")


def trace(bridge, text):
    recorder = getattr(bridge, "trace", None)
    if recorder is not None:
        recorder.record(text)


def close_merged(bridge, stream, url):
    """Close a merged sub-workstream once, so the owner can reopen it; a failed close is retried."""
    with bridge.database() as db:
        if db.execute("SELECT 1 FROM substream_reported WHERE key=?", ("closed-sub:" + url,)).fetchone():
            return
        manager_store.set_setting(db, "review_merge:" + stream, str(time.time()))
    # Open tasks stay open, as with Mark complete; the sub-workstream itself is finished.
    bridge.bd("close", stream, "--force", "--reason", MERGED_REASON)
    with bridge.database() as db:
        once(db, "closed-sub:" + url)


def settled_review(db, stream):
    """(id, revision, packet, delivered) of the latest review once it passed or its findings were delivered, else
    None. A review from before the last merge does not cover the current pull request."""
    review = db.execute("""SELECT id,revision,packet,delivered FROM workstream_reviews WHERE stream=? AND created>=?
                           ORDER BY id DESC LIMIT 1""", (stream, workstream_review.last_merge(db, stream))).fetchone()
    statuses = [s for s, in db.execute("SELECT status FROM workstream_reviewers WHERE review=?",
                                       (review[0],))] if review else []
    return review if review and (review[3] == 1 or workstream_review.stage(statuses) == ReviewStatus.PASSED) else None


def working(bridge, db, stream):
    """Whether an agent of the stream is in the middle of a turn, such as one fixing the review's findings. An
    agent whose terminal is gone never ends its turn, so it does not count."""
    rows = db.execute(f"""SELECT t.id FROM workstream_terminals t JOIN activity a ON a.id=t.id
        WHERE t.stream=? AND a.state='{State.WORKING}' AND t.id NOT LIKE 'review-%'
        AND NOT EXISTS (SELECT 1 FROM closed_terminals c WHERE c.id=t.id)""", (stream,)).fetchall()
    return bool(rows) and any(t in bridge.terminals() for t, in rows)


def notify_ready(bridge, stream, parent, meta, pull):
    """Tell the parent once per head when a reviewed pull request's CI turns green."""
    key = f"ready:{pull['url']}:{pull.get('headRefOid', '')}"
    with bridge.database() as db:
        review = settled_review(db, stream)
        if not review or working(bridge, db, stream) or db.execute("SELECT 1 FROM substream_reported WHERE key=?", (key,)).fetchone():
            return
    # The pull request's head decides, not the worktree: a push from elsewhere, or an unpushed edit, is a change too.
    if workstream_review.head_tree(bridge, stream, pull.get("headRefOid", "")) != review[1]:
        kind = "ready-changed"
    else:
        kind = "ready-unfixed" if review[3] else "ready"  # Findings are delivered only when changes were requested.
    if checks_green(meta["worktreeRoot"], str(pull["number"]), meta["worktreeBranch"]) is not True:
        return
    with bridge.database() as db:
        if once(db, key):
            queue(db, parent, stream, "ready", pull_text(kind, pull["url"], command(bridge, "substream-merge", parent)))


def checks_green(root, number, branch):
    """True when every check passed or was skipped, None when none reported, else False.

    All checks, not only required ones: a sub-workstream's base branch is rarely protected. No checks
    counts as green only when no GitHub Actions workflow can run for the branch, so none will ever come. gh's exit code
    says nothing about a cancelled check, so each one is read, and an answer that cannot be read is not green."""
    proc = gh(root, "pr", "checks", number, "--json", "name,bucket", check=False)
    if proc.returncode:
        if "no checks reported" not in (proc.stdout + proc.stderr).lower():
            return False
        files = (Path(root) / ".github/workflows").glob("*.y*ml")
        return None if any(may_check(file.read_text(errors="replace"), branch) for file in files) else True
    try:
        buckets = [check["bucket"] for check in json.loads(proc.stdout)]
    except (ValueError, TypeError, KeyError):
        return False
    return bool(buckets) and all(bucket in ("pass", "skipping") for bucket in buckets)


# Workflow events that never report on a pull request's commit.
UNRELATED = {"workflow_dispatch", "repository_dispatch", "workflow_call", "schedule", "release"}


def may_check(text, branch):
    """Whether this workflow file may run for a pull request from `branch`.

    macOS Python has no YAML parser, so this reads only the usual ways to write triggers. Anything else may run:
    a merge that waits is better than one before its checks."""
    lines = [re.sub(r"(^|\s)#.*", "", line).rstrip() for line in text.splitlines()]
    lines = [line for line in lines if line]
    starts = [i for i, line in enumerate(lines) if re.match(r"""["']?on["']?\s*:""", line)]
    if len(starts) != 1:
        return True
    inline = lines[starts[0]].split(":", 1)[1].strip()
    if inline:
        return not re.fullmatch(r"\w+|\[[\w\s,]+\]", inline) or bool(set(re.findall(r"\w+", inline)) - UNRELATED)
    events = entries(lines[starts[0] + 1:])
    return not events or any(name not in UNRELATED and not (name == "push" and value == "" and skips(body, branch))
                             for name, value, body in events)


def entries(lines):
    """The (key, inline value, deeper lines) of the YAML block that `lines` starts with. A list item is a key too."""
    found, indent = [], None
    for line in lines:
        item = line.strip()
        depth = len(line) - len(line.lstrip()) + item.startswith("- ")  # A list may stand level with its key.
        indent = depth if indent is None else indent
        if not depth or depth < indent:
            break
        if depth > indent:
            found[-1][2].append(line)
        else:
            key, _, value = re.sub(r"^- +", "", item).partition(":")
            found.append((key, value.strip(), []))
    return found


FILTERS = {"branches", "branches-ignore", "tags", "tags-ignore", "paths", "paths-ignore"}


def skips(body, branch):
    """Whether the filters of a push trigger leave out pushes to `branch`."""
    filters = {key: (value, rest) for key, value, rest in entries(body)}
    if set(filters) - FILTERS or "branches-ignore" in filters:
        return False
    if "branches" not in filters:
        return bool({"tags", "tags-ignore"} & set(filters))  # With only tag filters, no push to a branch runs it.
    value, rest = filters["branches"]
    if value and (rest or not re.fullmatch(r"\[.*\]", value)):
        return False
    names = [name.strip().strip("'\"") for name in (value[1:-1].split(",") if value else [key for key, _, _ in entries(rest)])]
    return bool(names) and all(re.fullmatch(r"[\w./-]+", name) and name != branch for name in names)


SEPARATOR = set(";&|()\n")


WRAPPERS = {"env", "command", "exec", "nohup", "time", "sudo", "xargs"}


SHELLS = {"bash", "sh", "zsh", "dash"}


def segments(command, depth=0):
    """The simple commands in a shell line, with wrappers removed and `sh -c` scripts expanded."""
    lexer = shlex.shlex(command.replace("\n", " ; "), posix=True, punctuation_chars=True)
    lexer.whitespace_split = True
    try:
        tokens = list(lexer)
    except ValueError:
        tokens = command.split()
    found, current = [], []
    for token in tokens + [";"]:
        if token and set(token) <= SEPARATOR:
            if current:
                found.extend(simple(current, depth))
            current = []
        else:
            current.append(token)
    return found


def simple(tokens, depth):
    while tokens:
        if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*=.*", tokens[0]):
            tokens = tokens[1:]  # Environment assignments before the command.
        elif Path(tokens[0]).name in WRAPPERS:
            tokens = tokens[1:]
            while tokens and tokens[0].startswith("-"):
                tokens = tokens[1:]
        else:
            break
    if tokens and Path(tokens[0]).name in SHELLS and "-c" in tokens[1:-1] and depth < 3:
        return segments(tokens[tokens.index("-c") + 1], depth + 1)
    return [tokens] if tokens else []


def gh_rest(tokens):
    """The gh subcommand and arguments after global flags, or None for other commands."""
    if not tokens or Path(tokens[0]).name != "gh":
        return None
    rest = tokens[1:]
    while rest[:1] and rest[0] in ("-R", "--repo"):
        rest = rest[2:]
    return [t for t in rest if not t.startswith("--repo=")]


def pull_base(tokens):
    """For gh pr create or gh pr edit: (subcommand, base branch or None). None for other commands."""
    rest = gh_rest(tokens)
    if rest is None or rest[:1] != ["pr"] or rest[1:2] not in (["create"], ["edit"]) or {"--help", "-h"} & set(rest):
        return None
    base = None
    for i, token in enumerate(rest):
        if token in ("--base", "-B") and i + 1 < len(rest):
            base = rest[i + 1]
        elif token.startswith("--base="):
            base = token.split("=", 1)[1]
    return rest[1], base


def explicit_repo(tokens):
    """The repository a gh command names with -R or --repo, anywhere on its line, or None."""
    repo = None
    for i, token in enumerate(tokens):
        short = re.fullmatch(r"-([A-Za-z]*)R(.*)", token)
        if token == "--repo" and i + 1 < len(tokens):
            repo = tokens[i + 1]
        elif token.startswith("--repo="):
            repo = token.split("=", 1)[1]
        elif short:  # -R, -Rowner/repo and combined short flags such as -sR.
            repo = short.group(2) or (tokens[i + 1] if i + 1 < len(tokens) else "")
    return repo


def same_repo(name, repo):
    """Whether gh's OWNER/REPO, HOST/OWNER/REPO or repository URL `name` is `repo` (OWNER/REPO) on github.com."""
    name = name.strip().lower().removesuffix(".git").rstrip("/")
    for prefix in ("https://", "http://"):
        name = name.removeprefix(prefix)
    parts = name.split("/")
    if len(parts) == 3 and parts[0] == "github.com":
        parts = parts[1:]
    return "/".join(parts) == repo.lower()


def target(url, merging, cwd, repo):
    """Whether the merge arguments name the pull request at `url`, in its repository."""
    if url in merging:
        return True
    number = url.rstrip("/").rsplit("/", 1)[-1]
    url_repo = "/".join(url.split("github.com/", 1)[-1].split("/")[:2])
    if not {number, "#" + number} & set(merging):
        return False
    if repo is not None:
        return same_repo(repo, url_repo)
    return bool(cwd) and links.repository(cwd, "origin").lower() == url_repo.lower()


def reoffer(bridge, stream, merging, cwd, repo):
    """After a denied merge, let Meridian Lead post the Merge button again for the parent's pull request.

    The button appears once per pull request head, so a lost or expired approval would otherwise be final."""
    with bridge.database() as db:
        sub_urls = {u for u, in db.execute("""SELECT url FROM links WHERE stream IN
                   (SELECT stream FROM substream_links WHERE parent=?)""", (stream,))}
        urls = [u for u, in db.execute("SELECT url FROM links WHERE stream=? AND kind='pr'", (stream,))
                if u not in sub_urls and target(u, merging, cwd, repo)]
        for url in urls:
            manager_store.set_setting(db, f"pr_ready:{stream}:{url}", "0")
    return urls


def approved(bridge, key, merging, cwd, repo=None):
    """Whether the owner clicked Merge on the pull request being merged, for this terminal, in the last 30 minutes.

    The approval stays until it expires, so a merge that gh refuses, such as one with conflicts, can be retried.
    It names one pull request, which merges only once.

    Meridian Lead posts the Merge button for pull requests linked to the parent, and leaves out any that a
    sub-workstream has linked."""
    with bridge.database() as db:
        stored = manager_store.setting(db, "merge_approval:" + key)
    try:
        url, when = json.loads(stored) if stored else ("", 0)
    except (ValueError, TypeError):
        return False
    return bool(url) and time.time() - when <= 1800 and target(url, merging, cwd, repo)

