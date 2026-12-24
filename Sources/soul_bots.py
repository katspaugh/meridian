"""Role identities, independent worker schedules and the sidebar's workstream associations."""
import json
import time

from generated_states import State
import workstream_review

import bot_profiles
import retro
import manager
import manager_comments as comments
import manager_reviews as reviews
import manager_store as store


def settings_profiles(root, deleted=()):
    profiles = bot_profiles.catalog(root)
    profiles["manager"].update(intervalSeconds=manager.SWEEP_INTERVAL,
                               routineIntervalSeconds=manager.ROUTINE_SWEEP_INTERVAL)
    for bot in ("scout", "reviews"):
        profiles[bot]["intervalSeconds"] = comments.INTERVAL
    return [profile for bot, profile in profiles.items() if bot not in deleted]


def watching(bridge, bot):
    with manager.transaction(bridge) as db:
        return store.watch_preference(db, bot, bridge.ROOT)


def last_activity(root, db, bot, last_run, state):
    times = [last_run or 0]
    for items in (state["events"], state["asks"]):
        times.extend(item["time"] for item in items if item["bot"] == bot)
    if bot == "manager":
        times.append(state["briefingTime"] or 0)
        for items in (state["messages"], state["chat"]):
            times.extend(item["time"] for item in items)
    folder = bot_profiles.chat_folder(root, bot)
    key = bot + "_last_activity"
    previous = manager._number(store.setting(db, key))
    try:
        if folder.is_dir():
            transcript = bot_profiles.chat_transcript(folder, bot_profiles.chat_session_id(folder))
            if transcript:
                times.append(transcript.stat().st_mtime)
            # Codex conversations are found by scanning, so only when Codex runs the bots.
            if manager.brain.bot_agent(root) == "codex":
                scan_key = bot + "_codex_scan"
                try:
                    scan = json.loads(store.setting(db, scan_key) or "{}")
                except ValueError:
                    scan = {}
                scan = scan if isinstance(scan, dict) else {}
                codex = bot_profiles.codex_activity(folder, scan)
                store.set_setting(db, scan_key, json.dumps(scan))
                if codex:
                    times.append(codex)
    except OSError:
        pass  # The transcript may have moved or become inaccessible during refresh.

    # A dismissed question or an event leaving the recent history is still activity.
    latest = max(times)
    if latest <= previous:
        return previous or None
    # Another refresh may have observed newer activity since the read above.
    db.execute("""INSERT INTO manager_settings (key, value) VALUES (?, ?)
                  ON CONFLICT(key) DO UPDATE SET value = excluded.value
                  WHERE CAST(manager_settings.value AS REAL) < CAST(excluded.value AS REAL)""",
               (key, str(latest)))
    return manager._number(store.setting(db, key))


def statuses(bridge, db, rows, state):
    active = [r for r in rows if r.get("state") != State.DONE]
    owned = {s for s, in db.execute(reviews.STREAMS)}
    review_ids = owned.union(s for s, in db.execute("SELECT stream FROM review_requests WHERE closed=0 AND active=1"))
    linked = [r for r in active if r["id"] not in owned and
              any(comments.identity(link.get("url")) for link in r.get("links", []))]
    related = {"manager": active, "scout": linked, "reviews": [r for r in active if r["id"] in review_ids]}
    providers = {"manager": (), "scout": ("github", "conflicts", "linear"), "reviews": ("reviews",)}
    result = []
    for bot, profile in bot_profiles.catalog(bridge.ROOT, store.deleted_bots(db)).items():
        name = profile["name"]
        enabled = not store.paused(db, bot, bridge.ROOT, on_demand=profile.get("frequency") == "onDemand")
        if bot == "reviewer":
            streams = [r for r in active if r.get("reviewHistory")]
            pending = any(run["status"] in workstream_review.ACTIVE or run["awaitingDelivery"]
                          for stream in streams for run in stream["reviewHistory"])
            last = db.execute("SELECT MAX(created) FROM workstream_reviews").fetchone()[0]
            poll = manager._number(store.setting(db, "reviewer_poll_time"))
            result.append(dict(id=bot, name=name, description=bot_profiles.ROLES[bot][1], hasWorker=True, enabled=enabled,
                               due=bool(pending) and enabled and time.time()-poll >= 5,
                               lastRun=last, errors=[], streams=[r["id"] for r in streams]))
            continue
        if bot == "retro":
            error = store.setting(db, "retro_error")
            result.append(dict(id=bot, name=name, description=bot_profiles.ROLES[bot][1], hasWorker=True, enabled=enabled,
                               due=retro.due(db, time.time()), lastRun=retro.number(store.setting(db, "retro_last_run")) or None,
                               errors=[error] if error else [], streams=[]))
            continue
        if bot not in bot_profiles.ROLES:
            interval = bot_profiles.FREQUENCIES[profile["frequency"]]
            last = manager._number(store.setting(db, bot + "_poll_time"))
            error = store.setting(db, bot + "_error") if interval else None
            result.append(dict(id=bot, name=name, description=profile["prompt"], hasWorker=bool(interval), enabled=enabled,
                               due=bool(interval) and enabled and time.time() - last >= interval,
                               lastRun=last or None, errors=[error] if error else [], streams=[]))
            continue
        description = bot_profiles.ROLES[bot][1]
        key = "sweep_time" if bot == "manager" else bot + "_poll_time"
        last = manager._number(store.setting(db, key))
        due = state["sweepDue"] if bot == "manager" else time.time() - last >= comments.INTERVAL
        errors = ([manager.brain.consult_error(bridge.ROOT)] if bot == "manager" else
                  [store.setting(db, "comments_error_" + p) for p in providers[bot]])
        result.append(dict(id=bot, name=name, description=description, hasWorker=True, enabled=enabled,
                           due=due and enabled, lastRun=last or None,
                           errors=[e for e in errors if e], streams=[r["id"] for r in related[bot]]))
    for status in result:
        status["lastActivity"] = last_activity(bridge.ROOT, db, status["id"], status["lastRun"], state)
    return result


def run(bridge, bot, manual=False, exclude=None):
    if bot not in bot_profiles.ROLES and not bot_profiles.CUSTOM_ID.fullmatch(bot):
        raise ValueError("Unknown bot.")
    with manager.try_lock(bridge, bot + ".worker") as acquired:
        if not acquired:
            return
        if bot not in bot_profiles.ROLES:
            profile = bot_profiles.get(bridge.ROOT, bot)
            interval = bot_profiles.FREQUENCIES[profile["frequency"]]
            if not interval:
                raise ValueError("This bot has no background worker.")
            with manager.transaction(bridge) as db:
                key = bot + "_poll_time"
                now = time.time()
                if store.paused(db, bot) or (not manual and now - manager._number(store.setting(db, key)) < interval):
                    return
                store.set_setting(db, key, str(now))
            try:
                summary = bridge.run_custom_bot(profile)
                error = ""
            except (OSError, ValueError, TimeoutError) as exc:
                error = str(exc)
                summary = error
            with manager.transaction(bridge) as db:
                store.set_setting(db, bot + "_error", error)
                store.record_event(db, "", "", "custom", "unavailable" if error else "completed", summary, {"bot": bot})
            return
        if bot == "reviewer":
            with manager.transaction(bridge) as db:
                store.set_setting(db, "reviewer_poll_time", str(time.time()))
            return workstream_review.tick(bridge)
        if bot == "retro":
            return retro.run(bridge, manual)
        if bot == "manager":
            with manager.transaction(bridge) as db:
                if store.is_deleted(db, bot) or (not manual and store.paused(db)):
                    return
            return manager.sweep(bridge, exclude)
        with manager.transaction(bridge) as db:
            if store.paused(db, bot, bridge.ROOT):
                return
            key = bot + "_poll_time"
            last = manager._number(store.setting(db, key))
            if not manual and time.time() - last < comments.INTERVAL:
                return
            store.set_setting(db, key, str(time.time()))
        import substreams
        with bridge.bridge_lock():
            rows = substreams.managed(bridge.streams())
        args = (bridge, rows, manager.transaction, manager.brain, manager.untrusted, manager._act_one, exclude)
        if bot == "scout":
            comments.watch(*args)
        else:
            reviews.poll(bridge, rows, manager.transaction)
            comments.follow_up(*args, review_only=True)
