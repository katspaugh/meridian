"""SQLite storage and guards for the workstream manager."""
import hashlib
import json
import re
import sqlite3
import time
from typing import Optional

import claude_queue
import peer_message

APPROVAL_TTL = 600
CONSULTS_PER_HOUR = 30
TELL_WINDOW = 120
PEER_WINDOW = 24 * 3600  # How long a sent message is recognised when it reaches the agent late.
TYPED_LENGTH = 100  # A shorter tell, such as "Go on.", may be the owner's own words later, so it is not remembered.
MAX_NUDGES = 3


def initialize(db):
    import manager_comments
    import manager_reviews
    import retro
    import workstream_review
    workstream_review.initialize(db)
    retro.initialize(db)
    manager_comments.initialize(db)
    manager_reviews.initialize(db)
    db.execute("""CREATE TABLE IF NOT EXISTS manager_events (id INTEGER PRIMARY KEY AUTOINCREMENT, time REAL,
               stream TEXT, terminal TEXT, trigger TEXT, verdict TEXT, summary TEXT, detail TEXT, seen INTEGER DEFAULT 0)""")
    db.execute("""CREATE TABLE IF NOT EXISTS manager_asks (id INTEGER PRIMARY KEY AUTOINCREMENT, time REAL,
               stream TEXT, terminal TEXT, summary TEXT, options TEXT, recommendation TEXT, status TEXT DEFAULT 'open')""")
    db.execute("""CREATE TABLE IF NOT EXISTS manager_approvals
               (terminal TEXT, fingerprint TEXT, expires REAL, PRIMARY KEY(terminal, fingerprint))""")
    db.execute("CREATE TABLE IF NOT EXISTS manager_consults (time REAL, terminal TEXT)")
    db.execute("""CREATE TABLE IF NOT EXISTS manager_terminals (terminal TEXT PRIMARY KEY, nudges INTEGER DEFAULT 0,
               user_prompt_time REAL, tell_text TEXT, tell_time REAL)""")
    db.execute("CREATE TABLE IF NOT EXISTS manager_chat (id INTEGER PRIMARY KEY AUTOINCREMENT, time REAL, role TEXT, text TEXT)")
    db.execute("CREATE TABLE IF NOT EXISTS deleted_bots (id TEXT PRIMARY KEY)")
    db.execute("CREATE TABLE IF NOT EXISTS manager_settings (key TEXT PRIMARY KEY, value TEXT)")
    db.execute("""CREATE TABLE IF NOT EXISTS manager_messages (id INTEGER PRIMARY KEY AUTOINCREMENT,
        stream TEXT, kind TEXT, time REAL, revision INTEGER DEFAULT 1, hidden INTEGER DEFAULT 0,
        seen INTEGER DEFAULT 0, body TEXT, UNIQUE(stream,kind))""")
    db.execute("""CREATE TABLE IF NOT EXISTS manager_prompts (id INTEGER PRIMARY KEY AUTOINCREMENT,
        project TEXT, terminal TEXT, time REAL, text TEXT)""")
    db.execute("CREATE TABLE IF NOT EXISTS manager_ask_bots (id INTEGER PRIMARY KEY, bot TEXT NOT NULL)")
    db.execute("CREATE TABLE IF NOT EXISTS manager_ask_reads (id INTEGER PRIMARY KEY)")
    db.execute("""CREATE TABLE IF NOT EXISTS manager_tools
        (terminal TEXT PRIMARY KEY, session TEXT, phrase TEXT, started REAL)""")



def clock(now):
    return time.time() if now is None else now


def setting(db, key, default=None) -> Optional[str]:
    row = db.execute("SELECT value FROM manager_settings WHERE key=?", (key,)).fetchone()
    return row[0] if row else default


def set_setting(db, key, value):
    db.execute("INSERT OR REPLACE INTO manager_settings VALUES (?,?)", (key, value))


def set_later(db, key, at):
    """Keep the latest of these times."""
    db.execute("INSERT INTO manager_settings VALUES (?,?) ON CONFLICT (key) DO UPDATE SET value=excluded.value "
               "WHERE CAST(excluded.value AS REAL)>CAST(value AS REAL)", (key, repr(at)))


def took_queued(db, key, at):
    """A refusal at this time has let Claude take all the prompts that were queued. One that came since has its own note."""
    db.execute("""DELETE FROM manager_settings WHERE key=? AND NOT EXISTS (
                  SELECT 1 FROM manager_settings WHERE key=? AND CAST(value AS REAL)>?)""",
               ("claude_queued:" + key, "claude_prompted:" + key, at))


def forget_taken(db, key, queue, at):
    """Drop the note of queued prompts when an Interrupt at this time says that Claude had taken them (`claude_queue`)."""
    name = "claude_queued:" + key
    value = setting(db, name)
    # A subagent's tool says nothing about the turn: it may begin just when the Interrupt lets a prompt go.
    tool, = db.execute("SELECT started FROM manager_tools WHERE terminal=? AND phrase NOT LIKE 'subagent: %'", (key,)).fetchone() or (None,)
    if claude_queue.taken(value, queue, tool, at):
        db.execute("DELETE FROM manager_settings WHERE key=? AND value=?", (name, value))


def mark_question(db, stream):
    """Record a read-only question stream, so hooks and the manager need no Beads lookup."""
    set_setting(db, 'question:' + stream, '1')


def is_question(db, stream):
    return setting(db, 'question:' + stream) == '1'


def deleted_bots(db):
    return {bot for bot, in db.execute("SELECT id FROM deleted_bots")}


def is_deleted(db, bot):
    return db.execute("SELECT 1 FROM deleted_bots WHERE id=?", (bot,)).fetchone() is not None


def paused(db, bot="manager", root=None, *, on_demand=False):
    if is_deleted(db, bot):
        return True
    value = setting(db, "bot_paused:" + bot)
    if value is not None:
        return value == "1"
    if on_demand:
        return False  # On-demand chats were always available.
    # Until this bot has its own switch setting, honor its previous effective state.
    if setting(db, "paused") != "0":
        return True
    return bot in ("scout", "reviews") and not watch_preference(db, bot, root)


def watch_preference(db, bot, root=None):
    if bot == "reviews":
        value = setting(db, "watch_reviews")
        if value is not None:
            return value == "1"
    value = setting(db, "watch_comments")
    if value is not None:
        return value == "1"
    if root is None:
        return True
    import manager_brain
    return manager_brain.config(root).get("watch_comments", True)


def set_legacy_pause(db, value):
    # Older clients send one preference for all three background workers.
    db.executemany("DELETE FROM manager_settings WHERE key=?",
                   [("bot_paused:" + bot,) for bot in ("manager", "scout", "reviews")])
    set_setting(db, "paused", value)


def record_event(db, stream, terminal, trigger, verdict, summary, detail=None, now=None):
    return db.execute("""INSERT INTO manager_events (time,stream,terminal,trigger,verdict,summary,detail)
        VALUES (?,?,?,?,?,?,?)""", (clock(now), stream, terminal, trigger, verdict, summary,
                                     json.dumps(detail or {}))).lastrowid


def open_ask(db, stream, terminal, summary, options, recommendation, now=None, *, bot="manager"):
    if terminal:
        resolve_asks(db, terminal=terminal)
    ask_id = db.execute("""INSERT INTO manager_asks (time,stream,terminal,summary,options,recommendation)
        VALUES (?,?,?,?,?,?)""", (clock(now), stream, terminal, summary, json.dumps(list(options or [])),
                                 recommendation)).lastrowid
    db.execute("INSERT INTO manager_ask_bots VALUES (?,?)", (ask_id, bot))
    return ask_id


def resolve_asks(db, terminal=None, ask_id=None):
    import lead
    query, args = "UPDATE manager_asks SET status='resolved' WHERE status='open'", []
    if ask_id is None and lead.ready(db):
        # Lead's own questions outlive what is on a terminal's screen; lead.py decides when they are answered.
        query += " AND id NOT IN (SELECT ask FROM lead_questions)"
    if terminal is not None:
        query, args = query + " AND terminal=?", args + [terminal]
    if ask_id is not None:
        query, args = query + " AND id=?", args + [ask_id]
        # Dismissing an ask answers it, so the loop guard starts again for its terminal.
        row = db.execute("SELECT terminal FROM manager_asks WHERE id=? AND status='open'", (ask_id,)).fetchone()
        if row and row[0]:
            db.execute("UPDATE manager_terminals SET nudges=0 WHERE terminal=?", (row[0],))
        if lead.ready(db):
            db.execute("UPDATE lead_questions SET status='closed' WHERE ask=? AND status='open'", (ask_id,))
    db.execute(query, args)


def fingerprint(tool_name, tool_input):
    if tool_name == "Bash" and isinstance(tool_input, dict):
        # The model rewords the description when it retries the same command.
        tool_input = {k: v for k, v in tool_input.items() if k != "description"}
    return hashlib.sha256(json.dumps([tool_name, tool_input], sort_keys=True).encode()).hexdigest()


def approve(db, terminal, tool_name, tool_input, now=None):
    db.execute("INSERT OR REPLACE INTO manager_approvals VALUES (?,?,?)",
               (terminal, fingerprint(tool_name, tool_input), clock(now) + APPROVAL_TTL))


def approved(db, terminal, tool_name, tool_input, now=None):
    return db.execute("SELECT 1 FROM manager_approvals WHERE terminal=? AND fingerprint=? AND expires>?",
                      (terminal, fingerprint(tool_name, tool_input), clock(now))).fetchone() is not None


def revoke(db, terminal, tool_name, tool_input):
    return db.execute("DELETE FROM manager_approvals WHERE terminal=? AND fingerprint=?",
                      (terminal, fingerprint(tool_name, tool_input))).rowcount > 0


def allow_consult(db, terminal, now=None):
    now = clock(now)
    db.execute("DELETE FROM manager_consults WHERE time<=?", (now - 3600,))
    count, = db.execute("SELECT count(*) FROM manager_consults WHERE terminal=?", (terminal,)).fetchone()
    if count >= CONSULTS_PER_HOUR:
        return False
    db.execute("INSERT INTO manager_consults VALUES (?,?)", (now, terminal))
    return True


def terminal_row(db, terminal):
    db.execute("INSERT OR IGNORE INTO manager_terminals (terminal) VALUES (?)", (terminal,))


def note_tell(db, terminal, text, now=None):
    terminal_row(db, terminal)
    db.execute("UPDATE manager_terminals SET tell_text=?, tell_time=? WHERE terminal=?",
               (text.strip(), clock(now), terminal))
    if len(text.strip()) >= TYPED_LENGTH:
        note_peer(db, terminal, text, now)


def terminal_stream(db, terminal):
    try:
        row = db.execute("SELECT stream FROM workstream_terminals WHERE id=?", (terminal,)).fetchone()
    except sqlite3.OperationalError:
        row = None  # A store without the bridge's tables.
    return row[0] if row else terminal


def launch_brief(db, terminal, text):
    try:
        row = db.execute("SELECT prompt FROM substream_briefs WHERE stream=?", (terminal,)).fetchone()
    except sqlite3.OperationalError:
        return False  # A store without sub-workstreams.
    return bool(row and row[0].strip() == text)


def _peers(db, terminal, now):
    try:
        sent = json.loads(setting(db, "peer_sent:" + terminal) or "[]")
    except ValueError:
        sent = []
    return [entry for entry in sent if isinstance(entry, list) and len(entry) == 2 and now - entry[1] < PEER_WINDOW]


def note_peer(db, terminal, text, now=None):
    """Remember a peer message or a long tell sent to this terminal: it may reach the agent long after the tell window,
    behind a long turn or after other tells, and must not be taken for the owner speaking."""
    now, text = clock(now), text.strip()
    sent = [entry for entry in _peers(db, terminal, now) if entry[0] != text]
    set_setting(db, "peer_sent:" + terminal, json.dumps((sent + [[text, now]])[-10:]))


def _take_peer(db, terminal, text, now):
    sent = _peers(db, terminal, now)
    for i, entry in enumerate(sent):
        if entry[0] == text.strip():
            set_setting(db, "peer_sent:" + terminal, json.dumps(sent[:i] + sent[i + 1:]))
            return True
    return False


# Claude Code wraps a long message typed into its terminal like this, and escapes these tags inside it.
PASTED = re.compile(r'<pasted_content id="([^"]+)">\n(.*?)\n</pasted_content id="\1">', re.S)
NOTICE = r"<task-notification>.*?</task-notification>"
REMINDER = r"<system-reminder>.*?</system-reminder>"


def _without(block, text):
    """The text without what matches block. What a paste quotes stays."""
    return re.sub(PASTED.pattern + "|" + block, lambda found: found[0] if found[1] else "", text, flags=re.S)


def own_words(prompt):
    """A prompt without the background-task notices that Claude Code submits as prompts, and without the reminders
    that plugins add to those. What a paste quotes stays, and any other prompt is returned as it is."""
    rest = _without(NOTICE, prompt or "")
    return prompt if rest == (prompt or "") else _without(REMINDER, rest).strip()


def without_messages(prompt):
    """A prompt without the messages from other Claude sessions, whoever sent them. Taken out before the notices: a
    message may quote the start of one."""
    return _without(peer_message.WRAPPED.pattern, prompt or "")


def only_from_sessions(prompt):
    """Whether a prompt holds messages from other Claude sessions and nothing that was typed."""
    rest = without_messages(prompt)
    return rest != (prompt or "") and not _without(REMINDER, _without(NOTICE, rest)).strip()


def _from_meridian(db, terminal, prompt, now):
    """Whether Meridian typed or sent this prompt, also when all of it arrives as one paste."""
    texts, paste = [prompt], PASTED.fullmatch((prompt or "").strip())
    if paste:
        texts += dict.fromkeys((paste[2], re.sub(r"<\\(\\*/?pasted_content)", r"<\1", paste[2])))
    return any(_sent(db, terminal, text, now) for text in texts)


def _sent(db, terminal, prompt, now):
    carried = peer_message.body(prompt)
    if _take_peer(db, terminal, (prompt or "") if carried is None else carried, now):
        return True  # A message Meridian sent, however late it arrived.
    row = db.execute("SELECT tell_text, tell_time, user_prompt_time FROM manager_terminals WHERE terminal=?",
                     (terminal,)).fetchone()
    # A peer message carrying a tell arrives wrapped; only its body is compared, never the sender name.
    prompt = carried or prompt
    # A sub-workstream's brief is its parent's, however slowly the agent started.
    return bool(row and row[0] is not None and row[1] is not None and (prompt or "").strip() == row[0]
                and (now - row[1] < TELL_WINDOW or row[2] is None and launch_brief(db, terminal, row[0])))


def record_user_prompt_time(db, terminal, prompt, now=None):
    now = clock(now)
    words = own_words(prompt)
    if prompt and not words:
        return False  # Only a notice that a background task ended.
    # As it came first: what Meridian sends may itself quote a notice.
    if _from_meridian(db, terminal, prompt, now) or words != prompt and _from_meridian(db, terminal, words, now):
        return False
    if only_from_sessions(prompt):
        return False
    terminal_row(db, terminal)
    newer = db.execute("UPDATE manager_terminals SET user_prompt_time=? WHERE terminal=? AND (user_prompt_time IS NULL OR user_prompt_time<?)",
                       (now, terminal, now)).rowcount
    if newer:  # Codex's prompts are read from its rollout, which can be read again.
        import lead
        lead.answered(db, terminal_stream(db, terminal), now)
    return True


def note_user_prompt(db, terminal, prompt, now=None):
    if not record_user_prompt_time(db, terminal, prompt, now):
        return False
    db.execute("UPDATE manager_terminals SET nudges=0 WHERE terminal=?", (terminal,))
    resolve_asks(db, terminal=terminal)
    return True


def nudges(db, terminal):
    row = db.execute("SELECT nudges FROM manager_terminals WHERE terminal=?", (terminal,)).fetchone()
    return row[0] if row else 0


def add_nudge(db, terminal):
    terminal_row(db, terminal)
    db.execute("UPDATE manager_terminals SET nudges=nudges+1 WHERE terminal=?", (terminal,))
    return nudges(db, terminal)


def user_prompt_age(db, terminal, now=None) -> Optional[float]:
    row = db.execute("SELECT user_prompt_time FROM manager_terminals WHERE terminal=?", (terminal,)).fetchone()
    return None if not row or row[0] is None else clock(now) - row[0]


def mark_seen(db):
    db.execute("UPDATE manager_events SET seen=1 WHERE seen=0")


def add_chat(db, role, text, now=None):
    return db.execute("INSERT INTO manager_chat (time,role,text) VALUES (?,?,?)", (clock(now), role, text)).lastrowid


def loads(text, default):
    try:
        value = json.loads(text or "")
    except ValueError:
        return default
    return value if isinstance(value, type(default)) else default


def text(value):
    return "" if value is None else str(value)


def ask_bot(summary, saved):
    # Older questions predate explicit ownership. These prefixes were written by the watchers.
    if saved:
        return saved
    if summary.startswith(("Review requested on a pull request from a fork",
                           "Your review was requested on a pull request that already has ")):
        return "reviews"
    if summary.startswith(("New workstream needed: ", "Add an agent terminal to follow up: ",
                           "Choose the workstream for this comment; ")):
        return "scout"
    return "manager"


def open_question(db, ask_id):
    return db.execute("""SELECT stream,terminal,summary,bot FROM manager_asks LEFT JOIN manager_ask_bots USING (id)
                         WHERE id=? AND status='open'""", (int(ask_id),)).fetchone()


def dismiss_ask(db, ask_id):
    row = open_question(db, ask_id)
    if row:
        record_event(db, row[0], row[1], 'button', 'dismiss', row[2], {'bot': ask_bot(row[2], row[3])})
        db.execute('UPDATE manager_comments SET done=1 WHERE id=(SELECT comment FROM manager_comment_asks WHERE ask=?)',
                   (ask_id,))
        db.execute('DELETE FROM manager_comment_asks WHERE ask=?', (ask_id,))
        import lead
        lead.put_off(db, ask_id)


def state(db, limit=200):
    # The app decodes every string field as non-optional, so None and stray JSON types become "" or [].
    asks = [dict(id=i, bot=ask_bot(text(summary), bot), time=t, stream=text(s), terminal=text(term), summary=text(summary),
                 options=[text(o) for o in loads(options, [])], recommendation=text(recommendation))
            for i, t, s, term, summary, options, recommendation, bot in db.execute(
                """SELECT id,time,stream,terminal,summary,options,recommendation,bot FROM manager_asks
                   LEFT JOIN manager_ask_bots USING (id) WHERE status='open' ORDER BY time, id""")]
    events = []
    for i, t, s, term, trigger, verdict, summary, detail, seen in db.execute(
            """SELECT id,time,stream,terminal,trigger,verdict,summary,detail,seen FROM manager_events
               ORDER BY time DESC, id DESC LIMIT ?""", (limit,)):
        detail = loads(detail, {})
        decisions = detail.get("decisions")
        decisions = [dict(decision=text(d.get("decision")), why=text(d.get("why")), undo=text(d.get("undo")))
                     for d in (decisions if isinstance(decisions, list) else []) if isinstance(d, dict)]
        bot = detail.get("bot") or {"comments": "scout", "linear": "scout", "reviews": "reviews"}.get(trigger, "manager")
        events.append(dict(id=i, bot=bot, time=t, stream=text(s), terminal=text(term), trigger=text(trigger),
                           verdict=text(verdict), summary=text(summary), seen=bool(seen),
                           message=text(detail.get("message")), decisions=decisions))
    chat = [dict(id=i, time=t, role=text(role), text=text(body)) for i, t, role, body in db.execute(
        "SELECT * FROM (SELECT id,time,role,text FROM manager_chat ORDER BY time DESC, id DESC LIMIT ?) ORDER BY time, id",
        (limit,))]
    briefing_time = setting(db, "briefing_time")
    try:
        briefing_time = float(briefing_time) if briefing_time is not None else None
    except ValueError:
        briefing_time = None
    unseen, = db.execute("SELECT count(*) FROM manager_events WHERE seen=0").fetchone()
    return dict(paused=paused(db), briefing=setting(db, "briefing") or "", briefingTime=briefing_time,
                asks=asks, events=events, chat=chat, unseen=unseen, messages=messages(db),
                unread=sum(1 for m in messages(db) if not m['seen'] and m['kind'] != 'status') +
                db.execute("SELECT count(*) FROM manager_asks WHERE status='open' AND id NOT IN "
                           "(SELECT id FROM manager_ask_reads)").fetchone()[0])


def put_message(db, item, now=None):
    """Later survives rewording. Only an explicit new subject can reopen it."""
    old = db.execute("SELECT id,revision,hidden,body FROM manager_messages WHERE stream=? AND kind=?",
                     (item['stream'], item['kind'])).fetchone()
    body = json.dumps(item, sort_keys=True)
    if old and old[3] == body and (not old[2] or not item.get('newSubject', False)):
        return old[0]
    if old and old[2] and not item.get('newSubject', False):
        return old[0]
    if old:
        db.execute("UPDATE manager_messages SET time=?,revision=revision+1,hidden=0,seen=0,body=? WHERE id=?",
                   (clock(now), body, old[0]))
        return old[0]
    return db.execute("INSERT INTO manager_messages (stream,kind,time,body) VALUES (?,?,?,?)",
                      (item['stream'], item['kind'], clock(now), body)).lastrowid


def messages(db, hidden=False):
    return [dict(loads(body, {}), id=i, revision=r, time=t, seen=bool(seen))
            for i, r, t, seen, body in db.execute(
                'SELECT id,revision,time,seen,body FROM manager_messages WHERE hidden=? ORDER BY time DESC,id DESC',
                (int(hidden),))]


def record_prompt(db, project, terminal, prompt, now=None):
    prompt = own_words(without_messages(prompt)) if isinstance(prompt, str) else ""
    if not project or not prompt.strip():
        return
    db.execute('INSERT INTO manager_prompts (project,terminal,time,text) VALUES (?,?,?,?)',
               (project, terminal, clock(now), prompt[:500]))
    db.execute('DELETE FROM manager_prompts WHERE project=? AND id NOT IN '
               '(SELECT id FROM manager_prompts WHERE project=? ORDER BY id DESC LIMIT 30)', (project, project))


def project_key(row):
    from pathlib import Path
    path = row.get('repository') or row.get('sourceFolder') or row.get('folder')
    return str(Path(path).resolve()) if path else ''


def rules_path(root, project):
    from pathlib import Path
    import re
    name = re.sub(r'[^a-zA-Z0-9_.-]', '-', Path(project).name) or 'project'
    return Path(root) / 'manager' / 'projects' / (name + '-' + hashlib.sha256(project.encode()).hexdigest()[:12] + '.md')


def project_rules(root, project):
    """Every rule at once, scoped ones with their scope in words, for readers that get no rules later."""
    import scoped_rules
    return scoped_rules.document(rules_text(root, project))[:RULES_LIMIT]


def save_rule(root, project, rule):
    path = rules_path(root, project)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('a', encoding='utf-8') as file:
        file.write(RULE_HEADING + rule.strip() + '\n')


RULES_LIMIT = 8000
RULE_HEADING = '\n## Standing rule\n\n'


def rules_text(root, project):
    """The whole rules file. Only injection is capped, so edits never truncate it."""
    if not project:
        return ''
    try:
        return rules_path(root, project).read_text(encoding='utf-8')
    except OSError:
        return ''


def parse_rules(text):
    """Split a save_rule file into the hand-written text before the first rule and the rules."""
    import re
    parts = re.split(r'^## Standing rule[ \t]*(?:\n|$)', text, flags=re.M)
    preamble = parts[0]
    if len(parts) > 1 and preamble.endswith('\n'):
        preamble = preamble[:-1]  # save_rule writes the newline before each heading.
    return preamble, [part.strip() for part in parts[1:] if part.strip()]


def render_rules(preamble, rules):
    return preamble + ''.join(RULE_HEADING + rule + '\n' for rule in rules)


def save_rules(root, project, rules, previous=None):
    import os
    import scoped_rules
    import tempfile
    if not project:
        raise ValueError('Choose a project.')
    if not isinstance(rules, list):
        raise ValueError('Expected a list of rule texts.')
    rules = [scoped_rules.normalize(r) for r in rules]
    preamble, current = parse_rules(rules_text(root, project))[0], scoped_rules.parse(rules_text(root, project))
    if previous is not None and previous != current:
        raise ValueError('These rules have changed. Reopen the panel to load the latest version.')
    path = rules_path(root, project)
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=path.parent, delete=False) as out:
        out.write(render_rules(preamble, [scoped_rules.join(r) for r in rules if scoped_rules.text_of(r)]))
    os.replace(out.name, path)


def rules_summary(root, project):
    from pathlib import Path
    import scoped_rules
    text = rules_text(root, project)
    chars = len(scoped_rules.document(text))
    return dict(project=project, label=Path(project).name, rules=scoped_rules.parse(text), chars=chars,
                over_limit=chars > RULES_LIMIT)


def tool_phrase(event):
    from pathlib import Path
    tool, data = event.get('tool_name', ''), event.get('tool_input') or {}
    if not isinstance(data, dict):
        data = {}
    name = Path(str(data.get('file_path') or data.get('path') or '')).name
    phrase = {'Read': 'Reading ' + (name or 'files'), 'Edit': 'Editing ' + (name or 'files'),
              'Write': 'Writing ' + (name or 'files'), 'Grep': 'Searching code', 'Glob': 'Finding files',
              'WebSearch': 'Searching the web', 'WebFetch': 'Reading a web page',
              'Agent': 'Delegating: ' + str(data.get('description') or 'a task')}.get(tool, 'Using ' + tool)
    if tool == 'Bash':
        phrase = str(data.get('description') or 'Running a command')
    if event.get('agent_id'):
        phrase = 'subagent: ' + phrase
    return ' '.join(phrase.split())[:100]
