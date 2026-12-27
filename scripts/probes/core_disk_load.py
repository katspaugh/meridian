#!/usr/bin/env python3
"""Does a core end because the disk is so slow that the database stays locked?
    scripts/probes/core_disk_load.py ROUNDS CHECKOUT ...
Each round runs, for one checkout after the other, six `spool_take_back.py --core 15` of that checkout at once, beside six
processes that rewrite a file of 64 MB with F_FULLFSYNC. Each has a temporary data folder and starts the checkout's own
core/target/debug/meridian, which has to be built. Prints what they print, and at the end for each checkout in how many
runs a core ended with 'database is locked', in how many one waited for the lock instead, and how the runs ended. A run
also fails when a switch takes longer than 20 s, which such a disk can do by itself. A round takes about a minute."""
import collections
import fcntl
import multiprocessing
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

RUNS = WRITERS = 6
SIZE, PART = 64 << 20, 4 << 20
ENDED, WAITED = "'database is locked':", "'The start waits: database is locked':"


def write(path, over):
    part = os.urandom(PART)
    with open(path, "wb") as file:
        while not over.is_set():
            file.seek(0)
            for _ in range(SIZE // PART):
                file.write(part)
            file.flush()
            fcntl.fcntl(file, fcntl.F_FULLFSYNC)


def main():
    rounds, checkouts = int(sys.argv[1]), [Path(name).resolve() for name in sys.argv[2:]]
    found = {checkout: collections.Counter() for checkout in checkouts}
    for number in range(1, rounds + 1):
        for checkout in checkouts:
            with tempfile.TemporaryDirectory() as folder:
                over = multiprocessing.Event()
                writers = [multiprocessing.Process(target=write, args=(Path(folder) / str(index), over))
                           for index in range(WRITERS)]
                for writer in writers:
                    writer.start()
                began = time.monotonic()
                command = [sys.executable, checkout / "scripts/probes/spool_take_back.py", "--core", "15"]
                runs = [subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
                        for _ in range(RUNS)]
                for index, run in enumerate(runs, 1):
                    said = run.communicate()[0]
                    for line in said.splitlines():
                        print(f"{checkout.name} {number}.{index} {line}")
                    print(f"{checkout.name} {number}.{index} exit {run.returncode}", flush=True)
                    found[checkout].update({"runs": 1, "ended": ENDED in said, "waited": WAITED in said,
                                            "failed": run.returncode != 0})
                over.set()
                for writer in writers:
                    writer.join()
                print(f"{checkout.name} {number}: {time.monotonic() - began:.0f} s", flush=True)
    for checkout, count in found.items():
        print(f"{checkout.name}: {count['runs']} runs; in {count['ended']} a core ended with 'database is locked', in "
              f"{count['waited']} one waited for the lock at its start; {count['failed']} runs failed")


if __name__ == "__main__":
    main()
