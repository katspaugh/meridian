#!/usr/bin/env python3
"""Leave one safeguard of the outside actions out at a time in copies, and check that the test for it notices.

Usage: effects_mutations.py, from the root of the checkout. Takes about a minute. The copies have their own build folders.
"""
import concurrent.futures, pathlib, re, shutil, subprocess, sys, tempfile
M = [('lib.rs', 'the look-up before a retry', 'if effect.attempts > 0 {', 'if false {', 'killed'),
     ('lib.rs', 'the look-up after a lost answer', 'Reach::Refused | Reach::Unknown => match action.look(linear, &claim.file) {',
      'Reach::Refused | Reach::Unknown => match Ok::<Option<Value>, Trouble>(None) {', 'killed_at_every_step'),
     ('lib.rs', 'the other process gets the result', 'let shared = claim.waited', 'let shared = false', 'two_processes'),
     ('lib.rs', 'a killed message is not typed again', "WHEN 'running' THEN 'unknown' ELSE", "WHEN 'running' THEN 'running' ELSE", 'message'),
     ('lib.rs', 'an asked-for share is stored first', "THEN 'stored' ELSE", "THEN state ELSE", 'sharing_again'),
     ('outside.rs', 'a program left behind holds the claim', 'libc::fcntl(claim, libc::F_SETFD, 0)', 'libc::fcntl(claim, libc::F_GETFD)', 'killed_while'),
     ('linear.rs', 'the key is taken out of an answer', '&body.replace(&self.key, "(key)")', 'body', 'linear_key')]
WORKERS = 2


def test(copy, name=''):
    """All tests, or those with `name` in their names."""
    return subprocess.run(['cargo', 'test', '-j', '2', '--offline', '-p', 'meridian-effects', '--test', 'kill', name],
                          cwd=copy, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)


def work(root, temporary, share):
    """Leave out this worker's share of the safeguards, one at a time, in its own copy."""
    copy, unnoticed = pathlib.Path(temporary) / str(share) / 'core', 0
    for name in ('common', 'effects'):
        shutil.copytree(root / 'crates' / name, copy / 'crates' / name)
    for name in ('Cargo.toml', 'Cargo.lock', 'rust-toolchain.toml'):
        shutil.copy(root / name, copy / name)
    whole = test(copy)
    if whole.returncode:
        sys.exit('The test fails without any change:\n' + whole.stdout)
    print(f'{"nothing left out":42}{re.search("test result: .*? failed", whole.stdout)[0]}', flush=True)
    for file, rule, old, new, name in M[share::WORKERS]:
        path = copy / 'crates/effects/src' / file
        text = path.read_text()
        path.write_text(text.replace(old, new, 1))
        done = test(copy, name)
        path.write_text(text)
        failed = re.findall(r'^test (\w+) \.\.\. FAILED', done.stdout, re.M)
        why = re.findall(r'^assertion .*|^killed at step .*|^Killed$|^  left: .*|^ right: .*|^it stays .*', done.stdout, re.M)[:3]
        built = 'Running tests/kill.rs' in done.stdout
        unnoticed += not failed
        print(f'{rule:42}' + ('FAILED: ' + ', '.join(failed) + '\n    ' + ' | '.join(why) if failed else
                              'NOT NOTICED' if built else 'DOES NOT BUILD: ' + done.stdout), flush=True)
    return unnoticed


def main():
    root = pathlib.Path(__file__).resolve().parents[2] / 'core'
    gone = [f'{file} does not hold exactly once: {old}' for file, _, old, *_ in M
            if (root / 'crates/effects/src' / file).read_text().count(old) != 1]
    if gone:
        sys.exit('\n'.join(gone))
    with tempfile.TemporaryDirectory(prefix='effects-mutations-') as temporary, \
            concurrent.futures.ThreadPoolExecutor(WORKERS) as pool:
        unnoticed = sum(pool.map(lambda share: work(root, temporary, share), range(WORKERS)))
    print(f'{len(M) - unnoticed} of {len(M)} noticed')
    return bool(unnoticed)


if __name__ == '__main__':
    sys.exit(main())
