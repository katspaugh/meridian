"""Standing instructions that Home Chat saves for Lead, and who may save them; never start a real agent."""
import contextlib
import fcntl
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "Sources"))
with tempfile.TemporaryDirectory() as home:
    with patch.dict(os.environ, MERIDIAN_HOME=home):
        import streams
brain = streams.manager.brain

REFUSED = "Only the Meridian app or the owner's Home Chat with Lead can do this."
RULE = "Never post empty reviews."


class LeadNotesTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.notes = self.root / "manager" / "notes.md"
        for p in (patch.object(streams, "ROOT", self.root), patch.object(streams, "TERMINALS", self.root / "sockets"),
                  patch.object(streams, "terminals", return_value=set())):
            p.start()
            self.addCleanup(p.stop)

    def remember(self, text=RULE, home_chat=True):
        out = io.StringIO()
        with patch.object(streams, "called_by_home_chat", return_value=home_chat), contextlib.redirect_stdout(out):
            streams.main("lead-remember", text)
        return out.getvalue().strip()

    def events(self):
        with streams.database() as db:
            return [e for e in streams.manager_store.state(db)["events"] if e["trigger"] == "lead"]

    @contextlib.contextmanager
    def processes(self, daemons, table):
        """Stand in for lsof and ps only. daemons maps a socket path to the dtach pid serving it."""
        def run(args, **kwargs):
            if args[0] == "/usr/sbin/lsof":
                return subprocess.CompletedProcess(args, 0, str(daemons.get(args[-1], "")) + "\n", "")
            self.assertEqual(args[0], "/bin/ps")
            return subprocess.CompletedProcess(args, 0, "".join(f"{pid} {parent}\n" for pid, parent in table), "")
        with patch.object(streams.subprocess, "run", side_effect=run):
            yield

    def test_agent_terminal_cannot_write_lead_notes(self):
        sockets = self.root / "sockets"
        daemons = {str(sockets / "meridian-bot-manager"): 900001, str(sockets / "mx-agent"): 900002}
        # This process runs under the agent's daemon, beside a live Home Chat.
        table = [(900001, 1), (900002, 1), (900003, 900001), (900004, 900002), (os.getpid(), 900004)]
        cleared = {k: v for k, v in os.environ.items() if not k.startswith("MERIDIAN_")}
        forged = dict(cleared, MERIDIAN_TERMINAL="meridian-bot-manager")
        for name, environment in (("cleared", cleared), ("forged", forged)):
            with self.subTest(name), self.processes(daemons, table), patch.dict(os.environ, environment, clear=True):
                self.assertFalse(streams.called_by_home_chat())
                with self.assertRaises(ValueError) as refusal:
                    streams.main("lead-remember", RULE)
                self.assertEqual(str(refusal.exception), REFUSED)
        with self.subTest("no Home Chat is running"), self.processes({}, table), self.assertRaises(ValueError):
            streams.main("lead-remember", RULE)
        self.assertFalse(self.notes.exists())
        self.assertEqual(self.events(), [])

    def test_descendant_of_the_home_chat_daemon_is_accepted(self):
        daemons = {str(self.root / "sockets" / "meridian-bot-manager"): 900001}
        table = [(900001, 1), (900003, 900001), (900004, 900003), (os.getpid(), 900004)]
        with self.processes(daemons, table), patch.dict(os.environ, MERIDIAN_TERMINAL="mx-agent"), \
                contextlib.redirect_stdout(io.StringIO()):
            self.assertTrue(streams.called_by_home_chat())
            streams.main("lead-remember", RULE)
        self.assertEqual(self.notes.read_text(encoding="utf-8"), f"- {RULE}\n")

    def test_the_app_is_accepted(self):
        with patch.object(streams, "called_by_app", return_value=True):
            self.remember(home_chat=False)
        self.assertIn(RULE, brain.notes(self.root))

    def test_remembered_line_reaches_the_next_sweep_once(self):
        first, second = self.remember(), self.remember("  " + RULE + "\n")
        self.assertEqual(first, "Saved: " + RULE)
        self.assertEqual(second, "Already saved: " + RULE)
        self.assertEqual(brain.notes(self.root).count(RULE), 1)
        reply = json.dumps(dict(summary="", briefing="All quiet.", actions=[]))
        with patch.object(brain, "bot_agent", return_value="claude"), \
                patch.object(brain, "agent_reply", return_value=reply) as agent, \
                patch.object(streams, "streams", return_value=[]):
            streams.manager.sweep(streams)
        agent.assert_called_once()
        self.assertEqual(agent.call_args.args[1].count(RULE), 1)

    def test_a_saved_line_is_recorded_once_under_activity(self):
        self.remember()
        self.remember()
        event, = self.events()
        self.assertEqual((event["bot"], event["verdict"], event["summary"]), ("manager", "remembered", "Remembered: " + RULE))

    def test_a_failed_activity_or_file_write_can_be_retried(self):
        store = streams.manager_store
        for owner, name in ((store, "record_event"), (brain, "remember")):
            with self.subTest(name):
                line = "Retry after " + name
                with patch.object(owner, name, side_effect=OSError("disk full")), self.assertRaises(OSError):
                    self.remember(line)
                self.assertNotIn(line, brain.notes(self.root))
                self.assertEqual(self.remember(line), "Saved: " + line)
                self.assertEqual(self.remember(line), "Already saved: " + line)
                self.assertEqual(brain.notes(self.root).count(line), 1)
                self.assertEqual([e["summary"] for e in self.events()].count("Remembered: " + line), 1)

    def test_a_save_waits_for_another_and_sees_its_line(self):
        self.notes.parent.mkdir()
        added = []
        save = threading.Thread(target=lambda: added.append(brain.remember(self.root, [RULE])))
        with self.notes.open("a", encoding="utf-8") as other:
            fcntl.flock(other, fcntl.LOCK_EX)
            save.start()
            save.join(0.3)
            self.assertTrue(save.is_alive())
            other.write(f"- {RULE}\n")
        save.join(10)
        self.assertEqual(added, [[]])
        self.assertEqual(self.notes.read_text(encoding="utf-8"), f"- {RULE}\n")

    def test_two_processes_saving_at_once_keep_each_line_once(self):
        code = ("import sys; sys.path.insert(0, sys.argv[1]); import manager_brain; print('ready', flush=True); "
                "sys.stdin.readline(); [manager_brain.remember(sys.argv[2], [f'Line {n}']) for n in range(300)]")
        savers = [subprocess.Popen([sys.executable, "-c", code, str(Path(brain.__file__).parent), str(self.root)],
                                   stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True) for _ in range(2)]
        for saver in savers:
            self.assertEqual(saver.stdout.readline(), "ready\n")
        for saver in savers:
            saver.stdin.write("\n")
            saver.stdin.flush()
        for saver in savers:
            saver.communicate(timeout=60)
            self.assertEqual(saver.returncode, 0)
        self.assertEqual(self.notes.read_text(encoding="utf-8").splitlines(), [f"- Line {n}" for n in range(300)])

    def test_a_line_given_as_a_bullet_is_the_same_line(self):
        self.remember()
        self.assertEqual(self.remember("- " + RULE), "Already saved: " + RULE)
        self.assertEqual(self.remember("* Keep it short."), "Saved: Keep it short.")
        self.assertEqual(self.notes.read_text(encoding="utf-8"), f"- {RULE}\n- Keep it short.\n")

    def test_only_one_line_of_500_characters_is_saved(self):
        for text in ("", "  \n", "x" * 501, "One.\nTwo.", "One.\rTwo."):
            with self.subTest(text[:10]), self.assertRaisesRegex(ValueError, "one line of at most 500 characters"):
                self.remember(text)
        self.assertFalse(self.notes.exists())
        self.assertEqual(self.events(), [])
        self.remember("é" * 500)
        self.assertEqual(self.notes.read_text(encoding="utf-8"), "- " + "é" * 500 + "\n")

    def test_lines_the_owner_wrote_by_hand_are_kept_and_recognised(self):
        self.notes.parent.mkdir()
        self.notes.write_text(f"# Mine\n{RULE}\n* Keep pull requests small.", encoding="utf-8")
        self.assertEqual(self.remember(), "Already saved: " + RULE)
        self.assertEqual(self.remember("Keep pull requests small."), "Already saved: Keep pull requests small.")
        self.remember("Answer in Russian.")
        self.assertEqual(self.notes.read_text(encoding="utf-8"),
                         f"# Mine\n{RULE}\n* Keep pull requests small.\n- Answer in Russian.\n")

    def test_home_chat_guide_names_the_commands(self):
        guides = {}
        with patch.object(streams.shutil, "which", side_effect=lambda tool: tool), patch.object(streams, "run") as run:
            for bot in ("manager", "scout"):
                streams.manager_terminal(bot)
                args = run.call_args.args[0]
                guides[bot] = " ".join(args[args.index("--append-system-prompt") + 1].split())
        self.assertIn(f"{streams.bridge_command()} lead-remember TEXT", guides["manager"])
        self.assertIn("lasting preference", guides["manager"])
        self.assertIn("say what you saved", guides["manager"])
        self.assertNotIn("lead-remember", guides["scout"])


if __name__ == "__main__":
    unittest.main()
