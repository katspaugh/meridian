"""The `watch` action: one long-lived child of the app that builds the sidebar and the Manager state once per change.

Twice a second it looks at three cheap signals: the Beads signature, SQLite's `PRAGMA data_version` and the names in
the terminal socket folder. When one changed, or REBUILD seconds passed, it builds the rows once and derives the
Manager state from the same rows. The timed build catches what no signal shows, such as a transcript, a dead daemon
or the passing of time. An interrupted turn shows only in its transcript, so while a terminal is Working or Needs you
it runs every REBUILD seconds, and otherwise every IDLE_REBUILD seconds; each build keeps the blocked-task reminders
fresh. It writes one JSON object per line to stdout:

    {"type": "snapshot", "version": 1, "built": T, "order": [...], "streams": [...], "manager": {...}}
                                                                                         when the content changed
    {"type": "alive"}                                                                    at least every ALIVE seconds
    {"type": "error", "source": "streams" | "manager", "message": "..."}                 and it keeps going

`meridian feed` runs it for the app and puts what the activity tables say into the rows anew (core/crates/cli/src/feed.rs).
Without that program the app runs it itself, and shows the rows as they are here.

`order` holds the ID of every row, and `streams` only the rows that changed since the process's last snapshot, or all
of them in the first one and after an error: all rows together can be more than ten megabytes.

`built` is the time before the build read anything, so everything in the snapshot is at least that new.

What the app writes to stdin, one line, asks for a build at the next look, and for a snapshot also when nothing changed:
its `built` tells the app that what it did before is in the rows.

The signals are taken before each build. A change that lands during a build shows on the next look, so it leads to
exactly one more build however many changes came meanwhile.

Every RESUME seconds it also looks what became of the outside actions that a killed process left, in a thread beside
the loop.

It exits when stdin closes or its parent dies, so it never outlives the app. It owns no state and answers no gate:
killing it at any moment loses nothing.
"""
import json
import os
import sys
import threading
import time

from generated_states import State
import beads
import effects
import workstream_log as trace

VERSION = 1
POLL = 0.5
REBUILD = 10
# Less than BLOCKERS_FRESH_SECONDS in streams.py, so the reminders stay fresh between builds.
IDLE_REBUILD = 30
BUSY = (State.WORKING, State.NEEDS_YOU)
ALIVE = 10
RESUME = 10
# A build that has run this long is stuck: alive lines stop, so the app restarts this process.
STALLED = 60
MAX_ERROR = 2000


class Watch:
    def __init__(self, bridge, out, *, clock=time.time, monotonic=time.monotonic, sleep=time.sleep, exit=os._exit):
        self.bridge, self.out = bridge, out
        self.clock, self.monotonic, self.sleep, self.exit = clock, monotonic, sleep, exit
        self.write_lock = threading.Lock()
        self.asked = threading.Event()
        self.last_line = self.progress = monotonic()
        self.sent = self.seen = self.rebuilt = None
        self.signal_db = self.resuming = self.resumed = None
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

    def build(self, asked=False):
        """Emit a snapshot if the rows or the Manager state changed since the last one, or the app asked for one."""
        built = self.clock()
        try:
            # The blocked tasks' bookkeeping is written through signal_db, which does not see its own commits.
            rows = self.bridge.streams(own=self.signal_db)
        except Exception as error:
            self.signal_db.rollback()  # Whatever failed, no transaction stays open until the next check.
            return self.error("streams", error)
        try:
            manager = self.bridge.manager.state(self.bridge, rows)
        except Exception as error:
            self.error("manager", error)
            manager = None
        content = (rows, manager)
        if content != self.sent or asked:
            before = {row["id"]: row for row in self.sent[0]} if self.sent else {}
            self.sent = content
            self.emit(dict(type="snapshot", version=VERSION, built=built, order=[row["id"] for row in rows],
                           streams=[row for row in rows if before.get(row["id"]) != row], manager=manager))

    def period(self):
        """Seconds between timed builds: REBUILD while the last rows had a terminal at work, or none came yet."""
        if self.sent is None:
            return REBUILD
        busy = any(terminal.get("state") in BUSY for row in self.sent[0] for terminal in row.get("terminals") or [])
        return REBUILD if busy else IDLE_REBUILD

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
        while stdin.readline(4096):
            self.asked.set()
        self.exit(0)

    def resume(self, now):
        """Look whether a killed process left an outside action, and what became of it, without holding up the loop."""
        if self.resumed is not None and now - self.resumed < RESUME or self.resuming and self.resuming.is_alive():
            return
        self.resumed = now
        try:
            due = effects.due(self.signal_db)
        except Exception as error:
            return trace.record(f"watch resume check failed type={type(error).__name__}")
        if due:
            self.resuming = threading.Thread(target=self.finish_effects, daemon=True)
            self.resuming.start()

    def finish_effects(self):
        try:
            effects.resume(self.bridge)
        except Exception as error:
            trace.record(f"watch resume failed type={type(error).__name__}")

    def loop(self, iterations=None):
        while iterations is None or iterations > 0:
            if iterations is not None:
                iterations -= 1
            if self.orphaned():
                self.exit(0)
                return
            self.progress = now = self.monotonic()
            current, asked = self.signals(), self.asked.is_set()
            if current != self.seen or asked or self.rebuilt is None or now - self.rebuilt >= self.period():
                # Taken before the build, so what changes during it is seen next time: one more build, not a queue.
                if asked:  # One that came since is answered by the next build.
                    self.asked.clear()
                self.seen, self.rebuilt = current, now
                self.build(asked)
            self.resume(now)
            self.sleep(POLL)

    def run(self, stdin):
        self.signal_db = self.bridge.database()
        self.signal_db.commit()
        for target, args in ((self.follow_stdin, (stdin,)), (self.heartbeat, ())):
            threading.Thread(target=target, args=args, daemon=True).start()
        self.loop()


def run(bridge, stdin=None, out=None):
    Watch(bridge, out or sys.stdout).run(stdin or sys.stdin.buffer)
