"""Prepare a new workstream worktree: thin calls of core/crates/worktrees, which describes what they do."""
import os
from pathlib import Path
import subprocess
import time

import core_client

GIT_ENV = dict(os.environ, LC_ALL="C", GIT_TERMINAL_PROMPT="0")
_refreshed = {}


def git(folder, *args):
    return subprocess.run(["git", "-C", str(folder), *args], capture_output=True, text=True, env=GIT_ENV)


def output(folder, *args):
    proc = git(folder, *args)
    return proc.stdout.strip() if proc.returncode == 0 else None


def _call(command, **arguments):
    # These commands use no data folder, so none is named: / exists and cannot be written to. They limit what asks
    # origin themselves, and a limit on the rest would leave a large folder half cloned.
    return core_client.call("/", "worktrees", command, timeout=None, **arguments)


def refresh(folder):
    """Fetch the default branch of the checkout that holds `folder` ahead of `base`, before taking bridge.lock."""
    started = time.monotonic()
    answer = _call("refresh", folder=str(folder))
    if answer:
        _refreshed[Path(answer["repository"])] = (started, answer["found"])


def base(repository):
    """(commit, ref, note): the commit a new worktree starts from, the remote ref it came from, and a note for the
    owner when that could not be the freshly fetched current default branch."""
    started, found = _refreshed.pop(Path(repository).resolve(), (0, None))
    return tuple(_call("base", repository=str(repository), found=found, age=time.monotonic() - started))


def link_shared(donor, checkout, notes=None, clones=None):
    """Clone or link the donor's ignored dependency and build folders and env files into the new worktree. Returns the
    paths it placed. Never raises: `notes` receives what the owner should know, and `clones` each clone's path and
    identity, for `discard`."""
    try:
        done = _call("link", donor=str(donor), checkout=str(checkout))
    except (OSError, ValueError) as error:
        done = dict(placed=[], clones=[], notes=[f"Meridian could not prepare this worktree's dependencies: {error}"])
    if notes is not None:
        notes += done["notes"]
    if clones is not None:
        clones.update({Path(checkout) / name: (device, inode) for name, device, inode in done["clones"]})
    return done["placed"]


def discard(checkout, clones):
    """Delete the clones that `link_shared` recorded. Raises before deleting any if something else took one's place."""
    _call("discard", checkout=str(checkout), clones=[[str(folder), *identity] for folder, identity in clones.items()])


def guide(metadata):
    """Agent guidance about how this worktree was prepared. A workstream without any starts no process. Never raises: the
    agent's hook has more to say than this."""
    if not any(metadata.get(key) for key in ("sharedLinks", "clonedDirectories", "worktreeSetupNote")):
        return ""
    try:
        return core_client.call("/", "worktrees", "guide", timeout=10, metadata=metadata)
    except (OSError, ValueError, subprocess.TimeoutExpired) as error:
        return f"\nMeridian could not say how it prepared this worktree: {error}"
