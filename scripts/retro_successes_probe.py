"""Print the successes Retro would send, from a read-only copy of a Meridian data directory.

Usage: python3 scripts/retro_successes_probe.py [DATA_DIR]

The live activity.sqlite is opened read-only and copied with SQLite's backup API into a temporary folder; Retro's
input is built from that copy. Review packets are read in place (read-only). Nothing in DATA_DIR is written and no
bot agent runs.
"""
import json
from pathlib import Path
import sqlite3
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "Sources"))
import retro  # noqa: E402

DEFAULT = Path.home() / "Library/Application Support/Meridian"


class CopyBridge:
    def __init__(self, root, path):
        self.ROOT = root
        self.path = path

    def database(self):
        return sqlite3.connect(self.path, timeout=1)


def main(source):
    with tempfile.TemporaryDirectory() as scratch:
        copy = Path(scratch) / "activity.sqlite"
        live = sqlite3.connect(f"file:{source / 'activity.sqlite'}?mode=ro", uri=True)
        target = sqlite3.connect(copy)
        live.backup(target)
        live.close()
        target.close()
        data = retro.build_input(CopyBridge(Path(scratch), copy), 0)
        print(f"successes: {len(data['successes'])} (cap {retro.MAX_SUCCESSES}); findings: {len(data['findings'])}; "
              f"blockers: {len(data['blockers'])}; retired with the run: {len(data['_assessed'])}")
        for item in data["successes"]:
            shown = dict(item, request=item["request"][:400], owner_prompt=item["owner_prompt"][:200])
            print(json.dumps(shown, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main(Path(sys.argv[1]) if len(sys.argv) > 1 else DEFAULT)
