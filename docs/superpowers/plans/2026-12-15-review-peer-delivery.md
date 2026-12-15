# Review Peer Delivery Implementation Plan

> **Superseded in part (reviews 201 and 204):** Claude terminals are never pasted into. Any outcome but `"sent"`
> leaves the delivery pending, retried at most once a minute per terminal, and a throttled attempt does not note a
> tell. A courier timeout gives `"sent"` when its partial output already confirms the send, `"unknown"` when it holds
> any other SendMessage call, else `"unsent"`. The first line names only the reviewers that requested changes. The
> manager's excerpt shows `Peer message from <name>: <body>` on one line. Tasks 2 and 3 below describe the earlier
> fallback, and Task 3's tail line the earlier format; the spec is current.

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Deliver "Changes requested" review findings to Claude implementer terminals as Claude Code peer messages
instead of pasting them into the prompt. Codex and agy terminals keep the paste.

**Architecture:** A new `Sources/peer_message.py` finds a Claude session's messaging socket in
`~/.claude/sessions/*.json`. It runs a one-shot Haiku courier (`claude -p --tools SendMessage`) and confirms the send
from the courier's stream-json output. `manager.tell(..., prefer_peer=True)` tries it first for `claude` terminals,
under the same lock and gates as the paste. `workstream_review.deliver()` opts in. `manager_store` unwraps
`<cross-session-message>` prompts so a delivered review is not taken for the owner speaking.

**Tech Stack:** Python 3 stdlib, unittest, Claude Code 2.1.347 CLI, dtach.

**Spec:** `docs/superpowers/specs/2026-12-15-review-peer-delivery-design.md`

## Global Constraints

- Peer delivery applies only to terminals whose provider is `claude`. Every other provider keeps `dtach -p` paste
  exactly as today.
- Courier sender name: `Meridian reviewer`. Model: `haiku`. Flags: `--safe-mode --tools SendMessage
  --strict-mcp-config --no-session-persistence --output-format stream-json --verbose`. Use `stdin=DEVNULL` and a
  temporary cwd.
- Address the receiver as `uds:<messagingSocketPath>` from the live registry entry whose `sessionId` equals the
  terminal's activity session. This is verified live and avoids name collisions.
- Courier timeout: 60 s. It must stay well under `manager_store.TELL_WINDOW` (120 s), because `note_tell` runs before
  the send.
- The owner-prompt matcher compares the message body only, never `from-name`, because a peer can spoof that.
- New Python modules must be added to `build.sh`'s copy list before `streams.py`.

## Probe facts this plan relies on

These come from `scripts/probes/claude_peer_message.py`, run 2026-12-15. The unedited output is in the handoff.

- A draft typed into an idle receiver survives an incoming message, and the next Enter submits it intact.
- A message sent while the receiver is busy is queued and runs its own UserPromptSubmit.
- The hook's `prompt` is exactly
  `<cross-session-message from="uds:…" from-name="Meridian reviewer" from-mode="prompting">\nBODY\n</cross-session-message>`.

## Review Focus

1. **Courier timeout or garbled output after the message may already have gone out.** Expected: no second
   (paste) delivery when the terminal has left `Review`. Pinned in Task 2.
2. **Stale registry file from a crashed session** (its pid is dead). Expected: it is ignored, and Meridian falls back
   to paste. Pinned in Task 1.
3. **Two live registry entries for one session id** (for example `--resume` racing). Expected: neither is guessed,
   and Meridian falls back to paste. Pinned in Task 1.
4. **The courier paraphrases or truncates the text.** Expected: the send is not counted as delivered. Pinned in
   Task 1.
5. **Another peer sends a prompt whose body differs from the recorded tell.** Expected: it still counts as the owner
   speaking, as any non-Meridian input does today. Pinned in Task 2.

---

### Task 1: `peer_message` module

**Files:**
- Create: `Sources/peer_message.py`
- Create: `Tests/test_peer_message.py`
- Modify: `build.sh:24` (add `Sources/peer_message.py` to the copy list)

**Interfaces:**
- Produces:
  - `COURIER: str = "Meridian reviewer"`
  - `SESSIONS: Path = Path.home() / ".claude" / "sessions"`
  - `address(session: str, sessions: Path = SESSIONS) -> str | None`: returns `"uds:" + messagingSocketPath` for
    exactly one entry with `sessionId == session`, a live `pid` (`os.kill(pid, 0)`) and a non-empty socket path.
    Returns None otherwise.
  - `body(prompt: str) -> str | None`: the text between `<cross-session-message …>\n` and
    `\n</cross-session-message>`, when the whole stripped prompt is one such element. Returns None otherwise.
  - `confirmed(stdout: str, to: str, text: str) -> bool`: True only when the stream has exactly one `SendMessage`
    `tool_use`, its `input.to == to` and `input.message == text`, and the matching `tool_result` text parses as JSON
    with `success` true.
  - `send(session: str, text: str, *, timeout: float = 60, sessions: Path = SESSIONS) -> str`: returns `"sent"`,
    `"unsent"` (no address, courier missing, or the courier finished without a confirmed send) or `"unknown"`
    (timeout, or a SendMessage call whose result could not be confirmed).

- [ ] **Step 1: Write failing tests** in `Tests/test_peer_message.py` (unittest, `sys.path` insert of `Sources` as in
  `test_manager_store.py`):
  - `test_address_uses_the_live_entry_for_the_session`: two files in a temp dir, one for this session with
    `pid=os.getpid()`. Expect `"uds:/tmp/cc-socks/1.sock"`.
  - `test_address_ignores_dead_pids_and_refuses_duplicates`: a dead pid (spawn and wait for `/usr/bin/true`, then use
    its pid) gives None. Two live entries for the same session give None. Unreadable JSON is skipped.
  - `test_body_unwraps_only_a_whole_cross_session_message`: the exact probe prompt gives `"Line 1.\nLine 2."`.
    Plain text gives None. A tag followed by extra text gives None.
  - `test_confirmed_requires_exact_text_target_and_success`: build stream-json lines with a helper. Exact match
    gives True. Paraphrased message, another `to`, `success:false`, two SendMessage calls, or no call each give False.
  - `test_send_runs_the_courier_and_classifies_outcomes`: patch `subprocess.run`. Assert the argv contains the
    Global Constraints flags, `-n "Meridian reviewer"`, `stdin=subprocess.DEVNULL` and `timeout=60`.
    - A confirmed stdout gives `"sent"`.
    - Stdout without a tool_use gives `"unsent"`.
    - `TimeoutExpired` gives `"unknown"`.
    - A SendMessage call with an unparseable result gives `"unknown"`.
    - No address gives `"unsent"` with `run` not called.
- [ ] **Step 2: Run** `cd Tests && python3 -m unittest test_peer_message -v`. Expected: ImportError, or each test
  FAILs.
- [ ] **Step 3: Implement** `Sources/peer_message.py`. Resolve the CLI with `shutil.which("claude")`; a missing CLI
  gives `"unsent"`. The courier prompt names the address and the text JSON-encoded and asks for one verbatim call.
- [ ] **Step 4: Run** the same command. Expected: all PASS.
- [ ] **Step 5: Commit** `Sources/peer_message.py Tests/test_peer_message.py build.sh` with the message "Add a
  courier that sends Claude Code peer messages and confirms them".

### Task 2: `manager.tell(prefer_peer=…)` and owner-prompt matching

**Files:**
- Modify: `Sources/manager.py:474-515` (`tell`, `_tell`)
- Modify: `Sources/manager.py:704` (transcript excerpt: show peer messages)
- Modify: `Sources/manager_store.py:191-202` (`record_user_prompt_time`)
- Test: `Tests/test_manager_actions.py` (`TellTests`), `Tests/test_manager_store.py`

**Interfaces:**
- Consumes: `peer_message.send`, `peer_message.body`.
- Produces: `tell(bridge, terminal, text, *, user_initiated=False, expected_session=None, prefer_peer=False) -> bool`.

Behaviour of `_tell` when `prefer_peer` is true and the row's provider is `claude`:
1. Run every existing gate first: live, provider, TELLABLE state, expected session, `note_tell`.
2. Call `peer_message.send(session, text)`, where `session` is the activity row's session. `"sent"` returns True.
3. On `"unsent"`, re-read the activity row. If it still passes the same gates, paste as today. Otherwise return False.
4. On `"unknown"`, re-read the activity row. If the state is no longer `Review`/`Ready` or the session changed,
   return True: the message probably landed, and a paste would duplicate it. Otherwise paste.

- [ ] **Step 1: Write failing tests** in `TellTests` (patch `manager.peer_message.send`):
  - `test_peer_first_for_claude_without_typing`: `"sent"` gives True. `self.run` is not called. `send` receives the
    activity session and the cleaned text.
  - `test_peer_is_never_tried_for_codex_or_without_prefer_peer`: a codex terminal with `prefer_peer=True` pastes,
    and `send` is not called. A claude terminal with `prefer_peer=False` pastes.
  - `test_unsent_peer_falls_back_to_paste`: `"unsent"` gives a paste of two `dtach -p` writes.
  - `test_unknown_peer_does_not_paste_once_the_agent_started`: the `send` side effect sets the activity state to
    `Working` and returns `"unknown"`. Expect True and no paste. The same with the state left at `Review` pastes.
  - `test_peer_send_holds_the_tell_lock`: inside `send`, a concurrent `manager.tell` on the same terminal returns
    False.
- [ ] **Step 2: Write failing tests** in `Tests/test_manager_store.py`:
  - `test_peer_message_carrying_the_tell_is_not_the_user`: after
    `note_tell(db, "t1", "Meridian review 3: changes requested.\nRead it.", now=100)`, note the wrapped prompt (with
    `from-name="Meridian reviewer"`) at `now=110`. Expect False, and nudges are unchanged.
  - `test_other_peer_messages_still_count_as_the_user`: a wrapped prompt with a different body returns True.
- [ ] **Step 3: Write a failing test** for the transcript excerpt: an entry with `isMeta: true`,
  `origin: {kind: "peer", name: "Meridian reviewer", body: "X"}` appears as `Meridian reviewer: X`. Other `isMeta`
  entries stay hidden. Put it in the existing test file that covers `manager.py:704`; find it by grepping for the
  function that line belongs to.
- [ ] **Step 4: Run** `cd Tests && python3 -m unittest test_manager_actions test_manager_store test_manager -v`.
  Expected: the new tests FAIL.
- [ ] **Step 5: Implement.** In `record_user_prompt_time`, compare `peer_message.body(prompt)` (when not None) against
  `tell_text`, in the same way the raw prompt is compared now. In the excerpt, render peer-origin meta entries as
  `"{origin.name}: {origin.body}"`.
- [ ] **Step 6: Run** the same command. Expected: all PASS, including the existing `TellTests`.
- [ ] **Step 7: Commit** with the message "Try a peer message before pasting when asked, and keep it from counting as
  the owner".

### Task 3: Review delivery opts in

**Files:**
- Modify: `Sources/workstream_review.py:724-748` (`deliver`)
- Test: `Tests/test_workstream_review.py:204` (`test_dispatch_pause_and_automatic_finding_delivery`)

**Interfaces:**
- Consumes: `manager.tell(..., prefer_peer=True)`.

The message keeps today's sentences, after a new first line:
`Meridian review {review}: changes requested by {names joined with " and "}.` Here `names` are the `NAMES` of the
reviewers with status `Changes requested`, in their `details` order.

- [ ] **Step 1: Extend the test.** Assert `tell.call_args.kwargs["prefer_peer"] is True`, and that
  `tell.call_args.args[2].splitlines()[0]` equals `f"Meridian review {id}: changes requested by Fable reviewer and
  Codex reviewer."`. Take the reviewer order from what `complete_pair()` sets.
- [ ] **Step 2: Run** `cd Tests && python3 -m unittest test_workstream_review -v`. Expected: FAIL.
- [ ] **Step 3: Implement** in `deliver()`.
- [ ] **Step 4: Run** the full suite: `cd Tests && python3 -m unittest discover -p 'test_*.py'`. Expected: OK, with
  skips listed.
- [ ] **Step 5: Commit** with the message "Send review findings to Claude terminals as peer messages".

### Task 4: Live verification in the installed app

**Files:**
- Modify: `scripts/probes/claude_peer_message.py` (already committed with this plan; `--courier-module` sends
  through `peer_message.send`)

- [ ] **Step 1: Run the probe through the real module.** Run
  `python3 scripts/probes/claude_peer_message.py --courier-module`. Expected:
  - "draft leaked…: False"
  - "draft submitted intact afterwards: True"
  - `peer_message.send -> sent` for both sends
- [ ] **Step 2: Build and install.** Run `./build.sh`, quit Meridian, replace `/Applications/Meridian.app` with
  `build/Meridian.app` and reopen it. Live terminals keep running under dtach, but their hooks load the new
  `Resources/*.py`. Then record:
  - `shasum` of `Contents/MacOS/Meridian` and every `Contents/Resources/*.py`, compared with `build/`;
  - the commit hash;
  - the app process start time (`ps -o lstart`), later than the swap.
- [ ] **Step 3: Real path.** Create a throwaway Claude workstream on a scratch git repo in the installed app. Ask it to
  make a small change and hand off with evidence that omits verification, so the reviewers request changes. Before
  the reviews finish, type a draft into its prompt. Expected:
  - its terminal shows "Message from @Meridian-reviewer: Meridian review N: changes requested by …";
  - the draft stays in the input;
  - the review row becomes `delivered=1`;
  - the transcript has an `origin.kind == "peer"` entry;
  - `manager_terminals.user_prompt_time` is unchanged by it.
- [ ] **Step 4: Codex fallback.** Repeat with a Codex workstream if one can be created cheaply. Expect today's paste.
  If it can't be done, list the fallback as covered only by unit tests.
- [ ] **Step 5: Commit** any probe change, then hand off with `git show --stat` and the unedited outputs.
