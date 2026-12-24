#!/usr/bin/env python3
"""Measure the CPU `streams.py watch` uses over 60 idle seconds on a scratch home, its bd reads included.

Usage: scripts/probes/watch_idle_cpu.py SCRATCH_HOME [SECONDS]     (about 85 s)
SCRATCH_HOME comes from scratch_home.py, and scratch_activity.py may add a copy of the live activity database to it.
Nothing writes to it and no terminal there works, so once the first build's own writes have passed watch only polls,
builds every IDLE_REBUILD seconds and reads Beads again when its cached list is older than 60 s. The kernel's own
accounting for the process gives the CPU time: proc_pid_rusage counts the process and every child it has waited for,
so each bd it ran is in it.
"""
import ctypes
import json
import os
from pathlib import Path
import queue
import subprocess
import sys
import tempfile
import threading
import time

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from watch_live import STREAMS, check_isolated, environment  # noqa: E402
sys.path.insert(0, str(STREAMS.parent))
import watch as watch_module  # noqa: E402


class Usage(ctypes.Structure):
    """struct rusage_info_v2 from <sys/resource.h>."""
    _fields_ = [("uuid", ctypes.c_uint8 * 16)] + [(name, ctypes.c_uint64) for name in (
        "user", "system", "pkg_idle_wkups", "interrupt_wkups", "pageins", "wired_size", "resident_size",
        "phys_footprint", "proc_start_abstime", "proc_exit_abstime", "child_user", "child_system",
        "child_pkg_idle_wkups", "child_interrupt_wkups", "child_pageins", "child_elapsed_abstime",
        "diskio_bytesread", "diskio_byteswritten")]


class Timebase(ctypes.Structure):
    _fields_ = [("numer", ctypes.c_uint32), ("denom", ctypes.c_uint32)]


libc = ctypes.CDLL(None, use_errno=True)
timebase = Timebase()
libc.mach_timebase_info(ctypes.byref(timebase))


def cpu(pid):
    """(own, children) CPU seconds. rusage_info times are in Mach absolute time units."""
    usage = Usage()
    if libc.proc_pid_rusage(pid, 2, ctypes.byref(usage)):
        raise OSError(ctypes.get_errno(), "proc_pid_rusage")
    seconds = lambda ticks: ticks * timebase.numer / timebase.denom / 1e9
    return seconds(usage.user + usage.system), seconds(usage.child_user + usage.child_system)


def ps_seconds(pid):
    text = subprocess.run(["ps", "-o", "time=", "-p", str(pid)], capture_output=True, text=True).stdout.strip()
    minutes, seconds = text.split(":")
    return int(minutes) * 60 + float(seconds)


def main(home, window=60.0):
    home = Path(home).resolve()
    check_isolated(home)
    with tempfile.TemporaryDirectory() as temp:
        user = Path(temp) / "user"
        user.mkdir()
        watch = subprocess.Popen([sys.executable, str(STREAMS), "watch"], env=environment(home, user),
                                 stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        lines = queue.Queue()
        kind = lambda line: "build: snapshot" if line["type"] == "snapshot" else (
            "build: unchanged" if "built" in line else line["type"])
        threading.Thread(target=lambda: [lines.put(kind(json.loads(line))) for line in watch.stdout], daemon=True).start()
        while lines.get(timeout=120) != "build: snapshot":
            pass
        # The first build's own writes lead to one more, and its periodic builds come every IDLE_REBUILD seconds.
        time.sleep(watch_module.REBUILD + 5)
        while not lines.empty():
            lines.get()
        print("load averages before:", os.getloadavg())
        own, children = cpu(watch.pid)
        ps_before, start = ps_seconds(watch.pid), time.monotonic()
        time.sleep(window)
        own_after, children_after = cpu(watch.pid)
        ps_after, elapsed = ps_seconds(watch.pid), time.monotonic() - start
        print("load averages after: ", os.getloadavg())
        seen = []
        while not lines.empty():
            seen.append(lines.get())
        used = own_after - own + children_after - children
        print(f"over {elapsed:.1f} s: watch {own_after - own:.3f} s CPU (ps says {ps_after - ps_before:.2f} s), "
              f"its bd children {children_after - children:.3f} s; total {used:.3f} s = {100 * used / elapsed:.2f}% "
              f"of one core: {'PASS' if used / elapsed < 0.02 else 'FAIL'} (limit 2%)")
        print(f"lines meanwhile: {', '.join(f'{seen.count(t)} {t}' for t in sorted(set(seen))) or 'none'}")
        watch.stdin.close()
        watch.wait(timeout=10)
        return 0 if used / elapsed < 0.02 else 1


if __name__ == "__main__":
    if len(sys.argv) not in (2, 3):
        sys.exit(__doc__)
    sys.exit(main(sys.argv[1], *map(float, sys.argv[2:])))
