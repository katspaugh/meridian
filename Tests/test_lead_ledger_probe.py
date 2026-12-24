from datetime import datetime, timezone
import importlib.util
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest

ROOT = Path(__file__).parents[1]
sys.path.insert(0, str(ROOT / "Sources"))
import lead
import manager_store

spec = importlib.util.spec_from_file_location("lead_ledger", ROOT / "scripts/probes/lead_ledger.py")
probe = importlib.util.module_from_spec(spec)
spec.loader.exec_module(probe)

PULL = "https://github.com/o/r/pull/12"


class LeadLedgerProbeTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        manager_store.initialize(self.db)
        lead.initialize(self.db)

    def test_an_active_workstream_needs_a_commitment_with_a_check_time(self):
        rows = [dict(id=i, title=i, state="Working", links=[]) for i in ("kept", "lost", "unchecked")]
        lead.sync(self.db, [rows[0], rows[2]], now=1000)
        self.db.execute("UPDATE lead_commitments SET check_at=0 WHERE stream='unchecked'")
        rows += [dict(id="done", state="Done"), dict(id="ask", state="Ready", kind="question"),
                 dict(id="part", state="Working", parentStream="kept")]
        self.assertEqual(probe.unowned(self.db, rows),
                         [("lost", "lost", "no commitment"), ("unchecked", "unchecked", "no check time")])

    def test_only_the_same_subject_counts_as_a_repeated_question(self):
        first = lead.ask(self.db, "s", "", "approve", PULL, "Approve it?", [], "", now=1000)
        lead.ask(self.db, "s", "", "choose", "", "Which host?", [], "", now=1100)
        self.assertEqual(probe.repeated(self.db), [])
        lead._close(self.db, first)
        lead.ask(self.db, "s", "", "approve", PULL, "Please approve.", [], "", now=2000)
        self.assertEqual(probe.repeated(self.db),
                         [(("s", "approve", PULL), [(1000, "Approve it?"), (2000, "Please approve.")])])

    def test_a_message_is_listed_with_what_came_of_it(self):
        before = dict(state="Review", head="a", tasks=[], turns=1)
        for now, after in ((1000, dict(before, turns=2)), (2000, before), (3000, None)):
            action = lead.record_action(self.db, "s", "t", "tell", "Go on.", "", "", before, now=now)
            if after:
                lead.finish_action(self.db, action, after)
        self.assertEqual(probe.actions(self.db, 1500), [(2000, "s", "tell", "nothing moved"),
                                                        (3000, "s", "tell", "not checked yet")])

    def test_sweeps_are_counted_once_each_from_the_time_given(self):
        with tempfile.TemporaryDirectory() as logs:
            Path(logs, "workstream-2026-12-24.log").write_text(
                "2026-12-24T09:00:00.000Z bridge[1] action=manager-sweep stream=- begin\n"
                "2026-12-24T13:26:39.522Z bridge[2] action=manager-sweep stream=- begin\n"
                "2026-12-24T13:26:39.707Z bridge[2] action=manager-sweep stream=- bd init begin\n"
                "2026-12-24T13:40:00.000Z bridge[3] action=list stream=- begin\n"
                "2026-12-24T13:50:00.000Z bridge[4] action=manager-sweep stream=- begin\n")
            counted = probe.sweeps(logs, datetime(2026, 12, 24, 12, tzinfo=timezone.utc))
        self.assertEqual(list(counted.values()), [2])


if __name__ == "__main__":
    unittest.main()
