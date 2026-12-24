"""Write the licences of everything built into meridian-host and meridian: Ghostty's libghostty-vt and the parts it vendors, Zig's
runtime, and the Rust crates. Usage: host_licenses.py CORE_DIR TARGET ZIG_BINARY OUT_FILE

Run after `cargo build --release --target TARGET` in CORE_DIR, which leaves the libghostty-vt source in its build folder.
"""
import json
import subprocess
import sys
from pathlib import Path

NAMES = ("LICENSE", "LICENCE", "COPYING", "NOTICE", "UNLICENSE")
# The parts of the libghostty-vt source that are compiled into the library, with where their licences are.
# aro and translate_c are build tools only; they are not in the binary.
GHOSTTY_PARTS = (
    ("Ghostty (libghostty-vt)", "MIT", "."),
    ("simdutf", "Apache-2.0 OR MIT", "pkg/simdutf/vendor"),
    ("highway", "Apache-2.0 OR BSD-3-Clause", "zig-pkg/N-V-__8AAGmZhABbsPJLfbqrh6JTHsXhY6qCaLAQyx25e0XE"),
    ("wuffs", "Apache-2.0 OR MIT", "zig-pkg/N-V-__8AAP5JWgCGP_AD0teWpa4krRvE9VPZzvviGdbmN4jI"),
    ("uucode", "MIT", "zig-pkg/uucode-*"),
)


def licence_files(folder):
    return sorted(p for p in folder.iterdir() if p.is_file() and p.name.upper().startswith(NAMES))


def section(out, title, licence, files):
    out.append("=" * 78)
    out.append(f"{title}\nLicence: {licence}")
    for f in files:
        out.append("-" * 78)
        out.append(f"{f.name}:\n")
        out.append(f.read_text(errors="replace").rstrip())
    out.append("")


def fail(message):
    sys.exit(f"host_licenses.py: {message}")


def main(core, target, zig, out_file):
    core, zig = Path(core), Path(zig)
    out = ["meridian-host and meridian include the following third-party code.", ""]

    builds = sorted((core / "target" / target / "release" / "build" / "libghostty-vt-sys").glob("*/out/src/libghostty-vt-*"),
                    key=lambda p: p.stat().st_mtime)
    if not builds:
        fail(f"no libghostty-vt source below {core}/target/{target}: build first")
    source = builds[-1]
    for title, licence, where in GHOSTTY_PARTS:
        folders = [source] if where == "." else sorted(source.glob(where))
        files = [f for d in folders for f in licence_files(d)]
        if not files:
            fail(f"no licence for {title} in {source.name}/{where}")
        section(out, f"{title}, from {source.name}", licence, files)

    zig_files = licence_files(zig.parent)
    if not zig_files:
        fail(f"no licence next to {zig}")
    section(out, f"Zig's runtime and standard library ({zig.parent.name})", "MIT", zig_files)

    meta = json.loads(subprocess.run(
        ["cargo", "metadata", "--locked", "--format-version", "1", "--filter-platform", target,
         "--manifest-path", str(core / "Cargo.toml")],
        check=True, capture_output=True, text=True).stdout)
    packages = {p["id"]: p for p in meta["packages"]}
    nodes = {n["id"]: n for n in meta["resolve"]["nodes"]}
    ours = {i for i, p in packages.items() if p["source"] is None}
    # Only what is linked into the binary: normal dependencies, not build scripts or tests.
    seen, todo = set(), [i for i in ours if packages[i]["name"] in ("meridian-host", "meridian-cli")]
    while todo:
        node = nodes[todo.pop()]
        for dep in node["deps"]:
            if any(k["kind"] is None for k in dep["dep_kinds"]) and dep["pkg"] not in seen:
                seen.add(dep["pkg"])
                todo.append(dep["pkg"])
    for pid in sorted(seen - ours, key=lambda i: packages[i]["name"]):
        p = packages[pid]
        folder = Path(p["manifest_path"]).parent
        files = licence_files(folder)
        if not files and (folder.parent.parent / "LICENSE").exists():
            files = [folder.parent.parent / "LICENSE"]  # a crate in a workspace keeps its licence at the top
        if not files:
            fail(f"no licence file for the crate {p['name']} {p['version']}")
        section(out, f"Rust crate {p['name']} {p['version']}", p.get("license") or "see below", files)

    Path(out_file).write_text("\n".join(out) + "\n")


if __name__ == "__main__":
    if len(sys.argv) != 5:
        fail("usage: host_licenses.py CORE_DIR TARGET ZIG_BINARY OUT_FILE")
    main(*sys.argv[1:])
