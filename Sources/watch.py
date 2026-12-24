"""The `watch` action: one long-lived child of the app that builds the sidebar and the Manager state once per change.

Twice a second it looks at three cheap signals: the Beads signature, SQLite's `PRAGMA data_version` and the names in
the terminal socket folder. When one changed, or REBUILD seconds passed, it builds the rows once and derives the
Manager state from the same rows. The periodic build catches what no signal shows, such as a transcript, a dead
daemon or the passing of time. Once nothing has changed for QUIET seconds it runs only every IDLE_REBUILD seconds, so
an idle app costs little; meanwhile blocked-task reminders are kept fresh without a build, because they follow from
Beads alone and its signature has not changed. It writes one JSON object per line to stdout:

    {"type": "snapshot", "version": 1, "built": T, "streams": [...], "manager": {...}}   when the content changed
    {"type": "alive", "built": T}                                    after a build that found the content unchanged
    {"type": "alive"}                                                                    at least every ALIVE seconds
    {"type": "error", "source": "streams" | "manager", "message": "..."}                 and it keeps going

`built` is the time before the build read anything, so everything in the snapshot is at least that new. An alive line
with `built` says the last snapshot is still current at that time: the app starts a bot that is still due after its
last run only in a state built after the run ended, so it needs to hear that nothing changed.

The signals are taken before each build. A change that lands during a build shows on the next look, so it leads to
exactly one more build however many changes came meanwhile.

It exits when stdin closes or its parent dies, so it never outlives the app. It owns no state and answers no gate:
killing it at any moment loses nothing.
"""
import json
import os
import sys
import threading
import time

import beads
import workstream_log as trace

VERSION = 1
POLL = 0.5
REBUILD = 10
# One full build takes a few tenths of a second of CPU with hundreds of workstreams, so an idle app builds less often.
QUIET = 30
IDLE_REBUILD = 60
ALIVE = 10
# A build that has run this long is stuck: alive lines stop, so the app restarts this process.
STALLED = 60
MAX_ERROR = 2000


class Watch:
    def __init__(self, bridge, out, *, clock=time.time, monotonic=time.monotonic, sleep=time.sleep, exit=os._exit):
        self.bridge, self.out = bridge, out
        self.clock, self.monotonic, self.sleep, self.exit = clock, monotonic, sleep, exit
        self.write_lock = threading.Lock()
        self.last_line = self.progress = monotonic()
        self.sent = self.seen = self.rebuilt = self.confirmed = None
        self.changed = monotonic()
        self.signal_db = None
        self.parent = os.getppid()

    def emit(self, message):
        # ensure_ascii escapes newlines, U+2028 and every other character a line reader could split on.
        line = json.dumps(message, ensure_ascii=True, separators=(",", ":")) + "\n"
        with self.write_lock:
            try:
                self.out.write(line)
                self.out.flush()
            except (BrokenPipeError, ValueError):
                self.exit(0)  # The app is gone.
            self.last_line = self.monotonic()

    def signals(self):
        """What changes with every write that the rows may show. Never raises: an unreadable signal is None."""
        try:
            version = self.signal_db.execute("PRAGMA data_version").fetchone()[0]
        except Exception as error:
            trace.record(f"watch data_version failed type={type(error).__name__}")
            version = None
        try:
            sockets = sorted(os.listdir(self.bridge.TERMINALS))
        except OSError:
            sockets = None
        return beads.signature(self.bridge.ROOT / ".beads"), version, sockets

    def build(self):
        """Emit a snapshot if the rows or the Manager state changed since the last one. Returns whether this build
        confirmed the saved blocked tasks."""
        built = self.clock()
        try:
            # The blocked tasks' bookkeeping is written through signal_db, which does not see its own commits.
            rows = self.bridge.streams(own=self.signal_db)
        except Exception as error:
            self.error("streams", error)
            return False
        try:
            manager = self.bridge.manager.state(self.bridge, rows)
        except Exception as error:
            self.error("manager", error)
            manager = None
        content = (rows, manager)
        if content != self.sent:
            self.sent = content
            self.changed = self.monotonic()
            self.emit(dict(type="snapshot", version=VERSION, built=built, streams=rows, manager=manager))
        else:
            self.emit(dict(type="alive", built=built))
        try:
            # streams() renews blockers_seen to its own start whenever it confirms the saved blocked tasks.
            return float(self.bridge.manager_store.setting(self.signal_db, "blockers_seen", 0) or 0) >= built
        except Exception:
            return False

    def renew(self):
        """Keep blocked-task reminders fresh between idle builds. Only called while the Beads signature is the one a
        build confirmed them for; written through signal_db, so it does not wake this loop."""
        try:
            self.bridge.renew_blockers(self.signal_db, self.clock())
            self.signal_db.commit()
        except Exception as error:
            self.signal_db.rollback()
            trace.record(f"watch blocker renewal failed type={type(error).__name__}")

    def error(self, source, error):
        # The app shows the error until a snapshot comes, so the next good build sends one even if nothing changed.
        self.sent = None
        message = (str(error) or type(error).__name__)[:MAX_ERROR]
        trace.record(f"watch {source} failed type={type(error).__name__}")
        self.emit(dict(type="error", source=source, message=message))

    def orphaned(self):
        return self.parent != 1 and os.getppid() != self.parent

    def heartbeat(self):
        while True:
            self.sleep(ALIVE / 4)
            self.beat()

    def beat(self):
        """Runs beside the loop, so the app hears from a long build; a stuck one goes quiet and gets restarted."""
        if self.orphaned():
            self.exit(0)
        now = self.monotonic()
        if now - self.last_line >= ALIVE and now - self.progress < STALLED:
            self.emit(dict(type="alive"))

    def follow_stdin(self, stdin):
        while stdin.read(4096):
            pass
        self.exit(0)

    def loop(self, iterations=None):
        while iterations is None or iterations > 0:
            if iterations is not None:
                iterations -= 1
            if self.orphaned():
                self.exit(0)
                return
            self.progress = now = self.monotonic()
            current = self.signals()
            if current != self.seen:
                self.changed = now
            period = REBUILD if now - self.changed < QUIET else IDLE_REBUILD
            if current != self.seen or self.rebuilt is None or now - self.rebuilt >= period:
                # Taken before the build, so what changes during it is seen next time: one more build, not a queue.
                self.seen, self.rebuilt = current, now
                self.confirmed = current[0] if self.build() else None
            elif current[0] is not None and current[0] == self.confirmed:
                self.renew()
            self.sleep(POLL)

    def run(self, stdin):
        self.signal_db = self.bridge.database()
        self.signal_db.commit()
        for target, args in ((self.follow_stdin, (stdin,)), (self.heartbeat, ())):
            threading.Thread(target=target, args=args, daemon=True).start()
        self.loop()


def run(bridge, stdin=None, out=None):
    Watch(bridge, out or sys.stdout).run(stdin or sys.stdin.buffer)
