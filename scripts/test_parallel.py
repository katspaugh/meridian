#!/usr/bin/env python3
"""Run every Tests/test_*.py module in its own process, a few at a time, and print one combined summary.

Usage: scripts/test_parallel.py [-j JOBS] [MODULE ...]    (MODULE is a name such as test_substreams)
Exits 1 when a module fails or times out, and prints its full output. A module without unittest tests, such as
test_document_loading, does its checks while it is imported and shows as "none"; a failed check is an import error.
Every skipped test is listed at the end with its reason.
"""
import argparse
import concurrent.futures
import os
from pathlib import Path
import re
import subprocess
import sys
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
TIMEOUT = 1200
# unittest -v prints "name (module.Class) ... skipped 'reason'", or the docstring's first line in place of the name on
# a line of its own after it.
SKIP = re.compile(r"""^(.*?) \.\.\. skipped (?:'(.*)'|"(.*)")$""")
NAME = re.compile(r"^\w+ \([\w.]+\)")


def skips(output):
    lines = output.splitlines()
    for index, line in enumerate(lines):
        found = SKIP.match(line)
        if found:
            name = found[1] if NAME.match(found[1]) or index == 0 else lines[index - 1]
            yield NAME.match(name)[0] if NAME.match(name) else name, found[2] if found[2] is not None else found[3]


def run(module):
    start = time.monotonic()
    try:
        done = subprocess.run([sys.executable, "-m", "unittest", "discover", "-v", "-s", "Tests", "-p", module + ".py"], cwd=ROOT,
                              stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                              timeout=TIMEOUT)
        code, output = done.returncode, done.stdout
    except subprocess.TimeoutExpired as error:
        code, output = 124, (error.stdout or b"").decode(errors="replace") + f"\nTimed out after {TIMEOUT} s."
    count = re.search(r"^Ran (\d+) tests?", output, re.M)
    skipped = re.search(r"^(?:OK|FAILED) \(.*skipped=(\d+)", output, re.M)
    ran = int(count[1]) if count else 0
    if "\nNO TESTS RAN" in output:
        code = 0  # Newer Pythons exit with 5 here.
    return module, code or int(not count), ran, int(skipped[1]) if skipped else 0, time.monotonic() - start, output


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("-j", type=int, default=4)
    parser.add_argument("modules", nargs="*")
    options = parser.parse_args()
    # The biggest files first: they tend to take longest, and one started last would run alone.
    files = sorted((ROOT / "Tests").glob("test_*.py"), key=lambda path: -path.stat().st_size)
    modules = options.modules or [path.stem for path in files]
    missing = [module for module in modules if not (ROOT / "Tests" / (module + ".py")).is_file()]
    if missing:
        parser.error("no such test module: " + ", ".join(missing))
    # Built once here, because most modules reach commands that moved to Rust. None builds again beside the others.
    sys.path.insert(0, str(ROOT / "Tests"))
    import core_binary
    os.environ.pop(core_binary.BUILT, None)
    try:
        core_binary.build()
        os.environ[core_binary.BUILT] = "1"
    except unittest.SkipTest as reason:
        print(f"meridian was not built: {reason}")
    with concurrent.futures.ThreadPoolExecutor(options.j) as pool:
        results = list(pool.map(run, modules))
    for module, code, ran, skipped, seconds, output in results:
        if code:
            print(f"===== {module}\n{output}")
    for module, code, ran, skipped, seconds, _ in sorted(results, key=lambda r: -r[4]):
        print(f"{'FAIL' if code else 'ok' if ran else 'none':5}{module:32}{ran:5} tests {skipped:3} skipped {seconds:7.1f} s")
    for module, *_, output in results:
        for name, reason in skips(output):
            print(f"skipped {name}: {reason}")
    failed = [r[0] for r in results if r[1]]
    print(f"Ran {sum(r[2] for r in results)} tests in {len(results)} modules, {sum(r[3] for r in results)} skipped, "
          f"{len(failed)} modules failed" + (": " + ", ".join(failed) if failed else ""))
    return bool(failed)


if __name__ == "__main__":
    sys.exit(main())
