"""The full Beads issue list, kept in a file while the store has not changed.

Every bridge call is its own process and most of them need the whole list, so the answer of one `bd list` serves the
next ones. Every write changes the root hash in Dolt's manifest and grows its append-only journal; no read does either.
Reads do rewrite both files with the same content, so their modification times say nothing. All this is undocumented,
so a store laid out in any other way is never cached, and no answer is used for longer than MAX_AGE.
"""
import contextlib
import hashlib
import json
import os
import tempfile
import time

import manager_store
import workstream_log as trace

# bd refuses every command with this text while maintenance, such as a flatten, holds its workspace gate.
GATE_BUSY = "workspace gate busy"
GATE_WAIT = 20
MAX_AGE = 60
LISTING = ("--all", "--limit", "0", "--json")


def signature(folder):
    """A string that changes with every write to the store in `folder`, a .beads folder; None for an unknown layout."""
    try:
        if json.loads((folder / "metadata.json").read_text()).get("dolt_mode") != "embedded":
            return None
        database, = (path for path in (folder / "embeddeddolt").iterdir() if (path / ".dolt").is_dir())
        noms = database / ".dolt/noms"
        manifest = (noms / "manifest").read_bytes()
        with os.scandir(noms) as entries:
            # Every command, a read too, writes the manifest through a temporary nbs_manifest_* file.
            files = sorted((entry.name, entry.stat().st_size) for entry in entries
                           if entry.is_file() and not entry.name.startswith("nbs_manifest_"))
    except (OSError, ValueError, AttributeError):
        return None
    return hashlib.sha256(manifest + json.dumps(files).encode()).hexdigest() if manifest else None


def issues(bridge, fresh=False):
    """Every issue. `fresh` always asks bd, for a decision that must not rest on an older answer.
    Raises what bridge.bd raises, and ValueError when bd prints something other than a list."""
    folder, path = bridge.ROOT / ".beads", bridge.ROOT / "cache/issues.json"
    before = signature(folder)
    if before and not fresh:
        found = _load(path, before)
        if found is not None:
            trace.record("issue list unchanged")
            return found
    # The answer is as old as the start of the read, which can take many seconds.
    started = time.time()
    found = _parse(bridge.bd("list", *LISTING))
    # A write during the read may be missing from the answer, so the next refresh must read again.
    if before and signature(folder) == before:
        _save(path, dict(signature=before, read=started, issues=found))
    return found


def children(bridge, parent):
    """Every task of one workstream, always read from bd: its agent has often just changed them."""
    return _parse(bridge.bd("list", "--parent", parent, *LISTING))


def known(bridge):
    """The issues of the last saved answer, whatever its age, and whether nothing changed since; (None, False) when
    none was saved. Never asks bd, which can take many seconds: for a hook, whose agent waits. The app's refreshes keep
    the answer new."""
    path = bridge.ROOT / "cache/issues.json"
    found = _load(path, signature(bridge.ROOT / ".beads"))
    if found is not None:
        return found, True
    try:
        found = json.loads(path.read_bytes())["issues"]
        return (found, False) if isinstance(found, list) else (None, False)
    except (OSError, ValueError, KeyError, TypeError):
        return None, False


def remember_metadata(db, stream, metadata):
    """Keep what a workstream's launch read, because no saved list may have a new workstream yet."""
    saved = json.dumps(metadata, sort_keys=True)
    if manager_store.setting(db, "metadata:" + stream) != saved:
        manager_store.set_setting(db, "metadata:" + stream, saved)


def known_metadata(bridge, stream):
    """A workstream's metadata without asking bd, or None. Its folders and branch are those of its creation."""
    with bridge.database() as db:
        saved = manager_store.setting(db, "metadata:" + stream)
    if saved is not None:
        return json.loads(saved)
    # Launched by a version that did not keep it.
    return next((issue.get("metadata") or {} for issue in known(bridge)[0] or [] if issue["id"] == stream), None)


def _parse(output):
    found = json.loads(output or "null")
    if found is None:
        return []
    if not isinstance(found, list):
        raise ValueError("Beads did not return a list of issues.")
    return found


def _load(path, current):
    """The saved issues, or None when they are missing, unreadable, too old or from another state of the store."""
    try:
        saved = json.loads(path.read_bytes())
        if saved["signature"] == current and 0 <= time.time() - saved["read"] < MAX_AGE \
                and isinstance(saved["issues"], list):
            return saved["issues"]
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return None


def _save(path, answer):
    """Best effort: without a saved answer the next call asks bd."""
    try:
        path.parent.mkdir(mode=0o700, exist_ok=True)
        # Private from the start: mkstemp creates the file with mode 0600.
        handle, name = tempfile.mkstemp(dir=path.parent, prefix=path.name)
        try:
            with os.fdopen(handle, "w") as file:
                json.dump(answer, file)
            os.replace(name, path)
        except BaseException:
            with contextlib.suppress(OSError):
                os.unlink(name)
            raise
    except OSError as error:
        trace.record(f"issue list not saved type={type(error).__name__}")
