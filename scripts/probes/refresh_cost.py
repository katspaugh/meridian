#!/usr/bin/env python3
"""Time the sidebar refresh on a scratch home and count the bd processes it starts.

Usage: refresh_cost.py HOME [EARLIER_SOURCES [RUNS]]
HOME is made by scratch_home.py; never pass the live data folder. Runs `list` RUNS times (default 20) with this
checkout's Sources, and in turn with EARLIER_SOURCES when given, so both meet the same load on a busy Mac. CPU seconds,
which include bd, depend less on that load. Then runs `list` again once the saved answer is over 60 s old.
"""
import json
import os
from pathlib import Path
import resource
import shutil
import statistics
import subprocess
import sys
import tempfile
import time

BD = "/Applications/Meridian.app/Contents/Helpers/bd"
load = lambda: " ".join(f"{value:.1f}" for value in os.getloadavg())


def cpu():
    used = resource.getrusage(resource.RUSAGE_CHILDREN)
    return used.ru_utime + used.ru_stime


def main(home, earlier=None, runs=20):
    home = Path(home).resolve()
    if home == Path.home() / "Library/Application Support/Meridian" or not (home / ".beads").is_dir():
        sys.exit("Pass a scratch home made by scratch_home.py.")
    versions = dict(after=Path(__file__).resolve().parents[2] / "Sources")
    if earlier:
        versions = dict(before=Path(earlier).resolve(), **versions)
    shutil.rmtree(home / "cache", ignore_errors=True)
    with tempfile.TemporaryDirectory() as tools:
        log = Path(tools) / "log"
        log.touch()
        shim = Path(tools) / "bd"
        shim.write_text(f'#!/bin/sh\necho "$*" >> "{log}"\nexec "{BD}" "$@"\n')
        shim.chmod(0o700)
        env = dict(os.environ, MERIDIAN_HOME=str(home), PATH=tools + os.pathsep + os.environ["PATH"])

        def refresh(sources, action="list"):
            """(seconds, CPU seconds, bd processes, rows)"""
            seen, used, start = len(log.read_text().splitlines()), cpu(), time.monotonic()
            done = subprocess.run(["/usr/bin/python3", str(sources / "streams.py"), action], env=env,
                                  capture_output=True, text=True)
            seconds = time.monotonic() - start
            if done.returncode:
                sys.exit(f"{action} failed: {done.stderr}")
            return seconds, cpu() - used, len(log.read_text().splitlines()) - seen, len(json.loads(done.stdout))
        print("load average before:", load())
        results, read = {name: [] for name in versions}, time.monotonic()
        for _ in range(int(runs)):
            for name, sources in versions.items():
                results[name].append(refresh(sources))
        print(f"{results['after'][0][3]} workstreams, all runs within {time.monotonic() - read:.0f} s; load average: {load()}")
        for name, rows in results.items():
            seconds, used, started, _ = zip(*rows)
            print(f"{name:6} list n={len(rows)} p50={statistics.median(seconds):.2f} max={max(seconds):.2f} s, "
                  f"CPU p50={statistics.median(used):.2f} s, bd processes by run: {' '.join(map(str, started))}")
            print("       seconds:", " ".join(f"{value:.2f}" for value in seconds))
        for name, sources in versions.items():
            seconds, _, started, _ = refresh(sources, "manager-state")
            print(f"{name:6} manager-state {seconds:.2f} s, bd processes: {started}")
        saved = json.loads((home / "cache/issues.json").read_text())["read"]
        time.sleep(max(0, saved + 60.5 - time.time()))
        seconds, _, started, _ = refresh(versions["after"])
        print(f"after  list, answer over 60 s old: {seconds:.2f} s, bd processes: {started}")


if __name__ == "__main__":
    if not 2 <= len(sys.argv) <= 4:
        sys.exit(__doc__)
    main(*sys.argv[1:])
