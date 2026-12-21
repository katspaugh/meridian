"""One private OpenCode v2 server and resumable conversation per workstream terminal."""
import json
import os
from pathlib import Path
import sys
import uuid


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
    with bridge.database() as db:
        row = db.execute("SELECT session FROM activity WHERE id=?", (key,)).fetchone()
        resume = row and row[0]
        sid = resume or "ses_" + uuid.uuid4().hex
        bridge.manager_store.set_setting(db, "opencode_launch:" + key, launch)
        db.execute("INSERT OR REPLACE INTO activity VALUES (?,?,'Ready','Opening OpenCode.',NULL)", (key, sid))
    env.update(MERIDIAN_OC_LAUNCH=launch, MERIDIAN_OC_SESSION=sid, MERIDIAN_OC_BRIDGE=str(Path(bridge.__file__).resolve()),
               MERIDIAN_OC_PYTHON=sys.executable)
    args = ["opencode", "--standalone", "--session", sid]
    if prompt and not resume:
        args += ["--prompt", prompt]
    os.execvpe(args[0], args, env)


def event(bridge, key, sid, launch, message):
    def current(db):
        if bridge.manager_store.setting(db, "opencode_launch:" + key) != launch:
            return False
        return db.execute("""SELECT 1 FROM activity a JOIN workstream_terminals t ON a.id=t.id
            WHERE a.id=? AND a.session=? AND t.provider='opencode'
            AND NOT EXISTS (SELECT 1 FROM closed_terminals WHERE id=a.id)""", (key, sid)).fetchone()

    state, detail = message["state"], message["detail"]
    if state not in ("Working", "Needs you", "Ready", "Review") or not isinstance(detail, str):
        raise ValueError("Invalid OpenCode activity.")
    with bridge.database() as db:
        if not current(db):
            return
        if message.get("prompt"):
            bridge.manager_store.note_user_prompt(db, key, message["prompt"])
        if state == "Review":
            state, detail = bridge.capture_handoff(key, sid, detail, current=current)
        if current(db):
            db.execute("UPDATE activity SET state=?,detail=? WHERE id=? AND session=?", (state, detail, key, sid))
