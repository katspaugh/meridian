// Generated from core/crates/proto/src/state.rs by `cargo run -p meridian-proto --bin generate`. Do not edit.

// What a terminal, a subagent or a workstream is doing. `activity.state`, `agents.state` and
// `codex_children.state` hold these words, and the bridge's rows carry them.
export const State = Object.freeze({
  NEEDS_YOU: "Needs you",
  WORKING: "Working",
  READY: "Ready",
  REVIEW: "Review",
  OFFLINE: "Offline",
  QUEUED: "Queued",
  ANSWERED: "Answered",
  DONE: "Done",
  FINISHED: "Finished",
  RECORDED: "Recorded",
})

// Why a terminal needs the owner, or what Meridian does for it meanwhile. Stored in `activity_reasons`, and valid
// only while the terminal's detail is still the one it was written with.
export const Reason = Object.freeze({
  QUESTION: "question",
  PERMISSION: "permission",
  ERROR: "error",
  LIMIT: "limit",
  REVIEWING: "reviewing",
})

// How far one reviewer of a workstream review got (`workstream_reviewers.status`), and the review's overall stage.
export const ReviewStatus = Object.freeze({
  QUEUED: "Queued",
  REVIEWING: "Reviewing",
  PASSED: "Passed",
  CHANGES_REQUESTED: "Changes requested",
  FAILED: "Failed",
  INCOMPLETE: "Incomplete",
  PREVIOUS_REVISION: "Previous revision",
})

// What a pull request needs from its author, as the bridge reads it from GitHub.
export const PullAttention = Object.freeze({
  CHANGES_REQUESTED: "Changes requested",
  MERGE_CONFLICT: "Merge conflict",
})
