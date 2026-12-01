# Using GitHub and Linear

[Back to the Meridian quickstart](../README.md)

You can attach an issue when you create a workstream or follow a pull request your agent links later. Meridian keeps those links with the workstream across sessions.

## Open a GitHub issue or pull request

1. Install the [GitHub CLI](https://cli.github.com/) and run `gh auth login` in Terminal. In **Meridian → Settings…** (**⌘,**), click **Test GitHub connection** to verify that Meridian can read your account and notifications.
2. Press **⌘N** and paste the GitHub issue or PR URL into the optional reference field. For new work, choose a local checkout of the same repository and your preferred agent.
3. Click **Open workstream**. If the link already belongs to a stream, Meridian opens it. A new issue workstream takes its title and brief from the issue. A new PR workstream gets an isolated branch at the PR head commit, including for PRs from forks.

## Investigate a failed check or review comment

Open a workstream with a linked PR. The **Pull request** section in the inspector shows its title, added and removed lines, and check status. A count such as **5/6** means checks are still running. Green means all passed and red means at least one failed. Click the row to open the PR, or choose **… → Copy Link**. If only a link appears, test the GitHub connection in Settings.

| What you want to send | How to send it |
| --- | --- |
| A failed check | Expand the failed check in **Pull request**. Click **Open failed job** to inspect it yourself, or **Investigate with agent** to hand it off. For GitHub Actions, the agent receives the available failed steps, log excerpt, and job commit. |
| An unresolved review comment | Expand the unresolved threads. Choose **Address with agent** beside the comment. The agent receives the comment, file location, and link to the discussion. |

If the handoff button is disabled, select a live, idle agent tab in the parent workstream. For automatic follow-up on new comments or incoming review requests, see [Using bots](bots.md).

## Start from a Linear issue

1. Open **Meridian → Settings…** (**⌘,**). Enter your personal Linear API key and click **Verify and save key**. Read access is enough to load issue context. Add comment creation to post questions, or write access to share review attachments. [Linear API access](https://linear.app/developers/graphql)
2. Press **⌘N**, select the agent and local project folder, and paste an issue ID or URL. Check the preview’s title, status, and assignee. **Create** gives the agent the description and recent discussion in its first prompt. An existing match offers **Resume workstream** or **Reopen workstream**.
3. Open the inspector to read the primary issue above **Tasks**. Expand the description for acceptance criteria. Changed fields stay highlighted until you click **Mark reviewed**. To promote an already linked issue in a stream without a primary issue, use **Related issues → Set primary issue**.

If lookup fails, choose **Retry lookup**, open **Settings…** to test the connection, or choose **Create with reference only** to keep working with the link.

## Get a decision or share a PR on Linear

- **Post a question.** In a workstream with a primary issue, open **Details** on a Manager question and click **Ask on Linear**. Reply in the resulting Linear thread. With Scout enabled and bots unpaused, Meridian checks about every 45 seconds. The answer appears under **Linear replies** and in Scout’s activity. An idle agent can receive it immediately, and a busy terminal can pick it up on a later turn.
- **Hand off a PR.** With both a primary issue and a linked PR, click **Pull request → Share for review…**. Choose the PR, describe what you verified and what remains open, then click **Share to Linear**. Sharing again updates the same workstream attachment with the current summary and PR.
- **Review an agent’s draft.** Linear activity can sync to Slack. Agents are instructed to show you every proposed Linear write for approval, including replies, issue edits, and status changes. Claude shows the draft in a permission prompt that Manager leaves for you. Codex presents the draft in its conversation and relies on instructions to wait for approval.

### How the app connects to Linear

Settings stores the verified key in macOS Keychain under service `local.meridian.linear`, account `comments`, so it works when you launch from Finder. An exported `LINEAR_API_KEY` takes precedence when you launch the executable from that shell. For the source build in the quickstart, quit Meridian and run `./build/Meridian.app/Contents/MacOS/Meridian` from the repository root. An agent’s MCP login is separate from the app connection.

Meridian strips `LINEAR_API_KEY` from workstream terminals and restricts its question and attachment commands to calls from the app executable. Claude’s hooks prompt on Linear MCP writes and recognizable Linear shell commands. Shell inspection is best effort, and scripts can make their own API calls. Keep the key out of repository files and agent notes.
