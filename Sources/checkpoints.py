"""Turn checkpoints: snapshots of a workstream's files, rewind, and forks.

A checkpoint is a Git tree kept by refs/meridian/checkpoints/STREAM/SEQ, with its details in activity.sqlite.
It is built in a temporary index, so the worktree's own index, branch and history never change. A rewind changes
files only, and first saves the current ones, so it can be rewound too.
"""
import contextlib
import fcntl
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import time

import beads
from generated_states import State
import manager_store
import workstream_review

ACTIONS = ("checkpoint-create", "checkpoint-list", "checkpoint-rewind", "checkpoint-fork")
STARTED = "Start of the workstream"
BEFORE_PROMPT = "Before your prompt"
BEFORE_REWIND = "Before rewinding to checkpoint "
SHOWN = 50
TIMEOUT = 90
# A prompt waits for its checkpoint, so a slow one is given up.
PROMPT_TIMEOUT = 10
# The owner's repository hooks and Git settings must not act on, or be told about, Meridian's own snapshots.
OPTIONS = ("-c", "core.hooksPath=/dev/null", "-c", "core.fsmonitor=false", "-c", "core.splitIndex=false",
           "-c", "core.safecrlf=false", "-c", "submodule.recurse=false", "-c", "advice.addEmbeddedRepo=false")


def initialize(db):
    db.execute("""CREATE TABLE IF NOT EXISTS checkpoints (stream TEXT, seq INTEGER, tree TEXT NOT NULL,
               head TEXT NOT NULL, kind TEXT NOT NULL, summary TEXT NOT NULL, created REAL NOT NULL,
               PRIMARY KEY(stream,seq))""")
    # The checkpoint the files last matched: the newest one, or the one they were rewound to.
    db.execute("CREATE TABLE IF NOT EXISTS checkpoint_positions (stream TEXT PRIMARY KEY, seq INTEGER NOT NULL)")


def git(root, *args, index=None, data=None, timeout=TIMEOUT, accept=(0,)):
    # A caller inside another repository, such as a Git hook, must not redirect these commands.
    env = {name: value for name, value in os.environ.items() if not name.startswith("GIT_")}
    env.update(LC_ALL="C", GIT_OPTIONAL_LOCKS="0")
    if args[0] == "add":
        env["GIT_LITERAL_PATHSPECS"] = "1"  # check-ignore refuses this setting.
    if index:
        env["GIT_INDEX_FILE"] = str(index)
    proc = subprocess.run(["git", *OPTIONS, "-C", str(root), *args], input=data, capture_output=True, env=env,
                          timeout=timeout)
    if proc.returncode not in accept:
        raise ValueError(proc.stderr.decode(errors="replace").strip() or f"git {args[0]} failed.")
    return proc.stdout


def text(root, *args, **options):
    return git(root, *args, **options).decode().strip()


def worktree(issue):
    root = (issue.get("metadata") or {}).get("worktreeRoot")
    if not root:
        raise ValueError("Checkpoints need a workstream with its own Git worktree.")
    if not Path(root).is_dir():
        raise ValueError(f"The worktree is missing: {root}")
    return Path(root)


@contextlib.contextmanager
def locked(root, timeout=TIMEOUT):
    """One snapshot or rewind of a worktree at a time, across the hooks of all its terminals."""
    path = Path(text(root, "rev-parse", "--absolute-git-dir")) / "meridian-checkpoints.lock"
    deadline = time.monotonic() + timeout
    with path.open("a") as lock:
        while True:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() > deadline:
                    raise ValueError("Another checkpoint of this workstream is still being saved. Try again.")
                time.sleep(0.05)
        yield


@contextlib.contextmanager
def files(root, timeout=TIMEOUT):
    """(index, tree) of the files as they are now: tracked and new ones, without the ignored."""
    with tempfile.TemporaryDirectory(prefix="meridian-checkpoint-") as temp:
        index = Path(temp) / "index"
        actual = Path(text(root, "rev-parse", "--path-format=absolute", "--git-path", "index"))
        if actual.exists():
            # With the index's own time, so Git still rereads a file that changed right after it was written.
            shutil.copy2(actual, index)
        git(root, "add", "-A", "--", ".", index=index, timeout=timeout)
        yield index, text(root, "write-tree", index=index, timeout=timeout)


def names(data):
    return [name for name in data.split(b"\0") if name]


def include_ignored(root, index, target):
    """Add to `index` the ignored files that `target` would replace, so they are saved first. Returns its tree."""
    known = set(names(git(root, "ls-files", "-z", index=index)))
    found = []
    for name in names(git(root, "ls-tree", "-r", "-z", "--name-only", target)):
        path = root / os.fsdecode(name)
        # Git itself refuses to replace a folder of ignored files, or to write through a linked folder.
        if name not in known and (path.is_symlink() or path.is_file()) \
                and path.parent.resolve() == root.resolve() / os.fsdecode(os.path.dirname(name)):
            found.append(name)
    if found:
        git(root, "add", "-f", "--pathspec-from-file=-", "--pathspec-file-nul", index=index, data=b"\0".join(found))
    return text(root, "write-tree", index=index)


def apply(root, index, current, target):
    """Change the files from `current`, which `index` holds, to `target`. Git checks every file first and changes
    none when one was edited since the snapshot or an unsaved file is in the way."""
    git(root, "read-tree", "-m", "-u", current, target, index=index)
    removed = git(root, "diff-tree", "-r", "-z", "--no-renames", "--diff-filter=D", "--name-only", current, target)
    if removed:
        # Dependencies and env files look new to a turn that broke .gitignore. Ignored again, they are not its work.
        kept = git(root, "check-ignore", "-z", "--stdin", index=index, data=removed, accept=(0, 1))
        if kept:
            git(root, "read-tree", current, index=index)
            git(root, "checkout-index", "-z", "--stdin", index=index, data=kept)


def headline(summary):
    """The first line of an agent's reply, without Markdown list or heading marks."""
    for line in str(summary).split("<!--")[0].splitlines():
        line = line.strip().lstrip("#>-").strip()
        if line:
            return line if len(line) <= 140 else line[:139].rstrip() + "…"
    return "Checkpoint"


def find(db, stream, seq):
    return db.execute("SELECT seq,tree,head,summary FROM checkpoints WHERE stream=? AND seq=?", (stream, seq)).fetchone()


def existing(db, stream, seq):
    row = find(db, stream, int(seq))
    if not row:
        raise ValueError(f"This workstream has no checkpoint {seq}.")
    return row


def position(db, stream, seq):
    db.execute("INSERT OR REPLACE INTO checkpoint_positions VALUES (?,?)", (stream, seq))


def save(bridge, root, stream, tree, kind, summary):
    """Record `tree` unless the files already matched the checkpoint they were last at. Returns (seq, created).
    The caller holds the worktree's lock, which makes the next number its own."""
    with bridge.database() as db:
        at = db.execute("SELECT c.seq,c.tree FROM checkpoint_positions p JOIN checkpoints c USING(stream,seq) "
                        "WHERE p.stream=?", (stream,)).fetchone()
        if at and at[1] == tree:
            return at[0], False
        seq = db.execute("SELECT COALESCE(MAX(seq),0)+1 FROM checkpoints WHERE stream=?", (stream,)).fetchone()[0]
    head = text(root, "rev-parse", "HEAD")
    # The ref comes first: it keeps the files from being pruned before a row can offer them.
    git(root, "update-ref", f"refs/meridian/checkpoints/{stream}/{seq}", tree)
    with bridge.database() as db:
        db.execute("INSERT INTO checkpoints VALUES (?,?,?,?,?,?,?)",
                   (stream, seq, tree, head, kind, headline(summary), time.time()))
        position(db, stream, seq)
    return seq, True


def capture(bridge, issue, summary, kind="turn", timeout=TIMEOUT):
    root = worktree(issue)
    with locked(root, timeout), files(root, timeout) as (_, tree):
        seq, created = save(bridge, root, issue["id"], tree, kind, summary)
    return dict(seq=seq, created=created)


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
            capture(bridge, issue, summary, timeout=PROMPT_TIMEOUT if summary == BEFORE_PROMPT else TIMEOUT)
    except Exception as error:
        bridge.trace.record(f"checkpoint failed type={type(error).__name__}")


def baseline(bridge, issue):
    """Where the workstream started, so its first turn can be rewound."""
    try:
        if not (issue.get("metadata") or {}).get("worktreeRoot"):
            return
        with bridge.database() as db:
            if db.execute("SELECT 1 FROM checkpoints WHERE stream=?", (issue["id"],)).fetchone():
                return
        capture(bridge, issue, STARTED, timeout=PROMPT_TIMEOUT)
    except Exception as error:
        bridge.trace.record(f"checkpoint failed type={type(error).__name__}")


def history(bridge, stream):
    with bridge.database() as db:
        return [dict(seq=seq, time=created, kind=kind, summary=summary) for seq, created, kind, summary in db.execute(
            "SELECT seq,created,kind,summary FROM checkpoints WHERE stream=? ORDER BY seq DESC LIMIT ?", (stream, SHOWN))]


def interrupted(transcript):
    """Whether a Claude transcript ends with the owner's Esc, which no hook reports."""
    for line in (workstream_review.tail_lines(transcript) if transcript else []):
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if isinstance(entry, dict) and not entry.get("isSidechain") and entry.get("type") in ("user", "assistant"):
            return entry["type"] == "user" and "[Request interrupted by user" in json.dumps(entry.get("message"))
    return False


def working(bridge, stream):
    with bridge.bridge_lock():
        live = bridge.terminals()
    with bridge.database() as db:
        rows = db.execute(f"""SELECT t.id,t.provider,a.transcript FROM workstream_terminals t JOIN activity a ON a.id=t.id
                             WHERE t.stream=? AND a.state='{State.WORKING}' AND t.id NOT LIKE 'review-%'""", (stream,)).fetchall()
    return any(key in live and not (provider == "claude" and interrupted(transcript)) for key, provider, transcript in rows)


def rewind(bridge, stream, seq):
    issue = show(bridge, stream)
    if issue["status"] == "closed":
        raise ValueError("Reopen this workstream before rewinding it.")
    root = worktree(issue)
    with locked(root):
        with bridge.database() as db:
            seq, target, _, _ = existing(db, stream, seq)
        if working(bridge, stream):
            raise ValueError("An agent is still working in this workstream. Wait for it or interrupt it, then rewind.")
        with files(root) as (index, _):
            current = include_ignored(root, index, target)
            safety, _ = save(bridge, root, stream, current, "safety", BEFORE_REWIND + str(seq))
            apply(root, index, current, target)
        with bridge.database() as db:
            position(db, stream, seq)
    return dict(restored=seq, safety=safety)


def fork(bridge, stream, seq, provider):
    """Start a workstream for `provider` from a checkpoint. The caller holds bridge.lock."""
    issue = show(bridge, stream)
    root, meta = worktree(issue), issue["metadata"]
    with bridge.database() as db:
        seq, target, head, summary = existing(db, stream, seq)
        if bridge.review_chain(db, stream):
            # The fork would lose the limits that keep a pull request author's settings and hooks from running.
            raise ValueError("A pull request under review cannot be forked.")
    exists = lambda commit: commit and not subprocess.run(
        ["git", "-C", str(root), "cat-file", "-e", commit + "^{commit}"], capture_output=True).returncode
    if not exists(head):  # Rewritten and pruned since the checkpoint.
        head = text(root, "rev-parse", "HEAD")
    # Changes and reviews of the fork count from where its source started.
    extra = {name: meta[name] for name in ("worktreeBase", "worktreeBaseRef", "epicBranch") if meta.get(name)}
    extra["forkedFrom"] = f"{stream}#{seq}"
    brief = (f"Forked from {stream} ({issue['title']}) at checkpoint {seq}: {summary}\n"
             "Its files at that point are in this worktree. Uncommitted ones are still uncommitted.")
    if meta.get("epicBranch"):
        brief += f"\nThe pull request base is {meta['epicBranch']}."
    if (issue.get("description") or "").strip():
        brief += "\n\nOriginal request:\n" + issue["description"].strip()

    def prepare(created):
        folder = Path(created["worktreeRoot"])
        with files(folder) as (index, _):
            apply(folder, index, include_ignored(folder, index, target), target)

    name = bridge.PROVIDERS.get(provider, provider)
    return bridge.start_created(bridge.create_stream(
        f"{issue['title']} ({name} fork)", meta.get("sourceFolder") or meta["repository"], "", provider,
        start_commit=head, brief=brief, extra_metadata=extra, prepare=prepare, return_issue=True))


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
