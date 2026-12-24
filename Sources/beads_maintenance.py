"""Keeps the Beads store small: every bd write is a Dolt commit, and only flattening that history frees the space.

It only ever squashes history. The bd commands that remove closed issues must never run here: completed workstreams
are closed issues. Each run keeps a copy from before, compares every issue with it, and stops for good on a loss.
"""
import contextlib
from datetime import datetime, timezone
import fcntl
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import time

from generated_states import State

QUIET_SIZE = 100_000_000  # From here it runs when no terminal is Working.
ANY_SIZE = 250_000_000  # From here it runs regardless: with many agents a quiet moment may never come.
KEEP = 2
GATE_WAIT = 300  # Waiting holds nobody up.
# 3 s for 50 MB and up to 302 s for 1 GB on a busy Mac (scripts/probes). Killing bd flatten is safe; the store stays whole.
FLATTEN_LIMIT = 600
COMMAND_LIMIT = 300
BACKUP = re.compile(r"beads-auto-\d{8}T\d{6}Z")
PARTIAL = re.compile(BACKUP.pattern + r"\.partial")
UNFINISHED = "unfinished"  # In a backup whose comparison is still due.
COLLECTIONS = ("labels", "dependencies", "comments")
# Not an issue's own content: counts of rows that belong to others, and the lease an agent's heartbeat renews.
DERIVED = ("dependency_count", "dependent_count", "comment_count", "lease_expires_at", "heartbeat_at")
# What a change of status sets besides the fields its event names.
WITH_STATUS = {"status", "started_at", "closed_at", "close_reason"}


class Busy(Exception):
    pass


def run(bridge, now=None):
    """Flatten the store when it has grown. Returns status small, waiting, busy, flattened or failed, and why."""
    result = dict(status="failed", before=0, after=0, reason="")
    marker = bridge.ROOT / "beads-maintenance-failed.txt"
    with (bridge.ROOT / "beads-maintenance.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return dict(result, status="busy", reason="Another run has not finished.")
        try:
            result["before"] = result["after"] = store_size(bridge)
            if marker.exists():
                result["reason"] = marker.read_text().strip() or f"Shrinking the Beads store is stopped by {marker}."
                return result
            maintain(bridge, marker, now, result)
        except Busy as busy:
            result.update(status="busy", reason=str(busy))
        except Exception as error:
            result.update(status="failed", reason=f"Meridian could not shrink the Beads store: {error}")
    return result


def maintain(bridge, marker, now, result):
    backups = bridge.ROOT / "backups"
    for folder in folders(backups, PARTIAL):
        shutil.rmtree(folder)
    # A run that ended before its comparison, such as in a power cut. Nothing else may happen before it is settled.
    for folder in folders(backups, BACKUP):
        if (folder / UNFINISHED).exists():
            if not compare(bridge, folder, marker, result):
                return
            rotate(backups)
    if result["before"] < QUIET_SIZE:
        result["status"] = "small"
        return
    if result["before"] < ANY_SIZE and working(bridge):
        result.update(status="waiting", reason="A terminal is working.")
        return
    if shutil.disk_usage(bridge.ROOT).free < 3 * result["before"]:
        result["reason"] = (f"The Beads store has grown to {result['before'] / 1e6:.0f} MB, and there is too little free "
                            "disk space to shrink it safely. Free up three times that much.")
        return
    folder = back_up(bridge, backups, now, result)
    started, error = time.monotonic(), None
    try:
        # bd flatten throws uncommitted changes away, such as those of a bd that was killed or runs in batch mode.
        bd(bridge, bridge.ROOT, bridge.ROOT / ".beads", "dolt", "commit", timeout=COMMAND_LIMIT)
        bd(bridge, bridge.ROOT, bridge.ROOT / ".beads", "flatten", "--force", timeout=FLATTEN_LIMIT)
    except (ValueError, OSError, subprocess.SubprocessError) as failure:
        error = failure  # It may have changed the store all the same, so compare first.
    result["flattenSeconds"] = round(time.monotonic() - started, 2)
    result["after"] = store_size(bridge)
    if not compare(bridge, folder, marker, result):
        return
    if error:
        result["reason"] = f"Beads could not flatten its history; no task changed. Meridian tries again later. {error}"
    elif result["after"] > 0.9 * result["before"]:
        result["reason"] = (f"Flattening the Beads history freed no space: the store still takes "
                            f"{result['after'] / 1e6:.0f} MB. No task changed. Meridian tries again later.")
    else:
        result["status"] = "flattened"
    rotate(backups)


def rotate(backups):
    settled = [folder for folder in folders(backups, BACKUP) if not (folder / UNFINISHED).exists()]
    for old in settled[:-KEEP]:
        shutil.rmtree(old)


def folders(backups, pattern):
    """This module's own backups, oldest first. Every other folder there belongs to somebody else."""
    if not backups.is_dir():
        return []
    return sorted(p for p in backups.iterdir() if pattern.fullmatch(p.name) and p.is_dir() and not p.is_symlink())


def store_size(bridge):
    beads, size = bridge.ROOT / ".beads", 0
    try:
        if json.loads((beads / "metadata.json").read_text()).get("dolt_mode") != "embedded":
            return 0
    except FileNotFoundError:
        return 0
    for parent, _, names in os.walk(beads / "embeddeddolt"):
        for name in names:
            with contextlib.suppress(FileNotFoundError):  # bd replaces files while this reads.
                size += os.stat(os.path.join(parent, name)).st_size
    return size


def working(bridge):
    """Whether an agent is in the middle of a turn. A row left by a vanished terminal does not count."""
    with contextlib.closing(bridge.database()) as db:
        keys = [key for key, in db.execute(
            f"SELECT id FROM activity WHERE state='{State.WORKING}' AND id NOT IN (SELECT id FROM closed_terminals)")]
    legacy = bridge.legacy_sessions() if keys else ()
    return any(key in legacy or (bridge.TERMINALS / key).is_socket() for key in keys)


@contextlib.contextmanager
def gate(bridge, result):
    """Hold Beads' own maintenance lock, which every bd command shares. While it is held they fail with "gate busy"."""
    with (bridge.ROOT / ".beads/embeddeddolt.gate.lock").open("a") as lock:
        end = time.monotonic() + GATE_WAIT
        while True:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() > end:
                    raise Busy("Beads was in use the whole time.") from None
                time.sleep(0.005)
        started = time.monotonic()
        try:
            yield
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)
            result.setdefault("gateSeconds", []).append(round(time.monotonic() - started, 3))


def clone(source, target):
    """Copy a store without taking disk space, and cut the copy off from the live store's Dolt backup."""
    target.mkdir(parents=True, exist_ok=True)
    subprocess.run(["cp", "-cR", str(source / "embeddeddolt"), str(target / "embeddeddolt")], check=True, capture_output=True)
    states = list((target / "embeddeddolt").rglob("repo_state.json"))
    if not states:
        raise ValueError("this is not a store layout Meridian knows (no repo_state.json).")
    for path in states:
        path.write_text(json.dumps(dict(json.loads(path.read_text()), backups={}, remotes={})))


def back_up(bridge, backups, now, result):
    backups.mkdir(mode=0o700, exist_ok=True)
    beads = bridge.ROOT / ".beads"
    moment = datetime.fromtimestamp(time.time() if now is None else now, timezone.utc)
    folder = backups / moment.strftime("beads-auto-%Y%m%dT%H%M%SZ")
    partial = folder.with_name(folder.name + ".partial")
    partial.mkdir(mode=0o700)
    try:
        with gate(bridge, result):
            clone(beads, partial / "before")
        for name in ("metadata.json", "config.yaml"):
            if (beads / name).exists():
                shutil.copyfile(beads / name, partial / "before" / name)
        (partial / UNFINISHED).touch()
        partial.rename(folder)
    except BaseException:
        shutil.rmtree(partial, ignore_errors=True)
        raise
    return folder


def compare(bridge, folder, marker, result):
    """Whether every issue from before is still in the live store. If not, it leaves the marker that stops all runs."""
    after = folder / "after"
    if not after.exists():  # A retry reads the same clone: a later write could hide what the first try would have found.
        partial = folder / "after.partial"
        shutil.rmtree(partial, ignore_errors=True)
        with gate(bridge, result):
            clone(bridge.ROOT / ".beads", partial)
        partial.rename(after)
    # bd writes to whatever it opens, so it opens copies of the copies and the backup stays as it was.
    with opened(bridge, folder, "before") as read_before, opened(bridge, folder, "after") as read_after:
        old, new = export(read_before), export(read_after)
        missing = sorted(key for key in old if key not in new)
        changed = [key for key in old if key in new and content(old[key]) != content(new[key])]
        lost = sorted(key for key in changed if unexplained(old[key], new[key], lambda: new_events(key, read_before, read_after)))
    result["compared"] = dict(before=len(old), after=len(new), missing=len(missing), changed=len(changed),
                              unexplained=len(lost))
    if missing or lost:
        found = [f"{len(keys)} {verb}: {', '.join(keys[:5])}{' …' if len(keys) > 5 else ''}"
                 for keys, verb in ((missing, "missing"), (lost, "changed")) if keys]
        result["reason"] = (f"Meridian stopped shrinking the Beads store, because tasks differ after its last run and no "
                            f"write explains it ({'; '.join(found)}). The copy from before is in {folder / 'before'}. "
                            f"Once you have checked it, delete {marker} to let Meridian go on.")
        marker.write_text(result["reason"] + "\n")
    (folder / UNFINISHED).unlink()
    return not (missing or lost)


@contextlib.contextmanager
def opened(bridge, folder, name):
    """A function that runs bd on a throwaway copy of one of the folder's two clones."""
    home = Path(tempfile.mkdtemp(dir=folder, prefix="compare-"))
    try:
        beads = home / ".beads"
        clone(folder / name, beads)
        shutil.copyfile(folder / "before/metadata.json", beads / "metadata.json")
        (beads / "config.yaml").write_text("backup:\n  enabled: false\n")
        yield lambda *args: bd(bridge, home, beads, *args, timeout=COMMAND_LIMIT)
    finally:
        shutil.rmtree(home, ignore_errors=True)  # What cannot go now goes with its backup.


def bd(bridge, home, beads, *args, timeout):
    # bd's metrics writer outlives the command and would write to a copy that is being removed.
    env = dict(os.environ, HOME=str(home), BEADS_DIR=str(beads), BD_DISABLE_METRICS="1")
    return bridge.run(["bd", *args], cwd=home, env=env, timeout=timeout)


def export(read):
    # Not splitlines(): a title may hold a character that it takes for a line end.
    records = [json.loads(line) for line in read("export", "--all").split("\n") if line]
    return {record.get("id") or f"{record.get('_type')} {record.get('key')}": record for record in records}


def content(record):
    """A record's own data. Labels, dependencies and comments are keyed, because their order means nothing."""
    keyed = {
        "labels": {label: label for label in record.get("labels") or []},
        "dependencies": {(d["depends_on_id"], d["type"]): d for d in record.get("dependencies") or []},
        "comments": {comment["id"]: comment for comment in record.get("comments") or []},
    }
    return {key: value for key, value in {**record, **keyed}.items() if value and key not in DERIVED}


def new_events(key, read_before, read_after):
    """The issue's audit events that the first clone does not hold: the writes since."""
    def events(read):
        return json.loads(read("history", key, "--events", "--json") or "null") or []

    known = {event["id"] for event in events(read_before)}
    return [event for event in events(read_after) if event["id"] not in known]


def unexplained(before, after, read_events):
    """Whether something of an issue is gone or different without an agent's write that did just that.

    An event names the fields it set, the label it removed or the other end of the dependency. Labels, dependencies and
    comments that were only added are no loss.
    """
    old, new = content(before), content(after)
    fields = {key for key in {**old, **new} if key not in COLLECTIONS and old.get(key) != new.get(key)}
    labels, dependencies, comments = (
        {key for key, value in old.get(name, {}).items() if new.get(name, {}).get(key) != value} for name in COLLECTIONS)
    # bd update --parent leaves no event, but it puts the new parent in the old one's place.
    if any(kind == "parent-child" for _, kind in set(new.get("dependencies", {})) - set(old.get("dependencies", {}))):
        dependencies = {(key, kind) for key, kind in dependencies if kind != "parent-child"}
    if comments or "id" not in before:  # Beads cannot delete a comment, and a memory has no events.
        return True
    if not (fields or labels or dependencies):
        return False
    written, notes = set(), set()
    for event in read_events():
        kind, value = event["event_type"], event.get("new_value") or ""
        notes.add((kind, event.get("comment") or value))
        with contextlib.suppress(ValueError):
            named = json.loads(value)
            written |= set(named) | {"updated_at"} if isinstance(named, dict) else set()
        if kind in ("closed", "reopened") or "status" in written:
            written |= WITH_STATUS | {"updated_at"}
    return bool(fields - written
                or any(("label_removed", f"Removed label: {label}") not in notes for label in labels)
                or any(("dependency_removed", f"Removed dependency on {key}") not in notes for key, _ in dependencies))
