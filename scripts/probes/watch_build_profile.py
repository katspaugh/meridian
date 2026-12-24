#!/usr/bin/env python3
"""Profile the builds `watch` runs on an idle scratch home: where the CPU of one build goes.

Usage: scripts/probes/watch_build_profile.py SCRATCH_HOME [BUILDS]     (about 20 s)
SCRATCH_HOME comes from scratch_home.py, with scratch_activity.py's copy of the live activity database. It builds the
rows and the Manager state BUILDS times (default 5) as watch does, after one build that fills the caches, and prints
the CPU per build and the functions that take most of it, by their own and cumulative time. With CALLEES=PATTERN in
the environment it also prints what the functions matching PATTERN call.
"""
import cProfile
import io
import os
from pathlib import Path
import pstats
import subprocess
import sys
import tempfile

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from watch_live import STREAMS, check_isolated, environment  # noqa: E402

CHILD = r"""
import cProfile, io, os, pstats, sys, time
sys.path.insert(0, sys.argv[1])
import streams, watch
builds = int(sys.argv[2])
w = watch.Watch(streams, io.StringIO())
w.signal_db = streams.database()
w.signal_db.commit()
w.build()  # Fills the Beads cache and writes what is new.
profile = cProfile.Profile()
start = time.process_time()
for _ in range(builds):
    profile.enable()
    w.build()
    profile.disable()
used = (time.process_time() - start) / builds
rows = len(w.sent[0]) if w.sent else 0
print(f"{rows} rows; {used:.3f} s CPU per build (this process; bd children not counted)")
stats = pstats.Stats(profile)
stats.sort_stats("cumulative").print_stats(r"Sources/.*\.py", 30)
if os.environ.get("CALLEES"):
    stats.print_callees(os.environ["CALLEES"])
"""


def main(home, builds=5):
    home = Path(home).resolve()
    check_isolated(home)
    if not (home / "activity.sqlite").exists():
        sys.exit("No activity database: run scratch_activity.py on this home first.")
    with tempfile.TemporaryDirectory() as temp:
        user = Path(temp) / "user"
        user.mkdir()
        result = subprocess.run([sys.executable, "-c", CHILD, str(STREAMS.parent), str(builds)],
                                env=dict(environment(home, user), CALLEES=os.environ.get("CALLEES", "")),
                                capture_output=True, text=True)
    sys.stdout.write(result.stdout)
    sys.stderr.write(result.stderr[-2000:])
    return result.returncode


if __name__ == "__main__":
    if len(sys.argv) not in (2, 3):
        sys.exit(__doc__)
    sys.exit(main(sys.argv[1], *map(int, sys.argv[2:])))
