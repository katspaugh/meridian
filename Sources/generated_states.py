"""Generated from core/crates/proto/src/state.rs by `cargo run -p meridian-proto --bin generate`. Do not edit."""


class State(str):
    """What a terminal, a subagent or a workstream is doing. `activity.state`, `agents.state` and
    `codex_children.state` hold these words, and the bridge's rows carry them."""
    NEEDS_YOU = "Needs you"
    WORKING = "Working"
    READY = "Ready"
    REVIEW = "Review"
    OFFLINE = "Offline"
    QUEUED = "Queued"
    ANSWERED = "Answered"
    DONE = "Done"
    FINISHED = "Finished"
    RECORDED = "Recorded"


class Reason(str):
    """Why a terminal needs the owner, or what Meridian does for it meanwhile. Stored in `activity_reasons`, and valid
    only while the terminal's detail is still the one it was written with."""
    QUESTION = "question"
    PERMISSION = "permission"
    ERROR = "error"
    LIMIT = "limit"
    REVIEWING = "reviewing"


class ReviewStatus(str):
    """How far one reviewer of a workstream review got (`workstream_reviewers.status`), and the review's overall stage."""
    QUEUED = "Queued"
    REVIEWING = "Reviewing"
    PASSED = "Passed"
    CHANGES_REQUESTED = "Changes requested"
    FAILED = "Failed"
    INCOMPLETE = "Incomplete"
    PREVIOUS_REVISION = "Previous revision"


class PullAttention(str):
    """What a pull request needs from its author, as the bridge reads it from GitHub."""
    CHANGES_REQUESTED = "Changes requested"
    MERGE_CONFLICT = "Merge conflict"


STATES = (State.NEEDS_YOU, State.WORKING, State.READY, State.REVIEW, State.OFFLINE, State.QUEUED, State.ANSWERED,
          State.DONE, State.FINISHED, State.RECORDED)
REASONS = (Reason.QUESTION, Reason.PERMISSION, Reason.ERROR, Reason.LIMIT, Reason.REVIEWING)
REVIEW_STATUSES = (ReviewStatus.QUEUED, ReviewStatus.REVIEWING, ReviewStatus.PASSED, ReviewStatus.CHANGES_REQUESTED,
                   ReviewStatus.FAILED, ReviewStatus.INCOMPLETE, ReviewStatus.PREVIOUS_REVISION)
PULL_ATTENTION = (PullAttention.CHANGES_REQUESTED, PullAttention.MERGE_CONFLICT)
