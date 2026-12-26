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
  `ask_for_owner`, then SIGTERM to the core and a new one. Every command must be applied once. They are not commands of an
  agent's event, such as agy_event: when the core is killed while it gives the tables back, the next one can take such a
  command for late (`Turns::late`), whoever left it, and then it has the command but changes no state.
- A core that is stopped (SIGSTOP) does not answer. As soon as a command is being left, another process takes the locks of
  the database that SQLite itself takes to recover it, so that the second look at the owner fails for real, and holds them
  until the caller has its answer or error. Then a new core must apply the command once.
Exits with 1 when a command is applied twice or not at all, `spool` raises, or anything is left in the spool."""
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


def leave_children(source, number, over, results):
    writes, client, streams = bridge(source)
    said, writes.WAIT = noted(client), 0
    count, raised = 0, []
    with contextlib.closing(streams.database()) as db:
        while not over.is_set():
            try:
                writes.codex_child(db, "t", f"{number}-{count}", "Title", "Subagent", "Working")
            except Exception as error:
                raised.append(f"{type(error).__name__}: {error}")
            count += 1
            time.sleep(0.001)
    results.put((count, sum(kept is True for _, kept in said),
                 sum(looks == [True, False] and kept is False for looks, kept in said), raised))


def serve():
    return subprocess.Popen([PROGRAM, "serve"], stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def until(what, seconds=20):
    end = time.monotonic() + seconds
    while not what():
        if time.monotonic() > end:
            return False
        time.sleep(0.01)
    return True


def switches(source, seconds, root, db, streams):
    import app_settings
    over, results, made = multiprocessing.Event(), multiprocessing.Queue(), 0
    leavers = [multiprocessing.Process(target=leave_children, args=(source, number, over, results)) for number in range(LEAVERS)]

    def owner(word):
        return lambda: db.execute("SELECT owner FROM activity_owner").fetchone() == (word,)
    core, good = serve(), True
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
        good &= until(owner(word))
        made += 1
        time.sleep(random.random() * 0.1)
    over.set()
    said = [results.get(timeout=60) for _ in leavers]
    for process in leavers:
        process.join()
    good &= until(lambda: not list((root / "spool").iterdir()))
    core.terminate()
    core.wait()
    applied, different = db.execute("SELECT count(*),count(DISTINCT child) FROM seen").fetchone()
    calls, kept, back = (sum(one[part] for one in said) for part in range(3))
    raised = sum((one[3] for one in said), [])
    left = sorted(path.name for path in (root / "spool").iterdir())
    print(f"  {made} switches, {calls} commands, {kept} kept for the core, {back} taken back, {applied} applied, {different} "
          f"different, {len(raised)} raised {sorted(set(raised))}, {len(left)} files left {left[:2]}", flush=True)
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


def main():
    words = sys.argv[1:]
    run_one, usual = (real, 20) if words[:1] == ["--core"] else (run, 25)
    words = words[1:] if run_one is real else words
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
            if run_one is real:
                print(flush=True)
                # In a process of its own, which imports one core_client.py.
                with concurrent.futures.ProcessPoolExecutor(1) as one:
                    good &= one.submit(real, source, seconds).result()
            else:
                good &= run(source, seconds)
    return 0 if good else 1


if __name__ == "__main__":
    sys.exit(main())
