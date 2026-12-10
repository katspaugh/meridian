<p align="center"><img src="docs/images/icon.png" width="80" height="80" alt=""></p>
<h1 align="center">Meridian</h1>
<p align="center">Run Claude Code and Codex CLI side by side on your Mac.</p>

Give each task a **workstream**. In a Git project, that gives the agent its own branch and working copy. You can start another task while the first one runs, see which agent needs an answer, and come back to its terminal, task list, and pull request together.

![Meridian showing bots, a Codex workstream, and the task inspector with example data.](docs/images/meridian-bots.png)

*Illustrated with example data.*

## Install Meridian

You'll need macOS 26 or later and one agent CLI: [Claude Code](https://code.claude.com/docs/en/quickstart) or [Codex CLI](https://developers.openai.com/codex/cli/). For Codex, use a version with app-server Unix sockets and remote TUI support. The project has tested 0.162.1. Meridian checks the rest on first launch and helps you set it up. Bots run on the agent you choose in **Settings → Bots → Bot agent**.

In Terminal, run:

```sh
curl -fsSL https://raw.githubusercontent.com/katspaugh/meridian/main/install.sh | sh
```

The script installs Meridian in `/Applications` and opens it. Run the same command again to update.

If you download the zip in a browser instead, macOS blocks the first launch. Open System Settings → Privacy & Security and click Open Anyway.

After each update macOS may ask again for access to folders.

### Build from source

You'll also need Swift 6.2 or newer (`swift --version`). The build downloads the pinned Beads and dtach helpers and bundles them in the app.

```sh
git clone https://github.com/katspaugh/meridian.git
cd meridian
./build.sh
open build/Meridian.app
```

## Try your first workstream

Use the Meridian checkout you just cloned for a small documentation edit. You can follow the whole workflow locally.

1. Press **⌘N**. Select your signed-in agent, click **Choose…**, and select the `meridian` folder. Leave the issue reference empty and click **Create**. The agent terminal opens. In the inspector on the right, look for the new `meridian/…` branch.
2. Give the agent a specific task in that terminal. For example, *“Add one sentence to the install section explaining why dtach lets me quit Meridian while an agent is working. Leave the edit uncommitted so I can review it.”* The agent names the stream from your goal. As it records work in Beads, the steps appear under **Tasks**.
3. When the agent finishes, select **+** beside the terminal tabs and choose **Plain terminal**. Run `git diff -- README.md` to read the edit. The shell sees the agent’s changes because both tabs share the same worktree. Your original checkout still has its own files.
4. To revise the wording, select the agent tab and ask for the change. When you’re satisfied, click **Mark complete** at the bottom of the inspector. The stream moves to **Completed**. Its branch and edits stay available. Select it there and click **Reopen** to keep working.

For a second, independent task in the same repository, press **⌘N** again and choose the original checkout. Use the terminal-tab **+** when you want two sessions working on the *same* files.

## User guides

| When you want to… | Read |
| --- | --- |
| Find an agent waiting for you, inspect its plan, or resume a terminal after quitting | [Working with workstreams](docs/workstreams.md) |
| Start from an issue or PR, investigate a failed check, or share work for review | [Using GitHub and Linear](docs/integrations.md) |
| Get a project briefing, route review comments, or automate incoming review requests | [Using bots](docs/bots.md) |
| See how work flows from intake to merge, tune reviewers and standing rules, or approve Retro proposals | [See and tune the workflow](docs/bots.md#see-and-tune-the-workflow) |

## Support

[![Donate with PayPal](https://img.shields.io/badge/Donate_with_PayPal-003087?style=for-the-badge&logo=paypal&logoColor=white)](https://www.paypal.com/donate/?business=ivan.kalyaev%40gmail.com)

Meridian's source is available under the [MIT License](LICENSE).
