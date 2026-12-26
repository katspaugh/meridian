#!/usr/bin/env python3
"""Who gets a command that Python's `core_client.spool` takes back while the core claims it?
    scripts/probes/spool_take_back.py [SECONDS] [REVISION ...]
Processes call the real `spool` as the tables become Python's behind the file, and one process stands in for the core: it
lists the folder, renames each x.json to x.taken.json, reads it and removes it, as `Owner::empty` does
(core/crates/core/src/owner.rs). Runs for SECONDS (25) with core_client.py of each git revision, and with this checkout's
when none is given. Every command belongs to exactly one side: exits with 1 when both or neither has one, or a .partial
is left.
    scripts/probes/spool_take_back.py --core [SECONDS] [REVISION ...]
The same with this checkout's own `meridian serve` and activity_writes.py, in a temporary data folder:
- Processes report subagents of Codex, each a row of its own whose writes a trigger counts, and wait for no answer (WAIT is
  0), so that every command of the core's goes through the spool. Meanwhile the owner changes as with the app's buttons:
  `ask_for_owner`, then SIGTERM to the core and a new one. Every command must be applied once. The core
  never finds these late (`Turns::late`); --events counts those that it can.
- A core that is stopped (SIGSTOP) does not answer. As soon as a command is being left, another process takes the locks of
  the database that SQLite itself takes to recover it, so that the second look at the owner fails for real, and holds them
  until the caller has its answer or error. Then a new core must apply the command once.
What the cores write to stderr is counted, and none that ends too early is started again.
Exits with 1 when a command is applied twice or not at all, `spool` raises, or anything is left in the spool.
    scripts/probes/spool_take_back.py --events [SECONDS] [REVISION ...]
The switches of --core with agy_event, for SECONDS (12) with each way in which the core that gives the tables back ends: by
itself, by SIGKILL 0-100 ms after Python owns them, and by SIGKILL as soon as Python does. Each event begins the first turn
of a terminal of its own, so none is late because of another, and each terminal must have one turn. `without effect` counts
those that the core has applied without that. How each of these cores ended is counted by its exit status: one that should be
killed can have ended before. A core that ends before it has made the switch is started again, as the app does.
CARGO_TARGET_DIR names another build's folder, such as one from before a fix.
Exits with 1 as --core does, or when an event has no effect or no core ended in the way that is measured."""
import collections
import concurrent.futures
import contextlib
import fcntl
import importlib.util
import multiprocessing
import os
from pathlib import Path
import random
import signal
import sqlite3
import subprocess
import sys
import tempfile
import time

LEAVERS = 4
ITSELF, LATER, AT_ONCE = "ends by itself", "killed 0-100 ms after the switch", "killed at once"
HERE = Path(__file__).resolve().parents[2]


def leave(source, root, number, ended, results):
    spec = importlib.util.spec_from_file_location("core_client", source)
    client = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(client)
    kept, back = [], []
    while not ended.is_set():
        name, looks = f"{number}-{len(kept) + len(back)}", []

        def owns():
            looks.append(None)
            if len(looks) == 1:
                return True
            end = time.perf_counter() + random.random() * 0.0002
            while time.perf_counter() < end:
                pass
            return False
        (kept if client.spool(root, dict(id=name), owns) else back).append(name)
    results.put((kept, back))


def claim(folder, ended, results):
    taken = []
    while True:
        last = ended.is_set()  # Set once every leaver is done, so this look finds all that is left.
        for name in os.listdir(folder):
            if not name.endswith(".json"):
                continue
            path, mine = folder / name, folder / (name[:-len("json")] + "taken.json")
            try:
                os.rename(path, mine)
            except FileNotFoundError:
                continue  # Taken back.
            try:
                if mine.read_bytes():
                    taken.append(name[:-len(".json")])
                mine.unlink()
            except FileNotFoundError:
                pass  # Removed under the new name, so the core has not read it.
        if last:
            return results.put(taken)


def run(source, seconds):
    with tempfile.TemporaryDirectory() as root:
        folder = Path(root) / "spool"
        folder.mkdir(mode=0o700)
        over, left, results, claims = (multiprocessing.Event(), multiprocessing.Event(), multiprocessing.Queue(),
                                       multiprocessing.Queue())
        leavers = [multiprocessing.Process(target=leave, args=(source, root, number, over, results))
                   for number in range(LEAVERS)]
        core = multiprocessing.Process(target=claim, args=(folder, left, claims))
        for process in (core, *leavers):
            process.start()
        time.sleep(seconds)
        over.set()
        said = [results.get(timeout=30) for _ in leavers]
        left.set()
        taken = set(claims.get(timeout=30))
        for process in (core, *leavers):
            process.join()
        kept, back = (set().union(*(one[side] for one in said)) for side in (0, 1))
        both, neither = len(back & taken), len(kept - taken)
        partial = len(list(folder.glob("*.partial")))
        print(f"{len(kept) + len(back)} commands, {len(back)} taken back, {len(taken)} read by the core, "
              f"{both} by both, {neither} by neither, {partial} .partial left", flush=True)
        return not (both or neither or partial)


# MARK: With the real core

PROGRAM = Path(os.environ.get("CARGO_TARGET_DIR") or HERE / "core/target") / "debug/meridian"


def bridge(source):
    """activity_writes.py with the given core_client.py, and the bridge's database. MERIDIAN_HOME is set."""
    sys.path.insert(0, str(HERE / "Sources"))
    spec = importlib.util.spec_from_file_location("core_client", source)
    client = sys.modules["core_client"] = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(client)
    client.program = lambda: PROGRAM  # `source` may be a copy in another folder.
    import activity_writes
    import streams
    return activity_writes, client, streams


def noted(client):
    """The real `spool`, and what came of each call: whether it kept the file, and the error of a look at the owner."""
    said, spool = [], client.spool

    def noting(root, request, core_owns):
        looks = []

        def look():
            try:
                looks.append(core_owns())
            except Exception as error:
                looks.append(f"{type(error).__name__}: {error}")
                raise
            return looks[-1]
        said.append([looks, None])
        said[-1][1] = spool(root, request, look)
        return said[-1][1]
    client.spool = noting
    return said


def leave_commands(source, number, over, results, events):
    writes, client, streams = bridge(source)
    said, writes.WAIT = noted(client), 0
    count, raised = 0, []
    with contextlib.closing(streams.database()) as db:
        while not over.is_set():
            try:
                if events:
                    event = dict(conversationId="s", hookEventName="PreInvocation", invocationNum=0)
                    writes.agy_event(db, f"{number}-{count}", "launch", 1, event, None, None, True)
                else:
                    writes.codex_child(db, "t", f"{number}-{count}", "Title", "Subagent", "Working")
            except Exception as error:
                raised.append(f"{type(error).__name__}: {error}")
            count += 1
            time.sleep(0.001)
    results.put((count, sum(kept is True for _, kept in said),
                 sum(looks == [True, False] and kept is False for looks, kept in said), raised))


def serve():
    with open(Path(os.environ["MERIDIAN_HOME"]) / "core.err", "a") as said:
        return subprocess.Popen([PROGRAM, "serve"], stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=said)


def cores_said(root):
    """Each line that the cores wrote to stderr, and how often."""
    lines = collections.Counter((root / "core.err").read_text().splitlines())
    print(f"    the cores said: {dict(lines)}", flush=True)


def until(what, seconds=20, pause=0.01):
    end = time.monotonic() + seconds
    while not what():
        if time.monotonic() > end:
            return False
        time.sleep(pause)
    return True


def switches(source, seconds, root, db, streams, ending=None):
    """ending: how the core that gives the tables back ends. The next one is started after that. None: SIGTERM 0-100 ms after
    the switch, and the commands are no events."""
    import app_settings
    over, results, made = multiprocessing.Event(), multiprocessing.Queue(), 0
    leavers = [multiprocessing.Process(target=leave_commands, args=(source, number, over, results, ending is not None))
               for number in range(LEAVERS)]

    core, good, again, ends = serve(), True, 0, collections.Counter()

    def owner(word):
        def reached():
            nonlocal core, again
            ended = core.poll() is not None  # Looked at first: it can make the switch and end after the look at the owner.
            if db.execute("SELECT owner FROM activity_owner").fetchone() == (word,):
                return True
            if ended and ending:  # Such as when a slow disk keeps the database locked. The app starts another one, too.
                core, again = serve(), again + 1
            return False
        return reached
    good &= until(lambda: (root / "core.sock").exists())
    for process in leavers:
        process.start()
    end = time.monotonic() + seconds
    while time.monotonic() < end or made % 2:
        word = "core" if made % 2 else "python"
        app_settings.ask_for_owner(streams, word)
        core.terminate()
        old, core = core, serve()
        old.wait()
        good &= until(owner(word), 60 if ending else 20, 0 if ending == AT_ONCE else 0.01)
        made += 1
        if word == "python" and ending == ITSELF:
            core.wait()
        if ending != AT_ONCE or word == "core":
            time.sleep(random.random() * 0.1)
        if word == "python" and ending:
            if ending != ITSELF:
                core.kill()
            # A core that has given the tables back ends with 1, and says that they are Python's.
            ends[{-signal.SIGKILL: "killed", 1: "ended by themselves"}.get(core.wait(), "ended otherwise")] += 1
    over.set()
    said = [results.get(timeout=60) for _ in leavers]
    for process in leavers:
        process.join()
    good &= until(lambda: not list((root / "spool").iterdir()))
    core.terminate()
    core.wait()
    counted = ("SELECT total(turns),count(*) FROM agy_terminals WHERE turns>0" if ending else
               "SELECT count(*),count(DISTINCT child) FROM seen")
    applied, different = map(int, db.execute(counted).fetchone())
    calls, kept, back = (sum(one[part] for one in said) for part in range(3))
    raised = sum((one[3] for one in said), [])
    left = sorted(path.name for path in (root / "spool").iterdir())
    print(f"  {ending + ': ' if ending else ''}{made} switches, {calls} commands, {kept} kept for the core, {back} taken back, "
          f"{applied} applied, {different} different, {len(raised)} raised {sorted(set(raised))}, {len(left)} files left {left[:2]}",
          flush=True)
    if ending:
        print(f"    {calls - different} without effect; of {sum(ends.values())} cores that gave the tables back "
              + ", ".join(f"{ends[end]} {end}" for end in ("killed", "ended by themselves", "ended otherwise"))
              + f"; {again} started again", flush=True)
        good &= ends["ended by themselves" if ending == ITSELF else "killed"] > 0 and not ends["ended otherwise"]
    cores_said(root)
    return good and not raised and not left and calls == applied == different


def lock(root, ready, held, release):
    """Another process, because a process has no lock against itself."""
    with open(root / "activity.sqlite-shm", "r+b") as shm:
        ready.set()
        while not release.is_set() and not any(name.endswith(".partial") for name in os.listdir(root / "spool")):
            pass
        while not release.is_set():
            try:
                fcntl.lockf(shm, fcntl.LOCK_EX | fcntl.LOCK_NB, 8, 120)  # WAL_WRITE_LOCK to WAL_READ_LOCK(4).
                held.set()
                break
            except OSError:
                pass
        release.wait()


def locked(root, db, writes, said, name, call, applied):
    (root / "core.sock").unlink()  # The last core's.
    core = serve()
    good = until(lambda: writes.core_owns(db) and (root / "core.sock").exists())
    core.send_signal(signal.SIGSTOP)
    ready, held, release = (multiprocessing.Event() for _ in range(3))
    other = multiprocessing.Process(target=lock, args=(root, ready, held, release))
    other.start()
    ready.wait()
    said.clear()
    try:
        came = f"returns {call()!r}"
    except Exception as error:
        came = f"raises {type(error).__name__}: {error}"
    good &= held.is_set()
    release.set()
    other.join()
    before, left = applied(), [path.suffix for path in (root / "spool").iterdir()]
    core.kill()
    core.wait()
    core = serve()
    good &= until(lambda: not list((root / "spool").iterdir()))
    ids = db.execute("SELECT count(*) FROM core_applied WHERE id=?", (writes.last_id,)).fetchone()[0]
    core.terminate()
    core.wait()
    print(f"  {name}: looks at the owner {said[0][0]}, spool() {'raised' if said[0][1] is None else said[0][1]}, the caller's "
          f"command {came}; {left} left, applied {before} before a new core and {applied()} after, {ids} id", flush=True)
    return good and said[0][1] is True and left == [".json"] and (before, applied(), ids) == (0, 1, 1)


def real(source, seconds):
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder).resolve()
        os.environ["MERIDIAN_HOME"] = str(root)
        (root / "spool").mkdir(mode=0o700)
        writes, client, streams = bridge(source)
        said, ask = noted(client), client.ask

        def asked(root, request, wait):
            writes.last_id = request["id"]
            return ask(root, request, wait)
        client.ask = asked
        with contextlib.closing(streams.database()) as db:
            with db:
                db.execute("CREATE TABLE IF NOT EXISTS manager_settings (key TEXT PRIMARY KEY, value TEXT)")
                db.execute("CREATE TABLE seen (child TEXT)")
                db.execute("CREATE TRIGGER see AFTER INSERT ON codex_children BEGIN INSERT INTO seen VALUES (NEW.id); END")
                db.execute("INSERT INTO workstream_terminals VALUES ('o','w','opencode','OpenCode')")
                db.execute("INSERT INTO activity VALUES ('o','s','Working','Busy.',NULL)")
                db.execute("INSERT INTO manager_settings VALUES ('opencode_launch:o','launch')")
            good = switches(source, seconds, root, db, streams)
            # Large, so that writing it takes longer than it takes the other process to lock the database.
            writes.WAIT, large = 1.0, "x" * (4 << 20)
            good &= locked(root, db, writes, said, "opencode_state, which has a guess",
                           lambda: writes.opencode_state(db, "o", "s", "launch", "Finished", large, False),
                           lambda: db.execute("SELECT count(*) FROM activity WHERE id='o' AND detail=?", (large,)).fetchone()[0])
            good &= locked(root, db, writes, said, "codex_child, which has none",
                           lambda: writes.codex_child(db, "x", "child", large, "Subagent", "Working"),
                           lambda: db.execute("SELECT count(*) FROM codex_children WHERE title=?", (large,)).fetchone()[0])
            return good


def events(source, seconds):
    good = True
    for ending in (ITSELF, LATER, AT_ONCE):
        with concurrent.futures.ProcessPoolExecutor(1) as one:  # Each with a data folder of its own.
            good &= one.submit(events_of, source, seconds, ending).result()
    return good


def events_of(source, seconds, ending):
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder).resolve()
        os.environ["MERIDIAN_HOME"] = str(root)
        (root / "spool").mkdir(mode=0o700)
        _, _, streams = bridge(source)
        with contextlib.closing(streams.database()) as db:
            keys = [(f"{number}-{count}",) for number in range(LEAVERS) for count in range(int(seconds * 1000))]
            with db:
                db.executemany("INSERT INTO workstream_terminals VALUES (?,'w','agy','Antigravity')", keys)
                db.executemany("INSERT INTO activity VALUES (?,'s','Ready','Before.',NULL)", keys)
                db.executemany("INSERT INTO agy_terminals (id,launch,pid,turns) VALUES (?,'launch',1,0)", keys)
            return switches(source, seconds, root, db, streams, ending)


def main():
    words = sys.argv[1:]
    run_one, usual = {"--core": (real, 20), "--events": (events, 12)}.get((words or [None])[0], (run, 25))
    words = words if run_one is run else words[1:]
    seconds = float(words[0]) if words else usual
    good = True
    with tempfile.TemporaryDirectory() as folder:
        for revision in words[1:] or [None]:
            source = HERE / "Sources/core_client.py"
            if revision:
                text = subprocess.run(["git", "show", revision + ":Sources/core_client.py"], cwd=HERE, check=True,
                                      stdout=subprocess.PIPE).stdout
                source = Path(folder) / "core_client.py"
                source.write_bytes(text)
            print((revision or "this checkout") + ": ", end="", flush=True)
            if run_one is events:
                print(flush=True)
                good &= events(source, seconds)
            elif run_one is real:
                print(flush=True)
                # In a process of its own, which imports one core_client.py.
                with concurrent.futures.ProcessPoolExecutor(1) as one:
                    good &= one.submit(real, source, seconds).result()
            else:
                good &= run(source, seconds)
    return 0 if good else 1


if __name__ == "__main__":
    sys.exit(main())
