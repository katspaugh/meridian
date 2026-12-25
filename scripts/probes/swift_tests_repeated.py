#!/usr/bin/env python3
"""Run the built Swift tests over and over, several copies at once, and count how the runs end.

Finds crashes that need a busy Mac: `swift test` runs one copy, so a race between the tests can stay hidden for days.

    swift build --build-tests
    scripts/probes/swift_tests_repeated.py --seconds 45 --copies 6 --out build/evidence/swift-repeated [-- --filter NAME]

Every run's output is kept in --out. Exits 1 when any run failed.
"""
import argparse
import collections
import glob
import os
import re
import subprocess
import sys
import threading
import time

parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
parser.add_argument("--seconds", type=float, default=45, help="start no new run after this long")
parser.add_argument("--copies", type=int, default=6, help="how many run at once")
parser.add_argument("--out", required=True, help="folder for the output of each run")
parser.add_argument("args", nargs="*", help="passed to the tests, after --")
options = parser.parse_args()

developer = subprocess.check_output(["xcode-select", "-p"], text=True).strip()
helper = developer + "/Toolchains/XcodeDefault.xctoolchain/usr/libexec/swift/pm/swiftpm-testing-helper"
platform = developer + "/Platforms/MacOSX.platform/Developer"
built = glob.glob(".build/**/MeridianTests.xctest/Contents/MacOS/MeridianTests", recursive=True)
if not built:
    sys.exit("No tests here. Run swift build --build-tests first.")
binary = os.path.abspath(max(built, key=os.path.getmtime))
command = [helper, "--test-bundle-path", binary, binary, "--testing-library", "swift-testing", *options.args]
environment = dict(os.environ, DYLD_FRAMEWORK_PATH=platform + "/Library/Frameworks",
                   DYLD_LIBRARY_PATH=platform + "/usr/lib")
os.makedirs(options.out, exist_ok=True)

results, lock = collections.Counter(), threading.Lock()
started, runs, failed = time.time(), 0, 0


def repeat():
    global runs, failed
    while time.time() - started < options.seconds:
        with lock:
            runs += 1
            number = runs
        run = subprocess.run(command, env=environment, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                             text=True, errors="replace")
        with open(os.path.join(options.out, f"{number}.log"), "w") as log:
            log.write(run.stdout)
        fatal = re.search(r"Fatal error.*", run.stdout)
        total = re.search(r"Test run with (\d+) test", run.stdout)
        names = sorted(set(re.findall(r"✘ Test (\w+)\(", run.stdout)))
        with lock:
            failed += bool(run.returncode or fatal or names or not total)
            results[" ".join(filter(None, [f"exit {run.returncode},", f"{total[1] if total else 'unfinished'} tests",
                                           re.sub(r"0x\w+", "0x…", fatal[0]) if fatal else "", *names]))] += 1


copies = [threading.Thread(target=repeat) for _ in range(options.copies)]
for copy in copies:
    copy.start()
for copy in copies:
    copy.join()
print(f"{runs} runs, {options.copies} at once, {time.time() - started:.0f} s, load {os.getloadavg()[0]:.0f},"
      f" arguments {options.args}: {failed} failed")
for result, count in results.most_common():
    print(f"{count:6} x {result}")
sys.exit(1 if failed else 0)
