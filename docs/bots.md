# Using bots

[Back to the Meridian quickstart](../README.md)

Open **Bots** in the sidebar and select a bot. Lead, Scout, Review buddy and custom bots have a **Home Chat** that runs the bot agent and keeps its conversation between visits. Reviewer opens its workstream review overview. Read **Briefing** beside Lead’s chat or **Overview** beside Scout and Review buddy for questions and recent activity. The window title shows the bot’s last activity. Press **⌥⌘I** to show or hide the panel. Workstream agents can still be either Claude Code or Codex.

| Bot | When to open it |
| --- | --- |
| **Lead** | Get a briefing on active workstreams or respond to a decision. **⇧⌘M** opens Lead Home Chat from a workstream. |
| **Scout** | See where new GitHub or Linear feedback went, or pick a checkout for feedback Scout couldn’t route. |
| **Reviewer** | Inspect automatic Fable and Codex reviews on completed implementation handoffs. Each run has its own workstream terminal and conversation. |
| **Review buddy** | See incoming direct PR review requests and the workstreams reviewing them. |

Lead’s briefing lists what Lead looks after: one row for each active workstream. Questions and sub-workstreams get no row of their own.

- **Needs you**: Lead has a question, or the next step is yours. Click a row with a question to unfold its card.
- **Lead is on it** and **Waiting on others**: nothing for you to do. The row says what happens next and when Lead looks again.
- **Closed**: what finished in the last seven days, and what you dropped.

Lead asks each question once. A question in other words, or a new push, does not bring it back. **Dismiss** means “seen, not now”: a dismissed approval returns when your review is requested again. Another question about a pull request stays away until that pull request is merged or closed. Anything else can return after your next prompt in that workstream.

Use a row’s menu to take the work over with **I’ll take it**, and **Give back to Lead** to return it. **Drop** ends Lead’s part and moves the row to **Closed**, where **Give back to Lead** undoes it; the workstream itself stays.

To give Lead a lasting instruction, say it in Lead Home Chat, for example “never post empty reviews”. Lead saves it as one line in `manager/notes.md` in the Meridian data directory and reads it in every later assessment. Edit the file to change or remove a line.

Lead can message and restart agents in your workstreams. It does not write to GitHub or Linear, and it merges only when you press **Merge** on its card.

Expand **Other items blocked on you** and select a task to open its blocker. The **From Lead** card at the foot of the sidebar shows questions and suggested actions for the selected workstream, or for all workstreams when you open a bot chat. Lead asks you to merge a linked pull request only when CI is green, GitHub reports it mergeable with no conflicts or change requests, no agent in the workstream is working, and, if Reviewer reviewed the workstream, it passed or its findings went to the agent, and the pull request’s head commit holds exactly the worktree’s files. Reviewer looks at a change once, before its pull request opens, so the card says when the code changed after that review. Requested changes with no change since keep the card back. Files handed off as Local evidence or Attachments may stay uncommitted; a head pushed from elsewhere and not fetched into the worktree, any other uncommitted file, or a reviewed folder without a workstream branch keeps the card back. A workstream shows one ready card at a time; a second ready pull request waits and gets its own card and notification when the first card comes down, for example after **Later** on it. Lead sends a macOS notification once per pull request head, so once per push even when it later updates the card’s text, and withdraws the card while the pull request is not ready, for example after a new push, a failing check, or an edit that is not pushed yet. On the first check after upgrading, Lead once removes the old “checks passed. Merge it?” cards that carry a Merge button; an old card with only Open and Later can stay, because it cannot merge anything. Pull requests that are ready then get the new card and one notification each. Use **Refresh** in the briefing or **Run now** in a watcher’s overview for a manual check.

In the **Bots** sidebar, a calendar icon marks each bot that runs on a schedule. Use the switch beside a bot to resume or pause it. Leave Meridian open for background checks. The first check establishes a baseline. To try the workflow, use feedback or a review request that arrives after that check. Saved checkpoints and queued feedback survive restarts.

## Follow up on a comment with Scout

Turn on **Scout** in the sidebar and connect the service you use. [GitHub and Linear setup](integrations.md)

1. Open a workstream linked to a PR or Linear issue. When actionable feedback arrives, Scout matches the source link to a workstream on its next poll, about every five minutes. It can reopen a completed stream and restart an offline agent.
2. Switch away from the workstream to let Scout deliver the feedback once the agent is idle. If several streams share a link, Scout prefers an active one with an agent. Acknowledgements and resolved Linear threads are skipped.
3. For feedback without a match, open **Bots → Scout → Overview**. On the question card, click **View source** to read the original feedback. Connection errors also appear in the overview. Press **⌘N** and paste the issue or PR link to start a follow-up yourself.

Scout watches discussions, inline comments and review summaries on linked PRs, plus issues and PRs in your GitHub notifications. Access to notifications requires the `repo` or `notifications` scope. Polling leaves their read status intact. For Linear, Scout checks linked issues, issues you created or are assigned to, and comments mentioning your user ID, within the key’s read access.

Scout retires queued discussion when a PR closes or merges. A later reply from your GitHub account retires earlier feedback in the same inline thread. If delivery has to wait, Scout’s overview shows the reason and Scout retries other items in the queue.

To retire feedback manually, list pending IDs and pass the ones you want to retire to the bridge. Both commands print JSON.

```sh
bridge=/Applications/Meridian.app/Contents/Resources/streams.py
python3 "$bridge" scout-pending
python3 "$bridge" scout-retire COMMENT_ID
```

Scout also checks open PRs you authored for merge conflicts. When GitHub confirms a conflict, the agent receives instructions to merge the base into the PR branch, resolve the conflict, run tests, and push. Each conflicting head commit is sent once. A conflict that clears before delivery is dropped. If GitHub is still computing mergeability, the decision carries over to another poll.

For an unlinked conflict, Scout can start a PR workstream using a checkout and agent already known for that repository. If it needs a checkout, look for the PR in Scout’s overview.

## Route direct review requests to Review buddy

1. Connect the GitHub CLI account that receives the requests. Turn on **Review buddy** in the sidebar.
2. Open **Workflow**, select **Review buddy**, and add the repository with its existing local checkout under **Repositories and checkouts**, then click **Save**. The panel writes `review_requests` in `~/Library/Application Support/Meridian/manager/config.json` and keeps your other settings there. You can also edit the file by hand. Replace the example repository and path below with yours.

   ```json
   {
     "github_repositories": ["owner/repo"],
     "review_requests": {"owner/repo": "/Users/you/src/repo"}
   }
   ```

3. After the baseline check, a new review request addressed directly to you can open a Claude workstream at the PR head. Automatic reviews require a same-repository branch from an owner, member, or collaborator. Other direct requests appear as questions in Review buddy’s overview. Requests to a team are skipped.

The optional `github_repositories` list, **Watch only these GitHub repositories** in the panel, limits GitHub monitoring to the named repositories. Omit it to watch all repositories, or use an empty list to watch none. A repository mapped in `review_requests` must also be in scope.

The review agent loads your user Claude settings and skips project settings and hooks from the PR branch. Its prompt calls for a single **comment** review with inline feedback and excludes approving, requesting changes, merging, and pushing. The review posts with your GitHub CLI account. Read the permission prompt if Claude asks before posting.

If you already opened a workstream for the PR, Review buddy asks before starting a review there. It keeps general comment follow-ups out of its own review stream. Once the review is posted or the PR closes and the agent finishes its turn, Meridian closes the review stream. A repeat request can reopen it for the latest head.

## See and tune the workflow

![The Workflow screen with the Review panel open, using example data.](images/workflow.png)

Select **Workflow** above **Bots** in the sidebar. Its subtitle shows the share of implementations that passed their first review in the last 30 days, or **No reviews yet**. The graph shows how work moves through Meridian: intake from **⌘N**, Scout, and Review buddy, then **Implement**, **Review**, and **Merged**. The red arc counts rounds where reviewers requested changes. Questions from **⌘⇧N** go to the read-only **Researcher**, and **Build this** counts workstreams started from an answer. The dashed purple loop is **Retro**: it reads review findings and blockers and proposes **Standing rules**, which agents and reviewers both receive. Retro also reads workstreams whose review passed by round 2 and that have a merged PR authored by the viewer, regardless of who pressed Merge, and can propose rules from what they did well. Each success stays in Retro's input for 30 days after a run first reads it, so successes from different weeks can back one rule. Only new findings, blockers or successes start a Retro consult.

Choose **7 days**, **30 days**, or **All**, and a project, at the top. Click a node to open its settings and numbers on the right. Press **⌥⌘I** to hide or show the panel. A paused bot's node is dimmed.

| Node | What you can change |
| --- | --- |
| **Scout**, **Review buddy** | The bot's switch. Review buddy also edits its repositories and checkouts. |
| **Review** | The Fable and Codex reviewer switches, at least one on, and the Reviewer instructions. **Settings → Bots → Reviewer** links here. |
| **Ask a question**, **Researcher** | The default agent for questions and the Researcher instructions. **Restore default…** brings back the built-in text after you confirm. |
| **Retro** | The switch, the schedule (Weekly, Daily, or Off), how many change requests trigger an early run, and **Run now**. Retro runs on the bot agent chosen in **Settings → Bots → Bot agent**, like the other bots. |
| **Standing rules** | Each project's rules, which you can edit or delete, when each one applies, and Retro's pending proposals. |

A standing rule applies **Always** unless you give it a scope. Agents read a rule that always applies when a session starts and with each prompt. A scoped rule stays out of the session until it matters, and each session gets it once, then again only after its context is compacted, which drops the rule:

- **For certain files or commands**: when a tool call names a file that matches one of its globs, such as `Sources/*.swift`, or runs a command that matches one of its regular expressions, such as `git push`. Globs start at the repository root, `**` crosses folders, and a glob without `/` matches in any folder. The agent reads the rule right after that tool call, so it guides what comes next and does not stop the call itself.
- **At handoff**: when the agent hands off finished work. Meridian sends the handoff back once with the rule, and the review starts from the agent's next handoff.

Codex has no hooks for this, so Codex sessions start with every rule, and each scoped one says when it applies. Reviewers also read every rule that way.

Retro never changes anything on its own. A proposed rule shows its full text, rationale, and the reviews behind it. Retro can propose a scope when a finding concerns only certain files, commands, or the handoff; change it on the card before you save. Click **Save** to add the rule or **No** to reject it. A proposed change to the Reviewer instructions opens a line diff with **Apply** and **No**. The **From Lead** card and the purple badge on **Workflow** show pending proposals. If you edited the rules or instructions after Retro made a proposal, **Apply** is refused; run Retro again. Retro proposes only issues seen in at least two workstreams and doesn't repeat a proposal you rejected.

Merged counts workstreams whose pull requests you authored, since Meridian began recording merges. All settings stay in the Meridian data directory. Nothing is written into your repositories.

## Customize a bot

Click **+** beside **Bots**, enter a name and initial prompt, and choose **On demand**, **Hourly**, **Daily**, or **Weekly**. The Schedule field controls when Meridian runs the prompt. With Meridian open and the bot enabled, a new scheduled bot runs on the next check, then at the selected interval from its last run. After time away, it runs once if due. Results appear in the bot’s **Overview → Decisions and activity**. For scheduled bots, Home Chat stays available while the schedule is paused. For on-demand bots, the switch pauses and resumes access to Home Chat.

Scheduled custom bots use the bot agent for both background checks and **Run now**. The agent runs the saved prompt in the bot’s folder. Claude Code keeps your own permission settings and can read the bot’s results, list workstreams, and start workstreams without asking. Codex runs in its workspace sandbox without network access, so its scheduled runs only report: they read the bot’s results and list workstreams, and name any workstream the prompt asks for. Starting workstreams from a scheduled run needs Claude Code as the bot agent. With Codex, start them from Home Chat. Actions that still require your confirmation can be completed in Home Chat.

Click the pencil beside a bot in **Settings → Bots** to edit its prompt. For custom bots, the editor also lets you change the schedule. In Settings, each bot has a switch and a trash button. Confirming deletion removes the bot and stops future runs. Existing chat files and workstreams are kept. Changes apply to the next background run. To apply a prompt to an open Home Chat, exit the chat and reconnect.

## Choose the bot agent

Bots use the agent chosen in **Settings → Bots → Bot agent**: Claude Code or Codex. By default Meridian uses whichever one is installed, and Claude Code when both are. Lead, Scout, Review buddy, and custom Home Chats each open the bot agent in their own terminal and folder, and pick up their previous conversation when you reconnect. A Claude Home Chat from an earlier version resumes where it left off. Existing workstream terminals and the review agents use their selected coding CLI.

Lead and Scout run their assessments as one-shot agent runs without tools. Meridian provides the workstream snapshot, validates structured replies, and handles read-only project, GitHub, and Beads lookups. Investigations can also search and fetch web pages. When asked to get a linked PR ready for review, Lead can look up the head commit and its CI checks together. Assessments are not saved as conversations. Each agent uses its own default model. In `manager/config.json`, set `claude_model` or `codex_model` to choose another model, `claude_fallback_model` or `codex_fallback_model` for one retry on a usage limit, and `effort` for the reasoning effort. Look in the bot overview for monitoring errors.
