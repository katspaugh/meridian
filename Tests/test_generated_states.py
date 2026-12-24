"""The generated state words are the words the database already holds, so older and newer versions read each other's rows,
and no state word steers the bridge or the OpenCode plugin as a literal."""
import ast
import json
from pathlib import Path
import re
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

# The reasons are left out: "error" and "question" are common words, and only new code, which uses the constants,
# writes reasons.
WORDS = frozenset(STATES + REVIEW_STATUSES + PULL_ATTENTION)
# A word embedded in SQL, as in state='Working' or IN ('Queued','Reviewing').
SQL = re.compile("'(" + "|".join(sorted(map(re.escape, WORDS), key=len, reverse=True)) + ")'")
# Words that are labels for people and happen to equal a state word, by file and the line's text.
LABELS = {}


def literals(path):
    """(line, word, how) for each string literal in the module that is a state word or holds one in SQL."""
    tree = ast.parse(path.read_text(), str(path))
    docstrings = {id(node.body[0].value) for node in ast.walk(tree)
                  if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef))
                  and node.body and isinstance(node.body[0], ast.Expr) and isinstance(node.body[0].value, ast.Constant)}
    for node in ast.walk(tree):
        if not isinstance(node, ast.Constant) or not isinstance(node.value, str) or id(node) in docstrings:
            continue
        if node.value in WORDS:
            yield node.lineno, node.value, "literal"
        for found in SQL.finditer(node.value):
            yield node.lineno, found[1], "in SQL"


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
        # Words the bridge writes into its rows rather than the database: a subagent's default, a dropped round.
        self.assertEqual((State.RECORDED, ReviewStatus.PREVIOUS_REVISION), ("Recorded", "Previous revision"))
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


class StateLiteralTests(unittest.TestCase):
    def test_no_state_word_is_a_literal(self):
        found = []
        for path in sorted(SOURCES.glob("*.py")):
            if path.name == "generated_states.py":
                continue
            lines = path.read_text().splitlines()
            for line, word, how in literals(path):
                if lines[line - 1].strip() not in LABELS.get(path.name, ()):
                    found.append(f"{path.name}:{line}: {word!r} {how}")
        self.assertEqual(found, [], "use the constants of generated_states:\n" + "\n".join(found))

    def test_the_plugin_uses_the_generated_words(self):
        plugin = SOURCES / "opencode-plugin" / "index.js"
        pattern = re.compile("[\"'`](" + "|".join(map(re.escape, WORDS)) + ")[\"'`]")
        found = [f"index.js:{number}: {match[1]!r}" for number, line in enumerate(plugin.read_text().splitlines(), 1)
                 for match in pattern.finditer(line)]
        self.assertEqual(found, [], "import them from ./generated_states.js:\n" + "\n".join(found))

    def test_the_scan_finds_each_kind_of_use(self):
        sample = SOURCES.parent / "Tests" / "__state_literal_sample.py"
        sample.write_text('"""Docstring: "Working" is fine here."""\n'
                          'if state == "Needs you":\n    pass\n'
                          'BUSY = ("Working", "Queued")\n'
                          'db.execute("UPDATE activity SET state=\'Offline\' WHERE id=?")\n'
                          'detail = "Working on it."\n')
        try:
            self.assertEqual(sorted(literals(sample)),
                             [(2, "Needs you", "literal"), (4, "Queued", "literal"), (4, "Working", "literal"),
                              (5, "Offline", "in SQL")])
        finally:
            sample.unlink()


if __name__ == "__main__":
    unittest.main()
