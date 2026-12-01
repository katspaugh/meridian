# Working with workstreams

[Try your first workstream](../README.md#try-your-first-workstream)

## Choose where the work happens

| What you want to do | Where to start | What the agent sees |
| --- | --- | --- |
| Work on an independent change in a Git repository | **⌘N → Choose…**, select your checkout or a subfolder, then **Create** | A fresh `meridian/<id>` branch at the checkout’s current commit. A selected subfolder is preserved. Uncommitted edits stay in the original checkout. |
| Run a test or ask a second agent to review an edit in progress | **+** beside the terminal tabs → **Plain terminal**, **Claude**, or **Codex** | The same working files, Beads tasks, and links as the first tab. Each agent has its own conversation. |
| Work in a folder outside Git | **⌘N → Choose…**, select the folder, then **Create** | The folder you picked. Edits take effect there directly. |

**Recent folders** remembers up to eight existing project folders. To find a stream you already created, expand its project under **Workstreams** or search the sidebar by folder, stream title, or ID. Click a highlighted status to jump to the action it needs, or **Show N idle** to reveal idle streams.

## Find the next thing that needs you

Open **Dashboard** when several agents are running. Use the project filters at the top to narrow the list. **Waiting on you** lists requests for input first. **In progress** shows what is running. PRs awaiting someone else’s review drop out of the queue.

| What you see | What to do |
| --- | --- |
| **Needs input** | Choose **Reply** on the Dashboard to open the conversation waiting for an answer or permission. If you enabled macOS notifications, clicking an alert takes you to the relevant terminal while Meridian is open. |
| **Open blocker** | Read **Why it’s blocked** and **To unblock** in the inspector. Follow the recorded action and tell the agent when it can continue. For an older task with only notes, ask the agent what it needs. |
| **Ready for review** | On the Dashboard, click **Review reply** to read the agent’s answer. Choose **Open conversation** to ask for a revision. In the workstream you can use a plain terminal to inspect the diff or run tests. |
| Finished work | Choose **Mark complete** in the inspector. If tasks are still open, Meridian lists them before you confirm. Those tasks stay open. To continue, select the stream under **Completed** and click **Reopen** in the inspector. |

On the Dashboard, **Ready to complete** lets you select finished streams and complete them together. A stream with a linked PR becomes eligible once Meridian confirms that every linked PR is merged or closed. Use **Undo** to reopen streams you just completed from the Dashboard.

Click **Hide details** or press **⌥⌘I** to toggle the inspector. Its **Tasks** list is shared across the workstream. Each terminal tab has its own status, so you can switch to the one requesting input. A plain shell can stay open while a finished agent awaits review.

## Leave a task running and come back

| Action | What happens |
| --- | --- |
| Switch tabs or workstreams | The processes keep running. Returning to a tab restores its terminal view. |
| Quit Meridian with **⌘Q** | Running sessions stay alive through dtach. Reopen Meridian to reattach. Terminal scrollback lasts only for the current app session. |
| Return after a reboot | Select the terminal tab and click **Start terminal** to resume the saved agent conversation or start a fresh shell. |
| Press **Ctrl+D** to exit an agent | The tab returns to a shell in the same folder. **Ctrl+D** at an empty shell prompt closes that tab. |
| Choose **Close Terminal** from a tab’s context menu or press **⌘W** | The selected terminal session ends. Closing the last tab leaves the stream and tasks available. Use **+** to add another terminal. |

## Inspect delegated work

Expand a workstream in the sidebar and select a subagent. For Codex this selects its owning terminal. For Claude Code, Meridian opens Claude’s agent view. Select the parent to return to the conversation.

The live Claude view requires Claude Code 2.1.300 or later and a terminal launched with Meridian’s agent-view plugin. Older sessions and unloaded agents open as transcript snapshots. If you already have a Claude keybindings file, add the Chat binding `ctrl+x ctrl+y` → `command:meridian-view`, or run `/meridian-view` after selecting the agent. Meridian creates the shortcut when there is no keybindings file.

## Follow a Superpowers plan

If you use the [Superpowers plugin](https://github.com/obra/superpowers), open the inspector’s **Pipeline** to see the current step, elapsed times, and what needs your input. Click a spec or plan below the timeline to read it in its own window or open it in your editor. Claude reports steps as they happen. Codex updates the timeline from project files and commands at the end of each turn. Meridian checks PR status through `gh` about once a minute.

Right-click **Pipeline → Clear Pipeline** to forget a run. Completing the workstream freezes its timeline.

## Local setup and troubleshooting

- **Find your files.** Meridian stores workstream data under `~/Library/Application Support/Meridian` by default, with managed checkouts in `worktrees/`. Run `pwd` in a stream’s plain terminal to get its exact working directory. Set `MERIDIAN_HOME` in the app’s launch environment to use a different data directory. App upgrades carry forward streams, preferences, and running connections.
- **Check the agent’s usage.** The bottom bar shows usage and reset times. Hover for details or click refresh. If Claude shows **Sign in**, run `claude auth login` in Terminal and refresh.
- **Keep folder permissions across builds.** The build script signs ad hoc by default. If macOS keeps asking for access to Documents after rebuilds, run `security find-identity -v -p codesigning`, set `MERIDIAN_SIGN_IDENTITY` to a stable identity from your keychain, then rerun `./build.sh`.
- **Adjust terminal appearance.** Meridian embeds Ghostty and reads your Ghostty font and color settings if installed. Custom shaders are unsupported in the embedded terminal.
- **Use task data in a shell.** Plain terminals receive `BEADS_DIR` and `MERIDIAN_ISSUE`. Run `bd children "$MERIDIAN_ISSUE"` in the stream’s shell to list the same subtasks. Claude reports activity through hooks. Each Codex tab uses a private local app-server socket so the app and terminal follow the same thread.
