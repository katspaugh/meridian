# Code Graph Indexer Implementation Plan

> **For agentic workers:** Follow tasks 1–5 in order, verifying each step before proceeding.

**Goal:** Give Meridian a self-contained, local Tree-sitter code graph indexer (`meridian-ts` + `code_graph.py` + `meridian-graph` CLI) shared across worktrees via content-addressed blobs, allowlisted for read-only Researcher questions, wired into pre-PR Reviewer blast-radius packets, and surfaced as a lightweight status row in the Workstream Inspector.

**Architecture:** `scripts/meridian_ts.c` compiles with Tree-sitter 0.27.3 and six MIT grammar C tarballs into `Contents/Helpers/meridian-ts`. `Sources/code_graph.py` maintains a per-repo SQLite WAL database under `MERIDIAN_HOME/code-graphs/<repo-id>.sqlite` with content-addressed AST tables and per-worktree `tree_manifests`. `Contents/Helpers/meridian-graph` exposes read-only CLI queries for all agents and Researcher. `Sources/workstream_review.py` attaches external blast-radius callers to review packets, and `Sources/WorkstreamInspector.swift` displays cached `.meta.json` status.

**Tech Stack:** C11 (`clang`, Tree-sitter 0.27.3), Python 3.9 standard library (SQLite + FTS5), SwiftUI, unittest, Swift Testing.

**Spec:** `docs/superpowers/specs/2026-12-24-code-graph-indexer-design.md`

## Global Constraints

- Python code runs on `/usr/bin/python3` (Python 3.9 stdlib only).
- Nothing is written into user repositories or worktrees, and graph indexing never touches `activity.sqlite` or holds `bridge.lock`.
- `meridian-ts` links only `/usr/lib/libSystem.B.dylib` (`otool -L`) and matches target architecture (`lipo -archs`).
- Do not overwrite or restart `/Applications/Meridian.app` during verification while this live session runs inside it; build and probe `./build/Meridian.app` with an isolated `MERIDIAN_HOME`.

---

### Task 1: Build bundled `meridian-ts` Tree-sitter C helper

**Files:**
- Create: `scripts/meridian_ts.c`, `scripts/meridian-graph`
- Modify: `scripts/helpers.sh`, `build.sh`, `Package.swift`, `Assets/ThirdParty/NOTICE`

- [ ] Pin Tree-sitter 0.27.3 and six MIT grammars (`swift`, `python`, `typescript`/`tsx`, `javascript`, `go`, `rust`) with SHA-256 verification in `scripts/helpers.sh`.
- [ ] Implement `scripts/meridian_ts.c` with `--version` and JSONL `parse` using `ts_parser_parse_with_options` (2 s per-file deadline) and recursive CST extraction for all 7 languages.
- [ ] Verify `lipo -archs` and `otool -L` (only `/usr/lib/libSystem.B.dylib`) and package `meridian-ts`, `meridian-graph`, and `treesitter-LICENSE` in `build.sh`.

### Task 2: Implement content-addressed SQLite `code_graph` engine

**Files:**
- Create: `Sources/code_graph.py`, `Tests/test_code_graph.py`

- [ ] Implement `MERIDIAN_HOME/code-graphs/<repo-id>.sqlite` (WAL, `blobs`, `blob_defs`, `blob_refs`, `defs_fts`, `tree_manifests`, `tree_meta`, `stat_cache`) and an atomic `.meta.json` per checkout.
- [ ] Implement fast Git manifest sync (`git ls-tree` + `git status --porcelain=v1 -z`) and non-Git folder sync with stat caching and blob GC.
- [ ] Implement precision-tiered edge resolution (`exact_file`, `imported`, `unique`, `ambiguous`) and all CLI subcommands (`status`, `map`, `search`, `outline`, `symbol`, `callers`, `callees`, `imports`, `importers`, `impact`).
- [ ] Write and pass `Tests/test_code_graph.py` covering all 6 language families, multi-worktree overlay isolation, impact analysis, FTS5 search, and high-collision filtering.

### Task 3: Wire `meridian-graph` CLI, Researcher gate, and agent prompts

**Files:**
- Modify: `Sources/streams.py`, `Tests/test_researcher.py`

- [ ] Allowlist `meridian-graph` read-only subcommands in `READ_ONLY_COMMANDS` and add negative/positive tests in `Tests/test_researcher.py`.
- [ ] Inject concise `CODE_GRAPH_GUIDE` into `agent_context` and `researcher_context` when `meridian-graph` is available.
- [ ] Add detached background warm-up (`ensure_warm`) on launch plus `graph-warm` and `graph-rebuild` bridge actions without holding `bridge.lock`.

### Task 4: Add Reviewer blast radius and Inspector status row

**Files:**
- Modify: `Sources/workstream_review.py`, `Sources/streams.py`, `Sources/Meridian.swift`, `Sources/WorkstreamInspector.swift`
- Test: `Tests/test_workstream_review.py`, `Tests/MeridianTests/CodeGraphStatusTests.swift`

- [ ] Compute bounded `code_graph.review_impact` (5 s / 6 KB budget, silent fallback) in `workstream_review.handoff`, save `impact.txt`, and include `blastRadius` in `run_model`.
- [ ] Attach O(1) `codeGraph` status from `.meta.json` in `streams.streams()`.
- [ ] Decode `CodeGraphStatus` safely on `Stream` and render the compact `Code graph` row with refresh action in `WorkstreamInspector.swift`.

### Task 5: Verify test suites, self-hosting probe, and review handoff

**Files:**
- Create: `scripts/probes/code_graph_probe.py`

- [ ] Build `build/Meridian.app` via `./build.sh` and check `otool -L`, `lipo -archs`, `--version`, and `meridian-graph`.
- [ ] Run `scripts/probes/code_graph_probe.py`, `swift test`, and `scripts/test_parallel.py -j 4`.
- [ ] Close Beads child tasks, create one single clean commit on `worktreeBase`, and submit the Meridian review handoff with unedited evidence.
