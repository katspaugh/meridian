"""Turn checkpoints: snapshots of a workstream's files, rewind, and forks.

The work is in Rust, `core/crates/checkpoints`. This module finds the workstream for it, and starts the workstream of
a fork.
"""
import json

import beads
import core_client
import manager_store
import scoped_rules

ACTIONS = ("checkpoint-create", "checkpoint-list", "checkpoint-rewind", "checkpoint-fork")
STARTED = "Start of the workstream"
BEFORE_PROMPT = "Before your prompt"


def initialize(db):
    db.execute("""CREATE TABLE IF NOT EXISTS checkpoints (stream TEXT, seq INTEGER, tree TEXT NOT NULL,
               head TEXT NOT NULL, kind TEXT NOT NULL, summary TEXT NOT NULL, created REAL NOT NULL,
               PRIMARY KEY(stream,seq))""")
    # The checkpoint the files last matched: the newest one, or the one they were rewound to.
    db.execute("CREATE TABLE IF NOT EXISTS checkpoint_positions (stream TEXT PRIMARY KEY, seq INTEGER NOT NULL)")


def ask(bridge, command, **arguments):
    bridge.database().close()  # Rust opens only a database that is there, in the schema this version writes.
    # Every Git command and lock inside has its own limit. One for the whole call could end a rewind half way.
    return core_client.call(bridge.ROOT, "checkpoints", command, timeout=None, **arguments)


def capture(bridge, issue, summary, kind="turn", prompt=False, first=False):
    return ask(bridge, "capture", stream=issue["id"], worktree=(issue.get("metadata") or {}).get("worktreeRoot"),
               summary=scoped_rules.whole(str(summary)), kind=kind, prompt=prompt, first=first)


def show(bridge, stream):
    return json.loads(bridge.bd("show", stream, "--json"))[0]


def boundary(bridge, terminal, summary=BEFORE_PROMPT):
    """Checkpoint the start or end of an agent's turn. A failure is traced and never reaches the agent."""
    try:
        if terminal.startswith("review-"):
            return
        stream = bridge.terminal_owner(terminal)
        with bridge.database() as db:
            if manager_store.is_question(db, stream):
                return
        if summary == BEFORE_PROMPT:
            # The agent waits for this one, so it does not ask bd.
            issue = dict(id=stream, metadata=beads.known_metadata(bridge, stream))
            if issue["metadata"] is None:
                bridge.trace.record("checkpoint skipped: the workstream's folder is not saved yet")
        else:
            issue = show(bridge, stream)
        if (issue.get("metadata") or {}).get("worktreeRoot"):
            capture(bridge, issue, summary, prompt=summary == BEFORE_PROMPT)
    except Exception as error:
        bridge.trace.record(f"checkpoint failed type={type(error).__name__}")


def baseline(bridge, issue):
    """Where the workstream started, so its first turn can be rewound."""
    try:
        if (issue.get("metadata") or {}).get("worktreeRoot"):
            capture(bridge, issue, STARTED, prompt=True, first=True)
    except Exception as error:
        bridge.trace.record(f"checkpoint failed type={type(error).__name__}")


def history(bridge, stream):
    return ask(bridge, "history", stream=stream)


def rewind(bridge, stream, seq):
    return ask(bridge, "rewind", issue=show(bridge, stream), seq=seq, terminals=str(bridge.terminal_directory()))


def apply(bridge, stream, seq, root):
    ask(bridge, "apply", stream=stream, seq=seq, worktree=root)


def fork(bridge, stream, seq, provider):
    """Start a workstream for `provider` from a checkpoint. The caller holds bridge.lock."""
    made = ask(bridge, "fork", issue=show(bridge, stream), seq=seq, agent=bridge.PROVIDERS.get(provider, provider))
    with bridge.database() as db:
        if bridge.review_chain(db, stream):
            # The fork would lose the limits that keep a pull request author's settings and hooks from running.
            raise ValueError("A pull request under review cannot be forked.")
    return bridge.start_created(bridge.create_stream(
        made.pop("title"), made.pop("folder"), "", provider, return_issue=True,
        prepare=lambda created: apply(bridge, stream, seq, created["worktreeRoot"]), **made))


def command(bridge, action, args):
    if action == "checkpoint-create":
        stream, *summary = args
        return capture(bridge, show(bridge, stream), " ".join(summary) or "Manual checkpoint", "manual")
    if action == "checkpoint-list":
        return history(bridge, *args)
    if action == "checkpoint-rewind":
        return rewind(bridge, *args)
    with bridge.bridge_lock():
        return fork(bridge, *args)
