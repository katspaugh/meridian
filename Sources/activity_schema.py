"""The schema of activity.sqlite, numbered by PRAGMA user_version.

Version 1 is what the modules' initialize functions created before the schema had a number, ad hoc columns
included. A later change is a new function in MIGRATIONS and a higher LATEST, never an edit to an initialize
function: a database at version 1 or above does not run those again.

Every bridge call and agent hook is its own process, and calls from the previous app version may still be running
while a new one upgrades. So an upgrade runs inside one BEGIN IMMEDIATE transaction, and whichever process takes
the lock first does it for all of them; the rest find the new version once it is theirs. Killed at any point, the
transaction leaves nothing behind and the next open upgrades again. Changes only ever add tables and columns, so
older code keeps working on an upgraded database, and a version from a newer Meridian is left as it is.
"""
from contextlib import closing
import errno
import os
from pathlib import Path
import shutil
import sqlite3

from generated_states import Reason
import workstream_log as trace

LATEST = 3
PAGES = 1024  # Pages copied per backup step.


def step(name):
    """Called at each point of an upgrade. Tests and probes replace it to stop the process there."""


class BackupFailed(Exception):
    pass


def migrate(db, path: Path) -> None:
    """Bring the connection that database() just opened on path to LATEST, then switch it to WAL."""
    if version(db) < LATEST:
        # Only a failed migration stops the open. Otherwise the upgrade rolled back and changed nothing: the database
        # is as the previous release left it, which this one can use, so the open goes on and the next one tries
        # again. A full disk, or another process holding the file for longer than the timeout, must not stop hooks.
        try:
            upgrade(db, Path(path))
        except BackupFailed as error:
            trace.error(f"activity upgrade waits for a backup type={type(error.__cause__).__name__}")
            return
        except sqlite3.OperationalError as error:
            if not busy(error):
                raise
            trace.error("activity upgrade waits for the lock type=OperationalError")
            return
    journal(db)


def version(db):
    return db.execute("PRAGMA user_version").fetchone()[0]


def upgrade(db, path):
    level, db.isolation_level = db.isolation_level, None
    try:
        db.execute("BEGIN IMMEDIATE")
        try:
            step("locked")
            current = version(db)
            if current < LATEST:
                # A new database has nothing to lose, and every test would grow a backups folder.
                if db.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchone():
                    try:
                        back_up(path, current)
                    except (OSError, sqlite3.Error) as error:
                        raise BackupFailed() from error
                for number in range(current + 1, LATEST + 1):
                    MIGRATIONS[number](db)
                    step(f"migration {number}")
                db.execute(f"PRAGMA user_version={LATEST}")
                step("versioned")
            db.execute("COMMIT")
        except BaseException:
            if db.in_transaction:
                try:
                    db.execute("ROLLBACK")
                except sqlite3.Error:
                    pass  # Closing the connection rolls back as well.
            raise
        step("committed")
    finally:
        db.isolation_level = level


def backup_path(path, number):
    return Path(path).parent / "backups" / f"activity-v{number}.sqlite"


def back_up(path, number):
    """Save the database as it is just before the upgrade from version number. The caller holds the write lock, so
    nothing can change while it copies and no other process writes this file. An upgrade that was stopped after its
    copy committed nothing, so the next one copies again: older code may have written rows since."""
    target = backup_path(path, number)
    target.parent.mkdir(mode=0o700, exist_ok=True)
    partial = target.with_name(target.name + ".partial")
    remove(partial)
    # Every open tries again while the upgrade waits, so a disk without room fails here, before writing a copy.
    needed = sum(os.path.getsize(f"{path}{suffix}") for suffix in ("", "-wal") if os.path.exists(f"{path}{suffix}"))
    if shutil.disk_usage(target.parent).free < needed:
        raise OSError(errno.ENOSPC, "no room for the backup", str(target.parent))
    os.close(os.open(partial, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
    try:
        # The connection holding the lock cannot be the source of a backup, so a second one reads the same rows.
        source = sqlite3.connect(Path(path).absolute().as_uri() + "?mode=ro", uri=True, timeout=10)
        with closing(source), closing(sqlite3.connect(partial)) as copy:
            source.backup(copy, pages=PAGES, progress=lambda *_: step("backup progress"))
            # A WAL source makes a WAL copy. One file is easier to keep and to open later.
            copy.execute("PRAGMA journal_mode=DELETE")
        descriptor = os.open(partial, os.O_RDONLY)
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)
        step("backup copied")
        os.replace(partial, target)
        descriptor = os.open(target.parent, os.O_RDONLY)
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)
        step("backup saved")
    except BaseException:
        remove(partial)
        raise


def remove(partial):
    # With the journal of a copy that was stopped: SQLite would replay it into the next copy.
    for suffix in ("", "-journal", "-wal", "-shm"):
        partial.with_name(partial.name + suffix).unlink(missing_ok=True)


def journal(db):
    """Use WAL, so that a reader never waits for a writer. The switch needs the file to itself for a moment, so it
    never waits: while another process is using the database, or if the switch fails, this open goes on as before
    and a later one tries again. WAL then stays with the file."""
    mode = db.execute("PRAGMA journal_mode").fetchone()[0]
    if mode != "wal":
        timeout = db.execute("PRAGMA busy_timeout").fetchone()[0]
        db.execute("PRAGMA busy_timeout=0")
        try:
            mode = db.execute("PRAGMA journal_mode=WAL").fetchone()[0]
            # A read through the new WAL makes macOS's SQLite keep -wal and -shm after the last close. Without them
            # a read-only open, as some probes use, fails until another connection opens the file.
            db.execute("PRAGMA user_version").fetchone()
        except sqlite3.OperationalError as error:
            # Busy: another process is using the file. Anything else is recorded. Either way the upgrade is already
            # committed and the database works in its old mode, so the open goes on and a later one tries again.
            if not busy(error):
                trace.error(f"activity WAL switch failed type={type(error).__name__}")
        finally:
            db.execute(f"PRAGMA busy_timeout={int(timeout)}")
        step("wal")
    # Safe with WAL: a power cut can lose the last commits but never corrupts the file. Not so with a rollback journal.
    if mode == "wal":
        db.execute("PRAGMA synchronous=NORMAL")


def busy(error):
    message = str(error).lower()
    return "locked" in message or "busy" in message


def bridge_tables(db):
    db.execute("CREATE TABLE IF NOT EXISTS activity (id TEXT PRIMARY KEY, session TEXT, state TEXT, detail TEXT, transcript TEXT)")
    db.execute("CREATE TABLE IF NOT EXISTS workstream_terminals (id TEXT PRIMARY KEY, stream TEXT NOT NULL, provider TEXT NOT NULL, title TEXT NOT NULL)")
    db.execute("CREATE TABLE IF NOT EXISTS closed_terminals (id TEXT PRIMARY KEY)")
    db.execute("CREATE TABLE IF NOT EXISTS codex_children (stream TEXT, id TEXT, title TEXT, role TEXT, state TEXT, PRIMARY KEY(stream,id))")
    # The tasks the app shows as blocked right now, so each prompt can remind the agent without a slow Beads read.
    db.execute("""CREATE TABLE IF NOT EXISTS current_blockers (stream TEXT, task TEXT, title TEXT, reason TEXT, action TEXT,
        prerequisites TEXT, seen REAL, PRIMARY KEY(stream,task))""")
    # The detail of each terminal's last error. It counts only while the terminal still shows that detail.
    db.execute("CREATE TABLE IF NOT EXISTS agent_errors (id TEXT PRIMARY KEY, detail TEXT NOT NULL)")


def version_1(db):
    """Every table and column the bridge used before the schema had a number, in the order it created them."""
    import agy_session
    import checkpoints
    import linear_workstreams
    import manager_store
    import pipeline_tracker
    import scoped_rules
    import subagents
    import substreams
    import workflow_data
    import workstream_links
    bridge_tables(db)
    for module in (workstream_links, linear_workstreams, subagents, pipeline_tracker, manager_store, workflow_data,
                   substreams, agy_session, scoped_rules, checkpoints):
        module.initialize(db)


def version_2(db):
    """Why a terminal needs the owner, as a reason beside its words, so that nothing reads it out of the text. A reason
    counts only while its detail is still the row's detail. The previous version writes activity without touching this
    table, so a trigger forgets the reason whenever a row's state or detail changes, whoever writes it: otherwise that
    version could write another state and then the same detail again, and the old reason would count once more. This
    version writes the row first and its reason after. agent_errors stays for the previous version, which still writes
    and reads it; its rows are the first reasons."""
    db.execute("CREATE TABLE IF NOT EXISTS activity_reasons (id TEXT PRIMARY KEY, detail TEXT NOT NULL, reason TEXT NOT NULL)")
    db.execute("""CREATE TRIGGER IF NOT EXISTS activity_reasons_follow AFTER UPDATE OF state, detail ON activity
                  WHEN NEW.state IS NOT OLD.state OR NEW.detail IS NOT OLD.detail
                  BEGIN DELETE FROM activity_reasons WHERE id = NEW.id; END""")
    db.execute("INSERT OR IGNORE INTO activity_reasons (id, detail, reason) SELECT id, detail, ? FROM agent_errors",
               (Reason.ERROR,))


def version_3(db):
    """Lead's commitments, its questions, and what came of its messages."""
    import lead
    lead.initialize(db)


MIGRATIONS = {1: version_1, 2: version_2, 3: version_3}


def missing(error):
    """Whether the database has no activity_reasons yet: its upgrade waits for the lock or a backup, and the open went
    on at version 1. Every row is then judged by its text, as before."""
    return "no such table: activity_reasons" in str(error)


def remember_reason(db, key, detail, reason):
    """Record why the terminal's row, now showing detail, is in its state; None forgets any earlier reason."""
    try:
        if reason is None:
            db.execute("DELETE FROM activity_reasons WHERE id=?", (key,))
        else:
            db.execute("INSERT OR REPLACE INTO activity_reasons (id, detail, reason) VALUES (?,?,?)",
                       (key, str(detail), reason))
    except sqlite3.OperationalError as error:
        if not missing(error):
            raise


def reason(db, key, detail):
    """The terminal's reason while its row still shows detail, else None: the row was written without one, by the
    previous version or for another state, and is judged by its text."""
    try:
        row = db.execute("SELECT reason FROM activity_reasons WHERE id=? AND detail=?", (key, str(detail or ""))).fetchone()
    except sqlite3.OperationalError as error:
        if not missing(error):
            raise
        return None
    return row[0] if row else None


def reasons(db):
    """Every terminal's reason with the detail it was written for, read once for a whole list."""
    try:
        return {key: (detail, why) for key, detail, why in db.execute("SELECT id, detail, reason FROM activity_reasons")}
    except sqlite3.OperationalError as error:
        if not missing(error):
            raise
        return {}
