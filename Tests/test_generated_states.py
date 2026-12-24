"""The generated state words are the words the database already holds, so older and newer versions read each other's rows."""
import json
from pathlib import Path
import sqlite3
import sys
import unittest

SOURCES = Path(__file__).resolve().parents[1] / "Sources"
sys.path.insert(0, str(SOURCES))
from generated_states import (PULL_ATTENTION, REASONS, REVIEW_STATUSES, STATES, PullAttention, Reason,  # noqa: E402
                              ReviewStatus, State)

VERSION_0 = Path(__file__).with_name("activity_schema_v0.sql").read_text()
# Each column that holds a word, with every word found in it in the owner's database on 2026-12-24 and every word a
# version before this one wrote there. A word in this list must never change: rows keep it for as long as they live.
WRITTEN = {
    ("activity", "state"): ["Needs you", "Working", "Ready", "Review", "Offline"],
    ("agents", "state"): ["Working", "Needs you", "Finished", "Offline"],
    ("codex_children", "state"): ["Working", "Needs you", "Finished", "Offline", "Ready", "Review"],
    ("workstream_reviewers", "status"): ["Queued", "Reviewing", "Passed", "Changes requested", "Failed"],
}
FAMILY = {"state": STATES, "status": REVIEW_STATUSES}


class GeneratedStatesTests(unittest.TestCase):
    def test_words_match_the_database(self):
        db = sqlite3.connect(":memory:")
        db.executescript(VERSION_0)
        for (table, column), words in WRITTEN.items():
            columns = [row[1] for row in db.execute(f"PRAGMA table_info({table})")]
            self.assertIn(column, columns, table)
            for number, word in enumerate(words):
                values = {name: f"{table}-{number}" for name in columns}
                values[column] = word
                db.execute(f"INSERT INTO {table} ({','.join(values)}) VALUES ({','.join('?' * len(values))})",
                           list(values.values()))
            stored = [row[0] for row in db.execute(f"SELECT {column} FROM {table} ORDER BY rowid")]
            self.assertEqual(stored, words)
            for word in stored:
                self.assertIn(word, FAMILY[column], f"{table}.{column}: {word!r} has no generated constant")

    def test_the_words_are_the_ones_older_versions_compare(self):
        self.assertEqual((State.NEEDS_YOU, State.WORKING, State.READY, State.REVIEW, State.OFFLINE, State.QUEUED,
                          State.DONE, State.FINISHED),
                         ("Needs you", "Working", "Ready", "Review", "Offline", "Queued", "Done", "Finished"))
        self.assertEqual((ReviewStatus.QUEUED, ReviewStatus.REVIEWING, ReviewStatus.PASSED,
                          ReviewStatus.CHANGES_REQUESTED, ReviewStatus.FAILED, ReviewStatus.INCOMPLETE),
                         ("Queued", "Reviewing", "Passed", "Changes requested", "Failed", "Incomplete"))
        self.assertEqual((PullAttention.CHANGES_REQUESTED, PullAttention.MERGE_CONFLICT),
                         ("Changes requested", "Merge conflict"))
        self.assertEqual(set(REASONS), {"question", "permission", "error", "limit", "reviewing"})
        self.assertEqual(len(PULL_ATTENTION), 2)

    def test_constants_are_plain_strings(self):
        # They go into SQL parameters, JSON and f-strings, where an Enum member would differ between Python versions.
        for word in STATES + REASONS + REVIEW_STATUSES + PULL_ATTENTION:
            self.assertIs(type(word), str)
            self.assertEqual(f"{word}", word)
            self.assertEqual(json.loads(json.dumps(word)), word)
        self.assertEqual(json.dumps({"state": State.NEEDS_YOU}), '{"state": "Needs you"}')
        self.assertEqual(Reason.ERROR, "error")

    def test_every_word_is_unique_within_its_family(self):
        for family in (STATES, REASONS, REVIEW_STATUSES, PULL_ATTENTION):
            self.assertEqual(len(family), len(set(family)), family)


class PackagingTests(unittest.TestCase):
    """The generated files reach the app bundle, where nothing else would notice that one is missing."""

    def test_build_copies_every_module_and_the_plugin_words(self):
        build = (SOURCES.parent / "build.sh").read_text()
        package = (SOURCES.parent / "Package.swift").read_text()
        for module in sorted(SOURCES.glob("*.py")):
            self.assertIn(f"Sources/{module.name} ", build, module.name)
            self.assertIn(f'"{module.name}"', package, module.name)
        self.assertIn("Sources/opencode-plugin/generated_states.js ", build)
        # Before every importer: a hook that fires during a rebuild must find each import.
        self.assertLess(build.index("Sources/generated_states.py"), build.index("Sources/activity_schema.py"))
        plugin = (SOURCES / "opencode-plugin" / "index.js").read_text()
        if "generated_states" in plugin:
            self.assertIn('from "./generated_states.js"', plugin)


if __name__ == "__main__":
    unittest.main()
