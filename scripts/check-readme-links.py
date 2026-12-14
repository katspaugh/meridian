#!/usr/bin/env python3
"""Check that every relative link and image in README.md is committed and that its heading anchor exists.

Reads files from a commit, not the working tree, so an untracked file or a path whose case differs from
the committed one fails, as it would on GitHub. Usage: scripts/check-readme-links.py [commit] (default HEAD).
"""
import re
import subprocess
import sys

commit = sys.argv[1] if len(sys.argv) > 1 else "HEAD"


def committed(path):
    """The file's text at the commit, or None when the commit has no file at exactly that path."""
    result = subprocess.run(["git", "show", f"{commit}:{path}"], capture_output=True)
    return result.stdout.decode("utf-8", "replace") if result.returncode == 0 else None


def anchors(markdown):
    return {re.sub(r"[^a-z0-9 _-]", "", h.strip().lower()).replace(" ", "-")
            for h in re.findall(r"^#+ (.+)$", markdown, re.M)}


readme = committed("README.md")
if readme is None:
    sys.exit(f"README.md is not in {commit}")
targets = re.findall(r"\]\(([^)\s]+)\)", readme) + re.findall(r'src="([^"]+)"', readme)
bad = 0
for target in targets:
    if re.match(r"[a-z]+:", target):
        continue
    path, _, anchor = target.partition("#")
    text = committed(path) if path else readme
    ok = text is not None and (not anchor or anchor in anchors(text))
    print(("OK  " if ok else "BAD ") + target)
    bad += not ok
print(f"{bad} broken in {commit}")
sys.exit(1 if bad else 0)
