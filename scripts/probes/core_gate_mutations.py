#!/usr/bin/env python3
"""Break one rule of `meridian hook` at a time and check that Tests/test_core_hook.py notices.

Usage: core_gate_mutations.py [-j JOBS]    (a job is one cargo build and one test process; default 3)
Each job works in its own copy of core/, Sources/ and Tests/ in a temporary folder. The tests must pass there before
anything is broken. A rule counts as noticed only when the run ends with failed assertions and no errors. Exits 1 when a
broken rule is not noticed.
"""
import argparse
import os
from pathlib import Path
import queue
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time

ROOT = Path(__file__).resolve().parents[2]
GATES = ["GateTests.test_every_call_of_the_python_tests", "GateTests.test_every_allowed_name_and_option",
         "GateTests.test_generated_commands"]
CHARACTERS = ["GateTests.test_every_character_python_treats_specially"]
HOME = ["HomeTests.test_every_folder_is_pythons_or_left_to_python"]
# file, old text, new text, tests that must fail
MUTATIONS = [
    ("gates.rs", 'arg.starts_with(option)\n', 'arg == *option\n', GATES),
    ("gates.rs", '&& option.starts_with(name)', '&& *option == name', GATES),
    ("gates.rs", '&& name[1..].contains(&option[1..])', '&& name[1..].starts_with(&option[1..])', GATES),
    ("gates.rs", '} else if !GIT_OPTIONS.contains(&option.as_str()) {', '} else if false {', GATES),
    ("gates.rs", 'if option == "-C" && !rest.is_empty() {', 'if option == "-C" {', GATES),
    ("gates.rs", '"git" => &["--output", "--open-files-in-pager", "-O"],', '"git" => &["--output", "-O"],', GATES),
    ("gates.rs", '"rg" => &["--pre", "--hostname-bin"],', '"rg" => &["--pre"],', GATES),
    ("gates.rs", '"name-rev",', '"name-rev", "branch",', GATES),
    ("gates.rs", '"rg", "find", "pwd",', '"rg", "find", "pwd", "awk",', GATES),
    ("gates.rs", '"cut", "tr",', '"cut", "tr", "sort",', GATES),
    ("gates.rs", '"EnterPlanMode",', '"EnterPlanMode", "ExitPlanMode",', GATES),
    ("gates.rs", 'parts.len() >= 3', 'parts.len() >= 2', GATES),
    ("gates.rs", '&& parts[0] == "mcp"', '', GATES),
    ("gates.rs", 'parts[parts.len() - 1].to_lowercase()', 'parts[parts.len() - 1].to_owned()', GATES),
    ("gates.rs", 'matches!(rest, "p" | "q")', 'matches!(rest, "p" | "q" | "w")', GATES),
    ("gates.rs", "(!rest[..end].ends_with('\\\\'))", 'true', GATES),
    ("gates.rs", '$!-=~^+["', '$!-~^+["', GATES),
    ("gates.rs", 'is_some_and(|script| sed_prints(script))', 'is_some_and(|_| true)', GATES),
    ("gates.rs", '"-n" | "--quiet"', '"-n" | "-i" | "--quiet"', GATES),
    ("gates.rs", "|| quote.is_none() && matches!(next, '\\'' | '\"')", '', GATES),
    ("gates.rs", "c == '\\\\' && quote != Some('\\'')", "c == '\\\\'", GATES),
    ("gates.rs", "c == '{' && brace.is_none()", "c == '{'", GATES),
    ("gates.rs", "command[start..].contains(&',')", 'false', GATES),
    ("gates.rs", ".any(|pair| pair == ['.', '.'])", '.any(|_| false)', GATES),
    ("gates.rs", "matches!(c, '*' | '?' | '[')", "matches!(c, '*' | '?')", GATES),
    ("gates.rs", 'quote.is_none().then_some(tokens)', 'Some(tokens)', GATES),
    ("gates.rs", "matches!(next, '\"' | '\\\\' | '$' | '`')", "matches!(next, '\"' | '$' | '`')", GATES),
    ("gates.rs", "c == '\\u{7f}' ||", 'false ||', GATES),
    ("gates.rs", "(c < ' ' || space(c))", "c < ' '", GATES + CHARACTERS),
    ("gates.rs", "(c < ' ' || space(c))", "c == '\\n'", GATES),
    ("gates.rs", '|| expansions.parameter ||', '||', GATES),
    ("gates.rs", '|| expansions.braces\n', '', GATES),
    ("gates.rs", "command.contains('`')", 'false', GATES),
    ("gates.rs", '(Some(_), Token::Operator(_)) => return false,', '(Some(_), Token::Operator(_)) => {}', GATES),
    ("gates.rs", 'matches!(word.as_str(), "1" | "2")', 'true', GATES),
    ("gates.rs", 'if !harmless {', 'if false {', GATES),
    ("gates.rs", 'let globs = |words: &Vec<String>| !expansions.glob', 'let globs = |words: &Vec<String>| true', GATES),
    ("gates.rs", 'target.is_none()\n        &&', 'true\n        &&', GATES),
    ("gates.rs", 'next.is_alphanumeric()', 'next.is_ascii_alphanumeric()', CHARACTERS),
    ("gates.rs", "('\\u{1c}'..='\\u{1f}').contains(&c)", 'false', CHARACTERS),
    ("gates.rs", "'\\u{130}' | '\\u{131}' => 'i',", "'\\u{131}' => 'i',", CHARACTERS),
    ("gates.rs", "'\\u{212a}' => 'k',", "", CHARACTERS),
    ("gates.rs", '"linear-share"]', '"linear-shares"]', GATES),
    ("gates.rs", 'other => other,', '_ => None,', GATES),
    ("gates.rs", 'Err(Unknown::Failed) if call => Verdict::Hold(unjudged()),', 'Err(Unknown::Failed) if call => Verdict::Open,', GATES),
    ("gates.rs", 'Ok(true) if !call || question_allows(event)', 'Ok(true) if question_allows(event)', GATES),
    ("home.rs", 'if separate || path != current && path != old {', 'if path != current && path != old {', HOME),
    ("home.rs", 'if separate || path != current && path != old {', 'if true {', HOME),
    ("home.rs", '&& (old.is_symlink() || !old.is_dir())', '', HOME),
    ("home.rs", "if chosen.to_string_lossy().starts_with('~') {", 'if false {', HOME),
    ("home.rs", '.filter(|value| !value.is_empty())', '', HOME),
    ("home.rs", 'is_some_and(|home| home.is_empty())', 'is_some_and(|_| false)', ["HomeTests.test_a_home_that_is_empty_or_relative_is_left_to_python"]),
    ("home.rs", 'SELECT stream FROM workstream_terminals WHERE id=?1', 'SELECT NULL', ["ProgramTests.test_a_question_is_found_without_the_wal_files_and_leaves_them"]),
    ("hook.rs", 'told_input(input)', 'input.clone()', ["ProgramTests.test_no_command_or_content_leaves_the_hook"]),
    ("hook.rs", 'Some(Component::Normal(name)) => name.to_string_lossy().into_owned(),', 'Some(Component::Normal(_)) => path.into(),', ["ProgramTests.test_no_command_or_content_leaves_the_hook"]),
    ("hook.rs", '(!only_owner || only_adds_context(&output))', '(!only_owner || !only_adds_context(&Value::Null))', ["ProgramTests.test_a_held_call_is_the_owners_whatever_the_core_says"]),
    ("hook.rs", '_ if held => self.record(Some(&known)),', '_ if held => 0,', ["ProgramTests.test_a_held_call_is_recorded_without_a_core"]),
    ("hook.rs", "if line.pop() != Some(b'\\n') {", "if line.is_empty() {", ["ProgramTests.test_a_core_that_does_not_answer"]),
    ("../../core/src/owner.rs", '| "SubagentStop")\n        ) || line', '| "SubagentStop" | "PostToolUseFailure")\n        ) || line', ["ProgramTests.test_without_a_core_python_answers_every_other_event"]),
    ("hook.rs", 'name.is_none_or(|name| name == "PreToolUse")', 'name == Some("PreToolUse")', ["ProgramTests.test_without_python_a_tool_call_waits_for_the_owner"]),
]


def prepare(folder):
    folder.mkdir()
    for part in ("core", "Sources", "Tests"):
        # A clone, so the build folder costs nothing and only meridian-cli is compiled again.
        subprocess.run(["cp", "-cR", str(ROOT / part), str(folder / part)], check=True)


def run(folder, tests, cargo, *options):
    env = dict(os.environ, PATH=f"{Path(cargo).parent}:{os.environ['PATH']}", CARGO_INCREMENTAL="1")
    env.pop("CARGO_TARGET_DIR", None)
    return subprocess.run(["/usr/bin/python3", "-m", "unittest", *options, *["test_core_hook." + test for test in tests]],
                          cwd=folder / "Tests", env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)


def judge(done):
    if not done.returncode:
        return "passed"
    if "could not compile" in done.stdout:
        return "does not build"
    return "noticed" if re.search(r"^FAILED \(failures=\d+\)$", done.stdout, re.M) else "error"


def work(jobs, results, folder, cargo):
    while True:
        try:
            number, (name, old, new, tests) = jobs.get_nowait()
        except queue.Empty:
            return
        path = folder / "core/crates/cli/src" / name
        source = path.read_text()
        verdict = "NOT APPLIED"
        if source.count(old) == 1:
            path.write_text(source.replace(old, new))
            os.utime(path, (time.time() + number, time.time() + number))  # cargo compares times.
            done = run(folder, tests, cargo, "-f")
            path.write_text(source)
            verdict = judge(done)
            if verdict == "error":
                print(done.stdout[-1500:], flush=True)
        results[number] = verdict
        print(f"{verdict:14} {name}: {' '.join(old.split())[:70]}  ->  {' '.join(new.split())[:50]}", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("-j", type=int, default=3)
    options = parser.parse_args()
    cargo = shutil.which("cargo") or str(Path.home() / ".cargo/bin/cargo")
    jobs, results = queue.Queue(), {}
    for item in enumerate(MUTATIONS):
        jobs.put(item)
    with tempfile.TemporaryDirectory() as temp:
        folders = [Path(temp) / str(number) for number in range(options.j)]
        for folder in folders:
            prepare(folder)
        tests = sorted({test for *_, named in MUTATIONS for test in named})
        unchanged = run(folders[0], tests, cargo)
        print(unchanged.stdout[-400:].strip(), flush=True)
        if unchanged.returncode or f"Ran {len(tests)} tests" not in unchanged.stdout or "skipped" in unchanged.stdout:
            print("The tests do not pass unchanged, so nothing was broken on purpose.")
            return True
        print(f"The {len(tests)} named tests pass unchanged.", flush=True)
        threads = []
        for folder in folders:
            threads.append(threading.Thread(target=work, args=(jobs, results, folder, cargo)))
            threads[-1].start()
        for thread in threads:
            thread.join()
    noticed = sum(verdict == "noticed" for verdict in results.values())
    print(f"{noticed} of {len(MUTATIONS)} broken rules noticed")
    return noticed != len(MUTATIONS)


if __name__ == "__main__":
    sys.exit(main())
