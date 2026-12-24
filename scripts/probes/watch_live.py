#!/usr/bin/env python3
"""Run `streams.py watch` on a scratch home and time how a hook write and a bd write reach its snapshots; then kill
its parent with SIGKILL, once as the app's pipe leaves it and once with the pipe's write end leaked to another process.

Usage: scripts/probes/watch_live.py SCRATCH_HOME      (about 30 s)
SCRATCH_HOME comes from scratch_home.py. The hook runs as an agent's would, through `streams.py hook`, for a terminal
this probe registers in the scratch activity.sqlite and answers for on its own socket. Nothing outside SCRATCH_HOME
and this probe's temporary folder is written.
"""
import json
import os
from pathlib import Path
import queue
import signal
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time

HERE = Path(__file__).resolve().parent
STREAMS = HERE.parents[1] / "Sources/streams.py"
TERMINAL, SESSION = "term-watchprobe", "watch-probe-session"


def environment(home, user):
    env = {key: value for key, value in os.environ.items() if not key.startswith(("BEADS_", "MERIDIAN_", "CLAUDE"))}
    helpers = "/Applications/Meridian.app/Contents/Helpers"  # bd only; this probe never touches the app's data.
    env.update(MERIDIAN_HOME=str(home), HOME=str(user), PATH=os.pathsep.join([helpers, "/usr/bin", "/bin"]))
    return env


def check_isolated(home):
    states = list((home / ".beads").rglob("repo_state.json"))
    if not states or any(json.loads(path.read_text()).get("backups") for path in states):
        sys.exit("The store's backup remote is still set: make the home with scratch_home.py.")
    if (home / ".beads").resolve() == (Path.home() / "Library/Application Support/Meridian/.beads").resolve():
        sys.exit("This is the live store.")


class Watch:
    def __init__(self, env):
        self.process = subprocess.Popen([sys.executable, str(STREAMS), "watch"], env=env, stdin=subprocess.PIPE,
                                        stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.lines = queue.Queue()
        threading.Thread(target=self.read, daemon=True).start()

    def read(self):
        for line in self.process.stdout:
            self.lines.put((time.monotonic(), time.time(), json.loads(line)))

    def until(self, condition, timeout=60):
        deadline = time.monotonic() + timeout
        while True:
            arrived, wall, message = self.lines.get(timeout=max(0.01, deadline - time.monotonic()))
            if message["type"] == "error":
                print("  error line:", message["message"][:200])
            if condition(message):
                return arrived, wall, message

    def stop(self):
        self.process.stdin.close()
        return self.process.wait(timeout=10)


def terminal_row(message):
    for row in message.get("streams") or []:
        for terminal in row["terminals"]:
            if terminal["id"] == TERMINAL:
                return row, terminal
    return None, None


class Committed:
    """Notes when a write becomes visible to a reader other than the writer, by looking every 5 ms."""
    def __init__(self, check):
        self.at = None
        self.done = threading.Event()
        threading.Thread(target=self.poll, args=(check,), daemon=True).start()

    def poll(self, check):
        while not self.done.is_set():
            if check():
                self.at = time.monotonic()
                return
            time.sleep(0.005)


def report(name, started, finished, committed, arrived, wall, message):
    committed.done.set()
    read = wall - message["built"]
    latency = arrived - committed.at
    ok = latency <= 1 + read
    print(f"{name}: command ran {finished - started:.2f} s, its write was visible {committed.at - started:.2f} s "
          f"after it started; in a snapshot {latency:.2f} s after the write; that snapshot's build took {read:.2f} s; "
          f"limit 1 s + one build = {1 + read:.2f} s: {'PASS' if ok else 'FAIL'}")
    return ok


def alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    state = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True).stdout.strip()
    return bool(state) and not state.startswith("Z")


PARENT = """import subprocess, sys, time
watch = subprocess.Popen(sys.argv[2:], stdin=subprocess.PIPE, stdout=subprocess.DEVNULL)
holder = None
if sys.argv[1] == "leak":
    # Another child inherits the write end of watch's stdin, as a terminal could if the app leaked it.
    holder = subprocess.Popen(["sleep", "60"], pass_fds=[watch.stdin.fileno()])
print(watch.pid, holder.pid if holder else 0, flush=True)
time.sleep(600)
"""


def kill_parent(env, mode):
    parent = subprocess.Popen([sys.executable, "-c", PARENT, mode, sys.executable, str(STREAMS), "watch"], env=env,
                              stdout=subprocess.PIPE, text=True)
    child, holder = map(int, parent.stdout.readline().split())
    time.sleep(3)  # Past the first build.
    print(f"{mode}: parent {parent.pid}, watch {child} running: {alive(child)}")
    parent.kill()
    parent.wait()
    killed = time.monotonic()
    while alive(child) and time.monotonic() - killed < 15:
        time.sleep(0.05)
    gone = not alive(child)
    print(f"{mode}: SIGKILL to the parent; watch {'exited' if gone else 'STILL RUNNING'} after "
          f"{time.monotonic() - killed:.2f} s: {'PASS' if gone and time.monotonic() - killed < 5 else 'FAIL'}")
    if not gone:
        os.kill(child, signal.SIGKILL)
    if holder:
        print(f"{mode}: the process holding the write end, {holder}, still runs: {alive(holder)}")
        os.kill(holder, signal.SIGKILL)
    return gone


def main(home):
    home = Path(home).resolve()
    check_isolated(home)
    print(subprocess.run(["uptime"], capture_output=True, text=True).stdout.strip())
    with tempfile.TemporaryDirectory() as temp:
        user = Path(temp) / "user"
        user.mkdir()
        env = environment(home, user)
        ok = True
        watch = Watch(env)
        arrived, wall, first = watch.until(lambda m: m["type"] == "snapshot")
        print(f"first snapshot: {len(first['streams'])} rows, built in {wall - first['built']:.2f} s")
        stream = next(row for row in first["streams"] if row["state"] != "Done" and not row.get("parentStream"))
        # A terminal of that workstream, with a daemon that answers, as a launch leaves it.
        sockets = Path(subprocess.run([sys.executable, "-c", "import sys; sys.path.insert(0, sys.argv[1]); "
                                       "import meridian_paths as m; from pathlib import Path; "
                                       "print(m.terminal_paths(Path(sys.argv[2]), Path(sys.argv[2]))[1])",
                                       str(STREAMS.parent), str(home)], capture_output=True, text=True).stdout.strip())
        daemon = socket.socket(socket.AF_UNIX)
        (sockets / TERMINAL).unlink(missing_ok=True)
        daemon.bind(str(sockets / TERMINAL))
        daemon.listen()
        db = sqlite3.connect(home / "activity.sqlite", timeout=10)
        with db:
            db.execute("INSERT OR REPLACE INTO workstream_terminals VALUES (?,?,'claude','Claude probe')", (TERMINAL, stream["id"]))
            db.execute("INSERT OR REPLACE INTO activity VALUES (?,?,'Ready','Claude is ready for a prompt.',NULL)",
                       (TERMINAL, SESSION))
        watch.until(lambda m: terminal_row(m)[1] is not None)
        time.sleep(2)
        print(f"workstream {stream['id']}: terminal {TERMINAL} registered")

        event = json.dumps(dict(hook_event_name="UserPromptSubmit", session_id=SESSION, prompt="Probe prompt", cwd=stream["folder"]))
        reader = sqlite3.connect(home / "activity.sqlite", timeout=10, check_same_thread=False)
        version = lambda: reader.execute("PRAGMA data_version").fetchone()[0]
        before = version()
        # The first commit by another connection after this; a build of watch's in that moment counts too, so the
        # time can only come out longer.
        committed = Committed(lambda: version() != before)
        started = time.monotonic()
        subprocess.run([sys.executable, str(STREAMS), "hook", TERMINAL, SESSION], input=event, text=True, env=env,
                       capture_output=True, check=True)
        finished = time.monotonic()
        found = watch.until(lambda m: (terminal_row(m)[1] or {}).get("state") == "Working")
        ok &= report("hook write (UserPromptSubmit -> Working)", started, finished, committed, *found)

        title = f"Watch probe {int(time.time())}"
        beads = dict(env, HOME=str(home), BEADS_DIR=str(home / ".beads"))
        time.sleep(2)
        sys.path.insert(0, str(STREAMS.parent))
        import beads as beads_store
        before = beads_store.signature(home / ".beads")
        # bd's commit rewrites Dolt's manifest, which changes the store's signature.
        committed = Committed(lambda: beads_store.signature(home / ".beads") != before)
        started = time.monotonic()
        subprocess.run(["bd", "update", stream["id"], "--title", title], env=beads, cwd=home, capture_output=True, check=True)
        finished = time.monotonic()
        found = watch.until(lambda m: any(row["id"] == stream["id"] and row["title"] == title for row in m.get("streams") or []))
        ok &= report("bd write (bd update --title)", started, finished, committed, *found)
        print("watch exit status after stdin closed:", watch.stop())
        with db:
            db.execute("DELETE FROM workstream_terminals WHERE id=?", (TERMINAL,))
            db.execute("DELETE FROM activity WHERE id=?", (TERMINAL,))
        daemon.close()
        (sockets / TERMINAL).unlink(missing_ok=True)
        ok &= kill_parent(env, "pipe")
        ok &= kill_parent(env, "leak")
    print("PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    sys.exit(main(sys.argv[1]))
