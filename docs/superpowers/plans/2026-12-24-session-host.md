# Session host (step 1) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** New terminals run under `meridian-host`, a small Rust process that keeps the screen, so a terminal opens with its content.

**Architecture:** One host process per terminal, in place of `dtach`, on the same socket path, with dtach's command line and packets. The bridge starts it; the app recognises it by a hello and then skips its redraw tricks. Terminals already on dtach stay there until they end.

**Tech Stack:** Rust 1.100, `libghostty-vt` from `Uzaaft/libghostty-rs` at `2ebb50de` with feature `vendored`, Zig 0.17.1 at build time, Python 3.9 bridge, Swift 6.2 app.

**Spec:** `docs/superpowers/specs/2026-12-24-rust-core-design.md`, "Session host" and step 1. The prototype in `scripts/probes/session-host` shows each mechanism; read it, do not copy it as is.

## Global Constraints

- No update of the app or the host ever ends a program in a terminal.
- A terminal's content is visible within 100 ms of opening it.
- Scrollback at most 10 MB per terminal, compressed after 10 idle seconds.
- Hosts never replace themselves without being told to; Meridian does not tell them in this step.
- Only `crates/host/src/screen.rs` may name `libghostty_vt`.
- People who install Meridian need neither Rust nor Zig. Both architectures build: arm64 and x86_64.
- Never touch the live data folder, `/tmp/meridian-*` sockets or `/Applications/Meridian.app`. Tests use their own `MERIDIAN_HOME`, socket folder and `HOME`.

## Review Focus

1. A view that stops reading while a program prints a lot: the program must not stall, and the host's memory must stay bounded.
2. A paste of 1 MB into a program that reads slowly: every byte arrives, in order, and output continues meanwhile.
3. Two views of different sizes on one terminal: the last size wins, both keep working.
4. The program ends while no view is attached: the socket goes away and nothing is left running.
5. The host is killed with SIGKILL: the bridge treats the leftover socket as dead, as it does for dtach.

## Files

- Create `core/Cargo.toml` (workspace, `members = ["crates/*"]`), `core/rust-toolchain.toml` (1.100.1), `core/Cargo.lock`, `core/.gitignore`
- Create `core/crates/host/src/{main,cli,packet,screen,server,pty,replace}.rs` and `core/crates/host/tests/`
- Create `scripts/zig.sh` (fetch the pinned Zig, check its SHA-256 as `scripts/helpers.sh` does)
- Modify `scripts/helpers.sh`, `build.sh`, `Assets/ThirdParty/NOTICE`, `README.md`, `docs/workstreams.md`
- Modify `Sources/streams.py`, `Sources/workstream_review.py`, `Sources/manager.py`, `Sources/agent_navigation.py`
- Modify `Sources/DtachConnection.swift` (rename to `SessionConnection.swift`), `Sources/Meridian.swift`, `Sources/SetupCheck.swift`

---

### Task 1: The screen

**Interfaces — produces:**
`Screen::new(cols: u16, rows: u16) -> Result<Screen>`, `write(&mut self, &[u8])`, `resize(&mut self, cols, rows)`, `take_answers(&mut self) -> Vec<u8>`, `redraw(&self) -> Result<Vec<u8>>`, `save(&self) -> Result<Vec<u8>>`, `load(&[u8]) -> Result<Screen>`, `compress_step(&mut self) -> bool`.

- [ ] Write failing tests in `crates/host/tests/screen.rs`. Each feeds bytes to a screen `a`, writes `a.redraw()` into a fresh screen `b`, and compares text, styles, modes and cursor:
  - `restores_text_styles_modes_and_cursor`
  - `restores_the_primary_screen_below_a_full_screen_program`: after both leave the alternate screen they are equal, Kitty keyboard flags included
  - `wrapped_lines_stay_whole_after_a_resize`: a 300-column line at 120 columns, then both to 60 and to 140
  - `continues_an_unfinished_sequence`: input cut inside a CSI, an OSC and a UTF-8 character
  - `save_and_load_round_trip`, `a_snapshot_that_cannot_be_read_is_an_error`
  - `answers_queries`: `ESC[c` and `ESC[6n` give an answer; `redraw()` itself holds no query
  - `scrollback_is_limited`: 50 MB of lines keep the screen's memory under 12 MB
- [ ] Run `cargo test -p meridian-host --test screen`; expect a compile failure, then implement and expect all to pass.
- [ ] Port the prototype's `fidelity` command as `examples/fidelity.rs` with its switches for removing one part, and run it on fresh recordings of vim, less, top, a shell, Claude and Codex. Expect every comparison equal, and unequal with a part removed. Commit no recording.
- [ ] Commit.

### Task 2: Protocol, PTY and command line

**Interfaces — produces:** the binary `meridian-host`:

| Command | Meaning |
| --- | --- |
| `meridian-host -n SOCKET [-r winch] COMMAND…` | start in the background, as `dtach -n`; exit status 0 once the socket answers, 1 with a message if it exists or the command cannot start |
| `meridian-host -p SOCKET` | pass standard input on, as `dtach -p`; works with a dtach socket too |
| `meridian-host -a SOCKET [-E] [-z] [-r winch]` | attach this terminal, as `dtach -a`; works with a dtach socket too |
| `meridian-host --version` | version and protocol number |

Packets are dtach's ten bytes: type 0 input, 1 attach, 2 detach, 3 size, 4 redraw. New: type 16, hello. The host answers a hello on a connection that is not attached with the line `meridian-host 1\n`; dtach ignores it.

- [ ] Write failing integration tests in `crates/host/tests/session.rs`, each in its own folder under `/tmp`:
  - `a_late_view_sees_the_screen`, `the_screen_waits_for_the_views_size`: nothing is sent between attach and the first size, and the screen fits that size
  - `hello_is_answered_and_input_without_attach_works`
  - `the_program_ends_the_host`: exit removes the socket, with and without a view; no process of the test is left
  - `sigterm_ends_the_program`: SIGTERM to the host hangs up the program and removes the socket
  - `a_view_that_stops_reading_does_not_stop_the_program`: 100 MB of output finishes, host memory under 40 MB, and the view gets the current screen when it reads again (more than 8 MB waiting for one view is dropped and replaced by a redraw)
  - `a_large_paste_arrives_whole`: 1 MB to a program that sleeps between reads, equal SHA-256
  - `two_views_of_different_sizes`
  - `answers_queries_only_without_a_view`
  - `the_socket_is_private`: mode 0600, and the folder's mode is not changed
  - `the_listener_is_the_parent_of_the_command`, with the environment it was started with visible to `ps eww`, because the bridge finds the program that way
- [ ] Implement with one thread and `poll`. No async framework.
- [ ] Run the same tests for `-p` and `-a` against a socket of the bundled `dtach`. Expect them to pass.
- [ ] Commit.

### Task 3: Replacing a running host

**Interfaces — produces:** `meridian-host --replace SOCKET [BINARY]`, status 0 when the new process answers a hello.

- [ ] Compare two ways on macOS before writing it: `exec` in place, and a successor process that receives the descriptors over the socket. For each, record which app the system names in a folder prompt and in Local Network settings, for a program started before and one started after. Write the result and the choice into the spec's "Risks".
- [ ] Failing tests in `crates/host/tests/replace.rs`:
  - `nothing_is_lost_while_it_prints`: 40,000 numbered lines, 20 replacements, read lines with `\r+\n`; complete and in order
  - `the_views_stay_connected`, or reconnect by themselves within 100 ms if the successor way was chosen
  - `an_unreadable_snapshot_falls_back_to_the_redraw`: with the snapshot damaged, text and modes still match
  - `a_binary_that_does_not_start_leaves_the_old_host_running`
- [ ] Implement, run, commit.

### Task 4: Build and ship it

- [ ] `scripts/helpers.sh ARCH OUTDIR` also writes `meridian-host`, built with `cargo build --release --locked --target …`, cached in `build/helpers/ARCH/` by a hash of `core/` and the pins. It names the missing tool when `cargo` is not found in `PATH` or `~/.cargo/bin`.
- [ ] `build.sh` copies it to `Contents/Helpers`, signs it before the app, and adds the licences of Ghostty, `libghostty-rs`, Zig's bundled parts and the crates to `ThirdParty`.
- [ ] `SetupCheck.helperNames` is `["bd", "dtach", "meridian-host"]`. dtach stays in the bundle for this release.
- [ ] `README.md` "Build from source" names Rust and the first build's length. `docs/workstreams.md:33` says that content and scrollback are there again after the app is reopened, for terminals started from this version on.
- [ ] Build both architectures into a scratch folder. Expect `lipo -archs` to give the right one and `codesign --verify --strict` to pass. Commit.

### Task 5: The bridge starts it

**Interfaces — consumes:** Task 2's command line. **Produces in `Sources/streams.py`:** `HOSTS = ("meridian-host", "dtach")`; `session_host() -> str` (the helper for a new terminal: `meridian-host`, or `dtach` when the file `ROOT/use-dtach` exists); `host_pids(path) -> list[int]` (replaces both `lsof -c dtach` calls).

- [ ] Failing tests: every place that starts a terminal (`launch` for each agent and the shell, `run_custom_bot` and the other bots, `workstream_review`) uses `session_host()`; `close_terminal`, `session_processes` and `refresh_terminal` find a session on either host; typing into a terminal (`manager.py`, `agent_navigation.py`) works for both; the `use-dtach` file switches new terminals only.
- [ ] Run `Tests/test_terminal_lifecycle.py` for both hosts with `MERIDIAN_PTY_TESTS=1`, as a subclass per host.
- [ ] `attach_terminal` skips the width change when the socket answers a hello.
- [ ] Implement, run the full suite with `scripts/test_parallel.py -j 4`, commit.

### Task 6: The app uses it

**Interfaces — produces:** `SessionConnection` (was `DtachConnection`), same initialiser and `start`.

- [ ] It connects, sends a hello and waits up to 100 ms for the answer. With an answer it attaches and sends the true size: no narrower size, no seeded mouse modes. Without one it does exactly what `DtachConnection` does today.
- [ ] Failing Swift tests with a fake host and the present fake dtach: `hostGetsOneTrueSizeAndNoRedrawTrick`, `dtachPathIsUnchanged`, `answerSplitAcrossReadsIsNotShown` (the hello line never reaches the terminal), `aQuietProgramShowsItsScreen` with the real `meridian-host` when `MERIDIAN_HOST_BINARY` is set.
- [ ] The 24-surface limit and the dtach path stay in this step. Both go when no dtach session is left on the owner's Mac.
- [ ] `swift test`, commit.

### Task 7: Prove it in an isolated app

- [ ] A probe that runs a copy of the built app with its own bundle ID, home, sockets and an empty Beads store, as `scripts/probes/watch_app.sh` does. For Claude, Codex, Antigravity, OpenCode and a shell: open, let it print, quit the app, open the app, and compare the view's text with the text before. Measure the time from the attach to the first content: under 100 ms, 20 times each.
- [ ] Colours: take a picture of the view before and after for Claude and for a shell with 16 and 24-bit colours.
- [ ] One hour of a real agent's output replayed with the app closed and opened 20 times: equal at the end, memory of the host written down.
- [ ] Two versions of the app in turn: a terminal started by the new one opens in the previous release, 236dc56, and takes input. That release looks for a process named dtach, so its close button cannot end such a terminal; the message says so, and leaving the agent ends it. Write that into the pull request.

### Task 8 (epic, not the sub-workstream): Install and verify

- [ ] With the owner's agreement: install, open one new terminal of each kind, check that every terminal from before still runs, quit and reopen, then a day of use before step 3 builds on it.
