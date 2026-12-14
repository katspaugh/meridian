"""Antigravity CLI terminals: hook installation, hook events and transcripts; never start a real agent."""
import io
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "Sources"))
with tempfile.TemporaryDirectory() as home:
    with patch.dict(os.environ, MERIDIAN_HOME=home):
        import streams
import agy_session


def step(kind, content="", status="DONE", **extra):
    return json.dumps(dict(step_index=0, source="MODEL", type=kind, status=status, content=content, **extra))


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

    def test_a_canceled_last_step_means_the_owner_interrupted(self):
        self.assertTrue(agy_session.interrupted(self.write(step("PLANNER_RESPONSE", "x"), step("GENERIC", status="CANCELED"))))
        self.assertFalse(agy_session.interrupted(self.write(step("GENERIC", status="CANCELED"), step("USER_INPUT", "next"))))

    def test_canceled_conversations_are_read_from_complete_log_lines(self):
        log = Path(self.temp.name) / "agy.log"
        log.write_text("I1214 17:48:10.627963 1485 conversation_manager.go:2992] Cancelling in-progress response for "
                       "conversation conv-1\nI1214 other line\nI1214 Cancelling in-progress response for conversation conv-2")
        found, offset = agy_session.cancellations(log, 0)
        self.assertEqual(found, {"conv-1"})
        with log.open("a") as file:
            file.write(" (more)\n")
        self.assertEqual(agy_session.cancellations(log, offset)[0], {"conv-2"})
        self.assertEqual(agy_session.cancellations(Path(self.temp.name) / "missing.log", 7), (set(), 7))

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
                  patch.dict(os.environ, MERIDIAN_TERMINAL="mx-agy", MERIDIAN_AGY_LAUNCH="launch-1")):
            p.start()
            self.addCleanup(p.stop)
        with streams.database() as db:
            streams.register_original(db, self.parent)
            db.execute("INSERT INTO activity VALUES ('mx-agy',NULL,'Ready','Opening Antigravity.',NULL)")
            # The hooks run as children of the agy process the supervisor started.
            db.execute("INSERT INTO agy_terminals VALUES ('mx-agy','launch-1',?,0)", (os.getppid(),))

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
        self.assertEqual(self.activity(), ("conv-1", "Working", "Antigravity is working on your request.", str(self.transcript)))
        # Later model calls in the same turn add nothing; the next turn gets the per-prompt guidance.
        self.assertEqual(streams.agy_event(self.event("PreInvocation", invocationNum=1)), {})
        tool = dict(name="run_command", args={"CommandLine": "make test", "toolSummary": "Run the tests"})
        self.assertEqual(streams.agy_event(self.event("PreToolUse", toolCall=tool)), {})
        self.assertEqual(self.activity()[1:3], ("Working", "Antigravity: Run the tests"))
        with patch.object(streams, "capture_handoff", side_effect=lambda key, session, detail: ("Review", detail)) as capture:
            self.assertEqual(streams.agy_event(self.event("Stop", terminationReason="NO_TOOL_CALL")), {})
        capture.assert_called_once_with("mx-agy", "conv-1", "Fixed the bug.")
        self.assertEqual(self.activity()[1:3], ("Review", "Fixed the bug."))
        guide = streams.agy_event(self.event("PreInvocation", invocationNum=0))["injectSteps"][0]["systemMessage"]["systemMessage"]
        self.assertNotIn("Open child tasks at session start", guide)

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

    def test_a_stop_that_finishes_after_a_relaunch_or_the_next_turn_changes_nothing(self):
        for change in ("UPDATE agy_terminals SET launch='launch-2'", "UPDATE agy_terminals SET turns=turns+1"):
            with self.subTest(change=change):
                with streams.database() as db:
                    db.execute("UPDATE agy_terminals SET launch='launch-1',turns=0")
                streams.agy_event(self.event("PreInvocation", invocationNum=0))
                with streams.database() as db:
                    db.execute("INSERT OR REPLACE INTO manager_tools VALUES ('mx-agy','conv-1','Running tests',1)")
                before = self.activity()

                def capture(key, session, detail):
                    # The resumed terminal starts while the handoff is being captured.
                    with streams.database() as db:
                        db.execute(change)
                    return "Review", detail
                with patch.object(streams, "capture_handoff", side_effect=capture):
                    streams.agy_event(self.event("Stop", terminationReason="NO_TOOL_CALL"))
                self.assertEqual(self.activity(), before)
                with streams.database() as db:
                    self.assertEqual(db.execute("SELECT count(*) FROM manager_tools").fetchone(), (1,))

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


if __name__ == "__main__":
    unittest.main()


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
        self.db.execute("INSERT INTO agy_terminals VALUES ('t','launch',1,1)")
        self.db.execute("INSERT INTO activity VALUES ('t','conv','Working','Working.',?)", (str(self.transcript),))

    def state(self, value=None):
        if value:
            self.db.execute("UPDATE activity SET state=?,detail='Working.'", (value,))
        return self.db.execute("SELECT state,detail FROM activity").fetchone()

    def test_a_cancel_in_the_transcript_counts_once(self):
        self.transcript.write_text(step("USER_INPUT", "go") + "\n" + step("GENERIC", status="CANCELED") + "\n")
        offset, seen = agy_session.watch(self.db, "t", "launch", self.log, 0, None)
        self.assertEqual(self.state(), ("Ready", "Turn interrupted."))
        # The next turn starts before agy writes its prompt: the canceled step is still last.
        self.state("Working")
        offset, seen = agy_session.watch(self.db, "t", "launch", self.log, offset, seen)
        self.assertEqual(self.state(), ("Working", "Working."))

    def test_a_cancel_in_the_log_counts_once(self):
        self.transcript.write_text(step("USER_INPUT", "go") + "\n")
        self.log.write_text("I1214 Cancelling in-progress response for conversation conv\n")
        offset, seen = agy_session.watch(self.db, "t", "launch", self.log, 0, None)
        self.assertEqual(self.state(), ("Ready", "Turn interrupted."))
        self.state("Working")
        agy_session.watch(self.db, "t", "launch", self.log, offset, seen)
        self.assertEqual(self.state(), ("Working", "Working."))

    def test_another_launch_is_left_alone(self):
        self.log.write_text("I1214 Cancelling in-progress response for conversation conv\n")
        agy_session.watch(self.db, "t", "old-launch", self.log, 0, None)
        self.assertEqual(self.state(), ("Working", "Working."))
