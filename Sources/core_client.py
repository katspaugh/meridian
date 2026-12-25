"""Calls of the commands that moved from Python to `meridian`, the Rust binary beside bd in the app."""
import json
import os
from pathlib import Path
import subprocess


def program():
    """The binary that belongs to this file: the app's own, or in a checkout the one built from it. Never one found on
    PATH, which can be another version."""
    home = Path(__file__).resolve().parent.parent
    if (home / "core/Cargo.toml").is_file():
        return Path(os.environ.get("CARGO_TARGET_DIR") or home / "core/target") / "debug/meridian"
    return home / "Helpers/meridian"


def call(root, group, command, timeout=60, **arguments):
    """The answer of `meridian call GROUP COMMAND`. Raises ValueError with its message when it fails, and
    subprocess.TimeoutExpired when it does not answer: what it did until then is unknown."""
    try:
        done = subprocess.run([program(), "call", group, command], input=json.dumps(arguments), capture_output=True,
                              text=True, env=dict(os.environ, MERIDIAN_HOME=str(root)), timeout=timeout)
    except FileNotFoundError:
        raise ValueError(f"{program()} is missing. Install Meridian again, or in a checkout run "
                         "cargo build -p meridian-cli in core.") from None
    if done.returncode:
        raise ValueError(done.stderr.strip() or f"meridian call {group} {command} ended with status {done.returncode}.")
    return json.loads(done.stdout)
