"""Calls of the commands that moved from Python to `meridian`, the Rust binary beside bd in the app, and requests to the
core, `meridian serve`, that runs while the app does (core/crates/core/src/server.rs)."""
import contextlib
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
    if not core_owns():
        return False
    folder = Path(root) / "spool"
    folder.mkdir(mode=0o700, exist_ok=True)
    if len(os.listdir(folder)) >= SPOOL_LIMIT:
        raise OSError("The spool is full.")
    partial, done = (folder / (request["id"] + end) for end in (".partial", ".json"))
    try:
        with open(os.open(partial, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as file:
            json.dump(request, file)
        os.replace(partial, done)
    finally:
        partial.unlink(missing_ok=True)
    # The core may give the tables away meanwhile, and looks here once more after that (`owner::spool`). An owner that
    # cannot be read says nothing: the file stays, and the core applies it. Taken back by its name, as the core takes it:
    # on macOS a file can be removed under the old name while the core renames it, and then both have the command.
    try:
        if core_owns():
            return True
    except Exception:
        return True
    try:
        os.replace(done, partial)
    except OSError:
        return True
    with contextlib.suppress(OSError):
        partial.unlink()
    return False
