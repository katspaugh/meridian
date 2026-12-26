"""Actions outside Meridian, stored before they run, so that none is done twice: calls of `meridian call effects`."""
import json
import sqlite3
import time

import core_client
import workstream_log

# Longer than `meridian` waits for another process and then for gh or Linear, so that it is not killed in between.
TIMEOUT = 420
LOOK_AGAIN = 60


def plain(value):
    """`value` with half surrogate pairs replaced, which JSON for Rust cannot hold."""
    text = json.dumps(value, ensure_ascii=False)
    return json.loads(text.encode("utf-16", "surrogatepass").decode("utf-16", "replace"))


def run(bridge, kind, key, stream, payload, linear=None):
    """Do an action once and return its result. `key` names this one intended action. Never call it while a transaction
    that has written is open. `linear` is {key, url}; it goes through stdin and is not stored."""
    return core_client.call(bridge.ROOT, "effects", "run", TIMEOUT, key=kind + ":" + key, kind=kind, stream=stream,
                            payload=plain(payload), **({"linear": linear} if linear else {}))


def begin(bridge, key, stream, agent, lock, **about):
    """Record that a message is about to be typed, with the terminal's `lock` file held. False: it was typed before, or
    may have been, so it must not be typed again."""
    return core_client.call(bridge.ROOT, "effects", "begin", key="agent-message:" + key, stream=stream,
                            payload=dict(about, agent=agent, lock=lock))["state"] == "running"


def finish(bridge, key, state):
    """Record how the typing ended: done, unknown, or, when nothing was typed, failed or dismissed."""
    try:
        core_client.call(bridge.ROOT, "effects", "finish", key="agent-message:" + key, state=state)
    except (ValueError, core_client.subprocess.TimeoutExpired) as error:
        # Without this record it becomes unknown, and the owner is told.
        workstream_log.error(f"typed message not recorded as {state} type={type(error).__name__}")


def rows(db, query, *values):
    """Rows of the effects table, which is not there before the first action."""
    try:
        return db.execute(query, values).fetchall()
    except sqlite3.OperationalError as error:
        if "no such table: effects" in str(error):
            return []
        raise


def messages(db, prefix):
    """(state, what `begin` was told) of the messages whose key starts with `prefix`."""
    prefix = "agent-message:" + prefix
    return [(state, json.loads(payload)) for state, payload in rows(
        db, "SELECT state,payload FROM effects WHERE key>=? AND key<?", prefix, prefix + "\U0010ffff")]


def message(db, key):
    """What `begin` was told when the message `key` was typed."""
    (payload,), = rows(db, "SELECT payload FROM effects WHERE key=?", "agent-message:" + key)
    return json.loads(payload)


def shown(root, db):
    """What failed or may have been done, as one plain line each, by workstream."""
    result = {}
    if rows(db, "SELECT 1 FROM effects WHERE state IN ('failed','unknown') LIMIT 1"):
        try:
            found = core_client.call(root, "effects", "unfinished", 10)
        except (ValueError, core_client.subprocess.TimeoutExpired) as error:
            workstream_log.record(f"unfinished actions not read type={type(error).__name__}")
            found = []  # The list of workstreams must not depend on it.
        for row in found:
            result.setdefault(row["stream"], []).append(dict(key=row["key"], line=row["line"]))
    return result


def dismiss(root, key):
    core_client.call(root, "effects", "dismiss", key=key)


def left(db):
    """Kinds of the actions that `resume` in lib.rs would look at: a killed process may have left them, or they may be
    resolved outside by now. Checked here first, because there is almost never one."""
    return {kind for kind, in rows(db, """SELECT DISTINCT kind FROM effects WHERE state IN ('stored','running')
        OR state IN ('failed','unknown') AND kind NOT IN ('agent-message','linear-attachment') AND updated<?""",
                                   time.time() - LOOK_AGAIN)}


def due(db):
    import linear_workstreams
    return bool(left(db) or linear_workstreams.unnoted(db))


def resume(bridge):
    """Look what became of the actions that killed processes left. It can take minutes, and it may be killed itself."""
    import linear_workstreams
    import manager_comments
    db = bridge.database()
    try:
        kinds = left(db)
        if kinds:
            key = manager_comments.linear_token() if any(kind.startswith("linear-") for kind in kinds) else ""
            core_client.call(bridge.ROOT, "effects", "resume", TIMEOUT,
                             **({"linear": dict(key=key, url=linear_workstreams.ENDPOINT)} if key else {}))
        linear_workstreams.posted(db)
        db.commit()
    finally:
        db.close()
