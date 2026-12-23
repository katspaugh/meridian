#!/usr/bin/env python3
"""Make a scratch MERIDIAN_HOME holding a copy of real Beads data, cut off from the live data.

Usage: scratch_home.py SOURCE DEST
SOURCE is a folder that holds embeddeddolt/ and, or in a sibling before/, metadata.json and config.yaml, such as
".../Meridian/backups/beads-before-flatten-2026-12-23/after". Never pass the live .beads: agents write to it.
The copy's Dolt backup remote points at the live .beads/backup, so it is removed before anything opens the copy.
"""
import json
from pathlib import Path
import subprocess
import sys


def main(source, dest):
    source, dest = Path(source).resolve(), Path(dest).resolve()
    if source.name == ".beads":
        sys.exit("Copy a backup, not a live .beads folder.")
    beads = dest / ".beads"
    beads.mkdir(parents=True, mode=0o700)
    settings = source if (source / "metadata.json").exists() else source.parent / "before"
    subprocess.run(["cp", "-cR", source / "embeddeddolt", beads / "embeddeddolt"], check=True)
    subprocess.run(["cp", settings / "metadata.json", settings / "config.yaml", beads], check=True)
    states = list(beads.rglob("repo_state.json"))
    if not states:
        sys.exit("No repo_state.json found; this is not the store layout this script knows.")
    for path in states:
        state = json.loads(path.read_text())
        state["backups"], state["remotes"] = {}, {}
        path.write_text(json.dumps(state))
    with (beads / "config.yaml").open("a") as config:
        config.write("\nbackup:\n  enabled: false\n")
    print(dest)


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    main(*sys.argv[1:])
