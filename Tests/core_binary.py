"""Builds this checkout's `meridian`, for tests of commands that moved to Rust."""
import os
from pathlib import Path
import shutil
import subprocess
import unittest

ROOT = Path(__file__).resolve().parents[1]


def build():
    """For setUpModule, and once before a full run. Fast when nothing changed."""
    cargo = shutil.which("cargo") or shutil.which("cargo", path=str(Path.home() / ".cargo/bin"))
    if not cargo:
        if os.environ.get("CI"):
            raise RuntimeError("CI must run these tests, and cargo is missing.")
        raise unittest.SkipTest("cargo is not installed")
    built = subprocess.run([cargo, "build", "--locked", "-j", "4", "-p", "meridian-cli", "--bin", "meridian"],
                           cwd=ROOT / "core", stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    if built.returncode:
        raise RuntimeError(built.stdout)
