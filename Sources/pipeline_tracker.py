"""One Superpowers run per workstream, fed from agent events, and its documents.

Everything is in Rust, `core/crates/pipelines`, which alone writes the tables made here. Its calls open the database
themselves, so none may be made while the caller's transaction has written. Python only looks, before a call for a tool,
whether the tool can concern a pipeline at all: most cannot, and cost no process.
"""
import contextlib
from pathlib import Path
import re
import sys

import core_client
from scoped_rules import whole
import workstream_log as trace

# What a tool call must hold to concern a pipeline. The first can start a run or list a document; the others only
# change a run that is there. Rust looks closer.
STARTS = dict(Skill=re.compile(r"^(superpowers:)?(brainstorming|writing-plans|subagent-driven-development|executing-plans)$"),
              Write=re.compile(r"/docs/superpowers/(specs|plans)/[^/]+\.md$"),
              Edit=re.compile(r"/docs/superpowers/(specs|plans)/[^/]+\.md$"),
              Bash=re.compile(r"\bsdd-workspace\b"))
CHANGES = dict(Skill=re.compile(r"^superpowers:"), Bash=re.compile(r"\b(task-brief|review-package|gh\s+pr\s+(create|merge))\b"))
_unread = False  # Within `unread`.
FIELDS = dict(Skill="skill", Write="file_path", Edit="file_path", Bash="command")


def initialize(db):
    db.execute("CREATE TABLE IF NOT EXISTS pipeline_runs (stream TEXT PRIMARY KEY, run TEXT NOT NULL)")
    db.execute("""CREATE TABLE IF NOT EXISTS pipeline_docs
               (stream TEXT, path TEXT, kind TEXT, title TEXT, mtime REAL, PRIMARY KEY(stream,path))""")
    db.execute("CREATE TABLE IF NOT EXISTS pipeline_scans (stream TEXT PRIMARY KEY, signature TEXT NOT NULL)")
    # Completed workstreams: their events never change a run or list a document.
    db.execute("CREATE TABLE IF NOT EXISTS pipeline_closed (stream TEXT PRIMARY KEY)")


def ask(db, command, /, timeout=15, **arguments):
    """A call on the database that `db` has open. It waits 10 s for the write lock at most."""
    if db.in_transaction:
        raise RuntimeError("The caller's transaction would keep the call waiting.")
    path = Path(db.execute("PRAGMA database_list").fetchone()[2])
    if path.name != "activity.sqlite":
        raise ValueError("Rust opens activity.sqlite, and this connection has another database.")
    return core_client.call(path.parent, "pipelines", command, timeout=timeout, **whole(arguments))


def concerns(db, key, name, args):
    """Whether a tool call can change the pipeline of a terminal's workstream. A read, and no process."""
    if not isinstance(name, str) or not isinstance(args, dict):
        return False
    value = args.get(FIELDS.get(name))
    finds = lambda rules: isinstance(value, str) and name in rules and rules[name].search(value) is not None
    starts = finds(STARTS)
    if not starts and not finds(CHANGES) and not ("github" in name.lower() and "create_pull_request" in name.lower()):
        return False
    owner = "COALESCE((SELECT stream FROM workstream_terminals WHERE id=?1), ?1)"
    closed, running = db.execute(f"""SELECT EXISTS (SELECT 1 FROM pipeline_closed WHERE stream={owner}),
                                            EXISTS (SELECT 1 FROM pipeline_runs WHERE stream={owner})""", (key,)).fetchone()
    return not closed and bool(starts or running)


def tool_event(db, key, name, args, response, now):
    if concerns(db, key, name, args):
        sys.stdout.flush()  # The hook's answer, so that no call can cost the agent it.
        ask(db, "tool", key=key, name=name, args=args, response=response, now=now)


def command_event(db, key, command, output, now):
    if concerns(db, key, "Bash", dict(command=command)):
        ask(db, "command", key=key, command=command, output=output, now=now)


def load(db, stream):
    return ask(db, "load", stream=stream)


def reset(db, stream):
    ask(db, "reset", stream=stream)


def poll_pull_requests(db, streams, now):
    """Apply gh's view of each live run's pull request. Rust gives each gh 20 s."""
    for failed in ask(db, "poll", timeout=None, streams=streams, now=now):
        trace.error("pipeline failed " + failed)


def timestamps(texts):
    """ISO times such as 2026-11-10T05:41:25Z as epoch seconds, 0.0 for each that cannot be parsed."""
    return core_client.call("/", "pipelines", "timestamps", timeout=15, texts=whole(texts)) if texts else []


def timestamp(text):
    return timestamps([text])[0]


@contextlib.contextmanager
def unread():
    """A list that is made inside it holds no pipelines and documents: its reader is a hook of the Lead, which looks at
    neither while its agent waits."""
    global _unread
    outer, _unread = _unread, True
    try:
        yield
    finally:
        _unread = outer


def snapshots(db, streams, now):
    """The rendered run (or None) and the documents, newest first, of each workstream of a refresh. `streams` holds the
    arguments of `snapshot`."""
    if _unread:
        return [(None, []) for _ in streams]
    found = ask(db, "snapshots", timeout=60, streams=streams, now=now) if streams else []
    for failed in filter(None, (row.get("failed") for row in found)):
        trace.error("pipeline failed " + failed)
    return [(row["pipeline"], row["documents"]) for row in found]


def snapshot(db, stream, root, *, created, own_worktree, closed, waiting, active_agents, now):
    """`created`: when the workstream was made, as Beads writes it or in epoch seconds."""
    return snapshots(db, [dict(stream=stream, root=root, created=created, own_worktree=own_worktree, closed=closed,
                               waiting=waiting, active_agents=active_agents)], now)[0]


def guarded(db, default, function, *args, **kwargs):
    """The caller must have no uncommitted writes of its own on db: they are rolled back."""
    try:
        return function(*args, **kwargs)
    except Exception as error:
        db.rollback()
        # Only names: never paths or payload text.
        name = getattr(function, "__name__", type(function).__name__)
        trace.error(f"pipeline failed type={type(error).__name__} in={name}")
        return default
