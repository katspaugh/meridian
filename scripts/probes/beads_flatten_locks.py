#!/usr/bin/env python3
"""How bd behaves around its gate lock, and whether a killed bd flatten leaves the store whole.

Usage: beads_flatten_locks.py SOURCE SCRATCH    (SOURCE as for scratch_home.py; SCRATCH must not exist)
Works only on copies in SCRATCH.
"""
import fcntl
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time

BD = "/Applications/Meridian.app/Contents/Helpers/bd"


def command(home, *args):
    return dict(args=[BD, *args], cwd=home, env=dict(os.environ, HOME=str(home), BEADS_DIR=str(home / ".beads")))


def bd(home, *args):
    return subprocess.run(**command(home, *args), capture_output=True, text=True)


def main(source, scratch):
    scratch = Path(scratch).resolve()
    scratch.mkdir()
    first = scratch / "first"
    subprocess.run([sys.executable, str(Path(__file__).with_name("scratch_home.py")), source, str(first)], check=True)
    same = bd(first, "export", "--all").stdout
    print("issues", same.count("\n"))
    for index, seconds in enumerate((0.15, 0.4, 0.7, 1, 1.4, 1.8, 2.3)):
        home = scratch / f"kill{index}"
        subprocess.run(["cp", "-cR", str(first), str(home)], check=True)
        flatten = subprocess.Popen(**command(home, "flatten", "--force"), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            flatten.wait(seconds)
            how = "finished"
        except subprocess.TimeoutExpired:
            flatten.kill()
            flatten.wait()
            how = "killed"
        after = bd(home, "export", "--all").stdout == same
        again = bd(home, "flatten", "--force").returncode
        print(f"{how} after {seconds} s: export same {after}; next flatten exits {again}, "
              f"export same {bd(home, 'export', '--all').stdout == same}", flush=True)
        shutil.rmtree(home)
    for name, kind in (("shared", fcntl.LOCK_SH), ("exclusive", fcntl.LOCK_EX)):
        with (first / ".beads/embeddeddolt.gate.lock").open("a") as gate:
            fcntl.flock(gate, kind)
            for args in (("list", "--limit", "1"), ("create", "x"), ("flatten", "--force")):
                started = time.monotonic()
                done = bd(first, *args)
                print(f"gate held {name}: bd {args[0]} exits {done.returncode} in {time.monotonic() - started:.2f} s "
                      f"{done.stderr.strip()[-60:] if done.returncode else ''}", flush=True)


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    main(*sys.argv[1:])
