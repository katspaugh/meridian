"""Workflow scores for the Workflow screen, computed from local review, stream and merge history.

Definitions follow docs/superpowers/specs/2026-12-08-workflow-view-design.md, section 2:
- A round's result is "changes" if any reviewer requested changes, "passed" if every reviewer passed, and
  otherwise "incomplete". Stale rounds (delivered=2) keep their result. A round still being reviewed is
  pending: it counts in `rounds` only.
- An episode is the run of complete rounds for one (stream, owner terminal), ending at the first passed round.
  Episodes are cut over the whole history, then belong to the period of their first complete round, so a pass
  in the period after a rejection before it is never a first pass.
- `handoffs` is the number of episodes: each is one piece of work handed to review, however many rounds it took.
"""
import json
from pathlib import Path
import time

import manager_reviews
import manager_store
import pipeline_tracker as tracker
import workflow_data

PERIODS = {"7d": 7 * 86400, "30d": 30 * 86400, "all": None}
ACTIVE = ("Queued", "Reviewing")
INTAKE = ("manual", "scout", "review_buddy", "question")


def round_result(statuses):
    if "Changes requested" in statuses:
        return "changes"
    if statuses and all(s == "Passed" for s in statuses):
        return "passed"
    return "incomplete"


def summary(bridge, period, project, now=None):
    if period not in PERIODS or not isinstance(project, str) or not project:
        raise ValueError("Use workflow-summary 7d|30d|all PROJECT|all.")
    now = time.time() if now is None else now
    since = None if PERIODS[period] is None else now - PERIODS[period]
    in_period = lambda moment: since is None or moment >= since

    # On a fresh data directory bd may print nothing, null or other non-list JSON, or exit non-zero (ValueError from the bridge's
    # run, OSError when bd cannot start). Each means no streams yet; review history still counts.
    try:
        issues = json.loads(bridge.bd("list", "--all", "--limit", "0", "--json") or "null") or []
    except (ValueError, OSError):
        issues = []
    if not isinstance(issues, list):
        issues = []
    parents = {i["id"]: i for i in issues if isinstance(i, dict) and "id" in i and not i.get("parent")
               and isinstance(i.get("metadata"), dict) and i["metadata"].get("folder")}
    with bridge.database() as db:
        review_buddy = {stream for stream, in db.execute(manager_reviews.STREAMS)}
        viewer = manager_store.setting(db, workflow_data.VIEWER, "")
        merged = workflow_data.merged_streams(db, since, viewer, review_buddy)
        # Streams deleted from Beads keep the project key the sidebar refresh last saved for them.
        saved = {key[len("project:"):]: value for key, value in
                 db.execute("SELECT key,value FROM manager_settings WHERE key LIKE 'project:%'")}
        rounds = db.execute("""SELECT r.id,r.stream,r.owner,r.created,r.implementer_provider,r.implementer_model,t.provider
            FROM workstream_reviews r LEFT JOIN workstream_terminals t ON t.id=r.owner ORDER BY r.created,r.id""").fetchall()
        # Scout's follow-ups: "tell" delivers feedback to an agent; "reopen" and "restart" resume a stream.
        feedback = db.execute("""SELECT stream,verdict,time FROM manager_events WHERE trigger='comments'
            AND verdict IN ('tell','reopen','restart')""").fetchall()
        statuses = {}
        for review, status in db.execute("SELECT review,status FROM workstream_reviewers ORDER BY rowid"):
            statuses.setdefault(review, []).append(status)

    projects = {key: manager_store.project_key(issue["metadata"]) for key, issue in parents.items()}
    project_of = lambda stream: projects.get(stream) or saved.get(stream, "")
    wanted = lambda stream: project == "all" or project_of(stream) == project

    intake = dict.fromkeys(INTAKE, 0)
    questions = dict(asked=0, answered=0, built=0)
    for key, issue in parents.items():
        if not wanted(key) or not in_period(tracker.timestamp(issue.get("created_at") or "")):
            continue
        if issue["metadata"].get("parentStream"):
            continue  # A sub-workstream splits up its parent's work; it is not new intake.
        origin = bridge.stream_origin(issue["metadata"], key in review_buddy)
        if origin == "from_question":
            questions["built"] += 1
        else:
            intake[origin if origin in intake else "manual"] += 1
        if origin == "question":
            questions["asked"] += 1
            questions["answered"] += issue.get("status") == "closed"

    follow_ups = [(stream, verdict) for stream, verdict, time in feedback if wanted(stream) and in_period(time or 0)]
    scout = dict(resumed=len({stream for stream, verdict in follow_ups if verdict != "tell"}),
                 delivered=sum(verdict == "tell" for _, verdict in follow_ups))

    review = dict(rounds=0, incomplete=0, episodes=0, first_pass=0, first_pass_rate=None, rounds_to_pass=0.0,
                  disagreements=0, changes_requested=0)
    episodes = {}
    finished = []
    for row_id, stream, owner, created, provider, model, owner_provider in rounds:
        found = statuses.get(row_id, [])
        result = round_result(found)
        pending = result != "changes" and any(s in ACTIVE for s in found)
        counted = wanted(stream) and in_period(created)
        if counted:
            review["rounds"] += 1
            review["changes_requested"] += result == "changes"
            review["incomplete"] += result == "incomplete" and not pending
            review["disagreements"] += result == "changes" and "Passed" in found
        if pending or result == "incomplete":
            continue
        episode = episodes.get((stream, owner))
        if episode is None:
            fallback = (parents.get(stream, {}).get("metadata") or {}).get("provider")
            episode = episodes[(stream, owner)] = dict(
                stream=stream, start=created, rounds=0, results=[],
                provider=provider or owner_provider or fallback or "unknown", model=model or "unknown")
        episode["rounds"] += 1
        episode["results"].append(result)
        if result == "passed":
            finished.append(episodes.pop((stream, owner)))
    finished.extend(episodes.values())

    by_provider, by_model = {}, {}
    passed_rounds = []
    for episode in finished:
        if not wanted(episode["stream"]) or not in_period(episode["start"]):
            continue
        first = episode["results"][0] == "passed"
        review["episodes"] += 1
        review["first_pass"] += first
        for bucket, name in ((by_provider, episode["provider"]), (by_model, episode["model"])):
            item = bucket.setdefault(name, dict(episodes=0, first_pass=0))
            item["episodes"] += 1
            item["first_pass"] += first
        if episode["results"][-1] == "passed":
            passed_rounds.append(episode["rounds"])
    if review["episodes"]:
        rate = review["first_pass"] / review["episodes"]
        review["first_pass_rate"] = round(rate, 2)
        headline = f"{round(rate * 100)}% pass first review"
    else:
        headline = "No reviews yet"
    if passed_rounds:
        review["rounds_to_pass"] = round(sum(passed_rounds) / len(passed_rounds), 2)

    keys = sorted({value for value in projects.values() if value}, key=lambda k: (Path(k).name.casefold(), k))
    return dict(period=period, project=project, projects=[dict(key=k, label=Path(k).name or k) for k in keys],
                headline=headline, intake=intake,
                implement=dict(handoffs=review["episodes"], by_provider=by_provider, by_model=by_model),
                review=review, merged=sum(1 for stream in merged if wanted(stream)), questions=questions,
                scout=scout)
