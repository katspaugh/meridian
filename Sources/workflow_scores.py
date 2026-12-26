"""Workflow scores for the Workflow screen, computed in Rust, `core/crates/pipelines/src/scores.rs`, from local review,
stream and merge history. Their definitions are there."""
import time

import core_client
from generated_states import ReviewStatus
import pipeline_tracker as tracker
import workflow_data

ACTIVE = (ReviewStatus.QUEUED, ReviewStatus.REVIEWING)


def round_results(rounds):
    """"changes", "passed" or "incomplete" for each round, given the statuses of its reviewers."""
    return core_client.call("/", "pipelines", "outcomes", timeout=15, rounds=rounds) if rounds else []


def round_result(statuses):
    return round_results([statuses])[0]


def summary(bridge, period, project, now=None):
    issues = workflow_data.issues(bridge)
    with bridge.database() as db:
        return tracker.ask(db, "summary", timeout=60, period=period, project=project, issues=issues,
                           now=time.time() if now is None else now)
