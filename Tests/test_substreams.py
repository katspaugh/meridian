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
sys.path.insert(0, str(Path(__file__).resolve().parent))
import saved_list
with tempfile.TemporaryDirectory() as home:
    with patch.dict(os.environ, MERIDIAN_HOME=home):
        import streams
import core_binary
import effects
import substreams
import manager_store


def setUpModule():
    core_binary.build()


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
            if "--force" not in args and any(i.get("parent") == args[1] and i["status"] != "closed" for i in self.issues):
                raise ValueError(f"cannot close {args[1]}: 1 open child issue(s); close children first or use --force to override")
            self.get(args[1])["status"] = "closed"
            self.get(args[1])["close_reason"] = args[args.index("--reason") + 1] if "--reason" in args else "Closed"
            return ""
        if args[0] == "reopen":
            self.get(args[1])["status"] = "open"
            self.get(args[1]).pop("close_reason", None)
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
        streams.terminal_issue(key)  # As its launch does.
        folder = Path(self.beads.get(key)["metadata"]["folder"])
        (folder / "plan.txt").write_text("plan\n")
        git(folder, "add", "plan.txt")
        git(folder, "commit", "-qm", "plan")
        return key

    def create(self, parent, title="Part", brief="Do the part.", provider=None, terminal=None):
        return substreams.create(streams, parent, title, brief, provider, terminal)

    def task(self, stream):
        """An open Beads task under a workstream, as agents create them."""
        self.beads.issues.append(dict(id=stream + ".1", parent=stream, title="Step", status="open", metadata={}))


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
        # New workstreams start from origin's main; one opened at a commit off main, like a PR, cannot be an epic.
        foreign = streams.create_stream("Foreign", str(self.checkout), "", "claude",
                                        start_commit=git(self.checkout, "rev-parse", "HEAD"))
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

    def existing_epic(self, name="epic/e2e"):
        """A branch on origin, ahead of main, that is not the parent's own branch."""
        git(self.checkout, "checkout", "-qb", name)
        (self.checkout / "epic.txt").write_text("epic\n")
        git(self.checkout, "add", "epic.txt")
        git(self.checkout, "commit", "-qm", "epic")
        git(self.checkout, "push", "-q", "origin", name)
        git(self.checkout, "checkout", "-q", "main")
        return name, git(self.checkout, "rev-parse", name)

    def test_create_branches_from_configured_epic_branch(self):
        parent = self.parent()
        own = self.beads.get(parent)["metadata"]["worktreeBranch"]
        epic, tip = self.existing_epic()
        with patch.object(substreams, "ensure_epic_pr", return_value=None):
            self.assertEqual(substreams.set_epic(streams, parent, epic), "Epic branch: epic/e2e.")
        key, warnings = self.create(parent)
        meta = self.beads.get(key)["metadata"]
        self.assertEqual((meta["worktreeBase"], meta["epicBranch"]), (tip, epic))
        with streams.database() as db:
            self.assertEqual(substreams.link(db, key)[1], epic)
            self.assertIn("Your PR base is " + epic, substreams.initial_prompt(db, key))
        # The parent's own branch was never pushed: it is not part of the epic.
        self.assertFalse(git(self.checkout, "ls-remote", "origin", own))
        text = substreams.guide(streams, parent, False)
        self.assertIn("into the epic branch " + epic, text)
        self.assertIn("fetch origin " + epic, text)
        self.assertNotIn("git pull", text)

    def test_set_epic_refuses_default_missing_and_mismatched_children(self):
        parent = self.parent()
        with self.assertRaisesRegex(ValueError, "The default branch main cannot be an epic branch."):
            substreams.set_epic(streams, parent, "main")
        with self.assertRaisesRegex(ValueError, "Cannot find nope on origin. Push it first."):
            substreams.set_epic(streams, parent, "nope")
        with self.assertRaisesRegex(ValueError, "is not a branch name"):
            substreams.set_epic(streams, parent, "--upload-pack=x")
        child, _ = self.create(parent)
        epic, _ = self.existing_epic()
        with self.assertRaisesRegex(ValueError, "Open sub-workstreams target another epic branch: " + child):
            substreams.set_epic(streams, parent, epic)
        with self.assertRaisesRegex(ValueError, "A sub-workstream cannot have its own epic branch."):
            substreams.set_epic(streams, child, epic)
        self.beads.get(child)["status"] = "closed"
        with patch.object(substreams, "ensure_epic_pr", return_value=None):
            substreams.set_epic(streams, parent, epic)

    def test_guide_offers_existing_branch_as_epic(self):
        parent = self.parent()
        self.assertIn("substream-epic", substreams.guide(streams, parent, False))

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
        return substreams.guide(streams, key, session_start)

    def test_guide_for_ordinary_stream_offers_substream_command(self):
        parent = self.parent()
        text = self.guide(parent)
        self.assertIn(self.command("substream", parent), text)
        self.assertIn("prefer sub-workstreams over task-tool subagents for parallel work that changes code", text.lower())
        self.assertIn("Up to 4", text)
        plain = self.root / "plain"
        plain.mkdir()
        self.assertEqual(self.guide(streams.create_stream("Loose", str(plain), "", "claude")), "")
        with patch.object(substreams.links, "repository", return_value=""):
            self.assertEqual(self.guide(streams.create_stream("No GitHub", str(self.checkout), "", "claude")), "")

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
        saved_list.save(streams)
        text = self.guide(parent, session_start=True)
        self.assertIn(f"{first} [open] First part", text)
        self.assertNotIn("Second part", text)
        self.assertIn("Queued updates: 1", text)
        self.assertNotIn("Queued updates", self.guide(parent))
        self.assertNotIn("may miss", text)
        saved_list.change(streams)
        self.assertIn(f"{first} [open] First part\nThe list may miss the latest changes. Check it with "
                      + self.command("substreams", parent), self.guide(parent, session_start=True))


class EventCase(SubstreamTestCase):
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
            # Pull requests are polled only where a test asks for it, through a fake gh.
            manager_store.set_setting(db, "substream_poll_time", str(time.time() + 3600))

    def tell(self, bridge, terminal, text, user_initiated=False, expected_session=None, **about):
        if not self.idle:
            return False
        if about:
            effects.begin(bridge, stream=terminal, agent="Claude", lock="lock", **about)
            effects.finish(bridge, about["key"], "done")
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


class EventTests(EventCase):
    def test_stop_without_handoff_queues_stopped_event(self):
        streams.capture_handoff(self.child, "sid-" + self.child, "Which icon should nested rows use?")
        self.assertEqual(self.events(), [("stopped", "Which icon should nested rows use?", None)])
        streams.capture_handoff(self.epic, "sid-" + self.epic, "Parent turn.")
        self.assertEqual(len(self.events()), 1)

    LABELED = "Done.\n\n<!-- meridian-review\nRequest: Nest the rows.\nEvidence: Ran the tests.\n  All passed.\n-->"

    def test_handoff_waits_for_review_verdict(self):
        self.finish_review(["Reviewing", "Passed"])  # What the handoff queued.
        with patch.object(streams.workstream_review, "capture", return_value=("Review", "Done")):
            streams.capture_handoff(self.child, "sid", 'Done\n<!-- meridian-review {"request":"a","evidence":"b"} -->')
            streams.capture_handoff(self.child, "sid", self.LABELED)
        self.assertEqual(self.events(), [])
        substreams.report_reviews(streams)
        self.assertEqual(self.events(), [])
        with streams.database() as db:
            db.execute("UPDATE workstream_reviewers SET status='Passed'")
        substreams.report_reviews(streams)
        substreams.report_reviews(streams)
        self.assertEqual([e[0] for e in self.events()], ["review"])
        self.assertIn("passed", self.events()[0][1])
        # A later handoff starts no review, so the parent hears of the stop instead of waiting for a verdict.
        with patch.object(streams.workstream_review, "capture", return_value=("Review", "Done")):
            streams.capture_handoff(self.child, "sid", self.LABELED)
        self.assertEqual(self.events()[1:], [("stopped", "Done.", None)])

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

    def test_tell_reaches_the_sub_in_its_open_terminal_after_the_first_closes(self):
        second = "term-second"
        with streams.database() as db:
            db.execute("INSERT INTO workstream_terminals VALUES (?,?,?,?)", (second, self.child, "claude", "Claude 2"))
            db.execute("INSERT INTO activity VALUES (?,?,?,?,NULL)", (second, "sid-2", "Ready", ""))
            db.execute("INSERT INTO closed_terminals VALUES (?)", (self.child,))
        self.live.add(second)
        self.assertEqual(substreams.send(streams, self.epic, self.child, "Resend the handoff."), "sent")
        self.assertEqual(self.told, [(second, "Resend the handoff.")])
        # A message queued while the owner types in that terminal goes there once they look away.
        with streams.database() as db:
            manager_store.set_setting(db, "focus", second)
        self.assertEqual(substreams.send(streams, self.epic, self.child, "Then rebase."), "queued")
        substreams.tick(streams)
        self.assertEqual(len(self.told), 1)
        with streams.database() as db:
            manager_store.set_setting(db, "focus", "elsewhere")
        substreams.tick(streams)
        self.assertEqual(self.told[1:], [(second, "Then rebase.")])

    def test_tell_waits_while_the_sub_has_no_open_terminal(self):
        with streams.database() as db:
            db.execute("INSERT INTO closed_terminals VALUES (?)", (self.child,))
        self.assertEqual(substreams.send(streams, self.epic, self.child, "Resend."), "queued")
        substreams.tick(streams)
        self.assertEqual(self.told, [])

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

    def test_parent_handoff_stop_is_left_to_the_normal_path(self):
        streams.capture_handoff(self.child, "sid", "Done with the rows.")
        self.live.add(self.child)
        event = dict(hook_event_name="Stop", last_assistant_message=self.LABELED)
        self.assertIsNone(substreams.hook_outcome(streams, self.epic, "sid-" + self.epic, event))
        self.assertIsNone(self.events()[0][2])

    def test_parent_stop_holds_queue_during_owner_conversation(self):
        streams.capture_handoff(self.child, "sid", "Done with the rows.")
        with streams.database() as db:
            manager_store.note_user_prompt(db, self.epic, "How is it going?")
        with patch.object(streams.manager, "review", return_value=streams.manager.NOTHING):
            out = self.run_hook(self.epic, hook_event_name="Stop", last_assistant_message="Fine.")
        self.assertIsNone(out)
        self.assertIsNone(self.events()[0][2])

    def test_parent_stop_waiting_on_children_skips_consult(self):
        self.live.add(self.child)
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


FAKE_GH = """#!PYTHON
import json, os, sys
path = os.environ["FAKE_GH_STATE"]
state = json.load(open(path))
args = sys.argv[1:]
state.setdefault("calls", []).append(args)
def value(flag, default=None):
    return args[args.index(flag) + 1] if flag in args else default
def save():
    json.dump(state, open(path, "w"))
pulls = state.setdefault("pulls", [])
def find(number):
    return next(p for p in pulls if str(p["number"]) == str(number).rsplit("/", 1)[-1])
code = 0
if args[:2] == ["pr", "list"]:
    wanted = value("--state", "open").upper()
    rows = [p for p in reversed(pulls) if p["headRefName"] == value("--head") and wanted in ("ALL", p["state"])
            and p["baseRefName"] == value("--base", p["baseRefName"])]
    # Like gh: only the fields that were asked for, and forks' pull requests among the others.
    fields = value("--json").split(",")
    print(json.dumps([{k: v for k, v in dict({"isCrossRepository": False}, **p).items() if k in fields}
                      for p in rows[:int(value("--limit", 30))]]))
elif args[:2] == ["pr", "view"]:
    print(json.dumps({key: find(args[2])[key] for key in value("--json").split(",")}))
elif args[:2] == ["pr", "create"]:
    if any(p["headRefName"] == value("--head") and p["state"] == "OPEN" and not p.get("isCrossRepository") for p in pulls):
        print("a pull request already exists", file=sys.stderr); code = 1
    else:
        number = 100 + len(pulls)
        url = "https://github.com/o/r/pull/%d" % number
        pulls.append(dict(number=number, url=url, state="OPEN", baseRefName=value("--base"), headRefName=value("--head"),
                          headRefOid="", isDraft="--draft" in args, title=value("--title")))
        print(url)
elif args[:2] == ["pr", "merge"]:
    pull = find(args[2])
    if state.get("race"):
        pull["headRefOid"] = state["race"]  # Someone pushed between the lookup and the merge.
    if "--match-head-commit" in args and value("--match-head-commit") != pull["headRefOid"]:
        print("Head branch was modified. Review and try the merge again.", file=sys.stderr); code = 1
    else:
        pull["state"] = "MERGED"
elif args[:2] == ["pr", "close"]:
    find(args[2])["state"] = "CLOSED"
elif args[:2] == ["pr", "checks"]:
    # The bucket of each check. Like gh: with --json the exit code says nothing, and without it nothing about "cancel".
    buckets = state.get("checks", {}).get(str(args[2]), ["pass"])
    code = 1 if "fail" in buckets else 8 if "pending" in buckets else 0
    if str(args[2]) in state.get("no_checks", []):
        print("no checks reported on the 'x' branch", file=sys.stderr); code = 1
    elif "--required" in args:
        # Like gh: an unprotected base branch has no required checks, whatever the PR's checks say.
        print("no required checks reported on the 'x' branch", file=sys.stderr); code = 1
    elif "--json" in args:
        code = 0; print(state.get("unreadable") or json.dumps([dict(name="check %d" % n, bucket=b) for n, b in enumerate(buckets)]))
    elif code:
        print("some checks were not successful", file=sys.stderr)
else:
    print("unexpected gh " + " ".join(args), file=sys.stderr); code = 2
save()
sys.exit(code)
"""


class PullCase(EventCase):
    def setUp(self):
        super().setUp()
        bin_dir = self.root / "bin"
        bin_dir.mkdir()
        (bin_dir / "gh").write_text(FAKE_GH.replace("PYTHON", sys.executable))
        (bin_dir / "gh").chmod(0o755)
        self.state = self.root / "gh.json"
        self.state.write_text("{}")
        env = patch.dict(os.environ, FAKE_GH_STATE=str(self.state), PATH=str(bin_dir) + os.pathsep + os.environ["PATH"])
        env.start()
        self.addCleanup(env.stop)
        self.epic_branch = self.beads.get(self.epic)["metadata"]["worktreeBranch"]
        self.child_meta = self.beads.get(self.child)["metadata"]

    def gh(self):
        return json.loads(self.state.read_text())

    def open_pull(self, base=None, number=12):
        folder = Path(self.child_meta["worktreeRoot"])
        (folder / "rows.txt").write_text("rows\n")
        git(folder, "add", "rows.txt")
        git(folder, "commit", "-qm", "rows")
        git(folder, "push", "-q", "origin", self.child_meta["worktreeBranch"])
        state = self.gh()
        state.setdefault("pulls", []).append(dict(
            number=number, url="https://github.com/o/r/pull/%d" % number, state="OPEN",
            baseRefName=base or self.epic_branch, headRefName=self.child_meta["worktreeBranch"],
            headRefOid=git(folder, "rev-parse", "HEAD")))
        self.state.write_text(json.dumps(state))
        return number

    def set_pull(self, number, **fields):
        state = self.gh()
        next(p for p in state["pulls"] if p["number"] == number).update(fields)
        self.state.write_text(json.dumps(state))

    def pass_review(self, attachments=()):
        packet = self.root / "packet"
        packet.mkdir(exist_ok=True)
        (packet / "handoff.json").write_text(json.dumps(dict(files=[], localPaths=[], attachmentPaths=list(attachments))))
        revision = streams.workstream_review.snapshot(self.child_meta, [], revision_only=True)[0]
        review = self.finish_review(["Passed", "Passed"])
        with streams.database() as db:
            db.execute("UPDATE workstream_reviews SET revision=?, packet=? WHERE id=?", (revision, str(packet), review))

    def poll(self):
        with streams.database() as db:
            manager_store.set_setting(db, "substream_poll_time", "0")
        substreams.tick(streams)

    def kinds(self):
        return [kind for kind, _, _ in self.events()]


    def guard(self, key, command):
        folder = self.beads.get(key)["metadata"]["folder"]
        out = self.run_hook(key, hook_event_name="PreToolUse", tool_name="Bash", tool_input=dict(command=command), cwd=folder)
        return (out or {}).get("hookSpecificOutput", {}).get("permissionDecision")


class PullTests(PullCase):
    def fork_pulls(self, branch, base, count=1, state="OPEN"):
        """Newer pull requests from a fork whose branch has the same name."""
        found = self.gh()
        found.setdefault("pulls", []).extend(
            dict(number=n, url="https://github.com/o/r/pull/%d" % n, state=state, baseRefName=base, headRefName=branch,
                 headRefOid="f" * 40, isCrossRepository=True) for n in range(500, 500 + count))
        self.state.write_text(json.dumps(found))

    def test_a_forks_pull_request_never_counts_as_a_workstreams_own(self):
        branch, root = self.child_meta["worktreeBranch"], self.child_meta["worktreeRoot"]
        self.fork_pulls(branch, self.epic_branch, state="MERGED")
        self.assertIsNone(substreams.branch_pull(root, branch))
        self.poll()  # Its merge is not the sub-workstream's.
        self.assertEqual((self.kinds(), self.beads.get(self.child)["status"]), ([], "open"))
        with self.assertRaisesRegex(ValueError, "has no open pull request"):
            substreams.merge(streams, self.epic, self.child)
        self.set_pull(500, state="OPEN")
        substreams.close(streams, self.epic, self.child, "Not needed.")
        self.assertEqual(self.gh()["pulls"][0]["state"], "OPEN")
        with streams.database() as db:
            self.assertEqual(db.execute("SELECT url FROM links WHERE stream=? AND kind='pr'", (self.child,)).fetchall(), [])

    def test_a_forks_newer_pull_requests_do_not_hide_the_real_one(self):
        branch, root = self.child_meta["worktreeBranch"], self.child_meta["worktreeRoot"]
        number = self.open_pull()
        self.fork_pulls(branch, self.epic_branch, count=150)
        for state in ("all", "open"):
            self.assertEqual(substreams.branch_pull(root, branch, state)["number"], number)
        self.pass_review()
        substreams.merge(streams, self.epic, self.child)
        pulls = {p["number"]: p["state"] for p in self.gh()["pulls"]}
        self.assertEqual((pulls[number], pulls[500]), ("MERGED", "OPEN"))

    def test_a_forks_pull_request_is_not_adopted_as_the_epics(self):
        self.fork_pulls(self.epic_branch, "main")
        self.assertIsNone(substreams.ensure_epic_pr(streams, self.epic, create=False))

    def test_a_pull_request_that_does_not_say_where_it_is_from_counts_as_a_forks(self):
        answer = [dict(number=9, url="https://github.com/o/r/pull/9", state="OPEN", baseRefName="main")]
        for row, found in ((answer[0], None), (dict(answer[0], isCrossRepository=None), None),
                           (dict(answer[0], isCrossRepository=False), 9)):
            with patch.object(substreams, "gh", return_value=subprocess.CompletedProcess([], 0, json.dumps([row]), "")):
                self.assertEqual((substreams.branch_pull("/", "b") or {}).get("number"), found)

    def test_poll_reports_wrong_base_once(self):
        self.open_pull(base="main")
        self.poll()
        self.poll()
        self.assertEqual(self.kinds().count("wrong-base"), 1)
        self.assertIn((self.child, f"Retarget PR #12 to {self.epic_branch} with gh pr edit 12 --base {self.epic_branch}."),
                      self.told)

    def test_poll_merged_closes_sub_and_opens_epic_draft(self):
        number = self.open_pull()
        git(Path(self.child_meta["worktreeRoot"]), "push", "-q", "origin",
            f"{self.child_meta['worktreeBranch']}:{self.epic_branch}")
        self.set_pull(number, state="MERGED")
        self.poll()
        self.assertEqual(self.beads.get(self.child)["status"], "closed")
        self.assertIn("merged", self.kinds())
        epic = [p for p in self.gh()["pulls"] if p["headRefName"] == self.epic_branch]
        self.assertEqual(len(epic), 1)
        self.assertTrue(epic[0]["isDraft"])
        self.assertEqual(epic[0]["baseRefName"], "main")
        with streams.database() as db:
            self.assertTrue(db.execute("SELECT 1 FROM links WHERE stream=? AND url=?", (self.epic, epic[0]["url"])).fetchone())

    def test_epic_pr_adopts_existing_parent_pr(self):
        state = self.gh()
        state["pulls"] = [dict(number=7, url="https://github.com/o/r/pull/7", state="OPEN", baseRefName="main",
                               headRefName=self.epic_branch, headRefOid="", isDraft=False)]
        self.state.write_text(json.dumps(state))
        self.assertEqual(substreams.ensure_epic_pr(streams, self.epic), "https://github.com/o/r/pull/7")
        self.assertFalse(any(call[:2] == ["pr", "create"] for call in self.gh()["calls"]))

    def test_epic_pr_comes_from_configured_epic_branch(self):
        git(self.checkout, "push", "-q", "origin", "main:refs/heads/epic/e2e")
        state = self.gh()
        state["pulls"] = [dict(number=79, url="https://github.com/o/r/pull/79", state="OPEN", baseRefName="main",
                               headRefName="epic/e2e", headRefOid="", isDraft=True)]
        self.state.write_text(json.dumps(state))
        with streams.database() as db:
            db.execute("DELETE FROM substream_links")  # The epic's earlier sub-workstream is closed.
        self.beads.get(self.child)["status"] = "closed"
        out = substreams.set_epic(streams, self.epic, "epic/e2e")
        self.assertEqual(out, "Epic branch: epic/e2e. Epic pull request: https://github.com/o/r/pull/79")
        # The parent's own branch is ahead of main, yet no pull request is opened from it.
        self.assertEqual(substreams.ensure_epic_pr(streams, self.epic), "https://github.com/o/r/pull/79")
        self.assertFalse(any(call[:2] == ["pr", "create"] for call in self.gh()["calls"]))
        with streams.database() as db:
            self.assertEqual(manager_store.setting(db, "epic_pr:" + self.epic), "https://github.com/o/r/pull/79")

    def test_epic_draft_opens_from_configured_epic_branch_after_merge(self):
        git(self.checkout, "push", "-q", "origin", "main:refs/heads/epic/e2e")
        with streams.database() as db:
            db.execute("UPDATE substream_links SET epic='epic/e2e'")
            manager_store.set_setting(db, "epic_branch:" + self.epic, "epic/e2e")
        self.assertIsNone(substreams.ensure_epic_pr(streams, self.epic))  # Nothing merged into it yet.
        git(Path(self.child_meta["worktreeRoot"]), "push", "-q", "origin",
            f"{self.child_meta['worktreeBranch']}:epic/e2e", "--force")
        (Path(self.child_meta["worktreeRoot"]) / "x.txt").write_text("x\n")
        git(Path(self.child_meta["worktreeRoot"]), "add", "x.txt")
        git(Path(self.child_meta["worktreeRoot"]), "commit", "-qm", "x")
        git(Path(self.child_meta["worktreeRoot"]), "push", "-q", "origin", "HEAD:epic/e2e")
        url = substreams.ensure_epic_pr(streams, self.epic)
        epic, = [p for p in self.gh()["pulls"] if p["url"] == url]
        self.assertEqual((epic["headRefName"], epic["baseRefName"], epic["isDraft"]), ("epic/e2e", "main", True))
        self.assertFalse([p for p in self.gh()["pulls"] if p["headRefName"] == self.epic_branch])

    def test_choosing_a_rebased_epic_branch_follows_origin(self):
        epic, _ = CreateTests.existing_epic(self)
        with streams.database() as db:
            db.execute("DELETE FROM substream_links")
        substreams.set_epic(streams, self.epic, epic)
        git(self.checkout, "checkout", "-q", epic)
        git(self.checkout, "commit", "-q", "--amend", "-m", "rewritten")
        git(self.checkout, "push", "-q", "--force", "origin", epic)
        git(self.checkout, "checkout", "-q", "main")
        self.assertEqual(substreams.set_epic(streams, self.epic, epic), "Epic branch: epic/e2e.")
        root = self.beads.get(self.epic)["metadata"]["worktreeRoot"]
        self.assertEqual(git(root, "rev-parse", "refs/remotes/origin/" + epic), git(self.checkout, "rev-parse", epic))

    def test_choosing_epic_branch_never_opens_a_pull_request(self):
        epic, _ = CreateTests.existing_epic(self)
        with streams.database() as db:
            db.execute("DELETE FROM substream_links")
        self.assertEqual(substreams.set_epic(streams, self.epic, epic), "Epic branch: epic/e2e.")
        self.assertFalse(any(call[:2] == ["pr", "create"] for call in self.gh()["calls"]))

    def test_substream_epic_command_prints_result(self):
        git(self.checkout, "push", "-q", "origin", "main:refs/heads/epic/e2e")
        with streams.database() as db:
            db.execute("DELETE FROM substream_links")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            streams.main("substream-epic", self.epic, "epic/e2e")
        self.assertEqual(out.getvalue().strip(), "Epic branch: epic/e2e.")

    def test_epic_pr_skipped_without_commits_ahead(self):
        git(Path(self.beads.get(self.epic)["metadata"]["worktreeRoot"]), "push", "-q", "origin", "main:" + self.epic_branch, "--force")
        self.assertIsNone(substreams.ensure_epic_pr(streams, self.epic))
        self.assertFalse(any(call[:2] == ["pr", "create"] for call in self.gh()["calls"]))

    def test_merge_waits_for_the_review_and_pushed_changes(self):
        self.open_pull()
        with self.assertRaisesRegex(ValueError, "has not finished its review"):
            substreams.merge(streams, self.epic, self.child)
        self.pass_review()
        (Path(self.child_meta["worktreeRoot"]) / "later.txt").write_text("later\n")
        with self.assertRaisesRegex(ValueError, "without uncommitted files: later.txt"):
            substreams.merge(streams, self.epic, self.child)

    def push_fix(self):
        folder = Path(self.child_meta["worktreeRoot"])
        (folder / "rows.txt").write_text("fixed rows\n")
        git(folder, "commit", "-qam", "fix")
        with self.assertRaisesRegex(ValueError, "Push the sub-workstream's commits"):
            substreams.merge(streams, self.epic, self.child)
        git(folder, "push", "-q", "origin", self.child_meta["worktreeBranch"])
        self.set_pull(12, headRefOid=git(folder, "rev-parse", "HEAD"))

    def ready(self):
        return [text for kind, text, _ in self.events() if kind == "ready"]

    def test_fixes_after_the_only_review_can_be_merged(self):
        self.open_pull()
        self.pass_review()
        with streams.database() as db:
            db.execute("UPDATE workstream_reviewers SET status='Changes requested' WHERE provider='codex'")
        self.poll()
        self.assertEqual(self.ready(), [])
        with self.assertRaisesRegex(ValueError, "has not finished its review"):
            substreams.merge(streams, self.epic, self.child)  # The findings have not reached the agent.
        with streams.database() as db:
            db.execute("UPDATE workstream_reviews SET delivered=1")
        self.set_state(self.child, "Working")
        self.live.add(self.child)
        self.poll()
        self.assertEqual(self.ready(), [])
        with self.assertRaisesRegex(ValueError, "still working"):
            substreams.merge(streams, self.epic, self.child)
        self.set_state(self.child, "Review")
        self.poll()
        self.assertIn("the code has not changed since", self.ready()[0])
        self.push_fix()
        self.poll()
        self.assertIn("the code changed after the review. Check those changes", self.ready()[1])
        # The parent must name the head it checked; the head it saw before a later push does not count.
        head = git(Path(self.child_meta["worktreeRoot"]), "rev-parse", "HEAD")
        for checked in ("", git(Path(self.child_meta["worktreeRoot"]), "rev-parse", "HEAD~1")):
            with self.assertRaisesRegex(ValueError, f"not the code its reviewers passed.* {self.child} {head}"):
                substreams.merge(streams, self.epic, self.child, checked)
        with contextlib.redirect_stdout(io.StringIO()) as out:
            streams.main("substream-merge", self.epic, self.child, head)
        self.assertTrue(out.getvalue().startswith("Merged."))
        self.assertEqual(self.beads.get(self.child)["status"], "closed")

    def test_a_push_from_elsewhere_is_not_called_reviewed(self):
        self.open_pull()
        self.pass_review()
        folder = Path(self.child_meta["worktreeRoot"])
        tree = git(folder, "rev-parse", "HEAD~1^{tree}")
        self.set_pull(12, headRefOid=git(folder, "commit-tree", "-p", "HEAD", "-m", "remote", tree))
        self.poll()
        self.assertIn("the code changed after the review", self.ready()[0])

    def test_a_merged_pull_requests_review_does_not_cover_the_next(self):
        self.open_pull()
        self.pass_review()
        with streams.database() as db:
            db.execute("UPDATE workstream_reviews SET created=?", (time.time(),))
        substreams.merge(streams, self.epic, self.child)
        self.beads.get(self.child)["status"] = "open"  # The owner reopens it for more work.
        self.set_pull(12, state="MERGED")
        with streams.database() as db:
            self.assertIsNone(substreams.settled_review(db, self.child))
        state = self.gh()
        state["pulls"][0].update(state="OPEN", number=13, url="https://github.com/o/r/pull/13")
        self.state.write_text(json.dumps(state))
        with self.assertRaisesRegex(ValueError, "PR #13 has not finished its review"):
            substreams.merge(streams, self.epic, self.child)

    def merge_first(self):
        """The sub-workstream's first pull request, reviewed and merged, which closes the sub-workstream."""
        self.open_pull()
        self.pass_review()
        substreams.merge(streams, self.epic, self.child)
        self.assertEqual(self.beads.get(self.child)["status"], "closed")

    def new_commit(self):
        folder = Path(self.child_meta["worktreeRoot"])
        (folder / "rows.txt").write_text("rows of the follow-up\n")
        git(folder, "commit", "-qam", "follow-up")
        git(folder, "push", "-q", "origin", self.child_meta["worktreeBranch"])

    def follow_up(self):
        self.new_commit()
        self.open_follow_up()

    def open_follow_up(self):
        folder = Path(self.child_meta["worktreeRoot"])
        state = self.gh()
        state["pulls"].append(dict(state["pulls"][0], number=13, url="https://github.com/o/r/pull/13", state="OPEN",
                                   headRefOid=git(folder, "rev-parse", "HEAD")))
        self.state.write_text(json.dumps(state))

    def reviewers_installed(self):
        """On CI neither reviewer's program is installed, and a handoff then ends before anything is checked."""
        real = streams.workstream_review.shutil.which
        return patch.object(streams.workstream_review.shutil, "which", side_effect=lambda tool, *args, **kwargs:
                            "/bin/" + tool if tool in ("claude", "codex") else real(tool, *args, **kwargs))

    def hand_off(self, reply=None, current=None):
        """The reply that the sub-workstream's terminal shows after its agent handed off."""
        with self.reviewers_installed():
            return streams.workstream_review.capture(streams, self.child, "sid-" + self.child, reply or EventTests.LABELED, current)[1]

    def reviews(self):
        with streams.database() as db:
            return db.execute("SELECT id FROM workstream_reviews WHERE stream=? AND created>0", (self.child,)).fetchall()

    def test_a_follow_up_of_a_merged_sub_gets_its_review_and_merges(self):
        self.merge_first()
        self.new_commit()
        self.assertEqual(self.hand_off(), "Done.")
        self.poll()  # The merged pull request is still the branch's newest one, and must not close the sub again.
        self.assertEqual(self.beads.get(self.child)["status"], "open")
        (review,), = self.reviews()
        self.open_follow_up()
        with self.assertRaisesRegex(ValueError, "PR #13 has not finished its review"):
            substreams.merge(streams, self.epic, self.child)
        with streams.database() as db:
            db.execute("UPDATE workstream_reviewers SET status='Passed' WHERE review=?", (review,))
        self.poll()
        self.assertIn("PR #13", self.ready()[-1])
        self.assertTrue(substreams.merge(streams, self.epic, self.child).startswith("Merged."))
        self.assertEqual(self.beads.get(self.child)["status"], "closed")

    def test_merge_of_an_unreviewed_follow_up_says_how_to_get_the_review(self):
        self.merge_first()
        self.follow_up()
        with self.assertRaisesRegex(ValueError, f"PR #13 has no review.*closed.* tell {self.epic} {self.child} "):
            substreams.merge(streams, self.epic, self.child)

    def test_a_handoff_of_the_merged_code_is_refused(self):
        self.merge_first()
        self.assertIn("already merged", self.hand_off())
        with self.reviewers_installed():
            streams.capture_handoff(self.child, "sid-" + self.child, EventTests.LABELED)
        self.assertRegex(self.events()[-1][1], "^Reviewer could not capture.*already merged")  # The parent hears it at once.
        self.assertEqual((self.beads.get(self.child)["status"], self.reviews()), ("closed", []))

    def test_a_handoff_refused_late_leaves_the_merged_sub_closed(self):
        self.merge_first()
        self.follow_up()
        five = EventTests.LABELED.replace("-->", "Attachments:\n" + "- rows.txt\n" * 5 + "-->")
        for refused in (self.hand_off(five), self.hand_off(current=lambda db: False)):
            self.assertIn("could not capture", refused)
            self.assertEqual((self.beads.get(self.child)["status"], self.reviews()), ("closed", []))
        self.assertIn("turn changed", refused)
        self.assertEqual(self.beads.get(self.child)["close_reason"], substreams.MERGED_REASON)
        self.assertEqual(self.hand_off(), "Done.")  # The next handoff can still reopen it.

    def test_a_follow_up_is_refused_when_it_may_not_reopen_the_sub(self):
        self.merge_first()
        self.follow_up()
        def refused(reason):
            self.assertRegex(self.hand_off(), reason)
            self.assertEqual((self.beads.get(self.child)["status"], self.reviews()), ("closed", []))
        with patch.object(substreams, "LIMIT", 0):
            refused("already has 0 active sub-workstreams")
        self.beads.get(self.epic)["status"] = "closed"
        refused("parent workstream is closed")
        self.beads.get(self.epic)["status"] = "open"
        self.beads.get(self.child)["close_reason"] = "Not needed any more"  # Abandoned, or completed by the owner.
        refused("needs a new sub-workstream")
        with self.assertRaisesRegex(ValueError, "PR #13 has no review.*Start a new sub-workstream"):
            substreams.merge(streams, self.epic, self.child)

    def test_merge_refuses_wrong_base_and_failing_checks(self):
        number = self.open_pull(base="main")
        self.pass_review()
        with self.assertRaisesRegex(ValueError, "targets main"):
            substreams.merge(streams, self.epic, self.child)
        self.set_pull(number, baseRefName=self.epic_branch)
        state = self.gh()
        state["checks"] = {str(number): ["pass", "fail"]}
        self.state.write_text(json.dumps(state))
        with self.assertRaisesRegex(ValueError, "CI"):
            substreams.merge(streams, self.epic, self.child)

    def test_merge_squashes_and_closes_sub(self):
        self.open_pull()
        self.pass_review()
        substreams.merge(streams, self.epic, self.child)
        head = git(Path(self.child_meta["worktreeRoot"]), "rev-parse", "HEAD")
        self.assertIn(["pr", "merge", "12", "--squash", "--match-head-commit", head], self.gh()["calls"])
        self.assertEqual(self.beads.get(self.child)["status"], "closed")
        self.poll()
        self.assertNotIn("merged", self.kinds())

    def test_close_closes_pr_and_frees_slot(self):
        self.open_pull()
        for _ in range(3):
            self.create(self.epic)
        with self.assertRaisesRegex(ValueError, "already has 4"):
            self.create(self.epic)
        substreams.close(streams, self.epic, self.child, "Superseded by a simpler approach.")
        self.assertEqual(self.gh()["pulls"][0]["state"], "CLOSED")
        self.assertEqual(self.beads.get(self.child)["status"], "closed")
        self.create(self.epic)

    def test_guard_denies_direct_merge_and_push_to_default(self):
        with patch.object(streams.manager, "review", return_value=streams.manager.NOTHING):
            self.assertEqual(self.guard(self.epic, "gh pr merge 12 --squash"), "deny")
            self.assertEqual(self.guard(self.child, "gh pr merge 12"), "deny")
            self.assertEqual(self.guard(self.epic, "git push origin HEAD:main"), "deny")
            self.assertEqual(self.guard(self.child, "git push origin main"), "deny")
            self.assertIsNone(self.guard(self.child, "git push origin " + self.child_meta["worktreeBranch"]))
            self.assertIsNone(self.guard(self.epic, "gh pr view 12"))

    def test_guard_denies_the_program_that_merges_for_meridian(self):
        with patch.object(streams.manager, "review", return_value=streams.manager.NOTHING):
            for key in (self.epic, self.child):
                self.assertEqual(self.guard(key, "echo '{}' | /Applications/Meridian.app/Contents/Helpers/meridian call effects run"), "deny")
                self.assertEqual(self.guard(key, "Meridian < in.json call effects run"), "deny")
                self.assertIsNone(self.guard(key, "meridian shadow-status"))
                self.assertIsNone(self.guard(key, "grep -rn call effects"))

    def test_guard_allows_epic_merge_only_after_owner_click(self):
        url = "https://github.com/o/r/pull/40"
        self.live.add(self.epic)
        self.set_state(self.epic, "Ready")
        with streams.database() as db:
            manager_store.set_setting(db, "epic_pr:" + self.epic, url)
            manager_store.set_setting(db, "bot_paused:manager", "0")
            streams.links.save(db, self.epic, "pr", "o/r#40", url)
            # A message that merely reads like the button's text is not the owner's approval.
            manager_store.note_tell(db, self.epic, "The PR checks passed. Merge it: " + url)
        with patch.object(streams.manager, "review", return_value=streams.manager.NOTHING), \
                patch.object(substreams.links, "repository", return_value="o/r"):
            self.assertEqual(self.guard(self.epic, "gh pr merge 40 --squash"), "deny")
            streams.manager.pull_messages(streams, {url: dict(state="OPEN", checks=1, finished=1, failed=0, mergeable="MERGEABLE")})
            with streams.database() as db:
                item = next(m for m in manager_store.messages(db) if m["stream"] == self.epic and m["buttons"])
            self.assertEqual(item["buttons"][0]["label"], "Merge")
            self.assertTrue(streams.manager.message_action(streams, item["id"], item["revision"], "tell", 0))
            self.assertEqual(self.guard(self.epic, "gh pr merge 12 --squash"), "deny")
            self.assertIsNone(self.guard(self.epic, "gh pr merge 40 --squash"))
            # A merge gh refused can be retried while the approval lasts.
            self.assertIsNone(self.guard(self.epic, "gh pr merge 40 --squash"))


    def test_guard_allows_owner_clicked_merge_of_any_parent_pr(self):
        url = "https://github.com/o/r/pull/41"
        self.live.add(self.epic)
        self.set_state(self.epic, "Ready")
        with streams.database() as db:
            manager_store.set_setting(db, "epic_pr:" + self.epic, "https://github.com/o/r/pull/40")
            manager_store.set_setting(db, "bot_paused:manager", "0")
            streams.links.save(db, self.epic, "pr", "o/r#41", url)
        with patch.object(streams.manager, "review", return_value=streams.manager.NOTHING), \
                patch.object(substreams.links, "repository", return_value="o/r"):
            self.assertEqual(self.guard(self.epic, "gh pr merge 41 --squash"), "deny")
            streams.manager.pull_messages(streams, {url: dict(state="OPEN", checks=1, finished=1, failed=0, mergeable="MERGEABLE")})
            with streams.database() as db:
                item = next(m for m in manager_store.messages(db) if m["stream"] == self.epic and m["buttons"])
            self.assertTrue(streams.manager.message_action(streams, item["id"], item["revision"], "tell", 0))
            self.assertEqual(self.guard(self.epic, "gh pr merge 40 --squash"), "deny")
            self.assertIsNone(self.guard(self.epic, "gh pr merge 41 --squash"))

    def approve(self, url, when=None):
        with streams.database() as db:
            manager_store.set_setting(db, "merge_approval:" + self.epic, json.dumps([url, when or time.time()]))

    def mcp_guard(self, **tool_input):
        out = self.run_hook(self.epic, hook_event_name="PreToolUse", tool_name="mcp__github__merge_pull_request",
                            tool_input=tool_input)
        return (out or {}).get("hookSpecificOutput", {}).get("permissionDecision")

    def test_owner_approval_binds_explicit_repository(self):
        self.approve("https://github.com/o/r/pull/41")
        with patch.object(streams.manager, "review", return_value=streams.manager.NOTHING), \
                patch.object(substreams.links, "repository", return_value="o/r"):
            for line in ("gh -R other/repo pr merge 41", "gh pr merge 41 --repo other/repo",
                         "gh pr merge 41 --repo=other/repo", "gh pr merge 41 -Rother/repo",
                         "gh pr merge 41 --squash && gh pr merge 12 --squash", "gh pr merge 41 -sR other/repo",
                         "gh pr merge 41 -sRother/repo", "GH_REPO=other/repo gh pr merge 41",
                         "env GH_REPO=other/repo gh pr merge 41", "export GH_REPO=other/repo; gh pr merge 41",
                         "cd ../other && gh pr merge 41", "pushd ../other; gh pr merge 41"):
                self.assertEqual(self.guard(self.epic, line), "deny", line)
            self.assertEqual(self.mcp_guard(owner="other", repo="repo", pullNumber=41), "deny")
            self.assertEqual(self.mcp_guard(pullNumber=41), "deny")  # No repository to check it against.
            for line in ("gh -R o/r pr merge 41", "gh pr merge 41 --repo github.com/O/R", "gh pr merge 41 -sR o/r",
                         "cd ../other && gh pr merge 41 -R o/r", "gh pr merge 41 --squash --delete-branch",
                         "gh pr merge https://github.com/o/r/pull/41"):
                self.assertIsNone(self.guard(self.epic, line), line)
            self.assertIsNone(self.mcp_guard(owner="o", repo="r", pullNumber=41))

    def test_denied_merge_offers_the_owner_merge_again(self):
        url = "https://github.com/o/r/pull/40"
        head = "abc123"  # The same pull request head before and after the denial.
        item = self.merge_message(url, head)
        self.assertEqual(item["head"], head)
        pull = dict(state="OPEN", checks=1, finished=1, failed=0, mergeable="MERGEABLE", head=head)
        with patch.object(streams.manager, "review", return_value=streams.manager.NOTHING), \
                patch.object(substreams.links, "repository", return_value="o/r"):
            self.assertTrue(streams.manager.message_action(streams, item["id"], item["revision"], "tell", 0))
            self.approve(url, time.time() - 1801)  # The click expired before the merge ran.
            streams.manager.pull_messages(streams, {url: dict(pull)})
            with streams.database() as db:
                self.assertFalse([m for m in manager_store.messages(db) if m["stream"] == self.epic and m["buttons"]])
            self.assertEqual(self.guard(self.epic, "gh pr merge 40 --squash"), "deny")
            streams.manager.pull_messages(streams, {url: dict(pull)})
            with streams.database() as db:
                again = [m for m in manager_store.messages(db) if m["stream"] == self.epic and m["buttons"]]
            self.assertEqual([(m["buttons"][0]["label"], m["head"]) for m in again], [("Merge", head)])
            self.assertTrue(streams.manager.message_action(streams, again[0]["id"], again[0]["revision"], "tell", 0))
            self.assertIsNone(self.guard(self.epic, "gh pr merge 40 --squash"))

    def merge_message(self, url, head=""):
        """A Merge button for the epic PR, as Meridian Lead posts it when its checks pass."""
        self.live.add(self.epic)
        self.set_state(self.epic, "Ready")
        with streams.database() as db:
            manager_store.set_setting(db, "epic_pr:" + self.epic, url)
            manager_store.set_setting(db, "bot_paused:manager", "0")
            streams.links.save(db, self.epic, "pr", "o/r#40", url)
        streams.manager.pull_messages(streams, {url: dict(state="OPEN", checks=1, finished=1, failed=0, mergeable="MERGEABLE",
                                                          head=head)})
        with streams.database() as db:
            return next(m for m in manager_store.messages(db) if m["stream"] == self.epic and m["buttons"])

    def test_agent_terminal_cannot_click_merge_for_itself(self):
        url = "https://github.com/o/r/pull/40"
        item = self.merge_message(url)
        click = ["manager-message", str(item["id"]), str(item["revision"]), "tell", "0"]
        with patch.object(streams.manager, "review", return_value=streams.manager.NOTHING), \
                patch.object(substreams.links, "repository", return_value="o/r"):
            self.assertEqual(self.guard(self.epic, "python3 streams.py " + " ".join(click)), "deny")
            with patch.dict(os.environ, MERIDIAN_TERMINAL=self.epic), contextlib.redirect_stdout(io.StringIO()):
                streams.main(*click)
            self.assertEqual(self.guard(self.epic, "gh pr merge 40 --squash"), "deny")

    def test_cleared_terminal_environment_is_not_the_owner(self):
        # The real gate, not a mock: this test process is not the app, and everything an agent controls is forged.
        url = "https://github.com/o/r/pull/40"
        item = self.merge_message(url)
        click = ["manager-message", str(item["id"]), str(item["revision"]), "tell", "0"]
        app = str(Path(streams.__file__).resolve().parents[1] / "MacOS" / "Meridian")
        environment = {k: v for k, v in os.environ.items() if k not in ("MERIDIAN_TERMINAL", "MERIDIAN_ISSUE")}
        environment.update(_=app, __CFBundleIdentifier="local.meridian", XPC_SERVICE_NAME="application.local.meridian",
                           __CF_USER_TEXT_ENCODING=os.environ.get("__CF_USER_TEXT_ENCODING", "0x1F5:0:0"))
        out = io.StringIO()
        with patch.object(streams.manager, "review", return_value=streams.manager.NOTHING), \
                patch.object(substreams.links, "repository", return_value="o/r"), \
                patch.dict(os.environ, environment, clear=True), patch.object(sys, "argv", [app]), \
                contextlib.redirect_stdout(out):
            self.assertFalse(streams.called_by_app())
            streams.main(*click)
            # The click itself ran: the prompt reached the terminal and the card closed, just without an approval.
            self.assertEqual(json.loads(out.getvalue()), {"ok": True})
            with streams.database() as db:
                self.assertIsNone(manager_store.setting(db, "merge_approval:" + self.epic))
            self.assertEqual(self.guard(self.epic, "gh pr merge 40 --squash"), "deny")

    def test_bridge_started_under_a_forged_app_name_is_not_the_app(self):
        # A real process tree: the bridge's parent is a shell started with argv[0] set to the app's path,
        # with MERIDIAN_TERMINAL and MERIDIAN_ISSUE cleared. The kernel still reports /bin/sh as the parent.
        app = str(Path(streams.__file__).resolve().parents[1] / "MacOS" / "Meridian")
        code = ("import sys; sys.path.insert(0, %r); import streams; print(streams.called_by_app())"
                % str(Path(streams.__file__).parent))
        environment = {k: v for k, v in os.environ.items() if k not in ("MERIDIAN_TERMINAL", "MERIDIAN_ISSUE")}
        environment.update(_=app, __CFBundleIdentifier="local.meridian", MERIDIAN_HOME=str(self.root / "home"))
        # The trailing ":" keeps the shell from exec-ing Python in its place.
        shell = subprocess.run([app, "-c", '"$0" -I -c "$1"; :', sys.executable, code], executable="/bin/sh",
                               env=environment, capture_output=True, text=True, timeout=60)
        self.assertEqual((shell.returncode, shell.stdout.strip()), (0, "False"), shell.stderr)

    def test_click_whose_parent_is_the_app_approves_the_merge(self):
        # Only the kernel's answer for the parent is stood in for: the app's own executable.
        url = "https://github.com/o/r/pull/40"
        item = self.merge_message(url)
        click = ["manager-message", str(item["id"]), str(item["revision"]), "tell", "0"]
        app = str(Path(streams.__file__).resolve().parents[1] / "MacOS" / "Meridian")
        with patch.object(streams.manager, "review", return_value=streams.manager.NOTHING), \
                patch.object(substreams.links, "repository", return_value="o/r"), \
                patch.object(streams, "executable_path", return_value=app), contextlib.redirect_stdout(io.StringIO()):
            streams.main(*click)
            self.assertIsNone(self.guard(self.epic, "gh pr merge 40 --squash"))

    def test_owner_approval_expires_and_binds_repository(self):
        url = "https://github.com/o/r/pull/40"
        item = self.merge_message(url)
        with patch.object(streams.manager, "review", return_value=streams.manager.NOTHING):
            self.assertTrue(streams.manager.message_action(streams, item["id"], item["revision"], "tell", 0))
            with patch.object(substreams.links, "repository", return_value="someone/else"):
                self.assertEqual(self.guard(self.epic, "gh pr merge 40 --squash"), "deny")
            with streams.database() as db:
                stored = json.loads(manager_store.setting(db, "merge_approval:" + self.epic))
                manager_store.set_setting(db, "merge_approval:" + self.epic, json.dumps([stored[0], time.time() - 1801]))
            with patch.object(substreams.links, "repository", return_value="o/r"):
                self.assertEqual(self.guard(self.epic, "gh pr merge 40 --squash"), "deny")

    def test_owner_click_in_one_terminal_does_not_approve_another(self):
        url = "https://github.com/o/r/pull/40"
        item = self.merge_message(url)
        with streams.database() as db:
            db.execute("INSERT INTO workstream_terminals VALUES ('term-2',?,'claude','Claude 2')", (self.epic,))
            db.execute("INSERT INTO activity VALUES ('term-2','sid-term-2','Ready','',NULL)")
        with patch.object(streams.manager, "review", return_value=streams.manager.NOTHING), \
                patch.object(substreams.links, "repository", return_value="o/r"):
            self.assertTrue(streams.manager.message_action(streams, item["id"], item["revision"], "tell", 0))
            out = self.run_hook("term-2", hook_event_name="PreToolUse", tool_name="Bash",
                                tool_input=dict(command="gh pr merge 40 --squash"),
                                cwd=self.beads.get(self.epic)["metadata"]["folder"])
            self.assertEqual(out["hookSpecificOutput"]["permissionDecision"], "deny")


class RowTests(EventCase):
    def rows(self):
        with streams.bridge_lock():
            return {row["id"]: row for row in streams.streams()}

    def test_rows_mark_parent_waiting_and_queued_updates(self):
        self.live.update({self.epic, self.child})
        self.set_state(self.epic, "Review")
        self.set_state(self.child, "Working")
        rows = self.rows()
        self.assertEqual(rows[self.child]["parentStream"], self.epic)
        self.assertEqual(rows[self.epic]["parentStream"], None)
        self.assertEqual(rows[self.epic]["state"], "Working")
        self.assertEqual(rows[self.epic]["detail"], "Waiting on 1 sub-workstream")
        self.set_state(self.child, "Needs you")
        with streams.database() as db:
            substreams.queue(db, self.epic, self.child, "stopped", "Question.")
            substreams.queue(db, self.epic, self.child, "stopped", "Another.")
        rows = self.rows()
        self.assertEqual(rows[self.epic]["queuedUpdates"], 2)
        self.assertEqual(rows[self.epic]["detail"], "2 updates for the parent")

    def test_a_question_that_ended_the_turn_keeps_needs_you_and_takes_messages(self):
        self.live.add(self.child)
        key, waits = self.child, "Claude needs your permission"

        def terminal():
            return self.rows()[key]["terminals"][0]

        def asked(bridge, terminal, sid, event):
            with streams.database() as db:
                manager_store.open_ask(db, terminal, terminal, "Which host?", [], "")
            return streams.manager.Outcome(None, "Needs you", "Which host?")
        with patch.object(substreams, "hook_outcome", return_value=None), \
                patch.object(streams.manager, "review", side_effect=asked):
            self.run_hook(key, hook_event_name="Stop", last_assistant_message="Which host?")
            self.assertEqual((terminal()["state"], terminal()["detail"], terminal().get("takesPrompt")),
                             ("Needs you", "Which host?", True))
            # A subagent in the background opens a dialog. The terminal's own row hears of it only seconds later.
            run = dict(agent_id="a1", tool_name="Bash", tool_input={})
            self.assertTrue(streams.manager._tellable(streams, key, None))
            with patch.object(streams.manager, "review", return_value=streams.manager.NOTHING):
                self.run_hook(key, hook_event_name="SubagentStart", agent_id="a1")
                self.assertIsNone(streams.manager._tellable(streams, key, None))
                self.run_hook(key, hook_event_name="PermissionRequest", **run)
                self.assertEqual((terminal()["state"], terminal()["detail"]), ("Needs you", "Which host?"))
                self.assertNotIn("takesPrompt", terminal())
                self.assertIsNone(streams.manager._tellable(streams, key, None))
                self.run_hook(key, hook_event_name="PostToolUse", **run)  # Maybe of another call.
                self.assertIsNone(streams.manager._tellable(streams, key, None))
                self.run_hook(key, hook_event_name="SubagentStop", agent_id="a1")
                self.assertIs(terminal().get("takesPrompt"), True)
            # The same words from a tool's dialog are no idle prompt.
            self.run_hook(key, hook_event_name="UserPromptSubmit", prompt="Go on.")
            self.run_hook(key, hook_event_name="PreToolUse", tool_name="AskUserQuestion", tool_input={})
            self.assertEqual((terminal()["state"], terminal()["detail"]), ("Needs you", "Which host?"))
            self.assertNotIn("takesPrompt", terminal())
        with patch.object(streams.manager, "review", return_value=streams.manager.NOTHING):
            self.run_hook(key, hook_event_name="Notification", notification_type="permission_prompt", message=waits)
        self.assertEqual((terminal()["state"], terminal()["detail"]), ("Needs you", waits))
        self.assertNotIn("takesPrompt", terminal())

    def test_managed_folds_children_and_links(self):
        with streams.database() as db:
            streams.links.save(db, self.child, "pr", "o/r#12", "https://github.com/o/r/pull/12")
        managed = {row["id"]: row for row in substreams.managed(list(self.rows().values()))}
        self.assertNotIn(self.child, managed)
        self.assertEqual([s["id"] for s in managed[self.epic]["subStreams"]], [self.child])
        self.assertIn("https://github.com/o/r/pull/12", [link["url"] for link in managed[self.epic]["links"]])

    def test_overview_lists_substreams_under_parent(self):
        text = streams.manager.overview(streams, substreams.managed(list(self.rows().values())))
        self.assertNotIn("## Workstream " + self.child, text)
        self.assertIn("Sub-workstream " + self.child, text)

    def test_sweep_cannot_target_substream_terminal(self):
        _, known, _ = streams.manager._snapshot(streams)
        self.assertIn(self.epic, known)
        self.assertNotIn(self.child, known)

    def test_pull_messages_skip_substreams(self):
        url = "https://github.com/o/r/pull/12"
        with streams.database() as db:
            streams.links.save(db, self.child, "pr", "o/r#12", url)
        found = {url: dict(state="OPEN", checks=1, finished=1, failed=0, mergeable="MERGEABLE")}
        with streams.database() as db:
            manager_store.set_setting(db, "bot_paused:manager", "0")
            streams.links.save(db, self.epic, "pr", "o/r#7", "https://github.com/o/r/pull/7")
        found["https://github.com/o/r/pull/7"] = dict(found[url])
        with patch.object(streams.manager, "accept_messages") as accept:
            streams.manager.pull_messages(streams, found)
        self.assertEqual([c.args[1]["messages"][0]["stream"] for c in accept.call_args_list], [self.epic])

    def test_substream_diff_excludes_merged_sibling_code(self):
        meta = self.beads.get(self.child)["metadata"]
        sibling, _ = self.create(self.epic, title="Sibling")
        sibling_root = Path(self.beads.get(sibling)["metadata"]["worktreeRoot"])
        (sibling_root / "sibling.txt").write_text("sibling\n")
        git(sibling_root, "add", "sibling.txt")
        git(sibling_root, "commit", "-qm", "sibling")
        git(sibling_root, "push", "-q", "origin", f"HEAD:{meta['epicBranch']}")
        root = Path(meta["worktreeRoot"])
        (root / "mine.txt").write_text("mine\n")
        git(root, "add", "mine.txt")
        git(root, "commit", "-qm", "mine")
        git(root, "fetch", "-q", "origin", f"{meta['epicBranch']}:refs/remotes/origin/{meta['epicBranch']}")
        git(root, "merge", "-q", "--no-edit", "refs/remotes/origin/" + meta["epicBranch"])
        _, diff = streams.workstream_review.snapshot(meta, [])
        self.assertIn("mine.txt", diff)
        self.assertNotIn("sibling.txt", diff)


class ReviewFixTests(PullCase):
    def test_merge_poll_and_close_force_past_open_tasks(self):
        self.task(self.child)
        self.open_pull()
        self.pass_review()
        substreams.merge(streams, self.epic, self.child)
        self.assertEqual(self.beads.get(self.child)["status"], "closed")
        second, _ = self.create(self.epic)
        self.task(second)
        meta = self.beads.get(second)["metadata"]
        state = self.gh()
        state["pulls"].append(dict(number=30, url="https://github.com/o/r/pull/30", state="MERGED", baseRefName=self.epic_branch,
                                   headRefName=meta["worktreeBranch"], headRefOid=""))
        self.state.write_text(json.dumps(state))
        self.poll()
        self.assertEqual(self.beads.get(second)["status"], "closed")
        third, _ = self.create(self.epic)
        self.task(third)
        substreams.close(streams, self.epic, third, "Not needed.")
        self.assertEqual(self.beads.get(third)["status"], "closed")

    def test_poll_continues_after_one_sub_fails(self):
        second, _ = self.create(self.epic)
        meta = self.beads.get(second)["metadata"]
        state = self.gh()
        state["pulls"] = [dict(number=31, url="https://github.com/o/r/pull/31", state="OPEN", baseRefName=self.epic_branch,
                               headRefName=meta["worktreeBranch"], headRefOid="")]
        self.state.write_text(json.dumps(state))
        real = substreams.branch_pull

        def flaky(folder, branch, state="all"):
            if branch == self.child_meta["worktreeBranch"]:
                raise KeyError("unexpected gh output")
            return real(folder, branch, state)
        with patch.object(substreams, "branch_pull", side_effect=flaky):
            self.poll()
        self.assertIn("pr-opened", self.kinds())

    def test_guard_covers_subagents_mcp_and_other_gh_forms(self):
        with patch.object(streams.manager, "review", return_value=streams.manager.NOTHING):
            folder = self.beads.get(self.epic)["metadata"]["folder"]
            out = self.run_hook(self.epic, hook_event_name="PreToolUse", tool_name="Bash", agent_id="a1",
                                tool_input=dict(command="gh pr merge 12 --squash"), cwd=folder)
            self.assertEqual(out["hookSpecificOutput"]["permissionDecision"], "deny")
            out = self.run_hook(self.child, hook_event_name="PreToolUse", tool_name="mcp__github__merge_pull_request",
                                tool_input=dict(owner="o", repo="r", pullNumber=12))
            self.assertEqual(out["hookSpecificOutput"]["permissionDecision"], "deny")
            self.assertEqual(self.guard(self.epic, "gh -R o/r pr merge 12"), "deny")
            self.assertEqual(self.guard(self.epic, "gh api -X PUT repos/o/r/pulls/12/merge"), "deny")

    def test_guard_allows_ordinary_commands_mentioning_main(self):
        branch = self.child_meta["worktreeBranch"]
        with patch.object(streams.manager, "review", return_value=streams.manager.NOTHING):
            for command in (f'git add -A && git commit -m "Fix main window layout" && git push origin {branch}',
                            'git commit -am "Run on the main actor" && git push',
                            f"git fetch origin main && git merge origin/{self.epic_branch} && git push origin {branch}",
                            f'git push -u origin {branch} && gh pr create --base {self.epic_branch} --title "Tidy main menu"',
                            'grep -rn "gh pr merge" Sources/', 'git commit -m "Explain gh pr merge"', "gh pr merge --help"):
                self.assertIsNone(self.guard(self.child, command), command)
            self.assertEqual(self.guard(self.child, f"git commit -m x && git push origin {branch}:main"), "deny")
            self.assertEqual(self.guard(self.child, "git -C . push --force origin +main"), "deny")

    def test_merge_checks_all_checks_not_only_required(self):
        self.open_pull()
        self.pass_review()
        state = self.gh()
        state["checks"] = {"12": ["pass", "pending"]}
        self.state.write_text(json.dumps(state))
        with self.assertRaisesRegex(ValueError, "CI on PR #12 is not green yet"):
            substreams.merge(streams, self.epic, self.child)

    def test_merge_allows_untracked_handoff_files(self):
        (Path(self.child_meta["worktreeRoot"]) / "screenshot.png").write_bytes(b"png")
        self.open_pull()
        self.pass_review(attachments=["screenshot.png"])
        substreams.merge(streams, self.epic, self.child)
        self.assertEqual(self.beads.get(self.child)["status"], "closed")

    def test_merge_names_unpushed_commits(self):
        self.open_pull()
        self.pass_review()
        self.set_pull(12, headRefOid="0" * 40)
        with self.assertRaisesRegex(ValueError, "Push the sub-workstream's commits"):
            substreams.merge(streams, self.epic, self.child)

    def test_parent_stop_ignores_finished_reviewer_terminals(self):
        self.set_state(self.child, "Review")
        with streams.database() as db:
            db.execute("INSERT INTO workstream_terminals VALUES (?,?,?,?)", ("review-x", self.child, "claude", "Fable reviewer"))
            db.execute("INSERT INTO activity VALUES ('review-x',NULL,'Working','Fable reviewer is reviewing.',NULL)")
            db.execute("INSERT INTO closed_terminals VALUES ('review-x')")
        with patch.object(streams.manager, "review", return_value=streams.manager.NOTHING) as review:
            self.run_hook(self.epic, hook_event_name="Stop", last_assistant_message="Waiting.")
        review.assert_called_once()
        self.set_state(self.child, "Working")  # Not live: its agent is gone.
        with patch.object(streams.manager, "review", return_value=streams.manager.NOTHING) as review:
            self.run_hook(self.epic, hook_event_name="Stop", last_assistant_message="Waiting.")
        review.assert_called_once()

    def test_parent_stop_flush_only_in_creating_terminal(self):
        with streams.database() as db:
            db.execute("INSERT INTO workstream_terminals VALUES ('term-2',?,'claude','Claude 2')", (self.epic,))
            db.execute("INSERT INTO activity VALUES ('term-2','sid-term-2','Working','',NULL)")
        streams.capture_handoff(self.child, "sid", "Done with the rows.")
        with patch.object(streams.manager, "review", return_value=streams.manager.NOTHING):
            self.assertIsNone(self.run_hook("term-2", hook_event_name="Stop", last_assistant_message="Other work."))
            out = self.run_hook(self.epic, hook_event_name="Stop", last_assistant_message="Waiting.")
        self.assertEqual(out["decision"], "block")

    def test_owner_turn_has_no_time_limit(self):
        with streams.database() as db:
            manager_store.note_tell(db, self.child, "Brief.", now=time.time() - 7200)
            manager_store.note_user_prompt(db, self.child, "Use the folder icon.", now=time.time() - 3600)
        streams.capture_handoff(self.child, "sid", "Which shade of blue?")
        self.assertEqual([k for k, _, _ in self.events()], ["owner"])

    def test_send_and_tick_skip_focused_sub(self):
        with streams.database() as db:
            manager_store.set_setting(db, "focus", self.child)
        self.assertEqual(substreams.send(streams, self.epic, self.child, "Use the folder icon."), "queued")
        substreams.tick(streams)
        self.assertEqual(self.told, [])
        with streams.database() as db:
            manager_store.set_setting(db, "focus", "")
        substreams.tick(streams)
        self.assertEqual(self.told, [(self.child, "Use the folder icon.")])

    def test_sub_urls_never_reach_parent_merge_button_or_events(self):
        url = "https://github.com/o/r/pull/12"
        with streams.database() as db:
            manager_store.set_setting(db, "bot_paused:manager", "0")
            streams.links.save(db, self.child, "pr", "o/r#12", url)
            streams.links.save(db, self.epic, "pr", "o/r#12", url)
        with patch.object(streams.manager, "accept_messages") as accept:
            streams.manager.pull_messages(streams, {url: dict(state="OPEN", checks=1, finished=1, failed=0, mergeable="MERGEABLE")})
        accept.assert_not_called()
        streams.capture_handoff(self.child, "sid", f"Opened {url} for review.")
        self.assertEqual(self.events()[0][1], "Opened PR #12 for review.")

    def test_manager_state_signatures_use_folded_rows(self):
        with streams.bridge_lock():
            folded = substreams.managed(streams.streams())
        with streams.database() as db:
            manager_store.set_setting(db, "briefing_signature", streams.manager.overall_signature(folded))
        self.assertFalse(streams.manager.state(streams)["briefingStale"])

    def test_create_does_network_outside_bridge_lock(self):
        held = []
        real_lock, real_git = streams.bridge_lock, substreams.git

        @contextlib.contextmanager
        def lock():
            held.append(True)
            try:
                with real_lock():
                    yield
            finally:
                held.pop()

        def checked(folder, *args, **kwargs):
            if args[0] in ("fetch", "push"):
                self.assertFalse(held, "git " + args[0] + " ran under bridge.lock")
            return real_git(folder, *args, **kwargs)
        real_create = streams.create_stream

        def create_stream(*args, **kwargs):
            self.assertTrue(held, "the workstream was created without bridge.lock")
            return real_create(*args, **kwargs)
        with patch.object(streams, "bridge_lock", side_effect=lock), patch.object(substreams, "git", side_effect=checked), \
                patch.object(streams, "create_stream", side_effect=create_stream):
            self.create(self.epic)

    def test_substream_command_prints_parent_duties(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), patch.dict(os.environ, MERIDIAN_TERMINAL=self.epic):
            streams.main("substream", self.epic, "Icons", "Pick icons.")
        self.assertIn(substreams.command(streams, "substream-merge", self.epic), out.getvalue())

    def test_prompt_context_runs_no_bd_after_session_start(self):
        substreams.guide(streams, self.epic, True)
        with patch.object(streams, "bd", side_effect=AssertionError("bd ran on a prompt")):
            text = substreams.guide(streams, self.epic, False)
        self.assertIn(substreams.command(streams, "substream-merge", self.epic), text)
        self.assertIn(substreams.command(streams, "substream", self.epic), text)


    def test_slow_launch_brief_is_not_the_owners_prompt(self):
        key, _ = self.create(self.epic)
        with streams.database() as db:
            brief = substreams.initial_prompt(db, key)
            db.execute("DELETE FROM manager_terminals WHERE terminal=?", (key,))
            manager_store.note_tell(db, key, brief, now=time.time() - 200)
            manager_store.note_user_prompt(db, key, brief)
        streams.capture_handoff(key, "sid", "Started on the part.")
        self.assertEqual([k for k, _, _ in self.events() if k in ("owner", "stopped")][-1:], ["stopped"])

    def test_ordinary_stream_prompt_context_runs_no_bd(self):
        plain = streams.create_stream("Ordinary", str(self.checkout), "", "claude")
        first = substreams.guide(streams, plain, True)
        with patch.object(streams, "bd", side_effect=AssertionError("bd ran on a prompt")):
            self.assertEqual(substreams.guide(streams, plain, False), first)

    def test_parent_owner_turn_still_waits_on_working_children(self):
        self.live.add(self.child)
        with streams.database() as db:
            manager_store.note_user_prompt(db, self.epic, "Split this.")
        with patch.object(streams.manager, "review", return_value=streams.manager.NOTHING) as review:
            self.run_hook(self.epic, hook_event_name="Stop", last_assistant_message="Started two parts.")
        review.assert_not_called()



class ReviewFourTests(PullCase):
    def test_reopened_merged_sub_stays_open(self):
        self.open_pull()
        self.set_pull(12, state="MERGED")
        self.poll()
        self.assertEqual(self.beads.get(self.child)["status"], "closed")
        self.beads.get(self.child)["status"] = "open"  # The owner reopens it from the inspector.
        self.poll()
        self.assertEqual(self.beads.get(self.child)["status"], "open")

    def test_failed_close_after_merge_is_retried(self):
        self.open_pull()
        self.pass_review()
        failures = []

        def flaky(*args):
            if args[0] == "close" and not failures:
                failures.append(args)
                raise ValueError("bd is busy")
            return streams_bd(*args)
        streams_bd = streams.bd
        with patch.object(streams, "bd", side_effect=flaky):
            result = substreams.merge(streams, self.epic, self.child)
        self.assertTrue(result.startswith("Merged."), result)
        self.assertIn("bd is busy", result)
        self.assertEqual(self.beads.get(self.child)["status"], "open")
        self.poll()
        self.assertEqual(self.beads.get(self.child)["status"], "closed")

    def test_merged_wrong_base_is_not_an_epic_merge(self):
        self.open_pull(base="main")
        self.set_pull(12, state="MERGED")
        self.poll()
        self.assertNotIn("merged", self.kinds())
        kind, text, _ = self.events()[-1]
        self.assertEqual(kind, "wrong-base-merged")
        self.assertIn("main", text)
        self.assertEqual(self.beads.get(self.child)["status"], "open")

    def test_sub_pull_request_must_target_epic(self):
        with patch.object(streams.manager, "review", return_value=streams.manager.NOTHING):
            self.assertEqual(self.guard(self.child, 'gh pr create --base main --title "Rows"'), "deny")
            self.assertEqual(self.guard(self.child, 'gh pr create --title "Rows"'), "deny")
            self.assertEqual(self.guard(self.child, "gh pr edit 12 --base main"), "deny")
            self.assertIsNone(self.guard(self.child, f'gh pr create --base {self.epic_branch} --title "Rows"'))
            self.assertIsNone(self.guard(self.child, f"gh pr edit 12 -B {self.epic_branch}"))

    def test_merge_pins_the_reviewed_head(self):
        self.open_pull()
        self.pass_review()
        state = self.gh()
        state["race"] = "f" * 40
        self.state.write_text(json.dumps(state))
        with self.assertRaisesRegex(ValueError, "modified"):
            substreams.merge(streams, self.epic, self.child)
        self.assertEqual(self.beads.get(self.child)["status"], "open")
        self.assertEqual(self.gh()["pulls"][0]["state"], "OPEN")

    def test_merge_needs_reported_checks_where_ci_exists(self):
        root = Path(self.child_meta["worktreeRoot"])
        (root / ".github/workflows").mkdir(parents=True)
        (root / ".github/workflows/ci.yml").write_text("on: push\n")
        git(root, "add", ".github")
        git(root, "commit", "-qm", "ci")
        self.open_pull()
        self.pass_review()
        state = self.gh()
        state["no_checks"] = ["12"]
        self.state.write_text(json.dumps(state))
        with self.assertRaisesRegex(ValueError, "CI on PR #12 has not reported yet"):
            substreams.merge(streams, self.epic, self.child)

    def only_workflow(self, text):
        """The sub-workstream's pull request, reviewed and without checks, in a repository with this one workflow."""
        root = Path(self.child_meta["worktreeRoot"])
        (root / ".github/workflows").mkdir(parents=True)
        (root / ".github/workflows/pages.yml").write_text(text)
        git(root, "add", ".github")
        git(root, "commit", "-qm", "workflow")
        self.open_pull()
        self.pass_review()
        self.state.write_text(json.dumps(dict(self.gh(), no_checks=["12"])))

    def test_merge_does_not_wait_for_a_workflow_that_never_runs_on_it(self):
        self.only_workflow("on:\n  push:\n    branches: [main]\n    paths:\n      - 'site/**'\n  workflow_dispatch:\n\njobs:\n")
        self.poll()
        self.assertEqual(self.kinds().count("ready"), 1)
        self.assertTrue(substreams.merge(streams, self.epic, self.child).startswith("Merged."))

    def test_which_workflows_may_check_a_pull_request(self):
        never = ["on: workflow_dispatch", "on: [schedule, workflow_dispatch]  # by hand", "'on':\n  - workflow_call\n",
                 "on:\n  schedule:\n    - cron: '0 0 * * *'\njobs:\n  pull_request:\n",
                 "on:\n  push:\n    tags: ['v*']\n  release:\n    types: [published]\n",
                 "on:\n  push:\n    branches:\n    - main  # the site\n    - \"release\"\n"]
        may = ["", "name: no trigger", "on: push", "on: [push, pull_request]", "on: [push,\n  pull_request]", "on: {push: {branches: [main]}}",
               "on:\n  pull_request:\n    branches: [main]\n", "on:\n  - push\n", "on:\n  push:\n", "on:\n  push:\n    paths: ['a']\n",
               "on:\n  push: {branches: [main]}\n", "on:\n  push:\n    branches: ['**']\n", "on:\n  push:\n    branches: [main, meridian/x]\n",
               "on:\n  push:\n    branches: [main,\n      meridian/x]\n", "on:\n  push:\n    branches: *shared\n",
               "on:\n  push:\n    branches-ignore: [main]\n    tags: [v1]\n", "on:\n  push:\n    tags: [v1]\n    branches:\n",
               "on:\n  workflow_dispatch:\n  merge_group:\n", "on:\n  workflow_dispatch:\non:\n  push:\n", "on:\n  <<: *shared\n",
               "on:\n  push:\n    'branches': ['**']\n    tags: [v1]\n"]
        for expected, texts in ((False, never), (True, may)):
            for text in texts:
                with self.subTest(text):
                    self.assertIs(substreams.may_check(text, "meridian/x"), expected)

    def test_only_checks_that_passed_or_were_skipped_are_green(self):
        def green(**answer):
            self.state.write_text(json.dumps(answer))
            return substreams.checks_green(self.child_meta["worktreeRoot"], "12", "b")
        for buckets, wanted in ((["pass"], True), (["pass", "skipping"], True), (["pass", "cancel"], False),
                                (["cancel"], False), (["pass", "fail"], False), (["pass", "pending"], False),
                                (["pass", "new in gh"], False), (["pass", None], False), ([], False)):
            with self.subTest(buckets=buckets):
                self.assertIs(green(checks={"12": buckets}), wanted)
        for text in ("Not JSON", "null", "{}", '{"bucket": "pass"}', '["pass"]', '[{"name": "test"}]'):
            with self.subTest(text=text):
                self.assertIs(green(unreadable=text), False)

    def test_a_cancelled_check_holds_the_merge_and_leaves_the_notice_for_later(self):
        self.open_pull()
        self.pass_review()
        checks = lambda *buckets: self.state.write_text(json.dumps(dict(self.gh(), checks={"12": buckets})))
        checks("pass", "cancel")
        self.poll()
        self.assertNotIn("ready", self.kinds())
        with self.assertRaisesRegex(ValueError, "is not green yet"):
            substreams.merge(streams, self.epic, self.child)
        self.assertFalse(any(call[:2] == ["pr", "merge"] for call in self.gh()["calls"]))
        checks("pass", "pass")
        self.poll()
        self.poll()
        self.assertEqual(self.kinds().count("ready"), 1)

    def test_ready_notice_once_reviewed_pr_turns_green(self):
        self.open_pull()
        self.pass_review()
        state = self.gh()
        state["checks"] = {"12": ["pass", "pending"]}
        self.state.write_text(json.dumps(state))
        self.poll()
        self.assertNotIn("ready", self.kinds())
        state = self.gh()
        state["checks"] = {}
        self.state.write_text(json.dumps(state))
        self.poll()
        self.poll()
        self.assertEqual(self.kinds().count("ready"), 1)
        self.assertIn("substream-merge", self.events()[-1][1])

    def test_merge_blocks_untracked_source_files(self):
        root = Path(self.child_meta["worktreeRoot"])
        (root / "screenshot.png").write_bytes(b"png")
        (root / "helper.py").write_text("x = 1\n")
        self.open_pull()
        self.pass_review(attachments=["screenshot.png"])
        with self.assertRaisesRegex(ValueError, "helper.py"):
            substreams.merge(streams, self.epic, self.child)

    def test_merge_success_survives_epic_pr_failure_and_retries(self):
        self.open_pull()
        self.pass_review()
        with patch.object(substreams, "ensure_epic_pr", side_effect=ValueError("gh is down")):
            result = substreams.merge(streams, self.epic, self.child)
        self.assertTrue(result.startswith("Merged."), result)
        self.assertIn("gh is down", result)
        self.assertEqual(self.beads.get(self.child)["status"], "closed")
        with patch.object(substreams, "ensure_epic_pr", return_value="https://github.com/o/r/pull/9") as retry:
            self.poll()
            self.poll()
        retry.assert_called_once_with(streams, self.epic)

    def test_epic_pr_not_adopted_with_wrong_base(self):
        state = self.gh()
        state["pulls"] = [dict(number=7, url="https://github.com/o/r/pull/7", state="OPEN", baseRefName="release",
                               headRefName=self.epic_branch, headRefOid="", isDraft=False)]
        self.state.write_text(json.dumps(state))
        with self.assertRaisesRegex(ValueError, "release"):
            substreams.ensure_epic_pr(streams, self.epic)

    def test_updates_reach_each_subs_creating_terminal(self):
        with streams.database() as db:
            db.execute("INSERT INTO workstream_terminals VALUES ('term-2',?,'claude','Claude 2')", (self.epic,))
            db.execute("INSERT INTO activity VALUES ('term-2','sid-term-2','Working','',NULL)")
        second, _ = self.create(self.epic, title="Icons", terminal="term-2")
        streams.capture_handoff(self.child, "sid", "Which rows first?")
        streams.capture_handoff(second, "sid", "Which icon set?")
        substreams.deliver(streams, self.epic)
        told = dict((t, text) for t, text in self.told)
        self.assertIn("Which rows first?", told[self.epic])
        self.assertNotIn("Which icon set?", told[self.epic])
        self.assertIn("Which icon set?", told["term-2"])
        self.told.clear()
        with streams.database() as db:
            db.execute("INSERT INTO closed_terminals VALUES ('term-2')")
        streams.capture_handoff(second, "sid", "Still need the icon set.")
        substreams.deliver(streams, self.epic)
        self.assertEqual([t for t, _ in self.told], [self.epic])  # Falls back when its terminal closed.

    def test_focused_terminal_holds_only_its_own_subs_updates(self):
        with streams.database() as db:
            db.execute("INSERT INTO workstream_terminals VALUES ('term-2',?,'claude','Claude 2')", (self.epic,))
            db.execute("INSERT INTO activity VALUES ('term-2','sid-term-2','Working','',NULL)")
            manager_store.set_setting(db, "focus", "term-2")
        second, _ = self.create(self.epic, title="Icons", terminal="term-2")
        streams.capture_handoff(self.child, "sid", "Which rows first?")
        streams.capture_handoff(second, "sid", "Which icon set?")
        substreams.tick(streams)
        self.assertEqual([t for t, _ in self.told], [self.epic])
        self.assertEqual([k for k, _, d in self.events() if d is None], ["stopped"])
        with streams.database() as db:
            manager_store.set_setting(db, "focus", "")
        substreams.tick(streams)
        self.assertEqual([t for t, _ in self.told], [self.epic, "term-2"])

    def test_review_and_pull_events_follow_the_same_route(self):
        with streams.database() as db:
            db.execute("INSERT INTO workstream_terminals VALUES ('term-2',?,'claude','Claude 2')", (self.epic,))
            db.execute("INSERT INTO activity VALUES ('term-2','sid-term-2','Working','',NULL)")
        second, _ = self.create(self.epic, title="Icons", terminal="term-2")
        with streams.database() as db:
            substreams.queue(db, self.epic, second, "review", substreams.VERDICTS["Passed"])
            substreams.queue(db, self.epic, self.child, "pr-opened", "Opened PR #12.")
        substreams.deliver(streams, self.epic)
        told = dict(self.told)
        self.assertIn("Review passed", told["term-2"])
        self.assertIn("Opened PR #12.", told[self.epic])

    def test_stop_flush_takes_only_its_own_subs_updates(self):
        with streams.database() as db:
            db.execute("INSERT INTO workstream_terminals VALUES ('term-2',?,'claude','Claude 2')", (self.epic,))
            db.execute("INSERT INTO activity VALUES ('term-2','sid-term-2','Working','',NULL)")
        second, _ = self.create(self.epic, title="Icons", terminal="term-2")
        streams.capture_handoff(self.child, "sid", "Which rows first?")
        streams.capture_handoff(second, "sid", "Which icon set?")
        with patch.object(streams.manager, "review", return_value=streams.manager.NOTHING):
            out = self.run_hook("term-2", hook_event_name="Stop", last_assistant_message="Other work.")
        self.assertIn("Which icon set?", out["reason"])
        self.assertNotIn("Which rows first?", out["reason"])
        self.assertEqual([k for k, _, d in self.events() if d is None], ["stopped"])

    def test_sub_stop_hook_queues_event_but_reviewers_do_not(self):
        with patch.object(streams.manager, "review", return_value=streams.manager.NOTHING):
            self.run_hook(self.child, hook_event_name="Stop", last_assistant_message="Should rows use the folder icon?")
        self.assertEqual(self.events()[-1][:2], ("stopped", "Should rows use the folder icon?"))
        with streams.database() as db:
            db.execute("INSERT INTO workstream_terminals VALUES ('review-x',?,'claude','Fable reviewer')", (self.child,))
        before = len(self.events())
        substreams.turn_ended(streams, "review-x", "VERDICT: pass")
        self.assertEqual(len(self.events()), before)

    def test_guard_parses_quotes_subshells_and_wrappers(self):
        with patch.object(streams.manager, "review", return_value=streams.manager.NOTHING):
            self.assertIsNone(self.guard(self.child, 'git commit -m "x; gh pr merge 1"'))
            for command in ("(gh pr merge 12)", "env GH_HOST=github.com gh pr merge 12", 'bash -c "gh pr merge 12"',
                            "cd x && sh -c 'git push origin HEAD:main'"):
                self.assertEqual(self.guard(self.child, command), "deny", command)

    def test_failed_poll_is_traced(self):
        self.open_pull()
        with patch.object(substreams, "branch_pull", side_effect=KeyError("odd gh output")), \
                patch.object(streams.trace, "record") as record:
            self.poll()
        self.assertTrue(any("sub-workstream poll failed" in str(c) for c in record.call_args_list))


if __name__ == "__main__":
    unittest.main()
