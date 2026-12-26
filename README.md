<p align="center"><img src="docs/images/icon.png" width="80" height="80" alt=""></p>
<h1 align="center">Meridian</h1>
<p align="center">An agentic development environment for your Mac, and a small software factory around it.</p>

Meridian is an ADE: an agentic development environment. Your coding agents, Claude Code and Codex CLI, do the work, and Meridian gives each task a **workstream**. In a Git project, that gives the agent its own branch and working copy. You can start another task while the first one runs, see which agent needs an answer, and come back to its terminal, task list, and pull request together.

Around the workstreams, Meridian runs the rest of a software factory. Bots take in work from GitHub and Linear, two reviewers check each change once before its pull request opens, and a retrospective turns repeated review findings into rules for the next task. You stay the owner: you approve each rule and merge each pull request.

![Meridian showing bots, a Codex workstream, and the task inspector with example data.](docs/images/meridian-bots.png)

*Illustrated with example data.*

<p align="center"><img src="docs/images/karpathy-tweet.png" width="587" alt="Andrej Karpathy on X: &quot;Can't tell if brilliant or severe AI psychosis nice&quot;"></p>

## How work flows through Meridian

Select **Workflow** above **Bots** in the sidebar to see the whole factory on one screen.

![The Workflow screen: intake, Implement, Review, and Merged, with the Retro loop that proposes standing rules. Illustrated with example data.](docs/images/workflow.png)

*Illustrated with example data.*

- **Intake.** Work arrives from **⌘N**, from **Scout**, which routes new GitHub and Linear feedback to the right workstream, and from **Review buddy**, which picks up review requests addressed to you.
- **Implement.** A workstream agent works in the workstream's own worktree and records its plan as tasks. A large task can be split into sub-workstreams, each with its own terminal, branch and pull request.
- **Review.** Just before an agent opens a pull request, the Fable and Codex reviewers check the change against the request, once. If either one requests changes, the work goes back to **Implement**. That is the red arc. The agent fixes the findings and goes on to the pull request; from there, follow-up comes from reviewers on GitHub.
- **Merged.** You merge the pull request. Reviewers only comment.
- **Questions.** **⌘⇧N** asks the read-only **Researcher**. Click **Build this** on an answer to start a workstream from it.

Click a node to open its settings and numbers. For example, select **Review** to turn a reviewer on or off, edit the Reviewer instructions, and see how many implementations passed their first review.

### It improves itself over time

The dashed purple loop is **Retro**. Weekly or daily, or sooner when changes are requested often, Retro reads the review findings, reviewer disagreements and blockers from recent workstreams. When the same problem shows up in at least two workstreams, Retro proposes a fix:

- a **standing rule** for that project, such as "Paste the unedited test output in every handoff", or
- a revised version of the **Reviewer instructions**.

Each proposal shows its full text, its rationale, and the reviews behind it. Click **Save** to add a rule, **Apply** to accept an instructions change, or **No** to reject either. Retro never changes anything on its own and doesn't repeat a proposal you rejected.

Meridian adds accepted rules to the instructions that the project's agents, the Researcher and both reviewers receive. So a mistake the reviewers catch twice becomes a rule that helps prevent it in later tasks. The first-review pass rate under **Workflow** shows whether that is working. All of this stays in the Meridian data directory. Nothing is written into your repositories.

[See and tune the workflow](docs/bots.md#see-and-tune-the-workflow)

## Install Meridian

You'll need macOS 26 or later and one agent CLI: [Claude Code](https://code.claude.com/docs/en/quickstart), [Codex CLI](https://developers.openai.com/codex/cli/), or [OpenCode 2](https://opencode.ai/docs/). For Codex, use a version with app-server Unix sockets and remote TUI support. The project has tested 0.162.1. You can also run the Antigravity CLI (`agy`) in workstream terminals alongside them, as described in [Working with workstreams](docs/workstreams.md#local-setup-and-troubleshooting). Meridian checks the rest on first launch and helps you set it up. Bots run on Claude Code or Codex, as selected in **Settings → Bots → Bot agent**.

In Terminal, run:

```sh
curl -fsSL https://raw.githubusercontent.com/katspaugh/meridian/main/install.sh | sh
```

The script installs Meridian in `/Applications` and opens it. Run the same command again to update.

If you download the zip in a browser instead, macOS blocks the first launch. Open System Settings → Privacy & Security and click Open Anyway.

After each update macOS may ask again for access to folders.

### Build from source

You'll also need Swift 6.2 or newer (`swift --version`) and Rust from [rustup.rs](https://rustup.rs). `core/rust-toolchain.toml` selects the Rust version. The build downloads the pinned Beads and dtach helpers, and the pinned Tree-sitter sources of the code graph helper. It also fetches a pinned Zig to build `meridian-host`. The first build of `meridian-host` takes 3 to 4 minutes. Later builds reuse the Rust programs until `core/` changes. People who only install Meridian need neither Rust nor Zig.

```sh
git clone https://github.com/katspaugh/meridian.git
cd meridian
./build.sh
open build/Meridian.app
```

### How it is built

Meridian is a native Swift app around embedded Ghostty terminals, with two Rust programs from [`core/`](core):

- **`meridian-host`** holds one terminal: the program in it, its screen and its scrollback. That is why agents keep running when you quit or update Meridian, and why a terminal has its content when you open it again.
- **`meridian`** is the core. It takes the events of the agents' hooks and is the only one that writes what each agent is doing, which the sidebar shows. This is on `main` and not yet in release 0.1.0, where Python still writes it. You can [give it back to Python](docs/workstreams.md#local-setup-and-troubleshooting) in the settings.

The rest of the logic behind the app, such as bots and reviews, is still Python and moves to the core step by step. The [design](docs/superpowers/specs/2026-12-24-rust-core-design.md) has the steps and the reasons.

## Try your first workstream

Use the Meridian checkout you just cloned for a small documentation edit. You can follow the whole workflow locally.

1. Press **⌘N**. Select your signed-in agent, click **Choose…**, and select the `meridian` folder. Leave the issue reference empty and click **Create**. The agent terminal opens. In the inspector on the right, look for the new `meridian/…` branch.
2. Give the agent a specific task in that terminal. For example, *“Add one sentence to the install section explaining why meridian-host lets me quit Meridian while an agent is working. Leave the edit uncommitted so I can review it.”* The agent names the stream from your goal. As it records work in Beads, the steps appear under **Tasks**.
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

[![Sponsor on GitHub](https://img.shields.io/badge/Sponsor_on_GitHub-EA4AAA?style=for-the-badge&logo=githubsponsors&logoColor=white)](https://github.com/sponsors/katspaugh)
[![Donate with PayPal](https://img.shields.io/badge/Donate_with_PayPal-003087?style=for-the-badge&logo=paypal&logoColor=white)](https://www.paypal.com/donate/?business=ivan.kalyaev%40gmail.com)

Meridian's source is available under the [MIT License](LICENSE).
