"""Workstream-scoped Claude subagent discovery and transcript display."""
import json
import os
from pathlib import Path

from generated_states import State


def initialize(db):
    db.execute("""CREATE TABLE IF NOT EXISTS agent_sessions
               (stream TEXT, session TEXT, transcript TEXT, PRIMARY KEY(stream,session))""")
    db.execute("""CREATE TABLE IF NOT EXISTS agents
               (stream TEXT, session TEXT, agent TEXT, role TEXT, state TEXT, path TEXT, result TEXT,
                PRIMARY KEY(stream,session,agent))""")


def record(db, key, sid, event):
    agent = event.get('agent_id')
    if not agent:
        return
    name = event['hook_event_name']
    states = {'SubagentStart': State.WORKING, 'SubagentStop': State.FINISHED, 'PermissionRequest': State.NEEDS_YOU,
              'PreToolUse': State.NEEDS_YOU, 'PostToolUse': State.WORKING, 'PostToolUseFailure': State.WORKING}
    if name not in states:
        return
    db.execute(f"""INSERT INTO agents VALUES (?,?,?,?,?,?,?) ON CONFLICT(stream,session,agent)
        DO UPDATE SET role=coalesce(excluded.role,agents.role),
        state=CASE WHEN agents.state='{State.FINISHED}' AND excluded.state!='{State.FINISHED}' AND ?!='SubagentStart'
                   THEN agents.state ELSE excluded.state END,
        path=coalesce(excluded.path,agents.path),result=coalesce(excluded.result,agents.result)""",
        (key,sid,agent,event.get('agent_type'),states[name],event.get('agent_transcript_path'),
         event.get('last_assistant_message'),name))


class Index:
    """The agents and sessions of every stream, read once for a refresh that discovers many terminals' subagents."""
    def __init__(self, db):
        self.agents, self.sessions = {}, {}
        for stream, session, agent, role, state, path in db.execute(
                'SELECT stream,session,agent,role,state,path FROM agents ORDER BY rowid'):
            self.agents.setdefault(stream, []).append((session, agent, role, state, path))
        for stream, session, transcript in db.execute(
                'SELECT stream,session,transcript FROM agent_sessions ORDER BY stream,session'):
            self.sessions.setdefault(stream, {})[session] = transcript


# What a subagents folder held, and each agent's .meta.json, by path and the mtime they were read at.
_folders = {}
_metas = {}


def _listing(directory):
    try:
        mtime = directory.stat().st_mtime_ns
    except OSError:
        return []
    cached = _folders.get(directory)
    if cached and cached[0] == mtime:
        return cached[1]
    names = [file.name for file in directory.glob('agent-*')]
    _folders[directory] = mtime, names
    return names


def _meta(file):
    try:
        stat = file.stat()
        key = stat.st_mtime_ns, stat.st_size
        cached = _metas.get(file)
        if cached and cached[0] == key:
            return cached[1]
        meta = json.loads(file.read_text())
    except (OSError, ValueError):
        return None
    _metas[file] = key, meta
    return meta


def discover(db, key, sid, transcript, live, index=None):
    stored = (index.sessions.get(key, {}) if index else
              dict(db.execute('SELECT session,transcript FROM agent_sessions WHERE stream=? ORDER BY session', (key,))))
    if transcript and stored.get(sid) != transcript:
        db.execute('INSERT OR IGNORE INTO agent_sessions VALUES (?,?,?)',(key,sid,transcript))
        db.execute('UPDATE agent_sessions SET transcript=? WHERE stream=? AND session=? AND transcript!=?',
                   (transcript,key,sid,transcript))
        stored = dict(db.execute('SELECT session,transcript FROM agent_sessions WHERE stream=? ORDER BY session',
                                 (key,)))
        if index:
            index.sessions[key] = stored
    records = {}
    rows = (index.agents.get(key, []) if index else
            db.execute('SELECT session,agent,role,state,path FROM agents WHERE stream=? ORDER BY rowid', (key,)))
    for session, agent, role, state, path in rows:
        records[session,agent] = dict(role=role, state=state, path=path)
    for session, parent in stored.items():
        directory = Path(parent).with_suffix('') / 'subagents'
        for name in _listing(directory):
            if not (name.endswith('.meta.json') or name.endswith('.jsonl')):
                continue
            agent = name[6:].split('.')[0]
            item = records.setdefault((session,agent), {})
            if name.endswith('.jsonl'):
                item['path'] = str(directory / name)
                continue
            meta = _meta(directory / name)
            if meta is None:
                continue
            item['title'] = meta.get('description')
            item['role'] = meta.get('agentType') or item.get('role')
            if meta.get('finished') is True:
                item['state'] = State.FINISHED
            elif meta.get('finished') is False:
                item.setdefault('state',State.WORKING)
    for (session,agent),item in records.items():
        item['id'] = session + '/' + agent
        item['role'] = item.get('role') or 'Subagent'
        item['title'] = item.get('title') or (item['role'] + ' · ' + agent[-6:])
        state = item.get('state', State.RECORDED)
        item['state'] = State.OFFLINE if state in (State.NEEDS_YOU,State.WORKING) and (session != sid or not live) else state
        try:
            item['revision'] = str(os.stat(item['path']).st_mtime_ns)
        except (OSError, TypeError, KeyError):
            item['revision'] = ''
    return list(records.values())


def messages(db, key, identity):
    row = db.execute('SELECT session,transcript FROM activity WHERE id=?',(key,)).fetchone()
    if not row:
        return []
    agents = discover(db,key,*row,live=True)
    item = next((agent for agent in agents if agent['id'] == identity), None)
    if not item:
        return []
    entries = []
    try:
        file = Path(item.get('path') or '').open()
    except OSError:
        file = None
    if file:
        with file:
            for line in file:
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                role = row.get('type')
                if role not in ('user','assistant') or row.get('isMeta'):
                    continue
                content = row.get('message',{}).get('content',[])
                if isinstance(content,str):
                    content = [dict(type='text',text=content)]
                for block in content:
                    if block.get('type') == 'text' and block.get('text','').strip():
                        entries.append(dict(label='Assignment' if role=='user' else 'Response',text=block['text']))
                    elif block.get('type') == 'tool_use':
                        entries.append(dict(label='Tool',text=block.get('name','Tool')))
    session,agent = identity.split('/',1)
    result = db.execute('SELECT result FROM agents WHERE stream=? AND session=? AND agent=?',
                        (key,session,agent)).fetchone()
    if result and result[0] and not any(e['text']==result[0] for e in entries):
        entries.append(dict(label='Response',text=result[0]))
    return entries
