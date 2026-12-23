#!/usr/bin/env python3
"""Check that the sidebar's bridge calls survive Beads maintenance: they wait for the gate instead of failing.

Usage: gate_retry.py SOURCE SCRATCH [CHECKOUT]
SOURCE as for scratch_home.py, with a history of more than 250 MB. SCRATCH must not exist; only it is written.
CHECKOUT holds the Sources to test and defaults to this one. Needs Meridian's bd.
1. The gate is held for 3 s while bd is asked directly (refused) and through the bridge (waits, then answers).
2. beads-maintain flattens the store while the app's `list` and `manager-state` run every 3 s and an agent writes each second.
Without those pauses the store never comes free and maintenance ends busy after 300 s, which leaves it as it was.
"""
import collections, fcntl, json, os, subprocess, sys, threading, time
from pathlib import Path

if len(sys.argv) not in (3, 4):
    sys.exit(__doc__)
here = Path(__file__).resolve()
home = Path(sys.argv[2]).resolve()
sources = (Path(sys.argv[3]).resolve() if len(sys.argv) == 4 else here.parents[2]) / "Sources"
subprocess.run([sys.executable, here.with_name("scratch_home.py"), sys.argv[1], home], check=True, stdout=subprocess.DEVNULL)
BD = "/Applications/Meridian.app/Contents/Helpers/bd"
env = dict(os.environ, MERIDIAN_HOME=str(home), PATH=os.path.dirname(BD) + ":" + os.environ["PATH"])
env.pop("BEADS_DIR", None)


def call(args, **extra):
    started = time.monotonic()
    done = subprocess.run(args, env=dict(env, **extra), cwd=home, capture_output=True, text=True)
    return done, time.monotonic() - started


def bridge(action):
    return call(["/usr/bin/python3", str(sources / "streams.py"), action])


def bd(*args):
    return call([BD, *args], HOME=str(home), BEADS_DIR=str(home / ".beads"))


root = call(["/usr/bin/python3", "-c", f"import sys; sys.path.insert(0, {str(sources)!r}); import streams; print(streams.ROOT)"])[0]
if Path(root.stdout.strip()) != home:
    sys.exit(f"The bridge would use {root.stdout or root.stderr}, not {home}.")

print("== the gate is held for 3 s")
with (home / ".beads/embeddeddolt.gate.lock").open("a") as gate:
    fcntl.flock(gate, fcntl.LOCK_EX)
    threading.Timer(3, fcntl.flock, (gate, fcntl.LOCK_UN)).start()
    done, took = bd("list", "--limit", "1", "--json")
    print(f"bd list: exit {done.returncode} after {took:.1f} s, {'workspace gate busy' in done.stderr + done.stdout and 'workspace gate busy'}")
    done, took = bridge("list")
    print(f"bridge list: exit {done.returncode} after {took:.1f} s, {len(json.loads(done.stdout or '[]'))} workstreams {done.stderr[-200:]}")
    first_ok = done.returncode == 0

print("== beads-maintain beside the app's refresh and an agent's writes")
key = json.loads(bd("list", "--limit", "1", "--json")[0].stdout)[0]["id"]
stop, log = threading.Event(), collections.defaultdict(list)


def loop(pause, calls):
    while not stop.wait(pause):
        for name, run in calls.items():
            log[name].append(run())


threads = [threading.Thread(target=loop, args=item) for item in (
    (3, {name: lambda name=name: bridge(name) for name in ("list", "manager-state")}),
    (1, {"bd comment": lambda: bd("comment", key, f"probe {time.time()}")}))]
for thread in threads:
    thread.start()
done, took = bridge("beads-maintain")
stop.set()
for thread in threads:
    thread.join()
print(f"beads-maintain after {took:.0f} s: {done.stdout.strip() or done.stderr[-300:]}")
failed = 0
for name, runs in log.items():
    errors = [run.stderr.strip()[-200:] for run, _ in runs if run.returncode]
    failed += len(errors) if name != "bd comment" else 0
    print(f"{name}: {len(runs)} calls, longest {max(t for _, t in runs):.1f} s, {len(errors)} failed {errors[:2]}")
print("PASS" if first_ok and not failed and json.loads(done.stdout)["status"] == "flattened" else "FAIL")
