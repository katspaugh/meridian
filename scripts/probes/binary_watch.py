#!/usr/bin/env python3
"""Whether the core's binary of this checkout stays in its place while a command runs, such as the Python tests: each
`cargo build` puts a new file there, also when nothing changed, and for a moment there is none.
    scripts/probes/binary_watch.py COMMAND [ARGUMENT ...]
Looks at core/target/debug/meridian without a pause until the command ends. Prints when another file was there, in seconds
from the start, and how many looks found none, and then the command's last line. Exits with the command's status."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[2]
PATH = str(Path(os.environ.get("CARGO_TARGET_DIR") or ROOT / "core/target") / "debug/meridian")


def main():
    looks = missing = 0
    changes, last, file = [], None, os.stat(PATH).st_ino
    with tempfile.TemporaryFile() as out:
        started = time.monotonic()
        command = subprocess.Popen(sys.argv[1:], cwd=ROOT, stdout=out, stderr=subprocess.STDOUT)
        while looks % 1000 or command.poll() is None:
            looks += 1
            try:
                found = os.stat(PATH).st_ino
            except FileNotFoundError:
                missing, last = missing + 1, time.monotonic() - started
                continue
            if found != file:
                file = found
                changes.append(f"{time.monotonic() - started:.1f}")
        seconds = time.monotonic() - started
        out.seek(0)
        said = out.read().decode(errors="replace").strip().splitlines()
    print(f"{seconds:.1f} s, {looks} looks, {missing} found no file" + (f" (the last at {last:.1f} s)" if missing else "")
          + f"; replaced {len(changes)} times, at: {' '.join(changes) or '-'}")
    print(said[-1] if said else "The command said nothing.")
    return command.returncode


if __name__ == "__main__":
    sys.exit(main())
