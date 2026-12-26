"""Local workflow history the app otherwise keeps only in memory: when a workstream's pull requests merged.

It is kept in Rust, `core/crates/pipelines`. This module reads Beads for it, and GitHub's login when that is due."""
import time

import beads
import core_client
import pipeline_tracker as tracker
from scoped_rules import whole

VIEWER = "github_login"


def initialize(db):
    db.execute("""CREATE TABLE IF NOT EXISTS pr_merges (stream TEXT, url TEXT, author TEXT, merged_at REAL,
                  PRIMARY KEY(stream,url))""")


def issues(bridge):
    """What the calls need of the issues; [] when bd has no list, as on a fresh data directory."""
    try:
        found = beads.issues(bridge)
    except (ValueError, OSError):
        return []
    fields = ("id", "parent", "status", "created_at", "external_ref", "metadata")
    return [{field: issue.get(field) for field in fields} for issue in found if isinstance(issue, dict)]


def record_merge(db, stream, url, author, merged_at):
    """Keep the first observed merge time: GitHub's mergedAt never changes for a merged PR."""
    tracker.ask(db, "merge", stream=stream, url=url, author=author, merged_at=merged_at)


def merged_streams(db, since, viewer, exclude):
    """Streams with a PR by the viewer merged since `since` (None for all recorded history)."""
    return set(tracker.ask(db, "merged", since=since, viewer=viewer or "", exclude=sorted(exclude)))


def reference_streams(bridge):
    """{canonical GitHub URL: streams} from Beads external references."""
    found = core_client.call(bridge.ROOT, "pipelines", "references", timeout=15, issues=whole(issues(bridge)))
    return {url: set(streams) for url, streams in found.items()}


def record_pulls(bridge, merges, viewer):
    """Record merged PRs from a details poll. `merges` maps URL to {author, mergedAt}; `viewer` reads the
    connected GitHub login and runs only when the cached one is missing or a day old."""
    if not merges:
        return
    with bridge.database() as db:
        due = tracker.ask(db, "login-is-due", now=time.time())
    login = None
    if due:
        try:
            login = viewer()
        except Exception:
            pass  # Merges are kept without the login; the next poll tries again.
    found = issues(bridge)
    with bridge.database() as db:
        tracker.ask(db, "record", merges=merges, login=login, issues=found, now=time.time())
