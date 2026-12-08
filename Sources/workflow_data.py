"""Local workflow history the app otherwise keeps only in memory: when a workstream's pull requests merged."""
import time

import manager_store
import pipeline_tracker as tracker

VIEWER = "github_login"
VIEWER_TIME = "github_login_time"
VIEWER_TTL = 86400


def initialize(db):
    db.execute("""CREATE TABLE IF NOT EXISTS pr_merges (stream TEXT, url TEXT, author TEXT, merged_at REAL,
                  PRIMARY KEY(stream,url))""")


def record_merge(db, stream, url, author, merged_at):
    """Keep the first observed merge time: GitHub's mergedAt never changes for a merged PR."""
    db.execute("INSERT OR IGNORE INTO pr_merges VALUES (?,?,?,?)", (stream, url, author, merged_at))


def merged_streams(db, since, viewer, exclude):
    """Streams with a PR by the viewer merged since `since` (None for all recorded history)."""
    viewer = (viewer or "").casefold()
    if not viewer:
        return set()
    rows = db.execute("SELECT stream,author FROM pr_merges WHERE ? IS NULL OR merged_at>=?", (since, since))
    return {stream for stream, author in rows if (author or "").casefold() == viewer and stream not in exclude}


def link_streams(db, url):
    """The workstreams a PR URL is linked to. A link saved by an added terminal belongs to its stream."""
    return {row[0] for row in db.execute("""SELECT DISTINCT COALESCE(t.stream, l.stream) FROM links l
        LEFT JOIN workstream_terminals t ON t.id=l.stream WHERE lower(l.url)=lower(?)""", (url,))}


def record_pulls(bridge, merges, viewer):
    """Record merged PRs from a details poll. `merges` maps URL to {author, mergedAt}; `viewer` reads the
    connected GitHub login and runs only when the cached one is missing or a day old."""
    if not merges:
        return
    with bridge.database() as db:
        cached = manager_store.setting(db, VIEWER)
        stamp = float(manager_store.setting(db, VIEWER_TIME) or 0)
    login = None
    if not cached or time.time() - stamp > VIEWER_TTL:
        try:
            login = (viewer() or "").strip().casefold()
        except Exception:
            pass  # Merges are kept without the login; the next poll tries again.
    with bridge.database() as db:
        if login:
            manager_store.set_setting(db, VIEWER, login)
            manager_store.set_setting(db, VIEWER_TIME, str(time.time()))
        for url, merge in merges.items():
            merged_at = tracker.timestamp(merge.get("mergedAt") or "")
            if not merged_at:
                continue
            for stream in link_streams(db, url):
                record_merge(db, stream, url, (merge.get("author") or "").casefold(), merged_at)
