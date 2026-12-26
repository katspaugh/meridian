"""What Lead owns: one commitment per workstream, and the rules about it.

The app writes the facts it can check, the model proposes the rest through update(), and the owner decides who
holds a commitment. manager.py gives the ledger to the model; nothing here calls a model or the network, and only
observe() runs git, so it is called outside any transaction."""
import json
import subprocess

from generated_states import State
import manager_store as store
from workstream_links import REVIEW_REQUESTED

WAITS = ("agent", "owner", "reviewer", "ci", "other", "nobody")
LOOK = "Look over where this stands."
REVIEW_OUTCOME = "Your review is submitted."
COMPLETED = "Workstream completed."
DROPPED = "Dropped by the owner."
MAX_CHECK_MINUTES = 7 * 24 * 60
SWEEP_GAP = 600  # Seconds between sweeps that a check time starts.
SETTLE = 3600  # A due row the model said nothing about is looked at again after this long.
FOLLOW_UP_MINUTES = 15
ACTIONS_SHOWN = 48 * 3600
MOVED, NOTHING_MOVED = "moved", "nothing moved"
BUSY = (State.WORKING, State.NEEDS_YOU)
IDLE = "lead_idle:"  # A setting per workstream: its agents went idle with work left, and Lead was told once.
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
    # One row per thing Lead does. kind is tell or restart in this release; target is the terminal. key is unique so
    # that an action outside Meridian, in a later release, is never carried out twice. before and after are what
    # observe() saw, as JSON; found is empty until the check at check_at, then moved or nothing moved.
    db.execute("""CREATE TABLE IF NOT EXISTS lead_actions (id INTEGER PRIMARY KEY, stream TEXT NOT NULL,
        kind TEXT NOT NULL, target TEXT NOT NULL, key TEXT UNIQUE, state TEXT NOT NULL, text TEXT NOT NULL,
        reason TEXT NOT NULL, expect TEXT NOT NULL, check_at REAL NOT NULL, before TEXT NOT NULL, after TEXT NOT NULL,
        found TEXT NOT NULL, time REAL NOT NULL)""")


def ready(db):
    """Whether the tables exist. An upgrade that has to wait leaves the previous release's database, and hooks and the
    app must go on with it: then there is no ledger, and a question is an ordinary card."""
    return db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='lead_actions'").fetchone() is not None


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
        stream, done = row["id"], row.get("state") == State.DONE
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
            _idle(db, row, now)
            continue
        if state == "done":
            db.execute("""UPDATE lead_commitments SET state='open',result='',waiting_on='agent',waiting_for='',
                          next_step=?,check_at=?,updated=? WHERE stream=? AND state='done'""", (LOOK, now, now, stream))
        if current != (project, subject):
            db.execute("UPDATE lead_commitments SET project=?,subject=?,updated=? WHERE stream=?",
                       (*current, now, stream))
        _idle(db, row, now)


def _idle(db, row, now):
    """An idle workstream with open tasks and no wait recorded is due now, once each time its agents go idle: a row
    that Lead looked at since, or that settle() moved on, stays where it is until the agents work again."""
    idle = (any(task.get("status") != "closed" for task in row.get("tasks") or [])
            and not any(terminal.get("state") in BUSY for terminal in row.get("terminals") or []))
    key = IDLE + row["id"]
    told = store.setting(db, key) is not None
    if idle and not told:
        store.set_setting(db, key, "1")
        db.execute("""UPDATE lead_commitments SET check_at=?,updated=? WHERE stream=? AND state='open' AND holder='lead'
                      AND check_at>? AND (waiting_for='' OR waiting_on='nobody')""", (now, now, row["id"], now))
    elif told and not idle:
        db.execute("DELETE FROM manager_settings WHERE key=?", (key,))


def commitments(db, state=None):
    if not ready(db):
        return []
    query, args = f"SELECT {','.join(COLUMNS)} FROM lead_commitments", ()
    if state is not None:
        query, args = query + " WHERE state=?", (state,)
    return [dict(zip(KEYS, values)) for values in db.execute(query + " ORDER BY check_at, stream", args)]


def recent(db, now=None, active=()):
    """What the app lists: every open commitment, those closed in the last week, and what the owner dropped while the
    workstream is in `active`, since the list is the only place to give it back."""
    since = store.clock(now) - RECENT
    return [c for c in commitments(db) if c["state"] == "open" or c["updated"] >= since
            or c["state"] == "dropped" and c["stream"] in active]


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


def holder(db, stream):
    """lead or owner for an open commitment, dropped for one the owner dropped, else None."""
    row = ready(db) and db.execute("""SELECT CASE state WHEN 'dropped' THEN 'dropped' ELSE holder END
                                      FROM lead_commitments WHERE stream=? AND state<>'done'""", (stream,)).fetchone()
    return row[0] if row else None


def apply(db, items, allowed, now=None):
    """Apply the model's proposals for the workstreams in `allowed`, each one whole or not at all. Returns why the
    others were refused. An empty outcome or wait means the model left it as it was."""
    refused = []
    for item in items if isinstance(items, list) else []:
        stream = item.get("stream") if isinstance(item, dict) else None
        if not isinstance(stream, str) or stream not in allowed:
            refused.append(f"{str(stream)[:80]}: not a workstream this reply may update.")
            continue
        fields = {name: value for name, value in item.items()
                  if name != "stream" and not (name in ("outcome", "waiting_on") and value == "")}
        reason = update(db, stream, fields, now)
        if reason:
            refused.append(f"{stream}: {reason}")
    return refused


def settle(db, streams, now=None):
    """Rows that were due when a sweep began and are due still: the model left them out, or the sweep failed. They
    are looked at again in an hour, so a silent model does not start a sweep every SWEEP_GAP seconds."""
    if not ready(db):
        return
    now = store.clock(now)
    for stream in streams:
        db.execute("""UPDATE lead_commitments SET check_at=?,updated=? WHERE stream=? AND state='open' AND holder='lead'
                      AND check_at<=?""", (now + SETTLE, now, stream, now))


def _age(seconds):
    minutes = int(abs(seconds) // 60)
    for size, unit in ((1440, "day"), (60, "hour"), (1, "minute")):
        if minutes >= size:
            count = minutes // size
            return f"{count} {unit}{'' if count == 1 else 's'}"
    return "less than a minute"


def actions(db, since=None, now=None):
    """Lead's actions since a time, the last 48 hours by default, oldest first."""
    if not ready(db):
        return []
    since = store.clock(now) - ACTIONS_SHOWN if since is None else since
    names = ("id", "stream", "kind", "terminal", "text", "reason", "expect", "checkAt", "found", "time")
    return [dict(zip(names, row)) for row in db.execute(
        """SELECT id,stream,kind,target,text,reason,expect,check_at,found,time FROM lead_actions WHERE time>=?
           ORDER BY time, id""", (since,))]


def context(db, streams=None, now=None):
    """What the model is told of the ledger: open rows, open and put-off questions, and recent actions with what
    came of them. Plain text written partly by agents and the model, so the caller marks it untrusted."""
    now = store.clock(now)
    wanted = (lambda stream: True) if streams is None else set(streams).__contains__
    rows = []
    for c in commitments(db, "open"):
        if not wanted(c["stream"]):
            continue
        lines = [f"- {c['stream']}" + (f" · {c['subject']}" if c["subject"] else ""),
                 f"  Outcome: {c['outcome']}",
                 f"  Waiting on {c['waitingOn']}" + (f": {c['waitingFor']}" if c["waitingFor"] else ""),
                 f"  Next step: {c['nextStep']}",
                 "  Next look: " + (f"in {_age(c['checkAt'] - now)}" if c["checkAt"] > now else "now")]
        if c["hold"]:
            lines.append(f"  Hold: {c['hold']}")
        if c["holder"] == "owner":
            lines.append("  The boss has taken this over: report on it, but send nothing to its terminals.")
        rows.append("\n".join(lines))
    asked = []
    for q in questions(db):
        if wanted(q["stream"]):
            asked.append(f"- Question {q['id']} · {q['stream']} · {q['kind']}" + (f" · {q['pull']}" if q["pull"] else "")
                         + f" · first asked {_age(now - q['asked'])} ago"
                         + (" · the boss put it off" if q["status"] == "put_off" else "") + "\n  " + q["text"])
    asked += [f"- Question {q['id']} · {q['stream']} · first asked {_age(now - q['asked'])} ago\n  {q['text']}"
              for q in (older_questions(db) if ready(db) else []) if wanted(q["stream"])]
    done = []
    for a in actions(db, now=now):
        if wanted(a["stream"]):
            result = a["found"] or (f"checked in {_age(a['checkAt'] - now)}" if a["checkAt"] > now
                                    else "checked at the next sweep")
            done.append(f"- {_age(now - a['time'])} ago · {a['stream']} · {a['kind']} {a['terminal']}"
                        + (f": {a['text']}" if a["text"] else "")
                        + (f"\n  Expected: {a['expect']}" if a["expect"] else "") + "\n  Result: " + result)
    sections = (("Your commitments", rows), ("Your questions to the boss, still open or put off", asked),
                ("Your actions in the last 48 hours", done))
    return "\n\n".join(f"## {title}\n" + ("\n".join(items) or "(none)") for title, items in sections)


# Follow-ups: what each message from Lead should lead to, and whether it did.
def _head(folder):
    if not folder:
        return ""
    try:
        git = subprocess.run(["git", "-C", str(folder), "rev-parse", "--verify", "-q", "HEAD"], capture_output=True,
                             text=True, timeout=10, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        return ""
    return git.stdout.strip() if git.returncode == 0 else ""


def observe(row, terminal, turns):
    """What a follow-up compares, from a streams() row: the terminal's state, the folder's HEAD, the tasks and the
    finished turns counted for the terminal. Runs git, so never inside a transaction."""
    state = next((t.get("state") for t in row.get("terminals") or [] if t.get("id") == terminal), "")
    tasks = sorted([str(task.get("id") or ""), str(task.get("status") or "")] for task in row.get("tasks") or [])
    return dict(state=str(state or ""), head=_head(row.get("folder")), tasks=tasks, turns=turns)


def record_action(db, stream, terminal, kind, text, reason, expect, before, check_minutes=FOLLOW_UP_MINUTES,
                  now=None):
    now = store.clock(now)
    if type(check_minutes) is not int or not 0 < check_minutes <= MAX_CHECK_MINUTES:
        check_minutes = FOLLOW_UP_MINUTES
    if not ready(db):
        return None
    return db.execute("""INSERT INTO lead_actions (stream,kind,target,key,state,text,reason,expect,check_at,before,after,
                         found,time) VALUES (?,?,?,NULL,'done',?,?,?,?,?,'','',?)""",
                      (stream, kind, terminal, text, str(reason or "")[:TEXT_LIMIT], str(expect or "")[:TEXT_LIMIT],
                       now + check_minutes * 60, json.dumps(before), now)).lastrowid


def actions_due(db, now=None):
    if not ready(db):
        return []
    return [dict(zip(("id", "stream", "terminal", "kind"), row)) for row in db.execute(
        "SELECT id,stream,target,kind FROM lead_actions WHERE found='' AND check_at<=? ORDER BY check_at, id",
        (store.clock(now),))]


def finish_action(db, action, after, now=None):
    """Compare what observe() sees now with what it saw before the action. A turn, a commit or a task that changed
    is movement, and so is an agent at work or asking (Codex reports no turns) and a restarted terminal that is back.
    A HEAD that git could not read and a terminal that is gone say nothing. A Codex turn that ends with no commit and
    no task changed is not seen."""
    kind, before, found = db.execute("SELECT kind,before,found FROM lead_actions WHERE id=?", (action,)).fetchone()
    if found:
        return found  # Two sweeps checked it at once; the first one's finding stands.
    before, after = json.loads(before), json.loads(json.dumps(after))
    moved = any(before.get(name) != after.get(name) for name in ("turns", "tasks")) \
        or before.get("head") and after.get("head") and before["head"] != after["head"] \
        or after.get("state") in BUSY or kind == "restart" and before.get("state") == State.OFFLINE \
        and after.get("state") not in ("", State.OFFLINE)
    found = MOVED if moved else NOTHING_MOVED
    db.execute("UPDATE lead_actions SET after=?,found=? WHERE id=? AND found=''", (json.dumps(after), found, action))
    return found


def tried(db, terminal, kind, text, now=None):
    """Whether Lead's last action on this terminal, within the hours the ledger shows, was this same tell, word for
    word, and nothing moved. A restart may always be tried again."""
    if kind != "tell" or not ready(db):
        return False
    last = db.execute("SELECT kind,text,found FROM lead_actions WHERE target=? AND time>? ORDER BY id DESC LIMIT 1",
                      (terminal, store.clock(now) - ACTIONS_SHOWN)).fetchone()
    return bool(last) and last[0] == kind and last[2] == NOTHING_MOVED and " ".join(last[1].split()) == " ".join(
        str(text).split())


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
    A workstream the owner took over or dropped asks nothing.

    There is one question per workstream, kind and pull request, so the same subject in other words is the question
    already shown. A question from another terminal is a different one: it waits for the first, and is logged once."""
    if not ready(db):
        return store.open_ask(db, stream, terminal, text, options, recommendation, now)
    kind = kind if kind in KINDS else "other"
    if holder(db, stream) in ("owner", "dropped"):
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


def asking(db, terminal):
    """Whether an open question of Lead's is about this terminal."""
    return bool(ready(db) and db.execute("""SELECT 1 FROM lead_questions q JOIN manager_asks a ON a.id=q.ask
                                            WHERE a.terminal=? AND q.status='open'""", (terminal,)).fetchone())


def older_questions(db):
    """Open cards from before the ledger, which Lead must not ask again either."""
    return [dict(id=i, stream=stream, text=text, asked=time) for i, stream, text, time, bot in db.execute(
        """SELECT a.id,a.stream,a.summary,a.time,b.bot FROM manager_asks a LEFT JOIN manager_ask_bots b USING (id)
           WHERE a.status='open' AND a.id NOT IN (SELECT ask FROM lead_questions) ORDER BY a.time, a.id""")
            if store.ask_bot(text, bot) == "manager"]


def _close(db, ask_id):
    db.execute("UPDATE lead_questions SET status='closed' WHERE ask=?", (ask_id,))
    db.execute("UPDATE manager_asks SET status='resolved' WHERE id=? AND status='open'", (ask_id,))


def answered(db, stream, now=None):
    """The owner spoke in this workstream at that time. A Codex prompt can be read late: it answers nothing that was
    asked after it."""
    if not ready(db):
        return
    for ask_id, in db.execute(f"SELECT ask FROM lead_questions WHERE stream=? AND asked<=? AND {ENDS_WITH_A_PROMPT}",
                              (stream, store.clock(now))).fetchall():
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
