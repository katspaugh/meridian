"""Retro: blocker history, repeat-finding proposals and owner decisions.

All state lives in the Meridian data directory. Nothing here writes into a repository or worktree.
"""


def initialize(db):
    db.execute("""CREATE TABLE IF NOT EXISTS blocker_history (stream TEXT, task TEXT, reason TEXT, action TEXT,
        first_seen REAL, last_seen REAL, PRIMARY KEY(stream,task,reason))""")


def observe_blockers(db, stream, children, now):
    """Beads forgets a blocker when the agent resumes, so keep every reason Meridian has seen."""
    for child in children:
        meta = child.get("metadata") or {}
        reason = meta.get("blocked_reason")
        if child.get("status") != "blocked" or not isinstance(reason, str) or not reason.strip():
            continue
        action = meta.get("unblock_action")
        action = action if isinstance(action, str) else ""
        db.execute("""INSERT INTO blocker_history VALUES (?,?,?,?,?,?)
                      ON CONFLICT(stream,task,reason) DO UPDATE SET action=excluded.action, last_seen=excluded.last_seen""",
                   (stream, str(child.get("id") or ""), reason.strip(), action.strip(), now, now))


def blockers_since(db, since):
    return [dict(stream=s, task=t, reason=r, action=a, first_seen=f, last_seen=l)
            for s, t, r, a, f, l in db.execute(
                """SELECT stream,task,reason,action,first_seen,last_seen FROM blocker_history
                   WHERE last_seen>=? ORDER BY last_seen DESC""", (since,))]
