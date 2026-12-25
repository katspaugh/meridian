"""Each creation path records where a workstream came from; nothing reaches GitHub or Beads."""
import contextlib
import json
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "Sources"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import core_binary
import test_workstream_terminals as fixture
import manager_comments as comments
import manager_reviews as reviews
import manager_store as store


def setUpModule():
    core_binary.build()


streams = fixture.streams


class OriginTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def test_stream_origin_rules(self):
        self.assertEqual(streams.stream_origin({"kind": "question", "origin": "manual"}, False), "question")
        self.assertEqual(streams.stream_origin({"fromQuestion": "mx-q", "origin": "manual"}, True), "from_question")
        self.assertEqual(streams.stream_origin({"origin": "scout"}, True), "scout")
        self.assertEqual(streams.stream_origin({}, True), "review_buddy")
        self.assertEqual(streams.stream_origin({}, False), "manual")

    @contextlib.contextmanager
    def transaction(self, bridge):
        db = sqlite3.connect(self.root / "activity.sqlite")
        try:
            with db:
                store.initialize(db)
                yield db
        finally:
            db.close()

    def bridge(self, created):
        bridge = Mock()
        bridge.ROOT = self.root
        bridge.bridge_lock = contextlib.nullcontext
        bridge.streams.return_value = []
        bridge.open_github_stream.return_value = created
        return bridge

    def test_scout_and_review_buddy_set_origin(self):
        # create_stream stores the origin in the stream metadata, manual unless a path says otherwise.
        written = []
        folder = self.root / "plain"
        folder.mkdir()
        with patch.object(streams, "bd", side_effect=lambda *a: written.append(a) or "mx-new"):
            streams.create_stream("Manual", str(folder), "")
            streams.create_stream("From Scout", str(folder), "", origin="scout")
        metadata = [json.loads(a[a.index("--metadata") + 1]) for a in written]
        self.assertEqual([m["origin"] for m in metadata], ["manual", "scout"])

        # open_github_stream passes the origin through to create_stream.
        url = "https://github.com/o/r/issues/3"
        with patch.object(streams, "linked_stream", return_value=None), \
                patch.object(streams.links, "command_output", return_value="origin"), \
                patch.object(streams.links, "repository", return_value="o/r"), \
                patch.object(streams, "run", return_value=json.dumps(dict(title="T", body=""))), \
                patch.object(streams, "bridge_lock", contextlib.nullcontext), \
                patch.object(streams, "create_stream", return_value="mx-new") as create:
            streams.open_github_stream(url, str(folder), "claude", origin="review_buddy")
        self.assertEqual(create.call_args.kwargs["origin"], "review_buddy")

        # Scout opens a stream for a conflicting pull request.
        bridge = self.bridge("w2")
        item = dict(id="conflict:1", target="https://github.com/o/r/pull/12", url="https://github.com/o/r/pull/12")
        with patch.object(comments, "matching", return_value=[]), \
                patch.object(comments, "checkout", return_value=("/checkouts/r", "codex")):
            comments.open_stream(bridge, [], self.transaction, item)
        self.assertEqual(bridge.open_github_stream.call_args.kwargs["origin"], "scout")

        # Review buddy starts a review workstream.
        bridge = self.bridge(None)
        with patch.object(reviews, "_trusted", return_value=True):
            reviews._start(bridge, [], self.transaction, "https://github.com/o/r/pull/7", "o/r", "MEMBER",
                           "/checkouts/r", "me", "2026-12-08T00:00:00Z")
        self.assertEqual(bridge.open_github_stream.call_args.kwargs["origin"], "review_buddy")


if __name__ == "__main__":
    unittest.main()
