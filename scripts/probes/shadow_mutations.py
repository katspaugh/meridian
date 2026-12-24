#!/usr/bin/env python3
"""Leave one rule of the core's shadow out at a time in copies, and check that its tests notice.

Usage: shadow_mutations.py, from the root of the checkout. Takes one to two minutes. The copies have their own build folders.
"""
import concurrent.futures, os, pathlib, shutil, subprocess, sys, tempfile
J, S, F = 'judge.rs', 'store.rs', 'shadow.rs'
M = [(J, "it starts from its own rows, not from the line's", 'take(&mut found, &known.own, field);', ''),
     (J, 'an old mistake is no unrecorded change', 'shown[field] == python[field]', 'false'),
     (J, 'an overlapping event explains what was found', 'if meanwhile.contains(&field)', 'if false'),
     (J, 'an overlapping event explains what was left', 'if together.contains(&field)', 'if false'),
     (J, 'only an overlapping event explains a value', 'if together.contains(&field)', 'if true'),
     (J, 'a recorded change is taken whole', ' || line.provider == Provider::Meridian', ''),
     (J, 'a hook may have written after a recorded change', '&[others, &known.beside].concat()', 'others'),
     (J, 'a change that was written later is the last one', 'compare::later(other, line) && end(other) <= end(line)', 'false'),
     (S, 'a change has those beside it judged again', 'let mut moved = line.provider == Provider::Meridian', 'let mut moved = false'),
     (J, 'a failed event is not compared', 'differs = 0;', ''),
     (S, 'an id is applied once', 'if new > 0 {', 'if true {'),
     (S, 'a late line has the next ones judged again', ' || end < start', ''),
     (S, 'an overlapping line has the others judged again', '|| waits', ''),
     (S, 'a hook beside the last change is kept', 'AND later.start>events.end)\n', 'AND later.end>events.end)\n'),
     (S, 'what waits is not counted yet', 'AND end<?1 ORDER BY end,number', 'AND ?1 ORDER BY end,number'),
     (S, 'an unrecorded change leaves the other run', '"unrecorded", "recorded", event.unrecorded', '"unrecorded", "since", event.unrecorded'),
     (S, 'a gap forgives nothing older', 'AND end>=?1"', 'AND ?1"'),
     (S, "another reducer's first mistake counts", 'this.end + HOLD, Gap::Reducer.word()', 'this.end + HOLD, ""'),
     (S, 'a gap after another reducer is one of its own', ' AND (why=?3)=(?1=?3)', ' AND ?3=?3'),
     (S, 'a gap forgives what waits', 'save(change, event.number, &after, 0, 0)?;', ''),
     (S, "after a gap a terminal starts from the line's rows", 'if !lost(known.end, this.start, "")?', 'if true'),
     (S, 'another reducer starts the run again', 'since=NULL, recorded=NULL', 'since=since'),
     (F, 'a full file is a gap', 'full: position > self.full', 'full: false'),
     (F, 'half a line at the end of a day is a gap', 'if ended && age', 'if false && age'),
     (F, 'half a line today is waited for', 'if ended && age.is_ok_and(|age| age > LATE)', 'if true'),
     (F, 'files that went unread are a gap', 'Some(day) == last.as_ref()', 'false')]
WORKERS = 2


def test(copy):
    return subprocess.run(['cargo', 'test', '-j', '2', '--offline', '-p', 'meridian-core', '--test', 'shadow'], cwd=copy,
                          env=dict(os.environ, MERIDIAN_LOGS='2'), stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)


def work(root, temporary, share):
    """Break this worker's share of the rules, one at a time, in its own copy. Returns how many were not noticed."""
    copy, unnoticed = pathlib.Path(temporary) / str(share) / 'core', 0
    for name in ('proto', 'state', 'core'):
        shutil.copytree(root / 'crates' / name, copy / 'crates' / name)
    for name in ('Cargo.toml', 'Cargo.lock', 'rust-toolchain.toml'):
        shutil.copy(root / name, copy / name)
    whole = test(copy)
    if whole.returncode:
        sys.exit('The tests fail without any change:\n' + whole.stdout)
    for file, rule, old, new in M[share::WORKERS]:
        path = copy / 'crates/core/src' / file
        text = path.read_text()
        path.write_text(text.replace(old, new, 1))
        done = test(copy)
        path.write_text(text)
        failed = [line.split()[1] for line in done.stdout.splitlines() if line.startswith('test ') and line.endswith('FAILED')]
        built = 'Running tests/shadow.rs' in done.stdout
        unnoticed += not failed
        found = f'{len(failed)} failed, such as {failed[0]}' if failed else None
        print(f'{file:11}{rule:52}{found or ("NOT NOTICED" if built else "DOES NOT BUILD: " + done.stdout)}', flush=True)
    return unnoticed


def main():
    root = pathlib.Path(__file__).resolve().parents[2] / 'core'
    gone = [f'{file} does not hold exactly once: {old}' for file, _, old, _ in M
            if (root / 'crates/core/src' / file).read_text().count(old) != 1]
    if gone:
        sys.exit('\n'.join(gone))
    with tempfile.TemporaryDirectory(prefix='shadow-mutations-') as temporary, \
            concurrent.futures.ThreadPoolExecutor(WORKERS) as pool:
        unnoticed = sum(pool.map(lambda share: work(root, temporary, share), range(WORKERS)))
    print(f'{len(M) - unnoticed} of {len(M)} noticed')
    return bool(unnoticed)


if __name__ == '__main__':
    sys.exit(main())
