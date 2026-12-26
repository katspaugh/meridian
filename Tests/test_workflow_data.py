"""Pull request merge times are kept locally for the Workflow scores; nothing reaches GitHub."""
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
import workflow_data

URL = "https://github.com/example/project/pull/12"
OTHER = "https://github.com/example/project/pull/13"


def setUpModule():
    core_binary.build()


class MergeTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.db = sqlite3.connect(Path(temp.name) / "activity.sqlite")
        self.addCleanup(self.db.close)
        workflow_data.initialize(self.db)
        workflow_data.initialize(self.db)

    def test_record_merge_keeps_first_time(self):
        workflow_data.record_merge(self.db, "mx-a", URL, "me", 100.0)
        workflow_data.record_merge(self.db, "mx-a", URL, "me", 200.0)
        self.assertEqual(self.db.execute("SELECT stream,url,author,merged_at FROM pr_merges").fetchall(),
                         [("mx-a", URL, "me", 100.0)])

    def test_merged_streams_counts_stream_once(self):
        workflow_data.record_merge(self.db, "mx-a", URL, "me", 100.0)
        workflow_data.record_merge(self.db, "mx-a", OTHER, "me", 150.0)
        workflow_data.record_merge(self.db, "mx-old", URL + "0", "me", 10.0)
        self.assertEqual(workflow_data.merged_streams(self.db, 50.0, "me", set()), {"mx-a"})
        self.assertEqual(workflow_data.merged_streams(self.db, None, "me", set()), {"mx-a", "mx-old"})

    def test_merged_streams_excludes_other_authors_and_review_buddy(self):
        workflow_data.record_merge(self.db, "mx-mine", URL, "Me", 100.0)
        workflow_data.record_merge(self.db, "mx-theirs", OTHER, "someone", 100.0)
        workflow_data.record_merge(self.db, "mx-review", URL + "1", "me", 100.0)
        self.assertEqual(workflow_data.merged_streams(self.db, None, "me", {"mx-review"}), {"mx-mine"})
        self.assertEqual(workflow_data.merged_streams(self.db, None, "", set()), set())

    def test_pulls_action_records_merged_pull_for_its_stream(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        with patch.object(streams, "ROOT", root):
            with streams.database() as db:
                db.execute("INSERT INTO workstream_terminals VALUES ('term-1','mx-a','codex','Codex')")
                streams.links.save(db, "term-1", "pr", "example/project#12", URL)
                streams.links.save(db, "mx-b", "pr", "example/project#13", OTHER)

            def gh(args, folder, timeout=None):
                if args[:3] == ["gh", "api", "--hostname"]:
                    return "Me"
                state = "MERGED" if args[3] == URL else "OPEN"
                return json.dumps(dict(title="Fix", state=state, isDraft=False, statusCheckRollup=[],
                                       author=dict(login="me"), mergedAt="2026-12-01T10:00:00Z" if state == "MERGED" else None))

            output = io.StringIO()
            with patch.object(streams.links, "command_output", side_effect=gh), patch.object(streams, "bd", return_value="[]"), \
                    patch.object(streams.manager, "pull_messages"), contextlib.redirect_stdout(output):
                streams.main("pulls", URL, OTHER)
            printed = json.loads(output.getvalue())
            self.assertEqual(printed[URL]["state"], "MERGED")
            self.assertNotIn("mergedAt", printed[URL])
            with streams.database() as db:
                self.assertEqual(db.execute("SELECT stream,url,author FROM pr_merges").fetchall(), [("mx-a", URL, "me")])
                self.assertEqual(streams.manager_store.setting(db, "github_login"), "me")
                self.assertEqual(workflow_data.merged_streams(db, None, "me", set()), {"mx-a"})

    def test_reference_only_stream_records_its_merge(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        # No links row: the PR is only the stream's Beads external reference, spelled with another case.
        issues = [dict(id="mx-ref", title="Fix", status="closed", external_ref="https://github.com/Example/Project/pull/12/",
                       metadata=dict(folder=str(root))),
                  dict(id="mx-ref.1", parent="mx-ref", external_ref=URL, metadata={}),
                  dict(id="mx-plain", title="Other", status="open", metadata=dict(folder=str(root)))]

        def gh(args, folder, timeout=None):
            if args[:3] == ["gh", "api", "--hostname"]:
                return "me"
            return json.dumps(dict(title="Fix", state="MERGED", isDraft=False, statusCheckRollup=[],
                                   author=dict(login="me"), mergedAt="2026-12-01T10:00:00Z"))

        with patch.object(streams, "ROOT", root), patch.object(streams, "bd", return_value=json.dumps(issues)), \
                patch.object(streams.links, "command_output", side_effect=gh), \
                patch.object(streams.manager, "pull_messages"), contextlib.redirect_stdout(io.StringIO()):
            streams.main("pulls", URL)
            with streams.database() as db:
                self.assertEqual(db.execute("SELECT stream,url FROM pr_merges").fetchall(), [("mx-ref", URL)])


if __name__ == "__main__":
    unittest.main()
