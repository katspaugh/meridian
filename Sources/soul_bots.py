"""Role identities, independent worker schedules and the sidebar's workstream associations."""
import time

import bot_profiles
import manager
import manager_comments as comments
import manager_reviews as reviews
import manager_store as store


def watching(bridge, bot):
    with manager.transaction(bridge) as db:
        return watch_enabled(bridge, db, bot)


def watch_enabled(bridge, db, bot):
    if bot == "reviews":
        value = store.setting(db, "watch_reviews")
        if value is not None:
            return value == "1"
    return manager.comments_enabled(bridge, db)


def statuses(bridge, db, rows, state):
    active = [r for r in rows if r.get("state") != "Done"]
    owned = {s for s, in db.execute(reviews.STREAMS)}
    review_ids = owned.union(s for s, in db.execute("SELECT stream FROM review_requests WHERE closed=0 AND active=1"))
    linked = [r for r in active if r["id"] not in owned and
              any(comments.identity(link.get("url")) for link in r.get("links", []))]
    related = {"manager": active, "scout": linked, "reviews": [r for r in active if r["id"] in review_ids]}
    providers = {"manager": (), "scout": ("github", "conflicts", "linear"), "reviews": ("reviews",)}
    result = []
    for bot, profile in bot_profiles.catalog(bridge.ROOT).items():
        name = profile["name"]
        if bot not in bot_profiles.ROLES:
            result.append(dict(id=bot, name=name, description="Home Chat", hasWorker=False, enabled=True,
                               due=False, lastRun=None, errors=[], streams=[]))
            continue
        description = bot_profiles.ROLES[bot][1]
        enabled = bot == "manager" or watch_enabled(bridge, db, bot)
        key = "sweep_time" if bot == "manager" else bot + "_poll_time"
        last = manager._number(store.setting(db, key))
        due = state["sweepDue"] if bot == "manager" else time.time() - last >= comments.INTERVAL
        errors = ([manager.brain.consult_error(bridge.ROOT)] if bot == "manager" else
                  [store.setting(db, "comments_error_" + p) for p in providers[bot]])
        result.append(dict(id=bot, name=name, description=description, hasWorker=True, enabled=enabled,
                           due=due and enabled and not state["paused"], lastRun=last or None,
                           errors=[e for e in errors if e], streams=[r["id"] for r in related[bot]]))
    return result


def run(bridge, bot, manual=False, exclude=None):
    if bot not in bot_profiles.ROLES:
        raise ValueError("This bot has no background worker.")
    with manager.try_lock(bridge, bot + ".worker") as acquired:
        if not acquired:
            return
        if bot == "manager":
            with manager.transaction(bridge) as db:
                if not manual and store.paused(db):
                    return
            return manager.sweep(bridge, exclude)
        with manager.transaction(bridge) as db:
            if not watch_enabled(bridge, db, bot):
                return
            key = bot + "_poll_time"
            last = manager._number(store.setting(db, key))
            if store.paused(db) or (not manual and time.time() - last < comments.INTERVAL):
                return
            store.set_setting(db, key, str(time.time()))
        with bridge.bridge_lock():
            rows = bridge.streams()
        args = (bridge, rows, manager.transaction, manager.brain, manager.untrusted, manager._act_one, exclude)
        if bot == "scout":
            comments.watch(*args)
        else:
            reviews.poll(bridge, rows, manager.transaction)
            comments.follow_up(*args, review_only=True)
