# Working with workstreams

[Try your first workstream](../README.md#try-your-first-workstream)

## Choose where the work happens

| What you want to do | Where to start | What the agent sees |
| --- | --- | --- |
| Work on an independent change in a Git repository | **⌘N → Choose…**, select your checkout or a subfolder, then **Create** | A fresh `meridian/<id>` branch at the latest default branch from origin, fetched when you click **Create**. Without an `origin` remote, it starts at the checkout’s current commit. A selected subfolder is preserved. Uncommitted edits stay in the original checkout. Ignored dependency and build folders from the checkout, such as `node_modules`, are cloned into the new worktree and `.env` files are linked, so the agent can start without installing dependencies. |
| Run a test or ask a second agent to review an edit in progress | **+** beside the terminal tabs → **Plain terminal**, **Claude**, **Codex**, **OpenCode**, or **Antigravity** | The same working files, Beads tasks, and links as the first tab. Each agent has its own conversation. |
| Work in a folder outside Git | **⌘N → Choose…**, select the folder, then **Create** | The folder you picked. Edits take effect there directly. |

**Recent folders** remembers up to eight existing project folders. To find a stream you already created, expand its project under **Workstreams** or search the sidebar by folder, stream title, or ID. Click a highlighted status to jump to the action it needs, or **Show N idle** to reveal idle streams.

## Find the next thing that needs you

| What you see | What to do |
| --- | --- |
| **Needs input** | Click **Needs input** under the workstream title to open the conversation waiting for an answer or permission. If you enabled macOS notifications, clicking an alert takes you to the relevant terminal while Meridian is open. |
| **Blocked** | Read **Why it’s blocked** and **To unblock** in the inspector. Follow the recorded action and tell the agent when it can continue. For an older task with only notes, ask the agent what it needs. |
| **Ready for review** | Open the workstream and select the terminal marked for review to read the agent’s answer or ask for a revision. In a stream with its own worktree, click **Show changes** at the bottom of the inspector. Meridian compares everything changed since the stream started, including uncommitted and new files, in Xcode’s FileMerge. Without Xcode, it opens a `.diff` file in your default app for that file type instead. Each click shows the current changes in a new window. In any workstream you can use a plain terminal to inspect the diff or run tests. |
| Finished work | Choose **Mark complete** in the inspector. If tasks are still open, Meridian lists them before you confirm. Those tasks stay open. To continue, select the stream under **Completed** and click **Reopen** in the inspector. |

Click **Ready to complete** in the sidebar to open the inspector. For workstreams with linked PRs, this status appears once every PR is merged or closed and the work is finished.

Click **Hide details** or press **⌥⌘I** to toggle the inspector. Its **Tasks** list is shared across the workstream. Each terminal tab has its own status, so you can switch to the one requesting input. A plain shell can stay open while a finished agent awaits review.

## Leave a task running and come back

| Action | What happens |
| --- | --- |
| Switch tabs (**Ctrl+Tab** / **Ctrl+Shift+Tab**) or workstreams | The processes keep running. Returning to a tab restores its terminal view. |
| Quit Meridian with **⌘Q** | Running sessions stay alive. Reopen Meridian to reattach. Each terminal runs in its own `meridian-host` process and shows its content and scrollback again at once. Terminals from older builds that still run under dtach keep their scrollback only for the current app session. |
| Return after a reboot | Select the terminal tab and click **Start terminal** to resume the saved agent conversation or start a fresh shell. |
| Press **Ctrl+D** to exit an agent | The tab returns to a shell in the same folder. **Ctrl+D** at an empty shell prompt closes that tab. |
| Choose **Close Terminal** from a tab’s context menu or press **⌘W** | The selected terminal session ends. Closing the last tab leaves the stream and tasks available. Use **+** to add another terminal. |

## Hand off to another agent

To continue a conversation with a different agent, right-click its terminal tab and choose **Hand off to… → Claude**, **Codex**, **OpenCode**, or **Antigravity**. Meridian opens a new tab in the same workstream, switches to it, and starts the agent with a summary of the work:

| The new agent receives | Details |
| --- | --- |
| The goal | Workstream title, reference, and primary Linear issue |
| Tasks | The shared task list grouped by status, with the reason for each blocker |
| Working tree | `git status --short`, and `git diff --stat` since the workstream started. Folders outside Git skip this. |
| Latest review | Each reviewer's findings, if the workstream has been reviewed. While a new review is running, this includes the findings of the one before it. |
| Recent conversation | The end of the original conversation. For OpenCode, or when the transcript can't be read, this is the last activity shown for the tab. |

Each part is shortened to a fixed size, up to 25,000 characters in all, and the most recent messages are kept. The text goes to the provider of the agent you choose. The original tab stays open and keeps running. If its agent is still working, let it finish or stop it first, because both agents edit the same files.

Plain terminals and questions have no handoff. The agent you choose must be installed. Review requests and their sub-workstreams run only on Claude and Codex, so choosing OpenCode or Antigravity there shows an error and opens no tab.

## Inspect delegated work

Expand a workstream in the sidebar and select a subagent. For Codex this selects its owning terminal. For Claude Code, Meridian opens Claude’s agent view. Select the parent to return to the conversation.

The live Claude view requires Claude Code 2.1.300 or later and a terminal launched with Meridian’s agent-view plugin. Older sessions and unloaded agents open as transcript snapshots. If you already have a Claude keybindings file, add the Chat binding `ctrl+x ctrl+y` → `command:meridian-view`, or run `/meridian-view` after selecting the agent. Meridian creates the shortcut when there is no keybindings file.

## Undo a turn or try another agent

For a workstream with its own Git worktree, Meridian saves a checkpoint of the files when the stream first starts, when an agent finishes a turn, and when you send a prompt after changing files yourself. A turn that changed no files adds none. The inspector lists the latest ones under **Checkpoints**.

| Action | What happens |
| --- | --- |
| **Rewind…** | After you confirm, the worktree's files go back to that checkpoint. Meridian first saves the current files as **Before rewinding to checkpoint N**, so you can rewind to that one to undo it. Commits, the branch and staged changes stay as they are, and the agent keeps its conversation, so tell it what you undid. Wait for a working agent or interrupt it first. |
| **Fork…** | Pick Claude, Codex, OpenCode or Antigravity. Meridian creates a separate workstream on a new branch at the commit the checkpoint was taken on, puts the checkpoint's files in its worktree, and starts the agent. Your request and the fork's origin are in the new stream's description. The original stream is not touched. A pull request opened for you to review cannot be forked. |

Checkpoints include uncommitted and new files, but not files that Git ignores, such as `node_modules` and `.env`; a rewind leaves those in place. The contents of another Git repository inside the worktree are not saved either. Checkpoints are Git trees under `refs/meridian/checkpoints/` in your repository. They add no commits or branches, and an ordinary `git push` does not send them.

## Split work into sub-workstreams

A sub-workstream is a full workstream that another workstream's agent starts and manages. Unlike a subagent, it has its own terminal, worktree, tasks, pull request and review, so you can open it, watch it, and talk to it directly.

| Question | Answer |
| --- | --- |
| How do I start them? | Ask the agent to split the work, for example *"Plan this, then run the independent parts as sub-workstreams."* Agents in Git workstreams with a GitHub remote are told how. Up to four can be active per workstream. |
| Where do they appear? | Under their parent in the sidebar, above its subagents. Each shows its own status. A completed one leaves that list and moves to **Completed**, where you can still open or reopen it. A sub-workstream that needs you also marks its parent. Select one to open its terminal, or select **Part of …** in its inspector to go back. |
| Where does their code go? | The parent's branch becomes the epic branch. Each sub-workstream branches from it and opens its pull request into it, never into main. Once the epic branch has merged work, Meridian opens a draft pull request from it into main. To use an existing branch, such as one that already has a pull request into main, the parent's agent runs `streams.py substream-epic PARENT BRANCH` before starting sub-workstreams; Meridian then adopts that branch's open pull request as the epic pull request. |
| Who answers them? | The parent's agent. When a sub-workstream stops, asks something, finishes review, or has its pull request merged or closed, Meridian types the update into the parent's terminal once it is idle. If you have that terminal selected, the update waits; the inspector shows **N updates for the parent** with **Deliver**. If you are talking to a sub-workstream yourself, the parent only learns that you are. |
| Who merges what? | The parent merges a sub-workstream's pull request into the epic branch once its one review is done, any findings went to the sub-workstream, and its checks are green. If the code changed after the review, the parent must check those changes and name the commit it checked. After the merge, the sub-workstream moves to **Completed**. You merge the epic pull request into main. In Claude terminals, Meridian blocks direct `gh pr merge` and pushes to the default branch. The parent may merge another pull request linked to it, including the epic pull request, once you press **Merge** on it in Meridian Lead. Pull requests a sub-workstream has linked get no **Merge** button. |

Sub-workstreams cannot start their own sub-workstreams. Meridian Lead still reviews their permission prompts and plans, and leaves everything else to the parent.

## Review a finished change

Meridian reviews each pull request once, just before it opens. When an implementation is ready, its agent submits the request, change, and verification evidence to **Reviewer**. With bots running, Meridian opens a **Fable reviewer** terminal if Claude Code is installed and a **Codex reviewer** terminal if Codex is installed. Each uses high effort and receives the same captured change and instructions in a fresh session. With only one of them installed, its verdict completes the review. With neither installed, the change waits for your own review. Uncommitted files are included. A question or an unfinished implementation does not start a review.

Select a reviewer's terminal tab to follow its verdict. Reviewer returns actionable findings to the originating agent when it is idle, even if the files have changed since. The agent fixes them and goes on to the pull request; there is no second round, and another handoff starts nothing. If a reviewer fails and none requests changes, the agent can hand off again. Once the pull request is open, follow-up work comes from reviewers on GitHub: turn on [Scout](bots.md) to route their comments to the workstream. After the pull request merges, new work in the same workstream gets one review of its own. A sub-workstream closes when its pull request merges; its next handoff reopens it for that review, or says why it cannot. Reviewers receive the captured diff, verification summary, and attached screenshots. Recordings and log files attached as local evidence stay on your Mac and are excluded from the review inputs. The current limit is 2 MB of diff text and four screenshots per handoff.

Open **Bots → Reviewer** for reviewed workstreams. Edit the shared instructions and turn either reviewer off in **Workflow → Review**. [See and tune the workflow](bots.md#see-and-tune-the-workflow). The switch beside Reviewer holds queued reviews until the bot resumes.

## Follow a Superpowers plan

If you use the [Superpowers plugin](https://github.com/obra/superpowers), open the inspector’s **Pipeline** to see the current step, elapsed times, and what needs your input. Click a spec or plan below the timeline to read it in its own window or open it in your editor. Claude reports steps as they happen. Codex updates the timeline from project files and commands at the end of each turn. Meridian checks PR status through `gh` about once a minute.

Right-click **Pipeline → Clear Pipeline** to forget a run. Completing the workstream freezes its timeline.

## Local setup and troubleshooting

- **Find your files.** Meridian stores workstream data under `~/Library/Application Support/Meridian` by default, with managed checkouts in `worktrees/`. Run `pwd` in a stream’s plain terminal to get its exact working directory. Set `MERIDIAN_HOME` in the app’s launch environment to use a different data directory. App upgrades carry forward streams, preferences, and running connections.
- **Let Meridian keep its task data small.** Every change to a Beads task adds to a history that Meridian does not use. After launch and every 30 minutes the app checks its size. From 100 MB Meridian squashes the history when no agent is working, and from 250 MB in any case. Tasks, comments, labels and dependencies stay as they are, but other `bd` commands wait while it runs: usually seconds, and minutes when the store is very large and many agents use it. A command that fails with “workspace gate busy” can be run again at once. If the store stays in use the whole time, Meridian tries again 30 minutes later. Meridian saves a copy first, compares every task with it afterwards, and keeps the newest two copies as `backups/beads-auto-…` in its data folder. If a task differs and no write explains it, Meridian stops squashing and the app says why, where the copy is, and which file to delete to let it go on.
- **Check the agent’s usage.** The bottom bar shows usage and reset times. Hover for details or click refresh. If Claude shows **Sign in**, run `claude auth login` in Terminal and refresh.
- **Keep folder permissions across builds.** The build script signs ad hoc by default. If macOS keeps asking for access to Documents after rebuilds, run `security find-identity -v -p codesigning`, set `MERIDIAN_SIGN_IDENTITY` to a stable identity from your keychain, then rerun `./build.sh`.
- **Agents show a wrong state (on `main`, not in release 0.1.0).** In a build of `main` the Rust core writes what each agent is doing, and **Settings → Core** says whether it runs. If terminals keep showing a wrong state, click **Give agent activity back to Python** there. Python then writes it, as in 0.1.0, and **Let the core write agent activity** switches again. Wait until one switch is done before you start the next, and don't quit Meridian meanwhile.
- **Adjust terminal appearance.** Meridian embeds Ghostty and reads your Ghostty font and color settings if installed. Custom shaders are unsupported in the embedded terminal.
- **Run OpenCode in a workstream.** Install OpenCode 2 and choose **OpenCode** in **⌘N** or the terminal **+** menu. Each tab starts a private OpenCode server in the workstream folder and resumes its own session. Meridian supplies the workstream instructions and shows turn progress, permission requests, questions, and finished replies. Configure your model in OpenCode. Read-only questions, review requests, and bots require Claude Code or Codex.
- **Run Antigravity in a workstream.** Install the Antigravity CLI and sign in with `agy login`. Then choose **Antigravity** in **⌘N** or under **+** beside the terminal tabs. Meridian starts `agy` in the stream's folder, gives it the same Beads and review instructions as the other agents, and resumes its conversation when you reopen the terminal. To follow its progress, Meridian adds a `meridian` entry to `~/.gemini/config/hooks.json`; the entry does nothing in `agy` sessions that Meridian did not start. The first time `agy` opens a folder it asks whether to trust it, and it starts a first prompt behind that question. Until you answer in the terminal, the tab shows **Needs you** and Meridian types nothing into it; then the tab shows what that first prompt is doing or did. Antigravity has no hook for permission prompts, so a terminal waiting for your approval shows **Working**. As in Codex, the agent shows each Linear write as a draft for your approval, and Meridian holds any command that uses its own Linear key. When `agy` is installed, the footer also shows its quota, as `agy usage` reports it. A refresh waits at most four seconds for it; a slower answer appears at the next refresh, with the last reading shown meanwhile. Questions, review requests and bots run only on Claude Code or Codex.
- **Dependencies, build folders and env files.** When Meridian creates a worktree, it brings along what Git ignores in the checkout you chose, at any depth, as long as the containing folder exists in the new worktree and nothing is there yet. If the branch already has files in such a folder, Meridian keeps it as it is and brings along only what belongs inside, such as its own `node_modules`. Folders outside Git are never cloned: the agent edits them in place. If origin can’t be reached, the worktree starts from the last fetched default branch and the agent tells you.
  - **Folders are cloned.** Every `node_modules`, `.venv`, `.build`, `target` and `Pods` folder becomes an APFS copy-on-write clone, which takes little extra disk space until files change. Installing, rebuilding or deleting there leaves the original checkout alone. Links that lead into the checkout, and the `activate` scripts, commands and editable installs of any virtualenv in these folders, are changed to point at the same path in the worktree. If nothing is there, such as for an ignored folder Meridian does not bring along, the link is broken. Links to anywhere outside the checkout are unchanged.
  - **Build caches can remember the original.** Some tools and scripts record absolute paths, as `CMakeCache.txt` does, and may then read or write there. If a build mentions the original checkout, delete the cloned folder and rebuild.
  - **Env files are linked.** Every `.env` and `.env.*` file, also inside a cloned folder, is a symlink to the original checkout, so all workstreams from it share one copy of the secrets.
  - **Without cloning, `node_modules` is linked.** This happens when the checkout is on another volume or not on APFS, when its `node_modules` is itself a symlink, or when a clone would still lead into the checkout, such as through another linked folder or a virtualenv command kept outside it. All workstreams share a linked folder; to give one its own, delete the link with `rm node_modules` and install. The other folders are left out then, so that a build in one workstream cannot write into the checkout.
  - **Git never shows them.** Meridian leaves out anything it cannot hide from Git. It finishes each clone in a temporary folder beside the worktree, so an incomplete one never appears in it.
- **Use task data in a shell.** Plain terminals receive `BEADS_DIR` and `MERIDIAN_ISSUE`. Run `bd children "$MERIDIAN_ISSUE"` in the stream’s shell to list the same subtasks. Claude reports activity through hooks. Each Codex tab uses a private local app-server socket so the app and terminal follow the same thread.
