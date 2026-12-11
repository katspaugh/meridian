#!/usr/bin/env python3
"""Check that every relative link and image in README.md resolves, including heading anchors. Usage: scripts/check-readme-links.py [repo root]"""
import re, sys, pathlib
root = pathlib.Path(sys.argv[1] if len(sys.argv) > 1 else ".")
readme = (root / "README.md").read_text()
targets = re.findall(r'\]\(([^)]+)\)', readme) + re.findall(r'src="([^"]+)"', readme)
bad = 0
for t in targets:
    if t.startswith("http"):
        continue
    path, _, anchor = t.partition("#")
    f = root / path
    ok = f.exists()
    if ok and anchor:
        heads = [re.sub(r'[^a-z0-9 -]', '', h.strip().lower()).replace(' ', '-')
                 for h in re.findall(r'^#+ (.+)$', f.read_text(), re.M)]
        ok = anchor in heads
    print(("OK  " if ok else "BAD ") + t)
    bad += not ok
print(f"{bad} broken")
sys.exit(1 if bad else 0)
