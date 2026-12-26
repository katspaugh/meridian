import contextlib
import fcntl
import io
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "Sources"))
import activity_writes
import agy_session
import codex_session
import core_binary
import core_client
import streams


def setUpModule():
    core_binary.build()


class CoreClientTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)

    def test_a_command_answers(self):
        self.assertEqual(core_client.call(self.root, "core", "version"), {"call": 1})

    def test_an_unknown_command_says_so(self):
        for group, command in (("core", "nothing"), ("nothing", "version")):
            with self.assertRaisesRegex(ValueError, f"^meridian has no command {group} {command}.$"):
                core_client.call(self.root, group, command)

    def test_a_missing_binary_says_what_to_do(self):
        with patch.object(core_client, "program", return_value=self.root / "meridian"), \
                self.assertRaisesRegex(ValueError, "Install Meridian again"):
            core_client.call(self.root, "core", "version")

    def test_the_binary_is_never_another_versions(self):
        app = self.root / "Meridian.app/Contents"
        (app / "Resources").mkdir(parents=True)
        for file, expected in ((app / "Resources/core_client.py", app.resolve() / "Helpers/meridian"),
                               (core_binary.ROOT / "Sources/core_client.py", core_binary.ROOT / "core/target/debug/meridian")):
            with patch.object(core_client, "__file__", str(file)), patch.dict(os.environ):
                os.environ.pop("CARGO_TARGET_DIR", None)
                self.assertEqual(core_client.program(), expected)


class CommandTests(unittest.TestCase):
    """The commands of activity_writes.py while the core owns the tables: with a core that runs, with none, and with one
    that cannot even stand in."""
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        for change in (patch.object(streams, "ROOT", self.root), patch.dict(os.environ, MERIDIAN_HOME=str(self.root))):
            change.start()
            self.addCleanup(change.stop)
        self.db = streams.database()
        self.addCleanup(self.db.close)
        with self.db:
            self.db.execute("INSERT INTO workstream_terminals VALUES ('t','t','claude','Claude')")
            self.db.execute("INSERT INTO activity VALUES ('t','s','Ready','Ready.',NULL)")
        (self.root / "activity-owner").write_text("core\n")
        self.serve()
        self.assertTrue(activity_writes.core_owns(self.db))

    def serve(self):
        core = subprocess.Popen([core_client.program(), "serve"], stdin=subprocess.PIPE, stderr=subprocess.DEVNULL)

        def stop():
            core.stdin.close()
            core.wait()
        self.stop = lambda: core.poll() is None and stop()
        self.addCleanup(self.stop)
        end = time.monotonic() + 20
        while not activity_writes.core_owns(self.db) or not (self.root / "core.sock").exists():
            self.assertLess(time.monotonic(), end)
            time.sleep(0.01)

    def state(self):
        return self.db.execute("SELECT state FROM activity WHERE id='t'").fetchone()[0]

    def ids(self):
        return self.db.execute("SELECT count(*) FROM core_applied").fetchone()[0]

    def closed(self):
        return self.db.execute("SELECT count(*) FROM closed_terminals WHERE id='t'").fetchone()[0]

    def test_a_running_core_applies_it(self):
        activity_writes.close_terminal(self.db, "t")
        self.assertEqual((self.closed(), self.ids()), (1, 1))

    def test_without_a_core_the_binary_applies_it(self):
        self.stop()
        activity_writes.close_terminal(self.db, "t")
        self.assertEqual((self.closed(), self.ids()), (1, 1))
        self.assertEqual(list((self.root / "spool").glob("*")), [])

    def test_a_hook_of_a_session_from_before_the_core_loses_no_event_without_one(self):
        self.stop()
        event = dict(hook_event_name="Notification", session_id="s", message="May I?", notification_type="permission_prompt")
        with patch.object(sys, "stdin", io.StringIO(json.dumps(event))), contextlib.redirect_stdout(io.StringIO()):
            streams.hook("t", "s")
        self.assertEqual(self.state(), "Needs you")

    def test_what_nobody_answers_waits_for_the_next_core(self):
        self.stop()
        with patch.object(core_client, "program", return_value=self.root / "missing"), \
                patch.object(activity_writes, "WAIT", 0.2):
            activity_writes.close_terminal(self.db, "t")
        self.assertEqual(self.closed(), 0)
        self.assertEqual(len(list((self.root / "spool").glob("*.json"))), 1)
        self.serve()
        end = time.monotonic() + 20
        while not self.closed() and time.monotonic() < end:
            time.sleep(0.01)
        self.assertEqual((self.closed(), self.ids()), (1, 1))

    def test_what_is_left_beside_a_switch_is_kept_or_given_back(self):
        """The tables become Python's between the look at the owner and the file."""
        folder = self.root / "spool"
        request = dict(id="1-2-3", command="close_terminal", args=dict(key="t"))
        owned = iter((True, False))
        self.assertFalse(core_client.spool(self.root, request, lambda: next(owned)))
        self.assertEqual(list(folder.iterdir()), [])

        def switch():
            """The core has found the file and given it another name, which is then its own."""
            if (folder / "1-2-3.json").exists():
                (folder / "1-2-3.json").rename(folder / "1-2-3.taken.json")
                return False
            return True
        self.assertTrue(core_client.spool(self.root, request, switch))
        self.assertEqual([path.name for path in folder.iterdir()], ["1-2-3.taken.json"])

    def test_what_the_core_takes_while_it_is_given_back_is_only_the_cores(self):
        """On macOS a file can be removed under its old name while the core renames it, and both succeed
        (scripts/probes/spool_take_back.py). Path.unlink does so here every time."""
        folder = self.root / "spool"
        left, taken = folder / "1-2-3.json", folder / "1-2-3.taken.json"
        unlink = Path.unlink

        def beside_the_core(path, missing_ok=False):
            if path == left:
                left.rename(taken)
            else:
                unlink(path, missing_ok=missing_ok)
        owned = iter((True, False))
        with patch.object(Path, "unlink", beside_the_core):
            kept = core_client.spool(self.root, dict(id="1-2-3"), lambda: next(owned))
        self.assertEqual(kept, taken.exists(), "Python and the core both have the command, or neither.")
        self.assertEqual(list(folder.glob("*.partial")), [])

    @contextlib.contextmanager
    def third_look(self, then):
        """Nobody answers, and `then` comes before the third look at the owner: the one that follows the file."""
        self.stop()
        looks, owns = [], activity_writes.core_owns

        def look(db):
            looks.append(None)
            if len(looks) == 3:
                then()
            return owns(db)
        with patch.object(core_client, "program", return_value=self.root / "missing"), \
                patch.object(activity_writes, "WAIT", 0.2), patch.object(activity_writes, "core_owns", look):
            yield
        self.assertGreaterEqual(len(looks), 3)

    def unreadable(self):
        raise sqlite3.OperationalError("database is locked")

    def to_python(self):
        with self.db:
            self.db.execute("UPDATE activity_owner SET owner='python'")

    def test_a_command_is_the_cores_when_the_owner_cannot_be_read_after_it_was_left(self):
        with self.third_look(self.unreadable):
            activity_writes.close_terminal(self.db, "t")
        left, = (self.root / "spool").iterdir()
        self.assertEqual((left.suffix, left.stat().st_mode & 0o777), (".json", 0o600))
        self.assertEqual(self.closed(), 0)
        self.serve()
        end = time.monotonic() + 20
        while not self.closed() and time.monotonic() < end:
            time.sleep(0.01)
        self.assertEqual((self.closed(), self.ids()), (1, 1))

    def test_python_applies_a_command_that_it_took_back(self):
        with self.third_look(self.to_python):
            self.assertTrue(activity_writes.close_terminal(self.db, "t"))
        self.assertEqual((self.closed(), self.ids()), (1, 0))
        self.assertEqual(list((self.root / "spool").iterdir()), [])

    def test_the_line_of_an_event_is_the_cores_or_pythons(self):
        for then, cores in ((self.unreadable, True), (self.to_python, False)):
            with self.subTest(cores=cores), self.third_look(then):
                self.assertEqual(activity_writes.log_began(self.root, "1-2", {}, {}), cores)
                self.assertEqual(len(list((self.root / "spool").iterdir())), cores)
                (self.root / "spool/1-2.json").unlink(missing_ok=True)

    def test_nothing_is_left_when_the_owner_cannot_be_read_before(self):
        with self.assertRaises(sqlite3.OperationalError):
            core_client.spool(self.root, dict(id="1-2-3"), Mock(side_effect=sqlite3.OperationalError("database is locked")))
        self.assertEqual(list((self.root / "spool").glob("*")), [])

    def test_nobody_waits_for_a_lock_of_the_spool(self):
        (self.root / "spool").mkdir(exist_ok=True)
        lock = os.open(self.root / "spool", os.O_RDONLY)
        self.addCleanup(os.close, lock)
        fcntl.flock(lock, fcntl.LOCK_EX)
        started = time.monotonic()
        self.assertTrue(core_client.spool(self.root, dict(id="1-2-3"), lambda: True))
        self.assertLess(time.monotonic() - started, 0.5)

    def test_what_the_core_cannot_take_ends_no_agent_and_leaves_a_trace(self):
        """Antigravity runs under Meridian, which looks at it twice a second."""
        agent = Mock(pid=7, returncode=0, **{"poll.side_effect": [None, None, None, 0, 0, 0]})
        failing = Mock(side_effect=[OSError("The spool is full."), ValueError("private"), (0, None)])
        with patch.object(agy_session.subprocess, "Popen", return_value=agent), \
                patch.object(agy_session.signal, "signal"), patch.object(agy_session.time, "sleep"), \
                patch.object(activity_writes, "agy_started"), \
                patch.object(activity_writes, "agy_pid", side_effect=OSError("The spool is full.")), \
                patch.object(agy_session, "watch", failing), patch.object(activity_writes.trace, "record") as record:
            agy_session.run("t", self.db, "/usr/bin/python3", "streams.py", bridge=streams)
        agent.terminate.assert_not_called()
        self.assertEqual(failing.call_count, 3)
        said = [call.args[0] for call in record.call_args_list if "failed" in call.args[0]]
        self.assertEqual(said, ["noting Antigravity's process failed type=OSError", "looking at Antigravity failed type=OSError",
                                "looking at Antigravity failed type=ValueError"])

    def test_codex_goes_on_without_the_line_about_its_session(self):
        tui = Mock(pid=7, **{"poll.side_effect": [None, None, 0, 0, 0]})
        server = Mock(pid=8, **{"poll.return_value": None})
        with patch.object(codex_session.subprocess, "Popen", side_effect=[server, tui]), \
                patch.object(codex_session, "endpoint", return_value=Mock()), patch.object(codex_session.signal, "signal"), \
                patch.object(codex_session, "server_command"), patch.object(codex_session, "tui_command"), \
                patch.object(codex_session, "Client", side_effect=OSError("No socket.")), patch.object(codex_session.time, "sleep"), \
                patch.object(activity_writes, "codex_waiting", side_effect=[OSError("The spool is full."), ValueError("private")]), \
                patch.object(activity_writes.trace, "record") as record:
            codex_session.run("t", self.db, self.root, None, None, bridge=streams)
        tui.terminate.assert_not_called()
        said = [call.args[0] for call in record.call_args_list if "failed" in call.args[0]]
        self.assertEqual(said, ["showing that Codex does not answer failed type=OSError",
                                "showing that Codex does not answer failed type=ValueError"])


if __name__ == "__main__":
    unittest.main()
