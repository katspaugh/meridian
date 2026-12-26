"""`meridian feed` as the app runs it: beside the real `streams.py watch`, and beside a stand-in whose lines each test
gives, so that a late row is late for certain. The rules themselves are in core/crates/feed/tests."""
import json
import os
from pathlib import Path
import queue
import signal
import sqlite3
import subprocess
import sys
import threading
import time
import unittest

import core_binary
import test_watch
from test_watch import SOURCES, alive

MERIDIAN = core_binary.ROOT / "core/target/debug/meridian"
# Passes on what the test puts in a folder, file by file, as `watch` would write it.
STAND_IN = """import os, sys, threading, time
threading.Thread(target=lambda: (sys.stdin.buffer.read(), os._exit(0)), daemon=True).start()
number = 0
while True:
    path = os.path.join(sys.path[0], f"{number}.line")
    if os.path.exists(path):
        sys.stdout.write(open(path).read()); sys.stdout.flush(); number += 1
    time.sleep(0.005)
"""
STUCK = """import signal, sys, time
signal.signal(signal.SIGTERM, signal.SIG_DFL)
print('{"type":"alive"}', flush=True)
time.sleep(600)
"""


def setUpModule():
    core_binary.build()


def child_of(pid):
    done = subprocess.run(["pgrep", "-P", str(pid)], capture_output=True, text=True)
    return [int(line) for line in done.stdout.split()]


class Feeds(test_watch.WatchProcessTests):
    """The feed in the place of `watch`."""
    script = SOURCES / "streams.py"

    def start(self, *, parent=None):
        self.lines = queue.Queue()
        command = [str(MERIDIAN), "feed", str(self.script)]
        if parent:
            command = [sys.executable, "-c", self.PARENT, parent, *command]
        process = subprocess.Popen(command, env=self.env, stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        self.addCleanup(process.stdout.close)
        self.addCleanup(process.stdin.close)
        self.addCleanup(process.wait)
        self.addCleanup(lambda: process.poll() is None and process.terminate())
        if parent:
            child, holder = map(int, process.stdout.readline().split())
            for pid in (child, holder):
                self.addCleanup(lambda pid=pid: os.kill(pid, signal.SIGKILL) if alive(pid) else None)
            return process, child

        def read():
            for line in process.stdout:
                self.lines.put((time.monotonic(), line))
        threading.Thread(target=read, daemon=True).start()
        return process

    def write(self, sql, *values):
        db = sqlite3.connect(self.root / "activity.sqlite")
        with db:
            db.execute(sql, values)
        db.close()
        return time.monotonic()

    def rows(self, message):
        return {row["id"]: row for row in message["streams"]}


class BesideWatchTests(Feeds):
    """Also runs what `watch` alone must do, with the feed between it and the app: every test of WatchProcessTests."""

    def test_a_state_comes_through_beside_the_real_bridge(self):
        process = self.start()
        self.until(lambda m: m["type"] == "snapshot")
        time.sleep(2)
        while not self.lines.empty():
            self.lines.get()
        self.write("UPDATE activity SET state='Working',detail='Busy.' WHERE id='mx-1'")
        _, message, _ = self.until(lambda m: m["type"] == "snapshot" and m["streams"])
        row = self.rows(message)["mx-1"]
        self.assertEqual((row["state"], row["detail"], row["terminals"][0]["state"]), ("Working", "Busy.", "Working"))
        # The app asks.
        asked = time.time()
        process.stdin.write(b"\n")
        process.stdin.flush()
        self.until(lambda m: m["type"] == "snapshot" and m["built"] >= asked)

    def test_neither_outlives_the_other(self):
        for number, kill in enumerate((signal.SIGKILL, signal.SIGTERM)):
            process = self.start()
            self.until(lambda m: m["type"] == "snapshot")
            watch, = child_of(process.pid)
            os.kill(process.pid, kill)
            process.wait(5)
            self.assertTrue(gone(watch, 5), kill)
        process = self.start()
        self.until(lambda m: m["type"] == "snapshot")
        os.kill(child_of(process.pid)[0], signal.SIGKILL)
        process.wait(5)


def gone(pid, seconds):
    end = time.monotonic() + seconds
    while alive(pid) and time.monotonic() < end:
        time.sleep(0.05)
    return not alive(pid)


class StandInTests(Feeds):
    def setUp(self):
        super().setUp()
        self.folder = self.root / "stand-in"
        self.folder.mkdir()
        self.script = self.folder / "streams.py"
        self.script.write_text(STAND_IN)
        self.sent = 0

    def say(self, **message):
        """One line of the bridge."""
        path = self.folder / f"{self.sent}.line"
        path.with_suffix(".new").write_text(json.dumps(message) + "\n")
        path.with_suffix(".new").rename(path)
        self.sent += 1

    def snapshot(self, built, state, detail, **changes):
        terminal = dict(id="mx-1", title="Claude", provider="claude", state=state, detail=detail, live=True, session="s",
                        failed=False, nativeView=False, terminalSocket=None, nowText="", nowStarted=None, agents=[])
        row = dict(id="mx-1", state=state, detail=detail, terminals=[terminal], agents=[], session="s", nativeView=False,
                   title="Stream", **changes)
        self.say(type="snapshot", version=1, built=built, order=["mx-1"], streams=[row], manager={"n": built})

    def heard(self, kind="snapshot"):
        return self.until(lambda m: m["type"] == kind, timeout=10)[1]

    def quiet(self, seconds=0.4):
        time.sleep(seconds)
        return [json.loads(self.lines.get()[1]) for _ in range(self.lines.qsize())]

    def test_a_late_row_brings_no_older_state(self):
        self.start()
        self.snapshot(1, "Review", "Finished")
        self.assertEqual(self.rows(self.heard())["mx-1"]["state"], "Review")
        self.write("UPDATE activity SET state='Needs you',detail='May I?' WHERE id='mx-1'")
        message = self.heard()
        self.assertEqual((self.rows(message)["mx-1"]["state"], message["built"], message["manager"]), ("Needs you", 1, None))
        # Built before that write, and it brings a new title.
        self.snapshot(2, "Review", "Finished", reference="new")
        message = self.heard()
        row = self.rows(message)["mx-1"]
        self.assertEqual((row["state"], row["terminals"][0]["detail"], row["reference"]), ("Needs you", "May I?", "new"))
        self.assertEqual((message["built"], message["manager"]), (2, {"n": 2}))
        # Built after it: the app has the row already, and learns only how new it is.
        self.snapshot(3, "Needs you", "May I?", reference="new")
        self.assertEqual({key: value for key, value in self.heard().items() if key != "manager"},
                         dict(type="snapshot", version=1, built=3, order=["mx-1"], streams=[]))
        # Seen between two looks, and gone at the next build: nothing is lost.
        self.write("UPDATE activity SET state='Working',detail='Goes on.' WHERE id='mx-1'")
        self.assertEqual(self.rows(self.heard())["mx-1"]["state"], "Working")
        self.assertEqual(self.quiet(), [])

    def test_the_bridges_error_stays_until_its_next_rows(self):
        self.start()
        self.snapshot(1, "Review", "Finished")
        self.heard()
        self.say(type="error", source="streams", message="Dolt is busy")
        self.assertEqual(self.heard("error")["message"], "Dolt is busy")
        self.write("UPDATE activity SET state='Ready' WHERE id='mx-1'")
        self.assertEqual(self.quiet(), [])
        self.snapshot(2, "Review", "Finished")
        self.assertEqual(self.rows(self.heard())["mx-1"]["state"], "Ready")

    def test_another_version_of_the_database_leaves_the_rows_as_they_are(self):
        self.start()
        self.snapshot(1, "Ready", "Old")
        self.assertEqual(self.rows(self.heard())["mx-1"]["detail"], "Finished")
        self.write("PRAGMA user_version=5")
        self.assertEqual(self.rows(self.heard())["mx-1"]["detail"], "Old")
        self.write("UPDATE activity SET detail='New' WHERE id='mx-1'")
        self.assertEqual(self.quiet(), [])

    def test_tables_it_cannot_read_bring_back_no_older_state(self):
        self.start()
        self.snapshot(1, "Review", "Finished")
        self.heard()
        self.write("UPDATE activity SET state='Needs you',detail='May I?' WHERE id='mx-1'")
        self.assertEqual(self.rows(self.heard())["mx-1"]["state"], "Needs you")
        self.write("ALTER TABLE activity RENAME COLUMN state TO away")
        self.assertEqual(self.quiet(3), [])
        self.snapshot(2, "Review", "Finished", reference="new")  # Built before all that.
        row = self.rows(self.heard())["mx-1"]
        self.assertEqual((row["state"], row["reference"]), ("Needs you", "new"))
        self.snapshot(time.time(), "Working", "Goes on.", reference="new")  # The bridge could read them later.
        self.assertEqual(self.rows(self.heard())["mx-1"]["state"], "Working")
        # In one transaction: between the two, the feed would rightly send the row as it still was.
        db = sqlite3.connect(self.root / "activity.sqlite")
        with db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("ALTER TABLE activity RENAME COLUMN away TO state")
            db.execute("UPDATE activity SET state='Ready',detail='' WHERE id='mx-1'")
        db.close()
        self.assertEqual(self.rows(self.heard())["mx-1"]["state"], "Ready")

    def test_a_text_with_other_line_ends_stays_one_line(self):
        self.start()
        self.snapshot(1, "Review", "Finished")
        self.heard()
        text = "Größe\u2028one\u2029two\x85three\r\nfour 😀"
        self.write("UPDATE activity SET detail=? WHERE id='mx-1'", text)
        self.assertEqual(self.rows(self.heard())["mx-1"]["terminals"][0]["detail"], text)

    def test_a_line_it_does_not_know_goes_through(self):
        self.start()
        self.say(type="snapshot", version=2, rows="another shape")
        self.assertEqual(self.heard(), dict(type="snapshot", version=2, rows="another shape"))
        self.say(type="progress", percent=5)
        self.assertEqual(self.heard("progress")["percent"], 5)

    def test_a_stuck_bridge_ends_with_it(self):
        self.script.write_text(STUCK)
        process = self.start()
        self.heard("alive")
        watch, = child_of(process.pid)
        process.terminate()
        process.wait(5)
        self.assertTrue(gone(watch, 5))
        parent, child = self.start(parent="leak")
        time.sleep(0.5)
        watch, = child_of(child)
        parent.kill()
        parent.wait()
        self.assertTrue(gone(child, 5) and gone(watch, 5))


# The tests of the base class run once, beside the real `watch`.
for name in [name for name in dir(test_watch.WatchProcessTests) if name.startswith("test_")]:
    setattr(StandInTests, name, None)
del Feeds


if __name__ == "__main__":
    unittest.main()
