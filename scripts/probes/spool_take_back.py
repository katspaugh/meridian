#!/usr/bin/env python3
"""Who gets a command that Python's `core_client.spool` takes back while the core claims it? Processes call the real
`spool` as the tables become Python's behind the file, and one process stands in for the core: it lists the folder, renames
each x.json to x.taken.json, reads it and removes it, as `Owner::empty` does (core/crates/core/src/owner.rs).
    scripts/probes/spool_take_back.py [SECONDS] [REVISION ...]
runs for SECONDS (25) with core_client.py of each git revision, and with this checkout's when none is given. Every command
belongs to exactly one side: exits with 1 when both or neither has one, or a .partial is left."""
import importlib.util
import multiprocessing
import os
from pathlib import Path
import random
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


def main():
    seconds = float(sys.argv[1]) if len(sys.argv) > 1 else 25
    good = True
    with tempfile.TemporaryDirectory() as folder:
        for revision in sys.argv[2:] or [None]:
            source = HERE / "Sources/core_client.py"
            if revision:
                text = subprocess.run(["git", "show", revision + ":Sources/core_client.py"], cwd=HERE, check=True,
                                      stdout=subprocess.PIPE).stdout
                source = Path(folder) / "core_client.py"
                source.write_bytes(text)
            print((revision or "this checkout") + ": ", end="", flush=True)
            good &= run(source, seconds)
    return 0 if good else 1


if __name__ == "__main__":
    sys.exit(main())
