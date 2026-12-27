#!/usr/bin/env python3
"""Does Meridian still read rightly in Claude Code's transcript whether a queued prompt was taken into the running turn?

The format of the transcript is not documented, and Sources/claude_queue.py and core/crates/cli/src/queue.rs build on it. Run this
with `all` for each new version of the CLI. A WRONG READY is dangerous: Meridian would type into a running turn. "stays Working" is
safe, but the terminal then says so until the next turn ends. By PostToolBatch, a documented event, it cannot be told: see its column.

Usage: claude_queued.py [--claude PATH] [--times N] [--at-once N] [--events] CASE...|all     (Haiku; each run is a session of its own, twelve at a
       time, `all` in about a minute; on a busy Mac the prompts come too late, and fewer at once help; exits with 1 when the transcript gave a wrong answer, or none of the runs was the case)

The turn runs tools and then asks for a permission, which gets a No (or Esc, where the case says so). Claude goes on by itself after
that only when the prompt still waited. That is what "taken" and "waited" mean here; no event and no transcript is asked for it.

  early         the prompt comes at once after the first, before Claude writes: it joins the first
  before        while Claude writes, before the batch                          during     while its one tool runs
  parallel      while the first of the batch's two tools runs                  between    when the first of the two has ended
  denied        while the tool of the batch runs, and a hook denies the batch's other tool
  hook          while the hook of PostToolBatch runs, which takes 4 seconds    after      just after that hook, while Claude thinks
  slow-prompt   while the tool runs, and the prompt's own hook ends 3 seconds after the tool
  hook-esc      while the tool runs, and Esc comes while the hook of PostToolBatch runs    think-esc   and Esc comes just after it
  refused       while the first tool of a batch runs, and its other tool gets the No
  agent         while a subagent in the foreground runs its tools; the No is for the subagent's last tool
  two           one while the tool runs, and another just after the hook of PostToolBatch    back    the owner takes it back (Up)
  both          two while the tool runs    mixed    a prompt and /hello while the tool runs
  notice        while the tool runs, in which also a command in the background ends
  back-both, back-mixed   the same as both and mixed, and the owner takes them back
  back-notice   the same as back, when the end of a command in the background waits too
  back-waits    and the No comes in the same batch, so that this end still waits
  idle-notice   the same as during, after a command in the background has ended while Claude was idle
  flight        two while the tool runs, whose hooks take 3 seconds each and overlap
  gap           the same, but the batch ends, and Esc comes, when only the first of the two has entered the queue
  overtaken     while the tool runs, and Esc comes while the prompt's own hook runs, which takes 3 seconds. Claude's next tool must begin
                after the Interrupt: Meridian then says Working again
  slash, shell  a command of the user's own (/hello) and a shell line (!ls) instead of a prompt, while the tool runs

For each run: the events and the transcript's lines about the queue (their kinds only), in seconds since the prompt was sent.
Sessions are made as claude_interrupts.py makes them: a HOME and a folder of their own. Nothing of the user's or of Meridian's is touched.
"""
import collections
import concurrent.futures
import datetime
import json
from pathlib import Path
import shutil
import subprocess
import sys
import time

from claude_interrupts import Session

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "Sources"))
import claude_queue  # noqa: E402

HOOK = """import json, os, sys, time
at = time.time()
event = dict(json.load(sys.stdin), at=at)
name, temp = event["hook_event_name"], {temp!r}
if name == "Interrupt":  # What the transcript says at this moment, when a hook of Meridian's would read it.
    event["copy"] = f"{{temp}}/transcript-{{at}}"
    open(event["copy"], "wb").write(open(event["transcript_path"], "rb").read())
open(f"{{temp}}/sent/{{at}}-{{os.getpid()}}", "w").write(json.dumps(event))
if name == "PreToolUse" and "forbidden" in str(event["tool_input"]):
    print(json.dumps(dict(hookSpecificOutput=dict(hookEventName=name, permissionDecision="deny", permissionDecisionReason="Not allowed. Go on."))))
if name == {slow!r} and {word!r} in str(event.get("prompt", "")) and not event.get("agent_id"):
    time.sleep({seconds})
    open(f"{{temp}}/sent/{{time.time()}}-{{os.getpid()}}", "w").write(json.dumps(dict(hook_event_name=name + " ends", at=time.time())))
"""
MARK = "Marker"
DISTANCES = []
PROMPT = f"When you are done, also say the word {MARK}."
THEN = "Then, in a message of its own, run with the Bash tool: touch a.txt   Then answer with exactly: Done."
RUNS = f"Run with the Bash tool: echo {MARK}   Then answer with exactly: {MARK}"
ONE = "Run with the Bash tool, in the foreground: sleep 5   " + THEN
TWO = "In one message make two parallel calls of the Bash tool, both in the foreground: {} and {}   " + THEN
CASES = {
    "before": "First write 200 words about a lighthouse. Then, in the same message, run with the Bash tool, in the foreground: sleep 2   " + THEN,
    "early": ONE, "during": ONE, "idle-notice": ONE, "after": ONE, "hook": ONE, "slow-prompt": ONE, "hook-esc": ONE, "think-esc": ONE, "slash": ONE, "shell": ONE, "two": ONE, "back": ONE, "both": ONE, "mixed": ONE, "back-both": ONE, "back-mixed": ONE, "flight": ONE, "overtaken": ONE,
    "notice": "Run with the Bash tool and run_in_background true: sleep 3   Then at once run with the Bash tool, in the foreground: sleep 7   " + THEN,
    "parallel": TWO.format("sleep 5", "sleep 6"), "between": TWO.format("sleep 3", "sleep 8"),
    "back-notice": "Run with the Bash tool and run_in_background true: sleep 1   Then at once run with the Bash tool, in the foreground: sleep 7   " + THEN,
    "back-waits": "Run with the Bash tool and run_in_background true: sleep 1   Then in one message make two parallel calls of the Bash tool, both in "
                  "the foreground: sleep 7 and touch a.txt   Then answer with exactly: Done.",
    "gap": ONE.replace("sleep 5", "sleep 4.4"),
    "denied": TWO.format("sleep 6", "echo forbidden"),
    "refused": "In one message make two parallel calls of the Bash tool, both in the foreground: sleep 5 and touch a.txt   Then answer with exactly: Done.",
    "agent": "Use the Agent tool once, subagent_type general-purpose, run_in_background false, with this prompt: 'Run with the Bash tool, in the "
             "foreground, one command in each message: first sleep 6, then touch a.txt. Then answer Done.'  Afterwards answer with exactly: Done.",
}
SLOW = {"hook": ("PostToolBatch", "", 4), "hook-esc": ("PostToolBatch", "", 4), "slow-prompt": ("UserPromptSubmit", MARK, 8), "flight": ("UserPromptSubmit", MARK, 3), "gap": ("UserPromptSubmit", MARK, 3), "overtaken": ("UserPromptSubmit", MARK, 3)}


class NotTheCase(Exception):
    pass


def stamp(entry):
    return datetime.datetime.fromisoformat(entry["timestamp"].replace("Z", "+00:00")).timestamp()


def noted(events, stop):
    """When each typed prompt came that found a turn running: Meridian has a note then."""
    found, running = [], False
    for event in events:
        name = event["hook_event_name"]
        if event["at"] >= stop["at"] or event.get("agent_id"):
            continue
        if name == "UserPromptSubmit" and not claude_queue.notice(event.get("prompt")):
            found = [*found, event["at"]] if running else []
        running = name != "Stop" and (running or name == "UserPromptSubmit")
    return found


def by_batch(events, stop):
    """The first rule: a PostToolBatch of the main agent that began after the last prompt's event says that it is taken."""
    prompts = [event["at"] for event in events if event["hook_event_name"] == "UserPromptSubmit" and event["at"] < stop["at"]]
    batches = [event["at"] for event in events if event["hook_event_name"] == "PostToolBatch" and event["at"] < stop["at"] and not event.get("agent_id")]
    return bool(batches) and max(batches) > max(prompts) if noted(events, stop) else None


def by_transcript(events, stop):
    """What Meridian does, with the note and the tool that it would have, and the transcript as the Interrupt's hook found it."""
    value = None
    for at in noted(events, stop):
        value = claude_queue.noted(value, at)
    if value is None:
        return None
    tool = max((event["at"] for event in events if event["hook_event_name"] == "PreToolUse" and event["at"] < stop["at"] and not event.get("agent_id")), default=None)
    return claude_queue.taken(value, claude_queue.read(stop["copy"], claude_queue.note(value)[0], stop["at"]), tool, stop["at"])


def distances(it, events, before):
    """How long after a prompt's hook had begun the prompt entered the queue, for those that came while a turn ran. The rule takes
    for granted that it is never less than nothing: `last` must not be older than the newest prompt of the note."""
    texts = {event["at"]: event["prompt"] for event in events if event["hook_event_name"] == "UserPromptSubmit"}
    hooks, entered = collections.defaultdict(list), collections.defaultdict(list)
    for at in noted(events, before):
        hooks[texts[at]].append(at)
    for path in (it.temp / "user/.claude/projects").glob("*/*.jsonl"):
        for entry in map(json.loads, path.read_text().splitlines()):
            if entry.get("type") == "queue-operation" and entry["operation"] == "enqueue":
                entered[entry.get("content")].append(datetime.datetime.fromisoformat(entry["timestamp"].replace("Z", "+00:00")).timestamp())
    return [at - hook for text in hooks for hook, at in zip(sorted(hooks[text]), sorted(entered[text]))]


def transcript(it):
    """The transcript's lines about the queue and the turn: when, and what kind."""
    found = []
    for path in (it.temp / "user/.claude/projects").glob("*/*.jsonl"):
        for line in path.read_text().splitlines():
            entry = json.loads(line)
            kind, more = entry.get("type"), entry.get("attachment") or {}
            if kind == "queue-operation":
                said = f"queue-operation {entry.get('operation')}{' of a notice' if claude_queue.notice(entry.get('content')) else ''}"
            elif kind == "attachment" and more.get("type") == "queued_command":
                said = "attachment queued_command"
            elif kind == "user" and isinstance(entry["message"]["content"], str):
                said = "user prompt"
            elif kind == "user" and "interrupted by user" in json.dumps(entry["message"]):
                said = "user interrupted"
            else:
                continue
            found.append((stamp(entry), said))
    return found


def play(it, case):
    """Up to the refusal. Returns when it was."""
    if case == "idle-notice":
        it.ask("Run with the Bash tool and run_in_background true: sleep 3   Do not wait for it. Answer at once with exactly: First.")
        it.need("UserPromptSubmit", 30, prompt=claude_queue.notice)
        time.sleep(4)
    began = time.time()
    it.ask(CASES[case])
    if not it.has("UserPromptSubmit", 3, prompt=lambda text: text and not text.startswith(("<", "Run with the Bash tool and run_in_background true: sleep 3   Do not"))):
        it.key("enter")  # Claude took the first one for a part of the text.
    text = {"slash": "/hello", "shell": "!ls", "overtaken": RUNS}.get(case, PROMPT)

    def send():
        it.key("enter")
    if case in ("notice", "back-notice", "back-waits"):
        it.need("PreToolUse", 40, tool_input=lambda data: "sleep 7" in str(data))
    elif case not in ("early", "before"):
        it.need("PreToolUse", 40, tool_input=lambda data: ("sleep 5" if case == "idle-notice" else "sleep") in str(data))
    else:
        it.need("UserPromptSubmit")
        time.sleep(2 if case == "before" else 0)
    it.key(text)
    time.sleep(0.8)
    if case in ("hook", "after"):
        it.need("PostToolBatch", 20)
        time.sleep(1 if case == "hook" else 0.1)
    elif case == "between":
        it.need("PostToolUse", 20)
    send()
    if case == "two":
        it.need("PostToolBatch", 20)
        it.key(PROMPT)
        time.sleep(0.05)
        send()
    elif case.endswith(("both", "mixed")) or case in ("flight", "gap"):
        time.sleep(0.5)
        it.key("/hello" if case.endswith("mixed") else PROMPT)
        time.sleep(0.8)
        send()
    if case.startswith("back"):
        time.sleep(1.5)
        for key in ("\x1b[A", *("\x15", "\x7f") * 3):  # Up takes it back into the input, and Ctrl+U empties a line of that.
            it.key(key)
            time.sleep(0.2)
    asks = lambda: [event for event in it.events() if event["hook_event_name"] == "PermissionRequest"]
    if case.endswith("esc") or case == "gap":
        it.need("PostToolBatch", 20)
        time.sleep(1 if case == "hook-esc" else 0.15 if case == "gap" else 0.3)
        if case == "think-esc" and asks():
            raise NotTheCase("Claude had already gone on")
        it.key("esc")
    elif case == "overtaken":
        it.need("UserPromptSubmit", 10, prompt=RUNS)
        time.sleep(1)
        it.key("esc")
    else:
        end = time.monotonic() + 40
        while not asks() and time.monotonic() < end:
            if any(event["hook_event_name"] == "Stop" and event["at"] > began for event in it.events()):
                raise NotTheCase("the turn ended without the permission prompt")
            time.sleep(0.05)
        if not asks():
            raise NotTheCase("no permission prompt")
        time.sleep(1.5)
        it.no()
    pressed = time.time()
    if case == "before" and not in_order(it.events(), "UserPromptSubmit", "UserPromptSubmit", "PreToolUse"):
        raise NotTheCase("the prompt came after the tool had begun")
    if case == "gap" and len([event for event in it.events() if event["hook_event_name"] == "UserPromptSubmit ends"]) != 1:
        raise NotTheCase("not just one of the two had entered the queue")
    if case == "overtaken" and any(event["hook_event_name"] == "UserPromptSubmit ends" for event in it.events()):
        raise NotTheCase("the prompt's hook had ended before Esc")
    it.has("Stop", 8)  # The answer to a prompt that waited came within 2 s.
    time.sleep(0.5)
    return pressed


def in_order(events, *names):
    left = [event["hook_event_name"] for event in events if event["hook_event_name"] in names]
    return left[:len(names)] == list(names)


def run(claude, case):
    it = Session(claude, more=dict(CLAUDE_CODE_DISABLE_BACKGROUND_TASKS="1") if case == "agent" else None)
    try:
        slow, word, seconds = SLOW.get(case, ("", "", 0))
        (it.temp / "hook.py").write_text(HOOK.format(temp=str(it.temp), slow=slow, word=word, seconds=seconds))
        (it.temp / "user/.claude/commands").mkdir()
        (it.temp / "user/.claude/commands/hello.md").write_text(PROMPT + "\n")
        it.need("SessionStart", 40)
        time.sleep(2)
        try:
            pressed = play(it, case)
        except (NotTheCase, RuntimeError, IndexError) as error:
            return case, "not the case", f"  {str(error)[:300]}\n  " + ", ".join(event["hook_event_name"] for event in it.events())
        events, lines = it.events(), transcript(it)
        # What Claude does by itself after the refusal is the truth about the queue.
        later = [event for event in events if event["at"] > pressed + 0.02 and not event.get("agent_id") and event["hook_event_name"] in ("Stop", "PreToolUse")]
        if case != "agent" and not any(event["hook_event_name"] == "Interrupt" and event["at"] > pressed for event in events):
            return case, "not the case", "  no Interrupt came"
        truth = "waited" if later else "taken"
        first = next(event["at"] for event in events if event["hook_event_name"] == "UserPromptSubmit")
        batches = [event for event in events if event["hook_event_name"] == "PostToolBatch"]
        stops = [event for event in events if event["hook_event_name"] == "Interrupt" and event["at"] > pressed and not event.get("agent_id")]
        ids = []  # Claude's prompts by the order in which its events name them.
        for event in events:
            if event.get("prompt_id") and event["prompt_id"] not in ids:
                ids.append(event["prompt_id"])
        def verdict(rule):
            found = rule(events, stops[0]) if stops else None
            if found is None:
                return "no event says that a prompt came" if stops else "no Interrupt"
            return ("taken" if found else "waits") + ("" if found == (truth == "taken") else " WRONG READY" if found else " (stays Working)")
        if stops:
            DISTANCES.extend(distances(it, events, stops[0]))
        summary = (truth, f"by PostToolBatch: {verdict(by_batch)}", f"by the transcript: {verdict(by_transcript)}")
        if case == "overtaken":  # `activity_writes._of_interrupted` tells the tools of the two prompts apart by this.
            tools = [event for event in events if event["hook_event_name"] == "PreToolUse"]
            named = [{event.get("prompt_id") for event in tools if (event["at"] < stops[0]["at"]) == before} for before in (True, False)]
            told = named[0] == {stops[0].get("prompt_id")} and None not in named[0] | named[1] and named[1] and not named[0] & named[1]
            summary += ("the Interrupt names the prompt of the tool before it, and the tool after it another" if told else "WRONG prompt ids",)
        rows = [(event["at"], event["hook_event_name"], " ".join(
            [str(event.get("tool_name", "")), *(f"agent" for _ in [0] if event.get("agent_id")), str(event.get("reason", "")), f"prompt {ids.index(event['prompt_id']) + 1}" if event.get("prompt_id") else "",
             str(event.get("tool_input", {}).get("command", ""))[:20], MARK if MARK in str(event.get("last_assistant_message")) else "",
             "notice" if claude_queue.notice(event.get("prompt")) else ""])) for event in events]
        rows += [(at, "  transcript", said) for at, said in lines] + [(pressed, "** pressed", "Esc" if case.endswith("esc") or case in ("gap", "overtaken") else "No")]
        out = [f"  {at - first:7.3f} {name:18} {' '.join(more.split())}" for at, name, more in sorted(rows)]
        for one in batches[:1] + stops[:1]:
            out.append(f"  the fields of {one['hook_event_name']}: {', '.join(sorted(one))}")
        return case, "; ".join(summary), "\n".join(out)
    finally:
        it.close()


if __name__ == "__main__":
    args = sys.argv[1:]
    path = args.pop(args.index("--claude") + 1) if "--claude" in args else shutil.which("claude")
    times = int(args.pop(args.index("--times") + 1)) if "--times" in args else 1
    at_once = int(args.pop(args.index("--at-once") + 1)) if "--at-once" in args else 12
    cases = [case for case in args if not case.startswith("--")]
    cases = [one for case in cases for one in (CASES if case == "all" else [case])]
    if not cases or not path or set(cases) - set(CASES):
        sys.exit(__doc__)
    print(subprocess.run([path, "--version"], capture_output=True, text=True).stdout.strip(), flush=True)
    counts = collections.Counter()
    with concurrent.futures.ThreadPoolExecutor(at_once) as pool:
        for case, summary, out in pool.map(lambda case: run(path, case), [case for case in cases for _ in range(times)]):
            counts[case, summary] += 1
            if "--events" in args:
                print(f"\n== {case}: {summary}\n{out}", flush=True)
    print()
    for (case, summary), number in counts.items():
        print(f"{number} x {case:12} {summary}")
    wrong = [summary for _, summary in counts if "by the transcript: " in summary and ("WRONG" in summary.split("; ")[2] or "stays" in summary.split("; ")[2])]
    print(f"{len(DISTANCES)} prompts entered the queue {min(DISTANCES, default=0) * 1000:.1f} to {max(DISTANCES, default=0) * 1000:.1f} ms after their hooks had begun")
    if DISTANCES and min(DISTANCES) < 0:
        wrong.append("a prompt entered before its hook began")
    wrong += [summary for _, summary in counts if "WRONG prompt ids" in summary]
    missing = {case for case, _ in counts} - {case for case, summary in counts if summary != "not the case"}
    print(f"FAIL: {len(wrong)} wrong by the transcript; never the case: {', '.join(sorted(missing)) or 'none'}" if wrong or missing else "PASS")
    sys.exit(1 if wrong or missing else 0)
