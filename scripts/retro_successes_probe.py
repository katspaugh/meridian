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
        authored = workflow_data.merged_streams(db, None, viewer, set()) if "pr_merges" in tables else set()
        merged = authored - review_buddy
        statuses = {}
        for review, status in db.execute("SELECT review,status FROM workstream_reviewers ORDER BY rowid"):
            statuses.setdefault(review, []).append(status)
        complete = {}  # stream: [(result, review)] of complete rounds, oldest first, across owner terminals
        rounds = {}
        packets = []
        packet_of = {}
        results = dict(zip(statuses, workflow_scores.round_results(list(statuses.values()))))
        for review, stream, packet in db.execute("SELECT id,stream,packet FROM workstream_reviews ORDER BY created,id"):
            found = statuses.get(review, [])
            rounds.setdefault(stream, []).append(found)
            packets.append(packet)
            packet_of[review] = packet
            result = results.get(review, "incomplete")
            if result != "incomplete":
                complete.setdefault(stream, []).append((result, review))
        assessed = {review for review, in db.execute("SELECT review FROM retro_assessed")}
    finally:
        db.close()
    print(f"viewer set: {bool(viewer)}; pr_merges table: {'pr_merges' in tables}; "
          f"streams with a merged PR authored by the viewer: {len(authored)}; of them Review buddy streams "
          f"(excluded): {len(authored & review_buddy)}; counted as merged: {len(merged)}")

    def outcome(results):
        """The stream's review outcome under the success rule (round 1 or 2 passes)."""
        passes = [i for i, (result, _) in enumerate(results) if result == "passed"]
        if passes and passes[0] < retro.SUCCESS_ROUNDS:
            return f"passed in round {passes[0] + 1}"
        if passes:
            return "passed only in round 3 or later"
        if len(results) < retro.SUCCESS_ROUNDS:
            return "1 complete round, changes requested, no round 2 yet"
        return "changes in rounds 1 and 2, never passed"

    for label, streams in (("all streams", set(complete)), ("merged streams", set(complete) & merged)):
        print(f"complete rounds per stream, {label} ({len(streams)}):",
              dict(sorted(Counter(outcome(complete[s]) for s in streams).items())))
    passing = {s: next(review for result, review in complete[s][:retro.SUCCESS_ROUNDS] if result == "passed")
               for s in complete if outcome(complete[s]).startswith("passed in round")}
    early = {s: review for s, review in passing.items() if s in merged}
    print(f"merged streams passing by round {retro.SUCCESS_ROUNDS}: {len(early)}; "
          f"their passing round already assessed: {sum(review in assessed for review in early.values())}")
    for stream, review in sorted(passing.items(), key=lambda item: item[1]):
        packet = packet_of[review]
        print(f"passing round {review} ({stream}, merged PR authored by the viewer: {stream in authored}; "
              f"Review buddy stream: {stream in review_buddy}): packet folder exists: "
              f"{bool(packet) and Path(packet).is_dir()}; handoff.json has a readable string request: "
              f"{retro.handoff_request(packet) is not None}")
    # Why a merged stream has no complete round: no review rows at all, review rows without any reviewer
    # rows, or rounds whose reviewers are all still queued/reviewing or failed.
    reasons = Counter()
    for stream in merged - set(complete):
        found = rounds.get(stream, [])
        if not found:
            reasons["no review rows"] += 1
        elif not any(found):
            reasons["review rows without reviewer rows"] += 1
        elif any(s in workflow_scores.ACTIVE for statuses_ in found for s in statuses_):
            reasons["rounds still queued or reviewing"] += 1
        else:
            seen = sorted({s for statuses_ in found for s in statuses_})
            reasons["rounds incomplete, reviewer statuses " + "/".join(seen)] += 1
    print(f"merged streams without a complete round: {len(merged - set(complete))}:", dict(reasons))
    kept = [packet for packet in packets if packet and Path(packet).is_dir()]
    readable = sum(retro.handoff_request(packet) is not None for packet in kept)
    print(f"review rows: {len(packets)}; packet folders kept: {len(kept)}; "
          f"with a readable string request in handoff.json: {readable}")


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
