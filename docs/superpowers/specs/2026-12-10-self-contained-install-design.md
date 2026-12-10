# Self-contained install and onboarding — design

Approved by the owner on 2026-12-10.

## Intent

Today a new user has to install Swift 6.2, clone the repository, run `brew install beads dtach`, build from source, and, for bots, install Hermes Agent (a 1 GB git checkout) and configure a provider with `hermes model`. The owner wants getting from "heard of Meridian" to a first workstream to be simple and smooth.

The owner added Hermes on 2026-12-02 (`4acb002`) hoping it would make the bots self-improving. That did not happen, so Hermes no longer earns its install cost.

Eventually Meridian should install with Homebrew. For now a downloadable build on GitHub Releases is enough.

## Goals

- One command installs a working Meridian: `curl -fsSL https://raw.githubusercontent.com/katspaugh/meridian/main/install.sh | sh`.
- The app carries its own `bd` and `dtach`. Nothing has to be installed with Homebrew.
- Bots work with the agent CLI the user already has (Claude Code or Codex). Hermes is not needed.
- On first launch the app shows what is still missing, in plain words, and helps fix each item. The user never sees a raw error such as "Install dtach with brew install dtach".
- Building from source with `./build.sh` keeps working for contributors.

## Non-goals

- Code signing with a Developer ID, notarization, a Homebrew cask, CI release automation, and auto-update. These come later. The owner chose the free path for now.
- Making bots self-improving.
- Installing Claude Code or Codex on the user's behalf. The app links to their installers and checks the result.
- Importing Hermes chat history.

## Anti-goals

- A download that macOS blocks on first launch, with no clear way forward.
- Bundled helpers silently losing to an older or newer Homebrew `bd` that writes to the same task database.
- Calling the Python bridge before the app knows Python is present. On a Mac without Command Line Tools, `/usr/bin/python3` is a stub that pops a system install dialog, so the bridge would fail with confusing errors.

## Constraints and facts

- Signing: this Mac only has an "Apple Development" identity. Without a "Developer ID Application" certificate, the app cannot be notarized.
- Quarantine: macOS applies quarantine to downloads from browsers but not to files fetched with `curl`. An ad-hoc signed app that was installed with `curl` opens without a Gatekeeper prompt. A browser-downloaded zip is blocked on macOS 15 until the user clicks **Open Anyway** in System Settings → Privacy & Security.
- Ad-hoc signatures change on every build, so macOS forgets folder-access permissions on every update (see the comment in `build.sh`). The README states this.
- The app runs all logic through `/usr/bin/python3` (`Meridian.swift:147`, `:307`). Workstreams need `git`. Both come from Xcode Command Line Tools (CLT). CLT stays a prerequisite. The app checks for it and offers to install it. It does not bundle Python.
- `bd`: the official release `beads_<ver>_darwin_{arm64,amd64}.tar.gz` (MIT) has SHA-256 checksums in `checksums.txt`. It links only system libraries. The Homebrew build links Homebrew's `icu4c`, so it cannot be bundled. Each binary is about 144 MB uncompressed and 48 MB compressed.
- `dtach` 0.9 is GPL-2.0-or-later, about 53 KB, and links only system libraries. It is built from source. Its license text ships in the app, and its source tarball is attached to each release.
- GhosttyKit's macOS slice is `arm64_x86_64`, so Intel builds are possible.
- Agents receive an absolute `bd` path from `shutil.which("bd")` (`streams.py:359`). `streams.py:42` appends `~/.local/bin`, `/opt/homebrew/bin` and `/usr/local/bin` to `PATH`.
- Sign-in checks: `claude auth status` prints JSON with `loggedIn`. `codex login status` prints "Logged in …".

## Approaches considered (distribution)

1. **Developer ID signing, notarized zip on GitHub Releases.** The download opens with a double-click, and a cask is easy to add later. It costs $99 a year plus certificate setup.
2. **Ad-hoc signed per-architecture zip plus a `curl | sh` installer (chosen by the owner).** It is free, and `curl` avoids quarantine. Browser downloads still need **Open Anyway**, so the README leads with the command. The cask later needs approach 1.
3. An unsigned zip with manual instructions. Rejected: the first launch begins with an error.

## Design

The work comes in four phases. Each phase can land and be verified on its own.

### Phase 1: Bots run on Claude Code or Codex instead of Hermes

Approach: keep everything that is provider-neutral and swap only the transport.

- **Bot agent setting.** Add a **Bot agent** setting (Claude Code or Codex), stored in the manager settings. By default it uses whichever CLI is installed, preferring Claude Code when both are. It appears in Settings → Bots. It replaces `hermes_model` and `hermes_fallback_model`. The existing `model`, `fallback_model` and `effort` keys in `manager/config.json` apply to the selected agent. Old Hermes keys are ignored.
- **Assessments (`manager_brain.consult`).** Keep the current prompt, the schema matching (`_matches`) and the lookup loop (`_lookup`). In that loop the model asks, and Meridian itself runs read, search, `gh` and `bd` lookups. Only `hermes_reply` and `_model_route` are replaced, by a small per-provider runner that returns the model's final text:
  - Claude: `claude -p --safe-mode --setting-sources project --tools "" --output-format json --no-session-persistence --model … --effort …`. The run uses no tools, and the query goes on stdin.
  - Codex: `codex exec --sandbox read-only --skip-git-repo-check --ephemeral -o <tmpfile> -` with `-m` when a model is set.
  - Usage-limit detection and the one-step fallback model keep their current behavior. Error messages name the selected agent ("Check that Claude Code is signed in").
- **Scheduled custom bots (`run_custom_bot`).** Run the saved prompt as a one-shot agent call in the bot's folder, with the same guide text:
  - Claude: `claude -p --append-system-prompt <guide>`.
  - Codex: `codex exec` with the guide prepended.
  - The run keeps the user's normal permission settings. Actions that would need approval are refused in one-shot mode, and the docs already send the user to Home Chat for those. The 15-minute timeout stays.
- **Home Chat (`manager_terminal`).** Start the selected agent under `dtach`, as before `4acb002`:
  - Claude: `claude --resume|--session-id <sid> --append-system-prompt <guide>`, with `sid` from `bot_profiles.chat_session_id`. This resumes the pre-Hermes Claude conversation when one exists.
  - Codex: reuse the existing `codex-run` session handling to start or resume a bot-owned thread, with the guide supplied as instructions.
  - The terminal key becomes `meridian-bot-<bot>`. Live `meridian-hermes-*` dtach sessions are stopped once, through the existing `stop_session`, the first time a Home Chat is opened after upgrading.
  - When the guide text changes, the next launch picks it up. Claude takes the new `--append-system-prompt` on resume. For Codex, the builder decides.
- **Removal.** Remove `bot_profiles.hermes_home`, `hermes_title`, `hermes_chat`, the `HERMES_*` environment handling, the `.refresh-hermes-prompt` logic, Hermes strings in `ManagerView.swift` and `BotPrompts.swift`, and Hermes text in `README.md` and `docs/bots.md`. `soul_bots.last_activity` uses the agent transcript's modification time instead of the Hermes database.
- **Tests.** Update `test_manager_brain`, `test_soul_bots`, `test_workstream_terminals` and `test_manager_actions` for both providers, using fake `claude` and `codex` executables on `PATH`, as the tests already do for Hermes.

### Phase 2: Bundled `bd` and `dtach`

- **Layout.** Helpers live in `Meridian.app/Contents/Helpers/` (`bd`, `dtach`). Licenses live in `Contents/Resources/ThirdParty/` (`beads-LICENSE`, `dtach-COPYING`, and a short `NOTICE`).
- **Pinned versions.** A new `scripts/helpers.sh` downloads the pinned Beads release for the target architecture, verifies it against `checksums.txt` and a pinned SHA-256 recorded in the script, and builds `dtach` 0.9 from its pinned source tarball (also checked by SHA-256) for the target architecture. Results are cached in `build/helpers/<arch>/`. `build.sh` calls it, so source builds are self-contained too.
- **Lookup order.** `streams.py` prepends the bundle's `Contents/Helpers`, found relative to `streams.py`, to `PATH`, ahead of everything else. The bundled `bd` therefore always wins, including in the absolute path handed to agents. Swift code that calls `dtach` directly uses the bundled path.
- **Fallback.** With no bundle, as when running `streams.py` from a checkout in tests, the current `PATH` behavior stays.
- **Error text.** Messages that say "brew install dtach" are removed. A missing helper now means a damaged install: "Meridian's bundled tools are missing. Reinstall Meridian."

### Phase 3: Release and install scripts

- **`scripts/release.sh VERSION`**, run locally by the owner:
  - Builds release binaries for `arm64` and `x86_64` (`swift build --arch`) and assembles one app per architecture with that architecture's helpers.
  - Sets `CFBundleShortVersionString` to `VERSION`.
  - Signs ad-hoc from the inside out: helpers first, then the app.
  - Packages with `ditto -c -k --keepParent` into `Meridian-VERSION-arm64.zip` and `Meridian-VERSION-x86_64.zip`, and writes `SHA256SUMS`.
  - Creates a **draft** GitHub release with `gh release create --draft` and uploads the zips, `SHA256SUMS` and the dtach source tarball. The owner publishes the draft by hand.
  - Per-architecture zips keep each download near 50 MB, instead of about 100 MB for a universal one.
- **`install.sh`** at the repository root:
  - Detects the architecture with `uname -m`, resolves the latest release, or the one in `MERIDIAN_VERSION`, downloads the matching zip and `SHA256SUMS` with `curl`, and verifies the checksum.
  - Quits a running Meridian after asking. Its dtach sessions survive, as they do today.
  - Replaces `/Applications/Meridian.app`, or `~/Applications` when `/Applications` is not writable, and opens it.
  - Takes `MERIDIAN_PREFIX` to install elsewhere. Tests always use a temporary prefix.
  - Running it again is the upgrade path.
- **README.** Leads with the one-line install, then "Build from source" for contributors. It notes that a browser-downloaded zip needs **Open Anyway** once, and that macOS may ask for folder access again after an update.

### Phase 4: First-run setup check

Scope (my call, shown to the owner for review): a **Setup** sheet, written in Swift, that runs before the first bridge call.

- **When it appears.** It shows on launch whenever a required item is missing. **Help → Setup Meridian…** opens it at any time.
- **Checklist rows**, each with a status and one action:
  1. **Command Line Tools** (required). Check: `xcode-select -p` succeeds and `/usr/bin/python3` and `/usr/bin/git` run. Action: **Install**, which runs `xcode-select --install`. The row then rechecks every few seconds until the tools are present.
  2. **A coding agent** (required: at least one of Claude Code or Codex installed and signed in). Checks run through the user's login shell, so `PATH` matches what the terminals see: `claude auth status` and `codex login status`. Actions per state:
     - Not installed: **Copy install command**, plus a link to the official instructions.
     - Installed but signed out: **Sign in**, which opens a plain Meridian terminal running `claude` or `codex login`.
  3. **GitHub CLI** (optional; needed for PR features). Check: `gh auth status`. Action: a link to install instructions, then **Sign in**, which opens a terminal running `gh auth login`. Marked "Optional".
- **Leaving the sheet.** **Continue** is enabled once the required rows pass. The sheet then closes and the app starts normally. Until then, no bridge calls run.
- **What it leaves out.** Bundled helpers have no rows. If they are missing, the sheet shows one "Reinstall Meridian" row.

## Calls made after the builder check (the builder's own calls, for the owner to check)

- **Reviewer with one agent.** Automatic reviews start only the reviewers whose CLI is installed. One finished reviewer makes a complete review. A missing CLI no longer makes the review "Incomplete". With both CLIs installed, nothing changes.
- **Scheduled custom bots** may run Meridian's own bridge commands without approval, as they could under Hermes:
  - Claude: `--allowedTools "Bash(<bridge> *)"`.
  - Codex: `--sandbox workspace-write` with Meridian's data folder as a writable root.
  - Other actions keep the user's own permission settings.
- **Investigations keep web access**, as before Hermes and under Hermes:
  - Claude: `--tools WebFetch,WebSearch` when `investigate` is set, otherwise `""`.
  - Codex: live web search enabled for those runs.
  - Codex runs also copy Reviewer's hardening flags where they apply.
- **Models are per agent.** `claude_model`, `claude_fallback_model`, `codex_model` and `codex_fallback_model` live in `manager/config.json`. The existing `model` and `fallback_model` keys are read as the Claude keys, so the owner's `"model": "opus"` keeps working and is never sent to Codex. When no key is set, each CLI uses its own default. `effort` stays shared (`high` exists for both).
- **The setup sheet never locks the user out over sign-in.**
  - Required: CLT, and at least one agent CLI found on the same `PATH` the bridge uses (`streams.py:42`).
  - "Signed out" is a warning with a **Sign in** action. It does not block **Continue**, because API-key, Bedrock and Vertex users may report signed out while working fine.
  - When a CLI is found only through the login shell, the row says which folder it is in and that Meridian cannot see it.
- **Bundled `bd` on `PATH`.**
  - The bridge and agent terminals get `Contents/Helpers` first on `PATH`. Every terminal Meridian starts already exports `BEADS_DIR` pointing at Meridian's database, so a bare `bd` there must be the bundled one.
  - Plain shell tabs run a login shell, which may reorder `PATH`. That is accepted.

## Minimum macOS

The official Beads 1.3.4 binaries require macOS 26 (`LC_BUILD_VERSION minos 26.0`). On 2026-12-10 the owner chose to raise Meridian's minimum from macOS 15 to macOS 26 rather than build `bd` from source. `Package.swift`, the `dtach` build, `LSMinimumSystemVersion`, the README and `install.sh` all state macOS 26. `install.sh` stops on older systems before downloading anything.

## Migration for existing installs (including the owner's)

- Live `meridian-hermes-*` sessions are stopped on the first Home Chat launch, as described in Phase 1.
- The Hermes profile in `~/.hermes` is left untouched.
- `hermes_model` and `hermes_fallback_model` in `manager/config.json` are ignored, and no error is shown.
- Existing workstreams keep working. The existing `.beads` database is opened by the bundled `bd`, pinned to the version the owner runs today (1.3.4).

## Verification

- Python and Swift tests pass, with new tests for both bot providers, helper lookup order, and the setup checks' parsing of CLI output.
- `build.sh` produces an app whose `Contents/Helpers/bd --version` and `dtach` run. `otool -L` shows only system libraries.
- `release.sh` produces both zips locally, without `gh release create` unless the owner approves a draft.
- `install.sh` runs end-to-end against a locally served zip with `MERIDIAN_PREFIX` set to a temporary folder. It never touches `/Applications/Meridian.app`, because this session runs from it.
- The setup sheet is checked manually in a macOS user account or VM with no CLT or agent installed, when one is available. Otherwise this stays a stated gap.

## Left to the builder

- How the Codex Home Chat stores and resumes its bot thread, and how the guide text reaches it.
- The exact Swift structure of the setup sheet, and how often it rechecks.
- Whether `scripts/helpers.sh` caches downloads across builds.
- Wording of user-facing strings, following the project's existing style.
