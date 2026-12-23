#!/usr/bin/env python3
"""Run beads-maintain once on scratch homes made from a Beads backup, and check the result from outside.

Usage: beads_maintain_live.py SOURCE SCRATCH    (SOURCE as for scratch_home.py; SCRATCH must not exist)
Three homes, one after another: "quiet" has no other user, "busy" has an agent that comments, labels and creates child
tasks all through the run, and "crowded" has two such agents and three loops that list every issue, as the app does. Needs the dolt command and Meridian's bd. Nothing outside SCRATCH is written.
"""
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import time

HERE = Path(__file__).resolve().parent
BD = "/Applications/Meridian.app/Contents/Helpers/bd"


def maintain(home):
    env = dict(os.environ, MERIDIAN_HOME=str(home), PATH=os.path.dirname(BD) + os.pathsep + os.environ["PATH"])
    env.pop("BEADS_DIR", None)
    root = subprocess.run([sys.executable, "-c", "import streams; print(streams.ROOT)"], cwd=HERE.parents[1] / "Sources",
                          env=env, capture_output=True, text=True, check=True).stdout.strip()
    if Path(root) != home:
        sys.exit(f"The bridge would use {root}, not {home}.")
    done = subprocess.run([sys.executable, str(HERE.parents[1] / "Sources/streams.py"), "beads-maintain"], env=env,
                          capture_output=True, text=True)
    return done.stdout.strip() or done.stderr.strip()


def bd(home, *args):
    started = time.monotonic()
    done = subprocess.run([BD, *args], cwd=home, env=dict(os.environ, HOME=str(home), BEADS_DIR=str(home / ".beads")),
                          capture_output=True, text=True)
    return done, time.monotonic() - started


def write(home, name, stop, log):
    parent = json.loads(bd(home, "list", "--limit", "1", "--json")[0].stdout)[0]["id"]
    turn = 0
    while not stop.is_set():
        turn += 1
        for args in (("create", f"Probe {name} {turn}", "--parent", parent, "--silent"),
                     ("comment", parent, f"probe {name} {turn}"), ("label", "add", parent, f"probe-{name}-{turn}")):
            log.append((args, *bd(home, *args)))


def read(home, stop, log):
    while not stop.is_set():
        args = ("list", "--all", "--limit", "0", "--json")
        log.append((args, *bd(home, *args)))


def kept(issues, args, done):
    if args[0] == "create":
        return done.stdout.strip() in issues
    issue = issues[args[1] if args[0] == "comment" else args[2]]
    return args[-1] in ([c["text"] for c in issue["comments"]] if args[0] == "comment" else issue["labels"])


def scenario(source, home, writers, readers):
    subprocess.run([sys.executable, str(HERE / "scratch_home.py"), source, str(home)], check=True, stdout=subprocess.DEVNULL)
    stop, log = threading.Event(), []
    others = [threading.Thread(target=write, args=(home, n, stop, log)) for n in range(writers)]
    others += [threading.Thread(target=read, args=(home, stop, log)) for _ in range(readers)]
    for thread in others:
        thread.start()
    result = maintain(home)
    stop.set()
    for thread in others:
        thread.join()
    print(f"{home.name}: beads-maintain printed {result}")
    print(f"{home.name}: backups {sorted(p.name for p in (home / 'backups').iterdir())}")
    if json.loads(result)["status"] == "busy":
        print(f"{home.name}: the next run, with nobody else there, printed {maintain(home)}")
    if others:
        issues = {i["id"]: i for i in map(json.loads, bd(home, "export", "--all")[0].stdout.strip().split("\n"))}
        wrote = [(args, done) for args, done, _ in log if args[0] != "list" and not done.returncode]
        refused = [done.stderr.strip()[-120:] for _, done, _ in log if done.returncode]
        print(f"{home.name}: {len(log)} other bd commands, the slowest took {max(t for *_, t in log):.1f} s, {len(refused)} "
              f"were refused{': ' + refused[0] if refused else ''}; {len(wrote)} writes succeeded and "
              f"{sum(kept(issues, *w) for w in wrote)} of them are in the store")
    sys.stdout.flush()


def main(source, scratch):
    scratch = Path(scratch).resolve()
    scratch.mkdir()
    for name, writers, readers in (("quiet", 0, 0), ("busy", 1, 0), ("crowded", 2, 3)):
        scenario(source, scratch / name, writers, readers)
    backup, = (scratch / "quiet/backups").iterdir()
    print("quiet: content hash of every table in the two clones", flush=True)
    subprocess.run([sys.executable, str(HERE / "beads_compare.py"), str(backup), str(scratch / "tables")], check=True)


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    main(*sys.argv[1:])
