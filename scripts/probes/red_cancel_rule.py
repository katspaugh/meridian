"""Runs the supervisor's cross-turn cancel tests with an earlier commit's created_at rule in place of the turn
marker, to show which of them that rule fails.

Usage: python3 scripts/probes/red_cancel_rule.py [COMMIT]   (default e0b2ce1)
Exits 0 when the old rule fails some of these tests, as expected, and nothing errors.
"""
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "Tests"))
import test_agy_session as tests  # noqa: E402

commit = sys.argv[1] if len(sys.argv) > 1 else "e0b2ce1"
source = subprocess.run(["git", "-C", str(ROOT), "show", f"{commit}:Sources/agy_session.py"], capture_output=True,
                        text=True, check=True).stdout
start = source.index("def canceled_since(transcript, started):")
end = source.index("\n\n\n", start)
print(f"{commit}'s rule:\n" + source[start:end] + "\n")
namespace = dict(vars(tests.agy_session))
exec(source[start:end], namespace)
canceled_since = namespace["canceled_since"]


class OldRule(tests.WatchTests):
    """The supervisor's tests, judging a canceled step by its date against the turn's start."""

    def setUp(self):
        super().setUp()
        started = lambda: self.db.execute("SELECT started FROM agy_terminals WHERE id='t'").fetchone()[0]
        rule = patch.object(tests.agy_session, "canceled_in_turn", lambda transcript, marker: canceled_since(transcript, started()))
        rule.start()
        self.addCleanup(rule.stop)


names = ["test_without_a_log_a_cancel_from_the_turn_before_in_the_same_second_leaves_this_turn_alone",
         "test_without_a_log_a_cancel_from_the_turn_before_in_the_preceding_second_leaves_this_turn_alone",
         "test_without_a_log_a_late_written_cancel_from_the_turn_before_leaves_this_turn_alone"]
suite = unittest.TestSuite(OldRule(name) for name in names)
result = unittest.TextTestRunner(verbosity=2).run(suite)
sys.exit(0 if result.failures and not result.errors else 1)
