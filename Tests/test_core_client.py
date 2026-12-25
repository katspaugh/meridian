import contextlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "Sources"))
import activity_writes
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
        self.stop = stop
        self.addCleanup(lambda: core.poll() is None and stop())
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


if __name__ == "__main__":
    unittest.main()
