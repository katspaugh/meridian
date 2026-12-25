"""Calls of the commands that moved from Python to `meridian`, the Rust binary beside bd in the app."""
import json
import os
import shutil
import subprocess


def call(root, group, command, timeout=60, **arguments):
    """The answer of `meridian call GROUP COMMAND`. Raises ValueError with its message when it fails, and
    subprocess.TimeoutExpired when it does not answer: what it did until then is unknown."""
    program = shutil.which("meridian")
    if not program:
        raise ValueError("Meridian's core is missing from the app. Install Meridian again.")
    done = subprocess.run([program, "call", group, command], input=json.dumps(arguments), capture_output=True, text=True,
                          env=dict(os.environ, MERIDIAN_HOME=str(root)), timeout=timeout)
    if done.returncode:
        raise ValueError(done.stderr.strip() or f"meridian call {group} {command} ended with status {done.returncode}.")
    return json.loads(done.stdout)
