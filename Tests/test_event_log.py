import contextlib
from datetime import datetime, timedelta, timezone
import io
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "Sources"))
import event_log
import streams


class EventLogCase(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        for item in (patch.object(streams, "ROOT", self.root), patch.object(streams, "TERMINALS", self.root / "sockets"),
                     patch.object(streams.manager, "review", lambda *a: self.outcome),
                     patch.object(streams.checkpoints, "boundary"), patch.object(streams, "agent_context", return_value=""),
                     patch.dict(os.environ)):
            item.start()
            self.addCleanup(item.stop)
        os.environ.pop("MERIDIAN_EVENT_LOG", None)
        self.outcome = streams.manager.NOTHING
        with streams.database() as db:
            db.execute("INSERT INTO workstream_terminals VALUES ('t-1','t-1','claude','Claude')")
            db.execute("INSERT INTO activity VALUES ('t-1','s','Ready','Claude is ready for a prompt.',NULL)")

    def hook(self, mode="", **event):
        out = io.StringIO()
        with patch.object(sys, "stdin", io.StringIO(json.dumps(dict(dict(session_id="s"), **event)))), \
             contextlib.redirect_stdout(out):
            streams.hook("t-1", "s", mode)
        return out.getvalue()

    def lines(self):
        return [json.loads(line) for path in sorted((self.root / "events").glob("*.jsonl"))
                for line in path.read_text().splitlines()]


class EventLogTests(EventLogCase):
    def test_a_hook_leaves_the_event_and_both_sides(self):
        self.hook(hook_event_name="PermissionRequest", tool_name="Bash", tool_input={"command": "ls"}, cwd="/private")
        line, = self.lines()
        self.assertEqual((line["version"], line["provider"], line["terminal"], line["session"]), (2, "claude", "t-1", "s"))
        self.assertEqual(line["event"], {"hook_event_name": "PermissionRequest", "session_id": "s", "tool_name": "Bash",
                                         "tool_input": {}})
        self.assertEqual(line["before"]["activity"], ["s", "Ready", "Claude is ready for a prompt.", None])
        self.assertEqual(line["after"]["activity"], ["s", "Needs you", "Permission requested for Bash.", None])
        self.assertEqual(line["after"]["reason"], ["Permission requested for Bash.", "permission"])
        self.assertEqual(line["decision"], {"state": None, "detail": None, "output": None})
        self.assertNotIn("failed", line)

    def test_an_event_of_another_conversation_leaves_no_line(self):
        # After /clear Claude keeps its hook command, with the first session's id, and sends the new one's.
        for name in ("PreToolUse", "Stop", "SessionStart"):
            self.hook(hook_event_name=name, tool_name="Bash", session_id="another")
        self.assertEqual(self.lines(), [])

    def test_commands_and_contents_are_left_out(self):
        for name in ("PreToolUse", "PermissionRequest", "PostToolUse"):
            self.hook(hook_event_name=name, tool_name="Bash", tool_response="s3cret",
                      tool_input={"command": "curl -H 'Authorization: s3cret'", "description": "Call the service"})
        self.hook(hook_event_name="PreToolUse", tool_name="Write",
                  tool_input={"file_path": "/private/s3cret/note.txt", "content": "s3cret"})
        self.hook(hook_event_name="PreToolUse", tool_name="Odd", tool_input="s3cret")
        inputs = [line["event"]["tool_input"] for line in self.lines()]
        self.assertEqual(inputs, [{"description": "Call the service"}] * 3 + [{"file_path": "note.txt"}, {}])
        self.assertNotIn("s3cret", "".join(p.read_text() for p in (self.root / "events").iterdir()))

    def test_only_an_interrupt_keeps_its_reason(self):
        for name in ("Interrupt", "PermissionDenied"):
            self.hook(hook_event_name=name, reason="permission_denied", source="user", via="terminal")
        self.assertEqual([line["event"] for line in self.lines()], [
            {"hook_event_name": "Interrupt", "session_id": "s", "reason": "permission_denied"},
            {"hook_event_name": "PermissionDenied", "session_id": "s"}])

    def test_only_a_session_start_keeps_its_source(self):
        for name in ("SessionStart", "UserPromptSubmit"):
            self.hook(hook_event_name=name, source="compact", model="private")
        self.assertEqual([line["event"] for line in self.lines()], [
            {"hook_event_name": "SessionStart", "session_id": "s", "source": "compact"},
            {"hook_event_name": "UserPromptSubmit", "session_id": "s"}])

    def test_a_session_start_keeps_only_a_known_source(self):
        known = ["startup", "resume", "clear", "compact"]
        for source in (*known, "private", "", None, 1, ["compact"], {"compact": "private"}):
            self.hook(hook_event_name="SessionStart", source=source)
        self.assertEqual([line["event"].get("source", "left out") for line in self.lines()], known + ["left out"] * 6)

    def test_antigravity_commands_are_left_out(self):
        os.environ["MERIDIAN_TERMINAL"] = "t-1"
        event = dict(hookEventName="PreToolUse", conversationId="c",
                     toolCall=dict(name="run_command", args=dict(CommandLine="echo s3cret", toolSummary="Greeting")))
        with patch.object(sys, "stdin", io.StringIO(json.dumps(event))), contextlib.redirect_stdout(io.StringIO()), \
             patch.object(streams, "agy_event", return_value={}):
            streams.agy_hook()
        line, = self.lines()
        self.assertEqual(line["event"]["toolCall"], {"name": "run_command", "args": {"toolSummary": "Greeting"}})

    def test_a_decision_taken_elsewhere_is_noted(self):
        self.outcome = streams.manager.Outcome({"decision": "block"}, "Working", "Asked to go on.")
        self.hook(hook_event_name="Stop", last_assistant_message="Done.")
        line, = self.lines()
        self.assertEqual(line["decision"], {"state": "Working", "detail": "Asked to go on.", "output": {"decision": "block"}})
        self.outcome = streams.manager.NOTHING
        with patch.object(streams, "_capture_handoff", return_value=("Review", "Done.")):
            self.hook(hook_event_name="Stop", last_assistant_message="Done.")
        self.assertEqual(self.lines()[1]["handoff"], {"state": "Review", "detail": "Done.", "output": None})

    def test_a_subagents_row_is_kept(self):
        self.hook(hook_event_name="SubagentStart", agent_id="a1", agent_type="Explore")
        line, = self.lines()
        self.assertIsNone(line["before"]["agent"])
        self.assertEqual(line["after"]["agent"], ["Explore", "Working", None, None])

    def test_a_refused_call_opens_no_database(self):
        with patch.object(streams, "database", side_effect=AssertionError("opened")):
            out = self.hook("question", hook_event_name="PreToolUse", tool_name="Write", tool_input={"file_path": "/x"})
        self.assertIn("deny", out)
        line, = self.lines()
        self.assertEqual(line["decision"]["output"], event_log.shorten(json.loads(out), event_log.OUTPUT_LIMIT))
        self.assertNotIn("before", line)

    def test_only_the_start_of_an_answer_is_kept(self):
        """An answer can hold the project's rules or another agent's report. The reducer reads how its reason begins."""
        answer = {"decision": "block", "reason": "r" * 101, "hookSpecificOutput": {"additionalContext": "c" * 5000}}
        with event_log.Entry(streams, "claude", "t-1", "s", {}, event_log.CLAUDE) as entry:
            event_log.decided("Working", "d" * 200, answer)
        entry.gate(answer)
        for line in self.lines():
            self.assertEqual(line["decision"]["output"], {"decision": "block", "reason": "r" * 100 + "…[cut]",
                                                          "hookSpecificOutput": {"additionalContext": "c" * 100 + "…[cut]"}})
        self.assertEqual(self.lines()[0]["decision"]["detail"], "d" * 200)

    def test_only_the_owner_reads_it_and_long_texts_are_cut(self):
        self.hook(hook_event_name="Notification", message="x" * 10_000)
        path, = (self.root / "events").iterdir()
        self.assertEqual((path.stat().st_mode & 0o777, path.parent.stat().st_mode & 0o777), (0o600, 0o700))
        self.assertEqual(self.lines()[0]["event"]["message"], "x" * event_log.TEXT_LIMIT + "…[cut]")

    def test_old_days_go_and_a_full_day_stops(self):
        folder = self.root / "events"
        folder.mkdir()
        today = datetime.now(timezone.utc).date()
        for days in (event_log.KEEP_DAYS + 1, event_log.KEEP_DAYS):
            (folder / f"{today - timedelta(days=days)}.jsonl").write_text("{}\n")
        (folder / "notes.jsonl").write_text("{}\n")
        event_log.write(self.root, {"a": 1})
        self.assertEqual({p.name for p in folder.iterdir()},
                         {f"{today - timedelta(days=event_log.KEEP_DAYS)}.jsonl", "notes.jsonl", f"{today}.jsonl"})
        with patch.object(event_log, "DAY_LIMIT", 10):
            event_log.write(self.root, {"a": 2})
        self.assertEqual((folder / f"{today}.jsonl").read_text(), '{"a":1}\n')

    def test_a_folder_that_cannot_be_written_changes_nothing(self):
        (self.root / "events").write_text("in the way")
        self.hook(hook_event_name="UserPromptSubmit", prompt="Go")
        with streams.database() as db:
            self.assertEqual(db.execute("SELECT state FROM activity").fetchone(), ("Working",))

    def test_an_opencode_event_leaves_a_line(self):
        message = dict(state="Working", detail="Busy", prompt="private", failed=False)
        with patch.object(sys, "stdin", io.StringIO(json.dumps(message))), \
             patch.object(streams.opencode_session, "event") as handled:
            streams.main("opencode-event", "t-1", "s", "launch")
        handled.assert_called_once_with(streams, "t-1", "s", "launch", message)
        line, = self.lines()
        self.assertEqual((line["provider"], line["event"]), ("opencode", {"state": "Working", "detail": "Busy", "failed": False}))

    def test_an_antigravity_hook_leaves_a_line(self):
        os.environ["MERIDIAN_TERMINAL"] = "t-1"
        event = dict(hookEventName="PreInvocation", conversationId="c", lastUserInput="private")
        with patch.object(sys, "stdin", io.StringIO(json.dumps(event))), contextlib.redirect_stdout(io.StringIO()), \
             patch.object(streams, "agy_event", return_value={}):
            streams.agy_hook()
        line, = self.lines()
        self.assertEqual((line["provider"], line["terminal"], line["session"]), ("agy", "t-1", "c"))
        self.assertNotIn("lastUserInput", line["event"])

    def agy(self, name, pid=None, **event):
        with streams.database() as db:
            db.execute("UPDATE workstream_terminals SET provider='agy'")
            db.execute("INSERT OR REPLACE INTO agy_terminals (id,launch,pid,turns,folder) VALUES ('t-1','l',?,1,'/work')",
                       (os.getppid() if pid is None else pid,))
        os.environ.update(MERIDIAN_TERMINAL="t-1", MERIDIAN_AGY_LAUNCH="l")
        event = dict(event, hookEventName=name, conversationId="s")
        with patch.object(sys, "stdin", io.StringIO(json.dumps(event))), contextlib.redirect_stdout(io.StringIO()):
            streams.agy_hook()
        return self.lines()[-1]

    def test_an_antigravity_line_says_what_its_rows_do_not(self):
        trusted = patch.object(streams.agy_session, "trusted", return_value=True)
        with patch.object(streams.agy_session, "trusted", return_value=False):
            self.assertIs(self.agy("SessionStart")["untrusted"], True)
        with trusted:
            line = self.agy("SessionStart")
            self.assertEqual(("untrusted" in line, "skipped" in line), (False, False))
            line = self.agy("SessionStart", pid=1)  # An agy that runs inside the terminal's.
            self.assertEqual((line["skipped"], line["before"]), ("event", line["after"]))

    def test_an_antigravity_stop_says_why_it_was_not_the_end(self):
        def next_turn(*_):
            with streams.database() as db:
                db.execute("UPDATE agy_terminals SET turns=turns+1")
            return "Review", "Done."
        with patch.object(streams.agy_session, "trusted", return_value=True):
            with patch.object(streams, "_capture_handoff", side_effect=next_turn):
                self.assertEqual(self.agy("Stop")["skipped"], "turn")
            with patch.object(streams.scoped_rules, "handoff_rules", return_value="Check it."):
                line = self.agy("Stop")
        self.assertEqual(line["decision"], {"state": "Working", "detail": "Checking the project's handoff rules.",
                                            "output": None})
        self.assertNotIn("Check it.", json.dumps(line))
        self.assertEqual(line["after"]["activity"][1:3], ["Working", "Checking the project's handoff rules."])

    def test_an_opencode_report_of_another_process_says_so(self):
        def report(launch, state="Working"):
            with patch.object(sys, "stdin", io.StringIO(json.dumps(dict(state=state, detail="Busy")))):
                streams.main("opencode-event", "t-1", "s", launch)
            return self.lines()[-1]

        def relaunch(*_):
            with streams.database() as db:
                streams.manager_store.set_setting(db, "opencode_launch:t-1", "next")
            return "Review", "Done."
        with streams.database() as db:
            db.execute("UPDATE workstream_terminals SET provider='opencode'")
            streams.manager_store.set_setting(db, "opencode_launch:t-1", "now")
        self.assertNotIn("skipped", report("now"))
        self.assertEqual(report("earlier")["skipped"], "event")
        with patch.object(streams, "_capture_handoff", side_effect=relaunch):
            self.assertEqual(report("now", "Review")["skipped"], "turn")

    def test_a_note_outside_an_event_does_nothing(self):
        event_log.noted(untrusted=True)
        self.assertEqual(self.lines(), [])

    def test_it_can_be_turned_off(self):
        os.environ["MERIDIAN_EVENT_LOG"] = "0"
        self.hook(hook_event_name="UserPromptSubmit", prompt="Go")
        self.assertEqual(self.lines(), [])


class ChangeTests(EventLogCase):
    """A write that is not a hook, as `event_log.change` records it."""
    def write(self, detail, key="t-1", **options):
        with event_log.change(streams, "writer", key, **options) as db:
            db.execute("UPDATE activity SET detail=? WHERE id=?", (detail, key))

    def rows(self, key="t-1"):
        with streams.database() as db:
            return event_log.rows(db, key)

    def test_a_change_leaves_both_sides_and_its_writer(self):
        before = self.rows()
        self.write("Changed.")
        line, = self.lines()
        self.assertEqual(list(line), ["version", "time", "provider", "terminal", "session", "source", "event", "before",
                                      "after", "seconds"])
        self.assertEqual((line["version"], line["provider"], line["terminal"], line["session"], line["source"], line["event"]),
                         (event_log.VERSION, "meridian", "t-1", "s", "writer", {}))
        self.assertEqual((line["before"], line["after"]), (before, self.rows()))
        self.assertEqual(line["after"]["activity"][2], "Changed.")

    def test_rows_that_come_and_go_are_recorded(self):
        with event_log.change(streams, "writer", "t-2") as db:
            db.execute("INSERT INTO activity VALUES ('t-2','new','Ready','Opening.',NULL)")
        with event_log.change(streams, "writer", "t-2") as db:
            db.execute("DELETE FROM activity WHERE id='t-2'")
        came, went = self.lines()
        self.assertEqual((came["before"], came["session"]), ({"activity": None, "reason": None, "tool": None}, "new"))
        self.assertEqual((went["before"], went["after"], went["session"]), (came["after"], came["before"], "new"))

    def test_nothing_is_written_without_a_committed_difference(self):
        self.write("Claude is ready for a prompt.")  # What the row says already.
        with event_log.change(streams, "writer", "t-1"):
            pass
        with self.assertRaisesRegex(ValueError, "stop"), event_log.change(streams, "writer", "t-1") as db:
            db.execute("UPDATE activity SET detail='Lost.'")
            raise ValueError("stop")
        self.assertEqual(self.rows()["activity"][2], "Claude is ready for a prompt.")
        self.assertEqual(self.lines(), [])

    def test_the_log_is_written_after_the_commit_and_without_the_lock(self):
        written = event_log.write

        def check(root, line):
            with contextlib.closing(sqlite3.connect(self.root / "activity.sqlite", timeout=0)) as other:
                other.execute("BEGIN IMMEDIATE")
                self.seen = other.execute("SELECT detail FROM activity").fetchone()
            written(root, line)
        with patch.object(event_log, "write", check):
            self.write("Changed.")
        self.assertEqual((self.seen, len(self.lines())), (("Changed.",), 1))

    def other_process(self, detail):
        """Another process that changes the terminal's detail as a writer does, waiting for the lock if it must."""
        return subprocess.Popen([sys.executable, "-c", """if True:
            import pathlib, sys
            sys.path.insert(0, sys.argv[1])
            import event_log, streams
            streams.ROOT = pathlib.Path(sys.argv[2])
            print("ready", flush=True)
            for detail in sys.argv[3].split():
                with event_log.change(streams, "other", "t-1") as db:
                    db.execute("UPDATE activity SET detail=? WHERE id='t-1'", (detail,))
            """, str(Path(event_log.__file__).parent), str(self.root), detail], stdout=subprocess.PIPE, text=True,
            env=dict(os.environ, MERIDIAN_HOME=str(self.root), HOME=str(self.root)))

    def joined(self, first):
        """The details in the order they were written, after checking that each line starts where the last one ended."""
        lines = sorted(self.lines(), key=lambda line: line["time"])
        for line in lines:
            self.assertEqual(line["before"], first)
            first = line["after"]
        self.assertEqual(self.rows(), first)
        return [line["after"]["activity"][2] for line in lines]

    def test_another_processs_write_is_in_its_own_line_only(self):
        first = self.rows()
        with self.other_process("before") as other:
            other.communicate()
        with event_log.change(streams, "writer", "t-1") as db:
            during = self.other_process("during")
            self.addCleanup(during.stdout.close)
            during.stdout.readline()
            with self.assertRaises(subprocess.TimeoutExpired):
                during.wait(timeout=0.5)  # It waits for the lock, although nothing is written here yet.
            db.execute("UPDATE activity SET detail='mine'")
        self.assertEqual(during.wait(timeout=20), 0)
        with self.other_process("after") as other:
            other.communicate()
        self.assertEqual(self.joined(first), ["before", "mine", "during", "after"])

    def test_writers_at_the_same_time_leave_lines_that_join(self):
        first = self.rows()
        names = [[f"{writer}-{number}" for number in range(30)] for writer in "abc"]
        others = [self.other_process(" ".join(each)) for each in names]
        for other in others:
            other.communicate(timeout=60)
        self.assertEqual(sorted(self.joined(first)), sorted(sum(names, [])))

    def test_a_failed_write_leaves_no_line_while_another_process_writes(self):
        first = self.rows()
        with self.assertRaisesRegex(ValueError, "stop"), event_log.change(streams, "writer", "t-1") as db:
            db.execute("UPDATE activity SET detail='lost'")
            during = self.other_process("during")
            self.addCleanup(during.stdout.close)
            during.stdout.readline()
            raise ValueError("stop")
        self.assertEqual(during.wait(timeout=20), 0)
        self.assertEqual(self.joined(first), ["during"])

    def test_a_failed_commit_leaves_no_line(self):
        class Full(sqlite3.Connection):
            def __exit__(self, *_):
                self.rollback()
                raise sqlite3.OperationalError("disk is full")
        with contextlib.closing(sqlite3.connect(self.root / "activity.sqlite", factory=Full)) as db, \
             self.assertRaisesRegex(sqlite3.OperationalError, "full"):
            self.write("Lost.", db=db)
        self.assertEqual(self.lines(), [])

    def test_a_change_inside_a_pending_transaction_commits_it(self):
        first, db = self.rows(), streams.database()
        streams.manager_store.set_setting(db, "pending", "1")
        self.write("Changed.", db=db)
        self.assertFalse(db.in_transaction)
        self.assertEqual(self.joined(first), ["Changed."])
        with streams.database() as other:
            self.assertEqual(streams.manager_store.setting(other, "pending"), "1")

    def test_a_writers_own_connection_is_used_and_committed(self):
        db = streams.database()
        with patch.object(streams, "database", side_effect=AssertionError("opened")):
            self.write("Changed.", db=db)
        self.assertFalse(db.in_transaction)
        self.assertEqual(self.lines()[0]["after"]["activity"][2], "Changed.")

    def test_only_the_terminals_that_changed_get_a_line(self):
        with streams.database() as db:
            db.executemany("INSERT INTO activity VALUES (?,'s','Working','Busy.',NULL)", [("t-2",), ("t-3",)])
        with event_log.change(streams, "writer", "t-1", "t-2", "t-3") as db:
            db.execute("UPDATE activity SET state='Offline' WHERE state='Working'")
        self.assertEqual([line["terminal"] for line in self.lines()], ["t-2", "t-3"])

    def test_an_event_holds_the_changes_of_its_own_terminal(self):
        with event_log.Entry(streams, "claude", "t-1", "s", {}, event_log.CLAUDE):
            self.write("Changed.")
            event_log.decided("Working", "Decided after it.")
        line, = self.lines()
        self.assertEqual((line["provider"], line["after"]["activity"][2]), ("claude", "Changed."))
        self.assertEqual(line["decision"]["detail"], "Decided after it.")

    def test_another_terminals_change_inside_an_event_has_its_own_line(self):
        with streams.database() as db:
            db.execute("INSERT INTO activity VALUES ('t-2','s2','Ready','Ready.',NULL)")
        with event_log.Entry(streams, "claude", "t-1", "s", {}, event_log.CLAUDE):
            with event_log.change(streams, "writer", "t-2") as db:
                db.execute("UPDATE activity SET detail='Changed.' WHERE id='t-2'")
                event_log.noted(untrusted=True)
                event_log.decided("Ready", "About t-2.")
            event_log.decided("Working", "About t-1.")
        change, entry = self.lines()
        self.assertEqual((change["provider"], change["terminal"], change["session"]), ("meridian", "t-2", "s2"))
        self.assertFalse({"untrusted", "decision"} & set(change) or "untrusted" in entry)
        self.assertEqual((entry["terminal"], entry["decision"]["detail"]), ("t-1", "About t-1."))
        event_log.noted(untrusted=True)
        self.write("After it.")
        self.assertEqual(self.lines()[2]["source"], "writer")

    def test_an_event_inside_an_event_gives_the_outer_one_back(self):
        with event_log.Entry(streams, "claude", "t-1", "s", {}, event_log.CLAUDE):
            with event_log.Entry(streams, "claude", "t-2", "s", {}, event_log.CLAUDE):
                pass
            event_log.decided("Working", "Outer.")
        self.assertEqual([line.get("decision", {}).get("detail") for line in self.lines()], [None, "Outer."])

    def test_a_failure_to_record_changes_nothing(self):
        with patch.object(event_log, "rows", side_effect=ValueError("broken")):
            self.write("first read")
        self.assertEqual(self.rows()["activity"][2], "first read")
        read = event_log.rows
        with patch.object(event_log, "rows", side_effect=[read(streams.database(), "t-1"), ValueError("broken")]):
            self.write("second read")
        self.assertEqual(self.rows()["activity"][2], "second read")
        self.assertEqual(self.lines(), [])
        (self.root / "events").write_text("in the way")
        self.write("no folder")
        self.assertEqual(self.rows()["activity"][2], "no folder")

    def test_a_change_can_be_turned_off(self):
        os.environ["MERIDIAN_EVENT_LOG"] = "0"
        with patch.object(event_log, "rows", side_effect=AssertionError("read")):
            self.write("Changed.")
        self.assertEqual((self.rows()["activity"][2], self.lines()), ("Changed.", []))


if __name__ == "__main__":
    unittest.main()
