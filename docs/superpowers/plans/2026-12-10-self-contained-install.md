# Self-contained Install and Onboarding Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Meridian installs with one `curl | sh` command, ships its own `bd` and `dtach`, runs bots on Claude Code or Codex instead of Hermes, and guides a new user through what is still missing on first launch.

**Architecture:** The Python bridge (`Sources/*.py`) keeps its structure. Hermes calls in `manager_brain` and `streams` are replaced by one provider-neutral runner, `manager_brain.agent_reply`. Helpers are fetched and pinned by `scripts/helpers.sh` into `Contents/Helpers`, which `streams.py` puts first on `PATH`. Release and install are shell scripts. A Swift `SetupCheck` gate runs before any bridge call, and a `SetupSheet` view shows the checklist.

**Tech Stack:** Python 3 (stdlib, `unittest`), Swift 6.2 / SwiftUI (macOS 15), POSIX `sh`, `gh`, `ditto`, `codesign`.

**Spec:** `docs/superpowers/specs/2026-12-10-self-contained-install-design.md`

## Global Constraints

- macOS 15+, Swift tools 6.2. Python code must run on `/usr/bin/python3` (CLT, Python 3.9). No `match`, no `X | Y` type unions at runtime.
- Pinned helpers:
  - Beads `1.3.4`: `beads_1.3.4_darwin_arm64.tar.gz` sha256 `b08a9c15bff80c42235f32946f94a6566a7d90944fe8afe45f3fd2f350596cdb`, `beads_1.3.4_darwin_amd64.tar.gz` sha256 `05e713a2da8eeaba40b924184735d9a34d2da8669e4d3ac50cc716605ba10640`, from `https://github.com/steveyegge/beads/releases/download/v1.3.4/`.
  - dtach `0.9`: `https://downloads.sourceforge.net/project/dtach/dtach/0.9/dtach-0.9.tar.gz` sha256 `32e9fd6923c553c443fab4ec9c1f95d83fa47b771e6e1dafb018c567291492f3`.
- Bundle layout: `Meridian.app/Contents/Helpers/{bd,dtach}`, `Meridian.app/Contents/Resources/ThirdParty/{beads-LICENSE,dtach-COPYING,NOTICE}`.
- Release artifacts: `Meridian-<VERSION>-arm64.zip`, `Meridian-<VERSION>-x86_64.zip`, `SHA256SUMS`, `dtach-0.9.tar.gz`. Releases are always created with `--draft`.
- The install command in the README is exactly `curl -fsSL https://raw.githubusercontent.com/katspaugh/meridian/main/install.sh | sh`.
- The bot agent setting is the key `bot_agent` in `manager/config.json`, with value `"claude"` or `"codex"`. When absent, `claude` is used if installed, else `codex`.
- Model keys are per agent: `claude_model`, `claude_fallback_model`, `codex_model` and `codex_fallback_model`. Legacy `model` and `fallback_model` are read only as the Claude keys. With no key set, the CLI's own default model is used (no `--model`/`-m`). `effort` is shared. `hermes_model` and `hermes_fallback_model` are ignored.
- The spec section "Calls made after the builder check" is binding.
- No user-facing text may mention Hermes, `brew install dtach`, or `brew install beads`.
- Never run `install.sh` against `/Applications/Meridian.app` (this session runs from it). Never run `gh release create` without the owner's approval.
- Run the Python tests with `/usr/bin/python3 -m unittest discover -s Tests -p 'test_*.py'`. Run the Swift tests with `swift test`.

## Review Focus

1. **A user with only Codex installed** opens Manager Home Chat and gets a Codex session, not an error. Background assessments also run on Codex. Tests: Task 1 `test_codex_runner_*`, Task 3 `test_codex_home_chat_*`.
2. **A Homebrew `bd` of a different version on `PATH`**: the bundled `bd` must still win for the bridge and in the path handed to agents. Test: Task 5 `test_bundled_helpers_come_first_on_path`.
3. **A Mac without Command Line Tools**: the app must not spawn `/usr/bin/python3` before the tools exist. Test: Task 8 `testBridgeIsGatedUntilToolsExist`.
4. **Upgrading with a live `meridian-hermes-manager` dtach session**: it is stopped once, and a new agent chat opens on `meridian-bot-manager`. Test: Task 3 `test_upgrade_stops_live_hermes_chat_once`.
5. **Re-running `install.sh` while Meridian is open or already installed** replaces the app cleanly, and a checksum mismatch aborts without touching the existing install. Test: Task 7 `Tests/install_test.sh` cases `upgrade` and `bad-checksum`.

---

## Phase 1: Bots without Hermes

### Task 1: Provider-neutral agent runner for assessments

**Files:**
- Modify: `Sources/manager_brain.py`. Replace `_environment`, `_model_route` and `hermes_reply`, and update `consult` and `config`.
- Test: `Tests/test_manager_brain.py`. Rewrite `setUp` and the command tests. Keep the lookup and schema tests unchanged.

**Interfaces:**
- Produces:
  - `bot_agent(root) -> str | None`: returns `"claude"` or `"codex"` from `config(root)["bot_agent"]` if that CLI is on `PATH`, else the first installed of `("claude", "codex")`, else `None`.
  - `agent_reply(provider: str, query: str, *, timeout: float, cwd: Path, env: dict, model: str | None = None, effort: str | None = None, system: str | None = None, mode: str = "none", allow: tuple = (), writable: tuple = ()) -> str`: returns the agent's final text. Raises `UsageLimit` on a limit, `ValueError` on any other failed run, and `subprocess.TimeoutExpired` on timeout.
    - `mode="none"`: no tools.
    - `mode="web"`: web fetch and search only.
    - `mode="user"`: the user's own tools and permissions, plus `allow` (Claude `--allowedTools` rules) and `writable` (Codex writable roots).
  - `models(root, provider) -> list[str]`: the primary model and the distinct fallback model for that provider, using the per-agent keys from Global Constraints. Returns `[None]` when no model is set.
  - `agent_environment() -> dict`: `os.environ` minus `LINEAR_API_KEY`, `CLAUDECODE`, `CLAUDE_PID`, `CLAUDE_EFFORT`, `ANTHROPIC_API_KEY`, `ANTHROPIC_AUTH_TOKEN`, and keys starting with `CLAUDE_CODE_` or `HERMES_`.
  - `AGENT_NAMES = {"claude": "Claude Code", "codex": "Codex"}`.

- [ ] **Step 1: Write the failing tests** in `Tests/test_manager_brain.py`.
  - In `setUp`, patch `brain.shutil.which` as `lambda tool: f"/usr/local/bin/{tool}"` and drop the `_model_route` patch.
  - Add `claude_reply(output)`, which returns `Mock(returncode=0, stdout=json.dumps({"type": "result", "is_error": False, "result": json.dumps(output)}))`.
  - Add tests:
    - `test_claude_runner_builds_a_toolless_command`:
      - `args[0] == "/usr/local/bin/claude"`.
      - Contains `"-p"`, `"--safe-mode"`, `"--no-session-persistence"`; `args[args.index("--tools")+1] == ""`; `args[args.index("--output-format")+1] == "json"`; `args[args.index("--setting-sources")+1] == "project"`.
      - `"CONTEXT"` is not in args but is in `options["input"]`.
      - `"LINEAR_API_KEY"` and `"CLAUDECODE"` are not in `options["env"]`.
    - `test_codex_runner_reads_the_last_message`:
      - With `{"bot_agent": "codex"}` in `manager/config.json`, the run side effect writes the verdict JSON to the path after `-o` and returns `Mock(returncode=0, stdout="")`.
      - `consult` returns that verdict.
      - Args start `["/usr/local/bin/codex", "exec"]` and include `"--sandbox", "read-only"`, `"--skip-git-repo-check"`, `"--ephemeral"`, and a final `"-"`.
    - `test_codex_runner_falls_back_when_only_codex_is_installed`: `which` returns `None` for `"claude"`; `args[0]` ends with `codex`.
    - `test_no_agent_installed_sets_a_plain_error`: `which` returns `None`; `consult` returns `None`; `consult_error(root) == "Install Claude Code or Codex and sign in to enable bot assessments."`; `run.assert_not_called()`.
    - `test_usage_limit_retries_only_the_configured_fallback`: change the config to `{"fallback_model": "backup"}`. A Claude limit reply is `{"type":"result","is_error":true,"result":"You've hit your usage limit token=secret"}` with returncode 1. Same assertions as today, and `"secret"` is not in `consult_error`.
    - `test_notes_and_settings_are_utf8`: use `"model"` instead of `"hermes_model"`.
    - `test_models_are_per_agent`:
      - Config `{"model":"opus","codex_model":"gpt-x"}`: `models(root,"claude") == ["opus"]` and `models(root,"codex") == ["gpt-x"]`.
      - Config `{"model":"opus"}`: `models(root,"codex") == [None]`, and the Codex args contain no `-m`.
    - `test_investigations_get_web_tools_only`:
      - `consult(..., investigate=True)` on Claude: `args[args.index("--tools")+1] == "WebFetch,WebSearch"`.
      - On Codex: the args enable live web search, using the flag or config that `codex exec` accepts on the installed CLI. Verify it with a real `codex exec --help` before pinning it in the test.
  - Delete the Hermes-specific assertions (`--query-file`, `--toolsets`, `--provider`).

- [ ] **Step 2: Run the tests and confirm they fail**
  Run: `/usr/bin/python3 -m unittest Tests.test_manager_brain -v`
  Expected: FAIL on the new tests, because `agent_reply` is not defined and `hermes` is still used.

- [ ] **Step 3: Implement `bot_agent`, `agent_environment` and `agent_reply`, and switch `consult` to them**
  - Claude command: `[claude, "-p", "--output-format", "json", "--no-session-persistence"]`.
    - For `mode` `none` or `web`, add `["--safe-mode", "--setting-sources", "project", "--tools", "" if none else "WebFetch,WebSearch"]`.
    - For `mode="user"`, add `["--allowedTools", *allow]` when `allow` is set.
    - Add `["--model", model]` and `["--effort", effort]` when set, and `["--append-system-prompt", system]` when set.
    - Parse stdout as one JSON object. `is_error` true, or `api_error == "usage_limit_reached"`, or `LIMIT` matching `result`, means `UsageLimit`. Any other error, or a non-zero exit, means `ValueError`. Return `result`.
  - Codex command: `[codex, "exec", "--skip-git-repo-check", "--ephemeral", "-o", <tempfile>]`.
    - For `mode` `none` or `web`, add `["--sandbox", "read-only"]` plus the hardening flags `workstream_review.run_model` uses for Codex that apply to `exec`. For `web`, also enable live web search.
    - For `mode="user"`, add `["--sandbox", "workspace-write", "-c", "sandbox_workspace_write.writable_roots=" + json.dumps(list(writable))]`.
    - Add `["-m", model]` when set, and `["-c", "model_reasoning_effort=" + json.dumps(effort)]` when set. End with `"-"`.
    - The query on stdin is `system + "\n\n" + query` when `system` is set.
    - Read the final text from the temp file. A non-zero exit means `UsageLimit` when `LIMIT` matches stdout+stderr, else `ValueError`. An empty file means `ValueError`. Delete the temp file in `finally`.
  - `LIMIT` becomes `re.compile(r"hit your .{0,40}limit|usage limit|rate.limit|quota exceeded|\b429\b", re.I)`.
  - In `consult`, `provider = bot_agent(root)`. When it is `None`, set the error to the exact text above.
  - Other error strings name `AGENT_NAMES[provider]`:
    - `"{name} could not complete the assessment. Check that it is signed in."`
    - `"{name} reached its usage limit."`
    - `"{name} returned an incomplete or invalid assessment."`
  - Iterate `models(root, provider)` for the usage-limit fallback. Pass `mode="web" if investigate else "none"`. The lookup loop is unchanged.

- [ ] **Step 4: Run the tests and confirm they pass**
  Run: `/usr/bin/python3 -m unittest Tests.test_manager_brain -v`
  Expected: all PASS.

- [ ] **Step 5: Commit**: `git commit -m "Run bot assessments on Claude Code or Codex"`

### Task 2: Bot agent setting

**Files:**
- Modify: `Sources/app_settings.py` (`state`, `perform`), `Sources/AppSettings.swift` (`AppPreferences` and the `Section("Bots")` header).
- Test: `Tests/test_app_settings.py`.

**Interfaces:**
- Consumes: `manager_brain.bot_agent(root)`, `manager_brain.config(root)`.
- Produces:
  - Settings `state` adds `botAgent: "claude"|"codex"|None` (the effective agent) and `agents: [str]` (installed CLIs, in order `claude`, `codex`).
  - Action `bot-agent` with payload `{"agent": "claude"|"codex"}` writes `bot_agent` into `manager/config.json`. It keeps other keys and writes atomically through a temp file and `os.replace`. It returns `{"ok": true, "message": "Bots will use Claude Code."}` (or `Codex`). An agent that is not installed raises `ValueError("Install <name> first.")`.

- [ ] **Step 1: Write the failing tests**:
  - `test_state_reports_installed_agents_and_the_effective_bot_agent`: patch `shutil.which` for codex only; `state` gives `agents == ["codex"]` and `botAgent == "codex"`.
  - `test_bot_agent_is_saved_without_losing_other_config`: start with `{"model":"x"}`; after `perform("bot-agent", {"agent":"claude"})` the config equals `{"model":"x","bot_agent":"claude"}`.
  - `test_bot_agent_rejects_unknown_or_missing_agents`: `"hermes"` raises `ValueError`; a missing CLI raises `ValueError("Install Codex first.")`.
- [ ] **Step 2: Run and confirm FAIL**: `/usr/bin/python3 -m unittest Tests.test_app_settings -v`
- [ ] **Step 3: Implement the bridge action, then add the Swift UI.** Add a `Picker("Bot agent", …)` at the top of `Section("Bots")`, listing `agents` and calling `perform("bot-agent", payload: ["agent": value])`. When `agents` is empty, show the secondary text "Install Claude Code or Codex to use bots." in place of the picker.
- [ ] **Step 4: Run the Python tests and confirm PASS. Then run `swift build` and confirm it succeeds.**
- [ ] **Step 5: Commit**: `git commit -m "Choose the agent that runs Meridian bots"`

### Task 3: Home Chat and scheduled bots on the selected agent

**Files:**
- Modify: `Sources/streams.py` (`manager_terminal`, `run_custom_bot`), `Sources/bot_profiles.py` (remove `hermes_home`, `hermes_title`, `hermes_chat`; add `codex_has_session`), `Sources/soul_bots.py` (`last_activity`).
- Test: `Tests/test_workstream_terminals.py`, `Tests/test_soul_bots.py`.

**Interfaces:**
- Consumes: `manager_brain.bot_agent`, `manager_brain.agent_reply`, `manager_brain.agent_environment`, `manager_brain.AGENT_NAMES`.
- Produces:
  - `bot_profiles.codex_has_session(folder: Path) -> bool`: true when any `$CODEX_HOME/sessions/**/rollout-*.jsonl` (default `~/.codex/sessions`) has a first line whose `payload.cwd` equals `str(folder)`. Read at most the first line of each file.
  - Terminal key `meridian-bot-<bot>` for every bot. Manager uses `meridian-bot-manager`; the old `meridian-soul-claude` is no longer created.

- [ ] **Step 1: Write the failing tests** to replace the five Hermes tests named in `test_workstream_terminals.py` (`test_manager_starts_hermes_on_upgrade…`, `test_custom_bot_sends_scheduled_prompt_to_hermes`, `test_bot_chats_have_independent_sockets…`, `test_saved_claude_transcript_is_available…`, `test_home_chats_get_separate_named_hermes_sessions`):
  - `test_claude_home_chat_resumes_its_session`:
    - `args[:6] == ["dtach","-n",str(path),"-r","winch","claude"]`.
    - `--session-id <sid>` on first launch; `--resume <sid>` once a transcript exists. `sid` is `bot_profiles.chat_session_id(folder)`.
    - `--append-system-prompt` contains `"manager-tell"`.
    - `cwd == chat_folder(root, "manager")`.
    - `MERIDIAN_ISSUE` and `CLAUDECODE` are not in env.
  - `test_codex_home_chat_starts_then_resumes`:
    - Config `bot_agent: codex`.
    - When `codex_has_session` is false: args are `["dtach","-n",path,"-r","winch","codex","-c","developer_instructions=" + json.dumps(guide)]`.
    - When it is true: the same args followed by `"resume","--last"`.
  - `test_bot_chats_have_independent_sockets_and_folders`: manager, scout and reviews give three distinct paths and cwds; live sockets are reused without `run`; `"../unknown"` raises `ValueError`.
  - `test_upgrade_stops_live_hermes_chat_once`:
    - `meridian-hermes-scout` is live.
    - `manager_terminal("scout")` calls `stop_session` with that socket's processes, then launches.
    - A second call (socket gone) does not call `stop_session`.
  - `test_no_bot_agent_installed_raises_plain_error`: `ValueError("Install Claude Code or Codex to open a Meridian bot chat.")`.
  - `test_custom_bot_runs_prompt_with_tools`:
    - Patch `manager.brain.agent_reply`.
    - Called with `(provider, profile["prompt"])`, `mode="user"`, `system` containing `profile["id"]`, and `timeout=900`.
    - `allow == (f"Bash({bridge} *)",)`, where `bridge` is the same `env MERIDIAN_HOME=… BEADS_DIR=… python streams.py` string the guide uses.
    - `writable == (str(ROOT),)`.
  - In `test_soul_bots.py`, replace `test_home_chat_activity_follows_the_selected_hermes_profile` with `test_home_chat_activity_uses_the_transcript_mtime`.
- [ ] **Step 2: Run and confirm FAIL**: `/usr/bin/python3 -m unittest Tests.test_workstream_terminals Tests.test_soul_bots -v`
- [ ] **Step 3: Implement.**
  - Keep the guide text exactly as today.
  - Drop the `workdir/hermes-chat`, `AGENTS.md` and `.refresh-hermes-prompt` handling.
  - Claude gets the guide through `--append-system-prompt` on every launch, so a changed prompt applies on the next reconnect. Codex gets it through `-c developer_instructions=` on every launch.
  - The legacy-transcript line ("Prior Claude Home Chat history…") is removed, because Claude now resumes that same `sid` directly.
  - Before launching, if `meridian-hermes-<bot>` is in `terminals()`, run `stop_session(session_processes(TERMINALS / key))` and unlink the socket.
  - `run_custom_bot` passes `cwd=folder`, `env=agent_environment()` plus `MERIDIAN_HOME`/`BEADS_DIR`, and `system=guide`, and maps any exception except `TimeoutExpired` to `ValueError(f"{name} could not complete the scheduled check. Check that it is signed in.")`.
- [ ] **Step 4: Run all Python tests and confirm PASS**: `/usr/bin/python3 -m unittest discover -s Tests -p 'test_*.py'`
- [ ] **Step 5: Commit**: `git commit -m "Open bot Home Chats in Claude Code or Codex"`

### Task 3b: Reviewer runs only installed agents

**Files:**
- Modify: `Sources/workstream_review.py:190-194` (the `for provider in NAMES` loop) and the review-completeness rule behind `streams.py:646`, plus `docs/workstreams.md` (Reviewer paragraph).
- Test: `Tests/test_workstream_review.py`.

- [ ] **Step 1: Write the failing tests**:
  - `test_review_queues_only_installed_reviewers`: `which` finds only `codex`, so one `workstream_reviewers` row is queued, with provider `codex`.
  - `test_single_reviewer_review_is_complete`: that one reviewer finishes, so the stream is not shown as "Reviewer could not finish".
  - `test_no_reviewer_installed_skips_review`: no CLI is found, so no review row is created and the handoff is not blocked.
- [ ] **Step 2: Run and confirm FAIL**: `/usr/bin/python3 -m unittest Tests.test_workstream_review -v`
- [ ] **Step 3: Implement.** Queue a provider only when `shutil.which(provider)` finds it. Completeness counts the queued reviewers, not `NAMES`.
- [ ] **Step 4: Run the full Python suite and confirm PASS.**
- [ ] **Step 5: Commit**: `git commit -m "Run automatic reviews with the agents that are installed"`

### Task 4: Remove the remaining Hermes text

**Files:**
- Modify: `Sources/manager.py:68` (`UNREACHABLE`), `Sources/ManagerView.swift:294-297`, `Sources/BotPrompts.swift:83`, `Tests/test_manager_actions.py:26`, `Tests/manager_live.py`, `README.md`, `docs/bots.md`.

- [ ] **Step 1: Make the replacements.**
  - `UNREACHABLE` becomes `"Meridian could not be reached. Check that Claude Code or Codex is installed and signed in, then try again."`. Mirror it in the test.
  - The `ManagerView` button becomes `"Reconnect"`, and the progress text becomes `"Opening Home Chat…"`.
  - In `BotPrompts`, replace "exit Hermes and reconnect" with "exit the chat and reconnect".
  - `manager_live.py` calls `agent_reply` with `bot_agent(root)`.
  - Docs: remove every Hermes paragraph, and say that bots use the agent chosen in **Settings → Bots → Bot agent**.
- [ ] **Step 2: Verify**: `grep -rni hermes Sources Tests README.md docs/bots.md docs/workstreams.md docs/integrations.md` prints nothing. The full Python suite passes, and `swift build` succeeds.
- [ ] **Step 3: Commit**: `git commit -m "Remove Hermes from bots and docs"`

## Phase 2: Bundled helpers

### Task 5: Fetch, bundle and prefer `bd` and `dtach`

**Files:**
- Create: `scripts/helpers.sh`, `Assets/ThirdParty/NOTICE`.
- Modify: `build.sh`, `Sources/streams.py:42` and `:937`, `.gitignore` (add `build/`, if not present).
- Test: `Tests/test_helpers_path.py`.

**Interfaces:**
- Produces:
  - `scripts/helpers.sh ARCH OUTDIR`: `ARCH` is `arm64` or `x86_64`. Writes `OUTDIR/bd`, `OUTDIR/dtach`, `OUTDIR/beads-LICENSE`, `OUTDIR/dtach-COPYING` and `OUTDIR/dtach-0.9.tar.gz`, caching in `build/helpers/<ARCH>/`. Exits non-zero on any checksum mismatch.
  - `build.sh` honours `ARCH` (default `$(uname -m)`) and `OUT` (default `build`), and builds `$OUT/Meridian.app` for that arch with helpers.
  - `streams.helper_dir() -> Path | None`: `Path(__file__).resolve().parent.parent / "Helpers"` if that directory exists, else `None`.

- [ ] **Step 1: Write the failing test** `test_bundled_helpers_come_first_on_path`:
  - Import `streams` from a temp copy laid out as `X.app/Contents/Resources/streams.py` next to `X.app/Contents/Helpers/bd` (an executable stub), with `/opt/homebrew/bin` on `PATH`.
  - Assert `shutil.which("bd")` resolves to the stub, and that `os.environ["PATH"].split(":")[0]` is the Helpers directory.
  - Add `test_missing_dtach_message_has_no_brew_hint`: patch `which` to `None`; `launch()` raises with `"Reinstall Meridian"` in the message.
- [ ] **Step 2: Run and confirm FAIL**: `/usr/bin/python3 -m unittest Tests.test_helpers_path -v`
- [ ] **Step 3: Implement.**
  - In `streams.py` (`helper_dir`), prepend it to `PATH` before the existing append. Agent terminals inherit it through `terminal_environment`, which is intended (see the spec). Plain shell tabs are not adjusted.
  - Replace the dtach error with `"Meridian's bundled tools are missing. Reinstall Meridian."`.
  - `helpers.sh`:
    - `curl -fL`, then `shasum -a 256 -c`.
    - Unpack `bd` and `LICENSE` from the Beads tarball.
    - Build dtach with `./configure CFLAGS="-arch $ARCH -mmacosx-version-min=15.0" --host=$ARCH-apple-darwin && make`.
    - Afterwards, `lipo -archs` must equal `$ARCH` for both binaries.
  - `build.sh`:
    - `swift build -c release --arch $ARCH`.
    - Copy helpers into `Contents/Helpers`, and licenses plus `NOTICE` into `Contents/Resources/ThirdParty`.
    - Sign `Contents/Helpers/*` first, then the app. Keep `MERIDIAN_SIGN_IDENTITY`.
  - `NOTICE` names Beads (MIT, upstream URL) and dtach (GPL-2.0-or-later, upstream URL), and states that the dtach source is attached to each release.
- [ ] **Step 4: Verify**:
  - The Python test passes.
  - `./build.sh` succeeds.
  - `build/Meridian.app/Contents/Helpers/bd --version` prints `bd version 1.3.4`.
  - `otool -L` on both helpers lists only `/usr/lib` and `/System` paths.
  - `codesign --verify --deep --strict build/Meridian.app` exits 0.
- [ ] **Step 5: Commit**: `git commit -m "Bundle pinned bd and dtach in Meridian.app"`

## Phase 3: Release and install

### Task 6: `scripts/release.sh`

**Files:**
- Create: `scripts/release.sh`.
- Modify: `build.sh` (accept `VERSION` and write it to `CFBundleShortVersionString`).

**Interfaces:**
- Consumes: `build.sh` with `ARCH`, `OUT` and `VERSION`, and the outputs of `scripts/helpers.sh`.
- Produces: `scripts/release.sh VERSION [--publish]`. Without `--publish` it only builds into `dist/<VERSION>/`. With it, it also runs `gh release create v<VERSION> --draft --title "Meridian <VERSION>" --notes-file <generated>` and uploads the four artifacts.

- [ ] **Step 1: Implement.**
  - For each arch, run `OUT=dist/<VERSION>/<arch> ARCH=<arch> VERSION=<VERSION> ./build.sh`, then `ditto -c -k --keepParent …/Meridian.app dist/<VERSION>/Meridian-<VERSION>-<arch>.zip`.
  - `(cd dist/<VERSION> && shasum -a 256 Meridian-*.zip > SHA256SUMS)`.
  - Copy `dtach-0.9.tar.gz` from the helper cache.
  - Refuse to run with a dirty git tree, or when `VERSION` does not match `^[0-9]+\.[0-9]+\.[0-9]+$`.
- [ ] **Step 2: Verify**:
  - `scripts/release.sh 0.2.0` produces both zips and `SHA256SUMS`.
  - `shasum -c` passes.
  - Unzipping the x86_64 zip gives `lipo -archs …/MacOS/Meridian` = `x86_64` and the same for `Helpers/bd`.
  - Do **not** pass `--publish`.
- [ ] **Step 3: Commit**: `git commit -m "Add release script for per-architecture builds"`

### Task 7: `install.sh` and README

**Files:**
- Create: `install.sh`, `Tests/install_test.sh`.
- Modify: `README.md` (install section).

**Interfaces:**
- Produces: `install.sh`, which reads `MERIDIAN_VERSION` (default: latest), `MERIDIAN_PREFIX` (default `/Applications`, falling back to `~/Applications` when it is not writable) and `MERIDIAN_DOWNLOAD_BASE` (default `https://github.com/katspaugh/meridian/releases`; used by tests).

- [ ] **Step 1: Write the failing test** `Tests/install_test.sh`. It builds a fake release directory from a tiny fake `Meridian.app` zip, serves it with `python3 -m http.server` on a free port, and runs `install.sh` with `MERIDIAN_PREFIX=$(mktemp -d)` and `MERIDIAN_DOWNLOAD_BASE=http://127.0.0.1:$PORT`. Cases:
  - `fresh`: the app exists under the prefix, and no quarantine xattr is present (`xattr -p com.apple.quarantine` fails).
  - `upgrade`: a second run with a new version replaces the app (check a marker file).
  - `bad-checksum`: a corrupted zip makes the script exit non-zero and leaves the previous app intact.
  - `arch`: with `uname -m` faked to `x86_64` through a `PATH` shim, the x86_64 zip is fetched.
  - The test sets `MERIDIAN_NO_OPEN=1`, so `install.sh` skips `open`.
- [ ] **Step 2: Run and confirm FAIL**: `sh Tests/install_test.sh`
- [ ] **Step 3: Implement `install.sh`** (POSIX `sh`, `set -eu`).
  - Resolve the latest version by following the redirect of `$BASE/latest` (`curl -fsSLI -o /dev/null -w '%{url_effective}'`) and taking the trailing `v<version>`.
  - Download into `mktemp -d`, verify against `SHA256SUMS`, and unzip with `ditto -x -k`.
  - If Meridian is running (`pgrep -x Meridian`), ask "Meridian is running. Quit it to update? [y/N]", reading from `/dev/tty`. On yes, quit it with `osascript -e 'quit app "Meridian"'`; otherwise exit 1.
  - Move the old app to the temp dir, move the new one in, and on failure move the old one back.
  - Finally `open` the app, unless `MERIDIAN_NO_OPEN` is set.
  - Print one closing line: "Meridian <version> is installed in <path>."
- [ ] **Step 4: Run and confirm PASS**: `sh Tests/install_test.sh`
- [ ] **Step 5: Rewrite the README install section.**
  - Requirements: macOS 15+, plus Claude Code or Codex. The app helps with the rest.
  - The one-line command.
  - A note: "If you download the zip in a browser instead, macOS blocks the first launch. Open System Settings → Privacy & Security and click Open Anyway."
  - A note: "After each update macOS may ask again for access to folders."
  - Move today's `swift`/`./build.sh` steps under "Build from source" and drop `brew install beads dtach`.
- [ ] **Step 6: Commit**: `git commit -m "Add one-line installer"`

## Phase 4: First-run setup

### Task 8: `SetupCheck` model and bridge gate

**Files:**
- Create: `Sources/SetupCheck.swift`.
- Modify: `Sources/Meridian.swift` (`Bridge.run`, near line 145).
- Test: `Tests/MeridianTests/SetupCheckTests.swift`.

**Interfaces:**
- Produces:
  - `enum SetupItem: String, CaseIterable { case commandLineTools, agent, github, helpers }`.
  - `enum SetupStatus: Equatable { case ok(String), missing(String), signedOut(String) }`. Each case carries the row's detail text.
  - `struct SetupReport { var items: [SetupItem: SetupStatus]; var ready: Bool }`. `ready` is true when `commandLineTools` and `helpers` are `.ok`, and `agent` is `.ok` or `.signedOut`. Sign-in never blocks.
  - `enum SetupCheck`:
    - `static func parseClaudeAuth(_ output: String) -> Bool`: JSON `loggedIn == true`.
    - `static func parseCodexLogin(_ output: String, exitCode: Int32) -> Bool`: exit 0 and output contains "Logged in".
    - `static func run() async -> SetupReport`: runs the checks, each with a 10-second timeout.
      - Agent and `gh` CLIs are located on the bridge's `PATH`: the app's `PATH` plus `~/.local/bin`, `/opt/homebrew/bin` and `/usr/local/bin`, as at `streams.py:42`.
      - If a CLI is missing there but `/bin/zsh -lc 'command -v <cli>'` finds it, the row is `.missing("Found in <dir>, which Meridian can't see. Link it into ~/.local/bin.")`.
    - `static var toolsReady: Bool` (main-actor isolated): the last known CLT result.
  - `Bridge.run` throws `SetupError.toolsMissing` (`LocalizedError`, text "Install Command Line Tools to continue.") without spawning a process while `SetupCheck.toolsReady` is false.

- [ ] **Step 1: Write the failing tests**:
  - `testParsesClaudeAuthStatus`: JSON with `"loggedIn": true` → true; `false` → false; garbage → false.
  - `testParsesCodexLoginStatus`: `("Logged in using ChatGPT", 0)` → true; `("Not logged in", 1)` → false.
  - `testReadinessIgnoresGitHub`: CLT, agent and helpers `.ok`, github `.missing` → `ready`.
  - `testSignedOutAgentDoesNotBlock`: agent `.signedOut`, others `.ok` → `ready`. Agent `.missing` → not `ready`.
  - `testBridgeIsGatedUntilToolsExist`: with `toolsReady = false`, `Bridge.run(["list"])` throws `SetupError.toolsMissing`.
- [ ] **Step 2: Run and confirm FAIL**: `swift test --filter SetupCheckTests`
- [ ] **Step 3: Implement.**
  - CLT is `.ok` when `/usr/bin/xcode-select -p` exits 0 and `/usr/bin/python3 -c ''` exits 0. Run `xcode-select -p` first; if it fails, do not run `python3`, because the stub would pop a dialog.
  - Helpers are `.ok` when `Bundle.main.bundleURL/Contents/Helpers/{bd,dtach}` are executable.
  - For an unbundled `swift run` build, helpers count as `.ok` when `bd` and `dtach` are on `PATH`.
  - The agent is `.ok` if either CLI is installed and signed in; `.signedOut` if one is installed but neither is signed in; `.missing` otherwise.
- [ ] **Step 4: Run and confirm PASS**: `swift test --filter SetupCheckTests`
- [ ] **Step 5: Commit**: `git commit -m "Check setup before the first bridge call"`

### Task 9: Setup sheet and Help menu

**Files:**
- Create: `Sources/SetupSheet.swift`.
- Modify: `Sources/Meridian.swift` (`MeridianApp`: run `SetupCheck.run()` at launch and present the sheet; `TerminalCommands`: add `CommandGroup(replacing: .help) { Button("Setup Meridian…") }`), `Sources/AttentionNotifications.swift:55` (start polling only after setup is ready).

**Interfaces:**
- Consumes: `SetupCheck.run()`, `SetupReport`, `SetupItem`, `SetupStatus`.

- [ ] **Step 1: Implement the sheet.**
  - One row per item: title, detail text, status icon, and one action. "Optional" is marked on GitHub.
  - Actions:
    - CLT **Install** runs `/usr/bin/xcode-select --install`.
    - Agent **Copy install command** copies `curl -fsSL https://claude.ai/install.sh | bash` for Claude Code, plus a link to `https://developers.openai.com/codex/cli/` for Codex.
    - **Sign in** opens macOS Terminal with `claude` or `codex login` by writing a temporary `.command` file (mode 0700) and running `open` on it.
    - GitHub **Sign in** does the same with `gh auth login`.
    - Helpers **Reinstall** copies the install command.
  - While the sheet is open, it rechecks every 3 seconds.
  - **Continue** is enabled when `report.ready`, then dismisses the sheet and lets polling start.
  - The sheet appears automatically only when `!ready`.
- [ ] **Step 2: Verify**:
  - `swift build` succeeds, and the full `swift test` passes.
  - Run the built app with `PATH` stripped of `claude` and `codex` (`env PATH=/usr/bin:/bin build/Meridian.app/Contents/MacOS/Meridian`). The sheet shows **A coding agent** as missing, and no bridge errors appear in the workstream log.
  - Take a screenshot for the handoff.
- [ ] **Step 3: Commit**: `git commit -m "Guide new users through setup on first launch"`

### Task 10: End-to-end check and handoff

- [ ] Run `/usr/bin/python3 -m unittest discover -s Tests -p 'test_*.py'`, `swift test` and `sh Tests/install_test.sh`. All must pass.
- [ ] Run `scripts/release.sh <next version>` without `--publish`, and install its arm64 zip with `MERIDIAN_PREFIX=$(mktemp -d) MERIDIAN_DOWNLOAD_BASE=<local server> MERIDIAN_NO_OPEN=1 sh install.sh`. Then launch the installed copy from that prefix and confirm a Home Chat opens on the selected agent.
- [ ] Record remaining gaps: a clean Mac without CLT was not tested unless a VM is available, and publishing the draft release stays with the owner.
