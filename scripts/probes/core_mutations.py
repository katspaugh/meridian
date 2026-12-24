#!/usr/bin/env python3
"""Leave one rule of the core's reducer out at a time in copies, and check that the comparison with Python notices.

Usage: core_mutations.py, from the root of the checkout. Takes one to two minutes. The copies have their own build folders.
"""
import concurrent.futures, pathlib, shutil, subprocess, sys, tempfile
L, C, A, O = 'lib.rs', 'claude.rs', 'agy.rs', 'opencode.rs'
M = [(L, 'an event of another process is skipped', 'line.skipped != Some(Skipped::Event)', 'true'),
     (L, 'a change drops the reason', '        rows.reason = None;\n', ''),
     (L, 'only a change drops the reason', 'activity.state != state || activity.detail.as_deref() != Some(detail)', 'true'),
     (L, 'white space as Python has it', "|| ('\\u{1c}'..='\\u{1f}').contains(&c)", ''),
     (L, 'a tool line has at most 100 characters', 'first(&words.join(" "), 100)', 'first(&words.join(" "), 101)'),
     (C, 'an old conversation changes nothing', 'row.session.is_some() && row.session == line.session', 'row.session.is_some()'),
     (C, 'a new turn clears the tool line', '| "UserPromptSubmit" if !subagent', 'if !subagent'),
     (C, 'a subagent leaves the tool line', ' if !subagent => {', ' => {'),
     (C, 'only questions and plans wait', '"AskUserQuestion" | "ExitPlanMode"', '"AskUserQuestion"'),
     (C, 'an answered call is no wait of the subagent', 'if waits && decision.output.is_none()', 'if waits'),
     (C, 'a notification waits for the review', ' || name == "Notification" && reviewing(rows)', ''),
     (C, 'a review is known by its text without a reason', 'REVIEWING.iter().any(|start| shown.starts_with(start))', 'false'),
     (C, 'a reason counts only for its detail', 'Some((detail, why)) if detail == shown', 'Some((_, why))'),
     (C, 'a finished turn that was not captured writes nothing', 'let Some(handoff) = &line.handoff else { return };',
      'let handoff = &line.handoff.clone().unwrap_or_default();'),
     (C, 'the captured handoff wins', 'state = handoff.state.unwrap_or(state);', ''),
     (C, 'a detail is cut at 2,000 characters', 'first(&detail, 2000)', 'first(&detail, 1999)'),
     (C, 'a reply is kept whole', 'if name != "Stop" {', 'if true {'),
     (C, 'the transcript is kept', 'row.transcript = Some(path.to_owned());', ''),
     (C, 'a decision has no reason', 'if own && state', 'if state'),
     (C, 'a failed turn is an error', 'if name == "StopFailure" {', 'if false {'),
     (C, 'an empty error counts as none', 'filled(event, "error_details")', 'text(event, "error_details")'),
     (C, 'a finished subagent stays finished', 'if finished && name != "SubagentStart"', 'if false'),
     (C, 'a subagent keeps its role', 'role: new("agent_type", role)', 'role: new("agent_type", None)'),
     (C, "a subagent's tool line says so", '"subagent: "', '""'),
     (A, "a subagent's conversation is not the terminal's", 'is_some_and(|root| root != session)', 'is_some_and(|_| false)'),
     *((A, "a subagent's conversation, at " + name, 'is_some_and(|root| root != session)',
        f'is_some_and(|root| root != session && text(event, "hookEventName") != Some("{name}"))')
       for name in ('SessionStart', 'PreInvocation', 'PreToolUse', 'PostToolUse', 'Stop')),
     *((L, 'another process, at ' + name, 'if line.skipped != Some(Skipped::Event)', 'if line.skipped != Some(Skipped::Event) '
        f'|| line.event.get("hookEventName").and_then(Value::as_str) == Some("{name}")')
       for name in ('SessionStart', 'PreInvocation', 'PreToolUse', 'PostToolUse', 'Stop')),
     (A, 'a finished turn that was not captured writes nothing', 'None => return,',
      'None => (State::Review, "Antigravity finished its turn.".to_owned()),'),
     (A, 'the terminal follows the conversation', 'row.session = Some(session.to_owned());', ''),
     (A, 'the trust question hides every state', 'match line.untrusted', 'match false'),
     (A, 'a held command waits for the owner', 'why.starts_with(KEY_HELD)', 'why.is_empty()'),
     (A, 'the next model call follows an answer', 'if held {', 'if false {'),
     (A, 'the trust question is no held command', 'is_some_and(|detail| detail != TRUST)', 'is_some()'),
     (A, 'a Stop of an earlier turn is skipped', 'if line.skipped != Some(Skipped::Turn)', 'if true'),
     (A, 'an error has its reason', '                failed(rows, &detail);', ''),
     (O, 'a report of an earlier process is skipped', ' || line.skipped == Some(Skipped::Turn)', ''),
     (O, 'a report drops the reason', '    rows.reason = None;\n', ''),
     (O, 'a finished turn that was not captured writes nothing', 'None if state == State::Review => return,', ''),
     (O, 'a failure is what Python counts as true', '.is_some_and(truthy)', '.and_then(Value::as_bool) == Some(true)'),
     (O, 'a failure is an error', '        failed(rows, detail);', ''),
     (O, 'only the four states', 'State::Working | State::NeedsYou | State::Ready | State::Review', '_')]


WORKERS = 2


def test(copy):
    return subprocess.run(['cargo', 'test', '-j', '2', '--offline', '-p', 'meridian-state', '--test', 'python'],
                          cwd=copy, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)


def work(root, temporary, share):
    """Break this worker's share of the rules, one at a time, in its own copy. Returns how many were not noticed."""
    copy, unnoticed = pathlib.Path(temporary) / str(share) / 'core', 0
    for name in ('proto', 'state'):
        shutil.copytree(root / 'crates' / name, copy / 'crates' / name)
    for name in ('Cargo.toml', 'Cargo.lock', 'rust-toolchain.toml'):
        shutil.copy(root / name, copy / name)
    whole = test(copy)
    if whole.returncode:
        sys.exit('The comparison fails without any change:\n' + whole.stdout)
    for file, rule, old, new in M[share::WORKERS]:
        path = copy / 'crates/state/src' / file
        text = path.read_text()
        path.write_text(text.replace(old, new, 1))
        done = test(copy)
        path.write_text(text)
        found = next((line.split(',')[0] for line in done.stdout.splitlines() if ' differences, such as' in line), None)
        built = 'Running tests/python.rs' in done.stdout
        unnoticed += not found
        print(f'{file:12}{rule:52}{found or ("NOT NOTICED" if built else "DOES NOT BUILD: " + done.stdout)}', flush=True)
    return unnoticed


def main():
    root = pathlib.Path(__file__).resolve().parents[2] / 'core'
    gone = [f'{file} does not hold exactly once: {old}' for file, _, old, _ in M
            if (root / 'crates/state/src' / file).read_text().count(old) != 1]
    if gone:
        sys.exit('\n'.join(gone))
    with tempfile.TemporaryDirectory(prefix='core-mutations-') as temporary, \
            concurrent.futures.ThreadPoolExecutor(WORKERS) as pool:
        unnoticed = sum(pool.map(lambda share: work(root, temporary, share), range(WORKERS)))
    print(f'{len(M) - unnoticed} of {len(M)} noticed')
    return bool(unnoticed)


if __name__ == '__main__':
    sys.exit(main())
