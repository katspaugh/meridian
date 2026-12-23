#!/usr/bin/env python3
"""How long bd flatten takes, and how long it holds other bd commands up, beside others that never pause.

Usage: beads_flatten_contention.py SOURCE SCRATCH    (SOURCE as for scratch_home.py; SCRATCH must not exist)
Give it a flattened backup: it adds 1,600 commits with the dolt command first. Works only on copies in SCRATCH.
"""
import os
from pathlib import Path
import subprocess
import sys
import threading
import time

BD = "/Applications/Meridian.app/Contents/Helpers/bd"


def grow(home):
    sql = "".join(f"update issues set notes=concat('note {i} ', left(coalesce(notes,''),200)) where id=(select id from "
                  f"(select id from issues order by id limit 1 offset {i * 7 % 3900}) t); call dolt_commit('-am','w{i}');\n"
                  for i in range(1600))
    subprocess.run(["dolt", "sql"], cwd=home / ".beads/embeddeddolt/mx", input=sql, text=True, stdout=subprocess.DEVNULL, check=True)


def scenario(first, writers, readers, results):
    home = first.with_name(f"w{writers}r{readers}")
    subprocess.run(["cp", "-cR", str(first), str(home)], check=True)
    stop, log = threading.Event(), []

    def bd(*args):
        started = time.monotonic()
        done = subprocess.run([BD, *args], cwd=home, env=dict(os.environ, HOME=str(home), BEADS_DIR=str(home / ".beads")),
                              capture_output=True, text=True)
        return started, time.monotonic(), done.returncode, done.stdout

    def loop(*args):
        while not stop.is_set():
            log.append(bd(*args))

    threads = [threading.Thread(target=loop, args=("create", "x")) for _ in range(writers)]
    threads += [threading.Thread(target=loop, args=("list", "--all", "--limit", "0", "--json")) for _ in range(readers)]
    for thread in threads:
        thread.start()
    time.sleep(6)
    start, end, code, output = bd("flatten", "--force")
    time.sleep(3)
    stop.set()
    for thread in threads:
        thread.join()
    beside = [e - s for s, e, *_ in log if e > start and s < end]
    apart = [e - s for s, e, *_ in log if not (e > start and s < end)]
    store = next((line.strip() for line in output.split("\n") if "Store:" in line), output[-200:])
    results.append(f"{writers} writers, {readers} readers: flatten exits {code} after {end - start:.1f} s, {store}; slowest other "
                   f"command {max(beside):.1f} s beside it, {max(apart, default=0):.1f} s otherwise; "
                   f"{sum(1 for entry in log if entry[2])} of {len(log)} failed")


def main(source, scratch):
    scratch = Path(scratch).resolve()
    scratch.mkdir()
    first, results = scratch / "first", []
    subprocess.run([sys.executable, str(Path(__file__).with_name("scratch_home.py")), source, str(first)], check=True)
    grow(first)
    runs = [threading.Thread(target=scenario, args=(first, *counts, results)) for counts in ((1, 0), (0, 1), (2, 3))]
    for run in runs:
        run.start()
    for run in runs:
        run.join()
    print("\n".join(sorted(results)))


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    main(*sys.argv[1:])
