# Code graph indexer — design

Date: 2026-12-24. Status: draft for owner review.

**As built.** Where these differ from an earlier draft, this text describes the code:

- The C driver is `scripts/meridian_ts.c`, about 1,300 lines. It walks the syntax tree in C and runs no `.scm` queries. It reads file contents from its input and never opens a file.
- A parsed file is keyed by parser build, language and Git blob ID, because the same bytes parse differently in another language or parser build.
- Each checkout has its own status file and warm-up. The checkouts of a repository share one database.
- An agent whose sandbox forbids writing, such as a Codex question, queries a copy of the index in memory.

## Intent

Coding agents spend a large share of their turns and token budgets scanning repositories with repeated `grep`, `find`, and full-file reads just to learn where symbols live and who calls them. Google's open-source **SpannerCG** (`cloudspannerecosystem/spannercg`) showed roughly 50% fewer tokens and 65% fewer tool calls when agents query a structural symbol, call, and import graph instead.

In Meridian, a local code graph solves three problems at once:

1. **Cold exploration in workstreams and questions.** Every new workstream (Claude Code, Codex CLI, OpenCode 2, Antigravity) and every read-only **Researcher** (`⌘⇧N`) session rediscovers repository structure from scratch.
2. **Shared yet isolated APFS worktrees.** Parallel workstreams branch from the same `sourceFolder` and share 99%+ of their tracked files. Indexing each checkout separately wastes CPU and disk, while sharing one mutable index leaks uncommitted edits between streams.
3. **Blind spots in tool-less pre-PR review.** Fable and Codex reviewers run without shell or file-search tools (`--tools ""` and `--disable shell_tool` in `Sources/workstream_review.py:512-527`) on the captured diff snapshot alone. When a change alters a function's signature or contract, reviewers cannot see untouched callers outside `change.diff`.

## Goals

- Self-contained local indexing with zero cloud services, zero Docker containers, zero Node or Rust build requirements, and **nothing written into user repositories**.
- Accurate multi-language AST extraction for **Swift, Python, TypeScript/TSX, JavaScript, Go, and Rust** via a pinned, bundled C Tree-sitter helper (`Contents/Helpers/meridian-ts`).
- Content-addressed blob indexing so all workstreams of a repository share parsed AST blobs while each worktree queries its exact live branch and uncommitted working-tree overlay in tens of milliseconds.
- One read-only CLI (`Contents/Helpers/meridian-graph`) available on `PATH` to Claude Code, Codex CLI, OpenCode 2, Antigravity, plain terminals, and read-only **Researcher** questions (allowlisted in `READ_ONLY_COMMANDS` in `Sources/streams.py`).
- Automatic **Blast Radius** summary attached to pre-PR review packets (`Sources/workstream_review.py`) listing untouched external callers, conformers, and importers of modified symbols.
- Light, zero-overhead **Code graph** status row in `WorkstreamInspector.swift` backed by a small cached metadata file so `streams()` and `watch` never touch SQLite or `git` during refreshes.

## Non-goals (v1)

- Compiler-backed SCIP index ingestion (`index.scip` overlays). The schema reserves edge precision values for a later phase.
- A stdio MCP server wrapper. CLI subcommands ship first so all four coding agents and read-only questions work identically without per-provider MCP config; an MCP wrapper over the same Python module can follow in Phase 2.
- An interactive visual graph canvas or Codemap viewer in SwiftUI. v1 UI is limited to the Inspector status row and a manual rebuild action.
- Cross-repository graph federation.

## Anti-goals

- **Never write files, symlinks, or `.gitignore` entries into the user's repository or worktree.** All indexes, lock files, and metadata live under `MERIDIAN_HOME/code-graphs/`.
- **Never require Rust, Cargo, Node, or Homebrew to build or run Meridian.** Xcode Command Line Tools (`clang`, `/usr/bin/python3`, `git`) remain the sole build and runtime prerequisite alongside Swift 6.2 (matching `docs/superpowers/specs/2026-12-10-self-contained-install-design.md`).
- **Never touch `activity.sqlite` or hold `bridge.lock` during indexing or graph queries.** `activity.sqlite` drives live UI wakeups via `PRAGMA data_version`; graph state stays isolated in `MERIDIAN_HOME/code-graphs/`.
- **Never block workstream creation or fail a review handoff.** Initial indexing runs asynchronously at background priority (`os.nice(10)`). If blast-radius computation times out (> 5 s) or errors inside `workstream_review.handoff`, the review proceeds without it.
- **Never weaken the Researcher read-only gate.** `python3` stays out of `READ_ONLY_COMMANDS`; only `meridian-graph` with fixed read-only subcommands and no file-output flags is allowlisted.

## Approaches considered

### Parser and language extraction

1. **Bundled C helper executable `Contents/Helpers/meridian-ts` + Python SQLite graph engine (chosen).** Tree-sitter's core library (`lib/src/lib.c`) and the six target grammars compile as plain C with Xcode CLT `clang` in `scripts/helpers.sh`, linking only `/usr/lib/libSystem.B.dylib`. Running Tree-sitter in a dedicated process gives crash isolation (a malformed file can never segfault `streams.py` or a hook), avoids `ctypes` struct-by-value ABI fragility for `TSNode` across `arm64` and `x86_64`, and parses hundreds of files per invocation at native speed.
2. **Python `ctypes` bindings to a bundled `libtree-sitter.dylib` (rejected).** `TSNode` is passed by value across the C ABI with architecture-sensitive layout, AST traversal from Python adds heavy FFI call overhead, and a grammar scanner bug would crash the calling bridge process.
3. **Porting or bundling `spannercg` via Rust/Node (rejected).** Neither Rust nor Node is installed on contributor or user Macs, and SpannerCG targets Cloud Spanner or local Spanner Omni containers.

### Multi-worktree storage

1. **Content-addressed blob store + per-worktree `tree_manifests` (chosen).** Every extracted symbol definition and outgoing reference is keyed by the file's Git blob ID, which is computed the same way for dirty and non-Git files, with its language and the parser build. Each worktree stores only its `(path, blob_key)` manifest. Parallel worktrees share 99%+ of parsed blobs without ever seeing each other's uncommitted edits, and branch switches, `Rewind…`, and `Fork…` become cache hits with zero re-parsing.
2. **One SQLite database per worktree (rejected).** Re-parses the full repository on every `⌘N` and multiplies disk usage by active workstreams.
3. **Single base graph + AST diff patching (rejected).** Fragile across checkpoint rewinds, rebases, and detached commits compared to immutable content-addressed blobs.

## Design

The work splits into four landable phases.

### Phase 1: Bundled `meridian-ts` helper (`scripts/helpers.sh` & `build.sh`)

- **Pinned sources.** `scripts/helpers.sh` fetches SHA-256-verified release tarballs into `build/helpers/<arch>/`:
  - `tree-sitter` core (`lib/src/lib.c` single-compilation-unit amalgamation + `lib/include`, MIT).
  - Six MIT-licensed grammars with pre-generated C `src/parser.c` (and `src/scanner.c` where present): `tree-sitter-swift` (using the GitHub Release `tree-sitter-swift.tar.gz` asset, which includes generated `src/parser.c` unlike the raw git tag), `tree-sitter-python`, `tree-sitter-typescript` (both `typescript` and `tsx`), `tree-sitter-javascript`, `tree-sitter-go`, and `tree-sitter-rust`.
- **C driver (`scripts/meridian_ts.c`).** C11 compiled with `clang -O2 -arch $arch -mmacosx-version-min=26.0`. Verified in `scripts/helpers.sh` with `lipo -archs` for the target architecture and `otool -L` confirming only `/usr/lib/libSystem.B.dylib`.
- **Batch protocol.** `meridian-ts parse` reads newline-delimited JSON requests (`{"id": "...", "lang": "...", "content": "..."}`) on stdin, parses and walks each file with a limit of 2 s for either step, and streams one JSONL record per file to stdout. It exits with status 3 when memory runs out, which costs only the file it was reading:
  - `defs`: `{name, qualified_name, kind, signature, doc, start_line, end_line, parent}` with `kind` in `{type, class, struct, interface, protocol, enum, extension, function, method, property, constant, module}`.
  - `refs`: `{name, receiver, kind, line, enclosing}` with `kind` in `{calls, imports, extends, implements, references}`.
- **Packaging and licenses.** `build.sh` copies `meridian-ts` into `Meridian.app/Contents/Helpers/meridian-ts`, signs it inside-out alongside `bd` and `dtach`, copies MIT license files for `tree-sitter` and the six grammars into `Contents/Resources/ThirdParty/`, and records them in `Assets/ThirdParty/NOTICE`.

### Phase 2: Content-addressed SQLite graph engine (`Sources/code_graph.py`)

- **Storage location.** Each repository has its own database at `MERIDIAN_HOME/code-graphs/<repo-id>.sqlite` (WAL mode, `synchronous=NORMAL`, `busy_timeout=5000`, mode `0600`), where `<repo-id>` is the SHA-256 of the canonical base repository path (`repository` or `sourceFolder` from workstream metadata, falling back to `folder` for folders outside Git). Beside it, each checkout has a `<repo-id>-<checkout-id>.meta.json`, written atomically with `{state, files, symbols, edges, languages, updatedAt}` for O(1) UI status reads.
- **Schema.**
  - `blobs(blob_key TEXT PRIMARY KEY, lang TEXT NOT NULL, line_count INTEGER, parsed_at REAL)`
  - `blob_defs(id INTEGER PRIMARY KEY, blob_key TEXT NOT NULL, name TEXT NOT NULL, qualified_name TEXT NOT NULL, kind TEXT NOT NULL, signature TEXT NOT NULL, doc TEXT, parent_name TEXT, start_line INTEGER NOT NULL, end_line INTEGER NOT NULL)` — indexed on `(blob_key)` and `(name)`.
  - `blob_refs(id INTEGER PRIMARY KEY, blob_key TEXT NOT NULL, from_qualified TEXT, target_name TEXT NOT NULL, receiver TEXT, kind TEXT NOT NULL, line INTEGER NOT NULL)` — indexed on `(blob_key)` and `(target_name)`.
  - `defs_fts` — SQLite FTS5 virtual table over `name`, `qualified_name`, and `signature` kept in sync with `blob_defs`, using `unicode61` with camelCase and snake_case token splitting so `reviewHandoff` matches `review`, `handoff`, and `reviewHandoff`.
  - `tree_manifests(tree_key TEXT NOT NULL, path TEXT NOT NULL, blob_key TEXT NOT NULL, lang TEXT NOT NULL, PRIMARY KEY(tree_key, path))` — indexed on `(tree_key, blob_key)`.
  - `stat_cache(folder TEXT NOT NULL, path TEXT NOT NULL, mtime_ns INTEGER NOT NULL, size INTEGER NOT NULL, blob_id TEXT NOT NULL, PRIMARY KEY(folder, path))` — avoids re-hashing unchanged dirty or non-Git files.
- **Incremental manifest sync (`sync_tree`).**
  - **Git worktrees and checkouts:** `git --no-optional-locks ls-tree -r -z HEAD` yields the path and blob ID of all tracked files without reading them from disk; `git --no-optional-locks status --porcelain -z --untracked-files=all` supplies modified, added, and deleted working-tree paths. Only dirty and untracked files are checked against `stat_cache` and hashed. Ignored directories (`node_modules`, `.build`, `.venv`, `target`, `Pods`) are skipped automatically by Git.
  - **Non-Git folders:** Directory walk skipping `.git`, `node_modules`, `.build`, `.venv`, `venv`, `target`, `Pods`, `dist`, `build`, `__pycache__`, minified files (`*.min.js`), binary files (`\0` in the first 8 KB), and files larger than 1 MB, backed by `stat_cache`.
  - A file whose key is missing from `blobs` is parsed from the bytes that Git returns for its ID, or that were just hashed, so an edit during indexing never ends up under a committed ID. A failed Git command stops the sync and keeps the last index. Parsing runs in batches of at most 200 files and 16 MB, each committed on its own, followed by a diff update of `tree_manifests` for `tree_key`.
- **Edge resolution and precision tiers.** AST-only extraction captures identifiers, receivers, and imports without compiler type inference. Cross-file edges are resolved lazily at query time against `tree_manifests` for `tree_key` and classified into four tiers. A name only matches definitions in the same language; TypeScript, TSX and JavaScript count as one (reserving `scip` for future compiler overlays):
  1. `exact_file`: target defined in the same file or enclosing type.
  2. `imported`: target defined in a file or module imported by the caller's file (relative and module path resolution for Python, TS/JS, Go, and Rust; same-target module scoping for Swift).
  3. `unique`: target identifier has exactly one definition across `tree_manifests`.
  4. `ambiguous`: target matches $2..K$ definitions (default $K = 5$). High-collision names ($> K$, such as `run`, `init`, `get`, `close`) with no same-file or import tie-breaker are excluded from automatic Reviewer blast-radius summaries and shown as `(ambiguous: N matches)` in interactive CLI queries unless `--all` is passed.
- **Garbage collection.** When total rows in `blobs` exceed 2x the unique blobs referenced by `tree_manifests` and exceed 10,000 blobs, unreferenced `blobs` rows older than 7 days are pruned. Each sync first forgets worktrees whose folder is gone.

### Phase 3: Agent and Researcher CLI (`Contents/Helpers/meridian-graph` & `Sources/streams.py`)

- **Helper wrapper.** `Contents/Helpers/meridian-graph` is a small executable wrapper invoking `/usr/bin/python3` on `code_graph.py`. Because `Contents/Helpers` is prepended to `PATH` (`Sources/streams.py:59-60`), every workstream terminal and question session runs `meridian-graph …` directly, with no spaces in the binary path and no shell variable expansion required. It infers the active worktree from `cwd` and `MERIDIAN_ISSUE`, with an optional `--repo PATH` override.
- **Subcommands.** Output is compact, deterministic plain text capped at a token-friendly budget (~8 KB default), with `--json` optional:
  - `meridian-graph map [SUBPATH] [--limit 30]` — Language breakdown, top files ranked by incoming cross-file reference count, and primary entrypoints/types.
  - `meridian-graph search QUERY [--kind KIND] [--limit 25]` — FTS5 symbol and file lookup returning `kind  qualified_name  path:start-end  signature`.
  - `meridian-graph outline PATH` — Symbol hierarchy of one file with line ranges and 1-line signatures.
  - `meridian-graph symbol QUERY [--snippet]` — Definition location(s), signature, docstring, and bounded source snippet.
  - `meridian-graph callers SYMBOL [--depth 1..3]` — Recursive $k$-hop incoming callers and references with precision tags and `path:line`.
  - `meridian-graph callees SYMBOL [--depth 1..3]` — Recursive $k$-hop outgoing calls and type references.
  - `meridian-graph imports PATH` / `meridian-graph importers PATH` — Direct file and module dependency edges.
  - `meridian-graph impact [PATH...]` — Maps branch/working-tree changes (against the workstream's `start_revision`, or for named paths) to modified symbol definitions and lists untouched external callers, subclasses/conformers, and importers.
  - `meridian-graph status [--json]` — Index summary for the active folder.
- **Read-only Researcher gate (`Sources/streams.py`).** Add `"meridian-graph": frozenset({"status", "map", "outline", "search", "symbol", "callers", "callees", "imports", "importers", "impact"})` to `READ_ONLY_COMMANDS` (`Sources/streams.py:173`). `meridian-graph` exposes no file-writing flags and never modifies the worktree.
- **Prompt guidance (`agent_context` & `researcher_context`).** When the workstream or question folder contains supported source files, add a concise 3-line instruction telling agents and Researcher to use `meridian-graph map|search|outline|symbol|callers|callees|impact` for structural navigation and impact checks before broad `grep` loops or full-file reads.
- **Background warm-up.** Opening or creating a workstream/question starts a detached background index warm-up (`os.nice(10)`, serialized per repo by an `fcntl` lock on `<repo-id>.lock`) when the checkout has no `.meta.json` yet. A `meridian-graph` query invoked during warm-up waits up to 15 s on `<repo-id>.lock` and then refreshes incrementally.

### Phase 4: Pre-PR Reviewer blast radius & light Inspector status

- **Reviewer packet enrichment (`Sources/workstream_review.py`).**
  - In `handoff()`, after capturing `change.diff`, call `code_graph.review_impact(root, meta, diff_file)` with a strict 5-second wall-clock budget and 6 KB output cap. The budget also covers finding the starting revision and reading the diff. Any timeout or error logs to `workstream_log` and returns `None` so handoffs never fail.
  - Parse `@@ -a,b +c,d @@` diff hunks against the base revision (`start_revision`) and current worktree manifest to identify deleted, renamed, signature-changed, and body-modified symbols.
  - Collect high-confidence (`exact_file`, `imported`, `unique`, and `ambiguous` with $\le 3$ candidates) 1-hop external callers, conformers/subclasses, and importing files **not modified in `change.diff`**, including each caller's `path:line` and 1-line context.
  - Store non-empty output as `impact.txt` in the review packet and include `"blastRadius"` in the JSON payload passed to `Fable reviewer` and `Codex reviewer` in `run_model()`, explicitly labeled as AST-derived external callers outside the diff.
- **Light Inspector status (`Sources/WorkstreamInspector.swift` & `Sources/streams.py`).**
  - `streams()` reads the checkout's `.meta.json` directly from disk (one stat + < 1 KB read, zero SQLite or Git work) and attaches an optional `codeGraph` field (`{state: "ready"|"indexing"|"empty", files, symbols, languages, updatedAt}`) to each workstream row.
  - In `WorkstreamInspector.swift`'s footer metadata `Grid` (beside `Repo` and `Worktree`), render one compact row when `codeGraph` is present and non-empty:
    - `Code graph` → `114 files · 1,840 symbols` (or `Indexing…`), with a `.help(...)` tooltip listing per-language counts and last update time, plus a refresh action invoking a `graph-rebuild` bridge command.

## Verification

- **Helper binary checks.** `otool -L Contents/Helpers/meridian-ts` lists only `/usr/lib/libSystem.B.dylib`; `lipo -archs` matches `arm64` and `x86_64`; a tampered cache tarball in `scripts/helpers.sh` fails checksum verification and re-downloads cleanly.
- **Unit tests (`Tests/test_code_graph.py`).** Fixtures for Swift, Python, TypeScript/TSX, JavaScript, Go, and Rust verifying:
  - Symbol extraction, FTS5 search, and $k$-hop caller/callee traversal.
  - Multi-worktree overlay isolation (an uncommitted symbol in worktree A is invisible in worktree B while shared blobs are parsed once).
  - Deleted/renamed symbols, checkpoint rewind consistency, and non-Git folder indexing.
  - Precision-tier filtering of high-collision method names (`run`, `get`, `close`).
- **Gate and review tests.** `test_read_only_command` verifies every `meridian-graph` read-only subcommand is allowed in Question sessions while shell redirections and command substitutions remain denied. `test_workstream_review` verifies `blastRadius` lists untouched external callers and degrades cleanly on timeout or error.
- **Live self-hosting check.** Build Meridian and verify against Meridian's own mixed Swift + Python codebase (`Sources/*.swift` and `Sources/*.py`): confirm real `meridian-graph` invocations in an agent terminal and a read-only Researcher (`⌘⇧N`) session, inspect a real review handoff packet's `impact.txt`, and verify the Inspector's `Code graph` row and rebuild trigger in the running app.

## Left to the builder

- Exact pinned release versions and SHA-256 checksums for `tree-sitter` and the six grammar tarballs at implementation time.
- Centrality ranking weights for `meridian-graph map`.
- Exact SwiftUI layout, icon, and tooltip copy for the `Code graph` row in `WorkstreamInspector.swift`.
