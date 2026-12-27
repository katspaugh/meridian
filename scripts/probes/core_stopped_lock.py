#!/usr/bin/env python3
"""What a prompt's hook meets when the core is stopped (SIGSTOP) as soon as the last event's line is in the event log.
    scripts/probes/core_stopped_lock.py [now|wait] [SECONDS]
The core writes the line to the file first and then notes that in the database. Stopped in between, it keeps the write lock.
`now` (the default) stops it once the line is there, `wait` only once the note is, too. Runs for SECONDS (50) in a temporary
data folder, and prints how often the lock was free or held, and what the next prompt's line then says in `failed`."""
import collections
import contextlib
from pathlib import Path
import signal
import sqlite3
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "Tests"))
import test_core_log as log


class Probe(log.LogCase):
    def runTest(self):
        pass

    def locked(self):
        with contextlib.closing(sqlite3.connect(self.home / "activity.sqlite", timeout=0)) as db:
            try:
                db.execute("BEGIN IMMEDIATE")
            except sqlite3.OperationalError:
                return True
            db.rollback()
            return False


def main():
    how, seconds = (sys.argv[1:] + ["now", "50"][len(sys.argv) - 1:])[:2]
    log.setUpModule()
    probe, found, count = Probe(), collections.Counter(), 0
    probe.setUp()
    try:
        core, end = probe.serve(), time.monotonic() + float(seconds)
        while time.monotonic() < end:
            probe.run_program(log.named("Notification", message="Permission?"))
            count += 1
            while len(probe.lines()) < count:
                pass
            if how == "wait":
                probe.until(lambda: probe.waiting() == 0)
            core.send_signal(signal.SIGSTOP)
            try:
                time.sleep(0.01)
                held = probe.locked()
                if held:
                    probe.run_program(log.named("UserPromptSubmit", prompt="Go"))
            finally:
                core.send_signal(signal.SIGCONT)
            if held:
                count += 1
                probe.until(lambda: len(probe.lines()) >= count)
            found["held, failed: " + str(probe.lines()[-1].get("failed")) if held else "free"] += 1
    finally:
        probe.doCleanups()
    print(how, dict(found))


if __name__ == "__main__":
    main()
