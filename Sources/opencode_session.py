"""One private OpenCode v2 server and resumable conversation per workstream terminal."""
import hashlib
import json
import os
from pathlib import Path
import sys
import uuid

import event_log
from generated_states import State
import scoped_rules


def pending_brief(db, key):
    """Only new, unacknowledged briefs need replay. Older sessions have no pending record."""
    return db.execute("""SELECT 1 FROM activity a JOIN manager_settings s
                         ON s.key='opencode_brief:' || a.id AND instr(s.value, a.session || ':')=1
                         WHERE a.id=?""", (key,)).fetchone() is not None


def receipt(sid, text):
    return sid + ":" + hashlib.sha256(text.strip().encode()).hexdigest()


def start(bridge, key, guide, prompt):
    # Scope the extra config to OpenCode. The supervisor's fallback shell keeps the user's environment.
    directory = bridge.ROOT / "opencode" / key
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    instructions = directory / "instructions.md"
    instructions.write_text(guide)
    config = {"instructions": [str(instructions)], "plugins": [Path(__file__).with_name("opencode-plugin").as_uri()]}
    env = os.environ.copy()
    if env.get("OPENCODE_CONFIG"):
        # Keep the user's custom config file and append to the higher-priority inline config.
        field = "OPENCODE_CONFIG_CONTENT"
        inline = json.loads(env.get(field) or "{}")
        for name, values in config.items():
            inline[name] = [*inline.get(name, []), *values]
        value = json.dumps(inline)
    else:
        field = "OPENCODE_CONFIG"
        path = directory / "opencode.json"
        path.write_text(json.dumps(config))
        value = str(path)
    # A sub-workstream launched by this agent must inherit only the user's original config.
    env["MERIDIAN_OC_CONFIG_FIELD"] = field
    if field in env:
        env["MERIDIAN_OC_PREVIOUS_CONFIG"] = env[field]
    env[field] = value
    launch = uuid.uuid4().hex
    owner = bridge.terminal_owner(key)
    with event_log.change(bridge, "opencode", key) as db:
        row = db.execute("SELECT session FROM activity WHERE id=?", (key,)).fetchone()
        resume = row and row[0]
        sid = resume or "ses_" + uuid.uuid4().hex
        send = prompt and (not resume or pending_brief(db, key))
        if send:
            bridge.manager_store.set_setting(db, "opencode_brief:" + key, receipt(sid, prompt))
        bridge.manager_store.set_setting(db, "opencode_launch:" + key, launch)
        db.execute("INSERT OR REPLACE INTO activity VALUES (?,?,?,'Opening OpenCode.',NULL)",
                   (key, sid, State.WORKING if send else State.READY))
        project = bridge.manager_store.setting(db, "project:" + owner, "")
    # The plugin asks the bridge about a tool call only while this file has a scoped rule.
    env["MERIDIAN_OC_RULES"] = str(bridge.manager_store.rules_path(bridge.ROOT, project)) if project else ""
    env.update(MERIDIAN_OC_LAUNCH=launch, MERIDIAN_OC_SESSION=sid, MERIDIAN_OC_BRIDGE=str(Path(bridge.__file__).resolve()),
               MERIDIAN_OC_PYTHON=sys.executable)
    args = ["opencode", "--standalone", "--session", sid]
    if send:
        args += ["--prompt", prompt]
    os.execvpe(args[0], args, env)


def running(bridge, db, key, sid, launch):
    """Whether this OpenCode process and conversation are still the terminal's."""
    if bridge.manager_store.setting(db, "opencode_launch:" + key) != launch:
        return False
    return db.execute("""SELECT 1 FROM activity a JOIN workstream_terminals t ON a.id=t.id
        WHERE a.id=? AND a.session=? AND t.provider='opencode'
        AND NOT EXISTS (SELECT 1 FROM closed_terminals WHERE id=a.id)""", (key, sid)).fetchone()


def rules(bridge, key, sid, launch, message):
    """The scoped standing rules for the plugin to add after a tool call or a handoff, or "". A child session has its
    own context, so it is told apart by its ID."""
    with bridge.database() as db:
        if not running(bridge, db, key, sid, launch):
            return ""
        if message.get("compacted"):
            scoped_rules.forget(bridge.ROOT, db, key, str(message["compacted"]))
        elif "handoff" in message:
            return scoped_rules.handoff_rules(bridge.ROOT, db, key, sid, message["handoff"], queue=True)
        elif message.get("delivered"):
            scoped_rules.delivered(bridge.ROOT, key, sid)
        else:
            return scoped_rules.tool_rules(bridge.ROOT, db, key, str(message.get("session") or sid), message.get("input"),
                                           [message.get("cwd")])
    return ""


def event(bridge, key, sid, launch, message):
    def current(db):
        return running(bridge, db, key, sid, launch)

    state, detail = message["state"], message["detail"]
    if state not in (State.WORKING, State.NEEDS_YOU, State.READY, State.REVIEW) or not isinstance(detail, str):
        raise ValueError("Invalid OpenCode activity.")
    with bridge.database() as db:
        if not current(db):
            event_log.noted(skipped="event")
            return
        if message.get("prompt"):
            # Only the matching user inbox event acknowledges delivery. A session ID alone proves nothing.
            db.execute("DELETE FROM manager_settings WHERE key=? AND value=?",
                       ("opencode_brief:" + key, receipt(sid, message["prompt"])))
            bridge.manager_store.note_user_prompt(db, key, message["prompt"])
        if state == State.REVIEW:
            state, detail = bridge.capture_handoff(key, sid, detail, current=current)
        if current(db):
            if bridge.set_state(db, key, state, detail, session=sid) and message.get("failed"):
                bridge.record_error(db, key, detail)
        else:
            event_log.noted(skipped="turn")
    if message.get("prompt"):
        bridge.checkpoints.boundary(bridge, key)
