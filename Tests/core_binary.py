"""Builds this checkout's `meridian` and its examples, for tests of commands that moved to Rust.

A full run builds them once, before its first module, and says so in MERIDIAN_TESTS_BUILT. No module builds again then:
cargo puts another file in the place of the binary, also when nothing changed, and for a moment there is none, while other
modules start it (scripts/probes/binary_watch.py)."""
import os
from pathlib import Path
import shutil
import subprocess
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
BUILT = "MERIDIAN_TESTS_BUILT"


def build():
    """For setUpModule, and once before a full run. Fast when nothing changed."""
    if os.environ.get(BUILT):
        return
    cargo = shutil.which("cargo") or shutil.which("cargo", path=str(Path.home() / ".cargo/bin"))
    if not cargo:
        if os.environ.get("CI"):
            raise RuntimeError("CI must run these tests, and cargo is missing.")
        raise unittest.SkipTest("cargo is not installed")
    built = subprocess.run([cargo, "build", "--locked", "-j", "4", "-p", "meridian-cli", "--bins", "--examples"],
                           cwd=ROOT / "core", stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    if built.returncode:
        raise RuntimeError(built.stdout)


if __name__ == "__main__":  # scripts/run-python-tests.sh
    try:
        build()
    except unittest.SkipTest as reason:
        print(f"meridian was not built: {reason}")
        sys.exit(75)  # Then each module says that it is skipped.
