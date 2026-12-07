"""Sub-workstreams: creation from an epic branch, events to the parent, merging and folding."""
import contextlib
import io
import json
import os
import time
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


class EventTests(SubstreamTestCase):
    def setUp(self):
        super().setUp()
        self.told = []
        self.initiated = []
        self.idle = True
        tell = patch.object(streams.manager, "tell", side_effect=self.tell)
        tell.start()
        self.addCleanup(tell.stop)
        self.epic = self.parent()
        self.child, _ = self.create(self.epic, title="Sidebar nesting")
        with streams.database() as db:
            for key in (self.epic, self.child):
                streams.register_original(db, self.beads.get(key))
                db.execute("INSERT OR REPLACE INTO activity VALUES (?,?,?,?,NULL)", (key, "sid-" + key, "Working", ""))

    def tell(self, bridge, terminal, text, user_initiated=False, expected_session=None):
        if not self.idle:
            return False
        self.told.append((terminal, text))
        self.initiated.append(user_initiated)
        return True

    def set_state(self, key, state):
        with streams.database() as db:
            db.execute("UPDATE activity SET state=? WHERE id=?", (state, key))

    def events(self, parent=None):
        with streams.database() as db:
            return db.execute("SELECT kind,text,delivered FROM substream_events WHERE parent=? ORDER BY id",
                              (parent or self.epic,)).fetchall()

    def run_hook(self, key, **event):
        out = io.StringIO()
        sid = "sid-" + key
        with patch.object(sys, "stdin", io.StringIO(json.dumps(dict(session_id=sid, **event)))), \
                contextlib.redirect_stdout(out):
            streams.hook(key, sid)
        return json.loads(out.getvalue()) if out.getvalue().strip() else None

    def finish_review(self, statuses):
        with streams.database() as db:
            review = db.execute("""INSERT INTO workstream_reviews(stream,owner,session,revision,packet,rules,created)
                                   VALUES (?,?,?,?,?,?,?)""", (self.child, self.child, "s", "r", "/nowhere", "", 0)).lastrowid
            for provider, status in zip(("claude", "codex"), statuses):
                db.execute("INSERT INTO workstream_reviewers(terminal,review,provider,model,status) VALUES (?,?,?,?,?)",
                           ("review-" + provider + str(review), review, provider, "m", status))
        return review

    def test_stop_without_handoff_queues_stopped_event(self):
        streams.capture_handoff(self.child, "sid-" + self.child, "Which icon should nested rows use?")
        self.assertEqual(self.events(), [("stopped", "Which icon should nested rows use?", None)])
        streams.capture_handoff(self.epic, "sid-" + self.epic, "Parent turn.")
        self.assertEqual(len(self.events()), 1)

    def test_handoff_waits_for_review_verdict(self):
        with patch.object(streams.workstream_review, "capture", return_value=("Review", "Done")):
            streams.capture_handoff(self.child, "sid", 'Done\n<!-- meridian-review {"request":"a","evidence":"b"} -->')
        self.assertEqual(self.events(), [])
        self.finish_review(["Reviewing", "Passed"])
        substreams.report_reviews(streams)
        self.assertEqual(self.events(), [])
        with streams.database() as db:
            db.execute("UPDATE workstream_reviewers SET status='Passed'")
        substreams.report_reviews(streams)
        substreams.report_reviews(streams)
        self.assertEqual([e[0] for e in self.events()], ["review"])
        self.assertIn("passed", self.events()[0][1])

    def test_owner_turn_sends_note_not_question(self):
        with streams.database() as db:
            manager_store.note_user_prompt(db, self.child, "Use the folder icon instead.")
        streams.capture_handoff(self.child, "sid", "Switched to the folder icon. Anything else?")
        self.assertEqual(self.events(), [("owner", "The owner is working with this sub-workstream directly.", None)])

    def test_send_queues_for_busy_sub_and_tick_delivers_when_idle(self):
        self.idle = False
        self.assertEqual(substreams.send(streams, self.epic, self.child, "Use the folder icon."), "queued")
        substreams.tick(streams)
        self.assertEqual(self.told, [])
        self.idle = True
        substreams.tick(streams)
        substreams.tick(streams)
        self.assertEqual(self.told, [(self.child, "Use the folder icon.")])

    def test_send_rejects_unrelated_stream(self):
        other = self.parent()
        with self.assertRaisesRegex(ValueError, "Not a sub-workstream of this workstream."):
            substreams.send(streams, other, self.child, "Hi")

    def test_tick_skips_focused_parent_and_deliver_now_sends(self):
        streams.capture_handoff(self.child, "sid", "Need a decision on icons.")
        with streams.database() as db:
            manager_store.set_setting(db, "focus", self.epic)
        substreams.tick(streams)
        self.assertEqual(self.told, [])
        self.assertTrue(substreams.deliver(streams, self.epic, force=True))
        (terminal, text), = self.told
        self.assertEqual(terminal, self.epic)
        self.assertIn(f"- {self.child} · Sidebar nesting: Need a decision on icons.", text)
        self.assertIsNotNone(self.events()[0][2])
        # manager.tell records a non-owner tell, so the delivery does not count as the owner's prompt.
        self.assertEqual(self.initiated, [False])

    def test_parent_stop_delivers_queue_without_manager_consult(self):
        streams.capture_handoff(self.child, "sid", "Done with the rows.")
        with patch.object(streams.manager, "review", return_value=streams.manager.NOTHING) as review:
            out = self.run_hook(self.epic, hook_event_name="Stop", last_assistant_message="Waiting.")
        review.assert_not_called()
        self.assertEqual(out["decision"], "block")
        self.assertIn("Done with the rows.", out["reason"])
        self.assertIsNotNone(self.events()[0][2])
        with streams.database() as db:
            self.assertEqual(manager_store.nudges(db, self.epic), 0)
            self.assertEqual(db.execute("SELECT state FROM activity WHERE id=?", (self.epic,)).fetchone()[0], "Working")

    def test_parent_stop_holds_queue_during_owner_conversation(self):
        streams.capture_handoff(self.child, "sid", "Done with the rows.")
        with streams.database() as db:
            manager_store.note_user_prompt(db, self.epic, "How is it going?")
        with patch.object(streams.manager, "review", return_value=streams.manager.NOTHING):
            out = self.run_hook(self.epic, hook_event_name="Stop", last_assistant_message="Fine.")
        self.assertIsNone(out)
        self.assertIsNone(self.events()[0][2])

    def test_parent_stop_waiting_on_children_skips_consult(self):
        with patch.object(streams.manager, "review", return_value=streams.manager.NOTHING) as review:
            out = self.run_hook(self.epic, hook_event_name="Stop", last_assistant_message="Waiting.")
        review.assert_not_called()
        self.assertIsNone(out)
        self.set_state(self.child, "Review")
        with patch.object(streams.manager, "review", return_value=streams.manager.NOTHING) as review:
            self.run_hook(self.epic, hook_event_name="Stop", last_assistant_message="Waiting.")
        review.assert_called_once()

    def test_substream_question_is_denied_and_plan_is_left_to_manager(self):
        with patch.object(streams.manager, "review", return_value=streams.manager.NOTHING) as review:
            out = self.run_hook(self.child, hook_event_name="PreToolUse", tool_name="AskUserQuestion", tool_input={})
            review.assert_not_called()
            self.assertEqual(out["hookSpecificOutput"]["permissionDecision"], "deny")
            self.assertIn("Your manager workstream will answer", out["hookSpecificOutput"]["permissionDecisionReason"])
            self.run_hook(self.child, hook_event_name="PreToolUse", tool_name="ExitPlanMode", tool_input={})
            review.assert_called_once()
            self.run_hook(self.child, hook_event_name="Stop", last_assistant_message="Done.")
            review.assert_called_once()

    def test_events_survive_new_connection(self):
        streams.capture_handoff(self.child, "sid", "Stopped.")
        self.idle = False
        substreams.tick(streams)
        self.idle = True
        substreams.tick(streams)
        self.assertEqual(len(self.told), 1)
        self.assertIsNotNone(self.events()[0][2])

    def test_event_text_has_no_pr_urls(self):
        with streams.database() as db:
            substreams.queue(db, self.epic, self.child, "merged",
                             substreams.pull_text("merged", "https://github.com/o/r/pull/12"))
        substreams.deliver(streams, self.epic, force=True)
        (_, text), = self.told
        self.assertRegex(text, r"PR #12")
        self.assertIsNone(streams.links.PR.search(text))


if __name__ == "__main__":
    unittest.main()
