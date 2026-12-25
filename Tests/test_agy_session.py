"""Antigravity CLI terminals: hook installation, hook events and transcripts; never start a real agent."""
import io
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "Sources"))
with tempfile.TemporaryDirectory() as home:
    with patch.dict(os.environ, MERIDIAN_HOME=home):
        import streams
import agy_session


def step(kind, content="", status="DONE", index=0, **extra):
    return json.dumps(dict(step_index=index, source="MODEL", type=kind, status=status, content=content, **extra))


def injected(marker, index):
    """The system message agy writes for Meridian's injected guidance, as it appears in transcript_full.jsonl."""
    text = ("The following is a <SYSTEM_MESSAGE> not actually sent by the user.\n\n<SYSTEM_MESSAGE>\nThe following "
            "system message was injected by a PreInvocation hook:\nUse Beads proactively.\n\n" + marker + "\n</SYSTEM_MESSAGE>")
    return json.dumps(dict(step_index=index, source="SYSTEM_SDK", type="SYSTEM_MESSAGE", status="DONE", content=text))


class HookInstallTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "config" / "hooks.json"

    def test_adds_its_entry_beside_other_hooks_once(self):
        self.path.parent.mkdir()
        other = {"orca-status": {"Stop": [{"type": "command", "command": "true"}]}}
        self.path.write_text(json.dumps(other))
        os.chmod(self.path, 0o600)
        self.assertTrue(agy_session.install_hooks(self.path))
        hooks = json.loads(self.path.read_text())
        self.assertEqual(hooks["orca-status"], other["orca-status"])
        self.assertEqual(set(hooks["meridian"]), {"SessionStart", "PreInvocation", "PreToolUse", "PostToolUse", "Stop"})
        self.assertEqual(hooks["meridian"]["PreToolUse"][0]["matcher"], "*")
        self.assertEqual(hooks["meridian"]["Stop"][0]["command"], agy_session.GUARD)
        self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o600)
        self.assertFalse(agy_session.install_hooks(self.path))
        self.assertEqual([p.name for p in self.path.parent.iterdir()], ["hooks.json"])

    def test_a_linked_file_stays_linked(self):
        target = Path(self.temp.name) / "dotfiles" / "hooks.json"
        target.parent.mkdir()
        target.write_text("{}")
        self.path.parent.mkdir()
        self.path.symlink_to(target)
        self.assertTrue(agy_session.install_hooks(self.path))
        self.assertTrue(self.path.is_symlink())
        self.assertIn("meridian", json.loads(target.read_text()))

    def test_creates_a_missing_file(self):
        self.assertTrue(agy_session.install_hooks(self.path))
        self.assertEqual(list(json.loads(self.path.read_text())), ["meridian"])

    def test_refuses_to_replace_a_file_it_cannot_read(self):
        self.path.parent.mkdir()
        for text in ("{not json", "[]"):
            self.path.write_text(text)
            with self.assertRaisesRegex(ValueError, "not a JSON object"):
                agy_session.install_hooks(self.path)
            self.assertEqual(self.path.read_text(), text)

    def test_guard_does_nothing_outside_meridian(self):
        env = {k: v for k, v in os.environ.items() if k not in agy_session.ENVIRONMENT}
        result = subprocess.run(["/bin/sh", "-c", agy_session.GUARD], input='{"hookEventName":"Stop"}',
                                capture_output=True, text=True, env=env, check=True)
        self.assertEqual(json.loads(result.stdout), {})

    def test_guard_runs_the_bridge_that_started_agy(self):
        bridge = Path(self.temp.name) / "bridge.py"
        bridge.write_text("import sys; print(sys.argv[1] + ':' + sys.stdin.read())")
        env = dict(os.environ, MERIDIAN_AGY_PYTHON=sys.executable, MERIDIAN_AGY_BRIDGE=str(bridge))
        result = subprocess.run(["/bin/sh", "-c", agy_session.GUARD], input="event", capture_output=True, text=True,
                                env=env, check=True)
        self.assertEqual(result.stdout.strip(), "agy-hook:event")


class TranscriptTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "transcript_full.jsonl"

    def write(self, *lines):
        self.path.write_text("\n".join(lines) + "\n")
        return str(self.path)

    def test_last_reply_is_the_final_text_of_the_current_turn(self):
        path = self.write(step("USER_INPUT", "first"), step("PLANNER_RESPONSE", "old answer"),
                          step("USER_INPUT", "second"), step("PLANNER_RESPONSE", "Running it", tool_calls=[{}]),
                          step("RUN_COMMAND", "ok"), step("PLANNER_RESPONSE", "Done.\n<!-- meridian-review -->"),
                          "not json")
        self.assertEqual(agy_session.last_reply(path), "Done.\n<!-- meridian-review -->")
        # A turn that ended without text never reports the previous turn's answer.
        self.write(step("USER_INPUT", "first"), step("PLANNER_RESPONSE", "old answer"), step("USER_INPUT", "second"))
        self.assertEqual(agy_session.last_reply(str(self.path)), "")
        self.assertEqual(agy_session.last_reply(None), "")
        self.assertEqual(agy_session.last_reply(str(self.path) + ".missing"), "")

    def test_a_final_reply_longer_than_one_read_keeps_its_handoff(self):
        reply = "x" * (agy_session.TAIL * 2) + "\n<!-- meridian-review\nRequest: r\nEvidence: e\n-->"
        path = self.write(step("USER_INPUT", "go"), step("PLANNER_RESPONSE", reply))
        self.assertTrue(agy_session.last_reply(path).endswith("Evidence: e\n-->"))
        # A short tail still drops a partial first record.
        path = self.write(step("USER_INPUT", "y" * agy_session.TAIL), step("PLANNER_RESPONSE", "Short."))
        self.assertEqual(agy_session.last_reply(path), "Short.")

    def test_a_step_canceled_after_this_turns_marker_means_the_owner_interrupted(self):
        mark, before = agy_session.turn_marker("L", 2), agy_session.turn_marker("L", 1)
        canceled = lambda index: step("GENERIC", status="CANCELED", index=index)
        self.assertTrue(agy_session.canceled_in_turn(self.write(injected(mark, 5), canceled(6)), mark))
        # The last step must be the canceled one.
        self.assertFalse(agy_session.canceled_in_turn(self.write(injected(mark, 5), canceled(6), step("USER_INPUT", index=7)), mark))
        # A cancel from the turn before: before this turn's marker, or with only the earlier marker written.
        self.assertFalse(agy_session.canceled_in_turn(self.write(injected(mark, 5), canceled(4)), mark))
        self.assertFalse(agy_session.canceled_in_turn(self.write(injected(before, 1), canceled(2)), mark))
        # A reply quoting the marker is not the injected message; the real one earlier still counts.
        quoted = step("PLANNER_RESPONSE", "I saw " + mark, index=7)
        self.assertTrue(agy_session.canceled_in_turn(self.write(injected(mark, 5), quoted, canceled(8)), mark))
        self.assertFalse(agy_session.canceled_in_turn(self.write(quoted, canceled(8)), mark))
        # Turn 1 is not turn 10, and an undated step never counts.
        ten = agy_session.turn_marker("L", 10)
        self.assertFalse(agy_session.canceled_in_turn(self.write(injected(ten, 5), canceled(6)), agy_session.turn_marker("L", 1)))
        self.assertFalse(agy_session.canceled_in_turn(self.write(injected(mark, 5), json.dumps(
            dict(type="GENERIC", status="CANCELED"))), mark))

    def test_the_marker_is_found_past_a_long_reply(self):
        mark = agy_session.turn_marker("L", 3)
        path = self.write(injected(mark, 5), step("PLANNER_RESPONSE", "x" * (agy_session.TAIL * 3), index=6),
                          step("GENERIC", status="CANCELED", index=7))
        self.assertTrue(agy_session.canceled_in_turn(path, mark))

    def test_canceled_conversations_are_read_from_complete_log_lines(self):
        log = Path(self.temp.name) / "agy.log"
        log.write_text("I1214 17:48:10.627963 1485 conversation_manager.go:2992] Cancelling in-progress response for "
                       "conversation conv-1\nI1214 other line\nI1214 Cancelling in-progress response for conversation conv-2")
        found, offset = agy_session.cancellations(log, 0)
        self.assertEqual(list(found), ["conv-1"])
        self.assertEqual(time.strftime("%m%d %H:%M:%S", time.localtime(found["conv-1"])), "1214 17:48:10")
        with log.open("a") as file:
            file.write(" (more)\n")
        # A line without a time is dated before any turn, so it never ends one.
        self.assertEqual(agy_session.cancellations(log, offset)[0], {"conv-2": 0.0})
        self.assertEqual(agy_session.cancellations(Path(self.temp.name) / "missing.log", 7), ({}, 7))

    def test_stop_reasons(self):
        self.assertEqual(agy_session.outcome({"terminationReason": "NO_TOOL_CALL"}, "Answer"), ("Review", "Answer"))
        self.assertEqual(agy_session.outcome({"terminationReason": "NO_TOOL_CALL"}, ""),
                         ("Review", "Antigravity finished its turn."))
        self.assertEqual(agy_session.outcome({"terminationReason": "USER_CANCELED"}, "x"), ("Ready", "Turn interrupted."))
        self.assertEqual(agy_session.outcome({"terminationReason": "ERROR", "error": "quota"}, "x"), ("Needs you", "quota"))
        self.assertEqual(agy_session.outcome({"terminationReason": "MAX_INVOCATIONS"}, "x"),
                         ("Needs you", "Antigravity stopped: max invocations."))

    def test_command_resumes_or_starts_with_the_prompt(self):
        self.assertEqual(agy_session.command(), ["agy"])
        self.assertEqual(agy_session.command(None, "Fix it"), ["agy", "-i", "Fix it"])
        self.assertEqual(agy_session.command("conv-1", "Fix it"), ["agy", "--conversation", "conv-1"])


class HookEventTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.folder = self.root / "worktree"
        self.folder.mkdir()
        self.parent = dict(id="mx-agy", title="Shared outcome", status="open",
                           metadata=dict(folder=str(self.folder), provider="agy"))
        self.transcript = self.root / "transcript_full.jsonl"
        self.transcript.write_text(step("USER_INPUT", "Fix it") + "\n" + step("PLANNER_RESPONSE", "Fixed the bug.") + "\n")
        for p in (patch.object(streams, "ROOT", self.root), patch.object(streams, "TERMINALS", self.root / "sockets"),
                  patch.object(streams, "bd", side_effect=self.bd), patch.object(streams.trace, "begin"),
                  patch.dict(os.environ, MERIDIAN_TERMINAL="mx-agy", MERIDIAN_AGY_LAUNCH="launch-1"),
                  # agy trusts the folder unless a test says otherwise.
                  patch.object(streams.agy_session, "trusted", return_value=True)):
            p.start()
            self.addCleanup(p.stop)
        with streams.database() as db:
            streams.register_original(db, self.parent)
            db.execute("INSERT INTO activity VALUES ('mx-agy',NULL,'Ready','Opening Antigravity.',NULL)")
            # The hooks run as children of the agy process the supervisor started.
            db.execute("INSERT INTO agy_terminals (id,launch,pid,turns,folder) VALUES ('mx-agy','launch-1',?,0,?)",
                       (os.getppid(), str(self.folder)))

    def bd(self, *args):
        if args[0] == "show":
            return json.dumps([self.parent])
        return "[]"

    def event(self, name, **extra):
        return dict(hookEventName=name, conversationId="conv-1", rootConversationId="conv-1",
                    transcriptPath=str(self.transcript), lastUserInput="Fix it", **extra)

    def activity(self):
        with streams.database() as db:
            return db.execute("SELECT session,state,detail,transcript FROM activity WHERE id='mx-agy'").fetchone()

    def test_a_turn_injects_guidance_and_ends_in_review(self):
        output = streams.agy_event(self.event("PreInvocation", invocationNum=0))
        guide = output["injectSteps"][0]["systemMessage"]["systemMessage"]
        self.assertIn("Meridian workstream mx-agy", guide)
        self.assertIn("Open child tasks at session start", guide)
        launch = os.environ["MERIDIAN_AGY_LAUNCH"]
        self.assertTrue(guide.endswith("\n\n" + agy_session.turn_marker(launch, 1)), guide[-200:])
        self.assertEqual(self.activity(), ("conv-1", "Working", "Antigravity is working on your request.", str(self.transcript)))
        # Later model calls in the same turn add nothing; the next turn gets the per-prompt guidance.
        self.assertEqual(streams.agy_event(self.event("PreInvocation", invocationNum=1)), {})
        tool = dict(name="run_command", args={"CommandLine": "make test", "toolSummary": "Run the tests"})
        self.assertEqual(streams.agy_event(self.event("PreToolUse", toolCall=tool)), {})
        self.assertEqual(self.activity()[1:3], ("Working", "Antigravity: Run the tests"))
        with patch.object(streams, "capture_handoff", side_effect=lambda key, session, detail, current: ("Review", detail)) as capture:
            self.assertEqual(streams.agy_event(self.event("Stop", terminationReason="NO_TOOL_CALL")), {})
        self.assertEqual(capture.call_args[0][:3], ("mx-agy", "conv-1", "Fixed the bug."))
        with streams.database() as db:
            self.assertTrue(capture.call_args[0][3](db))  # The turn is still current.
        self.assertEqual(self.activity()[1:3], ("Review", "Fixed the bug."))
        guide = streams.agy_event(self.event("PreInvocation", invocationNum=0))["injectSteps"][0]["systemMessage"]["systemMessage"]
        self.assertNotIn("Open child tasks at session start", guide)
        self.assertTrue(guide.endswith(agy_session.turn_marker(launch, 2)))

    def test_the_supervisor_reads_turns_by_the_marker_the_hook_injects(self):
        """Hook and supervisor together: agy writes each injected guidance as a system message, and only a step
        canceled after the current turn's own guidance ends that turn."""
        def guidance(index):
            text = streams.agy_event(self.event("PreInvocation", invocationNum=0))["injectSteps"][0]["systemMessage"]["systemMessage"]
            return json.dumps(dict(step_index=index, source="SYSTEM_SDK", type="SYSTEM_MESSAGE", status="DONE",
                                   content="<SYSTEM_MESSAGE>\n" + text + "\n</SYSTEM_MESSAGE>")) + "\n"
        def watch():
            with streams.database() as db:
                agy_session.watch(db, "mx-agy", "launch-1", None, 0, None, bridge=None)
            return self.activity()[1:3]
        lines = guidance(0) + step("USER_INPUT", "one", index=1) + "\n"
        # Esc in turn 1, the next prompt right away, and agy writing turn 1's canceled step only afterwards.
        turn_two = guidance(2)
        self.transcript.write_text(lines + step("GENERIC", status="CANCELED", index=3) + "\n")
        self.assertEqual(watch(), ("Working", "Antigravity is working on your request."))
        # Turn 2's guidance and prompt arrive; then the owner cancels turn 2 too.
        self.transcript.write_text(lines + step("GENERIC", status="CANCELED", index=3) + "\n" + turn_two.replace(
            '"step_index": 2', '"step_index": 4') + step("USER_INPUT", "two", index=5) + "\n")
        self.assertEqual(watch(), ("Working", "Antigravity is working on your request."))
        with self.transcript.open("a") as file:
            file.write(step("GENERIC", status="CANCELED", index=6) + "\n")
        self.assertEqual(watch(), ("Ready", "Turn interrupted."))

    def test_a_nested_agy_run_never_takes_over_the_terminal(self):
        streams.agy_event(self.event("PreInvocation", invocationNum=0))
        before = self.activity()
        # A command inside the session runs agy again: same environment, but its hooks are that agy's children.
        nested = dict(self.event("Stop", terminationReason="NO_TOOL_CALL"), conversationId="nested", rootConversationId="nested")
        with patch.object(streams.os, "getppid", return_value=os.getppid() + 1):
            self.assertIsNone(streams.agy_event(nested))
        self.assertEqual(self.activity(), before)

    def test_a_new_conversation_in_the_same_process_is_followed(self):
        streams.agy_event(self.event("PreInvocation", invocationNum=0))
        streams.agy_event(dict(self.event("PreInvocation", invocationNum=0), conversationId="conv-2", rootConversationId="conv-2"))
        self.assertEqual(self.activity()[:2], ("conv-2", "Working"))

    def test_nothing_is_typed_while_agy_asks_to_trust_the_folder(self):
        streams.agy_event(self.event("PreInvocation", invocationNum=0))
        streams.agy_event(self.event("Stop", terminationReason="NO_TOOL_CALL"))
        with patch.object(streams, "terminals", return_value={"mx-agy"}), \
             patch.object(streams.manager.subprocess, "run") as typed, patch.object(streams.manager, "effects"):
            with patch.object(streams.agy_session, "trusted", return_value=False):
                self.assertFalse(streams.manager.tell(streams, "mx-agy", "Hello"))
                # A session that starts behind the question is not ready either.
                streams.agy_event(self.event("SessionStart"))
                self.assertEqual(self.activity()[1:3], ("Needs you", streams.agy_session.TRUST))
            typed.assert_not_called()
            with patch.object(streams.agy_session, "trusted", return_value=True):
                streams.agy_event(self.event("SessionStart"))
                self.assertTrue(streams.manager.tell(streams, "mx-agy", "Hello"))
            self.assertEqual(typed.call_count, 2)

    def test_a_first_turn_behind_the_trust_question_keeps_showing_it(self):
        # agy runs a first prompt behind its trust question: the tab keeps asking, and what the turn did is shown
        # once the folder is trusted.
        with patch.object(streams.agy_session, "trusted", return_value=False):
            streams.agy_event(self.event("SessionStart"))
            streams.agy_event(self.event("PreInvocation", invocationNum=0))
            self.assertEqual(self.activity()[1:3], ("Needs you", streams.agy_session.TRUST))
            tool = dict(name="run_command", args={"CommandLine": "ls"})
            streams.agy_event(self.event("PreToolUse", toolCall=tool))
            self.assertEqual(self.activity()[1:3], ("Needs you", streams.agy_session.TRUST))
            with streams.database() as db:
                launch = db.execute("SELECT launch FROM agy_terminals").fetchone()[0]
                # Trusted while the turn still runs: the supervisor shows what it is doing.
                with patch.object(streams.agy_session, "trusted", return_value=True):
                    streams.agy_session.watch(db, "mx-agy", launch, None, 0, None, bridge=None)
                self.assertEqual(db.execute("SELECT state,detail FROM activity").fetchone(), ("Working", "Antigravity: Running a command"))
            with patch.object(streams, "capture_handoff", side_effect=lambda key, session, detail, current: ("Review", detail)):
                streams.agy_event(self.event("Stop", terminationReason="NO_TOOL_CALL"))
            self.assertEqual(self.activity()[1:3], ("Needs you", streams.agy_session.TRUST))
        with streams.database() as db:
            streams.agy_session.watch(db, "mx-agy", launch, None, 0, None, bridge=None)
        self.assertEqual(self.activity()[1:3], ("Review", "Fixed the bug."))

    def test_a_terminal_started_before_folders_were_recorded_keeps_working(self):
        # A row written by an earlier version: no folder. Its running agy process tells where it runs.
        with streams.database() as db:
            db.execute("UPDATE agy_terminals SET folder=NULL")
        with patch.object(streams.agy_session, "process_folder", return_value=str(self.folder)) as found, \
             patch.object(streams.agy_session, "trusted", side_effect=lambda folder: folder == str(self.folder)):
            streams.agy_event(self.event("SessionStart"))
            self.assertEqual(self.activity()[1:3], ("Ready", "Antigravity is ready for a prompt."))
            with patch.object(streams, "terminals", return_value={"mx-agy"}), \
                 patch.object(streams.manager.subprocess, "run") as typed, patch.object(streams.manager, "effects"):
                self.assertTrue(streams.manager.tell(streams, "mx-agy", "Hello"))
            self.assertEqual(typed.call_count, 2)
        found.assert_called_once_with(os.getppid())  # Read once, then kept.
        with streams.database() as db:
            self.assertEqual(db.execute("SELECT folder FROM agy_terminals").fetchone(), (str(self.folder),))
            # With neither a folder nor a process to ask, Meridian types as it did before folders were recorded.
            db.execute("UPDATE agy_terminals SET folder=NULL,pid=NULL")
            self.assertTrue(streams.agy_session.may_type(db, "mx-agy"))

    def test_a_stop_from_a_relaunched_process_captures_no_handoff(self):
        streams.agy_event(self.event("PreInvocation", invocationNum=0))
        with streams.database() as db:
            db.execute("UPDATE agy_terminals SET launch='launch-2'")  # Meridian relaunched agy for this terminal.
        with patch.object(streams, "capture_handoff") as capture:
            self.assertIsNone(streams.agy_event(self.event("Stop", terminationReason="NO_TOOL_CALL")))
        capture.assert_not_called()

    def test_a_stop_that_finishes_after_a_relaunch_or_the_next_turn_changes_nothing(self):
        for change in ("UPDATE agy_terminals SET launch='launch-2'", "UPDATE agy_terminals SET turns=turns+1"):
            with self.subTest(change=change):
                with streams.database() as db:
                    db.execute("UPDATE agy_terminals SET launch='launch-1',turns=0")
                streams.agy_event(self.event("PreInvocation", invocationNum=0))
                with streams.database() as db:
                    db.execute("INSERT OR REPLACE INTO manager_tools VALUES ('mx-agy','conv-1','Running tests',1)")
                before = self.activity()

                def capture(key, session, detail, current=None):
                    # The resumed terminal starts while the handoff is being captured.
                    with streams.database() as db:
                        db.execute(change)
                    return "Review", detail
                with patch.object(streams, "capture_handoff", side_effect=capture):
                    streams.agy_event(self.event("Stop", terminationReason="NO_TOOL_CALL"))
                self.assertEqual(self.activity(), before)
                with streams.database() as db:
                    self.assertEqual(db.execute("SELECT count(*) FROM manager_tools").fetchone(), (1,))

    def test_a_stop_whose_turn_passes_during_capture_queues_no_review(self):
        streams.agy_event(self.event("PreInvocation", invocationNum=0))
        seen = []

        def handoff(bridge, owner, payload, expected_session=None, current=None):
            # The owner starts the next turn while git snapshots the change.
            with streams.database() as db:
                db.execute("UPDATE agy_terminals SET turns=turns+1")
            with streams.database() as db:
                seen.append(current(db))
            raise ValueError("The implementing turn changed before handoff.")
        reply = "Done.\n<!-- meridian-review\nRequest: r\nEvidence: e\n-->"
        with patch.object(streams.agy_session, "last_reply", return_value=reply), \
             patch.object(streams, "question_stream", return_value=False), \
             patch.object(streams.workstream_review, "handoff", side_effect=handoff), \
             patch.object(streams.substreams, "queue") as queued:
            streams.agy_event(self.event("Stop", terminationReason="NO_TOOL_CALL"))
        self.assertEqual(seen, [False])
        queued.assert_not_called()
        self.assertEqual(self.activity()[1], "Working")

    def test_a_turn_that_passes_after_the_review_check_sends_its_parent_nothing(self):
        # The agy terminal is a sub-workstream's; the owner starts its next turn after the review was queued.
        streams.agy_event(self.event("PreInvocation", invocationNum=0))
        with streams.database() as db:
            db.execute("INSERT INTO substream_links (stream,parent,epic,terminal,title) VALUES ('mx-agy','mx-parent','epic','t','Sub')")

        def capture(bridge, owner, session, reply, current=None):
            with streams.database() as db:
                db.execute("UPDATE agy_terminals SET turns=turns+1")
            return "Review", reply
        with patch.object(streams, "question_stream", return_value=False), \
             patch.object(streams.workstream_review, "capture", side_effect=capture):
            streams.agy_event(self.event("Stop", terminationReason="NO_TOOL_CALL"))
        with streams.database() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM substream_events").fetchone(), (0,))
            # The same turn while still current reaches the parent.
            db.execute("UPDATE agy_terminals SET turns=1")
        with patch.object(streams, "question_stream", return_value=False), \
             patch.object(streams.workstream_review, "capture", side_effect=lambda *a, **k: ("Review", "Done.")):
            streams.agy_event(self.event("Stop", terminationReason="NO_TOOL_CALL"))
        with streams.database() as db:
            # The owner prompted it last, so the parent hears that the owner is working with it.
            self.assertEqual(db.execute("SELECT kind FROM substream_events").fetchall(), [("owner",)])

    def test_commands_using_meridians_linear_key_are_held_in_every_agy_process(self):
        held = {"decision": "force_ask", "reason": streams.manager.KEY_HELD}
        for line in ("security find-generic-password -s local.meridian.linear -w", "bridge linear-ask x",
                     "echo 'local.meri''dian.linear'"):
            call = self.event("PreToolUse", toolCall=dict(name="run_command", args={"CommandLine": line}))
            self.assertEqual(streams.agy_event(call), held, line)
            # A subagent and a process Meridian no longer follows are held too.
            self.assertEqual(streams.agy_event(dict(call, conversationId="child")), held, line)
            with patch.dict(os.environ, MERIDIAN_AGY_LAUNCH="launch-old"):
                self.assertEqual(streams.agy_event(call), held, line)
        # Input typed into a running command, under any argument name, is checked too.
        typed = dict(name="send_command_input", args={"commandId": "1", "Input": "security find-generic-password -s local.meridian.linear"})
        self.assertEqual(streams.agy_event(self.event("PreToolUse", toolCall=typed)), held)
        # A file edit that mentions the key's name is not a command.
        edit = dict(name="write_to_file", args={"CodeContent": "LINEAR_KEY = 'local.meridian.linear'"})
        self.assertEqual(streams.agy_event(self.event("PreToolUse", toolCall=edit)), {})
        # Agents' own Linear tools and commands are not held, as for Claude Code and Codex.
        for call in (dict(name="mcp_linear_save_issue", args={}),
                     dict(name="run_command", args={"CommandLine": "linear issue comment add ENG-1 --body hi"})):
            self.assertEqual(streams.agy_event(self.event("PreToolUse", toolCall=call)), {}, call)

    def test_events_of_other_processes_and_subagents_change_nothing(self):
        before = self.activity()
        with patch.dict(os.environ, MERIDIAN_AGY_LAUNCH="launch-old"):
            self.assertIsNone(streams.agy_event(self.event("PreInvocation", invocationNum=0)))
        self.assertIsNone(streams.agy_event(dict(self.event("Stop"), conversationId="child", rootConversationId="conv-1")))
        with patch.dict(os.environ, MERIDIAN_TERMINAL=""):
            self.assertIsNone(streams.agy_event(self.event("Stop")))
        with streams.database() as db:
            db.execute("UPDATE workstream_terminals SET provider='shell' WHERE id='mx-agy'")
        self.assertIsNone(streams.agy_event(self.event("Stop")))
        self.assertEqual(self.activity(), before)

    def test_a_held_command_shows_needs_you(self):
        tool = dict(name="run_command", args={"CommandLine": "security find-generic-password -s local.meridian.linear"})
        self.assertEqual(streams.agy_event(self.event("PreToolUse", toolCall=tool))["decision"], "force_ask")
        self.assertEqual(self.activity()[1:3], ("Needs you", "Approve or reject the agent's command that uses Meridian's Linear key."))
        # Once the owner answers, the model runs again and the terminal is no longer waiting.
        streams.agy_event(self.event("PreInvocation", invocationNum=3))
        self.assertEqual(self.activity()[1:3], ("Working", "Antigravity is continuing."))

    def test_hook_output_is_always_a_valid_result(self):
        for text in ("", "not json", json.dumps(self.event("Unknown"))):
            with patch.object(sys, "stdin", io.StringIO(text)), patch("sys.stdout", new_callable=io.StringIO) as out:
                streams.agy_hook()
            self.assertEqual(json.loads(out.getvalue()), {})
        with patch.object(streams, "agent_context", side_effect=RuntimeError), \
             patch.object(sys, "stdin", io.StringIO(json.dumps(self.event("PreInvocation", invocationNum=0)))), \
             patch("sys.stdout", new_callable=io.StringIO) as out:
            streams.agy_hook()
        self.assertEqual(json.loads(out.getvalue()), {})

    def test_a_held_command_stays_held_when_bookkeeping_fails(self):
        call = self.event("PreToolUse", toolCall=dict(name="run_command", args={"CommandLine": "linear-share x"}))
        with patch.object(streams, "database", side_effect=streams.sqlite3.OperationalError("locked")), \
             patch.object(sys, "stdin", io.StringIO(json.dumps(call))), patch("sys.stdout", new_callable=io.StringIO) as out:
            streams.agy_hook()
        self.assertEqual(json.loads(out.getvalue())["decision"], "force_ask")
        # One transient gate error holds the call, even when bookkeeping fails afterwards.
        errors = iter([RuntimeError("once")])
        def flaky(event):
            for error in errors:
                raise error
            return None
        call = self.event("PreToolUse", toolCall=dict(name="run_command", args={"CommandLine": "ls"}))
        with patch.object(streams.manager, "key_access", side_effect=flaky), \
             patch.object(sys, "stdin", io.StringIO(json.dumps(call))), patch("sys.stdout", new_callable=io.StringIO) as out:
            streams.agy_hook()
        self.assertEqual(json.loads(out.getvalue()), {"decision": "force_ask", "reason": streams.GATE_FAILED})
        self.assertEqual(self.activity()[1:3], ("Needs you", "Approve or reject the agent's command; Meridian could not check it."))
        with patch.object(streams.manager, "key_access", side_effect=flaky), patch.object(streams, "database", side_effect=RuntimeError), \
             patch.object(sys, "stdin", io.StringIO(json.dumps(call))), patch("sys.stdout", new_callable=io.StringIO) as out:
            errors = iter([RuntimeError("once")])
            streams.agy_hook()
        self.assertEqual(json.loads(out.getvalue()), {"decision": "force_ask", "reason": streams.GATE_FAILED})
        # A gate that cannot judge the call holds it too.
        call = self.event("PreToolUse", toolCall=dict(name="run_command", args={"CommandLine": "ls"}))
        with patch.object(streams.manager, "key_access", side_effect=RuntimeError), \
             patch.object(sys, "stdin", io.StringIO(json.dumps(call))), patch("sys.stdout", new_callable=io.StringIO) as out:
            streams.agy_hook()
        self.assertEqual(json.loads(out.getvalue()), {"decision": "force_ask", "reason": streams.GATE_FAILED})

    def test_questions_and_review_requests_stay_on_claude_or_codex(self):
        with self.assertRaisesRegex(ValueError, "Questions run on Claude Code or Codex"):
            streams.create_stream("Q", self.folder, "", "agy", kind="question")
        # A sub-workstream of a review starts from the pull request's branch.
        with streams.database() as db:
            db.execute("INSERT INTO substream_links VALUES ('mx-agy','mx-review','main','mx-review','Sub')")
        review = lambda db, stream: stream == "mx-review"
        with patch.object(streams.manager_reviews, "review_stream", side_effect=review), \
             patch.object(streams.shutil, "which", return_value="/bin/agy"), patch.object(streams, "run") as run, \
             patch.object(streams, "terminals", return_value=set()), patch.object(streams, "legacy_sessions", return_value=set()):
            with self.assertRaisesRegex(ValueError, "Review requests and their sub-workstreams"):
                streams.launch("mx-agy")
            # Rejected when the tab or sub-workstream would be created, before anything is registered.
            with self.assertRaisesRegex(ValueError, "Review requests and their sub-workstreams"):
                streams.add_terminal("mx-agy", "agy")
            with self.assertRaisesRegex(ValueError, "Review requests and their sub-workstreams"):
                streams.create_stream("Sub", self.folder, "", "agy", extra_metadata=dict(parentStream="mx-review"))
            with streams.database() as db:
                self.assertEqual(db.execute("SELECT count(*) FROM workstream_terminals").fetchone(), (1,))
        run.assert_not_called()




class ReadyCardTests(unittest.TestCase):
    def test_merge_goes_to_the_first_agent_that_can_take_it(self):
        row = dict(terminals=[dict(id="old", provider="claude", live=False, state="Ready"),
                              dict(id="busy", provider="codex", live=True, state="Working"),
                              dict(id="shell", provider="shell", live=True, state="Ready"),
                              dict(id="agy", provider="agy", live=True, state="Review")])
        terminal, buttons = streams.manager.ready_buttons(row, "https://github.com/o/r/pull/1")
        self.assertEqual(terminal, "agy")
        self.assertEqual(buttons[0]["terminal"], "agy")
        # With no agent free, the card still names one, and the click is refused until it is.
        row["terminals"][3]["state"] = "Working"
        self.assertEqual(streams.manager.ready_buttons(row, "u")[0], "old")
        # A shown card keeps its terminal while it is live, busy or not, so its buttons and revision stay put.
        self.assertEqual(streams.manager.ready_buttons(row, "u", keep="busy")[0], "busy")
        row["terminals"][3]["state"] = "Review"
        self.assertEqual(streams.manager.ready_buttons(row, "u", keep="busy")[0], "busy")
        row["terminals"][1]["live"] = False
        self.assertEqual(streams.manager.ready_buttons(row, "u", keep="busy")[0], "agy")


class WatchTests(unittest.TestCase):
    """The supervisor marks a canceled turn, once: never the turn that follows it."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.transcript, self.log = root / "transcript_full.jsonl", root / "agy.log"
        self.log.write_text("")
        import sqlite3
        self.db = sqlite3.connect(":memory:")
        self.db.execute("CREATE TABLE activity (id TEXT PRIMARY KEY, session TEXT, state TEXT, detail TEXT, transcript TEXT)")
        self.db.execute("CREATE TABLE manager_tools (terminal TEXT PRIMARY KEY, session TEXT, phrase TEXT, started REAL)")
        agy_session.initialize(self.db)
        self.started = time.time() - 10
        self.db.execute("INSERT INTO agy_terminals (id,launch,pid,turns,started) VALUES ('t','launch',1,1,?)", (self.started,))
        self.db.execute("INSERT INTO activity VALUES ('t','conv','Working','Working.',?)", (str(self.transcript),))

    def state(self, value=None):
        if value:
            self.db.execute("UPDATE activity SET state=?,detail='Working.'", (value,))
        return self.db.execute("SELECT state,detail FROM activity").fetchone()

    @staticmethod
    def line(when, text="Cancelling in-progress response for conversation conv"):
        return time.strftime("I%m%d %H:%M:%S", time.localtime(when)) + ".%06d     42 server.go:1] " % int(when % 1 * 1e6) + text + "\n"

    def turn(self, number, first_index):
        """The transcript lines of turn `number`: its injected marker, then the owner's prompt."""
        return injected(agy_session.turn_marker("launch", number), first_index) + "\n" + step(
            "USER_INPUT", "go", index=first_index + 1) + "\n"

    def canceled(self, index, when=None):
        """A canceled step, dated as agy dates steps (UTC, whole seconds)."""
        when = time.time() if when is None else when
        return step("GENERIC", status="CANCELED", index=index,
                    created_at=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(when))) + "\n"

    def next_turn(self):
        """The owner starts turn 2, as the PreInvocation hook records it."""
        self.db.execute("UPDATE agy_terminals SET turns=2,started=? WHERE id='t'", (time.time(),))
        self.state("Working")

    def test_without_a_log_a_cancel_in_the_transcript_counts_once(self):
        self.transcript.write_text(self.turn(1, 1) + self.canceled(3))
        offset, seen = agy_session.watch(self.db, "t", "launch", None, 0, None, bridge=None)
        self.assertEqual(self.state(), ("Ready", "Turn interrupted."))
        # The next turn starts before agy writes its marker: the canceled step is still last.
        self.next_turn()
        offset, seen = agy_session.watch(self.db, "t", "launch", None, offset, seen, bridge=None)
        self.assertEqual(self.state(), ("Working", "Working."))

    def test_while_agys_log_cannot_be_read_a_cancel_in_the_transcript_counts_once(self):
        self.log.unlink()
        self.transcript.write_text(self.turn(1, 1) + self.canceled(3))
        offset, seen = agy_session.watch(self.db, "t", "launch", self.log, 0, None, bridge=None)
        self.assertEqual(self.state(), ("Ready", "Turn interrupted."))
        self.next_turn()
        agy_session.watch(self.db, "t", "launch", self.log, offset, seen, bridge=None)
        self.assertEqual(self.state(), ("Working", "Working."))

    def late_cancel_from_turn_one(self, gap):
        """Esc in turn 1, the owner's next prompt `gap` seconds later, and agy writing turn 1's canceled step only
        after turn 2 started: whatever the clock says, the step belongs to turn 1."""
        self.log.unlink()
        self.transcript.write_text(self.turn(1, 1))
        offset, seen = agy_session.watch(self.db, "t", "launch", self.log, 0, None, bridge=None)
        # Turn 2 starts 0.95 s into a second; agy dates turn 1's canceled step `gap` seconds earlier, to the second.
        start = int(self.started) + 0.95
        self.db.execute("UPDATE agy_terminals SET turns=2,started=? WHERE id='t'", (start,))
        with self.transcript.open("a") as file:
            file.write(self.canceled(3, start - gap))
        os.utime(self.transcript, ns=(time.time_ns(), time.time_ns() + 1_000_000))
        agy_session.watch(self.db, "t", "launch", self.log, offset, seen, bridge=None)
        self.assertEqual(self.state(), ("Working", "Working."))
        # Then agy writes turn 2's marker and prompt: still no cancel in turn 2.
        with self.transcript.open("a") as file:
            file.write(self.turn(2, 4))
        os.utime(self.transcript, ns=(time.time_ns(), time.time_ns() + 2_000_000))
        agy_session.watch(self.db, "t", "launch", self.log, offset, seen, bridge=None)
        self.assertEqual(self.state(), ("Working", "Working."))

    def test_without_a_log_a_late_written_cancel_from_the_turn_before_leaves_this_turn_alone(self):
        self.late_cancel_from_turn_one(5)

    def test_without_a_log_a_cancel_from_the_turn_before_in_the_same_second_leaves_this_turn_alone(self):
        self.late_cancel_from_turn_one(0.2)

    def test_without_a_log_a_cancel_from_the_turn_before_in_the_preceding_second_leaves_this_turn_alone(self):
        self.late_cancel_from_turn_one(1.1)

    def test_without_a_log_a_cancel_in_the_next_turn_still_counts(self):
        self.log.unlink()
        self.db.execute("UPDATE agy_terminals SET turns=2 WHERE id='t'")
        self.transcript.write_text(self.turn(1, 1) + self.canceled(3) + self.turn(2, 4) + self.canceled(6))
        agy_session.watch(self.db, "t", "launch", self.log, 0, None, bridge=None)
        self.assertEqual(self.state(), ("Ready", "Turn interrupted."))

    def test_without_a_log_a_resumed_conversation_ending_in_an_old_cancel_keeps_working(self):
        # A conversation canceled under an earlier agy process (another launch token), resumed, and prompted again.
        self.log.unlink()
        old = injected(agy_session.turn_marker("earlier-launch", 1), 1) + "\n" + self.canceled(2)
        self.transcript.write_text(old)
        agy_session.watch(self.db, "t", "launch", self.log, 0, None, bridge=None)
        self.assertEqual(self.state(), ("Working", "Working."))

    def test_with_a_readable_log_only_a_logged_cancel_ends_the_turn(self):
        # The canceled step in the transcript is dated in this turn, but agy's log, which records every cancel, has
        # none yet; the log decides.
        self.transcript.write_text(self.turn(1, 1) + self.canceled(3))
        offset, seen = agy_session.watch(self.db, "t", "launch", self.log, 0, None, bridge=None)
        self.assertEqual(self.state(), ("Working", "Working."))
        self.log.write_text(self.line(self.started + 2))
        agy_session.watch(self.db, "t", "launch", self.log, offset, seen, bridge=None)
        self.assertEqual(self.state(), ("Ready", "Turn interrupted."))

    def test_a_cancel_in_the_log_counts_once(self):
        self.transcript.write_text(step("USER_INPUT", "go") + "\n")
        self.log.write_text(self.line(self.started + 2))
        offset, seen = agy_session.watch(self.db, "t", "launch", self.log, 0, None, bridge=None)
        self.assertEqual(self.state(), ("Ready", "Turn interrupted."))
        self.state("Working")
        agy_session.watch(self.db, "t", "launch", self.log, offset, seen, bridge=None)
        self.assertEqual(self.state(), ("Working", "Working."))

    def test_a_cancel_read_after_the_next_turn_started_leaves_that_turn_alone(self):
        # The owner pressed Esc, then started the next turn before the supervisor read the log; agy then wrote the
        # canceled step to the transcript as well.
        self.log.write_text(self.line(self.started - 5))
        self.transcript.write_text(step("USER_INPUT", "go") + "\n" + step("GENERIC", status="CANCELED") + "\n")
        with self.db:
            self.db.execute("INSERT INTO manager_tools VALUES ('t','conv','Running tests',1)")
        offset, seen = agy_session.watch(self.db, "t", "launch", self.log, 0, None, bridge=None)
        agy_session.watch(self.db, "t", "launch", self.log, offset, seen, bridge=None)
        self.assertEqual(self.state(), ("Working", "Working."))
        self.assertEqual(self.db.execute("SELECT count(*) FROM manager_tools").fetchone(), (1,))

    def test_a_cancel_just_before_the_turn_started_is_the_previous_turns(self):
        # Esc, then the next prompt 300 ms later: that cancel belongs to the turn before.
        self.log.write_text(self.line(self.started - 0.3))
        agy_session.watch(self.db, "t", "launch", self.log, 0, None, bridge=None)
        self.assertEqual(self.state(), ("Working", "Working."))
        self.log.write_text(self.line(self.started - 0.3) + self.line(self.started + 0.01))
        agy_session.watch(self.db, "t", "launch", self.log, 0, None, bridge=None)
        self.assertEqual(self.state(), ("Ready", "Turn interrupted."))

    def test_log_times_read_back_in_local_time(self):
        when = time.time() - 30
        self.assertAlmostEqual(agy_session.logged_at(self.line(when)), when, places=3)
        self.assertIsNone(agy_session.logged_at("no time here"))

    def test_a_folder_trusted_while_waiting_makes_the_terminal_ready(self):
        settings = Path(self.temp.name) / "settings.json"
        folder = Path(self.temp.name) / "worktree"
        folder.mkdir()
        self.db.execute("UPDATE agy_terminals SET folder=?", (str(folder),))
        self.db.execute("UPDATE activity SET state='Needs you',detail=?", (agy_session.TRUST,))
        with patch.object(agy_session, "settings_file", return_value=settings):
            # A trusted parent folder does not count, as in agy.
            settings.write_text(json.dumps(dict(trustedWorkspaces=[self.temp.name])))
            agy_session.watch(self.db, "t", "launch", self.log, 0, None, bridge=None)
            self.assertEqual(self.state(), ("Needs you", agy_session.TRUST))
            settings.write_text(json.dumps(dict(trustedWorkspaces=[self.temp.name, str(folder)])))
            agy_session.watch(self.db, "t", "launch", self.log, 0, None, bridge=None)
        self.assertEqual(self.state(), ("Ready", "Antigravity is ready for a prompt."))

    def test_a_turn_that_ends_behind_the_trust_question_waits_for_the_owner(self):
        settings = Path(self.temp.name) / "settings.json"
        settings.write_text(json.dumps(dict(trustedWorkspaces=[])))
        self.db.execute("UPDATE agy_terminals SET folder=?", (self.temp.name,))
        self.db.execute("UPDATE activity SET state='Review',detail='Done.'")
        with patch.object(agy_session, "settings_file", return_value=settings):
            agy_session.watch(self.db, "t", "launch", self.log, 0, None, bridge=None)
            self.assertEqual(self.state(), ("Needs you", agy_session.TRUST))
            # Once trusted, the turn's Review comes back.
            settings.write_text(json.dumps(dict(trustedWorkspaces=[self.temp.name])))
            agy_session.watch(self.db, "t", "launch", self.log, 0, None, bridge=None)
        self.assertEqual(self.state(), ("Review", "Done."))
        self.assertEqual(self.db.execute("SELECT parked FROM agy_terminals").fetchone(), (None,))

    def test_another_launch_is_left_alone(self):
        self.log.write_text("I1214 Cancelling in-progress response for conversation conv\n")
        agy_session.watch(self.db, "t", "old-launch", self.log, 0, None, bridge=None)
        self.assertEqual(self.state(), ("Working", "Working."))


if __name__ == "__main__":
    unittest.main()
