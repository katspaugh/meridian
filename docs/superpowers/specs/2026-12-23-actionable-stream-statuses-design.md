# Actionable workstream statuses

Status: direction set by the owner's request on 2026-12-23. The table and the rule for older tasks were settled with
Meridian's manager; the owner can still change both.

## Why

A status should tell the owner what the workstream needs from them. On 40 open workstreams, 15 said "Needs input" but
only 4 had a question; 4 had stopped with an error and 7 were idle after Meridian's reviewer left findings. 19 said
"Blocked", many of them only waiting for a pull request review.

## Statuses

The sidebar shows the first that applies. `StreamStatus` (`Sources/StreamStatus.swift`) is the only place that decides.

| Status | When | Click opens |
|---|---|---|
| Needs input | an agent asked a question or waits for permission | its terminal |
| Agent error | an agent stopped with an error or hit a limit | its terminal |
| Working | an agent, reviewer or sub-workstream is working | the workstream |
| Action needed | a blocked task waits for the owner | the task |
| PR needs fixes | the owner's PR has requested changes, a conflict or failed checks | the PR |
| Ready to merge | the PR is approved, mergeable and its checks passed | the PR |
| PR in review | an open PR waits for review | the PR |
| Draft PR | only a draft is open | the PR |
| Waiting | a blocked task waits for something else, or an approved PR for its checks | the task or PR |
| Ready to complete | all tasks are closed and all PRs resolved | Mark complete |
| Idle | the agent finished and has no instructions | the workstream |

Orange means the owner is needed: Needs input, Agent error and Action needed. A parent takes a sub-workstream's orange
status when it ranks above its own. Without any of the above, a stopped terminal shows Offline or Queued, and an
answered question shows Answered.

## Decisions

- The bridge keeps its raw states, since many modules branch on "Needs you". It adds three facts: `failed` on a
  terminal, `waitingOn` on a task and `approved` on a pull request.
- Agents record who a blocked task waits on: `waiting_on=owner` or `waiting_on=other`.
- Older tasks have no such field. Only an action that opens with a clear instruction to the owner ("Approve run…",
  "Tell the agent…") counts as Action needed. Anything unclear shows the PR's status, or Waiting without one.
- Reviewer findings stay in the inspector and no longer count as a request to the owner.

## Approaches

- **One derived status in the app (chosen).** PR data already lives there.
- New raw states in the bridge: touches every module that branches on state, and the bridge has no PR data.
- Relabelling only: "Blocked" cannot become "PR in review" without looking at the PR.

## Known limit

Any linked PR counts, including one that belongs to other work and was only mentioned in the conversation.
