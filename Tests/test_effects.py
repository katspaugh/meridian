"""Outside actions around their real program: typed messages whose sender is killed, and what the owner sees of them."""
import contextlib
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import unittest
from unittest.mock import patch

import core_binary
import test_substreams
from test_substreams import git, streams, substreams
import effects
import manager_store
import watch


def setUpModule():
    core_binary.build()


HOST = """#!/bin/sh
# A terminal: it keeps what is typed, and can kill whoever types, or fail after a part of the text arrived.
input=$(cat; echo .)
[ "$KILL" = before ] && kill -9 $PPID
printf '%s\\n' "$input" >> "$TYPED"
[ "$KILL" = fail ] && exit 1
case "$KILL,$input" in paste,*200~*|enter,?.) kill -9 $PPID;; esac
"""
# What the app starts every few seconds, on a home whose agents are all open.
TICK = """
import os, signal, sys
sys.path.insert(0, sys.argv[1])
import streams, substreams
from pathlib import Path
streams.TERMINALS = Path(sys.argv[2])
streams.terminals = lambda: set(sys.argv[3].split())
real = streams.manager.tell
def tell(*args, **about):
    typed = real(*args, **about)
    if os.environ["KILL"] == "typed":
        os.kill(os.getpid(), signal.SIGKILL)
    return typed
streams.manager.tell = tell
substreams.tick(streams)
"""


class TypedMessageTests(test_substreams.SubstreamTestCase):
    def setUp(self):
        super().setUp()
        self.typed = self.root / "typed"
        bin_dir = self.root / "bin"
        bin_dir.mkdir()
        (bin_dir / "meridian-host").write_text(HOST)
        (bin_dir / "meridian-host").chmod(0o755)
        self.path = f"{bin_dir}{os.pathsep}{os.environ['PATH']}"
        self.epic = self.parent()
        self.child, _ = self.create(self.epic, title="Sidebar nesting")
        with streams.database() as db:
            for key in (self.epic, self.child):
                streams.register_original(db, self.beads.get(key))
                db.execute("INSERT OR REPLACE INTO activity VALUES (?,?,'Review','',NULL)", (key, "sid-" + key))
            manager_store.set_setting(db, "substream_poll_time", str(time.time() + 3600))

    def tick(self, kill=""):
        done = subprocess.run([sys.executable, "-c", TICK, str(Path(streams.__file__).parent), str(self.root / "sockets"),
                               f"{self.epic} {self.child}"], capture_output=True, text=True,
                              env=dict(os.environ, MERIDIAN_HOME=str(self.root / "home"), HOME=str(self.root), PATH=self.path,
                                       TYPED=str(self.typed), KILL=kill))
        self.assertEqual(done.returncode, -9 if kill not in ("", "fail") else 0, done.stderr)

    @contextlib.contextmanager
    def agents(self):
        """Every agent is open for this process too."""
        with patch.dict(os.environ, PATH=self.path, TYPED=str(self.typed), KILL=""), \
                patch.object(streams, "TERMINALS", self.root / "sockets"), \
                patch.object(streams, "terminals", lambda: {self.epic, self.child}):
            yield

    def pastes(self):
        return self.typed.read_text().count("\x1b[200~") if self.typed.exists() else 0

    def waiting(self, table):
        with streams.database() as db:
            return db.execute(f"SELECT count(*) FROM {table} WHERE delivered IS NULL").fetchone()[0]

    def lines(self, stream):
        return [action["line"] for row in streams.streams() if row["id"] == stream for action in row["unfinished"]]

    def test_a_message_whose_sender_is_killed_is_typed_once(self):
        line = "A message may not have reached Claude. Meridian does not send it again: look in its terminal."
        for number, kill in enumerate(("before", "paste", "enter", "typed", "fail")):
            with self.subTest(kill=kill):
                self.typed.unlink(missing_ok=True)
                substreams.send(streams, self.epic, self.child, f"Message {number}")  # No terminal is open here.
                self.tick(kill)
                pastes = self.pastes()
                self.tick()
                self.assertEqual((self.pastes(), self.waiting("substream_messages")), (pastes, 0))
                # Only a message that was typed whole, with its record, is known to have arrived.
                self.assertEqual(self.lines(self.child), [] if kill == "typed" else [line])
                self.assertEqual(self.lines(self.epic), [])
                for action in [a for row in streams.streams() for a in row["unfinished"]]:
                    with self.assertRaisesRegex(ValueError, "^Only the owner dismisses"):
                        streams.main("effect-dismiss", action["key"])
                    with patch.object(streams, "called_by_app", return_value=True):
                        streams.main("effect-dismiss", action["key"])
                self.assertEqual(self.lines(self.child), [])
        self.typed.unlink()
        substreams.send(streams, self.epic, self.child, "The next one")
        self.tick()
        self.assertEqual((self.pastes(), self.waiting("substream_messages")), (1, 0))

    def test_an_update_that_another_process_did_not_type_stays_queued(self):
        with streams.database() as db:
            for text in ("First update.", "Second update."):
                substreams.queue(db, self.epic, self.child, "stopped", text)
            first, = db.execute("SELECT min(id) FROM substream_events").fetchone()
        real = streams.manager.tell

        def tell(bridge, terminal, text, **about):
            # Another process read the queue before the second update came, and types now.
            self.assertTrue(real(bridge, terminal, "First update.", key=about["key"], events=[first]))
            return real(bridge, terminal, text, **about)
        with self.agents(), patch.object(streams.manager, "tell", tell):
            substreams.deliver(streams, self.epic)
        self.assertEqual(self.waiting("substream_events"), 1)
        self.tick()
        typed = self.typed.read_text()
        self.assertEqual([typed.count(text) for text in ("First update.", "Second update.")], [1, 1])
        self.assertEqual(self.waiting("substream_events"), 0)

    def test_the_watcher_leaves_a_message_alone_while_it_is_typed(self):
        states, sleep = [], time.sleep

        def between(seconds):
            if seconds != 0.3:
                return sleep(seconds)
            effects.resume(streams)  # After the paste, before its Enter.
            with streams.database() as db:
                states.append(db.execute("SELECT state FROM effects").fetchone()[0])
        with self.agents(), patch.object(time, "sleep", between):
            self.assertTrue(streams.manager.tell(streams, self.child, "Go on.", key="test:1"))
        self.assertEqual(states, ["running"])
        self.assertEqual(self.lines(self.child), [])

    def test_updates_whose_sender_is_killed_are_typed_once_and_later_ones_still_arrive(self):
        with streams.database() as db:
            substreams.queue(db, self.epic, self.child, "stopped", "First update.")
        self.tick("paste")
        with streams.database() as db:
            substreams.queue(db, self.epic, self.child, "stopped", "Second update.")
        effects.resume(streams)
        self.tick()
        typed = self.typed.read_text()
        self.assertEqual([typed.count(text) for text in ("First update.", "Second update.")], [1, 1])
        self.assertEqual(self.waiting("substream_events"), 0)
        self.assertEqual(len(self.lines(self.epic)), 1)


class ResumeTests(test_substreams.PullCase):
    def shown(self):
        with streams.database() as db:
            found = effects.shown(streams.ROOT, db)
        return {stream: [action["line"] for action in actions] for stream, actions in found.items()}

    def test_the_watcher_notes_a_merge_whose_process_was_killed(self):
        self.open_pull()
        self.pass_review()
        live = self.die_in("merge", after=True)
        with self.assertRaises(ValueError):
            substreams.merge(streams, self.epic, self.child)
        self.assertEqual(self.beads.get(self.child)["status"], "open")  # Nothing says that it was merged.
        live()
        watcher = watch.Watch(streams, None)
        watcher.signal_db = streams.database()
        self.addCleanup(watcher.signal_db.close)
        watcher.resume(0)
        watcher.resuming.join(30)
        with streams.database() as db:
            self.assertEqual(db.execute("SELECT state,attempts FROM effects").fetchall(), [("done", 1)])
        self.assertEqual(sum(call[:2] == ["pr", "merge"] for call in self.gh()["calls"]), 1)
        self.poll()
        self.assertEqual(self.beads.get(self.child)["status"], "closed")
        # With nothing left, the watcher starts nothing.
        watcher.resuming = None
        watcher.resume(watch.RESUME)
        self.assertIsNone(watcher.resuming)

    def die_in(self, command, *, after):
        """From now on `gh pr command` kills the process that started it, before or after it acts.

        The function that this returns brings the whole gh back, once the one that killed has ended: until then
        it holds the action's claim, and whoever looks leaves the action as it is.
        """
        gh, killer = self.root / "bin/gh", self.root / "killer"
        whole = gh.read_text()
        self.addCleanup(gh.write_text, whole)
        point = "save()\nsys.exit(code)" if after else "code = 0\n"
        kill = f'if args[1] == "{command}":\n    save()\n    open({str(killer)!r}, "w").write(str(os.getpid()))\n' \
               "    os.kill(os.getppid(), 9)\n    sys.exit(1)\n"
        self.assertEqual(whole.count(point), 1)
        gh.write_text(whole.replace(point, kill + point))

        def live():
            pid, deadline = int(killer.read_text()), time.monotonic() + 30
            with contextlib.suppress(ProcessLookupError):
                while True:
                    os.kill(pid, 0)  # Only asks whether it still runs.
                    self.assertLess(time.monotonic(), deadline, "The gh that killed its parent did not end.")
                    time.sleep(0.01)
            killer.unlink()
            gh.write_text(whole)
        return live

    def test_a_killed_merge_goes_through_every_check_again(self):
        self.open_pull()
        self.pass_review()
        live = self.die_in("merge", after=False)
        with self.assertRaises(ValueError):
            substreams.merge(streams, self.epic, self.child)
        live()
        state = self.gh()
        state["checks"] = {"12": ["fail"]}  # CI turned red.
        self.state.write_text(json.dumps(state))
        effects.resume(streams)
        self.assertEqual(self.gh()["pulls"][0]["state"], "OPEN")
        self.assertEqual(self.shown(), {self.child: [
            "PR #12 was not merged: Meridian was stopped before it had the answer. Try again."]})
        with self.assertRaisesRegex(ValueError, "^CI on PR #12 is not green yet."):
            substreams.merge(streams, self.epic, self.child)
        self.assertEqual(self.gh()["pulls"][0]["state"], "OPEN")
        state = self.gh()
        state["checks"] = {}
        self.state.write_text(json.dumps(state))
        self.assertTrue(substreams.merge(streams, self.epic, self.child).startswith("Merged."))
        self.assertEqual(self.shown(), {})

    def test_an_epic_pull_request_that_a_killed_process_opened_is_opened_once(self):
        git(Path(self.child_meta["worktreeRoot"]), "commit", "--allow-empty", "-qm", "rows")
        git(Path(self.child_meta["worktreeRoot"]), "push", "-q", "origin", f"HEAD:{self.epic_branch}")
        for number, looked in ((100, False), (101, True)):
            with self.subTest(looked=looked):
                live = self.die_in("create", after=True)
                with streams.database() as db:
                    substreams.want_epic_pr(db, self.epic)
                self.poll()
                live()
                self.set_pull(number, state="CLOSED")  # The owner did not want it.
                if looked:
                    effects.resume(streams)
                self.poll()
                self.assertEqual([p["number"] for p in self.gh()["pulls"]][-1], number)
                self.assertEqual(self.shown(), {})
                with streams.database() as db:
                    self.assertEqual(manager_store.setting(db, "epic_pending:" + self.epic), "0")

    def test_a_refused_merge_shows_on_the_sub_workstream_until_it_is_merged(self):
        self.open_pull()
        self.pass_review()
        state = self.gh()
        head, state["race"] = state["pulls"][0]["headRefOid"], "f" * 40
        self.state.write_text(json.dumps(state))
        with self.assertRaisesRegex(ValueError, "^Head branch was modified. Review and try the merge again.$"):
            substreams.merge(streams, self.epic, self.child)
        self.assertEqual(self.shown(), {self.child: [
            "PR #12 was not merged: Head branch was modified. Review and try the merge again."]})
        state["race"] = ""
        state["pulls"][0]["headRefOid"] = head
        self.state.write_text(json.dumps(state))
        self.assertTrue(substreams.merge(streams, self.epic, self.child).startswith("Merged."))
        self.assertEqual(self.shown(), {})


class PlainTests(unittest.TestCase):
    def test_half_a_surrogate_pair_is_replaced(self):
        self.assertEqual(effects.plain({"title": "a\ud83d b\ud83d\ude00 é"}), {"title": "a\ufffd b\U0001f600 é"})


if __name__ == "__main__":
    unittest.main()
