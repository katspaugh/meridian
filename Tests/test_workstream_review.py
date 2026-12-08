"""Automatic reviews use an immutable handoff and independent per-provider terminals."""
import contextlib
import io
import json
from pathlib import Path
import subprocess
import unittest
from unittest.mock import patch

import test_workstream_terminals as fixture
import workstream_review as review

bridge = fixture.streams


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
        def start(args, **kwargs):
            key = args[-1]
            self.env.live.add(key)
            self.started.append(key)
        launcher = patch.object(bridge, "run", side_effect=start)
        launcher.start()
        self.addCleanup(launcher.stop)

    def git(self, *args):
        return subprocess.check_output(["git","-C", str(self.folder), *args], text=True).strip()

    def queue(self):
        return review.handoff(bridge, self.owner, self.packet)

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

    def test_snapshot_captures_untracked_without_staging_and_keeps_old_rules(self):
        (self.folder / "extra").write_text("included\n")
        self.packet["attachments"] = ["evidence.png"]
        (self.folder / "evidence.png").write_bytes(b"fixture")
        index = self.git("diff","--cached")
        first = self.queue()
        self.assertEqual(self.queue(), first)
        item = self.history()[0]
        self.assertEqual(len(item["reviewers"]), 2)
        self.assertIn("extra", Path(item["diff"]).read_text())
        self.assertEqual(self.git("diff","--cached"), index)
        bridge.bot_profiles.save(bridge, {"prompt":"Use new criteria."}, "reviewer")
        (self.folder / "extra").write_text("revised\n")
        self.assertNotEqual(review.current_revision(bridge,self.stream), item["revision"])
        self.assertNotEqual(self.queue(), first)
        new, old = self.history()
        self.assertIn("Use new criteria.",new["rules"])
        self.assertEqual(old, item)
        self.assertEqual(set(r["terminal"] for r in new["reviewers"]).intersection(
                         r["terminal"] for r in old["reviewers"]), set())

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
        self.assertEqual(self.history()[0]["status"], "Changes requested")
        (self.folder / "src").write_text("fixed\n")
        self.queue()
        review.tick(bridge)
        self.assertEqual(len(set(self.started)), 4)

    def test_changed_files_prevent_stale_feedback(self):
        self.queue()
        self.unpause()
        review.tick(bridge)
        self.complete_pair()
        (self.folder / "src").write_text("changed again\n")
        with patch.object(review.manager, "tell") as tell:
            review.tick(bridge)
            tell.assert_not_called()
        self.assertEqual(self.history()[0]["status"], "Previous revision")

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
            previous = codex_session.observe(client, db, self.owner, None, cache, bridge.capture_handoff)
            active = False
            for _ in range(2):
                codex_session.observe(client, db, self.owner, previous, cache, bridge.capture_handoff)
            self.assertEqual(db.execute("SELECT session FROM workstream_reviews").fetchall(), [("thread",)])
            self.assertEqual(db.execute("SELECT detail FROM activity WHERE id=?", (self.owner,)).fetchone()[0], "Done.")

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

    def test_malformed_labeled_handoff_asks_for_the_owner(self):
        for content in ("Request: Update src.", "Update src.\nEvidence: Ran it.", "Request: a\nRequest: b\nEvidence: c",
                        "Request:\nEvidence: Ran it.", "Request: a\nEvidence:", "Request: a\nEvidence:\nAttachments:\n- after.png"):
            state, detail = self.stop("Done.\n<!-- meridian-review\n" + content + "\n-->")
            self.assertEqual(state, "Needs you")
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
        self.packet["files"] = ["../activity.sqlite"]
        with self.assertRaisesRegex(ValueError, "workstream file"):
            self.queue()
