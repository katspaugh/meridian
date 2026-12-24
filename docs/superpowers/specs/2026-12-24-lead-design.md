# From Manager to Lead: design

Date: 2026-12-24. Status: approved by the owner. Builder check done; its answers are folded in and listed under "Builder's calls".

Builds on the workstream manager (`2026-11-10-workstream-manager-design.md`), the proactive manager (`2026-11-10-proactive-manager-design.md`), sub-workstreams (`2026-12-07-sub-workstreams-design.md`) and the ready-to-merge signal (`2026-12-11-ready-to-merge-and-retro-successes-design.md`). They still hold, except where "Earlier decisions this changes" says otherwise.

## Why

The owner wants Manager to be "more like a Lead: accountable, proactive and with a sense of ownership e2e".

What happens today, from the owner's own Meridian data:

- **It forgets.** `manager.sweep()` gives the model the current workstreams, project rules and the owner's prompts. It does not give it the last briefing, its own open questions, or what became of the messages it sent. It asked for an approval on PR 2771 43 times in under three days, reworded each time, and has been asking about PR 2543 since 12 December.
- **It cannot act.** A sweep can only message an agent or restart a terminal.
- **It does not hear standing instructions.** Sweeps read `manager/notes.md`, which does not exist. Home Chat is told to read that file, never to write it. The owner's instruction of 10 December never to post empty reviews sits in Claude's private memory for Home Chat, where sweeps cannot see it.
- **So the owner does the Lead's job.** In Home Chat they ask for progress since yesterday, point out idle workstreams, and ask it to ping Maqsood on pull requests that have waited more than a day.

## What the owner decided

- The role: a Lead that is accountable, proactive and owns work end to end.
- It may do all three of these without asking: start and run workstreams; ping people, update Linear and rerun CI; merge a pull request that is approved, green and free of conflicts and change requests.
- Approvals and releases stay with the owner.
- Approach 1 below: a ledger of commitments, with the app checking and carrying out each action.
- Manager is called Lead in the UI.

Shown to the owner in the conversation, and not objected to: the span of ownership (from a ticket assigned to them to a checked result in main), the order of the three stages, and the ready card staying in repositories where nobody else can approve.

## Goals

1. Every active workstream with unfinished work has one commitment that says what done means, what it waits for, what happens next and when Lead looks again.
2. The owner is asked each question once. It comes back only when the facts change.
3. Every message Lead sends has a follow-up: it knows whether the message worked, and tries something else if it did not.
4. An approved, green pull request is merged within 10 minutes while Meridian is open, and Lead then checks the result on main.
5. A pull request waiting on a reviewer for more than a day gets one polite ping without the owner noticing it first.
6. What the owner tells Lead in Home Chat holds in every later sweep.

## Non-goals

- Releases, tags, production deploys, App Store or TestFlight steps. Lead prepares and asks.
- Approving anything: pull requests, or CI runs that wait for an environment approval.
- Marking a workstream complete. That stays the owner's.
- Merging into branches other than the repository's default branch.
- Webhooks or a server. Meridian polls while it is open, and does nothing while the Mac sleeps.
- Event triggers for custom bots, Dependabot, Sentry or PostHog. They can later feed the ledger.

## Anti-goals

- **Spam in the owner's name.** The PR 2771 loop with pings switched on would be 43 comments to a colleague. Repeats are prevented in code, never by a prompt.
- **A merge the owner would not have made.** When any fact is missing or unclear, Lead does not merge.
- **A silent Lead.** Every action is visible with its reason and result.
- **A second task list.** The ledger holds outcomes, one per workstream. Beads keeps the tasks.
- **A nag.** "Later" still means not until something changes.

## Approaches considered

1. **Ledger plus actions carried out by the app (chosen).** The model reads the ledger and proposes; code checks the conditions, removes repeats and acts. Memory is reliable and the merge conditions cannot be talked around. Each new kind of action needs code.
2. **Home Chat becomes the Lead.** One long-lived agent with its own tools, woken by events. More flexible and less code. But its context is compacted, which loses promises, auto mode has already blocked it, and the merge conditions would live only in a prompt.
3. **Workstream agents do it all.** Lead only asks them to ping and merge. Simplest, but work stalls again when the agent is busy, offline or finished.

## The ledger

Two new tables in `activity.sqlite`, in a new module `lead.py` with its own `initialize`.

**`lead_commitments`**, one row per workstream:

| Field | Meaning |
|---|---|
| `stream`, `project` | The workstream and repository. `stream` is empty for a ticket not yet started. |
| `subject` | The Linear issue URL, or else the pull request's. A row covers every pull request the owner wrote in that workstream. |
| `outcome` | What done means, in one sentence. |
| `waiting_on` | `agent`, `owner`, `reviewer`, `ci`, `other` or `nobody`. |
| `waiting_for` | A short phrase: "approval on PR 2771". |
| `next_step` | What Lead does when the wait ends. |
| `check_at` | When Lead looks again. Never empty on an open row. |
| `holder` | `lead`, or `owner` after **I'll take it**. |
| `hold` | Why Lead must not merge or ping yet, if so. Set by the model or the owner, shown in the list, cleared by the owner or by the reason ending. |
| `state`, `result` | Open, done or dropped, and how it ended. |

**`lead_actions`**, one row per thing Lead does: commitment, kind, target, a unique `key`, state (`started`, `done`, `failed`, `unclear`), text, reason, what it should lead to, when to check that, and what was found.

**Who writes.** The app creates a row for every active workstream, except questions and sub-workstreams, whose parent's row covers them. Review workstreams get a row too, with the outcome "your review is submitted": PR 2771 is one. Lead asks and follows up there, but never pings or merges. The app sets facts it can check: pull request state, checks, approvals. The model sets `outcome`, `waiting_for`, `next_step` and `check_at` through its structured reply. The app rejects unknown ids and dates more than 7 days away.

**Closing.** A row closes when its result is checked, when its workstream is completed, or when the owner drops it. The model cannot close a row whose pull request is still open. A done row opens again when the workstream gets new work: a prompt from the owner, a new pull request, or being reopened. A dropped row stays dropped until **Give back to Lead**. Only open rows count towards limits.

**What the model sees.** Sweeps, stop reviews and Home Chat all get the open rows, their open questions with the date first asked, and recent actions with results. A sweep also gets the previous briefing, so it can say what changed.

## Questions: asked once

- A question belongs to a commitment and has a kind: `approve`, `choose`, `access`, `do` or `other`.
- Lead sees every open and put-off question with its id and the date first asked. It repeats one by its id, never as a new question.
- In code, a commitment has at most one open question of each kind and pull request. A second one is not shown, and is logged under activity as waiting for the first. Rewording changes nothing and notifies nobody. The card shows "Asked 2 days ago".
- **Dismiss** means "seen, not now". The question returns only when the app itself sees a new fact: for an approval, a new review request to the owner, or changes requested and then answered. A push alone, or Lead editing its own row, is not a new fact.
- A question closes when the app sees its condition met, or when the owner dismisses it or prompts that agent. If the next stop review finds the prompt did not answer it, Lead may ask once more.
- An agent running another tool no longer closes a question. Questions tied to a dialog on a terminal's screen keep today's behaviour.

## Following up

- Each message to an agent records what it should lead to and a check time: 15 minutes by default, or the model's choice.
- At that time the app reports facts: whether the agent took a turn, whether the head commit moved, whether the task changed.
- If nothing moved, Lead must do something different: another message, a restart, or one question to the owner. The limit of three pushes without an owner prompt stays.
- An idle workstream with open tasks and no wait recorded counts as due now.

A sweep becomes due when any `check_at` passes, as well as for today's reasons. Sweeps started by `check_at` are at least 10 minutes apart, to protect the subscription quota.

## Actions

The model proposes starting workstreams, Linear comments and CI reruns. Merges, pings and Linear statuses follow from facts, so the app starts them itself when their conditions hold, without waiting for a sweep; the model can only stop one with a `hold` and a reason. In both cases the bridge, in this order: checks the switch for that kind and the pause; reads the current facts from GitHub or Linear, not from a cache; checks the conditions; saves the action row with its unique key; acts; reads back the result. An action whose reply was lost is `unclear`: the bridge looks for its effect before anything else and never blindly repeats it.

| Action | Conditions | At most |
|---|---|---|
| Start a workstream | Linear ticket assigned to the owner, in a started or unstarted state, not backlog or triage; no workstream has it, checked under `bridge.lock` with fresh Beads data; a known checkout for that Linear team | 3 active workstreams started by Lead; highest priority first |
| Ping a reviewer | The owner's own open, non-draft pull request; checks green; a person was asked to review and has not, or reviewed and we have since answered; nothing unanswered on our side; more than 24 hours since our last change or reply, not counting weekends | Once per reviewer and pull request every 2 working days, and 10 a day in total |
| Comment on Linear | The commitment's own issue; there is new information | One per issue a day |
| Change a Linear status | The commitment's own issue; forward only, to a started or completed state. Completed only after the result is checked | Once per state |
| Rerun CI | Failed jobs of a pull request run on its current head, never runs on main or tags | Once per run; a second failure goes to the agent |
| Merge | See below | Once per head commit |

- **Pings use fixed text,** with only the name, the pull request and what was addressed filled in: "@name, the earlier comments are addressed and CI is green. Could you take another look when you have time?" The model does not write it. That text is for someone who already reviewed, and comes with GitHub's own re-request for review. Someone who has not reviewed yet gets: "@name, this is ready for your review and CI is green. Could you take a look when you have time?" If nobody was asked to review, Lead asks the owner once whom to ask.
- **Linear comments are written by the model,** up to 600 characters. Links may only be ones already on the commitment, and nobody is mentioned. Linear syncs to Slack, so the prompt forbids patient data and quoting logs.
- **Nothing is posted that only says there is nothing to say.** This is the owner's rule of 10 December.
- Actions use the owner's GitHub CLI sign-in and Meridian's own Linear key, so they appear under the owner's name.
- A new workstream takes its checkout from existing workstreams of the same Linear team. If there is none, Lead asks once and remembers the answer.
- Agents in workstreams still cannot use these commands or the Linear key (see "Standing instructions").

## Merging

The bridge merges, never an agent and never the model. It uses `gh pr merge --match-head-commit HEAD` with the repository's allowed method, squash first, and never `--admin`. GitHub then refuses if anything was pushed after the check. The code follows `substreams.merge`.

All of these must be true, read fresh at that moment:

- The pull request is open, not a draft, written by the owner, and targets the default branch. Its branch is the one checked out in the commitment's worktree, whose HEAD is the pull request's head with nothing uncommitted. A link alone is not enough: agents' output also links pull requests from other workstreams.
- GitHub's review decision is Approved, and at least one approval is by a person other than the author, on the current head commit.
- At least one check exists, and all have finished without a failure. `via-monorepo` has no required checks, so GitHub would not stop a red merge.
- GitHub reports it mergeable, with no change requests and no unresolved review threads started by a person.
- Every gate of today's ready card passes (`manager.ready_note`): no agent working, and no Meridian review running or undelivered. A person's approval of this exact commit is enough where Reviewer did not look at it, or the code changed after it did.
- The holder is `lead`, there is no hold, Lead is not paused, and merging is switched on.

The app checks this after each poll of the pull requests, so a merge does not wait for a sweep or the model.

If the only thing missing is an approval on the newest commit, or nobody else can approve in that repository, the owner gets today's ready card. In the `meridian` repository this is always the case.

A sub-workstream's pull request is still merged by its parent. An epic pull request to the default branch follows the rules above, so Lead may merge it.

**After the merge.** The commitment stays open. Lead watches the runs on the default branch for the merge commit. In `via-monorepo` that is the deploy to the shared QA environment; production needs a tag. When they pass and no other pull request of the row is open, Lead closes the row and updates the Linear issue. The same check follows a merge made through the ready card. When they fail, it tells the workstream's agent, with the failing run, and tells the owner. It never reverts by itself. For mobile work, Lead then asks the owner for the tester build, because that needs a tag.

## Standing instructions

- A new bridge command, `lead-remember TEXT`, appends to `manager/notes.md`, which every consult already reads. Each saved line also appears under activity. Home Chat is told to use it when the owner states a lasting preference, and to say what it saved.
- The bridge accepts Lead's commands only from the app, or from a process running under Home Chat's own terminal. It checks the parent processes, not the environment, which an agent can change.
- Home Chat reads and changes the ledger with `lead-commitments` and `lead-commitment ID …`, and asks for actions with `lead-do KIND ID`, so the same conditions and limits apply there. Home Chat can still run `gh` itself with the owner's permission settings. Its prompt tells it not to do so for these actions; code does not prevent it.
- On the owner's Mac, the empty-review rule is copied into `notes.md` at install.

## What the owner sees

Beside Home Chat, above the activity list:

```
NEEDS YOU · 2
  PR 2771   Approve it on GitHub             asked 2 days ago
  PR 2535   How much of the prompt edit stays?   asked today
LEAD IS ON IT · 3
  PR 2808   Merging once checks finish       next look 11:20
WAITING ON OTHERS · 4
  PR 2745   Maqsood's review, pinged today   next look Mon
DONE THIS WEEK · 6
```

- A row opens its workstream. Its menu has **I'll take it** (Lead stops acting on it, and still shows it), **Give back to Lead** and **Drop**.
- The briefing gets shorter: what changed since the last one, then what needs the owner. The list carries the rest.
- Each outward action appears under **Decisions and activity** with its link and reason. A merge also sends one macOS notification.
- **Settings → Bots → Lead** has three switches: **Start workstreams**, **Ping reviewers, update Linear and rerun CI**, and **Merge approved pull requests**. Meridian is public, so they are off by default for everyone. On the owner's Mac they are turned on as each stage is installed, because the owner has already agreed.
- The existing switch still pauses everything.

## The rename

First commit of stage 1. The UI says **Lead** wherever it says Manager today:

- The bot's name (`bot_profiles.ROLES`), which feeds the sidebar, Home Chat and the "From …" card; the fallback in `ManagerStore.swift`; the menu item, now **Lead Home Chat**.
- Messages that agents may repeat to the owner, in `substreams.py`, `linear_workstreams.py`, `streams.py` and `manager.py`.
- `docs/*.md`. The website text changes together with the checks in `scripts/probes/verify_site.py`.
- A saved custom bot already named "Lead" keeps working. The rename must not make the bot list fail.

Kept: the bot id `manager`, file, table and command names, the `manager/` data folder, and **⇧⌘M**. Renaming those would risk stored data and running terminals and show the owner nothing. "Updates for the manager" in the inspector means a parent workstream, not this bot, so it becomes "updates for the parent". Existing screenshots keep the old name until they are retaken.

## Earlier decisions this changes

| Earlier | Now |
|---|---|
| Manager does not create workstreams | It may, within the limits above |
| "Do not post replies to external services"; "you never change anything yourself" (`manager_role.md`) | It asks the app for the listed actions. The model itself still has no write tools |
| Only the owner merges into main; nothing reaches main without the owner | Lead merges under the conditions above, on the owner's standing decision of 24 December |
| The ready card is the end of Lead's part | It is the fallback when Lead may not merge |
| Any agent activity closes a question | Only for questions tied to a dialog on screen |

Unchanged: the guard in `substreams.py`, which stops agents in parent and sub-workstreams from merging into main.

## Stages

Each stage is its own pull request and is installed and used before the next.

1. **Rename and memory.** The rename, the ledger, questions asked once, follow-ups, standing instructions and the new list. No outward actions.
2. **Acting.** Starting workstreams, pings, Linear, CI reruns and two of the switches. The owner's **Urgent tickets** bot also starts workstreams for tickets, so the owner should switch it off then.
3. **Merging** and the check on main.

Another workstream is replacing the sidebar's polling and adding a schema module (`2026-12-23-live-state-design.md`). The ledger keeps its tables in its own `initialize` so that either can land first.

## How we know it works

- **Stage 1:** over two working days on the owner's Mac, no question is shown again without a new fact; every active workstream with unfinished work has a row with a check time; an instruction given in Home Chat shows up in the next sweep's context. A probe script reports these from `activity.sqlite`.
- **Stage 2:** each action is run once for real, after a dry run that prints what it would do. Tests cover a lost reply, two sweeps at once, a paused Lead, a closed pull request, and the limits.
- **Stage 3:** tests cover each condition failing on its own, a push between check and merge, and a failure on main. The first real merge is made with the owner watching. Until then, merging is reported as unverified.

## Builder's calls

Mine, open to a veto. From the builder check: review workstreams get rows; merges and pings start from facts, not from the model; a merge needs the branch of that worktree; a ping also re-requests review; the parent-process check for Home Chat. From before it: the times and limits in the tables; no merging outside the default branch; environment approvals count as approvals and stay with the owner; pings carry no "sent by a bot" note; no automatic revert.

Left to the builder: table details, JSON shapes, exact wording, and the visual design of the list within the existing panel.
