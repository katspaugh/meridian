# Worktree setup: fresh base and shared dependencies

## Intent

A new workstream should be ready to work in. Today its worktree branches from whatever commit the
chosen checkout has checked out, and it has no `node_modules` or `.env`, so the agent first installs
dependencies and the owner copies secrets. The owner wants each new worktree to start from the latest
default branch on origin, with `node_modules` and `.env` linked to the checkout it was made from.

## Goals

- A workstream with no start commit of its own branches from `origin/<default branch>`, fetched just before.
- Every ignored `node_modules` directory and `.env` / `.env.*` file in the chosen checkout, at any depth,
  appears in the new worktree as a symlink to the original, when the worktree has its parent folder and
  nothing at that path yet.
- Agents learn that these links are shared with the original checkout.

## Non-goals

- Configurable link lists, setup scripts or dev-server actions. These can come later.
- Changing the base of pull request checkouts or sub-workstreams. They keep their start commit and only
  get the links.

## Anti-goals

- Never write into the repository's tracked files, and never let a link show up as an untracked file an
  agent could commit.
- Never delete or modify the original checkout's files, including when Meridian removes a worktree.
- A slow or offline remote must not prevent creating a workstream.

## Approaches

1. **Symlink ignored paths from the chosen checkout** (picked by the owner). Instant and uses no disk.
   The downside is that dependencies are shared: an install in one worktree changes them for all, and the
   fresh base can have a newer lockfile than the original's installed packages.
2. Copy-on-write clone (`cp -c`) of `node_modules`. Each worktree is isolated, but the first copy of a large
   tree takes seconds, and it still goes stale.
3. Run the package manager in each new worktree. Always correct, but slow and network-bound, and it needs
   a per-project command.

## Design

- `worktree_setup.base(repository)` asks origin for its default branch with
  `git ls-remote --symref origin HEAD`, since origin can change it, and only when that fails uses the
  remembered `refs/remotes/origin/HEAD`. It fetches that branch without prompts or writing `FETCH_HEAD`. The
  lookup and the fetch share one 30-second budget. If the fetch fails, it uses the last fetched
  `origin/<default>` and records a note; if only the lookup failed, it records that the remembered branch may
  no longer be the default. Without an `origin` remote it keeps today's `HEAD` silently; with a remote but no
  known default branch, it uses `HEAD` with a note.
- `worktree_setup.link_shared(donor, checkout)` lists the donor's ignored paths with
  `git ls-files --others --ignored --exclude-standard --directory`, and looks inside a wholly ignored folder
  when the worktree has it. It keeps folders named `node_modules` and files named `.env` or `.env.*`, skips
  names an `info/exclude` line cannot hold (a newline), and creates absolute symlinks, never through a
  tracked symlink that leads outside the worktree. If the worktree's Git does not ignore a link (for example
  `node_modules/` with a trailing slash does not match a symlink), its escaped, anchored path goes into the
  repository's shared `info/exclude`. It then checks every link with `git check-ignore` and removes any link
  Git would still show, so a failure never leaves a visible or unrecorded link. It never raises.
- The network part runs before `bridge.lock`, which the app's refresh and every agent hook wait on:
  `worktree_setup.refresh(folder)` is called by the `create`, `linear-start` and GitHub issue entry points,
  and `base` reuses its result. Pull request checkouts and sub-workstreams fetch nothing here.
- `workstream_folder` uses both and stores `worktreeBaseRef`, `worktreeSetupNote` and `sharedLinks` in
  the stream metadata.
- At session start, the agent context lists the shared links and any setup note, so the agent knows to
  replace a `node_modules` link with a real install before installing, and tells the owner if the base
  could not be refreshed.

## Left to the builder

The exact wording of the note and agent guidance, and the test layout.
