"""Print the successes Retro would send, from a read-only copy of a Meridian data directory.

Usage: python3 scripts/retro_successes_probe.py [DATA_DIR]

The live activity.sqlite is opened read-only and copied with SQLite's backup API into a temporary folder; Retro's
input is built from that copy. Review packets are read in place (read-only). Nothing in DATA_DIR is written and no
bot agent runs.
"""
from collections import Counter
import json
from pathlib import Path
import sqlite3
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "Sources"))
import manager_reviews  # noqa: E402
import manager_store  # noqa: E402
import retro  # noqa: E402
import workflow_data  # noqa: E402
import workflow_scores  # noqa: E402

DEFAULT = Path.home() / "Library/Application Support/Meridian"


class CopyBridge:
    def __init__(self, root, path):
        self.ROOT = root
        self.path = path

    def database(self):
        return sqlite3.connect(self.path, timeout=1)


def diagnose(path):
    """Why the input has the successes it has. The viewer's login itself is never printed."""
    db = sqlite3.connect(path)
    try:
        viewer = manager_store.setting(db, workflow_data.VIEWER, "")
        tables = {name for name, in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        review_buddy = {stream for stream, in db.execute(manager_reviews.STREAMS)}
        merged = workflow_data.merged_streams(db, None, viewer, review_buddy) if "pr_merges" in tables else set()
        statuses = {}
        for review, status in db.execute("SELECT review,status FROM workstream_reviewers ORDER BY rowid"):
            statuses.setdefault(review, []).append(status)
        first = {}
        for review, stream in db.execute("SELECT id,stream FROM workstream_reviews ORDER BY created,id"):
            result = workflow_scores.round_result(statuses.get(review, []))
            if stream not in first and result != "incomplete":
                first[stream] = (result, review)
        assessed = {review for review, in db.execute("SELECT review FROM retro_assessed")}
    finally:
        db.close()
    print(f"viewer set: {bool(viewer)}; pr_merges table: {'pr_merges' in tables}; "
          f"streams merged by the viewer outside Review buddy: {len(merged)}")
    passed = {s: review for s, (r, review) in first.items() if r == "passed"}
    print("first complete round per stream: "
          f"changes {sum(r == 'changes' for r, _ in first.values())}; "
          f"passed-unmerged {sum(s not in merged for s in passed)}; "
          f"passed-merged {sum(s in merged for s in passed)} "
          f"(already assessed {sum(s in merged and review in assessed for s, review in passed.items())})")
    print(f"streams with a complete round: {len(first)}; of them merged by the viewer: {len(set(first) & merged)}")


def main(source):
    with tempfile.TemporaryDirectory() as scratch:
        copy = Path(scratch) / "activity.sqlite"
        live = sqlite3.connect(f"file:{source / 'activity.sqlite'}?mode=ro", uri=True)
        target = sqlite3.connect(copy)
        live.backup(target)
        live.close()
        target.close()
        diagnose(copy)
        data = retro.build_input(CopyBridge(Path(scratch), copy), 0)
        print(f"successes: {len(data['successes'])} (cap {retro.MAX_SUCCESSES}); findings: {len(data['findings'])}; "
              f"blockers: {len(data['blockers'])}; retired with the run: {len(data['_assessed'])}")
        for item in data["successes"]:
            shown = dict(item, request=item["request"][:400], owner_prompt=item["owner_prompt"][:200])
            print(json.dumps(shown, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main(Path(sys.argv[1]) if len(sys.argv) > 1 else DEFAULT)
