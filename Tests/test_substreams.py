"""Sub-workstreams: creation from an epic branch, events to the parent, merging and folding."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "Sources"))
with tempfile.TemporaryDirectory() as home:
    with patch.dict(os.environ, MERIDIAN_HOME=home):
        import streams
import substreams
import manager_store


def git(folder, *args):
    return subprocess.run(["git", "-C", str(folder), *args], check=True, capture_output=True, text=True,
                          env=dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@e", GIT_COMMITTER_NAME="t",
                                   GIT_COMMITTER_EMAIL="t@e")).stdout.strip()


class Beads:
    """A small in-memory stand-in for the bd commands the bridge uses."""

    def __init__(self):
        self.issues = []

    def __call__(self, *args):
        if args[0] == "create":
            values = dict(zip(args[1::2], args[2::2]))
            key = "mx-%d" % (len(self.issues) + 1)
            issue = dict(id=key, title=args[args.index("--title") + 1], status="open",
                         metadata=json.loads(args[args.index("--metadata") + 1]),
                         description=values.get("--description", ""), created_at="2026-12-07T00:00:%02dZ" % len(self.issues))
            if "--external-ref" in args:
                issue["external_ref"] = args[args.index("--external-ref") + 1]
            self.issues.append(issue)
            return key
        if args[0] == "show":
            return json.dumps([self.get(args[1])])
        if args[0] == "close":
            self.get(args[1])["status"] = "closed"
            return ""
        if args[0] == "list":
            if "--parent" in args:
                return "[]"
            return json.dumps(self.issues)
        raise AssertionError(args)

    def get(self, key):
        return next(i for i in self.issues if i["id"] == key)


class SubstreamTestCase(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.origin = self.root / "origin.git"
        self.checkout = self.root / "checkout"
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(self.origin)], check=True)
        subprocess.run(["git", "init", "-q", "-b", "main", str(self.checkout)], check=True)
        (self.checkout / "README").write_text("hello\n")
        git(self.checkout, "add", "README")
        git(self.checkout, "commit", "-qm", "init")
        git(self.checkout, "remote", "add", "origin", str(self.origin))
        git(self.checkout, "push", "-q", "origin", "main")
        git(self.checkout, "remote", "set-head", "origin", "main")
        self.beads = Beads()
        self.launched = []
        self.live = set()
        self.patches = [
            patch.object(streams, "ROOT", self.root / "home"),
            patch.object(streams, "TERMINALS", self.root / "home" / "sockets"),
            patch.object(streams, "bd", side_effect=self.beads),
            patch.object(streams, "terminals", side_effect=lambda: self.live.copy()),
            patch.object(streams, "legacy_sessions", return_value=set()),
            patch.object(streams, "launch", side_effect=self.launched.append),
            patch.object(streams.trace, "begin"),
            patch.object(substreams.links, "repository", return_value="o/r"),
        ]
        (self.root / "home").mkdir()
        for p in self.patches:
            p.start()
            self.addCleanup(p.stop)

    def parent(self, provider="claude"):
        key = streams.create_stream("Epic", str(self.checkout), "", provider)
        folder = Path(self.beads.get(key)["metadata"]["folder"])
        (folder / "plan.txt").write_text("plan\n")
        git(folder, "add", "plan.txt")
        git(folder, "commit", "-qm", "plan")
        return key

    def create(self, parent, title="Part", brief="Do the part.", provider=None, terminal=None):
        with streams.bridge_lock():
            return substreams.create(streams, parent, title, brief, provider, terminal)


class CreateTests(SubstreamTestCase):
    def test_create_branches_from_pushed_epic_tip(self):
        parent = self.parent()
        key, warnings = self.create(parent, terminal="term-abc")
        self.assertEqual(warnings, [])
        epic = self.beads.get(parent)["metadata"]["worktreeBranch"]
        meta = self.beads.get(key)["metadata"]
        tip = git(self.checkout, "rev-parse", "origin/" + epic)
        self.assertEqual(meta["worktreeBase"], tip)
        self.assertEqual(meta["parentStream"], parent)
        self.assertEqual(meta["epicBranch"], epic)
        self.assertEqual(meta["parentTerminal"], "term-abc")
        self.assertEqual(self.launched, [key])
        with streams.database() as db:
            prompt = substreams.initial_prompt(db, key)
        self.assertIn("Do the part.", prompt)
        self.assertIn("Your PR base is " + epic, prompt)

    def test_create_refuses_nested_cap_non_git_and_foreign_base(self):
        parent = self.parent()
        child, _ = self.create(parent)
        with self.assertRaisesRegex(ValueError, "Sub-workstreams cannot create sub-workstreams."):
            self.create(child)
        for _ in range(3):
            self.create(parent)
        with self.assertRaisesRegex(ValueError, "This workstream already has 4 active sub-workstreams. Merge or close one first."):
            self.create(parent)
        plain = self.root / "plain"
        plain.mkdir()
        loose = streams.create_stream("Loose", str(plain), "", "claude")
        with self.assertRaisesRegex(ValueError, "Sub-workstreams need a Git workstream with a GitHub remote."):
            self.create(loose)
        git(self.checkout, "checkout", "-qb", "feature")
        (self.checkout / "f").write_text("f\n")
        git(self.checkout, "add", "f")
        git(self.checkout, "commit", "-qm", "feature")
        foreign = streams.create_stream("Foreign", str(self.checkout), "", "claude")
        with self.assertRaisesRegex(ValueError, "This workstream did not start from main, so it cannot be an epic. "
                                               "Start a new workstream from main."):
            self.create(foreign)

    def test_create_warns_about_uncommitted_parent_changes(self):
        parent = self.parent()
        (Path(self.beads.get(parent)["metadata"]["folder"]) / "draft.txt").write_text("draft\n")
        _, warnings = self.create(parent)
        self.assertEqual(warnings, ["Uncommitted changes in this workstream are not included in the sub-workstream."])

    def test_create_defaults_to_parent_provider(self):
        parent = self.parent(provider="codex")
        key, _ = self.create(parent)
        self.assertEqual(self.beads.get(key)["metadata"]["provider"], "codex")
        other, _ = self.create(parent, provider="claude")
        self.assertEqual(self.beads.get(other)["metadata"]["provider"], "claude")

    def test_initial_prompt_is_not_an_owner_prompt(self):
        parent = self.parent()
        key, _ = self.create(parent)
        with streams.database() as db:
            prompt = substreams.initial_prompt(db, key)
            self.assertFalse(manager_store.record_user_prompt_time(db, key, prompt))


class GuideTests(SubstreamTestCase):
    def command(self, *args):
        return streams.shlex.join([sys.executable, str(Path(streams.__file__).resolve()), *args])

    def guide(self, key, session_start=False):
        return substreams.guide(streams, key, self.beads.issues, session_start)

    def test_guide_for_ordinary_stream_offers_substream_command(self):
        parent = self.parent()
        text = self.guide(parent)
        self.assertIn(self.command("substream", parent), text)
        self.assertIn("prefer sub-workstreams over task-tool subagents for parallel work that changes code", text.lower())
        self.assertIn("Up to 4", text)
        plain = self.root / "plain"
        plain.mkdir()
        self.assertEqual(self.guide(streams.create_stream("Loose", str(plain), "", "claude")), "")

    def test_guide_for_parent_lists_manager_duties(self):
        parent = self.parent()
        self.create(parent)
        text = self.guide(parent)
        for verb in ("tell", "substream-merge", "substream-close", "substreams"):
            self.assertIn(self.command(verb, parent), text)
        self.assertIn("Never merge the epic pull request", text)
        self.assertIn("Do not open another pull request", text)

    def test_guide_for_substream_forbids_questions_and_nesting(self):
        parent = self.parent()
        child, _ = self.create(parent)
        epic = self.beads.get(parent)["metadata"]["worktreeBranch"]
        text = self.guide(child)
        self.assertIn("PR base is " + epic, text)
        self.assertIn("gh pr create --base " + epic, text)
        self.assertIn("Do not use AskUserQuestion or plan mode", text)
        self.assertNotIn(self.command("substream", child), text)

    def test_session_start_lists_substreams(self):
        parent = self.parent()
        first, _ = self.create(parent, title="First part")
        second, _ = self.create(parent, title="Second part")
        self.beads.get(second)["status"] = "closed"
        with streams.database() as db:
            substreams.queue(db, parent, first, "stopped", "Finished the turn.")
        text = self.guide(parent, session_start=True)
        self.assertIn(f"{first} [open] First part", text)
        self.assertNotIn("Second part", text)
        self.assertIn("Queued updates: 1", text)
        self.assertNotIn("Queued updates", self.guide(parent))


if __name__ == "__main__":
    unittest.main()
