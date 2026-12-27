import json
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "Sources"))
import claude_queue

CASES = Path(__file__).resolve().parents[1] / "core/crates/cli/tests/queue.jsonl"  # `meridian hook` reads the same ones.


class ReadTests(unittest.TestCase):
    def setUp(self):
        home = tempfile.TemporaryDirectory()
        self.addCleanup(home.cleanup)
        self.path = Path(home.name) / "transcript.jsonl"

    def test_what_a_transcript_says_about_the_queue(self):
        for line in CASES.read_text().splitlines():
            case = json.loads(line)
            self.path.write_text(case["text"])
            self.assertEqual(claude_queue.read(str(self.path), 11.0, 20.0), case["queue"], case["case"])

    def test_only_a_file_that_can_be_read_in_time_says_anything(self):
        self.assertIsNone(claude_queue.read(None, 11.0, 20.0))
        self.assertIsNone(claude_queue.read(str(self.path), 11.0, 20.0))
        self.assertIsNone(claude_queue.read(str(self.path.parent), 11.0, 20.0))
        os.mkfifo(self.path)
        began = time.monotonic()
        self.assertIsNone(claude_queue.read(str(self.path), 11.0, 20.0))
        self.assertLess(time.monotonic() - began, 1)
        self.path.unlink()
        self.path.write_text("{}\n" * 9)
        self.assertEqual(claude_queue.read(str(self.path), 11.0, 20.0)["waiting"], 0)
        with patch.object(claude_queue, "LIMIT", 20):
            self.assertIsNone(claude_queue.read(str(self.path), 11.0, 20.0))
        with patch.object(claude_queue, "SECONDS", -1):
            self.assertIsNone(claude_queue.read(str(self.path), 11.0, 20.0))

    def test_what_grows_past_the_limit_or_ends_too_late_says_nothing(self):
        self.path.write_text("{}\n" * 9)
        with patch.object(claude_queue, "LIMIT", 26), patch.object(claude_queue.os, "fstat", return_value=os.stat_result((0o100600, *[0] * 9))):
            self.assertIsNone(claude_queue.read(str(self.path), 11.0, 20.0))
        self.path.write_text("{}\n")
        for late in (0, 1):  # At the beginning, after the line, and after the last one.
            with patch.object(claude_queue.time, "monotonic", side_effect=[0, 0, late]):
                self.assertEqual(claude_queue.read(str(self.path), 11.0, 20.0) is None, bool(late))


class TakenTests(unittest.TestCase):
    def test_the_note_counts_the_prompts_since_the_first(self):
        self.assertEqual(claude_queue.noted(None, 11.5), "11.5 1 11.5")
        self.assertEqual(claude_queue.noted("11.5 1 11.5", 13.0), "11.5 2 13.0")
        self.assertEqual(claude_queue.noted("11.5 2 13.0", 11.25), "11.25 3 13.0")  # Its hook was slower.
        for old in ("1", "", "9e9", "a b", "11.5 1", "11.5 0 11.5", "11.5 1 11.5 1", "nan 1 11.5", "11.5 1 nan"):
            self.assertIsNone(claude_queue.note(old), old)
            self.assertEqual(claude_queue.noted(old, 13.0), old)  # Nobody knows how many it stands for.

    def test_it_is_taken_only_when_nothing_speaks_against_it(self):
        def taken(note="11.0 1 11.0", tool=None, **more):
            return claude_queue.taken(note, dict(dict(since=11.0, entered=1, last=11.2, waiting=0, left=None), **more), tool, 20.0)
        self.assertTrue(taken())
        self.assertTrue(taken(entered=2))
        self.assertFalse(taken(note="1"))
        self.assertFalse(taken(note=None))
        self.assertFalse(taken(note="11.0 2 12.0"))  # One has not entered the queue yet.
        # Nor here: the second to enter was a command of the owner's own, for which no event comes.
        self.assertFalse(taken(note="11.0 2 14.0", entered=2, last=13.0))
        self.assertTrue(taken(note="11.0 2 12.0", entered=2, last=13.0))
        self.assertFalse(taken(since=10.0))  # The summary is about another note.
        self.assertFalse(taken(waiting=1))
        self.assertFalse(taken(waiting=-1))
        # The last one began a turn: this Interrupt let it go, unless the turn's newest tool, running or not, began after it.
        self.assertFalse(taken(left=19.0))
        self.assertFalse(taken(left=19.0, tool=18.0))
        self.assertTrue(taken(left=17.0, tool=18.0))
        self.assertFalse(taken(left=19.9, tool=21.0))  # That tool is of the turn after the Interrupt.
        for summary in (None, {}, "0", dict(since=11.0), dict(since=11.0, entered="1", last=11.2, waiting=0, left=None),
                        dict(since=11.0, entered=1, last=11.2, waiting=0), dict(since=11.0, entered=1, last=11.2, waiting=0, left="1"),
                        dict(since=11.0, entered=1, waiting=0, left=None), dict(since=11.0, entered=1, last=None, waiting=0, left=None)):
            self.assertFalse(claude_queue.taken("11.0 1 11.0", summary, 18.0, 20.0), summary)


if __name__ == "__main__":
    unittest.main()
