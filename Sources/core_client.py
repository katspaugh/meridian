"""Calls of the commands that moved from Python to `meridian`, the Rust binary beside bd in the app, and requests to the
core, `meridian serve`, that runs while the app does (core/crates/core/src/server.rs)."""
import fcntl
import json
import os
from pathlib import Path
import socket
import subprocess
import time

HELLO = {"hello": 1}
SPOOL_LIMIT = 10_000
LOOK = 0.05  # Between two looks for a core that is just starting.


def program():
    """The binary that belongs to this file: the app's own, or in a checkout the one built from it. Never one found on
    PATH, which can be another version."""
    home = Path(__file__).resolve().parent.parent
    if (home / "core/Cargo.toml").is_file():
        return Path(os.environ.get("CARGO_TARGET_DIR") or home / "core/target") / "debug/meridian"
    return home / "Helpers/meridian"


def call(root, group, command, /, timeout=60, **arguments):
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


def ask(root, request, wait):
    """The core's answer to one request, or None when nobody gave one within `wait` seconds: what became of the request
    is then unknown, and its id makes it safe to send again. While the app is closed no core runs, and `meridian` stands
    in for it with this one request."""
    end = time.monotonic() + wait
    while (left := end - time.monotonic()) > 0:
        try:
            return _exchange(Path(root) / "core.sock", request, end)
        except (FileNotFoundError, ConnectionRefusedError):
            try:
                return call(root, "core", "request", timeout=left, **request)
            except (OSError, ValueError, subprocess.TimeoutExpired):
                pass  # Such as a core that runs by now.
        except (OSError, ValueError):
            pass  # It ended while it answered, or says nothing: then no time is left.
        time.sleep(max(0, min(LOOK, end - time.monotonic())))
    return None


def _exchange(path, request, end):
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as peer:
        def left():
            peer.settimeout(max(0.001, end - time.monotonic()))
        left()
        peer.connect(str(path))
        peer.sendall(b"".join(json.dumps(message).encode() + b"\n" for message in (HELLO, request)))
        data = b""
        while data.count(b"\n") < 2:
            left()
            part = peer.recv(65536)
            if not part:
                raise ConnectionResetError("The core ended.")
            data += part
    hello, answer = map(json.loads, data.splitlines()[:2])
    if hello != HELLO:
        raise ValueError("The core speaks another version.")
    return answer


def spool(root, request, core_owns):
    """Leave the request, under its id, for the core to apply before anything newer. False, and nothing is kept, when
    the core does not own the tables any more: nobody would read it."""
    folder = Path(root) / "spool"
    folder.mkdir(mode=0o700, exist_ok=True)
    lock = os.open(folder, os.O_RDONLY)
    try:
        # A switch to Python has this lock alone, so what is kept here is found by it.
        end = time.monotonic() + 1
        while True:
            try:
                fcntl.flock(lock, fcntl.LOCK_SH | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= end:
                    break  # Kept all the same.
                time.sleep(0.005)
        if not core_owns():
            return False
        if len(os.listdir(folder)) >= SPOOL_LIMIT:
            raise OSError("The spool is full.")
        partial = folder / (request["id"] + ".partial")
        try:
            with open(os.open(partial, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as file:
                json.dump(request, file)
            os.replace(partial, folder / (request["id"] + ".json"))
        finally:
            partial.unlink(missing_ok=True)
        return True
    finally:
        os.close(lock)
