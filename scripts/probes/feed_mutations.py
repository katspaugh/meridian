#!/usr/bin/env python3
"""Change one rule of the feed at a time, in Rust or in Python alone, and check that the shared cases notice.

Usage: feed_mutations.py      (about a minute; works in copies with one build folder of their own)
"""
import pathlib
import shutil
import subprocess
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parents[2]
G, A, T = 'merge.rs', 'agents.rs', 'tables.rs'
RUST = [(G, 'a held terminal is finished work', 'row.state == State::NeedsYou.word() && held', 'false'),
        (G, 'a capture error is known by its text', 'detail.starts_with(CAPTURE_ERROR)', 'detail.is_empty()'),
        (G, 'a terminal without a daemon is offline', '!terminal.live && (', 'false && ('),
        (G, 'finished work stays without a daemon', 'state != State::Review.word() || shell)', 'true)'),
        (G, 'an ended shell is offline', ' || shell)', ')'),
        (G, 'a reason counts only for its detail', 'filter(|(about, _)| about == detail)', 'filter(|_| true)'),
        (G, 'the reason says that it failed', 'Some(why) => why == Reason::Error.word()', 'Some(_) => true'),
        (G, 'an error is known by its text', 'ERRORS.contains(&text)', 'text.is_empty()'),
        (G, 'an error is known by its record', 'facts.error == detail', 'facts.error.is_some()'),
        (G, 'only a working terminal has a tool line', 'state == State::Working.word() && tool.session', 'tool.session'),
        (G, 'the tool line is of this conversation', ' && tool.session == session', ''),
        (G, 'the order of the states', '[NeedsYou, Working, Review, Ready, Queued, Offline]', '[Working, NeedsYou, Review, Ready, Queued, Offline]'),
        (G, 'the first of two alike speaks', '.min_by_key(|terminal| rank', '.rev().min_by_key(|terminal| rank'),
        (G, 'a review waits for a working agent', '        && state != State::Working.word()\n    {', '    {'),
        (G, 'delivered findings are the agent\'s', '!review.delivered', 'true'),
        (G, 'a paused reviewer says so', 'if row.paused =>', 'if false =>'),
        (G, 'findings wait for a paused reviewer', '&& !row.paused;', ';'),
        (G, 'findings wait for a terminal that lives', 'row.terminals.iter().any(|it| it.live)', 'true'),
        (G, 'findings wait for the finished turn', 'row.state == State::Review.word()\n', 'true\n'),
        (G, 'findings wait for their conversation', 'row.session == *session', 'true'),
        (G, 'findings of a closed terminal do not wait', '!facts.closed', 'true'),
        (G, 'a completed workstream is done', 'if row.state == State::Done.word() {', 'if false {'),
        (G, 'a parent waits on its sub-workstreams', 'if working > 0 {', 'if false {'),
        (G, 'only an idle parent waits', 'if state != State::Review.word() && state != State::Ready.word() {', 'if false {'),
        (G, 'updates for the parent', 'if row.updates != 0 {', 'if row.updates > 1 {'),
        (G, 'a change of one terminal reaches its row', 'if !(row.terminals.iter()).all(|terminal| same(&terminal.id))', 'if false'),
        (G, 'the session of the first terminal is the row\'s', 'row.insert("session".into(), raw(&shown.session)?);', ''),
        (A, 'an earlier conversation\'s are offline', 'record.session == session && record.state', 'record.state'),
        (A, 'a finished file ends it', 'Some(Value::Bool(true)) =>', 'Some(Value::Null) =>'),
        (A, 'a row knows better than a running file', ' if record.state.is_none() =>', ' =>'),
        (A, 'a subagent of a dead terminal is offline', '    if !live {', '    if false {'),
        (A, 'only those at work are shown', 'record.state.as_deref().is_some_and(at_work)', 'record.state.is_some()'),
        (A, 'Codex shows only those at work', 'live && at_work(&child.state)', 'live'),
        (A, 'a file names its role', '.filter(|role| !role.is_empty())\n                .or(', '.filter(|_| false)\n                .or('),
        (A, 'the transcript tells the folder', '.filter(|path| !path.is_empty())', '.filter(|_| false)')]
S, W, B = 'streams.py', 'workstream_review.py', 'substreams.py'
PYTHON = [(S, 'an ended shell is offline', 'state != State.REVIEW or provider == "shell"', 'state != State.REVIEW'),
          (S, 'the order of the states', 'State.NEEDS_YOU: 0, State.WORKING: 1', 'State.NEEDS_YOU: 1, State.WORKING: 0'),
          (S, 'what a queued terminal says', 'Open the terminal to start.', 'Open it.'),
          (W, 'a held terminal is finished work', 'reason == Reason.REVIEWING if reason', 'False if reason'),
          (B, 'what a waiting parent says', 'Waiting on {working}', 'Waits for {working}')]


def cargo(copy, *more):
    return subprocess.run([shutil.which('cargo') or str(pathlib.Path.home() / '.cargo/bin/cargo'), 'test', '-j', '2', '--offline',
                           '-p', 'meridian-feed', '--test', 'python', *more], cwd=copy, stdout=subprocess.PIPE,
                          stderr=subprocess.STDOUT, text=True)


def cases(copy):
    return subprocess.run(['/usr/bin/python3', copy / 'scripts/probes/feed_cases.py', '--check'], stdout=subprocess.PIPE,
                          stderr=subprocess.STDOUT, text=True)


def changed(path, old, new, run):
    text = path.read_text()
    if text.count(old) != 1:
        sys.exit(f'{path.name} does not hold exactly once: {old}')
    path.write_text(text.replace(old, new))
    try:
        return run()
    finally:
        path.write_text(text)


def main():
    unnoticed = 0
    with tempfile.TemporaryDirectory(prefix='feed-mutations-') as temporary:
        copy = pathlib.Path(temporary)
        for name in ('proto', 'feed'):
            shutil.copytree(ROOT / 'core/crates' / name, copy / 'core/crates' / name)
        for name in ('Cargo.toml', 'Cargo.lock', 'rust-toolchain.toml'):
            shutil.copy(ROOT / 'core' / name, copy / 'core' / name)
        shutil.copytree(ROOT / 'Sources', copy / 'Sources', ignore=shutil.ignore_patterns('*.swift', '__pycache__'))
        (copy / 'scripts/probes').mkdir(parents=True)
        shutil.copy(ROOT / 'scripts/probes/feed_cases.py', copy / 'scripts/probes')
        first, python = cargo(copy / 'core'), cases(copy)
        if first.returncode or python.returncode:
            sys.exit('The cases fail without any change:\n' + first.stdout + python.stdout)
        for file, rule, old, new in RUST:
            done = changed(copy / 'core/crates/feed/src' / file, old, new, lambda: cargo(copy / 'core'))
            built, noticed = 'Running tests/python.rs' in done.stdout, 'the_same_rows_as_python ... FAILED' in done.stdout
            unnoticed += not noticed
            print(f'{file:22}{rule:52}{"noticed" if noticed else "NOT NOTICED" if built else "DOES NOT BUILD: " + done.stdout}', flush=True)
        for file, rule, old, new in PYTHON:
            done = changed(copy / 'Sources' / file, old, new, lambda: cases(copy))
            noticed = 'is not what the bridge does today' in done.stdout
            unnoticed += not noticed
            print(f'{file:22}{rule:52}{"noticed" if noticed else "NOT NOTICED: " + done.stdout}', flush=True)
    total = len(RUST) + len(PYTHON)
    print(f'{total - unnoticed} of {total} noticed')
    return bool(unnoticed)


if __name__ == '__main__':
    sys.exit(main())
