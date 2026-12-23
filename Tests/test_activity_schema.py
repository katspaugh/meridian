"""activity.sqlite has one numbered schema: it upgrades once and all or nothing, and a reader never waits for a writer."""
from contextlib import closing
import os
from pathlib import Path
import signal
import sqlite3
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

SOURCES = Path(__file__).resolve().parents[1] / "Sources"
sys.path.insert(0, str(SOURCES))
with tempfile.TemporaryDirectory() as home:
    with patch.dict(os.environ, MERIDIAN_HOME=home):
        import streams
import activity_schema as schema

VERSION_0 = (Path(__file__).with_name("activity_schema_v0.sql")).read_text()
# Columns that earlier releases added to existing tables, newest first within each table.
ADDED = {"agy_terminals": ["parked", "started", "folder"], "retro_proposals": ["triggers"],
         "workstream_reviews": ["implementer_model", "implementer_provider"]}
STEPS = ["locked", "backup progress", "backup copied", "backup saved", "migration 1", "versioned", "committed", "wal"]
# A process that opens the database like a bridge call, and stops itself where the first argument says.
# It prints "backup saved" when it saved the backup.
OPEN = """
import os, signal, sys
sys.path.insert(0, sys.argv[1])
import streams, activity_schema
def step(name):
    if name == "backup saved":
        print(name, flush=True)
    if name == sys.argv[2]:
        os.kill(os.getpid(), signal.SIGKILL)
activity_schema.step = step
if len(sys.argv) > 3:
    with open(sys.argv[3], "w"):
        pass
    while os.path.exists(sys.argv[3]):
        pass
streams.database().close()
"""


class Stop(Exception):
    pass


class Failing:
    """A connection whose statements starting with prefix fail with message."""

    def __init__(self, db, prefix, message):
        object.__setattr__(self, "_parts", (db, prefix, message))

    def execute(self, sql, *args):
        db, prefix, message = self._parts
        if sql.startswith(prefix):
            raise sqlite3.OperationalError(message)
        return db.execute(sql, *args)

    def __getattr__(self, name):
        return getattr(self._parts[0], name)

    def __setattr__(self, name, value):
        setattr(self._parts[0], name, value)


def tables(db):
    return [name for name, in db.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")]


def layout(db):
    """Every table's columns with their types, constraints and defaults, and its unique indexes."""
    return {table: ([tuple(row) for row in db.execute(f"PRAGMA table_info({table})")],
                    sorted((row[2], [c[2] for c in db.execute(f"PRAGMA index_info({row[1]})")])
                           for row in db.execute(f"PRAGMA index_list({table})")))
            for table in tables(db) if table != "sqlite_sequence"}


def dump(db, columns=None):
    """Every row of every table, by rowid. columns limits each table to the columns it had before."""
    rows = {}
    for table in tables(db):
        names = (columns or {}).get(table) or [row[1] for row in db.execute(f"PRAGMA table_info({table})")]
        rows[table] = db.execute(f"SELECT {', '.join(names)} FROM {table} ORDER BY rowid").fetchall()
    return rows


def value(kind, row, column):
    kind = kind.upper()
    if "INT" in kind:
        return 1000 * row + column
    if "REAL" in kind:
        return row + column / 10
    return f"row {row} column {column} \u2028 'quoted'"


def version_0(path, older=False):
    """A database as the bridge left it before the schema had a number, with three rows in every table. older also
    drops the columns that earlier releases added later, as on a Mac that has run Meridian for longer."""
    with closing(sqlite3.connect(path)) as db:
        db.executescript(VERSION_0)
        if older:
            for table, columns in ADDED.items():
                for column in columns:
                    db.execute(f"ALTER TABLE {table} DROP COLUMN {column}")
        for table in tables(db):
            if table == "sqlite_sequence":
                continue
            info = list(db.execute(f"PRAGMA table_info({table})"))
            for row in range(1, 4):
                db.execute(f"INSERT INTO {table} VALUES ({', '.join('?' * len(info))})",
                           [value(c[2], row, c[0]) for c in info])
        db.commit()
        return dump(db), {table: [c[1] for c in db.execute(f"PRAGMA table_info({table})")] for table in tables(db)}


class Home(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.path = self.root / "activity.sqlite"
        patcher = patch.object(streams, "ROOT", self.root)
        patcher.start()
        self.addCleanup(patcher.stop)

    def open(self):
        db = streams.database()
        self.addCleanup(db.close)
        return db

    def look(self):
        """A plain connection, as any older bridge or a reader would open."""
        db = sqlite3.connect(self.path, timeout=10)
        self.addCleanup(db.close)
        return db

    def child(self, stop="", ready=None):
        args = [sys.executable, "-c", OPEN, str(SOURCES), stop] + ([str(ready)] if ready else [])
        return subprocess.Popen(args, env=dict(os.environ, MERIDIAN_HOME=str(self.root)), stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, text=True)

    def backups(self):
        folder = self.root / "backups"
        return sorted(p.name for p in folder.iterdir()) if folder.exists() else []

    def assert_upgraded(self, rows, columns):
        db = self.open()
        self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], schema.LATEST)
        self.assertEqual(db.execute("PRAGMA integrity_check").fetchone()[0], "ok")
        self.assertEqual(dump(db, columns), rows)
        self.assertEqual(layout(db), self.fresh_layout())
        self.assertEqual(self.backups(), ["activity-v0.sqlite"])
        with closing(sqlite3.connect(self.root / "backups/activity-v0.sqlite")) as backup:
            self.assertEqual(dump(backup), rows)

    def fresh_layout(self):
        with closing(sqlite3.connect(":memory:")) as db:
            db.executescript(VERSION_0)
            return layout(db)


class NewDatabaseTests(Home):
    def test_new_database(self):
        db = self.open()
        self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], schema.LATEST)
        self.assertEqual(layout(db), self.fresh_layout())
        self.assertEqual(db.execute("PRAGMA journal_mode").fetchone()[0], "wal")
        self.assertEqual(db.execute("PRAGMA synchronous").fetchone()[0], 1)  # NORMAL
        self.assertEqual(db.execute("PRAGMA busy_timeout").fetchone()[0], 10000)
        self.assertEqual(self.backups(), [])
        # Callers rely on the module's usual implicit transactions.
        self.assertFalse(db.in_transaction)
        self.assertEqual(db.isolation_level, "")
        db.execute("INSERT INTO activity (id) VALUES ('t')")
        self.assertTrue(db.in_transaction)

    def test_an_open_at_the_latest_version_runs_no_migration(self):
        self.open().close()
        migration = Mock(side_effect=Stop)
        with patch.dict(schema.MIGRATIONS, {number: migration for number in schema.MIGRATIONS}):
            db = self.open()
        migration.assert_not_called()
        self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], schema.LATEST)

    def test_version_1_is_the_schema_before_it_had_a_number(self):
        # A new table or column is a new migration: databases at version 1 never run version 1 again.
        with closing(sqlite3.connect(":memory:")) as db:
            schema.MIGRATIONS[1](db)
            self.assertEqual(layout(db), self.fresh_layout(),
                             "Version 1 changed. Add the change to activity_schema.MIGRATIONS as a new version instead.")


class UpgradeTests(Home):
    def test_version_0_copy_keeps_every_row(self):
        for older in (False, True):
            with self.subTest(older=older):
                self.setUp()
                rows, columns = version_0(self.path, older)
                self.assert_upgraded(rows, columns)
                if older:
                    db = self.open()
                    self.assertEqual(db.execute("SELECT DISTINCT triggers FROM retro_proposals").fetchall(), [(None,)])

    def test_half_finished_migration_rolls_back_and_runs_again(self):
        rows, columns = version_0(self.path, older=True)
        for point in ("migration 1", "versioned"):
            with self.subTest(point=point):
                def step(name):
                    if name == point:
                        raise Stop(name)
                with patch.object(schema, "step", step), self.assertRaises(Stop):
                    streams.database()
                db = self.look()
                self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 0)
                self.assertEqual(dump(db), rows)  # The columns added before the failure are gone again.
                db.close()
        self.assert_upgraded(rows, columns)

    def test_killed_at_any_step_opens_and_upgrades_next_time(self):
        for point in STEPS:
            with self.subTest(point=point):
                self.setUp()
                rows, columns = version_0(self.path, older=True)
                process = self.child(point)
                output = process.communicate(timeout=60)[0]
                self.assertEqual(process.returncode, -signal.SIGKILL, output)
                self.assert_upgraded(rows, columns)
                self.assertEqual([p.name for p in (self.root / "backups").iterdir()], ["activity-v0.sqlite"])

    def test_ten_processes_migrate_at_once(self):
        rows, columns = version_0(self.path)
        holder = sqlite3.connect(self.path, isolation_level=None)
        self.addCleanup(holder.close)
        holder.execute("BEGIN IMMEDIATE")  # Lines them up behind one lock, as during a busy moment.
        ready = [self.root / f"ready-{n}" for n in range(10)]
        children = [self.child(ready=path) for path in ready]
        deadline = time.monotonic() + 60
        while not all(path.exists() for path in ready) and time.monotonic() < deadline:
            time.sleep(0.02)
        for path in ready:
            path.unlink()
        time.sleep(0.3)
        holder.execute("ROLLBACK")
        results = [(child.wait(timeout=60), child.stdout.read()) for child in children]
        for child in children:
            child.stdout.close()
        self.assertEqual(sorted(results), [(0, "")] * 9 + [(0, "backup saved\n")])  # Exactly one saved it.
        self.assert_upgraded(rows, columns)

    def test_a_failed_alter_rolls_back_and_leaves_version_0(self):
        rows, columns = version_0(self.path, older=True)
        db = sqlite3.connect(self.path, timeout=10)
        self.addCleanup(db.close)
        # agy_terminals gains folder, then started: the second fails after the first ran in the same transaction.
        failing = Failing(db, "ALTER TABLE agy_terminals ADD COLUMN started", "disk I/O error")
        with self.assertRaisesRegex(sqlite3.OperationalError, "disk I/O error"):
            schema.migrate(failing, self.path)
        db.close()
        with closing(sqlite3.connect(self.path)) as plain:
            self.assertEqual(plain.execute("PRAGMA user_version").fetchone()[0], 0)
            self.assertEqual(dump(plain), rows)
            self.assertEqual({t: [c[1] for c in plain.execute(f"PRAGMA table_info({t})")] for t in tables(plain)},
                             columns)
        self.assert_upgraded(rows, columns)

    def test_backup_failure_leaves_the_database_usable(self):
        rows, columns = version_0(self.path)
        (self.root / "backups").write_text("a file where the folder should be")
        with patch.object(schema.trace, "error") as error:
            db = self.open()
            self.assertEqual(db.execute("SELECT count(*) FROM activity").fetchone()[0], 3)
            db.close()
        error.assert_called_once_with("activity upgrade waits for a backup type=FileExistsError")
        with closing(self.look()) as plain:
            self.assertEqual(plain.execute("PRAGMA user_version").fetchone()[0], 0)
            self.assertEqual(plain.execute("PRAGMA journal_mode").fetchone()[0], "delete")  # Nothing changed.
            self.assertEqual(dump(plain), rows)
        (self.root / "backups").unlink()
        self.assert_upgraded(rows, columns)

    def test_newer_version_is_left_alone(self):
        rows, columns = version_0(self.path, older=True)
        with closing(sqlite3.connect(self.path)) as db:
            db.execute("DROP TABLE agent_errors")
            db.execute(f"PRAGMA user_version={schema.LATEST + 1}")
            before = layout(db)
        db = self.open()
        self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], schema.LATEST + 1)
        self.assertEqual(layout(db), before)
        self.assertEqual(db.execute("SELECT count(*) FROM activity").fetchone()[0], 3)
        self.assertEqual(self.backups(), [])

    def test_an_upgrade_stopped_after_its_backup_copies_again(self):
        version_0(self.path)
        def step(name):
            if name == "backup saved":
                raise Stop(name)
        with patch.object(schema, "step", step), self.assertRaises(Stop):
            streams.database()
        with closing(self.look()) as db:  # Older code writes before the next open.
            db.execute("INSERT INTO activity (id) VALUES ('written since')")
            db.commit()
            rows = dump(db)
        self.open()
        self.assertEqual(self.backups(), ["activity-v0.sqlite"])
        with closing(sqlite3.connect(self.root / "backups/activity-v0.sqlite")) as backup:
            self.assertEqual(dump(backup), rows)

    def test_backup_saved_once(self):
        rows, columns = version_0(self.path)
        (self.root / "backups").mkdir()
        (self.root / "backups/activity-v0.sqlite.partial").write_text("stopped halfway")
        (self.root / "backups/activity-v0.sqlite.partial-journal").write_text("stopped halfway")
        (self.root / "backups/someone-else").mkdir()
        self.open()
        backup = self.root / "backups/activity-v0.sqlite"
        self.assertEqual(stat.S_IMODE(backup.stat().st_mode), 0o600)
        with closing(sqlite3.connect(backup)) as copy:
            self.assertEqual(dump(copy), rows)
            self.assertEqual(copy.execute("PRAGMA user_version").fetchone()[0], 0)
            self.assertEqual(copy.execute("PRAGMA journal_mode").fetchone()[0], "delete")
        self.assertEqual(self.backups(), ["activity-v0.sqlite", "someone-else"])
        saved = backup.stat()
        with closing(self.look()) as db:
            db.execute("INSERT INTO activity (id) VALUES ('later')")
            db.commit()
        self.open()
        self.assertEqual((backup.stat().st_ino, backup.stat().st_mtime_ns), (saved.st_ino, saved.st_mtime_ns))
        self.assertEqual(self.backups(), ["activity-v0.sqlite", "someone-else"])


class ConcurrencyTests(Home):
    def test_reader_finishes_while_a_writer_holds_its_transaction(self):
        writer = self.open()
        writer.execute("INSERT INTO activity (id, state) VALUES ('t', 'Working')")
        writer.commit()
        writer.execute("BEGIN EXCLUSIVE")
        writer.execute("UPDATE activity SET state='Review'")
        started = time.monotonic()
        reader = self.open()
        self.assertEqual(reader.execute("SELECT state FROM activity").fetchall(), [("Working",)])
        self.assertLess(time.monotonic() - started, 2)
        writer.commit()
        self.assertEqual(reader.execute("SELECT state FROM activity").fetchall(), [("Review",)])

    def test_wal_switch_failure_other_than_busy_is_raised(self):
        with closing(self.open()) as db:
            db.execute("PRAGMA journal_mode=DELETE")
        db = self.look()
        with patch.object(schema.trace, "error") as error, \
                self.assertRaisesRegex(sqlite3.OperationalError, "disk I/O error"):
            schema.migrate(Failing(db, "PRAGMA journal_mode=WAL", "disk I/O error"), self.path)
        error.assert_called_once_with("activity WAL switch failed type=OperationalError")
        self.assertEqual(db.execute("PRAGMA busy_timeout").fetchone()[0], 10000)
        self.assertEqual(db.execute("PRAGMA journal_mode").fetchone()[0], "delete")

    def test_wal_switch_never_fails_an_open_and_is_tried_again(self):
        for begin in ("BEGIN", "BEGIN IMMEDIATE"):  # Another process reading, or about to write.
            with self.subTest(begin=begin):
                with closing(self.open()) as db:
                    db.execute("PRAGMA journal_mode=DELETE")  # As left when every earlier switch found the file busy.
                holder = self.look()
                holder.isolation_level = None
                holder.execute(begin)
                holder.execute("SELECT count(*) FROM activity").fetchone()
                started = time.monotonic()
                db = self.open()
                self.assertLess(time.monotonic() - started, 2)
                self.assertEqual(db.execute("PRAGMA journal_mode").fetchone()[0], "delete")
                self.assertEqual(db.execute("PRAGMA busy_timeout").fetchone()[0], 10000)
                self.assertEqual(db.execute("SELECT count(*) FROM activity").fetchone()[0], 0)
                db.close()
                holder.execute("COMMIT")
                holder.close()
                with closing(self.open()) as db:
                    self.assertEqual(db.execute("PRAGMA journal_mode").fetchone()[0], "wal")


if __name__ == "__main__":
    unittest.main()
