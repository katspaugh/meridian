"""Automatic reviews use an immutable handoff and independent per-provider terminals."""
import contextlib
import io
import json
import os
from pathlib import Path
import subprocess
import time
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import core_binary
import test_workstream_terminals as fixture
import workstream_review as review

bridge = fixture.streams


def setUpModule():
    core_binary.build()


class ReviewerTests(unittest.TestCase):
    def setUp(self):
        # Reuse the bridge fixture with a disposable DB, workstream and terminal registry.
        self.env = fixture.WorkstreamTerminalsTests()
        self.env.setUp()
        self.addCleanup(self.env.doCleanups)
        self.owner = self.env.register(state="Review")
        self.stream = self.env.parent["id"]
        self.folder = self.env.folder
        self.git("init", "-q")
        (self.folder / "src").write_text("before\n")
        self.git("add", "src")
        self.git("-c", "user.email=t@example.invalid", "-c", "user.name=Test", "commit", "-qm", "base")
        self.env.parent["metadata"].update(worktreeRoot=str(self.folder), worktreeBase=self.git("rev-parse","HEAD"))
        self.env.live.add(self.owner)
        (self.folder / "src").write_text("after\n")
        self.packet = dict(request="Update src.", evidence="Verified the output.")
        self.started = []
        self.hosts = []
        def start(args, **kwargs):
            key = args[-1]
            self.env.live.add(key)
            self.started.append(key)
            self.hosts.append(args[:2])
        launcher = patch.object(bridge, "run", side_effect=start)
        launcher.start()
        self.addCleanup(launcher.stop)
        # Reviews start only installed reviewers; keep tests independent of this Mac's CLIs.
        self.agents = {"claude", "codex"}
        real = review.shutil.which
        which = patch.object(review.shutil, "which", side_effect=lambda tool, *args, **kwargs:
                             f"/usr/local/bin/{tool}" if tool in ("claude", "codex") and tool in self.agents
                             else None if tool in ("claude", "codex") else real(tool, *args, **kwargs))
        which.start()
        self.addCleanup(which.stop)
        # Implementer lookups read Codex sessions; keep them away from the real ~/.codex.
        codex_home = patch.dict(review.os.environ, CODEX_HOME=str(self.env.root / "codex"))
        codex_home.start()
        self.addCleanup(codex_home.stop)

    def git(self, *args):
        return subprocess.check_output(["git","-C", str(self.folder), *args], text=True).strip()

    def queue(self):
        return review.handoff(bridge, self.owner, self.packet)

    def merged(self):
        """The stream's pull request merged, so its next handoff may start a round."""
        with bridge.database() as db:
            bridge.manager_store.set_setting(db, "github_login", "me")
            db.execute("INSERT INTO pr_merges VALUES (?,?,?,?)",
                       (self.stream, "https://github.com/o/r/pull/%f" % time.time(), "me", time.time()))

    def history(self):
        with bridge.database() as db:
            return review.history(db, self.stream)

    def unpause(self):
        with bridge.database() as db:
            bridge.manager_store.set_setting(db, "bot_paused:reviewer", "0")

    def complete_pair(self, code="CHANGES REQUESTED\nsrc:1 breaks the request."):
        def answer(provider, model, packet, rules):
            return ("PASS\nVerified." if provider == "claude" else code), model
        with patch.object(review, "run_model", side_effect=answer), patch.object(review, "latest_codex", return_value="gpt-test"):
            for key in self.started:
                with contextlib.redirect_stdout(io.StringIO()):
                    review.worker(bridge, key)
                self.env.live.remove(key)

    def changes(self):
        return review.current_changes(bridge, self.stream)

    def test_capture_after_switching_to_pr_branch_excludes_large_upstream_change(self):
        meta = self.env.parent['metadata']
        self.git('branch', 'meridian/original')
        self.git('checkout', '-qb', 'pr-head')
        (self.folder / 'upstream').write_text('upstream change\n' * 150_000)
        self.git('add', 'upstream')
        self.git('-c', 'user.email=t@example.invalid', '-c', 'user.name=Test', 'commit', '-qm', 'upstream')
        self.git('update-ref', 'refs/remotes/origin/trunk', 'HEAD')
        self.git('symbolic-ref', 'refs/remotes/origin/HEAD', 'refs/remotes/origin/trunk')
        self.assertGreater(len(self.git('diff', meta['worktreeBase'])), review.LIMIT)
        # Older worktrees have only a branch creation reflog.
        del meta['worktreeBase']
        meta['worktreeBranch'] = 'meridian/original'
        self.queue()
        diff = Path(self.history()[0]['diff']).read_text()
        self.assertIn('+after', diff)
        self.assertNotIn('upstream', diff)

    def test_capture_after_direct_push_includes_the_committed_implementation(self):
        meta = self.env.parent["metadata"]
        meta.update(worktreeBaseRef="origin/main", worktreeBranch=self.git("branch", "--show-current"))
        self.git("-c", "user.email=t@example.invalid", "-c", "user.name=Test", "commit", "-qam", "implementation")
        self.git("update-ref", "refs/remotes/origin/main", "HEAD")
        self.queue()
        diff = Path(self.history()[0]["diff"]).read_text()
        self.assertIn("+after", diff)
        self.assertIn("-before", diff)

    def test_fast_forward_and_subsequent_push_exclude_the_intervening_upstream_change(self):
        meta = self.env.parent["metadata"]
        branch = self.git("branch", "--show-current")
        meta.update(worktreeBaseRef="origin/main", worktreeBranch=branch)
        remote = self.env.root / "remote.git"
        self.git("init", "--bare", "-q", str(remote))
        self.git("remote", "add", "origin", str(remote))
        self.git("push", "-q", "origin", "HEAD:main")
        self.git("checkout", "-qb", "someone-else")
        (self.folder / "foreign").write_text("upstream only\n")
        self.git("add", "foreign")
        identity = ("-c", "user.email=t@example.invalid", "-c", "user.name=Test")
        self.git(*identity, "commit", "-qm", "other work")
        self.git("push", "-q", "origin", "HEAD:main")
        self.git("checkout", "-q", branch)
        self.git("merge", "--ff-only", "-q", "origin/main")
        for pushed in (False, True):
            if pushed:
                self.git(*identity, "commit", "-qam", "implementation")
                self.git("push", "-q", "origin", "HEAD:main")
            with self.subTest(pushed=pushed):
                _, diff = review.snapshot(meta, [])
                self.assertIn("+after", diff)
                self.assertNotIn("foreign", diff)

    def test_worktree_created_on_pr_head_keeps_its_newer_base(self):
        meta = self.env.parent['metadata']
        meta['worktreeBaseRef'] = 'origin/trunk'
        self.git('update-ref', 'refs/remotes/origin/trunk', 'HEAD')
        self.git('-c', 'user.email=t@example.invalid', '-c', 'user.name=Test', 'commit', '-qam', 'PR work')
        meta['worktreeBase'] = self.git('rev-parse', 'HEAD')
        self.assertEqual(review.start_revision(meta, self.folder), meta['worktreeBase'])

        # When upstream subsequently advances and is merged into that PR, its fork point wins.
        self.git('checkout', '-qb', 'trunk', 'refs/remotes/origin/trunk')
        (self.folder / 'upstream').write_text('unrelated\n')
        self.git('add', 'upstream')
        identity = ('-c', 'user.email=t@example.invalid', '-c', 'user.name=Test')
        self.git(*identity, 'commit', '-qm', 'upstream')
        upstream = self.git('rev-parse', 'HEAD')
        self.git('update-ref', 'refs/remotes/origin/trunk', upstream)
        self.git('checkout', '-qb', 'pr-head', meta['worktreeBase'])
        self.git(*identity, 'merge', '-qm', 'merge upstream', 'trunk')
        self.assertEqual(review.start_revision(meta, self.folder), upstream)

    def test_current_changes_write_a_diff_file_without_filemerge(self):
        (self.folder / "extra").write_text("included\n")
        index = self.git("diff", "--cached")
        with patch.object(review, "filemerge", return_value=None):
            path = Path(self.changes()["file"])
            text = path.read_text()
            self.assertIn("+after", text)
            self.assertIn("+included", text)
            self.assertFalse(path.is_relative_to(self.folder))
            self.assertEqual(self.git("diff", "--cached"), index)
            self.assertEqual(self.history(), [])
            (self.folder / "extra").write_text("revised\n")
            second = Path(self.changes()["file"])
            # Within the same second, too, so an app showing the first never passes for current.
            self.assertNotEqual(second, path)
            self.assertFalse(path.exists())
            self.assertIn("+revised", second.read_text())
            # Each request replaces the stream's earlier output.
            self.assertEqual(list((bridge.ROOT / "diffs" / self.stream).rglob("*.diff")), [second])
            (self.folder / "extra").unlink()
            (self.folder / "src").write_text("before\n")
            with self.assertRaisesRegex(ValueError, "no changes"):
                self.changes()
            self.assertFalse((bridge.ROOT / "diffs" / self.stream).exists())
        del self.env.parent["metadata"]["worktreeRoot"]
        with self.assertRaisesRegex(ValueError, "no worktree"):
            self.changes()

    def test_current_changes_open_filemerge_on_both_versions(self):
        calls = self.folder.parent / "opendiff-calls"
        opendiff = self.folder.parent / "opendiff"
        opendiff.write_text(f"#!/bin/sh\nprintf '%s\\n' \"$@\" >> '{calls}'\n")
        opendiff.chmod(0o755)
        (self.folder / "extra").write_text("included\n")
        index = self.git("diff", "--cached")

        def compared():
            for _ in range(100):
                if calls.exists() and len(calls.read_text().splitlines()) >= 2:
                    return [Path(line) for line in calls.read_text().splitlines()[-2:]]
                time.sleep(0.05)
            self.fail("opendiff was not started")

        with patch.object(review, "filemerge", return_value=opendiff):
            self.assertEqual(self.changes(), {"tool": "FileMerge"})
            started, now = compared()
            self.assertEqual((started / "src").read_text(), "before\n")
            self.assertEqual((now / "src").read_text(), "after\n")
            self.assertFalse((started / "extra").exists())
            self.assertEqual((now / "extra").read_text(), "included\n")
            self.assertEqual(self.git("diff", "--cached"), index)
            calls.unlink()
            (self.folder / "src").unlink()
            self.changes()
            started, now = compared()
            self.assertEqual((started / "src").read_text(), "before\n")
            self.assertFalse((now / "src").exists())
            self.assertEqual(len(list((bridge.ROOT / "diffs" / self.stream).iterdir())), 1)
            (self.folder / "src").write_text("before\n")
            (self.folder / "extra").unlink()
            with self.assertRaisesRegex(ValueError, "no changes"):
                self.changes()
            self.assertFalse((bridge.ROOT / "diffs" / self.stream).exists())

    def test_a_failed_filemerge_launch_is_reported(self):
        opendiff = self.folder.parent / "opendiff"
        opendiff.write_text("#!/bin/sh\necho 'You have not agreed to the Xcode license.' >&2\nexit 69\n")
        opendiff.chmod(0o755)
        with patch.object(review, "filemerge", return_value=opendiff):
            with self.assertRaisesRegex(ValueError, "FileMerge could not open the changes. You have not agreed"):
                self.changes()
        self.assertFalse((bridge.ROOT / "diffs" / self.stream).exists())
        opendiff.write_text("#!/bin/sh\nexit 0\n")
        with patch.object(review, "filemerge", return_value=opendiff):
            self.assertEqual(self.changes(), {"tool": "FileMerge"})

    def test_filemerge_is_found_in_xcode_unless_other_tools_are_chosen(self):
        xcode = self.folder.parent / "Xcode.app/Contents"
        (xcode / "Applications/FileMerge.app").mkdir(parents=True)
        (xcode / "Developer/usr/bin").mkdir(parents=True)
        (xcode / "Developer/usr/bin/opendiff").write_text("")
        with patch.dict(review.os.environ, {"DEVELOPER_DIR": str(xcode / "Developer")}):
            self.assertEqual(review.filemerge(), xcode / "Developer/usr/bin/opendiff")
        with patch.dict(review.os.environ, {"DEVELOPER_DIR": str(self.folder)}):
            self.assertIsNone(review.filemerge())

    def test_snapshot_captures_untracked_without_staging_and_keeps_old_rules(self):
        (self.folder / "extra").write_text("included\n")
        self.packet["attachments"] = ["evidence.png"]
        (self.folder / "evidence.png").write_bytes(b"fixture")
        index = self.git("diff","--cached")
        first = self.queue()
        self.assertEqual(self.queue(), first)
        item = self.history()[0]
        # Manager's ready-to-merge gate compares these two; an unchanged tree must match its review.
        self.assertEqual(review.current_revision(bridge,self.stream), item["revision"])
        self.assertEqual(len(item["reviewers"]), 2)
        self.assertIn("extra", Path(item["diff"]).read_text())
        self.assertEqual(self.git("diff","--cached"), index)
        bridge.bot_profiles.save(bridge, {"prompt":"Use new criteria."}, "reviewer")
        (self.folder / "extra").write_text("revised\n")
        self.assertNotEqual(review.current_revision(bridge,self.stream), item["revision"])
        self.merged()
        self.assertNotEqual(self.queue(), first)
        new, old = self.history()
        self.assertIn("Use new criteria.",new["rules"])
        self.assertEqual(old, dict(item, merged=True))
        self.assertEqual(set(r["terminal"] for r in new["reviewers"]).intersection(
                         r["terminal"] for r in old["reviewers"]), set())

    def test_handoff_rules_include_project_rules(self):
        prompt = bridge.bot_profiles.get(bridge.ROOT, "reviewer")["prompt"]
        self.queue()
        self.assertEqual(self.history()[0]["rules"], prompt + "\n\n" + review.FORMAT)
        project = bridge.manager_store.project_key(self.env.parent["metadata"])
        bridge.manager_store.save_rule(bridge.ROOT, project, "Never skip the migration test.")
        self.merged()
        self.queue()
        rules = bridge.manager_store.project_rules(bridge.ROOT, project)
        self.assertEqual(self.history()[0]["rules"], prompt + "\n\nProject standing rules the change must follow:\n"
                         + rules + "\n\n" + review.FORMAT)
        self.assertEqual(len(self.history()), 2)  # A rule change makes the same snapshot a new review for the next pull request.

    def test_dispatch_pause_and_automatic_finding_delivery(self):
        self.queue()
        review.tick(bridge)
        self.assertEqual(self.started, [])
        self.unpause()
        bots = bridge.manager.state(bridge)["bots"]
        self.assertTrue(next(b for b in bots if b["id"] == "reviewer")["due"])
        bridge.soul_bots.run(bridge, "reviewer")
        review.tick(bridge)
        self.assertEqual(len(self.started), 2)
        row = bridge.streams()[0]
        self.assertEqual({t["title"] for t in row["terminals"] if t["id"] in self.started},
                         {"Fable reviewer","Codex reviewer"})
        self.assertEqual(row["state"], "Working")
        self.complete_pair()
        with patch.object(review.manager, "tell", return_value=True) as tell:
            review.tick(bridge)
            review.tick(bridge)
            tell.assert_called_once()
            self.assertEqual(tell.call_args.args[1], self.owner)
            self.assertEqual(tell.call_args.kwargs["expected_session"], "extra-session")
            self.assertIs(tell.call_args.kwargs["prefer_peer"], True)
            first = tell.call_args.args[2].splitlines()[0]
            self.assertEqual(first, f"Meridian review {self.history()[0]['id']}: changes requested by Codex reviewer.")
        self.assertEqual(self.history()[0]["status"], "Changes requested")
        self.assertFalse(self.history()[0]["awaitingDelivery"])
        with bridge.database() as db:
            db.execute("UPDATE workstream_reviews SET delivered=0")
        with patch.object(review.manager, "tell", return_value=False) as tell:
            review.tick(bridge)  # A failed peer delivery stays pending and shows as awaiting delivery.
            tell.assert_called_once()
        self.assertTrue(self.history()[0]["awaitingDelivery"])

    def test_reviewer_terminals_start_under_meridian_host(self):
        self.reviewed()
        self.assertEqual(self.hosts, [["meridian-host", "-n"]] * 2)

    def test_reviewer_terminals_start_under_dtach_with_use_dtach(self):
        (self.env.root / "use-dtach").touch()
        self.reviewed()
        self.assertEqual(self.hosts, [["dtach", "-n"]] * 2)

    def reviewed(self, code="CHANGES REQUESTED\nsrc:1 breaks the request."):
        """One finished round, its findings delivered. Returns the text sent to the agent, if any."""
        self.queue()
        self.unpause()
        review.tick(bridge)
        self.complete_pair(code)
        with patch.object(review.manager, "tell", return_value=True) as tell:
            review.tick(bridge)
        return tell.call_args.args[2] if tell.called else None

    def guide(self):
        with bridge.database() as db:
            return review.guide(db, self.stream)

    def test_a_fix_gets_no_second_round(self):
        self.assertEqual(self.guide(), review.HANDOFF_GUIDE)
        sent = self.reviewed()
        self.assertIn("go on to the pull request", sent)
        self.assertNotIn("fresh handoff", sent)
        self.assertNotIn("have changed since", sent)
        self.assertEqual(self.guide(), review.REVIEWED_GUIDE)
        self.assertEqual(bridge.streams()[0]["state"], "Review")  # Not stuck on the delivered findings.
        (self.folder / "src").write_text("fixed\n")
        only = self.history()[0]["id"]
        self.assertEqual(self.queue(), only)
        # Another terminal of the same workstream has no round of its own either.
        second = self.env.register(state="Review")
        self.assertEqual(review.handoff(bridge, second, self.packet), only)
        review.tick(bridge)
        self.assertEqual([h["id"] for h in self.history()], [only])
        self.assertEqual(len(self.started), 2)

    def test_a_handoff_during_the_review_starts_nothing(self):
        only = self.queue()
        (self.folder / "src").write_text("edited meanwhile\n")
        self.assertEqual(self.queue(), only)
        self.assertEqual(len(self.history()), 1)

    def test_two_terminals_handing_off_together_get_one_round(self):
        # Both pass the first check before either queues; the check under the write lock decides.
        real, calls = review.round_used, []
        def stale_first(db, stream):
            calls.append(stream)
            return None if len(calls) == 1 else real(db, stream)
        only = self.queue()
        (self.folder / "src").write_text("other\n")
        with patch.object(review, "round_used", side_effect=stale_first):
            self.assertEqual(self.queue(), only)
        self.assertEqual(len(calls), 2)
        self.assertEqual(len(self.history()), 1)

    def test_a_merged_pull_request_makes_room_for_one_more_round(self):
        first = self.reviewed(code="PASS\nVerified.") or self.history()[0]["id"]
        (self.folder / "src").write_text("next task\n")
        with bridge.database() as db:
            bridge.manager_store.set_setting(db, "github_login", "me")
            db.execute("INSERT INTO pr_merges VALUES (?,?,?,?)", (self.stream, "https://github.com/o/r/pull/1", "other", time.time()))
        self.assertEqual(self.queue(), first)  # A linked pull request of someone else's is only a reference.
        with bridge.database() as db:
            db.execute("INSERT INTO pr_merges VALUES (?,?,?,?)", (self.stream, "https://github.com/o/r/pull/2", "me", time.time()))
        self.assertEqual(self.guide(), review.HANDOFF_GUIDE)
        # The merged pull request's review does not count for the next one's ready card.
        row = next(r for r in bridge.streams() if r["id"] == self.stream)
        pull = dict(state="OPEN", checks=1, finished=1, failed=0, mergeable="MERGEABLE")
        note = lambda current, head: bridge.manager.ready_note(row, pull, lambda: current, lambda: head)
        self.assertEqual(note("new", "new"), "CI green, no conflicts, no Meridian review.")
        self.assertIsNone(note("edited", "new"))
        row["reviewHistory"][0]["status"] = "Reviewing"
        self.assertIsNone(note("new", "new"))
        second = self.queue()
        self.assertNotEqual(second, first)
        (self.folder / "src").write_text("next task, edited\n")
        self.assertEqual(self.queue(), second)

    def test_only_a_round_without_findings_can_be_retried_after_a_failure(self):
        first = self.queue()
        self.unpause()
        review.tick(bridge)
        self.complete_pair("unrecognized response")
        self.assertEqual(self.history()[0]["status"], "Incomplete")
        second = self.queue()
        self.assertNotEqual(second, first)
        with bridge.database() as db:
            db.execute("UPDATE workstream_reviewers SET status='Failed' WHERE review=? AND provider='claude'", (second,))
            db.execute("UPDATE workstream_reviewers SET status='Changes requested' WHERE review=? AND provider='codex'", (second,))
        self.assertEqual(self.queue(), second)

    def test_ready_note_after_the_only_round_requested_changes(self):
        self.reviewed()
        commit = lambda text: self.git("-c", "user.email=t@example.invalid", "-c", "user.name=Test", "commit", "-qam", text)
        commit("after")
        def note():
            pull = dict(state="OPEN", checks=1, finished=1, failed=0, mergeable="MERGEABLE", head=self.git("rev-parse", "HEAD"))
            row = next(r for r in bridge.streams() if r["id"] == self.stream)
            return bridge.manager.ready_note(row, pull, lambda: review.current_revision(bridge, self.stream),
                                             lambda: review.head_tree(bridge, self.stream, pull["head"]))
        self.assertIsNone(note())  # Nothing changed since the findings.
        (self.folder / "src").write_text("fixed\n")
        self.assertIsNone(note())  # The fix is not in the pull request yet.
        commit("fixed")
        self.assertEqual(note(), "CI green, no conflicts. Code changed since Reviewer requested changes.")

    def test_review_queues_only_installed_reviewers(self):
        self.agents = {"codex"}
        self.queue()
        reviewers = self.history()[0]["reviewers"]
        self.assertEqual([r["name"] for r in reviewers], ["Codex reviewer"])
        with bridge.database() as db:
            self.assertEqual(db.execute("SELECT provider FROM workstream_reviewers").fetchall(), [("codex",)])

    def test_single_reviewer_review_is_complete(self):
        self.agents = {"claude"}
        self.queue()
        self.unpause()
        review.tick(bridge)
        self.assertEqual(len(self.started), 1)
        self.complete_pair()
        self.assertEqual(self.history()[0]["status"], "Passed")
        row = bridge.streams()[0]
        self.assertNotEqual(row["detail"], "Reviewer could not finish. See the review in the inspector.")
        self.assertNotEqual(row["state"], "Needs you")

    def test_ready_note_reads_a_real_stream_row(self):
        # The ready-to-merge gate on a bridge.streams() row: Passed on the current tree, then a later edit.
        self.agents = {"claude"}
        self.queue()
        self.unpause()
        review.tick(bridge)
        self.complete_pair()
        self.assertEqual(self.history()[0]["status"], "Passed")
        # The reviewed tree is committed and pushed as the pull request head.
        self.git("-c", "user.email=t@example.invalid", "-c", "user.name=Test", "commit", "-qam", "after")
        head = self.git("rev-parse", "HEAD")
        pull = dict(state="OPEN", checks=1, finished=1, failed=0, mergeable="MERGEABLE", head=head)
        revision = lambda: review.current_revision(bridge, self.stream)
        tree = lambda: review.head_tree(bridge, self.stream, pull["head"])
        row = next(r for r in bridge.streams() if r["id"] == self.stream)
        self.assertEqual(row["reviewHistory"][0]["status"], "Passed")
        self.assertEqual(review.head_tree(bridge, self.stream, head), row["reviewHistory"][0]["revision"])
        self.assertFalse([t for t in row["terminals"] if t["state"] == "Working"])
        self.assertEqual(bridge.manager.ready_note(row, pull, revision, tree), "CI green, no conflicts, Reviewer passed.")
        # Someone else pushes to the pull request; this worktree stays at the reviewed tree.
        pushed = self.git("commit-tree", "-p", head, "-m", "remote", self.git("rev-parse", "HEAD~1^{tree}"))
        pull["head"] = pushed
        self.assertIsNone(bridge.manager.ready_note(row, pull, revision, tree))
        pull["head"] = "0" * 40  # A head this clone has never fetched.
        self.assertEqual(review.head_tree(bridge, self.stream, pull["head"]), "")
        self.assertIsNone(bridge.manager.ready_note(row, pull, revision, tree))
        pull["head"] = head
        (self.folder / "src").write_text("edited after the review\n")
        row = next(r for r in bridge.streams() if r["id"] == self.stream)
        self.assertIsNone(bridge.manager.ready_note(row, pull, revision, tree))
        # Pushed, for example after a comment on GitHub, the edit is ready again, and the note says it was not reviewed.
        self.git("-c", "user.email=t@example.invalid", "-c", "user.name=Test", "commit", "-qam", "follow-up")
        pull["head"] = self.git("rev-parse", "HEAD")
        self.assertEqual(bridge.manager.ready_note(row, pull, revision, tree),
                         "CI green, no conflicts. Code changed after Reviewer passed.")

    def test_head_tree_names_only_heads_this_worktree_knows(self):
        head = self.git("rev-parse", "HEAD")
        self.assertEqual(review.head_tree(bridge, self.stream, head), self.git("rev-parse", "HEAD^{tree}"))
        self.assertEqual(review.head_tree(bridge, self.stream, ""), "")
        self.assertEqual(review.head_tree(bridge, self.stream, "0" * 40), "")  # Pushed elsewhere, not fetched.
        # A reviewed folder (no workstream branch) has a content hash as its revision: no head can carry it.
        del self.env.parent["metadata"]["worktreeRoot"]
        self.assertEqual(review.head_tree(bridge, self.stream, head), "")

    def test_untracked_file_at_review_keeps_the_pushed_head_from_counting_as_reviewed(self):
        # The reviewed revision is the whole working tree; a head without the uncommitted file is not that code.
        self.git("-c", "user.email=t@example.invalid", "-c", "user.name=Test", "commit", "-qam", "after")
        (self.folder / "scratch.log").write_text("not committed\n")
        self.queue()
        self.unpause()
        review.tick(bridge)
        self.complete_pair(code="PASS\nVerified.")
        row = next(r for r in bridge.streams() if r["id"] == self.stream)
        self.assertEqual(row["reviewHistory"][0]["status"], "Passed")
        pull = dict(state="OPEN", checks=1, finished=1, failed=0, mergeable="MERGEABLE", head=self.git("rev-parse", "HEAD"))
        self.assertIsNone(bridge.manager.ready_note(row, pull, lambda: review.current_revision(bridge, self.stream),
                                                    lambda: review.head_tree(bridge, self.stream, pull["head"])))

    def test_uncommitted_handoff_evidence_still_lets_the_pushed_head_count_as_reviewed(self):
        # Local evidence and Attachments sit uncommitted in the reviewed tree; the pushed head never holds them.
        self.git("-c", "user.email=t@example.invalid", "-c", "user.name=Test", "commit", "-qam", "after")
        (self.folder / "run.log").write_text("ok\n")
        (self.folder / "after.png").write_bytes(b"fixture")
        (self.folder / "scratch.txt").write_text("not evidence\n")
        self.packet = dict(self.packet, localEvidence=["run.log"], attachments=["after.png"])
        self.queue()
        self.unpause()
        review.tick(bridge)
        self.complete_pair(code="PASS\nVerified.")
        row = next(r for r in bridge.streams() if r["id"] == self.stream)
        self.assertEqual(row["reviewHistory"][0]["status"], "Passed")
        head = self.git("rev-parse", "HEAD")
        pull = dict(state="OPEN", checks=1, finished=1, failed=0, mergeable="MERGEABLE", head=head)
        note = lambda: bridge.manager.ready_note(row, pull, lambda: review.current_revision(bridge, self.stream),
                                                 lambda: review.head_tree(bridge, self.stream, pull["head"]))
        # scratch.txt is not handoff evidence, so the head still lacks reviewed content.
        self.assertIsNone(note())
        (self.folder / "scratch.txt").unlink()
        self.assertEqual(note(), "CI green, no conflicts. Code changed after Reviewer passed.")
        self.assertEqual(self.git("status", "--porcelain").splitlines(), ["?? after.png", "?? run.log"])  # Nothing staged.

    def test_head_tree_adds_back_only_the_literal_evidence_paths(self):
        # A glob, an absolute path or ".." in a handoff path must not pull other uncommitted files into the head.
        self.git("-c", "user.email=t@example.invalid", "-c", "user.name=Test", "commit", "-qam", "after")
        head = self.git("rev-parse", "HEAD")
        (self.folder / "scratch.txt").write_text("not evidence\n")
        self.queue()
        packet = Path(self.history()[0]["diff"]).parent / "handoff.json"
        data = json.loads(packet.read_text())
        for paths in (["*"], [":(glob)*"], ["scr*"], [str(self.folder / "scratch.txt")], ["../" + self.folder.name + "/scratch.txt"]):
            with self.subTest(paths=paths):
                packet.write_text(json.dumps(dict(data, localPaths=paths, attachmentPaths=[])))
                self.assertEqual(review.head_tree(bridge, self.stream, head), self.git("rev-parse", "HEAD^{tree}"))
        packet.write_text(json.dumps(dict(data, localPaths=["scratch.txt"], attachmentPaths=[])))
        self.assertNotEqual(review.head_tree(bridge, self.stream, head), self.git("rev-parse", "HEAD^{tree}"))

    def test_pull_messages_reads_a_real_stream_row(self):
        # The streams producer's row: a review that requested changes, and an owner terminal with a Working subagent.
        self.queue()
        self.unpause()
        review.tick(bridge)
        self.complete_pair()
        with patch.object(review.manager, "tell", return_value=True):
            review.tick(bridge)
        (self.folder / "src").write_text("fixed\n")
        self.git("-c", "user.email=t@example.invalid", "-c", "user.name=Test", "commit", "-qam", "fixed")
        abc123 = self.git("rev-parse", "HEAD")  # The pushed head carries the fix.
        url = "https://github.com/example/project/pull/12"
        check = dict(__typename="CheckRun", name="ci", status="COMPLETED", conclusion="SUCCESS")
        pull = bridge.links.summarize(dict(title="Fix", state="OPEN", isDraft=False, statusCheckRollup=[check],
                                           headRefOid=abc123, mergeable="MERGEABLE", reviewDecision=""))
        with bridge.database() as db:
            bridge.links.collect(db, self.stream, url)
            db.execute("INSERT INTO codex_children VALUES (?,?,?,?,?)", (self.owner, "child", "Check", "Agent", "Working"))
            bridge.manager_store.set_setting(db, "paused", "0")  # Manager starts paused; a paused Manager posts nothing.

        def poll():
            bridge.manager.pull_messages(bridge, {url: pull})
            with bridge.database() as db:
                ready = [m for m in bridge.manager_store.messages(db) if m["kind"] == "ready"]
                return ready, bridge.manager_store.setting(db, "pr_ready:" + self.stream + ":" + url)
        row = next(r for r in bridge.streams() if r["id"] == self.stream)
        self.assertEqual([h["status"] for h in row["reviewHistory"]], ["Changes requested"])
        self.assertNotEqual(row["reviewHistory"][0]["revision"], review.current_revision(bridge, self.stream))
        owner = next(t for t in row["terminals"] if t["id"] == self.owner)
        self.assertEqual([a["state"] for a in owner["agents"]], ["Working"])
        self.assertEqual(poll(), ([], None))  # A working agent holds the card back and leaves the head unsignalled.
        with bridge.database() as db:
            db.execute("DELETE FROM codex_children")
        (card,), head = poll()
        self.assertEqual(card["text"], "PR #12 is ready to merge. CI green, no conflicts. "
                                       "Code changed since Reviewer requested changes.")
        self.assertEqual(head, abc123)
        self.assertEqual(poll(), ([card], abc123))  # A second poll on the same head and tree keeps the card up.
        # An unpushed edit leaves the head and review history as they were; the real git
        # revision differs, so the next poll withdraws the card, and reverting the edit brings it back.
        (self.folder / "src").write_text("edited after the review\n")
        row = next(r for r in bridge.streams() if r["id"] == self.stream)
        self.assertEqual([h["status"] for h in row["reviewHistory"]], ["Changes requested"])
        # A poll without this pull request's details (lookup failed) cannot recheck it, so it withdraws too.
        bridge.manager.pull_messages(bridge, {})
        with bridge.database() as db:
            self.assertEqual([m for m in bridge.manager_store.messages(db) if m["kind"] == "ready"], [])
        with patch.object(review.manager, "tell") as tell:
            self.assertFalse(bridge.manager.message_action(bridge, card["id"], card["revision"], "tell", 0))
            tell.assert_not_called()
        self.assertEqual(poll(), ([], abc123))
        (self.folder / "src").write_text("fixed\n")
        (back,), _ = poll()
        # Same id, revision and head: the app's ready/<id>/<head> key already notified, so no second notification.
        self.assertEqual((back["id"], back["revision"], back["head"]), (card["id"], card["revision"], abc123))

    def test_no_reviewer_installed_skips_review(self):
        self.agents = set()
        self.assertIsNone(self.queue())
        self.assertEqual(self.history(), [])
        reply = ("The change is ready.\n" + review.MARKER + "\nRequest: " + self.packet["request"]
                 + "\nEvidence: " + self.packet["evidence"] + "\n-->")
        self.assertEqual(review.capture(bridge, self.owner, "extra-session", reply), ("Review", "The change is ready."))
        self.assertEqual(self.history(), [])

    def test_findings_are_sent_even_when_files_changed_meanwhile(self):
        self.queue()
        self.unpause()
        review.tick(bridge)
        self.complete_pair()
        (self.folder / "src").write_text("changed again\n")
        with patch.object(review.manager, "tell", return_value=True) as tell:
            review.tick(bridge)
            tell.assert_called_once()
        self.assertIn("files have changed since that review", tell.call_args.args[2])
        self.assertEqual((self.history()[0]["status"], self.history()[0]["delivered"]), ("Changes requested", True))

    def test_findings_reach_an_owner_that_stopped_with_a_question_but_not_a_dialog(self):
        self.queue()
        self.unpause()
        review.tick(bridge)
        self.complete_pair()
        with bridge.database() as db:
            bridge.manager_store.open_ask(db, self.stream, self.owner, "Which host?", [], "")
            db.execute("UPDATE activity SET state='Needs you',detail='Which host?' WHERE id=?", (self.owner,))
        with patch.object(review.manager, "tell", return_value=True) as tell:
            review.tick(bridge)
            tell.assert_not_called()
            self.assertFalse(self.history()[0]["awaitingDelivery"])
            with bridge.database() as db:
                bridge.linear.remember_stopped_question(db, self.owner, "extra-session", "Which host?")
            self.assertTrue(self.history()[0]["awaitingDelivery"])
            review.tick(bridge)
            tell.assert_called_once()

    def test_invalid_verdict_never_passes_and_closed_reviewer_never_becomes_shell(self):
        self.queue()
        self.unpause()
        review.tick(bridge)
        self.complete_pair("unrecognized response")
        self.assertEqual(self.history()[0]["status"], "Incomplete")
        bridge.terminal_exited(self.started[0])
        with self.assertRaisesRegex(ValueError, "inspector"):
            bridge.launch(self.started[0])
        with self.assertRaisesRegex(ValueError, "closed"):
            bridge.terminal_issue(self.started[0])

    def test_markdown_emphasis_around_the_verdict_is_accepted(self):
        self.queue()
        self.unpause()
        review.tick(bridge)
        self.complete_pair("**CHANGES REQUESTED**\n\nsrc:1 breaks the request.")
        self.assertEqual(self.history()[0]["status"], "Changes requested")
        self.assertEqual([review.verdict(text) for text in ("## PASS", "`PASS`", "Pass.", "PASSED", "**PASS** with notes")],
                         ["PASS", "PASS", "PASS", None, None])

    def test_owner_log_is_archived_locally_and_excluded_from_both_model_inputs(self):
        log = self.folder / "result.log"
        log.write_text("owner-only fixture detail")
        self.packet["localEvidence"] = [log.name]
        self.queue()
        item = self.history()[0]
        self.assertEqual(Path(item["localEvidence"][0]).read_text(), log.read_text())
        self.assertNotIn(log.name, Path(item["diff"]).read_text())
        def check(args, **kwargs):
            self.assertNotIn(log.read_text(), kwargs["input"])
            self.assertNotIn(log.name, kwargs["input"])
            if args[0] == "codex":
                Path(args[args.index("-o") + 1]).write_text("PASS")
            return subprocess.CompletedProcess(args, 0, '{"type":"result","result":"PASS"}', '')
        with patch.object(review.subprocess, "run", side_effect=check):
            for provider in review.NAMES:
                verdict, _ = review.run_model(provider, "model", Path(item["diff"]).parent, item["rules"])
                self.assertEqual(verdict, "PASS")

    def test_json_handoff_keeps_arrows_in_text(self):
        self.packet["evidence"] = "Clicked Save --> the file was written."
        reply = "Done.\n" + review.MARKER + " " + json.dumps(self.packet) + " -->"
        self.assertEqual(review.capture(bridge, self.owner, None, reply), ("Review", "Done."))
        self.assertEqual(self.history()[0]["evidence"], self.packet["evidence"])

    def test_stop_handoff_captures_only_the_implementing_agent(self):
        def stop(text, **extra):
            return self.env.run_hook(self.owner, "extra-session", hook_event_name="Stop",
                                     last_assistant_message=text, **extra)
        reply = "The change is ready.\n" + review.MARKER + " " + json.dumps(self.packet) + " -->"
        stop("Which option do you want?")
        stop(reply, agent_id="child")
        self.assertEqual(self.history(), [])
        stop(reply)
        stop(reply)
        self.assertEqual(len(self.history()), 1)
        self.assertEqual(self.history()[0]["request"], self.packet["request"])

    def test_codex_handoff_fires_once_for_completed_root_turn(self):
        import codex_session
        from unittest.mock import Mock
        client = Mock()
        active = True
        reply = "Done.\n" + review.MARKER + " " + json.dumps(self.packet) + " -->"
        def rpc(method, args):
            if method == "thread/loaded/list":
                return {"data":["thread","child"]}
            if method == "thread/read":
                parent = "thread" if args["threadId"] == "child" else None
                return {"thread":{"status":{"type":"active" if active else "idle"}, "parentThreadId":parent}}
            return {"data":[{"id":"turn-1", "status":"completed", "items":[{"type":"agentMessage","text":reply}]}]}
        client.call.side_effect = rpc
        cache = {}
        with bridge.database() as db:
            previous = codex_session.observe(client, db, self.owner, None, cache, bridge.capture_handoff, bridge=None)
            active = False
            for _ in range(2):
                codex_session.observe(client, db, self.owner, previous, cache, bridge.capture_handoff, bridge=None)
            self.assertEqual(db.execute("SELECT session FROM workstream_reviews").fetchall(), [("thread",)])
            self.assertEqual(db.execute("SELECT detail FROM activity WHERE id=?", (self.owner,)).fetchone()[0], "Done.")

    def test_a_codex_turn_in_progress_is_never_review(self):
        import codex_session
        from unittest.mock import Mock
        thread, turn = {"status": {"type": "idle"}}, {"id": "turn-1", "status": "inProgress", "items": []}
        def rpc(method, args):
            return ({"data": ["thread"]} if method == "thread/loaded/list" else
                    {"thread": dict(thread, cwd="/")} if method == "thread/read" else {"data": [dict(turn)]})
        client, cache, previous, seen = Mock(), {}, None, []
        client.call.side_effect = rpc
        capture = Mock(return_value=("Review", "Done."))
        with bridge.database() as db:
            for kind, status in (("idle", "completed"), ("idle", "inProgress"), ("active", "inProgress"),
                                 ("idle", "inProgress"), ("idle", "completed")):
                thread["status"] = {"type": kind}
                turn.update(status=status, id="turn-1" if not seen else "turn-2")
                previous = codex_session.observe(client, db, self.owner, previous, cache, capture, bridge=None)
                state, = db.execute("SELECT state FROM activity WHERE id=?", (self.owner,)).fetchone()
                seen.append((state, capture.call_count))
        # The handoff is looked for once, when the turn has ended.
        self.assertEqual(seen, [("Review", 0), ("Working", 0), ("Working", 0), ("Working", 0), ("Review", 1)])

    def test_codex_states_by_thread_and_turn(self):
        import codex_session
        # The statuses of the app-server's schema, ThreadStatus and TurnStatus, in codex-cli 0.179.0.
        turns = (None, "completed", "interrupted", "failed", "inProgress")
        for kind, states in (("idle", ("Ready", "Review", "Ready", "Needs you", "Working")),
                             ("notLoaded", ("Ready", "Review", "Ready", "Needs you", "Working")),
                             ("active", ("Working",) * 5), ("systemError", ("Needs you",) * 5)):
            for status, state in zip(turns, states):
                with self.subTest(thread=kind, turn=status):
                    turn = status and {"status": status, "items": []}
                    self.assertEqual(codex_session.status({"status": {"type": kind}}, turn)[0], state)

    def test_handoff_records_implementer_model(self):
        self.env.register(key=self.owner, provider="claude", state="Review")
        transcript = self.env.root / "session.jsonl"
        lines = [dict(type="assistant", message=dict(model="claude-fable-5-2")),
                 dict(type="assistant", message=dict(model="claude-opus-5-5")),
                 dict(type="assistant", message=dict(model="<synthetic>")),
                 dict(type="user", message=dict(role="user", content="Thanks"))]
        transcript.write_text("\n".join(map(json.dumps, lines)) + "\n")
        with bridge.database() as db:
            db.execute("UPDATE activity SET transcript=? WHERE id=?", (str(transcript), self.owner))
        review_id = self.queue()
        with bridge.database() as db:
            row = db.execute("SELECT implementer_provider,implementer_model FROM workstream_reviews WHERE id=?",
                             (review_id,)).fetchone()
        self.assertEqual(row, ("claude", "claude-opus-5-5"))

    def test_antigravity_terminals_hand_changes_to_the_reviewers(self):
        self.env.register(key=self.owner, provider="agy", state="Review")
        review_id = self.queue()
        with bridge.database() as db:
            row = db.execute("SELECT implementer_provider,implementer_model FROM workstream_reviews WHERE id=?",
                             (review_id,)).fetchone()
        self.assertEqual(row, ("agy", None))
        self.assertEqual([r["name"] for r in self.history()[0]["reviewers"]], ["Fable reviewer", "Codex reviewer"])

    def test_a_handoff_whose_turn_has_passed_queues_no_review(self):
        self.env.register(key=self.owner, provider="agy", state="Review")
        with self.assertRaisesRegex(ValueError, "turn changed"):
            review.handoff(bridge, self.owner, self.packet, current=lambda db: False)
        self.assertEqual(self.history(), [])
        # The same handoff while its turn is current queues as usual.
        self.assertIsNotNone(review.handoff(bridge, self.owner, self.packet, current=lambda db: True))

    def test_implementer_model_unknown_is_null(self):
        self.assertEqual(review.implementer(bridge, self.owner), ("codex", None))
        rollout = self.env.root / "codex/sessions/2026/12/08/rollout-2026-12-08T10-00-00-extra-session.jsonl"
        rollout.parent.mkdir(parents=True)
        rollout.write_text(json.dumps(dict(type="turn_context", payload=dict(model="gpt-6-astra"))) + "\n"
                           + json.dumps(dict(type="event_msg", payload=dict(type="agent_message"))) + "\n")
        self.assertEqual(review.implementer(bridge, self.owner), ("codex", "gpt-6-astra"))
        rollout.write_text("not json\n")
        self.assertEqual(review.implementer(bridge, self.owner), ("codex", None))

    def test_initialize_twice_is_noop(self):
        import sqlite3
        db = sqlite3.connect(":memory:")
        db.execute("""CREATE TABLE workstream_reviews (
            id INTEGER PRIMARY KEY, stream TEXT NOT NULL, owner TEXT NOT NULL, session TEXT,
            revision TEXT NOT NULL, packet TEXT NOT NULL, rules TEXT NOT NULL, created REAL NOT NULL,
            delivered INTEGER DEFAULT 0)""")
        db.execute("INSERT INTO workstream_reviews(stream,owner,revision,packet,rules,created) VALUES ('s','o','r','p','x',1)")
        review.initialize(db)
        review.initialize(db)
        columns = [row[1] for row in db.execute("PRAGMA table_info(workstream_reviews)")]
        self.assertEqual(columns.count("implementer_provider"), 1)
        self.assertEqual(columns.count("implementer_model"), 1)
        self.assertEqual(db.execute("SELECT stream,implementer_provider,implementer_model FROM workstream_reviews").fetchall(),
                         [("s", None, None)])

    def stop(self, text):
        self.env.run_hook(self.owner, "extra-session", hook_event_name="Stop", last_assistant_message=text)
        with bridge.database() as db:
            return db.execute("SELECT state,detail FROM activity WHERE id=?", (self.owner,)).fetchone()

    def test_labeled_handoff_reads_multiline_text_and_path_lists(self):
        (self.folder / "after.png").write_bytes(b"fixture")
        (self.folder / "run.log").write_text("ok\n")
        reply = """The change is ready.

<!-- meridian-review
Request: Update src.
  Keep the old behavior: yes.
Evidence: Ran the tests --> 83 passed.
  - Checked the app
    by hand

  Files: none outside src
attachments:
- after.png
Local evidence: run.log
-->
"""
        self.assertEqual(self.stop(reply), ("Review", "The change is ready."))
        item = self.history()[0]
        self.assertEqual(item["request"], "Update src.\nKeep the old behavior: yes.")
        self.assertEqual(item["evidence"], "Ran the tests --> 83 passed.\n- Checked the app\n  by hand\n\nFiles: none outside src")
        self.assertEqual(json.loads((Path(item["diff"]).parent / "handoff.json").read_text())["files"], [])
        self.assertEqual(Path(item["images"][0]).read_bytes(), b"fixture")
        self.assertEqual(Path(item["localEvidence"][0]).read_text(), "ok\n")
        self.assertNotIn("run.log", Path(item["diff"]).read_text())

    def test_malformed_handoff_reports_capture_error_at_idle_prompt(self):
        for content in ("Request: Update src.", "Update src.\nEvidence: Ran it.", "Request: a\nRequest: b\nEvidence: c",
                        "Request:\nEvidence: Ran it.", "Request: a\nEvidence:", "Request: a\nEvidence:\nAttachments:\n- after.png"):
            state, detail = self.stop("Done.\n<!-- meridian-review\n" + content + "\n-->")
            self.assertEqual(state, "Review")
            self.assertIn("Reviewer could not capture this change", detail)
        self.assertEqual(self.history(), [])

    def test_quoted_handoff_example_is_not_a_handoff(self):
        for reply in ("Use this:\n<!-- meridian-review\nRequest: a\nEvidence: b\n-->\nThen stop.",
                      "Use this:\n```\n<!-- meridian-review\nRequest: a\nEvidence: b\n-->\n```",
                      "See <!-- meridian-review\nRequest: a\nEvidence: b\n-->",
                      "<!-- meridian-reviewer\nRequest: a\nEvidence: b\n-->",
                      "Example:\n<!-- meridian-review\nRequest: a\nEvidence: b\n-->\nThat is all.\n<!-- note -->"):
            self.assertEqual(self.stop(reply), ("Review", reply))
        self.assertEqual(self.history(), [])

    def test_indented_labeled_handoff_lists_files_for_a_plain_folder(self):
        self.env.parent["metadata"].pop("worktreeRoot")
        reply = "Done.\n<!-- meridian-review\n    Request: Update src.\n    Evidence: Ran it --> fine.\n    Files:\n    - src\n-->"
        self.assertEqual(self.stop(reply), ("Review", "Done."))
        item = self.history()[0]
        self.assertEqual((item["request"], item["evidence"]), ("Update src.", "Ran it --> fine."))
        self.assertEqual(Path(item["diff"]).read_text(), "File src\nafter\n")

    def test_non_git_snapshot_rejects_files_outside_workstream(self):
        self.env.parent["metadata"].pop("worktreeRoot")
        self.packet["files"] = ["src"]
        self.queue()
        self.assertIn("after", Path(self.history()[0]["diff"]).read_text())
        self.merged()
        self.packet["files"] = ["../activity.sqlite"]
        with self.assertRaisesRegex(ValueError, "workstream file"):
            self.queue()

    def bridge_main(self, *args, stdin="", app=True):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), patch.object(bridge.sys, "stdin", io.StringIO(stdin)), \
                patch.object(bridge, "called_by_app", return_value=app):
            bridge.main(*args)
        return json.loads(out.getvalue()) if out.getvalue().strip() else None

    def test_handoff_only_enabled_reviewers(self):
        with bridge.database() as db:
            review.save_reviewers(db, ["codex"])
        self.queue()
        self.assertEqual([r["name"] for r in self.history()[0]["reviewers"]], ["Codex reviewer"])

    def test_single_reviewer_round_completes_and_scores(self):
        with bridge.database() as db:
            review.save_reviewers(db, ["codex"])
        self.queue()
        self.unpause()
        review.tick(bridge)
        self.assertEqual(len(self.started), 1)
        self.complete_pair(code="PASS\nVerified.")
        with patch.object(review.manager, "tell", return_value=True):
            review.tick(bridge)
            review.tick(bridge)
        self.assertEqual(self.history()[0]["status"], "Passed")
        import workflow_scores
        scores = workflow_scores.summary(bridge, "30d", "all")["review"]
        self.assertEqual((scores["rounds"], scores["episodes"], scores["first_pass"], scores["incomplete"]), (1, 1, 1, 0))

    def test_reviewers_cannot_all_be_off(self):
        with bridge.database() as db:
            with self.assertRaisesRegex(ValueError, "Keep at least one reviewer on."):
                review.save_reviewers(db, [])
            with self.assertRaises(ValueError):
                review.save_reviewers(db, ["claude", "gemini"])
            self.assertEqual(review.reviewers_enabled(db), ["claude", "codex"])
            bridge.manager_store.set_setting(db, "reviewers_enabled", "not json")
            self.assertEqual(review.reviewers_enabled(db), ["claude", "codex"])

    def test_reviewer_settings_action_reads_saves_and_is_owner_only(self):
        prompt = bridge.bot_profiles.get(bridge.ROOT, "reviewer")["prompt"]
        self.assertEqual(self.bridge_main("reviewer-settings", app=False), dict(enabled=["claude", "codex"], instructions=prompt))
        with self.assertRaisesRegex(ValueError, "Only the owner"):
            self.bridge_main("reviewer-settings", stdin='{"enabled":["codex"]}', app=False)
        saved = self.bridge_main("reviewer-settings", stdin=json.dumps(dict(enabled=["codex"], instructions="Be strict.",
                                                                      previousInstructions=prompt)))
        self.assertEqual(saved, dict(enabled=["codex"], instructions="Be strict."))
        self.assertEqual(bridge.bot_profiles.get(bridge.ROOT, "reviewer")["prompt"], "Be strict.")
        with self.assertRaisesRegex(ValueError, "changed"):
            self.bridge_main("reviewer-settings", stdin=json.dumps(dict(instructions="Other.", previousInstructions=prompt)))
        with self.assertRaisesRegex(ValueError, "Keep at least one reviewer on."):
            self.bridge_main("reviewer-settings", stdin='{"enabled":[]}')
        self.assertEqual(self.bridge_main("reviewer-settings")["enabled"], ["codex"])

    def test_review_requests_action_is_owner_only(self):
        payload = json.dumps(dict(github_repositories=["o/r"], review_requests={"o/r": str(bridge.ROOT)}))
        with self.assertRaisesRegex(ValueError, "Only the owner"):
            self.bridge_main("review-requests", stdin=payload, app=False)
        self.assertEqual(self.bridge_main("review-requests", app=False)["review_requests"], {})
        saved = self.bridge_main("review-requests", stdin=payload)
        self.assertEqual(saved["review_requests"], {"o/r": str(bridge.ROOT)})
        self.assertEqual(self.bridge_main("review-requests", app=False), saved)

    def test_handoff_writes_blast_radius_and_passes_to_run_model(self):
        if not review.code_graph.find_helper():
            self.skipTest("meridian-ts helper not built")
        (self.folder / "lib.py").write_text("def calc_price(n):\n    return n * 10\n")
        (self.folder / "caller.py").write_text("from lib import calc_price\ndef checkout(n):\n    return calc_price(n)\n")
        self.git("add", "lib.py", "caller.py")
        self.git("-c", "user.email=t@example.invalid", "-c", "user.name=Test", "commit", "-qm", "add py files")
        self.env.parent["metadata"]["worktreeBase"] = self.git("rev-parse", "HEAD")
        (self.folder / "lib.py").write_text("def calc_price(n, discount):\n    return n * 10 - discount\n")

        self.queue()
        packet_dir = Path(self.history()[0]["diff"]).parent
        impact_file = packet_dir / "impact.txt"
        self.assertTrue(impact_file.is_file())
        impact_text = impact_file.read_text()
        self.assertIn("calc_price", impact_text)
        self.assertIn("caller.py:3", impact_text)

        seen_inputs = []
        def fake_run(args, **kwargs):
            seen_inputs.append(kwargs["input"])
            if "claude" in args[0]:
                out = json.dumps(dict(type="result", is_error=False, result="PASS\nOK", modelUsage={"fable": {}})) + "\n"
                return subprocess.CompletedProcess(args, 0, stdout=out, stderr="")
            out_path = Path(args[args.index("-o") + 1])
            out_path.write_text("PASS\nOK")
            return subprocess.CompletedProcess(args, 0, stdout="", stderr="")

        with patch.object(review.subprocess, "run", side_effect=fake_run):
            review.run_model("claude", "fable", packet_dir, "rules")
            review.run_model("codex", "gpt-test", packet_dir, "rules")
        claude_payload = json.loads(json.loads(seen_inputs[0])["message"]["content"][0]["text"])
        codex_payload = json.loads(seen_inputs[1])
        self.assertIn("caller.py:3", claude_payload["blastRadius"])
        self.assertIn("caller.py:3", codex_payload["blastRadius"])

    def test_handoff_succeeds_when_blast_radius_fails(self):
        with patch.object(review.code_graph, "review_impact", side_effect=TimeoutError("too slow")):
            self.queue()
        packet_dir = Path(self.history()[0]["diff"]).parent
        self.assertFalse((packet_dir / "impact.txt").exists())

    @unittest.skipUnless(review.code_graph.find_helper(), "meridian-ts helper not built")
    def test_handoff_goes_on_when_the_blast_radius_really_times_out(self):
        slow = self.folder.parent / "slow-helper"
        slow.write_text("#!/bin/sh\nsleep 30\n")
        slow.chmod(0o755)
        (self.folder / "lib.py").write_text("def price(n):\n    return n\n")
        self.git("add", "lib.py")
        real, raised = review.code_graph.review_impact, []

        def limited(*args):
            try:
                return real(*args, timeout=0.5)
            except subprocess.TimeoutExpired as error:
                raised.append(error)
                raise

        with patch.dict(os.environ, MERIDIAN_TS_BIN=str(slow)), patch.object(review.code_graph, "review_impact", limited):
            self.queue()
        self.assertEqual(len(raised), 1)
        self.assertFalse((Path(self.history()[0]["diff"]).parent / "impact.txt").exists())

    def test_handoff_and_review_survive_an_impact_file_that_cannot_be_written_or_read(self):
        write = Path.write_text

        def failing(path, text, *args, **options):
            if path.name == "impact.txt":
                write(path, text[:3], *args, **options)
                raise OSError("disk full")
            return write(path, text, *args, **options)

        with patch.object(review.code_graph, "review_impact", return_value="callers"), patch.object(Path, "write_text", failing):
            self.queue()
        packet = Path(self.history()[0]["diff"]).parent
        self.assertFalse((packet / "impact.txt").exists())
        inputs = []

        def answer(args, **options):
            inputs.append(options["input"])
            Path(args[args.index("-o") + 1]).write_text("PASS\nOK")
            return subprocess.CompletedProcess(args, 0, stdout="", stderr="")

        with patch.object(review.subprocess, "run", side_effect=answer):
            review.run_model("codex", "gpt-test", packet, "rules")
            (packet / "impact.txt").write_bytes(b"\xff\xfe")
            review.run_model("codex", "gpt-test", packet, "rules")
            (packet / "impact.txt").unlink()
            (packet / "impact.txt").mkdir()
            review.run_model("codex", "gpt-test", packet, "rules")
        self.assertEqual(["blastRadius" in json.loads(text) for text in inputs], [False] * 3)
