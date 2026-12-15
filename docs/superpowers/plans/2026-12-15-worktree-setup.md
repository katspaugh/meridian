# Worktree Setup Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** New worktrees start from freshly fetched `origin/<default>` and link the chosen checkout's ignored `node_modules` and `.env` files.

**Architecture:** A new module `Sources/worktree_setup.py` owns choosing the base and linking shared paths. `streams.workstream_folder` calls it, and `streams.agent_context` tells agents about the links at session start.

**Tech Stack:** Python 3 (stdlib), git CLI, unittest.

**Spec:** `docs/superpowers/specs/2026-12-15-worktree-setup-design.md`

## Global Constraints

- One 30 s network budget for the default-branch lookup and the fetch together, `GIT_TERMINAL_PROMPT=0`.
- Link names: directories named `node_modules`; files named `.env` or `.env.*`, at any depth, only if the donor's Git ignores them and the name has no newline.
- Never overwrite an existing path in the worktree; never write tracked files.
- `build.sh` must copy the new module before `streams.py`.

## Review Focus

- Removing a worktree (failed creation cleanup) must not delete the donor's `node_modules` contents. Test: `test_worktree_remove_keeps_donor_files`.
- `.gitignore` with `node_modules/` (trailing slash) must not leave the link untracked. Test: `test_link_hidden_when_pattern_needs_a_directory`.
- Unreachable origin still creates the stream, from the last fetched ref, with a note. Test: `test_unreachable_origin_uses_last_fetched_ref`.
- A subfolder that exists only locally (not on origin) gives a clear error. Test: `test_subfolder_missing_on_origin`.
- PR and sub-workstream start commits are unchanged. Covered by existing `test_substreams.py`.

---

### Task 1: `worktree_setup` module

**Files:**
- Create: `Sources/worktree_setup.py`
- Test: `Tests/test_worktree_setup.py`
- Modify: `build.sh:24` (copy the module)

**Interfaces:**
- Produces: `base(repository: Path) -> tuple[str, str | None, str | None]` returns `(commit, ref, note)`: `ref` like `"origin/main"` or `None` when HEAD was used; `note` is text for the owner or `None`.
- Produces: `link_shared(donor: Path, checkout: Path) -> list[str]` returns the worktree-relative paths it linked, sorted.

- [ ] Tests (real repos with bare origin): `test_base_fetches_latest_default_branch` (origin advanced by another clone → base equals new tip, ref `origin/main`, note None); `test_unreachable_origin_uses_last_fetched_ref` (origin URL changed to a missing path → previous `origin/main` commit, note mentions it could not fetch); `test_no_origin_uses_head` (→ HEAD, ref None, note None); `test_links_nested_ignored_paths` (`node_modules/`, `apps/web/node_modules/`, `.env`, `apps/web/.env.local` linked; tracked `.env.example` and paths whose parent is missing are skipped); `test_existing_path_is_kept`; `test_link_hidden_when_pattern_needs_a_directory`; `test_worktree_remove_keeps_donor_files`.
- [ ] Run `python3 -m unittest Tests/test_worktree_setup.py` → fails (no module).
- [ ] Implement; run → passes.

### Task 2: Use it in `workstream_folder` and tell agents

**Files:**
- Modify: `Sources/streams.py` (`workstream_folder`, `agent_context`)
- Modify: `Tests/test_substreams.py` (the "foreign base" case now needs an explicit start commit)
- Test: `Tests/test_worktree_setup.py` (`test_stream_starts_from_origin_and_links`, `test_subfolder_missing_on_origin`) and `Tests/test_workstream_terminals.py` (`test_agent_context_mentions_shared_links_at_session_start_only`)

- [ ] `workstream_folder`: when `start_commit` is None use `worktree_setup.base`; after `worktree add`, `link_shared(repository, checkout)`; store `worktreeBaseRef`, `worktreeSetupNote`, `sharedLinks` when set.
- [ ] `agent_context` at SessionStart: if the stream has `sharedLinks` or `worktreeSetupNote`, append guidance.
- [ ] Run the full Python suite: `python3 -m unittest discover -s Tests -p 'test_*.py'`.

### Task 3: Verify in the installed app

- [ ] `./build.sh`, install into `/Applications`, relaunch, compare bundle against the build, create a workstream on a real repo with ⌘N, inspect the worktree's base and links.
