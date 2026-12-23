"""Flattening the Beads store keeps every issue, and stops for good when it cannot show that it did."""
import ast
import contextlib
from datetime import datetime, timezone
import errno
import fcntl
import io
import json
import os
from pathlib import Path
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

SOURCES = Path(__file__).resolve().parents[1] / "Sources"
sys.path.insert(0, str(SOURCES))
with tempfile.TemporaryDirectory() as home:
    with patch.dict(os.environ, MERIDIAN_HOME=home):
        import streams
import beads_maintenance as maintenance

HELPERS = Path("/Applications/Meridian.app/Contents/Helpers")
BD = str(HELPERS / "bd") if (HELPERS / "bd").exists() else shutil.which("bd")
MB = 1_000_000
NOW = 1_797_000_000.5
LIVE_BACKUP = {"backup_export": {"name": "backup_export", "url": "file:///live/.beads/backup"}}


def stamp(seconds):
    return datetime.fromtimestamp(seconds, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def issue(key, **fields):
    return {"_type": "issue", "id": key, "title": key, "status": "open", "updated_at": stamp(NOW - 9000),
            "dependency_count": 0, "dependent_count": 0, "comment_count": 0, **fields}


class FakeBridge:
    """A bridge whose bd keeps its issues in one JSON file inside the store, so that clones carry them along."""

    def __init__(self, root, size):
        self.ROOT, self.TERMINALS = root, root / "t"
        self.TERMINALS.mkdir()
        self.commands, self.opened, self.events = [], [], {}
        self.on_flatten = lambda: None
        self.flatten_error = None
        self.noms = root / ".beads/embeddeddolt/mx/.dolt/noms"
        self.noms.mkdir(parents=True)
        (self.noms.parent / "repo_state.json").write_text(json.dumps(
            {"head": "refs/heads/main", "remotes": {"origin": {}}, "backups": LIVE_BACKUP, "branches": {}}))
        (root / ".beads/metadata.json").write_text('{"dolt_mode": "embedded", "dolt_database": "mx"}')
        (root / ".beads/config.yaml").write_text("# Beads\n")
        self.save([issue("mx-a", labels=["red"], comments=[{"id": "c1", "text": "hello", "created_at": stamp(NOW - 8000)}]),
                   issue("mx-b", dependencies=[{"issue_id": "mx-b", "depends_on_id": "mx-a", "type": "blocks",
                                                "created_at": stamp(NOW - 8000)}])])
        self.resize(size)

    def resize(self, size):
        with (self.noms / "history").open("wb") as history:
            history.truncate(size)  # Sparse, so 250 MB takes no disk space.

    def load(self, beads=None):
        folder = beads / "embeddeddolt/mx/.dolt/noms" if beads else self.noms
        return json.loads((folder / "issues.json").read_text())

    def save(self, issues):
        (self.noms / "issues.json").write_text(json.dumps(issues))

    def change(self, key, **fields):
        self.save([{**i, **fields} if i["id"] == key else i for i in self.load()])

    def database(self):
        db = sqlite3.connect(self.ROOT / "activity.sqlite")
        db.execute("CREATE TABLE IF NOT EXISTS activity (id TEXT PRIMARY KEY, session TEXT, state TEXT, detail TEXT, transcript TEXT)")
        db.execute("CREATE TABLE IF NOT EXISTS closed_terminals (id TEXT PRIMARY KEY)")
        return db

    def legacy_sessions(self):
        return set()

    def run(self, args, *, cwd, env, timeout=None):
        beads = Path(env["BEADS_DIR"])
        self.commands.append(args)
        self.opened.append((beads, json.loads((beads / "embeddeddolt/mx/.dolt/repo_state.json").read_text())["backups"]))
        if args[1] == "flatten":
            assert beads == self.ROOT / ".beads"
            self.on_flatten()
            if self.flatten_error:
                raise self.flatten_error
            self.resize(1000)
            return "Flattened"
        if args[1] == "export":
            return "\n".join(json.dumps(i) for i in self.load(beads))
        if args[1] == "history":
            return json.dumps(self.events.get(args[2]))
        raise AssertionError(args)

    def ran(self, name):
        return sum(command[1] == name for command in self.commands)


class MaintenanceTests(unittest.TestCase):
    def bridge(self, size=300 * MB):
        # A short path: a Unix socket's may not exceed 104 bytes.
        temp = tempfile.TemporaryDirectory(dir="/tmp", prefix="mx-keep-")
        self.addCleanup(temp.cleanup)
        return FakeBridge(Path(temp.name), size)

    def terminal(self, bridge, key="mx-a", state="Working", live=True):
        with contextlib.closing(bridge.database()) as db, db:
            db.execute("INSERT INTO activity VALUES (?,'s',?,'','')", (key, state))
        if live:
            server = socket.socket(socket.AF_UNIX)
            self.addCleanup(server.close)
            server.bind(str(bridge.TERMINALS / key))

    def backups(self, bridge):
        folder = bridge.ROOT / "backups"
        return sorted(p.name for p in folder.iterdir()) if folder.is_dir() else []

    def marker(self, bridge):
        return bridge.ROOT / "beads-maintenance-failed.txt"

    # When it runs

    def test_below_100_mb_nothing_runs(self):
        bridge = self.bridge(99 * MB)
        result = maintenance.run(bridge, NOW)
        self.assertEqual(result["status"], "small")
        self.assertGreater(result["before"], 98 * MB)
        self.assertEqual((bridge.commands, self.backups(bridge)), ([], []))

    def test_missing_store_is_small(self):
        with tempfile.TemporaryDirectory() as root:
            self.assertEqual(maintenance.run(SimpleNamespace(ROOT=Path(root)), NOW)["status"], "small")

    def test_100_mb_waits_for_a_working_terminal(self):
        bridge = self.bridge(101 * MB)
        self.terminal(bridge)
        self.assertEqual(maintenance.run(bridge, NOW)["status"], "waiting")
        self.assertEqual((bridge.commands, self.backups(bridge)), ([], []))

    def test_100_mb_runs_without_a_working_terminal(self):
        bridge = self.bridge(101 * MB)
        self.terminal(bridge, state="Review")
        result = maintenance.run(bridge, NOW)
        self.assertEqual(result["status"], "flattened", result)
        self.assertGreater(result["before"], 100 * MB)
        self.assertLess(result["after"], MB)

    def test_a_vanished_or_closed_terminal_is_not_working(self):
        bridge = self.bridge(101 * MB)
        self.terminal(bridge, live=False)
        self.terminal(bridge, "mx-b")
        with contextlib.closing(bridge.database()) as db, db:
            db.execute("INSERT INTO closed_terminals VALUES ('mx-b')")
        self.assertEqual(maintenance.run(bridge, NOW)["status"], "flattened")

    def test_250_mb_runs_beside_a_working_terminal(self):
        bridge = self.bridge(251 * MB)
        self.terminal(bridge)
        self.assertEqual(maintenance.run(bridge, NOW)["status"], "flattened")

    def test_second_run_in_parallel_is_busy(self):
        bridge = self.bridge()
        inner = []
        bridge.on_flatten = lambda: inner.append(maintenance.run(bridge, NOW + 5))
        self.assertEqual(maintenance.run(bridge, NOW)["status"], "flattened")
        self.assertEqual([r["status"] for r in inner], ["busy"])
        self.assertEqual(bridge.ran("flatten"), 1)

    def test_gate_held_by_bd_is_busy(self):
        bridge = self.bridge()
        with (bridge.ROOT / ".beads/embeddeddolt.gate.lock").open("a") as gate:
            fcntl.flock(gate, fcntl.LOCK_SH)
            with patch.object(maintenance, "GATE_WAIT", 0.1):
                self.assertEqual(maintenance.run(bridge, NOW)["status"], "busy")
        self.assertEqual((bridge.commands, self.backups(bridge)), ([], []))

    def test_store_is_cloned_while_the_gate_is_held(self):
        bridge = self.bridge()
        held = []
        clone = maintenance.clone

        def checked(source, target):
            if source != bridge.ROOT / ".beads":
                return clone(source, target)
            with (bridge.ROOT / ".beads/embeddeddolt.gate.lock").open("a") as gate:
                try:
                    fcntl.flock(gate, fcntl.LOCK_SH | fcntl.LOCK_NB)
                    held.append(False)
                except BlockingIOError:
                    held.append(True)
            return clone(source, target)

        with patch.object(maintenance, "clone", checked):
            self.assertEqual(maintenance.run(bridge, NOW)["status"], "flattened")
        self.assertEqual(held, [True, True])

    def test_too_little_disk_space_changes_nothing(self):
        bridge = self.bridge()
        with patch.object(maintenance.shutil, "disk_usage", return_value=SimpleNamespace(free=899 * MB)):
            result = maintenance.run(bridge, NOW)
        self.assertEqual(result["status"], "failed")
        self.assertIn("disk space", result["reason"])
        self.assertEqual((bridge.commands, self.backups(bridge), self.marker(bridge).exists()), ([], [], False))

    def test_failure_marker_stops_every_run(self):
        bridge = self.bridge()
        self.marker(bridge).write_text("An issue is missing.")
        result = maintenance.run(bridge, NOW)
        self.assertEqual((result["status"], result["reason"]), ("failed", "An issue is missing."))
        self.assertEqual((bridge.commands, self.backups(bridge)), ([], []))

    # What counts as lost

    def assert_stopped(self, bridge, *mentions):
        result = maintenance.run(bridge, NOW)
        self.assertEqual(result["status"], "failed")
        backup, = self.backups(bridge)
        for text in (*mentions, backup, str(self.marker(bridge))):
            self.assertIn(text, result["reason"])
        self.assertEqual(self.marker(bridge).read_text().strip(), result["reason"])
        kept = json.loads((bridge.ROOT / "backups" / backup / "before/embeddeddolt/mx/.dolt/noms/issues.json").read_text())
        self.assertEqual({i["id"] for i in kept}, {"mx-a", "mx-b"})
        bridge.resize(300 * MB)
        commands = len(bridge.commands)
        self.assertEqual(maintenance.run(bridge, NOW + 1800)["reason"], result["reason"])
        self.assertEqual((len(bridge.commands), self.backups(bridge)), (commands, [backup]))

    def test_missing_issue_stops_further_runs(self):
        bridge = self.bridge()
        bridge.on_flatten = lambda: bridge.save([i for i in bridge.load() if i["id"] != "mx-a"])
        self.assert_stopped(bridge, "mx-a", "missing")

    def test_changed_issue_stops_further_runs(self):
        for lost in (dict(title="Other"), dict(labels=[]), dict(comments=[])):
            with self.subTest(lost):
                bridge = self.bridge()
                bridge.on_flatten = lambda: bridge.change("mx-a", **lost)
                self.assert_stopped(bridge, "mx-a", "changed")

    def test_missing_dependency_stops_further_runs(self):
        bridge = self.bridge()
        bridge.on_flatten = lambda: bridge.change("mx-b", dependencies=[])
        self.assert_stopped(bridge, "mx-b")

    def test_lost_comment_is_not_excused_by_an_update(self):
        # Beads cannot delete a comment, so no agent's write explains one that is gone.
        bridge = self.bridge()
        bridge.on_flatten = lambda: bridge.change("mx-a", comments=[], updated_at=stamp(NOW + 1))
        self.assert_stopped(bridge, "mx-a")

    def test_issue_updated_after_first_clone_is_not_a_failure(self):
        old = {"id": "c1", "text": "hello", "created_at": stamp(NOW - 8000)}
        writes = {
            "update": lambda b: b.change("mx-a", title="Renamed", updated_at=stamp(NOW)),
            # Beads leaves updated_at alone for the next four.
            "comment": lambda b: b.change("mx-a", comments=[old, {"id": "c2", "text": "new", "created_at": stamp(NOW + 1)}],
                                          comment_count=2),
            "dependency": lambda b: b.change("mx-a", dependencies=[
                {"issue_id": "mx-a", "depends_on_id": "mx-c", "type": "blocks", "created_at": stamp(NOW + 1)}]),
            "label": lambda b: (b.change("mx-a", labels=["red", "blue"]),
                                b.events.update({"mx-a": [{"event_type": "label_added", "created_at": stamp(NOW + 1)}]})),
            # A new child or dependent raises a count on an issue that nobody wrote to.
            "child": lambda b: (b.change("mx-a", dependent_count=7), b.save(b.load() + [issue("mx-a.1")])),
        }
        for name, write in writes.items():
            with self.subTest(name):
                bridge = self.bridge()
                bridge.on_flatten = lambda: write(bridge)
                result = maintenance.run(bridge, NOW)
                self.assertEqual(result["status"], "flattened", result)
                self.assertFalse(self.marker(bridge).exists())

    def test_an_older_event_explains_nothing(self):
        bridge = self.bridge()
        bridge.events = {"mx-a": [{"event_type": "label_added", "created_at": stamp(NOW - 60)}]}
        bridge.on_flatten = lambda: bridge.change("mx-a", labels=[])
        self.assert_stopped(bridge, "mx-a")

    def test_memory_must_survive_but_may_be_rewritten(self):
        # A memory carries no time, so a rewritten one cannot be told from a write by an agent.
        memory = {"_type": "memory", "key": "fact", "value": "old"}
        for kept, status in (([{**memory, "value": "new"}], "flattened"), ([], "failed")):
            with self.subTest(status):
                bridge = self.bridge()
                bridge.save(bridge.load() + [memory])
                bridge.on_flatten = lambda: bridge.save(bridge.load()[:2] + kept)
                result = maintenance.run(bridge, NOW)
                self.assertEqual(result["status"], status, result)

    # Interrupted and failing runs

    def test_failing_flatten_is_compared_and_tried_again(self):
        bridge = self.bridge()
        bridge.flatten_error = ValueError("disk I/O error")
        result = maintenance.run(bridge, NOW)
        self.assertEqual(result["status"], "failed")
        self.assertIn("disk I/O error", result["reason"])
        self.assertEqual(bridge.ran("export"), 2)
        self.assertFalse(self.marker(bridge).exists())
        bridge.flatten_error = None
        self.assertEqual(maintenance.run(bridge, NOW + 1800)["status"], "flattened")

    def test_failing_flatten_that_lost_an_issue_stops_further_runs(self):
        bridge = self.bridge()
        bridge.flatten_error = subprocess.TimeoutExpired("bd", 1)
        bridge.on_flatten = lambda: bridge.save(bridge.load()[:1])
        self.assert_stopped(bridge, "mx-b")

    def test_flatten_that_frees_nothing_is_reported(self):
        bridge = self.bridge()
        resize = bridge.resize
        with patch.object(bridge, "resize", lambda size: resize(300 * MB)):
            result = maintenance.run(bridge, NOW)
        self.assertEqual(result["status"], "failed")
        self.assertFalse(self.marker(bridge).exists())

    def test_interrupted_run_is_compared_before_anything_else(self):
        for lost in (False, True):
            with self.subTest(lost=lost):
                bridge = self.bridge()
                bridge.on_flatten = lambda: (_ for _ in ()).throw(KeyboardInterrupt())
                with self.assertRaises(KeyboardInterrupt):
                    maintenance.run(bridge, NOW)
                bridge.on_flatten = lambda: None
                bridge.resize(1000)
                if lost:
                    bridge.save(bridge.load()[:1])
                result = maintenance.run(bridge, NOW + 1800)
                self.assertEqual(result["status"], "failed" if lost else "small", result)
                self.assertEqual(self.marker(bridge).exists(), lost)
                compared = bridge.ran("export")
                maintenance.run(bridge, NOW + 3600)
                self.assertEqual(bridge.ran("export"), compared)

    def test_comparison_that_cannot_get_the_gate_is_left_for_the_next_run(self):
        bridge = self.bridge()
        gate = (bridge.ROOT / ".beads/embeddeddolt.gate.lock").open("a")
        self.addCleanup(gate.close)
        bridge.on_flatten = lambda: fcntl.flock(gate, fcntl.LOCK_SH)
        with patch.object(maintenance, "GATE_WAIT", 0.1):
            result = maintenance.run(bridge, NOW)
        self.assertEqual((result["status"], bridge.ran("export")), ("busy", 0))
        self.assertLess(result["after"], MB)
        fcntl.flock(gate, fcntl.LOCK_UN)
        self.assertEqual(maintenance.run(bridge, NOW + 1800)["status"], "small")
        self.assertEqual(bridge.ran("export"), 2)

    def test_unreadable_export_leaves_the_comparison_for_the_next_run(self):
        bridge = self.bridge()
        run = bridge.run
        bridge.run = lambda args, **k: (_ for _ in ()).throw(ValueError("no export")) if args[1] == "export" else run(args, **k)
        self.assertEqual(maintenance.run(bridge, NOW)["status"], "failed")
        bridge.run = run
        bridge.save(bridge.load()[:1])
        self.assertIn("mx-b", maintenance.run(bridge, NOW + 1800)["reason"])

    def test_copy_that_cannot_be_removed_does_not_fail_the_run(self):
        # bd's metrics writer can outlive the command and add a file while the copy is being removed.
        bridge = self.bridge()
        rmdir = os.rmdir

        def refilled(path, **kwargs):
            if Path(path).name == ".beads":
                raise OSError(errno.ENOTEMPTY, "Directory not empty", path)
            return rmdir(path, **kwargs)

        with patch.object(os, "rmdir", refilled):
            result = maintenance.run(bridge, NOW)
        self.assertEqual(result["status"], "flattened", result)

    # Backups

    def test_keeps_two_automatic_backups_and_every_other_folder(self):
        bridge = self.bridge()
        others = ["beads-before-flatten-2026-12-23", "beads-auto-mine", "beads-auto-20200101T000000Z-copy", "before-main"]
        for name in others:
            (bridge.ROOT / "backups" / name).mkdir(parents=True)
        elsewhere = bridge.ROOT / "elsewhere"
        elsewhere.mkdir()
        (bridge.ROOT / "backups/beads-auto-20200102T000000Z").symlink_to(elsewhere)
        kept = set(others) | {"beads-auto-20200102T000000Z"}
        made = []
        for turn in range(3):
            bridge.resize(300 * MB)
            self.assertEqual(maintenance.run(bridge, NOW + turn * 1800)["status"], "flattened")
            made.append((set(self.backups(bridge)) - kept - set(made)).pop())
        self.assertEqual(set(self.backups(bridge)), kept | set(made[1:]))
        self.assertTrue(elsewhere.is_dir())
        self.assertEqual((bridge.ROOT / "backups" / made[2]).stat().st_mode & 0o777, 0o700)

    def test_unfinished_clone_is_not_a_backup(self):
        bridge = self.bridge()
        with patch.object(maintenance, "clone", side_effect=ValueError("cp failed")):
            self.assertEqual(maintenance.run(bridge, NOW)["status"], "failed")
        self.assertEqual((self.backups(bridge), bridge.commands), ([], []))

    def test_clone_never_points_at_the_live_backup(self):
        bridge = self.bridge()
        self.assertEqual(maintenance.run(bridge, NOW)["status"], "flattened")
        clones = [(beads, backups) for beads, backups in bridge.opened if beads != bridge.ROOT / ".beads"]
        self.assertEqual(len(clones), 2)
        self.assertEqual([backups for _, backups in clones], [{}, {}])
        states = list((bridge.ROOT / "backups").rglob("repo_state.json"))
        self.assertEqual(len(states), 2)
        for path in states:
            state = json.loads(path.read_text())
            self.assertEqual((state["backups"], state["remotes"], state["head"]), ({}, {}, "refs/heads/main"))
        live = json.loads((bridge.noms.parent / "repo_state.json").read_text())
        self.assertEqual(live["backups"], LIVE_BACKUP)

    def test_never_deletes_issues(self):
        bridge = self.bridge()
        maintenance.run(bridge, NOW)
        self.assertEqual({command[1] for command in bridge.commands}, {"flatten", "export"})
        tree = ast.parse(Path(maintenance.__file__).read_text())
        words = [node.value for call in ast.walk(tree) if isinstance(call, (ast.Call, ast.List, ast.Tuple))
                 for node in ast.walk(call) if isinstance(node, ast.Constant) and isinstance(node.value, str)]
        self.assertIn("flatten", words)
        self.assertFalse([w for w in words if {"gc", "prune", "purge", "delete", "compact"} & set(w.lower().split())])


@unittest.skipUnless(BD, "no bd: install Meridian.app or put bd on PATH")
class RealBeadsTests(unittest.TestCase):
    @contextlib.contextmanager
    def store(self):
        with tempfile.TemporaryDirectory(dir="/tmp", prefix="mx-keep-") as folder:
            root, path = Path(folder), os.pathsep.join([str(Path(BD).parent), os.environ["PATH"]])
            with patch.object(streams, "ROOT", root), patch.object(streams, "TERMINALS", root / "t"), \
                    patch.object(maintenance, "QUIET_SIZE", 1), patch.dict(os.environ, PATH=path, BD_DISABLE_METRICS="1"):
                yield root

    def maintain(self):
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            streams.main("beads-maintain")
        return json.loads(output.getvalue())

    def test_lost_issue_stops_further_runs(self):
        with self.store() as root:
            bd, run = streams.bd, streams.run
            lost = bd("create", "Lost", "--silent")
            bd("create", "Kept", "--silent")
            flattened = []

            def losing(args, **kwargs):
                if args[1] == "flatten":
                    flattened.append(args)
                    bd("delete", lost, "--force")
                return run(args, **kwargs)

            with patch.object(streams, "run", losing):
                first, second = self.maintain(), self.maintain()
            self.assertEqual((first["status"], second["status"]), ("failed", "failed"))
            self.assertIn(f"1 missing: {lost}", first["reason"])
            self.assertEqual(second["reason"], first["reason"])
            self.assertEqual(len(flattened), 1)
            self.assertTrue((root / "beads-maintenance-failed.txt").exists())
            backup, = (root / "backups").iterdir()
            with maintenance.opened(streams, backup, "before") as read:
                self.assertIn(lost, maintenance.export(read))
                copy, = backup.glob("compare-*")
                self.assertFalse((copy / ".beads/eventsData").exists())
            self.assertEqual(list(backup.glob("compare-*")), [])

    def test_store_is_unchanged_by_a_run(self):
        with self.store():
            bd = streams.bd
            parent, other = bd("create", "Parent", "--silent"), bd("create", "Other", "--silent")
            child = bd("create", "Child", "--parent", parent, "-t", "task", "--silent")
            bd("dep", "add", other, child)
            bd("label", "add", other, "red")
            bd("comment", other, "A comment that must survive")
            bd("close", child, "--reason", "done")
            shape = lambda: sorted(bd("export", "--all").splitlines())
            before = shape()
            self.assertIn("A comment that must survive", "".join(before))
            result = self.maintain()
            self.assertEqual(result["status"], "flattened", result)
            self.assertLess(result["after"], result["before"])
            self.assertEqual(shape(), before)
            self.assertEqual(len(json.loads(bd("history", other, "--json"))), 1)  # One commit is left.

            # The writes agents make most, during a second run: none of them is a loss.
            for n in range(12):
                bd("update", parent, "--append-notes", f"note {n}")
            run = streams.run

            def busy(args, **kwargs):
                if args[1] == "flatten":
                    bd("create", "Late child", "--parent", parent, "-t", "task", "--silent")
                    bd("label", "add", other, "blue")
                    bd("dep", "add", child, other, "--type", "related")
                    bd("comment", child, "Late comment")
                return run(args, **kwargs)

            with patch.object(streams, "run", busy):
                result = self.maintain()
            self.assertEqual(result["status"], "flattened", result)
            self.assertEqual(len(shape()), len(before) + 1)


if __name__ == "__main__":
    unittest.main()
