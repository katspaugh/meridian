# Deliver review findings to Claude terminals as peer messages

## Why

When the Fable or Codex reviewer requests changes, `workstream_review.deliver()` calls `manager.tell()`. That function
pastes a message into the implementer's prompt over `dtach -p` and presses Enter. This causes two problems:

1. A message the owner did not write appears in the owner's chat as if they typed it.
2. If the owner is typing when the paste lands, their half-written draft is sent together with the review message.

## Goal

For Claude implementer terminals, findings arrive as a Claude Code cross-session (peer) message. Nothing touches
the prompt input. The message appears as a collapsed one-line "Message from @Meridian-reviewer" entry, not as an
owner turn.

Codex and Antigravity (agy) terminals keep today's paste delivery unchanged. A Claude terminal is never typed into: a
message that cannot be confirmed stays pending (the review shows as awaiting delivery) and is retried on later ticks.
(Changed after review 201, which read paste as a fallback for the other agents only.)

## Non-goals

- Changing how reviewers run, what they review, or how verdicts are combined.
- Making paste delivery safer for Codex and agy terminals.

## Anti-goals

- A review that silently goes nowhere. When peer delivery cannot be confirmed, the review stays pending and is retried.
- A peer message counted as the owner speaking. That would reset nudges and resolve asks, and it would change when
  updates from sub-workstreams are routed.

## Probe findings (2026-12-15, Claude Code 2.1.347)

- Every Claude session registers in `~/.claude/sessions/<pid>.json` with `sessionId`, `name` and
  `messagingSocketPath`. Meridian's terminals already show up there as peers.
- A one-shot `claude -p --tools SendMessage` process can send a peer message. Its `SendMessage` tool result
  returns `"success":true` with a `msg_id`.
- An idle receiver wakes up and starts a turn right away. Its transcript records the message as a `user` entry with
  `isMeta: true` and `origin.kind: "peer"`. The text is wrapped in `<cross-session-message from-name="…">`.
- The message was delivered without a hold in both auto mode and plan mode. The sender reported `from-mode`
  "prompting" in both runs.
- The receiver's UserPromptSubmit and Stop hooks still run, so Meridian's hooks see this turn.
- `-n "Meridian reviewer"` sets the sender name that the receiver displays.

## Approaches considered

1. **Peer message sent by a short-lived Claude "courier" (chosen).** This uses Claude Code's own messaging, so no
   paste happens. Cost: one Haiku call of about 10 seconds per delivery.
2. **Speak the peer socket protocol directly from Python.** This avoids the model call, but the protocol is private
   and undocumented (`peerProtocol: 1`, per-session key files). It would break on Claude Code updates. Rejected.
3. **Hold the handoff turn in the Stop hook until the review finishes.** This was rejected by the owner in favour of
   peer messaging. It would also keep the tab in "Working" for minutes.
4. **Keep the paste but skip focused terminals, or send only from a button.** Rejected: it fixes only problem 2, or it
   gives up the automatic review loop.

## Design

- In `deliver()`, look up the owner terminal's provider. For `claude`, use peer delivery only; when it fails the
  review stays pending (see Confirmation). For any other provider, call `manager.tell()` as today.
- **Retries:** a failed peer delivery is retried at most once a minute per terminal. A throttled tick, or one where the
  session has no unique address or the `claude` CLI is missing, runs no courier and leaves the recorded tell alone.
- **Late arrival:** every peer message Meridian sends is remembered per terminal for 24 hours. When its exact body
  reaches the agent's UserPromptSubmit hook, however late (behind a long turn, after other tells), it is not taken for
  the owner speaking; each remembered message is matched once. Since 2026-12-25 no message from another Claude
  session counts as the owner speaking, whoever sent it: Lead's question must not close on it.
- **Manager context:** the manager's transcript excerpt shows a peer message as one line,
  `Peer message from <name>: <body>`, with the name's and body's line breaks flattened so no part of it reads as the
  user or the agent. Subagent hand-backs, which are also peer rows, stay hidden.
- **Target:** find the one live registry entry whose `sessionId` equals the review's recorded session. Address it
  as `uds:<messagingSocketPath>`, which a later probe confirmed works and which avoids name collisions. If there is
  no such entry, or there is more than one, the delivery stays pending.
- **Courier:** run `claude -p --model haiku --tools SendMessage --strict-mcp-config --no-session-persistence
  -n "Meridian reviewer"` with no user hooks or settings loaded. Its prompt tells it to send one given text verbatim
  to the target.
- **Confirmation:** read the courier's stream-json output. Delivery counts only when there is exactly one
  `SendMessage` call, its `to` is the target, its `message` equals the intended text exactly, and its result is
  `success:true`; a courier killed by the timeout counts as sent when its output so far already shows that. Anything
  else ("unsent" or "unknown") leaves the review undelivered, logs one line to the workstream
  log and is retried on a later tick; a repeat peer message is preferred over a lost review or a paste.
- **Message:** keep today's wording. The first line says what this is, for example "Meridian review 12: changes
  requested by Fable reviewer." The rest points to `findings.txt` and asks for a verified fix and a fresh handoff.
  The text stays short so the courier copies it exactly.
- **Hooks:** before sending, record the text with `store.note_tell`, as paste delivery does. Extend
  `record_user_prompt_time` so that a cross-session-message prompt whose body equals the recorded tell is not counted
  as an owner prompt.
- **Bookkeeping:** `delivered=1` on success, as today. Delivery stays one attempt per tick, under the same per-terminal
  `tell-` lock, so paste and peer delivery never race.

## Left to the builder

- Settled by the follow-up probe (`scripts/probes/claude_peer_message.py`):
  - `--safe-mode` keeps `SendMessage`.
  - The hook's `prompt` is the bare `<cross-session-message …>` element.
  - A draft in the prompt survives an incoming message.
  - A message sent to a busy session is queued and runs its own UserPromptSubmit.
- Unit tests for routing, fallback and the owner-prompt matcher. Commit the probe script, then verify once in the
  installed app with a real Claude workstream that receives a real "Changes requested" review.
