"""What Lead owns: one commitment per workstream, and the rules about it.

The app writes the facts it can check, the model proposes the rest through update(), and the owner decides who
holds a commitment. manager.py gives the ledger to the model; nothing here calls a model, git or the network."""
import json

import manager_store as store
from workstream_links import REVIEW_REQUESTED

WAITS = ("agent", "owner", "reviewer", "ci", "other", "nobody")
LOOK = "Look over where this stands."
REVIEW_OUTCOME = "Your review is submitted."
COMPLETED = "Workstream completed."
DROPPED = "Dropped by the owner."
MAX_CHECK_MINUTES = 7 * 24 * 60
SWEEP_GAP = 600  # Seconds between sweeps that a check time starts.
RECENT = 7 * 24 * 3600  # How long the app still lists a closed commitment.
TEXT_LIMIT = 500
COLUMNS = ("stream", "project", "subject", "outcome", "waiting_on", "waiting_for", "next_step", "check_at", "holder",
           "hold", "state", "result", "updated")
KEYS = ("stream", "project", "subject", "outcome", "waitingOn", "waitingFor", "nextStep", "checkAt", "holder",
        "hold", "state", "result", "updated")


def initialize(db):
    db.execute("""CREATE TABLE IF NOT EXISTS lead_commitments (stream TEXT PRIMARY KEY, project TEXT NOT NULL,
        subject TEXT NOT NULL, outcome TEXT NOT NULL, waiting_on TEXT NOT NULL, waiting_for TEXT NOT NULL,
        next_step TEXT NOT NULL, check_at REAL NOT NULL, holder TEXT NOT NULL, hold TEXT NOT NULL,
        state TEXT NOT NULL, result TEXT NOT NULL, updated REAL NOT NULL)""")
    # requested: whether the owner's review was requested when last seen, NULL while that is unknown.
    db.execute("""CREATE TABLE IF NOT EXISTS lead_questions (ask INTEGER PRIMARY KEY, stream TEXT NOT NULL,
        kind TEXT NOT NULL, pull TEXT NOT NULL, asked REAL NOT NULL, status TEXT NOT NULL, requested INTEGER)""")
    db.execute("""CREATE UNIQUE INDEX IF NOT EXISTS lead_questions_once ON lead_questions (stream, kind, pull)
        WHERE status<>'closed'""")


def ready(db):
    """Whether the tables exist. An upgrade that has to wait leaves the previous release's database, and hooks and the
    app must go on with it: then there is no ledger, and a question is an ordinary card."""
    return db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='lead_questions'").fetchone() is not None


def _subject(row):
    """The Linear issue a workstream is for, or else its pull request."""
    links = row.get("links") or []
    found = [(row.get("primary") or {}).get("url")]
    found += [link.get("url") for kind in ("linear", "pr") for link in links if link.get("kind") == kind]
    return next((url for url in found if url), "")


def _ledger(db):
    return {stream: (state, project, subject) for stream, state, project, subject in
            db.execute("SELECT stream,state,project,subject FROM lead_commitments")}


def sync(db, rows, now=None):
    """Bring the ledger in line with bridge.streams(). Writes only what changed.

    Refreshes overlap and may hold older rows than the ledger, so each write repeats its condition."""
    import manager_reviews
    if not ready(db):
        return
    now = store.clock(now)
    ledger = _ledger(db)
    asking = {stream for stream, in db.execute("SELECT stream FROM lead_questions WHERE status<>'closed'")}
    for row in rows:
        stream, done = row["id"], row.get("state") == "Done"
        if done and stream in asking:
            _over(db, stream)
        # A question has nothing to finish, and a sub-workstream is covered by its parent's row.
        if row.get("kind") == "question" or row.get("parentStream"):
            continue
        state, project, subject = ledger.get(stream, (None, "", ""))
        if done:
            if state == "open":
                db.execute("UPDATE lead_commitments SET state='done',result=?,updated=? WHERE stream=? AND state='open'",
                           (COMPLETED, now, stream))
            continue
        if state == "dropped":
            continue
        current = store.project_key(row) or project, _subject(row) or subject
        if state is None:
            outcome = REVIEW_OUTCOME if manager_reviews.review_stream(db, stream) else str(row.get("title") or "")
            db.execute("INSERT OR IGNORE INTO lead_commitments VALUES (?,?,?,?,'agent','',?,?,'lead','','open','',?)",
                       (stream, *current, outcome, LOOK, now, now))
            continue
        if state == "done":
            db.execute("""UPDATE lead_commitments SET state='open',result='',waiting_on='agent',waiting_for='',
                          next_step=?,check_at=?,updated=? WHERE stream=? AND state='done'""", (LOOK, now, now, stream))
        if current != (project, subject):
            db.execute("UPDATE lead_commitments SET project=?,subject=?,updated=? WHERE stream=?",
                       (*current, now, stream))


def commitments(db, state=None):
    if not ready(db):
        return []
    query, args = f"SELECT {','.join(COLUMNS)} FROM lead_commitments", ()
    if state is not None:
        query, args = query + " WHERE state=?", (state,)
    return [dict(zip(KEYS, values)) for values in db.execute(query + " ORDER BY check_at, stream", args)]


def recent(db, now=None):
    """What the app lists: every open commitment, and those closed in the last week."""
    since = store.clock(now) - RECENT
    return [c for c in commitments(db) if c["state"] == "open" or c["updated"] >= since]


def _changes(fields):
    """The columns that `fields` sets, or a sentence that says what is wrong with it."""
    if not isinstance(fields, dict):
        return "Expected an object of fields."
    changes = {}
    for name, value in fields.items():
        if name == "check_minutes":
            if type(value) is not int or not 0 <= value <= MAX_CHECK_MINUTES:
                return f"check_minutes must be a whole number from 0 to {MAX_CHECK_MINUTES}."
        elif name not in ("outcome", "waiting_on", "waiting_for", "next_step", "hold"):
            return f"Unknown field: {name}."
        elif not isinstance(value, str):
            return f"{name} must be text."
        elif name == "waiting_on" and value not in WAITS:
            return "waiting_on must be one of " + ", ".join(WAITS) + "."
        else:
            changes[name] = " ".join(value.split())[:TEXT_LIMIT]
    if changes.get("outcome") == "":
        return "outcome must say what done means."
    return changes


def update(db, stream, fields, now=None):
    """Apply a proposal to an open row, all of it or nothing. None when applied, else why it was refused."""
    now = store.clock(now)
    changes = _changes(fields)
    if isinstance(changes, str):
        return changes
    row = ready(db) and db.execute(f"SELECT {','.join(COLUMNS)} FROM lead_commitments WHERE stream=?", (stream,)).fetchone()
    if not row:
        return "Lead has no commitment for this workstream."
    row = dict(zip(COLUMNS, row))
    if row["state"] != "open":
        return "This commitment is closed."
    # A wait on people is not worth a look every few minutes: each sweep costs quota.
    soonest = 3600 if changes.get("waiting_on", row["waiting_on"]) in ("owner", "reviewer", "other") else 900
    wanted = now + fields["check_minutes"] * 60 if "check_minutes" in fields else row["check_at"]
    changes["check_at"] = max(wanted, now + soonest)
    changes = {name: value for name, value in changes.items() if value != row[name]}
    if changes:
        changes["updated"] = now
        db.execute(f"UPDATE lead_commitments SET {','.join(name + '=?' for name in changes)} "
                   "WHERE stream=? AND state='open'", (*changes.values(), stream))
    return None


def set_holder(db, stream, holder, now=None):
    """The owner's choice: Lead's, their own, or nobody's. Giving a row back has Lead look at it at once."""
    now = store.clock(now)
    row = ready(db) and db.execute("SELECT holder,state FROM lead_commitments WHERE stream=?", (stream,)).fetchone()
    if not row:
        raise ValueError("Lead has no commitment for this workstream.")
    if holder == "dropped":
        db.execute("UPDATE lead_commitments SET state='dropped',result=?,updated=? WHERE stream=? AND state<>'dropped'",
                   (DROPPED, now, stream))
        _over(db, stream)
    elif holder == "owner":
        db.execute("UPDATE lead_commitments SET holder='owner',updated=? WHERE stream=? AND holder<>'owner'",
                   (now, stream))
    elif holder == "lead":
        if row[1] == "dropped":
            db.execute("UPDATE lead_commitments SET state='open',result='' WHERE stream=?", (stream,))
        elif row[0] == "lead":
            return
        db.execute("UPDATE lead_commitments SET holder='lead',check_at=?,updated=? WHERE stream=?", (now, now, stream))
    else:
        raise ValueError("Use lead, owner or dropped.")


def due(db, now=None):
    if not ready(db):
        return []
    return [stream for stream, in db.execute("""SELECT stream FROM lead_commitments WHERE state='open' AND holder='lead'
        AND check_at<=? ORDER BY check_at, stream""", (store.clock(now),))]


# Questions. The card itself (text, options, recommendation) stays in manager_asks; lead_questions says which of those
# cards are Lead's, what they are about, and which the owner put off.
KINDS = ("approve", "choose", "access", "do", "other")
# What the owner's next prompt ends. A put-off question about a pull request waits for news of that pull request.
ENDS_WITH_A_PROMPT = "(status='open' OR status='put_off' AND pull='')"


def _write_lock(db):
    if not db.in_transaction:  # sqlite3 opens one only for a write, so an open transaction holds the lock already.
        db.execute("BEGIN IMMEDIATE")


def ask(db, stream, terminal, kind, pull, text, options, recommendation, now=None):
    """Ask the owner, unless this was asked before. The shown question's id, or None when it is put off or waits.
    A workstream the owner dropped asks nothing.

    There is one question per workstream, kind and pull request, so the same subject in other words is the question
    already shown. A question from another terminal is a different one: it waits for the first, and is logged once."""
    if not ready(db):
        return store.open_ask(db, stream, terminal, text, options, recommendation, now)
    kind = kind if kind in KINDS else "other"
    if db.execute("SELECT 1 FROM lead_commitments WHERE stream=? AND state='dropped'", (stream,)).fetchone():
        return None
    _write_lock(db)  # Two reviews at once must not both find nothing.
    found = db.execute("""SELECT q.ask,q.status,a.terminal FROM lead_questions q LEFT JOIN manager_asks a ON a.id=q.ask
                          WHERE q.stream=? AND q.kind=? AND q.pull=? AND q.status<>'closed'""",
                       (stream, kind, pull)).fetchone()
    if found:
        ask_id, status, asker = found
        if terminal and asker and terminal != asker:
            waits(db, ask_id, stream, terminal, text, now)
            return None
        return ask_id if status == "open" else None
    ask_id = store.open_ask(db, stream, terminal, text, options, recommendation, now)
    db.execute("INSERT INTO lead_questions (ask,stream,kind,pull,asked,status) VALUES (?,?,?,?,?,'open')",
               (ask_id, stream, kind, pull, store.clock(now)))
    return ask_id


def waits(db, ask_id, stream, terminal, text, now=None):
    """Log a question that is held back behind another, once for each question it waits for."""
    detail = {"question": ask_id}
    if not db.execute("SELECT 1 FROM manager_events WHERE verdict='waiting' AND detail=?",
                      (json.dumps(detail),)).fetchone():
        store.record_event(db, stream, terminal, "lead", "waiting", text, detail, now)


def questions(db):
    """Lead's open and put-off questions, oldest first."""
    if not ready(db):
        return []
    return [dict(zip(("id", "stream", "kind", "pull", "text", "asked", "status"), row)) for row in db.execute(
        """SELECT q.ask,q.stream,q.kind,q.pull,a.summary,q.asked,q.status FROM lead_questions q
           JOIN manager_asks a ON a.id=q.ask WHERE q.status<>'closed' ORDER BY q.asked, q.ask""")]


def _close(db, ask_id):
    db.execute("UPDATE lead_questions SET status='closed' WHERE ask=?", (ask_id,))
    db.execute("UPDATE manager_asks SET status='resolved' WHERE id=? AND status='open'", (ask_id,))


def answered(db, stream):
    """The owner spoke in this workstream."""
    if not ready(db):
        return
    for ask_id, in db.execute(f"SELECT ask FROM lead_questions WHERE stream=? AND {ENDS_WITH_A_PROMPT}",
                              (stream,)).fetchall():
        _close(db, ask_id)


def _over(db, stream):
    """The workstream is done or dropped, so nothing about it may come back."""
    for ask_id, in db.execute("SELECT ask FROM lead_questions WHERE stream=? AND status<>'closed'", (stream,)).fetchall():
        _close(db, ask_id)


def put_off(db, ask_id):
    """Seen, not now. A new review request brings an approval back; see also ENDS_WITH_A_PROMPT."""
    if ready(db):
        db.execute("UPDATE lead_questions SET status='put_off' WHERE ask=? AND status='open'", (ask_id,))
    store.resolve_asks(db, ask_id=ask_id)


def observe_pulls(db, found, now=None):
    """Close or bring back questions by what GitHub says, with `found` as links.pull_details returns it.

    A pull request that could not be read is not in `found`. One read without knowing who the owner is has no
    `viewerIsAuthor`, and then a missing review request says nothing."""
    if not ready(db):
        return
    paused = store.paused(db)
    for ask_id, kind, url, status, before in db.execute(
            "SELECT ask,kind,pull,status,requested FROM lead_questions WHERE status<>'closed' AND pull<>''").fetchall():
        pull = found.get(url)
        if not isinstance(pull, dict) or not pull.get("state"):
            continue
        if pull["state"] in ("MERGED", "CLOSED"):
            _close(db, ask_id)
            continue
        requested = REVIEW_REQUESTED in (pull.get("attention") or [])
        if kind != "approve" or requested == before or not requested and "viewerIsAuthor" not in pull:
            continue
        if status == "open" and before and not requested:
            _close(db, ask_id)
            continue
        if status == "put_off" and before == 0:
            if paused:
                continue  # Not recorded either, so the request is still news once Lead resumes.
            db.execute("UPDATE lead_questions SET status='open' WHERE ask=? AND status='put_off'", (ask_id,))
            db.execute("UPDATE manager_asks SET status='open' WHERE id=?", (ask_id,))
            db.execute("DELETE FROM manager_ask_reads WHERE id=?", (ask_id,))
        db.execute("UPDATE lead_questions SET requested=? WHERE ask=?", (int(requested), ask_id))
