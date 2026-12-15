#!/usr/bin/env python3
"""Live check of the footer's Antigravity reading against the real `agy` CLI.

Runs Meridian's usage_limits (from Sources/, or the Resources folder given as the first argument) in a temporary
folder: one normal reading, one run cut off by its watcher, and a stale marker naming an unrelated program.
Needs `agy` on PATH and signed in. Prints raw `ps -ww` lines so the processes can be checked by eye.
"""
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, sys.argv[1] if len(sys.argv) > 1 else str(Path(__file__).resolve().parents[2] / "Sources"))
import usage_limits as usage

failed = 0


def check(ok, what):
    global failed
    failed += not ok
    print(("PASS " if ok else "FAIL ") + what)


def tree(pid):
    """The watcher and its agy child, as ps shows them without truncation."""
    lines = subprocess.run(["ps", "-ww", "-axo", "pid=,ppid=,etime=,command="], capture_output=True, text=True).stdout
    return [line.strip() for line in lines.splitlines() if line.split()[0] == str(pid) or line.split()[1] == str(pid)]


print("usage_limits from", usage.__file__)
print("agy at", subprocess.run(["which", "agy"], capture_output=True, text=True).stdout.strip())
with tempfile.TemporaryDirectory() as root, \
     patch.object(usage, "codex", return_value=dict(windows=[])), patch.object(usage, "claude", return_value=dict(windows=[])):
    print("== a normal refresh")
    began = time.time()
    reading = usage.report(root)["agy"]
    normal = time.time() - began
    print("  took %.1f s:" % normal, reading)
    check(bool(reading.get("windows")), "the real agy answered with windows")
    first = reading.get("measured", 0)

    print("== a run past its limit (limit 0.5 s)")
    with patch.object(usage, "AGY_LIMIT", 0.5), patch.object(usage, "AGY_WAIT", 0.1):
        job = usage.AgyUsage(root)
        job.start()
        watcher = job.process.pid
        time.sleep(0.3)
        before = tree(watcher)
        print("  while running:", *before, sep="\n    ")
        child = [line.split()[0] for line in before if line.split()[1] == str(watcher)]
        check(any("agy usage --json" in line for line in before), "the watcher runs the real agy usage --json")
        job.process.wait(timeout=10)
        ended = time.time() - job.started
        output = job.output.read_text() if job.output.exists() else "(no output file)"
        print("  watcher exited %.2f s after the start; a whole agy usage took %.1f s above; output: %r"
              % (ended, normal, output[:80]))
        after = tree(watcher) + [line for pid in child for line in tree(pid)]
        print("  after the limit:", *(after or ["(no process left)"]), sep="\n    ")
        alive = subprocess.run(["ps", "-p", ",".join(child) or "0"], capture_output=True).returncode == 0
        check(child and not alive, "agy is gone")
        check(ended < normal / 2 and output == "", "the watcher cut agy off: it exited well before agy answers, "
                                                   "and agy wrote nothing")
        print("  next reading:", usage.report(root)["agy"])

    print("== a finished answer collected after the limit")
    # The refresh above started a run of its own; let it finish and collect it first.
    deadline = time.time() + 30
    while usage.AgyUsage(root).running() is not None and time.time() < deadline:
        time.sleep(0.2)
    if (Path(root) / "agy-usage.pid").exists():
        usage.AgyUsage(root).collect()
    first = usage.read(Path(root) / "agy-usage.json").get("measured", first)
    job = usage.AgyUsage(root)
    job.start()
    job.process.wait(timeout=30)
    pid = job.process.pid
    job.marker.write_text(f"{pid} {time.time() - usage.AGY_LIMIT - usage.AGY_GRACE - 600}")
    check(job.output.exists() and job.output.stat().st_size > 0, "the real agy finished and wrote its answer")
    later = usage.AgyUsage(root)
    later.start()  # Collects the finished answer, then starts its own run.
    cached = usage.read(job.cache)
    print("  collected:", cached)
    check(bool(cached.get("windows")) and cached.get("measured", 0) > first, "the old finished answer was read")
    later.process.wait(timeout=30)
    later.collect()

    print("== a stale marker naming an unrelated program")
    previous = usage.read(job.cache).get("measured", 0)
    other = subprocess.Popen(["sleep", "30"])
    (Path(root) / "agy-usage.pid").write_text(f"{other.pid} {time.time() - usage.AGY_LIMIT - usage.AGY_GRACE - 1}")
    reading = usage.report(root)["agy"]
    time.sleep(0.2)
    print("  reading:", reading)
    check(other.poll() is None, "the unrelated program is untouched")
    check(bool(reading.get("windows")) and reading.get("measured", 0) > previous,
          "a new run answered (measured %.3f, previous %.3f)" % (reading.get("measured", 0), previous))
    other.kill()
    other.wait()

print(failed, "failed")
sys.exit(1 if failed else 0)
