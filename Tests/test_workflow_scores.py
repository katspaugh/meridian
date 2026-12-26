"""Workflow scores from seeded review history; never starts an agent or reaches GitHub."""
import contextlib
import io
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "Sources"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
with tempfile.TemporaryDirectory() as home:
    with patch.dict(os.environ, MERIDIAN_HOME=home):
        import streams
import core_binary
import manager_store
import workflow_data
import workflow_scores as scores

NOW = 1_800_000_000.0
DAY = 86400.0
C, P, F = "Changes requested", "Passed", "Failed"


def setUpModule():
    core_binary.build()


def iso(seconds):
    from datetime import datetime, timezone
    return datetime.fromtimestamp(seconds, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class Bridge:
    stream_origin = staticmethod(streams.stream_origin)

    def __init__(self, root):
        self.ROOT = root
        self.issues = []

    def database(self):
        db = sqlite3.connect(self.ROOT / "activity.sqlite")
        db.execute("CREATE TABLE IF NOT EXISTS workstream_terminals (id TEXT PRIMARY KEY, stream TEXT NOT NULL, "
                   "provider TEXT NOT NULL, title TEXT NOT NULL)")
        manager_store.initialize(db)
        workflow_data.initialize(db)
        return db

    def bd(self, *args):
        return json.dumps(self.issues)


class ScoreTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.bridge = Bridge(self.root)
        self.project = str((self.root / "meridian").resolve())
        self.other = str((self.root / "other").resolve())

    def stream(self, key, project=None, created=NOW - DAY, status="open", **metadata):
        self.bridge.issues.append(dict(id=key, title=key, status=status, created_at=iso(created),
                                       metadata=dict(folder=project or self.project, repository=project or self.project,
                                                     provider="claude", **metadata)))

    def round(self, stream, statuses, created, owner=None, provider="claude", model="claude-opus-5-5", delivered=0,
              terminal_provider=None):
        owner = owner or stream
        with self.bridge.database() as db:
            db.execute("INSERT OR IGNORE INTO workstream_terminals VALUES (?,?,?,?)",
                       (owner, stream, terminal_provider or provider or "claude", "Agent"))
            review = db.execute("""INSERT INTO workstream_reviews(stream,owner,session,revision,packet,rules,created,
                delivered,implementer_provider,implementer_model) VALUES (?,?,?,?,?,?,?,?,?,?)""",
                                (stream, owner, "s", "r", "p", "rules", created, delivered, provider, model)).lastrowid
            for i, status in enumerate(statuses):
                db.execute("INSERT INTO workstream_reviewers VALUES (?,?,?,?,?,?,0)",
                           (f"review-{review}-{i}", review, ("claude", "codex")[i], "m", status, ""))

    def summary(self, period="30d", project="all"):
        return scores.summary(self.bridge, period, project, now=NOW)

    def test_round_result_mixed(self):
        self.assertEqual(scores.round_result([C, F]), "changes")
        self.assertEqual(scores.round_result([P, F]), "incomplete")
        self.assertEqual(scores.round_result([P, P]), "passed")
        self.assertEqual(scores.round_result([]), "incomplete")

    def test_stale_delivered_round_counts_as_changes(self):
        self.stream("mx-a")
        self.round("mx-a", [C, P], NOW - 3 * DAY, delivered=2)
        review = self.summary()["review"]
        self.assertEqual(review["changes_requested"], 1)
        self.assertEqual(review["incomplete"], 0)

    def test_episode_boundaries(self):
        self.stream("mx-a")
        for i, result in enumerate((C, C, P, C, P)):
            self.round("mx-a", [result, result], NOW - DAY + i)
        review = self.summary()["review"]
        self.assertEqual(review["episodes"], 2)
        self.assertEqual(review["first_pass"], 0)
        # The spec defines rounds to pass as the mean complete rounds of passed episodes: (3 + 2) / 2.
        self.assertEqual(review["rounds_to_pass"], 2.5)
        self.assertEqual(review["rounds"], 5)
        self.assertEqual(review["changes_requested"], 3)

    def test_incomplete_rounds_are_skipped_for_rates(self):
        self.stream("mx-a")
        self.round("mx-a", [P, F], NOW - 3 * DAY)
        self.round("mx-a", [P, P], NOW - 2 * DAY)
        self.round("mx-a", [P, "Reviewing"], NOW - DAY)
        review = self.summary()["review"]
        self.assertEqual((review["rounds"], review["incomplete"], review["episodes"], review["first_pass"]), (3, 1, 1, 1))
        self.assertEqual(review["rounds_to_pass"], 1.0)

    def test_first_pass_by_provider_and_model(self):
        self.stream("mx-a")
        self.stream("mx-b")
        self.stream("mx-c")
        self.round("mx-a", [P, P], NOW - 3 * DAY)
        self.round("mx-b", [C, P], NOW - 3 * DAY, owner="term-b", provider="codex", model=None)
        self.round("mx-b", [P, P], NOW - 2 * DAY, owner="term-b", provider="codex", model=None)
        # A round recorded before the implementer columns: the owner terminal's provider, model unknown.
        self.round("mx-c", [P, P], NOW - 2 * DAY, owner="term-c", provider=None, model=None, terminal_provider="codex")
        result = self.summary()
        self.assertEqual(result["implement"], dict(
            handoffs=3,
            by_provider={"claude": dict(episodes=1, first_pass=1), "codex": dict(episodes=2, first_pass=1)},
            by_model={"claude-opus-5-5": dict(episodes=1, first_pass=1), "unknown": dict(episodes=2, first_pass=1)}))
        self.assertEqual(result["review"]["first_pass_rate"], 0.67)
        self.assertEqual(result["headline"], "67% pass first review")

    def test_disagreement_count(self):
        self.stream("mx-a")
        self.round("mx-a", [P, C], NOW - 3 * DAY)
        self.round("mx-a", [C, C], NOW - 2 * DAY)
        self.round("mx-a", [P, F], NOW - 2 * DAY + 1)
        self.round("mx-a", [P, P], NOW - DAY)
        self.assertEqual(self.summary()["review"]["disagreements"], 1)

    def test_period_and_project_filters(self):
        self.stream("mx-a", created=NOW - 40 * DAY)
        self.stream("mx-b", project=self.other, created=NOW - 2 * DAY)
        self.round("mx-a", [P, P], NOW - 40 * DAY)
        # An episode rejected before the 7-day window and passed inside it is not a first pass in that window.
        self.round("mx-a", [C, C], NOW - 10 * DAY)
        self.round("mx-a", [P, P], NOW - 2 * DAY)
        self.round("mx-b", [P, P], NOW - DAY)
        everything = self.summary("all")
        self.assertEqual((everything["review"]["rounds"], everything["review"]["episodes"],
                          everything["review"]["first_pass"]), (4, 3, 2))
        self.assertEqual(everything["intake"]["manual"], 2)
        week = self.summary("7d")
        self.assertEqual((week["review"]["rounds"], week["review"]["episodes"], week["review"]["first_pass"]), (2, 1, 1))
        self.assertEqual(week["intake"]["manual"], 1)
        mine = self.summary("all", self.project)
        self.assertEqual((mine["review"]["rounds"], mine["review"]["episodes"], mine["intake"]["manual"]), (3, 2, 1))
        self.assertEqual(mine["project"], self.project)
        self.assertEqual(mine["projects"], [dict(key=self.project, label="meridian"), dict(key=self.other, label="other")])
        with self.assertRaises(ValueError):
            self.summary("90d")

    def test_merged_counts_stream_once_and_skips_review_buddy(self):
        self.stream("mx-a")
        self.stream("mx-review")
        with self.bridge.database() as db:
            manager_store.set_setting(db, "github_login", "me")
            db.execute("INSERT INTO review_streams VALUES ('mx-review')")
            db.commit()  # The merges are written by another process.
            workflow_data.record_merge(db, "mx-a", "https://github.com/o/r/pull/1", "me", NOW - DAY)
            workflow_data.record_merge(db, "mx-a", "https://github.com/o/r/pull/2", "me", NOW - 2 * DAY)
            workflow_data.record_merge(db, "mx-review", "https://github.com/o/r/pull/3", "me", NOW - DAY)
            workflow_data.record_merge(db, "mx-a", "https://github.com/o/r/pull/4", "me", NOW - 60 * DAY)
        result = self.summary()
        self.assertEqual(result["merged"], 1)
        self.assertEqual(result["intake"], dict(manual=1, scout=0, review_buddy=1, question=0))
        self.assertEqual(self.summary("all", self.other)["merged"], 0)

    def test_question_counts(self):
        self.stream("mx-q1", kind="question", origin="question")
        self.stream("mx-q2", kind="question", origin="question", status="closed")
        self.stream("mx-b", fromQuestion="mx-q2", origin="from_question")
        self.stream("mx-s", origin="scout")
        result = self.summary()
        self.assertEqual(result["questions"], dict(asked=2, answered=1, built=1))
        self.assertEqual(result["intake"], dict(manual=0, scout=1, review_buddy=0, question=2))

    def test_scout_feedback_counts(self):
        self.stream("mx-a")
        self.stream("mx-b", project=self.other)
        with self.bridge.database() as db:
            for time, stream, verdict in ((NOW - DAY, "mx-a", "tell"), (NOW - DAY, "mx-a", "tell"),
                                          (NOW - DAY, "mx-a", "reopen"), (NOW - 2 * DAY, "mx-a", "restart"),
                                          (NOW - DAY, "mx-b", "tell"), (NOW - 60 * DAY, "mx-b", "reopen"),
                                          (NOW - DAY, "mx-a", "unavailable")):
                manager_store.record_event(db, stream, "", "comments", verdict, "x", now=time)
            manager_store.record_event(db, "mx-a", "", "manager", "tell", "x", now=NOW - DAY)
        self.assertEqual(self.summary()["scout"], dict(resumed=1, delivered=3))
        self.assertEqual(self.summary("all")["scout"], dict(resumed=2, delivered=3))
        self.assertEqual(self.summary(project=self.other)["scout"], dict(resumed=0, delivered=1))

    def test_sub_workstreams_are_not_intake(self):
        self.stream("mx-epic")
        self.stream("mx-sub", parentStream="mx-epic", epicBranch="meridian/epic", origin="manual")
        self.assertEqual(self.summary()["intake"], dict(manual=1, scout=0, review_buddy=0, question=0))

    def test_summary_matches_contract_keys(self):
        # The example document from the plan's Task 3, verbatim.
        contract = json.loads("""{"period":"30d","project":"all","projects":[{"key":"…","label":"meridian"}],
 "headline":"62% pass first review",
 "intake":{"manual":14,"scout":9,"review_buddy":3,"question":6},
 "implement":{"handoffs":26,"by_provider":{"claude":{"episodes":15,"first_pass":10}},"by_model":{"claude-opus-5-5":{"episodes":9,"first_pass":7}}},
 "review":{"rounds":40,"incomplete":2,"episodes":26,"first_pass":16,"first_pass_rate":0.62,"rounds_to_pass":1.5,"disagreements":4,"changes_requested":10},
 "merged":19,
 "questions":{"asked":6,"answered":5,"built":2},
 "scout":{"resumed":2,"delivered":11}}""")
        self.stream("mx-a")
        self.round("mx-a", [P, P], NOW - DAY)

        def shape(value):
            if isinstance(value, dict):
                return {key: shape(item) for key, item in value.items()}
            if isinstance(value, list):
                return [shape(item) for item in value[:1]]
            return type(value).__name__.replace("int", "number").replace("float", "number")

        self.assertEqual(shape(self.summary()), shape(contract))

    def test_empty_bd_output_counts_as_no_streams(self):
        for output in ("", "null", "[]", '{"error": "no database"}', "42", '["mx-a"]'):
            with self.subTest(output=output), patch.object(self.bridge, "bd", return_value=output):
                result = self.summary()
                self.assertEqual((result["headline"], result["projects"], result["intake"]["manual"]),
                                 ("No reviews yet", [], 0))

    def test_bd_error_counts_as_no_streams(self):
        # streams.run raises ValueError when bd exits non-zero; OSError when bd cannot start.
        self.round("mx-gone", [P, P], NOW - DAY)
        for error in (ValueError("bd: no database found"), OSError("bd not found")):
            with self.subTest(error=error), patch.object(self.bridge, "bd", side_effect=error):
                result = self.summary()
                self.assertEqual((result["projects"], result["intake"]["manual"], result["questions"]["asked"]),
                                 ([], 0, 0))
                self.assertEqual(result["review"]["episodes"], 1)

    def test_empty_install_summary(self):
        output = io.StringIO()
        with patch.object(streams, "ROOT", self.root), patch.object(streams, "bd", return_value="[]"), \
                contextlib.redirect_stdout(output):
            streams.main("workflow-summary", "30d", "all")
        self.assertEqual(json.loads(output.getvalue()), {
            "period": "30d", "project": "all", "projects": [], "headline": "No reviews yet",
            "intake": {"manual": 0, "scout": 0, "review_buddy": 0, "question": 0},
            "implement": {"handoffs": 0, "by_provider": {}, "by_model": {}},
            "review": {"rounds": 0, "incomplete": 0, "episodes": 0, "first_pass": 0, "first_pass_rate": None,
                       "rounds_to_pass": 0.0, "disagreements": 0, "changes_requested": 0},
            "merged": 0,
            "questions": {"asked": 0, "answered": 0, "built": 0},
            "scout": {"resumed": 0, "delivered": 0}})


if __name__ == "__main__":
    unittest.main()
