"""Retro: blocker history, repeat-finding proposals and owner decisions; never runs Hermes or writes a repository."""
from pathlib import Path
import sqlite3
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "Sources"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import manager_store as store
import retro


def blocked(task, reason, action="Tell the agent", status="blocked"):
    return dict(id=task, parent="mx-a", status=status, title="Step",
                metadata=dict(blocked_reason=reason, unblock_action=action) if reason else {})


class BlockerHistoryTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        store.initialize(self.db)
        self.addCleanup(self.db.close)

    def rows(self):
        return self.db.execute("SELECT stream,task,reason,action,first_seen,last_seen FROM blocker_history").fetchall()

    def test_observe_records_and_updates_last_seen(self):
        retro.observe_blockers(self.db, "mx-a", [blocked("mx-a.1", "No API key"), blocked("mx-a.2", None, status="open")], 100)
        retro.observe_blockers(self.db, "mx-a", [blocked("mx-a.1", "No API key", "Add the key in Settings")], 160)
        self.assertEqual(self.rows(), [("mx-a", "mx-a.1", "No API key", "Add the key in Settings", 100, 160)])

    def test_unblocked_task_history_survives(self):
        retro.observe_blockers(self.db, "mx-a", [blocked("mx-a.1", "Waiting for design")], 100)
        retro.observe_blockers(self.db, "mx-a", [blocked("mx-a.1", None, status="in_progress")], 200)
        retro.observe_blockers(self.db, "mx-a", [], 300)
        self.assertEqual(self.rows(), [("mx-a", "mx-a.1", "Waiting for design", "Tell the agent", 100, 100)])
        # A new reason for the same task is a separate blocker.
        retro.observe_blockers(self.db, "mx-a", [blocked("mx-a.1", "Waiting for review")], 400)
        self.assertEqual(len(self.rows()), 2)

    def test_blockers_since_filters_by_last_seen(self):
        retro.observe_blockers(self.db, "mx-a", [blocked("mx-a.1", "Old")], 100)
        retro.observe_blockers(self.db, "mx-b", [blocked("mx-b.1", "Recent")], 500)
        self.assertEqual([b["reason"] for b in retro.blockers_since(self.db, 200)], ["Recent"])
        self.assertEqual({b["stream"] for b in retro.blockers_since(self.db, 0)}, {"mx-a", "mx-b"})
        self.assertEqual(set(retro.blockers_since(self.db, 0)[0]),
                         {"stream", "task", "reason", "action", "first_seen", "last_seen"})


class StreamListTests(unittest.TestCase):
    def test_stream_list_records_blocked_children(self):
        import test_workstream_terminals as fixture
        env = fixture.WorkstreamTerminalsTests()
        env.setUp()
        self.addCleanup(env.doCleanups)
        env.child.update(status="blocked", metadata=dict(blocked_reason="No staging access", unblock_action="Grant access"))
        fixture.streams.streams()
        with fixture.streams.database() as db:
            self.assertEqual([(b["stream"], b["task"], b["reason"], b["action"]) for b in retro.blockers_since(db, 0)],
                             [("mx-example", "mx-example.1", "No staging access", "Grant access")])


class BridgeActionTests(unittest.TestCase):
    """The app's bridge actions, run through streams.main with a disposable data directory."""
    def setUp(self):
        import test_workstream_terminals as fixture
        self.env = fixture.WorkstreamTerminalsTests()
        self.env.setUp()
        self.addCleanup(self.env.doCleanups)
        self.streams = fixture.streams
        self.root = self.streams.ROOT
        self.project = str((self.root / "repo").resolve())
        with self.streams.database() as db:
            store.set_setting(db, "project:mx-a", self.project)
            store.set_setting(db, "project:mx-b", self.project)
            store.set_setting(db, "project:mx-c", "")

    def main(self, *args, stdin=None):
        import contextlib
        import io
        import json
        out = io.StringIO()
        with contextlib.redirect_stdout(out), patch.object(self.streams.sys, "stdin", io.StringIO(stdin or "")):
            self.streams.main(*args)
        return json.loads(out.getvalue()) if out.getvalue().strip() else None

    def test_rules_list_and_save_actions(self):
        store.save_rule(self.root, self.project, "Keep A")
        store.save_rule(self.root, self.project, "Drop B")
        listed = self.main("rules-list", "all")
        self.assertEqual(listed, [dict(project=self.project, label="repo", rules=["Keep A", "Drop B"],
                                       chars=len(store.rules_text(self.root, self.project)), over_limit=False)])
        self.assertEqual(self.main("rules-list", self.project), listed)
        self.main("rules-save", self.project, stdin='{"rules":["Keep A"]}')
        self.assertEqual(self.main("rules-list", self.project)[0]["rules"], ["Keep A"])
        with self.assertRaises(ValueError):
            self.main("rules-save", self.project, stdin='{"rules":"Keep A"}')
        with self.assertRaisesRegex(ValueError, "changed"):
            self.main("rules-save", self.project, stdin='{"rules":[], "previousRules":["Other"]}')


if __name__ == "__main__":
    unittest.main()
