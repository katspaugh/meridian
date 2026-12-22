"""Check that the real bot agent scopes Retro's proposals: one manual Retro run on seeded findings.

Usage: python3 scripts/retro_scopes_probe.py [PATH_TO_streams.py]

Runs the installed bot agent once on your own login, in a temporary data directory; nothing in Meridian's own data is
read or written. Each finding repeats in two workstreams: one concerns only Swift files, one only the handoff, and one
the whole project. The run's proposals are printed as they were stored.
"""
import json
import os
from pathlib import Path
import sys
import tempfile
import time

SOURCES = Path(sys.argv[1]).resolve().parent if len(sys.argv) > 1 else Path(__file__).resolve().parents[1] / "Sources"
SWIFT = ("The new SwiftUI view under Sources/ has an icon button without an accessibility label. Every icon-only control "
         "in the app's .swift files needs one. The Python files have no such controls.")
HANDOFF = ("The final handoff message does not name the commit it hands off, so the reviewer cannot tell which version "
           "was tested. The code itself is fine; only the handoff message lacks it.")
ANY = ("The agent answered in German. This project's agents must write everything in English: every message, file and "
       "commit, from the first reply on.")


def main(root):
    os.environ["MERIDIAN_HOME"] = str(root)
    sys.path.insert(0, str(SOURCES))
    import retro
    import streams
    project = "/example/acme"
    with streams.database() as db:
        for number, finding in enumerate((SWIFT, SWIFT, HANDOFF, HANDOFF, ANY, ANY), 1):
            stream = f"mx-{number}"
            streams.manager_store.set_setting(db, "project:" + stream, project)
            db.execute("INSERT INTO workstream_terminals VALUES (?,?,'claude','Agent')",
                       (stream, stream))
            review = db.execute("INSERT INTO workstream_reviews(stream,owner,session,revision,packet,rules,created) "
                                "VALUES (?,?,'s','rev','','',?)", (stream, stream, time.time())).lastrowid
            db.execute("INSERT INTO workstream_reviewers(terminal,review,provider,model,status,detail) "
                       "VALUES (?,?,'codex','m','Changes requested',?)",
                       (f"review-{review}", review, "CHANGES REQUESTED\n" + finding))
    print("run:", retro.run(streams, manual=True), flush=True)
    with streams.database() as db:
        rows = retro.proposal_rows(db)
    for row in rows:
        print(json.dumps({k: row[k] for k in ("kind", "text", "triggers", "evidence")}, ensure_ascii=False, indent=1))
    # Which finding a proposal answers, by the workstreams it cites.
    by = {tuple(sorted({e["stream"] for e in row["evidence"]})): row for row in rows if row["kind"] == "project_rule"}
    swift, handoff, plain = (by.get(pair, {}).get("triggers", "no proposal")
                             for pair in (("mx-1", "mx-2"), ("mx-3", "mx-4"), ("mx-5", "mx-6")))
    results = [("the Swift finding became a rule for Swift files", isinstance(swift, dict) and swift["phase"] == "tool"
                and any(".swift" in p for p in swift["paths"])),
               ("the handoff finding became a handoff rule", isinstance(handoff, dict) and handoff["phase"] == "handoff"),
               ("the general finding became a rule without a scope", plain is None)]
    for label, ok in results:
        print("PASS" if ok else "FAIL", label)
    return not all(ok for _, ok in results)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="meridian-retro-") as directory:
        sys.exit(main(Path(directory).resolve()))
