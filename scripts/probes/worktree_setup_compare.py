#!/usr/bin/env python3
"""Compares worktree setup in Rust with the Python it replaced on the same donors: the paths placed, every entry of the
trees, info/exclude and the time each takes.

Usage, from the repository root: scripts/probes/worktree_setup_compare.py FOLDER real|fuzz [SEED]
FOLDER must not exist yet. `real` prepares a worktree of this checkout, from a private copy with its .build and
core/target. `fuzz` uses a generated virtualenv and folders full of links. Exits 1 on any difference.
"""
import os
from pathlib import Path
import random
import re
import subprocess
import sys
import time
import types

HERE = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(HERE / "Sources"))
import worktree_setup as new

BEFORE = "8ebec21"  # The last commit with the Python version.
ROUNDS = 3


def git(folder, *args):
    return subprocess.run(["git", "-C", str(folder), "-c", "user.name=t", "-c", "user.email=t@e", *args], check=True,
                          capture_output=True, text=True).stdout


def tree(worktree, name):
    found, top = {}, os.fsencode(worktree)
    for path in [worktree / name, *(worktree / name).rglob("*")]:
        status = path.lstat()
        content = os.readlink(os.fsencode(path)) if path.is_symlink() else path.read_bytes() if path.is_file() else b""
        # Python drops one of several slashes before the path, Rust none. They lead to the same place.
        content = re.sub(b"/*" + re.escape(top), b"<worktree>", content)
        found[str(path.relative_to(worktree))] = oct(status.st_mode), content
        if path.is_symlink() and path == worktree / name:
            break
    return found


def compare(donor, versions):
    times, results = {}, {}
    exclude = donor / ".git/info/exclude"
    exclude.parent.mkdir(exist_ok=True)
    exclude.touch()
    before = exclude.read_bytes()
    for turn in range(ROUNDS):
        for name, version in versions.items():
            worktree = donor.parent / "work tree"  # Meridian's data folder has a space too.
            git(donor, "worktree", "add", "-q", "--detach", str(worktree), "HEAD")
            notes, clones, start = [], {}, time.perf_counter()
            placed = version.link_shared(donor, worktree, notes, clones)
            linked = time.perf_counter()
            if turn == 0:
                results[name] = dict(placed=placed, notes=notes, clones=sorted(map(str, clones)),
                                     exclude=exclude.read_bytes(), trees={p: tree(worktree, p) for p in placed})
            middle = time.perf_counter()
            version.discard(worktree, clones)
            times.setdefault(name, []).append((linked - start, time.perf_counter() - middle))
            assert not any(map(os.path.lexists, clones))
            exclude.write_bytes(before)
            git(donor, "worktree", "remove", "--force", str(worktree))
    left = [path.name for path in donor.parent.iterdir() if path.name.startswith(".work tree")]
    old, now = results["old"], results["new"]
    entries = sum(map(len, old["trees"].values()))
    same = old == now and not left
    print(f"{'same' if same else 'DIFFERENT'}: {entries} entries in {', '.join(old['placed'])}")
    for key in old:
        if key != "trees" and old[key] != now[key]:
            print(f"  {key}: {old[key]} -> {now[key]}")
    different = [(path, entry, now["trees"].get(name, {}).get(path)) for name, entries in old["trees"].items()
                 for path, entry in entries.items() if entry != now["trees"].get(name, {}).get(path)]
    print(f"  {len(different)} entries differ, {len(left)} temporary folders are left")
    for path, *both in different[:5]:
        print("  ", path, *both, sep="\n    ")
    for name, spent in times.items():
        link, discard = (sorted(part)[0] for part in zip(*spent))
        print(f"  {name}: link_shared {link:.2f} s, discard {discard:.2f} s (best of {ROUNDS})")
    return same


def real(root):
    donor = root / "donor"
    subprocess.run(["git", "clone", "-q", str(HERE), str(donor)], check=True)
    for name in (".build", "core/target"):
        subprocess.run(["cp", "-cR", str(HERE / name), str(donor / name)], check=True)
    (donor / ".env").write_text("KEY=1\n")
    return donor


def fuzz(root, seed):
    pick, donor = random.Random(seed), root / "the donor"
    for name in ("src", ".venv/bin", ".venv/lib/python3.9/site-packages", "node_modules/pkg", "target/pkg", "../other",
                 "../the donor2"):
        (donor / name).mkdir(parents=True)
    git(donor, "init", "-q", "-b", "main")
    (donor / ".gitignore").write_text(".venv/\nnode_modules/\ntarget/\n.env\n")
    (donor / "src/a.py").write_text("")
    git(donor, "add", ".")
    git(donor, "commit", "-qm", "start")
    for name, target in (("alias", donor), ("inner", donor / ".venv"), ("up", root)):
        (root / name).symlink_to(target)
    folders = [donor, root / "alias", root / "inner", root / "other", root / "up/the donor", f"{donor}2",
               str(donor).upper(), "/usr/bin", root, donor / ".venv", root / "up/up/alias"]
    tails = ["", "/", "//", "/.", "/.venv/bin/python", "/src", "/bin/python", "/x y/z", "//src", "/./src", "/../alias/src", "/é"]
    between = [" ", "\n", '"', "'", ":", ";", ",", ")", "(", "=", "\t", "#!", "\\", "\r", "\0", "\x0b", " -I ", " \n",
               "export PATH=", "VIRTUAL_ENV=", "$", "`", "\x85", "\u2028"]

    def path():
        return f"{pick.choice(folders)}{pick.choice(tails)}"

    def text(length):
        return "".join(path() if pick.random() < 0.45 else pick.choice(between) for _ in range(length))
    for number in range(1500):
        start = f"#!{path()}{pick.choice(['', ' -I', ' -s -E'])}{pick.choice(['', chr(13)])}\n" if pick.random() < 0.5 else ""
        file = donor / ".venv/bin" / f"{pick.choice(['tool', 'activate', 'x.py'])}{number}"
        file.write_bytes((start + text(pick.randint(1, 14))).encode() + pick.choice([b"", b"\xff\xe9"]))
    for number in range(300):
        name = pick.choice(["a{}.pth", "a{}.egg-link", "__editable__{}.py", "plain{}.py", "a{}.pth.bak"]).format(number)
        (donor / ".venv/lib/python3.9/site-packages" / name).write_text(text(pick.randint(1, 6)))
    for folder in (donor / "node_modules", donor / "target"):
        for number in range(250):
            other = pick.randint(0, 249)
            (folder / f"l{number}").symlink_to(pick.choice([
                "../src", "../../alias/src", "pkg", f"../node_modules/l{other}", f"../target/l{other}", f"l{other}",
                f"l{other}/../src", root / "alias/target/pkg", donor / "src", root / "up/other", "../../up/the donor/src",
                "../TARGET/pkg", "/usr/bin", "../../../nothing", "./pkg//", "../target/pkg/../../src", ".env"]))
        (folder / ".env").write_text("KEY=1\n")
        (folder / "pkg/.env.local").symlink_to("../../src/a.py")
    return donor


def main():
    folder, kind, *seed = sys.argv[1:]
    root = Path(folder)
    root.mkdir(parents=True)
    root = root.resolve()
    old = types.ModuleType("old_setup")
    exec(git(HERE, "show", f"{BEFORE}:Sources/worktree_setup.py"), old.__dict__)
    donor = real(root) if kind == "real" else fuzz(root, int(seed[0]) if seed else 1)
    return not compare(donor, dict(old=old, new=new))


if __name__ == "__main__":
    sys.exit(main())
